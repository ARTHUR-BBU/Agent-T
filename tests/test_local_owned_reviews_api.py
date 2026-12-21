"""Isolated read experiment; existing shared contract APIs remain unprotected."""
import json
import time

from fastapi.testclient import TestClient

from app.main import app
from app.services.account_store import AccountStore
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account


def client():
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))


def test_isolated_owned_reads_authenticate_and_filter_before_limit(tmp_path, monkeypatch):
    path = tmp_path / "isolated.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    alice = create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin_token, "bobby", "乙", "bobby-password-123", "user")
    reviews = ReviewStore(str(path))
    legacy = reviews.create(filename="旧无主合同", status="done")
    owned = OwnedReviewStore(accounts, reviews)
    alice_token = accounts.login("alice", "alice-password-123")
    bob_token = accounts.login("bobby", "bobby-password-123")
    alice_id = owned.create(alice_token, filename="甲合同", status="done", text="不返回原文", items=[{"id": "one"}],
                            precheck={"performed": False, "skip_reason": "disabled", "suggestion_performed": False,
                                      "raw_output": "不应返回", "original_category": "procurement"})
    bob_id = owned.create(bob_token, filename="乙合同", status="done")
    expired = owned.create(alice_token, filename="已过期", status="done")
    with accounts._connect() as conn:
        conn.execute("UPDATE reviews SET created_at=? WHERE id=?", (time.time() - 1000000, expired))
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a, client() as b, client() as admin:
        def login(c, name, password):
            r = c.post("/api/local-accounts/login", json={"username": name, "password": password}, headers=origin)
            assert r.status_code == 200
            return {"X-CSRF-Token": r.json()["csrf_token"]}
        ah = login(a, "alice", "alice-password-123")
        bh = login(b, "bobby", "bobby-password-123")
        mh = login(admin, "admin", "testing-password-123")
        url = "/api/local-accounts/contracts"
        denied = a.get(url)
        assert denied.status_code == 403 and denied.headers["cache-control"] == "no-store"
        assert a.get(url, headers=bh).status_code == 403
        result = a.get(url + "?limit=1", headers=ah)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert [row["id"] for row in result.json()["reviews"]] == [alice_id]
        detail = a.get(f"{url}/{alice_id}", headers=ah)
        assert detail.status_code == 200 and detail.json()["items"] == [{"id": "one"}]
        assert "text" not in detail.json() and "owner_user_id" not in detail.json()
        assert detail.json()["precheck"]["performed"] is False
        assert detail.json()["precheck"]["skip_reason"] == "disabled"
        assert detail.json()["precheck"]["suspect"] is None
        assert "raw_output" not in detail.json()["precheck"]
        for rid in (bob_id, legacy, expired, "missing"):
            assert a.get(f"{url}/{rid}", headers=ah).status_code == 404
        assert admin.get(f"{url}/{alice_id}", headers=mh).status_code == 404
        assert b.get(f"{url}/{alice_id}", headers=bh).status_code == 404
        assert a.get(url + "?limit=0", headers=ah).headers["cache-control"] == "no-store"
        with accounts._connect() as conn:
            conn.execute("UPDATE reviews SET data=? WHERE id=?", ("invalid json", bob_id))
        corrupt = b.get(f"{url}/{bob_id}", headers=bh)
        assert corrupt.status_code == 503 and corrupt.headers["cache-control"] == "no-store"
        accounts.set_active(admin_token, alice["id"], False)
        assert a.get(url, headers=ah).status_code == 401
    with accounts._connect() as conn:
        assert conn.execute("SELECT 1 FROM reviews WHERE id=?", (expired,)).fetchone() is not None


def test_fresh_account_db_without_uploads_lists_empty_instead_of_503(tmp_path, monkeypatch):
    """FB-29（2026-12-01 真机亲见）：新部署尚无上传时，账户库里还没有 reviews 表
    （该表由首次上传创建），工作台拉历史列表撞「no such table」→ 503「账户合同
    试验暂不可用」。「还没有记录」是正常状态：列表必须 200 + 空数组；指定 id
    查询回 404；鉴权照旧（无 CSRF 403）；只读接口不得顺手建表。"""
    path = tmp_path / "fresh.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    probe = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviews'"
    with accounts._connect() as conn:
        assert conn.execute(probe).fetchone() is None, "前置：全新账户库不应有 reviews 表"
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    url = "/api/local-accounts/contracts"
    with client() as a:
        login = a.post("/api/local-accounts/login", json={"username": "alice", "password": "alice-password-123"}, headers=origin)
        assert login.status_code == 200
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        assert a.get(url).status_code == 403
        listed = a.get(url, headers=headers)
        assert listed.status_code == 200 and listed.headers["cache-control"] == "no-store"
        assert listed.json()["reviews"] == [] and listed.json()["scope"] == "isolated_read_trial"
        assert a.get(url + "/missing", headers=headers).status_code == 404
    with accounts._connect() as conn:
        assert conn.execute(probe).fetchone() is None, "只读列表接口不得创建 reviews 表"


