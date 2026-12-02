# -*- coding: utf-8 -*-
"""规则试验读取的基线状态判定（2A）：判定在读取的同一只读事务内，
按**表形态学**（正常 initialize 同事务齐建两表）区分可确认未初始化与
加载故障。codex 复核二三反例（只剩版本表/只剩空活动版本表/有历史版本
无活动指针）在此逐形态钉死。直调方（precheck/worker/upload）的
``except ValueError`` 拒绝契约由子类继承保留。

本文件同时恢复被 2A 提交（58b3d73）覆盖的五条既有回归（2B 流程收口
按 codex 裁定从父提交 d8d9671 恢复，断言只精确更新受合法文案/状态
变更影响处）：数据库规则快照驱动审查并记录来源、坏库和非回环时拒绝、
错误开关和账户模式禁用时拒绝、在途审查绑定已捕获版本、确认凭证绑定
正文与规则版本且只能使用一次。"""
import hashlib
import io
import sqlite3
import time
import uuid
from threading import Event

import pytest
import yaml
from docx import Document
from fastapi.testclient import TestClient

from app.api import routes
from app.main import app
from app.services.account_store import AccountStore
from app.services.rule_execution_trial import (
    RuleBaselineUninitialized,
    read_trial_versions,
)
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_versions import RuleVersionStore
from app.services.store import ReviewStore
from tests.helpers import wait_review_done

VERSION_ID = "0123456789abcdef0123456789abcdef"
VERSIONS_DDL = ("CREATE TABLE rule_versions (id TEXT PRIMARY KEY, "
                "category TEXT, sha256 TEXT, content BLOB, "
                "actor_id TEXT, created_at REAL)")
ACTIVE_DDL = ("CREATE TABLE rule_active_versions ("
              "category TEXT NOT NULL, version_id TEXT NOT NULL, "
              "generation INTEGER NOT NULL, PRIMARY KEY (category))")


def _prepare(path, *, has_versions: bool, versions_rows: int = 0,
             has_active: bool, active_rows: int = 0) -> None:
    with sqlite3.connect(path) as conn:
        if has_versions:
            conn.execute(VERSIONS_DDL)
            for _ in range(versions_rows):
                conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?,?,?)",
                             (VERSION_ID, "procurement", "0" * 64, b"x", "actor", 1.0))
        if has_active:
            conn.execute(ACTIVE_DDL)
            for _ in range(active_rows):
                conn.execute("INSERT INTO rule_active_versions VALUES (?,?,?)",
                             ("procurement", VERSION_ID, 1))


UNINITIALIZED = pytest.mark.parametrize("shape", [
    pytest.param(dict(has_versions=False, has_active=False), id="两表齐缺=从未初始化"),
    pytest.param(dict(has_versions=True, versions_rows=0,
                      has_active=True, active_rows=0), id="两表皆空=已实例化未初始化"),
])
FAULT = pytest.mark.parametrize("shape", [
    pytest.param(dict(has_versions=True, versions_rows=1,
                      has_active=False), id="只剩版本表（有行）"),
    pytest.param(dict(has_versions=True, versions_rows=0,
                      has_active=False), id="只剩版本表（空）"),
    pytest.param(dict(has_versions=False,
                      has_active=True, active_rows=1), id="只剩活动版本表（有行）"),
    pytest.param(dict(has_versions=False,
                      has_active=True, active_rows=0), id="只剩活动版本表（空）"),
    pytest.param(dict(has_versions=True, versions_rows=1,
                      has_active=True, active_rows=0), id="有历史版本无活动指针"),
])


@UNINITIALIZED
def test_uninitialized_shapes_raise_dedicated_subtype(tmp_path, shape):
    """两种真实首次使用形态 → 专用子类（_trial_versions 据此加标识头）。"""
    db = tmp_path / "accounts.sqlite"
    _prepare(db, **shape)
    with pytest.raises(RuleBaselineUninitialized, match="规则基线尚未初始化"):
        read_trial_versions(db)


