"""Account-mode HTTP integration in a subprocess; model calls are synthetic."""
import json
import os
import subprocess
import sys
import time

from app.services.account_store import AccountStore
from app.services.owned_review_store import OwnedReviewStore
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_versions import RuleVersionStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account


def test_account_http_confirm_and_review_in_real_mode(tmp_path):
    path = tmp_path / "accounts.sqlite"
    shared = tmp_path / "shared.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin, "bobby", "乙", "bobby-password-123", "user")
    OwnedReviewStore(accounts, ReviewStore(str(path)))
    versions = RuleVersionStore(accounts)
    for category in ("procurement", "lease"):
        versions.initialize(admin, category, capture_rule_snapshot(category).config_bytes)
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                                              "APPDATA", "LOCALAPPDATA", "USERPROFILE") if key in os.environ}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path), STORE_DB_PATH=str(shared),
               RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
               PRECHECK_ENABLED="true", CATEGORY_SUGGEST_ENABLED="false", QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false",
               RATE_LIMIT_UPLOAD_PER_MINUTE="0", PYTHONIOENCODING="utf-8")
    script = r'''
import json, time
from fastapi.testclient import TestClient
from app.main import app
from app.services import precheck
from app.services.account_store import AccountStore
from app.api.routes_local_owned_upload import _services
from pathlib import Path
import os
accounts = AccountStore(Path(os.environ["ACCOUNT_DB_PATH"]))
old_token = accounts.login("alice", "alice-password-123")
jobs, ledger, _ = _services(accounts, accounts.path)
orphan_rid, orphan_job, orphan_secret = jobs.create(old_token, filename="撤权任务", category="procurement")
orphan_call = ledger.begin(old_token, orphan_job, orphan_secret, node="quality", provider="zhipu", model="glm-5.2")
accounts.logout(old_token)
precheck.run_precheck = lambda *args, **kwargs: precheck.PrecheckOutcome(performed=True, result=precheck.PrecheckResult(
    detected_type="租赁合同", is_supported=True, suggested_category="lease", confidence="high", summary="请确认"))
def client(): return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
origin = {"Origin": "http://127.0.0.1:8000"}
with client() as alice, client() as bob:
    for _ in range(100):
        with accounts._connect() as conn:
            state = conn.execute("SELECT status FROM owned_review_jobs WHERE id=?", (orphan_job,)).fetchone()[0]
            outcome = conn.execute("SELECT outcome FROM owned_llm_attempts WHERE id=?", (orphan_call,)).fetchone()[0]
        if state == "failed": break
        time.sleep(.05)
    assert state == "failed" and outcome == "unknown"
    a = alice.post("/api/local-accounts/login", json={"username":"alice", "password":"alice-password-123"}, headers=origin)
    b = bob.post("/api/local-accounts/login", json={"username":"bobby", "password":"bobby-password-123"}, headers=origin)
    assert a.status_code == b.status_code == 200
    ah = {**origin, "X-CSRF-Token": a.json()["csrf_token"]}
    bh = {**origin, "X-CSRF-Token": b.json()["csrf_token"]}
    url = "/api/local-accounts/contracts/upload"
    body = {"pasted_text":"虚构租赁合同：甲方向乙方租用场地。", "category":"procurement", "stance":"neutral"}
    assert alice.post(url, data=body, headers=origin).status_code == 403
    response = alice.post(url, data=body, headers=ah)
    assert response.status_code == 200, response.text
    initial = response.json()
    assert initial["status"] == "category_confirm" and initial["suggested_category"] == "lease"
    assert "secret" not in initial and response.headers["cache-control"] == "no-store"
    confirmation = {"pasted_text":body["pasted_text"], "category":"lease", "confirmation_token":initial["confirmation_token"]}
    assert bob.post(url, data=confirmation, headers=bh).status_code == 403
    wrong = {**confirmation, "pasted_text":"更改合同内容"}
    assert alice.post(url, data=wrong, headers=ah).status_code == 403
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda _: alice.post(url, data=confirmation, headers=ah), range(2)))
    assert sorted(item.status_code for item in attempts) == [200, 403]
    accepted = next(item for item in attempts if item.status_code == 200)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "uploaded" and accepted.json()["review_id"] == initial["review_id"]
    assert alice.post(url, data=confirmation, headers=ah).status_code == 403
    detail = "/api/local-accounts/contracts/" + initial["review_id"]
    for _ in range(150):
        result = alice.get(detail, headers=ah)
        assert result.status_code == 200, result.text
        if result.json()["status"] in ("done", "error"): break
        time.sleep(.1)
    assert result.json()["status"] == "done", result.text
    assert result.json()["category"] == "lease" and result.json()["rule_provenance"]["source"] == "database_test"
    assert bob.get(detail, headers=bh).status_code == 404
    assert alice.get("/api/reviews").status_code == 404
    assert alice.post("/api/upload", data=body, headers=ah).status_code == 404
    precheck.run_precheck = lambda *args, **kwargs: precheck.PrecheckOutcome(skip_reason="disabled")
    direct = bob.post(url, data={"pasted_text":"虚构采购合同：购买设备。", "category":"procurement", "stance":"neutral"}, headers=bh)
    assert direct.status_code == 200 and direct.json()["status"] == "uploaded", direct.text
    bob_detail = "/api/local-accounts/contracts/" + direct.json()["review_id"]
    for _ in range(150):
        bob_result = bob.get(bob_detail, headers=bh)
        if bob_result.json()["status"] in ("done", "error"): break
        time.sleep(.1)
    assert bob_result.json()["status"] == "done", bob_result.text
    assert bob_result.json()["precheck"]["performed"] is False
    assert bob_result.json()["precheck"]["skip_reason"] == "disabled"
    assert alice.get(bob_detail, headers=ah).status_code == 404
    from app.api import routes_local_owned_upload as upload
    def fail_start(*args): raise RuntimeError("synthetic failure")
    upload._start = fail_start
    before = bob.get("/api/local-accounts/contracts", headers=bh)
    before_ids = {row["id"] for row in before.json()["reviews"]}
    failed = bob.post(url, data={"pasted_text":"虚构采购合同：测试失败。", "category":"procurement", "stance":"neutral"}, headers=bh)
    assert failed.status_code == 503
    listing = bob.get("/api/local-accounts/contracts", headers=bh)
    created = [row for row in listing.json()["reviews"] if row["id"] not in before_ids]
    assert listing.status_code == 200 and len(created) == 1 and created[0]["status"] == "error"
print(json.dumps({"ok": True}))
'''
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", script], env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=90)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip()) == {"ok": True}
    assert not shared.exists()


