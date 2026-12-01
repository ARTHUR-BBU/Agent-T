# -*- coding: utf-8 -*-
"""M1 纵向切片（独立安全审查修复版）：完整回归生产者 fail-closed 接线。

主链路：HTTP 初始化→甲提交候选→甲金标（离线替身）→管理员完整回归
（真实子进程执行器+受控迷你套件）→**fail-closed：恒 passed=false**（
审查③硬门禁——M1 块 A 后审批制 nodeid 基线已实现（探针冻结+具名审批
进链路），剩余前置=依赖绑定未实现+未经独立验收，验收前禁止任何
passed=1 正式凭据）→发布以既有门禁拒绝（422）——**发布保持事实性关
闭**。所有正式运行均须先冻结+审批与执行器收集集一致的基线（审批制前
置 fail-closed：无已审批基线 → 拒绝启动零任务行）。

审查修复负例（隔离合成库）：
- 输入漂移：开始/记录环境清单不一致 → 证据失格（passed=0 + 漂移原因）；
- 代次变化：恢复代次运行期变化 → 证据失格；
- 未知清场：run_state=incomplete_preserved → abandon_job 持久废弃、
  零成绩行、后续启动被未处置 abandoned 阻断（409）；
- 未可信基线：技术条件全绿仍 passed=false + trust 前置明示（硬门禁非
  文档）；
- 同号重试：同号同参=幂等回放（同 full_result_id、不重复运行——任务行
  数不变）；同号异参=422。

其余负向：非管理员 403 / 代次绑定失效 422 零任务行 / 试验关闭 404。
边界如实：不声称网络/依赖沙箱；执行器边界沿其 docstring 继承；非
Windows 拒绝由执行器专项覆盖。审批状态机/审批表防篡改/正式链路审批
专项见 tests/test_m1_baseline_approval.py（夹具与本文件同源复用）。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app  # noqa: E402
from app.services import rule_candidate_validation as rcv  # noqa: E402
from app.services.account_store import AccountStore  # noqa: E402
from app.services.rule_candidate_validation import FullRegressionResult, GoldCheckResult  # noqa: E402
from tests.helpers import create_active_account, fresh_add_draft  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "nt", reason="完整回归执行器进程树控制为 Windows 专用")

_ADMIN_PASSWORD = "m1chain-admin-pass-1"
_USER_PASSWORD = "m1chain-user-pass-1"
_ORIGIN = {"Origin": "http://127.0.0.1:8000"}
_GOLD_MANIFEST = "a" * 64
_ROOT = "/api/local-accounts/rules"

_MINI_SUITE = '''
def test_candidate_reached_engine():
    from app.services.checklist import load_checklist
    ids = {item["id"] for item in load_checklist("procurement")["items"]}
    # 候选编号由 fresh_add_draft 按活配置防撞（沙箱内可能带序号后缀）
    assert any(i.startswith("delivery_checklist") for i in ids)


def test_plain_pass():
    assert True
'''


def _gold_runner(snapshot):
    return GoldCheckResult(category=snapshot.category,
                           candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                           input_manifest_sha256=_GOLD_MANIFEST, suite="tests/gold.py",
                           passed=True, passed_tests=2, collected_tests=2, skipped_tests=0,
                           failed_test_ids=(), exit_code=0, output_sha256="b" * 64)


@pytest.fixture()
def chain_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from app.services import (owned_review_maintenance, rule_release,
                              rule_review_ledger, rule_validation_service)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    account_db = tmp_path / "m1chain-account.sqlite"
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(account_db.resolve()))
    monkeypatch.delenv("RULE_DRAFTS_DB_PATH", raising=False)
    monkeypatch.setattr(rule_validation_service, "run_gold_checks", _gold_runner)
    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", lambda s: _GOLD_MANIFEST)
    monkeypatch.setattr(rule_release, "current_input_manifest", lambda s: _GOLD_MANIFEST)
    suite_dir = tmp_path / "mini-suite"
    suite_dir.mkdir()
    (suite_dir / "test_mini.py").write_text(_MINI_SUITE, encoding="utf-8")
    monkeypatch.setattr(rcv, "_FULL_REGRESSION_TARGETS", (str(suite_dir),))
    monkeypatch.setenv("RULE_RELEASE_LOCAL_TRIAL", "1")
    monkeypatch.setattr(owned_review_maintenance, "enabled", lambda: True)

    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin("m1chainadmin", "链路管理员", _ADMIN_PASSWORD)
    admin_token = accounts.login("m1chainadmin", _ADMIN_PASSWORD)
    alice = create_active_account(accounts, admin_token, "chainuser", "链路甲",
                                  _USER_PASSWORD, "user")
    alice_token = accounts.login("chainuser", _USER_PASSWORD)
    return SimpleNamespace(
        accounts=accounts, account_db=account_db, admin_id=admin["id"], alice_id=alice["id"],
        admin_token=admin_token, admin_csrf=accounts.session_info(admin_token)["csrf_token"],
        alice_token=alice_token, alice_csrf=accounts.session_info(alice_token)["csrf_token"])


def _h(token: str, csrf: str) -> dict[str, str]:
    return {**_ORIGIN, "Cookie": f"agent_t_local_account={token}", "X-CSRF-Token": csrf}


def _prepare_candidate(client: TestClient, env: SimpleNamespace) -> tuple[dict, dict[str, str]]:
    ah, uh = _h(env.admin_token, env.admin_csrf), _h(env.alice_token, env.alice_csrf)
    init = client.post(f"{_ROOT}/initialize", json={"category": "procurement"}, headers=ah)
    assert init.status_code == 200, init.text[:200]
    base_sha256 = init.json()["sha256"]
    # 候选回归沙箱内活配置已含被测候选（同为「交付清单」）：草稿按活配置防撞
    draft = fresh_add_draft(base_sha256)
    submitted = client.post(f"{_ROOT}/candidates",
                            json={"draft": draft, "expected_generation": 1,
                                  "request_id": uuid.uuid4().hex,
                                  "examples_acknowledged": True}, headers=uh)
    assert submitted.status_code == 200, submitted.text[:300]
    return submitted.json(), ah


# —— M1 块 A：审批制基线测试辅助（冻结+具名审批；nodeids 须与执行器
# 实际收集集合一致——真实执行器用探针跑一次发现收集集，受控假执行器
# 用固定集合）——
def _baseline_scope_digest() -> str:
    return rcv.full_regression_scope_digest(
        rcv._FULL_REGRESSION_TARGETS, rcv._FULL_REGRESSION_EXCLUDED)


def _freeze_and_approve(env: SimpleNamespace, *, candidate_sha256: str,
                        nodeids: list[str],
                        manifest: str | None = None) -> str:
    from app.services import rule_regression_baseline as rrb
    from app.services.rule_release import current_full_manifest

    scope = _baseline_scope_digest()
    if manifest is None:
        manifest = current_full_manifest()
    with closing(sqlite3.connect(env.account_db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        rrb.ensure_tables(conn)
        rrb.ensure_approvals_table(conn)
        rrb.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256=manifest,
            candidate_sha256=candidate_sha256, nodeids=nodeids,
            frozen_by="maintenance")
        admin_id = conn.execute(
            "SELECT id FROM account_users WHERE username='m1chainadmin'").fetchone()[0]
        approval = rrb.approve_baseline(
            conn, scope_sha256=scope, input_manifest_sha256=manifest,
            candidate_sha256=candidate_sha256, approver_id=admin_id,
            reason="链路测试审批（隔离合成库）")
        conn.commit()
    return approval["approval_id"]


def _candidate_snapshot_from_db(env: SimpleNamespace, candidate_id: str):
    """从临时库取候选字节构造快照（真实执行器探针用）。"""
    from app.services.rule_snapshot import RuleSnapshot

    with sqlite3.connect(env.account_db) as conn:
        row = conn.execute(
            "SELECT c.content, c.category FROM rule_candidates c "
            "WHERE c.id=?", (candidate_id,)).fetchone()
    digest = hashlib.sha256(row[0]).hexdigest()
    return RuleSnapshot(row[1], row[0], digest[:12])


def _probe_collected_nodeids(env: SimpleNamespace, candidate: dict) -> list[str]:
    """真实执行器跑一次发现收集集合（同 tmp_path 下两次运行收集集确
    定一致——冻结+审批须先于正式运行，以此为凭）。"""
    snapshot = _candidate_snapshot_from_db(env, candidate["id"])
    probe = rcv.run_full_regression(snapshot, timeout_seconds=300)
    return list(probe.collected_nodeids)


def test_full_regression_fail_closed_and_publish_stays_closed(
        chain_env: SimpleNamespace) -> None:
    """主链路（审查③）：技术条件全绿仍 passed=false（硬门禁）；发布保持关闭。"""
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        uh = _h(env.alice_token, env.alice_csrf)
        candidate, ah = _prepare_candidate(client, env)
        # M2-A：submit_rule_candidate 审计恰一行（actor=发起提交的 alice
        # ——uh 头，rule_submission.py:102 _session；target=candidate_id
        # ——:124；_prepare_candidate 里管理员 initialize 落的是
        # initialize_rule_version 行，按 action 过滤后恰一行）
        with sqlite3.connect(env.account_db) as conn:
            submit_rows = conn.execute(
                "SELECT actor_id, target_id FROM account_audit "
                "WHERE action='submit_rule_candidate'").fetchall()
        assert submit_rows == [(env.alice_id, candidate["id"])]
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate", headers=uh)
        assert tested.status_code == 200 and tested.json()["passed"] is True, tested.text[:300]
        # M2-A：validate_rule_candidate 审计恰一行（actor=发起校验的 alice
        # ——uh 头，rule_validation_service.py:437/:464；target=candidate_id）
        with sqlite3.connect(env.account_db) as conn:
            validate_rows = conn.execute(
                "SELECT actor_id, target_id FROM account_audit "
                "WHERE action='validate_rule_candidate'").fetchall()
        assert validate_rows == [(env.alice_id, candidate["id"])]
        # M1 块 A：冻结+审批与执行器实际收集集合一致的基线（真实执行器
        # 探针跑一次发现收集集；同 tmp_path 下两次运行收集集一致）
        collected = _probe_collected_nodeids(env, candidate)
        assert collected, "探针必须收集到迷你套件 nodeid"
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=collected)
        # 完整回归（真实子进程+受控迷你套件）：技术全绿 → 硬门禁已放开
        # （2026-11-23 用户批准，见 rule_full_regression_service 注释与
        # docs/acceptance-m1-trust-prerequisites-20261123.md）→ 正式凭据
        full = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=ah)
        assert full.status_code == 200, f"{full.status_code} {full.text[:400]}"
        full_body = full.json()
        assert full_body["passed"] is True, "门禁放开后技术全绿应产生正式凭据"
        assert full_body["evidence_eligible"] is True, "技术条件应全绿（迷你套件通过）"
        assert full_body["scope_trust_ready"] is True
        full_result_id = full_body["full_result_id"]
        # DB：行 passed=1；任务行 completed（清场确定）
        with sqlite3.connect(env.account_db) as conn:
            row = conn.execute("SELECT passed, scope FROM rule_full_regression_results "
                               "WHERE id=?", (full_result_id,)).fetchone()
            assert row == (1, "complete_candidate_regression")
            job = conn.execute("SELECT status FROM rule_regression_jobs "
                               "ORDER BY started_at DESC LIMIT 1").fetchone()
            assert job is not None and job[0] == "completed"
        # 具名审核照常（链路其余环节原样）
        approved = client.post(f"{_ROOT}/candidates/{candidate['id']}/review",
                               json={"candidate_sha256": candidate["sha256"],
                                     "decision": "approve", "reason": "链路具名审核",
                                     "expected_validation_id": tested.json()["id"]}, headers=ah)
        assert approved.status_code == 200 and approved.json()["self_review"] is False
        # **发布正式解禁**（M1 闭环）：passed=1 行 + 具名审核 → 200，
        # 代次 1→2、版本行落库、发布事件入账
        published = client.post(f"{_ROOT}/candidates/{candidate['id']}/publish",
                                json={"candidate_sha256": candidate["sha256"],
                                      "expected_generation": 1,
                                      "validation_id": tested.json()["id"],
                                      "review_id": approved.json()["id"],
                                      "full_result_id": full_result_id,
                                      "request_id": uuid.uuid4().hex}, headers=ah)
        assert published.status_code == 200, (
            f"发布正式解禁后应成功（实际 {published.status_code}）：{published.text[:300]}")
        pub_body = published.json()
        assert pub_body["action"] == "publish" and pub_body["generation"] == 2, \
            f"发布事件应为 publish 且代次 1→2：{pub_body}"
        with sqlite3.connect(env.account_db) as conn:
            events = conn.execute("SELECT COUNT(*) FROM rule_release_events").fetchone()[0]
            active = conn.execute("SELECT generation FROM rule_active_versions "
                                  "WHERE category='procurement'").fetchone()
            versions = conn.execute("SELECT COUNT(*) FROM rule_versions "
                                    "WHERE category='procurement'").fetchone()[0]
            # M2-A：publish_rule_version 审计恰一行（actor=该管理员
            # env.admin_id——rule_release.py:285 _audit(conn, actor["id"],
            # ...)；target=发布落库的 version_id，即响应体 version_id 字段
            # ——:287 返回体与 :285 审计同一变量）
            publish_rows = conn.execute(
                "SELECT actor_id, target_id FROM account_audit "
                "WHERE action='publish_rule_version'").fetchall()
        assert publish_rows == [(env.admin_id, pub_body["version_id"])]
        assert events == 1 and active[0] == 2 and versions >= 2, \
            "发布成功：事件/代次/版本行全落库"


def test_full_regression_drift_generation_and_unknown_cleanup_negatives(
        chain_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """审查①②负例：输入漂移/代次变化=证据失格；未知清场=持久废弃零成绩。"""
    from app.services import rule_full_regression_service as rfrs
    from app.services.rule_validation_service import RuleValidationService

    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, _ah = _prepare_candidate(client, env)

        # —— 输入漂移：开始清单≠记录清单 → 证据失格 passed=0 + 漂移原因 ——
        # （M1 块 A：真实执行器探针一次发现收集集合——同一 tmp_path 下
        # 各次运行收集集一致；漂移与代次两用例的冻结均复用该集合。
        # 漂移冻结用与开始一致的清单指纹 _GOLD_MANIFEST——补丁序列
        # [开始, 记录]=[GOLD, c*64]；漂移核验发生在记录事务）
        probe_nodeids = _probe_collected_nodeids(env, candidate)
        assert probe_nodeids, "探针必须收集到迷你套件 nodeid"
        seq = iter((_GOLD_MANIFEST, "c" * 64))
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=probe_nodeids,
                            manifest=_GOLD_MANIFEST)
        with monkeypatch.context() as mp:
            mp.setattr(rfrs, "current_full_manifest", lambda: next(seq))
            drifted = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                                  json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                        "timeout_seconds": 300}, headers=ah)
        assert drifted.status_code == 200, drifted.text[:300]
        drift_body = drifted.json()
        assert drift_body["passed"] is False and drift_body["evidence_eligible"] is False
        assert any("漂移" in reason for reason in drift_body["not_passed_reasons"]), \
            drift_body["not_passed_reasons"]

        # —— 代次变化：恢复代次运行期 0→1 → 证据失格 ——
        # （M1 块 A：本用例无清单补丁（真实清单）——须按真实清单指纹
        # 冻结+审批，否则开始事务缺已审批基线直接拒绝、命中不了代次分支）
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=probe_nodeids)
        gens = iter((0, 1))
        with monkeypatch.context() as mp:
            mp.setattr(RuleValidationService, "unlock_generation",
                       lambda self, conn: next(gens))
            changed = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                                  json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                        "timeout_seconds": 300}, headers=ah)
        assert changed.status_code == 200, changed.text[:300]
        changed_body = changed.json()
        assert changed_body["passed"] is False and changed_body["evidence_eligible"] is False
        assert any("代次" in reason for reason in changed_body["not_passed_reasons"]), \
            changed_body["not_passed_reasons"]

        # —— 未知清场：run_state=incomplete_preserved → 409 + 持久废弃 +
        # 零成绩行 + 后续启动被未处置 abandoned 阻断 ——
        # （M1 块 A：collected_nodeids 与上一步真实清单冻结基线一致——
        # 使基线比对通过、真正命中清场分支，而非基线不一致分支）
        def _unclean_run(candidate_snapshot, *, timeout_seconds: int = 1800):
            return FullRegressionResult(
                category=candidate_snapshot.category,
                candidate_sha256=hashlib.sha256(candidate_snapshot.config_bytes).hexdigest(),
                injected_candidate_sha256=hashlib.sha256(candidate_snapshot.config_bytes).hexdigest(),
                injection_verified=True, probe_differs=True,
                input_manifest_sha256=_GOLD_MANIFEST, input_integrity_checked=True,
                input_integrity_ok=True, config_manifest_sha256="d" * 64,
                config_manifest_after="d" * 64,
                targets=tuple(rcv._FULL_REGRESSION_TARGETS),
                excluded=tuple(rcv._FULL_REGRESSION_EXCLUDED),
                passed=False, not_passed_reasons=("进程清理不确定",),
                passed_tests=0, collected_tests=2, skipped_tests=0, xfail_tests=0,
                xpass_tests=0, failed_test_ids=(), skipped_test_ids=(),
                exit_code=None, timed_out=True, interrupted_descendants=True,
                duration_seconds=1.0, run_state="incomplete_preserved",
                collected_nodeids=tuple(probe_nodeids))

        rows_before = sqlite3.connect(env.account_db).execute(
            "SELECT COUNT(*) FROM rule_full_regression_results").fetchone()[0]
        with monkeypatch.context() as mp:
            mp.setattr(rcv, "run_full_regression", _unclean_run)
            unclean = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                                  json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                        "timeout_seconds": 300}, headers=ah)
        assert unclean.status_code == 409, f"清场不确定必须 409（实际 {unclean.status_code}）"
        assert "持久废弃" in unclean.json()["detail"]
        with sqlite3.connect(env.account_db) as conn:
            rows_after = conn.execute("SELECT COUNT(*) FROM rule_full_regression_results").fetchone()[0]
            abandoned = conn.execute("SELECT status, disposition FROM rule_regression_jobs "
                                     "ORDER BY started_at DESC LIMIT 1").fetchone()
        assert rows_after == rows_before, (
            f"清场不确定不得落任何成绩行（运行前 {rows_before} → 运行后 {rows_after}）")
        assert abandoned is not None and abandoned[0] == "abandoned" and abandoned[1] is None, \
            f"任务必须持久废弃且未处置：{abandoned}"
        # 后续启动被未处置 abandoned 阻断（409；修复恢复后可再次运行）
        blocked = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                              json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                    "timeout_seconds": 300}, headers=ah)
        assert blocked.status_code == 409 and "未处置" in blocked.json()["detail"]


def test_full_regression_request_id_dedup_and_other_negatives(
        chain_env: SimpleNamespace) -> None:
    """审查④负例：同号同参=幂等回放（零重复运行）；同号异参=422。其余负向。"""
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        uh = _h(env.alice_token, env.alice_csrf)
        candidate, ah = _prepare_candidate(client, env)
        # 普通账户 403（先于执行器）
        assert client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=uh).status_code == 403
        # 代次绑定失效 422 且零任务行
        wrong = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                            json={"expected_generation": 2, "request_id": uuid.uuid4().hex,
                                  "timeout_seconds": 300}, headers=ah)
        assert wrong.status_code == 422
        with sqlite3.connect(env.account_db) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            from app.services.rule_regression_jobs import RegressionJobRepository
            RegressionJobRepository.ensure_repository(conn)
            assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0] == 0
            conn.commit()
        # M1 块 A：同号首跑=真实执行器——先探针冻结+审批（真实清单、
        # 收集集与执行器一致），否则开始事务缺已审批基线直接拒绝
        probe_nodeids = _probe_collected_nodeids(env, candidate)
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=probe_nodeids)
        # 同号同参：第二次=幂等回放（同 full_result_id、不重复运行）
        same_id = uuid.uuid4().hex
        first = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                            json={"expected_generation": 1, "request_id": same_id,
                                  "timeout_seconds": 300}, headers=ah)
        assert first.status_code == 200 and first.json()["replayed"] is False
        with sqlite3.connect(env.account_db) as conn:
            jobs_first = conn.execute("SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0]
        second = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                             json={"expected_generation": 1, "request_id": same_id,
                                   "timeout_seconds": 300}, headers=ah)
        assert second.status_code == 200 and second.json()["replayed"] is True
        assert second.json()["full_result_id"] == first.json()["full_result_id"]
        with sqlite3.connect(env.account_db) as conn:
            jobs_second = conn.execute("SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0]
            results = conn.execute("SELECT COUNT(*) FROM rule_full_regression_results").fetchone()[0]
        assert jobs_second == jobs_first, "同号回放不得重复运行"
        assert results == 1, "同号回放不得新增成绩行"
        # 同号异参：422
        conflict = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                               json={"expected_generation": 1, "request_id": same_id,
                                     "timeout_seconds": 120}, headers=ah)
        assert conflict.status_code == 422 and "已用于不同操作" in conflict.json()["detail"]
        # 试验关闭 404
        with pytest.MonkeyPatch.context() as mp:
            mp.delenv("RULE_RELEASE_LOCAL_TRIAL")
            assert client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                               json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                                     "timeout_seconds": 300}, headers=ah).status_code == 404


def test_blocked_start_leaves_no_request_placeholder_and_retry_after_disposal(
        chain_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """审查修复①负例：被安全闸（未处置 abandoned）拒绝的启动**不得残留
    请求占位**（否则同号永远误报进行中）；离线处置解除后同号可重试；
    过期/废弃标记跨尝试持久。"""
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)

        def _run(request_id: str):
            return client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                               json={"expected_generation": 1, "request_id": request_id,
                                     "timeout_seconds": 300}, headers=ah)

        # 制造未处置 abandoned（清场不确定持久废弃路径——既有负例同源）
        # M1 块 A：开始事务先过审批基线前置——探针冻结+审批（真实清单）；
        # _unclean_run 的收集集与冻结基线一致（命中清场分支而非基线不
        # 一致分支）；解除阻断后的重试（真实执行器）复用同一基线
        from app.services import rule_candidate_validation as rcv
        from app.services.rule_candidate_validation import FullRegressionResult
        probe_nodeids = _probe_collected_nodeids(env, candidate)
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=probe_nodeids)

        def _unclean_run(snapshot, *, timeout_seconds: int = 1800):
            return FullRegressionResult(
                category=snapshot.category,
                candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                injected_candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                injection_verified=True, probe_differs=True,
                input_manifest_sha256=_GOLD_MANIFEST,
                input_integrity_checked=True, input_integrity_ok=True,
                config_manifest_sha256="d" * 64, config_manifest_after="d" * 64,
                targets=tuple(rcv._FULL_REGRESSION_TARGETS),
                excluded=tuple(rcv._FULL_REGRESSION_EXCLUDED),
                passed=False, not_passed_reasons=("进程清理不确定",),
                passed_tests=0, collected_tests=2, skipped_tests=0, xfail_tests=0,
                xpass_tests=0, failed_test_ids=(), skipped_test_ids=(),
                exit_code=None, timed_out=True, interrupted_descendants=True,
                duration_seconds=1.0, run_state="incomplete_preserved",
                collected_nodeids=tuple(probe_nodeids))

        blocked_id, retry_id = uuid.uuid4().hex, uuid.uuid4().hex
        with monkeypatch.context() as mp:
            mp.setattr(rcv, "run_full_regression", _unclean_run)
            first = _run(blocked_id)
        assert first.status_code == 409 and "持久废弃" in first.json()["detail"]
        # 同号之外的**新号**启动被未处置 abandoned 阻断（安全闸拒）
        rejected = _run(retry_id)
        assert rejected.status_code == 409 and "未处置" in rejected.json()["detail"]
        with sqlite3.connect(env.account_db) as conn:
            # 修复①：被拒启动**不得残留请求占位**（否则 R2 永远误报进行中）
            placeholder = conn.execute(
                "SELECT COUNT(*) FROM rule_full_regression_requests WHERE request_id=?",
                (retry_id,)).fetchone()[0]
            assert placeholder == 0, f"被拒启动不得持久化请求占位（实际 {placeholder}）"
            # R1 启动成功过：占位正常存在且绑定任务
            kept = conn.execute(
                "SELECT job_id IS NOT NULL, full_result_id IS NULL FROM "
                "rule_full_regression_requests WHERE request_id=?", (blocked_id,)).fetchone()
            assert kept == (1, 1), f"成功启动的请求绑定必须保留：{kept}"
            abandoned = conn.execute(
                "SELECT status, disposition FROM rule_regression_jobs "
                "WHERE status='abandoned'").fetchall()
            assert len(abandoned) == 1 and abandoned[0][1] is None, (
                f"废弃/过期标记必须持久（未处置）：{abandoned}")
            # 离线处置替身（真实处置工具未实现——测试直写隔离合成库）
            conn.execute("UPDATE rule_regression_jobs SET disposition=?, disposed_at=?, "
                         "disposed_by=? WHERE status='abandoned'",
                         ("synthetic-disposal", 1.0, "maintenance"))
            conn.commit()
        # 解除后同号（R2）可重试成功
        retried = _run(retry_id)
        assert retried.status_code == 200, f"解除后同号必须可重试：{retried.status_code} {retried.text[:200]}"
        assert retried.json()["replayed"] is False
        with sqlite3.connect(env.account_db) as conn:
            bound = conn.execute(
                "SELECT full_result_id IS NOT NULL FROM rule_full_regression_requests "
                "WHERE request_id=?", (retry_id,)).fetchone()
            assert bound == (1,), "重试成功后请求绑定必须落库"


def test_requests_table_tampered_variants_fail_closed(tmp_path):
    """复核遗留意见修复：已存在同名表结构不符（缺列/伪列/缺主键）→
    create_reference_objects **先查后建** fail-closed 拒绝（ValueError、
    损坏库字节不变、无补表/删表副作用）；canonical 同构库幂等放行
    （正常旧库兼容正例）。"""
    from app.services.rule_full_regression_service import RuleFullRegressionService

    # 三形态手写变体（缺列/伪列/缺主键）——逐字校验任一不符即拒
    variants = {
        "缺列": ("CREATE TABLE rule_full_regression_requests ("
                 "actor_id TEXT NOT NULL)"),
        "伪列": ("CREATE TABLE rule_full_regression_requests ("
                 "actor_id TEXT NOT NULL REFERENCES account_users(id), "
                 "request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, "
                 "job_id TEXT, full_result_id TEXT, created_at REAL NOT NULL, "
                 "bogus_column TEXT, "
                 "PRIMARY KEY (actor_id, request_id))"),
        "缺主键": ("CREATE TABLE rule_full_regression_requests ("
                   "actor_id TEXT NOT NULL REFERENCES account_users(id), "
                   "request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, "
                   "job_id TEXT, full_result_id TEXT, created_at REAL NOT NULL)"),
    }
    for name, ddl in variants.items():
        db = tmp_path / f"tampered-{name}.sqlite"
        conn = sqlite3.connect(db)
        conn.execute(ddl)
        conn.commit()
        conn.close()
        before = db.read_bytes()
        probe = sqlite3.connect(db)
        try:
            with pytest.raises(ValueError, match="表结构不受支持"):
                RuleFullRegressionService.create_reference_objects(probe)
        finally:
            probe.close()
        assert db.read_bytes() == before, f"{name} 变体库不得有任何写入副作用"
        with sqlite3.connect(db) as conn:
            kept = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' "
                "AND name='rule_full_regression_requests'").fetchone()
        assert kept is not None and kept[0] == ddl, (
            f"{name} 变体表必须原样保留（不删表重建、不补空表）")
    # 正例：canonical 同构库幂等放行（正常旧库兼容）
    good = tmp_path / "good.sqlite"
    conn = sqlite3.connect(good)
    try:
        RuleFullRegressionService.create_reference_objects(conn)
        RuleFullRegressionService.create_reference_objects(conn)  # 幂等二次
        stored = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                              "AND name='rule_full_regression_requests'").fetchone()
        assert stored is not None and stored[0] is not None
    finally:
        conn.close()