def test_owned_read_is_default_off_and_loopback_only(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "account.sqlite"))
    monkeypatch.delenv("CONTRACT_ACCOUNT_READ_TRIAL", raising=False)
    with client() as c:
        assert c.get("/api/local-accounts/contracts").status_code == 404
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("203.0.113.1", 1234)) as remote:
        assert remote.get("/api/local-accounts/contracts").status_code == 403
    with client() as c:
        assert c.get("/api/local-accounts/contracts", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        assert c.get("/api/local-accounts/contracts").status_code == 503


def test_owned_read_rejects_shared_review_database(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.api import routes_local_accounts

    path = tmp_path / "shared.sqlite"
    path.touch()
    monkeypatch.setattr(routes_local_accounts, "review_store", SimpleNamespace(_path=str(path)))
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    with client() as c:
        response = c.get("/api/local-accounts/contracts")
        assert response.status_code == 503 and response.headers["cache-control"] == "no-store"


def test_owned_read_path_failure_is_unavailable_and_not_cached(monkeypatch):
    from app.api import routes_local_owned_reviews

    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")

    def fail_guard(request):
        raise OSError("filesystem failure")

    monkeypatch.setattr(routes_local_owned_reviews, "_guard", fail_guard)
    with client() as c:
        response = c.get("/api/local-accounts/contracts")
        assert response.status_code == 503 and response.headers["cache-control"] == "no-store"


def test_owned_read_unexpected_error_is_not_cached(monkeypatch):
    from app.api import routes_local_owned_reviews

    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")

    def fail_guard(request):
        raise RuntimeError("unexpected test error")

    monkeypatch.setattr(routes_local_owned_reviews, "_guard", fail_guard)
    with client() as c:
        response = c.get("/api/local-accounts/contracts")
        assert response.status_code == 500 and response.headers["cache-control"] == "no-store"


def test_owned_read_error_after_response_start_is_not_sent_twice():
    import asyncio

    import pytest

    from app.main import OwnedReviewNoStoreMiddleware

    messages = []

    async def broken(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("late error")

    async def send(message):
        messages.append(message)

    async def run():
        middleware = OwnedReviewNoStoreMiddleware(broken)
        with pytest.raises(RuntimeError, match="late error"):
            await middleware({"type": "http", "path": "/api/local-accounts/contracts"}, None, send)

    asyncio.run(run())
    assert len(messages) == 1
    assert (b"cache-control", b"no-store") in messages[0]["headers"]


# ---------- 第一批·能力读口（owned-full-capability）：详情透出 + 证据定位 ----------

def _capability_client_headers(c, name, password, origin):
    r = c.post("/api/local-accounts/login", json={"username": name, "password": password}, headers=origin)
    assert r.status_code == 200
    return {"X-CSRF-Token": r.json()["csrf_token"]}


_FULL_TEXT = "合同正文第一段。唯一句子在此。合同正文第三段。"


def _seed_full_review(owned, token):
    """带全套引擎产物的审查单：补盲/观察/异议/核验/条款索引/证据引用同坐标。"""
    return owned.create(
        token, filename="全能力合同", status="done", text=_FULL_TEXT,
        document_version="dv-test-1", completion="fully_complete",
        stance="buyer", stance_label="买方（采购方）", stance_declaration="本报告从买方立场审查。",
        items=[{"id": "rule-1", "name": "交付条款", "status": "需关注", "quote": "唯一句子在此"}],
        blind_enabled=True,
        blind_candidates=[{"id": "b1", "name": "清单外疑点", "status": "需关注", "note": "备注",
                           "quote": "唯一句子在此", "tag_source": "blind", "needs_confirm": True,
                           "evidence": {"evidence_id": "ev-blind-1", "document_version": "dv-test-1",
                                        "quote": "唯一句子在此", "start": 8, "end": 14,
                                        "clause_id": None, "verification": "verified",
                                        "parse_source": "blind"}}],
        quality={"available": True,
                 "observations": [{"dimension": "consistency", "title": "金额矛盾",
                                   "comment": "两处金额不一致", "quote": "唯一句子在此",
                                   "clause_id": None,
                                   "evidence": {"evidence_id": "ev-obs-1", "document_version": "dv-test-1",
                                                "quote": "唯一句子在此", "start": 8, "end": 14,
                                                "verification": "verified", "parse_source": "quality"}}],
                 "facts": [], "pending_questions": [], "disclaimer": "参谋不是裁判。"},
        objections={"available": True,
                    "objections": [{"item_id": "rule-1", "direction": "false_positive",
                                    "quote": "唯一句子在此", "counter_evidence": "存在豁免条款",
                                    "legal_reasoning": "规则未考虑豁免情形",
                                    "evidence": {"evidence_id": "ev-obj-1", "document_version": "dv-test-1",
                                                 "quote": "唯一句子在此", "start": 8, "end": 14,
                                                 "verification": "verified", "parse_source": "objection"}}],
                    "rejected_count": 0},
        verify={"available": True, "questions": [{"id": "q1", "title": "金额是否含税", "state": "pending",
                                                  "source": "quality_obs", "source_ref": "obs:0"}]},
        clause_index={"strategy": "paragraph", "count": 1,
                      "clauses": [{"id": "cl-1", "heading": "第一条", "start": 0, "end": 10, "chars": 10}]},
    )


def test_detail_exposes_capability_view_and_evidence_context(tmp_path, monkeypatch):
    from app.services import ai_findings as ai_findings_service
    path = tmp_path / "cap.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin_token, "bobby", "乙", "bobby-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice_token = accounts.login("alice", "alice-password-123")
    bob_token = accounts.login("bobby", "bobby-password-123")
    rid = _seed_full_review(owned, alice_token)
    owned.create(bob_token, filename="乙合同", status="done", text="别家的合同", document_version="dv-b")
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    url = "/api/local-accounts/contracts"
    with client() as a, client() as b:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        bh = _capability_client_headers(b, "bobby", "bobby-password-123", origin)
        detail = a.get(f"{url}/{rid}", headers=ah)
        assert detail.status_code == 200
        body = detail.json()
        assert body["stance_label"] == "买方（采购方）" and "本报告" in body["stance_declaration"]
        assert body["clause_index"]["clauses"][0]["heading"] == "第一条"
        ai = body["ai"]
        assert ai["blind"]["state"] == "found" and len(ai["blind"]["candidates"]) == 1
        assert ai["quality"]["state"] == "found"
        assert ai["objections"]["state"] == "found"
        assert ai["verify"]["state"] == "found" and ai["verify"]["questions"][0]["id"] == "q1"
        # 统一发现清单：观察+P1-1 补盲候选升格（种子含 1 观察+1 补盲候选）
        findings = ai["findings"]
        assert isinstance(findings, list) and len(findings) == 2
        sources = {f["source_type"] for f in findings}
        assert "blind_candidate" in sources
        assert any(str(s).startswith("observ") for s in sources)
        key = findings[0]["finding_key"]
        assert findings[0]["status"] in ("pending", "viewed", "confirmed", "disputed")
        assert "text" not in body
        # 人工状态同事务注入（先建账户库状态表→插入 confirmed→详情复核）
        with accounts._connect() as conn:
            conn.execute(ai_findings_service._STATUS_DDL)
            conn.execute("INSERT INTO ai_finding_status (review_id, finding_key, status, updated_at) "
                         "VALUES (?,?,?,?)", (rid, key, "confirmed", time.time()))
        again = a.get(f"{url}/{rid}", headers=ah).json()
        assert again["ai"]["findings"][0]["finding_key"] == key
        assert again["ai"]["findings"][0]["status"] == "confirmed"
        # 证据定位：同坐标摘句 → 有界上下文（含前后文）+ 核对状态
        ctx = a.get(f"{url}/{rid}/evidence/context",
                    params={"evidence_id": "ev-blind-1"}, headers=ah).json()
        assert ctx["verification"] == "verified" and ctx["ambiguous"] is False
        assert "唯一句子在此" in ctx["snippets"][0]["text"]
        assert "第一段" in ctx["snippets"][0]["text"] and "第三段" in ctx["snippets"][0]["text"]
        assert ctx["document_version"] == "dv-test-1"
        # 条款定位：条款坐标切片 + 标题
        cl = a.get(f"{url}/{rid}/evidence/context",
                   params={"clause_id": "cl-1"}, headers=ah).json()
        assert cl["snippets"][0]["text"] == _FULL_TEXT[0:10]
        assert cl["clause"]["heading"] == "第一条"
        # 隔离：另一账号查同一审查/证据一律 404；无 CSRF 403
        assert b.get(f"{url}/{rid}", headers=bh).status_code == 404
        assert b.get(f"{url}/{rid}/evidence/context",
                     params={"evidence_id": "ev-blind-1"}, headers=bh).status_code == 404
        assert a.get(f"{url}/{rid}/evidence/context",
                     params={"evidence_id": "ev-blind-1"}).status_code == 403
        # 参数防呆：两个 id 同时给 422；都不给 422；未知证据 404
        assert a.get(f"{url}/{rid}/evidence/context",
                     params={"evidence_id": "ev-blind-1", "clause_id": "cl-1"}, headers=ah).status_code == 422
        assert a.get(f"{url}/{rid}/evidence/context", headers=ah).status_code == 422
        assert a.get(f"{url}/{rid}/evidence/context",
                     params={"evidence_id": "no-such"}, headers=ah).status_code == 404


def test_capability_states_distinguish_empty_not_run_and_failed(tmp_path, monkeypatch):
    path = tmp_path / "states.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    tok = accounts.login("alice", "alice-password-123")
    ran_empty = owned.create(tok, filename="跑过无命中", status="done", text=_FULL_TEXT,
                             document_version="dv1", blind_enabled=True, blind_candidates=[],
                             # 真实形状：评分卡随 ai_partial 必落库——评分真出来 = 模型真跑完
                             scorecard={"available": True, "total": 40},
                             quality={"available": True, "observations": []})
    not_run = owned.create(tok, filename="未配置模型", status="done", text=_FULL_TEXT,
                           document_version="dv1", blind_enabled=True,
                           blind_skipped_reason="no_llm_key",
                           quality={"available": False, "reason": "no_llm_key"})
    failed = owned.create(tok, filename="模型失败", status="done", text=_FULL_TEXT,
                          document_version="dv1",
                          quality={"available": False, "reason": "llm_error"})
    legacy = owned.create(tok, filename="旧记录无字段", status="done", text=_FULL_TEXT)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = "/api/local-accounts/contracts"
        s1 = a.get(f"{url}/{ran_empty}", headers=ah).json()["ai"]
        assert s1["blind"]["state"] == "empty"          # 跑了、无命中
        assert s1["quality"]["state"] == "empty"
        s2 = a.get(f"{url}/{not_run}", headers=ah).json()["ai"]
        assert s2["blind"]["state"] == "not_run" and s2["blind"]["skipped_reason"] == "no_llm_key"
        assert s2["quality"]["state"] == "not_run"       # 未配置模型=没跑，不冒充无发现
        s3 = a.get(f"{url}/{failed}", headers=ah).json()["ai"]
        assert s3["quality"]["state"] == "failed" and s3["quality"]["reason"] == "llm_error"
        s4 = a.get(f"{url}/{legacy}", headers=ah).json()["ai"]
        assert s4["blind"]["state"] == "not_run"         # 旧记录无字段=未运行
        assert s4["quality"]["state"] == "not_run"


def test_evidence_context_binds_document_version_and_multiple_hits(tmp_path, monkeypatch):
    path = tmp_path / "evid.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    tok = accounts.login("alice", "alice-password-123")
    twice_text = "甲方应付款。特殊条款出现。中间隔一段。特殊条款出现。结尾。"
    wrong_version = owned.create(tok, filename="版本不符", status="done", text=twice_text,
                                 document_version="dv-1",
                                 items=[{"id": "i1", "evidence": {
                                     "evidence_id": "ev-x", "document_version": "dv-OTHER",
                                     "quote": "特殊条款出现", "verification": "verified"}}])
    multi_hit = owned.create(tok, filename="多处命中", status="done", text=twice_text,
                             document_version="dv-1",
                             items=[{"id": "i1", "evidence": {
                                 "evidence_id": "ev-y", "document_version": "dv-1",
                                 "quote": "特殊条款出现", "verification": "unverified"}}])
    anchor_missing = owned.create(tok, filename="锚点缺失", status="done", text="正文没有这句。",
                                  document_version="dv-1",
                                  items=[{"id": "i1", "evidence": {
                                      "evidence_id": "ev-z", "document_version": "dv-1",
                                      "quote": "存档中不存在的一句话", "verification": "missing"}}])
    # 主张实例存根（无 document_version）与权威票据同 id 并存（方案C 生产
    # 实证 2026-12-21：存根把版本集合判等搅浑 → 查看原文按钮静默 409）
    stub_prone = owned.create(tok, filename="存根同票", status="done", text=twice_text,
                              document_version="dv-1",
                              items=[{"id": "i1", "evidence": {
                                  "evidence_id": "ev-ok", "document_version": "dv-1",
                                  "quote": "特殊条款出现", "verification": "verified"}}])
    owned.mutate(tok, stub_prone, lambda d: d.update(
        claims=[{"claim_id": "c1", "claim_instance": "i1", "evidence_id": "ev-ok"}]))
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = "/api/local-accounts/contracts"
        # 版本绑定：证据版本与文档版本不一致 → 409（不猜、不给正文）
        bad = a.get(f"{url}/{wrong_version}/evidence/context",
                    params={"evidence_id": "ev-x"}, headers=ah)
        assert bad.status_code == 409
        # 多处命中：不猜测位置 → ambiguous + 候选 ≤3
        multi = a.get(f"{url}/{multi_hit}/evidence/context",
                      params={"evidence_id": "ev-y"}, headers=ah).json()
        assert multi["ambiguous"] is True and 2 <= len(multi["snippets"]) <= 3
        for snippet in multi["snippets"]:
            assert "特殊条款出现" in snippet["text"]
        # 存根同票：无版本的副本不搅浑版本判等 → 200 给正文（方案C 生产实证）
        stub_ok = a.get(f"{url}/{stub_prone}/evidence/context",
                        params={"evidence_id": "ev-ok"}, headers=ah)
        assert stub_ok.status_code == 200, stub_ok.text
        assert any("特殊条款出现" in sn["text"] for sn in stub_ok.json()["snippets"])
        # 锚点缺失：如实返回引用本身，不冒充已定位
        missing = a.get(f"{url}/{anchor_missing}/evidence/context",
                        params={"evidence_id": "ev-z"}, headers=ah).json()
        assert missing["snippets"][0]["start"] is None
        assert missing["snippets"][0]["text"] == "存档中不存在的一句话"


# ---------- codex 复核补收：定位准确性 + 真实引擎形状 ----------

def test_evidence_location_rejects_wrong_coordinates_and_handles_long_quote(tmp_path, monkeypatch):
    """codex 组2：错坐标（引用第二条、坐标指向第一条）必须弃坐标重定位；
    长摘句唯一命中时上下文须含完整摘句。"""
    path = tmp_path / "locate.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    tok = accounts.login("alice", "alice-password-123")
    body = "第一条：付款条件为预付款。第二条：验收标准按国家标准执行。第三条：违约责任照常。"
    wrong_coords = owned.create(tok, filename="错坐标", status="done", text=body,
                                document_version="dv-1",
                                items=[{"id": "i1", "evidence": {
                                    "evidence_id": "ev-wrong", "document_version": "dv-1",
                                    # 引用第二条，坐标却指向第一条（codex 独立复现的形状）
                                    "quote": "验收标准按国家标准执行",
                                    "start": 0, "end": 13, "verification": "verified"}}])
    long_quote_text = ("这是一条非常长的合同条款内容，" * 8).strip()
    long_doc = f"开头介绍。{long_quote_text}结尾说明。"
    long_ref = owned.create(tok, filename="长摘句", status="done", text=long_doc,
                            document_version="dv-1",
                            items=[{"id": "i1", "evidence": {
                                "evidence_id": "ev-long", "document_version": "dv-1",
                                "quote": long_quote_text, "verification": "verified"}}])
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = "/api/local-accounts/contracts"
        # 错坐标：弃用旧坐标重新定位到真摘句（第二段），verified 且坐标正确
        got = a.get(f"{url}/{wrong_coords}/evidence/context",
                    params={"evidence_id": "ev-wrong"}, headers=ah).json()
        assert got["verification"] == "verified" and got["ambiguous"] is False
        assert len(got["snippets"]) == 1
        assert "验收标准按国家标准执行" in got["snippets"][0]["text"]
        # 坐标必须是摘句真实起点（弃错坐标重定位），而非第一条开头
        assert got["snippets"][0]["start"] == body.index("验收标准按国家标准执行")
        assert got["snippets"][0]["end"] == got["snippets"][0]["start"] + len("验收标准按国家标准执行")
        # 长摘句：唯一命中，snippet 完整包含摘句本身
        big = a.get(f"{url}/{long_ref}/evidence/context",
                    params={"evidence_id": "ev-long"}, headers=ah).json()
        assert big["verification"] == "verified"
        assert long_quote_text in big["snippets"][0]["text"]


def test_blind_state_uses_real_engine_llm_error_shape(tmp_path, monkeypatch):
    """codex 组3：引擎 llm_error 的真实形状是 scorecard.unavailable(llm_error)
    + blind_skipped_reason=None + 候选空——必须判 failed，不冒充「已检查无命中」；
    质量对象 available=False 且 reason 缺失时同样按失败处理。"""
    from app.api.routes_local_owned_reviews import _blind_view, _module_view
    real_llm_error = {"scorecard": {"available": False, "reason": "llm_error"},
                      "blind_enabled": True, "blind_skipped_reason": None,
                      "blind_candidates": []}
    blind = _blind_view(real_llm_error)
    assert blind["state"] == "failed" and blind["reason"] == "llm_error"
    no_reason = _module_view({"quality": {"available": False, "observations": []}},
                             "quality", "observations", extra=("observations",))
    assert no_reason["state"] == "failed"  # reason 缺失 ≠ 未运行
    # 对照：真跑过且评分可用、候选空 → 才是 empty
    checked = _blind_view({"scorecard": {"available": True, "total": 40},
                           "blind_enabled": True, "blind_skipped_reason": None,
                           "blind_candidates": []})
    assert checked["state"] == "empty"


def test_verify_question_status_field_passes_through(tmp_path, monkeypatch):
    """codex 组3：核验问题真实字段是 status（pending|confirmed|disputed|rechecked）。"""
    path = tmp_path / "vstatus.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    tok = accounts.login("alice", "alice-password-123")
    rid = owned.create(tok, filename="核验状态", status="done", text=_FULL_TEXT,
                       document_version="dv1",
                       verify={"available": True, "questions": [
                           {"id": "q1", "title": "金额是否含税", "status": "confirmed"},
                           {"id": "q2", "title": "管辖条款", "status": "pending"}]})
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        body = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()
        questions = body["ai"]["verify"]["questions"]
        assert questions[0]["status"] == "confirmed" and questions[1]["status"] == "pending"


def test_whitespace_variant_second_hit_stays_ambiguous(tmp_path, monkeypatch):
    """codex 复核轮3 组1：重复摘句只差空白时不得误报唯一定位——
    唯一性检查用规范化匹配（压缩命中也算数），保留 ambiguous 并列候选。"""
    path = tmp_path / "ws.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    tok = accounts.login("alice", "alice-password-123")
    body = ("甲方应按约定支付货款。第二条：验收标准按国家标准执行。"
            "中间隔一段。第三条：验收标准按 国家标准执行（排版多一个空格）。结尾。")
    rid = owned.create(tok, filename="空白差异", status="done", text=body,
                       document_version="dv-1",
                       items=[{"id": "i1", "evidence": {
                           "evidence_id": "ev-ws", "document_version": "dv-1",
                           "quote": "验收标准按国家标准执行",
                           "start": body.index("验收标准按国家标准执行"),
                           "end": body.index("验收标准按国家标准执行") + len("验收标准按国家标准执行"),
                           # 原票据已如实标注多处命中
                           "verification": "ambiguous"}}])
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        got = a.get(f"/api/local-accounts/contracts/{rid}/evidence/context",
                    params={"evidence_id": "ev-ws"}, headers=ah).json()
        # 坐标处内容对得上也不升级 verified：规范化下两处命中
        assert got["verification"] == "ambiguous" and got["ambiguous"] is True
        assert len(got["snippets"]) == 2
        for snippet in got["snippets"]:
            # 每个候选位置去空白后都确实包含摘句
            import re as _re
            assert "验收标准按国家标准执行" in _re.sub(r"\s+", "", snippet["text"])


def test_scorecard_degraded_incomplete_reason_beats_available(tmp_path, monkeypatch):
    """codex 复核轮3 组2：引擎降级真实形状（scorecard.py postprocess 收尾）——
    available=True 保留参考分数 + reason=incomplete_model_output。补盲视图必须
    判 failed（模型没跑完），不得凭 available=True 判「已检查无命中」。"""
    from app.api.routes_local_owned_reviews import _blind_view
    # 引擎降级产物真实字段形状（postprocess 收尾 degrade_to_score_only + incomplete 标记）
    degraded = {"scorecard": {"available": True, "total": 40, "tier": {"key": "b"},
                              "summary": "规则结果汇总评分 40 分。", "segments": [],
                              "caps_applied": [], "advisory_only": True,
                              "incomplete": True, "reason": "incomplete_model_output"},
                "blind_enabled": True, "blind_skipped_reason": None, "blind_candidates": []}
    blind = _blind_view(degraded)
    assert blind["state"] == "failed" and blind["reason"] == "incomplete_model_output"
    # 对照：真出全量结果（reason 缺失）才允许 empty
    complete = _blind_view({"scorecard": {"available": True, "total": 40, "reason": None},
                            "blind_enabled": True, "blind_skipped_reason": None,
                            "blind_candidates": []})
    assert complete["state"] == "empty"


def test_relocate_branch_also_sees_whitespace_variant_hits(tmp_path, monkeypatch):
    """codex 第二批前置：无坐标旧票据重新定位也必须用规范化匹配——
    空白差异的另一处命中不得漏（重新定位分支与坐标分支同一套匹配）。"""
    path = tmp_path / "reloc.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    tok = accounts.login("alice", "alice-password-123")
    body = ("开头。赔偿方案按合同约定执行。"
            "中间隔开。补充条款：赔偿方案按 合同约定执行（多一个空格）。收尾。")
    rid = owned.create(tok, filename="无坐标旧票据", status="done", text=body,
                       document_version="dv-1",
                       items=[{"id": "i1", "evidence": {
                           # 旧票据：无坐标、verification 只标了 verified（历史误标）
                           "evidence_id": "ev-old", "document_version": "dv-1",
                           "quote": "赔偿方案按合同约定执行",
                           "verification": "verified"}}])
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        got = a.get(f"/api/local-accounts/contracts/{rid}/evidence/context",
                    params={"evidence_id": "ev-old"}, headers=ah).json()
        # 重新定位用规范化匹配：空白差异命中也算，ambiguous + 两处候选
        assert got["verification"] == "ambiguous" and got["ambiguous"] is True
        assert len(got["snippets"]) == 2


# ---------- 第二批：AI 发现状态写口（确认/争议/已阅） ----------

_SEED_TEXT = "甲方应按约定支付货款。乙方应按期交付设备。"


def _seed_observation_review(owned, token):
    """带一条可物化观察（含原文引句）的审查单，返回 (rid, data)。"""
    return owned.create(
        token, filename="确认链合同", status="done", text=_SEED_TEXT,
        document_version="dv-c1", completion="fully_complete",
        items=[{"id": "rule-1", "name": "付款条款", "status": "需关注", "quote": "甲方应按约定支付货款"}],
        quality={"available": True,
                 "observations": [{"dimension": "consistency", "title": "付款周期缺失",
                                   "comment": "未约定付款期限", "quote": "甲方应按约定支付货款",
                                   "clause_id": None,
                                   "evidence": {"evidence_id": "ev-c1", "document_version": "dv-c1",
                                                "quote": "甲方应按约定支付货款",
                                                "start": _SEED_TEXT.index("甲方应按约定支付货款"),
                                                "end": _SEED_TEXT.index("甲方应按约定支付货款") + 11,
                                                "verification": "verified", "parse_source": "quality"}}],
                 "facts": [], "pending_questions": [], "disclaimer": "参谋不是裁判。"})


def test_owned_ai_finding_status_confirm_materialize_and_three_way_consistency(tmp_path, monkeypatch):
    path = tmp_path / "confirm.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin_token, "bobby", "乙", "bobby-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    url = "/api/local-accounts/contracts"
    with client() as a, client() as b:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        bh = _capability_client_headers(b, "bobby", "bobby-password-123", origin)
        # 从详情派生清单拿真实 finding_key（与页面同源）
        finding = a.get(f"{url}/{rid}", headers=ah).json()["ai"]["findings"][0]
        key = finding["finding_key"]
        assert finding["status"] in ("pending", "viewed")
        # 隔离：另一账号写口 404；无 CSRF 403
        assert b.post(f"{url}/{rid}/ai-finding/status", json={"finding_key": key, "status": "confirmed"},
                      headers={**bh, **origin}).status_code == 404
        assert a.post(f"{url}/{rid}/ai-finding/status", json={"finding_key": key, "status": "confirmed"},
                      headers=ah).status_code == 403
        # 确认 → ok + 物化（写请求带 Origin：写路径要求来源与 host 匹配）
        import io as _io

        def _body_of(content):
            from docx import Document as _Doc
            doc = _Doc(_io.BytesIO(content))
            return "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
                cell.text for table in doc.tables for row in table.rows for cell in row.cells)
        # 确认前：正文无物化 AI 发现条目（codex：决定状态随操作更新）
        assert "【AI 发现】" not in _body_of(a.get(f"{url}/{rid}/export", headers=ah).content)
        raw = a.post(f"{url}/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
        assert raw.status_code == 200, raw.text
        resp = raw.json()
        assert resp["ok"] is True and resp["materialized"] is True and resp["item_id"]
        # ①详情回显 confirmed ②物化条目出现在 items ③状态表同库落行（三处一致之详情+表）
        detail = a.get(f"{url}/{rid}", headers=ah).json()
        assert detail["ai"]["findings"][0]["status"] == "confirmed"
        assert any(i.get("finding_key") == key and i.get("tag_source") == "ai_finding"
                   for i in detail["items"])
        with accounts._connect() as conn:
            row = conn.execute("SELECT status FROM ai_finding_status WHERE review_id=? AND finding_key=?",
                               (rid, key)).fetchone()
        assert row is not None and row[0] == "confirmed"
        # ③导出仍 200（状态注入链读同一张表——codex 验收「刷新并重新导出」）
        assert a.get(f"{url}/{rid}/export", headers=ah).status_code == 200
        # 争议 → 物化条目撤回，状态表更新
        resp = a.post(f"{url}/{rid}/ai-finding/status",
                      json={"finding_key": key, "status": "disputed"}, headers={**ah, **origin}).json()
        assert resp["ok"] is True
        detail = a.get(f"{url}/{rid}", headers=ah).json()
        item = next(i for i in detail["items"] if i.get("finding_key") == key)
        assert item["status"] == "已争议撤回"
        # 争议后第三份 Word：confirmed 记录随争议撤回消失（决定状态如实更新）
        after_dispute = _body_of(a.get(f"{url}/{rid}/export", headers=ah).content)
        # 争议后：同一条发现的行翻转为「已争议撤回」，旧「（已确认）」消失
        finding_lines2 = [row for row in after_dispute.split("\n") if "付款周期缺失" in row]
        assert finding_lines2 and any("已争议撤回" in row for row in finding_lines2)
        assert not any("（已确认）" in row for row in finding_lines2)
        # 争议后：决定状态翻转为 disputed，confirmed 记录消失
        # 已阅（恢复）→ 状态表 viewed 盖回
        resp = a.post(f"{url}/{rid}/ai-finding/status",
                      json={"finding_key": key, "status": "viewed"}, headers={**ah, **origin}).json()
        assert resp["ok"] is True
        with accounts._connect() as conn:
            assert conn.execute("SELECT status FROM ai_finding_status WHERE review_id=? AND finding_key=?",
                                (rid, key)).fetchone()[0] == "viewed"
        # Design B：规则条目档位全程未被改动
        assert detail["items"][0]["id"] == "rule-1" and detail["items"][0]["status"] == "需关注"


def test_owned_ai_finding_status_rejects_unanchored_viewpoint_confirm(tmp_path, monkeypatch):
    """观点类发现无原文锚点 → 确认拒绝（同演示版物化判据）。"""
    path = tmp_path / "unanchored.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    # impact 维度 = 观点类（fact_type=False），quote 不在正文中 = 无锚点
    rid = owned.create(alice, filename="观点无锚", status="done", text=_SEED_TEXT,
                       document_version="dv-1",
                       quality={"available": True,
                                "observations": [{"dimension": "impact", "title": "影响未知",
                                                  "comment": "需要人工判断", "quote": "正文里没有这句话",
                                                  "clause_id": None, "evidence": None}],
                                "facts": [], "pending_questions": [], "disclaimer": ""})
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        key = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        resp = a.post(f"/api/local-accounts/contracts/{rid}/ai-finding/status",
                      json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin}).json()
        assert resp["ok"] is False and "原文" in resp["error"]


def test_expired_review_write_gated_and_export_body_matches_page(tmp_path, monkeypatch):
    """codex 复核轮4：①合同过期后写口 404，审查行与状态表都不变；
    ②导出正文核对——报告正文与刷新后的页面、数据库状态一致。"""
    import io as _io
    path = tmp_path / "ttl.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = "/api/local-accounts/contracts"
        key = a.get(f"{url}/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        # 确认（有效期内）：物化 + 状态表落行
        raw = a.post(f"{url}/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
        assert raw.status_code == 200, raw.text
        with accounts._connect() as conn:
            row_before = conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()[0]
            status_before = conn.execute(
                "SELECT status FROM ai_finding_status WHERE review_id=? AND finding_key=?",
                (rid, key)).fetchone()
        assert status_before is not None and status_before[0] == "confirmed"
        # 导出正文核对（codex 复核轮5）：报告正文与刷新后的页面、数据库状态一致
        # ——只断言导出 200 或标题出现都不够，必须核对人工决定的呈现本身
        def _body_of(content):
            from docx import Document as _Doc
            doc = _Doc(_io.BytesIO(content))
            return "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
                cell.text for table in doc.tables for row in table.rows for cell in row.cells)
        after_confirm = _body_of(a.get(f"{url}/{rid}/export", headers=ah).content)
        # 行级断言：同一条发现的行必须带「（已确认）」决定（codex 轮6：钉住
        # 同一条发现的人工决定，报告其他位置的状态字样不参与判定）
        finding_lines = [row for row in after_confirm.split("\n") if "付款周期缺失" in row]
        assert finding_lines and any("（已确认）" in row for row in finding_lines)
        assert not any("已争议撤回" in row for row in finding_lines)
        # 合同过期（默认 TTL 24h：拨老 28h）→ 写口 404，行与状态表都不变
        with accounts._connect() as conn:
            conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                         (time.time() - 1000000, rid))
        expired = a.post(f"{url}/{rid}/ai-finding/status",
                         json={"finding_key": key, "status": "disputed"}, headers={**ah, **origin})
        assert expired.status_code == 404
        # 详情同口径 404（过期对读写一致）
        assert a.get(f"{url}/{rid}", headers=ah).status_code == 404
        with accounts._connect() as conn:
            assert conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()[0] == row_before
            assert conn.execute(
                "SELECT status FROM ai_finding_status WHERE review_id=? AND finding_key=?",
                (rid, key)).fetchone()[0] == "confirmed"  # 状态表不被过期后请求触碰


def test_write_gated_when_ttl_crosses_mid_request(tmp_path, monkeypatch):
    """codex 复核轮6：处理期间刚好跨过期点 → 返回 404，审查行与状态表均保持原样。
    用代理时钟只替换写口模块的 time.time：首次调用（入口 cutoff）返回真实当前
    时间（有效），其后调用（落库前复核）返回远超 TTL 的时刻（已过期）。"""
    from app.api import routes_local_owned_reviews as routes_mod

    path = tmp_path / "cross.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}

    import time as real_time_mod
    real_now = real_time_mod.time()
    calls = {"n": 0}

    # 先完成只读准备（详情/finding_key/行快照），再装代理时钟——时钟第一次
    # 调用必须是写请求入口的 cutoff，不被读请求消耗（codex 复核轮7）
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = "/api/local-accounts/contracts"
        key = a.get(f"{url}/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        with accounts._connect() as conn:
            row_before = conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()[0]

    class _ProxyClock:
        """代理 time 模块：time() 第一次真实、其后跳到 TTL 之外；其余属性透传。
        只挂在写口模块命名空间——旧实现（cutoff 复用入口旧值）在本用例下写口
        返回 200（错误地写入），修复实现返回 404——用例可区分新旧实现。"""

        def time(self):
            calls["n"] += 1
            if calls["n"] <= 1:
                return real_now  # 写请求入口 cutoff：合同仍有效
            return real_now + 100000  # 落库前复核：已跨过期点（24h TTL）

        def __getattr__(self, name):
            return getattr(real_time_mod, name)

    monkeypatch.setattr(routes_mod, "time", _ProxyClock())
    expired = a.post(f"{url}/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
    assert expired.status_code == 404
    assert calls["n"] >= 2, "前置：入口与落库前各取一次时间"
    # 两处数据零变化
    with accounts._connect() as conn:
        assert conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()[0] == row_before
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_finding_status'").fetchone()
        assert has_table is None or conn.execute(
            "SELECT 1 FROM ai_finding_status WHERE review_id=? AND finding_key=?",
            (rid, key)).fetchone() is None  # 状态表零写入（表都不该被建出）


def test_owned_ask_flow_replay_and_isolation(tmp_path, monkeypatch):
    """第二批追问端点：确认→物化→追问（responder 注入）→对话回看→重放幂等
    →资格门→隔离。responder 合成桩（monkeypatch，零真实外发）。"""
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "ask.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin_token, "bobby", "乙", "bobby-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "5")  # 显式预算（默认 0=禁止外发）
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)  # 单例重置（绑定本 tmp 库）
    origin = {"Origin": "http://127.0.0.1:8000"}
    answer_calls = []

    def fake_ask(**kwargs):
        answer_calls.append(kwargs.get("question"))
        return {"ok": True, "answer": {"问题是啥": "未约定付款期限", "建议怎么改": "补充付款期限条款"},
                "raw_text": "raw", "quote_verified": True}

    monkeypatch.setattr("app.services.llm_ask.ask_about_item", fake_ask)
    url = "/api/local-accounts/contracts"
    with client() as a, client() as b:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        bh = _capability_client_headers(b, "bobby", "bobby-password-123", origin)
        # 确认观察发现（物化清单条目）
        key = a.get(f"{url}/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"{url}/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
        assert raw.status_code == 200, raw.text
        item_id = raw.json()["item_id"]
        # 追问（responder 合成）
        resp = a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "付款期限怎么补？",
                                                "request_id": "req-1"}, headers={**ah, **origin}).json()
        assert resp["ok"] is True and resp["status"] == "completed" and resp["turn_no"] == 1
        assert resp["answer"]["建议怎么改"] == "补充付款期限条款"
        assert answer_calls == ["付款期限怎么补？"]
        # 对话回看（刷新恢复；claim_* 不下发）
        _thr = a.get(f"{url}/{rid}/ask/thread", headers=ah)
        assert _thr.status_code == 200, f"DEBUG thread={_thr.status_code} {_thr.text[:200]}"
        thread = _thr.json()["turns"]
        assert len(thread) == 1 and thread[0]["question"] == "付款期限怎么补？"
        assert all(not k.startswith("claim_") for k in thread[0])
        # 重放（同编号同问题）：不再调 responder
        replay = a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "付款期限怎么补？",
                                                  "request_id": "req-1"}, headers={**ah, **origin}).json()
        assert replay["status"] == "replayed" and replay["answer"]["建议怎么改"] == "补充付款期限条款"
        assert answer_calls == ["付款期限怎么补？"]  # 重放零调用
        with accounts._connect() as conn:
            n = conn.execute("SELECT count(*) FROM owned_ask_attempts WHERE outcome='success'").fetchone()[0]
        assert n == 1  # 重放不扣额度（账本 success 恰 1 行）
        # 隔离：bob 读/问一律 404（资格门「通过条目拒绝」由独立用例钉死）
        assert b.get(f"{url}/{rid}/ask/thread", headers=bh).status_code == 404
        assert b.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "？"},
                      headers={**bh, **origin}).status_code == 404
        # 无 CSRF 403（origin 在、CSRF 缺）
        assert a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "？"},
                      headers=origin).status_code == 403
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)


