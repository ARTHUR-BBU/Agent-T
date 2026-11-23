"""Local gold-test runner for candidate bytes; not a production release gate.

Runs the existing category gold suite in a separate Python process with a
temporary configuration directory and no model credentials. Returned results
are not persisted approvals and do not assert legal or full regression coverage.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import site
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services import checklist
from app.services.rule_snapshot import RuleSnapshot
from app.services.regression_process import run_process_tree

_ROOT = Path(__file__).resolve().parents[2]
_PROCESS_CONTROL_UNCERTAIN = threading.Event()
_MAX_RESULT_BYTES = 1024 * 1024


def process_control_uncertain() -> bool:
    return _PROCESS_CONTROL_UNCERTAIN.is_set()
_SUITES = {
    "procurement": ("tests/test_procurement_gold.py", ("fixtures/procurement_sample.txt",)),
    "lease": ("tests/test_lease_gold.py", ("fixtures/lease_deposit_late.txt", "fixtures/lease_early_term.txt",
                                           "fixtures/lease_four_risk.txt", "fixtures/lease_maintenance.txt",
                                           "fixtures/lease_sample.txt")),
    "nda": ("tests/test_nda_gold.py", ("fixtures/nda_adversarial.txt", "fixtures/nda_gold_risks.txt",
                                       "fixtures/nda_public_template.txt")),
    "technical_service": ("tests/test_tisvc_gold.py", tuple(
        f"fixtures-tisvc/{name}.txt" for name in ("techdev-coop-most-2001", "techdev-most-2001",
                                                  "tisvc-most-2001", "tisvc-shgov-2020", "tisvc-sjtu-2003")
    )),
}


@dataclass(frozen=True)
class GoldCheckResult:
    category: str
    candidate_sha256: str
    input_manifest_sha256: str
    suite: str
    passed: bool
    passed_tests: int
    collected_tests: int
    skipped_tests: int
    failed_test_ids: tuple[str, ...]
    exit_code: int | None
    output_sha256: str | None
    scope: str = "品类金标专项，使用当前环境依赖；不包含完整回归、沙箱隔离、发布审批或法律适用性"
    process_control: str = "legacy_subprocess"
    output_capture: str = "stdout_sha256"


@contextmanager
def _gold_temporary_directory():
    """Preserve files if process control failed and cleanup safety is unknown."""
    path = Path(tempfile.mkdtemp(prefix="agent-t-rule-check-"))
    state = {"cleanup_safe": True}
    try:
        yield path, state
    finally:
        if state["cleanup_safe"]:
            try:
                shutil.rmtree(path)
            except OSError as exc:
                if os.name == "nt":
                    _PROCESS_CONTROL_UNCERTAIN.set()
                raise RuntimeError("测试工作区清理失败，请停止服务并检查") from exc


def _read_structured_result(path: Path) -> tuple[int, list[str], tuple[str, ...]]:
    """金标读取契约（原样保持）：不接受 xpass 等新标签，行为与历史
    版本逐字一致——候选回归执行器不得经由本函数改变金标语义。"""
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_RESULT_BYTES + 1)
        if len(raw) > _MAX_RESULT_BYTES:
            raise ValueError("测试结果过大")
        structured = json.loads(raw.decode("utf-8"))
        collected, reports = structured["collected"], structured["outcomes"]
        if (type(collected) is not int or collected < 0 or not isinstance(reports, dict)
                or len(reports) > collected
                or any(not isinstance(key, str) or len(key) > 2048 or value not in {"passed", "failed", "skipped", "xfail"}
                       for key, value in reports.items())):
            raise ValueError("测试结果结构无效")
        failed_ids = tuple(key[:256] for key, outcome in reports.items() if outcome == "failed")[:20]
        return collected, list(reports.values()), failed_ids
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError):
        return 0, [], ()


def _read_structured_outcomes(
        path: Path) -> tuple[int, dict[str, str], tuple[str, ...], tuple[str, ...]]:
    """候选回归执行器独立解析器（不与金标共享实现）：在金标口径之外
    按自身规则额外允许 "xpass" 标签（执行器 Recorder 专用），并读取
    子进程上报的重复 nodeid 清单（同 nodeid 多次命中报告过滤=异常，
    fail-closed），返回 (collected, nodeid→结果映射, failed ids,
    duplicate nodeids)。金标 `_read_structured_result` 契约不受本函数
    影响。"""
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_RESULT_BYTES + 1)
        if len(raw) > _MAX_RESULT_BYTES:
            raise ValueError("测试结果过大")
        structured = json.loads(raw.decode("utf-8"))
        collected, reports = structured["collected"], structured["outcomes"]
        duplicates = structured["duplicate_nodeids"]
        if (type(collected) is not int or collected < 0 or not isinstance(reports, dict)
                or len(reports) > collected
                or any(not isinstance(key, str) or len(key) > 2048 or value not in {"passed", "failed", "skipped", "xfail", "xpass"}
                       for key, value in reports.items())
                or not isinstance(duplicates, list) or len(duplicates) > 256
                or any(not isinstance(item, str) or len(item) > 2048 for item in duplicates)):
            raise ValueError("测试结果结构无效")
        failed_ids = tuple(key[:256] for key, outcome in reports.items() if outcome == "failed")[:20]
        return collected, dict(reports), failed_ids, tuple(item[:256] for item in duplicates)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError):
        return 0, {}, (), ()


def _read_bounded_meta(path: Path, *, limit: int | None = None) -> dict:
    """注入元数据有界读取（仅安全完成路径调用）：超限/损坏一律按缺失
    处理（injection_unverified 如实入原因），不让异常文件影响判定。"""
    max_bytes = limit if limit is not None else _MAX_RESULT_BYTES
    try:
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return {}
        value = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _manifest(suite: str, fixtures: tuple[str, ...]) -> str:
    files = sorted((_ROOT / "app").rglob("*.py"))
    files += sorted((_ROOT / "config").rglob("*.yaml"))
    files += [_ROOT / "pyproject.toml"]
    for name in ("pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg", "requirements.txt",
                 "requirements-dev.txt", "requirements-lock.txt", "requirements-hf.txt"):
        path = _ROOT / name
        if path.is_file() and not path.is_symlink():
            files.append(path)
    files += [_ROOT / suite, _ROOT / "tests/conftest.py", _ROOT / "tests/helpers.py"]
    files += [_ROOT / fixture for fixture in fixtures]
    digest = hashlib.sha256()
    environment = {"python": sys.version,
                   "packages": sorted((dist.metadata["Name"] or "", dist.version)
                                      for dist in importlib.metadata.distributions())}
    digest.update(json.dumps(environment, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    for path in sorted(files):
        name = path.relative_to(_ROOT).as_posix().encode("utf-8")
        content = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big") + name)
        digest.update(len(content).to_bytes(8, "big") + content)
    return digest.hexdigest()


def _config_entries_manifest(entries: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name_text, content in sorted(entries.items()):
        name = name_text.encode("utf-8")
        digest.update(len(name).to_bytes(8, "big") + name)
        digest.update(len(content).to_bytes(8, "big") + content)
    return digest.hexdigest()


def _config_manifest(config_dir: Path) -> str:
    return _config_entries_manifest({path.name: path.read_bytes() for path in config_dir.glob("*.yaml")})


def current_input_manifest(candidate: RuleSnapshot) -> str:
    if candidate.category not in _SUITES:
        raise ValueError("该品类没有配置金标测试")
    suite, fixtures = _SUITES[candidate.category]
    entries = {path.name: path.read_bytes() for path in checklist.CONFIG_DIR.glob("checklist_*.yaml")}
    entries[f"checklist_{candidate.category}.yaml"] = candidate.config_bytes
    return hashlib.sha256((_manifest(suite, fixtures) + _config_entries_manifest(entries)).encode("ascii")).hexdigest()


def run_gold_checks(candidate: RuleSnapshot, *, timeout_seconds: int = 120) -> GoldCheckResult:
    if _PROCESS_CONTROL_UNCERTAIN.is_set():
        raise RuntimeError("上次测试进程清理状态未知，请停止服务并检查")
    if candidate.category not in _SUITES:
        raise ValueError("该品类没有配置金标测试")
    if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 300:
        raise ValueError("测试时限无效")
    suite, fixtures = _SUITES[candidate.category]
    candidate_digest = hashlib.sha256(candidate.config_bytes).hexdigest()
    before = _manifest(suite, fixtures)
    with _gold_temporary_directory() as (temp_path, temp_state):
        config_dir = temp_path / "config"
        config_dir.mkdir()
        for path in checklist.CONFIG_DIR.glob("checklist_*.yaml"):
            shutil.copyfile(path, config_dir / path.name)
        (config_dir / f"checklist_{candidate.category}.yaml").write_bytes(candidate.config_bytes)
        initial_config = _config_manifest(config_dir)
        env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP") if key in os.environ}
        package_paths = {sysconfig.get_path("purelib"), sysconfig.get_path("platlib"), site.getusersitepackages()}
        import_paths = [str(_ROOT)] + sorted(str(path) for path in package_paths if path and Path(path).is_dir())
        env.update(PYTHONPATH=os.pathsep.join(import_paths), PYTHONUTF8="1", PYTHONNOUSERSITE="1",
                   AGENT_RULE_CANDIDATE_CHECK="1",
                   PYTHONPYCACHEPREFIX=str(temp_path / "pycache"),
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", STORE_DB_PATH=str(temp_path / "reviews.sqlite"),
                   TEMP=str(temp_path), TMP=str(temp_path))
        result_file = temp_path / "pytest-result.json"
        script = """
