"""Account-bound candidate UI shows its local, non-publishing scope."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from tests.test_frontend_e2e import base_url, desktop_page, pw_browser  # noqa: E402,F401
from tests.test_frontend_e2e import _free_port  # noqa: E402


def test_trial_warning_and_confirmation_token_are_visible_and_sent(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    requests = []
    categories = [{"id": "procurement", "label": "采购合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}},
                  {"id": "lease", "label": "租赁合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}}]
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", headers={"X-Rule-Execution-Trial": "database_test"},
        body=json.dumps({"rule_source": "database_test", "categories": categories}, ensure_ascii=False)))

    def upload(route):
        requests.append(route.request.post_data or "")
        if len(requests) == 1:
            response = {"status": "category_confirm", "suggested_category": "lease", "supported_categories": categories,
                        "confirmation_token": "trial-token", "precheck": {"detected_type": "租赁合同", "summary": "需确认"}}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(response, ensure_ascii=False))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "status": "category_confirm", "suggested_category": None,
                "precheck": {"detected_type": "测试", "summary": "测试已收到确认"}}, ensure_ascii=False))

    page.route("**/api/upload", upload)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#rule-execution-trial-warning").wait_for(state="visible")
    assert "尚未按账户隔离" in page.locator("#rule-execution-trial-warning").inner_text()
    page.locator("#entry-paste").click()
    page.locator("#paste-text").fill("合同文本测试")
    page.locator("#btn-upload").click()
    page.locator("#precheck-dialog").wait_for(state="visible")
    page.locator("#btn-precheck-switch").click()
    page.get_by_text("测试已收到确认").wait_for()
    assert len(requests) == 2 and "confirmation_token" in requests[1] and "trial-token" in requests[1]


def test_category_fetch_invalid_response_disables_upload(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", headers={"X-Rule-Execution-Trial": "database_test"}, body="invalid-json"))
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#rule-execution-trial-warning").wait_for(state="visible")
    assert "尚未按账户隔离" in page.locator("#rule-execution-trial-warning").inner_text()
    page.locator("#entry-paste").click()
    page.locator("#paste-text").fill("合同测试")
    assert page.locator("#category").is_disabled()
    assert page.locator("#btn-upload").is_disabled()
    page.locator("#entry-file").click()
    assert page.locator("#btn-upload").is_disabled()


def test_upload_availability_and_server_category_list(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    pending = []
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"categories": [
            {"id": "lease", "label": "新租赁名称", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}}
        ]}, ensure_ascii=False)))
    page.route("**/api/upload", lambda route: pending.append(route))
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#entry-paste").click()
    page.wait_for_function("!document.querySelector('#btn-upload').disabled")
    assert page.locator("#category option").count() == 1
    assert page.locator("#category").input_value() == "lease"
    assert page.locator("#category option").inner_text() == "新租赁名称"
    page.locator("#paste-text").fill("甲" * 200001)
    assert page.locator("#btn-upload").is_disabled()
    page.locator("#paste-text").fill("测试合同")
    page.locator("#btn-upload").click()
    page.wait_for_function("document.querySelector('#btn-upload').disabled")
    page.locator("#entry-file").click()
    assert page.locator("#btn-upload").is_disabled()
    page.locator("#entry-paste").click()
    assert page.locator("#btn-upload").is_disabled()
    assert len(pending) == 1
    pending[0].fulfill(status=200, content_type="application/json", body=json.dumps({
        "status": "category_confirm", "precheck": {"detected_type": "测试", "summary": "已收到"}
    }, ensure_ascii=False))
    page.locator("#precheck-dialog").wait_for(state="visible")


def test_real_browser_uses_database_rule_snapshot(pw_browser, tmp_path):  # noqa: F811
    import hashlib
    import uuid

    import yaml

    from app.services.account_store import AccountStore
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore

    account_db = tmp_path / "accounts.sqlite"
    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin("admin", "测试管理员", "testing-password-123")
    token = accounts.login("admin", "testing-password-123")
    base = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(token, "procurement", base.config_bytes)
    config = base.configuration()
    next(item for item in config["items"] if item["id"] == "subject_matter")["enabled"] = False
    content = yaml.safe_dump(config, allow_unicode=True).encode()
    digest = hashlib.sha256(content).hexdigest()
    version_id = uuid.uuid4().hex
    with accounts._connect() as conn:
        conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?,?,?)", (version_id, "procurement", digest, content, admin["id"], time.time()))
        conn.execute("UPDATE rule_active_versions SET version_id=?, generation=2 WHERE category='procurement'", (version_id,))
    port = _free_port()
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE") if k in os.environ}
    env.update(ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(account_db), STORE_DB_PATH=str(tmp_path / "reviews.sqlite"),
               RULE_EXECUTION_DB_TRIAL="1", PRECHECK_ENABLED="false", CATEGORY_SUGGEST_ENABLED="false", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    context = None
    url = f"http://127.0.0.1:{port}"
    try:
        context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
        deadline = time.time() + 45
        while True:
            try:
                with urllib.request.urlopen(url + "/health", timeout=1):
                    break
            except OSError:
                if proc.poll() is not None:
                    pytest.fail(f"local trial server exited with code {proc.returncode}")
                if time.time() >= deadline:
                    pytest.fail("local trial server did not start")
                time.sleep(0.2)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        page.locator("#rule-execution-trial-warning").wait_for(state="visible")
        page.locator("#entry-paste").click()
        page.locator("#paste-text").fill("采购合同。甲方向乙方采购测试设备。")
        page.locator("#btn-upload").click()
        page.locator("#results-body").wait_for(state="visible", timeout=30000)
        assert "数据库试验版本" in page.locator("#results-meta").inner_text()
        assert digest[:12] in page.locator("#results-meta").inner_text()
        # href 仅在 status=done 的最终渲染时设置；部分渲染（规则已出/AI 未完）
        # 时结果已可见但 href 还没挂——显式等最终渲染（慢 CI 竞态，本地快机
        # 器看不到该间隙）
        expect(page.locator("#btn-export-report")).to_have_attribute(
            "href", re.compile(r"/api/review/.+/report$"), timeout=30000)
        href = page.locator("#btn-export-report").get_attribute("href")
        review_id = href.rstrip("/").split("/")[-2]
        review = page.evaluate("async id => (await (await fetch('/api/review/' + id)).json())", review_id)
        assert review["rule_provenance"]["version_id"] == version_id
        assert review["rule_provenance"]["generation"] == 2
        assert review["rule_provenance"]["content_sha256"] == digest
        assert "subject_matter" not in {item["id"] for item in review["items"]}
    finally:
        try:
            if context is not None:
                context.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def test_candidate_review_uses_current_account_and_shows_scope(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    calls = []
    version = {"category": "procurement", "label": "采购合同", "generation": 1, "sha256": "a" * 64,
               "items": [{"id": "subject", "name": "主体", "description": "说明", "enabled": True, "has_hardline": False}],
               "segments": [{"key": "A", "name": "主体"}]}

    def respond(route):
        request = route.request
        path = request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        calls.append((request.method, path, request.headers.get("x-csrf-token")))
        if path == "/capability":
            body = {"available": True, "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [version], "effective_in_reviews": False, "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.get_by_text("规则变更需经管理员审核、并通过完整回归后才会生效").wait_for()
    # R3 批次三：管理员默认落点=审核队列，候选表单在「提交候选」Tab
    page.locator("#rule-tab-candidates").click()
    page.locator("#rule-review-version").select_option("procurement")
    field = page.locator("#rule-review-item-id").bounding_box()
    close = page.locator("#rule-review-close").bounding_box()
    assert field and field["width"] >= 200 and field["height"] >= 36
    assert close and close["height"] >= 32
    assert ("GET", "/rules/versions", "token") in calls


def test_global_validation_block_disables_candidate_controls(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    version = {"category": "procurement", "label": "采购合同", "generation": 1, "sha256": "a" * 64,
               "items": [], "segments": []}

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [version], "validation_blocked": True}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待测试", "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待测试", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path.endswith("/validations"):
            body = {"validations": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.get_by_text("规则测试已暂停", exact=False).wait_for()
    page.locator("#rule-review-list button").click()
    page.locator("#rule-review-detail").wait_for()
    assert page.locator("#rule-review-validate").is_disabled()
    assert page.locator("#rule-review-decision").is_visible()
    assert page.locator('#rule-review-decision button[value="approve"]').is_disabled()
    assert page.locator('#rule-review-decision button[value="reject"]').is_enabled()


def test_timeout_updates_global_pause_without_reopening_dialog(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    state = {"blocked": False}

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": state["blocked"]}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待测试", "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待测试", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path == "/rules/candidates/a/validate":
            state["blocked"] = True
            body = {"passed": False, "exit_code": None}
        elif path.endswith("/validations"):
            body = {"validations": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    page.locator("#rule-review-validate").click()
    page.get_by_text("规则测试已暂停", exact=False).wait_for()
    assert page.locator("#rule-review-validate").is_disabled()
    assert page.locator('#rule-review-decision button[value="approve"]').is_disabled()
    assert page.locator('#rule-review-decision button[value="reject"]').is_enabled()


def test_status_refresh_failure_disables_already_visible_approval(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    state = {"failed": False}

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            if state["failed"]:
                route.fulfill(status=200, content_type="application/json", body="invalid-json")
                return
            body = {"versions": [], "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待审核", "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待审核", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path == "/rules/candidates/a/validate":
            state["failed"] = True
            body = {"passed": False, "exit_code": None}
        elif path.endswith("/validations"):
            body = {"validations": [{"id": "v1", "passed": True, "exit_code": 0,
                                      "passed_tests": 1, "collected_tests": 1, "skipped_tests": 0,
                                      "failed_test_ids": [], "scope": "测试"}]}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    # 确定性同步点：详情（含校验历史）渲染完成 → selected 就绪；否则点
    # 「运行测试」会被 handler 的静默守卫（!selected 直接 return）吞掉
    # （CI 偶发 flake 根因：慢机上先点后载，validate 请求从未发出）
    page.get_by_text("最近一次已完成的品类金标").wait_for(timeout=15000)
    approve = page.locator('#rule-review-decision button[value="approve"]')
    # 慢 CI 竞态防护：状态刷新异步解锁按钮，显式等待替代即时断言
    expect(approve).to_be_enabled(timeout=10000)
    page.locator("#rule-review-validate").click()
    # 断言**终态文案**而非中间瞬态：validate 失败先置「规则测试已暂停」，
    # 随后的状态刷新（stub 故意坏 JSON）抛错 → setValidationBlocked(true)
    # 缺省 reason 如实降级为「尚未确认」（前端行为正确；本地快机器恰落在
    # 瞬态窗口内假绿，慢 CI 上瞬态早闭——等中间态必超时）
    page.get_by_text("规则测试状态尚未确认").wait_for(timeout=15000)
    expect(approve).to_be_disabled(timeout=10000)
    expect(page.locator('#rule-review-decision button[value="reject"]')).to_be_enabled(timeout=10000)


def test_candidate_controls_wait_for_validation_state(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    delayed = []

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/rules/versions":
            delayed.append(route)
            return
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待审核", "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待审核", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path.endswith("/validations"):
            body = {"validations": [{"id": "v1", "passed": True, "exit_code": 0, "passed_tests": 1,
                                      "collected_tests": 1, "skipped_tests": 0, "failed_test_ids": [], "scope": "测试"}]}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    page.locator("#rule-review-detail").wait_for()
    assert delayed
    assert page.locator("#rule-review-validate").is_disabled()
    assert page.locator('#rule-review-decision button[value="approve"]').is_disabled()
    assert page.locator('#rule-review-decision button[value="reject"]').is_enabled()
    delayed[0].fulfill(status=200, content_type="application/json", body=json.dumps({"versions": [], "validation_blocked": False}))
    page.wait_for_function("!document.querySelector('#rule-review-validate').disabled")
    assert page.locator('#rule-review-decision button[value="approve"]').is_enabled()
    page.locator("#rule-review-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    page.wait_for_function("document.querySelector('#rule-review-detail').classList.contains('hidden') === false")
    for _ in range(40):
        if len(delayed) == 2:
            break
        page.wait_for_timeout(50)
    assert len(delayed) == 2
    delayed[1].fulfill(status=200, content_type="application/json", body=json.dumps({"versions": [
        {"category": "procurement", "label": "采购", "generation": 1, "items": [], "segments": []}]}))
    page.wait_for_function("document.querySelector('#rule-review-version').options.length === 2")
    assert page.locator("#rule-review-validate").is_disabled()
    assert page.locator('#rule-review-decision button[value="approve"]').is_disabled()


def test_successful_validation_enables_approval_without_reopening(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    state = {"tested": False}

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False, "validation_state": "ready"}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待审核" if state["tested"] else "待测试", "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待审核" if state["tested"] else "待测试", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}}, "examples": {}, "review": None}
        elif path == "/rules/candidates/a/validate":
            state["tested"] = True
            body = {"passed": True, "exit_code": 0}
        elif path.endswith("/validations"):
            body = {"validations": [{"id": "v1", "passed": True, "exit_code": 0, "passed_tests": 1,
                                      "collected_tests": 1, "skipped_tests": 0, "failed_test_ids": [], "scope": "测试"}] if state["tested"] else []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    page.locator("#rule-review-validate").click()
    page.wait_for_function("!document.querySelector('#rule-review-decision button[value=approve]').disabled")


def test_switching_candidate_and_account_clears_old_sensitive_detail(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    delayed = []
    version = {"category": "procurement", "label": "采购合同", "generation": 1, "sha256": "a" * 64,
               "items": [], "segments": []}

    def respond(route):
        request = route.request
        path = request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True, "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [version], "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待审核", "sha256": "a" * 64},
                                   {"id": "b", "category": "procurement", "status": "待审核", "sha256": "b" * 64}]}
        elif path == "/rules/candidates/b":
            delayed.append(route)
            return
        elif path.endswith("/validations"):
            body = {"validations": [{"id": "old", "passed": False, "exit_code": 1,
                                     "passed_tests": 2, "collected_tests": 3, "skipped_tests": 0,
                                     "failed_test_ids": ["failed_case"], "scope": "金标专项"}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待审核", "submitted_by": "owner",
                    "reason": "甲原因", "change": {"before": None, "after": {"name": "甲"}},
                    "examples": {"positive": "SECRET A", "negative": "反例"}, "review": None}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    rows = page.locator("#rule-review-list .rule-review-row")
    rows.nth(0).get_by_role("button", name="查看").click()
    page.get_by_text("应命中示例：SECRET A").wait_for()
    assert page.locator('#rule-review-decision button[value="approve"]').is_disabled()
    rows.nth(1).get_by_role("button", name="查看").click()
    page.wait_for_timeout(200)
    assert delayed and page.locator("#rule-review-detail").is_hidden()
    assert "SECRET A" not in page.locator("#rule-review-detail-body").inner_text()
    page.evaluate("""() => {
      window.AgentLocalAccounts.user = () => ({id: 'other', role: 'admin', must_change_password: false});
      window.dispatchEvent(new CustomEvent('agent-local-account'));
    }""")
    assert not page.locator("#rule-review-dialog").evaluate("node => node.open")
    assert "SECRET A" not in page.locator("#rule-review-dialog").inner_text()
    delayed[0].fulfill(status=200, content_type="application/json", body="{}")


def test_admin_rollback_warns_when_refresh_fails(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    calls = []
    completed = []
    old_id, current_id = "a" * 32, "b" * 32

    def respond(route):
        request = route.request
        path = request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        calls.append((path, request.headers.get("x-csrf-token"), request.post_data))
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [], "release_trial_available": True, "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": []}
        elif path == "/rules/release-history":
            if completed:
                route.fulfill(status=200, content_type="application/json", body="invalid-json")
                return
            body = {"active": [{"category": "procurement", "version_id": current_id, "generation": 2}],
                    "events": [], "events_truncated": True,
                    "versions": [{"id": old_id, "category": "procurement", "sha256": "c" * 64}]}
        elif path == "/rules/rollback":
            completed.append(True)
            body = {"generation": 3}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.on("dialog", lambda dialog: dialog.accept())
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    # R3 批次三：回滚区在「版本与回滚」Tab（管理员默认落点=审核队列）
    page.locator("#rule-tab-release").click()
    page.get_by_text("仅显示最近 100 条记录或版本", exact=False).wait_for()
    page.locator("#rule-rollback-target").select_option(old_id)
    page.locator("#rule-rollback-reason").fill("恢复上一版本")
    page.locator("#rule-rollback-submit").click()
    page.get_by_text("回滚已完成，但记录刷新失败；请重新打开规则管理查看。").wait_for()
    assert page.locator("#rule-rollback-submit").is_disabled()
    rollback = next(call for call in calls if call[0] == "/rules/rollback")
    assert rollback[1] == "token"
    assert json.loads(rollback[2])["expected_generation"] == 2


def test_real_local_candidate_gold_and_named_self_review(pw_browser, tmp_path):  # noqa: F811
    from app.services.account_store import AccountStore

    account_db = tmp_path / "accounts.sqlite"
    AccountStore(account_db).bootstrap_admin("admin", "管理员甲", "testing-password-123")
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k not in ("DEEPSEEK_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY", "XAI_API_KEY", "GROK_API_KEY")}
    env.update(ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(account_db), STORE_DB_PATH=str(tmp_path / "reviews.sqlite"), PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 45
        while True:
            try:
                with urllib.request.urlopen(url + "/health", timeout=1):
                    break
            except OSError:
                if time.time() >= deadline:
                    pytest.fail("local rule review server did not start")
                time.sleep(0.2)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        page.locator("#btn-local-accounts").click()
        page.locator("#account-login-username").fill("admin")
        page.locator("#account-login-password").fill("testing-password-123")
        page.locator("#account-login-form button[type=submit]").click()
        page.get_by_text("管理员甲 · 管理员").wait_for()
        page.locator("#account-close").click()
        page.locator("#btn-rule-review").click()
        # R3 批次三 Tab 化：初始化基线/提交候选分属两个 Tab
        page.locator("#rule-tab-init").click()
        page.locator("#rule-review-init-category").select_option("procurement")
        page.locator("#rule-review-init button[type=submit]").click()
        # FB-04：成功提示带品类显示名（此前本用例断言旧固定文案，同步）
        page.get_by_text("【采购合同】规则基线已初始化，新审查即可使用。").wait_for()
        page.locator("#rule-tab-candidates").click()
        page.locator("#rule-review-version").select_option("procurement")
        page.locator("#rule-review-item-id").fill("custom_delivery")
        page.locator("#rule-review-name").fill("样例交付条款")
        page.locator("#rule-review-description").fill("检查样例交付条款")
        page.locator("#rule-review-segment").select_option("B")
        page.locator("#rule-review-literal").fill("样例交付条款")
        page.locator("#rule-review-positive").fill("按照样例交付条款验收")
        page.locator("#rule-review-negative").fill("签收验收单")
        page.locator("#rule-review-reason").fill("明确交付范围")
        page.locator("#rule-review-ack").check()
        page.locator("#rule-review-submit").click()
        page.get_by_text("候选已提交，等待管理员审核。").wait_for()
        # R3 批次三 Tab 化：候选详情（金标/审核）在「审核队列」Tab 内
        page.locator("#rule-tab-queue").click()
        page.locator("#rule-review-validate").click()
        page.get_by_text("品类金标通过；仍需人工审核和完整回归").wait_for(timeout=180000)
        page.locator("#rule-review-reason-decision").fill("核对了测试结果")
        page.locator('#rule-review-decision button[value="approve"]').click()
        page.get_by_text("审核已记录。候选需通过完整回归后才会发布。").wait_for()
        page.get_by_text("管理员自审 · 核对了测试结果", exact=False).wait_for()
    finally:
        context.close()
        proc.terminate()
        proc.wait(timeout=10)


def test_admin_init_categories_come_from_trusted_catalog_not_trial_list(desktop_page, base_url):  # noqa: F811
    """codex R4：试验模式新库 /api/categories 为空，初始化下拉必须改用
    可信清单端点——此处 /api/categories 返回空、initializable-categories
    返回 lease，断言下拉出现 lease（来源已切换）。"""
    page = desktop_page
    version = {"category": "procurement", "label": "采购合同", "generation": 1, "sha256": "b" * 64,
               "items": [], "segments": []}

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [version], "validation_blocked": False, "validation_state": "ready", "release_trial_available": False}
        elif path == "/rules/initializable-categories":
            body = {"categories": [{"id": "lease", "label": "租赁合同（可信清单）"}]}
        elif path == "/rules/candidates":
            body = {"candidates": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    # 试验模式真实行为：/api/categories 空列表（新库无数据库版本）
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"categories": []})))
    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    # 初始化下拉出现可信清单选项（来源不再是空试验列表）；option 不可见，
    # 须用 attached 而非默认 visible（codex 复跑 R6）
    page.locator("#rule-review-init-category option[value='lease']").wait_for(
        state="attached", timeout=15000)
    assert page.locator("#rule-review-init-category option[value='lease']").inner_text() == "租赁合同（可信清单）"


def test_non_admin_init_form_hidden_and_catalog_not_fetched(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    catalog_calls = []

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "u1", "display_name": "用户", "role": "user", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False, "validation_state": "ready", "release_trial_available": False}
        elif path == "/rules/initializable-categories":
            catalog_calls.append(route)
            route.fulfill(status=403, content_type="application/json", body=json.dumps({"detail": "无权限"}))
            return
        elif path == "/rules/candidates":
            body = {"candidates": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("用户 · 普通用户").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    # R3 批次三 Tab 化：普通用户默认落点=提交候选，队列断言先切「审核队列」
    page.locator("#rule-tab-queue").click()
    page.get_by_text("暂无候选").wait_for()
    assert page.locator("#rule-review-init").is_hidden()
    assert not catalog_calls  # 普通用户不请求管理员专用清单端点


def test_init_categories_delayed_failure_and_recovery(pw_browser, base_url):  # noqa: F811
    """codex R5/R6：清单加载期间下拉/按钮禁用且无旧值；失败给可理解提示并
    保持禁用；恢复后重开对话框启用。

    用自有 page 而非 desktop_page：500 失败响应会在浏览器 console 产生一条
    **预期内**的资源加载错误，desktop_page 夹具 teardown 断言全部 console
    error 为空会误报。这里自行收集并**只过滤该预期资源错误**，其余任何
    错误（真实 JS 错误、其他资源错误）仍一律断言失败——不掩盖真实问题。"""
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    state = {"fail": True}
    delayed = []

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False, "validation_state": "ready", "release_trial_available": False}
        elif path == "/rules/initializable-categories":
            if state["fail"]:
                delayed.append(route)
                return  # 挂起不答复：观察加载期间状态
            body = {"categories": [{"id": "lease", "label": "租赁合同"}]}
        elif path == "/rules/candidates":
            body = {"candidates": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    try:
        page.goto(base_url, wait_until="domcontentloaded")
        page.locator("#btn-local-accounts").click()
        page.get_by_text("管理员 · 管理员").wait_for()
        page.locator("#account-close").click()
        page.locator("#btn-rule-review").click()
        # 加载期间：下拉清空+禁用、按钮禁用（旧值不可操作）
        page.wait_for_function("document.querySelector('#rule-review-init-category').disabled")
        assert page.locator("#rule-review-init-category option").count() == 0
        assert page.locator("#rule-review-init button[type=submit]").is_disabled()
        # 失败：可理解提示，保持禁用
        state["fail"] = False
        delayed[0].fulfill(status=500, content_type="application/json", body=json.dumps({"detail": "清单服务暂不可用"}))
        page.get_by_text("初始化品类清单加载失败", exact=False).wait_for()
        assert page.locator("#rule-review-init-category").is_disabled()
        assert page.locator("#rule-review-init button[type=submit]").is_disabled()
        # 恢复：重开对话框 → 成功 → 启用（option 不可见，用 attached 等待）
        page.locator("#rule-review-close").click()
        page.locator("#btn-rule-review").click()
        page.locator("#rule-review-init-category option[value='lease']").wait_for(
            state="attached", timeout=15000)
        assert not page.locator("#rule-review-init-category").is_disabled()
        assert not page.locator("#rule-review-init button[type=submit]").is_disabled()
    finally:
        context.close()
    # 只过滤这一场的**预期固定错误**（500 资源加载提示，codex 复跑实测其
    # 文本为通用句、不含 URL）；其余任何 JS/资源错误仍一律断言失败
    expected_error = "Failed to load resource: the server responded with a status of 500"
    unexpected = [text for text in console_errors if expected_error not in text]
    assert unexpected == [], f"出现预期外的前端错误：{unexpected}"
    assert any(expected_error in text for text in console_errors), \
        "应存在预期的 500 资源加载错误"


def test_account_switch_closes_dialog_without_stale_init_state(desktop_page, base_url):  # noqa: F811
    """codex R5：清单请求挂起时切换账号 → 对话框关闭；迟到的旧清单答复
    不得恢复旧状态（空选项/禁用保持）。"""
    page = desktop_page
    pending = []
    session_user = {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": session_user}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False, "validation_state": "ready", "release_trial_available": False}
        elif path == "/rules/initializable-categories":
            pending.append(route)
            return  # 挂起
        elif path == "/rules/candidates":
            body = {"candidates": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.wait_for_function("document.querySelector('#rule-review-init-category').disabled")
    # 另一标签页账号变更：会话切到普通用户并广播
    page.evaluate("""() => {
      window.AgentLocalAccounts.user = () => ({id: 'u2', display_name: '用户', role: 'user', must_change_password: false});
      window.dispatchEvent(new CustomEvent('agent-local-account'));
    }""")
    page.wait_for_function("!document.querySelector('#rule-review-dialog').open")
    # 迟到的旧清单答复：不得恢复旧状态
    pending[0].fulfill(status=200, content_type="application/json", body=json.dumps(
        {"categories": [{"id": "lease", "label": "租赁合同"}]}))
    page.wait_for_timeout(200)
    assert page.locator("#rule-review-init-category option").count() == 0
    assert page.locator("#rule-review-init-category").is_disabled()
    # 新用户（非管理员）重开：初始化表单隐藏
    page.locator("#btn-rule-review").click()
    assert page.locator("#rule-review-init").is_hidden()


def test_late_stale_catalog_response_does_not_pollute_new_round(desktop_page, base_url):  # noqa: F811
    """codex R6：明确等待旧清单响应**晚于**新一轮请求到达——迟到的旧答复
    不得污染新一轮（不恢复旧选项、不提前启用）；新一轮答复正常启用。
    两轮请求都挂起、由测试按序手动放行（先重开、再旧答复、最后新答复）。"""
    page = desktop_page
    pending = []

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False, "validation_state": "ready", "release_trial_available": False}
        elif path == "/rules/initializable-categories":
            pending.append(route)
            return  # 每轮都挂起，由测试按序放行（R6：避免回调自动 fulfill
            # 与手动 fulfill 打架）
        elif path == "/rules/candidates":
            body = {"candidates": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    # 第一轮打开：清单请求挂起（下拉禁用且无选项）
    page.locator("#btn-rule-review").click()
    page.wait_for_function("document.querySelector('#rule-review-init-category').disabled")
    assert page.locator("#rule-review-init-category option").count() == 0
    # 关闭（旧请求作废）后立即重开：新一轮请求挂起，同样禁用且无选项
    # ——「新打开」先于「旧答复」的实际顺序在此确立
    page.locator("#rule-review-close").click()
    page.locator("#btn-rule-review").click()
    page.wait_for_function(
        "document.querySelectorAll('#rule-review-init-category option').length === 0"
        " && document.querySelector('#rule-review-init-category').disabled")
    assert len(pending) == 2
    # 旧响应**晚于**新请求打开与挂起：不得污染新一轮
    pending[0].fulfill(status=200, content_type="application/json", body=json.dumps(
        {"categories": [{"id": "lease", "label": "旧迟到的租赁清单"}]}))
    page.wait_for_timeout(300)
    assert page.locator("#rule-review-init-category option").count() == 0
    assert page.locator("#rule-review-init-category").is_disabled()
    assert page.locator("#rule-review-init button[type=submit]").is_disabled()
    # 新一轮响应到达 → 正常启用并显示新一轮清单（option 用 attached 等待）
    pending[1].fulfill(status=200, content_type="application/json", body=json.dumps(
        {"categories": [{"id": "nda", "label": "NDA（新一轮清单）"}]}))
    page.locator("#rule-review-init-category option[value='nda']").wait_for(
        state="attached", timeout=15000)
    assert not page.locator("#rule-review-init-category").is_disabled()
    assert not page.locator("#rule-review-init button[type=submit]").is_disabled()


# —— R6：一键初始化全部合同类型 ————————————————————————————————

def test_init_all_runs_sequentially_and_tolerates_already_initialized(pw_browser, base_url):  # noqa: F811
    """管理员「一键初始化全部合同类型」：按清单**顺序**逐类 POST /rules/initialize；
    后端对已初始化品类回 422 + detail「品类规则版本已初始化」（原文）→ 计入
    「此前已初始化」继续；其他错误（500「数据库忙」）→ 停止并报进度。运行期间
    单项「初始化」与「一键初始化」两个按钮同时禁用，结束后恢复。

    用自有 page：422/500 响应会在浏览器 console 产生**预期内**的资源加载错误
    （desktop_page 夹具的零 console error 守护会误报）；只放行这两个状态码
    的资源错误，其余任何 JS/资源错误一律断言失败。"""
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    catalog = [("alpha", "样例甲类合同"), ("beta", "样例乙类合同"), ("gamma", "样例丙类合同")]
    state = {"second": "existing"}  # existing=422 已初始化；busy=500 数据库忙
    posts, held = [], []

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/rules/initializable-categories":
            body = {"categories": [{"id": key, "label": label} for key, label in catalog]}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": True, "release_trial_available": False}
        elif path == "/rules/candidates":
            body = {"candidates": []}
        elif path == "/rules/initialize":
            category = json.loads(route.request.post_data)["category"]
            posts.append(category)
            index = len(posts) - 1
            if index == 1:
                if state["second"] == "existing":
                    held.append(route)  # 扣住不发答复：用例观察运行期间的按钮状态后再手动放行（422）
                    return
                route.fulfill(status=500, content_type="application/json",
                              body=json.dumps({"detail": "数据库忙"}, ensure_ascii=False))
                return
            body = {"category": category, "generation": 1}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    def open_init_tab() -> None:
        page.locator("#btn-rule-review").click()
        page.locator("#rule-tab-init").click()
        page.locator("#rule-review-init-category option[value='gamma']").wait_for(state="attached", timeout=15000)
        expect(page.locator("#rule-review-init-all")).to_be_enabled()
        expect(page.locator("#rule-review-init button[type=submit]")).to_be_enabled()

    def wait_for(predicate, what: str) -> None:
        """有界轮询 Python 侧条件（路由桩收到的请求数）；超时明确报错，不静默过。"""
        deadline = time.monotonic() + 15.0
        while not predicate() and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert predicate(), f"等待超时：{what}（已收到的 initialize 请求：{posts}）"

    submit = page.locator("#rule-review-init button[type=submit]")
    init_all = page.locator("#rule-review-init-all")
    message = page.locator("#rule-review-message")
    page.route("**/api/local-accounts/**", respond)
    try:
        page.goto(base_url, wait_until="domcontentloaded")
        open_init_tab()

        # ① 第 1 类成功、第 2 类「已初始化」、第 3 类成功 → 全部走完
        page.locator("#rule-review-init-all").click()
        wait_for(lambda: len(held) == 1, "第 2 个 initialize 请求应已到达桩")
        assert posts == ["alpha", "beta"], "请求必须按清单顺序逐个发出（第 2 个在途时不得发出第 3 个）"
        # 运行期间：两个初始化按钮同时禁用
        assert page.evaluate("document.querySelector('#rule-review-init button[type=submit]').disabled") is True
        assert page.evaluate("document.querySelector('#rule-review-init-all').disabled") is True
        held[0].fulfill(status=422, content_type="application/json",
                        body=json.dumps({"detail": "品类规则版本已初始化"}, ensure_ascii=False))
        expect(message).to_contain_text("已初始化 2 类", timeout=15000)
        final_text = message.inner_text()
        for fragment in ("已初始化 2 类", "1 类此前已初始化", "共 3 类"):
            assert fragment in final_text, f"完成提示缺少「{fragment}」：{final_text}"
        assert posts == [key for key, _ in catalog], "POST 顺序必须等于清单顺序"
        expect(submit).to_be_enabled()
        expect(init_all).to_be_enabled()

        # ② 第 2 类返回 500「数据库忙」→ 停止：只发 2 次，报进度
        state["second"] = "busy"
        posts.clear()
        page.locator("#rule-review-close").click()
        open_init_tab()
        page.locator("#rule-review-init-all").click()
        expect(message).to_contain_text(
            "【样例乙类合同】初始化失败：数据库忙（已完成 1/3）", timeout=15000)
        assert posts == ["alpha", "beta"], f"其他错误必须停止、不得发出第 3 个请求：{posts}"
        expect(submit).to_be_enabled()
        expect(init_all).to_be_enabled()
    finally:
        context.close()
    allowed = ("Failed to load resource: the server responded with a status of 422",
               "Failed to load resource: the server responded with a status of 500")
    unexpected = [text for text in console_errors if not text.startswith(allowed)]
    assert unexpected == [], f"出现预期外的前端错误：{unexpected}"


# ---------------------------------------------------------------------------
# 2B 流程收口（codex 裁定）：列表行人话提示 / 测试中断下一步指引 / 运行提示
# ---------------------------------------------------------------------------

def _stub_rule_dialog(page, *, session_user, candidate_status, detail_status=None):
    """规则对话框通用桩：/session 回指定身份；单个候选 a；详情状态可覆盖。"""
    status = detail_status or candidate_status

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": session_user}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": candidate_status, "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": status, "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path.endswith("/validations"):
            body = {"validations": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)


def _open_queue_and_detail(page, base):
    page.goto(base, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    page.locator("#rule-review-detail").wait_for()


_ADMIN_USER = {"id": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}
_PLAIN_USER = {"id": "u1", "display_name": "甲", "role": "user", "must_change_password": False}


def test_queue_row_hint_only_for_environment_pending(desktop_page, base_url):  # noqa: F811
    """2B 收口②（codex 边界修正）：仅「待核验测试环境」换人话提示
    「打开详情确认审核状态」；待测试/已退回等其余状态按服务端结果
    原样保留。同一列表三条对照验收；详情继续服务端核验呈现。"""
    page = desktop_page

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": _ADMIN_USER}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": [
                {"id": "a", "category": "procurement", "status": "待测试", "sha256": "a" * 64},
                {"id": "b", "category": "procurement", "status": "已退回", "sha256": "b" * 64},
                {"id": "c", "category": "procurement", "status": "待核验测试环境", "sha256": "c" * 64}]}
        elif path == "/rules/candidates/c":
            body = {"id": "c", "sha256": "c" * 64, "status": "待核验测试环境", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path.endswith("/validations"):
            body = {"validations": []}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list .rule-review-row").first.wait_for()
    rows = page.locator("#rule-review-list .rule-review-row")
    assert rows.count() == 3, f"对照列表必须三行：{rows.count()}"
    assert "待测试" in rows.nth(0).inner_text() and "打开详情确认审核状态" not in rows.nth(0).inner_text(), (
        f"「待测试」必须原样保留：{rows.nth(0).inner_text()}")
    assert "已退回" in rows.nth(1).inner_text() and "打开详情确认审核状态" not in rows.nth(1).inner_text(), (
        f"「已退回」必须原样保留：{rows.nth(1).inner_text()}")
    assert "打开详情确认审核状态" in rows.nth(2).inner_text() and "待核验测试环境" not in rows.nth(2).inner_text(), (
        f"「待核验测试环境」必须换成人话提示：{rows.nth(2).inner_text()}")
    # 点开第三条：详情继续展示服务端核验状态
    rows.nth(2).get_by_role("button", name="查看").click()
    page.locator("#rule-review-detail").wait_for()
    assert "待核验测试环境" in page.locator("#rule-review-detail-body").inner_text(), (
        "详情必须继续展示服务端核验后的真实状态")


def test_running_or_interrupted_validation_guides_next_step(desktop_page, base_url):  # noqa: F811
    """2B 收口③：测试进行中说明可稍后重开查看；已中断按角色给下一步
    （管理员先查后台测试状态，普通用户联系管理员）；禁用与门禁不变。"""
    page = desktop_page
    _stub_rule_dialog(page, session_user=_ADMIN_USER, candidate_status="测试中",
                      detail_status="测试已中断，请检查后恢复")
    _open_queue_and_detail(page, base_url)
    body = page.locator("#rule-review-detail-body").inner_text()
    assert "下一步" in body and "检查后台测试进程" in body, f"管理员中断态缺下一步指引：{body}"
    assert page.locator("#rule-review-validate").is_disabled()
    page.locator("#rule-review-close").click()

    page.unroute("**/api/local-accounts/**")  # 解除旧桩
    page2_context = page.context
    page2 = page2_context.new_page()
    _stub_rule_dialog(page2, session_user=_PLAIN_USER, candidate_status="测试中",
                      detail_status="测试已中断，请检查后恢复")
    page2.goto(base_url, wait_until="domcontentloaded")
    page2.locator("#btn-local-accounts").click()
    page2.get_by_text("甲 · 普通用户").wait_for()
    page2.locator("#account-close").click()
    page2.locator("#btn-rule-review").click()
    # 普通用户默认落点=提交候选，先切到审核队列 Tab 再点开详情
    page2.locator("#rule-tab-queue").click()
    page2.locator("#rule-review-list button").click()
    page2.locator("#rule-review-detail").wait_for()
    user_body = page2.locator("#rule-review-detail-body").inner_text()
    assert "请联系管理员处理" in user_body, f"普通用户中断态缺指引：{user_body}"
    page2.close()


def test_running_validation_hint_tells_user_to_reopen_later(desktop_page, base_url):  # noqa: F811
    """2B 收口③：点击金标后的运行提示告知可稍后重新打开详情查看结果。"""
    page = desktop_page

    def respond(route):
        path = route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]
        if path == "/capability":
            body = {"available": True}
        elif path == "/session":
            body = {"csrf_token": "token", "user": _ADMIN_USER}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": False}
        elif path == "/rules/candidates":
            body = {"candidates": [{"id": "a", "category": "procurement", "status": "待测试", "sha256": "a" * 64}]}
        elif path == "/rules/candidates/a":
            body = {"id": "a", "sha256": "a" * 64, "status": "待测试", "submitted_by": "owner",
                    "reason": "测试", "change": {"before": None, "after": {"name": "测试"}},
                    "examples": {}, "review": None}
        elif path == "/rules/candidates/a/validate":
            held_validate.append(route)
            return  # 扣住应答：先断言运行中提示，再放行终态
        elif path.endswith("/validations"):
            body = {"validations": [{"id": "v1", "passed": True, "exit_code": 0, "passed_tests": 1,
                                     "collected_tests": 1, "skipped_tests": 0, "failed_test_ids": [], "scope": "测试"}]}
        else:
            body = {"users": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    held_validate = []

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.get_by_text("管理员 · 管理员").wait_for()
    page.locator("#account-close").click()
    page.locator("#btn-rule-review").click()
    page.locator("#rule-review-list button").click()
    page.locator("#rule-review-detail").wait_for()
    page.locator("#rule-review-validate").click()
    message = page.locator("#rule-review-message")
    assert "稍后重新打开详情查看结果" in message.inner_text(), (
        f"运行提示必须说明可稍后回来查看：{message.inner_text()}")
    # 放行终态：完成提示照旧呈现
    for route in held_validate:
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"passed": True, "exit_code": 0}))
    page.get_by_text("品类金标通过；仍需人工审核和完整回归").wait_for(timeout=15000)
