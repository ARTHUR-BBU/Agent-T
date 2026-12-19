"""候选规则回归实验执行器测试（合成迷你套件 + 真实子进程，秒级）。

覆盖：正向真实链路（候选经隔离工作区副本进入实际被测路径；收集/
skip/xfail/xpass 如实区分）/失败如实记录/全跳过不通过/输入完整性
校验失败判不通过/参数与非 Windows 拒绝/超时不确定事件（Windows）。
**执行器零生产表写入**：本文件断言其只返回结果；不称完整发布回归。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
import yaml

from app.services import candidate_workspace as cw
from app.services import rule_candidate_validation as rcv
from app.services.rule_snapshot import RuleSnapshot, capture_rule_snapshot
from app.services.regression_process import ProcessTreeResult

_PROBE_ITEM_ID = "probe_injection"

# 迷你套件（正向）：真实经 checklist 服务读隔离副本里注入后的候选配置
# ——证明候选进入实际被测路径。现行策略（4c7c9e0，独立审核裁定）：
# skip/xfail 一律拒绝——正向套件**不得含 skip**（skip 拒绝行为由
# test_executor_all_skipped_never_passes 钉死）
_MINI_SUITE_POSITIVE = '''
def test_candidate_reached_engine():
    from app.services.checklist import load_checklist
    ids = {item["id"] for item in load_checklist("procurement")["items"]}
    assert "probe_injection" in ids


def test_plain_pass():
    assert True
'''

_MINI_SUITE_FAILING = '''
def test_candidate_should_not_be_present():
    from app.services.checklist import load_checklist
    ids = {item["id"] for item in load_checklist("procurement")["items"]}
    assert "probe_injection" not in ids
'''

_MINI_SUITE_ALL_SKIPPED = '''
def test_skip_one():
    import pytest
    pytest.skip("全跳过样例一")


def test_skip_two():
    import pytest
    pytest.skip("全跳过样例二")
'''

_MINI_SUITE_XFAIL_XPASS = '''
import pytest


def test_plain_pass():
    assert True


@pytest.mark.xfail
def test_expected_fail():
    assert False


@pytest.mark.xfail
def test_unexpected_pass():
    assert True
'''


def _candidate_snapshot() -> RuleSnapshot:
    baseline = capture_rule_snapshot("procurement").config_bytes
    cfg = yaml.safe_load(baseline.decode("utf-8"))
    segments = (cfg.get("scorecard") or {}).get("segments") or []
    segment = str((cfg.get("items") or [{}])[0].get("segment")
                  or (segments[0].get("key") if segments else ""))
    assert segment, "基线配置缺少可用评分分段"
    cfg["items"].append({
        "id": _PROBE_ITEM_ID, "name": "注入探针", "description": "执行器注入验证",
        "class": "existence", "segment": segment,
        "rules": {"pass": [{"pattern": "交付"}]},
    })
    content = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=True).encode("utf-8")
    return RuleSnapshot("procurement", content, hashlib.sha256(content).hexdigest()[:12])


def _item_ids(cfg: dict) -> dict[str, str]:
    """配置 → 检查项 id 索引（基线/候选绑定对照用）。"""
    return {item["id"]: str(item.get("segment", "")) for item in cfg.get("items", [])}


def _use_mini_suite(monkeypatch, tmp_path: Path, source: str) -> Path:
    suite_dir = tmp_path / "mini-suite"
    suite_dir.mkdir()
    (suite_dir / "test_mini.py").write_text(source, encoding="utf-8")
    monkeypatch.setattr(rcv, "_FULL_REGRESSION_TARGETS", (str(suite_dir),))
    return suite_dir


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_runs_real_child_records_honestly(tmp_path, monkeypatch):
    """正向：真实子进程在隔离工作区副本内运行（cwd/sys.path/CONFIG_DIR
    均指向副本），候选进入实际被测路径；全绿套件如实通过（现行策略
    4c7c9e0：套件含 skip/xfail 即不通过，本正向套件不含 skip）；输入完
    整性校验通过；零生产表写入（执行器只返回结果）。期望已与现行策略
    同步（旧期望含 skip 后仍通过，与 4c7c9e0 冲突——复核修正）。"""
    _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_POSITIVE)
    result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
    assert result.passed is True, f"应通过，实际不通过原因：{result.not_passed_reasons}"
    assert result.not_passed_reasons == ()
    assert result.exit_code == 0
    assert result.collected_tests == 2
    assert result.passed_tests == 2
    assert result.skipped_tests == 0
    assert result.xfail_tests == 0 and result.xpass_tests == 0
    assert result.skipped_test_ids == ()
    assert result.skipped_or_xfail_nodeids == ()
    assert result.failed_test_ids == ()
    assert result.injection_verified is True
    assert result.injected_candidate_sha256 == result.candidate_sha256
    assert result.probe_differs is True
    assert result.input_integrity_checked is True and result.input_integrity_ok is True
    assert result.config_manifest_sha256 == result.config_manifest_after
    assert result.timed_out is False and result.interrupted_descendants is False
    assert result.run_state == "completed"
    assert "不构成完整发布回归" in result.scope
    assert "不产出发布凭据" in result.scope
    assert result.excluded == rcv._FULL_REGRESSION_EXCLUDED


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_records_failures_without_passing(tmp_path, monkeypatch):
    """失败如实记录：候选在场时必失败的迷你套件 → 不通过原因逐条列明，
    不伪造通过。"""
    _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_FAILING)
    result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
    assert result.passed is False
    assert "exit_code_nonzero" in result.not_passed_reasons
    assert "tests_failed_or_unreported" in result.not_passed_reasons
    assert result.failed_test_ids, "失败用例 id 未记录"
    assert result.collected_tests == 1 and result.passed_tests == 0


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_all_skipped_never_passes(tmp_path, monkeypatch):
    """双审修正：全跳过/无通过一律不 passed（all_skipped_no_passing_tests）；
    现行策略（4c7c9e0）：skip 未获批（批准通道不存在）→ unapproved_skip
    拒绝，跳过项 id 仍如实入账（不静默丢弃）。"""
    _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_ALL_SKIPPED)
    result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
    assert result.passed is False
    assert "all_skipped_no_passing_tests" in result.not_passed_reasons
    assert "unapproved_skip" in result.not_passed_reasons
    assert result.collected_tests == 2
    assert result.skipped_tests == 2 and result.passed_tests == 0
    assert result.skipped_test_ids, "跳过项 id 必须如实入账"
    assert result.skipped_or_xfail_nodeids, "skipped/xfail 明细必须入档"


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_distinguishes_xfail_and_xpass(tmp_path, monkeypatch):
    """双审修正：skip/xfail/xpass 分别计数——xfail 失败与 xpass 意外通过
    各自如实入账，不混入 plain skip。"""
    _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_XFAIL_XPASS)
    result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
    assert result.collected_tests == 3
    assert result.passed_tests == 1
    assert result.xfail_tests == 1
    assert result.xpass_tests == 1
    assert result.skipped_tests == 0
    assert any("::xfail" in item for item in result.skipped_test_ids)
    assert any("::xpass" in item for item in result.skipped_test_ids)


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_flags_input_integrity_drift(tmp_path, monkeypatch):
    """运行期输入完整性校验失败（副本/源码漂移）→ 如实判不通过。"""
    _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_POSITIVE)

    def fake_verify_integrity(self):
        raise RuntimeError("回归输入在执行期间发生变化")

    monkeypatch.setattr(cw.CandidateWorkspace, "verify_integrity", fake_verify_integrity)
    result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
    assert result.passed is False
    assert "input_manifest_changed" in result.not_passed_reasons
    assert result.input_integrity_checked is True
    assert result.input_integrity_ok is False


def test_executor_rejects_invalid_timeout():
    """时限边界（2026-11-24 校准 7200→16000）：上界外 16001 拒绝。"""
    for bad in (0, 59, 16001, True):
        with pytest.raises(ValueError):
            rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=bad)
    # 故意传 str 验证运行期拒绝（静态类型豁免：类型错误即本用例标的）
    with pytest.raises(ValueError):
        rcv.run_full_regression(_candidate_snapshot(),
                                timeout_seconds="120")  # type: ignore[arg-type]


def test_executor_accepts_calibrated_timeout_upper_bounds(tmp_path, monkeypatch):
    """上界接受（2026-11-24 校准依据：执行器忠实彩排全量 2314 项空载实测
    10183s，7200 上限下只跑到 66%——按 1.5 倍余量校准为 16000）：7200 与
    16000 均须**通过参数校验**。校验次序=timeout→品类→平台拒绝，故用合法
    快照+清空配置目录触发"品类不存在"错误、以错误消息区分「参数已放行」
    ——不触执行器主体，平台无关安全（旧上限 7200 仍是合法值，一并保留）。"""
    from app.services import checklist
    candidate = _candidate_snapshot()  # 先从真实配置目录建合法快照
    monkeypatch.setattr(checklist, "CONFIG_DIR", tmp_path)  # 再清空→品类不存在
    for good in (7200, 16000):
        with pytest.raises(ValueError, match="没有已存在的规则配置"):
            rcv.run_full_regression(candidate, timeout_seconds=good)


def test_bounded_config_manifest_resource_limits(tmp_path):
    """执行器专用有界指纹（与金标 _config_manifest 语义隔离）：单大文件
    /累计超量/文件数超限/非普通文件一律拒绝且流式有界（不整体入内存）。"""
    # 单大文件：声明大小即超限（read 之前拒绝——先验大小再流式读）
    big = tmp_path / "cfg-a"
    big.mkdir()
    (big / "checklist_big.yaml").write_bytes(b"x" * 2048)
    with pytest.raises(RuntimeError, match="大小超限"):
        rcv._bounded_config_manifest(big, max_files=8, max_bytes=1024)
    # 累计超量：多个小文件合计超限
    acc = tmp_path / "cfg-b"
    acc.mkdir()
    for index in range(3):
        (acc / f"checklist_{index}.yaml").write_bytes(b"y" * 600)
    with pytest.raises(RuntimeError, match="大小超限"):
        rcv._bounded_config_manifest(acc, max_files=8, max_bytes=1024)
    # 文件数超限
    cnt = tmp_path / "cfg-c"
    cnt.mkdir()
    for index in range(5):
        (cnt / f"checklist_{index}.yaml").write_text("ok", encoding="utf-8")
    with pytest.raises(RuntimeError, match="数量超限"):
        rcv._bounded_config_manifest(cnt, max_files=2, max_bytes=1024)
    # 非普通文件：与 checklist_*.yaml 同名的目录被拒
    weird = tmp_path / "cfg-d"
    weird.mkdir()
    (weird / "checklist_dir.yaml").mkdir()
    (weird / "checklist_ok.yaml").write_text("ok", encoding="utf-8")
    with pytest.raises(RuntimeError, match="非普通文件"):
        rcv._bounded_config_manifest(weird, max_files=8, max_bytes=1024)
    # 正常小目录给出稳定指纹
    small = tmp_path / "cfg-e"
    small.mkdir()
    (small / "checklist_ok.yaml").write_text("ok", encoding="utf-8")
    digest_one = rcv._bounded_config_manifest(small, max_files=8, max_bytes=1024)
    digest_two = rcv._bounded_config_manifest(small, max_files=8, max_bytes=1024)
    assert digest_one == digest_two and len(digest_one) == 64


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_post_run_oversize_rejected(tmp_path, monkeypatch):
    """运行后副本被塞超量 YAML → 有界指纹拒绝并如实入原因
    （config_read_resource_limit），不通过。独立用例：不涉及符号链接
    权限，平台差异不会掩盖大文件校验。"""
    suite_dir = _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_POSITIVE)
    tamper_done = tmp_path / "tamper-done.signal"

    def tampering_run_process_tree(command, *, cwd, env, timeout_seconds):
        # 模拟子进程运行期间/结束时向副本配置塞单大文件（>8MB 上限）
        config_dir = Path(command[2])
        (config_dir / "checklist_huge.yaml").write_bytes(b"z" * (9 * 1024 * 1024))
        tamper_done.write_text("done", encoding="utf-8")
        # 合法 meta/result（模拟通过运行）——判定仍须被资源拒收拦下
        Path(command[4]).write_text('{"probe_differs": true}', encoding="utf-8")
        Path(command[5]).write_text(
            '{"collected": 3, "outcomes": {"a::t1": "passed", "a::t2": "passed", '
            '"a::t3": "skipped"}}', encoding="utf-8")
        return ProcessTreeResult(exit_code=0, timed_out=False,
                                 interrupted_descendants=False)

    monkeypatch.setattr(rcv, "run_process_tree", tampering_run_process_tree)
    try:
        result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
        assert result.passed is False
        assert "config_read_resource_limit" in result.not_passed_reasons
        assert result.config_manifest_after == ""
        assert tamper_done.exists()
    finally:
        rcv._PROCESS_CONTROL_UNCERTAIN.clear()
    assert suite_dir.exists()


@pytest.mark.skipif(os.name != "nt", reason="执行器进程树控制为 Windows 专用")
def test_executor_post_run_symlink_rejected(tmp_path, monkeypatch):
    """运行后副本被塞符号链接 → 有界指纹拒绝并如实入同一原因；链接
    权限缺失时**仅本用例**如实 skip，不影响超量用例。"""
    suite_dir = _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_POSITIVE)

    def tampering_run_process_tree(command, *, cwd, env, timeout_seconds):
        config_dir = Path(command[2])
        try:
            os.symlink((config_dir / "checklist_procurement.yaml"),
                       config_dir / "checklist_a_link.yaml")
        except OSError:
            pytest.skip("当前环境无符号链接权限，链接变体未验证")
        Path(command[4]).write_text('{"probe_differs": true}', encoding="utf-8")
        Path(command[5]).write_text(
            '{"collected": 3, "outcomes": {"a::t1": "passed"}}', encoding="utf-8")
        return ProcessTreeResult(exit_code=0, timed_out=False,
                                 interrupted_descendants=False)

    monkeypatch.setattr(rcv, "run_process_tree", tampering_run_process_tree)
    try:
        result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
        assert result.passed is False
        assert "config_read_resource_limit" in result.not_passed_reasons
        assert result.config_manifest_after == ""
    finally:
        rcv._PROCESS_CONTROL_UNCERTAIN.clear()
    assert suite_dir.exists()


@pytest.mark.skipif(os.name == "nt", reason="仅在非 Windows 验证明确拒绝")
def test_executor_rejects_non_windows(monkeypatch, tmp_path):
    """双审修正：实验执行器非 Windows 明确拒绝（清场语义未实现）。"""
    if os.name != "nt":
        with pytest.raises(RuntimeError, match="仅支持 Windows"):
            rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)


@pytest.mark.skipif(os.name != "nt", reason="进程树控制为 Windows 专用")
def test_executor_timeout_sets_uncertain_and_records(tmp_path, monkeypatch):
    """超时/清场异常：不确定事件置位（后续调用 fail-closed）；**脏路径
    不读取** result/meta（预写合法内容也不读——直接构造非通过结果）；
    基线指向受控快照而非真实工作树；不核验完整性、不删除可能仍在使用
    的副本（cleanup_safe 保留现场）；finally 恢复事件不污染其他测试。"""
    suite_dir = _use_mini_suite(monkeypatch, tmp_path, _MINI_SUITE_POSITIVE)
    repo_root = Path(__file__).resolve().parents[1]
    candidate_digest = hashlib.sha256(_candidate_snapshot().config_bytes).hexdigest()

    def fake_run_process_tree(command, *, cwd, env, timeout_seconds):
        # cwd 必须是工作区副本而非原仓库；基线必须是受控快照（含基线
        # 配置、不在真实工作树内、且是**写入候选之前**的工作区配置——
        # 不含探针检查项，与副本内已注入配置形成严格绑定对照）
        assert Path(cwd) != repo_root, "子进程 cwd 必须是工作区副本而非原仓库"
        baseline_dir = Path(command[3])
        assert repo_root not in baseline_dir.parents, "基线对照不得指向真实工作树"
        assert (baseline_dir / "checklist_procurement.yaml").is_file()
        baseline_ids = _item_ids(yaml.safe_load(
            (baseline_dir / "checklist_procurement.yaml").read_text(encoding="utf-8")))
        assert _PROBE_ITEM_ID not in baseline_ids, "基线快照混入了候选字节"
        workspace_ids = _item_ids(yaml.safe_load(
            (Path(cwd) / "config" / "checklist_procurement.yaml").read_text(encoding="utf-8")))
        assert _PROBE_ITEM_ID in workspace_ids, "工作区副本应已注入候选"
        assert baseline_ids.keys() | {_PROBE_ITEM_ID} == workspace_ids.keys(), \
            "基线快照与工作区配置不是同一输入快照的绑定关系"
        # 预写合法的 meta/result：超时路径必须不读取（否则收集数/注入
        # 校验会"凭空"出现——以此直接证明脏路径守卫生效）
        Path(command[4]).write_text(
            '{"injected_candidate_sha256": ' + f'"{candidate_digest}"' + "}",
            encoding="utf-8")
        Path(command[5]).write_text(
            '{"collected": 9, "outcomes": {"a::t1": "passed", "a::t2": "passed"}}',
            encoding="utf-8")
        return ProcessTreeResult(exit_code=None, timed_out=True,
                                 interrupted_descendants=False)

    monkeypatch.setattr(rcv, "run_process_tree", fake_run_process_tree)
    try:
        result = rcv.run_full_regression(_candidate_snapshot(), timeout_seconds=300)
        assert result.passed is False
        assert result.run_state == "incomplete_preserved"
        assert "timed_out" in result.not_passed_reasons
        assert "exit_code_unknown" in result.not_passed_reasons
        # 脏路径守卫：预写的 meta/result 未被读取（否则以下不成立）
        assert "candidate_injection_unverified" in result.not_passed_reasons
        assert result.collected_tests == 0
        assert result.config_manifest_after == ""
        assert result.input_integrity_checked is False
        assert rcv.process_control_uncertain() is True
    finally:
        rcv._PROCESS_CONTROL_UNCERTAIN.clear()
    assert rcv.process_control_uncertain() is False
    assert suite_dir.exists()