import json, sys
from pathlib import Path
from app.services import checklist
checklist.CONFIG_DIR = Path(sys.argv[1])
import pytest
class Recorder:
    def __init__(self):
        self.outcomes = {}
    def pytest_runtest_logreport(self, report):
        if report.when == 'call' or report.failed or report.skipped:
            self.outcomes[report.nodeid] = 'xfail' if hasattr(report, 'wasxfail') else report.outcome
    def pytest_sessionfinish(self, session, exitstatus):
        Path(sys.argv[3]).write_text(json.dumps({'collected': session.testscollected, 'outcomes': self.outcomes}), encoding='utf-8')
sys.exit(pytest.main([sys.argv[2], '-q', '-p', 'no:cacheprovider'], plugins=[Recorder()]))
"""
        command = [sys.executable, "-c", script, str(config_dir), str(_ROOT / suite), str(result_file)]
        if os.name == "nt":
            temp_state["cleanup_safe"] = False
            try:
                controlled = run_process_tree(command, cwd=_ROOT, env=env, timeout_seconds=timeout_seconds)
            except BaseException:
                _PROCESS_CONTROL_UNCERTAIN.set()
                raise
            if controlled.timed_out or controlled.interrupted_descendants:
                _PROCESS_CONTROL_UNCERTAIN.set()
            else:
                temp_state["cleanup_safe"] = True
            output_sha256, output_capture, process_control = None, "discarded", "windows_job"
            exit_code = None if controlled.timed_out or controlled.interrupted_descendants else controlled.exit_code
        else:
            try:
                proc = subprocess.run(command, cwd=_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      timeout=timeout_seconds, check=False)
                output, exit_code = proc.stdout, proc.returncode
            except subprocess.TimeoutExpired as exc:
                output, exit_code = exc.stdout or b"", None
            output_sha256, output_capture, process_control = hashlib.sha256(output).hexdigest(), "stdout_sha256", "legacy_subprocess"
        collected, outcomes, failed_ids = _read_structured_result(result_file)
        final_config = _config_manifest(config_dir)
    after = _manifest(suite, fixtures)
    passed_tests = outcomes.count("passed")
    skipped_tests = outcomes.count("skipped") + outcomes.count("xfail")
    return GoldCheckResult(category=candidate.category, candidate_sha256=candidate_digest,
                           input_manifest_sha256=hashlib.sha256((before + initial_config).encode("ascii")).hexdigest(), suite=suite,
                           passed=(exit_code == 0 and collected > 0 and passed_tests == collected
                                   and before == after and initial_config == final_config),
                           passed_tests=passed_tests, collected_tests=collected, skipped_tests=skipped_tests,
                           failed_test_ids=failed_ids, exit_code=exit_code,
                           output_sha256=output_sha256, output_capture=output_capture, process_control=process_control)


# ============================================================
# 候选规则回归实验执行器（独立小步：只执行、只返回结果；不写
# rule_full_regression_results，不打开发布入口；不称为完整发布回归——
# 发布接线/持久 jobs/权限/代次另行设计审核）。
# ============================================================

# 固定回归集合：tests/ 全集减固定排除（live/precheck 专项需真实密钥；
# 探针文件是自证工具不是回归物）。目标为模块常量，测试可注入迷你
# 套件以秒级验证真实子进程链路。
_FULL_REGRESSION_TARGETS = ("tests",)
_FULL_REGRESSION_EXCLUDED = (
    "tests/test_precheck_corpus.py",
    "tests/test_objection_live_corpus.py",
    "tests/test_full_regression_probe.py",
)
# 范围锚（独立审核后**如实降级**）：scope_version/scope_sha256 是**实验
# 路径标识**——只锚定 targets/excluded 路径，不证明收集到的测试集合
# 完整（目录内容少到只剩 1 项不被该摘要检出）；完整 nodeid 全量冻结
# 挂账未实现。两者均为服务端常量，请求/调用方输入不可修改。
_FULL_REGRESSION_SCOPE_VERSION = "frozen-2026-11-16"


def full_regression_scope_digest(targets: Any, excluded: Any) -> str:
    """回归**路径标识**摘要（公开纯函数）：排序后的 targets/excluded 的
    稳定 sha256——报告落档、实验开始绑定、审计重算共用同一实现。
    ⚠️ 只锚定路径，不含收集到的具体测试 nodeid；非列表输入
    fail-closed。"""
    if not isinstance(targets, (list, tuple)) or not isinstance(excluded, (list, tuple)):
        raise ValueError("回归范围无效（须为列表/元组）")
    payload = json.dumps({"excluded": sorted(excluded),
                          "targets": sorted(targets)},
                         ensure_ascii=True, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
# 基线对照快照限额（从已校验工作区复制时的文件数/字节上限）
_BASELINE_MAX_FILES = 32
_BASELINE_MAX_BYTES = 8 * 1024 * 1024


def _bounded_config_manifest(config_dir: Path, *, max_files: int = _BASELINE_MAX_FILES,
                             max_bytes: int = _BASELINE_MAX_BYTES) -> str:
    """执行器专用有界配置指纹（与金标 `_config_manifest` 语义隔离，
    金标行为不变）：只取 checklist_*.yaml **普通文件**，拒符号链接/
    junction/非普通文件；文件数与累计大小有界；流式哈希（单文件不
    整体入内存），读取量与声明大小不符按读取期间变化拒绝。

    边界（如实）：前后指纹一致**不能证明**运行中途文件未被改动，
    也不构成沙箱；硬链接别名与普通文件无法区分（内容仍被指纹绑定，
    超量仍被拒）。"""
    digest = hashlib.sha256()
    total = 0
    count = 0
    for path in sorted(config_dir.glob("checklist_*.yaml")):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise RuntimeError("配置快照含符号链接/junction")
        if (not path.is_file()
                or not stat.S_ISREG(path.stat(follow_symlinks=False).st_mode)):
            raise RuntimeError("配置快照含非普通文件")
        count += 1
        if count > max_files:
            raise RuntimeError("配置文件数量超限")
        size = path.stat(follow_symlinks=False).st_size
        if total + size > max_bytes:
            raise RuntimeError("配置大小超限")
        name = path.name.encode("utf-8")
        digest.update(len(name).to_bytes(8, "big") + name + size.to_bytes(8, "big"))
        seen = 0
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                seen += len(chunk)
                total += len(chunk)
                if seen > size or total > max_bytes:
                    raise RuntimeError("配置在读取期间发生变化或大小超限")
                digest.update(chunk)
        if seen != size:
            raise RuntimeError("配置在读取期间发生变化")
    return digest.hexdigest()
_FULL_REGRESSION_SCOPE = (
    "候选规则回归实验执行（固定集合受控运行，隔离工作区副本；范围=tests/"
    " 减固定排除，清单随结果返回）：如实记录收集/skip/xfail/xpass/失败、"
    "输入指纹与完整性校验、注入校验、超时与进程清场。不构成完整发布回归，"
    "不产出发布凭据；覆盖边界仅限实测记录；任何 skip 均不作为发布通过"
    "依据；不声称网络/依赖沙箱（外发与依赖边界未证明，如实留待记录）；"
    "输入指纹前后一致不证明运行中途文件未被改动，也不构成沙箱。"
)

# 子进程脚本：cwd/sys.path/CONFIG_DIR 全部指向隔离工作区副本（不回原
# 配置；副本不含 .env/.env.*）→ 注入校验（文件 sha256 + load_checklist
# 完整校验链）+ 基线/候选行为对照（只记录不判分）→ pytest 跑固定集合；
# Recorder 区分 skip/xfail/xpass 并统计同 nodeid 多次命中报告过滤的
# **重复上报**（异常，fail-closed；金标 Recorder 不变）。dict 大括号转义。
_FULL_REGRESSION_CHILD_TEMPLATE = """
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services import checklist
from app.services.checklist import load_checklist, run_checklist
config_dir = Path(sys.argv[1]); baseline_dir = Path(sys.argv[2])
meta_file = Path(sys.argv[3]); result_file = Path(sys.argv[4])
category = sys.argv[5]
spec = json.loads(Path(sys.argv[6]).read_text(encoding="utf-8"))
checklist.CONFIG_DIR = config_dir
target = config_dir / ("checklist_" + category + ".yaml")
candidate_sha = hashlib.sha256(target.read_bytes()).hexdigest()
load_checklist(category)
probe_text = "候选注入行为对照：交付验收条款检验文本。"
cand_statuses = [(i["id"], i["status"]) for i in run_checklist(probe_text, category)["items"]]
checklist.CONFIG_DIR = baseline_dir
base_statuses = [(i["id"], i["status"]) for i in run_checklist(probe_text, category)["items"]]
checklist.CONFIG_DIR = config_dir
meta_file.write_text(json.dumps({{"injected_candidate_sha256": candidate_sha,
                                  "probe_differs": cand_statuses != base_statuses}},
                                ensure_ascii=False), encoding="utf-8")
