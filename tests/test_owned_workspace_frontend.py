"""Browser checks for the opt-in account workspace with synthetic contracts."""
import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from tests.test_frontend_e2e import base_url, desktop_page, pw_browser, _free_port  # noqa: E402,F401

_ADMIN = {"id": "admin", "username": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}
_USER = {"id": "u1", "username": "alice", "display_name": "甲", "role": "user", "must_change_password": False}
_FORMAL_NOTICE = "试运行提示：多人账户隔离仍在验收中，请暂勿上传真实合同；「问答」与「修改建议」暂未开放。"
_EMPTY_HISTORY_HINT = "还没有审查记录，上传第一份合同后会显示在这里。"


def _open_workspace(page, base: str) -> None:
    """（重新）加载工作台静态页。同 URL 再 goto 可能被浏览器折叠成同文档导航，
    这里固定补一次 reload，保证每次都走完整启动（会话探测 → 分类加载）。"""
    page.goto(base + "/static/owned_workspace.html", wait_until="domcontentloaded")
    page.reload(wait_until="domcontentloaded")


def _stub_accounts(page, session_user) -> None:
    """/api/local-accounts/** 桩：/session 回给定身份（None=未登录），其余回空列表。"""
    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body = {"csrf_token": "test-token", "user": session_user}
        else:
            body = {"reviews": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
    page.route("**/api/local-accounts/**", accounts)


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


# —— R6：账户版「转正 + 人性化」——工作台侧 ————————————————

def test_categories_503_guides_admin_to_initialize_and_user_to_contact_admin(pw_browser, base_url):  # noqa: F811
    """/api/categories 在规则基线未初始化时回 503 + 试验头（服务器实测口径）。
    工作台按身份给可执行的下一步：管理员 → 指到「规则管理 → 初始化基线」；
    普通用户 → 请联系管理员；非该口径的失败（500 无试验头）维持原文案。

    用自有 page：503/500 响应会在浏览器 console 产生**预期内**的资源加载
    错误，desktop_page 夹具的「零 console error」守护会误报；此处只放行
    这两类状态码的资源错误，其余任何 JS/资源错误一律断言失败。"""
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    state = {"user": _ADMIN, "status": 503, "trial_header": True,
             "baseline_state": True}

    def categories(route):
        headers = {"X-Rule-Execution-Trial": "database_test"} if state["trial_header"] else {}
        # 2A：专用未初始化标识——前端只在「503 + 该标识同时匹配」时走
        # 初始化指引；无标识的 503 是加载故障，给刷新重试文案
        if state["status"] == 503 and state["baseline_state"]:
            headers["X-Rule-Baseline-State"] = "uninitialized"
        detail = ("规则基线尚未初始化，请管理员在规则管理中初始化基线"
                  if state["status"] == 503 and state["baseline_state"]
                  else "规则读取失败，请稍后重试" if state["status"] == 503
                  else "服务器内部错误")
        route.fulfill(status=state["status"], content_type="application/json", headers=headers,
                      body=json.dumps({"detail": detail}, ensure_ascii=False))

    page.route("**/api/categories", categories)

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body = {"csrf_token": "test-token", "user": state["user"]}
        else:
            body = {"reviews": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", accounts)  # 身份随 state 变（每次重新加载时取当次值）
    try:
        message = page.locator("#message")

        def reopen() -> None:
            _open_workspace(page, base_url)

        # ① 管理员：指到规则管理的初始化入口
        reopen()
        expect(message).to_contain_text("规则尚未初始化", timeout=15000)
        expect(message).to_contain_text("「规则管理 → 初始化基线」")

        # ② 普通用户：不给管理员专用入口，只说联系管理员
        state["user"] = _USER
        reopen()
        expect(message).to_contain_text("请联系管理员初始化规则基线", timeout=15000)
        assert "规则尚未初始化" not in message.inner_text()

        # ②b 2A 加载故障对照（codex）：503 有旧模式头但**无专用未初始化
        #    标识** = 读取故障——只给刷新重试文案，不得误报初始化指引
        state["user"] = _ADMIN
        state["baseline_state"] = False
        reopen()
        expect(message).to_have_text("合同类型不可用，请刷新后重试。", timeout=15000)
        state["baseline_state"] = True

        # ③ 500 且无试验头：不属于「基线未初始化」口径，维持原文案
        state["status"], state["trial_header"] = 500, False
        reopen()
        expect(message).to_have_text("合同类型不可用，请刷新后重试。", timeout=15000)
    finally:
        context.close()
    allowed = ("Failed to load resource: the server responded with a status of 503",
               "Failed to load resource: the server responded with a status of 500")
    unexpected = [text for text in console_errors if not text.startswith(allowed)]
    assert unexpected == [], f"出现预期外的前端错误：{unexpected}"


def test_workspace_copy_is_formal_and_links_point_to_management(desktop_page, base_url):  # noqa: F811
    """工作台文案「转正」：标题/提示条/占位符不带「试用/试验」字样，如实提示
    保留一句；顶栏两个入口直达管理页对应对话框（#account / #rules）。"""
    page = desktop_page
    _stub_accounts(page, None)
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"categories": [
            {"id": "lease", "label": "租赁合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}}]},
            ensure_ascii=False)))
    page.goto(base_url + "/static/owned_workspace.html", wait_until="domcontentloaded")
    page.wait_for_function("() => !document.querySelector('#login button').disabled")

    assert page.title() == "合同审查"
    account_link, rules_link = page.locator("#link-account"), page.locator("#link-rules")
    expect(account_link).to_have_text("我的账户")
    assert "/account-management#account" in account_link.get_attribute("href")
    expect(rules_link).to_have_text("规则管理")
    assert "/account-management#rules" in rules_link.get_attribute("href")
    # 登录表单页两个入口都可见（未登录也能找到管理页）
    expect(account_link).to_be_visible()
    expect(rules_link).to_be_visible()

    expect(page.locator(".owned-notice")).to_have_text(_FORMAL_NOTICE)
    content = page.content()
    for word in ("试用", "试验", "已停用"):
        assert word not in content, f"工作台页面不得再出现「{word}」字样"
    assert page.locator("#login").get_by_text("首次登录需在").count() == 0, (
        "登录表单不再内置「首次登录需在…修改临时密码」脚注（改由会话状态动态提示）")
    assert page.locator("#text").get_attribute("placeholder") == "粘贴合同正文"


def test_empty_history_shows_friendly_hint(desktop_page, base_url):  # noqa: F811
    """/contracts 空列表 → 侧栏显示一行空态说明（而非空白）。"""
    page = desktop_page
    _stub_accounts(page, _USER)
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"categories": []}, ensure_ascii=False)))
    page.goto(base_url + "/static/owned_workspace.html", wait_until="domcontentloaded")
    history = page.locator("#history")
    expect(history).to_contain_text("还没有审查记录", timeout=15000)
    assert history.inner_text() == _EMPTY_HISTORY_HINT
    assert page.locator("#history .owned-history-item").count() == 0