def test_owned_ask_gate_rules_pass_item_conflict(tmp_path, monkeypatch):
    """资格门独立钉：普通「通过」条目追问受控拒绝（fail-closed 同共享口径）。"""
    path = tmp_path / "gate.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = owned.create(alice, filename="通过条目", status="done", text=_SEED_TEXT,
                       document_version="dv-1",
                       items=[{"id": "ok-1", "name": "签署条款", "status": "通过", "quote": "双方签字"}])
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    import app.api.routes_local_owned_reviews as routes_mod
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        resp = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                      json={"item_id": "ok-1", "question": "为什么通过？"},
                      headers={**ah, **origin})
        assert resp.status_code == 409


def test_ask_outbound_budget_gates_zero_and_exhausted_and_revoked(tmp_path, monkeypatch):
    """codex 复核轮8 组1：预算默认 0 / 预算耗尽 / 调用前撤权 → 模型零调用。"""
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "budget.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.delenv("OWNED_ASK_OUTBOUND_BUDGET", raising=False)  # 默认 0=禁止
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    origin = {"Origin": "http://127.0.0.1:8000"}
    calls = []

    def fake_ask(**kwargs):
        calls.append(kwargs.get("question"))
        return {"ok": True, "answer": {"问题是啥": "x"}}

    monkeypatch.setattr("app.services.llm_ask.ask_about_item", fake_ask)
    url = "/api/local-accounts/contracts"
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        key = a.get(f"{url}/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"{url}/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
        item_id = raw.json()["item_id"]
        # 预算 0：failed 态（服务统一安全文案），模型零调用，账本零行
        resp = a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "q1",
                                                "request_id": "rq1"}, headers={**ah, **origin}).json()
        assert resp["ok"] is False and calls == []
        with accounts._connect() as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='owned_ask_attempts'").fetchone()
            assert has_table is None or conn.execute(
                "SELECT count(*) FROM owned_ask_attempts").fetchone()[0] == 0  # 账本零写入（表都不建）
        # 预算耗尽：配 1，第一次成功扣 1，第二次零调用
        monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "1")
        resp2 = a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "q2",
                                                 "request_id": "rq2"}, headers={**ah, **origin}).json()
        assert resp2["ok"] is True and calls == ["q2"]
        resp3 = a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "q3",
                                                 "request_id": "rq3"}, headers={**ah, **origin}).json()
        assert resp3["ok"] is False and calls == ["q2"]  # 耗尽零调用
        with accounts._connect() as conn:
            rows = dict(conn.execute("SELECT request_id, outcome FROM owned_ask_attempts").fetchall())
        assert rows == {"rq2": "success"}
        # 调用前撤权：零调用（T1 mutate 拒 + responder 复核双闸）
        alice if isinstance(alice, str) else None
        admin_token if isinstance(admin_token, str) else None
        with accounts._connect() as conn:
            target = conn.execute("SELECT id FROM account_users WHERE username='alice'").fetchone()[0]
        accounts.set_active(admin_token, target, False)
        resp4 = a.post(f"{url}/{rid}/ask", json={"item_id": item_id, "question": "q4",
                                                 "request_id": "rq4"}, headers={**ah, **origin})
        assert resp4.status_code == 401
        assert calls == ["q2"]  # 撤权后零调用


