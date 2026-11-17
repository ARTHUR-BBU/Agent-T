# -*- coding: utf-8 -*-
"""M1 规则管理 HTTP 权限与发布边界矩阵（M2 矩阵明确未覆盖的 rules 端点收口）。

补口（boss 指令；配套 docs/handoff-1c50f51-m1-rule-mgmt-http-matrix-*.md）：
- 普通账户不能初始化/看品类清单/审批/发布/回滚（403；发布试验关闭 404；
  CSRF 缺失 403）；管理员 release-history 200 正控；
- **撤权/受限会话 × rules 端点**（M2 矩阵指出的未覆盖维度；复核①补齐
  为**全部 12 端点**会话维度——versions/candidates 列表/详情/
  validations/validate/review/submit/initialize/initializable-categories
  /publish/rollback/release-history）：停用全 401；临时密码受限全 403
  「请先修改临时密码」；
- **管理员审核自己候选正控**（用户已授权自审）：提交→自测→自审→已审
  核，**具名落账断言**（复核②）：响应与 `rule_candidate_reviews` 行
  reviewer_id=提交者本人 + self_review 标记（review 域无独立
  account_audit 写入——具名落账即本行）；发布伪造 full_result_id →
  422 且 **DB 直查零发布事件/active 代次不变**（现有未完成正式回归时
  不得误报发布成功——完整回归结果表当前无生产者，发布事实性关闭）；
- 提交者本人正控（list/detail/validate 自己候选）+ 跨户 403。

离线口径（沿既有专项）：金标 runner + input manifest monkeypatch——
不出网、不跑真实测试进程、不触真实合同；候选为合成规则草稿。发布试
验端点需五开关中 `enabled()`（进程内无法经 env 满足 OWNED_LLM_EXECUTION
导入期读取）——沿 `test_local_rule_release_api.py` 的
`monkeypatch.setattr(owned_review_maintenance, "enabled", lambda: True)`
既有模式。
"""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app  # noqa: E402
from app.services.account_store import AccountStore  # noqa: E402
from app.services.rule_candidate_validation import GoldCheckResult  # noqa: E402
from tests.helpers import create_active_account  # noqa: E402

_ADMIN_PASSWORD = "m1-admin-pass-123"
_USER_PASSWORD = "m1-user-pass-123"
_OTHER_PASSWORD = "m1-other-pass-123"
_ORIGIN = {"Origin": "http://127.0.0.1:8000"}
_GOLD_MANIFEST = "a" * 64
_ROOT = "/api/local-accounts/rules"


def _gold_runner(snapshot):
    """离线金标替身（沿 test_local_rule_management_api 同口径）。"""
    import hashlib
    return GoldCheckResult(category=snapshot.category,
                           candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                           input_manifest_sha256=_GOLD_MANIFEST, suite="tests/gold.py",
                           passed=True, passed_tests=3, collected_tests=3, skipped_tests=0,
                           failed_test_ids=(), exit_code=0, output_sha256="b" * 64)


@pytest.fixture()
def rule_matrix_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    from app.services import rule_release, rule_review_ledger, rule_validation_service

    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    account_db = tmp_path / "m1-rules-account.sqlite"
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(account_db.resolve()))
    monkeypatch.delenv("RULE_DRAFTS_DB_PATH", raising=False)
    monkeypatch.setattr(rule_validation_service, "run_gold_checks", _gold_runner)
    monkeypatch.setattr(rule_review_ledger, "current_input_manifest",
                        lambda snapshot: _GOLD_MANIFEST)
    monkeypatch.setattr(rule_release, "current_input_manifest",
                        lambda snapshot: _GOLD_MANIFEST)

    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin("m1admin", "规则管理员", _ADMIN_PASSWORD)
    admin_token = accounts.login("m1admin", _ADMIN_PASSWORD)
    alice = create_active_account(accounts, admin_token, "malice", "规则甲",
                                  _USER_PASSWORD, "user")
    create_active_account(accounts, admin_token, "mbob", "规则乙", _OTHER_PASSWORD, "user")
    alice_token = accounts.login("malice", _USER_PASSWORD)
    bob_token = accounts.login("mbob", _OTHER_PASSWORD)
    return SimpleNamespace(
        accounts=accounts, account_db=account_db,
        admin_id=admin["id"], alice_id=alice["id"],
        admin_token=admin_token, admin_csrf=accounts.session_info(admin_token)["csrf_token"],
        alice_token=alice_token, alice_csrf=accounts.session_info(alice_token)["csrf_token"],
        bob_token=bob_token, bob_csrf=accounts.session_info(bob_token)["csrf_token"])


