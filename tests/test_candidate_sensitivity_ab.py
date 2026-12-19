"""候选敏感性 A/B 负对照实证（四品类 × 真实金标入口 run_gold_checks）。

目的：证明候选字节变化**确实影响同一被测路径**，且**故意破坏关键规
则时金标门禁以「测试失败」形态拒绝**——敏感性以实证建立，不由引擎
入口推断，也不假设所有候选都影响固定文本。

B 腿拒绝证据的**严格口径**（独立审核修正：环境错误不得充当规则证据）：
- ``exit_code == 1``（精确：排除 None 超时/清场未知、收集/用法错误、
  中断等一切非「测试失败」形态）；
- ``collected_tests > 0`` 且 ``failed_test_ids`` **包含预先核实的目
  标金标测试 ID**（证明损坏配置可加载、目标项判定确实变化）；
- ``process_control_uncertain() is False`` 且 Windows 真实 Job 路径
  （``process_control == "windows_job"``）——清场受控。

平台口径（写明）：非 Windows 金标入口走 legacy_subprocess，**不证明
进程树清场**——敏感性实证整体 skip（Windows Job 路径才受控）。

沙箱口径（如实收窄）：子进程环境白名单仅排除常见**凭据类**变量——
**不是**网络/文件系统沙箱，本测试**不声称**「绝无网络/密钥访问」；
全部合成/仓库内 fixture 与规则配置，不读取真实合同。不生产正式成绩、
不接发布；正式回归不得使用本试验结果。运行预算：每品类 A/B 两腿共
8 次子进程运行 + 4 次合成引擎单跑，timeout 300s。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from app.services import rule_candidate_validation
from app.services.rule_candidate_validation import GoldCheckResult, run_gold_checks
from app.services.rule_snapshot import RuleSnapshot, capture_rule_snapshot

_ROOT = Path(__file__).resolve().parents[1]
_TIMEOUT_SECONDS = 300

# 品类 → (关键检查项, 预期失败的金标测试 ID（参数化用前缀匹配）,
#         行为核验 fixture, 该 fixture 上的基线判定)
_GOLD_ASSERTED_ITEMS: dict[str, tuple[str, str, str, str]] = {
    "procurement": (
        "payment",
        "tests/test_procurement_gold.py::test_procurement_gold_attention_items",
        "fixtures/procurement_sample.txt",
        "需关注",
    ),
    "lease": (
        "early_termination",
        "tests/test_lease_gold.py::test_early_termination_binding_gold",
        "fixtures/lease_early_term.txt",
        "需关注",
    ),
    "nda": (
        "confidentiality_scope",
        "tests/test_nda_gold.py::test_public_template_passes_where_appropriate",
        "fixtures/nda_public_template.txt",
        "通过",
    ),
    "technical_service": (
        "subject",
        "tests/test_tisvc_gold.py::test_gold_matrix_locked",
        "fixtures-tisvc/techdev-coop-most-2001.txt",
        "需关注",
    ),
}


def _broken_candidate_bytes(category: str, baseline: bytes,
                            item_id: str) -> bytes:
    """候选字节=基线 yaml 移除关键检查项（结构合法：加载链可校验；移
    除即「故意破坏关键规则」）。"""
    cfg = yaml.safe_load(baseline.decode("utf-8"))
    items = cfg["items"]
    before = len(items)
    cfg["items"] = [item for item in items if item["id"] != item_id]
    assert len(cfg["items"]) == before - 1, (
        f"关键项 {item_id} 不在 {category} 基线配置中（fixture 前提失效）")
    return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=True).encode("utf-8")


def _assert_rule_sensitivity(result: GoldCheckResult, *,
                             expected_failed_test: str,
                             uncertain: bool) -> None:
    """B 腿拒绝证据的严格口径（可单测的纯断言；环境错误不充当规则证据）。"""
    if uncertain:
        raise AssertionError("进程清场不确定——超时/清场未知不得充当规则敏感性证据")
    if result.exit_code is None:
        raise AssertionError("退出码缺失（超时/清场未知）——不得充当规则敏感性证据")
    if result.exit_code != 1:
        raise AssertionError(
            f"退出码 {result.exit_code} ≠1——导入/收集/用法错误或中断不得"
            "充当规则敏感性证据")
    if result.collected_tests <= 0:
        raise AssertionError("无收集测试——损坏配置可能根本未加载")
    target_failed = any(
        fid == expected_failed_test
        or fid.startswith(expected_failed_test + "[")
        for fid in result.failed_test_ids)
    if not target_failed:
        raise AssertionError(
            f"目标金标测试 {expected_failed_test} 未出现在失败清单："
            f"{result.failed_test_ids}")


# —— 单元负例：timeout / 导入收集错误 / 目标不符 不得充当规则证据 ——

def _fake_result(**overrides: object) -> GoldCheckResult:
    base: dict[str, object] = dict(
        category="procurement", candidate_sha256="a" * 64,
        input_manifest_sha256="b" * 64, suite="tests/test_procurement_gold.py",
        passed=False, passed_tests=2, collected_tests=3,
        skipped_tests=0, failed_test_ids=("tests/test_procurement_gold.py"
                                          "::test_procurement_gold_attention_items",),
        exit_code=1, output_sha256=None)
    base.update(overrides)
    return GoldCheckResult(**base)  # type: ignore[arg-type]  # 负向用例：故意喂异常形态


def test_unit_timeout_and_unknown_clearance_rejected() -> None:
    with pytest.raises(AssertionError, match="清场不确定"):
        _assert_rule_sensitivity(
            _fake_result(exit_code=None), uncertain=True,
            expected_failed_test="tests/test_procurement_gold.py"
                                 "::test_procurement_gold_attention_items")
    with pytest.raises(AssertionError, match="退出码缺失"):
        _assert_rule_sensitivity(
            _fake_result(exit_code=None), uncertain=False,
            expected_failed_test="tests/test_procurement_gold.py"
                                 "::test_procurement_gold_attention_items")


def test_unit_import_or_collection_errors_rejected() -> None:
    # 收集错误形态：exit 2 / 零收集 / 失败清单不含目标
    with pytest.raises(AssertionError, match="≠1"):
        _assert_rule_sensitivity(
            _fake_result(exit_code=2, collected_tests=0, failed_test_ids=()),
            uncertain=False,
            expected_failed_test="tests/test_procurement_gold.py"
                                 "::test_procurement_gold_attention_items")
    with pytest.raises(AssertionError, match="未出现在失败清单"):
        _assert_rule_sensitivity(
            _fake_result(exit_code=1, collected_tests=3, failed_test_ids=()),
            uncertain=False,
            expected_failed_test="tests/test_procurement_gold.py"
                                 "::test_procurement_gold_attention_items")


def test_unit_correct_failure_signature_accepted() -> None:
    _assert_rule_sensitivity(
        _fake_result(exit_code=1, collected_tests=3,
                     failed_test_ids=("tests/test_procurement_gold.py"
                                      "::test_procurement_gold_attention_items",)),
        uncertain=False,
        expected_failed_test="tests/test_procurement_gold.py"
                             "::test_procurement_gold_attention_items")
    # 参数化前缀形态（tisvc 矩阵）：test_gold_matrix_locked[<fixture>]
    _assert_rule_sensitivity(
        _fake_result(exit_code=1, collected_tests=5,
                     failed_test_ids=("tests/test_tisvc_gold.py"
                                      "::test_gold_matrix_locked[tisvc-most-2001]",)),
        uncertain=False,
        expected_failed_test="tests/test_tisvc_gold.py::test_gold_matrix_locked")


# —— 真实引擎单跑：证明损坏配置**可加载**且目标项判定**确实变化** ——

_ENGINE_RUN_TEMPLATE = """
import json, sys
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services import checklist
checklist.CONFIG_DIR = Path(sys.argv[1])
from app.services.checklist import load_checklist, run_checklist
load_checklist(sys.argv[3])  # 完整校验链：加载失败即非零退出（会被识别为环境错误）
text = Path(sys.argv[2]).read_text(encoding="utf-8")
result = run_checklist(text, sys.argv[3])
out = [{{"id": i["id"], "status": i["status"]}} for i in result["items"]]
Path(sys.argv[4]).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
"""


def _run_engine_once(tmp_path: Path, category: str, config_dir: Path,
                     fixture_path: Path) -> dict[str, str]:
    out = tmp_path / f"engine-{config_dir.name}.json"
    env = {key: os.environ[key] for key in
           ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
            "TEMP", "TMP", "APPDATA") if key in os.environ}
    env.update(PYTHONUTF8="1",
               STORE_DB_PATH=str(tmp_path / f"reviews-{config_dir.name}.sqlite"))
    script = _ENGINE_RUN_TEMPLATE.format(root=str(_ROOT))
    script_file = tmp_path / f"engine-{config_dir.name}.py"
    script_file.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(script_file), str(config_dir), str(fixture_path),
         category, str(out)], cwd=str(_ROOT), env=env,
        capture_output=True, timeout=60, check=False)
    assert proc.returncode == 0, (
        f"合成引擎单跑失败（损坏配置不可加载？）："
        f"{proc.stderr.decode('utf-8', errors='replace')[-400:]}")
    return {item["id"]: item["status"]
            for item in json.loads(out.read_text(encoding="utf-8"))}


@pytest.mark.skipif(os.name != "nt",
                    reason="非 Windows：金标入口走 legacy_subprocess，不证明"
                           "进程树清场——敏感性实证须 Windows Job 受控路径")
@pytest.mark.parametrize("category", sorted(_GOLD_ASSERTED_ITEMS))
def test_gold_gate_rejects_rule_breaking_candidate(category: str,
                                                   tmp_path: Path) -> None:
    item_id, expected_failed_test, fixture_rel, baseline_status = (
        _GOLD_ASSERTED_ITEMS[category])
    baseline = capture_rule_snapshot(category)
    # A 对照：基线（未改字节）→ 同一金标入口通过
    control = run_gold_checks(baseline, timeout_seconds=_TIMEOUT_SECONDS)
    assert control.passed is True, (
        f"{category} 基线对照未通过（门禁入口异常，A/B 无效）："
        f"exit={control.exit_code} passed={control.passed_tests}/"
        f"{control.collected_tests} skipped={control.skipped_tests}")
    assert control.candidate_sha256 == baseline.content_sha256
    assert control.process_control == "windows_job"  # 受控清场路径
    # B 负对照：破坏关键规则的字节 → 同一入口以「目标测试失败」形态拒绝
    broken_bytes = _broken_candidate_bytes(category, baseline.config_bytes,
                                           item_id)
    broken_sha = hashlib.sha256(broken_bytes).hexdigest()
    broken = RuleSnapshot(category, broken_bytes, broken_sha[:12])
    # 预核 ①（合成引擎单跑，独立进程——不污染父进程配置缓存）：
    #   a) 基线字节：目标项**在场**且判定==预期基线状态（夹具/读数前提核实）；
    #   b) 破坏字节：目标项**不在**判定清单（行为差异=关键项缺失；
    #      第三轮修正——移除型破坏的行为差异是「缺失」，非「状态翻转」）
    from app.services import checklist
    fixture_path = _ROOT / fixture_rel
    baseline_cfg = tmp_path / f"cfg-base-{category}"
    baseline_cfg.mkdir()
    for src in sorted(Path(checklist.CONFIG_DIR).glob("checklist_*.yaml")):
        (baseline_cfg / src.name).write_bytes(src.read_bytes())
    engine_base = _run_engine_once(tmp_path, category, baseline_cfg,
                                   fixture_path)
    assert item_id in engine_base, (
        f"{category}/{item_id} 不在基线判定中（读数前提失效）")
    assert engine_base[item_id] == baseline_status, (
        f"{category}/{item_id} 基线判定 {engine_base[item_id]} ≠ 预期 "
        f"{baseline_status}（关键项选取与套件断言不符，前提失效）")
    broken_cfg = tmp_path / f"cfg-broken-{category}"
    broken_cfg.mkdir()
    for src in sorted(Path(checklist.CONFIG_DIR).glob("checklist_*.yaml")):
        (broken_cfg / src.name).write_bytes(src.read_bytes())
    (broken_cfg / f"checklist_{category}.yaml").write_bytes(broken_bytes)
    engine_broken = _run_engine_once(tmp_path, category, broken_cfg,
                                     fixture_path)
    assert item_id not in engine_broken, (
        f"{category} 负候选未移除目标项 {item_id}（破坏未生效）——"
        "行为差异缺失，不得进入金标证据")
    # 预核 ②：金标入口真实运行（Windows Job 受控清场）
    # 预核 ②：金标入口真实运行（Windows Job 受控清场）
    result = run_gold_checks(broken, timeout_seconds=_TIMEOUT_SECONDS)
    assert result.process_control == "windows_job"
    assert rule_candidate_validation.process_control_uncertain() is False
    assert result.candidate_sha256 == broken_sha  # 同一路径绑定破坏后字节
    _assert_rule_sensitivity(
        result, expected_failed_test=expected_failed_test,
        uncertain=rule_candidate_validation.process_control_uncertain())
