# -*- coding: utf-8 -*-
"""M2 账户模式本人报告导出——合成双账户全路径测试（Codex 双审修订版）。

被测对象：``GET /api/local-accounts/contracts/{review_id}/export``
（routes_local_owned_reviews.export_owned_review，三阶段实现）。

修订记录（对应 Codex 独立双审 P1/P2）：
- **P1 共享状态库隔离**：``ai_findings.review_findings`` 默认经
  ``_statuses/_q_db`` 打开并建表 ``STORE_DB_PATH`` 旧共享库——账户导出
  现传 ``statuses={}`` 纯行内派生。测试①：导出全程旧共享库文件**未
  创建**；测试②：预置同 review_id 的 confirmed 状态进旧共享库 → 导出
  **不串状态**且旧库字节不变；
- **P2 连接生命周期**：``_open_owned_read`` 任何失败路径（401/403/SQL）
  都先关连接再抛。测试：多次「会话有效+CSRF 错误」拒绝（在事务内抛出）
  后，账户库仍可写（新登录+新建行+直连 UPDATE 全部即时成功，无
  SHARED 锁残留）；
- **发送前最终重验（阶段 C）**：生成 docx 期间（monkeypatch 同步屏障）
  撤权/登出/改密 → 401；TTL 过期/删除 → 404；行内容改写 → 409；无
  变更 → 200。授权线性化点见端点 docstring；
- **测试基建**：同步 ``httpx.Client`` 不支持 ``ASGITransport``（首测
  17 failed 的根因）→ 改用 ``httpx.AsyncClient`` + ``asyncio.run`` 同步
  驱动；夹具改**每测独立**（function 级全新合成库+账户+行），消除跨测
  状态污染。

沙箱与数据口径（如实）：全部合成临时 SQLite 库 + 仓库内字符串，不读
真实合同；loopback 对端直连 ASGI（与生产同一条防护链）。本文件未经
实跑——真实执行与独立审核由 Codex 完成。
"""
from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx
import pytest

from app.main import app
from app.services import report as report_service
from app.services.account_store import AccountStore
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_COOKIE = "agent_t_local_account"
_TEXT = "甲方应在验收合格后十日内支付合同总价款。卖方送货上门。"


@dataclass
class _Env:
    """每测独立的合成环境：账户库、共享库路径、凭据与行 id。"""

    account_db: Path
    shared_db: Path
    accounts: AccountStore
    owned: OwnedReviewStore
    alice_token: str
    alice_csrf: str
    alice_id: str
    admin_token: str
    admin_csrf: str
    alice_done: str
    alice_processing: str
    alice_error: str
    alice_expired: str
    orphan_done: str
    admin_done: str
    obs_finding_key: str


def _done_fields(filename: str, text: str) -> dict:
    """与 owned_review_worker._RESULT_KEYS 同构的 done 行载荷（手造最小
    完整集：报告流水线消费的字段全部在场，非简化摘要）。"""
    return {
        "filename": filename,
        "category": "procurement",
        "category_label": "采购合同",
        "status": "done",
        "stance": "neutral",
        "text": text,
        "text_preview": text[:500],
        "document_version": "dv-test-0001",
        "items": [
            {"id": "payment", "name": "付款条件", "status": "需关注",
             "note": "付款时间未明确约定", "quote": "十日内支付合同总价款"},
            {"id": "delivery", "name": "交付方式", "status": "通过",
             "note": "交付方式已明确", "quote": "卖方送货上门"},
            {"id": "arbitration", "name": "争议解决", "status": "本类不适用",
             "note": "", "quote": ""},
        ],
        "scorecard": {"available": True, "total": 72, "tier": {"label": "中风险"},
                      "summary": "整体风险中等，请重点核对付款条款", "disclaimer": "",
                      "caps_applied": []},
        "policies": ["《中华人民共和国民法典》第五百一十条"],
        "quality": {"observations": [
            {"dimension": "completeness", "title": "缺少验收标准",
             "comment": "未见验收合格的具体标准", "quote": "验收合格后",
             "evidence": None},
        ]},
        "objections": {"objections": []},
        "verify": {"questions": []},
        "facts": [],
        "completion": {"completed": True},
    }


