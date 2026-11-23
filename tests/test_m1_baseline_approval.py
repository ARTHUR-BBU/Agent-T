# -*- coding: utf-8 -*-
"""M1 块 A 专项：审批制 nodeid 收集基线——审批状态机 + 正式生产者接线。

状态机（隔离 SQLite 库，单元层，不触 HTTP）：
- 未冻结/冻结后未审批 → get_baseline_approval 返回 None；
- 基线不存在不能审批（ValueError）；审批理由必填（空/纯空白拒绝）；
- 自审批如实置位（审批人==冻结人 → self_approved=1，否则 0）；
- 覆盖失效（指纹绑定闭合「覆盖无审批」挂账）：覆盖为**不同内容** →
  新清单指纹 → 旧审批查不到自动失效、须重批；覆盖为**同内容** → 指
  纹不变 → 旧审批仍有效（无需重批）；
- 防篡改触发器：UPDATE/DELETE 一律 ABORT；同键+同清单指纹重复审批
  （含 INSERT OR REPLACE 形态）ABORT；
- 结构核验 fail-closed：审批表结构不符/触发器缺失/未知触发器 →
  RuntimeError（不补装、不删表重建）。

正式链路（HTTP，复用链路测试既有夹具/迷你套件——同款隔离环境）：
- 已审批基线+迷你套件全绿 → evidence_eligible=True 但 passed=False
  （硬门禁未开），not_passed 明示剩余前置（含「待独立验收」口径），
  任务开始/结束证据绑定审批 id；
- 未审批 → 拒绝启动 409（审批制前置 fail-closed），零任务行/零成绩
  行/零请求占位；
- 收集漂移（冻结集≠实跑集）→ abandoned 持久废弃、零成绩行。

边界如实：审批层无 HTTP 路由、无角色门禁（角色面属后续 M2 端点矩阵
块）；硬门禁 _FULL_REGRESSION_TRUST_READY 本轮不动（仍 False）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app  # noqa: E402
from app.services import rule_regression_baseline as rrb  # noqa: E402
# 夹具/辅助与链路测试同源复用（同一隔离环境口径：迷你套件、金标替身、
# 探针冻结+具名审批）——避免两份夹具各自漂移
from tests.test_m1_full_regression_publish_chain import (  # noqa: E402
    _freeze_and_approve,
    _h,
    _prepare_candidate,
    _probe_collected_nodeids,
    chain_env,  # noqa: F401 —— pytest 夹具同源导入（链路用例按参数名解析）
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="完整回归执行器进程树控制为 Windows 专用")

_ROOT = "/api/local-accounts/rules"

# —— 状态机单元层固定键（隔离库内自洽；64-hex 形态合法即可） ——
_SCOPE = "1" * 64
_MANIFEST = "2" * 64
_CAND = "3" * 64
_NODEIDS_A = ("tests/test_mini.py::test_a", "tests/test_mini.py::test_b")
_NODEIDS_B = ("tests/test_mini.py::test_a", "tests/test_mini.py::test_changed")
_APPROVER = "approver-1"
_FREEZER = "freezer-1"


def _unit_conn(tmp_path: Path) -> sqlite3.Connection:
    """状态机专用隔离库：审批表 FK 指向 account_users——建最小父表
    （列形态与 account_store 同名同型；本层仅验证引用完整性形态）。"""
    conn = sqlite3.connect(tmp_path / "approval-unit.sqlite")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE account_users ("
                 "id TEXT PRIMARY KEY, username TEXT NOT NULL)")
    conn.execute("INSERT INTO account_users (id, username) VALUES (?,?)",
                 (_APPROVER, "approver"))
    # 基线两表先建（freeze/读取依赖 rule_regression_scope_baseline），
    # 审批表随后——与运行时同序
    rrb.ensure_tables(conn)
    rrb.ensure_approvals_table(conn)
    conn.commit()
    return conn


def _freeze(conn: sqlite3.Connection, *, nodeids=tuple(_NODEIDS_A),
            frozen_by: str = _FREEZER, manifest: str = _MANIFEST,
            candidate: str = _CAND) -> str:
    return rrb.freeze_expected_nodeids(
        conn, scope_sha256=_SCOPE, input_manifest_sha256=manifest,
        candidate_sha256=candidate, nodeids=list(nodeids),
        frozen_by=frozen_by)


def _approve(conn: sqlite3.Connection, *, approver_id: str = _APPROVER,
             reason: str = "隔离库状态机审批", manifest: str = _MANIFEST,
             candidate: str = _CAND,
             nodeids_sha256: str | None = None) -> dict:
    # nodeids_sha256=预期指纹（可选）：approve_baseline 自行核验基线并
    # 推导指纹落账——传了预期值就核对返回值，指纹绑定语义进测试断言
    result = rrb.approve_baseline(
        conn, scope_sha256=_SCOPE, input_manifest_sha256=manifest,
        candidate_sha256=candidate, approver_id=approver_id, reason=reason)
    if nodeids_sha256 is not None:
        assert result["nodeids_sha256"] == nodeids_sha256, \
            "审批落账的清单指纹与预期不符"
    return result


def _approval_of(conn: sqlite3.Connection, *, manifest: str = _MANIFEST,
                 candidate: str = _CAND,
                 nodeids_sha256: str) -> dict | None:
    return rrb.get_baseline_approval(
        conn, scope_sha256=_SCOPE, input_manifest_sha256=manifest,
        candidate_sha256=candidate, nodeids_sha256=nodeids_sha256)


# —— 状态机：未冻结/未审批 ——
def test_unfrozen_or_unapproved_reads_none(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        assert rrb.get_expected_baseline(conn, _SCOPE, _MANIFEST, _CAND) is None, \
            "未冻结不得读得基线"
        assert _approval_of(conn, nodeids_sha256="4" * 64) is None, \
            "无任何行时审批态必须为 None（未审批）"
        digest = _freeze(conn)
        conn.commit()
        assert _approval_of(conn, nodeids_sha256=digest) is None, \
            "冻结 ≠ 已审批：未审批时审批态必须为 None"


# —— 状态机：前置校验（基线存在、理由必填） ——
def test_approve_rejects_missing_baseline_and_blank_reason(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        with pytest.raises(ValueError, match="基线不存在"):
            _approve(conn)
        digest = _freeze(conn)
        conn.commit()
        with pytest.raises(ValueError, match="理由必填"):
            _approve(conn, reason="")
        with pytest.raises(ValueError, match="理由必填"):
            _approve(conn, reason="   　\t")
        # 理由命中边界长度上限之外同样拒绝（1000+1 字符）
        with pytest.raises(ValueError, match="理由必填"):
            _approve(conn, reason="理" * 1001)
        approval = _approve(conn, reason=" 合规理由 ")
        conn.commit()
        assert approval["nodeids_sha256"] == digest
        # 理由入档为 strip 后原文（前导尾随空白不落库）
        stored = _approval_of(conn, nodeids_sha256=digest)
        assert stored is not None
        assert stored["reason"] == "合规理由"


# —— 状态机：自审批如实置位 ——
def test_self_approval_flag_honest(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        digest_a = _freeze(conn, frozen_by=_APPROVER)
        approval = _approve(conn, approver_id=_APPROVER)  # 审批人==冻结人
        assert approval["self_approved"] is True, "自审批必须如实置位 1"
        stored_a = _approval_of(conn, nodeids_sha256=digest_a)
        assert stored_a is not None
        assert stored_a["self_approved"] is True, "自审批落库后仍如实可读"
        digest_b = _freeze(conn, nodeids=_NODEIDS_B, frozen_by=_FREEZER)
        other = _approve(conn, approver_id=_APPROVER,
                         nodeids_sha256=digest_b)  # 审批人≠冻结人
        assert other["self_approved"] is False, "他审批必须如实置位 0"
        conn.commit()


# —— 状态机：覆盖失效（指纹绑定） ——
def test_overwrite_invalidates_approval_only_on_content_change(tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        digest_a = _freeze(conn)
        _approve(conn)
        conn.commit()
        assert _approval_of(conn, nodeids_sha256=digest_a) is not None
        # 同内容覆盖（INSERT OR REPLACE 维护函数路径）→ 指纹不变 → 旧审批仍有效
        _freeze(conn)  # 同键同清单再冻结
        conn.commit()
        assert _approval_of(conn, nodeids_sha256=digest_a) is not None, \
            "同内容覆盖不产生新指纹，旧审批必须仍然有效"
        # 不同内容覆盖 → 当前指纹变为 digest_b → 拿当前指纹查审批 = None
        #（失效语义=指纹不再匹配，而非旧行被删——append-only 旧行仍可按
        # 自身指纹查得，但永远不可能匹配新基线，等同一张作废的旧章）
        digest_b = _freeze(conn, nodeids=_NODEIDS_B)
        conn.commit()
        assert digest_b != digest_a
        current = rrb.get_expected_baseline(conn, _SCOPE, _MANIFEST, _CAND)
        assert current is not None, "前置：覆盖后当前基线必须存在"
        assert current["nodeids_sha256"] == digest_b
        assert _approval_of(conn, nodeids_sha256=digest_b) is None, \
            "覆盖为不同内容后，当前指纹查不到审批 = 未审批（失效即此义）"
        assert _approval_of(conn, nodeids_sha256=digest_b) is None, \
            "新内容等于未审批——须重新具名审批，不得继承旧章"
        _approve(conn, nodeids_sha256=digest_b, reason="内容变更后重批")
        conn.commit()
        assert _approval_of(conn, nodeids_sha256=digest_b) is not None


# —— 状态机：防篡改触发器 ——
def test_tamper_triggers_reject_update_delete_and_duplicate_approval(
        tmp_path: Path) -> None:
    with closing(_unit_conn(tmp_path)) as conn:
        digest = _freeze(conn)
        approval = _approve(conn)
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="不允许 UPDATE"):
            conn.execute("UPDATE rule_regression_baseline_approvals "
                         "SET reason='篡改' WHERE approval_id=?",
                         (approval["approval_id"],))
        with pytest.raises(sqlite3.IntegrityError, match="不允许 DELETE"):
            conn.execute("DELETE FROM rule_regression_baseline_approvals "
                         "WHERE approval_id=?", (approval["approval_id"],))
        # 同键+同清单指纹重复审批（含 INSERT OR REPLACE 形态）一律 ABORT
        row = conn.execute(
            "SELECT * FROM rule_regression_baseline_approvals "
            "WHERE approval_id=?", (approval["approval_id"],)).fetchone()
        dup = dict(row)
        dup["approval_id"] = uuid.uuid4().hex  # 换 id 不绕过——键+指纹同
        with pytest.raises(sqlite3.IntegrityError, match="不重复审批"):
            conn.execute(
                "INSERT INTO rule_regression_baseline_approvals "
                "(approval_id,scope_sha256,input_manifest_sha256,"
                "candidate_sha256,nodeids_sha256,approver_id,self_approved,"
                "reason,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                tuple(dup[c] for c in ("approval_id", "scope_sha256",
                      "input_manifest_sha256", "candidate_sha256",
                      "nodeids_sha256", "approver_id", "self_approved",
                      "reason", "created_at")))
        with pytest.raises(sqlite3.IntegrityError, match="不重复审批"):
            conn.execute(
                "INSERT OR REPLACE INTO rule_regression_baseline_approvals "
                "(approval_id,scope_sha256,input_manifest_sha256,"
                "candidate_sha256,nodeids_sha256,approver_id,self_approved,"
                "reason,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                tuple(dup[c] for c in ("approval_id", "scope_sha256",
                      "input_manifest_sha256", "candidate_sha256",
                      "nodeids_sha256", "approver_id", "self_approved",
                      "reason", "created_at")))
        conn.commit()
        count = conn.execute(
            "SELECT COUNT(*) FROM rule_regression_baseline_approvals "
            "WHERE nodeids_sha256=?", (digest,)).fetchone()[0]
        assert count == 1, "重复审批全部被拒：每指纹至多一条审批行"


# —— 结构核验 fail-closed ——
def test_approvals_table_tampered_variants_fail_closed(tmp_path: Path) -> None:
    # 篡改形态一：结构不符（伪列）——ensure_approvals_table RuntimeError
    bad = tmp_path / "tampered.sqlite"
    with closing(sqlite3.connect(bad)) as conn:
        conn.execute(
            "CREATE TABLE rule_regression_baseline_approvals ("
            "approval_id TEXT PRIMARY KEY, bogus_column TEXT)")
    with closing(sqlite3.connect(bad)) as conn:
        with pytest.raises(RuntimeError, match="表结构不受支持"):
            rrb.ensure_approvals_table(conn)
    # 篡改形态二：表对但触发器缺失——拒绝（不自动补装）
    missing = tmp_path / "missing-triggers.sqlite"
    with closing(sqlite3.connect(missing)) as conn:
        from app.services.rule_regression_baseline import _APPROVALS_DDL
        conn.execute(_APPROVALS_DDL)
    with closing(sqlite3.connect(missing)) as conn:
        with pytest.raises(RuntimeError, match="触发器缺失"):
            rrb.ensure_approvals_table(conn)
    # 篡改形态三：未知触发器——拒绝
    unknown = tmp_path / "unknown-trigger.sqlite"
    with closing(sqlite3.connect(unknown)) as conn:
        from app.services.rule_regression_baseline import (
            _APPROVALS_DDL, _APPROVALS_TRIGGERS)
        conn.execute(_APPROVALS_DDL)
        for trigger in _APPROVALS_TRIGGERS:
            conn.execute(trigger)
        conn.execute("CREATE TRIGGER rogue_trigger AFTER INSERT ON "
                     "rule_regression_baseline_approvals BEGIN "
                     "SELECT RAISE(ABORT, 'rogue'); END")
    with closing(sqlite3.connect(unknown)) as conn:
        with pytest.raises(RuntimeError, match="未知触发器"):
            rrb.ensure_approvals_table(conn)
    # 正例：全新库幂等建库+自检通过
    fresh = tmp_path / "fresh.sqlite"
    with closing(sqlite3.connect(fresh)) as conn:
        rrb.ensure_approvals_table(conn)
        rrb.ensure_approvals_table(conn)  # 幂等二次
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE tbl_name="
            "'rule_regression_baseline_approvals'").fetchall()}
    assert "rule_regression_baseline_approvals" in names
    assert {"rule_regression_baseline_approvals_no_update",
            "rule_regression_baseline_approvals_no_delete",
            "rule_regression_baseline_approvals_no_replace"} <= names


# ==================== 正式生产者接线（HTTP 链路） ====================

def test_approved_baseline_technical_green_stays_fail_closed(
        chain_env: SimpleNamespace) -> None:  # noqa: F811 夹具参数名解析
    """已审批基线+迷你套件全绿：evidence_eligible=True 但 passed=False
    （硬门禁未开——剩余前置如实明示）；任务证据绑定审批 id。"""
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
        full = client.post(f"{_ROOT}/candidates/{candidate['id']}/full-regression",
                           json={"expected_generation": 1,
                                 "request_id": uuid.uuid4().hex,
                                 "timeout_seconds": 300}, headers=ah)
        assert full.status_code == 200, full.text[:400]
        body = full.json()
        assert body["evidence_eligible"] is True, "已审批+全绿：技术条件应齐备"
        assert body["passed"] is False, "硬门禁未开：passed 必须仍 False"
        assert any("待独立验收" in reason
                   for reason in body["not_passed_reasons"]), \
            body["not_passed_reasons"]
        assert any("依赖" in reason
                   for reason in body["not_passed_reasons"]), \
            "剩余前置必须含依赖绑定未实现：{}".format(body["not_passed_reasons"])
        assert body["baseline_failure"] is None
        with sqlite3.connect(env.account_db) as conn:
            job = conn.execute(
                "SELECT status, evidence_json, result_evidence_json "
                "FROM rule_regression_jobs ORDER BY started_at DESC "
                "LIMIT 1").fetchone()
        assert job[0] == "completed"
        start_evidence = json.loads(job[1])
        assert start_evidence["baseline_approval_id"] == approval_id, \
            "任务开始证据必须绑定审批 id"
        assert start_evidence["baseline_nodeids_sha256"]
        result_evidence = json.loads(job[2])
        assert result_evidence["baseline_failure"] is None
        assert result_evidence["baseline_approval_id"] == approval_id, \
            "任务结束证据必须复核绑定同一审批 id"


def test_unapproved_baseline_rejects_start_with_zero_rows(
        chain_env: SimpleNamespace) -> None:  # noqa: F811 夹具参数名解析
    """未审批 → 审批制前置 fail-closed 拒绝启动（409），零任务行/零成
    绩行/零请求占位——审批前正式回归完全不可用。"""
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        request_id = uuid.uuid4().hex
        rejected = client.post(
            f"{_ROOT}/candidates/{candidate['id']}/full-regression",
            json={"expected_generation": 1, "request_id": request_id,
                  "timeout_seconds": 300}, headers=ah)
        assert rejected.status_code == 409, \
            f"未审批必须 409（实际 {rejected.status_code}）"
        assert "缺少已审批" in rejected.json()["detail"], \
            rejected.json()["detail"]
        with sqlite3.connect(env.account_db) as conn:
            jobs = conn.execute(
                "SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0]
            results = conn.execute(
                "SELECT COUNT(*) FROM rule_full_regression_results").fetchone()[0]
            placeholder = conn.execute(
                "SELECT COUNT(*) FROM rule_full_regression_requests "
                "WHERE request_id=?", (request_id,)).fetchone()[0]
        assert (jobs, results, placeholder) == (0, 0, 0), \
            "拒绝启动必须零任务行/零成绩行/零请求占位"


def test_collection_drift_abandons_job(chain_env: SimpleNamespace) -> None:  # noqa: F811 夹具参数名解析
    """收集漂移（冻结集≠实跑集）→ abandoned 持久废弃（未处置阻断）、
    零成绩行——已审批基线是硬对照，不是摆设。"""
    env = chain_env
    with TestClient(app, base_url="http://127.0.0.1:8000",
                    client=("127.0.0.1", 12345)) as client:
        ah = _h(env.admin_token, env.admin_csrf)
        candidate, ah = _prepare_candidate(client, env)
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers=_h(env.alice_token, env.alice_csrf))
        assert tested.status_code == 200 and tested.json()["passed"] is True
        collected = _probe_collected_nodeids(env, candidate)
        # 冻结集 = 实收集集 + 一个多余项 → 实跑必然「缺失」该项 → 漂移
        _freeze_and_approve(env, candidate_sha256=candidate["sha256"],
                            nodeids=collected + ["suite/test_ghost.py::test_ghost"])
        drifted = client.post(
            f"{_ROOT}/candidates/{candidate['id']}/full-regression",
            json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                  "timeout_seconds": 300}, headers=ah)
        assert drifted.status_code == 409, \
            f"收集漂移必须 409（实际 {drifted.status_code}）"
        assert "基线不一致" in drifted.json()["detail"], \
            drifted.json()["detail"]
        with sqlite3.connect(env.account_db) as conn:
            results = conn.execute(
                "SELECT COUNT(*) FROM rule_full_regression_results").fetchone()[0]
            job = conn.execute(
                "SELECT status, disposition FROM rule_regression_jobs "
                "ORDER BY started_at DESC LIMIT 1").fetchone()
        assert results == 0, "漂移必须零成绩行"
        assert job is not None and job[0] == "abandoned" and job[1] is None, \
            f"漂移任务必须持久废弃且未处置：{job}"
        # 未处置 abandoned 阻断后续启动（安全闸仍在）
        blocked = client.post(
            f"{_ROOT}/candidates/{candidate['id']}/full-regression",
            json={"expected_generation": 1, "request_id": uuid.uuid4().hex,
                  "timeout_seconds": 300}, headers=ah)
        assert blocked.status_code == 409 and "未处置" in blocked.json()["detail"]
