"""账户修改建议（revision）+ 连带影响（impact）账户化测试。

设计稿：docs/spec-owned-revision-design-20261205.md（D1-D4 + §6.5）。
codex 下一轮验收重点：选定后主动分析、分析期间换版、刷新回看、Word 导出。
判据口径：额度=已发出或可能已发出的调用占（success/failed/pending/unknown
全占，发送前拦截零扣）；超时=unknown，同编号只回看状态（回放优先于额度）；
模型调用在数据库事务外；正文版别与草案版别分别绑定。
桩注入统一在 llm_client 层（保留调用层自身异常处理，codex 轮9 判据）。
"""
import json
import time

from fastapi.testclient import TestClient

from app.main import app
from app.services.account_store import AccountStore
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_ORIGIN = {"Origin": "http://127.0.0.1:8000"}
_REV_TEXT = ("甲方应按约定支付货款。若乙方违约时应承担违约责任则本合同解除。"
             "特别条款：本条为押金条款。乙方违约时应承担违约责任。")
_C1_END = _REV_TEXT.index("特别条款")


def client():
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))


def _seed_review(owned, token):
    """两条目审查单：rule-1（规则·生成/选定）+ ai-1（AI 发现·影响分析覆盖路径）。"""
    q1 = "甲方应按约定支付货款"
    q2 = "乙方违约时应承担违约责任"
    return owned.create(
        token, filename="修订链合同", status="done", text=_REV_TEXT,
        document_version="dv-r1", completion="fully_complete",
        items=[
            {"id": "rule-1", "name": "付款条款", "status": "需关注", "quote": q1,
             "evidence_start": 0, "evidence_end": len(q1) - 1,
             "primary_clause_id": "c1", "clause_ids": ["c1"]},
            {"id": "ai-1", "name": "违约条款", "status": "需关注", "quote": q2,
             "tag_source": "ai_finding",
             "evidence_start": _REV_TEXT.index(q2, _C1_END),
             "evidence_end": _REV_TEXT.index(q2, _C1_END) + len(q2) - 1,
             "primary_clause_id": "c2", "clause_ids": ["c2"]},
        ],
        clause_index={"clauses": [
            {"id": "c1", "title": "付款与违约", "start": 0, "end": _C1_END},
            {"id": "c2", "title": "特别条款", "start": _C1_END, "end": len(_REV_TEXT)},
        ]})


_REV_STUB_RAW = json.dumps({
    "versions": [
        {"stance": "稳妥", "text": "甲方应于验收后七日内支付货款", "note": "保守口径"},
        {"stance": "平衡", "text": "甲方应于验收后五日内支付货款", "note": "折中口径"},
        {"stance": "进取", "text": "甲方应于验收后三日内支付货款", "note": "激进口径"},
    ],
    "rationale": "按验收节点给付款期设三档",
    "assumptions": [],
}, ensure_ascii=False)

_IMPACT_STUB_RAW = json.dumps({"findings": [{"index": 0, "note": "付款期提前与违约条款衔接"}]},
                              ensure_ascii=False)


def _login_headers(a, name, password):
    r = a.post("/api/local-accounts/login", json={"username": name, "password": password},
               headers=_ORIGIN)
    assert r.status_code == 200
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def _make_env(tmp_path, monkeypatch, *, revision_budget=None, impact_budget=None):
    """独立账户库+环境门；返回 (accounts, owned, alice_token, rid)。"""
    path = tmp_path / "revision.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin_token, "bobby", "乙", "bobby-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = _seed_review(owned, alice)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake")  # 过 Key 门（桩注入在 llm_client 层）
    if revision_budget is not None:
        monkeypatch.setenv("OWNED_REVISION_BUDGET", str(revision_budget))
    else:
        monkeypatch.delenv("OWNED_REVISION_BUDGET", raising=False)
    if impact_budget is not None:
        monkeypatch.setenv("OWNED_IMPACT_BUDGET", str(impact_budget))
    else:
        monkeypatch.delenv("OWNED_IMPACT_BUDGET", raising=False)
    return accounts, owned, alice, rid, admin_token


def _ledger_rows(accounts):
    import sqlite3
    with accounts._connect() as conn:
        try:
            return dict(conn.execute(
                "SELECT request_id, outcome FROM owned_revision_requests").fetchall())
        except sqlite3.OperationalError:
            return {}  # 表未建=零登记


# ---------- 生成链：默认 0 额度 / 成功 / 回放 / 超时 unknown / 占额度 ----------

