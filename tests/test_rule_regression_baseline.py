# -*- coding: utf-8 -*-
"""M1 nodeid 清单基线比对组件专项（实验组件）。

覆盖 boss 指令：服务端**实验对照清单**（HTTP/调用方输入不能提供基线
——冻结入口是服务端维护函数；来源审批未实现，不得称可信正式基线）+
纯比较（缺失/新增/重复/skips 类别）+ 实验接线（无基线拒绝开始；缺失/
新增/重复/基线中途删除或被覆盖 → abandoned 持久阻断；匹配 →
completed 并完整落档可审计；skip/xfail 拒绝点保持在执行器——
completed+passed=False，不升级为持久阻断）。

独立审核修复回归：①expired/abandoned 收口零收集证据；②大套件任务行
只存摘要+计数（完整列表独立落档，64KB 有界）；③两表严格结构校验+追
加防篡改触发器+迁移保留数据（迁移用例见 test_account_review_migration
）；④开始绑定基线摘要+结束复核（中途覆盖再冻结拒绝）。

边界如实：冻结/审批流程本身挂账（测试直连冻结=维护性写入的合成代
理，不证明生产审批存在）；比对是执行器报告一致性口径（不证明运行
中途文件未被改动，ABA 沿上线边界）；不写正式成绩表、不接发布。
"""
from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import time
from contextlib import closing

import pytest

from app.services import rule_regression_baseline
from app.services import rule_regression_experiment
from app.services.rule_candidate_validation import (
    _read_structured_outcomes,
    full_regression_scope_digest,
    run_full_regression,
)
from tests import test_full_regression_scope_freeze as _freeze_mod
from tests import test_rule_regression_experiment as _experiment_mod
from tests.test_rule_regression_experiment import (
    _FAKE_NODEIDS,
    _fake_result,
    _job,
    _regression_rows,
)


# —— 跨模块夹具复用（本地包装：pytest 模块级夹具不跨文件可见；经
# __wrapped__ 直调源模块夹具工厂，签名同源）——

@pytest.fixture
def experiment_env_fixture(tmp_path, monkeypatch):
    factory = getattr(_experiment_mod.experiment_env, "__wrapped__",
                      _experiment_mod.experiment_env)
    return factory(tmp_path, monkeypatch)


@pytest.fixture
def mini_root_env_fixture(tmp_path, monkeypatch):
    factory = getattr(_freeze_mod.mini_root_env, "__wrapped__",
                      _freeze_mod.mini_root_env)
    return factory(tmp_path, monkeypatch)


# —— 纯比较函数 ——

def test_compare_nodeids_pure_categories():
    diff = rule_regression_baseline.compare_nodeids(
        ("a::t1", "a::t2", "a::t3"), ("a::t1", "a::t2", "a::t4"),
        duplicate_nodeids=("a::t2",), skipped_nodeids=("a::t1",))
    assert diff["missing"] == ("a::t3",), "冻结有实跑无=缺失"
    assert diff["extra"] == ("a::t4",), "实跑有冻结无=新增"
    assert diff["duplicates"] == ("a::t2",), "重复上报如实报告"
    assert diff["skips"] == ("a::t1",), "skips 类别如实报告"
    assert not rule_regression_baseline.comparison_ok(diff)
    ok = rule_regression_baseline.compare_nodeids(
        ("a::t1",), ("a::t1",), duplicate_nodeids=(),
        skipped_nodeids=("a::t1",))
    assert rule_regression_baseline.comparison_ok(ok), (
        "skip/xfail 拒绝点在执行器，不计入集合级判定（保持重试语义）")
    empty = rule_regression_baseline.compare_nodeids(None, None)
    assert empty == {"missing": (), "extra": (), "duplicates": (),
                     "skips": ()}


# —— 冻结存储：摘要、读取、拒绝、损坏 fail-closed ——