def test_must_change_password_notice_points_to_my_account(desktop_page, base_url):  # noqa: F811
    """临时密码会话：顶部提示直接指到顶栏「我的账户」→「修改自己的密码」。"""
    page = desktop_page
    _stub_accounts(page, dict(_USER, must_change_password=True))
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"categories": []}, ensure_ascii=False)))
    page.goto(base_url + "/static/owned_workspace.html", wait_until="domcontentloaded")
    expect(page.locator("#message")).to_have_text(
        "首次登录请先修改密码：点右上角「我的账户」，在「修改自己的密码」里完成。", timeout=15000)
    assert page.locator("#workspace").is_hidden()


# ---------------------------------------------------------------------------
# 2B 流程收口（codex 裁定①）：详情拿到服务端终态时，只更新同一审查记录
# 的侧栏行（成功/失败都同步，同一屏无需刷新）；切换记录后的迟到响应不得
# 改当前页面。
# ---------------------------------------------------------------------------

def _terminal_session_stub(page, rows, detail_state):
    """/session 回 alice；/contracts 回 rows；/contracts/<id> 回 detail_state["body"]。"""
    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body = {"csrf_token": "test-token", "user": {"id": "alice", "display_name": "甲", "role": "user", "must_change_password": False}}
        elif path == "/contracts":
            body = {"reviews": rows}
        elif path.startswith("/contracts/") and path != "/contracts/upload":
            body = detail_state["body"]
        else:
            body = {}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
    page.route("**/api/local-accounts/**", accounts)

    def categories(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"categories": [{"id": "procurement", "label": "采购合同",
                             "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}}]}, ensure_ascii=False))
    page.route("**/api/categories", categories)


def _login_workspace(page, base):
    # 桩的 /session 直接回 alice 登录态：加载后工作台自动出现，无需手工登录
    page.goto(base + "/static/owned_workspace.html", wait_until="domcontentloaded")
    page.locator("#workspace:not(.hidden)").wait_for(timeout=15000)
    page.locator(".owned-history-item").first.wait_for(timeout=15000)


def test_detail_terminal_state_updates_same_sidebar_row(desktop_page, base_url):  # noqa: F811
    """终态回写：详情收到 done/error 终态时同一屏更新对应侧栏行，无需刷新。"""
    page = desktop_page
    for status, expect_label, expect_detail in (
            ("done", "已完成", "审查已完成"), ("error", "未完成", "审查未完成")):
        detail_state = {"body": {"id": "r1", "filename": "合同甲.txt", "status": status,
                                 "precheck": {"performed": False, "skip_reason": "disabled"}, "items": []}}
        _terminal_session_stub(
            page, rows=[{"id": "r1", "filename": "合同甲.txt", "status": "processing"}], detail_state=detail_state)
        _login_workspace(page, base_url)
        row = page.locator('.owned-history-item[data-review-id="r1"]')
        assert "处理中" in row.inner_text()
        row.click()
        page.locator("#detail:not(.hidden)").wait_for(timeout=15000)
        assert expect_detail in page.locator("#detail-status").inner_text()
        assert expect_label in row.inner_text(), (
            f"详情终态（{status}）后侧栏同一行必须同步为「{expect_label}」：{row.inner_text()}")
        assert page.locator("#detail-status").inner_text() != ""  # 详情仍在本屏
        page.evaluate("sessionStorage.clear()")
        page.context.clear_cookies()


def test_late_response_after_switching_review_does_not_touch_page(desktop_page, base_url):  # noqa: F811
    """迟到响应：切到另一条记录后，先前记录的迟到终态不得改当前页面。"""
    page = desktop_page
    detail_state = {"body": {"id": "r1", "filename": "合同甲.txt", "status": "done",
                             "precheck": {"performed": False, "skip_reason": "disabled"}, "items": []}}
    _terminal_session_stub(
        page, rows=[{"id": "r1", "filename": "合同甲.txt", "status": "processing"},
                    {"id": "r2", "filename": "合同乙.txt", "status": "done"}],
        detail_state=detail_state)

    held = []  # 被扣住的 r1 详情路由（稍后放行迟到终态）
    # r1 详情被扣住不答，其余走桩逻辑
    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body = {"csrf_token": "test-token", "user": {"id": "alice", "display_name": "甲", "role": "user", "must_change_password": False}}
        elif path == "/contracts":
            body = {"reviews": [{"id": "r1", "filename": "合同甲.txt", "status": "processing"},
                                {"id": "r2", "filename": "合同乙.txt", "status": "done"}]}
        elif path == "/contracts/r2":
            body = {"id": "r2", "filename": "合同乙.txt", "status": "done",
                    "precheck": {"performed": False, "skip_reason": "disabled"}, "items": []}
        elif path == "/contracts/r1":
            held.append(route)
            return  # 暂不应答
        else:
            body = {}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
    page.unroute("**/api/local-accounts/**")
    page.route("**/api/local-accounts/**", accounts)

    def categories(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"categories": [{"id": "procurement", "label": "采购合同",
                             "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}}]}, ensure_ascii=False))
    page.route("**/api/categories", categories)

    # 观察器**在请求发出前**挂好（add_init_script 随导航注入）：拦截
    # /contracts/r1 的应答，clone() 平行读完整正文（与业务侧 json() 同步
    # 进行），**正文读毕后**再 setTimeout(0) 下一轮事件任务发信号——
    # 信号翻转 = 页面已读完旧响应且其后至少跑过一个事件任务，轮询回调
    # 里的守卫丢弃逻辑必已执行完毕，此刻断言才有意义。
    page.add_init_script(
        "window.__lateAck = 0; const __origFetch = window.fetch.bind(window);"
        " window.fetch = (...args) => __origFetch(...args).then((res) => {"
        " try { const target = args[0] && args[0].url ? args[0].url : args[0];"
        " if (String(target).includes('/contracts/r1'))"
        " res.clone().text().then(() => setTimeout(() => { window.__lateAck += 1; }, 0));"
        " } catch (e) {} return res; });")

    _login_workspace(page, base_url)
    # 同步点①（确定性）：明确断言 r1 的详情请求**已被扣住**——held 非空，
    # 不靠固定 sleep 猜时序
    page.locator('.owned-history-item[data-review-id="r1"]').click()
    deadline = time.time() + 5
    while not held and time.time() < deadline:
        page.wait_for_timeout(50)
    assert held, "r1 的详情请求必须已被桩扣住（否则迟到场景不成立）"
    # 同步点②（确定性）：切到 r2 并**等详情文字到位**再判断
    page.locator('.owned-history-item[data-review-id="r2"]').click()
    page.wait_for_function(
        "document.querySelector('#detail-title') && "
        "document.querySelector('#detail-title').textContent.includes('合同乙')",
        timeout=15000)
    assert "处理中" in page.locator('.owned-history-item[data-review-id="r1"]').inner_text()
    # 同步点③（确定性）：放行迟到终态，expect_response 确认浏览器**已收到**应答
    with page.expect_response(lambda r: r.url.endswith("/contracts/r1")):
        for route in held:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(detail_state["body"], ensure_ascii=False))
    # 同步点④（确定性）：观察器在**正文读毕后的下一轮事件任务**发信号——
    # 信号翻转 = 页面已读完旧响应（json() 与 clone 平行读同毕）且其后
    # 至少跑过一个事件任务，守卫丢弃回调必已执行，此刻断言才有意义
    page.wait_for_function("window.__lateAck >= 1", timeout=15000)
    # 迟到响应不得改当前页面：详情仍是 r2，r1 的侧栏行也不被迟到响应改写
    assert "合同乙" in page.locator("#detail-title").inner_text(), "迟到响应不得替换当前详情"
    assert "处理中" in page.locator('.owned-history-item[data-review-id="r1"]').inner_text(), (
        "迟到响应不得改写侧栏行（下次加载列表时以服务端数据为准）")


# ---------- 第一批能力读口（owned-full-capability）：能力卡渲染 + 原文定位对话框 ----------

_AI_FULL = {
    "findings": [{"finding_key": "k1", "source_type": "observ", "fact_type": True,
                  "dimension": "consistency", "title": "金额矛盾", "comment": "两处金额不一致",
                  "quote": "唯一句子在此", "clause_id": None,
                  "evidence": {"evidence_id": "ev-obs-1", "document_version": "dv", "quote": "唯一句子在此",
                               "verification": "verified", "parse_source": "quality"},
                  "status": "pending", "check_state": None, "question_id": None,
                  "rule_link": "付款条款", "materialized": True, "item_id": None}],
    "findings_state": None,
    "blind": {"enabled": True, "skipped_reason": None, "state": "found", "reason": None,
              "skipped_messages": [],
              "candidates": [{"id": "b1", "name": "清单外疑点", "status": "需关注", "note": "备注",
                              "quote": "唯一句子在此", "tag_source": "blind", "needs_confirm": True,
                              "primary_clause_id": None, "clause_ids": [],
                              "evidence": {"evidence_id": "ev-blind-1", "document_version": "dv",
                                           "quote": "唯一句子在此", "verification": "verified",
                                           "parse_source": "blind"}}]},
    "quality": {"available": True, "reason": None, "state": "found",
                "observations": [{"dimension": "impact", "title": "违约金上限", "comment": "未见上限约定",
                                  "quote": "唯一句子在此", "clause_id": None, "evidence": None}],
                "facts": [{"kind": "amount", "label": "合同金额", "value": "5 万元"}],
                "pending_questions": [], "disclaimer": "参谋不是裁判。"},
    "objections": {"available": True, "reason": None, "state": "found",
                   "objections": [{"item_id": "rule-1", "direction": "false_positive",
                                   "quote": "唯一句子在此", "counter_evidence": "存在豁免条款",
                                   "legal_reasoning": "规则未考虑豁免", "clause_id": None,
                                   "evidence": None}],
                   "disclaimer": "异议只是候选线索，不改变逐条核查结论。"},
    "verify": {"available": True, "reason": None, "state": "found",
               "questions": [{"id": "q1", "title": "金额是否含税", "state": "pending",
                              "quote": "唯一句子在此", "evidence": None, "clause_id": None}],
               "disclaimer": "核验只是线索。"},
}
_DETAIL_FULL = {"filename": "样例合同", "status": "done", "stage": "done",
                "items": [{"id": "rule-1", "name": "交付条款", "status": "需关注", "note": "注意交付时间",
                           "quote": "唯一句子在此"}],
                "precheck": {"performed": True},
                "stance_label": "买方（采购方）", "stance_declaration": "本报告从买方立场审查。",
                "clause_index": {"strategy": "paragraph", "count": 1,
                                 "clauses": [{"id": "cl-1", "heading": "第一条", "start": 0, "end": 10, "chars": 10}]},
                "ai": _AI_FULL}


def _capability_workspace(page, base, details):
    """登录 + 历史行 + 指定详情/证据响应的桩工作台；返回历史行定位函数。"""
    evidence_calls = []

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body = {"csrf_token": "test-token", "user": _USER}
        elif "/evidence/context" in path:
            evidence_calls.append(path)
            body = {"evidence_id": "ev-1", "verification": "verified", "parse_source": "blind",
                    "quote": "唯一句子在此",
                    "snippets": [{"start": 8, "end": 14, "text": "合同正文第一段。唯一句子在此。合同正文第三段。"}],
                    "ambiguous": False, "clause": {"id": "cl-1", "heading": "第一条"},
                    "document_version": "dv"}
        elif path.startswith("/contracts/"):
            rid = path.split("/contracts/", 1)[1].split("?")[0].split("/")[0]
            body = details.get(rid, {"filename": rid, "status": "done", "items": []})
        else:
            body = {"reviews": [{"id": key, "filename": details[key].get("filename", key), "status": "done"}
                                for key in details]}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", accounts)

    def categories(route):
        values = [{"id": "procurement", "label": "采购合同",
                   "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}}]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"categories": values}))

    page.route("**/api/categories", categories)
    _open_workspace(page, base)
    return evidence_calls


def test_capability_cards_render_and_evidence_dialog_opens(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    _capability_workspace(page, base_url, {"r1": _DETAIL_FULL})
    page.locator(".owned-history-item[data-review-id=\"r1\"]").click()
    page.locator("#detail-status").get_by_text("审查已完成").wait_for()
    # 立场声明与阶段进度
    assert "买方立场" in page.locator("#detail-stance").inner_text()
    assert "已完成" in page.locator("#detail-stage").inner_text()
    # AI 发现卡：待你确认徽标 + 关联规则 + 查看原文按钮
    findings_card = page.locator("#capabilities .owned-cap-card").filter(has_text="AI 发现")
    findings_card.get_by_text("待你确认").wait_for()
    assert "金额矛盾" in findings_card.inner_text()
    assert "关联规则：付款条款" in findings_card.inner_text()
    # 补盲卡：found → 疑点行；质量观察卡：观察+事实材料+免责
    assert "清单外疑点" in page.locator("#capabilities").inner_text()
    assert "合同金额 = 5 万元" in page.locator("#capabilities").inner_text()
    assert "参谋不是裁判" in page.locator("#capabilities").inner_text()
    # 规则异议卡：原结论与模型反证同屏（首批验收实物②）
    assert "原规则结论：需关注" in page.locator("#capabilities").inner_text()
    assert "模型反证：存在豁免条款" in page.locator("#capabilities").inner_text()
    # 核验卡 + 条款目录
    assert "金额是否含税" in page.locator("#capabilities").inner_text()
    assert "第一条" in page.locator("#capabilities").inner_text()
    # 原文定位：点按钮 → 对话框展示有界上下文与核对状态
    findings_card.get_by_text("查看原文").first.click()
    page.locator("#evidence-dialog").wait_for(state="visible")
    assert "唯一句子在此" in page.locator("#evidence-context").inner_text()
    assert "第一段" in page.locator("#evidence-context").inner_text()
    assert "已核对存档原文" in page.locator("#evidence-meta").inner_text()
    page.locator("#evidence-close").click()
    # 安全基线：能力区不出现整篇正文（桩里未提供 text 字段，正文绝不下发）
    assert page.locator("#capabilities").inner_text().count("合同正文第一段") == 0


def test_capability_states_distinguish_checked_empty_from_not_run(desktop_page, base_url):  # noqa: F811
    """首批验收实物③失败对照：「AI 已检查、没有发现」与「AI 没有完成检查」必须可区分。"""
    page = desktop_page
    empty_ai = {"findings": [], "findings_state": None,
                "blind": {"enabled": True, "skipped_reason": None, "state": "empty", "reason": None,
                          "skipped_messages": [], "candidates": []},
                "quality": {"available": True, "reason": None, "state": "empty",
                            "observations": [], "facts": [], "pending_questions": [],
                            "disclaimer": "参谋不是裁判。"},
                "objections": {"available": True, "reason": None, "state": "empty",
                               "objections": [], "disclaimer": "异议只是候选线索。"},
                "verify": {"available": False, "reason": "disabled", "state": "not_run",
                           "questions": [], "disclaimer": "核验只是线索。"}}
    not_run_ai = {"findings": [], "findings_state": None,
                  "blind": {"enabled": True, "skipped_reason": "no_llm_key", "state": "not_run",
                            "reason": "no_llm_key", "skipped_messages": [], "candidates": []},
                  "quality": {"available": False, "reason": "no_llm_key", "state": "not_run",
                              "observations": [], "facts": [], "pending_questions": [], "disclaimer": ""},
                  "objections": {"available": False, "reason": "no_llm_key", "state": "not_run",
                                 "objections": [], "disclaimer": ""},
                  "verify": {"available": False, "reason": "no_llm_key", "state": "not_run",
                             "questions": [], "disclaimer": ""}}
    failed_ai = {"findings": [], "findings_state": None,
                 "blind": {"enabled": True, "skipped_reason": None, "state": "empty", "reason": None,
                           "skipped_messages": [], "candidates": []},
                 "quality": {"available": False, "reason": "llm_error", "state": "failed",
                             "observations": [], "facts": [], "pending_questions": [], "disclaimer": ""},
                 "objections": {"available": True, "reason": None, "state": "empty",
                                "objections": [], "disclaimer": ""},
                 "verify": {"available": False, "reason": None, "state": "not_run",
                            "questions": [], "disclaimer": ""}}
    details = {
        "r1": {"filename": "跑过无命中", "status": "done", "items": [], "ai": empty_ai,
               "clause_index": None, "stance_declaration": "", "precheck": {"performed": True}},
        "r2": {"filename": "未配置模型", "status": "done", "items": [], "ai": not_run_ai,
               "clause_index": None, "stance_declaration": "", "precheck": {"performed": True}},
        "r3": {"filename": "模型失败", "status": "done", "items": [], "ai": failed_ai,
               "clause_index": None, "stance_declaration": "", "precheck": {"performed": True}},
    }
    _capability_workspace(page, base_url, details)
    capabilities = page.locator("#capabilities")
    # r1：跑过、无命中——「已检查，没有发现」，绝不说「未运行」
    page.locator(".owned-history-item[data-review-id=\"r1\"]").click()
    capabilities.get_by_text("AI 已检查，本次没有补充发现。").wait_for()
    assert "AI 已检查，未发现清单外疑点" in capabilities.inner_text()
    # 跑过的三个模块不得标「未运行/未完成」（核验在本样例 disabled，如实标未运行）
    assert "补盲：未运行" not in capabilities.inner_text()
    assert "AI 观察：未运行" not in capabilities.inner_text() and "AI 观察：未完成" not in capabilities.inner_text()
    # r2：没配置模型——「未运行（未配置模型服务）」，绝不冒充「已检查无发现」
    page.locator(".owned-history-item[data-review-id=\"r2\"]").click()
    capabilities.get_by_text("补盲：未运行（未配置模型服务）").wait_for()
    body_text = capabilities.inner_text()
    assert "AI 已检查" not in body_text
    assert "AI 未完成发现检查（未配置模型服务）" in body_text
    assert "AI 观察：未运行（未配置模型服务）" in body_text
    # r3：模型失败——「未完成（模型调用失败）」
    page.locator(".owned-history-item[data-review-id=\"r3\"]").click()
    capabilities.get_by_text("AI 观察：未完成（模型调用失败）").wait_for()


# ---------- codex 复核组1：原文弹窗生命周期（关闭清内容/跨标签退出/迟到响应） ----------

def test_evidence_dialog_close_clears_content(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    _capability_workspace(page, base_url, {"r1": _DETAIL_FULL})
    page.locator(".owned-history-item[data-review-id=\"r1\"]").click()
    page.locator("#detail-status").get_by_text("审查已完成").wait_for()
    page.locator("#capabilities").get_by_text("查看原文").first.click()
    page.locator("#evidence-dialog").wait_for(state="visible")
    assert "唯一句子在此" in page.locator("#evidence-context").inner_text()
    # 关闭按钮：弹窗消失 + 内容清空（codex 组1：不跨操作残留）
    page.locator("#evidence-close").click()
    page.locator("#evidence-dialog").wait_for(state="hidden", timeout=10000)
    assert page.locator("#evidence-context").inner_text() == ""
    assert page.locator("#evidence-meta").inner_text() == ""


def test_evidence_dialog_closes_on_cross_tab_logout(desktop_page, base_url):  # noqa: F811
    """跨标签页退出广播 → 清场必须同时关闭原文弹窗（codex 组1）。"""
    page = desktop_page
    _capability_workspace(page, base_url, {"r1": _DETAIL_FULL})
    page.locator(".owned-history-item[data-review-id=\"r1\"]").click()
    page.locator("#detail-status").get_by_text("审查已完成").wait_for()
    page.locator("#capabilities").get_by_text("查看原文").first.click()
    page.locator("#evidence-dialog").wait_for(state="visible")
    # 其他标签页退出 → 同会话广播 → 清场
    page.evaluate("() => { const ch = new BroadcastChannel('agent-t-account-session'); ch.postMessage('changed'); ch.close(); }")
    page.locator("#login").wait_for(state="visible", timeout=10000)
    page.locator("#evidence-dialog").wait_for(state="hidden", timeout=10000)
    assert page.locator("#evidence-context").inner_text() == ""


def test_evidence_dialog_ignores_stale_response_after_switch(desktop_page, base_url):  # noqa: F811
    """迟到的原文响应不得在切合同后打开弹窗（codex 组1：旧响应守卫）。"""
    page = desktop_page
    held = []
    _capability_workspace(page, base_url, {"r1": _DETAIL_FULL, "r2": {"filename": "合同乙", "status": "done", "items": []}})
    # 叠一层更窄的扣桩（playwright 后注册优先）：只拦原文响应，模拟慢网
    def hold_evidence(route):
        held.append(route)  # 扣住原文响应
    page.route("**/api/local-accounts/**/evidence/*", hold_evidence)
    page.locator(".owned-history-item[data-review-id=\"r1\"]").click()
    page.locator("#detail-status").get_by_text("审查已完成").wait_for()
    page.locator("#capabilities").get_by_text("查看原文").first.click()
    page.wait_for_timeout(500)
    assert len(held) == 1, "前置：原文请求已被扣住"
    # 切到另一份合同（清场）
    page.locator(".owned-history-item[data-review-id=\"r2\"]").click()
    page.locator("#detail-title").get_by_text("合同乙").wait_for()
    # 迟到响应放行：弹窗不得打开、内容不得出现
    for route in held:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"evidence_id": "ev-1", "verification": "verified", "quote": "唯一句子在此",
             "snippets": [{"start": 8, "end": 14, "text": "合同正文第一段。唯一句子在此。"}],
             "ambiguous": False, "clause": None, "document_version": "dv"}, ensure_ascii=False))
    page.wait_for_timeout(500)
    assert page.locator("#evidence-dialog").evaluate("(d) => !d.open")
    assert page.locator("#evidence-context").inner_text() == ""
