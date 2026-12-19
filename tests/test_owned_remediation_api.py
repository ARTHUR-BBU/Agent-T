"""账户补写（remediate）账户化测试。

设计记录：docs/spec-owned-remediate-design-20261206.md。
桩注入统一在 llm_client 层（只替换网络响应，保留提示词/Schema 校验/
后处理/额度与锁协议的真实代码）。
"""
import io
import json
import sqlite3
import threading
import time

from fastapi.testclient import TestClient

from app.main import app
from app.services import llm_remediate, remediation_budget
from app.services.account_store import AccountStore
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_ORIGIN = {"Origin": "http://127.0.0.1:8000"}
_TEXT = "甲方应按约定支付货款。乙方应按期交付设备。设备验收合格后，双方签署验收单。"
_ITEMS = [
    {"id": "payment", "name": "付款安排", "status": "未找到"},
    {"id": "term", "name": "合同期限", "status": "未找到"},
    {"id": "signature", "name": "签署与盖章", "status": "未找到"},
    {"id": "subject", "name": "合同主体", "status": "未找到"},
    {"id": "blind-1", "name": "清单外疑点", "status": "未找到", "tag_source": "blind"},
    {"id": "rule-1", "name": "交付条款", "status": "需关注", "quote": "乙方应按期交付设备"},
]
_DRAFT_TEXT = "甲方应在____（待填写：付款期限）内支付货款。"
_DRAFT_RAW = json.dumps({
    "elsewhere": {"found": False, "summary": "", "quotes": []},
    "draft": {"needed": True, "clause_draft": _DRAFT_TEXT,
              "placement": "建议放在付款条款之后。", "related": [], "blanks": ["付款期限"]},
}, ensure_ascii=False)
_ELSEWHERE_RAW = json.dumps({
    "elsewhere": {"found": True, "summary": "合同已就付款作出约定",
                  "quotes": ["甲方应按约定支付货款"]},
    "draft": {"needed": False, "clause_draft": "", "placement": "", "related": [], "blanks": []},
}, ensure_ascii=False)


def client():
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))


def _login_headers(c, name="alice", password="alice-password-123"):
    r = c.post("/api/local-accounts/login", json={"username": name, "password": password},
               headers=_ORIGIN)
    assert r.status_code == 200
    return {"X-CSRF-Token": r.json()["csrf_token"]}


def _make_env(tmp_path, monkeypatch, *, budget=None, text=_TEXT, items=None, name="remediate"):
    """独立账户库+环境门；返回 (accounts, alice_token, rid)。budget=None → 不配置（默认 0）。"""
    path = tmp_path / f"{name}.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin_token, "bobby", "乙", "bobby-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    rid = owned.create(
        alice, filename="补写合同", status="done", text=text,
        document_version="dv-m1", category="procurement",
        items=items if items is not None else _ITEMS)
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake")  # 过 Key 门，真实走到 chat 层
    if budget is None:
        monkeypatch.delenv("OWNED_REMEDIATION_CALL_BUDGET", raising=False)
    else:
        monkeypatch.setenv("OWNED_REMEDIATION_CALL_BUDGET", str(budget))
    return accounts, alice, rid


def _stub(monkeypatch, raw, calls):
    def net_stub(**kwargs):
        calls.append(kwargs.get("user"))
        return raw
    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    return net_stub


def _calls_rows(accounts):
    with accounts._connect() as conn:
        try:
            return {r["item_id"]: (r["attempts"], r["reserved_calls"], r["state"])
                    for r in conn.execute(
                        "SELECT item_id, attempts, reserved_calls, state"
                        " FROM remediation_calls").fetchall()}
        except sqlite3.OperationalError:
            return {}  # 表未建=零登记


def _row_data(accounts, rid):
    with accounts._connect() as conn:
        return json.loads(conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()[0])


def _update_item(accounts, rid, item_id, **fields):
    data = _row_data(accounts, rid)
    for it in data["items"]:
        if it["id"] == item_id:
            it.update(fields)
    with accounts._connect() as conn, conn:
        conn.execute("UPDATE reviews SET data=? WHERE id=?",
                     (json.dumps(data, ensure_ascii=False), rid))


# ---------- 默认额度 0：一般条目零调用；负清单仍给行动指引 ----------

def test_default_budget_zero_blocks_model_but_guidance_works(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch)
    calls = []
    _stub(monkeypatch, _DRAFT_RAW, calls)
    with client() as a:
        ah = _login_headers(a)
        url = f"/api/local-accounts/contracts/{rid}/items"
        general = a.post(f"{url}/payment/remediate", headers={**ah, **_ORIGIN})
        assert general.status_code == 200, general.text
        body = general.json()
        assert body["ok"] is False and body["mode"] == "error" and "未开启" in body["error"]
        assert calls == [] and _calls_rows(accounts) == {}  # 零调用零登记
        # 负清单类目：零模型的行动指引不受额度影响
        guidance = a.post(f"{url}/signature/remediate", headers={**ah, **_ORIGIN}).json()
        assert guidance["ok"] is True and guidance["mode"] == "guidance"
        assert "签署" in guidance["guidance"] and guidance["draft"] is not None
        assert calls == [] and _calls_rows(accounts) == {}
        # 行动指引入档，刷新详情可回看；检查项档位不变
        detail = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()
        assert detail["remediations"]["signature"]["mode"] == "guidance"
        assert {it["id"]: it["status"] for it in detail["items"]}["signature"] == "未找到"


