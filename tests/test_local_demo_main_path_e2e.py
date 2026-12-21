# -*- coding: utf-8 -*-
"""M0 演示主路径 E2E（按 docs/local-demo-script-20261116.md 顺序；合成隔离临时库）。

补缺口（本块核对结论）：既有集成测试从 /account-management 直入
（明确不声称首页导航）；导航 E2E 的用户/基线由**离线种子**预置（非
UI 建账户/UI 初始化基线）——演示脚本的完整用户可见主路径此前无覆盖：

  隔离全新临时库 + 白名单环境（无模型密钥，断言无密钥类变量）→
  离线引导管理员（脚本 一b.1）→ 启动服务 →
  ① 首页=工作台（标题/登录表单/如实试运行提示条原文）；
  ② 管理员在**工作台首页**登录（此前从未测过）→「我的账户」→
     管理页 → 账户管理对话框（试运行提示原文）→ UI 建演示用户甲/乙；
  ③ 规则管理对话框（「通过完整回归后才会生效」）→ UI **逐品类**初始化
     基线（「【品类名】规则基线已初始化，新审查即可使用。」×4——FB-04 带品类名）；
  ④「返回账户工作台」链接回首页（会话保持）→ 登出；
  ⑤ 甲首登改密（临时密码→新密码，真实接口断言）→ 重登 → 工作台可见；
  ⑥ 乙同流程 → 甲/乙各自历史列表为空。

如实边界：主路径用例不含合同上传；上传→处理→本人查看由第二个用例
单独覆盖——使用**明确标记的本机合成假回答器**（**指定的模型 httpx
调用**被进程内替身拦截，不经真实网络拨号；不声称进程/系统级无外发；
合成密钥+合成响应；
API_BASE 须为 transport 允许列表内的真实域名但不会被拨号），
**假回答器结果不是真实 AI 审查**，仅验证上传→处理→本人查看的产品链
路与调用账本记录；也不构成网络隔离证明。第三个用例补**真实文件上传
分支**（临时虚构 .txt 文件）并在合法确定合成响应下断言 `#items` 审查
条目可见的具体标记（规则档位/法条 note/评分卡封顶）。甲/乙交叉可见
性的强断言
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

from tests.helpers import candidate_check  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_ADMIN_PASSWORD = "DemoAdmin#2026"
_CATEGORIES = ("procurement", "lease", "nda", "technical_service")
# 采购基线 12 条（仓库 config/checklist_procurement.yaml 条目编号）：候选回归沙箱内
# 活配置=被测候选（可能多出新增条目），基线内容断言按基线条目集合过滤
_PROCUREMENT_BASELINE_IDS = frozenset({
    "subject", "subject_matter", "payment", "term", "breach", "confidentiality", "ip",
    "jurisdiction", "termination", "unfair_terms", "governing_law", "signature"})
# FB-04：成功提示带品类显示名（label 来自 config/checklist_*.yaml 单一权威）
_CATEGORY_LABELS = {"procurement": "采购合同", "lease": "租赁合同",
                    "nda": "保密协议（NDA）", "technical_service": "技术服务"}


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
    """脚本 二.3：工作台右上角「我的账户」→ 管理页。

    R6 深链接：`#account` 在管理页启动探测完成后自动打开账户对话框——
    调用方只需等 `#account-dialog[open]`，不再手动点导航入口（模态打开后
    导航按钮本来就不可点）。"""
    page.click("#link-account")
    page.wait_for_url("**/account-management#account", timeout=15000)
    page.wait_for_selector("#account-dialog[open]", timeout=30000)


def test_demo_script_main_path_from_workspace_home(page, base_url,
                                                   demo_db_path):
    """演示脚本 一b+二 的用户可见主路径（顺序执行，单服务单浏览器）。"""
    # ---- ① 首页=工作台 + 如实试运行提示条原文（脚本 二.1/四.1）----
    page.goto(base_url + "/", wait_until="domcontentloaded")
    assert page.title() == "合同审查", "演示环境首页标题不再带「试用」字样"
    assert page.locator("body.owned-body").count() == 1, "演示环境首页必须是账户工作台"
    assert page.locator("#login").is_visible(), "首页必须呈现登录表单"
    notice = page.locator(".owned-notice")
    assert notice.is_visible(), "顶部试运行提示条必须可见"
    notice_text = notice.inner_text()
    assert "多人账户隔离仍在验收中，请暂勿上传真实合同" in notice_text
    assert "问答与修改建议已开放试运行" in notice_text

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
    warning = page.locator("#account-dialog .account-warning").first
    assert "试运行提示：多人账户隔离仍在验收中" in warning.inner_text(), (
        "账户对话框试运行提示原文必须可见（脚本 四.2）")
    page.get_by_text("演示管理员 · 管理员").wait_for(timeout=15000)
    # FB-02：高危操作二次确认弹窗——Playwright 默认 dismiss 会取消建户；
    # 自动接受并记录文案（后续断言确认窗出现且明示操作对象）
    dialog_messages: list[str] = []

    def _handle_dialog(dialog) -> None:
        dialog_messages.append(dialog.message)
        dialog.accept()

    page.on("dialog", _handle_dialog)

    # ---- UI 建演示用户甲/乙（脚本 一b.2/三）----
    # R2 批次三 Tab 化：创建账户在「账户列表」Tab（仅管理员，默认落点=
    # 我的账户）
    page.locator("#account-tab-list-button").click()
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
        # FB-02：确认弹窗必须出现且明示操作对象与角色
        assert any(f"确认对账户【{username}】执行【创建账户（角色：普通用户）】" in message
                   for message in dialog_messages), (
            f"{username} 创建必须先弹确认窗（明示账号/角色）：{dialog_messages}")
        page.locator("#account-users").get_by_text(
            display).wait_for(timeout=15000)
    page.click("#account-close")

    # ---- ③ 规则审核对话框 + UI 逐品类初始化基线（脚本 一b.3/四.3）----
    # 独立审核修复：成功文案不随请求清空——每品类必须以 expect_response
    # 等待**当次** /rules/initialize 真实响应并校验 ok+category，不得
    # 以残留文案假通过；循环后经临时库核对四基线均持久化
    page.click("#btn-rule-review")
    page.wait_for_selector("#rule-review-dialog[open]", timeout=10000)
    # R3 批次三 Tab 化：初始化基线在「初始化基线」Tab（仅管理员）
    page.locator("#rule-tab-init").click()
    rule_warning = page.locator("#rule-review-dialog .account-warning").first
    assert "通过完整回归后才会生效" in rule_warning.inner_text(), (
        "规则管理对话框能力边界警示原文必须可见")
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
        # FB-04：成功提示必须带品类显示名（不再是固定文案）
        page.get_by_text(
            f"【{_CATEGORY_LABELS[category]}】规则基线已初始化，新审查即可使用。"
        ).wait_for(timeout=15000)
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
    # password=1，工作台对其**不展示**，顶部 #message 给「首次登录请先修改
    # 密码：点右上角「我的账户」…」指引——首登后经管理页账户对话框改密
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
        page.get_by_text("首次登录请先修改密码：点右上角「我的账户」").wait_for(
            timeout=15000)
        page.wait_for_timeout(500)  # 会话写入后管理页可经 Cookie 恢复
        _open_management(page, base_url)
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
        # 空态说明由 /contracts 返回后异步渲染：先等到它出现再读全文
        history.get_by_text("还没有审查记录").wait_for(timeout=15000)
        history_text = history.inner_text()
        # R6 首次使用引导：空历史显示一行说明，且没有任何历史条目按钮
        assert "还没有审查记录，上传第一份合同后会显示在这里。" in history_text, (
            f"{username} 未上传合同，历史列表应显示空态说明（本主路径不含上传）")
        assert page.locator("#history .owned-history-item").count() == 0, (
            f"{username} 未上传合同，历史列表不得出现任何条目")
        page.click("#logout")
        page.wait_for_selector("#login", timeout=15000)



# —— 上传→处理→本人查看（本机合成假回答器；结果非真实 AI）——

# 明确标记的本机合成假回答器服务包装：**指定的模型 httpx 调用**被服务
# 进程内替身拦截（FakeClient 忽略 URL，纯内存合成响应，不经真实网络
# 拨号；API_BASE 仅须通过 transport 允许列表校验）——不声称进程/系统
# 级无外发；合成密钥。**其结果不是真实 AI 审查**。
_FAKE_RESPONDER_WRAPPER = '''
# 本机合成假回答器（演示专用）：指定模型 httpx 调用被进程内替身拦截。
# 合成响应为**合法确定的评分卡 JSON**（过 parse_model_payload/无禁语/
# naming_complete——summary 点名「价款与支付」）：非真实 AI 输出，仅用于
# 确定性验证产品链路与 #items 条目渲染。质量/异议层收到同一载荷会按
# 各自解析口径软降级（不影响 done 状态与规则条目）。
import json as _json
import sys
root = sys.argv[2]
sys.path.insert(0, root)
from app.services import llm_ask, owned_llm_transport

_SCORECARD = {
    "summary": "规则审查发现价款与支付条款存在背靠背付款安排，建议调整后再签署。",
    "segments": [
        {"key": "A", "score": 12, "comment": "主体信息完整。"},
        {"key": "B", "score": 24, "comment": "标的与期限明确。"},
        {"key": "C", "score": 8, "comment": "价款与支付条款存在背靠背付款安排。"},
        {"key": "D", "score": 16, "comment": "违约与解除条款可见。"},
        {"key": "E", "score": 14, "comment": "公平性与权利归属条款可见。"},
        {"key": "F", "score": 10, "comment": "争议解决与适用法律明确。"},
        {"key": "G", "score": 10, "comment": "签署要件完整。"},
    ],
}
_CONTENT = _json.dumps({"scorecard": _SCORECARD}, ensure_ascii=False)

_CALLS_LOG = sys.argv[3]
_CALLS = [0]


class FakeResponse:
    status_code = 200
    def json(self):
        return {"choices": [{"message": {"content": _CONTENT}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


class FakeClient:
    """合成替身：忽略 URL，直接返回内存合成响应（不经真实网络拨号）；
    **每次命中追加记录到本机计数文件**——证明指定的模型 httpx 调用
    实际命中替身（不声称进程内其他路径无外发）。"""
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
    - 假回答器明确标记（包装脚本/类名/本文档）：**指定的模型 httpx 调
      用**在服务进程内被替身拦截（不经真实网络拨号；不声称进程/系统级
      无外发）；合成密钥；**替身命中计数文件**证明指定模型调用实际命
      中替身；调用账本记录并断言 outcome=success（合成密钥对真实网络
      不可能成功——success 即命中替身的证据）。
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
    # 断言 status=uploaded 且携带 review_id）。上传前读取替身命中计数
    # （module 级文件；与文件上传用例同口径——完成后须**严格增加**——
    # 用例执行顺序不构成「首个命中者」假设）——
    hits_before = int(calls_log.read_text(encoding="utf-8").strip() or "0")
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
    # 服务端命名、完成状态、导出入口可用；本用例**不断言 #items 条目
    # 内容**——#items 具体标记由第三用例（文件上传分支 + 合法确定合成
    # 评分卡响应）单独验证——
    assert "粘贴合同" in page.locator("#detail-title").inner_text(), (
        "详情标题必须渲染服务端命名的文件名")
    assert page.locator("#export-actions").is_visible(), (
        "done 形态必须渲染导出操作（详情内容实际渲染）")

    # —— 本人查看：等待本次会话 /contracts 列表加载并渲染行后断言
    # （独立审核①同款绑定——不以未加载列表为据）——
    page.wait_for_selector("#history >> text=粘贴合同.txt", timeout=15000)

    # —— 替身命中证明（独立审核③+复核收紧）：计数**严格增加**——本
    # 次审查的指定模型 httpx 调用实际命中进程内替身（不经真实网络拨号；
    # 不声称进程内其他路径无外发）——
    hits_after = int(calls_log.read_text(encoding="utf-8").strip() or "0")
    assert hits_after > hits_before, (
        f"本次审查的指定模型调用必须命中合成替身（计数须严格增加："
        f"上传前 {hits_before} → 完成后 {hits_after}）")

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


# —— 确定性虚构合同（文件上传分支用；合成数据，非真实主体/交易）——
# 逐条对齐 config/checklist_procurement.yaml 规则：11 项确定性「通过」
# （法定代表人/型号/交付期限…完成交付/违约金/保密义务/知识产权/仲裁/
# 可以解除/验收标准/适用…法律/法定代表人：…（盖章）F-4 等价组），1 项
# 确定性「需关注」：payment 首位 hardline 规则「背靠背」（法释〔2024〕
# 11号 note）；刻意避开其余全部 need_attention 触发词与豁免词。
_FICTIONAL_FILE_CONTRACT = (
    "【虚构合同 · 演示专用（合成数据，非真实主体）】\n"
    "采购合同（虚构）\n"
    "甲方（虚构买方）：星辰演示科技有限公司\n"
    "法定代表人：张演示　统一社会信用代码：91110000DEMO00000X\n"
    "乙方（虚构卖方）：银河演示设备有限公司\n"
    "法定代表人：李演示　统一社会信用代码：91110000DEMO00001X\n"
    "\n"
    "一、货物名称：演示型打印设备，型号：DEMO-X100，数量拾台。\n"
    "二、交付期限：乙方应在验收合格后十日内完成交付。\n"
    "三、价款与支付：合同总价款壹佰万元整，甲方应在验收合格后十日内支付。\n"
    "四、付款安排：本合同采用背靠背付款条款。\n"
    "五、验收标准：双方按验收清单约定的验收标准逐项验收。\n"
    "六、违约责任：任何一方违约的，应向守约方支付违约金。\n"
    "七、保密：双方对合作中知悉的商业秘密承担保密义务。\n"
    "八、本合同相关成果的知识产权归属甲方。\n"
    "九、争议解决：因本合同发生争议，协商不成的，提交演示仲裁委员会仲裁。\n"
    "十、一方根本违约时，另一方可以解除合同。\n"
    "十一、本合同适用中华人民共和国法律。\n"
    "十二、签署：法定代表人：张演示（盖章）。\n"
    "（本文本为演示合成的虚构内容，不对应任何真实主体或交易。）\n"
)


def test_demo_file_upload_items_with_valid_synthetic_scorecard(
        page, fake_responder, tmp_path):
    """浏览器**真实文件上传分支**（临时虚构 .txt 文件）→ 合成假回答器
    （合法确定评分卡响应）→ 本人查看 → **#items 审查条目具体标记**验证
    （M0 补缺口：粘贴分支同端点文件形态此前未覆盖；#items 条目内容此前
    未验证）。**结果为合成测试，不是真实 AI**；替身拦截仅证明本测试环
    境，不构成产品网络隔离声明。

    - 上传文件名走 multipart `file`（区别粘贴分支的服务端命名）——
      详情标题/历史条目须为**上传文件名本身**；
    - `#items` 渲染规则执行条目（模型永不改规则档位）：确定性断言
      「价款与支付=需关注（法释〔2024〕11号 note+背靠背引句）」、
      「违约责任=通过」与 12 行条目数；
    - 合成评分卡响应合法确定（过 parse_model_payload/无禁语/
      naming_complete）：scorecard available=true、total=89（C 段扣分
      下限 + 任一需关注 89 封顶）、caps_applied 点名【价款与支付】；
    - 账本核对：全部 outcome=success（含 model_review）——合成密钥对
      真实网络不可能成功，success 即命中替身证据；**命中计数上传前后
      严格增加**（计数文件为 module 级，仅 ≥1 会沿用粘贴用例的存量命
      中，独立复核指出——须证明**本次**审查的指定模型 httpx 调用命中
      替身；不声称进程内其他路径无外发）。
    """
    from playwright.sync_api import expect

    fake_url = str(fake_responder["url"])
    upload_db = Path(str(fake_responder["db"]))
    calls_log = Path(str(fake_responder["calls"]))
    upload_name = "虚构采购合同-演示.txt"
    contract_file = tmp_path / upload_name
    contract_file.write_text(_FICTIONAL_FILE_CONTRACT, encoding="utf-8")

    # —— 登录上传演示用户（捕获会话 csrf_token，供 API 同源核对）——
    page.goto(fake_url + "/", wait_until="domcontentloaded")
    page.fill("#username", "demoupload")
    page.fill("#password", "DemoUpload#2026pass")
    with page.expect_response(
            lambda r: r.url.endswith("/api/local-accounts/login"),
            timeout=15000) as login_response:
        page.click("#login button[type=submit]")
    assert login_response.value.ok, "上传演示用户登录必须成功"
    user_csrf = login_response.value.json()["csrf_token"]
    assert user_csrf, "登录响应必须携带会话 csrf_token"
    page.wait_for_selector("#workspace:not(.hidden)", timeout=15000)

    # —— **真实文件上传分支**：multipart file（正文留空，两选一约束）。
    # 上传前读取替身命中计数（module 级文件——独立复核：仅 ≥1 会沿用粘
    # 贴用例的存量命中，完成后须**严格增加**才证明本次命中）——
    hits_before = int(calls_log.read_text(encoding="utf-8").strip() or "0")
    page.select_option("#category", "procurement")
    page.locator("#stance").select_option(index=1)  # 首个允许立场
    page.set_input_files("#file", str(contract_file))
    with page.expect_response(
            lambda r: r.url.endswith("/api/local-accounts/contracts/upload"),
            timeout=30000) as upload_response:
        page.click("#submit")
    assert upload_response.value.ok, "文件上传请求必须成功"
    upload_payload = upload_response.value.json()
    assert upload_payload.get("status") == "uploaded", (
        f"文件上传应直接受理：{upload_payload}")
    review_id = upload_payload.get("review_id")
    assert review_id, "文件上传必须返回审查任务标识"

    # —— 处理 → 完成：详情状态轮询至「审查已完成」——
    page.wait_for_selector("#detail:not(.hidden)", timeout=15000)
    page.wait_for_function(
        "document.querySelector('#detail-status') && "
        "document.querySelector('#detail-status').textContent."
        "includes('审查已完成')", timeout=60000)
    # 详情标题=**上传文件名本身**（文件分支区别于粘贴分支的服务端命名）
    assert page.locator("#detail-title").inner_text() == upload_name, (
        "文件上传分支的详情标题必须渲染上传文件名")
    assert page.locator("#export-actions").is_visible(), (
        "done 形态必须渲染导出操作")
    page.wait_for_selector(
        "#history >> text=" + upload_name, timeout=15000)

    # —— **#items 审查条目具体标记**（DOM 可见断言；规则执行产物，
    # 与模型无关）。行定位按 <strong> 条目名过滤（行 has_text 会因其他
    # 行引句含同名片段而命中多行）——
    items = page.locator("#items .owned-item")
    if candidate_check():
        # 候选回归沙箱内活配置=被测候选（条目集合/档位计数可能变）：主链路
        # 只钉基线下界与汇总横幅存在，不钉精确条数与文案（基线内容断言）
        page.wait_for_function(
            "document.querySelectorAll('#items .owned-item').length >= 12", timeout=15000)
        expect(page.locator(".owned-report-summary")).to_contain_text("审查项", timeout=15000)
    else:
        expect(items).to_have_count(20, timeout=15000)  # 12 规则 + 8 mc 注记（P2-2）
        # R4/FB-07 报告化：顶部档位汇总横幅（确定性口径：恰 1 需关注 + 11 通过
        # + 8 未找到=mc 缺失注记，P2-2 起缺失走「未找到」非「需关注」）
        # P1-05：汇总按 STATUS_ORDER 迭代（红线 0 也显式出现，合计=总数）
        expect(page.locator(".owned-report-summary")).to_contain_text(
            "共 20 条审查项：红线 0 · 需关注 1 · 未找到 8 · 通过 11 · 本类不适用 0",
            timeout=15000)

    def _item_row(name: str):
        return items.filter(has=page.locator("strong", has_text=name))

    expect(_item_row("价款与支付")).to_contain_text("需关注", timeout=15000)
    expect(_item_row("价款与支付")).to_contain_text(
        "法释〔2024〕11号", timeout=15000)
    expect(_item_row("价款与支付")).to_contain_text("背靠背", timeout=15000)
    expect(_item_row("违约责任")).to_contain_text("通过", timeout=15000)
    expect(_item_row("期限")).to_contain_text("通过", timeout=15000)
    expect(_item_row("期限")).to_contain_text(
        "已约定明确的交付/履行期限", timeout=15000)

    # —— API 同源核对（本人会话带令牌）：items 档位 + scorecard 确定性
    # 输出（合法合成响应 → available/封顶/点名，代码强制口径）——
    detail = page.request.get(
        fake_url + "/api/local-accounts/contracts/" + str(review_id),
        headers={"X-CSRF-Token": user_csrf})
    assert detail.status == 200, (
        f"本人带令牌详情必须 200（实际 {detail.status}）")
    detail_data = detail.json()
    by_id = {it.get("id"): it for it in detail_data.get("items") or []}
    # 候选回归沙箱内活配置=被测候选：条目数只钉基线下界（同 #items 行断言）
    # P2-2：12 规则条目 + 8 mc 注记（缺失=未找到）；规则条目口径过滤 mc
    # P2-7：候选/非候选两分支同口径排除 mc 后钉规则条目数
    _rule_n = len([i for i in by_id.values() if i.get("tag_source") != "missing_clause"])
    assert _rule_n >= 12 if candidate_check() else _rule_n == 12, (
        f"审查条目应为 12 规则项+mc 注记：{sorted(by_id)}")
    payment = by_id.get("payment") or {}
    assert payment.get("status") == "需关注", f"payment 档位错误：{payment}"
    assert "法释〔2024〕11号" in (payment.get("note") or ""), (
        f"payment note 必须含法条原文：{payment.get('note')}")
    assert "背靠背" in (payment.get("quote") or ""), (
        f"payment 引句必须含命中词：{payment.get('quote')}")
    # 「恰一项非通过」只看采购基线 12 条（候选回归沙箱内候选新增条目在虚构合同上
    # 自然非通过，不参与判定；基线条目档位必须与基线完全一致）
    non_pass = [it.get("name") for it in by_id.values()
                if it.get("status") != "通过" and it.get("id") in _PROCUREMENT_BASELINE_IDS]
    assert non_pass == ["价款与支付"], (
        f"确定性虚构合同应恰一项非通过：{non_pass}")
    scorecard = detail_data.get("scorecard") or {}
    assert scorecard.get("available") is True, (
        f"合法合成响应必须产出可用评分卡：{scorecard.get('reason')}")
    if candidate_check():
        # 总分是规则集合的函数：候选新增的非通过项会改变封顶结果，只钉口径（整数、0–100）
        assert isinstance(scorecard.get("total"), int) and 0 <= scorecard["total"] <= 100, (
            f"封顶总分口径必须确定性（整数 0–100）：{scorecard.get('total')}")
    else:
        assert scorecard.get("total") == 89, (
            f"封顶总分必须确定性（C 段下限+89 上限）：{scorecard.get('total')}")
    assert "【价款与支付】" in "".join(scorecard.get("caps_applied") or []), (
        f"封顶消息必须点名硬伤条款：{scorecard.get('caps_applied')}")
    if candidate_check():
        # 合成替身评语只点名基线非通过项：候选新增的非通过项必然触发「漏点名→
        # 仅分数」受控降级（naming_complete 设计行为），summary 为分数模板即正确
        summary_text = scorecard.get("summary") or ""
        assert summary_text.startswith("规则结果汇总评分 ") and summary_text.endswith(" 分。"), (
            f"候选沙箱内漏点名须降级为仅分数模板：{summary_text}")
    else:
        assert "价款与支付" in (scorecard.get("summary") or ""), (
            f"评分卡 summary 须点名非通过项（naming_complete）："
            f"{scorecard.get('summary')}")

    # —— 替身命中证明（独立复核收紧）：计数**严格增加**——本次审查的
    # 指定模型 httpx 调用实际命中进程内替身（module 级计数文件仅 ≥1 不
    # 足为证，可能沿用粘贴用例存量）；不声称进程内其他路径无外发——
    hits_after = int(calls_log.read_text(encoding="utf-8").strip() or "0")
    assert hits_after > hits_before, (
        f"本次审查的指定模型调用必须命中合成替身（计数须严格增加："
        f"上传前 {hits_before} → 完成后 {hits_after}）")
    with closing(sqlite3.connect(upload_db)) as db:
        rows = db.execute(
            "SELECT node, outcome FROM owned_llm_attempts a "
            "JOIN owned_review_jobs j ON j.id=a.job_id "
            "WHERE j.review_id=?", (review_id,)).fetchall()
    assert rows, f"账本必须存在该审查的调用记录：{rows}"
    assert all(outcome == "success" for _, outcome in rows), (
        f"全部模型调用必须命中替身（success）：{rows}")
    assert any(node == "model_review" for node, _ in rows), (
        f"账本必须含 model_review 节点：{rows}")

    # —— 跨账户 404 负例（沿既有口径）：admin 登录（捕获新会话令牌）→
    # 带令牌请求本条详情 → 精确 404（403/500 都不是归属拒绝的证据）——
    page.click("#logout")
    page.wait_for_selector("#login", timeout=15000)
    page.goto(fake_url + "/", wait_until="domcontentloaded")
    page.fill("#username", "admin")
    page.fill("#password", _ADMIN_PASSWORD)
    with page.expect_response(
            lambda r: r.url.endswith("/api/local-accounts/login"),
            timeout=15000) as admin_login:
        page.click("#login button[type=submit]")
    assert admin_login.value.ok, "admin 登录必须成功"
    admin_csrf = admin_login.value.json()["csrf_token"]
    cross = page.request.get(
        fake_url + "/api/local-accounts/contracts/" + str(review_id),
        headers={"X-CSRF-Token": admin_csrf})
    cross_body = cross.text()[:200]
    assert cross.status == 404, (
        f"admin 带令牌请求他人审查详情必须 404（实际 {cross.status}："
        f"{cross_body}）")
    assert upload_name not in cross_body, "拒绝响应不得泄露他人条目名"