def test_revision_default_budget_zero_blocks_with_zero_calls(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch)
    calls = []

    def stub(**kwargs):
        calls.append(1)
        return _REV_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                   json={"item_id": "rule-1", "request_id": "rq0"},
                   headers={**ah, **_ORIGIN})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "budget_exceeded" and calls == []
        assert _ledger_rows(accounts) == {}  # 零登记（发送前拦截零扣，D3）


def test_revision_generate_ok_and_same_request_id_replays(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=3)
    calls = []

    def stub(**kwargs):
        calls.append(1)
        return _REV_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r1 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                    json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok" and r1["draft_id"]
        assert r1["document_version"] == "dv-r1"
        assert [v["stance"] for v in r1["draft"]["versions"]] == ["稳妥", "平衡", "进取"]
        # 刷新回看：state 含草案+额度扣减
        st = a.get(f"/api/local-accounts/contracts/{rid}/revision",
                   params={"item_id": "rule-1"}, headers=ah).json()
        assert st["status"] == "ok" and len(st["drafts"]) == 1
        assert st["drafts"][0]["document_version"] == "dv-r1"
        assert st["drafts"][0]["version_changed"] is False
        assert st["remaining"]["revision"] == 2
        assert st["requests"]["revision"]["outcome"] == "success"
        # 同编号重发：回放已有结果，零二次调用（codex：先回放同编号已有结果）
        r2 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                    json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r2["status"] == "ok" and r2.get("replayed") is True
        assert r2["draft_id"] == r1["draft_id"]
        assert len(calls) == 1
        assert _ledger_rows(accounts) == {"rq1": "success"}


def test_revision_timeout_marks_unknown_and_quota_stays_blocked(tmp_path, monkeypatch):
    import httpx
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=1)
    calls = []

    def stub(**kwargs):
        calls.append(1)
        raise httpx.ReadTimeout("模拟超时")

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r1 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                    json={"item_id": "rule-1", "request_id": "rt1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "unconfirmed" and "未确认" in r1["message"]
        assert _ledger_rows(accounts) == {"rt1": "unknown"}
        # state 回看如实透出 unknown（超时不落草案，账本是唯一痕迹）
        st = a.get(f"/api/local-accounts/contracts/{rid}/revision",
                   params={"item_id": "rule-1"}, headers=ah).json()
        assert st["requests"]["revision"]["outcome"] == "unknown"
        assert st["drafts"] == []
        # 同编号重发：回放优先于额度 → 仍如实未确认，零二次调用
        r2 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                    json={"item_id": "rule-1", "request_id": "rt1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r2["status"] == "unconfirmed" and len(calls) == 1
        # 换编号：unknown 占额度（D3）→ budget_exceeded 零调用
        resp3 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                       json={"item_id": "rule-1", "request_id": "rt2"},
                       headers={**ah, **_ORIGIN})
        assert resp3.status_code == 409
        assert len(calls) == 1


# ---------- 选定链 ----------

def test_select_validates_and_binds_document_version(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2)
    monkeypatch.setattr("app.services.llm_client.chat_completion",
                        lambda **kw: _REV_STUB_RAW)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r1 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                    json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        draft_id = r1["draft_id"]
        # 版别无效 → 422
        bad = a.post(f"/api/local-accounts/contracts/{rid}/revision/select",
                     json={"item_id": "rule-1", "draft_id": draft_id,
                           "stance": "激进"}, headers={**ah, **_ORIGIN})
        assert bad.status_code == 422
        # 跨草案 → 404
        nf = a.post(f"/api/local-accounts/contracts/{rid}/revision/select",
                    json={"item_id": "rule-1", "draft_id": "deadbeef",
                          "stance": "平衡"}, headers={**ah, **_ORIGIN})
        assert nf.status_code == 404
        # 正常选定（落选定行绑定正文版别）
        ok = a.post(f"/api/local-accounts/contracts/{rid}/revision/select",
                    json={"item_id": "rule-1", "draft_id": draft_id,
                          "stance": "平衡"}, headers={**ah, **_ORIGIN}).json()
        assert ok["status"] == "selected" and ok["document_version"] == "dv-r1"
        st = a.get(f"/api/local-accounts/contracts/{rid}/revision",
                   params={"item_id": "rule-1"}, headers=ah).json()
        assert st["selected"]["draft_id"] == draft_id
        assert st["selected"]["stance"] == "平衡"
        assert st["selected"]["version_changed"] is False
        assert st["drafts"][0]["is_selected"] is True


# ---------- 影响分析链（D4：先选定再显式分析） ----------

def test_impact_requires_selection_then_covered_binds_versions(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2,
                                                    impact_budget=2)
    mode = {"v": "revision"}

    def stub(**kwargs):
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        # 未选定就分析 → 422，零扣额
        pre = a.post(f"{url}/impact", json={"item_id": "ai-1", "draft_id": "x",
                                            "request_id": "im0"},
                     headers={**ah, **_ORIGIN})
        assert pre.status_code == 422
        assert _ledger_rows(accounts) == {}
        # 生成 → 选定 ai-1 的「平衡」版 → 显式分析
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        mode["v"] = "impact"
        a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                               "draft_id": r1["draft_id"],
                                               "stance": "平衡"},
               headers={**ah, **_ORIGIN})
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN}).json()
        assert im["status"] == "ok" and im["document_version"] == "dv-r1"
        assert im["report"]["selected_stance"] == "平衡"
        # 刷新回看：impact 绑定 (draft, stance, 版别)，全一致=现行
        st = a.get(f"{url}/revision", params={"item_id": "ai-1"}, headers=ah).json()
        assert st["impact"]["state"] == "ok"
        assert st["impact"]["stale"] is False
        assert st["impact"]["version_changed"] is False
        assert st["impact"]["bound"]["stance"] == "平衡"
        assert st["remaining"]["impact"] == 1
        # 同编号回放零二次调用
        mode["v"] = "impact"
        im2 = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                            "draft_id": r1["draft_id"],
                                            "request_id": "im1"},
                     headers={**ah, **_ORIGIN}).json()
        assert im2["status"] == "ok" and im2.get("replayed") is True