def _export(env: _Env, token: str, csrf: str | None,
            review_id: str) -> httpx.Response:
    """loopback 直连 ASGI（peer=127.0.0.1、host=127.0.0.1、无转发头）。
    同步 httpx.Client 不支持 ASGITransport（Codex 双审实测）——用
    AsyncClient + asyncio.run 同步驱动。"""

    async def _call() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport,
                                     base_url="http://127.0.0.1") as client:
            headers = {"Cookie": f"{_COOKIE}={token}"}
            if csrf is not None:
                headers["x-csrf-token"] = csrf
            return await client.get(
                f"/api/local-accounts/contracts/{review_id}/export",
                headers=headers)

    return asyncio.run(_call())


def _login(env: _Env, username: str, password: str) -> tuple[str, str]:
    token = env.accounts.login(username, password)
    return token, env.accounts.session_info(token)["csrf_token"]


def _docx_text(content: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _user_id(env: _Env, username: str) -> str:
    for user in env.accounts.list_users(env.admin_token):
        if user["username"] == username:
            return user["id"]
    raise AssertionError(f"用户不存在：{username}")


@pytest.fixture()
def owned_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Env]:
    """每测独立合成环境（Codex 双审：function 级，杜绝跨测状态污染）。

    ``STORE_DB_PATH`` 同步重定向到本测试独立的**不存在**路径——账户导出
    若有任何路径触达旧共享状态库（P1），本文件即会凭空出现，被各断言
    抓住。"""
    account_db = tmp_path / "account.sqlite"
    shared_db = tmp_path / "shared-status-store.sqlite"
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(account_db.resolve()))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.setenv("STORE_DB_PATH", str(shared_db.resolve()))
    monkeypatch.delenv("RULE_DRAFTS_DB_PATH", raising=False)

    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin(
        "admin-user", "系统管理员", "bootstrap-admin-pass")
    admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
    alice = create_active_account(
        accounts, admin_token, "alice", "甲用户", "alice-owner-pass-123", "user")
    bob = create_active_account(
        accounts, admin_token, "bobsys", "乙管理员", "bob-admin-pass-456", "admin")
    assert admin["role"] == "admin" and bob["role"] == "admin"
    assert alice["role"] == "user"
    owned = OwnedReviewStore(accounts, ReviewStore(str(account_db)))
    alice_token = accounts.login("alice", "alice-owner-pass-123")
    alice_csrf = accounts.session_info(alice_token)["csrf_token"]
    bob_token = accounts.login("bobsys", "bob-admin-pass-456")
    bob_csrf = accounts.session_info(bob_token)["csrf_token"]

    text = _TEXT
    alice_done = owned.create(alice_token, **_done_fields("采购合同-样例.docx", text))
    alice_processing = owned.create(
        alice_token, **{**_done_fields("处理中.docx", text), "status": "processing"})
    alice_error = owned.create(
        alice_token, **{"filename": "失败.docx", "category": "procurement",
                        "status": "error", "error": "审查任务未完成，请重新提交"})
    admin_done = owned.create(bob_token, **_done_fields("管理员合同.docx", text))
    alice_expired = owned.create(alice_token, **_done_fields("过期合同.docx", text))
    # 无主行：绕过 OwnedReviewStore 直插（无 owner——任何账户都不得导出）
    orphan_id = "orphanowned01"
    with sqlite3.connect(str(account_db)) as conn:
        conn.execute(
            "INSERT INTO reviews (id, created_at, data, owner_user_id) "
            "VALUES (?,?,?,NULL)",
            (orphan_id, time.time(),
             json.dumps({**_done_fields("无主合同.docx", text), "id": orphan_id},
                        ensure_ascii=False)))
        # TTL 过期行：created_at 回拨 25 小时（默认 TTL 24h）
        conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                     (time.time() - 25 * 3600, alice_expired))
    # 观察类发现的行内 finding_key（与 ai_findings._obs_key 同源同键）
    from app.services.ai_findings import _obs_key

    obs_key = _obs_key("completeness", "缺少验收标准", "", "验收合格后")
    # admin 凭据必须来自**同一会话**（Codex 复测根因：上一版 token 取
    # admin-user 会话、csrf 取 bobsys 会话——CSRF 绑会话校验必拒，两个
    # admin 用例全 403）。统一用 bobsys 的同一登录会话。
    yield _Env(
        account_db=account_db, shared_db=shared_db, accounts=accounts,
        owned=owned, alice_token=alice_token, alice_csrf=alice_csrf,
        alice_id=alice["id"], admin_token=bob_token, admin_csrf=bob_csrf,
        alice_done=alice_done, alice_processing=alice_processing,
        alice_error=alice_error, alice_expired=alice_expired,
        orphan_done=orphan_id, admin_done=admin_done, obs_finding_key=obs_key,
    )