def test_freeze_get_roundtrip_and_rejections(experiment_env_fixture):
    env = experiment_env_fixture
    scope = full_regression_scope_digest(("tests",), ())
    with closing(env["accounts"]._connect()) as conn, conn:
        rule_regression_baseline.ensure_tables(conn)
        digest = rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="1" * 64,
            candidate_sha256="d" * 64,
            nodeids=["b::t", "a::t", "a::t"], frozen_by="maintenance")
        assert digest == rule_regression_baseline.nodeids_digest(
            ["a::t", "b::t"]), "摘要=排序去重列表的 sha256"
        got = rule_regression_baseline.get_expected_nodeids(
            conn, scope, "1" * 64, "d" * 64)
        assert got == ("a::t", "b::t"), "读取返回排序去重清单"
        # 候选键控：错候选查得 None（不共用基线）；另一候选独立冻结
        assert rule_regression_baseline.get_expected_nodeids(
            conn, scope, "1" * 64, "e" * 64) is None, "错候选不共用基线"
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="1" * 64,
            candidate_sha256="e" * 64, nodeids=["c::t"],
            frozen_by="maintenance")
        assert rule_regression_baseline.get_expected_nodeids(
            conn, scope, "1" * 64, "e" * 64) == ("c::t",), "另一候选独立行"
        assert rule_regression_baseline.get_expected_nodeids(
            conn, scope, "1" * 64, "d" * 64) == ("a::t", "b::t"), (
            "原候选基线不受另一候选影响")
        # 空清单拒绝冻结（冻结「什么都不跑」无意义）
        with pytest.raises(ValueError):
            rule_regression_baseline.freeze_expected_nodeids(
                conn, scope_sha256=scope, input_manifest_sha256="2" * 64,
                candidate_sha256="d" * 64, nodeids=[], frozen_by="maintenance")
        # 非法范围键/候选摘要拒绝
        with pytest.raises(ValueError):
            rule_regression_baseline.freeze_expected_nodeids(
                conn, scope_sha256="short", input_manifest_sha256="2" * 64,
                candidate_sha256="d" * 64, nodeids=["a::t"],
                frozen_by="maintenance")
        with pytest.raises(ValueError):
            rule_regression_baseline.freeze_expected_nodeids(
                conn, scope_sha256=scope, input_manifest_sha256="2" * 64,
                candidate_sha256="tooshort", nodeids=["a::t"],
                frozen_by="maintenance")


def test_corrupt_baseline_fails_closed(experiment_env_fixture):
    """**摘要未同步改写**的直改（改 nodeids_json 不改摘要）在读取时检
    出：fail-closed 抛错，不静默当缺失（缺失=未冻结，损坏=库被改动）。
    **检出能力边界（独立审核更正，如实）**：可同时改写内容与摘要（并
    卸触发器）的恶意改库**不能**被摘要检出——摘要只防偶然损坏/误操作
    ；防恶意改库需库外锚定，挂账。运行时直改 UPDATE 被防篡改触发器拒
    绝（见触发器用例）。"""
    env = experiment_env_fixture
    scope = full_regression_scope_digest(("tests",), ())
    with closing(env["accounts"]._connect()) as conn, conn:
        rule_regression_baseline.ensure_tables(conn)
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="3" * 64,
            candidate_sha256="d" * 64, nodeids=["a::t"], frozen_by="maintenance")
        # 未同步摘要的直改形态（检出上限=摘要未被同步改写；可同步改
        # 摘要的恶意改库不在检出范围，如实挂账外部锚定）
        conn.execute("DROP TRIGGER rule_regression_baseline_no_update")
        conn.execute(
            "UPDATE rule_regression_scope_baseline SET nodeids_json=? "
            "WHERE input_manifest_sha256=?",
            (json.dumps(["a::t", "b::t"]), "3" * 64))
    with closing(env["accounts"]._connect()) as conn:
        with pytest.raises(RuntimeError, match="冻结清单损坏"):
            rule_regression_baseline.get_expected_nodeids(
                conn, scope, "3" * 64, "d" * 64)
        missing = rule_regression_baseline.get_expected_nodeids(
            conn, scope, "4" * 64, "d" * 64)
    assert missing is None, "未冻结=缺失（None），与损坏严格区分"


# —— 实验接线：开始门（无基线拒绝） ——