# ---------- 成功路径：草稿入档/缓存/档位不变/详情回看/Word 导出 ----------

def test_generate_draft_cached_detail_and_export(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    calls = []
    _stub(monkeypatch, _DRAFT_RAW, calls)
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}"
        first = a.post(f"{base}/items/payment/remediate", headers={**ah, **_ORIGIN})
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["ok"] is True and body["mode"] == "draft" and body["adopted"] is False
        assert body["draft"]["clause_draft"] == _DRAFT_TEXT
        assert body["quote_verified"] is False  # 查证未命中：不冒充已核验
        # 重复请求命中缓存：零二次调用，结果一致
        again = a.post(f"{base}/items/payment/remediate", headers={**ah, **_ORIGIN}).json()
        assert again["mode"] == "draft" and again["draft"]["clause_draft"] == _DRAFT_TEXT
        assert len(calls) == 1
        # 额度：一次尝试、一次调用、终态 success
        assert _calls_rows(accounts) == {"payment": (1, 1, "success")}
        # 档位不变（铁律）；详情回看
        detail = a.get(base, headers=ah).json()
        assert {it["id"]: it["status"] for it in detail["items"]}["payment"] == "未找到"
        assert detail["remediations"]["payment"]["mode"] == "draft"
        assert "blind-1" not in detail["remediations"]
        # 标记选用后导出：补充参考一节含草稿正文与选用状态
        adopted = a.post(f"{base}/items/payment/remediate/adopt",
                         json={"expected_draft": _DRAFT_TEXT}, headers={**ah, **_ORIGIN})
        assert adopted.status_code == 200 and adopted.json()["adopted"] is True
        exported = a.get(f"{base}/export", headers=ah)
        assert exported.status_code == 200
        from docx import Document
        doc = Document(io.BytesIO(exported.content))
        text = "\n".join(p.text for p in doc.paragraphs)
        assert "补充参考记录" in text and "付款安排｜补充草稿" in text
        assert _DRAFT_TEXT in text and "用户已选用（系统未验证）" in text


# ---------- 写在别处 + 看原文 ----------