def test_ask_wrong_origin_and_thread_readonly(tmp_path, monkeypatch):
    """codex 复核轮8 组2：Origin 不匹配不得发起追问；对话回看为纯读。"""
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "origin.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "5")
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    calls = []

    def fake_ask(**kwargs):
        calls.append(kwargs.get("question"))
        return {"ok": True, "answer": {"问题是啥": "x"}}

    monkeypatch.setattr("app.services.llm_ask.ask_about_item", fake_ask)
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123",
                                        {"Origin": "http://127.0.0.1:8000"})
        key = a.get(f"/api/local-accounts/contracts/{rid}",
                    headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"/api/local-accounts/contracts/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"},
                     headers={**ah, **{"Origin": "http://127.0.0.1:8000"}})
        item_id = raw.json()["item_id"]
        # Origin 不匹配 → 403，模型零调用
        bad = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                     json={"item_id": item_id, "question": "q"},
                     headers={"X-CSRF-Token": ah["X-CSRF-Token"],
                              "Origin": "http://evil.example"})
        assert bad.status_code == 403 and calls == []
        # 正确 Origin 追问成功 → 对话回看（纯读）可用
        ok = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                    json={"item_id": item_id, "question": "q"},
                    headers={"X-CSRF-Token": ah["X-CSRF-Token"],
                             "Origin": "http://127.0.0.1:8000"})
        assert ok.status_code == 200
        thread = a.get(f"/api/local-accounts/contracts/{rid}/ask/thread",
                       headers=ah).json()["turns"]
        assert len(thread) == 1 and thread[0]["state"] == "success"