def test_experiment_refuses_without_frozen_baseline(experiment_env_fixture,
                                                    monkeypatch):
    """开始完整指纹无冻结基线 → 实验拒绝：任务行零产生、无阻断泄露
    （fail-closed；冻结/审批流程挂账——组件不得在无基线时放行）。"""
    env = experiment_env_fixture
    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        lambda: "e" * 64)
    with pytest.raises(RuntimeError, match="范围基线未冻结"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    assert _regression_rows(env) == []


# —— 实验接线：完成落档可审计 ——

def test_completed_records_collected_nodeids_auditable(experiment_env_fixture,
                                                       monkeypatch):
    """匹配冻结基线 → completed；完整收集集合追加落档：审计者脱离服
    务仅凭落档行即可重算摘要、经成绩标识回联任务行（报告一致性口径）。
    """
    env = experiment_env_fixture
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds:
                        _fake_result(env["digest"], passed=True))
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed"
    scope = full_regression_scope_digest(("tests",), ())
    with closing(env["accounts"]._connect()) as conn:
        rows = conn.execute(
            "SELECT result_id, nodeids_json, nodeids_sha256, scope_sha256 "
            "FROM rule_regression_collected_nodeids").fetchall()
    assert len(rows) == 1, "一次成绩至多一份完整集合落档"
    record = rows[0]
    assert json.loads(record["nodeids_json"]) == sorted(_FAKE_NODEIDS)
    assert record["nodeids_sha256"] == rule_regression_baseline.nodeids_digest(
        sorted(_FAKE_NODEIDS)), "落档摘要可由清单重算比对"
    assert record["scope_sha256"] == scope
    job = _job(env, outcome["job_id"])
    assert job is not None and job["result_id"] == record["result_id"], (
        "落档行以成绩标识关联任务行（可审计）")


# —— 实验接线：缺失/新增/重复/中途删基线 → abandoned 持久阻断 ——

def _run_and_expect_abandon(env, monkeypatch, result):
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds: result)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    assert rows[0]["disposition"] is None  # 提交不是处置


def test_extra_nodeid_abandons(experiment_env_fixture, monkeypatch):
    """实跑集合多出冻结清单之外的 nodeid（新增）→ 不得标记成功 →
    abandoned 持久阻断。"""
    env = experiment_env_fixture
    result = dataclasses.replace(
        _fake_result(env["digest"], passed=True),
        collected_nodeids=_FAKE_NODEIDS + ("tests::extra-case",))
    _run_and_expect_abandon(env, monkeypatch, result)


def test_missing_nodeid_abandons(experiment_env_fixture, monkeypatch):
    """实跑集合缺冻结清单内的 nodeid（缺失——目录收缩到更少用例的形
    态，路径标识检不出、清单比对检得出）→ abandoned 持久阻断。"""
    env = experiment_env_fixture
    result = dataclasses.replace(
        _fake_result(env["digest"], passed=True),
        collected_nodeids=())
    _run_and_expect_abandon(env, monkeypatch, result)


def test_duplicate_nodeids_report_abandons(experiment_env_fixture, monkeypatch):
    """执行器报告重复上报 → 不得标记成功 → abandoned 持久阻断。"""
    env = experiment_env_fixture
    result = dataclasses.replace(
        _fake_result(env["digest"], passed=True),
        duplicate_nodeids=(_FAKE_NODEIDS[0],))
    _run_and_expect_abandon(env, monkeypatch, result)


def test_baseline_deleted_midrun_abandons(experiment_env_fixture, monkeypatch):
    """冻结基线在运行期间被**离线**删除（卸触发器后直删的运维改动形
    态；运行时 DELETE 被防篡改触发器拒绝）→ 结束比对不可行 → 不得标
    记成功 → abandoned 持久阻断（fail-closed）。"""
    env = experiment_env_fixture

    def deleting_executor(snapshot, *, timeout_seconds):
        with closing(env["accounts"]._connect()) as conn, conn:
            conn.execute("DROP TRIGGER rule_regression_baseline_no_delete")
            conn.execute("DELETE FROM rule_regression_scope_baseline")
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        deleting_executor)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"


def test_skip_keeps_executor_rejection_semantics(experiment_env_fixture, monkeypatch):
    """skip/xfail 的拒绝点保持在执行器（上一块验收语义）：completed +
    passed=False（unapproved_skip 入原因）——保持重试路径，不升级为
    持久阻断；该项 nodeid 仍在冻结清单内（集合级完整，结果级未通过）。
    """
    env = experiment_env_fixture
    result = dataclasses.replace(
        _fake_result(env["digest"], passed=False, exit_code=0,
                     reasons=("unapproved_skip",)),
        skipped_or_xfail_nodeids=(_FAKE_NODEIDS[0],))
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds: result)
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed"
    assert outcome["passed"] is False
    assert "unapproved_skip" in outcome["not_passed_reasons"]
    job = _job(env, outcome["job_id"])
    assert job is not None and job["status"] == "completed"


