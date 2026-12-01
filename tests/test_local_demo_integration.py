"""真实浏览器本机演示集成测试：账户模式全开、普通用户提候选、管理员真实金标+具名审核。

对应 codex 冒烟裁定：现有 gold 自审用例未开启账户模式、不能证明用户演示
链路。本测试开启 OWNED_LLM_EXECUTION 与全部 TRIAL 开关，走完整演示链路：
管理员离线引导 → 建普通用户 → 初始化基线 → 普通用户首登改密、提交候选 →
管理员查看并运行**真实**品类金标 → 具名审核 → 断言无完整回归时发布不可用。

安全边界：服务子进程环境为**白名单构造**（模型密钥与 BASIC_AUTH 天然不在，
另有断言）；金标为真实子进程（默认 120 秒超时上限）；不伪造完整回归；
绝不访问真实合同或真实模型网络——"无真实外发"的最终结论仍需网络观测验证，
本测试只保证环境白名单。

运行环境限定（codex 复跑 R3）：
- 测试进程（pytest）**不得预先设置** OWNED_LLM_EXECUTION / ACCOUNT_DB_PATH：
  离线引导在本进程内执行，模块级常量于导入时读取，预设会触发路径一致性
  校验失败；服务子进程环境由白名单独立构造，不受测试进程环境影响
- 服务子进程依赖须已安装于 sys.executable 的 site-packages；app 包经
  工作目录（仓库根）导入。白名单刻意不含 PYTHONPATH（避免透传）——
  若本机依赖依赖 PYTHONPATH 才可见，需将其加入 _SERVER_ENV_ALLOWLIST
- 本测试从 /account-management 直接进入（owned 工作区首页登录与跨用户
  可见性由既有/其他用例覆盖），**不声称已验证首页导航与跨用户权限**

登录后的 POST（urllib）须带 ``Origin: <base_url>`` 才能通过 local_access
回环校验（codex 复跑 R3 实测）；cookie + CSRF 全程保留，发布拒绝断言
验证**具体**的完整回归缺失（422 + 报文含「完整回归」），而非泛 403。
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

import pytest

pytest.importorskip("playwright")
from tests.test_frontend_e2e import _free_port  # noqa: E402
from tests.test_frontend_e2e import pw_browser  # noqa: E402,F401

# 服务子进程环境白名单：不透传任何继承变量（模型密钥、BASIC_AUTH、代理等
# 天然不在）；如需扩充只允许本机运行必需项
_SERVER_ENV_ALLOWLIST = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                         "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE")


def _server_env(tmp_path, account_db) -> dict:
    env = {key: os.environ[key] for key in _SERVER_ENV_ALLOWLIST if key in os.environ}
    forbidden = [key for key in env if "API_KEY" in key.upper() or "BASIC_AUTH" in key.upper()]
    assert not forbidden, f"白名单环境不应包含密钥类变量：{forbidden}"
    env.update(
        ACCOUNT_LOCAL_ENABLED="1",
        ACCOUNT_DB_PATH=str(account_db),
        STORE_DB_PATH=str(tmp_path / "reviews.sqlite"),
        OWNED_LLM_EXECUTION="1",
        CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
        CONTRACT_ACCOUNT_READ_TRIAL="1",
        RULE_EXECUTION_DB_TRIAL="1",
        RULE_RELEASE_LOCAL_TRIAL="1",
        PRECHECK_ENABLED="false",
        CATEGORY_SUGGEST_ENABLED="false",
        PYTHONIOENCODING="utf-8",
    )
    return env


def _wait_health(proc, url, deadline_seconds=45):
    deadline = time.time() + deadline_seconds
    while True:
        try:
            with urllib.request.urlopen(url + "/health", timeout=1) as response:
                assert json.loads(response.read()) == {"ok": True}
                return
        except OSError:
            if proc.poll() is not None:
                pytest.fail(f"local demo server exited with code {proc.returncode}")
            if time.time() >= deadline:
                pytest.fail("local demo server did not start")
            time.sleep(0.2)


def _open_management(page, base_url):
    """管理页入口 /account-management 可达（工作台顶栏「我的账户」链接的落点）。"""
    page.goto(base_url + "/account-management", wait_until="domcontentloaded")


def _login(page, base_url, username, password):
    _open_management(page, base_url)
    page.locator("#btn-local-accounts").click()
    page.locator("#account-login-username").fill(username)
    page.locator("#account-login-password").fill(password)
    page.locator("#account-login-form button[type=submit]").click()


def test_real_local_demo_user_submission_admin_gold_and_named_review(pw_browser, tmp_path):  # noqa: F811
    from app.services.account_store import AccountStore

    account_db = tmp_path / "accounts.sqlite"
    # 离线引导首位管理员（无 HTTP 引导端点；库必须先于服务存在）
    AccountStore(account_db).bootstrap_admin("admin", "演示管理员", "DemoAdmin#2026")
    port = _free_port()
    env = _server_env(tmp_path, account_db)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    context = None
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_health(proc, base_url)
        # capability：账户试验可用，但明确不误称合同已全面隔离；
        # workspace_available 与 GET / 同源（enabled() 五开关）——本用例
        # 五开关全开必须为 True（阻断修复后新增字段，不再整字典相等断言）
        with urllib.request.urlopen(base_url + "/api/local-accounts/capability", timeout=5) as response:
            capability = json.loads(response.read())
        assert capability["available"] is True
        assert capability["protects_contracts"] is False
        assert capability["workspace_available"] is True
        context = pw_browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        # FB-02：高危操作二次确认弹窗——Playwright 默认 dismiss 会让建户
        # 被取消；此处自动接受并断言确认文案含操作对象（账号）
        dialog_messages: list[str] = []

        def _handle_dialog(dialog) -> None:
            dialog_messages.append(dialog.message)
            dialog.accept()

        page.on("dialog", _handle_dialog)

        # ---- 管理员：登录 → 建普通用户 → 初始化基线 → 退出 ----
        _login(page, base_url, "admin", "DemoAdmin#2026")
        page.get_by_text("演示管理员 · 管理员").wait_for()
        # R2 批次三 Tab 化：创建账户在「账户列表」Tab（仅管理员）
        page.locator("#account-tab-list-button").click()
        page.locator("#account-create-username").fill("demouser")
        page.locator("#account-create-name").fill("演示用户")
        page.locator("#account-create-password").fill("DemoUser#2026a")
        page.locator("#account-create-form button[type=submit]").click()
        # FB-02：确认弹窗必须出现且明示操作对象与角色
        assert any("确认对账户【demouser】执行【创建账户（角色：普通用户）】" in message
                   for message in dialog_messages), (
            f"创建账户必须先弹确认窗（明示账号/角色）：{dialog_messages}")
        # 限定在账户列表容器内断言（codex 复跑 R3：裸 get_by_text 会同时
        # 匹配 strong 与重置下拉 option，触发 strict mode）
        page.locator("#account-users").get_by_text("演示用户").wait_for(timeout=15000)
        page.locator("#account-close").click()

        page.locator("#btn-rule-review").click()
        # R3 批次三 Tab 化：初始化基线在「初始化基线」Tab（仅管理员）
        page.locator("#rule-tab-init").click()
        # codex R4：初始化品类来自可信文件清单端点（异步加载）——先等下拉
        # 就绪并显式断言非空，再选择；此前空库时此处为空导致演示链路死锁
        page.wait_for_function(
            "document.querySelectorAll('#rule-review-init-category option').length > 0")
        assert page.locator("#rule-review-init-category option").count() >= 1
        page.locator("#rule-review-init-category").select_option("procurement")
        page.locator("#rule-review-init button[type=submit]").click()
        # FB-04：成功提示必须带品类显示名（不再是固定文案）
        page.get_by_text("【采购合同】规则基线已初始化，新审查即可使用。").wait_for()
        page.locator("#rule-review-close").click()
        page.locator("#btn-local-accounts").click()
        page.locator("#account-logout").click()

        # ---- 普通用户：首登改密 → 重登 → 提交候选 ----
        _login(page, base_url, "demouser", "DemoUser#2026a")
        page.get_by_text("演示用户 · 普通用户").wait_for()
        page.locator("#account-current-password").fill("DemoUser#2026a")
        page.locator("#account-new-password").fill("DemoUser#2026b")
        # 不依赖改密成功提示文案（前端文案未核对）——以接口响应成功为准
        with page.expect_response(lambda r: r.url.endswith("/api/local-accounts/password")) as change_response:
            page.locator("#account-password-form button[type=submit]").click()
        assert change_response.value.ok
        # codex 复跑 R3 实测：accounts.js 改密成功后自动清除会话、退出按钮
        # 隐藏——等待登录界面回来后**直接重登**，不点击已隐藏的退出按钮
        page.locator("#account-login-form").wait_for(state="visible", timeout=15000)
        _login(page, base_url, "demouser", "DemoUser#2026b")
        page.get_by_text("演示用户 · 普通用户").wait_for()
        page.locator("#account-close").click()

        page.locator("#btn-rule-review").click()
        page.locator("#rule-review-version").select_option("procurement")
        page.locator("#rule-review-item-id").fill("demo_acceptance")
        page.locator("#rule-review-name").fill("演示验收条款")
        page.locator("#rule-review-description").fill("检查验收安排")
        page.locator("#rule-review-segment").select_option("B")
        page.locator("#rule-review-literal").fill("验收清单")
        page.locator("#rule-review-positive").fill("按照验收清单逐项验收")
        page.locator("#rule-review-negative").fill("双方口头确认即完成")
        page.locator("#rule-review-reason").fill("演示：明确验收范围")
        page.locator("#rule-review-ack").check()
        page.locator("#rule-review-submit").click()
        page.get_by_text("候选已提交，等待管理员审核。").wait_for()
        page.locator("#rule-review-close").click()
        page.locator("#btn-local-accounts").click()
        page.locator("#account-logout").click()

        # ---- 管理员：看到普通用户候选 → 真实金标 → 具名审核 ----
        _login(page, base_url, "admin", "DemoAdmin#2026")
        page.get_by_text("演示管理员 · 管理员").wait_for()
        page.locator("#account-close").click()
        page.locator("#btn-rule-review").click()
        # 队列异步加载：等待恰好一条普通用户候选出现，避免 count 竞态
        page.wait_for_function(
            "document.querySelectorAll('#rule-review-list .rule-review-row').length === 1")
        rows = page.locator("#rule-review-list .rule-review-row")
        rows.nth(0).get_by_role("button", name="查看").click()
        page.locator("#rule-review-detail").wait_for()
        assert "演示用户" in page.locator("#rule-review-detail-body").inner_text()
        page.locator("#rule-review-validate").click()
        # 真实品类金标子进程（默认 120 秒超时上限；沿用现有用例 180 秒等待）
        page.get_by_text("品类金标通过；仍需人工审核和完整回归").wait_for(timeout=180000)
        page.locator("#rule-review-reason-decision").fill("管理员核对了金标结果")
        page.locator('#rule-review-decision button[value="approve"]').click()
        page.get_by_text("审核已记录。候选需通过完整回归后才会发布。").wait_for()

        # ---- 发布不可用：UI 明示 + 无发布按钮 + API 无完整回归即拒绝 ----
        # R3 批次三 Tab 化：版本与回滚在「版本与回滚」Tab（仅管理员）
        page.locator("#rule-tab-release").click()
        page.locator("#rule-release-section").wait_for(state="visible")
        release_text = page.locator("#rule-release-section").inner_text()
        assert "发布新规则需在本机执行完整回归，服务器上暂不支持" in release_text
        assert page.locator("#rule-release-section button", has_text="发布").count() == 0

        # API 层：真实 candidate/validation/review id + 伪造 full_result_id → 拒绝
        with urllib.request.urlopen(base_url + "/api/local-accounts/capability", timeout=5) as response:
            assert json.loads(response.read())["protects_contracts"] is False
        import http.cookiejar
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        # codex 复跑 R3 实测：local_access 回环校验要求 POST 带 Origin
        login_req = urllib.request.Request(
            base_url + "/api/local-accounts/login",
            data=json.dumps({"username": "admin", "password": "DemoAdmin#2026"}).encode(),
            headers={"Content-Type": "application/json", "Origin": base_url}, method="POST")
        with opener.open(login_req, timeout=30) as response:
            session_info = json.loads(response.read())
        csrf = session_info["csrf_token"]
        list_req = urllib.request.Request(base_url + "/api/local-accounts/rules/candidates",
                                          headers={"X-CSRF-Token": csrf, "Origin": base_url})
        with opener.open(list_req, timeout=30) as response:
            items = json.loads(response.read())["candidates"]
        assert len(items) == 1
        detail_req = urllib.request.Request(
            base_url + f"/api/local-accounts/rules/candidates/{items[0]['id']}",
            headers={"X-CSRF-Token": csrf, "Origin": base_url})
        with opener.open(detail_req, timeout=30) as response:
            detail = json.loads(response.read())
        publish_body = json.dumps({
            "candidate_sha256": detail["sha256"],
            "expected_generation": detail["base_generation"],
            "validation_id": detail["review"]["validation_id"],
            "review_id": detail["review"]["id"],
            "full_result_id": "f" * 32,  # 伪造完整回归 id——服务必须拒绝
            "request_id": uuid.uuid4().hex,
        }).encode()
        publish_req = urllib.request.Request(
            base_url + f"/api/local-accounts/rules/candidates/{items[0]['id']}/publish",
            data=publish_body, method="POST",
            headers={"Content-Type": "application/json", "X-CSRF-Token": csrf,
                     "Origin": base_url})
        # 验证**具体**的完整回归缺失（ValueError→422+报文），而非泛 403
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            opener.open(publish_req, timeout=30)
        assert excinfo.value.code == 422
        assert "完整回归" in excinfo.value.read().decode("utf-8")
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