def _client() -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))


def _h(token: str, csrf: str | None = None) -> dict[str, str]:
    headers = {"Cookie": f"agent_t_local_account={token}"}
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return headers


def _initialize_baseline(env: SimpleNamespace) -> str:
    """管理员 HTTP 初始化 procurement 基线（生成 1；返回 sha256）。"""
    with _client() as client:
        resp = client.post(f"{_ROOT}/initialize", json={"category": "procurement"},
                           headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)})
    assert resp.status_code == 200, f"管理员初始化必须成功：{resp.status_code} {resp.text[:200]}"
    return resp.json()["sha256"]


def _submit_candidate(env: SimpleNamespace, base_sha256: str, item_id: str = "custom_delivery") -> dict:
    draft = {"category": "procurement", "operation": "add", "item_id": item_id,
             "name": "交付清单", "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单", "positive": "依照交付清单验收",
             "negative": "仅安排验收", "base_sha256": base_sha256}
    payload = {"draft": draft, "expected_generation": 1,
               "request_id": uuid.uuid4().hex, "examples_acknowledged": True}
    with _client() as client:
        resp = client.post(f"{_ROOT}/candidates", json=payload, headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)})
    assert resp.status_code == 200, f"候选提交必须成功：{resp.status_code} {resp.text[:200]}"
    return resp.json()


def test_user_administration_and_release_negatives(rule_matrix_env: SimpleNamespace) -> None:
    """普通账户不能初始化/看品类清单/审批/发布/回滚；trial 关闭 404；管理员正控。"""
    from app.services import owned_review_maintenance

    env = rule_matrix_env
    base_sha256 = _initialize_baseline(env)
    candidate = _submit_candidate(env, base_sha256)
    review_body = {"candidate_sha256": candidate["sha256"], "decision": "approve",
                   "reason": "越权审批尝试", "expected_validation_id": uuid.uuid4().hex}
    publish_body = {"candidate_sha256": candidate["sha256"], "expected_generation": 1,
                    "validation_id": uuid.uuid4().hex, "review_id": uuid.uuid4().hex,
                    "full_result_id": uuid.uuid4().hex, "request_id": uuid.uuid4().hex}
    rollback_body = {"category": "procurement", "version_id": uuid.uuid4().hex,
                     "expected_generation": 1, "reason": "越权回滚尝试",
                     "request_id": uuid.uuid4().hex}
    with _client() as client:
        assert client.post(f"{_ROOT}/initialize", json={"category": "procurement"},
                           headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}).status_code == 403
        assert client.get(f"{_ROOT}/initializable-categories",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 403
        assert client.post(f"{_ROOT}/candidates/{candidate['id']}/review", json=review_body,
                           headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}).status_code == 403
        # 发布：试验关闭 → 404（先证，再开试验测角色位 403）
        monkey_target = owned_review_maintenance
        assert client.post(f"{_ROOT}/candidates/{candidate['id']}/publish", json=publish_body,
                           headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}).status_code == 404
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("RULE_RELEASE_LOCAL_TRIAL", "1")
            mp.setattr(monkey_target, "enabled", lambda: True)
            assert client.post(f"{_ROOT}/candidates/{candidate['id']}/publish", json=publish_body,
                               headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}).status_code == 403
            assert client.post(f"{_ROOT}/rollback", json=rollback_body,
                               headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}).status_code == 403
            assert client.get(f"{_ROOT}/release-history",
                              headers=_h(env.alice_token, env.alice_csrf)).status_code == 403
            # 管理员正控：同端点 200（403 来自角色而非端点缺失/试验关闭）
            history = client.get(f"{_ROOT}/release-history",
                                 headers=_h(env.admin_token, env.admin_csrf))
            assert history.status_code == 200 and history.json()["scope"] == "local_test"
            # CSRF 缺失：写端点（审核）一律 403（管理员会话同样要求）
            assert client.post(f"{_ROOT}/candidates/{candidate['id']}/review", json=review_body,
                               headers={**_ORIGIN, **_h(env.admin_token)}).status_code == 403
            # 试验关闭 → 发布域端点 404（对管理员同样）
            mp.delenv("RULE_RELEASE_LOCAL_TRIAL")
            assert client.get(f"{_ROOT}/release-history",
                              headers=_h(env.admin_token, env.admin_csrf)).status_code == 404