def test_elsewhere_result_and_context_endpoint(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    calls = []
    _stub(monkeypatch, _ELSEWHERE_RAW, calls)
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items"
        res = a.post(f"{base}/payment/remediate", headers={**ah, **_ORIGIN}).json()
        assert res["ok"] is True and res["mode"] == "elsewhere"
        assert res["quote_verified"] is True
        assert res["elsewhere"]["context_available"] is True
        assert res["draft"]["needed"] is False  # 两步联动：查证命中不出草稿
        ctx = a.get(f"{base}/payment/remediate/context/0", headers=ah)
        assert ctx.status_code == 200, ctx.text
        view = ctx.json()
        assert view["status"] == "verified" and "甲方应按约定支付货款" in view["match"]
        assert view["before"] == "" and view["after"].endswith("。")  # 摘句周围的有限原文
        # 越界索引 / 没有查证记录的条目 → 404
        assert a.get(f"{base}/payment/remediate/context/1", headers=ah).status_code == 404
        assert a.get(f"{base}/term/remediate/context/0", headers=ah).status_code == 404
        # 负清单条目没有可查看的查证原文
        assert a.get(f"{base}/signature/remediate/context/0", headers=ah).status_code == 404


# ---------- 调整草稿与标记选用 ----------

def test_edit_and_adopt_flow_with_optimistic_concurrency(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    _stub(monkeypatch, _DRAFT_RAW, [])
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        assert a.post(base, headers={**ah, **_ORIGIN}).json()["mode"] == "draft"
        # 过期页面的文本（expected_draft 不符）→ 409，不覆盖
        stale = a.post(f"{base}/edit", json={"clause_draft": "过期页面文本",
                                             "expected_draft": "别的草稿"},
                       headers={**ah, **_ORIGIN})
        assert stale.status_code == 409 and "刷新" in stale.json()["detail"]
        # 空文本 → 422
        assert a.post(f"{base}/edit", json={"clause_draft": "   ", "expected_draft": _DRAFT_TEXT},
                      headers={**ah, **_ORIGIN}).status_code == 422
        # 选用 → 再次生成返回缓存且保留选用状态
        assert a.post(f"{base}/adopt", json={"expected_draft": _DRAFT_TEXT},
                      headers={**ah, **_ORIGIN}).json()["adopted"] is True
        assert a.post(base, headers={**ah, **_ORIGIN}).json()["adopted"] is True
        # 已选用后调整：旧文本进入历史选用，选用状态回落
        edited = a.post(f"{base}/edit", json={"clause_draft": "甲方应在收货后付款。",
                                              "expected_draft": _DRAFT_TEXT},
                        headers={**ah, **_ORIGIN}).json()
        assert edited["ok"] is True and edited["user_edited"] is True and edited["adopted"] is False
        assert edited["draft"]["clause_draft"] == "甲方应在收货后付款。"
        assert edited["draft"]["blanks"] == [] and edited["draft"]["placement"] == ""
        entry = _row_data(accounts, rid)["remediations"]["payment"]
        assert entry["initial_draft"]["clause_draft"] == _DRAFT_TEXT
        assert entry["past_adoptions"] == [{"clause_draft": _DRAFT_TEXT,
                                            "adopted_at": entry["past_adoptions"][0]["adopted_at"]}]
        # 存储里的档位不变
        assert {it["id"]: it["status"] for it in _row_data(accounts, rid)["items"]}["payment"] == "未找到"
        # 没有草稿的条目：调整/选用均 409
        assert a.post(f"{base.replace('payment', 'term')}/edit",
                      json={"clause_draft": "x", "expected_draft": ""},
                      headers={**ah, **_ORIGIN}).status_code == 409
        assert a.post(f"{base.replace('payment', 'term')}/adopt",
                      json={"expected_draft": "x"},
                      headers={**ah, **_ORIGIN}).status_code == 409


# ---------- 发送前核验：额度按最坏路径、同一事务 ----------

def test_pre_send_budget_covers_worst_path_atomically(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=1)
    calls = []
    _stub(monkeypatch, _DRAFT_RAW, calls)
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items"
        assert a.post(f"{base}/payment/remediate", headers={**ah, **_ORIGIN}).json()["mode"] == "draft"
        # 额度已用完：另一条目零调用零登记
        second = a.post(f"{base}/term/remediate", headers={**ah, **_ORIGIN})
        assert second.status_code == 409 and len(calls) == 1
        assert set(_calls_rows(accounts)) == {"payment"}
    # 长合同需 3 次调用（两段查证+生成），额度只够 2 → 发送前拦截，一次都不发
    long_text = "合同条款内容。" * 1100
    accounts2, _alice2, rid2 = _make_env(tmp_path, monkeypatch, budget=2, text=long_text, name="long")
    assert llm_remediate.calls_needed(long_text) == 3
    calls2 = []
    _stub(monkeypatch, _DRAFT_RAW, calls2)
    with client() as b:
        bh = _login_headers(b)
        res = b.post(f"/api/local-accounts/contracts/{rid2}/items/payment/remediate",
                     headers={**bh, **_ORIGIN})
        assert res.status_code == 409 and "额度" in res.json()["detail"]
        assert calls2 == [] and _calls_rows(accounts2) == {}


def test_pre_send_rejects_item_or_body_changed_before_reservation(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    calls = []
    _stub(monkeypatch, _DRAFT_RAW, calls)
    real_needed = llm_remediate.calls_needed

    def change_item_then_count(text):
        # 读事务之后、预留事务之前：条目状态变化
        _update_item(accounts, rid, "payment", status="需关注")
        return real_needed(text)

    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        monkeypatch.setattr(llm_remediate, "calls_needed", change_item_then_count)
        res = a.post(base, headers={**ah, **_ORIGIN})
        assert res.status_code == 409
        assert calls == [] and _calls_rows(accounts) == {}  # 零调用零登记

    def bump_version_then_count(text):
        data = _row_data(accounts, rid)
        data["document_version"] = "dv-m2"
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), rid))
        return real_needed(text)

    with client() as b:
        bh = _login_headers(b)
        monkeypatch.setattr(llm_remediate, "calls_needed", bump_version_then_count)
        res = b.post(base.replace("payment", "term"), headers={**bh, **_ORIGIN})
        assert res.status_code == 409 and "刷新" in res.json()["detail"]
        assert calls == [] and _calls_rows(accounts) == {}


# ---------- 落库前核验：调用期间条目/正文变化 → 不写入 ----------

def test_landing_rejects_item_or_body_changed_during_call(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    calls = []

    def net_stub(**kwargs):
        calls.append(1)
        _update_item(accounts, rid, "payment", status="需关注")
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items"
        res = a.post(f"{base}/payment/remediate", headers={**ah, **_ORIGIN}).json()
        assert res["ok"] is False and res["mode"] == "error" and "未写入" in res["error"]
        assert "payment" not in _row_data(accounts, rid).get("remediations", {})
        # 调用已发生：额度照常计入，任务收口为失败（不停留在处理中）
        assert _calls_rows(accounts) == {"payment": (1, 1, "failed")}

    def net_stub_version(**kwargs):
        calls.append(1)
        data = _row_data(accounts, rid)
        data["document_version"] = "dv-m9"
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), rid))
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub_version)
    with client() as b:
        bh = _login_headers(b)
        res = b.post(f"/api/local-accounts/contracts/{rid}/items/term/remediate",
                     headers={**bh, **_ORIGIN}).json()
        assert res["ok"] is False and "未写入" in res["error"]
        assert "term" not in _row_data(accounts, rid).get("remediations", {})
        assert _calls_rows(accounts)["term"] == (1, 1, "failed")


