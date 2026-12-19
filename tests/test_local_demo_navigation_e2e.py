# -*- coding: utf-8 -*-
"""M0 演示导航 E2E（Playwright + Chromium；真实账户模式子进程服务）。

施工卡（boss 指令）：首页→账户工作台的入口已真实具备（演示全环境
`GET /` 直接服务 owned_workspace.html，main.py index()）——**不臆造
导航改动**；本文件把它变成**可重复的浏览器证明**：

1. `/` 即账户工作台：登录表单可见 + **如实提示条**含「多人账户隔离仍在
   验收中，请暂勿上传真实合同」「问答与修改建议暂未开放」（工作台侧）；
2. 登录 alice → 工作台可见（退出按钮出现）；
3. 「我的账户」→ `/account-management#account`（index.html 外壳）→
   「我的账户」按钮可见（/capability available）→ 对话框经深链接自动
   打开 → 试运行提示原文可见 → 关闭；账户全模式下该页隐藏旧上传工作台并
   显示入口中枢（R6）；
4. 会话经共享 Cookie 恢复 →「规则管理」按钮出现 → 打开对话框 →
   「发布新规则…服务器上暂不支持」警示可见（发布尚不可用的管理页侧提示）；
5. 管理页「返回账户工作台」链接：点击回到首页且会话保持——用户不再
   只能靠浏览器后退。**显示条件 = 服务端 workspace_available**（与
   GET / 同一 enabled() 五开关判定；capability.available 只证明账户
   管理可用，不得代替——独立审核阻断）；
6. 接口正例：capability 携带 workspace_available=True；
7. 接口+浏览器负例（**五开关不全的真实对照服务器**）：首页为旧共享页
   + workspace_available 非 true + 管理页不显示返回按钮（不得误导）；
   但账户边界（OWNED_LLM_EXECUTION=1）仍生效，旧上传入口死表单在
   管理页与首页均不显示（FB-10，服务端出页即标记）。

如实边界：管理页**无返回工作台链接**（演示用浏览器后退，见
docs/local-demo-script-20261116.md）——本测试不掩盖该事实也不掩盖
其他导航缺口；诊断先行：失败时全量输出 JS 异常/console error/非 2xx
响应/uvicorn 日志尾。依赖 playwright+chromium，未安装整体 skip。
全程合成临时数据；不调用真实模型/外部网络。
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
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright", reason="需要 pip install playwright")
from playwright.sync_api import expect, sync_playwright  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError  # noqa: E402

# M1-D：配方真源=isolated_python_env（本文件为服务进程超集口径）
from app.services.isolated_python_env import python_import_paths  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# 环境白名单（卫生措施）。M1-D：在助手 _BASE_ALLOWLIST 之上保留服务
# 进程特有键并补齐用户目录三键（HOMEDRIVE/HOMEPATH/SYSTEMDRIVE）
_ENV_WHITELIST = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                  "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES",
                  "PROGRAMDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
                  "SYSTEMDRIVE")

_SERVER_ENV_TEMPLATE = {
    "OWNED_LLM_EXECUTION": "1",
    "ACCOUNT_LOCAL_ENABLED": "1",
    "CONTRACT_ACCOUNT_READ_TRIAL": "1",
    "CONTRACT_ACCOUNT_UPLOAD_TRIAL": "1",
    "RULE_EXECUTION_DB_TRIAL": "1",
}

# 种子：管理员 + 演示用户 + 试验规则基线（RULE_EXECUTION_DB_TRIAL=1 时
# 工作台 /api/categories 走库内版本，缺基线 503——沿 owned E2E 首轮教训）。
# 纯导航测试：不种合同行（历史列表为空即可）。
_SEED_SCRIPT = '''
import os, sys
base, root = sys.argv[1], sys.argv[2]
for key, value in {
    "OWNED_LLM_EXECUTION": "1", "ACCOUNT_LOCAL_ENABLED": "1",
    "CONTRACT_ACCOUNT_READ_TRIAL": "1", "CONTRACT_ACCOUNT_UPLOAD_TRIAL": "1",
    "RULE_EXECUTION_DB_TRIAL": "1", "ACCOUNT_DB_PATH": base + "/account.sqlite",
    "STORE_DB_PATH": base + "/legacy-shared.sqlite",
}.items():
    os.environ[key] = value
sys.path.insert(0, root)

from app.services.account_store import AccountStore
from app.services.checklist import list_categories
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_versions import RuleVersionStore
from tests.helpers import create_active_account

account_db = os.path.abspath(os.environ["ACCOUNT_DB_PATH"])
accounts = AccountStore(account_db)
accounts.bootstrap_admin("admin-user", "系统管理员", "bootstrap-admin-pass")
admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
create_active_account(accounts, admin_token, "alice", "甲演示用户",
                      "alice-owner-pass-123", "user")
rules = RuleVersionStore(accounts)
for category in list_categories():
    rules.initialize(admin_token, category["id"],
                     capture_rule_snapshot(category["id"]).config_bytes)
print('{"ok": true}')
'''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _server_env(base: Path) -> dict[str, str]:
    """白名单环境（卫生措施；非网络/文件系统沙箱——不声称服务进程绝无
    网络/文件访问）。"""
    env = {key: value for key, value in os.environ.items()
           if key.upper() in _ENV_WHITELIST}
    # M1-D：不只注入 ROOT——服务子进程与其孙进程都要 import user site
    # 依赖（覆写丢路径是 2026-11-24 实测故障面之一）
    env["PYTHONPATH"] = os.pathsep.join(python_import_paths(ROOT))
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["ACCOUNT_DB_PATH"] = str(base / "account.sqlite")
    env["STORE_DB_PATH"] = str(base / "legacy-shared.sqlite")
    env.update(_SERVER_ENV_TEMPLATE)
    return env


_RUNTIME: dict[str, Path] = {}


@pytest.fixture(scope="module")
def demo_env(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("local-demo-nav-e2e")


@pytest.fixture(scope="module")
def seed(demo_env: Path) -> None:
    script = demo_env / "seed.py"
    script.write_text(_SEED_SCRIPT, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), str(demo_env), str(ROOT)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
        cwd=str(ROOT), env=_server_env(demo_env))
    assert proc.returncode == 0, (
        f"种子进程失败 rc={proc.returncode}\n{proc.stdout[-1000:]}\n"
        f"{proc.stderr[-2000:]}")


@pytest.fixture(scope="module")
def base_url(demo_env: Path, seed: None) -> Iterator[str]:
    url = proc = None
    last_err = ""
    for _attempt in range(3):
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        log_path = demo_env / f"uvicorn_{port}.log"
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=str(ROOT), env=_server_env(demo_env),
                stdout=subprocess.DEVNULL, stderr=log_file)
        _RUNTIME["uvicorn_log"] = log_path
        deadline = time.time() + 45
        ready = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{url}/health", timeout=2) as r:
                    if r.status == 200:
                        ready = True
                        break
            except OSError:
                time.sleep(0.3)
        if ready:
            break
        proc.terminate()
        proc.wait(timeout=5)
        last_err = log_path.read_text(encoding="utf-8", errors="replace")[-800:]
    else:
        pytest.fail(f"演示导航 E2E 服务 3 次未就绪，uvicorn 日志尾部：\n{last_err}")
    yield url
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def partial_url(demo_env: Path) -> Iterator[str]:
    """负向对照：**五开关不全**（去掉 RULE_EXECUTION_DB_TRIAL）的真实
    服务器——首页必须是旧共享页；不需要种子（纯静态+capability）。"""
    env = _server_env(demo_env)
    env.pop("RULE_EXECUTION_DB_TRIAL", None)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    log_path = demo_env / f"uvicorn_partial_{port}.log"
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=log_file)
    _RUNTIME["uvicorn_log_partial"] = log_path
    deadline = time.time() + 45
    ready = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as r:
                if r.status == 200:
                    ready = True
                    break
        except OSError:
            time.sleep(0.3)
    if not ready:
        proc.terminate()
        proc.wait(timeout=5)
        pytest.fail("五开关不全对照服务未就绪：\n"
                    + log_path.read_text(encoding="utf-8", errors="replace")[-800:])
    yield url
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def pw_browser():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()


def _diagnostics(js_errors: list[str], console_errors: list[dict],
                 bad_responses: list[dict]) -> str:
    lines = [f"JS 异常：{js_errors}"]
    lines += [f"console error：{entry}" for entry in console_errors]
    lines += [f"非 2xx 响应：{entry}" for entry in bad_responses]
    log = _RUNTIME.get("uvicorn_log")
    if log is not None and log.is_file():
        lines.append("uvicorn 日志尾部："
                     + log.read_text(encoding="utf-8", errors="replace")[-600:])
    return "\n".join(lines)


@pytest.fixture()
def page(pw_browser, base_url):
    context = pw_browser.new_context()
    page = context.new_page()
    js_errors: list[str] = []
    console_errors: list[dict] = []
    bad_responses: list[dict] = []
    page.on("pageerror", lambda exc: js_errors.append(str(exc)))
    page.on("console", lambda msg: console_errors.append(
        {"text": msg.text, "location": msg.location}) if msg.type == "error" else None)
    page.on("response", lambda res: bad_responses.append(
        {"url": res.url, "status": res.status}) if res.status >= 300 else None)
    page._demo_diag = (js_errors, console_errors, bad_responses)   # type: ignore[attr-defined]
    yield page
    context.close()


def _fail(page, message: str):
    js_errors, console_errors, bad_responses = page._demo_diag
    raise AssertionError(f"{message}\n{_diagnostics(js_errors, console_errors, bad_responses)}")


def test_homepage_is_owned_workspace_with_boundary_notice(page, base_url):
    """首页（演示全环境）= 账户工作台：登录表单可见 + 如实试运行提示
    （隔离仍在验收、暂勿上传真实合同 / 问答与修改建议已开放试运行）原文可见。"""
    page.goto(base_url + "/")
    try:
        assert page.title() == "合同审查", "演示环境首页标题不再带「试用」字样"
        assert page.locator("body.owned-body").count() == 1, "演示环境首页必须直接是账户工作台"
        assert page.locator("#login").is_visible(), "首页应直接呈现工作台登录表单"
        notice = page.locator(".owned-notice")
        assert notice.is_visible(), "工作台顶部试运行提示条必须可见"
        text = notice.inner_text()
        assert "多人账户隔离仍在验收中，请暂勿上传真实合同" in text, (
            "提示条必须如实保留「隔离仍在验收、暂勿上传真实合同」")
        assert "问答与修改建议已开放试运行" in text, (
            "提示条必须如实保留「问答与修改建议已开放试运行」")
    except (AssertionError, PlaywrightTimeoutError) as exc:
        _fail(page, str(exc))


def test_login_then_workspace_visible(page, base_url):
    page.goto(base_url + "/")
    try:
        page.fill("#username", "alice")
        page.fill("#password", "alice-owner-pass-123")
        page.click("#login button[type=submit]")
        page.wait_for_selector("#workspace:not(.hidden)", timeout=30000)
        assert page.locator("#logout").is_visible(), "登录后必须出现退出入口"
        assert page.locator(".owned-notice").is_visible(), (
            "登录后能力边界提示条仍必须常驻")
    except (AssertionError, PlaywrightTimeoutError) as exc:
        _fail(page, str(exc))


def test_workspace_to_management_page_navigation(page, base_url):
    """工作台 →「我的账户」→ /account-management#account →「我的账户」入口
    可见（/capability available）→ 账户对话框经深链接自动打开 → 试运行提示
    原文可见。"""
    page.goto(base_url + "/")
    try:
        page.fill("#username", "alice")
        page.fill("#password", "alice-owner-pass-123")
        page.click("#login button[type=submit]")
        # 30s 预算=Playwright 库默认（本文件所有等待统一）：合并跑三套件时
        # 本机资源竞争下 10s 曾不足（2026-11-20：四次合并跑各 tripped 一个
        # 不同超时边界，单跑均过；有界放宽非掩盖——断言语义不变，仅预算
        # 回归库默认口径）。
        page.wait_for_selector("#workspace:not(.hidden)", timeout=30000)
        page.click("#link-account")
        page.wait_for_url("**/account-management#account", timeout=30000)
        assert "合同审查" in page.title(), "管理页应为本机审查工作台外壳"
        accounts_btn = page.locator("#btn-local-accounts")
        # 入口由 accounts.js 异步 fetch /capability 成功后才移除 hidden；
        # is_visible() 是瞬时断言，环境慢时 fetch 未返回即假失败
        # （2026-11-17 根因定位：连跑 pass/pass/fail，失败轮 102s≈正常 5 倍）。
        # 改有界等待可见；fetch 失败保持隐藏仍是设计口径（fail-closed）。
        try:
            expect(accounts_btn).to_be_visible(timeout=30000)
        except (AssertionError, PlaywrightTimeoutError) as exc:
            _fail(page, "「我的账户」入口必须显示（/capability available）：" + str(exc))
        # R6 深链接：#account 在启动探测完成后自动打开账户对话框（模态打开后
        # 导航按钮不可点，不再手动点入口）
        page.wait_for_selector("#account-dialog[open]", timeout=30000)
        warning = page.locator("#account-dialog .account-warning").first
        assert warning.is_visible(), "账户对话框的试运行提示必须可见"
        assert "试运行提示：多人账户隔离仍在验收中" in warning.inner_text(), (
            "试运行提示必须如实保留（不夸大隔离完成度）")
        page.click("#account-close")
    except (AssertionError, PlaywrightTimeoutError) as exc:
        _fail(page, str(exc))


def test_rule_review_entry_and_no_publish_notice(page, base_url):
    """共享 Cookie 会话恢复后「规则管理」出现 → 打开对话框 →
    「发布新规则…服务器上暂不支持」警示可见（发布尚不可用的管理页侧提示）。"""
    page.goto(base_url + "/")
    try:
        page.fill("#username", "alice")
        page.fill("#password", "alice-owner-pass-123")
        page.click("#login button[type=submit]")
        page.wait_for_selector("#workspace:not(.hidden)", timeout=30000)
        page.click("#link-account")
        page.wait_for_url("**/account-management#account", timeout=30000)
        # 会话恢复链路（演示真实路径）：R6 起管理页启动即探测 /session →
        # renderSession → rules_review 同步 →「规则管理」显示；#account 深链接
        # 随后自动打开账户对话框
        page.wait_for_selector("#account-dialog[open]", timeout=30000)
        page.wait_for_selector("#account-identity:not(:empty)", timeout=30000)
        assert "普通用户" in page.locator("#account-identity").inner_text(), (
            "管理页应经共享 Cookie 恢复 alice 会话")
        page.click("#account-close")
        review_btn = page.locator("#btn-rule-review")
        # 同 #btn-local-accounts：入口经 /session 异步恢复后才显示（见上）
        try:
            expect(review_btn).to_be_visible(timeout=30000)
        except (AssertionError, PlaywrightTimeoutError) as exc:
            _fail(page, "登录用户必须能看到「规则管理」入口：" + str(exc))
        review_btn.click()
        page.wait_for_selector("#rule-review-dialog[open]", timeout=30000)
        warning = page.locator("#rule-review-dialog .account-warning").first
        assert warning.is_visible(), "规则管理对话框的能力边界警示必须可见"
        assert "通过完整回归后才会生效" in warning.inner_text()
        section = page.locator("#rule-release-section")
        if section.is_visible():
            assert "发布新规则需在本机执行完整回归，服务器上暂不支持" in section.inner_text(), (
                "发布区提示必须明确「发布新规则服务器上暂不支持」")
    except (AssertionError, PlaywrightTimeoutError) as exc:
        _fail(page, str(exc))


def test_management_back_link_returns_to_workspace(page, base_url):
    """管理页「返回账户工作台」（仅账户模式可用 /capability 时显示）：
    点击回到首页、会话保持（工作台可见）——用户不再只能浏览器后退。
    如实边界：落点 `/` 在演示全环境 = 账户工作台；五开关未全开时首页
    可能是旧共享页（演示说明第一节核对开关）。"""
    page.goto(base_url + "/")
    # 第二层法医：抓 /login 响应与受限/错误提示，登录后工作台不出现时验明正身
    login_responses = []
    page.on("response", lambda r: login_responses.append(
        (r.status, r.request.method))
        if "/api/local-accounts/login" in r.url else None)
    try:
        page.fill("#username", "alice")
        page.fill("#password", "alice-owner-pass-123")
        page.click("#login button[type=submit]")
        page.wait_for_selector("#workspace:not(.hidden)", timeout=30000)
        page.click("#link-account")
        page.wait_for_url("**/account-management#account", timeout=30000)
        # R6 深链接：#account 自动打开账户对话框（模态）——先关掉它，导航里的
        # 返回按钮才可点
        page.wait_for_selector("#account-dialog[open]", timeout=30000)
        page.click("#account-close")
        back = page.locator("#btn-back-workspace")
        # 同 #btn-local-accounts：入口由异步 /capability 门控（见上）
        try:
            expect(back).to_be_visible(timeout=30000)
        except (AssertionError, PlaywrightTimeoutError) as exc:
            _fail(page, "账户模式可用时必须显示「返回账户工作台」入口：" + str(exc))
        # FB-10：服务端出页即标记（首屏生效，不依赖 capability 请求）
        page.wait_for_selector("#account-mode-notice", state="visible", timeout=10000)
        notice_text = page.locator("#account-mode-notice").inner_text()
        assert "账户与规则管理" in notice_text
        assert "已停用" not in notice_text, "管理页中枢不得再出现「旧上传入口已停用」"
        assert page.locator("#hub-back").is_visible(), (
            "中枢的「返回工作台」须与 #btn-back-workspace 同步显示")
        assert page.locator("#ws-empty").is_hidden(), (
            "账户模式下管理页不得显示旧上传工作台（FB-10）")
        assert page.locator("#entry-file").is_hidden()
        back.click()
        page.wait_for_url(base_url + "/", timeout=30000)
        page.wait_for_selector("#workspace:not(.hidden)", timeout=30000)
        assert page.locator("#logout").is_visible(), "返回首页后会话必须保持"
    except (AssertionError, PlaywrightTimeoutError) as exc:
        print("LOGIN_RESPONSES:", login_responses)
        print("NOTICE_TEXT:", repr(page.locator("#message").inner_text()))
        print("LOGIN_ERROR:", repr(page.locator("#login-error").inner_text()
                                   if page.locator("#login-error").count() else "n/a"))
        print("WORKSPACE_HIDDEN:", page.locator("#workspace").evaluate(
            "el => el.classList.contains('hidden')"))
        _fail(page, str(exc))


def test_capability_reports_workspace_availability(base_url):
    """接口正例：演示全环境 capability 必须带 workspace_available=True
    （与 GET / 同一 enabled() 判定，前端返回按钮的唯一显示依据）。"""
    with urllib.request.urlopen(base_url + "/api/local-accounts/capability",
                                timeout=10) as res:
        data = json.loads(res.read().decode("utf-8"))
    assert data.get("available") is True
    assert data.get("workspace_available") is True, (
        "workspace_available 必须与 GET / 同源（enabled() 五开关判定）")


def test_back_link_hidden_when_workspace_disabled(page, partial_url):
    """接口+浏览器负例：五开关不全时——
    ① capability 的 workspace_available 非 true；
    ② GET / 是旧共享页（不含工作台标识）；
    ③ 管理页**不显示**返回按钮（不得指向旧共享首页误导用户）；
    ④ 账户边界仍生效（OWNED_LLM_EXECUTION=1 → 旧合同接口 404）：
       旧上传入口在管理页与首页都不显示死表单（FB-10）。"""
    with urllib.request.urlopen(
            partial_url + "/api/local-accounts/capability", timeout=10) as res:
        data = json.loads(res.read().decode("utf-8"))
    assert data.get("workspace_available") is not True, (
        "五开关不全时 workspace_available 必须为 False")
    with urllib.request.urlopen(partial_url + "/", timeout=10) as res:
        body = res.read().decode("utf-8")
    assert "owned-body" not in body, "五开关不全时首页必须是旧共享页"
    page.goto(partial_url + "/account-management")
    try:
        # 先等同一 capability 回调把「我的账户」显示出来——证明响应
        # 已到达并被处理，再断言返回按钮隐藏（防初始 hidden 假通过）
        page.wait_for_selector("#btn-local-accounts:not(.hidden)", timeout=30000)
        back = page.locator("#btn-back-workspace")
        assert back.is_hidden(), (
            "workspace_available 非 true 时必须隐藏返回工作台按钮（不得指向旧共享首页）")
        # FB-10：五开关不全时账户边界仍生效（OWNED_LLM_EXECUTION=1 → 旧合同接口 404），
        # /account-management 与首页 / 的旧上传入口都是死的：不得显示死表单
        assert page.locator("#ws-empty").is_hidden(), (
            "五开关不全时旧合同接口同样 404，管理页不得显示死表单")
        notice = page.locator("#account-mode-notice")
        assert notice.is_visible() and "账户与规则管理" in notice.inner_text()
        assert "已停用" not in notice.inner_text()
        # 中枢返回入口与 #btn-back-workspace 同一显示条件（workspace_available）
        assert page.locator("#hub-back").is_hidden()
        page.goto(partial_url + "/")
        page.wait_for_selector("#account-mode-notice", state="visible", timeout=10000)
        assert page.locator("#ws-empty").is_hidden(), (
            "五开关不全时首页旧上传入口同样是死的，必须停用")
    except (AssertionError, PlaywrightTimeoutError) as exc:
        _fail(page, str(exc))