def test_deactivated_and_restricted_sessions_on_rules(rule_matrix_env: SimpleNamespace) -> None:
    """撤权/受限会话 × rules 端点：**全部 12 端点**会话维度——停用全
    401；临时密码受限全 403（发布域三端点在试验开启+enabled 置位下测）。"""
    env = rule_matrix_env
    base_sha256 = _initialize_baseline(env)
    cid = "a" * 32
    draft = {"category": "procurement", "operation": "add", "item_id": "custom_delivery",
             "name": "交付清单", "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单", "positive": "依照交付清单验收",
             "negative": "仅安排验收", "base_sha256": base_sha256}
    submit_payload = {"draft": draft, "expected_generation": 1,
                      "request_id": uuid.uuid4().hex, "examples_acknowledged": True}
    review_body = {"candidate_sha256": "0" * 64, "decision": "approve",
                   "reason": "撤权会话尝试", "expected_validation_id": uuid.uuid4().hex}
    publish_body = {"candidate_sha256": "0" * 64, "expected_generation": 1,
                    "validation_id": uuid.uuid4().hex, "review_id": uuid.uuid4().hex,
                    "full_result_id": uuid.uuid4().hex, "request_id": uuid.uuid4().hex}
    rollback_body = {"category": "procurement", "version_id": uuid.uuid4().hex,
                     "expected_generation": 1, "reason": "撤权会话回滚尝试",
                     "request_id": uuid.uuid4().hex}
    # **会话维度全 12 端点**（与路由注册一一对应：versions/candidates 列表/
    # 详情/validations/validate/review/submit/initialize/initializable-
    # categories/publish/rollback/release-history）
    def _session_rows() -> tuple:
        return (
            ("get", f"{_ROOT}/versions", {}),
            ("get", f"{_ROOT}/candidates", {}),
            ("get", f"{_ROOT}/candidates/{cid}", {}),
            ("get", f"{_ROOT}/candidates/{cid}/validations", {}),
            ("post", f"{_ROOT}/candidates/{cid}/validate", {}),
            ("post", f"{_ROOT}/candidates/{cid}/review", {"json": review_body}),
            ("post", f"{_ROOT}/candidates", {"json": submit_payload}),
            ("post", f"{_ROOT}/initialize", {"json": {"category": "procurement"}}),
            ("get", f"{_ROOT}/initializable-categories", {}),
            ("post", f"{_ROOT}/candidates/{cid}/publish", {"json": publish_body}),
            ("post", f"{_ROOT}/rollback", {"json": rollback_body}),
            ("get", f"{_ROOT}/release-history", {}),
        )

    # 建第二管理员用于停用（最后管理员保护不拦）
    second_admin = create_active_account(env.accounts, env.admin_token, "m2adminx",
                                         "第二管理员", "m1-second-admin-456", "admin")
    second_token = env.accounts.login("m2adminx", "m1-second-admin-456")
    second_csrf = env.accounts.session_info(second_token)["csrf_token"]
    env.accounts.set_active(env.admin_token, second_admin["id"], False)
    env.accounts.set_active(env.admin_token, env.alice_id, False)
    with pytest.MonkeyPatch.context() as mp:
        # 发布域三端点需试验开启 + enabled 置位（否则 404 掩盖会话层语义）
        mp.setenv("RULE_RELEASE_LOCAL_TRIAL", "1")
        from app.services import owned_review_maintenance
        mp.setattr(owned_review_maintenance, "enabled", lambda: True)
        with _client() as client:
            # 停用普通用户：12 端点全 401（会话随停用删除）
            for method, path, kwargs in _session_rows():
                resp = getattr(client, method)(path, headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}, **kwargs)
                assert resp.status_code == 401, f"{path} 停用会话应 401（实际 {resp.status_code}）"
            # 停用管理员：发布域 401
            resp = client.get(f"{_ROOT}/release-history", headers=_h(second_token, second_csrf))
            assert resp.status_code == 401, f"停用管理员应 401（实际 {resp.status_code}）"
        # 受限会话（临时密码未改）：12 端点全 403，且 detail 必须为临时
        # 密码门禁原文「请先修改临时密码」——管理员端点仅断 403 会与角
        # 色位 403 混淆（复核③假阳性：临时密码门禁失效时角色 403 仍绿
        # ）。先探针核实全部 12 端点真实 detail 再收紧，未放宽为任意 403。
        # 用独立第三用户（alice 已停用——停用账户无法重登录取得受限会话）
        carol = create_active_account(env.accounts, env.admin_token, "mcarol",
                                      "规则丙", "m1-carol-pass-789", "user")
        env.accounts.reset_password(env.admin_token, carol["id"], "m1-temp-pass-456", _ADMIN_PASSWORD)
        temp_login = env.accounts.login("mcarol", "m1-temp-pass-456")
        temp_csrf = env.accounts.session_info(temp_login)["csrf_token"]
        with _client() as client:
            for method, path, kwargs in _session_rows():
                resp = getattr(client, method)(path, headers={**_ORIGIN, **_h(temp_login, temp_csrf)}, **kwargs)
                assert resp.status_code == 403, f"{path} 受限会话应 403（实际 {resp.status_code}）"
                assert resp.json()["detail"] == "请先修改临时密码", (
                    f"{path} 必须命中临时密码门禁（实际 detail："
                    f"{resp.json().get('detail')!r}——403 可能来自角色位而非目标门禁）")