def test_upload_edge_empty_filename_file_part(tmp_path):
    """审计复核 1a8efbb 回归钉（子进程：路由门禁在 import 时读环境）：
    file 字段在但 filename 为空的边缘输入——①有粘贴文本 → 纯文本路径接管
    （不得错改到文件路径 400）；②无粘贴文本 → 互斥如实 400。"""
    import json as _json
    path = tmp_path / "accounts.sqlite"
    shared = tmp_path / "shared.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    OwnedReviewStore(accounts, ReviewStore(str(path)))
    versions = RuleVersionStore(accounts)
    versions.initialize(admin, "procurement", capture_rule_snapshot("procurement").config_bytes)
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                                            "APPDATA", "LOCALAPPDATA", "USERPROFILE") if key in os.environ}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path), STORE_DB_PATH=str(shared),
               RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
               PRECHECK_ENABLED="false", CATEGORY_SUGGEST_ENABLED="false", QUALITY_ENABLED="false",
               OBJECTIONS_ENABLED="false", RATE_LIMIT_UPLOAD_PER_MINUTE="0",
               DEEPSEEK_API_KEY="sk-test-fake", PYTHONIOENCODING="utf-8")
    script = r"""
import json
from fastapi.testclient import TestClient
from app.main import app
text = "甲方应按约定支付货款。乙方应按期交付设备。"

def multipart(with_paste):
    parts = ['--BND\r\nContent-Disposition: form-data; name="file"; filename=""\r\n'
             'Content-Type: application/octet-stream\r\n\r\n' + text + '\r\n']
    if with_paste:
        parts.append('--BND\r\nContent-Disposition: form-data; name="pasted_text"\r\n\r\n' + text + '\r\n')
    parts.append('--BND\r\nContent-Disposition: form-data; name="category"\r\n\r\nprocurement\r\n')
    parts.append('--BND\r\nContent-Disposition: form-data; name="stance"\r\n\r\nneutral\r\n')
    parts.append('--BND--\r\n')
    return ''.join(parts).encode('utf-8'), 'multipart/form-data; boundary=BND'

def client():
    return TestClient(app, base_url='http://127.0.0.1:8000', client=('127.0.0.1', 12345))

origin = {'Origin': 'http://127.0.0.1:8000'}
with client() as a:
    r = a.post('/api/local-accounts/login', json={'username': 'alice', 'password': 'alice-password-123'}, headers=origin)
    ah = {'X-CSRF-Token': r.json()['csrf_token']}
    url = '/api/local-accounts/contracts/upload'
    body, ctype = multipart(with_paste=True)
    r1 = a.post(url, content=body, headers={**ah, **origin, 'Content-Type': ctype})
    assert r1.status_code == 200, r1.text[:300]
    assert r1.json().get('status') in ('uploaded', 'category_confirm'), r1.text[:300]
    body2, ctype2 = multipart(with_paste=False)
    r2 = a.post(url, content=body2, headers={**ah, **origin, 'Content-Type': ctype2})
    assert r2.status_code == 400 and '二者只能选择一项' in r2.text
print(json.dumps({'ok': True}))
"""
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", script], env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=90)
    assert result.returncode == 0, result.stderr[-1500:]
    assert _json.loads(result.stdout.strip()) == {"ok": True}