def test_ask_budget_atomic_under_double_reserve_and_timeout_unknown(tmp_path, monkeypatch):
    """codex 复核轮9 组1+组3：①额度只剩 1 时原子预留不被并发击穿；
    ②模型响应超时（异常）→ mark_unknown → 同编号重发被阻止（零二次调用）
    → 用户如实看到「结果未确认」。"""
    from app.api import routes_local_owned_reviews as routes_mod
    from app.services.owned_ask_attempts import (
        OwnedAskAttempts,
        OwnedAskLedgerError,
    )
    path = tmp_path / "atomic.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "1")
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    # ① 原子预留：budget=1，两次串行 reserve_with_budget（同事务语义，
    #    并发由 BEGIN IMMEDIATE 串行化——两次调用即并发双请求的等价序列）
    ledger = OwnedAskAttempts(accounts, ttl_seconds=86400.0)
    first = ledger.reserve_with_budget(alice, rid, request_id="a1",
                                       fingerprint="qh-atomic0001", budget=1)
    assert first["status"] == "reserved"
    second = None
    try:
        ledger.reserve_with_budget(alice, rid, request_id="a2",
                                   fingerprint="qh-atomic0002", budget=1)
    except OwnedAskLedgerError as exc:
        second = exc.code
    assert second == "budget_exceeded"  # 额度不被并发/连续击穿
    # unknown 同样占额度（codex 复核轮9 阻塞1）：调用可能已发出且计费，
    # 标记 unknown 后换编号仍被额度挡住
    ledger.mark_unknown(alice, rid, "a1", first["attempt_id"], first["secret"])
    third = None
    try:
        ledger.reserve_with_budget(alice, rid, request_id="a3",
                                   fingerprint="qh-atomic0003", budget=1)
    except OwnedAskLedgerError as exc:
        third = exc.code
    assert third == "budget_exceeded"
    # ② 超时 → unknown → 同编号重发被阻 + 用户看到「未确认」
    timeout_calls = []

    def timeout_ask(**kwargs):
        timeout_calls.append(kwargs.get("question"))
        raise TimeoutError("模拟模型响应超时（测试注入，无网络）")

    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setattr("app.services.llm_ask.ask_about_item", timeout_ask)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        key = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"/api/local-accounts/contracts/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
        assert raw.status_code == 200
        item_id = raw.json()["item_id"]
        monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "5")
        resp1 = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                       json={"item_id": item_id, "question": "q-timeout", "request_id": "rt1"},
                       headers={**ah, **origin}).json()
        assert resp1["ok"] is False
        assert "未确认" in (resp1.get("error") or "")  # 如实显示结果未确认
        assert timeout_calls == ["q-timeout"]
        # 同编号重发：账本 unknown 冲突 → gate 拦截 → 零二次调用
        resp2 = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                       json={"item_id": item_id, "question": "q-timeout", "request_id": "rt1"},
                       headers={**ah, **origin}).json()
        assert resp2["ok"] is False and "未确认" in (resp2.get("error") or "")
        assert timeout_calls == ["q-timeout"]  # 零二次调用
        with accounts._connect() as conn:
            rows = dict(conn.execute("SELECT request_id, outcome FROM owned_ask_attempts").fetchall())
        # rt1 严格 unknown（不是 failed）；① 段直接预留的 a1 保持 pending 不被推断改写
        assert rows.get("rt1") == "unknown" and rows.get("a1") == "unknown"


