# -*- coding: utf-8 -*-
"""owned 工作台报告导出 E2E（Playwright + Chromium；真实账户模式子进程服务）。

覆盖（boss 指令 + Codex UI 双审逐项）：
1. 合成本人下载 DOCX：种子 done 行 → 详情导出 → 下载 .docx；**以
   python-docx 解析正文**：含本人唯一合成标记、不含第二份合同/他人哨兵
   （不能只看 PK 魔数）；Blob URL 创建/释放间谍断言；请求计数=1；
2. 未完成条目不可导出：processing 行详情不渲染导出按钮；
3. 在途禁重复请求：路由桩计数 + 同步双击 → 仅 1 次；
4. 撤权/会话失效反馈：停用账户后点导出 → 401 → 回登录表单（裸 page：
   401 console error 属预期，不进守卫）；
5. 他人数据不可见：bob（管理员）历史无 alice 文件名/标记/行 id；
6. **迟到正文**（确定性挂起）：生成期间登出/切换审查 → 旧报告不得下载、
   Blob URL 不得创建；正文挂起变体（**受控 Response 实例方法覆写**：
   app **真实调用** res.arrayBuffer()/res.json() 时才发精确信号——非
   ReadableStream pull 近似，后者受 highWaterMark 预读影响不可作屏
   障）——切换后旧锁立即释放、新合同立即可导出，B 请求同样 in-flight：
   释放 A 后 B 仍锁、双击不加请求、旧 finally 不解新锁，最后释放 B 才
   下载；
7. **迟到错误**（受控 401，`__entered[0] === 'json'` 证明 app 已实际
   调用 res.json()）：登出并以 bob 重新登录后，迟到 401 不得清掉 bob
   的当前会话；
8. **文件名解码异常**：非法 RFC5987 转义 → 兜底安全文件名 + URL 照常
   释放（不泄漏）。

账户隔离（二轮实测修正）：撤权用例会**永久停用 alice**——这是被测的真实
保护状态，不得为后续用例复用而重置；正文挂起三用例因此改用种子里的
**独立账户 dana**（含两份 done 行与独立哨兵）。

基建（如实）：服务子进程 = 真实账户模式（OWNED_LLM_EXECUTION=1 + 四试验
开关 + 独立临时库）；**种子进程在服务启动之前**建库：bootstrap 管理员 +
alice/bob + 行数据（唯一标记）+ **试验规则基线**（RuleVersionStore.initialize
官方路径——RULE_EXECUTION_DB_TRIAL=1 时 /api/categories 走库内版本，无
基线即 503，这是首轮 4 failed 的真实根因）。环境用**白名单**复制（不逐
key 剔除）——白名单只是卫生措施，**不是网络/文件系统沙箱**，不声称服务
进程绝无网络/文件访问。

诊断先行（Codex：不许盲目过滤 console error）：每页挂结构化监听——JS 异
常、console error（含源位置）、全部非 2xx 响应（URL+状态码）；断言失败
时全量输出并附 uvicorn 日志尾部，先给真实状态/URL 再谈失败原因。
依赖：pip install playwright && playwright install chromium；未安装整体
skip。全程合成临时数据；不调用真实模型/外部网络。
"""
from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

# M1-D：配方真源=isolated_python_env（本文件为服务进程超集口径）
from app.services.isolated_python_env import python_import_paths

pw = pytest.importorskip("playwright", reason="需要 pip install playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DOCX_TYPE = ("application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document")
# 环境白名单（卫生措施；非网络/文件系统沙箱——见模块 docstring）。
# M1-D：在助手 _BASE_ALLOWLIST 之上保留服务进程特有键（PROGRAMFILES/
# PROGRAMDATA——Chromium/系统资源定位），并补齐用户目录三键
# （HOMEDRIVE/HOMEPATH/SYSTEMDRIVE——user site 静态解析依赖）
_ENV_WHITELIST = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                  "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES",
                  "PROGRAMDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
                  "SYSTEMDRIVE")
# 唯一合成哨兵（进种子行 note，随报告进 docx 正文）
_MARK_A = "E2E-哨兵-甲A-付款条款独有标记"
_MARK_B = "E2E-哨兵-甲B-第二份合同独有标记"
_MARK_BOB = "E2E-哨兵-乙-管理员合同独有标记"
# 正文挂起屏障用例专用账户（与 alice 隔离：撤权用例会永久停用 alice，
# 属真实保护状态——不得为其复用而重置，正文屏障用例须用独立账户）
_MARK_DA = "E2E-哨兵-丁A-第一份合同独有标记"
_MARK_DB = "E2E-哨兵-丁B-第二份合同独有标记"

