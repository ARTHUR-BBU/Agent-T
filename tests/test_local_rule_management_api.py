"""Local rule candidates are submitted and reviewed as authenticated accounts."""
import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.services.account_store import AccountStore
from app.services.rule_candidate_validation import GoldCheckResult
from tests.helpers import create_active_account, fresh_add_draft


def _login_client(client, name, password):
    origin = {"Origin": "http://127.0.0.1:8000"}
    response = client.post("/api/local-accounts/login", json={"username": name, "password": password}, headers=origin)
    assert response.status_code == 200
    return {**origin, "X-CSRF-Token": response.json()["csrf_token"]}


def _client():
    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))


def test_account_bound_candidate_and_review_flow(tmp_path, monkeypatch):
    from app.services import rule_review_ledger, rule_validation_service

    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "accounts.sqlite"))
    store = AccountStore(tmp_path / "accounts.sqlite")
    store.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = store.login("admin", "testing-password-123")
    alice = create_active_account(store, admin_token, "alice", "甲", "alice-password-123", "user")
    create_active_account(store, admin_token, "bob", "乙", "bobby-password-123", "user")

    def runner(snapshot):
        import hashlib
        return GoldCheckResult(category=snapshot.category, candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                               input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
                               passed_tests=3, collected_tests=3, skipped_tests=0, failed_test_ids=(),
                               exit_code=0, output_sha256="b" * 64)

    monkeypatch.setattr(rule_validation_service, "run_gold_checks", runner)
    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", lambda snapshot: "a" * 64)
    origin = {"Origin": "http://127.0.0.1:8000"}
    with _client() as admin, _client() as user, _client() as other:
        def login(client, name, password):
            response = client.post("/api/local-accounts/login", json={"username": name, "password": password}, headers=origin)
            assert response.status_code == 200
            return {**origin, "X-CSRF-Token": response.json()["csrf_token"]}

        ah = login(admin, "admin", "testing-password-123")
        uh = login(user, "alice", "alice-password-123")
        oh = login(other, "bob", "bobby-password-123")
        url = "/api/local-accounts/rules"
        assert user.post(url + "/initialize", json={"category": "procurement"}, headers=uh).status_code == 403
        assert admin.post(url + "/initialize", json={"category": "procurement"}, headers=origin).status_code == 403
        initialized = admin.post(url + "/initialize", json={"category": "procurement"}, headers=ah)
        assert initialized.status_code == 200
        version = initialized.json()
        catalog = user.get(url + "/versions", headers=uh)
        assert catalog.status_code == 200 and catalog.json()["effective_in_reviews"] is False
        assert catalog.json()["versions"][0]["generation"] == 1
        draft = fresh_add_draft(version["sha256"], item_id="custom_delivery")
        payload = {"draft": draft, "expected_generation": 1, "request_id": uuid.uuid4().hex,
                   "examples_acknowledged": True}
        assert user.post(url + "/candidates", json={**payload, "submitted_by": "forged"}, headers=uh).status_code == 422
        assert user.post(url + "/candidates", json={**payload, "examples_acknowledged": False}, headers=uh).status_code == 422
        response = user.post(url + "/candidates", json=payload, headers=uh)
        assert response.status_code == 200, response.text
        candidate = response.json()
        assert candidate["submitted_by"] == alice["id"]
        assert len(user.get(url + "/candidates", headers=uh).json()["candidates"]) == 1
        assert other.get(url + "/candidates", headers=oh).json()["candidates"] == []
        second = user.post(url + "/candidates", json={**payload, "request_id": uuid.uuid4().hex,
                           "draft": {**draft, "item_id": "custom_delivery_two"}}, headers=uh)
        assert second.status_code == 200
        first_page = user.get(url + "/candidates?limit=1", headers=uh).json()
        assert first_page["has_more"] is True and len(first_page["next_before"]) == 32
        assert user.get(url + "/candidates?before=999999999999999999999999999", headers=uh).status_code == 422
        assert other.get(url + f"/candidates?before={first_page['next_before']}", headers=oh).status_code == 422
        third = user.post(url + "/candidates", json={**payload, "request_id": uuid.uuid4().hex,
                          "draft": {**draft, "item_id": "custom_delivery_three"}}, headers=uh)
        assert third.status_code == 200
        next_page = user.get(url + f"/candidates?limit=1&before={first_page['next_before']}", headers=uh).json()
        assert next_page["has_more"] is False
        assert first_page["candidates"][0]["id"] != next_page["candidates"][0]["id"]
        detail_url = url + "/candidates/" + candidate["id"]
        assert other.get(detail_url, headers=oh).status_code == 403
        assert user.get(detail_url, headers=uh).json()["status"] == "待测试"
        review = {"candidate_sha256": candidate["sha256"], "decision": "approve", "reason": "人工审核"}
        assert admin.post(detail_url + "/review", json=review, headers=ah).status_code == 422
        assert user.post(detail_url + "/review", json=review, headers=uh).status_code == 403
        tested = user.post(detail_url + "/validate", headers=uh)
        assert tested.status_code == 200 and tested.json()["passed"] is True
        approved = admin.post(detail_url + "/review", json={**review, "expected_validation_id": tested.json()["id"]}, headers=ah)
        assert approved.status_code == 200 and approved.json()["validation_id"] == tested.json()["id"]
        reviewed = user.get(detail_url, headers=uh).json()
        assert reviewed["status"] == "已审核"
        assert reviewed["submitted_by_display_name"] == "甲"
        assert reviewed["review"]["reviewer_display_name"] == "管理员"


