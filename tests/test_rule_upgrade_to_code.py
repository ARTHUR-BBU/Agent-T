# -*- coding: utf-8 -*-
"""升级维护通路（gen2 专项）测试：/local-accounts/rules/upgrade-to-code。

护栏逐条：admin 双重校验/内容只取仓库文件/代次并发保护/备份确认/
审计留痕/旧版本保留可回。"""
import sqlite3

from fastapi.testclient import TestClient

from app.main import app
from app.services.account_store import AccountStore
from app.services.rule_versions import RuleVersionStore, capture_rule_snapshot

ORIGIN = {"Origin": "http://127.0.0.1:8000"}


def _setup(tmp_path):
    monkey_db = tmp_path / "accounts.sqlite"
    store = AccountStore(monkey_db)
    store.bootstrap_admin("admin", "管理员", "testing-password-123")
    return store, monkey_db


def _client():
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))


def _login(client, name, password):
    r = client.post("/api/local-accounts/login", json={"username": name, "password": password}, headers=ORIGIN)
    assert r.status_code == 200
    return {**ORIGIN, "X-CSRF-Token": r.json()["csrf_token"]}


def test_upgrade_full_flow_gen1_to_gen2(tmp_path, monkeypatch):
    """initialize(gen1, 旧内容) → upgrade-to-code → gen2 内容=仓库文件。"""
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "accounts.sqlite"))
    store, db_path = _setup(tmp_path)
    RuleVersionStore(store)  # ensure_tables：直插前先建齐 rule_* 表
    # gen1：用「缩减版」仓库文件种入（模拟旧代码时代初始化）——直接写库
    repo_bytes = capture_rule_snapshot("procurement").config_bytes
    old_bytes = repo_bytes[: len(repo_bytes) // 2]  # 与仓库文件必然不同
    import hashlib
    import time
    import uuid as _uuid
    with sqlite3.connect(db_path) as conn:
        v1 = _uuid.uuid4().hex
        conn.execute("INSERT INTO rule_versions (id,category,sha256,content,actor_id,created_at) "
                     "VALUES (?,?,?,?,?,?)", (v1, "procurement", hashlib.sha256(old_bytes).hexdigest(),
                                              old_bytes, "seed", time.time()))
        conn.execute("INSERT INTO rule_active_versions (category,version_id,generation) "
                     "VALUES ('procurement',?,1)", (v1,))
        conn.commit()
    with _client() as client:
        h = _login(client, "admin", "testing-password-123")
        url = "/api/local-accounts/rules/upgrade-to-code"
        # 未确认备份 → 422
        r = client.post(url, json={"category": "procurement", "expected_generation": 1,
                                   "request_id": "upg-test-00000001",
                                   "acknowledged_backup": False}, headers=h)
        assert r.status_code == 422
        # 代次不符 → 拒
        r = client.post(url, json={"category": "procurement", "expected_generation": 9,
                                   "request_id": "upg-test-00000002",
                                   "acknowledged_backup": True}, headers=h)
        assert r.status_code >= 400
        # 正路 → gen2，内容=仓库文件
        r = client.post(url, json={"category": "procurement", "expected_generation": 1,
                                   "request_id": "upg-test-00000003",
                                   "acknowledged_backup": True}, headers=h)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["generation"] == 2
        assert body["sha256"] == hashlib.sha256(repo_bytes).hexdigest()
        # 再升级（代次已变）→ 拒（幂等保护）
        r = client.post(url, json={"category": "procurement", "expected_generation": 1,
                                   "request_id": "upg-test-00000004",
                                   "acknowledged_backup": True}, headers=h)
        assert r.status_code >= 400
    # 库内核验：激活指针 gen2 指向新版本；旧版本 v1 内容原样保留（可回）
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT version_id, generation FROM rule_active_versions "
                           "WHERE category='procurement'").fetchone()
        assert row["generation"] == 2 and row["version_id"] != v1
        cur = conn.execute("SELECT content FROM rule_versions WHERE id=?", (row["version_id"],)).fetchone()
        assert bytes(cur["content"]) == repo_bytes
        old = conn.execute("SELECT content FROM rule_versions WHERE id=?", (v1,)).fetchone()
        assert bytes(old["content"]) == old_bytes
        audit = conn.execute("SELECT 1 FROM account_audit WHERE action='upgrade_rule_version_to_code'").fetchone()
        assert audit is not None


def test_upgrade_requires_admin(tmp_path, monkeypatch):
    """非 admin 会话 → 403（路由层）。"""
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "accounts.sqlite"))
    store, _ = _setup(tmp_path)
    admin_token = store.login("admin", "testing-password-123")
    from tests.helpers import create_active_account
    create_active_account(store, admin_token, "alice", "甲", "alice-password-123", "user")
    with _client() as client:
        uh = _login(client, "alice", "alice-password-123")
        r = client.post("/api/local-accounts/rules/upgrade-to-code",
                        json={"category": "procurement", "expected_generation": 1,
                              "request_id": "upg-test-00000005",
                              "acknowledged_backup": True}, headers=uh)
        assert r.status_code == 403
