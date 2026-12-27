"""Browser checks for the opt-in account workspace with synthetic contracts."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from tests.test_frontend_e2e import base_url, desktop_page, pw_browser, _free_port  # noqa: E402,F401

_ADMIN = {"id": "admin", "username": "admin", "display_name": "管理员", "role": "admin", "must_change_password": False}
_USER = {"id": "u1", "username": "alice", "display_name": "甲", "role": "user", "must_change_password": False}
_FORMAL_NOTICE = "试运行提示：多人账户隔离仍在验收中，请暂勿上传真实合同。问答与修改建议已开放试运行。"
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


def test_history_rows_have_management_actions(desktop_page, base_url):  # noqa: F811
    """管理动作条钉（老板反馈 UI 返工版）：重审/归档/删除在审查主位上部
    （立体按钮），终态亮起；侧栏行纯净无行内动作；删除走页面内 dialog
    确认（可取消）；归档后按钮文案就地切换、已归档视图可找回。"""
    page = desktop_page
    detail_state = {"body": {"id": "r1", "filename": "合同甲.txt", "status": "done", "category": "lease",
                             "precheck": {"performed": False, "skip_reason": "disabled"}, "items": [],
                             "archived": False}}
    list_state = {"archived": False, "deleted": False}

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        method = route.request.method
        if path == "/session":
            body = {"csrf_token": "t", "user": {"id": "alice", "display_name": "甲", "role": "user", "must_change_password": False}}
        elif path.startswith("/contracts/r1/archive"):
            archived = json.loads(route.request.post_data or "{}").get("archived", True)
            list_state["archived"] = archived
            detail_state["body"]["archived"] = archived
            body = {"ok": True, "archived": archived}
        elif path.startswith("/contracts/r1") and method == "DELETE":
            list_state["deleted"] = True
            body = {"ok": True}
        elif path == "/contracts" or path.startswith("/contracts?"):
            view = "archived" if "view=archived" in path else "active"
            gone = list_state["deleted"] or (list_state["archived"] != (view == "archived"))
            rows = [] if gone else [{"id": "r1", "filename": "合同甲.txt", "status": "done"}]
            body = {"reviews": rows}
        elif path.startswith("/contracts/r1"):
            body = detail_state["body"]
        else:
            body = {}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
    page.route("**/api/local-accounts/**", accounts)
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"categories": []})))
    page.goto(base_url + "/static/owned_workspace.html", wait_until="domcontentloaded")
    row = page.locator('.owned-history-item[data-review-id="r1"]')
    row.wait_for(timeout=30000)
    # 侧栏行纯净：无行内管理动作
    expect(page.locator(".owned-history-action")).to_have_count(0)
    # 打开详情 → 管理条亮起（主位上部），归档文案初始
    row.click()
    page.locator("#detail:not(.hidden)").wait_for(timeout=15000)
    bar = page.locator("#review-manage")
    expect(bar).to_be_visible(timeout=15000)
    expect(page.locator("#btn-archive")).to_have_text("归档")
    # 归档：文案就地切换；行从工作区列表消失（档案区独立页承接，另有钉）
    page.click("#btn-archive")
    expect(page.locator("#btn-archive")).to_have_text("取消归档", timeout=15000)
    expect(page.locator(".owned-history-item")).to_have_count(0, timeout=30000)
    # 删除：先取消（行还在……本例归档态列表为空，改为直接确认路径验证弹窗流）
    page.click("#btn-delete")
    expect(page.locator("#delete-confirm")).to_be_visible(timeout=15000)
    page.click("#delete-confirm-cancel")
    page.click("#btn-delete")
    expect(page.locator("#delete-confirm")).to_be_visible(timeout=15000)
    page.click("#delete-confirm-ok")
    expect(page.locator("#upload-form")).to_be_visible(timeout=30000)


def test_archive_page_lists_and_restores(desktop_page, base_url):  # noqa: F811
    """档案区页钉（老板反馈 UI 返工）：顶栏「已归档」入口指向独立档案区；
    页面列归档记录，「调回工作区」解除归档，「删除」走 dialog 确认流。"""
    page = desktop_page
    list_state = {"archived_set": {"r1", "r2"}, "deleted": set()}
    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        method = route.request.method
        if path == "/session":
            body = {"csrf_token": "t", "user": {"id": "alice", "display_name": "甲", "role": "user", "must_change_password": False}}
        elif path.startswith("/contracts/r1/archive"):
            if json.loads(route.request.post_data or "{}").get("archived") is False:
                list_state["archived_set"].discard("r1")
            body = {"ok": True, "archived": False}
        elif path.startswith("/contracts/r2/archive"):
            if json.loads(route.request.post_data or "{}").get("archived") is False:
                list_state["archived_set"].discard("r2")
            body = {"ok": True, "archived": False}
        elif path.startswith("/contracts/r1") and method == "DELETE":
            list_state["deleted"].add("r1")
            body = {"ok": True}
        elif path.startswith("/contracts/r2") and method == "DELETE":
            list_state["deleted"].add("r2")
            body = {"ok": True}
        elif path == "/contracts" or path.startswith("/contracts?"):
            view = "archived" if "view=archived" in path else "active"
            rows = []
            if view == "archived":
                rows = [{"id": rid, "filename": f"合同{rid}.txt", "status": "done"}
                        for rid in ("r1", "r2") if rid in list_state["archived_set"] and rid not in list_state["deleted"]]
            body = {"reviews": rows}
        else:
            body = {}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body, ensure_ascii=False))
    page.route("**/api/local-accounts/**", accounts)
    page.goto(base_url + "/static/owned_archive.html", wait_until="domcontentloaded")
    expect(page.locator(".owned-archive-row")).to_have_count(2, timeout=30000)
    # 调回工作区：r1 行消失（档案区只剩 r2）
    page.locator(".owned-archive-row", has_text="合同r1.txt").locator(
        ".owned-manage-btn", has_text="调回工作区").click()
    expect(page.locator(".owned-archive-row")).to_have_count(1, timeout=30000)
    expect(page.locator(".owned-archive-row", has_text="合同r2.txt")).to_have_count(1)
    # 删除：dialog 确认流——先取消（行还在），再确认（行消失）
    page.locator(".owned-archive-row", has_text="合同r2.txt").locator(
        ".owned-manage-danger", has_text="删除").click()
    expect(page.locator("#delete-confirm")).to_be_visible(timeout=15000)
    page.click("#delete-confirm-cancel")
    expect(page.locator(".owned-archive-row")).to_have_count(1)
    page.locator(".owned-archive-row", has_text="合同r2.txt").locator(
        ".owned-manage-danger", has_text="删除").click()
    expect(page.locator("#delete-confirm")).to_be_visible(timeout=15000)
    page.click("#delete-confirm-ok")
    expect(page.locator(".owned-archive-row")).to_have_count(0, timeout=30000)
    expect(page.locator(".owned-archive-name", has_text="没有已归档")).to_have_count(0)
    expect(page.locator("#archive-list")).to_contain_text("没有已归档的审查记录")


def test_processing_shows_stage_progress_bar(desktop_page, base_url):  # noqa: F811
    """分段进度条（老板反馈回归钉）：processing+scoring → 条可见、四格亮第 2
    格（宽 50%）、步数文字在场；终态 done → 条隐藏。映射 pipeline 真实阶段
    （scanning→scoring→analyzing→收尾），不编百分比。"""
    page = desktop_page
    detail_state = {"body": {"id": "r1", "filename": "合同甲.txt", "status": "processing",
                             "stage": "scoring",
                             "precheck": {"performed": False, "skip_reason": "disabled"}, "items": []}}
    _terminal_session_stub(
        page, rows=[{"id": "r1", "filename": "合同甲.txt", "status": "processing"}], detail_state=detail_state)
    _login_workspace(page, base_url)
    row = page.locator('.owned-history-item[data-review-id="r1"]')
    row.click()
    page.locator("#detail:not(.hidden)").wait_for(timeout=15000)
    expect(page.locator("#detail-progress")).to_be_visible(timeout=15000)
    page.wait_for_function(
        "document.getElementById('detail-progress-fill').style.width === '50%'", timeout=15000)
    expect(page.locator("#detail-progress-text")).to_contain_text("第 2 / 4 步：模型评分")
    detail_state["body"]["status"] = "done"
    detail_state["body"]["stage"] = "done"
    expect(page.locator("#detail-progress")).to_be_hidden(timeout=15000)


def test_item_quote_context_renders_highlighted_hit(desktop_page, base_url):  # noqa: F811
    """宽窗上下文+命中段高亮（老板反馈 2026-12-19 摘录增强回归钉）：条目原文
    呈现 quote_context，命中段按 quote_hit_offset 用 <mark class=owned-quote-hit>
    加粗/下划线/底色呈现，不得靠 indexOf 猜位置。"""
    page = desktop_page
    ctx = "…" + "前文" * 40 + "。" + "保证金应在验收后七日内无息退还。" + "后续条款。" + "后文" * 40
    hit = "保证金应在验收后七日内无息退还。"
    off = ctx.index(hit)  # 与后端同义：命中段在上下文中的起点（此处恰含省略号+前句）
    detail_state = {"body": {"id": "r1", "filename": "合同甲.txt", "status": "done",
                             "precheck": {"performed": False, "skip_reason": "disabled"},
                             "items": [{"id": "dep", "name": "保证金条款", "status": "需关注",
                                        "note": "需关注", "quote": "…证…",
                                        "quote_context": ctx, "quote_hit": hit,
                                        "quote_hit_offset": off}]}}
    _terminal_session_stub(
        page, rows=[{"id": "r1", "filename": "合同甲.txt", "status": "done"}], detail_state=detail_state)
    _login_workspace(page, base_url)
    row = page.locator('.owned-history-item[data-review-id="r1"]')
    row.click()
    page.locator("#detail:not(.hidden)").wait_for(timeout=15000)
    # 两层高亮：句级 mark 覆盖命中所在整句（。为界），命中词为句内加粗核心
    sentence = page.locator("#items .owned-quote-sentence")
    expect(sentence).to_be_visible(timeout=15000)
    core = page.locator("#items .owned-quote-hit")
    expect(core).to_have_text(hit, timeout=15000)
    sent_text = sentence.inner_text()
    assert sent_text.startswith(hit) and sent_text.endswith("。"), (
        f"句级高亮应从命中词起、到句读符止（实际：{sent_text[:20]}…{sent_text[-10:]}）")
    quote_text = page.locator("#items .owned-card-quote").inner_text()
    assert quote_text.startswith("原文：") and hit in quote_text


def test_new_review_click_always_gives_feedback(desktop_page, base_url):  # noqa: F811
    """空态点「新审查」也有回音（老板反馈 2026-12-19）：提示语落 #message
    且上传表单可见——不允许零可见变化的死点击。"""
    page = desktop_page
    _stub_accounts(page, _USER)
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"categories": []}, ensure_ascii=False)))
    page.goto(base_url + "/static/owned_workspace.html", wait_until="domcontentloaded")
    expect(page.locator("#history")).to_contain_text("还没有审查记录", timeout=15000)
    page.click("#new-review")
    expect(page.locator("#message")).to_contain_text("已准备好开始新审查", timeout=5000)
    expect(page.locator("#upload-form")).to_be_visible()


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
        elif path == "/contracts" or path.startswith("/contracts?"):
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
        # 显式等待（慢 CI 上点击到详情请求完成有间隙，即时断言会竞态假红）
        page.locator("#detail-status").get_by_text(expect_detail).wait_for(timeout=15000)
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
        elif path == "/contracts" or path.startswith("/contracts?"):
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
                                   "counter_evidence_status": "present",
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
    # 规则异议卡：原结论与模型反证同屏（首批验收实物②）+ 反证四态透出（P0-2a）
    assert "原规则结论：需关注" in page.locator("#capabilities").inner_text()
    assert "模型反证：存在豁免条款" in page.locator("#capabilities").inner_text()
    assert "反证核查：反证原文已定位并存档" in page.locator("#capabilities").inner_text()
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


_IMPACT_AI = {
    "findings": [
        {"finding_key": "kf1", "source_type": "observ", "fact_type": True,
         "dimension": "consistency", "title": "金额矛盾", "comment": "两处金额不一致",
         "quote": "唯一句子在此", "clause_id": None, "evidence": None,
         "anchor_warning": "摘句定位在条款 第一条，与条目指向条款 cl-9 不一致，请人工核对证据是否错位",
         "status": "pending", "check_state": None, "question_id": "q1",
         "rule_link": None, "materialized": False, "item_id": None},
        {"finding_key": "ko1", "source_type": "observ", "fact_type": False,
         "dimension": "impact", "title": "违约金上限", "comment": "未见上限约定",
         "quote": "", "clause_id": None, "evidence": None,
         "status": "viewed", "check_state": None, "question_id": None,
         "rule_link": None, "materialized": False, "item_id": None},
        {"finding_key": "kc1", "source_type": "ce_suggest", "fact_type": True,
         "dimension": "", "title": "改档建议：交付条款（未找到 → 需关注）",
         "comment": "模型反证该事项已作约定（理由：正文另有等价安排）。采纳后作为补充检查项列入清单；原条目档位不变。",
         "quote": "唯一句子在此", "clause_id": "cl-1", "evidence": None,
         "status": "pending", "check_state": None, "question_id": None,
         "rule_link": "关联规则：交付条款", "rule_item_id": "rule-1",
         "materialized": False, "item_id": None},
        {"finding_key": "kb1", "source_type": "blind_candidate", "fact_type": True,
         "dimension": "", "title": "【评分卡点名】补盲候选：交付条款",
         "comment": "规则未标需关注，模型提出候选风险。采纳后作为补充检查项列入清单；原条目档位不变。",
         "quote": "唯一句子在此", "clause_id": "cl-1", "evidence": None,
         "status": "pending", "check_state": None, "question_id": None,
         "rule_link": "关联规则：交付条款", "rule_item_id": "rule-1",
         "materialized": False, "item_id": None},
    ],
    "findings_state": None,
    "blind": {"enabled": True, "skipped_reason": None, "state": "found", "reason": None,
              "skipped_messages": [],
              "candidates": [{"id": "rule-1", "name": "交付条款", "status": "需关注",
                              "note": "规则未标需关注，模型提出候选风险", "quote": "唯一句子在此",
                              "tag_source": "blind", "needs_confirm": True,
                              "named_by_scorecard": True,
                              "evidence": {"evidence_id": "ev-blind-9", "quote": "唯一句子在此",
                                           "start": 8, "end": 14, "verification": "verified",
                                           "parse_source": "blind"}}]},
    "quality": {"available": True, "reason": None, "state": "found",
                "observations": [{"dimension": "impact", "title": "违约金上限", "comment": "未见上限约定",
                                  "quote": "唯一句子在此", "clause_id": None, "evidence": None}],
                "facts": [], "pending_questions": [], "disclaimer": None},
    "objections": {"available": True, "reason": None, "state": "found",
                   "objections": [{"item_id": "rule-1", "direction": "omission",
                                   "accepted": True, "counter_evidence": "唯一句子在此",
                                   "counter_evidence_status": "present",
                                   "counter_evidence_ref": {"evidence_id": "ev-ce-9", "quote": "唯一句子在此",
                                                            "start": 8, "end": 14, "verification": "verified"},
                                   "legal_reasoning": "正文另有等价安排承载该事项约定，词表未覆盖。",
                                   "quote": "唯一句子在此", "clause_id": None, "evidence": None}],
                   "disclaimer": "异议只是候选线索。"},
    "verify": {"available": True, "reason": None, "state": "found",
               "questions": [{"id": "q1", "title": "金额是否含税", "status": "pending",
                              "quote": "唯一句子在此", "evidence": None, "clause_id": None}],
               "disclaimer": "核验只是线索。"},
}


def test_impact_zone_toc_and_verify_jump(desktop_page, base_url):  # noqa: F811
    """老板反馈 2026-12-21 四问：①核验索引卡有「去确认 ↗」跳回可操作发现行；
    ②观点类（对您的影响）独立分区+作用说明；③同一观察不再重复渲染两遍；
    ④左栏「本页目录」树状定位+侧栏 sticky 固定。"""
    page = desktop_page
    detail = dict(_DETAIL_FULL)
    detail["ai"] = _IMPACT_AI
    _capability_workspace(page, base_url, {"r1": detail})
    page.locator(".owned-history-item[data-review-id=\"r1\"]").click()
    page.locator("#detail-status").get_by_text("审查已完成").wait_for()
    # ② 拆卡：事实类在 AI 发现卡；观点类独立卡+作用说明
    fact_card = page.locator("#capabilities .owned-cap-card").filter(has_text="AI 发现")
    expect(fact_card).to_contain_text("金额矛盾")
    # 盲测整改 P0-3：证据对位警告琥珀条随发现行呈现（只警告不改判）
    expect(fact_card).to_contain_text("不一致，请人工核对")
    assert "违约金上限" not in fact_card.inner_text()
    impact = page.locator("#cap-impact")
    expect(impact).to_contain_text("违约金上限")
    expect(impact).to_contain_text("没有逐字原文锚点")
    expect(impact).to_contain_text("讨论这个观点")   # 观点类入口是讨论，不是确认
    # P0-2b 改档建议：琥珀候选卡+来源徽标+采纳/驳回按钮文案（老钱签认口径）
    ce_row = page.locator('[data-finding-anchor="kc1"]')
    expect(ce_row).to_contain_text("改档建议")
    expect(ce_row.get_by_role("button", name="采纳建议（列入清单）")).to_be_visible()
    expect(ce_row.get_by_role("button", name="驳回建议")).to_be_visible()
    # P1-1 补盲候选：琥珀候选卡+置顶标记+采纳/不采纳按钮；补盲卡索引跳转
    bl_row = page.locator('[data-finding-anchor="kb1"]')
    expect(bl_row).to_contain_text("补盲候选")
    expect(bl_row).to_contain_text("【评分卡点名】")
    expect(bl_row.get_by_role("button", name="采纳（列入清单）")).to_be_visible()
    expect(bl_row.get_by_role("button", name="不采纳")).to_be_visible()
    expect(page.locator("#cap-blind").get_by_role("button", name="去采纳 ↗")).to_be_visible()
    # ③ 统一发现卡已合并观察：AI 观察整卡撤除，同一观察全文只出现一次
    assert "一致性 / 完整性 / 影响" not in page.locator("#capabilities").inner_text()
    assert page.locator("#capabilities").inner_text().count("未见上限约定") == 1
    # ① 核验索引卡：去确认 ↗ → 跳回发现行（owned-flash 轮廓闪烁）
    row = page.locator('[data-finding-anchor="kf1"]')
    page.locator("#cap-verify").get_by_role("button", name="去确认 ↗").click()
    expect(row).to_have_class(re.compile(r"owned-flash"))
    # ④ 左栏本页目录：分区齐全；点目录项同样闪烁定位
    # 审查树骨架（战略令第八节，2026-12-27）：原「清单逐条」平铺分区改为
    # 分级分类两视图（按风险等级/按合同段落），条目名下沉为叶子仍在目录内
    toc = page.locator("#detail-toc")
    expect(toc).to_be_visible()
    toc_text = toc.inner_text()
    for section in ("按风险等级", "按合同段落", "AI 发现", "对您的影响（观点）", "需要你确认", "合同条款目录"):
        assert section in toc_text
    assert "交付条款" in toc_text and "金额矛盾" in toc_text and "金额是否含税" in toc_text
    toc.get_by_role("button", name="金额矛盾").click()
    expect(row).to_have_class(re.compile(r"owned-flash"))
    impact_card = page.locator("#cap-impact")
    toc.get_by_role("button", name="对您的影响（观点）").click()
    expect(impact_card).to_have_class(re.compile(r"owned-flash"))
    # 侧栏 sticky：滚动右栏时左栏钉住（getComputedStyle 实测，不查样式表源码）
    assert page.evaluate(
        "() => getComputedStyle(document.querySelector('.owned-sidebar')).position") == "sticky"
    # 二轮反馈：条目卡片化（独立边框圆角）+ 点击持久亮显（一次只亮一条）
    assert page.evaluate(
        "() => getComputedStyle(document.querySelector('#cap-impact .owned-cap-row')).borderRadius") != "0px"
    row.locator("strong").click()
    expect(row).to_have_class(re.compile(r"owned-cap-active"))
    impact_row = page.locator('[data-finding-anchor="ko1"]')
    impact_row.locator("strong").click()
    expect(impact_row).to_have_class(re.compile(r"owned-cap-active"))
    assert "owned-cap-active" not in (row.get_attribute("class") or ""), "亮显应随新点击移走"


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


# ---------------------------------------------------------------------------
# 第二批能力写口（owned-full-capability）：AI 发现人工决定 / 追问 / 修改建议
# 接口权威：app/api/routes_local_owned_reviews.py；交互与文案移植共享版 app.js。
# ---------------------------------------------------------------------------
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_STAMP = 1700000000
_ITEMS = [
    {"id": "rule-1", "name": "付款条款", "status": "需关注", "note": "注意付款期限",
     "quote": "甲方应按约定支付货款"},
    {"id": "rule-2", "name": "交付条款", "status": "通过", "note": "已约定", "quote": "乙方应按期交付设备"},
    {"id": "rule-3", "name": "保证金条款", "status": "未找到", "note": "", "quote": ""},
]
_CLAUSE_INDEX = {"clauses": [{"id": "cl-1", "heading": "第一条", "start": 0, "end": 11, "chars": 11},
                             {"id": "cl-2", "heading": "第二条", "start": 12, "end": 25, "chars": 13}]}
_EVIDENCE = {"evidence_id": None, "verification": None, "parse_source": None, "quote": None,
             "snippets": [{"start": 0, "end": 11, "text": "甲方应按约定支付货款。"}],
             "ambiguous": False, "clause": {"id": "cl-1", "heading": "第一条"}, "document_version": "dv-1"}
_ANSWER = {"风险等级": "中", "这条在查啥": "付款期限有没有写清楚", "原文在哪": "甲方应按约定支付货款",
            "问题是啥": "只写了按约定支付，没有写明具体的付款期限",
            "建议怎么改": "补充约定付款日期或付款节点", "改写稿": "甲方应于验收后七日内支付货款。",
            "还想问": "是否以验收合格作为付款前提\n是否需要约定逾期利息"}
_UNCONFIRMED_ASK = "追问结果未确认（处理超时），请稍后在对话记录中查看"


def _finding(key, **overrides):
    finding = {"finding_key": key, "source_type": "observ", "fact_type": True, "dimension": "consistency",
               "title": "观察标题", "comment": "观察说明", "quote": _ITEMS[0]["quote"], "clause_id": None,
               "evidence": None, "status": "pending", "check_state": None, "question_id": None,
               "rule_link": None, "rule_item_id": None, "materialized": False, "item_id": None}
    finding.update(overrides)
    return finding


_FINDING_FACT = _finding("k1", title="付款周期缺失", comment="未约定付款期限",
                         rule_link="付款条款", rule_item_id="rule-1")
_FINDING_OPINION = _finding("k2", fact_type=False, dimension="impact", title="违约金上限",
                            comment="未见上限约定", quote="", status="viewed", anchor_verified=True)
_FINDING_WITHDRAWN = _finding("k3", fact_type=False, dimension="impact", title="影响类观点丙",
                              comment="观点已提异议", quote="", status="disputed",
                              materialized=True, item_id="ai-x", anchor_verified=True)


def _detail(filename, findings=None, items=None):
    return {"filename": filename, "status": "done", "stage": "done", "precheck": {"performed": True},
            "stance_declaration": "", "clause_index": _CLAUSE_INDEX,
            "items": (items if items is not None else [dict(item) for item in _ITEMS]),
            "ai": {"findings": findings if findings is not None else [], "findings_state": None}}


def _turn(no, state, question, **extra):
    turn = {"turn_no": no, "request_id": f"req-{no}", "item_id": "rule-1", "item_name": "付款条款",
            "state": state, "question": question, "answer": None, "raw_text": None, "error": None,
            "quote_verified": None, "source": None, "created_at": _STAMP + no}
    turn.update(extra)
    return turn


_TURNS = [
    _turn(1, "success", "<img src=x onerror=alert(1)>这句没过核验", quote_verified=False,
          answer={"原文在哪": "模型编的一句", "问题是啥": "仍然给出影响说明", "建议怎么改": "",
                  "改写稿": "不该出现的改写稿"}),
    _turn(2, "failed", "这条为什么没答上来？", error="处理失败，请重试"),
    _turn(3, "success", "付款期限是怎么约定的？", quote_verified=True, answer=_ANSWER),
]
_VERSIONS = [{"stance": "稳妥", "text": "甲方应于验收后七日内支付货款", "note": "保守口径"},
             {"stance": "平衡", "text": "甲方应于验收后五日内支付货款", "note": "折中口径"},
             {"stance": "进取", "text": "甲方应于验收后三日内支付货款", "note": "激进口径"}]


def _draft(draft_id, **overrides):
    draft = {"draft_id": draft_id, "created_at": _STAMP, "status": "ok", "document_version": "dv-1",
             "version_changed": False, "is_selected": False, "selected_stance": None, "versions": _VERSIONS,
             "rationale": "按验收节点给付款期设三档", "assumptions": ["假设定金给付方为乙方"],
             "declaration": "以上为起草辅助，不构成法律意见。"}
    draft.update(overrides)
    return draft


def _state(item_id="rule-1", **overrides):
    state = {"status": "ok", "item_id": item_id, "document_version": "dv-1", "drafts": [],
             "selected": None, "impact": None, "requests": {},
             "remaining": {"revision": 0, "impact": 0}}
    state.update(overrides)
    return state


_SELECTED = {"draft_id": "d1", "stance": "平衡", "document_version": "dv-1", "version_changed": False}
_IMPACT_OK = {"bound": {"draft_id": "d1", "stance": "平衡", "document_version": "dv-1"}, "state": "ok",
              "created_at": _STAMP, "version_changed": False,
              "findings": [{"index": 0, "note": "付款期提前与违约条款衔接"}],
              "excerpts": [{"excerpt": "乙方违约时应承担违约责任。", "clause_id": "cl-2", "excerpt_truncated": True}],
              "covered": True, "hidden_findings": 1, "hidden_indexes": [1], "stale": False,
              "notice": "以下为一致性定位说明，不构成法律意见。"}
_IMPACT_UNCOVERED = {"bound": {"draft_id": "d1", "stance": "平衡", "document_version": "dv-1"},
                     "state": "uncovered", "created_at": _STAMP, "version_changed": False,
                     "uncovered_reason": "无法可靠定位被修改条款的完整范围", "uncovered_code": "missing_source"}


class _InteractionApi:
    """/api/local-accounts/** 内存态桩：详情、对话记录、修改建议聚合状态可被用例改写；
    写请求按（方法, 路径, CSRF, 请求体）记账并按 ``replies`` 预设应答（dict 或
    callable(body) -> dict | (status, dict)）；``hold`` 命中的请求扣住不应答
    （迟到响应场景），由用例稍后对 ``held`` 里的 route 放行。"""

    def __init__(self, details):
        self.details = details        # 合同 id → 详情体
        self.threads = {}             # 合同 id → turns
        self.revision = {}            # (合同 id, 检查项 id) → 聚合状态体
        self.calls = []               # [(方法, 路径, csrf, 请求体)]（仅写请求）
        self.gets = []                # [路径]（仅读请求）
        self.replies = {}             # 写路径尾段（如 "ask"）→ dict | callable
        self.hold = lambda method, path: False
        self.held = []

    def __call__(self, route):
        request = route.request
        path = request.url.split("/api/local-accounts", 1)[1]
        base, _, query = path.partition("?")
        if self.hold(request.method, base):
            self.held.append(route)
            return
        status, body = 200, {}
        if base == "/session":
            body = {"csrf_token": "test-token", "user": _USER}
        elif base == "/contracts":
            body = {"reviews": [{"id": key, "filename": value.get("filename", key), "status": "done"}
                                for key, value in self.details.items()]}
        elif base.startswith("/contracts/"):
            rest = base.split("/contracts/", 1)[1]
            rid, _, tail = rest.partition("/")
            if request.method != "GET":
                body = request.post_data_json if request.post_data else None
                self.calls.append((request.method, base, request.headers.get("x-csrf-token"), body))
                reply = self.replies.get(tail, {})
                if callable(reply):
                    reply = reply(body)
                if isinstance(reply, tuple):
                    status, body = reply
                else:
                    body = reply
            else:
                self.gets.append(tail)
                if tail == "":
                    body = self.details.get(rid, {})
                elif tail == "ask/thread":
                    body = {"turns": self.threads.get(rid, [])}
                elif tail == "revision":
                    item_id = dict(part.split("=", 1) for part in query.split("&") if part).get("item_id", "")
                    body = self.revision.get((rid, item_id), _state(item_id))
                elif tail == "evidence/context":
                    body = _EVIDENCE
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps(body, ensure_ascii=False))

    def posts(self, tail):
        """某写路径尾段（如 "ask" / "revision/select"）的全部请求体，按先后顺序。"""
        return [body for _method, path, _csrf, body in self.calls if path.endswith("/" + tail)]

    def reads(self, tail):
        """某读路径尾段被请求的次数。"""
        return self.gets.count(tail)


def _interaction_workspace(page, base, api):
    """挂内存态账户桩 + 固定分类；返回「打开某份合同」函数。"""
    page.route("**/api/local-accounts/**", api)
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({"categories": [
            {"id": "procurement", "label": "采购合同",
             "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}}]},
            ensure_ascii=False)))
    page.goto(base + "/static/owned_workspace.html", wait_until="domcontentloaded")
    page.reload(wait_until="domcontentloaded")
    page.locator(".owned-history-item").first.wait_for(timeout=15000)

    def open(rid="r1", settle=True):
        page.locator(f'.owned-history-item[data-review-id="{rid}"]').click()
        page.locator("#detail-status").get_by_text("审查已完成").wait_for(timeout=15000)
        if settle:  # 有请求被扣住时 networkidle 永远到不了：迟到场景传 settle=False
            page.wait_for_load_state("networkidle")

    return open


def _release(page, held, body, url_part):
    """放行被扣住的请求：等浏览器收到该应答（expect_response）后再让事件循环跑一轮，
    此刻页面的迟到响应守卫必已执行完毕，断言才有意义。"""
    with page.expect_response(lambda response: url_part in response.url):
        for route in held:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body, ensure_ascii=False))
    page.wait_for_timeout(300)


def _item_card(page, item_id="rule-1"):
    return page.locator(f'#items .owned-item[data-item-id="{item_id}"]')


def _finding_row(page, title):
    return page.locator("#capabilities .owned-cap-row").filter(has_text=title)


def _wait_held(page, api, count=1):
    """确定性同步点：等到桩确实扣住了 count 个请求（不靠固定 sleep 猜时序）。"""
    deadline = time.time() + 5
    while len(api.held) < count and time.time() < deadline:
        page.wait_for_timeout(50)
    assert len(api.held) >= count, f"桩未扣住请求（held={len(api.held)}），迟到场景不成立"


def test_ai_finding_decisions_submit_status_and_refresh_cards(desktop_page, base_url):  # noqa: F811
    """AI 发现的人工决定走已有写口（带 CSRF）：确认 → 物化条目进清单；异议 → 撤回；
    恢复 → 复活。提交后重拉详情，徽标/按钮/物化说明以服务端为准；服务端拒绝原因原样呈现。"""
    page = desktop_page
    findings = [dict(_FINDING_FACT), dict(_FINDING_OPINION), dict(_FINDING_WITHDRAWN)]
    detail = _detail("决定合同", findings)
    api = _InteractionApi({"r1": detail})
    materialized = {"id": "ai-k1", "name": "【AI 发现】付款周期缺失", "status": "需关注",
                    "note": "未约定付款期限", "quote": _ITEMS[0]["quote"], "tag_source": "ai_finding"}

    def set_status(body):
        finding = next((f for f in detail["ai"]["findings"] if f["finding_key"] == body["finding_key"]), None)
        if finding is not None and body["status"] == "confirmed" and not finding["fact_type"]:
            return {"ok": False, "error": "该发现无原文引句与坐标，不能作为清单条目（无原文依据）"}
        if finding is None:
            return {"ok": False, "error": "finding_not_found"}
        finding["status"] = body["status"]
        if finding["fact_type"] and body["status"] == "confirmed" and not finding["materialized"]:
            finding.update(materialized=True, item_id=materialized["id"])
            detail["items"].append(dict(materialized))
        return {"ok": True, "finding_status": body["status"]}

    api.replies["ai-finding/status"] = set_status
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    fact = _finding_row(page, "付款周期缺失")
    expect(fact.locator(".owned-badge")).to_have_text("待你确认")
    for label in ("确认无误", "有异议"):
        expect(fact.get_by_role("button", name=label)).to_be_visible()
    assert fact.get_by_role("button", name="讨论这个观点").count() == 0   # 事实类：入口是确认
    assert "以下发现带原文锚点，仅供参考" in page.locator("#capabilities .owned-cap-card").filter(has_text="AI 发现").inner_text()

    fact.get_by_role("button", name="确认无误").click()
    expect(fact.locator(".owned-badge")).to_have_text("已确认")
    expect(fact.get_by_role("button", name="有异议（撤回）")).to_be_visible()
    expect(fact.get_by_text("已列入上方清单，可生成修改建议、可追问")).to_be_visible()
    materialized_card = _item_card(page, "ai-k1")
    expect(materialized_card).to_contain_text("需关注")
    expect(materialized_card.get_by_role("button", name="问清楚一点")).to_be_visible()   # 物化后可追问
    fact.get_by_role("button", name="清单中的这条 ↗").click()
    assert page.locator('#items .owned-item[data-item-id="ai-k1"].owned-flash').count() == 1
    sent = api.posts("ai-finding/status")
    assert sent == [{"finding_key": "k1", "status": "confirmed"}]
    assert [csrf for _m, path, csrf, _b in api.calls if path.endswith("/ai-finding/status")] == ["test-token"]

    fact.get_by_role("button", name="有异议（撤回）").click()
    expect(fact.locator(".owned-badge")).to_have_text("已提异议")
    expect(fact.get_by_role("button", name="恢复确认")).to_be_visible()
    expect(fact.get_by_text("已从清单撤回（可恢复确认）")).to_be_visible()
    fact.get_by_role("button", name="恢复确认").click()
    expect(fact.locator(".owned-badge")).to_have_text("已确认")
    assert [body["status"] for body in api.posts("ai-finding/status")] == ["confirmed", "disputed", "confirmed"]

    # 观点类：讨论 / 确认并生成修改建议（直达）/ 有异议；恢复走「已阅」
    opinion = _finding_row(page, "违约金上限")
    for label in ("讨论这个观点", "确认并生成修改建议", "有异议"):
        expect(opinion.get_by_role("button", name=label)).to_be_visible()
    opinion.get_by_role("button", name="讨论这个观点").click()
    discuss = opinion.locator("[data-role='ask-panel']")
    expect(discuss).to_be_visible()
    expect(discuss).to_contain_text("这个疑点还没有对话记录。")
    assert "违约金上限" in discuss.locator("textarea").get_attribute("aria-label")
    opinion.get_by_role("button", name="讨论这个观点").click()
    expect(discuss).to_be_hidden()
    opinion.get_by_role("button", name="有异议").click()
    expect(opinion.locator(".owned-badge")).to_have_text("已提异议")
    opinion.get_by_role("button", name="恢复已阅").click()
    expect(opinion.locator(".owned-badge")).to_have_text("已阅")
    assert api.posts("ai-finding/status")[-2:] == [{"finding_key": "k2", "status": "disputed"},
                                                   {"finding_key": "k2", "status": "viewed"}]

    # 服务端拒绝（HTTP 200 + ok:false）：原因原样进顶部提示，按钮恢复可点
    opinion.get_by_role("button", name="确认并生成修改建议").click()
    expect(page.locator("#message")).to_have_text("该发现无原文引句与坐标，不能作为清单条目（无原文依据）")
    expect(opinion.locator(".owned-badge")).to_have_text("已阅")
    expect(opinion.get_by_role("button", name="确认并生成修改建议")).to_be_enabled()
    # 争议撤回中的观点：只给恢复入口
    withdrawn = _finding_row(page, "影响类观点丙")
    assert withdrawn.get_by_role("button").count() == 1
    expect(withdrawn.get_by_role("button", name="恢复确认")).to_be_visible()


def test_ai_finding_late_decision_response_after_switch_is_dropped(desktop_page, base_url):  # noqa: F811
    """迟到响应：确认 AI 发现的写请求未返回时切到另一份合同——放行后不得重渲染当前页面。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("合同甲", [dict(_FINDING_FACT)]),
                           "r2": _detail("合同乙", [dict(_FINDING_OPINION)])})
    api.replies["ai-finding/status"] = {"ok": True, "finding_status": "confirmed"}
    api.hold = lambda method, path: method == "POST" and path.endswith("/ai-finding/status")
    open_ = _interaction_workspace(page, base_url, api)
    open_("r1")
    _finding_row(page, "付款周期缺失").get_by_role("button", name="确认无误").click()
    _wait_held(page, api)
    open_("r2", settle=False)   # 写请求仍被扣着，networkidle 到不了：等确定性信号
    expect(_finding_row(page, "违约金上限")).to_be_visible()
    # 在当前页面上做记号：若迟到的写响应触发了重拉详情，记号会随重渲染消失
    page.evaluate("() => { document.querySelector('#capabilities').dataset.guard = 'on'; }")
    _release(page, api.held, {"ok": True, "finding_status": "confirmed"}, "/ai-finding/status")
    assert "合同乙" in page.locator("#detail-title").inner_text()
    assert page.locator("#capabilities").get_attribute("data-guard") == "on", "迟到的决定响应不得重渲染当前页面"
    assert "付款周期缺失" not in page.locator("#capabilities").inner_text()
    assert page.locator("#message").inner_text() == ""


def test_confirm_suggestion_auto_expands_revision_panel(desktop_page, base_url):  # noqa: F811
    """codex P2（2026-12-21 #186）：「确认并生成修改建议」成功后，pendingAutoPanel
    的消费晚于 poll 的 mountPanels——补挂载旗标必须让修改建议面板真的出现
    （旧码面板不出现，手动开关按钮还会先折叠掉隐形态）。"""
    page = desktop_page
    findings = [dict(_FINDING_OPINION)]
    detail = _detail("直达合同", findings)
    api = _InteractionApi({"r1": detail})
    materialized = {"id": "ai-k2", "name": "【AI 发现】违约金上限", "status": "需关注",
                    "note": "未见上限约定", "quote": "唯一句子在此", "tag_source": "ai_finding"}

    def set_status(body):
        finding = findings[0]
        finding["status"] = body["status"]
        if body["status"] == "confirmed" and not finding.get("materialized"):
            finding.update(materialized=True, item_id=materialized["id"])
            detail["items"].append(dict(materialized))
        return {"ok": True, "finding_status": body["status"]}

    api.replies["ai-finding/status"] = set_status
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    opinion = _finding_row(page, "违约金上限")
    opinion.get_by_role("button", name="确认并生成修改建议").click()
    card = _item_card(page, "ai-k2")
    expect(card).to_contain_text("需关注")
    expect(card.locator("[data-role='rev-panel']")).to_be_visible(), "确认后修改建议面板必须自动出现"


def test_archive_late_response_after_switch_does_not_touch_new_review(desktop_page, base_url):  # noqa: F811
    """codex P2（2026-12-21 #186）：归档在途切合同——A 的迟到归档结果不得
    写到 B 的管理条（旧码用可变 currentReview，B 会误显示「取消归档」，
    下一次点击误发恢复请求）；迟到提示也不落当前页。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("合同甲", [dict(_FINDING_FACT)]),
                           "r2": _detail("合同乙", [dict(_FINDING_OPINION)])})
    api.replies["archive"] = {"ok": True, "archived": True}
    api.hold = lambda method, path: method == "POST" and path.endswith("/archive")
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    expect(page.locator("#btn-archive")).to_have_text("归档")
    page.click("#btn-archive")
    _wait_held(page, api)
    open_("r2", settle=False)
    expect(_finding_row(page, "违约金上限")).to_be_visible()
    _release(page, api.held, {"ok": True, "archived": True}, "/archive")
    assert "合同乙" in page.locator("#detail-title").inner_text()
    expect(page.locator("#btn-archive")).to_have_text("归档")
    assert page.locator("#message").inner_text() == ""


def test_ask_history_renders_and_each_send_uses_a_fresh_request_id(desktop_page, base_url):  # noqa: F811
    """追问：刷新后对话记录恢复（有历史的检查项自动展开）；四段式回答如实呈现（未核验
    摘要隐藏、改写稿只在核验通过时出现）；每次用户主动发送带新的 request_id 与 CSRF。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("追问合同")})
    api.threads["r1"] = [dict(turn) for turn in _TURNS]

    def answer(body):
        api.threads["r1"].append(_turn(len(api.threads["r1"]) + 1, "success", body["question"],
                                       quote_verified=True, answer=_ANSWER))
        return {"ok": True, "status": "completed", "turn_no": len(api.threads["r1"]), "answer": _ANSWER}

    api.replies["ask"] = answer
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    panel = _item_card(page).locator("[data-role='ask-panel']")
    expect(panel).to_be_visible()
    expect(panel.locator("[data-role='thread-head']")).to_have_text("历史对话（3轮）")
    text = panel.inner_text()
    for expected in ("关于：付款条款", "付款期限是怎么约定的？", "原文依据", "甲方应按约定支付货款",
                     "实际影响", "只写了按约定支付，没有写明具体的付款期限", "建议改法",
                     "补充约定付款日期或付款节点", "建议改写稿", "甲方应于验收后七日内支付货款。",
                     "复制前先对照原文核一遍（确认意思没跑偏）", "未定位到原文",
                     "（模型摘句未通过原文核验，已隐藏）", "这次没有答上来（处理失败，请重试）",
                     "不知道问什么？可以试试：", "是否以验收合格作为付款前提", "<img src=x onerror=alert(1)>"):
        assert expected in text, f"对话记录缺少：{expected}"
    for forbidden in ("模型编的一句", "不该出现的改写稿"):   # 未核验摘句/改写稿不得出现
        assert forbidden not in text
    assert panel.get_by_role("button", name="复制改写稿").count() == 1
    assert page.locator("#items img").count() == 0
    # 「通过」条目无任何入口；「未找到」条目有且只有「补充参考」入口（补写接线后
    # 新增；追问入口仍不给——须先补写出草稿），「问清楚一点」不存在
    assert _item_card(page, "rule-2").get_by_role("button").count() == 0
    rule3_buttons = _item_card(page, "rule-3").get_by_role("button")
    assert rule3_buttons.count() == 1
    assert rule3_buttons.first.get_attribute("data-panel-role") == "rem"
    assert _item_card(page, "rule-3").get_by_role("button", name="问清楚一点").count() == 0
    assert api.reads("ask/thread") == 1 and api.reads("revision") == 1
    # 建议问题点一下回填输入框；空问题不发请求
    panel.get_by_role("button", name="是否以验收合格作为付款前提").click()
    field = panel.locator("textarea")
    assert field.input_value() == "是否以验收合格作为付款前提"
    field.fill("")
    panel.get_by_role("button", name="发送").click()
    expect(panel.locator("[data-role='ask-status']")).to_have_text("请输入问题。")
    assert len(api.posts("ask")) == 0
    # 第一次发送：request_id 为 UUID，请求体字段与接口一致
    field.fill("违约金风险大吗？")
    panel.get_by_role("button", name="发送").click()
    expect(panel.locator("[data-role='thread-head']")).to_have_text("历史对话（4轮）")
    first = api.posts("ask")[0]
    assert first == {"item_id": "rule-1", "question": "违约金风险大吗？", "request_id": first["request_id"]}
    assert _UUID.match(first["request_id"]), "request_id 必须是每次用户主动发起生成的 UUID"
    assert [csrf for _m, path, csrf, _b in api.calls if path.endswith("/ask")] == ["test-token"]
    # 第二次主动发送：新编号（不复用上一次的）
    field.fill("交付时间怎么约定？")
    panel.get_by_role("button", name="发送").click()
    expect(panel.locator("[data-role='thread-head']")).to_have_text("历史对话（5轮）")
    second = api.posts("ask")[1]
    assert second["question"] == "交付时间怎么约定？" and second["request_id"] != first["request_id"]
    expect(field).to_be_enabled()
    expect(panel.get_by_role("button", name="是否需要约定逾期利息")).to_be_visible()


def test_ask_unconfirmed_result_offers_only_refresh_lookback(desktop_page, base_url):  # noqa: F811
    """「追问结果未确认」（含未落档）：错误文案原样呈现，只给「刷新回看」（纯读），
    不给会再次发送的重试按钮，输入框清空（问题已留在对话记录里）。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("未确认合同")})
    unresolved = "追问结果未落档（会话失效或记录已变化），请稍后查看对话记录"
    planned = [
        {"ok": True, "status": "failed", "turn_no": 1, "error": _UNCONFIRMED_ASK},
        {"ok": False, "unresolved": True, "turn_no": 2, "error": unresolved},
    ]

    def reply(body):
        data = planned.pop(0)
        api.threads.setdefault("r1", []).append(
            _turn(data["turn_no"], "failed", body["question"], error=data["error"]))
        return data

    api.replies["ask"] = reply
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    _item_card(page).get_by_role("button", name="问清楚一点").click()
    panel = _item_card(page).locator("[data-role='ask-panel']")
    status, field = panel.locator("[data-role='ask-status']"), panel.locator("textarea")
    resend = re.compile("重试|重新发送|再试")
    for question, error in (("付款期限是多久？", _UNCONFIRMED_ASK), ("那验收之后呢？", unresolved)):
        field.fill(question)
        panel.get_by_role("button", name="发送").click()
        expect(status).to_contain_text(error)
        expect(status.get_by_role("button", name="刷新回看")).to_be_visible()
        expect(field).to_have_value("")
        assert panel.get_by_role("button", name=resend).count() == 0, "结果未确认时不得出现会再次发送的按钮"
        expect(panel.locator("[data-role='thread']")).to_contain_text(f"这次没有答上来（{error}）")
        reads_before = api.reads("ask/thread")
        with page.expect_response(lambda response: "/ask/thread" in response.url):
            status.get_by_role("button", name="刷新回看").click()
        expect(status).to_be_hidden()
        assert api.reads("ask/thread") == reads_before + 1
    assert len(api.posts("ask")) == 2   # 「刷新回看」零发送
    # 结构化标记优先于文案：服务端带 unconfirmed=true 即按未确认处理，
    # 就算文案将来换了措辞也不靠匹配（后端 588e0c2 后已结构化落档）
    api.replies["ask"] = {"ok": True, "status": "failed", "turn_no": 4,
                          "error": "这次没有得出结果", "unconfirmed": True,
                          "outcome": "unconfirmed"}
    api.threads.setdefault("r1", []).append(
        _turn(4, "failed", "再换一种问法", error="这次没有得出结果"))
    field.fill("再换一种问法")
    panel.get_by_role("button", name="发送").click()
    expect(status).to_contain_text("这次没有得出结果")
    expect(status.get_by_role("button", name="刷新回看")).to_be_visible()
    expect(field).to_have_value("")
    assert panel.get_by_role("button", name=resend).count() == 0
    # 确定失败（处理失败，请重试）不属于未确认：原因原样呈现，输入保留供用户自行决定
    api.replies["ask"] = {"ok": True, "status": "failed", "turn_no": 3, "error": "处理失败，请重试"}
    field.fill("换个问法再问一次？")
    panel.get_by_role("button", name="发送").click()
    expect(status).to_have_text("处理失败，请重试")
    expect(field).to_have_value("换个问法再问一次？")
    assert status.get_by_role("button").count() == 0


def test_ask_late_send_response_after_switching_review_touches_nothing(desktop_page, base_url):  # noqa: F811
    """迟到响应：追问已发出、未返回时切到另一份合同——放行后回答不得出现在当前页面。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("合同甲"), "r2": _detail("合同乙")})
    late = {"ok": True, "status": "completed", "turn_no": 1,
            "answer": {**_ANSWER, "问题是啥": "迟到的回答不得出现"}}
    api.replies["ask"] = late
    api.hold = lambda method, path: method == "POST" and path.endswith("/ask")
    open_ = _interaction_workspace(page, base_url, api)
    open_("r1")
    _item_card(page).get_by_role("button", name="问清楚一点").click()
    _item_card(page).locator("[data-role='ask-panel'] textarea").fill("付款期限是多久？")
    _item_card(page).locator("[data-role='ask-panel']").get_by_role("button", name="发送").click()
    _wait_held(page, api)
    open_("r2", settle=False)   # 追问请求仍被扣着：等确定性信号，不等 networkidle
    expect(_item_card(page).get_by_role("button", name="问清楚一点")).to_be_visible()
    _item_card(page).get_by_role("button", name="问清楚一点").click()
    other = _item_card(page).locator("[data-role='ask-panel']")
    expect(other).to_contain_text("这个疑点还没有对话记录。")
    page.evaluate("() => { document.querySelector('#items').dataset.guard = 'on'; }")
    _release(page, api.held, late, "/ask")
    assert "合同乙" in page.locator("#detail-title").inner_text()
    assert page.locator("#items").get_attribute("data-guard") == "on"
    assert "迟到的回答不得出现" not in page.content()
    expect(other).to_contain_text("这个疑点还没有对话记录。")
    assert other.locator("textarea").input_value() == ""   # 上一份合同的输入不串过来
    assert page.locator("#message").inner_text() == ""


def test_ask_late_responses_after_logout_touch_nothing(desktop_page, base_url):  # noqa: F811
    """迟到响应（退出登录）：其他标签页退出 → 本页清场；此后放行的追问应答与对话记录
    都不得回填页面、不得落提示（照 test_late_body_after_logout_downloads_nothing 的口径）。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("合同甲")})
    late = {"ok": True, "status": "completed", "turn_no": 1,
            "answer": {**_ANSWER, "问题是啥": "退出后的迟到回答不得出现"}}
    api.replies["ask"] = late
    api.hold = lambda method, path: method == "POST" and path.endswith("/ask")
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    _item_card(page).get_by_role("button", name="问清楚一点").click()
    _item_card(page).locator("[data-role='ask-panel'] textarea").fill("付款期限是多久？")
    _item_card(page).locator("[data-role='ask-panel']").get_by_role("button", name="发送").click()
    _wait_held(page, api)
    page.evaluate("() => { const ch = new BroadcastChannel('agent-t-account-session'); ch.postMessage('changed'); ch.close(); }")
    page.locator("#login").wait_for(state="visible", timeout=10000)
    _release(page, api.held, late, "/ask")
    assert "退出后的迟到回答不得出现" not in page.content()
    assert page.locator("#items").inner_text() == "" and page.locator("#capabilities").inner_text() == ""
    assert page.locator("#workspace").is_hidden()
    assert "追问" not in page.locator("#message").inner_text()


_VERSION_NOTE = "历史记录（版别不一致）：基于较早版本的合同正文，仅供历史参考，不冒充当前版别的结论。"
_STALE_NOTE = "该结果对应您此前选定的版本，已过期。建议对新选定版本重新检查。"
_RESEND = re.compile("重试|重新发送")


def _rev_panel(page, item_id="rule-1"):
    return _item_card(page, item_id).locator("[data-role='rev-panel']")


def test_revision_restores_drafts_selection_and_impact_after_reopen(desktop_page, base_url):  # noqa: F811
    """刷新恢复：GET /revision 的聚合状态（草案/选定/影响分析/请求账本/额度）重新打开后
    全量恢复，有记录的检查项自动展开；版别不一致、此前选定的结果、未覆盖、降级、
    请求未确认/处理中都如实标出，不冒充当前版别的结论。"""
    page = desktop_page
    details = {f"r{i}": _detail(f"恢复合同{i}") for i in range(1, 10)}
    api = _InteractionApi(details)
    api.revision.update({
        ("r1", "rule-1"): _state(
            drafts=[_draft("d2", created_at=_STAMP + 10, status="degraded", versions=[], rationale="",
                           assumptions=[], declaration=""),
                    _draft("d1", is_selected=True, selected_stance="平衡")],
            selected=_SELECTED, impact=_IMPACT_OK, remaining={"revision": 2, "impact": 1},
            requests={"revision": {"request_id": "rq1", "outcome": "success"}}),
        ("r2", "rule-1"): _state(
            drafts=[_draft("d1", version_changed=True)], selected={**_SELECTED, "version_changed": True},
            impact={**_IMPACT_UNCOVERED, "version_changed": True}),
        ("r3", "rule-1"): _state(
            requests={"revision": {"request_id": "rt1", "outcome": "unknown"}},
            remaining={"revision": 1, "impact": 0}),
        ("r4", "rule-1"): _state(
            drafts=[_draft("d1", is_selected=True, selected_stance="平衡")], selected=_SELECTED,
            impact={"bound": _IMPACT_OK["bound"], "state": "degraded", "created_at": _STAMP,
                    "version_changed": False, "reason": "llm_error"},
            remaining={"revision": 0, "impact": 2}),
        ("r5", "rule-1"): _state(
            drafts=[_draft("d1", is_selected=True, selected_stance="平衡")], selected=_SELECTED,
            impact={"bound": {"draft_id": "d-old", "stance": "稳妥", "document_version": "dv-1"},
                    "state": "ok", "created_at": _STAMP, "version_changed": False,
                    "findings": [], "excerpts": []},
            requests={"impact": {"request_id": "im9", "outcome": "pending"}},
            remaining={"revision": 0, "impact": 1}),
        ("r6", "rule-1"): _state(remaining={"revision": 3, "impact": 3}),
        ("r7", "rule-1"): _state(enabled={"revision": False, "impact": False}),
        ("r8", "rule-1"): _state(enabled={"revision": True, "impact": True}),
        ("r9", "rule-1"): _state(
            drafts=[_draft("d1", is_selected=True, selected_stance="平衡")], selected=_SELECTED,
            enabled={"revision": True, "impact": False}, remaining={"revision": 1, "impact": 0}),
    })
    open_ = _interaction_workspace(page, base_url, api)

    # r1：草案三版 + 选定 + 影响分析 + 降级批次，全部恢复
    open_()
    panel = _rev_panel(page)
    expect(panel).to_be_visible()
    text = panel.inner_text()
    for expected in ("✎ AI 修改建议", "最新生成 · ", "此前生成 · ", "● 您已从这批选定",
                     "方案一 · 稳妥", "方案二 · 平衡（已选定）", "方案三 · 进取", "适用：保守口径",
                     "三版共同理由：按验收节点给付款期设三档", "事实假设：", "· 假设定金给付方为乙方",
                     "以上为起草辅助，不构成法律意见。", "☑ 您选定的版本", "已选定：平衡版",
                     "选定只代表您的选择，不会自动修改合同，也不代表重新审查通过。",
                     "⛓ 改动会影响其他条款吗", "▸ 第 1 条", "（本条款过长已按段摘录，非完整条款原文）",
                     "摘录：乙方违约时应承担违约责任。", "说明：付款期提前与违约条款衔接",
                     "本条款过长：相关内容已按段送审并摘录，摘录非完整条款原文。",
                     "有 1 条说明未通过安全检查，已如实隐藏。",
                     "牵连分析结果不完整（1 条说明未通过安全检查）。",
                     "以下为一致性定位说明，不构成法律意见。",
                     "修改建议这次没有生成成功，已为您记录在案。",
                     "再试一次将消耗一次可用次数（剩 2 次）"):
        assert expected in text, f"修改建议面板缺少：{expected}"
    assert text.count("导出的报告会包含您选定的方案") == 2
    assert panel.get_by_role("button", name="选定这一版").count() == 2      # 方案一/方案三
    assert panel.get_by_role("button", name="已选定").count() == 1         # 方案二
    assert panel.get_by_role("button", name="检查其他条款").count() == 0    # 当前选定的分析已在
    assert "本合同还可生成" not in text
    # 牵连摘录「查看原文」走已有原文定位弹窗
    panel.get_by_role("button", name="查看原文").click()
    page.locator("#evidence-dialog").wait_for(state="visible")
    expect(page.locator("#evidence-context")).to_contain_text("甲方应按约定支付货款。")
    page.locator("#evidence-close").click()

    # r2：正文已换版——草案/选定/分析全部标「版别不一致」，不冒充当前版别
    open_("r2")
    text = _rev_panel(page).inner_text()
    assert text.count(_VERSION_NOTE) >= 3
    assert "这份合同缺少可对照的完整内容，暂时无法检查其他条款。" in text
    assert "无法可靠定位被修改条款的完整范围" in text
    assert "本合同的生成次数已用完或未开启。" in text
    assert _rev_panel(page).get_by_role("button", name="生成修改建议").count() == 0

    # r3：上次生成结果未确认（请求账本 unknown，无草案）——如实说明；账本是终态，不诱导刷新
    open_("r3")
    expect(_rev_panel(page)).to_be_hidden()
    _item_card(page).get_by_role("button", name="AI 修改建议").click()
    panel = _rev_panel(page)
    expect(panel).to_contain_text("上次生成结果未确认（处理超时），请在历史记录中查看状态")
    assert panel.get_by_role("button", name="刷新回看").count() == 0
    assert panel.get_by_role("button", name="生成修改建议").count() == 1      # 新的一次由用户另行决定

    # r4：影响分析降级——如实说明 + 再试一次讲清消耗
    open_("r4")
    panel = _rev_panel(page)
    expect(panel).to_contain_text("这次检查没有完成，已为您记录在案。")
    expect(panel).to_contain_text("再试一次将消耗一次可用次数（剩 2 次）")

    # r5：分析对应此前选定的版本 + 上次分析仍在处理——明示过期，不给会再次触发的按钮
    open_("r5")
    panel = _rev_panel(page)
    expect(panel).to_contain_text(_STALE_NOTE)
    expect(panel).to_contain_text("上次请求仍在处理中，请稍后刷新回看")
    assert panel.get_by_role("button", name="检查其他条款").count() == 0
    assert panel.get_by_role("button", name=_RESEND).count() == 0
    reads_before = api.reads("revision")
    with page.expect_response(lambda response: "/revision?" in response.url):
        panel.get_by_role("button", name="刷新回看").click()
    assert api.reads("revision") == reads_before + 1                  # 刷新回看是纯读
    assert api.calls == []                                             # 整段零写请求

    # r6：没有任何记录——默认折叠；展开后是生成入口 + 两张卡的前置说明
    open_("r6")
    expect(_rev_panel(page)).to_be_hidden()
    _item_card(page).get_by_role("button", name="AI 修改建议").click()
    panel = _rev_panel(page)
    expect(panel.get_by_role("button", name="生成修改建议")).to_be_visible()
    expect(panel).to_contain_text("本合同还可生成 3 次")
    expect(panel).to_contain_text("还没有选定。请从上方三版中选定一版。")
    expect(panel).to_contain_text("请先在上方选定一版，再检查其他条款。")
    assert panel.get_by_role("button", name="检查其他条款").is_disabled()

    # r7：额度 0 且未开启——如实说「未开启」，不给生成入口
    #（未选定时影响分析卡只提示先选定，检查次数文案不出现在该状态）
    open_("r7")
    _item_card(page).get_by_role("button", name="AI 修改建议").click()
    panel = _rev_panel(page)
    expect(panel).to_contain_text("本合同的生成次数未开启。")
    assert panel.get_by_role("button", name="生成修改建议").count() == 0

    # r8：额度 0 但已开启——如实说「已用完」
    open_("r8")
    _item_card(page).get_by_role("button", name="AI 修改建议").click()
    panel = _rev_panel(page)
    expect(panel).to_contain_text("本合同的生成次数已用完。")

    # r9：已选定但影响分析未开启——可点按钮不出现，如实说明（未开启≠已用完）。
    # 有记录的检查项打开时面板已自动展开，直接断言面板内容
    open_("r9")
    panel = _rev_panel(page)
    expect(panel).to_contain_text("检查次数未开启，请联系管理员")
    assert panel.get_by_role("button", name="检查其他条款").count() == 0
    # 展开按钮的显示状态与面板实际状态一致（打开时已自动展开 → 显示「已展开」）
    expect(_item_card(page).get_by_role("button", name="AI 修改建议")).to_have_attribute(
        "aria-expanded", "true")


def test_revision_select_and_impact_are_separate_user_actions(desktop_page, base_url):  # noqa: F811
    """选定 ≠ 分析：选定落选定行（不带 request_id）；分析必须等用户另点「检查其他条款」
    才发 POST /impact（带选定 draft_id 与新的 request_id）。生成同理逐次新编号。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("两步合同"), "r2": _detail("生成合同")})
    store = {
        ("r1", "rule-1"): _state(drafts=[_draft("d1")], remaining={"revision": 1, "impact": 3}),
        ("r2", "rule-1"): _state(remaining={"revision": 1, "impact": 0}),
    }
    api.revision = store

    def select(body):
        store[("r1", "rule-1")]["selected"] = {"draft_id": body["draft_id"], "stance": body["stance"],
                                               "document_version": "dv-1", "version_changed": False}
        return {"status": "selected", "draft_id": body["draft_id"], "stance": body["stance"],
                "document_version": "dv-1"}

    def impact(body):
        current = store[("r1", "rule-1")]
        current["impact"] = {**_IMPACT_UNCOVERED, "uncovered_code": "no_match",
                             "uncovered_reason": "未在合同全文检索到该条款之外可能与草案联动的其他条款",
                             "bound": {**_IMPACT_UNCOVERED["bound"], "stance": current["selected"]["stance"]}}
        current["remaining"] = {"revision": 1, "impact": 2}
        return {"status": "uncovered", "report": {"covered": False, "uncovered_code": "no_match"}}

    def generate(body):
        store[("r2", "rule-1")].update(drafts=[_draft("g1")], remaining={"revision": 0, "impact": 0})
        return {"status": "ok", "draft": {"versions": _VERSIONS}, "draft_id": "g1", "trace_id": "t1",
                "document_version": "dv-1", "version_changed": False, "remaining": 0}

    api.replies.update({"revision/select": select, "impact": impact, "revision": generate})
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    panel = _rev_panel(page)
    expect(panel).to_contain_text("请先在上方选定一版，再检查其他条款。")
    panel.get_by_role("button", name="检查其他条款").evaluate("(button) => button.click()")   # 前置闸：点了也不发
    assert api.calls == []
    versions = panel.locator(".owned-rev-version")
    expect(versions.nth(1)).to_contain_text("方案二 · 平衡")
    versions.nth(1).get_by_role("button", name="选定这一版").click()
    expect(panel).to_contain_text("已选定：平衡版")
    assert api.posts("revision/select") == [{"item_id": "rule-1", "draft_id": "d1", "stance": "平衡"}]
    assert api.posts("impact") == [], "选定不得顺带触发影响分析"
    trigger = panel.get_by_role("button", name="检查其他条款")
    expect(trigger).to_be_enabled()
    expect(panel).to_contain_text("可用次数 3")
    trigger.click()                                                       # 用户另点「分析影响」
    expect(panel).to_contain_text("检查过了：合同其他部分没有检索到与这处改动相关的条款。这不代表没有冲突。")
    expect(panel).to_contain_text("未在合同全文检索到该条款之外可能与草案联动的其他条款")
    first = api.posts("impact")[0]
    assert first == {"item_id": "rule-1", "draft_id": "d1", "request_id": first["request_id"]}
    assert _UUID.match(first["request_id"])
    assert [csrf for _m, path, csrf, _b in api.calls if path.endswith("/impact")] == ["test-token"]
    # 「检查过了、未检索到」的现行结论不提供重检入口；换选定（方案三）后旧结论过期才出现
    assert panel.get_by_role("button", name="检查其他条款").count() == 0
    versions.nth(2).get_by_role("button", name="选定这一版").click()
    expect(panel).to_contain_text(_STALE_NOTE)
    panel.get_by_role("button", name="检查其他条款").click()             # 重新检查 = 又一次用户主动发起
    expect(panel).to_contain_text("检查过了：合同其他部分没有检索到与这处改动相关的条款。这不代表没有冲突。")
    second = api.posts("impact")[1]
    assert second["request_id"] != first["request_id"] and second["draft_id"] == "d1"
    assert len(api.posts("revision/select")) == 2

    # 生成三版：每次用户主动发起带新的 request_id
    open_("r2")
    _item_card(page).get_by_role("button", name="AI 修改建议").click()
    panel = _rev_panel(page)
    panel.get_by_role("button", name="生成修改建议").click()
    expect(panel).to_contain_text("方案一 · 稳妥")
    body = api.posts("revision")[0]
    assert body == {"item_id": "rule-1", "request_id": body["request_id"]} and _UUID.match(body["request_id"])
    expect(panel).to_contain_text("本合同的生成次数已用完或未开启。")


def test_revision_non_success_statuses_are_shown_verbatim(desktop_page, base_url):  # noqa: F811
    """生成/分析返回的非成功态（budget_exceeded / degraded / unconfirmed / stale / inflight）
    的 message 原样呈现，不当成功；未确认/在途/过期只给「刷新回看」；selected_changed /
    version_changed 明示「此前选定 / 之前版本」的结果。"""
    page = desktop_page
    report = {"covered": True, "excerpts": [], "findings": [], "notice": ""}
    cases = [
        ("impact", "selected", {"status": "budget_exceeded", "message": "连带影响分析未开启（外发额度未配置）"},
         "连带影响分析未开启（外发额度未配置）", False, False, "error"),
        ("generate", "empty", {"status": "budget_exceeded", "message": "修改建议生成未开启（外发额度未配置）"},
         "修改建议生成未开启（外发额度未配置）", False, False, "error"),
        ("generate", "empty", {"status": "degraded", "reason": "no_llm_key",
                               "message": "修改建议生成未配置模型通道，暂不可用"},
         "修改建议生成未配置模型通道，暂不可用", False, False, "error"),
        ("generate", "empty", {"status": "unconfirmed", "message": "生成结果未确认（处理超时），请在历史记录中查看状态"},
         "生成结果未确认（处理超时），请在历史记录中查看状态", True, True, "error"),
        ("impact", "selected", {"status": "stale", "reason": "selection_or_version_changed",
                                "message": "合同正文或选定版别已变化，请刷新页面后重新发起分析"},
         "合同正文或选定版别已变化，请刷新页面后重新发起分析", True, False, "error"),
        ("impact", "selected", {"status": "inflight", "message": "上次请求仍在处理中，请稍后刷新回看"},
         "上次请求仍在处理中，请稍后刷新回看", True, True, "error"),
        ("impact", "selected", {"status": "ok", "report": report, "trace_id": "t1", "document_version": "dv-1",
                                "selected_changed": True, "version_changed": False, "remaining": 1},
         _STALE_NOTE, False, False, "note"),
        ("impact", "selected", {"status": "ok", "report": report, "trace_id": "t2", "document_version": "dv-1",
                                "selected_changed": False, "version_changed": True, "remaining": 1},
         _VERSION_NOTE, False, False, "note"),
    ]
    for index, (action, shape, reply, expected, refresh_only, ledger_pending, kind) in enumerate(cases):
        selected = shape == "selected"
        state = _state(drafts=[_draft("d1")] if selected else [], selected=_SELECTED if selected else None,
                       remaining={"revision": 1, "impact": 1})
        api = _InteractionApi({"r1": _detail(f"状态合同{index}")})
        api.revision[("r1", "rule-1")] = state
        ledger_kind = "impact" if action == "impact" else "revision"

        def respond(body, reply=reply):
            # 与真实服务端一致：超时记 unknown、同编号在途时账本是 pending
            if ledger_pending:
                state["requests"] = {ledger_kind: {"request_id": body.get("request_id", "x"),
                                                   "outcome": "pending" if reply["status"] == "inflight" else "unknown"}}
            return reply

        api.replies[action if action == "impact" else "revision"] = respond
        page.unroute("**/api/local-accounts/**")
        open_ = _interaction_workspace(page, base_url, api)
        open_()
        if not selected:
            _item_card(page).get_by_role("button", name="AI 修改建议").click()
        panel = _rev_panel(page)
        trigger = "检查其他条款" if action == "impact" else "生成修改建议"
        panel.get_by_role("button", name=trigger).click()
        notice = panel.locator("[data-role='rev-notice']")
        expect(notice).to_contain_text(expected)
        assert notice.evaluate(f"(node) => node.classList.contains('owned-inline-{kind}')"), "成功/失败态样式必须如实"
        assert notice.get_by_role("button", name="刷新回看").count() == (1 if refresh_only else 0)
        assert notice.get_by_role("button", name=_RESEND).count() == 0, "状态行不得出现会再次发送的按钮"
        assert len(api.posts(action if action == "impact" else "revision")) == 1
        written = api.posts("impact" if action == "impact" else "revision")[0]
        assert _UUID.match(written["request_id"]), "失败不得自动原编号重发：本次只发出一个新编号"
        if refresh_only:
            # 此刻整块面板只能「刷新回看」：任何会再次触发的按钮都不出现
            assert panel.get_by_role("button", name=trigger).count() == 0
            reads_before = api.reads("revision")
            with page.expect_response(lambda response: "/revision?" in response.url):
                notice.get_by_role("button", name="刷新回看").click()
            assert api.reads("revision") == reads_before + 1
            assert len(api.posts(action if action == "impact" else "revision")) == 1, "刷新回看零发送"
            expect(panel.locator("[data-role='rev-notice']")).to_have_count(0)
        if ledger_pending:
            if reply["status"] == "inflight":
                # 账本 pending：刷新后触发按钮依旧不出现（避免重复调用）
                expect(panel).to_contain_text("上次请求仍在处理中，请稍后刷新回看")
                assert panel.get_by_role("button", name=trigger).count() == 0
            else:
                # 账本 unknown 是终态：如实留说明，新的一次由用户另行决定
                expect(panel).to_contain_text("上次生成结果未确认（处理超时），请在历史记录中查看状态")
                expect(panel.get_by_role("button", name=trigger)).to_be_visible()


def test_revision_late_impact_response_after_switch_is_dropped(desktop_page, base_url):  # noqa: F811
    """迟到响应：影响分析请求未返回时切到另一份合同——放行后结果与状态行都不得落到当前页面。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("合同甲"), "r2": _detail("合同乙")})
    api.revision[("r1", "rule-1")] = _state(drafts=[_draft("d1", is_selected=True)], selected=_SELECTED,
                                            remaining={"revision": 1, "impact": 3})
    late = {"status": "ok", "trace_id": "late", "document_version": "dv-1", "selected_changed": True,
            "version_changed": False, "remaining": 2,
            "report": {"covered": True, "excerpts": [], "findings": [], "notice": ""}}
    api.replies["impact"] = late
    api.hold = lambda method, path: method == "POST" and path.endswith("/impact")
    open_ = _interaction_workspace(page, base_url, api)
    open_("r1")
    _rev_panel(page).get_by_role("button", name="检查其他条款").click()
    _wait_held(page, api)
    expect(_rev_panel(page)).to_contain_text("正在检查…")
    open_("r2", settle=False)   # 分析请求仍被扣着：等确定性信号
    expect(_item_card(page).get_by_role("button", name="AI 修改建议")).to_be_visible()
    page.evaluate("() => { document.querySelector('#items').dataset.guard = 'on'; }")
    _release(page, api.held, late, "/impact")
    assert "合同乙" in page.locator("#detail-title").inner_text()
    assert page.locator("#items").get_attribute("data-guard") == "on"
    assert _STALE_NOTE not in page.content()
    assert page.locator("[data-role='rev-notice']").count() == 0
    assert "正在检查…" not in page.locator("#items").inner_text()
    assert page.locator("#message").inner_text() == ""


# ---------- 补写（remediate）：生成/调整/选用/继续讨论 + 任务状态纪律 ----------

_REM_DRAFT_TEXT = "保证金应在验收后____（待填写：期限）内无息退还。"
_REM_EDITED_TEXT = "保证金应在验收后十日内无息退还。"


def _rem_entry(**overrides):
    entry = {"mode": "draft",
             "draft": {"clause_draft": _REM_DRAFT_TEXT, "placement": "建议放在交付条款之后。",
                       "related": [], "blanks": ["期限"]},
             "elsewhere": {"found": False, "summary": "", "quotes": []},
             "guidance": None, "quote_verified": False,
             "adopted": False, "user_edited": False, "created_at": _STAMP}
    entry.update(overrides)
    return entry


def _rem_panel(page, item_id="rule-3"):
    return _item_card(page, item_id).locator("[data-role='rem-panel']")


def test_remediate_generate_edit_adopt_and_discuss(desktop_page, base_url):  # noqa: F811
    """补写主链路：空态入口 → 生成（每次点击新操作编号）→ 草稿呈现 → 调整文本与
    标记选用都必带 expected_draft（用户看到的那版）→ 出草稿后「继续讨论」入口出现
    （与后端 ask 资格门同口径）；重读详情后面板与按钮状态以服务端为准。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("补写合同")})
    edited_entry = _rem_entry(draft={"clause_draft": _REM_EDITED_TEXT, "placement": "",
                                     "related": [], "blanks": []}, user_edited=True)
    adopted_entry = dict(edited_entry, adopted=True)

    def generate_reply(body):
        assert body.get("request_id") and not body.get("retry_unconfirmed")
        api.details["r1"]["remediations"] = {"rule-3": _rem_entry()}
        api.details["r1"]["remediation_states"] = {"rule-3": "success"}
        return {"ok": True, "item_id": "rule-3", "item_name": "保证金条款", **_rem_entry()}

    def edit_reply(body):
        assert body.get("expected_draft") == _REM_DRAFT_TEXT
        api.details["r1"]["remediations"] = {"rule-3": edited_entry}
        return {"ok": True, "item_id": "rule-3", "item_name": "保证金条款", **edited_entry}

    def adopt_reply(body):
        assert body.get("expected_draft") == _REM_EDITED_TEXT
        api.details["r1"]["remediations"] = {"rule-3": adopted_entry}
        return {"ok": True, "item_id": "rule-3", "item_name": "保证金条款", **adopted_entry}

    api.replies["items/rule-3/remediate/edit"] = edit_reply
    api.replies["items/rule-3/remediate/adopt"] = adopt_reply
    api.replies["items/rule-3/remediate"] = generate_reply
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    card = _item_card(page, "rule-3")
    # 未出草稿前没有「继续讨论」（后端资格门：未找到须先补写出草稿）
    assert card.get_by_role("button", name="继续讨论").count() == 0
    card.get_by_role("button", name="补充参考").click()
    panel = _rem_panel(page)
    expect(panel).to_contain_text("系统未找到对应内容。AI 可分段检查并提供补充参考")
    panel.get_by_role("button", name="看看怎么补").click()
    expect(panel).to_contain_text("补充草稿 · 关于：保证金条款")
    expect(panel).to_contain_text(_REM_DRAFT_TEXT)
    expect(panel).to_contain_text("留空待填：期限")
    expect(panel).to_contain_text("常见位置参考：建议放在交付条款之后。")
    # 出草稿后「继续讨论」入口出现（卡片段板行上的切换按钮）；「未找到」条目不出「问清楚一点」
    expect(card.get_by_role("button", name="继续讨论").first).to_be_visible()
    assert card.get_by_role("button", name="问清楚一点").count() == 0
    gen = [b for _m, p, _c, b in api.calls if p.endswith("/items/rule-3/remediate")]
    assert len(gen) == 1 and _UUID.match(gen[0]["request_id"]) and not gen[0].get("retry_unconfirmed")
    # 调整文本：textarea 预填当前草稿；保存后按服务端回读呈现 user_edited 声明
    panel.get_by_role("button", name="调整文本").click()
    field = panel.locator("textarea")
    expect(field).to_have_value(_REM_DRAFT_TEXT)
    field.fill(_REM_EDITED_TEXT)
    panel.get_by_role("button", name="保存调整").click()
    expect(panel).to_contain_text("基于 AI 示范文本，经您自行调整。")
    expect(panel).to_contain_text(_REM_EDITED_TEXT)
    assert panel.get_by_role("button", name="标记选用").count() == 1
    # 标记选用：必带 expected_draft；成功后按钮禁用 + 报告提示
    panel.get_by_role("button", name="标记选用").click()
    expect(panel.get_by_role("button", name="已标记选用")).to_be_disabled()
    expect(panel).to_contain_text("已标记选用；合同原文件不会被修改。")
    expect(panel).to_contain_text("导出的报告会包含这版示范文本。")
    adopt = [b for _m, p, _c, b in api.calls if p.endswith("/remediate/adopt")]
    assert len(adopt) == 1 and adopt[0]["expected_draft"] == _REM_EDITED_TEXT
    edit = [b for _m, p, _c, b in api.calls if p.endswith("/remediate/edit")]
    assert len(edit) == 1 and edit[0]["expected_draft"] == _REM_DRAFT_TEXT
    # 继续讨论：点击切换按钮打开追问面板（空对话）
    card.get_by_role("button", name="继续讨论").first.click()
    ask_panel = card.locator("[data-role='ask-panel']")
    expect(ask_panel).to_be_visible()
    expect(ask_panel).to_contain_text("这个疑点还没有对话记录。")


def test_remediate_states_unconfirmed_processing_failed(desktop_page, base_url):  # noqa: F811
    """任务状态如实呈现：unconfirmed 只给「刷新回看」+ 显式「另起一次」（新编号，
    不自动重发）；processing 只说明 + 刷新；failed 留说明并给重新发起入口。
    三种状态的面板都随详情打开自动展开。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("未确认合同"), "r2": _detail("处理中合同"),
                           "r3": _detail("失败合同")})
    api.details["r1"]["remediation_states"] = {"rule-3": "unconfirmed"}
    api.details["r2"]["remediation_states"] = {"rule-3": "processing"}
    api.details["r3"]["remediation_states"] = {"rule-3": "failed"}

    def retry_reply(body):
        assert body.get("retry_unconfirmed") is True and body.get("request_id")
        return {"ok": False, "item_id": "rule-3", "item_name": "保证金条款", "mode": "error",
                "unconfirmed": True,
                "error": "上次补写结果未确认（处理超时），已发出的模型请求可能已计费；如需重新检查，请另起一次。"}

    api.replies["items/rule-3/remediate"] = retry_reply
    open_ = _interaction_workspace(page, base_url, api)
    open_("r1")
    panel = _rem_panel(page)
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("上次补写结果未确认（处理超时）")
    assert panel.get_by_role("button", name="看看怎么补").count() == 0
    # 显式「另起一次」是唯一会再发的按钮；「刷新回看」是纯读
    panel.get_by_role("button", name="另起一次重试").click()
    expect(panel.locator("[data-role='rem-notice']")).to_contain_text("上次补写结果未确认")
    retry = [b for _m, p, _c, b in api.calls if p.endswith("/items/rule-3/remediate")]
    assert len(retry) == 1 and retry[0]["retry_unconfirmed"] is True
    # 重读详情后服务端仍是 unconfirmed：面板继续只给「刷新回看」+「另起一次」，
    # 不会出现第二次调用（同一编号的重发由服务端判重只回看）
    expect(panel).to_contain_text("上次补写结果未确认（处理超时）")
    assert len([b for _m, p, _c, b in api.calls if p.endswith("/items/rule-3/remediate")]) == 1

    open_("r2")
    panel = _rem_panel(page)
    expect(panel).to_contain_text("上一次补写请求仍在处理中，请稍后刷新回看。")
    assert panel.get_by_role("button", name="看看怎么补").count() == 0
    assert panel.get_by_role("button", name="另起一次重试").count() == 0

    open_("r3")
    # failed 终态不自动展开（留给用户决定）：手动展开后如实呈现 + 重新发起入口
    _item_card(page, "rule-3").get_by_role("button", name="补充参考").click()
    panel = _rem_panel(page)
    expect(panel).to_contain_text("上次补写没有成功。")
    expect(panel.get_by_role("button", name="看看怎么补")).to_be_visible()
    assert api.posts("remediate/edit") == [] and api.posts("remediate/adopt") == []


def test_remediate_refresh_restores_entry_and_modes(desktop_page, base_url):  # noqa: F811
    """刷新恢复：详情带 remediations 的条目打开时自动展开并完整呈现（draft/elsewhere/
    guidance 三种形态）；blind 条目无补写入口。"""
    page = desktop_page
    items = [dict(item) for item in _ITEMS] + [
        {"id": "nf-2", "name": "违约金条款", "status": "未找到"},
        {"id": "nf-3", "name": "管辖条款", "status": "未找到"},
        {"id": "blind-x", "name": "清单外疑点", "status": "未找到", "tag_source": "blind"}]
    api = _InteractionApi({"r1": _detail("恢复合同", items=items)})
    api.details["r1"]["remediations"] = {
        "rule-3": _rem_entry(adopted=True),
        "nf-2": {"mode": "elsewhere", "draft": {}, "guidance": None, "quote_verified": True,
                 "elsewhere": {"found": True, "summary": "合同第六条已约定违约金上限",
                               "quotes": ["违约金不超过合同总额的百分之二十"], "context_available": True},
                 "adopted": False, "created_at": _STAMP},
        "nf-3": {"mode": "guidance", "draft": {}, "elsewhere": {},
                 "guidance": "建议由专业人士评估管辖条款。", "quote_verified": None,
                 "adopted": False, "created_at": _STAMP}}
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    # 自动展开：draft 与 elsewhere 都在打开时恢复（恢复出来的内容必须看得见）
    panel = _rem_panel(page, "rule-3")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("已标记选用；合同原文件不会被修改。")
    expect(_rem_panel(page, "nf-2")).to_contain_text("合同第六条已约定违约金上限")
    expect(_rem_panel(page, "nf-2")).to_contain_text("原文摘句：违约金不超过合同总额的百分之二十")
    assert _rem_panel(page, "nf-2").get_by_role("button", name="查看合同上下文").count() == 1
    expect(_rem_panel(page, "nf-3")).to_contain_text("行动指引（该类内容不宜由 AI 出示范文本）")
    expect(_rem_panel(page, "nf-3")).to_contain_text("建议由专业人士评估管辖条款。")
    # blind 条目无补写入口；rule-3 已出草稿 → 继续讨论入口在
    assert _item_card(page, "blind-x").get_by_role("button", name="补充参考").count() == 0
    expect(_item_card(page, "rule-3").get_by_role("button", name="继续讨论").first).to_be_visible()


def test_remediate_late_generate_response_after_switch_is_dropped(desktop_page, base_url):  # noqa: F811
    """迟到响应（审计 P3-1 补钉，复核版）：补写生成请求未返回时切到另一份合同——
    放行后**失败提示**不得写进新合同的补写面板或提示条（成功载荷迟到后是无副作用的
    no-op，抓不到守卫移除；失败载荷才会经 remNotices 落面板——用它能判别）。
    自查基线：移除 remGenerate 两处迟到守卫 → 本用例必红。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("补写合同甲"), "r2": _detail("补写合同乙")})
    late_error = "迟到的失败提示——不得出现在任何面板"
    late = {"ok": False, "item_id": "rule-3", "item_name": "保证金条款",
            "mode": "error", "error": late_error}
    api.replies["items/rule-3/remediate"] = late
    api.hold = lambda method, path: method == "POST" and path.endswith("/remediate")
    open_ = _interaction_workspace(page, base_url, api)
    open_("r1")
    _item_card(page, "rule-3").get_by_role("button", name="补充参考").click()
    panel = _rem_panel(page)
    panel.get_by_role("button", name="看看怎么补").click()
    _wait_held(page, api)
    expect(panel).to_contain_text("正在结合整份合同检查")
    open_("r2", settle=False)   # 生成请求仍被扣着：等确定性信号，不等 networkidle
    expect(_item_card(page).get_by_role("button", name="问清楚一点")).to_be_visible()
    page.evaluate("() => { document.querySelector('#items').dataset.guard = 'on'; }")
    _release(page, api.held, late, "/remediate")
    assert "补写合同乙" in page.locator("#detail-title").inner_text()
    assert page.locator("#items").get_attribute("data-guard") == "on"
    assert page.locator("#message").inner_text() == ""
    # 失败载荷的污染路径要展开面板才看得到：守卫在码时 remNotices 已被清场清空，
    # 迟到续体不得把它写回来；在 r2 的 rule-3 面板与提示条双重断言
    assert late_error not in page.content()
    _item_card(page, "rule-3").get_by_role("button", name="补充参考").click()
    other = _rem_panel(page, "rule-3")
    expect(other).to_contain_text("系统未找到对应内容。AI 可分段检查并提供补充参考")
    assert late_error not in other.inner_text()
    assert "正在结合整份合同检查" not in other.inner_text()


def test_interaction_content_cleared_on_switch_logout_and_new_review(desktop_page, base_url):  # noqa: F811
    """隐私清理：切合同 / 跨标签退出 / 「新审查」都要把对话、草案、影响分析、输入框、
    展开的面板一并清空（照 closeEvidenceDialog 与 test_evidence_dialog_closes_on_cross_tab_logout）。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("隐私合同甲"), "r2": _detail("隐私合同乙")})
    api.threads["r1"] = [dict(turn) for turn in _TURNS]
    api.revision[("r1", "rule-1")] = _state(drafts=[_draft("d1", is_selected=True)], selected=_SELECTED,
                                            impact=_IMPACT_OK)
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    field = _item_card(page).locator("[data-role='ask-panel'] textarea")
    field.fill("还没发出去的草稿")
    assert _item_card(page).locator("[data-role='ask-panel']").is_visible()
    assert _rev_panel(page).is_visible()

    def assert_empty():
        assert page.locator("[data-role='ask-panel'],[data-role='rev-panel']").count() == 0
        body = page.content()
        for private in ("付款期限是怎么约定的？", "甲方应于验收后五日内支付货款", "付款期提前与违约条款衔接",
                        "还没发出去的草稿", "再次输入的草稿"):
            assert private not in body, f"清场后页面仍残留：{private}"

    # ① 切合同：上一份的对话/草案/影响分析/草稿全部清空
    open_("r2")
    assert_empty()
    open_("r1")                                   # 切回：内容从服务端恢复，草稿不跨合同保留
    expect(_item_card(page).locator("[data-role='ask-panel']")).to_contain_text("历史对话（3轮）")
    assert field.input_value() == ""
    field.fill("再次输入的草稿")
    # ② 跨标签页退出登录：清场
    page.evaluate("() => { const ch = new BroadcastChannel('agent-t-account-session'); ch.postMessage('changed'); ch.close(); }")
    page.locator("#login").wait_for(state="visible", timeout=10000)
    assert_empty()
    assert page.locator("#items").inner_text() == "" and page.locator("#capabilities").inner_text() == ""
    # ③ 重新进入后点「新审查」：同样清空
    page.reload(wait_until="domcontentloaded")   # 桩的 /session 仍是登录态：重新加载即回到工作台
    page.locator(".owned-history-item").first.wait_for(timeout=15000)
    open_()
    assert _item_card(page).locator("[data-role='ask-panel']").is_visible()   # 有历史对话 → 自动展开
    page.locator("#new-review").click()
    assert page.locator("#detail").is_hidden()
    assert_empty()
    assert page.locator("#items").inner_text() == "" and page.locator("#capabilities").inner_text() == ""


def test_workspace_script_keeps_dom_api_and_stores_nothing():
    """源码卫生：交互文本一律 textContent 渲染（禁 innerHTML/insertAdjacentHTML），
    不留调试日志，对话/草案/草稿不落浏览器存储，不内置任何接口地址以外的常量。"""
    source = (Path(__file__).resolve().parents[1] / "app" / "static" / "owned_workspace.js").read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "insertAdjacentHTML", "outerHTML", "console.", "localStorage", "sessionStorage", "document.cookie"):
        assert forbidden not in source, f"owned_workspace.js 不得出现 {forbidden}"


_ROOT = Path(__file__).resolve().parents[1]
_LLM_KEY_VARS = ("DEEPSEEK_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY", "XAI_API_KEY", "GROK_API_KEY")
# 真实账户模式服务子进程的启动脚本：只替换网络层（chat_completion），业务代码全真。
# 写法同 tests/test_owned_revision_api.py 的 _REV_STUB_RAW / _IMPACT_STUB_RAW 与
# test_local_owned_reviews_api.py 的 net_raw（七键回答）。
_STUB_SERVER_SCRIPT = '''
import json, sys
port = int(sys.argv[1])
import app.services.llm_client as llm_client


def stub(**kwargs):
    system = str(kwargs.get("system") or "")
    if "检查项显示「未找到」" in system:
        # 补写（remediate）：必须在「合同审查助手」分支之前判别（两支提示词同头）
        return json.dumps({
            "elsewhere": {"found": False, "summary": "", "quotes": []},
            "draft": {"needed": True,
                      "clause_draft": "保证金应于验收后____（待填写：期限）内无息一次性退还",
                      "placement": "建议放在交付条款之后。", "related": [], "blanks": ["期限"]}},
            ensure_ascii=False)
    if "合同文本起草辅助" in system:
        return json.dumps({"versions": [
            {"stance": "稳妥", "text": "甲方应于验收后七日内支付货款", "note": "保守口径"},
            {"stance": "平衡", "text": "甲方应于验收后五日内支付货款", "note": "折中口径"},
            {"stance": "进取", "text": "甲方应于验收后三日内支付货款", "note": "激进口径"}],
            "rationale": "按验收节点给付款期设三档", "assumptions": []}, ensure_ascii=False)
    if "合同连带影响分析辅助" in system:
        return json.dumps({"findings": [{"index": 0, "note": "付款期提前与违约条款衔接"}]},
                          ensure_ascii=False)
    if "合同审查助手" in system:
        return json.dumps({
            "风险等级": "中", "这条在查啥": "付款期限有没有写清楚",
            "原文在哪": "甲方应按约定支付货款",
            "问题是啥": "只写了按约定支付，没有写明具体的付款期限",
            "建议怎么改": "补充约定付款日期或付款节点", "改写稿": "",
            "还想问": "是否以验收合格作为付款前提"}, ensure_ascii=False)
    raise AssertionError("unexpected model call")


llm_client.chat_completion = stub
import uvicorn
from app.main import app
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
'''


def test_real_account_decisions_ask_revision_survive_refresh_reopen_and_export(pw_browser, tmp_path):  # noqa: F811
    """真实账户模式端到端（模型层打桩，其余全真）：确认 AI 发现 → 追问 → 生成 / 选定 /
    分析 → 刷新页面 → 历史回看 → 导出。同一账号同一合同的全链路数据由三个读口恢复，
    页面零 JS 错误、零非 2xx 响应。"""
    from app.services.account_store import AccountStore
    from app.services.isolated_python_env import python_import_paths
    from app.services.owned_review_store import OwnedReviewStore
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    from app.services.store import ReviewStore
    from tests.helpers import create_active_account

    text = "甲方应按约定支付货款。若乙方违约时应承担违约责任则本合同解除。特别条款：本条为押金条款。乙方违约时应承担违约责任。"
    c1_end, q1, q2 = text.index("特别条款"), "甲方应按约定支付货款", "乙方违约时应承担违约责任"
    path = tmp_path / "accounts.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    owned.create(
        alice, filename="全链路合同", status="done", text=text, document_version="dv-r1",
        completion="fully_complete",
        items=[
            {"id": "rule-1", "name": "付款条款", "status": "需关注", "quote": q1,
             "evidence_start": 0, "evidence_end": len(q1) - 1,
             "primary_clause_id": "c1", "clause_ids": ["c1"]},
            {"id": "ai-1", "name": "违约条款", "status": "需关注", "quote": q2, "tag_source": "ai_finding",
             "evidence_start": text.index(q2, c1_end),
             "evidence_end": text.index(q2, c1_end) + len(q2) - 1,
             "primary_clause_id": "c2", "clause_ids": ["c2"]},
            {"id": "deposit", "name": "保证金条款", "status": "未找到"}],
        quality={"available": True,
                 "observations": [{"dimension": "consistency", "title": "付款周期缺失",
                                   "comment": "未约定付款期限", "quote": q1, "clause_id": None,
                                   "evidence": {"evidence_id": "ev-c1", "document_version": "dv-r1",
                                                "quote": q1, "start": 0, "end": len(q1) - 1,
                                                "verification": "verified", "parse_source": "quality"}}],
                 "facts": [], "pending_questions": [], "disclaimer": "参谋不是裁判。"},
        clause_index={"clauses": [{"id": "c1", "title": "付款与违约", "start": 0, "end": c1_end},
                                  {"id": "c2", "title": "特别条款", "start": c1_end, "end": len(text)}]})
    owned.create(alice, filename="另一份合同", status="done", text="别家的合同。", document_version="dv-b2")
    RuleVersionStore(accounts).initialize(admin, "procurement",
                                           capture_rule_snapshot("procurement").config_bytes)
    script = tmp_path / "owned_stub_server.py"
    script.write_text(_STUB_SERVER_SCRIPT, encoding="utf-8")
    port = _free_port()
    env = {key: value for key, value in os.environ.items() if key not in _LLM_KEY_VARS}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path),
               STORE_DB_PATH=str(tmp_path / "shared.sqlite"), RULE_EXECUTION_DB_TRIAL="1",
               CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1", PRECHECK_ENABLED="false",
               QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false", RATE_LIMIT_UPLOAD_PER_MINUTE="0",
               RATE_LIMIT_ASK_PER_MINUTE="0", OWNED_ASK_OUTBOUND_BUDGET="5", OWNED_REVISION_BUDGET="3",
               OWNED_IMPACT_BUDGET="3", OWNED_REMEDIATION_CALL_BUDGET="3",
               DEEPSEEK_API_KEY="sk-test-fake", PYTHONIOENCODING="utf-8",
               PYTHONPATH=os.pathsep.join(python_import_paths(_ROOT)))
    log_path = tmp_path / "owned_stub_server.log"
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen([sys.executable, "-X", "utf8", str(script), str(port)], cwd=str(_ROOT), env=env,
                                stdout=subprocess.DEVNULL, stderr=log_file)
    url = f"http://127.0.0.1:{port}"
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
    try:
        deadline = time.time() + 45
        while True:
            try:
                with urllib.request.urlopen(url + "/health", timeout=1):
                    break
            except OSError:
                if time.time() >= deadline:
                    pytest.fail("服务子进程未就绪，日志尾部：\n"
                                + log_path.read_text(encoding="utf-8", errors="replace")[-1500:])
                time.sleep(.2)
        page = context.new_page()
        js_errors, bad_responses = [], []
        page.on("pageerror", lambda e: js_errors.append(str(e)))
        page.on("console", lambda m: js_errors.append(m.text) if m.type == "error" else None)
        page.on("response", lambda r: bad_responses.append((r.url, r.status)) if r.status >= 400 else None)
        # 经 API 预登录共享 cookie jar（同 test_owned_workspace_e2e._login_context）：
        # 页面加载时 /session 已 200，不产生预期内的 401 console error
        signed_in = context.request.post(url + "/api/local-accounts/login", headers={"Origin": url},
                                         data={"username": "alice", "password": "alice-password-123"})
        assert signed_in.status == 200, f"预登录失败 {signed_in.status}：{signed_in.text()}"
        page.goto(url)

        def open_review(title="全链路合同"):
            page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)
            page.locator(".owned-history-item", has_text=title).first.click()
            page.locator("#detail-status").get_by_text("审查已完成").wait_for(timeout=15000)
            page.wait_for_load_state("networkidle")

        def assert_restored():
            finding = page.locator("#capabilities .owned-cap-row", has_text="付款周期缺失")
            expect(finding.locator(".owned-badge")).to_have_text("已确认")
            ask = page.locator("#items .owned-item", has_text="【AI 发现】付款周期缺失").locator("[data-role='ask-panel']")
            expect(ask).to_be_visible()
            expect(ask).to_contain_text("历史对话（1轮）")
            expect(ask).to_contain_text("付款期限是怎么约定的")
            expect(ask).to_contain_text("补充约定付款日期或付款节点")
            rev = page.locator('#items .owned-item[data-item-id="ai-1"] [data-role="rev-panel"]')
            expect(rev).to_be_visible()
            for expected in ("方案二 · 平衡（已选定）", "已选定：平衡版", "导出的报告会包含您选定的方案",
                             "摘录：", "说明：付款期提前与违约条款衔接"):
                expect(rev).to_contain_text(expected)
            rem = page.locator('#items .owned-item[data-item-id="deposit"] [data-role="rem-panel"]')
            expect(rem).to_be_visible()
            expect(rem).to_contain_text("保证金应于验收后____（待填写：期限）内无息一次性退还")
            expect(rem).to_contain_text("已标记选用；合同原文件不会被修改。")

        open_review()
        # ① 确认 AI 发现 → 物化进清单
        finding = page.locator("#capabilities .owned-cap-row", has_text="付款周期缺失")
        finding.get_by_role("button", name="确认无误").click()
        expect(finding.locator(".owned-badge")).to_have_text("已确认")
        materialized = page.locator("#items .owned-item", has_text="【AI 发现】付款周期缺失")
        expect(materialized).to_have_count(1)
        # ② 在物化条目上追问
        materialized.get_by_role("button", name="问清楚一点").click()
        ask = materialized.locator("[data-role='ask-panel']")
        ask.locator("textarea").fill("付款期限是怎么约定的")
        ask.get_by_role("button", name="发送").click()
        expect(ask).to_contain_text("历史对话（1轮）")
        expect(ask).to_contain_text("补充约定付款日期或付款节点")
        # ③ 生成三版 → 选定 → 另点「检查其他条款」（两个独立动作）
        breach = page.locator('#items .owned-item[data-item-id="ai-1"]')
        breach.get_by_role("button", name="AI 修改建议").click()
        rev = breach.locator("[data-role='rev-panel']")
        rev.get_by_role("button", name="生成修改建议").click()
        expect(rev).to_contain_text("方案二 · 平衡")
        expect(rev).to_contain_text("请先在上方选定一版，再检查其他条款。")
        rev.locator(".owned-rev-version").nth(1).get_by_role("button", name="选定这一版").click()
        expect(rev).to_contain_text("已选定：平衡版")
        rev.get_by_role("button", name="检查其他条款").click()
        expect(rev).to_contain_text("说明：付款期提前与违约条款衔接")
        # ③b 补写：生成示范草稿 → 标记选用；出草稿后「继续讨论」入口出现
        nf = page.locator('#items .owned-item[data-item-id="deposit"]')
        nf.get_by_role("button", name="补充参考").click()
        rem = nf.locator("[data-role='rem-panel']")
        rem.get_by_role("button", name="看看怎么补").click()
        expect(rem).to_contain_text("保证金应于验收后", timeout=30000)
        expect(rem).to_contain_text("留空待填：期限")   # 决策数值一律留空（后端校验同口径）
        nf.get_by_role("button", name="继续讨论").first.click()
        expect(nf.locator("[data-role='ask-panel']")).to_be_visible()
        rem.get_by_role("button", name="标记选用").click()
        expect(rem).to_contain_text("已标记选用；合同原文件不会被修改。")
        # ④ 刷新页面 → 从历史重新打开：决定 / 对话 / 草案 / 选定 / 影响分析全部恢复
        page.reload()
        open_review()
        assert_restored()
        # ⑤ 历史回看：切到另一份合同再切回，同样恢复
        open_review("另一份合同")
        expect(page.locator("#detail-title")).to_contain_text("另一份合同")
        open_review()
        assert_restored()
        # ⑥ 导出：报告带选定草案与对话
        with page.expect_download(timeout=30000) as download_info:
            page.locator("#export-report").click()
        report = _docx_text(Path(download_info.value.path()).read_bytes())
        for expected in ("违约条款", "甲方应于验收后五日内支付货款", "补充约定付款日期或付款节点",
                         "保证金应于验收后____（待填写：期限）内无息一次性退还"):
            assert expected in report, f"导出报告缺少：{expected}"
        expect(page.locator("#message")).to_have_text("报告已导出。")
        assert js_errors == [] and bad_responses == [], f"前端错误：{js_errors}；非 2xx：{bad_responses}"
    finally:
        context.close()
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def _docx_text(data: bytes) -> str:
    from docx import Document
    import io
    document = Document(io.BytesIO(data))
    return "\n".join(paragraph.text for paragraph in document.paragraphs) + "\n" + "\n".join(
        cell.text for table in document.tables for row in table.rows for cell in row.cells)


def test_answer_without_quote_verified_flag_is_treated_unverified(desktop_page, base_url):  # noqa: F811
    """核验标记缺失（旧数据/未带字段）一律按未核验：不展示原文摘句、
    不出可复制改写稿（codex 复核 ca7a49f：只有明确 true 才算已核验）。"""
    page = desktop_page
    api = _InteractionApi({"r1": _detail("缺标记合同")})
    turn = _turn(1, "success", "这个改写稿可信吗？", answer=_ANSWER)  # 不带 quote_verified
    api.threads["r1"] = [turn]
    open_ = _interaction_workspace(page, base_url, api)
    open_()
    panel = _item_card(page).locator("[data-role='ask-panel']")
    expect(panel).to_be_visible()
    text = panel.inner_text()
    assert "未定位到原文" in text
    assert "模型编的一句" not in text
    assert panel.get_by_role("button", name="复制改写稿").count() == 0

def test_probe_r9_seq_console(desktop_page, base_url):  # noqa: F811
    import json as _json
    page = desktop_page
    page.on("pageerror", lambda e: print("PAGEERROR:", str(e)[:400]))
    details = {f"r{i}": _detail(f"探针合同{i}") for i in range(1, 10)}
    api = _InteractionApi(details)
    api.revision.update({
        ("r7", "rule-1"): _state(enabled={"revision": False, "impact": False}),
        ("r8", "rule-1"): _state(enabled={"revision": True, "impact": True}),
        ("r9", "rule-1"): _state(
            drafts=[_draft("d1", is_selected=True, selected_stance="平衡")], selected=_SELECTED,
            enabled={"revision": True, "impact": False}, remaining={"revision": 1, "impact": 0}),
    })
    page.route("**/api/local-accounts/**", api)
    page.route("**/api/categories", lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps({"categories": [
            {"id": "procurement", "label": "采购合同",
             "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}}]},
            ensure_ascii=False)))
    page.goto(base_url + "/static/owned_workspace.html", wait_until="domcontentloaded")
    page.locator(".owned-history-item").first.wait_for(timeout=15000)
    for rid in ("r7", "r8", "r9"):
        page.locator(f'.owned-history-item[data-review-id="{rid}"]').click()
        page.locator("#detail-status").get_by_text("审查已完成").wait_for(timeout=15000)
        page.wait_for_load_state("networkidle")
        panels = page.locator('[data-role="rev-panel"]').count()
        caps = page.locator('[data-role="rev-panel"]').first.inner_text()[:150] if panels else "（无面板）"
        print(f"PROBE {rid}: panels={panels} first={caps}")