def test_initializable_categories_empty_db_permissions_invalid_type_and_refresh(tmp_path, monkeypatch):
    """codex R4：管理员初始化可选品类来自可信本机规则文件清单——空库
    （无数据库试验版本）也必须有值；仅管理员可见；非法类型在服务端拒绝；
    初始化后清单不随数据库版本变化（刷新语义）。"""
    from app.services.checklist import list_categories

    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "accounts.sqlite"))
    store = AccountStore(tmp_path / "accounts.sqlite")
    store.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin_token = store.login("admin", "testing-password-123")
    create_active_account(store, admin_token, "alice", "甲", "alice-password-123", "user")

    with _client() as admin, _client() as user:
        ah = _login_client(admin, "admin", "testing-password-123")
        uh = _login_client(user, "alice", "alice-password-123")
        url = "/api/local-accounts/rules"
        # 空库：无任何数据库试验版本，初始化清单仍有值（来自可信文件清单）
        response = admin.get(url + "/initializable-categories", headers=ah)
        assert response.status_code == 200
        categories = response.json()["categories"]
        file_ids = {item["id"] for item in list_categories()}
        assert {item["id"] for item in categories} == file_ids
        assert all(set(item) == {"id", "label"} for item in categories)
        # 无权限：未登录、普通用户均拒绝（管理员会话必需）
        assert admin.get(url + "/initializable-categories").status_code in (401, 403)
        assert user.get(url + "/initializable-categories", headers=uh).status_code == 403
        # 非法类型：不在可信文件清单的品类初始化被拒（服务端权威校验，
        # 不信任前端下拉来源）
        assert admin.post(url + "/initialize", json={"category": "not_a_catalog_id"},
                          headers=ah).status_code == 422
        # 初始化后刷新：versions 出现该品类；清单仍为文件清单（不受影响）
        target = sorted(file_ids)[0]
        assert admin.post(url + "/initialize", json={"category": target}, headers=ah).status_code == 200
        versions = admin.get(url + "/versions", headers=ah).json()["versions"]
        assert {version["category"] for version in versions} == {target}
        again = admin.get(url + "/initializable-categories", headers=ah)
        assert again.status_code == 200
        assert {item["id"] for item in again.json()["categories"]} == file_ids


