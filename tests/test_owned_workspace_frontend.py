"""Browser checks for the opt-in account workspace with synthetic contracts."""
import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("playwright")
from tests.test_frontend_e2e import base_url, desktop_page, pw_browser, _free_port  # noqa: E402,F401


def test_confirmation_uses_session_bound_form_and_safe_text(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    uploads = []
    category_calls = []
    user = {"id": "alice", "display_name": "甲", "role": "user", "must_change_password": False}

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body, status = {}, 200
        elif path == "/login":
            body, status = {"user": user, "csrf_token": "test-token"}, 200
        elif path == "/contracts/upload":
            uploads.append((route.request.headers.get("x-csrf-token"), route.request.post_data or ""))
            if len(uploads) == 1:
                body = {"status": "category_confirm", "suggested_category": "lease", "summary": "<img src=x onerror=alert(1)>", "confirmation_token": "ticket"}
            else:
                body = {"status": "uploaded", "review_id": "one"}
            status = 200
        elif path == "/contracts/one":
            body, status = {"filename": "<b>合同</b>", "status": "done", "precheck": {"performed": False, "skip_reason": "disabled"}, "items": [{"name": "<img src=x>", "status": "pass", "note": "测试"}]}, 200
        else:
            body, status = {"reviews": []}, 200
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", accounts)
    def categories(route):
        category_calls.append(1)
        values = [
            {"id": "procurement", "label": "采购合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}},
            {"id": "lease", "label": "租赁合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}},
        ] if len(category_calls) == 1 else []
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"categories": values}))

    page.route("**/api/categories", categories)
    page.goto(base_url + "/static/owned_workspace.html")
    page.locator("#username").fill("alice")
    page.locator("#password").fill("test-password")
    page.locator("#login button").click()
    page.locator("#category option").first.wait_for(state="attached")
    page.locator("#text").fill("虚构合同")
    page.locator("#submit").click()
    page.locator("#confirm").wait_for(state="visible")
    assert page.locator("#confirm-summary img").count() == 0
    page.locator("#confirm-switch").click()
    page.locator("#detail-status").get_by_text("审查已完成").wait_for()
    assert page.locator("#detail-title").inner_text() == "<b>合同</b>"
    assert page.locator("#items img").count() == 0
    assert "未执行预审" in page.locator("#detail-precheck").inner_text()
    assert [item[0] for item in uploads] == ["test-token", "test-token"]
    assert 'name="confirmation_token"' in uploads[1][1] and 'name="stance"' not in uploads[1][1]
    page.locator("#logout").click()
    page.locator("#login").wait_for(state="visible")
    page.locator("#password").fill("test-password")
    page.locator("#login button").click()
    page.get_by_text("没有可用的合同类型，请检查规则基线。").wait_for()
    assert page.locator("#category option").count() == 0
    assert page.locator("#submit").is_disabled()