# —— 独立审核剩余 64KB 边界：展示明细字节有界 ——

def test_bounded_display_prefix_pure():
    """纯函数直测：预算内全保留；预算耗尽即停（完整项前缀，不截断单
    项、中间不跳项）；全量计数/摘要/截断标记如实。"""
    small = ["a::t1", "a::t2"]
    out = rule_regression_baseline.bounded_display_prefix(small,
                                                          max_bytes=4096)
    assert out == {"prefix": ["a::t1", "a::t2"], "count": 2,
                   "sha256": rule_regression_baseline.sequence_digest(small),
                   "truncated": False}
    long_items = [f"tests/test_x.py::test_x[{'L' * 1400}{i}]"
                  for i in range(50)]
    out2 = rule_regression_baseline.bounded_display_prefix(long_items)
    assert 0 < len(out2["prefix"]) < 50 and out2["truncated"] is True
    assert out2["count"] == 50
    assert out2["sha256"] == rule_regression_baseline.sequence_digest(
        long_items), "摘要锚定全量列表"
    assert all(entry in long_items for entry in out2["prefix"]), (
        "前缀项必须为完整项（不截断单项、中间不跳项）")
    assert len(json.dumps(out2["prefix"]).encode("utf-8")) <= 4096
    empty = rule_regression_baseline.bounded_display_prefix(())
    assert empty["prefix"] == [] and empty["count"] == 0
    assert empty["truncated"] is False and empty["sha256"] == \
        rule_regression_baseline.sequence_digest(())


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_long_parametrized_executor_reports(mini_root_env_fixture):
    """真实子进程 + **长参数化 nodeid**（~1400 字符 × 55 条 skip + 长
    xfail/xpass/failed）：执行器如实上报（skipped_test_ids 50 上限截
    断、unapproved_skip/failed 语义不变、run_state completed）。"""
    target = mini_root_env_fixture["root"] / "tests" / "test_mini.py"
    target.write_text(
        "import pytest\n"
        "LONGS = ['L' * 1400 + str(i) for i in range(55)]\n\n"
        "@pytest.mark.parametrize('tag', LONGS)\n"
        "def test_skip_long(tag):\n"
        "    pytest.skip('demo-skip')\n\n"
        "def test_xfail_long():\n"
        "    pytest.xfail('demo-xfail')\n\n"
        "@pytest.mark.xfail\n"
        "def test_xpass_long():\n"
        "    assert 'L' * 1400\n\n"
        "def test_failed_long():\n"
        "    assert False, 'demo-failed'\n",
        encoding="utf-8")
    result = run_full_regression(mini_root_env_fixture["snapshot"],
                                 timeout_seconds=180)
    assert result.run_state == "completed"
    assert result.passed is False
    assert "unapproved_skip" in result.not_passed_reasons
    assert "tests_failed_or_unreported" in result.not_passed_reasons
    assert result.skipped_tests == 55 and result.xfail_tests == 1
    assert result.xpass_tests == 1
    assert result.failed_test_ids == (
        "tests/test_mini.py::test_failed_long",), "failed 明细如实"
    assert len(result.skipped_test_ids) == 50, "skipped 明细按上限截断"
    assert all(len(entry) > 1400 for entry in result.skipped_test_ids), (
        "长参数化 nodeid 完整入明细（单项不截断）")
    assert len(result.skipped_or_xfail_nodeids) == 56, (
        "skip/xfail 全集合如实上报（不截断）")
    assert len(result.collected_nodeids) == 58
    assert result.collected_scope_sha256, "全集合摘要锚定"


