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

如实边界：主路径用例不含合同上传；上传→处理→本人查看由第二个用例
单独覆盖——使用**明确标记的本机合成假回答器**（HTTP 客户端在服务进
程内被替身整体替换，请求不出本机、不出网；合成密钥+合成响应；
API_BASE 须为 transport 允许列表内的真实域名但不会被拨号），
**假回答器结果不是真实 AI 审查**，仅验证上传→处理→本人查看的产品链
路与调用账本记录；也不构成网络隔离证明。甲/乙交叉可见性的强断言
（有数据形态）由 test_owned_workspace_e2e 离线种子用例覆盖；管理员
密码与用户密码均为合成临时值。依赖 playwright+chromium，未安装整体
skip。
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
    # 脚本 一b.1：离线引导管理员（服务未启动时执行）；幂等（模块内
    # 其他夹具可能已先行引导——重复引导明确拒绝，此处续用）
    from app.services.account_store import AccountStore, AuthorizationError

    try:
        AccountStore(demo_db_path).bootstrap_admin(
            "admin", "演示管理员", _ADMIN_PASSWORD)
    except AuthorizationError:
        pass  # 已初始化（幂等续用）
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
def page(pw_browser):
    """独立浏览器 context（不绑定特定服务——URL 由各用例自携）。"""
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



# —— 上传→处理→本人查看（本机合成假回答器；结果非真实 AI）——

# 明确标记的本机合成假回答器服务包装：HTTP 客户端在服务进程内被替身
# 整体替换——**请求不出本机**（FakeClient 忽略 URL，纯内存合成响应；
# API_BASE 仅须通过 transport 允许列表校验，真实域名不会被拨号）；
# 合成密钥。**其结果不是真实 AI 审查**。
_FAKE_RESPONDER_WRAPPER = '''
# 本机合成假回答器（演示专用；不出网）：httpx 客户端被本进程内替身替换
import sys
root = sys.argv[2]
sys.path.insert(0, root)
from app.services import llm_ask, owned_llm_transport


class FakeResponse:
    status_code = 200
    def json(self):
        return {"choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


class FakeClient:
    """合成替身（不出网）：忽略 URL，直接返回内存合成响应。"""
    def __init__(self, **kwargs):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def post(self, *args, **kwargs):
        return FakeResponse()


_CALLS_LOG = sys.argv[3]
_CALLS = [0]


class FakeClient:
    """合成替身（不出网）：忽略 URL，直接返回内存合成响应；**每次命中
    追加记录到本机计数文件**——证明指定模型调用实际命中替身。"""
    def __init__(self, **kwargs):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def post(self, *args, **kwargs):
        _CALLS[0] += 1
        with open(_CALLS_LOG, "w", encoding="utf-8") as f:
            f.write(str(_CALLS[0]))
        return FakeResponse()


owned_llm_transport.httpx.Client = FakeClient
llm_ask._deepseek_key = lambda: "synthetic-key"
llm_ask._zhipu_key = lambda: None
llm_ask._xai_key = lambda: None
import uvicorn
from app.main import app
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
'''


