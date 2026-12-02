"""Browser path for the explicitly isolated account experiment."""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from tests.test_frontend_e2e import base_url, desktop_page, pw_browser  # noqa: E402,F401
from tests.test_frontend_e2e import _free_port  # noqa: E402

_ADMIN_SESSION = {"id": "admin", "username": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}
_USER_SESSION = {"id": "u1", "username": "alice", "display_name": "甲", "role": "user", "must_change_password": False}


def _path(route) -> str:
    return route.request.url.split("/api/local-accounts", 1)[1].split("?", 1)[0]


def _fulfill(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body, ensure_ascii=False))


def test_temporary_password_prompt_and_admin_account_list(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    calls = []

    def respond(route):
        request = route.request
        path = request.url.split("/api/local-accounts", 1)[1]
        calls.append((request.method, path, request.headers.get("x-csrf-token")))
        if path == "/capability":
            body, status = {"available": True, "protects_contracts": False}, 200
        elif path == "/session":
            body, status = {"user": None}, 200
        elif path == "/login":
            body, status = {"csrf_token": "token", "user": {"id": "1", "username": "admin", "display_name": "管理员", "role": "admin", "must_change_password": True}}, 200
        elif path == "/password":
            body, status = {"ok": True}, 200
        else:
            body, status = {"users": []}, 200
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    page.locator("#account-login-username").fill("admin")
    page.locator("#account-login-password").fill("temporary-password-123")
    page.locator("#account-close").click()
    page.locator("#btn-local-accounts").click()
    assert page.locator("#account-login-password").input_value() == ""
    page.locator("#account-login-password").fill("temporary-password-123")
    page.locator("#account-login-form button[type=submit]").click()
    page.get_by_text("这是第 1 步（共 2 步）：用管理员给你的临时密码登录后").wait_for()  # R5/FB-08 分步说明
    assert page.locator("#account-admin").is_hidden()
    page.locator("#account-current-password").fill("temporary-password-123")
    page.locator("#account-new-password").fill("new-personal-password-123")
    page.locator("#account-password-form button[type=submit]").click()
    page.get_by_text("临时密码修改完成 ✓（第 1 步完成）。请用新密码重新登录，即可正常使用。").wait_for()  # R5/FB-08 两态区分
    assert ("POST", "/password", "token") in calls


def test_admin_list_uses_text_and_session_bound_requests(desktop_page, base_url):  # noqa: F811
    page = desktop_page
    requests = []
    user = {"id": "2", "username": "alice", "display_name": "<img src=x onerror=alert(1)>",
            "role": "user", "active": True, "must_change_password": False}

    def respond(route):
        request = route.request
        path = request.url.split("/api/local-accounts", 1)[1]
        requests.append((request.method, path, request.headers.get("x-csrf-token")))
        if path == "/capability":
            body = {"available": True, "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "1", "username": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/session":
            body = {"csrf_token": "token", "user": {"id": "1", "username": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}}
        elif path == "/users":
            body = {"users": [user]}
        else:
            user["active"] = False
            body = {"ok": True}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", respond)
    # R6 起 accounts.js 启动即探测 /session（/capability 可用后），上面的桩对
    # /session 固定回管理员会话；打开账户对话框时的再次探测命中同一会话
    # FB-02 起「停用/角色变更/重置」走原生 confirm()：headless 下 Playwright
    # 默认自动 dismiss（=取消）会让操作静默不执行——此处显式接受，并断言
    # 确认文案含操作对象与账户名（确认层语义进门禁）。
    dialogs = []
    page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("#btn-local-accounts").click()
    # R2 批次三 Tab 化：账户列表在「账户列表」Tab（默认落点=我的账户）
    page.locator("#account-tab-list-button").click()
    page.get_by_text("<img src=x onerror=alert(1)>", exact=True).wait_for()
    assert page.locator("#account-users img").count() == 0
    page.locator("#account-users").get_by_role("button", name="停用").click()
    assert len(dialogs) >= 1 and "停用" in dialogs[0] and "alice" in dialogs[0], (
        "停用必须弹确认且文案含操作与账户名")
    page.get_by_text("账户状态已更新").wait_for()
    assert ("GET", "/users", "token") in requests
    assert ("POST", "/users/2/active", "token") in requests


def test_real_local_account_creation_and_first_login(pw_browser, tmp_path):  # noqa: F811
    from app.services.account_store import AccountStore

    account_db = tmp_path / "account.sqlite"
    AccountStore(account_db).bootstrap_admin("admin", "管理员", "testing-password-123")
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k not in ("DEEPSEEK_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY", "XAI_API_KEY", "GROK_API_KEY")}
    env.update(ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(account_db), STORE_DB_PATH=str(tmp_path / "reviews.sqlite"), PYTHONIOENCODING="utf-8")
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
                    pytest.fail("local account test server did not start")
                time.sleep(0.2)
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        page.locator("#btn-local-accounts").click()
        page.locator("#account-login-username").fill("admin")
        page.locator("#account-login-password").fill("testing-password-123")
        page.locator("#account-login-form button[type=submit]").click()
        # R2 批次三 Tab 化：创建账户在「账户列表」Tab（仅管理员）
        page.locator("#account-tab-list-button").click()
        page.locator("#account-create-username").fill("alice")
        page.locator("#account-create-name").fill("用户甲")
        page.locator("#account-create-password").fill("temporary-password-123")
        # FB-02 创建账户走原生 confirm()：headless 默认 dismiss 会静默取消
        # 创建——显式接受（确认文案断言由 test_admin_list 覆盖，不重复）。
        page.on("dialog", lambda dialog: dialog.accept())
        page.locator("#account-create-form button[type=submit]").click()
        page.get_by_text("账户已创建，请安全地将临时密码交给使用者").wait_for()
        # R2 批次三：退出按钮在「我的账户」Tab，先切回
        page.locator("#account-tab-mine-button").click()
        page.locator("#account-logout").click()
        page.locator("#account-login-username").fill("alice")
        page.locator("#account-login-password").fill("temporary-password-123")
        page.locator("#account-login-form button[type=submit]").click()
        page.get_by_text("这是第 1 步（共 2 步）：用管理员给你的临时密码登录后").wait_for()  # R5/FB-08 分步说明
        assert page.locator("#account-admin").is_hidden()
        page.locator("#account-current-password").fill("temporary-password-123")
        page.locator("#account-new-password").fill("personal-password-123")
        page.locator("#account-password-form button[type=submit]").click()
        page.get_by_text("临时密码修改完成 ✓（第 1 步完成）。请用新密码重新登录，即可正常使用。").wait_for()  # R5/FB-08 两态区分
        page.locator("#account-login-password").fill("personal-password-123")
        page.locator("#account-login-form button[type=submit]").click()
        page.get_by_text("用户甲 · 普通用户").wait_for()
    finally:
        context.close()
        proc.terminate()
        proc.wait(timeout=10)


# —— R6：管理页入口中枢（#account-mode-notice）+ 深链接 ——————————————
# base_url 夹具起的是**无账户开关**的旧壳页面：要测账户模式的中枢，加载后给
# <body> 补 account-mode 类，让 styles.css 的账户模式规则立即生效（与服务器
# 出页口径 `<body class="account-mode">` 同一选择器）。

def _load_shell(page, base: str, suffix: str = "") -> None:
    """加载旧壳页并进入账户模式外观——与生产 `_account_shell()` 同一口径：拦下
    文档请求，把 index.html 的 <body> 换成 <body class="account-mode"> 再放行。
    必须在脚本启动前就位：app.js 的 loadStanceMeta() 一启动就读 body 类决定走
    哪条分支，加载完再补类对启动路径无效（Hermes 复核 R6：旧写法让 T6–T8 从未
    真正走到账户模式分支）。固定补一次 reload：仅 hash 不同的 goto 会被浏览器
    折叠成同文档导航（脚本不会重跑、桩的变化不会生效）。"""
    html = (Path(__file__).resolve().parents[1] / "app/static/index.html").read_text(encoding="utf-8")
    assert html.count("<body>") == 1, "index.html 的 <body> 必须恰好一个，否则无法安全替换"
    document = html.replace("<body>", '<body class="account-mode">')
    page.route(base + "/", lambda route: route.fulfill(status=200, content_type="text/html", body=document))
    page.goto(base + "/" + suffix, wait_until="domcontentloaded")
    page.reload(wait_until="domcontentloaded")
    assert page.evaluate("document.body.classList.contains('account-mode')")


def test_hub_buttons_open_dialogs_and_back_follows_workspace_availability(desktop_page, base_url):  # noqa: F811
    """中枢三个按钮转发到既有入口：「我的账户」「规则管理」打开对应对话框；
    「返回工作台」与 #btn-back-workspace 同一显示条件（/capability 的
    workspace_available）。"""
    page = desktop_page
    state = {"workspace_available": True}

    def respond(route):
        path = _path(route)
        if path == "/capability":
            body = {"available": True, "workspace_available": state["workspace_available"], "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": _USER_SESSION}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": True}
        elif path == "/rules/candidates":
            body = {"candidates": [], "has_more": False}
        else:
            body = {"users": []}
        _fulfill(route, body)

    page.route("**/api/local-accounts/**", respond)
    _load_shell(page, base_url)
    hub = page.locator("#account-mode-notice")
    expect(hub).to_be_visible()
    assert "账户与规则管理" in hub.inner_text()
    assert "已停用" not in hub.inner_text()
    expect(page.locator("#hub-account")).to_have_text("我的账户")
    expect(page.locator("#hub-rules")).to_have_text("规则管理")

    page.locator("#hub-account").click()
    expect(page.locator("#account-dialog")).to_be_visible()
    page.locator("#account-close").click()
    expect(page.locator("#account-dialog")).not_to_be_visible()

    # 会话由启动探测恢复（普通用户、非受限）→「规则管理」入口可见 → 打开规则对话框
    expect(page.locator("#btn-rule-review")).to_be_visible()
    page.locator("#hub-rules").click()
    expect(page.locator("#rule-review-dialog")).to_be_visible()
    page.locator("#rule-review-close").click()
    expect(page.locator("#rule-review-dialog")).not_to_be_visible()

    expect(page.locator("#hub-back")).to_have_text("返回工作台")
    expect(page.locator("#hub-back")).to_be_visible()

    # workspace_available=false → 两个返回入口都隐藏
    state["workspace_available"] = False
    _load_shell(page, base_url)
    expect(page.locator("#btn-local-accounts")).to_be_visible()  # capability 回调已处理
    expect(page.locator("#hub-back")).to_be_hidden()
    expect(page.locator("#btn-back-workspace")).to_be_hidden()
    assert page.locator("#ws-empty").is_hidden()


def test_deep_links_open_account_or_rules_dialog(desktop_page, base_url):  # noqa: F811
    """工作台顶栏链接的落点：#account → 账户对话框；#rules → 规则对话框（登录
    用户）；#rules-init → 规则对话框并直落「初始化基线」页签（管理员）。"""
    page = desktop_page
    state: dict = {"user": None}

    def respond(route):
        path = _path(route)
        if path == "/capability":
            body = {"available": True, "workspace_available": True, "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": state["user"]}
        elif path == "/rules/initializable-categories":
            body = {"categories": [{"id": "alpha", "label": "样例甲类合同"}, {"id": "beta", "label": "样例乙类合同"}]}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": True, "release_trial_available": False}
        elif path == "/rules/candidates":
            body = {"candidates": [], "has_more": False}
        else:
            body = {"users": []}
        _fulfill(route, body)

    page.route("**/api/local-accounts/**", respond)

    # ① 未登录点「我的账户」：账户对话框打开，停在登录表单
    _load_shell(page, base_url, "#account")
    expect(page.locator("#account-dialog")).to_be_visible()
    expect(page.locator("#account-login-form")).to_be_visible()
    page.locator("#account-close").click()

    # ② 普通用户点「规则管理」：规则对话框打开（默认落点=提交候选）
    state["user"] = _USER_SESSION
    _load_shell(page, base_url, "#rules")
    expect(page.locator("#rule-review-dialog")).to_be_visible()
    expect(page.locator("#rule-review-form")).to_be_visible()
    page.locator("#rule-review-close").click()

    # ③ 管理员走 #rules-init：直落初始化页签
    state["user"] = _ADMIN_SESSION
    _load_shell(page, base_url, "#rules-init")
    expect(page.locator("#rule-review-dialog")).to_be_visible()
    expect(page.locator("#rule-review-init")).to_be_visible()
    page.wait_for_function("document.querySelector('#rule-tab-init').classList.contains('account-tab-active')")
    assert page.locator("#rule-review-queue-section").is_hidden()


def test_hub_init_hint_follows_role_when_baseline_missing(pw_browser, base_url):  # noqa: F811
    """账户模式管理页上 /api/categories 回 503+试验头（基线未初始化）：旧的
    「规则数据库试验暂不可用」假警报隐藏，中枢按身份给指引——
    管理员：提示 + 「去初始化规则基线」入口（直达初始化页签）；
    普通用户：提示联系管理员、无入口；未登录：提示先登录、无入口。

    用自有 page：503 响应会在浏览器 console 产生**预期内**的资源加载错误
    （desktop_page 夹具的零 console error 守护会误报）；只放行这一状态码
    的资源错误，其余任何 JS/资源错误一律断言失败。"""
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))
    state = {"user": _ADMIN_SESSION, "ok": False, "baseline_state": True}

    def categories(route):
        if state["ok"]:
            body = {"rule_source": "database_test", "categories": [
                {"id": "lease", "label": "租赁合同", "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性"}}}]}
            _fulfill(route, body, status=200)
            return
        # 2A：503 只有在携带专用未初始化标识时才是「基线未初始化」口径
        headers = {"X-Rule-Execution-Trial": "database_test"}
        if state["baseline_state"]:
            headers["X-Rule-Baseline-State"] = "uninitialized"
        route.fulfill(status=503, content_type="application/json", headers=headers,
                      body=json.dumps({"detail": "规则基线尚未初始化，请管理员在规则管理中初始化基线"},
                                      ensure_ascii=False))

    def accounts(route):
        path = _path(route)
        if path == "/capability":
            body = {"available": True, "workspace_available": True, "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": state["user"]}
        elif path == "/rules/versions":
            body = {"versions": [], "validation_blocked": True, "release_trial_available": False}
        elif path == "/rules/candidates":
            body = {"candidates": [], "has_more": False}
        elif path == "/rules/initializable-categories":
            body = {"categories": [{"id": "alpha", "label": "样例甲类合同"}]}
        else:
            body = {"users": []}
        _fulfill(route, body)

    page.route("**/api/categories", categories)
    page.route("**/api/local-accounts/**", accounts)
    hint, wrap = page.locator("#hub-init-hint"), page.locator("#hub-init-action-wrap")
    warning = page.locator("#rule-execution-trial-warning")
    try:
        # ① 管理员：指引 + 入口
        _load_shell(page, base_url)
        expect(hint).to_be_visible(timeout=15000)
        expect(hint).to_contain_text("规则基线尚未初始化")
        expect(hint).to_contain_text("各类合同各初始化一次")
        expect(wrap).to_be_visible()
        expect(warning).to_be_hidden()
        assert "试验" not in page.locator("#account-mode-notice").inner_text()

        # ② 普通用户：只提示联系管理员，无入口
        state["user"] = _USER_SESSION
        _load_shell(page, base_url)
        expect(hint).to_contain_text("请联系管理员", timeout=15000)
        expect(hint).not_to_contain_text("各类合同")
        expect(wrap).to_be_hidden()
        expect(warning).to_be_hidden()

        # ③ 未登录：提示先登录，无入口
        state["user"] = None
        _load_shell(page, base_url)
        expect(hint).to_contain_text("请先登录", timeout=15000)
        expect(wrap).to_be_hidden()
        expect(warning).to_be_hidden()

        # ③b 受限管理员（临时密码待改）：提示先改密码，不说「请联系管理员」
        #     （他自己就是管理员），不给「去初始化」入口（该入口对其隐藏）
        state["user"] = {**_ADMIN_SESSION, "must_change_password": True}
        _load_shell(page, base_url)
        expect(hint).to_contain_text("请先修改密码", timeout=15000)
        expect(hint).not_to_contain_text("请联系管理员")
        expect(wrap).to_be_hidden()

        # ③b-2 2A 复核二：受限**普通用户**改完密码也没有初始化权限——
        #     提示先改密码，完成后联系管理员；不得引导去初始化页签
        state["user"] = {**_USER_SESSION, "must_change_password": True}
        _load_shell(page, base_url)
        expect(hint).to_contain_text("请先修改密码", timeout=15000)
        expect(hint).to_contain_text("联系管理员", timeout=15000)
        expect(hint).not_to_contain_text("初始化基线」", timeout=15000)
        expect(wrap).to_be_hidden()

        # ③c 2A 加载故障对照（codex）：503 只有旧模式头、**无专用未初始
        #     化标识** = 读取故障——只给刷新重试文案，无任何初始化入口；
        #     不得误报「基线尚未初始化」误导管理员去重复初始化
        state["user"] = _ADMIN_SESSION
        state["baseline_state"] = False
        _load_shell(page, base_url)
        expect(hint).to_contain_text("刷新", timeout=15000)
        expect(hint).not_to_contain_text("尚未初始化")
        expect(wrap).to_be_hidden()
        state["baseline_state"] = True

        # ④ 管理员点「去初始化规则基线」→ 规则对话框直落初始化页签
        state["user"] = _ADMIN_SESSION
        _load_shell(page, base_url)
        expect(wrap).to_be_visible(timeout=15000)
        page.locator("#hub-init-action").click()
        expect(page.locator("#rule-review-dialog")).to_be_visible()
        expect(page.locator("#rule-review-init")).to_be_visible()
        page.wait_for_function("document.querySelector('#rule-tab-init').classList.contains('account-tab-active')")
        page.locator("#rule-review-close").click()

        # ⑤ 基线已初始化（200 + 试验头）：账户模式下不显示试验警告，中枢指引撤掉
        state["ok"] = True
        _load_shell(page, base_url)
        expect(page.locator("#btn-local-accounts")).to_be_visible()
        page.wait_for_function("document.querySelectorAll('#category option').length > 0")
        expect(warning).to_be_hidden()
        expect(hint).to_be_hidden()
        expect(wrap).to_be_hidden()
    finally:
        context.close()
    expected_prefix = "Failed to load resource: the server responded with a status of 503"
    unexpected = [text for text in console_errors if not text.startswith(expected_prefix)]
    assert unexpected == [], f"出现预期外的前端错误：{unexpected}"