def test_impact_uncovered_consumes_no_quota(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=1)
    monkeypatch.setattr("app.services.llm_client.chat_completion",
                        lambda **kw: _REV_STUB_RAW)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        sel = a.post(f"{url}/revision/select",
                     json={"item_id": "rule-1", "draft_id": r1["draft_id"],
                           "stance": "稳妥"}, headers={**ah, **_ORIGIN})
        assert sel.status_code == 200
        # rule-1 无品类词族 → 检索零命中 → 未覆盖：不调 LLM、零扣额（D3）
        im = a.post(f"{url}/impact", json={"item_id": "rule-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "imu"},
                    headers={**ah, **_ORIGIN}).json()
        assert im["status"] == "uncovered"
        assert _ledger_rows(accounts) == {"rq1": "success"}  # impact 零登记


# ---------- 版别一致性 / TTL / 隔离 / 迟到回调 ----------

def test_state_flags_version_mismatch_and_ttl_404(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2,
                                                    impact_budget=2)
    monkeypatch.setattr("app.services.llm_client.chat_completion",
                        lambda **kw: _REV_STUB_RAW)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        a.post(f"{url}/revision/select", json={"item_id": "rule-1",
                                               "draft_id": r1["draft_id"],
                                               "stance": "稳妥"},
               headers={**ah, **_ORIGIN})
        # 分析期间换版（直接改审查单版别模拟）→ 旧结果不挂新版
        with accounts._connect() as conn:
            data_raw = conn.execute("SELECT data FROM reviews WHERE id=?",
                                    (rid,)).fetchone()[0]
        with accounts._connect() as conn, conn:
            updated = json.dumps({**json.loads(data_raw),
                                  "document_version": "dv-r2"}, ensure_ascii=False)
            conn.execute("UPDATE reviews SET data=? WHERE id=?", (updated, rid))
        st = a.get(f"{url}/revision", params={"item_id": "rule-1"}, headers=ah).json()
        assert st["document_version"] == "dv-r2"
        assert st["drafts"][0]["version_changed"] is True
        assert st["selected"]["version_changed"] is True
        # 过期 → 全端点 404（与详情同口径）
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                         (time.time() - 1000000, rid))
        assert a.get(f"{url}/revision", params={"item_id": "rule-1"},
                     headers=ah).status_code == 404
        assert a.post(f"{url}/revision", json={"item_id": "rule-1", "request_id": "rx"},
                      headers={**ah, **_ORIGIN}).status_code == 404