# ---------- 并发与中断 ----------

def test_second_submit_while_processing_makes_no_second_call(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow_stub(**kwargs):
        calls.append(1)
        started.set()
        assert release.wait(20)
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", slow_stub)
    with client() as a, client() as b:
        ah, bh = _login_headers(a), _login_headers(b)
        url = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        box = {}
        worker = threading.Thread(
            target=lambda: box.update(first=a.post(url, headers={**ah, **_ORIGIN})))
        worker.start()
        try:
            assert started.wait(20)
            second = b.post(url, headers={**bh, **_ORIGIN})
            assert second.status_code == 409 and "处理" in second.json()["detail"]
        finally:
            release.set()
            worker.join(30)
        assert box["first"].status_code == 200 and box["first"].json()["mode"] == "draft"
        assert len(calls) == 1  # 同一条目处理中：模型只调一次


def test_interrupted_task_is_not_resent_until_user_retries(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    # 遗留的「处理中」任务：持锁进程已退出（lock_version=1），已发出 1 次调用
    with accounts._connect() as conn, conn:
        remediation_budget._create(conn)
        conn.execute(
            "INSERT INTO remediation_calls (review_id,item_id,attempts,reserved_calls,state,"
            "lock_version,active_reserved,started_calls,generation_token)"
            " VALUES (?,?,1,1,'processing',1,1,1,'gone')", (rid, "payment"))
    calls = []
    _stub(monkeypatch, _DRAFT_RAW, calls)
    with client() as a:
        ah = _login_headers(a)
        url = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        warned = a.post(url, headers={**ah, **_ORIGIN})
        assert warned.status_code == 409 and "已中断" in warned.json()["detail"]
        assert calls == []  # 不自动重发
        # 已发出的调用不返还；未发出的额度释放
        assert _calls_rows(accounts)["payment"] == (1, 1, "interrupted")
        # 用户显式重试：新的尝试，已中断的那次仍计入额度
        retried = a.post(url, headers={**ah, **_ORIGIN}).json()
        assert retried["mode"] == "draft" and len(calls) == 1
        assert _calls_rows(accounts)["payment"] == (2, 2, "success")


# ---------- 资格拒绝 / 隔离 / 过期 / 记账 ----------

def test_generate_rejects_ineligible_items_with_zero_calls(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    calls = []
    _stub(monkeypatch, _DRAFT_RAW, calls)
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items"
        assert a.post(f"{base}/blind-1/remediate", headers={**ah, **_ORIGIN}).status_code == 409
        assert a.post(f"{base}/rule-1/remediate", headers={**ah, **_ORIGIN}).status_code == 409
        assert a.post(f"{base}/no-such-item/remediate", headers={**ah, **_ORIGIN}).status_code == 404
        # 审查未完成
        _update_item(accounts, rid, "payment", status="未找到")
        data = _row_data(accounts, rid)
        data["status"] = "processing"
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), rid))
        busy = a.post(f"{base}/payment/remediate", headers={**ah, **_ORIGIN})
        assert busy.status_code == 409 and "尚未完成" in busy.json()["detail"]
        assert calls == [] and _calls_rows(accounts) == {}
        # 错误的来源（Origin 不匹配）→ 403 零调用
        bad = a.post(f"{base}/payment/remediate",
                     headers={"X-CSRF-Token": ah["X-CSRF-Token"],
                              "Origin": "http://evil.example"})
        assert bad.status_code == 403 and calls == []


def test_cross_account_isolated_and_expired_404(tmp_path, monkeypatch):
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    _stub(monkeypatch, _ELSEWHERE_RAW, [])
    with client() as a, client() as b:
        ah, bh = _login_headers(a), _login_headers(b, "bobby", "bobby-password-123")
        base = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        assert a.post(base, headers={**ah, **_ORIGIN}).json()["mode"] == "elsewhere"
        # 另一账号：读/生成/调整/选用一律 404（不泄露存在性）
        assert b.get(f"{base}/context/0", headers=bh).status_code == 404
        assert b.post(base, headers={**bh, **_ORIGIN}).status_code == 404
        assert b.post(f"{base}/edit", json={"clause_draft": "x", "expected_draft": ""},
                      headers={**bh, **_ORIGIN}).status_code == 404
        assert b.post(f"{base}/adopt", json={"expected_draft": ""},
                      headers={**bh, **_ORIGIN}).status_code == 404
        # 过期：四端点与详情一致 404
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                         (time.time() - 1000000, rid))
        assert a.post(base, headers={**ah, **_ORIGIN}).status_code == 404
        assert a.get(f"{base}/context/0", headers=ah).status_code == 404
        assert a.post(f"{base}/adopt", json={"expected_draft": ""},
                      headers={**ah, **_ORIGIN}).status_code == 404
        assert a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).status_code == 404


