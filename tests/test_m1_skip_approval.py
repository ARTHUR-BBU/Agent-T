# -*- coding: utf-8 -*-
"""M1-E 专项：完整回归 skip 审批白名单（块 A 延续）。

单元层（隔离 SQLite 库，不触 HTTP）：
- 自审批基线 approve_skips → RuntimeError（单方面给自己开豁免）；
- nodeid 不在基线 → RuntimeError（列前 3 项）；理由去空白后 <8 字 →
  ValueError；同一 (approval_id,nodeid) 重复批准 → RuntimeError；
- 防改触发器：UPDATE/DELETE skip 审批行 ABORT；
- get_skip_approvals / skip_exemption 纯读判定口径。

正式链路（HTTP，复用链路文件夹具/辅助同源导入——同款隔离环境）：
- 正例：伪造含 skip 的执行器结果（not_passed_reasons=("unapproved_skip",)
  + skipped 在基线内）+ 先批准 → evidence_eligible=True、not_passed 不
  再含 unapproved_skip、skip_exemption.applied_count=1；测试内临时置
  _FULL_REGRESSION_TRUST_READY=True 模拟门禁开启 → passed=True（产品
  常量零改动，门禁行为另行验收）；
- 负例：不批 → unapproved_skip 仍在 + 「未审批跳过 N 项」入档 +
  skip_exemption.unapproved_count≥1；
- 绑定失效：基线覆盖为不同内容 → 新 approval_id → 旧 skip 审批不再
  生效 → passed=False。

执行器层未改（约束）：rcv 仍「见 skip 一律记 unapproved_skip」——既有
断言见 tests/test_full_regression_executor.py（skip/xfail/xpass 如实区
分且不作为通过依据，本文件不重复）。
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
from app.services import rule_regression_baseline as rrb  # noqa: E402
from app.services.rule_candidate_validation import FullRegressionResult  # noqa: E402
from app.services.rule_release import current_full_manifest  # noqa: E402
# 夹具/辅助与链路测试同源复用（同一隔离环境口径：迷你套件、金标替身、
# 探针冻结+具名审批）。chain_env 仅作 pytest 夹具参数名使用故挂 F401
from tests.test_m1_full_regression_publish_chain import (  # noqa: E402
    _freeze_and_approve,
    _h,
    _prepare_candidate,
    _probe_collected_nodeids,
    chain_env,  # noqa: F401 —— pytest 夹具同源导入（链路用例按参数名解析）
)

pytestmark = pytest.mark.skipif(os.name != "nt",
                                reason="链路用例依赖 Windows 专用执行器")

_ROOT = "/api/local-accounts/rules"

# —— 单元层固定键 ——
_SCOPE = "1" * 64
_MANIFEST = "2" * 64
_CAND = "3" * 64
_NODEIDS = ("suite/test_a.py::test_ok", "suite/test_b.py::test_skip_me")
_APPROVER = "skip-approver-1"
_FREEZER = "freezer-1"
_REASON = "Posix 专属进程组用例在 Windows 平台条件跳过，具名批准豁免"


def _unit_conn(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "skip-approval-unit.sqlite")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE account_users ("
                 "id TEXT PRIMARY KEY, username TEXT NOT NULL)")
    conn.execute("INSERT INTO account_users (id, username) VALUES (?,?)",
                 (_APPROVER, "approver"))
    rrb.ensure_tables(conn)  # scope 基线表
    rrb.ensure_approvals_table(conn)  # 审批表（末尾连带 skip 审批表）
    conn.commit()
    return conn


def _admin_id(env: SimpleNamespace) -> str:
    with closing(sqlite3.connect(env.account_db)) as conn:
        return conn.execute(
            "SELECT id FROM account_users WHERE username='m1chainadmin'"
        ).fetchone()[0]


def _approve_skips(conn: sqlite3.Connection, *, approval_id: str,
                   skips: dict[str, str],
                   approver_id: str = _APPROVER) -> dict:
    return rrb.approve_skips(conn, baseline_approval_id=approval_id,
                             skips=skips, approver_id=approver_id)


def _frozen_approval(conn: sqlite3.Connection, *,
                     frozen_by: str = _FREEZER,
                     nodeids: tuple[str, ...] = _NODEIDS,
                     approver_id: str = _APPROVER) -> str:
    """冻结+审批返回 approval_id（frozen_by==approver_id 时 self_approved=1）。"""
    rrb.freeze_expected_nodeids(
        conn, scope_sha256=_SCOPE, input_manifest_sha256=_MANIFEST,
        candidate_sha256=_CAND, nodeids=list(nodeids), frozen_by=frozen_by)
    approval = rrb.approve_baseline(
        conn, scope_sha256=_SCOPE, input_manifest_sha256=_MANIFEST,
        candidate_sha256=_CAND, approver_id=approver_id, reason="基线审批")
    return approval["approval_id"]


# ==================== 单元层 ====================

def test_approve_skips_rejects_self_approved_baseline(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        approval_id = _frozen_approval(conn, frozen_by=_APPROVER,
                                       approver_id=_APPROVER)
        with pytest.raises(RuntimeError, match="自审批基线不得批准跳过"):
            _approve_skips(conn, approval_id=approval_id,
                           skips={_NODEIDS[1]: _REASON})


def test_approve_skips_validates_membership_reason_and_duplicates(
        tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        approval_id = _frozen_approval(conn)
        # nodeid 不在基线（列前 3 个）
        with pytest.raises(RuntimeError, match="不在基线 nodeids 集合内"):
            _approve_skips(conn, approval_id=approval_id,
                           skips={"suite/ghost.py::test_ghost": _REASON,
                                  "suite/ghost2.py::test_g2": _REASON})
        # 理由太短（去空白后 <8 字）
        with pytest.raises(ValueError, match="跳过理由必填"):
            _approve_skips(conn, approval_id=approval_id,
                           skips={_NODEIDS[1]: "太短"})
        with pytest.raises(ValueError, match="跳过理由必填"):
            _approve_skips(conn, approval_id=approval_id,
                           skips={_NODEIDS[1]: "       "})
        # 正常批准
        approved = _approve_skips(conn, approval_id=approval_id,
                                  skips={_NODEIDS[1]: _REASON})
        conn.commit()
        assert approved == {"baseline_approval_id": approval_id,
                            "count": 1, "skips": {_NODEIDS[1]: _REASON}}
        assert rrb.get_skip_approvals(
            conn, baseline_approval_id=approval_id) == {_NODEIDS[1]: _REASON}
        # 重复批准（append-only 不覆盖）
        with pytest.raises(RuntimeError, match="append-only 不覆盖"):
            _approve_skips(conn, approval_id=approval_id,
                           skips={_NODEIDS[1]: "换一个理由也不行，须重走基线审批"})


def test_skip_approval_rows_are_tamper_proof(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        approval_id = _frozen_approval(conn)
        _approve_skips(conn, approval_id=approval_id,
                       skips={_NODEIDS[1]: _REASON})
        conn.commit()
        row_id = conn.execute(
            "SELECT id FROM rule_regression_skip_approvals").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="不允许 UPDATE"):
            conn.execute("UPDATE rule_regression_skip_approvals "
                         "SET reason='篡改理由' WHERE id=?", (row_id,))
        with pytest.raises(sqlite3.IntegrityError, match="不允许 DELETE"):
            conn.execute("DELETE FROM rule_regression_skip_approvals "
                         "WHERE id=?", (row_id,))
        conn.commit()
        assert rrb.get_skip_approvals(
            conn, baseline_approval_id=approval_id) == {_NODEIDS[1]: _REASON}


def test_skip_exemption_pure_read_semantics(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        approval_id = _frozen_approval(conn)
        _approve_skips(conn, approval_id=approval_id,
                       skips={_NODEIDS[1]: _REASON})
        conn.commit()
        result = rrb.skip_exemption(
            conn, baseline_approval_id=approval_id,
            skipped_nodeids=(_NODEIDS[1], "suite/other.py::test_unknown"))
        assert result["applied"] == [_NODEIDS[1]]
        assert result["unapproved"] == ["suite/other.py::test_unknown"]
        assert result["unapproved_count"] == 1
        assert result["approved"] == {_NODEIDS[1]: _REASON}


# ==================== 正式生产者接线（HTTP 链路） ====================

def _fake_skip_run(collected: list[str], skipped: tuple[str, ...]):
    """伪造执行器结果：全绿字段 + unapproved_skip（执行器保守语义的
    模拟形态——真实执行器行为由 test_full_regression_executor 钉死）。"""
    manifest = current_full_manifest()

    def _run(snapshot, *, timeout_seconds: int = 1800):
        return FullRegressionResult(
            category=snapshot.category,
            candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
            injected_candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
            injection_verified=True, probe_differs=True,
            input_manifest_sha256=manifest, input_integrity_checked=True,
            input_integrity_ok=True, config_manifest_sha256="d" * 64,
            config_manifest_after="d" * 64,
            targets=tuple(rcv._FULL_REGRESSION_TARGETS),
            excluded=tuple(rcv._FULL_REGRESSION_EXCLUDED),
            passed=False, not_passed_reasons=("unapproved_skip",),
            passed_tests=1, collected_tests=2, skipped_tests=len(skipped),
            xfail_tests=0, xpass_tests=0, failed_test_ids=(),
            skipped_test_ids=skipped, exit_code=0, timed_out=False,
            interrupted_descendants=False, duration_seconds=1.0,
            run_state="completed", collected_nodeids=tuple(collected),
            skipped_or_xfail_nodeids=skipped)

    return _run


def test_approved_skip_exempts_and_technical_green(
        chain_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 夹具参数名解析
    from app.services import rule_full_regression_service as rfrs

    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        collected = _probe_collected_nodeids(env, candidate)
        approval_id = _freeze_and_approve(
            env, candidate_sha256=candidate["sha256"], nodeids=collected)
        # 具名批准第一个 nodeid 的跳过（含理由 ≥8 字）
        with closing(sqlite3.connect(env.account_db)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            rrb.ensure_tables(conn)
            rrb.approve_skips(conn, baseline_approval_id=approval_id,
                              skips={collected[0]: _REASON},
                              approver_id=_admin_id(env))
            conn.commit()
        monkeypatch.setattr(rcv, "run_full_regression",
                            _fake_skip_run(collected, (collected[0],)))
        # 阶段一显式关门禁（产品常量 925f0ef 起已放开=True，不能依赖默认值）
        monkeypatch.setattr(rfrs, "_FULL_REGRESSION_TRUST_READY", False)
        full = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1,
                                 "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=ah)
        assert full.status_code == 200, full.text[:400]
        body = full.json()
        assert body["evidence_eligible"] is True, body["not_passed_reasons"]
        assert "unapproved_skip" not in body["not_passed_reasons"], \
            body["not_passed_reasons"]
        assert body["passed"] is False, "门禁关：豁免全绿也不发正式凭据"
        assert body["skip_exemption"] == {
            "baseline_approval_id": approval_id,
            "applied_count": 1, "approved_count": 1}
        with sqlite3.connect(env.account_db) as conn:
            evidence = conn.execute(
                "SELECT result_evidence_json FROM rule_regression_jobs "
                "ORDER BY started_at DESC LIMIT 1").fetchone()[0]
        import json as _json
        assert _json.loads(evidence)["skip_exemption"] == body["skip_exemption"]
        # 门禁开启模拟（测试内临时替换，产品常量 _FULL_REGRESSION_TRUST_READY
        # 零改动）——豁免全绿时完整链路 passed=True
        monkeypatch.setattr(rfrs, "_FULL_REGRESSION_TRUST_READY", True)
        gated = client.post(
            f"{_ROOT}/candidates/{candidate['id']}/full-regression",
            json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                  "timeout_seconds": 300}, headers=ah)
        assert gated.status_code == 200, gated.text[:400]
        assert gated.json()["passed"] is True, gated.json()["not_passed_reasons"]
        assert gated.json()["evidence_eligible"] is True


def test_unapproved_skip_stays_failed(chain_env: SimpleNamespace,  # noqa: F811 夹具参数名解析
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        collected = _probe_collected_nodeids(env, candidate)
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=collected)
        # 不批任何 skip → 保守拒绝原样生效
        monkeypatch.setattr(rcv, "run_full_regression",
                            _fake_skip_run(collected, (collected[0],)))
        full = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1,
                                 "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=ah)
        assert full.status_code == 200, full.text[:400]
        body = full.json()
        assert body["passed"] is False and body["evidence_eligible"] is False
        assert "unapproved_skip" in body["not_passed_reasons"]
        assert any("未审批跳过 1 项" in reason
                   for reason in body["not_passed_reasons"]), \
            body["not_passed_reasons"]
        assert body["skip_exemption"] is not None
        assert body["skip_exemption"]["applied_count"] == 0
        assert body["skip_exemption"]["approved_count"] == 0


def test_baseline_reapproval_invalidates_skip_exemption(
        chain_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 夹具参数名解析
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        collected = _probe_collected_nodeids(env, candidate)
        old_approval = _freeze_and_approve(
            env, candidate_sha256=candidate["sha256"], nodeids=collected)
        with closing(sqlite3.connect(env.account_db)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            rrb.ensure_tables(conn)
            rrb.approve_skips(conn, baseline_approval_id=old_approval,
                              skips={collected[0]: _REASON},
                              approver_id=_admin_id(env))
            conn.commit()
        # 基线覆盖为**不同内容**（追加一项 → 新指纹）→ 新审批新
        # approval_id（同内容覆盖指纹不变旧审批仍有效，产生不了新章）；
        # fake 收集集与**新基线**一致（比对可通过）
        new_set = collected + [f"suite/extra_{uuid.uuid4().hex[:8]}.py::test_extra"]
        new_approval = _freeze_and_approve(
            env, candidate_sha256=candidate["sha256"], nodeids=new_set)
        assert new_approval != old_approval
        # 旧 skip 审批对新审批行不可见（存储面绑定失效）
        with closing(sqlite3.connect(env.account_db)) as conn:
            conn.row_factory = sqlite3.Row
            assert rrb.get_skip_approvals(
                conn, baseline_approval_id=new_approval) == {}
        monkeypatch.setattr(rcv, "run_full_regression",
                            _fake_skip_run(new_set, (collected[0],)))
        full = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1,
                                 "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=ah)
        assert full.status_code == 200, full.text[:400]
        body = full.json()
        assert body["passed"] is False and body["evidence_eligible"] is False, \
            "基线重新审批后旧 skip 白名单必须失效"
        assert any("未审批跳过 1 项" in reason
                   for reason in body["not_passed_reasons"]), \
            body["not_passed_reasons"]