def test_real_trial_mode_gate_before_and_after_initialize(tmp_path, monkeypatch):
    """codex R6：真实试验模式（RULE_EXECUTION_DB_TRIAL=1）门禁次序——零基线
    时 /api/categories 原样 **503**（「请先初始化试验规则基线」= 拒绝审查，
    生产门禁不放松、不伪造空列表）；普通账户不能调管理员清单端点、不能
    初始化；管理员经可信清单端点初始化后才 200 并出现该品类。

    库准备：仅建立 RuleVersionStore 空表结构（read_trial_versions 需要），
    不初始化任何基线。"""
    from app.services.rule_versions import RuleVersionStore

    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "accounts.sqlite"))
    monkeypatch.setenv("RULE_EXECUTION_DB_TRIAL", "1")
    store = AccountStore(tmp_path / "accounts.sqlite")
    store.bootstrap_admin("admin", "管理员", "testing-password-123")
    RuleVersionStore(store)  # 仅空表结构；不初始化任何基线
    admin_token = store.login("admin", "testing-password-123")
    create_active_account(store, admin_token, "alice", "甲", "alice-password-123", "user")

    with _client() as admin, _client() as user:
        ah = _login_client(admin, "admin", "testing-password-123")
        uh = _login_client(user, "alice", "alice-password-123")
        url = "/api/local-accounts/rules"
        # 初始化前：零基线 → /api/categories 503 且带专用未初始化标识
        # （2A：可确认未初始化与加载故障分离——前端凭该头给初始化指引）
        uninit = admin.get("/api/categories", headers=ah)
        assert uninit.status_code == 503
        assert uninit.headers.get("X-Rule-Baseline-State") == "uninitialized"
        assert user.get("/api/categories", headers=uh).status_code == 503
        # 普通账户：不能调管理员专用清单端点，也不能初始化基线
        assert user.get(url + "/initializable-categories", headers=uh).status_code == 403
        assert user.post(url + "/initialize", json={"category": "procurement"},
                         headers=uh).status_code == 403
        # 尝试后仍然 503（普通账户的尝试不改变门禁状态）
        assert admin.get("/api/categories", headers=ah).status_code == 503
        assert user.get("/api/categories", headers=uh).status_code == 503
        # 管理员经可信清单端点拿到品类并初始化（清单端点不依赖试验版本）
        catalog = admin.get(url + "/initializable-categories", headers=ah)
        assert catalog.status_code == 200
        assert "procurement" in {item["id"] for item in catalog.json()["categories"]}
        assert admin.post(url + "/initialize", json={"category": "procurement"},
                          headers=ah).status_code == 200
        # 初始化后 /api/categories 才 200 并出现该品类（先基线后可见；
        # 部分初始化=只返回已启用品类，无专用标识头）
        after = admin.get("/api/categories", headers=ah)
        assert after.status_code == 200
        assert after.headers.get("X-Rule-Baseline-State") is None
        items = after.json()["categories"]
        assert "procurement" in {item["id"] for item in items}
        assert all(item["id"] == "procurement" for item in items)