import pytest
class Recorder:
    def __init__(self):
        self.outcomes = {{}}
        self.report_counts = {{}}
    def pytest_runtest_logreport(self, report):
        if report.when == 'call' or report.failed or report.skipped:
            if hasattr(report, 'wasxfail'):
                label = 'xpass' if report.outcome == 'passed' else 'xfail'
            else:
                label = report.outcome
            self.outcomes[report.nodeid] = label
            self.report_counts[report.nodeid] = self.report_counts.get(report.nodeid, 0) + 1
    def pytest_sessionfinish(self, session, exitstatus):
        duplicates = sorted(k for k, v in self.report_counts.items() if v > 1)
        Path(sys.argv[4]).write_text(json.dumps({{'collected': session.testscollected, 'outcomes': self.outcomes, 'duplicate_nodeids': duplicates}}), encoding='utf-8')
sys.exit(pytest.main([*spec["targets"], "-q", "-p", "no:cacheprovider",
                      *("--ignore=" + p for p in spec["ignores"])], plugins=[Recorder()]))
"""


@dataclass(frozen=True)
class FullRegressionResult:
    """候选规则回归实验执行结果（本步唯一产物；不落库）。

    不称为完整发布回归、不产出发布凭据；任何 skip 不作为发布通过
    依据；不满足项逐条落在 not_passed_reasons。超时/未知清场路径：
    run_state="incomplete_preserved"（如实记为未完成，现场保留，不含
    路径信息）、config_manifest_after 为空串（未读取）、完整性未核验、
    注入未验证——不读取可能仍被改写的文件。

    注入口径（如实，独立审核）：injected_candidate_sha256 是子进程在
    pytest.main **之前**自报的摘要；injection_verified 仅表示「自报
    摘要 == 请求候选摘要」（执行器报告一致性）——**不证明每个测试
    实际读取/使用了候选配置**，不覆盖中途 ABA（改后还原）或测试对
    其他实际文件的依赖。targets/excluded 为函数入口不可变快照的值：
    子进程 spec 由其序列化生成、结果报告引用同一快照（两者按值一致），
    不代表运行结束后工作树的状态；任务开始绑定是另一次读取、按值
    比对（与该快照不是同一对象）。

    范围与跳过口径（如实，独立审核降级后）：scope_version/scope_sha256
    是**实验路径标识**——只锚定 targets/excluded 路径，不证明收集到的
    测试集合完整（完整 nodeid 全量冻结挂账未实现）。skipped/xfail
    **一律拒绝**（保守首版：批准白名单与逐项原因比对未实现，挂账），
    任何 skip 不作为发布通过依据；skipped_test_ids 仅前 50 项，完整
    集合由 collected_scope_sha256（排序 nodeid::outcome 的 sha256，
    安全完成路径才有值）锚定——明细级完整落档仍未实现。

    M1 nodeid 清单比对口径（实验组件）：collected_nodeids 是完整收集
    集合（不截断，结果文件 ≤1MB 已有界）；duplicate_nodeids 是子进程
    Recorder 统计的同 nodeid 多次上报（异常，duplicate_nodeids_reported
    入原因——teardown 失败等罕见多重报告不豁免，保守挂账）；
    skipped_or_xfail_nodeids 是全部 skipped/xfail 项。三者供实验服务的
    服务端冻结基线比对（rule_regression_baseline，实验性质）；未经该
    比对前不构成任何通过证据。"""

    category: str
    candidate_sha256: str
    injected_candidate_sha256: str | None
    injection_verified: bool
    probe_differs: bool
    input_manifest_sha256: str
    input_integrity_checked: bool
    input_integrity_ok: bool
    config_manifest_sha256: str
    config_manifest_after: str
    targets: tuple[str, ...]
    excluded: tuple[str, ...]
    passed: bool
    not_passed_reasons: tuple[str, ...]
    passed_tests: int
    collected_tests: int
    skipped_tests: int
    xfail_tests: int
    xpass_tests: int
    failed_test_ids: tuple[str, ...]
    skipped_test_ids: tuple[str, ...]
    exit_code: int | None
    timed_out: bool
    interrupted_descendants: bool
    duration_seconds: float
    run_state: str
    scope: str = _FULL_REGRESSION_SCOPE
    scope_version: str = _FULL_REGRESSION_SCOPE_VERSION
    scope_sha256: str = ""
    # 已收集测试全集合摘要（排序 "nodeid::outcome" 的 sha256；安全完成
    # 路径才有值）——skipped_test_ids 仅前 50 项，完整集合由此锚定
    collected_scope_sha256: str = ""
    # —— M1 nodeid 清单比对（实验组件）新增字段：完整收集集合与异常
    # 明细不截断（结果文件 ≤1MB 已有界）；未经服务端冻结基线比对前，
    # 这些字段不构成任何通过证据 ——
    collected_nodeids: tuple[str, ...] = ()
    duplicate_nodeids: tuple[str, ...] = ()
    skipped_or_xfail_nodeids: tuple[str, ...] = ()


def _unapproved_skip_reasons(outcome_map: dict[str, str]) -> tuple[str, ...]:
    """跳过校验（**保守首版**，独立审核裁定）：**一律拒绝所有
    skipped/xfail**——不设任何批准白名单；逐项实际跳过原因的记录与
    精确比对未实现（挂账）。返回全部未批准项（不截断；完整集合另由
    collected_scope_sha256 摘要锚定）。xpass 视为通过（单独计数）。"""
    return tuple(key[:256] for key, value in outcome_map.items()
                 if value in ("skipped", "xfail"))


def run_full_regression(candidate: RuleSnapshot, *, timeout_seconds: int = 1800) -> FullRegressionResult:
    """候选规则回归实验执行器：真实候选字节注入隔离工作区副本，受控
    子进程运行固定回归集合，返回如实结果。

    - 隔离：复用 candidate_workspace 的同一套复制/指纹/校验原语
      （_full_manifest_paths/_full_manifest_at/_bounded_digest/
      CandidateWorkspace.verify_integrity；副本同口径排除 .env/.env.*、
      .pyc 与链接），子进程 cwd/sys.path/CONFIG_DIR 全部指向副本，不回
      原配置；未直接使用其上下文管理器——超时/未知清场必须保留现场
      （其 TemporaryDirectory 无法保留），与「不删除可能仍在使用的
      副本」要求相容
    - 注入口径（如实）：injected_candidate_sha256 由子进程在
      pytest.main 前自报；injection_verified = 自报摘要与请求候选一致
      （执行器报告一致性），**不证明每个测试实际使用候选配置**；
      范围在函数入口固化为不可变快照：子进程 spec 由其序列化生成、
      结果报告引用同一快照（两者按值一致）；任务开始绑定是另一次
      读取、按值比对；ABA（改后还原）/测试对其他实际文件的依赖未覆盖
    - 不声称网络/依赖沙箱：外发与依赖边界未证明，如实留待记录
    - 进程控制仅 Windows（非 Windows 清场语义未实现，明确拒绝）；
      超时/未知清场置不确定事件且不删除可能仍在使用的副本
      （_gold_temporary_directory cleanup_safe 语义）
    - skip/xfail/xpass 分别计数；全跳过/无通过一律不 passed；skip 不
      作为发布通过依据；不将结果称为完整发布回归
    - **不写任何生产表**：结果 dataclass 由调用方处置；长跑中断的
      持久任务、权限、代次、发布接线另行设计审核"""
    if _PROCESS_CONTROL_UNCERTAIN.is_set():
        raise RuntimeError("上次测试进程清理状态未知，请停止服务并检查")
    # 纯参数校验先于平台拒绝（调用方错误与平台无关，次序经双审修正）
    # 上限 2026-11-23 校准 3600→7200：实测全量回归（2301 项，含 E2E/
    # 子进程/嵌套沙箱）在交付机超 3600s（run_state=incomplete_preserved
    # 超时被杀），上限按 2 倍余量校准；默认值 1800 不动
    if (not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool)
            or not 60 <= timeout_seconds <= 7200):
        raise ValueError("回归时限无效（60–7200 秒）")
    category = candidate.category
    known_categories = {path.stem.removeprefix("checklist_")
                        for path in checklist.CONFIG_DIR.glob("checklist_*.yaml")}
    if category not in known_categories:
        raise ValueError("该品类没有已存在的规则配置")
    if os.name != "nt":
        raise RuntimeError("候选回归实验执行器当前仅支持 Windows（非 Windows 清场语义未实现，明确拒绝）")
    # 固定入口不可变范围快照（独立审核阻断）：子进程 spec 由该快照**序列
    # 化生成**、结果报告引用同一快照——两者按值一致；结束/返回时重读全局
    # 常量不能代表子进程实际执行的范围（运行中常量被替换时，报告仍忠实
    # 反映实际执行范围）。注意：任务开始绑定是另一次读取、按值比对，与
    # 本快照不是同一对象。
    scope_targets = tuple(_FULL_REGRESSION_TARGETS)
    scope_excluded = tuple(_FULL_REGRESSION_EXCLUDED)
    from app.services.candidate_workspace import (_MAX_BYTES, _MAX_FILES,
                                                  CandidateWorkspace,
                                                  _bounded_digest,
                                                  _full_manifest_at,
                                                  _full_manifest_paths)
    candidate_digest = hashlib.sha256(candidate.config_bytes).hexdigest()
    started = time.monotonic()
    with _gold_temporary_directory() as (temp_path, temp_state):
        # 隔离工作区副本（与 prepare_candidate_workspace 同一复制与校验
        # 序列；.env/.env.*、.pyc、链接按 manifest 原语同口径排除）
        source = _ROOT.resolve()
        for name in ("app", "config", "tests"):
            if not (source / name).is_dir():
                raise RuntimeError("回归输入不完整")
        target_name = f"checklist_{category}.yaml"
        if not (source / "config" / target_name).is_file():
            raise RuntimeError("候选对应的基线规则不存在")
        input_manifest = _full_manifest_at(source, max_files=_MAX_FILES, max_bytes=_MAX_BYTES)
        files = _full_manifest_paths(source, max_files=_MAX_FILES)
        workspace_root = temp_path / "workspace"
        workspace_root.mkdir()
        total = 0
        for path in files:
            output = workspace_root / path.relative_to(source)
            output.parent.mkdir(parents=True, exist_ok=True)
            with path.open("rb") as src, output.open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    total += len(chunk)
                    if total > _MAX_BYTES:
                        raise RuntimeError("回归输入大小超限")
                    dst.write(chunk)
        if (_full_manifest_at(source, max_files=_MAX_FILES, max_bytes=_MAX_BYTES) != input_manifest
                or _full_manifest_at(workspace_root, max_files=_MAX_FILES, max_bytes=_MAX_BYTES) != input_manifest):
            raise RuntimeError("回归输入在复制期间发生变化")
        target = workspace_root / "config" / target_name
        if not target.is_file():
            raise RuntimeError("候选基线复制失败")
        if total - target.stat().st_size + len(candidate.config_bytes) > _MAX_BYTES:
            raise RuntimeError("候选工作区大小超限")
        # 基线对照快照（四轮双审修正）：**在写入候选之前**，从已校验的
        # 同一工作区配置安全复制——与输入快照严格绑定；不经
        # checklist.CONFIG_DIR 回读真实工作树（副本 manifest 原语已拒
        # 不受控链接）；限制文件数/大小并核验
        baseline_dir = temp_path / "config-baseline"
        baseline_dir.mkdir()
        baseline_sources = sorted((workspace_root / "config").glob("checklist_*.yaml"))
        if not baseline_sources:
            raise RuntimeError("基线快照为空")
        if len(baseline_sources) > _BASELINE_MAX_FILES:
            raise RuntimeError("基线快照文件数超限")
        baseline_total = 0
        for path in baseline_sources:
            # 流式有界复制：先按声明大小预检累计上限，拷贝中再逐块复核
            # （单大文件不整体入内存；副本来自已拒链接的工作区）
            size = path.stat(follow_symlinks=False).st_size
            if baseline_total + size > _BASELINE_MAX_BYTES:
                raise RuntimeError("基线快照大小超限")
            with path.open("rb") as src, (baseline_dir / path.name).open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    baseline_total += len(chunk)
                    if baseline_total > _BASELINE_MAX_BYTES:
                        raise RuntimeError("基线快照大小超限")
                    dst.write(chunk)
        baseline_manifest = _bounded_config_manifest(baseline_dir)
        if baseline_manifest != _bounded_config_manifest(workspace_root / "config"):
            raise RuntimeError("基线快照与工作区配置不一致")
        target.write_bytes(candidate.config_bytes)
        if _bounded_digest(target) != candidate.content_sha256:
            raise RuntimeError("候选规则复制校验失败")
        workspace = CandidateWorkspace(workspace_root, source, input_manifest,
                                       _full_manifest_at(workspace_root, max_files=_MAX_FILES, max_bytes=_MAX_BYTES),
                                       _bounded_digest(target), category)
        config_dir = workspace_root / "config"
        initial_config = _bounded_config_manifest(config_dir)
        env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP") if key in os.environ}
        package_paths = {sysconfig.get_path("purelib"), sysconfig.get_path("platlib"), site.getusersitepackages()}
        import_paths = [str(workspace_root)] + sorted(str(path) for path in package_paths if path and Path(path).is_dir())
        env.update(PYTHONPATH=os.pathsep.join(import_paths), PYTHONUTF8="1", PYTHONNOUSERSITE="1",
                   AGENT_RULE_CANDIDATE_CHECK="1",
                   PYTHONPYCACHEPREFIX=str(temp_path / "pycache"),
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", STORE_DB_PATH=str(temp_path / "reviews.sqlite"),
                   TEMP=str(temp_path), TMP=str(temp_path))
        meta_file = temp_path / "inject-meta.json"
        result_file = temp_path / "pytest-result.json"
        spec_file = temp_path / "run-spec.json"
        spec = {"ignores": [str(workspace_root / name) for name in scope_excluded],
                "targets": [str(Path(t) if Path(t).is_absolute() else workspace_root / t)
                            for t in scope_targets]}
        spec_file.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        script_file = temp_path / "full-regression-child.py"
        script_file.write_text(_FULL_REGRESSION_CHILD_TEMPLATE.format(root=str(workspace_root)),
                               encoding="utf-8")
        command = [sys.executable, str(script_file), str(config_dir), str(baseline_dir),
                   str(meta_file), str(result_file), category, str(spec_file)]
        temp_state["cleanup_safe"] = False
        try:
            controlled = run_process_tree(command, cwd=workspace_root, env=env, timeout_seconds=timeout_seconds)
        except BaseException:
            _PROCESS_CONTROL_UNCERTAIN.set()
            raise
        if controlled.timed_out or controlled.interrupted_descendants:
            _PROCESS_CONTROL_UNCERTAIN.set()
        else:
            temp_state["cleanup_safe"] = True
        exit_code = None if controlled.timed_out or controlled.interrupted_descendants else controlled.exit_code
        timed_out, interrupted = controlled.timed_out, controlled.interrupted_descendants
        # 双审修正：超时/后代未清场/清理不确定时**不读取** result/meta/
        # config（可能仍被改写或变大）——直接构造非通过结果并保留现场
        # （cleanup_safe 不删副本）；仅安全完成路径做有界读取与核验
        collected = 0
        outcome_map: dict[str, str] = {}
        failed_ids: tuple[str, ...] = ()
        duplicate_reported: tuple[str, ...] = ()
        final_config = ""
        baseline_final_ok = True
        config_read_error = False
        meta: dict = {}
        integrity_checked = False
        integrity_ok = False
        collected_scope_sha256 = ""   # 超时/中断路径不读取结果——留空（未核验）
        if not timed_out and not interrupted:
            collected, outcome_map, failed_ids, duplicate_reported = \
                _read_structured_outcomes(result_file)
            meta = _read_bounded_meta(meta_file)
            try:
                # 运行后副本可能被子进程改写（链接/超量 YAML）——有界指纹
                # 拒绝并如实记原因，不让无界读取或副本外内容进入判定
                final_config = _bounded_config_manifest(config_dir)
                baseline_final_ok = _bounded_config_manifest(baseline_dir) == baseline_manifest
            except RuntimeError:
                final_config = ""
                baseline_final_ok = False
                config_read_error = True
            try:
                workspace.verify_integrity()
                integrity_checked = True
                integrity_ok = True
            except RuntimeError:
                integrity_checked = True
                integrity_ok = False
            # 已收集测试全集合摘要（排序 "nodeid::outcome"；安全完成路径
            # 才有值）——skipped_test_ids 仅前 50 项，完整集合由此锚定
            collected_scope_sha256 = hashlib.sha256(json.dumps(
                sorted(f"{key}::{value}" for key, value in outcome_map.items()),
                ensure_ascii=True).encode("utf-8")).hexdigest()
    injected_sha = meta.get("injected_candidate_sha256")
    injection_verified = injected_sha == candidate_digest
    passed_count = sum(1 for value in outcome_map.values() if value == "passed")
    skipped_count = sum(1 for value in outcome_map.values() if value == "skipped")
    xfail_count = sum(1 for value in outcome_map.values() if value == "xfail")
    xpass_count = sum(1 for value in outcome_map.values() if value == "xpass")
    failed_count = collected - passed_count - xpass_count - skipped_count - xfail_count
    reasons: list[str] = []
    if timed_out:
        reasons.append("timed_out")
    if interrupted:
        reasons.append("interrupted_descendants")
    if exit_code is None:
        reasons.append("exit_code_unknown")
    elif exit_code != 0:
        reasons.append("exit_code_nonzero")
    if collected < 1:
        reasons.append("no_tests_collected")
    if failed_count != 0:
        reasons.append("tests_failed_or_unreported")
    # 跳过校验（保守首版，独立审核裁定）：一律拒绝所有 skipped/xfail
    # ——未经批准（批准通道不存在）的 skip/xfail 使实验**不通过**，
    # 不再被静默当作通过；完整集合由 collected_scope_sha256 锚定
    unapproved_skips = _unapproved_skip_reasons(outcome_map)
    if unapproved_skips:
        reasons.append("unapproved_skip")
    # 重复上报 fail-closed（M1 nodeid 清单块）：同 nodeid 多次命中报告
    # 过滤=异常——即使来自 teardown 失败等罕见多重报告也不豁免（保守
    # 挂账），不得静默去重后当作正常通过
    if duplicate_reported:
        reasons.append("duplicate_nodeids_reported")
    if passed_count + xpass_count < 1:
        reasons.append("all_skipped_no_passing_tests")
    if integrity_checked and not integrity_ok:
        reasons.append("input_manifest_changed")
    if config_read_error:
        reasons.append("config_read_resource_limit")
    if final_config and initial_config != final_config:
        reasons.append("config_dir_changed")
    if not baseline_final_ok:
        reasons.append("baseline_snapshot_changed")
    if not injection_verified:
        reasons.append("candidate_injection_unverified")
    skipped_ids = tuple(f"{key}::{value}" for key, value in outcome_map.items()
                        if value in ("skipped", "xfail", "xpass"))[:50]
    return FullRegressionResult(
        category=category, candidate_sha256=candidate_digest,
        injected_candidate_sha256=injected_sha if isinstance(injected_sha, str) else None,
        injection_verified=injection_verified,
        probe_differs=bool(meta.get("probe_differs")),
        input_manifest_sha256=input_manifest,
        input_integrity_checked=integrity_checked, input_integrity_ok=integrity_ok,
        config_manifest_sha256=initial_config, config_manifest_after=final_config,
        targets=scope_targets, excluded=scope_excluded,
        scope_version=_FULL_REGRESSION_SCOPE_VERSION,
        scope_sha256=full_regression_scope_digest(scope_targets, scope_excluded),
        collected_scope_sha256=collected_scope_sha256,
        collected_nodeids=tuple(sorted(outcome_map)),
        duplicate_nodeids=duplicate_reported,
        skipped_or_xfail_nodeids=tuple(sorted(
            key for key, value in outcome_map.items()
            if value in ("skipped", "xfail"))),
        passed=not reasons, not_passed_reasons=tuple(reasons),
        passed_tests=passed_count, collected_tests=collected, skipped_tests=skipped_count,
        xfail_tests=xfail_count, xpass_tests=xpass_count,
        failed_test_ids=failed_ids, skipped_test_ids=skipped_ids,
        exit_code=exit_code, timed_out=timed_out, interrupted_descendants=interrupted,
        duration_seconds=round(time.monotonic() - started, 3),
        run_state="completed" if not timed_out and not interrupted else "incomplete_preserved")