@FAULT
def test_fault_shapes_raise_plain_valueerror_never_uninitialized(tmp_path, shape):
    """codex 三反例等故障形态 → 普通 ValueError（**不得**是专用子类——
    直调方拒绝行为不变，HTTP 层不给初始化标识）。"""
    db = tmp_path / "accounts.sqlite"
    _prepare(db, **shape)
    with pytest.raises(ValueError) as excinfo:
        read_trial_versions(db)
    assert not isinstance(excinfo.value, RuleBaselineUninitialized), \
        f"{shape}：故障形态不得被判成未初始化"


@pytest.mark.parametrize("shape", [
    pytest.param(dict(has_versions=False, has_active=False), id="两表齐缺但有审计记录"),
    pytest.param(dict(has_versions=True, versions_rows=0,
                      has_active=True, active_rows=0), id="两表皆空但有审计记录"),
])
def test_audit_record_with_lost_or_empty_tables_is_fault(tmp_path, shape):
    """codex 复核三：initialize 必写 account_audit——有初始化审计记录而
    规则表缺失/清空 = 数据丢失事故，抛普通 ValueError（故障），**绝不**
    判成未初始化（否则误导重建基线掩盖丢数据）。"""
    db = tmp_path / "accounts.sqlite"
    _prepare(db, **shape)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE account_audit (id TEXT PRIMARY KEY, "
                     "actor_id TEXT, action TEXT, target_id TEXT, created_at REAL)")
        conn.execute("INSERT INTO account_audit VALUES "
                     "(?, 'actor', 'initialize_rule_version', 'v1', 1.0)",
                     (VERSION_ID,))
    with pytest.raises(ValueError) as excinfo:
        read_trial_versions(db)
    assert not isinstance(excinfo.value, RuleBaselineUninitialized), \
        f"{shape['id']}：审计在而规则表丢/空=事故，不得判成未初始化"
    assert "初始化审计" in str(excinfo.value)


def test_column_structure_mismatch_is_fault_not_uninitialized(tmp_path):
    """codex 复核三：手工同名列不对的规则表（COUNT(*) 会成功）——空表
    先用实际读取语句验证必要字段，列缺失按加载故障处理。"""
    db = tmp_path / "accounts.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE rule_versions (id TEXT PRIMARY KEY, "
                     "bogus_column TEXT)")  # 同名但缺必要字段
        conn.execute("CREATE TABLE rule_active_versions ("
                     "category TEXT NOT NULL, version_id TEXT NOT NULL, "
                     "generation INTEGER NOT NULL, PRIMARY KEY (category))")
    with pytest.raises(sqlite3.OperationalError):
        read_trial_versions(db)


def test_normal_baseline_reads_through(tmp_path):
    """正常基线（两表齐、有行、摘要一致）照常读出——判定不拦正常路径。"""
    import hashlib

    from app.services.rule_snapshot import capture_rule_snapshot

    db = tmp_path / "accounts.sqlite"
    _prepare(db, has_versions=True, versions_rows=1,
             has_active=True, active_rows=1)
    content = capture_rule_snapshot("procurement").config_bytes  # 真实品类配置
    digest = hashlib.sha256(content).hexdigest()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE rule_versions SET content=?, sha256=? WHERE id=?",
                     (content, digest, VERSION_ID))
    versions = read_trial_versions(db)
    assert set(versions) == {"procurement"}
    assert versions["procurement"].sha256 == digest


def test_subclass_of_valueerror_preserves_caller_contract():
    """直调方契约：专用子类是 ValueError 的子类——precheck/worker/upload
    的 ``except ValueError`` 拒绝行为原样保留。"""
    assert issubclass(RuleBaselineUninitialized, ValueError)


# ---------------------------------------------------------------------------
# 以下为 2B 流程收口恢复的五条既有回归（自父提交 d8d9671 原样恢复；
# 仅按 2A 合法变更精确调整对应断言，拒绝原因与行为边界不变）。
# ---------------------------------------------------------------------------