def test_ask_thread_readonly_404_after_ttl(tmp_path, monkeypatch):
    """codex 复核轮9 组2：过期合同的对话回看 404，不漏已保存对话。"""
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "ttl-thread.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = owned.create(alice, filename="过期对话", status="done", text=_SEED_TEXT,
                       document_version="dv-1",
                       ask_thread={"turns": [{"turn_no": 1, "request_id": "rq-old",
                                              "item_id": "rule-1", "item_name": "付款条款",
                                              "state": "success", "question": "旧问题",
                                              "created_at": 1.0, "answer": {"问题是啥": "旧答案"},
                                              "raw_text": None, "error": None,
                                              "quote_verified": None, "finished_at": 2.0,
                                              "claim_instance": "i", "claim_op": "o",
                                              "claim_hash": "h"}]})
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        # 有效期内可回看
        thread = a.get(f"/api/local-accounts/contracts/{rid}/ask/thread",
                       headers=ah).json()["turns"]
        assert len(thread) == 1 and thread[0]["question"] == "旧问题"
        # 详情同口径 200
        assert a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).status_code == 200
        # 过期（拨老 28h）→ 回看与详情一致 404，不漏已保存对话
        import time as _t
        with accounts._connect() as conn:
            conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                         (_t.time() - 1000000, rid))
        assert a.get(f"/api/local-accounts/contracts/{rid}/ask/thread",
                     headers=ah).status_code == 404
        assert a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).status_code == 404