# ---------- P1：账户导出不触旧共享状态库、不串同 ID 状态 ----------

def test_export_never_creates_shared_status_store(owned_env: _Env) -> None:
    assert not owned_env.shared_db.exists()
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text
    # 全程（含成功路径的 review_findings 调用）旧共享库未被打开/建表
    assert not owned_env.shared_db.exists()


def test_same_review_id_status_not_crossed_from_shared_store(owned_env: _Env) -> None:
    """旧共享库预置同 review_id 的 confirmed 状态：账户导出不得串入，
    也不得改写旧库一个字节。"""
    with sqlite3.connect(str(owned_env.shared_db)) as conn:
        conn.execute(
            "CREATE TABLE ai_finding_status (review_id TEXT NOT NULL, "
            "finding_key TEXT NOT NULL, status TEXT NOT NULL, "
            "updated_at REAL NOT NULL, PRIMARY KEY (review_id, finding_key))")
        conn.execute("INSERT INTO ai_finding_status VALUES (?,?,?,?)",
                     (owned_env.alice_done, owned_env.obs_finding_key,
                      "confirmed", time.time()))
    before = owned_env.shared_db.read_bytes()
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text
    assert owned_env.shared_db.read_bytes() == before  # 未修改
    text = _docx_text(r.content)
    # confirmed 状态未从旧库串入（行内无决定 → 观察记录整段不渲染）
    assert "以下 AI 观察发现已人工拍板" not in text


# ---------- P2：多次拒绝后连接不泄漏、账户库仍可写 ----------

def test_repeated_rejections_leave_account_db_writable(owned_env: _Env) -> None:
    # 会话有效但 CSRF 错误 → 在事务内抛 AuthorizationError（泄漏高危路径）
    for _ in range(3):
        r = _export(owned_env, owned_env.alice_token, "b" * 43,
                    owned_env.alice_done)
        assert r.status_code == 403
    # 账户库仍可即时写入（BEGIN IMMEDIATE 需要写锁——若连接泄漏持
    # SHARED 锁，这里会 "database is locked"）
    token = owned_env.accounts.login("alice", "alice-owner-pass-123")
    rid = owned_env.owned.create(token, **_done_fields("泄漏后写入.docx", _TEXT))
    assert rid
    with sqlite3.connect(str(owned_env.account_db)) as conn:
        conn.execute("UPDATE reviews SET data=data WHERE id=?", (rid,))


# ---------- 阶段 C：发送前最终重验（monkeypatch 同步屏障） ----------

def _barrier(env: _Env, monkeypatch: pytest.MonkeyPatch,
             action: Callable[[], None]) -> None:
    """同步屏障：docx 生成期间执行在途变更——阶段 C 必须抓住。"""
    real = report_service.build_report_docx

    def wrapper(view: dict, warnings: list) -> bytes:
        action()
        return real(view, warnings)

    monkeypatch.setattr(report_service, "build_report_docx", wrapper)