def test_long_display_ids_row_evidence_bounded(experiment_env_fixture,
                                               monkeypatch):
    """服务收尾（skip/xfail/xpass + failed 长明细）：50 条 ×~1450 字符
    skipped_test_ids + 20 条 failed_test_ids——修复前 asdict 原样入行
    撞 64KB（超限回滚 running）；修复后正常 completed 收尾、任务行
    <64KB、计数/摘要/截断标记落行（真实失败语义保留）、完整集合持久
    落档。"""
    env = experiment_env_fixture
    skipped = tuple(f"tests/test_s.py::test_s[{'L' * 1400}{i}]"
                    for i in range(50))
    failed = tuple(f"tests/test_f.py::test_f[{'L' * 1400}{i}]"
                   for i in range(20))
    # 用例前提：两份明细原样进任务行必超 64KB（修复前形态）
    old_style = json.dumps(list(skipped) + list(failed)).encode("utf-8")
    assert len(old_style) > 65536
    result = dataclasses.replace(
        _fake_result(env["digest"], passed=False, exit_code=1,
                     reasons=("exit_code_nonzero", "unapproved_skip")),
        failed_test_ids=failed, skipped_test_ids=skipped,
        skipped_or_xfail_nodeids=skipped)
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds: result)
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    # 正常收尾：completed（passed=False 如实），不是回滚 running
    assert outcome["outcome"] == "completed"
    assert outcome["passed"] is False
    assert outcome["not_passed_reasons"] == ["exit_code_nonzero",
                                             "unapproved_skip"]
    job = _job(env, outcome["job_id"])
    assert job is not None and job["status"] == "completed"
    evidence_json = job["result_evidence_json"]
    assert len(evidence_json.encode("utf-8")) < 65536, "任务行有界"
    evidence = json.loads(evidence_json)
    for field, full in (("failed_test_ids", failed),
                        ("skipped_test_ids", skipped)):
        assert len(evidence[field]) < len(full), f"{field} 前缀有界"
        assert evidence[f"{field}_count"] == len(full), f"{field} 全量计数"
        assert evidence[f"{field}_sha256"] == \
            rule_regression_baseline.sequence_digest(full), f"{field} 摘要"
        assert evidence[f"{field}_truncated"] is True
        assert all(entry in full for entry in evidence[field]), (
            f"{field} 前缀项完整（不截断单项）")
    assert evidence["skipped_or_xfail_nodeids_count"] == 50
    assert evidence["skipped_or_xfail_nodeids_sha256"] == \
        rule_regression_baseline.sequence_digest(skipped)
    # 完整收集集合持久落档（持久记录不因明细有界而丢失）
    with closing(env["accounts"]._connect()) as conn:
        row = conn.execute(
            "SELECT nodeids_json FROM rule_regression_collected_nodeids "
            "WHERE result_id=?", (job["result_id"],)).fetchone()
    assert row is not None
    assert json.loads(row["nodeids_json"]) == sorted(_FAKE_NODEIDS)


# —— 执行器新字段：真实链路 + 解析器 ——

@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_executor_reports_full_nodeid_lists(mini_root_env_fixture):
    """真实子进程链路：完整收集集合/skipped_or_xfail/重复清单如实上报
    （mini 仓 1 过 1 跳——未批准 skip 使实验不通过，拒绝点在执行器）。"""
    result = run_full_regression(mini_root_env_fixture["snapshot"],
                                 timeout_seconds=120)
    assert result.run_state == "completed"
    assert result.collected_nodeids == (
        "tests/test_mini.py::test_ok", "tests/test_mini.py::test_skip_me")
    assert result.skipped_or_xfail_nodeids == (
        "tests/test_mini.py::test_skip_me",)
    assert result.duplicate_nodeids == ()
    assert "unapproved_skip" in result.not_passed_reasons


def test_reader_parses_duplicate_nodeids(tmp_path):
    """执行器解析器：duplicate_nodeids 有界校验（非法结构整体拒收，
    fail-closed 返回全空——不部分采信）。"""
    good = tmp_path / "good.json"
    good.write_text(json.dumps({
        "collected": 2, "outcomes": {"a::t1": "passed", "a::t2": "passed"},
        "duplicate_nodeids": ["a::t1"]}), encoding="utf-8")
    collected, outcomes, failed, duplicates = _read_structured_outcomes(good)
    assert (collected, outcomes, failed, duplicates) == (
        2, {"a::t1": "passed", "a::t2": "passed"}, (), ("a::t1",))
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({
        "collected": 2, "outcomes": {"a::t1": "passed", "a::t2": "passed"},
        "duplicate_nodeids": ["x" * 3000]}), encoding="utf-8")
    assert _read_structured_outcomes(bad) == (0, {}, (), ()), (
        "超长重复项=结构无效，整体拒收")


# —— 独立审核修复①：expired/abandoned 收口零收集证据 ——