def test_ask_real_path_timeout_marks_unknown_once(tmp_path, monkeypatch):
    """codex 复核轮9 阻塞2：真实调用路径超时（llm_client 层注入
    httpx.ReadTimeout，保留 llm_ask 自身异常处理）→ 账本 1 条 unknown
    （非 failed）、同编号重发模型替身零二次调用、API 与对话历史如实
    「结果未确认」。"""
    import httpx as _httpx
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "rto.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "1")  # 最后一份额度（codex 补测场景）
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake")  # 过 Key 门，真实走到 chat 层
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    calls = []

    def timeout_chat(**kwargs):
        calls.append(kwargs.get("user"))
        raise _httpx.ReadTimeout("模拟模型响应超时（测试注入，无网络）")

    monkeypatch.setattr("app.services.llm_client.chat_completion", timeout_chat)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        key = a.get(f"/api/local-accounts/contracts/{rid}",
                    headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"/api/local-accounts/contracts/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"},
                     headers={**ah, **origin})
        assert raw.status_code == 200
        item_id = raw.json()["item_id"]
        # 第一次提交：真实路径超时 → 未确认
        resp1 = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                       json={"item_id": item_id, "question": "q-rto",
                             "request_id": "rto-1"},
                       headers={**ah, **origin}).json()
        assert resp1["ok"] is False
        assert "未确认" in (resp1.get("error") or "")
        assert len(calls) == 1
        # 账本严格 unknown（非 failed）
        with accounts._connect() as conn:
            rows = dict(conn.execute(
                "SELECT request_id, outcome FROM owned_ask_attempts").fetchall())
        assert rows == {"rto-1": "unknown"}
        # 同编号重发：unknown 冲突拦截 → 零二次调用，仍如实未确认
        resp2 = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                       json={"item_id": item_id, "question": "q-rto",
                             "request_id": "rto-1"},
                       headers={**ah, **origin}).json()
        assert resp2["ok"] is False and "未确认" in (resp2.get("error") or "")
        assert len(calls) == 1
        # 对话历史同口径未确认
        thread = a.get(f"/api/local-accounts/contracts/{rid}/ask/thread",
                       headers=ah).json()["turns"]
        assert len(thread) == 1 and "未确认" in (thread[0].get("error") or "")
def test_ask_real_path_success_with_network_only_stub(tmp_path, monkeypatch):
    """codex 复核 800416b：只替换网络响应、保留真实处理代码（原文核验会把
    布尔 quote_verified 写进回答对象）→ 追问必须成功，不得被判失败。"""
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "ask-real.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "3")
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake")  # 过 Key 门，真实走到 chat 层
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    net_raw = json.dumps({
        "风险等级": "中",
        "这条在查啥": "付款期限有没有写清楚",
        "原文在哪": "甲方应按约定支付货款",
        "问题是啥": "只写了按约定支付，没有写明具体的付款期限",
        "建议怎么改": "补充约定付款日期或付款节点",
        "改写稿": "",
        "还想问": "是否以验收合格作为付款前提",
    }, ensure_ascii=False)
    calls = []

    def net_stub(**kwargs):
        calls.append(kwargs.get("user"))
        return net_raw

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        key = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"/api/local-accounts/contracts/{rid}/ai-finding/status",
                     json={"finding_key": key, "status": "confirmed"}, headers={**ah, **origin})
        assert raw.status_code == 200, raw.text
        item_id = raw.json()["item_id"]
        resp = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                      json={"item_id": item_id, "question": "付款期限是怎么约定的",
                            "request_id": "real-1"},
                      headers={**ah, **origin})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True and body["status"] == "completed", body
        assert len(calls) == 1
        thread = a.get(f"/api/local-accounts/contracts/{rid}/ask/thread",
                       headers=ah).json()["turns"]
        assert len(thread) == 1 and thread[0]["state"] == "success"
        answer = thread[0]["answer"]
        assert answer["问题是啥"] == "只写了按约定支付，没有写明具体的付款期限"
        assert answer["建议怎么改"] == "补充约定付款日期或付款节点"
        # 核验标记只在结果外层（回看不泄露内层重复字段）；原文真实命中 → 已核验
        assert "quote_verified" not in answer
        assert thread[0]["quote_verified"] is True
        with accounts._connect() as conn:
            outcomes = dict(conn.execute(
                "SELECT request_id, outcome FROM owned_ask_attempts").fetchall())
        assert outcomes == {"real-1": "success"}
def test_ask_outcome_flags_and_revision_enabled_field(tmp_path, monkeypatch):
    """前端接线对齐（588e0c2 复核后补）：
    ① 额度未开启/已用尽 → 结构化 blocked_reason + 如实文案（不诱导重试）；
    ② 超时 → 响应与对话轮次带结构化 unconfirmed 标记；
    ③ 修改建议聚合状态带 enabled（剩余 0 时区分未开启/已用尽）。"""
    import httpx as _httpx
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "flags.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.delenv("OWNED_ASK_OUTBOUND_BUDGET", raising=False)  # 默认 0=未开启
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake")
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    origin = {"Origin": "http://127.0.0.1:8000"}
    mode = {"v": "ok"}
    calls = []

    def chat_stub(**kwargs):
        calls.append(1)
        if mode["v"] == "timeout":
            raise _httpx.ReadTimeout("模拟模型响应超时（测试注入，无网络）")
        return json.dumps({"风险等级": "中", "这条在查啥": "x", "原文在哪": "甲方应按约定支付货款",
                           "问题是啥": "付款期限未约定", "建议怎么改": "补充付款期限",
                           "改写稿": "", "还想问": ""}, ensure_ascii=False)

    monkeypatch.setattr("app.services.llm_client.chat_completion", chat_stub)
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = f"/api/local-accounts/contracts/{rid}"
        key = a.get(url, headers=ah).json()["ai"]["findings"][0]["finding_key"]
        raw = a.post(f"{url}/ai-finding/status", json={"finding_key": key, "status": "confirmed"},
                     headers={**ah, **origin})
        item_id = raw.json()["item_id"]
        # ① 未开启：结构化 blocked_reason + 文案说明「没有发送」
        r0 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "q0",
                                        "request_id": "qb0"}, headers={**ah, **origin}).json()
        assert r0["status"] == "failed" and r0["outcome"] == "not_sent"
        assert r0["blocked_reason"] == "not_enabled" and "没有发送" in r0["error"]
        assert calls == []
        # ② 已用尽：第一次成功，第二次结构化 exhausted
        monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "1")
        r1 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "q1",
                                        "request_id": "qb1"}, headers={**ah, **origin}).json()
        assert r1["status"] == "completed" and calls == [1]
        r2 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "q2",
                                        "request_id": "qb2"}, headers={**ah, **origin}).json()
        assert r2["outcome"] == "not_sent" and r2["blocked_reason"] == "exhausted"
        assert "已用尽" in r2["error"] and calls == [1]
        # ③ 超时：响应与轮次带结构化 unconfirmed
        monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "5")
        mode["v"] = "timeout"
        r3 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "q3",
                                        "request_id": "qb3"}, headers={**ah, **origin}).json()
        assert r3["unconfirmed"] is True and r3["outcome"] == "unconfirmed"
        assert "未确认" in r3["error"]
        thread = a.get(f"{url}/ask/thread", headers=ah).json()["turns"]
        turn3 = next(t for t in thread if t["request_id"] == "qb3")
        assert turn3["outcome"] == "unconfirmed" and turn3["state"] == "failed"
        # 同编号重发回放：结构化标记随存档返回
        r3b = a.post(f"{url}/ask", json={"item_id": item_id, "question": "q3",
                                         "request_id": "qb3"}, headers={**ah, **origin}).json()
        assert r3b["status"] == "replayed" and r3b["unconfirmed"] is True
        # ④ 修改建议聚合状态带 enabled；剩余 0 时区分未开启/已用尽
        st = a.get(f"{url}/revision", params={"item_id": item_id}, headers=ah).json()
        assert st["enabled"] == {"revision": False, "impact": False}
        assert st["remaining"] == {"revision": 0, "impact": 0}