def test_revision_cross_account_isolated(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2)
    with client() as a, client() as b:
        ah = _login_headers(a, "alice", "alice-password-123")
        bh = _login_headers(b, "bobby", "bobby-password-123")
        assert a.get(f"/api/local-accounts/contracts/{rid}/revision",
                     params={"item_id": "rule-1"}, headers=ah).status_code == 200
        # 另一账号读/写一律 404（不泄露存在性）
        assert b.get(f"/api/local-accounts/contracts/{rid}/revision",
                     params={"item_id": "rule-1"}, headers=bh).status_code == 404
        assert b.post(f"/api/local-accounts/contracts/{rid}/revision",
                      json={"item_id": "rule-1", "request_id": "bx"},
                      headers={**bh, **_ORIGIN}).status_code == 404


def test_revocation_midflight_blocks_landing_and_keeps_pending(tmp_path, monkeypatch):
    accounts, owned, alice, rid, admin_token = _make_env(tmp_path, monkeypatch,
                                                         revision_budget=2)
    alice_row = None
    with accounts._connect() as conn:
        alice_row = conn.execute(
            "SELECT id FROM account_users WHERE username='alice'").fetchone()[0]

    def stub(**kwargs):
        # 模型调用期间撤权：事务②核验必须拒绝落库
        accounts.set_active(admin_token, alice_row, False)
        return _REV_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                   json={"item_id": "rule-1", "request_id": "rqm"},
                   headers={**ah, **_ORIGIN})
        assert r.status_code == 401  # 迟到回调被拒：不落库不顶替
        with accounts._connect() as conn:
            assert conn.execute("SELECT count(*) FROM revision_drafts").fetchone()[0] == 0
            # 调用已发生：pending 留待维护（不推断为 failed）
            assert _ledger_rows(accounts) == {"rqm": "pending"}


# ---------- Word 导出：修订章节 + 版别标注 ----------

def test_export_renders_revision_section(tmp_path, monkeypatch):
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2,
                                                    impact_budget=2)
    mode = {"v": "revision"}

    def stub(**kwargs):
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                               "draft_id": r1["draft_id"],
                                               "stance": "平衡"},
               headers={**ah, **_ORIGIN})
        mode["v"] = "impact"
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN}).json()
        assert im["status"] == "ok"
        mode["v"] = "revision"
        # 无修订活动的条目（rule-1 无草案）不占章节；ai-1 渲染选定+牵连
        r = a.get(f"{url}/export", headers=ah)
        assert r.status_code == 200
        import io as _io
        from docx import Document
        doc = Document(_io.BytesIO(r.content))
        body = "\n".join(p.text for p in doc.paragraphs)
        assert "AI 修改建议" in body
        assert "甲方应于验收后五日内支付货款" in body  # 选定的「平衡」版文本
        assert "牵连检查" in body and "付款期提前与违约条款衔接" in body
        assert "违约条款" in body  # item_name


# ---------- codex 复核整改（74dffd4 五条）专项 ----------

def test_calls_logged_to_account_db_shared_zero_write(tmp_path, monkeypatch):
    """整改①：账户合同的模型调用记录只落账户库，共享库零写入。"""
    import sqlite3
    shared_path = tmp_path / "shared-store.sqlite"
    monkeypatch.setenv("STORE_DB_PATH", str(shared_path))
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2)

    def stub(**kwargs):
        # 桩内走真实记账出口（emit 在真实 chat_completion 内部触发），
        # 落库目标由 record_account_db 上下文决定——端到端验证重定向
        from app.services import llm_call_log
        llm_call_log.emit(llm_call_log.LLMCallRecord(
            call_id=llm_call_log.new_call_id(), node="revision",
            provider="deepseek", model="deepseek-test", review_id=rid))
        return _REV_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r1 = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                    json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
    # 共享库：零写入（连表都不该建）
    sconn = sqlite3.connect(str(shared_path))
    tables = {r[0] for r in sconn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    sconn.close()
    assert "llm_calls" not in tables
    # 账户库：revision 调用记录在场且关联本审查编号
    with accounts._connect() as conn:
        rows = conn.execute(
            "SELECT node, review_id, outcome FROM llm_calls").fetchall()
    assert any(r["node"] == "revision" and r["review_id"] == rid
               and r["outcome"] == "success" for r in rows)


def test_request_id_bound_to_item_draft_stance_version(tmp_path, monkeypatch):
    """整改②：请求编号绑定四元组——换检查项/换草案复用同编号一律拒绝回放。"""
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=4,
                                                    impact_budget=4)
    mode = {"v": "revision"}

    def stub(**kwargs):
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        # 同编号换检查项 → 指纹失配 → 409 拒绝（不回放 rule-1 的结果）
        other = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                       headers={**ah, **_ORIGIN})
        assert other.status_code == 409
        # 影响分析：选定草案 A 分析后，换草案 B 复用同编号 → 409
        r2 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq2"},
                    headers={**ah, **_ORIGIN}).json()
        r3 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq3"},
                    headers={**ah, **_ORIGIN}).json()
        a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                               "draft_id": r2["draft_id"],
                                               "stance": "平衡"},
               headers={**ah, **_ORIGIN})
        mode["v"] = "impact"
        im1 = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                            "draft_id": r2["draft_id"],
                                            "request_id": "im1"},
                     headers={**ah, **_ORIGIN}).json()
        assert im1["status"] == "ok"
        # 换选定草案（同版别「平衡」）后复用同编号 → 409 拒绝回放旧分析
        a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                               "draft_id": r3["draft_id"],
                                               "stance": "平衡"},
               headers={**ah, **_ORIGIN})
        im2 = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                            "draft_id": r3["draft_id"],
                                            "request_id": "im1"},
                     headers={**ah, **_ORIGIN})
        assert im2.status_code == 409