def test_calls_logged_to_account_db_and_lock_files_stay_beside_account_db(tmp_path, monkeypatch):
    shared_path = tmp_path / "shared-store.sqlite"
    monkeypatch.setenv("STORE_DB_PATH", str(shared_path))
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    from app.services import llm_call_log

    def net_stub(**kwargs):
        # 桩内走真实记账出口（emit 在真实 chat_completion 内部触发）
        llm_call_log.emit(llm_call_log.LLMCallRecord(
            call_id=llm_call_log.new_call_id(), node="remediate",
            provider="deepseek", model="deepseek-test", review_id=rid))
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    with client() as a:
        ah = _login_headers(a)
        res = a.post(f"/api/local-accounts/contracts/{rid}/items/payment/remediate",
                     headers={**ah, **_ORIGIN})
        assert res.status_code == 200, res.text
    assert not shared_path.exists()  # 共享库零写入：连文件都不该建
    with accounts._connect() as conn:
        rows = conn.execute(
            "SELECT node, review_id FROM llm_calls WHERE node='remediate'").fetchall()
    assert [r["review_id"] for r in rows] == [rid]
    # 锁文件只落在账户库同目录
    lock_dir = accounts.path.parent / (accounts.path.name + ".remediation-locks")
    assert lock_dir.is_dir() and list(lock_dir.glob("*.lock"))
    assert not list(tmp_path.glob("shared-store.sqlite.remediation-locks"))


def test_detail_and_export_hide_legacy_draft_for_protected_item(tmp_path, monkeypatch):
    """历史草稿早于现行禁止清单：详情与 Word 导出都按行动指引呈现，不展示旧草稿。"""
    accounts, alice, rid = _make_env(
        tmp_path, monkeypatch,
        items=[{"id": "subject", "name": "合同主体", "status": "未找到"},
               {"id": "payment", "name": "付款安排", "status": "未找到"}])
    data = _row_data(accounts, rid)
    data["remediations"] = {"subject": {"mode": "draft", "adopted": False,
                                        "draft": {"clause_draft": "不应展示的历史草稿"}}}
    with accounts._connect() as conn, conn:
        conn.execute("UPDATE reviews SET data=? WHERE id=?",
                     (json.dumps(data, ensure_ascii=False), rid))
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}"
        detail = a.get(base, headers=ah).json()
        assert detail["remediations"]["subject"]["mode"] == "guidance"
        assert "draft" not in detail["remediations"]["subject"]
        exported = a.get(f"{base}/export", headers=ah)
        assert exported.status_code == 200
        from docx import Document
        text = "\n".join(p.text for p in Document(io.BytesIO(exported.content)).paragraphs)
        assert "不应展示的历史草稿" not in text and "行动指引" in text
    # 存储不变：只改呈现
    assert _row_data(accounts, rid)["remediations"]["subject"]["mode"] == "draft"
# ---------- codex 复核 b869441：四条返修 ----------

def test_timeout_marks_unconfirmed_and_repeat_only_replays(tmp_path, monkeypatch):
    """模型响应超时 → 记「结果未确认」；同一条目重复提交只回看该状态
    （即使模型已恢复也不重发、不新登记）；另起一次须用户显式发起。"""
    import httpx
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    mode = {"v": "timeout"}
    calls = []

    def net_stub(**kwargs):
        calls.append(1)
        if mode["v"] == "timeout":
            raise httpx.ReadTimeout("模拟模型响应超时（测试注入，无网络）")
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    with client() as a:
        ah = _login_headers(a)
        url = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        first = a.post(url, headers={**ah, **_ORIGIN})
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["ok"] is False and body["mode"] == "error"
        assert body["unconfirmed"] is True and "未确认" in body["error"]
        assert len(calls) == 1
        assert _calls_rows(accounts)["payment"] == (1, 1, "unconfirmed")
        # 模型恢复后再点同一条目：仍只回看，调用次数与额度登记都不变
        mode["v"] = "ok"
        again = a.post(url, headers={**ah, **_ORIGIN}).json()
        assert again["unconfirmed"] is True and again["mode"] == "error"
        assert len(calls) == 1
        assert _calls_rows(accounts)["payment"] == (1, 1, "unconfirmed")
        # 刷新详情：任务状态如实可见，没有可用的补充参考
        detail = a.get(f"/api/local-accounts/contracts/{rid}", headers=ah).json()
        assert detail["remediation_states"]["payment"] == "unconfirmed"
        assert detail["remediations"] is None
        # 用户显式另起一次（带操作编号）：新尝试；上一次未确认的调用仍占额度
        retried = a.post(url, json={"retry_unconfirmed": True, "request_id": "retry-1"},
                         headers={**ah, **_ORIGIN})
        assert retried.status_code == 200, retried.text
        assert retried.json()["mode"] == "draft" and "unconfirmed" not in retried.json()
        assert len(calls) == 2
        assert _calls_rows(accounts)["payment"] == (2, 2, "success")