def test_account_http_review_management_delete_archive_rereview(tmp_path):
    """列表管理三件套（老板反馈 2026-12-19）HTTP 集成：归档可逆+视图过滤、
    所有者硬删（卫星表+任务链清干净+跨账号不可见）、重审复用原文走同管线。"""
    path = tmp_path / "accounts.sqlite"
    shared = tmp_path / "shared.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    create_active_account(accounts, admin, "bobby", "乙", "bobby-password-123", "user")
    OwnedReviewStore(accounts, ReviewStore(str(path)))
    versions = RuleVersionStore(accounts)
    for category in ("procurement", "lease"):
        versions.initialize(admin, category, capture_rule_snapshot(category).config_bytes)
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                                              "APPDATA", "LOCALAPPDATA", "USERPROFILE") if key in os.environ}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path), STORE_DB_PATH=str(shared),
               RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
               PRECHECK_ENABLED="true", CATEGORY_SUGGEST_ENABLED="false", QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false",
               RATE_LIMIT_UPLOAD_PER_MINUTE="0", PYTHONIOENCODING="utf-8")
    script = r'''
import json, time
from fastapi.testclient import TestClient
from app.main import app
from app.services import precheck
from app.services.account_store import AccountStore
precheck.run_precheck = lambda *args, **kwargs: precheck.PrecheckOutcome(skip_reason="disabled")
def client(): return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
origin = {"Origin": "http://127.0.0.1:8000"}
with client() as alice, client() as bob:
    a = alice.post("/api/local-accounts/login", json={"username":"alice", "password":"alice-password-123"}, headers=origin)
    b = bob.post("/api/local-accounts/login", json={"username":"bobby", "password":"bobby-password-123"}, headers=origin)
    assert a.status_code == b.status_code == 200
    ah = {**origin, "X-CSRF-Token": a.json()["csrf_token"]}
    bh = {**origin, "X-CSRF-Token": b.json()["csrf_token"]}
    url = "/api/local-accounts/contracts/upload"
    up = alice.post(url, data={"pasted_text":"虚构采购合同：甲方向乙方购买设备，验收后付款。", "category":"procurement", "stance":"neutral"}, headers=ah)
    assert up.status_code == 200 and up.json()["status"] == "uploaded", up.text
    rid = up.json()["review_id"]
    detail = "/api/local-accounts/contracts/" + rid
    for _ in range(150):
        result = alice.get(detail, headers=ah)
        if result.json().get("status") in ("done", "error"): break
        time.sleep(.1)
    assert result.json()["status"] == "done", result.text
    # -- 归档可逆 + 视图过滤 --
    arch = "/api/local-accounts/contracts/" + rid + "/archive"
    assert bob.post(arch, json={"archived": True}, headers=bh).status_code == 404
    assert alice.post(arch, json={"archived": True}, headers=ah).json() == {"ok": True, "archived": True}
    active = alice.get("/api/local-accounts/contracts", headers=ah).json()["reviews"]
    archived = alice.get("/api/local-accounts/contracts?view=archived", headers=ah).json()["reviews"]
    assert rid not in [r["id"] for r in active] and rid in [r["id"] for r in archived]
    assert alice.post(arch, json={"archived": False}, headers=ah).json()["archived"] is False
    active = alice.get("/api/local-accounts/contracts", headers=ah).json()["reviews"]
    assert rid in [r["id"] for r in active]
    # -- 重审：复用原文同管线，新记录完成且文件名保留 --
    reup = alice.post("/api/local-accounts/contracts/" + rid + "/rereview", headers=ah)
    assert reup.status_code == 200 and reup.json()["status"] == "uploaded", reup.text
    new_rid = reup.json()["review_id"]
    assert new_rid != rid
    for _ in range(150):
        new_result = alice.get("/api/local-accounts/contracts/" + new_rid, headers=ah)
        if new_result.json().get("status") in ("done", "error"): break
        time.sleep(.1)
    assert new_result.json()["status"] == "done", new_result.text
    assert new_result.json()["filename"] == result.json()["filename"]
    assert bob.post("/api/local-accounts/contracts/" + rid + "/rereview", headers=bh).status_code == 404
    # -- codex P1 钉（槽位所有权）：带确认票的重审走 _workflow 失败路径——
    #    槽位由 _workflow finally 自释放；端点若再释放即双释放
    #    （BoundedSemaphore ValueError→500）。另钉 codex P2：票分支立场必须
    #    为空（旧码恒带原立场，确认请求永远 422「确认时立场…」）。
    bad = alice.post(detail + "/rereview?confirmation_token=" + "x" * 43 + "&category=lease", headers=ah)
    assert bad.status_code != 500, bad.text
    assert "确认已失效" in str(bad.json().get("detail")), bad.text
    again = alice.post("/api/local-accounts/contracts/" + rid + "/rereview", headers=ah)
    assert again.status_code == 200 and again.json()["status"] == "uploaded", again.text
    again_rid = again.json()["review_id"]
    # -- codex P2 钉（文件名改缀）：原卷是 PDF 名——raw 已是提取好的纯文本，
    #    重审必须以 .txt 名走 extract_text，不得按 .pdf 走二进制解析器二次提取
    uid = (a.json().get("user") or {}).get("id")
    assert uid, a.text
    from pathlib import Path as _p
    with AccountStore(_p(__import__("os").environ["ACCOUNT_DB_PATH"]))._connect() as conn, conn:
        conn.execute("INSERT OR REPLACE INTO reviews (id, created_at, data, owner_user_id) VALUES (?,?,?,?)",
                     (rid + "-pdf", time.time(), json.dumps({"filename": "采购合同.pdf", "status": "done",
                      "category": "procurement", "input_stance": "neutral",
                      "text": "虚构采购合同：甲方向乙方购买设备，验收后付款。"}), uid))
    pdf_re = alice.post("/api/local-accounts/contracts/" + rid + "-pdf/rereview", headers=ah)
    assert pdf_re.status_code == 200 and pdf_re.json()["status"] == "uploaded", pdf_re.text
    pdf_rid = pdf_re.json()["review_id"]
    for _ in range(150):
        pdf_result = alice.get("/api/local-accounts/contracts/" + pdf_rid, headers=ah)
        if pdf_result.json().get("status") in ("done", "error"):
            break
        time.sleep(.1)
    assert pdf_result.json()["filename"] == "采购合同.txt", pdf_result.text
    # 清场：本段新起的重审卷
    assert alice.delete("/api/local-accounts/contracts/" + again_rid, headers=ah).json() == {"ok": True}
    assert alice.delete("/api/local-accounts/contracts/" + pdf_rid, headers=ah).json() == {"ok": True}
    assert alice.delete("/api/local-accounts/contracts/" + rid + "-pdf", headers=ah).json() == {"ok": True}
    # -- 删除：跨账号 404、所有者硬删、详情 404、再删 404 --
    # 先种卫星行（审计 P2-2：空表守卫会让清理断言变假钉——必须真种真断言）
    from pathlib import Path
    with AccountStore(Path(__import__("os").environ["ACCOUNT_DB_PATH"]))._connect() as conn, conn:
        # 两表懒建（首次实写才建）——种行前先建，DDL 与生产同构
        conn.execute("CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (review_id, finding_key))")
        conn.execute("CREATE TABLE IF NOT EXISTS llm_calls (call_id TEXT PRIMARY KEY, review_id TEXT, node TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL)")
        conn.execute("INSERT OR REPLACE INTO ai_finding_status VALUES (?,?,?,?)",
                     (rid, "seed-key", "viewed", time.time()))
        conn.execute("INSERT INTO llm_calls (call_id,review_id,node,provider,model) VALUES (?,?,?,?,?)",
                     ("seed-call-1", rid, "precheck", "zhipu", "glm-5.3-flash"))
    assert bob.delete("/api/local-accounts/contracts/" + rid, headers=bh).status_code == 404
    assert alice.delete("/api/local-accounts/contracts/" + rid, headers=ah).json() == {"ok": True}
    assert alice.get(detail, headers=ah).status_code == 404
    assert alice.delete("/api/local-accounts/contracts/" + rid, headers=ah).status_code == 404
    from pathlib import Path
    with AccountStore(Path(__import__("os").environ["ACCOUNT_DB_PATH"]))._connect() as conn:
        assert conn.execute("SELECT 1 FROM owned_review_jobs WHERE review_id=?", (rid,)).fetchone() is None
        # 种过行的两张表（审计 P2-1 原漏）无条件断言——真钉不留退路；
        # 未种行的懒建表按存在性守卫（有表必清）
        assert conn.execute("SELECT 1 FROM ai_finding_status WHERE review_id=?", (rid,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM llm_calls WHERE review_id=?", (rid,)).fetchone() is None
        names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "revision_drafts" in names:
            assert conn.execute("SELECT 1 FROM revision_drafts WHERE review_id=?", (rid,)).fetchone() is None
        if "owned_ask_attempts" in names:
            assert conn.execute("SELECT 1 FROM owned_ask_attempts WHERE review_id=?", (rid,)).fetchone() is None
    # 删重审卷，收尾清场
    assert alice.delete("/api/local-accounts/contracts/" + new_rid, headers=ah).json() == {"ok": True}
    print(json.dumps({"ok": True}))
'''
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", script], env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"ok": True}