@pytest.fixture(scope="module")
def fake_responder(demo_base: Path) -> Iterator[dict[str, Path | str]]:
    """合成假回答器服务（演示专用）：**独立临时账户库**（与主路径服
    务完全隔离——独立库文件、独立浏览器 context、独立服务进程），
    先离线引导并**断言库文件存在**（503 根因修复：LocalRuleTrial
    Middleware 对缺失库文件抛 503——服务启动前必须完成脚本 一b.1 的
    离线引导），再离线初始化上传所需品类基线与上传演示用户（官方
    RuleVersionStore/create_active_account 口径），最后启动服务。
    返回 {"url", "db", "calls"}（calls=替身命中计数文件，证明指定调
    用实际命中替身）。"""
    from app.services.account_store import AccountStore
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    from tests.helpers import create_active_account

    upload_db = demo_base / "upload-account.sqlite"  # 独立库（不与主路径共享）
    AccountStore(upload_db).bootstrap_admin(
        "admin", "演示管理员", _ADMIN_PASSWORD)
    assert upload_db.is_file(), (
        "离线引导后账户库必须存在（缺失会触发 /health 503 掩码）")
    admin_token = AccountStore(upload_db).login("admin", _ADMIN_PASSWORD)
    # 上传链路所需品类基线（官方离线口径；procurement 足够）
    rules = RuleVersionStore(AccountStore(upload_db))
    rules.initialize(admin_token, "procurement",
                     capture_rule_snapshot("procurement").config_bytes)
    # 上传演示用户（永久密码，离线创建——不经 UI 建户）
    create_active_account(AccountStore(upload_db), admin_token,
                          "demoupload", "上传演示用户",
                          "DemoUpload#2026pass", "user")
    calls_log = demo_base / "fake_responder_calls.txt"
    calls_log.write_text("0", encoding="utf-8")
    # 启动合成假回答器服务（白名单环境；无真实密钥）；**ACCOUNT_DB_
    # PATH 必须指向独立库**（503 根因：指向不存在/错误库文件会被中间
    # 件以掩码文案拒绝）
    env = _server_env(demo_base)
    env["ACCOUNT_DB_PATH"] = str(upload_db)
    env["STORE_DB_PATH"] = str(demo_base / "upload-reviews.sqlite")
    env.update(DEEPSEEK_MODEL_REVIEW="deepseek-v4-flash",
               DEEPSEEK_API_BASE="https://api.deepseek.com",
               ZHIPU_API_KEY="", XAI_API_KEY="")
    forbidden = [key for key in env
                 if "API_KEY" in key.upper() and env[key] != ""]
    assert not forbidden, f"环境不得含真实密钥：{forbidden}"
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    wrapper = demo_base / "fake_responder_server.py"
    wrapper.write_text(_FAKE_RESPONDER_WRAPPER, encoding="utf-8")
    log_path = demo_base / f"uvicorn_fake_{port}.log"
    with log_path.open("w", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(wrapper), str(port),
             str(ROOT), str(calls_log)], cwd=str(ROOT), env=env,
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
                pytest.fail("假回答器服务提前退出：\n"
                            + log_path.read_text(
                                encoding="utf-8", errors="replace")[-1500:])
            time.sleep(0.3)
    if not ready:
        proc.terminate()
        proc.wait(timeout=5)
        pytest.fail("假回答器服务未就绪：\n"
                    + log_path.read_text(
                        encoding="utf-8", errors="replace")[-1500:])
    yield {"url": url, "db": upload_db, "calls": calls_log}
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def test_demo_upload_processing_view_with_local_fake_responder(
        page, fake_responder):
    """浏览器真实上传虚构合同 → 合成假回答器处理 → 本人查看（M0 链路
    补全；**结果为合成测试，不是真实 AI**；替身拦截仅证明本测试环境，
    不构成产品网络隔离声明）。

    - 独立临时账户库与浏览器 context（与主路径服务互不共享库/状态）；
    - 假回答器明确标记（包装脚本/类名/本文档）：HTTP 客户端在服务进
      程内被替身替换，请求不出本机；合成密钥；**替身命中计数文件**证
      明指定模型调用实际命中替身；调用账本记录并断言 outcome=success
      （合成密钥对真实网络不可能成功——success 即命中替身的证据）。
    """
    import sqlite3

    from contextlib import closing as _closing

    fake_url = str(fake_responder["url"])
    upload_db = Path(str(fake_responder["db"]))
    calls_log = Path(str(fake_responder["calls"]))
    fictional = (
        "【虚构合同 · 演示专用】\n"
        "采购合同（虚构）：甲方（虚构买方）向乙方（虚构卖方）采购办公设备"
        "一批，合同总额壹佰万元整。乙方应在验收合格后十日内交付，甲方应在"
        "收货后十日内支付合同总价款。双方约定以验收清单逐项验收，未通过验"
        "收的，乙方应在五日内更换或修复。本合同文本为演示合成的虚构内容，"
        "不对应任何真实主体或交易。")

    # —— 登录上传演示用户（永久密码，离线创建）——
    _home_login(page, fake_url, "demoupload", "DemoUpload#2026pass")

    # —— 浏览器真实上传（粘贴虚构正文；当次 /contracts/upload 响应
    # 断言 status=uploaded 且携带 review_id）——
    page.select_option("#category", "procurement")
    page.locator("#stance").select_option(index=1)  # 首个允许立场
    page.fill("#text", fictional)
    with page.expect_response(
            lambda r: r.url.endswith("/api/local-accounts/contracts/upload"),
            timeout=30000) as upload_response:
        page.click("#submit")
    assert upload_response.value.ok, "上传请求必须成功"
    upload_payload = upload_response.value.json()
    assert upload_payload.get("status") == "uploaded", (
        f"上传应直接受理（无类型确认分支）：{upload_payload}")
    review_id = upload_payload.get("review_id")
    assert review_id, "上传必须返回审查任务标识"

    # —— 处理 → 完成：假回答器即时返回，详情状态轮询至「审查已完成」
    page.wait_for_selector("#detail:not(.hidden)", timeout=15000)
    page.wait_for_function(
        "document.querySelector('#detail-status') && "
        "document.querySelector('#detail-status').textContent."
        "includes('审查已完成')", timeout=60000)

    # —— 详情**外壳**渲染断言（独立审核②，复核后收窄口径）：标题=
    # 服务端命名、完成状态、导出入口可用；**#items 审查条目内容未断
    # 言**（合成替身响应 "{}"，条目内容渲染未验证——不得据此声称审
    # 查发现内容已核）——
    assert "粘贴合同" in page.locator("#detail-title").inner_text(), (
        "详情标题必须渲染服务端命名的文件名")
    assert page.locator("#export-actions").is_visible(), (
        "done 形态必须渲染导出操作（详情内容实际渲染）")

    # —— 本人查看：等待本次会话 /contracts 列表加载并渲染行后断言
    # （独立审核①同款绑定——不以未加载列表为据）——
    page.wait_for_selector("#history >> text=粘贴合同.txt", timeout=15000)

    # —— 替身命中证明（独立审核③）：计数文件 ≥1——指定模型调用实
    # 际命中进程内替身（httpx.Client 被整体替换；真实网络未被拨号）
    hits = int(calls_log.read_text(encoding="utf-8").strip() or "0")
    assert hits >= 1, "指定模型调用必须命中合成替身（命中计数 ≥1）"

    # —— 账本核对（独立库直查）：该审查任务的模型调用 outcome=
    # success——合成密钥对真实网络不可能成功，success 即命中替身证据
    with _closing(sqlite3.connect(upload_db)) as db:
        rows = db.execute(
            "SELECT node, outcome FROM owned_llm_attempts a "
            "JOIN owned_review_jobs j ON j.id=a.job_id "
            "WHERE j.review_id=?", (review_id,)).fetchall()
    assert any(node == "model_review" and outcome == "success"
               for node, outcome in rows), (
        f"账本必须存在 model_review success 记录（合成替身）：{rows}")

    # —— 交叉负例（独立审核①+复核②）：admin 登录后等待**本次会话**
    # 列表响应与渲染，断言对方条目不存在；详情拒绝须**带本会话
    # csrf_token** 并精确断言 404（无令牌的 403/服务器 500 都不是归属
    # 拒绝的证据）——
    page.click("#logout")
    page.wait_for_selector("#login", timeout=15000)
    page.goto(fake_url + "/", wait_until="domcontentloaded")
    page.fill("#username", "admin")
    page.fill("#password", _ADMIN_PASSWORD)
    with page.expect_response(
            lambda r: r.url.endswith("/api/local-accounts/login"),
            timeout=15000) as login_response, page.expect_response(
            lambda r: r.url.endswith("/api/local-accounts/contracts")
            and r.request.method == "GET",
            timeout=15000) as list_response:
        page.click("#login button[type=submit]")
    assert login_response.value.ok, "admin 登录必须成功"
    admin_csrf = login_response.value.json()["csrf_token"]
    assert admin_csrf, "登录响应必须携带会话 csrf_token"
    assert list_response.value.ok, "本次会话列表请求必须成功"
    admin_list = list_response.value.json()
    admin_rows = json.dumps(admin_list, ensure_ascii=False)
    assert review_id not in admin_rows and "粘贴合同.txt" not in admin_rows, (
        "admin 的本次会话列表不得包含他人审查条目")
    page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)
    # 本人列表（同会话同令牌）必须 200——证明令牌有效、请求形态正确
    own_list = page.request.get(
        fake_url + "/api/local-accounts/contracts",
        headers={"X-CSRF-Token": admin_csrf})
    assert own_list.status == 200, (
        f"带令牌的本人列表必须 200（实际 {own_list.status}）——"
        "排除令牌缺失导致的假拒绝")
    # 对方详情拒绝：admin 带有效令牌请求他人审查详情 → 精确 404
    # （403=令牌/回环层拦截、5xx=服务器错误——都不是归属拒绝的证据）
    detail_response = page.request.get(
        fake_url + "/api/local-accounts/contracts/" + str(review_id),
        headers={"X-CSRF-Token": admin_csrf})
    detail_body = detail_response.text()[:200]
    assert detail_response.status == 404, (
        f"admin 带令牌请求他人审查详情必须 404（实际 "
        f"{detail_response.status}：{detail_body}）")