def test_expired_finish_writes_no_collected_evidence(experiment_env_fixture,
                                                     monkeypatch):
    """finish_job 返回 expired（租约过期）时**不得写收集证据**：任务
    abandoned、落档表零行——仅 completed 允许写。"""
    env = experiment_env_fixture
    from app.services.rule_regression_experiment import (
        RegressionExperimentService,
    )
    monkeypatch.setattr(rule_regression_experiment, "_LEASE_MARGIN_SECONDS", 0)
    calls = {"n": 0}

    def fake_now():
        calls["n"] += 1
        return time.time() + (3600 if calls["n"] >= 2 else 0)

    monkeypatch.setattr(RegressionExperimentService, "_now",
                        staticmethod(fake_now))
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds:
                        _fake_result(env["digest"], passed=True))
    with pytest.raises(RuntimeError, match="租约在运行期间过期"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM "
                            "rule_regression_collected_nodeids"
                            ).fetchone()[0] == 0, "过期收口零收集证据写入"


# —— 独立审核修复②：大套件任务行只存摘要+计数 ——

def test_large_suite_row_evidence_bounded_and_full_list_persisted(
        experiment_env_fixture, monkeypatch):
    """1500 项大套件：完整列表若随 asdict 进任务行必超 64KB 上限（超
    限回滚）——修复后任务行只存摘要+计数（<64KB），完整集合独立落档，
    两处摘要交叉核验一致。"""
    env = experiment_env_fixture
    big = tuple(f"tests/test_suite_{i}/test_case_with_long_name_{i}"
                for i in range(2000))
    assert len(json.dumps(list(big)).encode("utf-8")) > 65536, (
        "用例前提：完整列表进任务行必超 64KB")
    scope = full_regression_scope_digest(("tests",), ())
    # 维护性再冻结同键大清单（INSERT OR REPLACE；无审批挂账）
    with closing(env["accounts"]._connect()) as conn, conn:
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="f" * 64,
            candidate_sha256=env["digest"],
            nodeids=list(big), frozen_by="test")
    result = dataclasses.replace(_fake_result(env["digest"], passed=True),
                                 collected_nodeids=big)
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds: result)
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed"
    job = _job(env, outcome["job_id"])
    assert job is not None
    evidence_json = job["result_evidence_json"]
    assert len(evidence_json.encode("utf-8")) < 65536, (
        "任务行证据必须小于 64KB 上限（不因大套件超限回滚）")
    evidence = json.loads(evidence_json)
    assert evidence["collected_nodeids"] == []
    assert evidence["collected_nodeids_count"] == 2000
    assert evidence["collected_nodeids_sha256"] == \
        rule_regression_baseline.nodeids_digest(big)
    assert evidence["full_nodeids_persisted"] is True
    with closing(env["accounts"]._connect()) as conn:
        row = conn.execute(
            "SELECT nodeids_json, nodeids_sha256 FROM "
            "rule_regression_collected_nodeids WHERE result_id=?",
            (job["result_id"],)).fetchone()
    assert row is not None
    assert json.loads(row["nodeids_json"]) == sorted(big), "完整集合独立落档"
    assert row["nodeids_sha256"] == evidence["collected_nodeids_sha256"], (
        "落档摘要与任务行摘要交叉核验一致")


# —— 独立审核修复③：严格结构校验 + 追加防篡改触发器 ——