@pytest.fixture
def trial(tmp_path, monkeypatch):
    path = tmp_path / "accounts.sqlite"
    accounts = AccountStore(path)
    admin = accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    token = accounts.login("admin", "testing-password-123")
    base = capture_rule_snapshot("procurement")
    initial = RuleVersionStore(accounts).initialize(token, "procurement", base.config_bytes)
    config = base.configuration()
    next(item for item in config["items"] if item["id"] == "subject_matter")["enabled"] = False
    raw = yaml.safe_dump(config, allow_unicode=True).encode()
    new_id = uuid.uuid4().hex
    with accounts._connect() as conn:
        conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?,?,?)", (new_id, "procurement", hashlib.sha256(raw).hexdigest(), raw, admin["id"], time.time()))
        conn.execute("UPDATE rule_active_versions SET version_id=?,generation=generation+1 WHERE category='procurement'", (new_id,))
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(path))
    monkeypatch.setenv("RULE_EXECUTION_DB_TRIAL", "1")
    monkeypatch.setenv("PRECHECK_ENABLED", "false")
    monkeypatch.setenv("CATEGORY_SUGGEST_ENABLED", "false")
    monkeypatch.setattr(routes, "store", ReviewStore(str(tmp_path / "reviews.sqlite")))
    return accounts, initial, new_id, raw


def _client(peer="127.0.0.1"):
    return TestClient(app, base_url="http://127.0.0.1:8000", client=(peer, 12345))


def test_trial_upload_executes_database_snapshot_and_records_version(trial):
    _, _, version_id, raw = trial
    origin = {"Origin": "http://127.0.0.1:8000"}
    with _client() as client:
        categories = client.get("/api/categories")
        assert categories.status_code == 200 and categories.json()["rule_source"] == "database_test"
        assert [item["id"] for item in categories.json()["categories"]] == ["procurement"]
        login = client.post("/api/local-accounts/login", json={"username": "admin", "password": "testing-password-123"}, headers=origin)
        assert login.status_code == 200
        versions = client.get("/api/local-accounts/rules/versions", headers={**origin, "X-CSRF-Token": login.json()["csrf_token"]})
        assert versions.json()["effective_in_reviews"] is True and versions.json()["execution_scope"] == "local_test"
        catalog = client.get("/api/rules/catalog").json()
        item = next(item for item in catalog["packs"][0]["items"] if item["id"] == "subject_matter")
        assert item["enabled"] is False
        response = client.post("/api/upload", data={"category": "procurement", "pasted_text": "采购合同。甲方采购乙方设备。"}, headers=origin)
        assert response.status_code == 200, response.text
        review = wait_review_done(client, response.json()["review_id"])
        assert review["status"] == "done"
        assert "subject_matter" not in {item["id"] for item in review["items"]}
        assert review["rule_provenance"] == {"source": "database_test", "category": "procurement",
                                               "content_sha256": hashlib.sha256(raw).hexdigest(),
                                               "version_id": version_id, "generation": 2}
        report = client.get(f"/api/review/{review['id']}/report")
        assert report.status_code == 200
        text = "\n".join(p.text for p in Document(io.BytesIO(report.content)).paragraphs)
        assert "数据库试验版本" in text and version_id in text and hashlib.sha256(raw).hexdigest() in text
        assert client.get("/api/rule-drafts/capability").status_code == 404
        assert client.post("/api/upload", data={"category": "procurement", "pasted_text": "采购合同", "force": "1"}, headers=origin).status_code == 409


def test_trial_fails_closed_on_bad_database_and_non_loopback(trial, monkeypatch):
    accounts, *_ = trial
    with _client("203.0.113.5") as remote:
        assert remote.get("/api/reviews").status_code == 403
        assert remote.get("/").status_code == 403
    with _client() as client:
        assert client.get("/api/categories", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        assert client.post("/api/upload", data={"pasted_text": "合同"}).status_code == 403
        assert client.post("/api/review/unknown/items/item/revision", headers={"Origin": "http://127.0.0.1:9999", "Sec-Fetch-Site": "same-site"}).status_code == 403
    with accounts._connect() as conn:
        conn.execute("DROP TRIGGER rule_versions_no_update")
        conn.execute("UPDATE rule_versions SET content=? WHERE id=(SELECT version_id FROM rule_active_versions)", (b"corrupted",))
    with _client() as client:
        assert client.get("/api/categories").status_code == 503
        assert client.post("/api/upload", data={"pasted_text": "合同"}, headers={"Origin": "http://127.0.0.1:8000"}).status_code == 503
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(accounts.path.parent / "missing.sqlite"))
    with _client() as client:
        assert client.get("/").status_code == 503