def test_admin_self_review_positive_and_publish_no_fake_success(
        rule_matrix_env: SimpleNamespace) -> None:
    """管理员自审正控（用户已授权）+ 未完成正式回归不误报发布成功。"""
    from app.services import owned_review_maintenance

    env = rule_matrix_env
    base_sha256 = _initialize_baseline(env)
    draft = {"category": "procurement", "operation": "add", "item_id": "custom_delivery",
             "name": "交付清单", "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单", "positive": "依照交付清单验收",
             "negative": "仅安排验收", "base_sha256": base_sha256}
    payload = {"draft": draft, "expected_generation": 1,
               "request_id": uuid.uuid4().hex, "examples_acknowledged": True}
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("RULE_RELEASE_LOCAL_TRIAL", "1")
        mp.setattr(owned_review_maintenance, "enabled", lambda: True)
        with _client() as client:
            # 管理员提交自己的候选 → 自测 → **自审**（用户已授权）→ 已审核
            submitted = client.post(f"{_ROOT}/candidates", json=payload,
                                    headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)})
            assert submitted.status_code == 200, submitted.text[:300]
            candidate = submitted.json()
            assert candidate["submitted_by"] == env.admin_id, "自提交候选必须绑定管理员本人"
            tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                                 headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)})
            assert tested.status_code == 200 and tested.json()["passed"] is True, tested.text[:300]
            approved = client.post(
                f"{_ROOT}/candidates/{candidate['id']}/review",
                json={"candidate_sha256": candidate["sha256"], "decision": "approve",
                      "reason": "管理员自审（用户已授权）",
                      "expected_validation_id": tested.json()["id"]},
                headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)})
            assert approved.status_code == 200, f"管理员自审必须成功：{approved.status_code} {approved.text[:200]}"
            # 具名落账（复核②）：响应 reviewer_id=提交者本人 + self_review 标记
            approved_body = approved.json()
            assert approved_body["reviewer_id"] == env.admin_id, (
                f"审核响应必须具名管理员本人：{approved_body.get('reviewer_id')}")
            assert approved_body["self_review"] is True, "自审必须标记 self_review"
            # DB 落账行核对（rule_candidate_reviews；review 域无独立
            # account_audit 写入——具名落账即本行，如实口径）
            with sqlite3.connect(env.account_db) as conn:
                ledger_row = conn.execute(
                    "SELECT reviewer_id, self_review FROM rule_candidate_reviews "
                    "WHERE candidate_id=?", (candidate["id"],)).fetchone()
            assert ledger_row == (env.admin_id, 1), f"自审落账必须具名且标记：{ledger_row}"
            detail = client.get(f"{_ROOT}/candidates/{candidate['id']}",
                                headers=_h(env.admin_token, env.admin_csrf)).json()
            assert detail["status"] == "已审核" and detail["review"]["decision"] == "approve"
            assert detail["review"]["reviewer_id"] == env.admin_id
            assert detail["review"]["self_review"] is True
            # 发布伪造 full_result_id（完整回归无生产者）→ 422，不误报成功
            publish = client.post(
                f"{_ROOT}/candidates/{candidate['id']}/publish",
                json={"candidate_sha256": candidate["sha256"], "expected_generation": 1,
                      "validation_id": tested.json()["id"], "review_id": approved.json()["id"],
                      "full_result_id": uuid.uuid4().hex, "request_id": uuid.uuid4().hex},
                headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)})
            assert publish.status_code == 422, (
                f"未完成正式回归发布必须拒绝（实际 {publish.status_code}）：{publish.text[:200]}")
            assert "完整回归" in publish.json()["detail"]
            # **状态不变式（DB 直查）**：零发布事件、active 代次不变（无假成功落库）
            with sqlite3.connect(env.account_db) as conn:
                events = conn.execute("SELECT COUNT(*) FROM rule_release_events").fetchone()[0]
                active = conn.execute(
                    "SELECT generation FROM rule_active_versions WHERE category='procurement'").fetchone()
                version_count = conn.execute(
                    "SELECT COUNT(*) FROM rule_versions WHERE category='procurement'").fetchone()[0]
            assert events == 0, f"被拒发布不得写发布事件（实际 {events}）"
            assert active is not None and active[0] == 1, f"active 代次必须仍为 1：{active}"
            assert version_count == 1, f"不得产生新版本行（实际 {version_count}）"
            listing = client.get(f"{_ROOT}/versions",
                                 headers=_h(env.admin_token, env.admin_csrf)).json()
            assert listing["versions"][0]["generation"] == 1