def test_landing_recheck_blocks_disabled_item(tmp_path, monkeypatch):
    """整改③：生成途中撤回 AI 发现 → 落库前复核拒绝写入，调用已发生计入额度。"""
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2)

    def stub(**kwargs):
        # 模型调用期间把 ai-1 改成非「需关注」（模拟撤回）
        with accounts._connect() as conn:
            data_raw = conn.execute("SELECT data FROM reviews WHERE id=?",
                                    (rid,)).fetchone()[0]
        data = json.loads(data_raw)
        for it in data["items"]:
            if it["id"] == "ai-1":
                it["status"] = "已争议撤回"
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), rid))
        return _REV_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        r = a.post(f"/api/local-accounts/contracts/{rid}/revision",
                   json={"item_id": "ai-1", "request_id": "rqd"},
                   headers={**ah, **_ORIGIN}).json()
        assert r["status"] == "degraded" and r["reason"] == "item_changed_after_send"
        assert "未写入" in r["message"]
        with accounts._connect() as conn:
            assert conn.execute("SELECT count(*) FROM revision_drafts").fetchone()[0] == 0
        assert _ledger_rows(accounts) == {"rqd": "failed"}  # 调用已发生：占额度


def test_landing_marks_selected_changed(tmp_path, monkeypatch):
    """整改③：分析途中从「平衡」换「进取」→ 旧结果留作所选版别的历史，
    响应明确标记 selected_changed；当前选定版回看不冒充有分析。"""
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=3,
                                                    impact_budget=2)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        monkeypatch.setattr("app.services.llm_client.chat_completion",
                            lambda **kw: _REV_STUB_RAW)
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        r2 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq2"},
                    headers={**ah, **_ORIGIN}).json()
        a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                               "draft_id": r1["draft_id"],
                                               "stance": "平衡"},
               headers={**ah, **_ORIGIN})
        # 分析调用期间换选定（平衡 → 进取/草案2）：挂在 stub 第一次 impact 调用内
        switched = {"done": False}

        def stub_switch(**kwargs):
            if not switched["done"]:
                switched["done"] = True
                resp = a.post(f"{url}/revision/select",
                              json={"item_id": "ai-1", "draft_id": r2["draft_id"],
                                    "stance": "进取"},
                              headers={**ah, **_ORIGIN})
                assert resp.status_code == 200
            return _IMPACT_STUB_RAW

        import app.services.llm_client as _lc
        monkeypatch.setattr(_lc, "chat_completion", stub_switch)
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN}).json()
        assert im["status"] == "ok" and im.get("selected_changed") is True
        # 回看：当前选定（进取/草案2）没有分析——impact 为 None（不冒充）
        st = a.get(f"{url}/revision", params={"item_id": "ai-1"}, headers=ah).json()
        assert st["selected"]["draft_id"] == r2["draft_id"]
        assert st["impact"] is None
        # 平衡版的历史分析仍在（绑定当时的 draft+stance）
        with accounts._connect() as conn:
            row = conn.execute(
                "SELECT stance, draft_id FROM impact_reports").fetchone()
        assert (row["stance"], row["draft_id"]) == ("平衡", r1["draft_id"])