def test_real_account_mobile_viewport_core_flows(pw_browser, tmp_path):  # noqa: F811
    """移动端联验（上线验收清单项）：手机视口（390×844）真服务端跑核心流程——
    补写生成/选用、追问、刷新恢复、Word 导出；零 JS 错误、零非 2xx、无横向溢出。"""
    from app.services.account_store import AccountStore
    from app.services.isolated_python_env import python_import_paths
    from app.services.owned_review_store import OwnedReviewStore
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    from app.services.store import ReviewStore
    from tests.helpers import create_active_account

    text = "甲方应按约定支付货款。乙方应按期交付设备。"
    path = tmp_path / "accounts.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    alice = accounts.login("alice", "alice-password-123")
    owned.create(alice, filename="移动端合同", status="done", text=text, document_version="dv-m1",
                 items=[{"id": "rule-1", "name": "付款条款", "status": "需关注", "quote": "甲方应按约定支付货款"},
                        {"id": "deposit", "name": "保证金条款", "status": "未找到"}])
    RuleVersionStore(accounts).initialize(admin, "procurement", capture_rule_snapshot("procurement").config_bytes)
    script = tmp_path / "mobile_stub_server.py"
    script.write_text(_STUB_SERVER_SCRIPT, encoding="utf-8")
    port = _free_port()
    env = {key: value for key, value in os.environ.items() if key not in _LLM_KEY_VARS}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path),
               STORE_DB_PATH=str(tmp_path / "shared.sqlite"), RULE_EXECUTION_DB_TRIAL="1",
               CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1", PRECHECK_ENABLED="false",
               QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false", RATE_LIMIT_UPLOAD_PER_MINUTE="0",
               RATE_LIMIT_ASK_PER_MINUTE="0", OWNED_ASK_OUTBOUND_BUDGET="3", OWNED_REMEDIATION_CALL_BUDGET="3",
               DEEPSEEK_API_KEY="sk-test-fake", PYTHONIOENCODING="utf-8",
               PYTHONPATH=os.pathsep.join(python_import_paths(_ROOT)))
    log_path = tmp_path / "mobile_server.log"
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen([sys.executable, "-X", "utf8", str(script), str(port)], cwd=str(_ROOT), env=env,
                                stdout=subprocess.DEVNULL, stderr=log_file)
    url = f"http://127.0.0.1:{port}"
    context = pw_browser.new_context(viewport={"width": 390, "height": 844},
                                     user_agent=("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                                                 "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"),
                                     accept_downloads=True)
    try:
        deadline = time.time() + 45
        while True:
            try:
                with urllib.request.urlopen(url + "/health", timeout=1):
                    break
            except OSError:
                if time.time() >= deadline:
                    pytest.fail("移动端服务子进程未就绪，日志尾部：\n"
                                + log_path.read_text(encoding="utf-8", errors="replace")[-1200:])
                time.sleep(.2)
        page = context.new_page()
        js_errors, bad_responses = [], []
        page.on("pageerror", lambda e: js_errors.append(str(e)))
        page.on("console", lambda m: js_errors.append(m.text) if m.type == "error" else None)
        page.on("response", lambda r: bad_responses.append((r.url, r.status)) if r.status >= 400 else None)
        signed_in = context.request.post(url + "/api/local-accounts/login", headers={"Origin": url},
                                         data={"username": "alice", "password": "alice-password-123"})
        assert signed_in.status == 200, f"预登录失败 {signed_in.status}：{signed_in.text()}"
        page.goto(url)
        page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)
        page.locator(".owned-history-item", has_text="移动端合同").first.click()
        page.locator("#detail-status").get_by_text("审查已完成").wait_for(timeout=15000)
        page.wait_for_load_state("networkidle")
        # 移动端硬指标：无横向滚动（内容适配手机宽度）
        overflow = page.evaluate(
            "() => document.scrollingElement.scrollWidth - document.scrollingElement.clientWidth")
        assert overflow <= 1, f"移动端出现横向溢出 {overflow}px"
        # ① 追问（需关注条目）
        card = page.locator('#items .owned-item[data-item-id="rule-1"]')
        card.get_by_role("button", name="问清楚一点").click()
        ask = card.locator("[data-role='ask-panel']")
        ask.locator("textarea").fill("付款期限是怎么约定的")
        ask.get_by_role("button", name="发送").click()
        expect(ask).to_contain_text("历史对话（1轮）")
        expect(ask).to_contain_text("补充约定付款日期或付款节点")
        # ② 补写（未找到条目）→ 选用
        nf = page.locator('#items .owned-item[data-item-id="deposit"]')
        nf.get_by_role("button", name="补充参考").click()
        rem = nf.locator("[data-role='rem-panel']")
        rem.get_by_role("button", name="看看怎么补").click()
        expect(rem).to_contain_text("保证金应于验收后", timeout=30000)
        rem.get_by_role("button", name="标记选用").click()
        expect(rem).to_contain_text("已标记选用；合同原文件不会被修改。")
        # ③ 刷新恢复
        page.reload()
        page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)
        page.locator(".owned-history-item", has_text="移动端合同").first.click()
        page.locator("#detail-status").get_by_text("审查已完成").wait_for(timeout=15000)
        page.wait_for_load_state("networkidle")
        expect(page.locator('#items .owned-item[data-item-id="deposit"] [data-role="rem-panel"]')).to_contain_text(
            "保证金应于验收后")
        expect(page.locator('#items .owned-item[data-item-id="rule-1"] [data-role="ask-panel"]')).to_contain_text(
            "历史对话（1轮）")
        # ④ 导出（选定补写草稿正文进报告）
        with page.expect_download(timeout=30000) as download_info:
            page.locator("#export-report").click()
        report = _docx_text(Path(download_info.value.path()).read_bytes())
        assert "保证金应于验收后" in report, "移动端导出报告缺少补写草稿正文"
        assert js_errors == [] and bad_responses == [], f"移动端错误：{js_errors}；非 2xx：{bad_responses}"
    finally:
        context.close()
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_user_requirements_input_precheck_and_block_three_states(desktop_page, base_url):  # noqa: F811
    """卡 A 前端切片（战略令原则4「用户自己的规则」入口）E2E：
    ①补充要求输入框随上传提交（user_requirements 字段）；②超 2000 字前端
    预检阻止提交（不发请求，提示与后端 422 同口径）；③详情区块三态——
    有要求+沿用标注+收【应补充要求】段结论 / 「无」显式标注 / 评分卡不可用
    降级明示。"""
    page = desktop_page
    uploads = []
    details = {
        "one": {
            "filename": "采购合同", "status": "done",
            "precheck": {"performed": False, "skip_reason": "disabled"},
            "items": [], "stage": "", "stance": "",
            "user_requirements": "重点核查质保期", "user_requirements_carryover": True,
            "user_requirements_conclusions": [
                {"name": "质量验收", "comment": "【应补充要求】质保期 12 个月短于常见 24 个月"}],
            "scorecard": {"available": True, "total": 80, "segments": [
                {"key": "A", "name": "质量验收", "score": 10, "comment": "【应补充要求】质保期 12 个月短于常见 24 个月，建议留意验收条款"},
                {"key": "B", "name": "付款方式", "score": 12, "comment": "付款节奏正常，与补充要求无关"}],
                "summary": "有几处要留心。"},
        },
        "two": {
            "filename": "租赁合同", "status": "done",
            "precheck": {"performed": False, "skip_reason": "disabled"},
            "items": [], "stage": "", "stance": "",
            "user_requirements": "无", "user_requirements_carryover": True,
            "user_requirements_conclusions": [
                {"name": "违约责任", "comment": "不应出现的标记"}],  # 误发也不许收（「无」态）
            "scorecard": {"available": True, "total": 90, "segments": [
                {"key": "A", "name": "违约责任", "score": 12, "comment": "【应补充要求】不应出现的标记"}],
                "summary": "未见实质风险。"},
        },
        "three": {
            "filename": "服务合同", "status": "done",
            "precheck": {"performed": False, "skip_reason": "disabled"},
            "items": [], "stage": "", "stance": "",
            "user_requirements": "重点核查违约金上限", "user_requirements_carryover": False,
            "scorecard": {"available": False, "reason": "llm_error", "total": None, "segments": [], "summary": ""},
        },
    }
    user = {"id": "u1", "username": "alice", "display_name": "甲", "role": "user", "must_change_password": False}

    def accounts(route):
        path = route.request.url.split("/api/local-accounts", 1)[1]
        if path == "/session":
            body, status = {}, 200
        elif path == "/login":
            body, status = {"user": user, "csrf_token": "test-token"}, 200
        elif path == "/contracts/upload":
            uploads.append(route.request.post_data or "")
            n = len(uploads)
            rid = ("one", "two", "three")[n - 1] if n <= 3 else "extra"
            body, status = {"status": "uploaded", "review_id": rid}, 200
        elif path.startswith("/contracts/"):
            rid = path.split("?")[0].split("/")[2]  # /contracts/{rid}[/thread]
            body, status = details.get(rid, details["one"]), 200
        else:
            body, status = {"reviews": [], "turns": []}, 200
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

    page.route("**/api/local-accounts/**", accounts)
    page.route("**/api/categories", lambda route: route.fulfill(status=200, content_type="application/json",
        body=json.dumps({"categories": [{"id": "procurement", "label": "采购合同",
        "stances": {"allowed": ["neutral"], "labels": {"neutral": "中性（未声明）"}}}]})))
    _open_workspace(page, base_url)
    page.locator("#username").fill("alice")
    page.locator("#password").fill("test-password")
    page.locator("#login button").click()
    page.locator("#category option").first.wait_for(state="attached")
    # 输入框存在性与上限提示（HTML 契约同步断言）
    req_box = page.locator("#user-requirements")
    expect(req_box).to_be_visible()
    assert req_box.get_attribute("maxlength") == "2000"
    # ① 超长预检：绕过 maxlength 塞 2001 字 → 阻止提交，零请求发出
    page.locator("#text").fill("虚构采购合同：甲方向乙方购买设备。")
    req_box.evaluate("el => { el.value = '字'.repeat(2001); }")
    page.locator("#submit").click()
    expect(page.locator("#message")).to_have_text(re.compile("最多 2000 字"))
    assert uploads == []
    # ② 态一：有要求+重审沿用标注+收【应补充要求】段结论
    req_box.fill("重点核查质保期")
    page.locator("#submit").click()
    block = page.locator("#user-requirements-block")
    expect(block).to_be_visible()
    block_text = block.inner_text()
    assert "用户补充要求" in block_text and "重点核查质保期" in block_text
    assert "（本次重审沿用原补充要求，未作修改）" in block_text
    assert "质量验收" in block_text and "质保期 12 个月" in block_text
    assert "付款方式" not in block_text, "未标记段不得收进区块"
    assert "【应补充要求】" in block_text, "bbu 二复核：标记必须保留在展示文本"
    assert "含补充要求标记的评语：" in block_text, "小标题不得伪称逐条结论"
    assert "未能就补充要求给出结论" not in block_text
    # 战略令第八节（测试线复核指令）：区块必须排在审查条目与 AI 发现之后
    order = page.evaluate("""() => {
      const cap = document.getElementById('capabilities'), blk = document.getElementById('user-requirements-block');
      return !!(cap && blk && (cap.compareDocumentPosition(blk) & Node.DOCUMENT_POSITION_FOLLOWING));
    }""")
    assert order, "补充要求区块必须排在 AI 发现（#capabilities）之后"
    assert len(uploads) == 1 and 'name="user_requirements"' in uploads[0]
    # ③ 态二：「无」显式标注；有标记的评语也不许冒充补充要求结论
    page.locator("#new-review").click()  # 上传成功后详情页接管，回上传表单再传下一份
    page.locator("#text").fill("虚构租赁合同：甲方向乙方租用场地。")  # reset() 已清正文，重填
    req_box.fill("无")
    page.locator("#submit").click()
    # 等态二真正渲染（区块态一可见）：「无」+重审沿用 = 合成一句（Word 同口径）
    expect(block.locator(".owned-user-req-text")).to_have_text("无（本次重审沿用原补充要求）")
    block_text = block.inner_text()
    assert "用户补充要求" in block_text
    assert "不应出现的标记" not in block_text
    assert "未作修改" not in block_text, "「无」态沿用走合成句，不出现独立沿用行"
    assert "未能就补充要求给出结论" not in block_text
    assert 'name="user_requirements"' in uploads[1]
    # ④ 态三：评分卡不可用 → 降级明示一句话，不静默留白
    page.locator("#new-review").click()
    page.locator("#text").fill("虚构服务合同：甲方委托乙方提供运维服务。")
    req_box.fill("重点核查违约金上限")
    page.locator("#submit").click()
    expect(block.locator(".owned-user-req-text")).to_have_text("重点核查违约金上限")
    expect(block).to_contain_text("本次模型未能就补充要求给出结论")
    assert len(uploads) == 3