def test_categories_baseline_state_separates_uninitialized_from_fault(
        tmp_path, monkeypatch):
    """2A 对照（codex 任务书 + 复核二）：/api/categories 区分「可确认
    未初始化」（503 + X-Rule-Baseline-State: uninitialized，前端据此给
    初始化指引）与「加载故障」（503 无该标识、给可重试文案）。判定在
    读取的同一只读事务内（rule_execution_trial.read_trial_versions），
    形态学=正常流程可达性（initialize 同事务齐建两表）：
    a. 两表齐缺（已建管理员、从未实例化规则存储）→ 未初始化，且读取
       **不建表**（零副作用）；
    b. 两表皆空（已实例化、基线为空）→ 未初始化；
    c-e. 只剩一表（哪怕空表）= 半套 → 加载故障无标识；
    f. versions 有行、active 空（有历史版本无活动指针）→ 加载故障；
    g. 摘要不匹配 → 加载故障；故障态实证旧模式头 X-Rule-Execution-Trial
    仍在。凡有历史版本（versions 非空）一律不得给未初始化标识。"""
    import sqlite3

    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    accounts_path = tmp_path / "accounts.sqlite"
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(accounts_path))
    monkeypatch.setenv("RULE_EXECUTION_DB_TRIAL", "1")
    store = AccountStore(accounts_path)
    store.bootstrap_admin("admin", "管理员", "testing-password-123")

    # a. 规则表尚未创建（管理员已建、从未初始化）→ 未初始化形态 + 不建表
    with _client() as admin:
        ah = _login_client(admin, "admin", "testing-password-123")
        fresh = admin.get("/api/categories", headers=ah)
        assert fresh.status_code == 503
        assert fresh.headers.get("X-Rule-Baseline-State") == "uninitialized"
    with sqlite3.connect(accounts_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "rule_versions" not in tables and "rule_active_versions" not in tables, \
        "读取不得建表（只读快照零副作用）"

    # b. 表已建、基线为空 → 未初始化形态
    from app.services.rule_versions import RuleVersionStore
    RuleVersionStore(store)
    with _client() as admin:
        ah = _login_client(admin, "admin", "testing-password-123")
        empty = admin.get("/api/categories", headers=ah)
        assert empty.status_code == 503
        assert empty.headers.get("X-Rule-Baseline-State") == "uninitialized"

    # c. 半套表：active 有行、versions 缺失 → 加载故障（无专用标识，
    #    旧模式头仍在——前端只认「状态码+专用标识」同时匹配）
    version_id = "0123456789abcdef0123456789abcdef"

    def reset_tables(conn, *, versions_ddl: str | None, versions_rows: int,
                     active_ddl: str | None, active_rows: int) -> None:
        for table in ("rule_active_versions", "rule_versions"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        if versions_ddl:
            conn.execute(versions_ddl)
            for _ in range(versions_rows):
                conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?,?,?)",
                             (version_id, "procurement", "0" * 64, b"x", "actor", 1.0))
        if active_ddl:
            conn.execute(active_ddl)
            for _ in range(active_rows):
                conn.execute("INSERT INTO rule_active_versions VALUES (?,?,?)",
                             ("procurement", version_id, 1))

    versions_ddl = ("CREATE TABLE rule_versions (id TEXT PRIMARY KEY, "
                    "category TEXT, sha256 TEXT, content BLOB, "
                    "actor_id TEXT, created_at REAL)")
    active_ddl = ("CREATE TABLE rule_active_versions ("
                  "category TEXT NOT NULL, version_id TEXT NOT NULL, "
                  "generation INTEGER NOT NULL, PRIMARY KEY (category))")
    # c-g. 半套表与历史版本形态（codex 三反例）→ 一律加载故障（无专用
    # 标识）；凡 versions 有行=曾初始化过，绝不得给初始化指引
    fault_scenarios = [
        ("只剩 versions 表（有行，active 缺）", versions_ddl, 1, None, 0),
        ("只剩 versions 表（空，active 缺）", versions_ddl, 0, None, 0),
        ("只剩 active 表（有行，versions 缺）", None, 0, active_ddl, 1),
        ("只剩 active 表（空，versions 缺）", None, 0, active_ddl, 0),
        ("versions 有行、active 空（有历史版本无活动指针）", versions_ddl, 1, active_ddl, 0),
    ]
    for label, versions_ddl_i, versions_rows_i, active_ddl_i, active_rows_i in fault_scenarios:
        with sqlite3.connect(accounts_path) as conn:
            reset_tables(conn, versions_ddl=versions_ddl_i, versions_rows=versions_rows_i,
                         active_ddl=active_ddl_i, active_rows=active_rows_i)
        with _client() as admin:
            ah = _login_client(admin, "admin", "testing-password-123")
            fault = admin.get("/api/categories", headers=ah)
            assert fault.status_code == 503, f"{label}：必须仍拒绝审查"
            assert fault.headers.get("X-Rule-Baseline-State") is None, \
                f"{label}：加载故障不得给未初始化标识"
            assert fault.headers.get("X-Rule-Execution-Trial") == "database_test", \
                f"{label}：旧模式头必须保留（前端用它识别来源）"

    # h. 摘要不匹配 → 加载故障（无专用标识）
    with sqlite3.connect(accounts_path) as conn:
        reset_tables(conn, versions_ddl=versions_ddl, versions_rows=1,
                     active_ddl=active_ddl, active_rows=1)
    with _client() as admin:
        ah = _login_client(admin, "admin", "testing-password-123")
        corrupt = admin.get("/api/categories", headers=ah)
        assert corrupt.status_code == 503
        assert corrupt.headers.get("X-Rule-Baseline-State") is None

    # i-j. 初始化审计反例（codex 复核三）：initialize 必写 account_audit
    # （rule_versions.py:85）——有审计记录而规则表缺失/清空 = 数据丢失
    # 事故，**不得**判成未初始化（否则误导管理员重建基线掩盖丢数据）
    audit_ddl = ("CREATE TABLE IF NOT EXISTS account_audit (id TEXT PRIMARY KEY, "
                 "actor_id TEXT, action TEXT, target_id TEXT, created_at REAL)")
    audit_scenarios = [
        ("两表齐缺但有初始化审计记录", None, 0, None, 0),
        ("两表皆空但有初始化审计记录", versions_ddl, 0, active_ddl, 0),
    ]
    for label, versions_ddl_i, versions_rows_i, active_ddl_i, active_rows_i in audit_scenarios:
        with sqlite3.connect(accounts_path) as conn:
            reset_tables(conn, versions_ddl=versions_ddl_i, versions_rows=versions_rows_i,
                         active_ddl=active_ddl_i, active_rows=active_rows_i)
            conn.execute(audit_ddl)
            conn.execute("INSERT INTO account_audit VALUES "
                         "(?, 'actor', 'initialize_rule_version', 'v1', 1.0)",
                         (uuid.uuid4().hex,))
        with _client() as admin:
            ah = _login_client(admin, "admin", "testing-password-123")
            lost = admin.get("/api/categories", headers=ah)
            assert lost.status_code == 503, f"{label}：必须仍拒绝审查"
            assert lost.headers.get("X-Rule-Baseline-State") is None, \
                f"{label}：审计在而规则表丢=数据丢失事故，不得给未初始化标识"

    # k. 共用入口反例（codex 复核三 + 复核四修正）：专用标识**只在
    # /api/categories** 返回。本段重置为**真正的首次使用库**——两规则表
    # 缺失且**无初始化审计记录**（前一组故障形态留下的审计行会把分类推
    # 进故障分支，验不到未初始化面）；先断言品类接口带初始化标识，再断
    # 言目录共用入口 503 且无标识
    with sqlite3.connect(accounts_path) as conn:
        reset_tables(conn, versions_ddl=None, versions_rows=0,
                     active_ddl=None, active_rows=0)
        conn.execute("DELETE FROM account_audit WHERE action='initialize_rule_version'")
    with _client() as admin:
        ah = _login_client(admin, "admin", "testing-password-123")
        categories = admin.get("/api/categories", headers=ah)
        assert categories.status_code == 503
        assert categories.headers.get("X-Rule-Baseline-State") == "uninitialized", \
            "真·首次使用库：品类接口必须带初始化标识"
        catalog = admin.get("/api/rules/catalog", headers=ah)
        assert catalog.status_code == 503, "共用入口未初始化仍拒绝"
        assert catalog.headers.get("X-Rule-Baseline-State") is None, \
            "专用标识不得从共用入口发出（前端初始化引导只在品类加载处）"