_SERVER_ENV_TEMPLATE = {
    "OWNED_LLM_EXECUTION": "1",
    "ACCOUNT_LOCAL_ENABLED": "1",
    "CONTRACT_ACCOUNT_READ_TRIAL": "1",
    "CONTRACT_ACCOUNT_UPLOAD_TRIAL": "1",
    "RULE_EXECUTION_DB_TRIAL": "1",
    "PRECHECK_ENABLED": "false",
    "QUALITY_ENABLED": "false",
    "OBJECTIONS_ENABLED": "false",
    "RATE_LIMIT_UPLOAD_PER_MINUTE": "0",
    "RATE_LIMIT_ASK_PER_MINUTE": "0",
}

# 种子脚本：环境在任何 app import 之前设置。规则基线必须经官方
# RuleVersionStore.initialize 写入（append-only 触发器在库侧强制）。
_SEED_SCRIPT = '''
import json, os, sys
base, root = sys.argv[1], sys.argv[2]
for key, value in {
    "OWNED_LLM_EXECUTION": "1", "ACCOUNT_LOCAL_ENABLED": "1",
    "CONTRACT_ACCOUNT_READ_TRIAL": "1", "CONTRACT_ACCOUNT_UPLOAD_TRIAL": "1",
    "RULE_EXECUTION_DB_TRIAL": "1", "ACCOUNT_DB_PATH": base + "/account.sqlite",
    "STORE_DB_PATH": base + "/legacy-shared.sqlite",
    "PRECHECK_ENABLED": "false", "QUALITY_ENABLED": "false",
    "OBJECTIONS_ENABLED": "false",
}.items():
    os.environ[key] = value
sys.path.insert(0, root)

from app.services.account_store import AccountStore
from app.services.checklist import list_categories
from app.services.owned_review_jobs import OwnedReviewJobs
from app.services.owned_review_store import OwnedReviewStore
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_versions import RuleVersionStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

account_db = os.path.abspath(os.environ["ACCOUNT_DB_PATH"])
accounts = AccountStore(account_db)
admin = accounts.bootstrap_admin("admin-user", "系统管理员", "bootstrap-admin-pass")
admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
alice = create_active_account(accounts, admin_token, "alice", "甲用户",
                              "alice-owner-pass-123", "user")
bob = create_active_account(accounts, admin_token, "bobsys", "乙管理员",
                            "bob-admin-pass-456", "admin")
dana = create_active_account(accounts, admin_token, "dana", "丁用户",
                             "dana-owner-pass-000", "user")
# 试验规则基线：RULE_EXECUTION_DB_TRIAL=1 时 /api/categories 读库内版本，
# 缺基线 = 503（首轮 4 failed 的真实根因）——经官方 initialize 写入
rules = RuleVersionStore(accounts)
initialized = []
for category in list_categories():
    rules.initialize(admin_token, category["id"],
                     capture_rule_snapshot(category["id"]).config_bytes)
    initialized.append(category["id"])
owned = OwnedReviewStore(accounts, ReviewStore(account_db))
OwnedReviewJobs(owned)  # 维护任务的表存在性检查需要该表
alice_token = accounts.login("alice", "alice-owner-pass-123")
bob_token = accounts.login("bobsys", "bob-admin-pass-456")
dana_token = accounts.login("dana", "dana-owner-pass-000")
text = "甲方应在验收合格后十日内支付合同总价款。卖方送货上门。"

def fields(name, marker):
    return {
        "filename": name, "category": "procurement", "category_label": "采购合同",
        "status": "done", "stance": "neutral", "text": text,
        "text_preview": text[:500], "document_version": "dv-e2e-0001",
        "items": [{"id": "payment", "name": "付款条件", "status": "需关注",
                   "note": "付款时间未明确约定（" + marker + "）",
                   "quote": "十日内支付合同总价款"}],
        "scorecard": {"available": False, "reason": "未生成", "disclaimer": "",
                      "caps_applied": []},
        "policies": [], "quality": {"observations": []},
        "objections": {"objections": []}, "verify": {"questions": []},
        "facts": [], "completion": {"completed": True},
    }

mark_a = "E2E-哨兵-甲A-付款条款独有标记"
mark_b = "E2E-哨兵-甲B-第二份合同独有标记"
mark_bob = "E2E-哨兵-乙-管理员合同独有标记"
mark_da = "E2E-哨兵-丁A-第一份合同独有标记"
mark_db = "E2E-哨兵-丁B-第二份合同独有标记"
alice_done = owned.create(alice_token, **fields("采购合同-样例.docx", mark_a))
alice_done2 = owned.create(alice_token, **fields("第二份合同-样例.docx", mark_b))
alice_processing = owned.create(
    alice_token, **{**fields("处理中合同.docx", "处理中占位"), "status": "processing"})
bob_done = owned.create(bob_token, **fields("管理员合同-样例.docx", mark_bob))
dana_done = owned.create(dana_token, **fields("丁的第一份合同.docx", mark_da))
dana_done2 = owned.create(dana_token, **fields("丁的第二份合同.docx", mark_db))
print(json.dumps({"ok": True, "alice_id": alice["id"], "admin_id": admin["id"],
                  "alice_done": alice_done, "alice_done2": alice_done2,
                  "alice_processing": alice_processing, "bob_done": bob_done,
                  "dana_done": dana_done, "dana_done2": dana_done2,
                  "rules": initialized}, ensure_ascii=False))
'''


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _server_env(base: Path) -> dict[str, str]:
    """白名单环境（显式口径：这只是剔除无关变量的卫生措施，**不是网络/
    文件系统沙箱**；不声称服务进程绝无网络/文件访问）。"""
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
def owned_env(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("owned-workspace-e2e")


@pytest.fixture(scope="module")
def seed(owned_env: Path) -> dict:
    """服务启动前的独立种子进程（含试验规则基线初始化）。"""
    script = owned_env / "seed.py"
    script.write_text(_SEED_SCRIPT, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), str(owned_env), str(ROOT)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
        cwd=str(ROOT), env=_server_env(owned_env))
    assert proc.returncode == 0, (
        f"种子进程失败 rc={proc.returncode}\n{proc.stdout[-1000:]}\n"
        f"{proc.stderr[-2000:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def base_url(owned_env: Path, seed: dict) -> Iterator[str]:
    """真实账户模式 uvicorn 子进程（module 级共享；端口重试 ≤3 次）。"""
    url = proc = None
    last_err = ""
    for _attempt in range(3):
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        log_path = owned_env / f"uvicorn_{port}.log"
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app",
                 "--port", str(port), "--log-level", "warning"],
                cwd=str(ROOT), env=_server_env(owned_env),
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
        pytest.fail(f"owned E2E 服务 3 次未就绪，uvicorn 日志尾部：\n{last_err}")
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
    """诊断先行（Codex：先给真实状态/URL/原因，不盲目过滤）：全量输出
    console 错误（含源位置）、非 2xx 响应（URL+状态码）与 uvicorn 日志尾。"""
    lines = [f"JS 异常：{js_errors}"]
    lines += [f"console error：{entry}" for entry in console_errors]
    lines += [f"非 2xx 响应：{entry}" for entry in bad_responses]
    log = _RUNTIME.get("uvicorn_log")
    if log is not None and log.is_file():
        lines.append("uvicorn 日志尾部：" +
                     log.read_text(encoding="utf-8", errors="replace")[-800:])
    return "\n".join(lines)