def test_trial_bad_flag_and_disabled_account_mode_fail_closed(trial, monkeypatch):
    monkeypatch.setenv("RULE_EXECUTION_DB_TRIAL", "unexpected")
    with _client() as client:
        response = client.get("/api/categories")
        assert response.status_code == 503 and response.headers["X-Rule-Execution-Trial"] == "invalid"
    monkeypatch.setenv("RULE_EXECUTION_DB_TRIAL", "1")
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "0")
    with _client() as client:
        response = client.get("/api/categories")
        assert response.status_code == 503 and response.headers["X-Rule-Execution-Trial"] == "database_test"


def test_inflight_review_keeps_captured_version_after_pointer_changes(trial, monkeypatch):
    accounts, initial, old_id, _ = trial
    started, release = Event(), Event()
    real_run = routes.run_review
    first = [True]

    def delayed(*args, **kwargs):
        if first[0]:
            first[0] = False
            started.set()
            assert release.wait(10)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(routes, "run_review", delayed)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with _client() as client:
        first_response = client.post("/api/upload", data={"category": "procurement", "pasted_text": "采购合同。甲方购买设备。"}, headers=origin)
        assert first_response.status_code == 200
        assert started.wait(5)
        try:
            with accounts._connect() as conn:
                conn.execute("UPDATE rule_active_versions SET version_id=?,generation=generation+1 WHERE category='procurement'", (initial["id"],))
        finally:
            release.set()
        old = wait_review_done(client, first_response.json()["review_id"])
        second_response = client.post("/api/upload", data={"category": "procurement", "pasted_text": "采购合同。甲方购买设备。"}, headers=origin)
        assert second_response.status_code == 200
        new = wait_review_done(client, second_response.json()["review_id"])
    assert old["rule_provenance"]["version_id"] == old_id and old["rule_provenance"]["generation"] == 2
    assert new["rule_provenance"]["version_id"] == initial["id"] and new["rule_provenance"]["generation"] == 3
    assert "subject_matter" not in {item["id"] for item in old["items"]}
    assert "subject_matter" in {item["id"] for item in new["items"]}


def test_trial_confirmation_binds_document_version_and_is_single_use(trial, monkeypatch):
    from app.services.precheck import PrecheckOutcome, PrecheckResult

    accounts, initial, _, _ = trial
    token = accounts.login("admin", "testing-password-123")
    lease = capture_rule_snapshot("lease")
    RuleVersionStore(accounts).initialize(token, "lease", lease.config_bytes)
    outcome = PrecheckOutcome(performed=True, result=PrecheckResult(detected_type="租赁合同", is_supported=True,
                              suggested_category="lease", confidence="high", summary="需要确认"))
    monkeypatch.setattr(routes.precheck_service, "run_precheck", lambda *args: outcome)
    origin = {"Origin": "http://127.0.0.1:8000"}
    body = {"category": "procurement", "stance": "neutral", "pasted_text": "合同内容，用于测试。"}
    with _client() as client:
        def confirmation():
            response = client.post("/api/upload", data=body, headers=origin)
            assert response.status_code == 200 and response.json()["status"] == "category_confirm"
            return response.json()["confirmation_token"]

        ticket = confirmation()
        altered = {**body, "pasted_text": "不同合同", "force": "1", "confirmation_token": ticket}
        assert client.post("/api/upload", data=altered, headers=origin).status_code == 409
        assert client.post("/api/upload", data={**body, "force": "1", "confirmation_token": ticket}, headers=origin).status_code == 409
        stale = confirmation()
        with accounts._connect() as conn:
            conn.execute("UPDATE rule_active_versions SET version_id=?,generation=generation+1 WHERE category='procurement'", (initial["id"],))
        assert client.post("/api/upload", data={**body, "force": "1", "confirmation_token": stale}, headers=origin).status_code == 409
        valid = confirmation()
        response = client.post("/api/upload", data={**body, "category": "lease", "force": "1", "confirmation_token": valid}, headers=origin)
        assert response.status_code == 200 and response.json()["status"] == "uploaded"
        assert wait_review_done(client, response.json()["review_id"])["status"] == "done"
        assert client.post("/api/upload", data={**body, "category": "lease", "force": "1", "confirmation_token": valid}, headers=origin).status_code == 409