def test_hub_shows_reload_hint_when_categories_load_fails(pw_browser, base_url):  # noqa: F811
    """账户模式管理页上 /api/categories 回 500 且无试验头——这是「没加载出来」，
    不是「基线未初始化」：中枢只能说「刷新重试」，不得误报成「尚未初始化」，
    也不得给「去初始化」入口（Hermes 复核 R6 补：Claude 初版把一切失败都说成未初始化）。"""
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: console_errors.append("pageerror: " + str(e)))

    def categories(route):
        _fulfill(route, {"detail": "内部错误"}, status=500)

    def accounts(route):
        path = _path(route)
        if path == "/capability":
            body = {"available": True, "workspace_available": True, "protects_contracts": False}
        elif path == "/session":
            body = {"csrf_token": "token", "user": _ADMIN_SESSION}
        else:
            body = {"users": []}
        _fulfill(route, body)

    page.route("**/api/categories", categories)
    page.route("**/api/local-accounts/**", accounts)
    try:
        _load_shell(page, base_url)
        hint = page.locator("#hub-init-hint")
        expect(hint).to_contain_text("规则信息暂时没有加载出来", timeout=15000)
        expect(hint).not_to_contain_text("尚未初始化")
        expect(page.locator("#hub-init-action-wrap")).to_be_hidden()
        expect(page.locator("#rule-execution-trial-warning")).to_be_hidden()
    finally:
        context.close()
    expected_prefix = "Failed to load resource: the server responded with a status of 500"
    unexpected = [text for text in console_errors if not text.startswith(expected_prefix)]
    assert unexpected == [], f"出现预期外的前端错误：{unexpected}"