def _login_context(pw_browser, base_url: str, username: str, password: str):
    """独立 context（accept_downloads）+ APIRequestContext 预登录共享
    cookie jar——页面加载时 /session 已 200，无预期 401 console error。"""
    ctx = pw_browser.new_context(accept_downloads=True,
                                 viewport={"width": 1100, "height": 900})
    response = ctx.request.post(
        f"{base_url}/api/local-accounts/login",
        headers={"Origin": base_url},
        data={"username": username, "password": password})
    assert response.status == 200, (
        f"预登录失败 {response.status}：{response.text()}"
        "（诊断：检查前序用例是否停用/改密该账户、module 级共享库是否被"
        "污染；正文挂起用例已改用独立账户 dana，不得为复用而重置真实撤权）")
    page = ctx.new_page()
    js_errors: list[str] = []
    console_errors: list[dict] = []
    bad_responses: list[dict] = []
    page.on("pageerror", lambda e: js_errors.append(str(e)))
    page.on("console", lambda m: console_errors.append(
        {"text": m.text, "url": (m.location or {}).get("url")})
        if m.type == "error" else None)
    page.on("response", lambda r: bad_responses.append(
        {"url": r.url, "status": r.status}) if r.status >= 400 else None)
    return page, ctx, js_errors, console_errors, bad_responses


