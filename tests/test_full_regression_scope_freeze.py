# -*- coding: utf-8 -*-
"""M1 范围冻结与跳过理由校验专项（真实子进程 + 合成迷你仓）。

覆盖（boss 指令）：正式回归范围冻结锚（scope_version/scope_sha256，
审计可重算）+ 未经批准 skip/xfail 逐条校验（服务端冻结清单，不信任
调用方输入）——部分未批准 skip 不得使实验通过；已批准（精确 nodeid）
才中性化；错 id 仍拒；xpass 视为通过不要求批准。

边界如实：``_APPROVED_SKIPS`` 默认空 = 任何 skip/xfail 均不通过（批准
流程/工具不存在，如实）；既有 all_skipped/failed 判定不放宽；本专项
不写正式成绩表、不产发布凭据；真实子进程仅运行合成 mini 测试，不接
真实模型/合同；非 Windows 平台执行器明确拒绝（沿既有口径）。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from app.services import checklist, rule_candidate_validation, rule_release
from app.services.rule_candidate_validation import (
    _FULL_REGRESSION_SCOPE_VERSION,
    FullRegressionResult,
    _unapproved_skip_reasons,
    full_regression_scope_digest,
    run_full_regression,
)
from app.services.rule_snapshot import RuleSnapshot

_ROOT = Path(__file__).resolve().parents[1]
_MINI_TARGET = "tests/test_mini.py"


@pytest.fixture
def mini_root_env(tmp_path, monkeypatch):
    """迷你合成仓（真实 app/config 拷贝 + 一过一跳两个合成测试）；
    执行器 _ROOT/范围/CONFIG_DIR 指向迷你仓——真实子进程链路。"""
    root = tmp_path / "mini-root"
    (root / "tests").mkdir(parents=True)
    shutil.copytree(_ROOT / "app", root / "app",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(_ROOT / "config", root / "config",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc",
                                                  ".env", ".env.*"))
    (root / "tests" / "test_mini.py").write_text(
        "import pytest\n\n\ndef test_ok():\n    assert True\n\n\n"
        "@pytest.mark.skip(reason='demo-skip')\n"
        "def test_skip_me():\n    assert True\n", encoding="utf-8")
    (root / "tests" / "conftest.py").write_text("", encoding="utf-8")
    (root / "tests" / "helpers.py").write_text("", encoding="utf-8")
    fixtures_dir = root / "fixtures"
    fixtures_dir.mkdir()
    (fixtures_dir / "procurement_sample.txt").write_text(
        "合成采购样例文本（仅满足清单读取）\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "mini-root"\nversion = "0.0.0"\n', encoding="utf-8")
    monkeypatch.setattr(rule_candidate_validation, "_ROOT", root)
    monkeypatch.setattr(rule_candidate_validation,
                        "_FULL_REGRESSION_TARGETS", (_MINI_TARGET,))
    monkeypatch.setattr(rule_candidate_validation,
                        "_FULL_REGRESSION_EXCLUDED", ())
    monkeypatch.setattr(checklist, "CONFIG_DIR", root / "config")
    monkeypatch.setattr(rule_release, "_ROOT", root)
    # 冻结跳过清单已按独立审核裁定移除：skipped/xfail 一律拒绝（保守
    # 首版，批准白名单不被信任）
    import hashlib

    config_bytes = (root / "config" / "checklist_procurement.yaml").read_bytes()
    snapshot = RuleSnapshot("procurement", config_bytes,
                            hashlib.sha256(config_bytes).hexdigest()[:12])
    return {"root": root, "snapshot": snapshot}


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_unapproved_skip_fails_real_subprocess(mini_root_env):
    """未经批准 skip：部分跳过（1 过 1 跳）不得使实验通过——
    unapproved_skip 入原因、skipped_test_ids 留痕。"""
    result = run_full_regression(mini_root_env["snapshot"], timeout_seconds=120)
    assert result.run_state == "completed"
    assert result.passed is False, "未经批准 skip 不得使实验通过"
    assert "unapproved_skip" in result.not_passed_reasons
    assert result.skipped_tests == 1
    assert any("test_skip_me" in nodeid for nodeid in result.skipped_test_ids)


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_skip_approval_allowlist_not_trusted(mini_root_env):
    """保守首版（独立审核裁定）：**一律拒绝所有 skipped/xfail**——即便
    曾有同 nodeid 的「批准」登记也不放行（逐项实际原因的记录与精确
    比对未实现，挂账；白名单常量已按裁定移除、不被信任）。"""
    result = run_full_regression(mini_root_env["snapshot"], timeout_seconds=120)
    assert result.passed is False, "批准白名单不被信任：skip 一律拒绝"
    assert "unapproved_skip" in result.not_passed_reasons


def test_unapproved_skip_reasons_pure_function():
    """纯函数直测：**一律拒绝所有 skipped/xfail**（保守首版，无白名
    单）；xpass 视为通过不入列。"""
    outcome = {"a::t1": "passed", "a::t2": "skipped", "a::t3": "xfail",
               "a::t4": "xpass"}
    assert _unapproved_skip_reasons(outcome) == ("a::t2", "a::t3"), (
        "保守首版：所有 skipped/xfail 一律拒绝；xpass 不入列")
    assert _unapproved_skip_reasons({"a::t1": "passed"}) == ()


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_scope_path_identifier_stable_and_bound(mini_root_env):
    """范围**路径标识**（如实口径，非完整冻结）：标识摘要对同路径稳定、
    对不同路径不同；报告落档的 scope_version/scope_sha256 可由报告内
    targets/excluded 重算比对。不证明收集到的测试集合完整（完整 nodeid
    全量冻结挂账）。"""
    digest = full_regression_scope_digest(("tests/test_mini.py",), ())
    assert digest == full_regression_scope_digest(("tests/test_mini.py",), ())
    assert digest != full_regression_scope_digest(("tests",), ())
    assert digest != full_regression_scope_digest((), ())
    result: FullRegressionResult = run_full_regression(
        mini_root_env["snapshot"], timeout_seconds=120)
    assert result.scope_version == _FULL_REGRESSION_SCOPE_VERSION
    assert result.scope_sha256 == full_regression_scope_digest(
        result.targets, result.excluded), (
        "报告 scope_sha256 必须可由报告内范围重算比对（路径标识锚定）")
    assert result.scope_sha256 != ""


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_collected_scope_digest_covers_full_set_beyond_cap(mini_root_env):
    """明细仅前 50 项，但**已收集全集合摘要**覆盖截断之外：60 个未批
    准 skip + 1 个通过 → skipped_tests=60、skipped_test_ids 截为 50、
    collected_scope_sha256 非空且随集合变化（全集合锚定，不因截断丢失
    审计能力）。"""
    tests = ["def test_ok():\n    assert True\n\n\n"]
    tests += [f"@pytest.mark.skip(reason='demo-skip-{i}')\n"
              f"def test_skip_{i}():\n    assert True\n\n\n"
              for i in range(60)]
    target = mini_root_env["root"] / "tests" / "test_mini.py"
    target.write_text("import pytest\n\n\n" + "".join(tests), encoding="utf-8")
    result = run_full_regression(mini_root_env["snapshot"], timeout_seconds=180)
    assert result.passed is False
    assert "unapproved_skip" in result.not_passed_reasons
    assert result.collected_tests == 61
    assert result.skipped_tests == 60
    assert len(result.skipped_test_ids) == 50, "明细按上限截断（既有口径）"
    assert result.collected_scope_sha256, "全集合摘要必须非空（截断之外的审计锚）"
    before = result.collected_scope_sha256
    target.write_text("import pytest\n\n\ndef test_ok():\n    assert True\n",
                      encoding="utf-8")
    result2 = run_full_regression(mini_root_env["snapshot"], timeout_seconds=120)
    assert result2.collected_scope_sha256 != before, (
        "集合变化必须反映在全集合摘要中（1 项也检得出，非仅路径标识）")