def test_segmented_calls_stop_when_revoked_or_changed_between_calls(tmp_path, monkeypatch):
    """长合同分段补写：每次发送前重新核验。第一段发出后账户被停用/条目
    变化 → 后续调用不再发出，已发出的那次照常计额。"""
    long_text = "合同条款内容。" * 1100  # 两段查证 + 一次生成 = 3 次调用
    assert llm_remediate.calls_needed(long_text) == 3
    scan_raw = json.dumps({"found": False, "summary": "", "quotes": []})

    # 场景一：第一段发出后停用账户
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3, text=long_text,
                                     name="seg-revoke")
    admin_token = accounts.login("admin", "testing-password-123")
    with accounts._connect() as conn:
        alice_id = conn.execute(
            "SELECT id FROM account_users WHERE username='alice'").fetchone()[0]
    calls = []

    def revoke_after_first(**kwargs):
        calls.append(1)
        accounts.set_active(admin_token, alice_id, False)
        return scan_raw

    monkeypatch.setattr("app.services.llm_client.chat_completion", revoke_after_first)
    with client() as a:
        ah = _login_headers(a)
        res = a.post(f"/api/local-accounts/contracts/{rid}/items/payment/remediate",
                     headers={**ah, **_ORIGIN})
        assert res.status_code == 401
    assert len(calls) == 1  # 后面两次没有发出
    assert _calls_rows(accounts)["payment"] == (1, 3, "failed")
    with accounts._connect() as conn:
        started = conn.execute(
            "SELECT started_calls FROM remediation_calls WHERE item_id='payment'").fetchone()[0]
    assert started == 1

    # 场景二：第一段发出后条目状态变化
    accounts2, _alice2, rid2 = _make_env(tmp_path, monkeypatch, budget=3, text=long_text,
                                         name="seg-change")
    calls2 = []

    def change_after_first(**kwargs):
        calls2.append(1)
        _update_item(accounts2, rid2, "payment", status="需关注")
        return scan_raw

    monkeypatch.setattr("app.services.llm_client.chat_completion", change_after_first)
    with client() as b:
        bh = _login_headers(b)
        res = b.post(f"/api/local-accounts/contracts/{rid2}/items/payment/remediate",
                     headers={**bh, **_ORIGIN})
        assert res.status_code == 409
    assert len(calls2) == 1
    assert "payment" not in _row_data(accounts2, rid2).get("remediations", {})
    with accounts2._connect() as conn:
        started = conn.execute(
            "SELECT started_calls FROM remediation_calls WHERE item_id='payment'").fetchone()[0]
    assert started == 1


def test_adopt_binds_to_draft_version_seen_by_user(tmp_path, monkeypatch):
    """旧页面选用刚改过的草稿 → 409；带上当前草稿正文才成功。"""
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    _stub(monkeypatch, _DRAFT_RAW, [])
    edited_text = "甲方应在收货后付款。"
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        assert a.post(base, headers={**ah, **_ORIGIN}).json()["mode"] == "draft"
        assert a.post(f"{base}/edit", json={"clause_draft": edited_text,
                                            "expected_draft": _DRAFT_TEXT},
                      headers={**ah, **_ORIGIN}).status_code == 200
        # 旧状态（还显示着改前的草稿）提交选用：拒绝
        stale = a.post(f"{base}/adopt", json={"expected_draft": _DRAFT_TEXT},
                       headers={**ah, **_ORIGIN})
        assert stale.status_code == 409 and "刷新" in stale.json()["detail"]
        assert _row_data(accounts, rid)["remediations"]["payment"]["adopted"] is False
        # 不带草稿版本的请求不合法
        assert a.post(f"{base}/adopt", headers={**ah, **_ORIGIN}).status_code == 422
        assert _row_data(accounts, rid)["remediations"]["payment"]["adopted"] is False
        # 带上用户实际看到的版本：成功
        ok = a.post(f"{base}/adopt", json={"expected_draft": edited_text},
                    headers={**ah, **_ORIGIN})
        assert ok.status_code == 200 and ok.json()["adopted"] is True
        assert _row_data(accounts, rid)["remediations"]["payment"]["adopted"] is True