def test_typed_password_survives_initial_session_probe(desktop_page, base_url):  # noqa: F811
    """启动会话探测返回「未登录」不是会话变化：探测期间输入的口令必须保留，
    否则点登录时浏览器校验发现密码为空，静默拒绝提交（登录请求发不出去）。"""
    page = desktop_page
    held_probes = []  # 第一次 /session 的 route 对象：扣住不 fulfill，模拟慢探测
    login_calls = []
    user = {"id": "probe", "display_name": "甲", "role": "user", "must_change_password": False}

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            if not held_probes:
                held_probes.append(route)
                return
            route.fulfill(status=200, content_type="application/json", body="{}")
        elif path == "/login":
            login_calls.append(route.request.post_data or "")
            body = {"user": user, "csrf_token": "test-token"}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
        elif path == "/logout":
            route.fulfill(status=200, content_type="application/json", body="{}")
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"reviews": []}))

    page.route("**/api/local-accounts/**", accounts)
    def categories(route):
        values = [{"id": "lease", "label": "租赁合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}}]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"categories": values}))

    page.route("**/api/categories", categories)
    page.goto(base_url + "/static/owned_workspace.html")
    # handler 执行依赖事件循环被「泵」：每轮做一次轻量查询把循环泵一下，
    # 直到第一次探测被扣住；按时间预算等（20 秒），超时给出明确报错。
    deadline = time.monotonic() + 20.0
    while not held_probes and time.monotonic() < deadline:
        page.locator("#login button").is_disabled()
        page.wait_for_timeout(20)
    if not held_probes:
        pytest.fail("第一次 /session 探测未被 route 处理器扣住（held_probes 为空）")
    page.locator("#username").fill("probe-user")
    page.locator("#password").fill("probe-hold-password")
    # 探测仍未返回：登录按钮必须还是禁用的
    assert page.locator("#login button").is_disabled()
    # 放行被扣住的探测：{} 表示未登录（与现有测试一致）
    held_probes[0].fulfill(status=200, content_type="application/json", body="{}")
    page.wait_for_function("() => !document.querySelector('#login button').disabled")
    # 核心断言：探测返回「未登录」后，刚输入的口令不得被清空
    assert page.locator("#password").input_value() == "probe-hold-password"
    page.locator("#login button").click()
    page.locator("#workspace").wait_for(state="visible")
    assert [json.loads(body) for body in login_calls] == [{"username": "probe-user", "password": "probe-hold-password"}]
    assert page.locator("#password").input_value() == ""
    page.locator("#logout").click()
    page.locator("#login").wait_for(state="visible")
    assert page.locator("#password").input_value() == ""


def test_account_change_broadcast_clears_typed_password(desktop_page, base_url):  # noqa: F811
    """其他标签页的账户变化广播是明确的会话事件：已登出页面里已输入的口令必须清空。
    「启动探测返回未登录不清口令」的豁免只属于启动探测，不得顺带放宽这条清场路径。"""
    page = desktop_page

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        body = "{}" if path in ("/session", "/logout") else json.dumps({"reviews": []})
        route.fulfill(status=200, content_type="application/json", body=body)

    page.route("**/api/local-accounts/**", accounts)
    page.goto(base_url + "/static/owned_workspace.html")
    page.wait_for_function("() => !document.querySelector('#login button').disabled")
    page.locator("#password").fill("typed-before-broadcast")
    # 同名频道的另一个订阅者（模拟其他标签页）广播「账户状态已变化」
    page.evaluate("() => new BroadcastChannel('agent-t-account-session').postMessage('changed')")
    page.wait_for_function("() => document.querySelector('#message').textContent.includes('其他页面变化')")
    assert page.locator("#password").input_value() == ""
    assert page.locator("#login").is_visible()


def test_real_account_mode_upload_from_browser(pw_browser, tmp_path):  # noqa: F811
    from app.services.account_store import AccountStore
    from app.services.owned_review_store import OwnedReviewStore
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    from app.services.store import ReviewStore
    from tests.helpers import create_active_account

    path = tmp_path / "accounts.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    OwnedReviewStore(accounts, ReviewStore(str(path)))
    RuleVersionStore(accounts).initialize(admin, "procurement", capture_rule_snapshot("procurement").config_bytes)
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k not in ("DEEPSEEK_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY", "XAI_API_KEY", "GROK_API_KEY")}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path), STORE_DB_PATH=str(tmp_path / "shared.sqlite"),
               RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1", PRECHECK_ENABLED="false",
               QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false", RATE_LIMIT_UPLOAD_PER_MINUTE="0", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    try:
        deadline = time.time() + 45
        while True:
            try:
                with urllib.request.urlopen(url + "/health", timeout=1):
                    break
            except OSError:
                if time.time() >= deadline:
                    pytest.fail("server did not start")
                time.sleep(.2)
        page = context.new_page()
        page.goto(url)
        page.locator("#username").fill("alice")
        page.locator("#password").fill("alice-password-123")
        page.locator("#login button").click()
        page.locator("#category option").first.wait_for(state="attached")
        page.locator("#text").fill("虚构采购合同：甲方向乙方购买设备，价款为一万元。")
        page.locator("#submit").click()
        page.locator("#detail-status").get_by_text("审查已完成").wait_for(timeout=30000)
        assert page.locator("#items .owned-item").count() > 0
        assert "未执行预审" in page.locator("#detail-precheck").inner_text()
        page.locator("#logout").click()
        page.locator("#login").wait_for(state="visible")
        assert page.locator("#items .owned-item").count() == 0
        assert page.locator("#text").input_value() == ""
        assert not (tmp_path / "shared.sqlite").exists()
    finally:
        context.close()
        proc.terminate()
        proc.wait(timeout=15)
