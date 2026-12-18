"""回滚演练第一步：用新代码（owned-full-capability）在演练库造数据——
新表（remediation_calls 等）+ 审查单新键（remediations/remediate_retry_ops），
供旧生产代码（6dca9e0）回滚兼容验证。模型层打桩，零真实调用。"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("ACCOUNT_LOCAL_ENABLED", "1")
os.environ.setdefault("ACCOUNT_DB_PATH", str(Path(sys.argv[1]).resolve()))
os.environ.setdefault("STORE_DB_PATH", str(Path(sys.argv[1]).resolve()).replace(".sqlite", "-shared.sqlite"))
os.environ.setdefault("CONTRACT_ACCOUNT_READ_TRIAL", "1")
os.environ.setdefault("CONTRACT_ACCOUNT_UPLOAD_TRIAL", "1")
os.environ.setdefault("RULE_EXECUTION_DB_TRIAL", "1")
os.environ.setdefault("PRECHECK_ENABLED", "false")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test-fake")
os.environ.setdefault("OWNED_REMEDIATION_CALL_BUDGET", "3")

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.services.account_store import AccountStore  # noqa: E402
from app.services.owned_review_store import OwnedReviewStore  # noqa: E402
from app.services import llm_client  # noqa: E402
from app.services.store import ReviewStore  # noqa: E402
from tests.helpers import create_active_account  # noqa: E402

db = Path(sys.argv[1]).resolve()
accounts = AccountStore(db)
accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
admin = accounts.login("admin", "testing-password-123")
create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
owned = OwnedReviewStore(accounts, ReviewStore(str(db)))
alice = accounts.login("alice", "alice-password-123")
text = "甲方应按约定支付货款。乙方应按期交付设备。设备验收合格后，双方签署验收单。"
rid = owned.create(
    alice, filename="演练合同", status="done", text=text, document_version="dv-d1",
    category="procurement",
    items=[
        {"id": "payment", "name": "付款安排", "status": "未找到"},
        {"id": "term", "name": "合同期限", "status": "需关注", "quote": "乙方应按期交付设备"},
    ])
owned.create(alice, filename="演练合同二", status="done", text="另一份。", document_version="dv-d2")

# 补写一次（stub 网络）：造 remediation_calls 行 + 审查单 remediations/remediate_retry_ops 键
def stub(**kwargs):
    return json.dumps({
        "elsewhere": {"found": False, "summary": "", "quotes": []},
        "draft": {"needed": True, "clause_draft": "甲方应在____（待填写：期限）内支付货款。",
                  "placement": "", "related": [], "blanks": ["期限"]},
    }, ensure_ascii=False)
llm_client.chat_completion = stub

with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345)) as a:
    origin = {"Origin": "http://127.0.0.1:8000"}
    r = a.post("/api/local-accounts/login", json={"username": "alice", "password": "alice-password-123"},
               headers=origin)
    ah = {"X-CSRF-Token": r.json()["csrf_token"]}
    url = f"/api/local-accounts/contracts/{rid}/items/payment/remediate"
    r1 = a.post(url, headers={**ah, **origin}).json()
    assert r1.get("mode") == "draft", r1
    r2 = a.post(url, json={"retry_unconfirmed": True, "request_id": "drill-op-1"},
                headers={**ah, **origin}).json()  # 成功条目重复提交 → 缓存回放
    assert r2.get("mode") == "draft"

import sqlite3
with sqlite3.connect(db) as conn:
    tables = sorted(row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    data = json.loads(conn.execute("SELECT data FROM reviews WHERE id=?", (rid,)).fetchone()[0])
print(json.dumps({"ok": True, "rid": rid, "tables": tables,
                  "new_keys": sorted(k for k in data if k in ("remediations", "remediate_retry_ops", "ask_thread"))},
                  ensure_ascii=False))
