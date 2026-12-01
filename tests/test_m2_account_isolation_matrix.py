# -*- coding: utf-8 -*-
"""M2 账户与合同隔离矩阵：双账户交叉访问/撤权负向（真实 HTTP 面，合成隔离库）。

收口对象（boss 指令：真实可用入口，非脚手架）——**账户与合同已测
REST 端点子集**的负向授权矩阵（配套可审阅文档
docs/m2-account-isolation-matrix.md；范围限定与未覆盖端点清单见该文档
——规则管理 12 端点与 accounts capability/logout/create/role 未纳入，
进程内夹具未启用完整五开关，不声称全端点全景）：

  A 归属：双账户互查（list/detail/export 全部强制 owner_user_id，管理员
    同样仅本人——管理员对自己行 200 证明 404 非全局拒绝）；
  B CSRF：无令牌/错令牌 403（读端点同样要求）；
  C 撤权（停用）：session/list/detail/export/login 全 401（会话随停用
    删除且 _session 校验 active=1）；管理员侧不受影响；重新激活后旧
    cookie 仍 401（会话已删，非状态恢复）、重新登录才恢复；
  D 密码重置撤权：admin 重置→旧会话 401；错误 admin_password 重置不
    撤权（先证后撤）；临时密码登录成功但受限（must_change_password）→
    list/detail/export 全 403「请先修改临时密码」；改密后恢复访问；
  E 角色越权：普通用户访问管理员端点 403（含停用管理员/重置他人密码）；
    最后一名管理员不可停用/降权（HTTP 面 403）；
  F 上传入口撤权/受限负向（子进程——上传路由需 OWNED_LLM_EXECUTION=1
    进程级环境，沿 test_owned_upload_integration 模式；负向行在任务创
    建前被拒，断言零任务产生、零模型调用）。

边界如实：本矩阵覆盖账户与合同已测 REST 端点子集的负向授权面；**不
声称全面隔离/全端点全景**——规则管理 12 端点、accounts
capability/logout/create/role、共享 API 面旧页、网络层、并发竞态均不
在本矩阵（清单与出处见矩阵文档）。合成隔离临时库；无真实模型密钥；
**测试路径未触发模型调用**（负向行在任务创建前被拒）——**未验证整个
进程网络隔离**。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app  # noqa: E402
from app.services.account_store import AccountStore  # noqa: E402
from app.services.owned_review_store import OwnedReviewStore  # noqa: E402
from app.services.store import ReviewStore  # noqa: E402
from tests.helpers import create_active_account  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_ADMIN_PASSWORD = "m2-admin-pass-123"
_ALICE_PASSWORD = "m2-alice-pass-123"
_ORIGIN = {"Origin": "http://127.0.0.1:8000"}


def _done_row(filename: str) -> dict:
    """与 owned_review_worker._RESULT_KEYS 同构的 done 行最小载荷（沿
    test_local_owned_export 同口径；非简化摘要——读路径消费字段全在场）。"""
    return {
        "filename": filename,
        "category": "procurement",
        "category_label": "采购合同",
        "status": "done",
        "stance": "neutral",
        "text": "【虚构合同·演示专用】采购合同（虚构）：甲方向乙方采购办公设备。",
        "text_preview": "【虚构合同·演示专用】采购合同（虚构）",
        "document_version": "dv-m2-matrix-0001",
        "items": [{"id": "payment", "name": "价款与支付", "status": "通过",
                   "note": "条款基本可接受", "quote": "验收合格后支付"}],
        "scorecard": {"available": True, "total": 80,
                      "tier": {"label": "中风险"}, "summary": "矩阵合成行。",
                      "disclaimer": "", "caps_applied": []},
        "policies": [],
        "quality": {},
        "objections": {},
        "verify": {},
        "facts": [],
        "completion": {"completed": True},
    }


@pytest.fixture()
def matrix_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """每测独立合成环境：隔离账户库+合同库（function 级防状态污染）。"""
    account_db = tmp_path / "m2-account.sqlite"
    monkeypatch.setenv("ACCOUNT_LOCAL_ENABLED", "1")
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(account_db.resolve()))
    monkeypatch.setenv("STORE_DB_PATH", str((tmp_path / "m2-reviews.sqlite").resolve()))
    monkeypatch.setenv("CONTRACT_ACCOUNT_READ_TRIAL", "1")
    monkeypatch.delenv("RULE_DRAFTS_DB_PATH", raising=False)

    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin("m2admin", "矩阵管理员", _ADMIN_PASSWORD)
    admin_token = accounts.login("m2admin", _ADMIN_PASSWORD)
    alice = create_active_account(
        accounts, admin_token, "malice", "矩阵甲用户", _ALICE_PASSWORD, "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(account_db)))
    alice_token = accounts.login("malice", _ALICE_PASSWORD)
    alice_csrf = accounts.session_info(alice_token)["csrf_token"]
    admin_csrf = accounts.session_info(admin_token)["csrf_token"]
    alice_done = owned.create(alice_token, **_done_row("甲的虚构合同.txt"))
    admin_done = owned.create(admin_token, **_done_row("管理员虚构合同.txt"))
    return SimpleNamespace(
        accounts=accounts, alice_id=alice["id"], admin_id=admin["id"],
        alice_token=alice_token, alice_csrf=alice_csrf,
        admin_token=admin_token, admin_csrf=admin_csrf,
        alice_done=alice_done, admin_done=admin_done)


def _client() -> TestClient:
    # 回环直连（client=(127.0.0.1,…)）：非回环源负向由既有专项覆盖
    return TestClient(app, base_url="http://127.0.0.1:8000",
                      client=("127.0.0.1", 12345))


def _h(token: str, csrf: str | None = None) -> dict[str, str]:
    headers = {"Cookie": f"agent_t_local_account={token}"}
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return headers


def test_dual_account_ownership_and_csrf_matrix(matrix_env: SimpleNamespace) -> None:
    """A 归属 + B CSRF：双账户互查负向（真实 HTTP 面）。"""
    env = matrix_env
    with _client() as client:
        # —— A：甲列表含己方行、不含管理员行（id 与文件名双口径）——
        alice_list = client.get(
            "/api/local-accounts/contracts",
            headers=_h(env.alice_token, env.alice_csrf))
        assert alice_list.status_code == 200
        alice_rows = json.dumps(alice_list.json(), ensure_ascii=False)
        assert env.alice_done in alice_rows and "甲的虚构合同.txt" in alice_rows
        assert env.admin_done not in alice_rows and "管理员虚构合同.txt" not in alice_rows
        # 管理员同样仅本人（admin_done 在场证明其列表非空、404 非全局拒绝）
        admin_list = client.get(
            "/api/local-accounts/contracts",
            headers=_h(env.admin_token, env.admin_csrf))
        assert admin_list.status_code == 200
        admin_rows = json.dumps(admin_list.json(), ensure_ascii=False)
        assert env.admin_done in admin_rows
        assert env.alice_done not in admin_rows and "甲的虚构合同.txt" not in admin_rows
        # 详情/导出交叉 404（双方互查；双方带各自有效 CSRF——排除令牌缺失假拒绝）
        assert client.get(f"/api/local-accounts/contracts/{env.admin_done}",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 404
        assert client.get(f"/api/local-accounts/contracts/{env.alice_done}",
                          headers=_h(env.admin_token, env.admin_csrf)).status_code == 404
        assert client.get(f"/api/local-accounts/contracts/{env.alice_done}/export",
                          headers=_h(env.admin_token, env.admin_csrf)).status_code == 404
        assert client.get(f"/api/local-accounts/contracts/{env.admin_done}/export",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 404
        # 本人路径 200 正控（证明 404 来自归属过滤而非行缺失/端点不可用）：
        # 双方 detail 200 + 双方 export 200（导出正控双向对称）
        assert client.get(f"/api/local-accounts/contracts/{env.alice_done}",
                          headers=_h(env.alice_token, env.alice_csrf)).json()[
            "filename"] == "甲的虚构合同.txt"
        assert client.get(f"/api/local-accounts/contracts/{env.admin_done}",
                          headers=_h(env.admin_token, env.admin_csrf)).status_code == 200
        assert client.get(f"/api/local-accounts/contracts/{env.alice_done}/export",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 200
        assert client.get(f"/api/local-accounts/contracts/{env.admin_done}/export",
                          headers=_h(env.admin_token, env.admin_csrf)).status_code == 200
        # —— B：CSRF 缺失/错误一律 403（读端点同样要求）——
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(env.alice_token)).status_code == 403
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(env.alice_token, "x" * 43)).status_code == 403
        assert client.get(f"/api/local-accounts/contracts/{env.alice_done}",
                          headers=_h(env.alice_token)).status_code == 403
        assert client.get(f"/api/local-accounts/contracts/{env.alice_done}/export",
                          headers=_h(env.alice_token)).status_code == 403


def test_deactivation_revocation_matrix(matrix_env: SimpleNamespace) -> None:
    """C 撤权：停用即全端点 401；重激活不复活旧会话；最后一名管理员保护。"""
    env = matrix_env
    with _client() as client:
        assert client.post(
            f"/api/local-accounts/users/{env.alice_id}/active",
            json={"active": False}, headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)}
        ).status_code == 200
        # 停用后：甲的会话在全部合同/账户入口 401（401 非登录态，区别 403/404）
        for path in ("/api/local-accounts/session",
                     "/api/local-accounts/contracts",
                     f"/api/local-accounts/contracts/{env.alice_done}",
                     f"/api/local-accounts/contracts/{env.alice_done}/export"):
            resp = client.get(path, headers=_h(env.alice_token, env.alice_csrf))
            assert resp.status_code == 401, f"{path} 应 401（实际 {resp.status_code}）"
        # 旧密码登录 401（login 亦拒绝停用账户）
        assert client.post("/api/local-accounts/login",
                           json={"username": "malice", "password": _ALICE_PASSWORD},
                           headers=_ORIGIN).status_code == 401
        # 管理员侧不受影响
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(env.admin_token, env.admin_csrf)).status_code == 200
        # 重新激活：旧 cookie **仍 401**（停用时已删会话——非状态恢复即用）
        assert client.post(
            f"/api/local-accounts/users/{env.alice_id}/active",
            json={"active": True}, headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)}
        ).status_code == 200
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 401
        # 重新登录才恢复访问
        relogin = client.post("/api/local-accounts/login",
                              json={"username": "malice", "password": _ALICE_PASSWORD},
                              headers=_ORIGIN)
        assert relogin.status_code == 200
        relogin_cookie = relogin.cookies.get("agent_t_local_account")
        assert relogin_cookie, "重登录必须下发会话 cookie"
        new_csrf = relogin.json()["csrf_token"]
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(relogin_cookie, new_csrf)).status_code == 200
        # 最后一名管理员不可停用/降权（HTTP 面 403，且不得删管理员自身会话）
        guard = client.get("/api/local-accounts/session",
                           headers=_h(env.admin_token, env.admin_csrf))
        assert guard.status_code == 200
        assert client.post(
            f"/api/local-accounts/users/{env.admin_id}/active",
            json={"active": False}, headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)}
        ).status_code == 403
        # 降权同门禁（独立复核：removes_admin 判定同样覆盖 role 变更）——
        # 最后管理员**本人有效 CSRF** 改普通角色 → 403
        assert client.post(
            f"/api/local-accounts/users/{env.admin_id}/role",
            json={"role": "user"}, headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)}
        ).status_code == 403
        # 正控：管理员会话仍有效且角色未变（403 来自保护门禁而非会话损坏）
        after = client.get("/api/local-accounts/session",
                           headers=_h(env.admin_token, env.admin_csrf))
        assert after.status_code == 200
        assert after.json()["user"]["role"] == "admin"


def test_password_reset_revocation_matrix(matrix_env: SimpleNamespace) -> None:
    """D 密码重置：错误 admin_password 不撤权；正确重置撤权+受限会话门禁。"""
    env = matrix_env
    with _client() as client:
        # 错误 admin_password：重置被拒，甲的会话**不受影响**（不得借错误凭据撤权）
        wrong = client.post(
            f"/api/local-accounts/users/{env.alice_id}/password",
            json={"new_password": "m2-temp-pass-456", "admin_password": "wrong-pass-123"},
            headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)})
        assert wrong.status_code in (401, 403)
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 200
        # 正确重置：旧会话立即 401（重置删目标全部会话）
        assert client.post(
            f"/api/local-accounts/users/{env.alice_id}/password",
            json={"new_password": "m2-temp-pass-456", "admin_password": _ADMIN_PASSWORD},
            headers={**_ORIGIN, **_h(env.admin_token, env.admin_csrf)}
        ).status_code == 200
        assert client.get("/api/local-accounts/session",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 401
        # 临时密码登录成功但受限：合同读路径 403「请先修改临时密码」
        temp_login = client.post("/api/local-accounts/login",
                                 json={"username": "malice",
                                       "password": "m2-temp-pass-456"}, headers=_ORIGIN)
        assert temp_login.status_code == 200
        assert temp_login.json()["user"]["must_change_password"] is True
        temp_token = temp_login.cookies.get("agent_t_local_account")
        assert temp_token, "临时密码登录必须下发会话 cookie"
        temp_csrf = temp_login.json()["csrf_token"]
        for path in ("/api/local-accounts/contracts",
                     f"/api/local-accounts/contracts/{env.alice_done}",
                     f"/api/local-accounts/contracts/{env.alice_done}/export"):
            resp = client.get(path, headers=_h(temp_token, temp_csrf))
            assert resp.status_code == 403, f"{path} 受限会话应 403（实际 {resp.status_code}）"
        # 改密后恢复访问（改密删旧会话→重登）
        assert client.post(
            "/api/local-accounts/password",
            json={"current_password": "m2-temp-pass-456", "new_password": "m2-new-pass-789"},
            headers={**_ORIGIN, **_h(temp_token, temp_csrf)}
        ).status_code == 200
        assert client.get("/api/local-accounts/contracts",
                          headers=_h(temp_token, temp_csrf)).status_code == 401
        final_login = client.post("/api/local-accounts/login",
                                  json={"username": "malice",
                                        "password": "m2-new-pass-789"}, headers=_ORIGIN)
        assert final_login.status_code == 200
        final_cookie = final_login.cookies.get("agent_t_local_account")
        assert final_cookie, "改密后重登录必须下发会话 cookie"
        assert client.get(
            "/api/local-accounts/contracts",
            headers=_h(final_cookie, final_login.json()["csrf_token"])).status_code == 200


def test_role_privilege_matrix(matrix_env: SimpleNamespace) -> None:
    """E 角色越权：普通用户访问管理员端点一律 403（带有效 CSRF——排除令牌缺失）。"""
    env = matrix_env
    with _client() as client:
        assert client.get("/api/local-accounts/users",
                          headers=_h(env.alice_token, env.alice_csrf)).status_code == 403
        assert client.post(
            f"/api/local-accounts/users/{env.admin_id}/active",
            json={"active": False}, headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}
        ).status_code == 403
        assert client.post(
            f"/api/local-accounts/users/{env.admin_id}/role",
            json={"role": "user"}, headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}
        ).status_code == 403
        assert client.post(
            f"/api/local-accounts/users/{env.admin_id}/password",
            json={"new_password": "m2-hijack-pass-00", "admin_password": _ADMIN_PASSWORD},
            headers={**_ORIGIN, **_h(env.alice_token, env.alice_csrf)}
        ).status_code == 403
        # 管理员本人同端点 200/正常（403 来自角色而非端点缺失）
        assert client.get("/api/local-accounts/users",
                          headers=_h(env.admin_token, env.admin_csrf)).status_code == 200


_UPLOAD_GATE_SCRIPT = r'''
import json, os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app
from app.services.account_store import AccountStore
from app.services.owned_llm_ledger import OwnedLLMLedger
from app.services.owned_review_jobs import OwnedReviewJobs
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

admin_pass, alice_pass, bob_pass = sys.argv[1], sys.argv[2], sys.argv[3]
db = Path(os.environ["ACCOUNT_DB_PATH"])
accounts = AccountStore(db)
accounts.bootstrap_admin("m2admin", "矩阵管理员", admin_pass)
admin_token = accounts.login("m2admin", admin_pass)
create_active_account(accounts, admin_token, "malice", "矩阵甲用户", alice_pass, "user")
create_active_account(accounts, admin_token, "mbob", "矩阵乙用户", bob_pass, "user")
# 预建任务/账本表（应用启动恢复巡检要求四表齐备；空表=负向行零产生的真前提）
jobs = OwnedReviewJobs(OwnedReviewStore(accounts, ReviewStore(str(db))))
OwnedLLMLedger(jobs)
alice_token = accounts.login("malice", alice_pass)
alice_csrf = accounts.session_info(alice_token)["csrf_token"]
bob_token = accounts.login("mbob", bob_pass)
bob_csrf = accounts.session_info(bob_token)["csrf_token"]

def client(): return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
origin = {"Origin": "http://127.0.0.1:8000"}
body = {"pasted_text": "【虚构合同·演示专用】采购合同（虚构）。", "category": "procurement", "stance": "neutral"}

with client() as c:
    # 活跃会话缺 CSRF → 403（在任务创建前拒绝）
    r = c.post("/api/local-accounts/contracts/upload", data=body, headers={**origin, "Cookie": f"agent_t_local_account={alice_token}"})
    assert r.status_code == 403, f"缺 CSRF 应 403：{r.status_code}"
    # 受限会话（临时密码未改）→ 403。重置先删旧会话——必须用临时密码
    # **新登录**产生的受限会话（must_change_password=1）才有此门禁
    admin_csrf = accounts.session_info(admin_token)["csrf_token"]
    alice_id = next(u["id"] for u in accounts.list_users(admin_token) if u["username"] == "malice")
    accounts.reset_password(admin_token, alice_id, "m2-temp-pass-456", admin_pass)
    temp_login = accounts.login("malice", "m2-temp-pass-456")
    temp_csrf = accounts.session_info(temp_login)["csrf_token"]
    r = c.post("/api/local-accounts/contracts/upload", data=body,
               headers={**origin, "Cookie": f"agent_t_local_account={temp_login}", "X-CSRF-Token": temp_csrf})
    assert r.status_code == 403, f"受限会话上传应 403：{r.status_code}"
    # 撤权（停用 mbob）→ 401（在任务创建前拒绝；旧 cookie 不得受理上传）
    bob_id = next(u["id"] for u in accounts.list_users(admin_token) if u["username"] == "mbob")
    accounts.set_active(admin_token, bob_id, False)
    r = c.post("/api/local-accounts/contracts/upload", data=body,
               headers={**origin, "Cookie": f"agent_t_local_account={bob_token}", "X-CSRF-Token": bob_csrf})
    assert r.status_code == 401, f"撤权会话上传应 401：{r.status_code}"
    # 三次负向全部在任务创建前拒绝：任务表必须为空（零孤儿任务、零模型调用）
    with accounts._connect() as conn:
        n = conn.execute("SELECT COUNT(*) FROM owned_review_jobs").fetchone()[0]
        ledger = conn.execute("SELECT COUNT(*) FROM owned_llm_attempts").fetchone()[0]
    assert n == 0 and ledger == 0, f"负向行不得产生任务/账本记录：jobs={n} attempts={ledger}"
print("UPLOAD_GATE_OK")
'''


def test_upload_auth_gate_revocation_and_restricted(tmp_path: Path) -> None:
    """F 上传入口撤权/受限负向（子进程——上传路由需进程级
    OWNED_LLM_EXECUTION=1 才越过 404 门；负向行零任务零模型调用）。"""
    account_db = tmp_path / "m2-upload-gate.sqlite"
    env = {key: os.environ[key] for key in
           ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
            "APPDATA", "LOCALAPPDATA", "USERPROFILE") if key in os.environ}
    env.update(
        OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1",
        ACCOUNT_DB_PATH=str(account_db.resolve()),
        STORE_DB_PATH=str((tmp_path / "m2-upload-gate-reviews.sqlite").resolve()),
        RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1",
        CONTRACT_ACCOUNT_UPLOAD_TRIAL="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    forbidden = [key for key in env
                 if "API_KEY" in key.upper() and env[key] != ""]
    assert not forbidden, f"子进程环境不得含真实密钥：{forbidden}"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _UPLOAD_GATE_SCRIPT,
         _ADMIN_PASSWORD, _ALICE_PASSWORD, "m2-bob-pass-456"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", timeout=120)
    assert proc.returncode == 0, (
        f"上传入口撤权/受限负向失败（退出码 {proc.returncode}）：\n"
        + (proc.stdout or "")[-500:] + "\n--- stderr ---\n"
        + (proc.stderr or "")[-1500:])
    assert "UPLOAD_GATE_OK" in proc.stdout