def test_detail_and_export_never_expose_previous_record(tmp_path, monkeypatch):
    """受保护条目转为行动指引后，详情与 Word 都不得带出旧草稿
    （previous_record 只留库内）；详情只返回允许展示的字段。"""
    from docx import Document
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3)
    _stub(monkeypatch, _DRAFT_RAW, [])
    with client() as a:
        ah = _login_headers(a)
        base = f"/api/local-accounts/contracts/{rid}"
        assert a.post(f"{base}/items/payment/remediate",
                      headers={**ah, **_ORIGIN}).json()["mode"] == "draft"
        # 合同正文随后命中保护领域：该条目不再可补写，再点只给行动指引，
        # 旧草稿降为库内历史工件
        _update_item(accounts, rid, "payment", note="涉及担保安排")
        again = a.post(f"{base}/items/payment/remediate", headers={**ah, **_ORIGIN}).json()
        assert again["mode"] == "guidance"
        stored = _row_data(accounts, rid)["remediations"]["payment"]
        assert stored["previous_record"]["draft"]["clause_draft"] == _DRAFT_TEXT  # 留在库内
        # 详情：只有行动指引，没有旧草稿，也没有 previous_record 字段
        detail = a.get(base, headers=ah)
        assert detail.status_code == 200
        entry = detail.json()["remediations"]["payment"]
        assert entry["mode"] == "guidance" and "previous_record" not in entry
        # 条目里只剩允许展示的字段
        assert set(entry) <= {"mode", "guidance", "elsewhere", "draft", "quote_verified",
                              "adopted", "created_at"}
        assert "previous_record" not in detail.text and _DRAFT_TEXT not in detail.text
        # Word 同样不写出旧草稿
        exported = a.get(f"{base}/export", headers=ah)
        assert exported.status_code == 200
        text = "\n".join(p.text for p in Document(io.BytesIO(exported.content)).paragraphs)
        assert _DRAFT_TEXT not in text and "行动指引" in text


# ---------- codex 复核 614bae1 返修：重试绑操作编号 + 逐次核验同事务 ----------

def test_explicit_retry_bound_to_op_id_and_duplicate_replays(tmp_path, monkeypatch):
    """显式重试须带操作编号：同一编号的重复提交只回看（不调用不登记），
    新编号才是新尝试。"""
    import httpx
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=6)
    mode = {"v": "ok"}  # payment 一次成功（只耗 1 次尝试），给 A/B 场景留尝试配额
    calls = []

    def net_stub(**kwargs):
        calls.append(1)
        if mode["v"] == "timeout":
            raise httpx.ReadTimeout("模拟超时")
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    with client() as a:
        ah = _login_headers(a)
        url = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        first = a.post(url, headers={**ah, **_ORIGIN}).json()
        assert first["mode"] == "draft" and calls == [1]
        assert first["mode"] == "draft"  # 成功后重复请求命中缓存（断言见下）

        # 完成后同一编号重发：条目已是 success，回放缓存草稿，零调用零登记
        dup = a.post(url, json={"retry_unconfirmed": True, "request_id": "op-1"},
                     headers={**ah, **_ORIGIN}).json()
        assert dup["mode"] == "draft" and len(calls) == 1
        assert _calls_rows(accounts)["payment"] == (1, 1, "success")
        # 换一条目复现 codex 场景：重试 A → 重试 B → 重发 A。已登记的编号
        # 逐个保留，A 不被 B 覆盖——重发 A 只回看，不再次调用扣额
        mode["v"] = "timeout"
        url2 = f"/api/local-accounts/contracts/{rid}/items/term/remediate"
        t1 = a.post(url2, headers={**ah, **_ORIGIN}).json()
        assert t1["unconfirmed"] is True and len(calls) == 2
        # 显式重试不带操作编号 → 422（无法与重复提交区分，一律拒绝）
        no_op = a.post(url2, json={"retry_unconfirmed": True}, headers={**ah, **_ORIGIN})
        assert no_op.status_code == 422 and len(calls) == 2
        ta = a.post(url2, json={"retry_unconfirmed": True, "request_id": "op-A"},
                    headers={**ah, **_ORIGIN}).json()
        assert ta["unconfirmed"] is True and len(calls) == 3
        tb = a.post(url2, json={"retry_unconfirmed": True, "request_id": "op-B"},
                    headers={**ah, **_ORIGIN}).json()
        assert tb["unconfirmed"] is True and len(calls) == 4
        # 重发 A：编号 A 已登记 → 只回看，零调用（97ebb95 阻塞1）
        ra = a.post(url2, json={"retry_unconfirmed": True, "request_id": "op-A"},
                    headers={**ah, **_ORIGIN}).json()
        assert ra["unconfirmed"] is True and len(calls) == 4
        # 重发 B：同理只回看
        rb = a.post(url2, json={"retry_unconfirmed": True, "request_id": "op-B"},
                    headers={**ah, **_ORIGIN}).json()
        assert rb["unconfirmed"] is True and len(calls) == 4
        assert _calls_rows(accounts)["term"] == (3, 3, "unconfirmed")