def test_state_requests_filtered_per_item(tmp_path, monkeypatch):
    """整改④：请求历史按检查项筛选（A 项的请求不混入 B 项）；额度按合同汇总。"""
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=3)
    monkeypatch.setattr("app.services.llm_client.chat_completion",
                        lambda **kw: _REV_STUB_RAW)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        # rule-1 回看：有自己的请求历史
        st_a = a.get(f"{url}/revision", params={"item_id": "rule-1"},
                     headers=ah).json()
        assert st_a["requests"]["revision"]["request_id"] == "rq1"
        # ai-1 回看：零请求历史（A 项的不混入）
        st_b = a.get(f"{url}/revision", params={"item_id": "ai-1"},
                     headers=ah).json()
        assert st_b["requests"] == {}
        assert st_b["drafts"] == []
        # 额度仍按合同汇总：ai-1 视角剩余 = 3-1
        assert st_b["remaining"]["revision"] == 2
# ---------- codex 复核 800416b：影响分析发送前核对（两条） ----------

def _bump_document_version(accounts, rid, new_version):
    """直接改审查单正文版本（模拟换版）。"""
    with accounts._connect() as conn:
        data_raw = conn.execute("SELECT data FROM reviews WHERE id=?",
                                (rid,)).fetchone()[0]
    with accounts._connect() as conn, conn:
        updated = json.dumps({**json.loads(data_raw),
                              "document_version": new_version}, ensure_ascii=False)
        conn.execute("UPDATE reviews SET data=? WHERE id=?", (updated, rid))


def test_impact_stale_when_body_reversioned_before_send(tmp_path, monkeypatch):
    """正文已换版，仍拿旧选定草案发起分析 → 提示刷新，零调用零扣额零落档。"""
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=3,
                                                    impact_budget=2)
    calls = []

    def stub(**kwargs):
        calls.append(1)
        return _REV_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        sel = a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                                     "draft_id": r1["draft_id"],
                                                     "stance": "平衡"},
                     headers={**ah, **_ORIGIN})
        assert sel.status_code == 200
        # 换版发生在发起分析**之前**
        _bump_document_version(accounts, rid, "dv-r2")
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN})
        assert im.status_code == 200, im.text
        body = im.json()
        assert body["status"] == "stale" and "刷新" in body["message"]
        assert len(calls) == 1  # 只有那次生成；分析零模型调用
        assert _ledger_rows(accounts) == {"rq1": "success"}  # 分析零扣额
        with accounts._connect() as conn:
            # 旧草案的分析零落档——否则会盖上新版本的标记冒充现行
            assert conn.execute("SELECT count(*) FROM impact_reports").fetchone()[0] == 0
        # 回看：旧选定如实标为历史，没有冒充当前的分析
        st = a.get(f"{url}/revision", params={"item_id": "ai-1"}, headers=ah).json()
        assert st["document_version"] == "dv-r2"
        assert st["selected"]["version_changed"] is True
        assert st["impact"] is None


def test_impact_stale_when_selection_switched_during_locating(tmp_path, monkeypatch):
    """定位关联条款期间（模型调用之前）换了选定版别 → 提示刷新，零调用零扣额。"""
    import app.services.owned_revision as ormod
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=3,
                                                    impact_budget=2)
    mode = {"v": "revision"}
    calls = []

    def stub(**kwargs):
        calls.append(mode["v"])
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    holder = {"done": False}
    real_locate = ormod.find_related_clauses

    def switching_locate(*args, **kwargs):
        if not holder["done"]:
            holder["done"] = True
            resp = holder["client"].post(
                f"/api/local-accounts/contracts/{rid}/revision/select",
                json={"item_id": "ai-1", "draft_id": holder["draft2"],
                      "stance": "进取"},
                headers=holder["headers"])
            assert resp.status_code == 200
        return real_locate(*args, **kwargs)

    monkeypatch.setattr(ormod, "find_related_clauses", switching_locate)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        r2 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq2"},
                    headers={**ah, **_ORIGIN}).json()
        sel = a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                                     "draft_id": r1["draft_id"],
                                                     "stance": "平衡"},
                     headers={**ah, **_ORIGIN})
        assert sel.status_code == 200
        holder.update(client=a, draft2=r2["draft_id"], headers={**ah, **_ORIGIN})
        mode["v"] = "impact"
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN})
        assert im.status_code == 200, im.text
        body = im.json()
        assert body["status"] == "stale" and "刷新" in body["message"]
        assert "impact" not in calls  # 模型零调用
        assert _ledger_rows(accounts) == {"rq1": "success", "rq2": "success"}
        with accounts._connect() as conn:
            assert conn.execute("SELECT count(*) FROM impact_reports").fetchone()[0] == 0
        st = a.get(f"{url}/revision", params={"item_id": "ai-1"}, headers=ah).json()
        assert st["selected"]["draft_id"] == r2["draft_id"]
        assert st["impact"] is None