def test_list_reviews_archive_filter_applied_before_limit(tmp_path):
    """codex P2：归档过滤必须在 SQL LIMIT 之前——先 LIMIT 后过滤会让「最新
    50 条全在工作区」的账号档案区永远看不到更老的归档卷（归档功能失明）。"""
    path = tmp_path / "accounts.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    alice = accounts.login("alice", "alice-password-123")
    store = OwnedReviewStore(accounts, ReviewStore(str(path)))
    with accounts._connect() as conn, conn:
        actor = accounts._session(conn, alice)
        uid = actor["id"]
        now = time.time()
        for i in range(55):
            conn.execute("INSERT INTO reviews (id, created_at, data, owner_user_id) VALUES (?,?,?,?)",
                         (f"act-{i:02d}", now - 1000 + i,
                          json.dumps({"filename": f"act{i}.txt", "status": "done"}), uid))
        for i in range(3):
            conn.execute("INSERT INTO reviews (id, created_at, data, owner_user_id) VALUES (?,?,?,?)",
                         (f"arc-{i}", now - 5000 + i,
                          json.dumps({"filename": f"arc{i}.txt", "status": "done", "archived": True}), uid))
    archived = store.list_reviews(alice, view="archived")
    assert [r["id"] for r in archived] == ["arc-2", "arc-1", "arc-0"]
    active = store.list_reviews(alice, limit=50)
    assert len(active) == 50 and all(r["id"].startswith("act-") for r in active)