def test_used_op_replays_across_endings_and_legacy_string(tmp_path, monkeypatch):
    """codex 复核 c8c3f7d：已提交编号的重发**与上一次结局无关**都只回看——
    ①明确重试遇到确定失败（供应商拒绝/解析失败）后重发同编号：不再调用
    不再登记；②旧版单字符串编号升级后重发该编号：兼容读取，只回看。"""
    import httpx
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=6)
    mode = {"v": "timeout"}

    def net_stub(**kwargs):
        if mode["v"] == "timeout":
            raise httpx.ReadTimeout("模拟超时")
        if mode["v"] == "garbage":
            return "这不是 JSON"  # 解析失败=确定失败（供应商拒绝类）
        return _DRAFT_RAW

    monkeypatch.setattr("app.services.llm_client.chat_completion", net_stub)
    with client() as a:
        ah = _login_headers(a)
        url = f"/api/local-accounts/contracts/{rid}/items/term/remediate"
        # 第一次：超时 → 未确认
        t1 = a.post(url, headers={**ah, **_ORIGIN}).json()
        assert t1["unconfirmed"] is True
        # 显式重试 op-F：确定失败收口（state=failed，无 unconfirmed 标记）
        mode["v"] = "garbage"
        tf = a.post(url, json={"retry_unconfirmed": True, "request_id": "op-F"},
                    headers={**ah, **_ORIGIN}).json()
        assert tf["ok"] is False and tf["mode"] == "error"
        assert "unconfirmed" not in tf
        assert _calls_rows(accounts)["term"] == (2, 2, "failed")
        # 重发 op-F：确定失败结局也只回看——不再调用、不再新增登记
        rf = a.post(url, json={"retry_unconfirmed": True, "request_id": "op-F"},
                    headers={**ah, **_ORIGIN}).json()
        assert rf["ok"] is False and rf["mode"] == "error" and "已提交过" in rf["error"]
        assert _calls_rows(accounts)["term"] == (2, 2, "failed")
        # ② 旧版单字符串编号（升级路径）：seed 遗留单值后重发该编号
        data = _row_data(accounts, rid)
        data["remediate_retry_ops"] = {"payment": "op-L"}
        with accounts._connect() as conn, conn:
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), rid))
        purl = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
        mode["v"] = "timeout"
        p1 = a.post(purl, headers={**ah, **_ORIGIN}).json()
        assert p1["unconfirmed"] is True
        rp = a.post(purl, json={"retry_unconfirmed": True, "request_id": "op-L"},
                    headers={**ah, **_ORIGIN}).json()
        assert rp["unconfirmed"] is True  # 兼容读取命中：只回看
        assert _calls_rows(accounts)["payment"] == (1, 1, "unconfirmed")


def test_note_call_started_verifies_inside_write_txn(tmp_path, monkeypatch):
    """结构断言（codex 复核 97ebb95 阻塞2）：核验收到的连接必须已在写
    事务内（BEGIN IMMEDIATE 先于核验）——纯读核验不触发隐式事务，
    「先核验后 BEGIN」等于没锁。"""
    from app.services.remediation_budget import CallGuard, _create, note_call_started
    path = tmp_path / "txn.sqlite"
    accounts = AccountStore(path)
    with accounts._connect() as conn, conn:
        conn.execute("CREATE TABLE reviews (id TEXT PRIMARY KEY, created_at REAL, data TEXT)")
        _create(conn)
        conn.execute(
            "INSERT INTO remediation_calls (review_id,item_id,attempts,reserved_calls,state,"
            "lock_version,active_reserved,started_calls,generation_token)"
            " VALUES (?,?,1,1,'processing',1,1,0,'g')", ("r1", "it1"))
    seen = []
    note_call_started(CallGuard("r1", "it1"), connect=accounts._connect,
                      verify=lambda conn: seen.append(conn.in_transaction))
    assert seen == [True]  # 核验发生在写事务内
    with accounts._connect() as conn:
        started = conn.execute(
            "SELECT started_calls FROM remediation_calls").fetchone()[0]
    assert started == 1  # 核验通过后登记照常完成


def test_per_call_verify_rolls_back_registration(tmp_path, monkeypatch):
    """逐次核验与登记同一写事务：核验失败的那次调用，登记一并回滚
    （started_calls 不含它）——撤权后不再出现「核验过了但登记也过了」
    的空隙。"""
    long_text = "合同条款内容。" * 1100
    accounts, alice, rid = _make_env(tmp_path, monkeypatch, budget=3, text=long_text,
                                     name="verify-txn")
    admin_token = accounts.login("admin", "testing-password-123")
    with accounts._connect() as conn:
        alice_id = conn.execute(
            "SELECT id FROM account_users WHERE username='alice'").fetchone()[0]
    calls = []
    scan_raw = json.dumps({"found": False, "summary": "", "quotes": []})

    def revoke_after_first(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            # 第一段照常发出；返回后（第二段的发送前核验之前）停用账户
            accounts.set_active(admin_token, alice_id, False)
        return scan_raw

    monkeypatch.setattr("app.services.llm_client.chat_completion", revoke_after_first)
    with client() as a:
        ah = _login_headers(a)
        res = a.post(f"/api/local-accounts/contracts/{rid}/items/payment/remediate",
                     headers={**ah, **_ORIGIN})
        assert res.status_code == 401
    assert len(calls) == 1  # 后续段没有发出
    with accounts._connect() as conn:
        row = conn.execute(
            "SELECT attempts, reserved_calls, started_calls, state FROM remediation_calls"
            " WHERE item_id='payment'").fetchone()
    # 已发出的 1 次保守计额；核验失败的第 2 次登记回滚（started_calls 停在 1）
    assert (row["attempts"], row["reserved_calls"], row["started_calls"]) == (1, 3, 1)
    assert row["state"] == "failed"