def test_triggers_block_update_delete_and_replace(experiment_env_fixture):
    """运行时防线：两表 UPDATE/DELETE 一律被追加防篡改触发器拒绝；
    收集表**同 result_id 覆盖（INSERT OR REPLACE）在默认连接
    （recursive_triggers=0，REPLACE 内部删除不触发 DELETE 触发器）下
    由 BEFORE INSERT 存在性检查拒绝**（独立审核复现的绕过形态）；不
    同 result_id 的追加仍可用；基线覆盖式再冻结（维护函数 INSERT OR
    REPLACE）仍可用（无审批挂账，服务以摘要绑定+结束复核拦截）。"""
    env = experiment_env_fixture
    scope = full_regression_scope_digest(("tests",), ())
    with closing(env["accounts"]._connect()) as conn, conn:
        # 显式确认默认连接形态（审核复现口径）
        assert conn.execute("PRAGMA recursive_triggers").fetchone()[0] == 0
        rule_regression_baseline.ensure_tables(conn)
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="5" * 64,
            candidate_sha256="d" * 64, nodeids=["a::t"],
            frozen_by="maintenance")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE rule_regression_scope_baseline "
                         "SET frozen_by='tamper'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM rule_regression_scope_baseline")
        rule_regression_baseline.record_collected_nodeids(
            conn, result_id="r" * 32, scope_sha256=scope,
            input_manifest_sha256="5" * 64, candidate_sha256="d" * 64,
            nodeids=["a::t"])
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE rule_regression_collected_nodeids "
                         "SET nodeids_json='[]'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM rule_regression_collected_nodeids")
        # INSERT OR REPLACE 同 result_id：REPLACE 内部删除绕过 DELETE
        # 触发器，BEFORE INSERT 存在性检查必须拒绝
        with pytest.raises(sqlite3.IntegrityError, match="不允许覆盖"):
            conn.execute(
                "INSERT OR REPLACE INTO rule_regression_collected_nodeids "
                "(result_id, scope_sha256, input_manifest_sha256, "
                "candidate_sha256, nodeids_json, nodeids_sha256, recorded_at) "
                "VALUES (?,?,?,?,?,?,?)",
                ("r" * 32, scope, "5" * 64, "d" * 64,
                 json.dumps(["a::t", "b::t"],
                            ensure_ascii=True, separators=(",", ":")),
                 rule_regression_baseline.nodeids_digest(["a::t", "b::t"]),
                 time.time()))
        # 落档行未被覆盖（内容仍为原清单）
        row = conn.execute(
            "SELECT nodeids_json FROM rule_regression_collected_nodeids "
            "WHERE result_id=?", ("r" * 32,)).fetchone()
        assert json.loads(row["nodeids_json"]) == ["a::t"]
        # 不同 result_id 的追加仍可用
        rule_regression_baseline.record_collected_nodeids(
            conn, result_id="s" * 32, scope_sha256=scope,
            input_manifest_sha256="5" * 64, candidate_sha256="d" * 64,
            nodeids=["a::t"])
        # 覆盖式再冻结仍可用（维护语义）
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="5" * 64,
            candidate_sha256="d" * 64, nodeids=["a::t", "b::t"],
            frozen_by="maintenance")
        got = rule_regression_baseline.get_expected_nodeids(
            conn, scope, "5" * 64, "d" * 64)
        assert got == ("a::t", "b::t")


def test_ensure_tables_strict_structure(tmp_path):
    """严格结构校验（fail-closed）：①两表恰缺其一拒绝；②表定义被改
    拒绝；③触发器缺失拒绝；④未知触发器拒绝；⑤健康库幂等通过。"""
    # ① 恰缺其一
    with closing(sqlite3.connect(tmp_path / "a.sqlite")) as conn, conn:
        conn.execute(f"CREATE TABLE {rule_regression_baseline._BASELINE_TABLE}"
                     " (x TEXT)")
        with pytest.raises(RuntimeError, match="恰缺其一"):
            rule_regression_baseline.ensure_tables(conn)
    # ② 表定义不符
    with closing(sqlite3.connect(tmp_path / "b.sqlite")) as conn, conn:
        conn.execute("CREATE TABLE rule_regression_scope_baseline (x TEXT)")
        conn.execute("CREATE TABLE rule_regression_collected_nodeids (x TEXT)")
        with pytest.raises(RuntimeError, match="定义不符或缺失"):
            rule_regression_baseline.ensure_tables(conn)
    # ③ 触发器缺失（两表建了、触发器没建）
    with closing(sqlite3.connect(tmp_path / "c.sqlite")) as conn, conn:
        conn.execute(rule_regression_baseline._BASELINE_DDL)
        conn.execute(rule_regression_baseline._COLLECTED_DDL)
        with pytest.raises(RuntimeError, match="触发器定义不符或缺失"):
            rule_regression_baseline.ensure_tables(conn)
    # ④ 未知触发器 + ⑤ 健康库幂等
    with closing(sqlite3.connect(tmp_path / "d.sqlite")) as conn, conn:
        rule_regression_baseline.ensure_tables(conn)  # 新建（含自检）
        rule_regression_baseline.ensure_tables(conn)  # 幂等核验通过
        conn.execute("CREATE TRIGGER evil_trigger AFTER INSERT ON "
                     "rule_regression_scope_baseline BEGIN SELECT 1; END")
        with pytest.raises(RuntimeError, match="未知触发器"):
            rule_regression_baseline.ensure_tables(conn)


# —— 独立审核修复④：基线摘要绑定 + 结束复核 ——