# ---------- codex 复核 588e0c2：定位后两个出口共用同一次发送前核验 ----------

def _withdraw_ai_finding(accounts, rid, item_id):
    """把指定检查项改成非「需关注」（模拟 AI 发现被撤回）。"""
    with accounts._connect() as conn:
        data_raw = conn.execute("SELECT data FROM reviews WHERE id=?",
                                (rid,)).fetchone()[0]
    data = json.loads(data_raw)
    for it in data["items"]:
        if it["id"] == item_id:
            it["status"] = "已争议撤回"
    with accounts._connect() as conn, conn:
        conn.execute("UPDATE reviews SET data=? WHERE id=?",
                     (json.dumps(data, ensure_ascii=False), rid))


def test_uncovered_exit_rechecks_selection_before_writing(tmp_path, monkeypatch):
    """定位期间换了选定版别且最终没找到关联条款 → 提示刷新，
    零调用、零扣额、零报告写入（旧实现会为旧请求写入一条「未覆盖」）。"""
    import app.services.owned_revision as ormod
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2,
                                                    impact_budget=2)
    mode = {"v": "revision"}
    calls = []

    def stub(**kwargs):
        calls.append(mode["v"])
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    holder = {"done": False}
    real_locate = ormod.find_related_clauses

    def switching_locate(*args, **kwargs):
        if not holder["done"]:
            holder["done"] = True
            resp = holder["client"].post(
                f"/api/local-accounts/contracts/{rid}/revision/select",
                json={"item_id": "rule-1", "draft_id": holder["draft"],
                      "stance": "稳妥"},
                headers=holder["headers"])
            assert resp.status_code == 200
        return real_locate(*args, **kwargs)

    monkeypatch.setattr(ormod, "find_related_clauses", switching_locate)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "rule-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        sel = a.post(f"{url}/revision/select", json={"item_id": "rule-1",
                                                     "draft_id": r1["draft_id"],
                                                     "stance": "平衡"},
                     headers={**ah, **_ORIGIN})
        assert sel.status_code == 200
        holder.update(client=a, draft=r1["draft_id"], headers={**ah, **_ORIGIN})
        mode["v"] = "impact"
        im = a.post(f"{url}/impact", json={"item_id": "rule-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN})
        assert im.status_code == 200, im.text
        body = im.json()
        assert body["status"] == "stale" and "刷新" in body["message"]
        assert body.get("report") is None
        assert "impact" not in calls  # 模型零调用
        assert _ledger_rows(accounts) == {"rq1": "success"}  # 分析零扣额
        with accounts._connect() as conn:
            assert conn.execute("SELECT count(*) FROM impact_reports").fetchone()[0] == 0
        st = a.get(f"{url}/revision", params={"item_id": "rule-1"}, headers=ah).json()
        assert st["selected"]["stance"] == "稳妥"
        assert st["impact"] is None


def test_quota_exit_rechecks_item_before_sending(tmp_path, monkeypatch):
    """定位期间 AI 发现被撤回（发送前）→ 提示刷新，零调用零扣额
    （旧实现仍调用模型并扣 1 次额度，直到落库才拦住）。"""
    import app.services.owned_revision as ormod
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=2,
                                                    impact_budget=2)
    mode = {"v": "revision"}
    calls = []

    def stub(**kwargs):
        calls.append(mode["v"])
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    holder = {"done": False}
    real_locate = ormod.find_related_clauses

    def withdrawing_locate(*args, **kwargs):
        if not holder["done"]:
            holder["done"] = True
            _withdraw_ai_finding(accounts, rid, "ai-1")
        return real_locate(*args, **kwargs)

    monkeypatch.setattr(ormod, "find_related_clauses", withdrawing_locate)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        sel = a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                                     "draft_id": r1["draft_id"],
                                                     "stance": "平衡"},
                     headers={**ah, **_ORIGIN})
        assert sel.status_code == 200
        mode["v"] = "impact"
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN})
        assert im.status_code == 200, im.text
        body = im.json()
        assert body["status"] == "stale" and body["reason"] == "item_changed"
        assert "刷新" in body["message"]
        assert "impact" not in calls  # 模型零调用（关联条款已定位到也不发）
        assert _ledger_rows(accounts) == {"rq1": "success"}  # 零扣额
        with accounts._connect() as conn:
            assert conn.execute("SELECT count(*) FROM impact_reports").fetchone()[0] == 0