def _assert_clean(ctx, js_errors, console_errors, bad_responses) -> None:
    ctx.close()
    assert js_errors == [] and console_errors == [] and bad_responses == [], (
        _diagnostics(js_errors, console_errors, bad_responses))


def _open_history(page, base_url: str) -> None:
    page.goto(base_url)
    page.wait_for_selector("#workspace:not(.hidden)", timeout=10000)
    page.wait_for_selector(".owned-history-item", timeout=10000)


def _open_review(page, title: str, status_text: str) -> None:
    page.click(f".owned-history-item:has-text('{title}')")
    page.wait_for_function(
        "document.getElementById('detail-status').textContent === " +
        json.dumps(status_text, ensure_ascii=False), timeout=10000)


def _docx_text(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _hold_export(page) -> None:
    """确定性挂起本页 /export 请求（Codex 审查点 5）：fetch 不解析直至
    window.__release 放行 window.__response；同时安装 Blob URL 间谍。"""
    page.evaluate(
        """() => {
          const orig = window.fetch;
          window.__created = []; window.__revoked = []; window.__passthrough = false;
          const make = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
          URL.createObjectURL = (b) => { const u = make(b); window.__created.push(u); return u; };
          URL.revokeObjectURL = (u) => { window.__revoked.push(u); return revoke(u); };
          window.fetch = (url, opts) => {
            if (String(url).includes('/export') && !window.__passthrough) {
              return new Promise((resolve) => { window.__release = () => resolve(window.__response); });
            }
            return orig.call(window, url, opts);
          };
        }""")


def _stage_response(page, status: int, content_type: str, body: bytes,
                    disposition: str = "") -> None:
    page.evaluate(
        """([status, type, disposition, b64]) => {
          const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
          window.__response = new Response(bytes, {status: status,
            headers: {'Content-Type': type, 'Content-Disposition': disposition}});
        }""",
        [status, content_type, disposition, base64.b64encode(body).decode("ascii")])


def _hold_export_body(page, status: int, content_type: str, disposition: str = "") -> None:
    """正文挂起屏障（受控 Response **实例方法覆写**；Codex 三审修正：
    ReadableStream 默认 highWaterMark=1、构造后可能预 pull——pull 计数
    不能证明 UI 已真实调用 arrayBuffer()/json()）。

    构造**按参数指定状态与头**的 Response 实例并覆写 arrayBuffer/json：
    - 只有 app **真实调用**对应方法时才发精确信号（``window.__entered``
      按调用顺序记录 "arrayBuffer"/"json"）并注册可控 Promise
      （按序推入 ``window.__releases``，``_release_body`` 按索引放行才
      落定）；未放行则永挂——被失效的操作静默丢弃，无副作用；
    - arrayBuffer 放定 ``__bodyBytes``；json 放定 ``JSON.parse(__bodyText)``
      ——401 用例因此**确定**进入 json 分支、200 用例确定进入 arrayBuffer；
    - ``__fetchCalls`` 计数 / ``__passthrough`` 放行 / Blob URL 间谍。"""
    page.evaluate(
        """([status, type, disposition]) => {
          window.__created = []; window.__revoked = []; window.__passthrough = false;
          window.__entered = []; window.__fetchCalls = 0; window.__releases = [];
          window.__bodyBytes = null; window.__bodyText = null;
          const make = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
          URL.createObjectURL = (b) => { const u = make(b); window.__created.push(u); return u; };
          URL.revokeObjectURL = (u) => { window.__revoked.push(u); return revoke(u); };
          const orig = window.fetch;
          window.fetch = (url, opts) => {
            if (String(url).includes('/export') && !window.__passthrough) {
              window.__fetchCalls += 1;
              const res = new Response(null, {status: status,
                headers: {"Content-Type": type, "Content-Disposition": disposition}});
              res.arrayBuffer = () => {
                window.__entered.push("arrayBuffer");
                return new Promise((resolve) => {
                  window.__releases.push(() => resolve(
                    new Uint8Array(window.__bodyBytes || [0]).buffer));
                });
              };
              res.json = () => {
                window.__entered.push("json");
                return new Promise((resolve) => {
                  window.__releases.push(() => resolve(
                    JSON.parse(window.__bodyText || "{}")));
                });
              };
              return Promise.resolve(res);
            }
            return orig.call(window, url, opts);
          };
        }""",
        [status, content_type, disposition])


def _release_body(page, index: int) -> None:
    page.evaluate("(i) => window.__releases[i]()", index)


def _stage_body(page, body: bytes) -> None:
    page.evaluate(
        """(payload) => { window.__bodyBytes = payload.bytes;
          window.__bodyText = payload.text; }""",
        {"bytes": [b for b in body], "text": body.decode("utf-8", errors="replace")})


def test_owner_download_docx_contains_only_own_marker(pw_browser, base_url, seed):
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    try:
        _open_history(page, base_url)
        history = page.inner_text("#history")
        assert "采购合同-样例.docx" in history
        assert "处理中合同.docx" in history
        assert "管理员合同-样例.docx" not in history  # 他人数据不可见
        assert seed["bob_done"] not in history
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        assert not page.is_disabled("#export-report")
        page.evaluate(
            "() => { window.__revoked = []; const orig = URL.revokeObjectURL.bind(URL);"
            " URL.revokeObjectURL = (u) => { window.__revoked.push(u); return orig(u); }; }")
        exports: list[str] = []
        page.on("request", lambda r: exports.append(r.url) if "/export" in r.url else None)
        with page.expect_download() as dl_info:
            page.click("#export-report")
        download = dl_info.value
        assert download.suggested_filename.endswith(".docx")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "report.docx"
            download.save_as(str(out))
            data = out.read_bytes()
            assert data[:2] == b"PK", "必须是 ZIP 容器"
            # 不能只看 PK：正文必须含本人唯一哨兵，不含第二份合同/他人哨兵
            text = _docx_text(data)
            assert "采购合同-样例.docx" in text
            assert _MARK_A in text
            assert _MARK_B not in text
            assert _MARK_BOB not in text
        assert exports and len(exports) == 1
        page.wait_for_function("window.__revoked.length >= 1", timeout=12000)
        assert page.inner_text("#message") == "报告已导出。"
        assert not page.is_disabled("#export-report")
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_processing_row_has_no_export_button(pw_browser, base_url):
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    try:
        _open_history(page, base_url)
        _open_review(page, "处理中合同.docx", "审查进行中…")
        assert not page.is_visible("#export-actions"), "未完成条目不得出现导出入口"
        assert page.is_disabled("#export-report")
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_double_click_sends_single_export_request(pw_browser, base_url):
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    calls: list[int] = []

    def stub(route):
        calls.append(1)
        route.fulfill(status=200, content_type=DOCX_TYPE,
                      body=b"PK\x03\x04" + b"\x00" * 800)

    try:
        _open_history(page, base_url)
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        page.route("**/api/local-accounts/contracts/*/export", stub)
        page.evaluate(
            "() => { const b = document.getElementById('export-report');"
            " b.click(); b.click(); }")
        page.wait_for_function(
            "document.getElementById('message').textContent === '报告已导出。'",
            timeout=10000)
        assert calls == [1], f"双击必须只发一次导出请求（实际 {len(calls)}）"
        assert not page.is_disabled("#export-report"), "完成后按钮必须恢复"
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_late_body_after_logout_downloads_nothing(pw_browser, base_url):
    """迟到正文（确定性）：生成期间登出 → 旧报告不得下载、URL 不得创建。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    try:
        _open_history(page, base_url)
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        _hold_export(page)
        _stage_response(page, 200, DOCX_TYPE,
                        b"PK\x03\x04" + b"\x00" * 800)
        page.click("#export-report")           # 在途挂起
        page.wait_for_function(
            "document.getElementById('message').textContent === '正在生成报告…'",
            timeout=5000)
        page.click("#logout")                  # 登出：generation++ → 快照失效
        page.wait_for_selector("#login", state="visible", timeout=5000)
        page.evaluate("window.__release()")    # 迟到正文到达
        page.wait_for_timeout(400)
        assert page.evaluate("window.__created.length") == 0, "登出后旧报告不得下载"
        assert page.evaluate("window.__revoked.length") == 0
        assert "报告已导出" not in page.inner_text("#message")
    finally:
        ctx.close()  # 登出流程含预期 401（/session 无 cookie）→ 不进守卫


def test_late_body_after_switching_review_downloads_nothing(pw_browser, base_url):
    """迟到正文（确定性）：生成期间切到第二份合同 → 旧报告不得下载；
    新审查导出正文必须含新哨兵、不含旧哨兵。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    try:
        _open_history(page, base_url)
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        _hold_export(page)
        _stage_response(page, 200, DOCX_TYPE,
                        b"PK\x03\x04" + b"\x00" * 800)
        page.click("#export-report")
        page.wait_for_function(
            "document.getElementById('message').textContent === '正在生成报告…'",
            timeout=5000)
        _open_review(page, "第二份合同-样例.docx", "审查已完成")  # selection++ → 快照失效
        page.evaluate("window.__release()")    # 迟到正文（属旧审查 A）
        page.wait_for_timeout(400)
        assert page.evaluate("window.__created.length") == 0, "切换后旧报告不得下载"
        assert "报告已导出" not in page.inner_text("#message")
        # 放行后续请求：导出当前审查（B）→ 正文必须只含 B 的哨兵
        page.evaluate("window.__passthrough = true")
        with page.expect_download() as dl_info:
            page.click("#export-report")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "report-b.docx"
            dl_info.value.save_as(str(out))
            text = _docx_text(out.read_bytes())
            assert _MARK_B in text, "新导出必须是当前审查（B）的内容"
            assert _MARK_A not in text, "不得混入旧审查（A）内容"
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_late_error_does_not_clear_new_session(pw_browser, base_url):
    """迟到 401（确定性）：alice 生成期间登出并以 bob 重新登录 → alice 的
    迟到 401 不得清掉 bob 的当前会话、不得落「会话已失效」提示。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    try:
        _open_history(page, base_url)
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        _hold_export(page)
        _stage_response(page, 401, "application/json",
                        json.dumps({"detail": "会话已失效"}).encode("utf-8"))
        page.click("#export-report")
        page.wait_for_function(
            "document.getElementById('message').textContent === '正在生成报告…'",
            timeout=5000)
        page.click("#logout")
        page.wait_for_selector("#login", state="visible", timeout=5000)
        # 页面内以 bob 重新登录（当前会话变更）
        page.fill("#username", "bobsys")
        page.fill("#password", "bob-admin-pass-456")
        page.click("#login button")
        page.wait_for_selector("#workspace:not(.hidden)", timeout=10000)
        assert "乙管理员" in page.inner_text("#identity")
        page.evaluate("window.__release()")    # alice 的迟到 401 到达
        page.wait_for_timeout(400)
        # 迟到错误必须被快照守卫丢弃：bob 会话原样、无「会话已失效」提示
        assert page.is_visible("#workspace"), "迟到 401 不得清掉 bob 的当前会话"
        assert "乙管理员" in page.inner_text("#identity")
        assert "会话已失效" not in page.inner_text("#message")
    finally:
        ctx.close()  # 401/登出属预期 console error → 不进守卫


def test_invalid_filename_encoding_falls_back_and_releases(pw_browser, base_url):
    """文件名解码异常：非法 RFC5987 转义 → 兜底安全文件名照常下载，
    Blob URL 照常释放（不泄漏）。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "alice", "alice-owner-pass-123")
    try:
        _open_history(page, base_url)
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        page.evaluate(
            "() => { window.__created = []; window.__revoked = [];"
            " const make = URL.createObjectURL.bind(URL);"
            " URL.createObjectURL = (b) => { const u = make(b); window.__created.push(u); return u; };"
            " const rel = URL.revokeObjectURL.bind(URL);"
            " URL.revokeObjectURL = (u) => { window.__revoked.push(u); return rel(u); }; }")
        page.route(
            "**/api/local-accounts/contracts/*/export",
            lambda route: route.fulfill(
                status=200, content_type=DOCX_TYPE,
                headers={"Content-Disposition":
                         "attachment; filename=\"report.docx\"; "
                         "filename*=UTF-8''%ZZ%EE-%E5%"},
                body=b"PK\x03\x04" + b"\x00" * 600))
        with page.expect_download() as dl_info:
            page.click("#export-report")
        assert dl_info.value.suggested_filename == "审查报告.docx", (
            "解码失败必须落到兜底安全文件名")
        assert page.inner_text("#message") == "报告已导出。"
        page.wait_for_function("window.__revoked.length >= 1", timeout=12000)
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_revoked_session_shows_login_again(pw_browser, base_url, owned_env, seed):
    # 撤权用例必产生 401 console error（预期）→ 用不带守卫的裸 page
    ctx = pw_browser.new_context(accept_downloads=True,
                                 viewport={"width": 1100, "height": 900})
    response = ctx.request.post(
        f"{base_url}/api/local-accounts/login",
        headers={"Origin": base_url},
        data={"username": "alice", "password": "alice-owner-pass-123"})
    assert response.status == 200, response.text()
    page = ctx.new_page()
    try:
        _open_history(page, base_url)
        _open_review(page, "采购合同-样例.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        # 撤权（测试进程直连同一合成库：停用 alice → 会话随删除）
        from app.services.account_store import AccountStore

        accounts = AccountStore(owned_env / "account.sqlite")
        admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
        accounts.set_active(admin_token, seed["alice_id"], False)
        page.click("#export-report")
        page.wait_for_function(
            "document.getElementById('message').textContent === '会话已失效，请重新登录。'",
            timeout=10000)
        assert page.is_visible("#login"), "会话失效后必须回到登录表单"
        assert not page.is_visible("#workspace")
    finally:
        ctx.close()


def test_other_user_cannot_see_alices_reviews(pw_browser, base_url, seed):
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "bobsys", "bob-admin-pass-456")
    try:
        _open_history(page, base_url)
        history = page.inner_text("#history")
        assert "管理员合同-样例.docx" in history  # 只有自己的行
        assert "采购合同-样例.docx" not in history
        assert "第二份合同-样例.docx" not in history
        assert "处理中合同.docx" not in history
        body = page.inner_text("body")
        assert seed["alice_done"] not in body
        assert seed["alice_done2"] not in body
        assert seed["alice_processing"] not in body
        assert _MARK_A not in body and _MARK_B not in body
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_body_hold_switch_review_frees_lock_and_new_export_works(pw_browser, base_url):
    """正文挂起 + 切换审查（Codex UI 二审 P1 + 三审加强）：**等 entered≥1
    （app 已进入 arrayBuffer）**后切换 → invalidateExport 立即中止旧请求/
    释放锁/清提示；B 请求同样保持 in-flight（entered≥2）：释放 A 后 B 仍
    锁、双击不增加请求、旧 finally 不解新锁；最后释放 B 才完成下载。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "dana", "dana-owner-pass-000")
    try:
        _open_history(page, base_url)
        _open_review(page, "丁的第一份合同.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        _hold_export_body(page, 200, DOCX_TYPE)
        _stage_body(page, b"PK\x03\x04" + b"\x00" * 64)
        page.click("#export-report")           # A：头已到、正文挂起
        # 精确屏障：app 已真实调用 res.arrayBuffer()（非 pull 近似）
        page.wait_for_function("window.__entered[0] === 'arrayBuffer'", timeout=5000)
        # —— 同步屏障就位（entered>=1），切换：abort + 解锁 + 清旧提示 ——
        _open_review(page, "丁的第二份合同.docx", "审查已完成")
        page.wait_for_timeout(200)
        assert page.inner_text("#message") == "", "切换后旧「正在生成」提示必须清除"
        assert page.is_visible("#export-actions")
        assert not page.is_disabled("#export-report"), (
            "新合同按钮必须立即可用（锁不得被旧请求占用）")
        # —— B 请求同样 in-flight（保持挂起，先不 passthrough）——
        page.click("#export-report")           # B：头已到、正文挂起
        page.wait_for_function("window.__entered[1] === 'arrayBuffer'", timeout=5000)
        assert page.inner_text("#message") == "正在生成报告…", "B 必须处于自身在途锁"
        assert page.is_disabled("#export-report"), "B 在途时按钮必须禁用"
        assert page.evaluate("window.__created.length") == 0, "正文挂起中不得创建 URL"
        assert page.evaluate("window.__fetchCalls") == 2, "仅 A+B 两次请求"
        # —— 释放 A（已 abort 的死流，无副作用）→ B 必须仍锁 ——
        _release_body(page, 0)
        page.wait_for_timeout(200)
        assert page.inner_text("#message") == "正在生成报告…", "释放 A 不得解 B 的锁"
        assert page.is_disabled("#export-report"), "释放 A 不得恢复 B 的按钮"
        assert page.evaluate("window.__created.length") == 0
        # —— 双击（B 仍在途）：不得发起新请求 ——
        page.evaluate(
            "() => { const b = document.getElementById('export-report'); b.click(); b.click(); }")
        page.wait_for_timeout(200)
        assert page.evaluate("window.__fetchCalls") == 2, "B 在途时重复点击不得新增请求"
        assert page.is_disabled("#export-report")
        # —— 最后释放 B：正文完成 → 下载（受控 PK 正文）——
        with page.expect_download() as dl_info:
            _release_body(page, 1)
        assert dl_info.value.suggested_filename.endswith(".docx")
        page.wait_for_function(
            "document.getElementById('message').textContent === '报告已导出。'",
            timeout=10000)
        assert page.evaluate("window.__created.length") == 1, "只允许 B 创建一个 Blob URL"
        assert not page.is_disabled("#export-report"), "完成后按钮恢复（按当前状态）"
    finally:
        _assert_clean(ctx, js_errors, console_errors, bad)


def test_body_hold_logout_downloads_nothing(pw_browser, base_url):
    """正文挂起 + 登出（确定性）：**等 entered≥1（app 已在 arrayBuffer）**
    再登出 → abort + 解锁 + 清提示；迟到正文释放后不得下载/建 URL。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "dana", "dana-owner-pass-000")
    try:
        _open_history(page, base_url)
        _open_review(page, "丁的第一份合同.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        _hold_export_body(page, 200, DOCX_TYPE)
        _stage_body(page, b"PK\x03\x04" + b"\x00" * 64)
        page.click("#export-report")
        page.wait_for_function("window.__entered[0] === 'arrayBuffer'", timeout=5000)
        page.click("#logout")                  # invalidateExport：abort+解锁+清提示
        page.wait_for_selector("#login", state="visible", timeout=5000)
        _release_body(page, 0)                 # 迟到正文：abort 后无复活路径
        page.wait_for_timeout(300)
        assert page.evaluate("window.__created.length") == 0, "登出后旧报告不得下载"
        assert page.evaluate("window.__revoked.length") == 0
        assert "报告已导出" not in page.inner_text("#message")
    finally:
        ctx.close()  # 登出/在途中止属预期行为 → 不进守卫


def test_body_hold_late_error_does_not_clear_new_session(pw_browser, base_url):
    """正文挂起 + 迟到 401（确定性，受控 Response=真 401）：**等 entered≥1
    （app 已在 res.json()）**再登出并以 bob 重新登录 → abort 后释放迟到
    正文，alice（dana 前账户）的迟到 401 不得清 bob 会话、不得落提示。"""
    page, ctx, js_errors, console_errors, bad = _login_context(
        pw_browser, base_url, "dana", "dana-owner-pass-000")
    try:
        _open_history(page, base_url)
        _open_review(page, "丁的第一份合同.docx", "审查已完成")
        page.wait_for_selector("#export-actions:not(.hidden)", timeout=5000)
        # 受控 Response：status/headers 完全按参数构造（不再是真实 200）
        _hold_export_body(page, 401, "application/json")
        _stage_body(page, json.dumps({"detail": "会话已失效"}).encode("utf-8"))
        page.click("#export-report")
        # 精确屏障：app 已真实调用 res.json()（401 分支确定进入）
        page.wait_for_function(
            "window.__entered[0] === 'json' && "
            "document.getElementById('message').textContent === '正在生成报告…'",
            timeout=5000)
        page.click("#logout")                  # invalidateExport：abort + 解锁
        page.wait_for_selector("#login", state="visible", timeout=5000)
        page.fill("#username", "bobsys")
        page.fill("#password", "bob-admin-pass-456")
        page.click("#login button")
        page.wait_for_selector("#workspace:not(.hidden)", timeout=10000)
        assert "乙管理员" in page.inner_text("#identity")
        _release_body(page, 0)                 # 迟到 401 正文：abort 后无复活
        page.wait_for_timeout(300)
        assert page.is_visible("#workspace"), "迟到 401 不得清掉 bob 的当前会话"
        assert "乙管理员" in page.inner_text("#identity")
        assert "会话已失效" not in page.inner_text("#message")
        assert page.evaluate("window.__created.length") == 0
        assert page.evaluate("window.__fetchCalls") == 1
    finally:
        ctx.close()  # 401/登出属预期 console error → 不进守卫