def test_ask_stale_flags_cleared_and_non_json_unusable(tmp_path, monkeypatch):
    """codex 复核 ca7a49f 返修：
    ① 同编号先被拦截（outcome=not_sent）后成功 → 旧标记随新结局清除；
    ② 模型非 JSON 回答（兜底包装）→ 结构校验失败「未获得有效回答」，
       调用照常计额（settle failed）。"""
    from app.api import routes_local_owned_reviews as routes_mod
    path = tmp_path / "flags2.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_observation_review(owned, alice)
    monkeypatch.delenv("OWNED_ASK_OUTBOUND_BUDGET", raising=False)  # 先未开启
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake")
    monkeypatch.setattr(routes_mod, "_ASK_SERVICE", None)
    origin = {"Origin": "http://127.0.0.1:8000"}
    mode = {"v": "nonjson"}
    calls = []

    def chat_stub(**kwargs):
        calls.append(1)
        if mode["v"] == "nonjson":
            return "这不是 JSON，是一段普通文本回答。"  # 结构校验失败路径
        return json.dumps({"风险等级": "中", "这条在查啥": "x",
                           "原文在哪": "甲方应按约定支付货款", "问题是啥": "付款期限未约定",
                           "建议怎么改": "补充付款期限", "改写稿": "", "还想问": ""},
                          ensure_ascii=False)

    monkeypatch.setattr("app.services.llm_client.chat_completion", chat_stub)
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        url = f"/api/local-accounts/contracts/{rid}"
        key = a.get(url, headers=ah).json()["ai"]["findings"][0]["finding_key"]
        item_id = a.post(f"{url}/ai-finding/status",
                         json={"finding_key": key, "status": "confirmed"},
                         headers={**ah, **origin}).json()["item_id"]
        # ① 同编号：先被未开启拦截（落档 not_sent）
        r0 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "同一编号的问题",
                                        "request_id": "same-1"}, headers={**ah, **origin}).json()
        assert r0["outcome"] == "not_sent" and r0["blocked_reason"] == "not_enabled"
        # 开启额度后，同编号重试 → 成功；旧的 not_sent 标记被清除
        monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "5")
        mode["v"] = "json"
        r1 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "同一编号的问题",
                                        "request_id": "same-1"}, headers={**ah, **origin}).json()
        assert r1["status"] == "completed" and calls == [1]
        assert "outcome" not in r1 and "blocked_reason" not in r1
        thread = a.get(f"{url}/ask/thread", headers=ah).json()["turns"]
        turn = next(t for t in thread if t["request_id"] == "same-1")
        assert turn["state"] == "success" and "outcome" not in turn
        # ② 非 JSON 回答：结构校验失败「未获得有效回答」，调用照常计额
        mode["v"] = "nonjson"
        r2 = a.post(f"{url}/ask", json={"item_id": item_id, "question": "换个问法",
                                        "request_id": "nj-1"}, headers={**ah, **origin}).json()
        assert r2["ok"] is False and r2["status"] == "failed"
        assert "未获得有效回答" in r2["error"]
        assert len(calls) == 2  # 调用已发生
        with accounts._connect() as conn:
            outcomes = dict(conn.execute(
                "SELECT request_id, outcome FROM owned_ask_attempts").fetchall())
        assert outcomes["nj-1"] == "failed"  # 照常结算（不冒充成功）
        thread = a.get(f"{url}/ask/thread", headers=ah).json()["turns"]
        turn2 = next(t for t in thread if t["request_id"] == "nj-1")
        assert turn2["state"] == "failed" and "未获得有效回答" in turn2["error"]


def test_archived_view_applies_filter_before_limit_at_endpoint(tmp_path, monkeypatch):
    """审计 P1-1（2026-12-21 假修复纠偏）：档案区线上路径是本端点的**内联
    SQL**（OwnedReviewStore.list_reviews 无生产调用方）——归档过滤必须在
    LIMIT 之前，否则「最新 limit 条全在工作区」的账号档案区看不到任何归档卷。"""
    path = tmp_path / "isolated.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice_token = accounts.login("alice", "alice-password-123")
    for i in range(55):
        owned.create(alice_token, filename=f"act{i}.txt", status="done")
    archived_ids = []
    for i in range(3):
        rid = owned.create(alice_token, filename=f"arc{i}.txt", status="done")
        archived_ids.append(rid)
    with accounts._connect() as conn, conn:
        for i, rid in enumerate(archived_ids):
            row = conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()
            data = json.loads(row[0])
            data["archived"] = True
            conn.execute("UPDATE reviews SET data=?, created_at=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), time.time() - 5000 - (2 - i), rid))
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        r = a.post("/api/local-accounts/login", json={"username": "alice", "password": "alice-password-123"},
                   headers=origin)
        assert r.status_code == 200
        ah = {"X-CSRF-Token": r.json()["csrf_token"]}
        url = "/api/local-accounts/contracts"
        archived = a.get(url + "?view=archived", headers=ah).json()["reviews"]
        assert [row["id"] for row in archived] == list(reversed(archived_ids))
        active = a.get(url + "?limit=50", headers=ah).json()["reviews"]
        assert len(active) == 50 and all(row["id"] not in archived_ids for row in active)
        # codex P2：归档态必须随详情下发（否则重读后管理条按钮回退「归档」）
        assert a.get(f"{url}/{archived_ids[0]}", headers=ah).json()["archived"] is True
        assert a.get(f"{url}/{active[0]['id']}", headers=ah).json()["archived"] is False


def test_anchor_mismatch_warning_attached_and_clean_case_silent(tmp_path, monkeypatch):
    """盲测整改 P0-3：发现条目声明指向的条款与摘句实际定位条款不一致时，
    详情随行下发 anchor_warning（只警告不改判，证据坐标不动）；一致或
    无条款指向的条目零警告。同时覆盖 materialize 直通模型 clause_id 的
    漏网面（读路径单点收口）。"""
    path = tmp_path / "anchor.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice_token = accounts.login("alice", "alice-password-123")
    clause_index = {"strategy": "paragraph", "count": 1,
                    "clauses": [{"id": "cl-1", "heading": "第一条", "start": 0, "end": 21, "chars": 21}]}
    rid = owned.create(
        alice_token, filename="对位合同", status="done", text=_FULL_TEXT,
        document_version="dv-a", completion="fully_complete",
        items=[{"id": "rule-1", "name": "交付条款", "status": "需关注", "quote": "唯一句子在此"}],
        quality={"available": True,
                 "observations": [
                     {"dimension": "consistency", "title": "错位观察", "comment": "指向与摘句不一致",
                      "quote": "唯一句子在此", "clause_id": "cl-9", "evidence": None},
                     {"dimension": "impact", "title": "对位观察", "comment": "指向一致",
                      "quote": "唯一句子在此", "clause_id": "cl-1", "evidence": None}],
                 "facts": [], "pending_questions": [], "disclaimer": None},
        clause_index=clause_index)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        findings = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()["ai"]["findings"]
        by_title = {f["title"]: f for f in findings}
        assert "不一致，请人工核对" in by_title["错位观察"]["anchor_warning"]
        assert "cl-9" in by_title["错位观察"]["anchor_warning"]
        assert "anchor_warning" not in by_title["对位观察"]


def test_observation_degraded_flag_on_quality_failure(tmp_path, monkeypatch):
    """P1-2：质量层真跑失败 → ai.observation_degraded=True（前端横幅判据）；
    健康或未跑（disabled）→ False。"""
    path = tmp_path / "deg.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice_token = accounts.login("alice", "alice-password-123")
    rid = owned.create(
        alice_token, filename="降级合同", status="done", text="合同正文。",
        quality={"available": False, "reason": "llm_error", "observations": []},
        items=[{"id": "r1", "name": "交付条款", "status": "需关注", "quote": ""}])
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    origin = {"Origin": "http://127.0.0.1:8000"}
    with client() as a:
        ah = _capability_client_headers(a, "alice", "alice-password-123", origin)
        assert a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()["ai"]["observation_degraded"] is True