# ---------- 已有账户库升级兼容（codex D1：已有账户库用迁移测试验证兼容） ----------

def test_existing_account_db_with_shared_schema_tables_upgrades_in_place(tmp_path, monkeypatch):
    """已有账户库里带旧（共享版）结构的修订表——迁移副本的形态，没有
    document_version 列。新代码读不报错、首次写入时幂等补列、流程照常；
    旧版留下的选定行如实标为历史（版别未登记），不冒充现行。"""
    import sqlite3 as _sq
    from app.services import impact as _impact
    from app.services import remediation_budget as _rb
    from app.services import revision as _rev
    accounts, owned, alice, rid, _admin = _make_env(tmp_path, monkeypatch,
                                                    revision_budget=3, impact_budget=2)
    db = str(accounts.path)
    # 用共享模块自己的建表逻辑造出旧结构（与迁移副本同源），并留一条
    # 旧版的选定行（当时不登记正文版别）
    with monkeypatch.context() as scoped:
        scoped.setenv("STORE_DB_PATH", db)
        with _rev._connect():
            pass
    conn = _sq.connect(db)
    try:
        with conn:
            conn.execute(_impact._SELECTED_DDL)
            conn.execute(_impact._IMPACT_REPORTS_DDL)
            _rb._create(conn)
            conn.execute(
                "INSERT INTO selected_drafts (review_id,item_id,draft_id,stance,selected_at)"
                " VALUES (?,?,?,?,?)", (rid, "ai-1", "legacy-draft", "平衡", 1.0))
        for table in ("revision_drafts", "selected_drafts", "impact_reports"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert "document_version" not in cols, table  # 确实是旧结构
    finally:
        conn.close()
    mode = {"v": "revision"}

    def stub(**kwargs):
        return _REV_STUB_RAW if mode["v"] == "revision" else _IMPACT_STUB_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", stub)
    with client() as a:
        ah = _login_headers(a, "alice", "alice-password-123")
        url = f"/api/local-accounts/contracts/{rid}"
        # 旧结构、尚未写入：读口不报错；旧选定行如实标为历史
        before = a.get(f"{url}/revision", params={"item_id": "ai-1"}, headers=ah)
        assert before.status_code == 200, before.text
        assert before.json()["drafts"] == []
        assert before.json()["selected"] == {
            "draft_id": "legacy-draft", "stance": "平衡",
            "document_version": "", "version_changed": True}
        # 首次写入：幂等补列后流程照常
        r1 = a.post(f"{url}/revision", json={"item_id": "ai-1", "request_id": "rq1"},
                    headers={**ah, **_ORIGIN}).json()
        assert r1["status"] == "ok"
        sel = a.post(f"{url}/revision/select", json={"item_id": "ai-1",
                                                     "draft_id": r1["draft_id"],
                                                     "stance": "平衡"},
                     headers={**ah, **_ORIGIN})
        assert sel.status_code == 200, sel.text
        mode["v"] = "impact"
        im = a.post(f"{url}/impact", json={"item_id": "ai-1",
                                           "draft_id": r1["draft_id"],
                                           "request_id": "im1"},
                    headers={**ah, **_ORIGIN}).json()
        assert im["status"] == "ok"
        st = a.get(f"{url}/revision", params={"item_id": "ai-1"}, headers=ah).json()
        assert st["selected"]["version_changed"] is False
        assert st["impact"]["state"] == "ok" and st["impact"]["version_changed"] is False
        assert a.get(f"{url}/export", headers=ah).status_code == 200
    conn = _sq.connect(db)
    try:
        for table in ("revision_drafts", "selected_drafts", "impact_reports",
                      "owned_revision_requests"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert "document_version" in cols or table == "owned_revision_requests", table
        # 旧版选定行已被本次选定替换（同一检查项只保留一个当前选定）
        rows = conn.execute(
            "SELECT draft_id, document_version FROM selected_drafts WHERE item_id='ai-1'"
        ).fetchall()
        assert [tuple(r) for r in rows] == [(r1["draft_id"], "dv-r1")]
    finally:
        conn.close()