def test_baseline_replaced_midrun_abandons(experiment_env_fixture,
                                           monkeypatch):
    """基线被覆盖式再冻结（同键不同清单的维护 REPLACE 形态）→ 结束
    复核摘要 ≠ 开始绑定摘要 → 不得用另一份基线放行 → abandoned 持久
    阻断；零收集证据写入。"""
    env = experiment_env_fixture

    def replacing_executor(snapshot, *, timeout_seconds):
        with closing(env["accounts"]._connect()) as conn, conn:
            rule_regression_baseline.freeze_expected_nodeids(
                conn, scope_sha256=full_regression_scope_digest(("tests",), ()),
                input_manifest_sha256="f" * 64,
                candidate_sha256=env["digest"],
                nodeids=["tests::replaced-case"], frozen_by="maintenance")
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        replacing_executor)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM "
                            "rule_regression_collected_nodeids"
                            ).fetchone()[0] == 0, "废弃收口零收集证据写入"


def test_wrong_candidate_baseline_abandons(experiment_env_fixture, monkeypatch):
    """键控缺口闭合（服务级）：结束只能用**本次候选**的基线——运行中
    正确候选行被删、只留另一候选（摘要 9*64）的基线（离线卸触发器形
    态）→ 结束以同三元组（含真实候选摘要）重查得 None → 不得用另一候
    选的基线放行 → abandoned 持久阻断；零收集证据写入。"""
    env = experiment_env_fixture

    def swapping_executor(snapshot, *, timeout_seconds):
        with closing(env["accounts"]._connect()) as conn, conn:
            conn.execute("DROP TRIGGER rule_regression_baseline_no_delete")
            conn.execute("DELETE FROM rule_regression_scope_baseline")
            rule_regression_baseline.freeze_expected_nodeids(
                conn,
                scope_sha256=full_regression_scope_digest(("tests",), ()),
                input_manifest_sha256="f" * 64,
                candidate_sha256="9" * 64,  # 另一候选的字节摘要
                nodeids=list(_FAKE_NODEIDS), frozen_by="maintenance")
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        swapping_executor)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM "
                            "rule_regression_collected_nodeids"
                            ).fetchone()[0] == 0, "废弃收口零收集证据写入"


# —— 存量库升级 fail-closed（键控变更） ——

# 初版（c6867ef 前身）基线表 DDL：两列主键、无 candidate_sha256
_LEGACY_BASELINE_DDL = (
    "CREATE TABLE rule_regression_scope_baseline ("
    "scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64), "
    "input_manifest_sha256 TEXT NOT NULL "
    "CHECK(length(input_manifest_sha256)=64), "
    "nodeids_json TEXT NOT NULL CHECK(length(nodeids_json) BETWEEN 2 AND "
    "2097152), "
    "nodeids_sha256 TEXT NOT NULL CHECK(length(nodeids_sha256)=64), "
    "frozen_at REAL NOT NULL, "
    "frozen_by TEXT NOT NULL CHECK(length(frozen_by) BETWEEN 1 AND 128), "
    "PRIMARY KEY (scope_sha256, input_manifest_sha256))"
)


def test_legacy_baseline_schema_fails_closed(tmp_path):
    """存量库（初版两列键 schema）fail-closed：ensure_tables 逐字比对
    拒绝（需离线核查）——**任何写入前拒绝**；旧行原样保留（本块不自
    动升级、不删除不改写存量数据；离线重建/再冻结流程挂账）。"""
    with closing(sqlite3.connect(tmp_path / "legacy.sqlite")) as conn, conn:
        conn.execute(_LEGACY_BASELINE_DDL)
        conn.execute(rule_regression_baseline._COLLECTED_DDL)
        conn.execute(
            "INSERT INTO rule_regression_scope_baseline VALUES "
            "(?, ?, ?, ?, ?, ?)",
            ("a" * 64, "b" * 64, '["legacy::t"]',
             rule_regression_baseline.nodeids_digest(["legacy::t"]),
             0.0, "legacy"))
        with pytest.raises(RuntimeError, match="定义不符或缺失"):
            rule_regression_baseline.ensure_tables(conn)
        # 旧行原样保留（零改写）
        row = conn.execute(
            "SELECT nodeids_json, frozen_by FROM "
            "rule_regression_scope_baseline").fetchone()
        assert row == ('["legacy::t"]', "legacy")