def test_submitter_positive_controls_and_cross_user_deny(
        rule_matrix_env: SimpleNamespace) -> None:
    """提交者本人正控（list/detail/validate 自己候选）+ 跨户 403。"""
    env = rule_matrix_env
    base_sha256 = _initialize_baseline(env)
    candidate = _submit_candidate(env, base_sha256)
    with _client() as client:
        # 本人正控：列表含己方候选、详情可见、可自测（validate）
        own_list = client.get(f"{_ROOT}/candidates", headers=_h(env.alice_token, env.alice_csrf))
        assert own_list.status_code == 200
        assert candidate["id"] in {item["id"] for item in own_list.json()["candidates"]}
        own_detail = client.get(f"{_ROOT}/candidates/{candidate['id']}",
                                headers=_h(env.alice_token, env.alice_csrf))
        assert own_detail.status_code == 200 and own_detail.json()["status"] == "待测试"
        tested = client.post(f"{_ROOT}/candidates/{candidate['id']}/validate",
                             headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)})
        assert tested.status_code == 200 and tested.json()["passed"] is True
        # 跨户拒绝：乙看不到甲的候选（列表不含+详情 403，带有效 CSRF）
        other_list = client.get(f"{_ROOT}/candidates", headers=_h(env.bob_token, env.bob_csrf))
        assert other_list.status_code == 200
        assert candidate["id"] not in {item["id"] for item in other_list.json()["candidates"]}
        assert client.get(f"{_ROOT}/candidates/{candidate['id']}",
                          headers=_h(env.bob_token, env.bob_csrf)).status_code == 403
        # 管理员可见全量（admin 分域正控）
        admin_list = client.get(f"{_ROOT}/candidates", headers=_h(env.admin_token, env.admin_csrf))
        assert candidate["id"] in {item["id"] for item in admin_list.json()["candidates"]}