def test_barrier_control_no_change_returns_200(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    _barrier(owned_env, monkeypatch, lambda: None)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text


def test_barrier_revoked_during_build_401(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    alice_id = owned_env.alice_id

    def revoke() -> None:
        owned_env.accounts.set_active(owned_env.admin_token, alice_id, False)

    _barrier(owned_env, monkeypatch, revoke)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 401
    assert not r.content.startswith(b"PK")  # 拒绝响应不含任何合同数据


def test_barrier_logout_during_build_401(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    stale_token = owned_env.alice_token

    def logout() -> None:
        owned_env.accounts.logout(stale_token)

    _barrier(owned_env, monkeypatch, logout)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 401


def test_barrier_password_change_during_build_401(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def change_pw() -> None:
        owned_env.accounts.change_password(
            owned_env.alice_token, "alice-owner-pass-123", "alice-new-pass-456")

    _barrier(owned_env, monkeypatch, change_pw)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 401  # 改密删除全部会话 → 在途请求也被拒


def test_barrier_expired_during_build_404(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    rid = owned_env.alice_done

    def backdate() -> None:
        with sqlite3.connect(str(owned_env.account_db)) as conn:
            conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                         (time.time() - 25 * 3600, rid))

    _barrier(owned_env, monkeypatch, backdate)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 404


def test_barrier_deleted_during_build_404(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    rid = owned_env.alice_done

    def delete_row() -> None:
        with sqlite3.connect(str(owned_env.account_db)) as conn:
            conn.execute("DELETE FROM reviews WHERE id=?", (rid,))

    _barrier(owned_env, monkeypatch, delete_row)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 404


def test_barrier_mutated_during_build_409(
    owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    rid = owned_env.alice_done

    def mutate_row() -> None:
        with sqlite3.connect(str(owned_env.account_db)) as conn:
            row = conn.execute("SELECT data FROM reviews WHERE id=?",
                               (rid,)).fetchone()
            data = json.loads(row[0])
            data["scorecard"]["total"] = 65  # 与已生成报告不一致
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), rid))

    _barrier(owned_env, monkeypatch, mutate_row)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 409  # 内容已变化 → 过期报告不得发出


# ---------- 本人导出成功 + 报告完整性 ----------

def test_owner_export_success_headers_and_determinism(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Content-Type"] == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    disposition = r.headers["Content-Disposition"]
    assert disposition.startswith("attachment;")
    assert 'filename="report.docx"' in disposition  # ASCII 兜底
    assert "filename*=UTF-8''" in disposition  # RFC5987 中文文件名
    assert r.content[:2] == b"PK"  # docx = ZIP 容器
    # 字节级确定性契约（report._normalize_docx_zip）：同输入两次导出同字节
    again = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                    owned_env.alice_done)
    assert again.status_code == 200
    assert again.content == r.content


def test_owner_export_report_complete_not_stripped(owned_env: _Env) -> None:
    """不以简化内容伪称完整报告：docx 文本须含行内全部关键数据。"""
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text
    text = _docx_text(r.content)
    assert "合同审查报告" in text
    assert "采购合同-样例.docx" in text
    assert owned_env.alice_done in text  # 报告编号绑定本人该行
    assert "共核查 3 项" in text
    assert "需关注 1" in text and "通过 1" in text and "本类不适用 1" in text
    assert "付款条件" in text and "付款时间未明确约定" in text
    assert "十日内支付合同总价款" in text
    assert "无证据票据" in text  # 手造行未带票据——如实声明，不冒充已核实
    assert "参考评分：72/100" in text
    assert "仅供签约前自查参考" in text  # disclaimer 空 → 默认免责句兜底
    assert "《中华人民共和国民法典》第五百一十条" in text
    # 现行导出范围说明（账户版口径；B7-5a 起取代旧「暂不含修订历史」文案）
    assert "报告只含本账户该次审查已读取并展示的内容；未读部分不写入结论" in text
    assert "修订历史章节只含已选定草案与连带影响分析" in text
    assert "AI 修改建议" not in text  # owned 行无修订数据 → 整节不渲染
    # 有修订数据时核对选定版正文：由 test_owned_workspace_frontend.py 全链路
    # E2E（⑥ 导出：报告带选定草案）覆盖；共享层形态在 test_b73b_report.py
    # 行内无决定 → 观察类发现记录整段不渲染（不伪造「已拍板」）
    assert "以下 AI 观察发现已人工拍板" not in text


# ---------- 仅本人：管理员与普通用户都不得越权 ----------

def test_admin_cannot_export_other_users_review(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.admin_token, owned_env.admin_csrf,
                owned_env.alice_done)
    assert r.status_code == 404  # 越权与不存在同响应，不泄露存在性


def test_user_cannot_export_admins_review(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.admin_done)
    assert r.status_code == 404


def test_admin_exports_own_review_success(owned_env: _Env) -> None:
    """「仅本人」不是封死管理员：admin 导出自己的审查正常。"""
    r = _export(owned_env, owned_env.admin_token, owned_env.admin_csrf,
                owned_env.admin_done)
    assert r.status_code == 200, r.text
    assert r.content[:2] == b"PK"
    assert "管理员合同.docx" in _docx_text(r.content)


# ---------- 不存在 / 无主 / 过期 / 未完成 / 失败 ----------

def test_unknown_review_id_404(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                "deadbeef0000")
    assert r.status_code == 404


def test_ownerless_row_404(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.orphan_done)
    assert r.status_code == 404


def test_expired_row_404(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_expired)
    assert r.status_code == 404


def test_processing_row_409(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_processing)
    assert r.status_code == 409


def test_error_row_409(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_error)
    assert r.status_code == 409


# ---------- 会话撤权 / 登出后旧 cookie ----------

def test_deactivated_and_relogged_old_cookie_401(owned_env: _Env) -> None:
    carol = create_active_account(
        owned_env.accounts, owned_env.admin_token, "carol", "丙用户",
        "carol-owner-pass-789", "user")
    token, csrf = _login(owned_env, "carol", "carol-owner-pass-789")
    # 撤权：停用账户 → 会话随删除 → 旧 cookie 立即失效
    owned_env.accounts.set_active(owned_env.admin_token, carol["id"], False)
    r = _export(owned_env, token, csrf, owned_env.alice_done)
    assert r.status_code == 401
    # 重新启用后旧 cookie 仍无效（重登才发新会话）
    owned_env.accounts.set_active(owned_env.admin_token, carol["id"], True)
    r = _export(owned_env, token, csrf, owned_env.alice_done)
    assert r.status_code == 401
    # 新登录可用；carol 不是该行 owner → 防护链过、行不可见
    token2, csrf2 = _login(owned_env, "carol", "carol-owner-pass-789")
    assert token2 != token
    r = _export(owned_env, token2, csrf2, owned_env.alice_done)
    assert r.status_code == 404


def test_logged_out_cookie_401(owned_env: _Env) -> None:
    create_active_account(
        owned_env.accounts, owned_env.admin_token, "dave", "丁用户",
        "dave-owner-pass-000", "user")
    token, csrf = _login(owned_env, "dave", "dave-owner-pass-000")
    owned_env.accounts.logout(token)
    r = _export(owned_env, token, csrf, owned_env.alice_done)
    assert r.status_code == 401


# ---------- CSRF ----------

def test_missing_csrf_403(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, None, owned_env.alice_done)
    assert r.status_code == 403


def test_wrong_csrf_403(owned_env: _Env) -> None:
    r = _export(owned_env, owned_env.alice_token, "x" * 43, owned_env.alice_done)
    assert r.status_code == 403


def test_other_session_csrf_403(owned_env: _Env) -> None:
    """CSRF 与会话绑定：alice 的 cookie 配 bob 会话的 csrf → 403。"""
    r = _export(owned_env, owned_env.alice_token, owned_env.admin_csrf,
                owned_env.alice_done)
    assert r.status_code == 403


# ---------- 试验开关（fail-closed 不暴露端点） ----------

def test_read_trial_disabled_404(owned_env: _Env,
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTRACT_ACCOUNT_READ_TRIAL", raising=False)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 404


def test_account_local_disabled_404(owned_env: _Env,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "0")
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 404


# ---------- 审查点 4：账户库内已迁移的 AI 发现状态如实采纳 ----------

def test_account_db_finding_statuses_honored(owned_env: _Env) -> None:
    """账户库 ai_finding_status（owner 授权数据）里的历史状态必须进报告
    ——不得因「不走共享库」而静默丢失历史状态。"""
    with sqlite3.connect(str(owned_env.account_db)) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, "
            "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY (review_id, finding_key))")
        conn.execute("INSERT OR REPLACE INTO ai_finding_status VALUES (?,?,?,?)",
                     (owned_env.alice_done, owned_env.obs_finding_key,
                      "confirmed", time.time()))
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text
    text = _docx_text(r.content)
    assert "以下 AI 观察发现已人工拍板" in text
    assert "【AI 发现】缺少验收标准" in text


def test_barrier_status_changed_during_build_409(
        owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """生成期间账户库发现状态 confirmed→disputed（行原文原样）：阶段 C
    必须把状态与阶段 A 快照比对——过期的人工结论不得随旧快照发出
    （Codex 双审 P1）。"""
    with sqlite3.connect(str(owned_env.account_db)) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, "
            "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY (review_id, finding_key))")
        conn.execute("INSERT OR REPLACE INTO ai_finding_status VALUES (?,?,?,?)",
                     (owned_env.alice_done, owned_env.obs_finding_key,
                      "confirmed", time.time()))
    rid = owned_env.alice_done

    def flip_status() -> None:
        with sqlite3.connect(str(owned_env.account_db)) as conn:
            conn.execute(
                "UPDATE ai_finding_status SET status='disputed' "
                "WHERE review_id=? AND finding_key=?",
                (rid, owned_env.obs_finding_key))

    _barrier(owned_env, monkeypatch, flip_status)
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 409  # 状态已变化、与阶段 A 快照不一致 → 拒发


# ---------- 审查点 3：合法非对象 JSON → 显式 503（非未控制 500） ----------

def _seed_raw_json_row(env: _Env, review_id: str, raw: str) -> None:
    with sqlite3.connect(str(env.account_db)) as conn:
        conn.execute(
            "INSERT INTO reviews (id, created_at, data, owner_user_id) "
            "VALUES (?,?,?,?)", (review_id, time.time(), raw, env.alice_id))


def test_null_json_row_503(owned_env: _Env) -> None:
    _seed_raw_json_row(owned_env, "nulljson0001", "null")
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                "nulljson0001")
    assert r.status_code == 503


def test_array_json_row_503(owned_env: _Env) -> None:
    _seed_raw_json_row(owned_env, "arrayjson01", "[1, 2]")
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                "arrayjson01")
    assert r.status_code == 503


# ---------- 审查点 1：WAL 快照后的在途撤权（线性化点语义实证） ----------

def test_revocation_after_phase_c_snapshot_does_not_block_response(
        owned_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """WAL 快照语义（Codex 审查点 1）：阶段 C **首次会话读取**即固定
    快照，其后提交的撤权对本事务不可见——响应按线性化点状态发出（200）。
    本测试明确不声称「事务关闭前所有撤权必拒」；撤权动作注入在阶段 C
    第一次 ``_session`` 返回之后（快照已建立）、行读取之前，确定性成立。
    （本测专用 WAL：生产账户库默认回滚日志——该模式下并发写方会阻塞到
    事务关闭后提交，可观察结果相同，见端点 docstring。）"""
    with sqlite3.connect(str(owned_env.account_db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
    calls = {"n": 0}
    real_session = AccountStore._session

    def counting_session(conn: sqlite3.Connection, token: str,
                         **kw: bool):
        actor = real_session(conn, token, **kw)
        calls["n"] += 1
        if calls["n"] == 2:  # 阶段 C 首次会话读取返回 = 快照已建立
            owned_env.accounts.set_active(
                owned_env.admin_token, owned_env.alice_id, False)
        return actor

    # staticmethod 包装：AccountStore 内部经 self._session 调用——普通
    # 函数会被绑定（self 误作首参），必须保持静态语义
    monkeypatch.setattr(AccountStore, "_session", staticmethod(counting_session))
    r = _export(owned_env, owned_env.alice_token, owned_env.alice_csrf,
                owned_env.alice_done)
    assert r.status_code == 200, r.text
    assert r.content[:2] == b"PK"  # 快照后的撤权不影响本次响应
    assert calls["n"] >= 2  # 撤权确实发生在阶段 C 首次会话读取之后


# ---------- 审查点 2：OWNED_LLM_EXECUTION=1 真实账户模式（独立子进程） ----------

_REAL_MODE_SCRIPT = '''
"""OWNED_LLM_EXECUTION=1 真实账户模式验证：独立进程、启动前设环境。"""
import asyncio
import io
import json
import os
import sqlite3
import sys
import time

base, root = sys.argv[1], sys.argv[2]

# 环境必须在任何 app import 之前设置（审查点 2：真实账户模式口径）
os.environ["OWNED_LLM_EXECUTION"] = "1"
os.environ["ACCOUNT_DB_PATH"] = os.path.join(base, "account.sqlite")
os.environ["STORE_DB_PATH"] = os.path.join(base, "legacy-shared-store.sqlite")
os.environ["ACCOUNT_LOCAL_ENABLED"] = "1"
os.environ["CONTRACT_ACCOUNT_READ_TRIAL"] = "1"
os.environ["PRECHECK_ENABLED"] = "false"
os.environ["QUALITY_ENABLED"] = "false"
os.environ["OBJECTIONS_ENABLED"] = "false"
os.environ["RATE_LIMIT_UPLOAD_PER_MINUTE"] = "0"
os.environ["RATE_LIMIT_ASK_PER_MINUTE"] = "0"
sys.path.insert(0, root)

import httpx
from docx import Document

from app.main import app
from app.services import store as store_module
from app.services.account_store import AccountStore
from app.services.ai_findings import _obs_key
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

# 模式真实性证明 1：账户模式下共享 store 单例必须是禁用桩
assert type(store_module.store).__name__ == "_ForbiddenSharedReviewStore", (
    type(store_module.store).__name__)

account_db = os.path.abspath(os.environ["ACCOUNT_DB_PATH"])
shared_db = os.path.abspath(os.environ["STORE_DB_PATH"])
accounts = AccountStore(account_db)
admin = accounts.bootstrap_admin("admin-user", "系统管理员", "bootstrap-admin-pass")
admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
alice = create_active_account(
    accounts, admin_token, "alice", "甲用户", "alice-owner-pass-123", "user")
owned = OwnedReviewStore(accounts, ReviewStore(account_db))
tok = accounts.login("alice", "alice-owner-pass-123")
csrf = accounts.session_info(tok)["csrf_token"]

text = "甲方应在验收合格后十日内支付合同总价款。"
obs_key = _obs_key("completeness", "缺少验收标准", "", "验收合格后")
rid = owned.create(
    tok,
    filename="采购合同-样例.docx", category="procurement",
    category_label="采购合同", status="done", stance="neutral",
    text=text, text_preview=text[:500], document_version="dv-real-0001",
    items=[{"id": "payment", "name": "付款条件", "status": "需关注",
            "note": "付款时间未明确约定", "quote": "十日内支付合同总价款"}],
    scorecard={"available": False, "reason": "未生成", "disclaimer": "",
               "caps_applied": []},
    policies=[],
    quality={"observations": [
        {"dimension": "completeness", "title": "缺少验收标准",
         "comment": "未见验收合格的具体标准", "quote": "验收合格后",
         "evidence": None}]},
    objections={"objections": []}, verify={"questions": []}, facts=[],
    completion={"completed": True},
)

# 共享库必须尚未存在（任何路径都还没碰过它）
assert not os.path.exists(shared_db), "前置检查：共享库在首次导出前不应存在"


async def run_export() -> httpx.Response:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    async with httpx.AsyncClient(transport=transport,
                                 base_url="http://127.0.0.1") as client:
        headers = {"Cookie": "agent_t_local_account=" + tok,
                   "x-csrf-token": csrf}
        return await client.get(
            f"/api/local-accounts/contracts/{rid}/export", headers=headers)


async def run_legacy_check() -> int:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51000))
    async with httpx.AsyncClient(transport=transport,
                                 base_url="http://127.0.0.1") as client:
        headers = {"Cookie": "agent_t_local_account=" + tok,
                   "x-csrf-token": csrf}
        legacy = await client.get(f"/api/review/{rid}/report", headers=headers)
        return legacy.status_code


# 哨兵前独立导出：共享库不存在时，导出全程不得创建/触达它
first = asyncio.run(run_export())
assert first.status_code == 200, (first.status_code, first.text[:300])
assert first.content[:2] == b"PK"
assert not os.path.exists(shared_db), "共享库在无哨兵导出后被创建"

# 模式真实性证明 2：旧共享合同 API 在账户模式下封闭（404）
assert asyncio.run(run_legacy_check()) == 404, "旧共享 API 未封闭"

# 状态哨兵：账户库 confirmed（owner 授权数据，须采纳）；
# 旧共享库预置同 review_id 相斥状态 disputed（不得串入）
with sqlite3.connect(account_db) as conn:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, "
        "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
        "PRIMARY KEY (review_id, finding_key))")
    conn.execute("INSERT OR REPLACE INTO ai_finding_status VALUES (?,?,?,?)",
                 (rid, obs_key, "confirmed", time.time()))
with sqlite3.connect(shared_db) as conn:
    conn.execute(
        "CREATE TABLE ai_finding_status (review_id TEXT NOT NULL, "
        "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
        "PRIMARY KEY (review_id, finding_key))")
    conn.execute("INSERT INTO ai_finding_status VALUES (?,?,?,?)",
                 (rid, obs_key, "disputed", time.time()))
shared_before = open(shared_db, "rb").read()

# 哨兵后复导出：状态采纳 + 共享库字节不变
second = asyncio.run(run_export())
assert second.status_code == 200, (second.status_code, second.text[:300])
assert second.content[:2] == b"PK"
assert open(shared_db, "rb").read() == shared_before, "旧共享库被创建/修改"

doc = Document(io.BytesIO(second.content))
parts = [p.text for p in doc.paragraphs]
for table in doc.tables:
    for row in table.rows:
        parts.extend(cell.text for cell in row.cells)
full_text = "\\n".join(parts)
assert "已人工拍板" in full_text and "缺少验收标准" in full_text, "账户库状态未采纳"
assert "已争议撤回" not in full_text, "旧共享库同 ID 状态串入"

print(json.dumps({"ok": True, "review_id": rid}, ensure_ascii=False))
'''


def test_real_account_mode_export_in_fresh_subprocess(tmp_path: Path) -> None:
    """审查点 2：OWNED_LLM_EXECUTION=1 全新独立进程、启动前设好账户/
    审查临时路径与账户开关——本人导出成功、旧共享库未创建/未修改、
    同 ID 状态不串、账户库状态被采纳、旧共享 API 封闭（404）。"""
    repo = Path(__file__).resolve().parents[1]
    script = tmp_path / "real_account_mode_export.py"
    script.write_text(_REAL_MODE_SCRIPT, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), str(tmp_path), str(repo)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
        cwd=str(repo))
    assert proc.returncode == 0, (
        f"子进程失败 rc={proc.returncode}\nstdout={proc.stdout}\n"
        f"stderr={proc.stderr[-2000:]}")
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True
