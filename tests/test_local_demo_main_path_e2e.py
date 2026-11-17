# -*- coding: utf-8 -*-
"""M0 演示主路径 E2E（按 docs/local-demo-script-20261116.md 顺序；合成隔离临时库）。

补缺口（本块核对结论）：既有集成测试从 /account-management 直入
（明确不声称首页导航）；导航 E2E 的用户/基线由**离线种子**预置（非
UI 建账户/UI 初始化基线）——演示脚本的完整用户可见主路径此前无覆盖：

  隔离全新临时库 + 白名单环境（无模型密钥，断言无密钥类变量）→
  离线引导管理员（脚本 一b.1）→ 启动服务 →
  ① 首页=工作台（标题/登录表单/三项能力边界提示条原文）；
  ② 管理员在**工作台首页**登录（此前从未测过）→「账户与规则管理」→
     管理页 → 账户管理对话框（隔离警示原文）→ UI 建演示用户甲/乙；
  ③ 规则审核对话框（「不会改变现有审查规则」）→ UI **逐品类**初始化
     基线（「试用基线已初始化，尚未发布」×4）；
  ④「返回账户工作台」链接回首页（会话保持）→ 登出；
  ⑤ 甲首登改密（临时密码→新密码，真实接口断言）→ 重登 → 工作台可见；
  ⑥ 乙同流程 → 甲/乙各自历史列表为空。

如实边界：主路径用例**不含合同上传**。上传→处理→本人查看的演示验证
（本机合成假回答器方案）**已启动但未完成收口**：已定位的事实——
①transport 对 API_BASE 有允许列表，假 BASE 会被「请求目标不受支持」
拒绝（须配置真实域名+进程内替身拦截）；②假回答器服务在「主路径服务
同库并存」条件下 /health 返回 503（「规则试验配置无效或访问不允许」
——通用掩码文案，内部异常未定位；同条件下的 `_guard` 直查通过，根
因未确认）；诊断探针已随收口移除，续作须从上述线索重启。甲/乙交叉
可见性的强断言（有数据形态）由 test_owned_workspace_e2e 离线种子用
例覆盖；管理员密码与用户密码均为合成临时值。依赖
playwright+chromium，未安装整体 skip。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

pw = pytest.importorskip("playwright", reason="需要 pip install playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_ADMIN_PASSWORD = "DemoAdmin#2026"
_CATEGORIES = ("procurement", "lease", "nda", "technical_service")


# 服务子进程环境白名单：不透传任何继承变量（模型密钥、BASIC_AUTH、代
# 理等天然不在）——与 test_local_demo_integration 同口径并显式断言
_SERVER_ENV_ALLOWLIST = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC",
                         "PATHEXT", "TEMP", "TMP", "APPDATA",
                         "LOCALAPPDATA", "USERPROFILE")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _server_env(base: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in _SERVER_ENV_ALLOWLIST
           if key in os.environ}
    forbidden = [key for key in env
                 if "API_KEY" in key.upper() or "BASIC_AUTH" in key.upper()
                 or "TOKEN" in key.upper()]
    assert not forbidden, f"白名单环境不应包含密钥类变量：{forbidden}"
    env.update(
        ACCOUNT_LOCAL_ENABLED="1",
        ACCOUNT_DB_PATH=str(base / "account.sqlite"),
        STORE_DB_PATH=str(base / "reviews.sqlite"),
        OWNED_LLM_EXECUTION="1",
        CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
        CONTRACT_ACCOUNT_READ_TRIAL="1",
        RULE_EXECUTION_DB_TRIAL="1",
        RULE_RELEASE_LOCAL_TRIAL="1",
        PRECHECK_ENABLED="false",
        CATEGORY_SUGGEST_ENABLED="false",
        PYTHONIOENCODING="utf-8",
        PYTHONUTF8="1",
    )
    return env


@pytest.fixture(scope="module")
def demo_base(tmp_path_factory) -> Path:
    """隔离全新临时目录（临时账户库/审查库均在此内，演示后整体丢弃）。"""
    return tmp_path_factory.mktemp("local-demo-main-path")


@pytest.fixture(scope="module")
def demo_db_path(demo_base: Path) -> Path:
    return demo_base / "account.sqlite"


@pytest.fixture(scope="module")
def base_url(demo_base: Path, demo_db_path: Path) -> Iterator[str]:
    # 脚本 一b.1：离线引导管理员（服务未启动时执行）
    from app.services.account_store import AccountStore

    AccountStore(demo_db_path).bootstrap_admin(
        "admin", "演示管理员", _ADMIN_PASSWORD)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    log_path = demo_base / f"uvicorn_{port}.log"
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(port),
             "--log-level", "warning"],
            cwd=str(ROOT), env=_server_env(demo_base),
            stdout=subprocess.DEVNULL, stderr=log_file)
    deadline = time.time() + 45
    ready = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as res:
                if json.loads(res.read()) == {"ok": True}:
                    ready = True
                    break
        except (OSError, ValueError):
            if proc.poll() is not None:
                pytest.fail("演示服务提前退出：\n"
                            + log_path.read_text(
                                encoding="utf-8", errors="replace")[-1500:])
            time.sleep(0.3)
    if not ready:
        proc.terminate()
        proc.wait(timeout=5)
        pytest.fail("演示服务未就绪：\n"
                    + log_path.read_text(
                        encoding="utf-8", errors="replace")[-1500:])
    yield url
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def pw_browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        yield browser
        browser.close()


@pytest.fixture()
def page(pw_browser, base_url):
    context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    yield page
    context.close()


def _home_login(page, base_url: str, username: str, password: str) -> None:
    """脚本 二.2：在工作台首页登录（非 /account-management 直入）。"""
    page.goto(base_url + "/", wait_until="domcontentloaded")
    page.fill("#username", username)
    page.fill("#password", password)
    page.click("#login button[type=submit]")
    page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)


def _open_management(page, base_url: str) -> None:
    """脚本 二.3：工作台右上角「账户与规则管理」→ 管理页。"""
    page.click("a[href='/account-management']")
    page.wait_for_url("**/account-management", timeout=15000)


def test_demo_script_main_path_from_workspace_home(page, base_url,
                                                   demo_db_path):
    """演示脚本 一b+二 的用户可见主路径（顺序执行，单服务单浏览器）。"""
    # ---- ① 首页=工作台 + 三项能力边界提示条原文（脚本 二.1/四.1）----
    page.goto(base_url + "/", wait_until="domcontentloaded")
    assert "本机账户试用" in page.title(), "演示环境首页必须是账户工作台"
    assert page.locator("#login").is_visible(), "首页必须呈现登录表单"
    notice = page.locator(".owned-notice")
    assert notice.is_visible(), "顶部能力边界提示条必须可见"
    notice_text = notice.inner_text()
    assert "正式发布尚不可用" in notice_text
    assert "合同账户隔离与真实网络外发尚未完整验证" in notice_text

    # 接口口径：工作台可用 + 不误称合同已隔离
    with urllib.request.urlopen(
            base_url + "/api/local-accounts/capability", timeout=10) as res:
        capability = json.loads(res.read())
    assert capability["workspace_available"] is True
    assert capability["protects_contracts"] is False

    # ---- ② 管理员在工作台首页登录（此前从未测过的入口）----
    _home_login(page, base_url, "admin", _ADMIN_PASSWORD)
    page.wait_for_selector("#logout", timeout=10000)
    _open_management(page, base_url)
    page.click("#btn-local-accounts")
    page.wait_for_selector("#account-dialog[open]", timeout=10000)
    warning = page.locator("#account-dialog .account-warning").first
    assert "尚未按账户隔离" in warning.inner_text(), (
        "账户对话框隔离警示原文必须可见（脚本 四.2）")
    page.get_by_text("演示管理员 · 管理员").wait_for(timeout=15000)

    # ---- UI 建演示用户甲/乙（脚本 一b.2/三）----
    created: dict[str, tuple[str, str]] = {
        "demojia": ("演示用户甲", "DemoJia#temp-2026a"),
        "demoyi": ("演示用户乙", "DemoYi#temp-2026a"),
    }
    for username, (display, temp_password) in created.items():
        page.locator("#account-create-username").fill(username)
        page.locator("#account-create-name").fill(display)
        page.locator("#account-create-password").fill(temp_password)
        # 同款防假通过：以当次 /users 响应为准（文案/列表为次要证据）
        with page.expect_response(
                lambda r: r.url.endswith("/api/local-accounts/users"),
                timeout=15000) as create_response:
            page.locator("#account-create-form button[type=submit]").click()
        assert create_response.value.ok, f"{username} 创建请求必须成功"
        page.locator("#account-users").get_by_text(
            display).wait_for(timeout=15000)
    page.click("#account-close")

    # ---- ③ 规则审核对话框 + UI 逐品类初始化基线（脚本 一b.3/四.3）----
    # 独立审核修复：成功文案不随请求清空——每品类必须以 expect_response
    # 等待**当次** /rules/initialize 真实响应并校验 ok+category，不得
    # 以残留文案假通过；循环后经临时库核对四基线均持久化
    page.click("#btn-rule-review")
    page.wait_for_selector("#rule-review-dialog[open]", timeout=10000)
    rule_warning = page.locator("#rule-review-dialog .account-warning").first
    assert "不会改变现有审查规则" in rule_warning.inner_text(), (
        "规则审核对话框能力边界警示原文必须可见")
    page.wait_for_function(
        "document.querySelectorAll('#rule-review-init-category option')"
        ".length > 0", timeout=15000)
    for category in _CATEGORIES:
        page.locator("#rule-review-init-category").select_option(category)
        with page.expect_response(
                lambda r, _category=category: r.url.endswith(
                    "/api/local-accounts/rules/initialize"),
                timeout=30000) as init_response:
            page.locator("#rule-review-init button[type=submit]").click()
        assert init_response.value.ok, f"{category} 初始化请求必须成功"
        init_payload = init_response.value.json()
        assert init_payload.get("category") == category, (
            f"初始化响应必须是当次品类：预期 {category}，"
            f"实际 {init_payload.get('category')}")
        assert init_payload.get("generation") == 1, (
            f"{category} 必须是首次初始化（generation=1）")
        page.get_by_text("试用基线已初始化，尚未发布").wait_for(timeout=15000)
    page.click("#rule-review-close")
    # 持久化核对（临时账户库直查）：四个品类基线均落库 generation=1
    with closing(sqlite3.connect(demo_db_path)) as db:
        rows = db.execute(
            "SELECT category, generation FROM rule_active_versions").fetchall()
    assert {category: generation for category, generation in rows} == {
        category: 1 for category in _CATEGORIES}, (
        f"四个品类基线必须全部持久化：实际 {rows}")

    # ---- ④「返回账户工作台」回首页（会话保持）→ 登出 ----
    page.click("#btn-back-workspace")
    page.wait_for_url(base_url + "/", timeout=15000)
    page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)
    page.click("#logout")
    page.wait_for_selector("#login", timeout=15000)

    # ---- ⑤/⑥ 甲、乙首登改密 → 重登 → 各自工作台可见、历史为空 ----
    # 脚本 一b.4 的实际 UI 形态（如实）：临时密码用户 must_change_
    # password=1，工作台对其**不展示**（登录表单提示「首次登录需在
    # 账户与规则管理修改临时密码」）——首登后经管理页账户对话框改密
    for username, (display, temp_password) in created.items():
        new_password = temp_password.replace("temp", "new")
        page.goto(base_url + "/", wait_until="domcontentloaded")
        page.fill("#username", username)
        page.fill("#password", temp_password)
        with page.expect_response(
                lambda r: r.url.endswith(
                    "/api/local-accounts/login")) as login_response:
            page.click("#login button[type=submit]")
        assert login_response.value.ok, f"{username} 临时密码登录必须成功"
        page.wait_for_timeout(500)  # 会话写入后管理页可经 Cookie 恢复
        _open_management(page, base_url)
        page.click("#btn-local-accounts")
        page.wait_for_selector("#account-dialog[open]", timeout=10000)
        page.get_by_text(f"{display} · 普通用户").wait_for(timeout=15000)
        page.locator("#account-current-password").fill(temp_password)
        page.locator("#account-new-password").fill(new_password)
        with page.expect_response(
                lambda r: r.url.endswith(
                    "/api/local-accounts/password")) as change_response:
            page.locator(
                "#account-password-form button[type=submit]").click()
        assert change_response.value.ok, f"{username} 改密接口必须成功"
        page.locator("#account-login-form").wait_for(
            state="visible", timeout=15000)
        # 重登（改密成功后自动清除会话）→ 返回工作台 → 历史列表为空
        page.locator("#account-login-username").fill(username)
        page.locator("#account-login-password").fill(new_password)
        page.locator("#account-login-form button[type=submit]").click()
        page.get_by_text(f"{display} · 普通用户").wait_for(timeout=15000)
        page.click("#account-close")  # 关对话框（否则拦截头部按钮点击）
        page.click("#btn-back-workspace")
        page.wait_for_url(base_url + "/", timeout=15000)
        page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)
        history = page.locator("#history")
        history_text = history.inner_text()
        assert history_text.strip() == "" or "暂无" in history_text, (
            f"{username} 未上传合同，历史列表应为空（本主路径不含上传）")
        page.click("#logout")
        page.wait_for_selector("#login", timeout=15000)

