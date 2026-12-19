# -*- coding: utf-8 -*-
"""Owned 问答专属 attempt/调用账本——合成临时库全路径测试。

被测对象：``app/services/owned_ask_attempts.OwnedAskAttempts``（仅本地
实验地基：无路由、无网络/模型调用、不写旧共享库；发送前仅模拟
pending；崩溃/超时 → unknown，禁止自动重发；预算默认拒绝）。

覆盖（boss 指令逐项）：
- 原子绑定：owner/review/session/request_id+指纹一次事务写入；secret
  仅存哈希；并发同请求（真线程 + 屏障）恰一次预留、其余 inflight；
- 指纹/唯一性：pending 指纹不一致 conflict；success/unknown 旧行一律
  conflict（禁止自动重发）；failed 旧行保留审计、允许用户主动新预留；
- 结算严格性：仅 pending 可结算、仅持 secret 者、同 session；错
  secret/跨 owner → 拒且行保持 pending；重复结算 conflict；
- 撤权/过期：logout 后结算被拒（pending 留存 → reconcile 收口
  unknown）；TTL 过期 → not_found；
- unknown 双通道：持有者 mark_unknown + 维护 reconcile（阈值校验、
  limit、坏时间行入选、不触碰新鲜行/已收口行）；
- 结构完整性：表/标记不成对、DDL 篡改、索引缺失、列集不符、FK 违例
  → init fail-closed；维护通道 data_integrity_check=False 可进入；
- 旧库升级：无表无标记 → 成对创建；二次 init 幂等；
- 预算默认拒绝：未配置=0=不得真实外发；非法配置 fail-fast；
- 审计隔离：owner 范围读取、不含 secret 哈希。

本套测试不断言「技术禁网」——账本层零网络调用是代码事实（模块无任何
传输依赖），真实外发属未来接线且须显式预算配置。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.services.account_store import AccountStore
from app.services.owned_ask_attempts import (OwnedAskAttempts, OwnedAskLedgerError,
                                             configured_ask_outbound_budget,
                                             outbound_budget_configured)
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_FP = "qh-fingerprint01"
_TTL = 24 * 3600
_ROOT = Path(__file__).resolve().parents[1]   # 项目根（app 包所在）


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """每测独立合成库：bootstrap 管理员 + alice(user) + bob(admin)；
    alice 拥有一个 done 审查；账本 ttl=24h。"""
    monkeypatch.setenv("STORE_DB_PATH", str(tmp_path / "shared-unused.sqlite"))
    monkeypatch.delenv("OWNED_ASK_OUTBOUND_BUDGET", raising=False)
    account_db = tmp_path / "account.sqlite"
    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin("admin-user", "系统管理员", "bootstrap-admin-pass")
    admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
    alice = create_active_account(accounts, admin_token, "alice", "甲用户",
                                  "alice-owner-pass-123", "user")
    create_active_account(accounts, admin_token, "bobsys", "乙管理员",
                          "bob-admin-pass-456", "admin")
    owned = OwnedReviewStore(accounts, ReviewStore(str(account_db)))
    alice_token = accounts.login("alice", "alice-owner-pass-123")
    bob_token = accounts.login("bobsys", "bob-admin-pass-456")
    done = owned.create(alice_token, filename="采购合同-样例.docx",
                        category="procurement", status="done", text="样例正文。")
    attempts = OwnedAskAttempts(accounts, ttl_seconds=_TTL)
    return {"accounts": accounts, "owned": owned, "account_db": account_db,
            "admin_id": admin["id"], "alice_id": alice["id"],
            "alice_token": alice_token, "bob_token": bob_token,
            "alice_done": done, "attempts": attempts}


def _expect_error(code: str, fn):
    with pytest.raises(OwnedAskLedgerError) as exc_info:
        fn()
    assert exc_info.value.code == code, (
        f"期待 {code}，实际 {exc_info.value.code}：{exc_info.value}")
    return exc_info.value


def _raw_rows(env, sql, params=()):
    with sqlite3.connect(str(env["account_db"])) as conn:
        return conn.execute(sql, params).fetchall()


# ---------- 预留：原子绑定 / secret 仅存哈希 / 并发唯一 ----------

def test_reserve_creates_pending_with_hashed_secret(env):
    attempts = env["attempts"]
    result = attempts.reserve(env["alice_token"], env["alice_done"],
                              request_id="req-1", fingerprint=_FP)
    assert result["status"] == "reserved"
    assert result["secret"] and len(result["secret"]) >= 32
    rows = _raw_rows(env, "SELECT secret_hash, outcome, request_id, fingerprint "
                          "FROM owned_ask_attempts")
    assert len(rows) == 1
    secret_hash = rows[0][0]
    assert secret_hash != result["secret"], "secret 必须只存哈希"
    assert re.fullmatch(r"[0-9a-f]{64}", secret_hash)
    assert hashlib.sha256(result["secret"].encode()).hexdigest() == secret_hash
    assert rows[0][1] == "pending" and rows[0][2] == "req-1" and rows[0][3] == _FP
    again = attempts.reserve(env["alice_token"], env["alice_done"],
                             request_id="req-1", fingerprint=_FP)
    assert again == {"status": "inflight", "attempt_id": result["attempt_id"]}, (
        "并发/重复同请求不得二次预留，也不得返回 secret")
    assert len(_raw_rows(env, "SELECT id FROM owned_ask_attempts")) == 1


def test_reserve_fingerprint_mismatch_conflict(env):
    attempts = env["attempts"]
    attempts.reserve(env["alice_token"], env["alice_done"],
                     request_id="req-2", fingerprint=_FP)
    _expect_error("conflict", lambda: attempts.reserve(
        env["alice_token"], env["alice_done"],
        request_id="req-2", fingerprint="qh-otherfingerprint"))
    _expect_error("invalid", lambda: attempts.reserve(
        env["alice_token"], env["alice_done"],
        request_id="req-2", fingerprint="short"))   # 指纹形态校验


def test_reserve_fingerprint_binding_covers_failed_history(env):
    """全部历史先校验内容绑定：failed 旧行同指纹 → 主动重试放行；
    failed 旧行**换指纹 → conflict**（不得绕过绑定重发）。"""
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    first = attempts.reserve(token, done, request_id="bind-1", fingerprint=_FP)
    attempts.settle(token, done, "bind-1", first["attempt_id"], first["secret"],
                    outcome="failed")
    _expect_error("conflict", lambda: attempts.reserve(
        token, done, request_id="bind-1", fingerprint="qh-otherfingerprint"))
    same = attempts.reserve(token, done, request_id="bind-1", fingerprint=_FP)
    assert same["status"] == "reserved", "同指纹的 failed 重试仍兼容"


def test_ttl_seconds_must_be_explicit_and_finite(env):
    """TTL 必须显式传入同源值（禁止默认 0 静默绕过过期合同）；负数/
    非有限数/错误类型 fail-closed；0 = 显式声明不限。"""
    accounts = env["accounts"]
    with pytest.raises(TypeError):
        OwnedAskAttempts(accounts)   # type: ignore[call-arg]  缺 ttl_seconds = 误用
    for bad in (-1, float("nan"), float("inf"), True, "86400"):
        with pytest.raises(RuntimeError):
            OwnedAskAttempts(accounts, ttl_seconds=bad)   # type: ignore[arg-type]
    assert OwnedAskAttempts(accounts, ttl_seconds=0) is not None


def test_contract_deletion_preserves_content_free_ledger(env):
    """**真实 TTL 清理路径**（owned.get 命中过期 → _remove_expired）删除
    合同后，无专用合同原文字段的账本证据（在途/已结算）都保留——但
    request_id/指纹等**值由调用方传入，须由可信上游约束，尚不能保证
    不含敏感信息**；结算/读取如实拒绝；维护收口仍可进行。"""
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    settled = attempts.reserve(token, done, request_id="del-1", fingerprint=_FP)
    attempts.settle(token, done, "del-1", settled["attempt_id"], settled["secret"],
                    outcome="success", input_tokens=5, output_tokens=6)
    pending = attempts.reserve(token, done, request_id="del-2", fingerprint=_FP)
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                     (time.time() - 48 * 3600, done))
    # 真实清理路径：owned.get 命中过期即 _remove_expired（production 口径）
    assert env["owned"].get(token, done) is None, "过期合同经真实清理路径删除"
    assert _raw_rows(env, "SELECT COUNT(*) FROM reviews WHERE id=?",
                     (done,))[0][0] == 0
    _expect_error("not_found", lambda: attempts.settle(
        token, done, "del-2", pending["attempt_id"], pending["secret"],
        outcome="success"))
    _expect_error("not_found", lambda: attempts.get_attempts(token, done))
    assert attempts.reconcile(older_than=600, now=time.time() + 3600) == 1, (
        "合同删除后维护收口仍可进行（pending → unknown，不推断发送）")
    columns = {row[1] for row in _raw_rows(env, "PRAGMA table_info(owned_ask_attempts)")}
    assert columns == {"id", "review_id", "owner_user_id", "session_hash",
                       "request_id", "fingerprint", "secret_hash", "outcome",
                       "created_at", "finished_at", "input_tokens",
                       "output_tokens"}, (
        "列集固定为元数据字段（无专用原文字段；字段值须可信上游约束，"
        "不能保证不含敏感信息）")
    rows = _raw_rows(env, "SELECT id, outcome FROM owned_ask_attempts ORDER BY id")
    assert len(rows) == 2, "无专用原文字段的账本证据不随真实清理丢失（不擅自删历史）"
    assert OwnedAskAttempts(env["accounts"], ttl_seconds=_TTL) is not None


# ---------- 真实双进程竞争（同库两独立进程抢同一 request_id；零网络） ----------

# 子进程脚本：独立解释器实例内 login + reserve（-I 隔离模式经 sys.path
# 注入项目路径；与 account_review_migration._reference 同口径）
_RACE_SCRIPT = r'''
import json, sqlite3, sys, time
from pathlib import Path
sys.path[:0] = json.loads(sys.argv[1])
from app.services.account_store import AccountStore
from app.services.owned_ask_attempts import OwnedAskAttempts, OwnedAskLedgerError
accounts = AccountStore(Path(sys.argv[2]))
attempts = OwnedAskAttempts(accounts, ttl_seconds=86400)
token = accounts.login("alice", "alice-owner-pass-123")
while time.time() < float(sys.argv[4]):
    pass   # 等到共同起跑时刻，最大化两进程同时在途的窗口
try:
    result = attempts.reserve(token, sys.argv[3], request_id="proc-race",
                              fingerprint="qh-procrace0001")
    print(json.dumps({"status": result.get("status"),
                      "attempt_id": result.get("attempt_id")}))
except OwnedAskLedgerError as exc:
    print(json.dumps({"status": "error:" + exc.code, "message": str(exc)}))
'''


def test_two_real_processes_no_duplicate_pending(env, tmp_path):
    """同一数据库、**真实两个独立进程**（独立解释器实例/独立连接/独立
    内存注册域）竞争同一 request_id：恰一次 reserved、其余 inflight、
    库内 pending 恰一行——BEGIN IMMEDIATE 串行化 + pending 唯一索引的
    跨进程保证（无网络、无模型调用）。"""
    env_overrides = {key: os.environ[key]
                     for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC",
                                 "PATHEXT", "TEMP", "TMP") if key in os.environ}
    env_overrides.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1",
                         STORE_DB_PATH=str(tmp_path / "shared-unused.sqlite"))
    start = time.time() + 1.5
    args = [json.dumps([str(_ROOT)]), str(env["account_db"]), env["alice_done"],
            str(start)]
    procs = [subprocess.Popen([sys.executable, "-I", "-B", "-c", _RACE_SCRIPT,
                               *args], env=env_overrides,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for _ in range(2)]
    outputs = []
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=60)
        outputs.append((proc.returncode, stdout.strip(), stderr.strip()))
    parsed = []
    for returncode, stdout, stderr in outputs:
        assert returncode == 0, f"子进程异常退出：{stderr}"
        parsed.append(json.loads(stdout))
    statuses = sorted(item["status"] for item in parsed)
    assert statuses == ["inflight", "reserved"], (
        f"两独立进程竞争同一 request_id 必须恰一次预留：{parsed}")
    rows = _raw_rows(env, "SELECT COUNT(*), SUM(outcome='pending') "
                          "FROM owned_ask_attempts WHERE request_id='proc-race'")
    assert rows[0][0] == 1 and rows[0][1] == 1, (
        "跨进程竞争后库内 pending 必须恰一行（不产生重复预留）")


def test_reserve_success_or_unknown_prior_conflict_failed_allows_retry(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    first = attempts.reserve(token, done, request_id="req-3", fingerprint=_FP)
    attempts.settle(token, done, "req-3", first["attempt_id"], first["secret"],
                    outcome="success", input_tokens=100, output_tokens=200)
    _expect_error("conflict", lambda: attempts.reserve(
        token, done, request_id="req-3", fingerprint=_FP))
    # failed 旧行保留审计：用户主动重试 → 新预留
    second = attempts.reserve(token, done, request_id="req-4", fingerprint=_FP)
    attempts.settle(token, done, "req-4", second["attempt_id"], second["secret"],
                    outcome="failed")
    retry = attempts.reserve(token, done, request_id="req-4", fingerprint=_FP)
    assert retry["status"] == "reserved" and retry["attempt_id"] != second["attempt_id"]
    audit = attempts.get_attempts(token, done, limit=10)
    assert [row["outcome"] for row in audit] == ["pending", "failed", "success"], (
        "审计保留全部历史（failed 旧行不删除）")
    # unknown 旧行：禁止任何形式重发
    orphan = attempts.reserve(token, done, request_id="req-5", fingerprint=_FP)
    attempts.mark_unknown(token, done, "req-5", orphan["attempt_id"], orphan["secret"])
    _expect_error("conflict", lambda: attempts.reserve(
        token, done, request_id="req-5", fingerprint=_FP))


def test_concurrent_same_request_single_reservation(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    barrier = threading.Barrier(2)
    results: dict = {}

    def run(tag):
        barrier.wait(timeout=10)
        try:
            results[tag] = attempts.reserve(token, done, request_id="conc-1",
                                            fingerprint=_FP)
        except OwnedAskLedgerError as exc:   # pragma: no cover — 兜底观察
            results[tag] = exc

    threads = [threading.Thread(target=run, args=(tag,)) for tag in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    statuses = [value["status"] if isinstance(value, dict) else "error"
                for value in results.values()]
    assert statuses.count("reserved") == 1, "并发同请求必须恰一次预留"
    assert statuses.count("inflight") == 1
    outcomes = [row[0] for row in _raw_rows(
        env, "SELECT outcome FROM owned_ask_attempts WHERE request_id='conc-1'")]
    assert outcomes == ["pending"], "库内 pending 恰一行（唯一索引 + 事务串行化）"


# ---------- 结算：严格受限 ----------

def test_settle_success_strict_limits(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    result = attempts.reserve(token, done, request_id="settle-1", fingerprint=_FP)
    _expect_error("invalid", lambda: attempts.settle(
        token, done, "settle-1", result["attempt_id"], result["secret"],
        outcome="unknown"))   # 结算终点严格受限：unknown 只能由收口产生
    attempts.settle(token, done, "settle-1", result["attempt_id"], result["secret"],
                    outcome="success", input_tokens=10, output_tokens=20)
    rows = _raw_rows(env, "SELECT outcome, finished_at, input_tokens, output_tokens "
                          "FROM owned_ask_attempts")
    assert rows[0][0] == "success" and rows[0][1] is not None
    assert rows[0][2] == 10 and rows[0][3] == 20
    _expect_error("conflict", lambda: attempts.settle(
        token, done, "settle-1", result["attempt_id"], result["secret"],
        outcome="failed"))   # 已结算不能重复结算


def test_settle_wrong_secret_or_cross_owner_stays_pending(env):
    attempts = env["attempts"]
    result = attempts.reserve(env["alice_token"], env["alice_done"],
                              request_id="sec-1", fingerprint=_FP)
    _expect_error("unauthorized", lambda: attempts.settle(
        env["alice_token"], env["alice_done"], "sec-1", result["attempt_id"],
        "totally-wrong-secret-value", outcome="success"))
    assert _raw_rows(env, "SELECT outcome FROM owned_ask_attempts")[0][0] == "pending", (
        "凭证不符：行必须保持 pending（留待收口 unknown）")
    _expect_error("not_found", lambda: attempts.settle(
        env["bob_token"], env["alice_done"], "sec-1", result["attempt_id"],
        result["secret"], outcome="success"))   # 跨 owner 不泄露存在性
    _expect_error("not_found", lambda: attempts.get_attempts(
        env["bob_token"], env["alice_done"]))


def test_settle_after_revocation_and_ttl_expiry(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    result = attempts.reserve(token, done, request_id="rvk-1", fingerprint=_FP)
    env["accounts"].logout(token)
    _expect_error("unauthorized", lambda: attempts.settle(
        token, done, "rvk-1", result["attempt_id"], result["secret"],
        outcome="success"))   # 撤权重验：拒绝结算
    assert _raw_rows(env, "SELECT outcome FROM owned_ask_attempts")[0][0] == "pending"
    # TTL 过期（行内 created_at 回拨 25h > 24h ttl）
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                     (time.time() - 25 * 3600, done))
    fresh_token = env["accounts"].login("alice", "alice-owner-pass-123")
    _expect_error("not_found", lambda: attempts.settle(
        fresh_token, done, "rvk-1", result["attempt_id"], result["secret"],
        outcome="success"))


# ---------- unknown 双通道：mark_unknown / reconcile ----------

def test_mark_unknown_strict(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    result = attempts.reserve(token, done, request_id="unk-1", fingerprint=_FP)
    attempts.mark_unknown(token, done, "unk-1", result["attempt_id"], result["secret"])
    assert _raw_rows(env, "SELECT outcome FROM owned_ask_attempts")[0][0] == "unknown"
    _expect_error("conflict", lambda: attempts.mark_unknown(
        token, done, "unk-1", result["attempt_id"], result["secret"]))   # 已收口不可再动
    done_row = attempts.reserve(token, done, request_id="unk-2", fingerprint=_FP)
    attempts.settle(token, done, "unk-2", done_row["attempt_id"], done_row["secret"],
                    outcome="success")
    _expect_error("conflict", lambda: attempts.mark_unknown(
        token, done, "unk-2", done_row["attempt_id"], done_row["secret"]))
    _expect_error("unauthorized", lambda: attempts.mark_unknown(
        token, done, "unk-2", done_row["attempt_id"], "another-wrong-secret"))


def test_reconcile_stale_pending_only(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    attempts.reserve(token, done, request_id="rc-1", fingerprint=_FP)
    fresh = attempts.reserve(token, done, request_id="rc-2", fingerprint=_FP)
    # rc-1 的 created_at 回拨 1h（> 600s 阈值）→ 唯一过期候选
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE owned_ask_attempts SET created_at=? WHERE request_id='rc-1'",
                     (time.time() - 3600,))
    _expect_error("invalid", lambda: attempts.reconcile(older_than=100))   # 阈值下限
    _expect_error("invalid", lambda: attempts.reconcile(older_than=600, limit=0))
    _expect_error("invalid", lambda: attempts.reconcile(older_than=float("nan")))
    _expect_error("invalid", lambda: attempts.reconcile(older_than=float("inf")))
    _expect_error("invalid", lambda: attempts.reconcile(
        older_than=600, now=float("nan")))   # 维护参数拒绝 NaN/inf
    assert attempts.reconcile(older_than=600) == 1, "只有过期 pending 被收口"
    outcomes = {row[0]: row[1] for row in _raw_rows(
        env, "SELECT request_id, outcome FROM owned_ask_attempts")}
    assert outcomes["rc-1"] == "unknown" and outcomes["rc-2"] == "pending"
    assert attempts.reconcile(older_than=600) == 0, "已收口行不可再动"
    attempts.settle(token, done, "rc-2", fresh["attempt_id"], fresh["secret"],
                    outcome="success")   # 新鲜行不受影响，仍可正常结算


def test_crash_lost_secret_only_reconcile_no_auto_resend(env):
    """崩溃模拟：secret 随进程丢失 → 永远无法结算 → 维护收口 unknown；
    unknown 后同请求再预留被诚实阻断（不存在自动重发路径）。"""
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    attempts.reserve(token, done, request_id="crash-1", fingerprint=_FP)  # secret 丢弃
    assert attempts.reconcile(older_than=600,
                              now=time.time() + 3600) == 1
    _expect_error("conflict", lambda: attempts.reserve(
        token, done, request_id="crash-1", fingerprint=_FP), )
    audit = attempts.get_attempts(env["accounts"].login("alice", "alice-owner-pass-123"),
                                  done)
    assert audit[0]["outcome"] == "unknown"
    assert audit[0]["input_tokens"] is None and audit[0]["output_tokens"] is None, (
        "unknown 不写任何用量（没有可信用量）")


# ---------- 结构完整性：成对 marker fail-closed / 旧库升级 ----------

def test_struct_missing_or_tampered_fail_closed(env):
    accounts = env["accounts"]

    def rebuild():
        return OwnedAskAttempts(accounts, ttl_seconds=_TTL)
    rebuild()   # 基线可重建（幂等）
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DELETE FROM owned_ask_schema_markers WHERE name='owned_ask_attempts'")
    with pytest.raises(RuntimeError):
        rebuild()   # 标记行缺失 → fail-closed
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("INSERT INTO owned_ask_schema_markers (name,attempts_sql,"
                     "pending_index_sql,created_at) VALUES ('owned_ask_attempts',"
                     "'x','y',0)")   # 篡改的标记内容
    with pytest.raises(RuntimeError):
        rebuild()   # 标记与真实 DDL 不一致 → fail-closed
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DROP TABLE owned_ask_attempts")
        conn.execute("DROP TABLE owned_ask_schema_markers")
    rebuild()   # 全删（旧库形态）→ 成对重建（如实边界：无法区分删除与从未存在）
    assert _raw_rows(env, "SELECT COUNT(*) FROM owned_ask_attempts")[0][0] == 0


def test_struct_tampered_columns_index_and_fk(env):
    accounts = env["accounts"]
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("ALTER TABLE owned_ask_attempts ADD COLUMN extra TEXT")
    with pytest.raises(RuntimeError):
        OwnedAskAttempts(accounts, ttl_seconds=_TTL)   # 列集不符
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DROP TABLE owned_ask_attempts")
        conn.execute("DROP TABLE owned_ask_schema_markers")
    OwnedAskAttempts(accounts, ttl_seconds=_TTL)
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DROP INDEX owned_ask_attempts_pending_unique")
    with pytest.raises(RuntimeError):
        OwnedAskAttempts(accounts, ttl_seconds=_TTL)   # pending 唯一索引缺失
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DROP TABLE owned_ask_attempts")
        conn.execute("DROP TABLE owned_ask_schema_markers")
    OwnedAskAttempts(accounts, ttl_seconds=_TTL)
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute(
            "INSERT INTO owned_ask_attempts (id,review_id,owner_user_id,session_hash,"
            "request_id,fingerprint,secret_hash,outcome,created_at) "
            "VALUES ('bad','no-such-review','no-such-user','h','r','f','s',"
            "'pending',0)")   # FK 违例行（插入时不强制外键）
    with pytest.raises(RuntimeError):
        OwnedAskAttempts(accounts, ttl_seconds=_TTL)   # 引用完整性违例 fail-closed
    repaired = OwnedAskAttempts(accounts, ttl_seconds=_TTL, data_integrity_check=False)
    assert repaired is not None   # 维护通道可进入（结构校验不放宽）


def test_legacy_db_upgrade_path(tmp_path, monkeypatch):
    """旧库（只有账户+审查表）→ 首次 init 成对创建；二次 init 幂等。"""
    monkeypatch.setenv("STORE_DB_PATH", str(tmp_path / "shared-unused.sqlite"))
    account_db = tmp_path / "legacy.sqlite"
    accounts = AccountStore(account_db)
    # bootstrap + 建审查行，但不初始化账本（旧库形态）
    admin = accounts.bootstrap_admin("admin-user", "系统管理员", "bootstrap-admin-pass")
    admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
    alice = create_active_account(accounts, admin_token, "alice", "甲用户",
                                  "alice-owner-pass-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(account_db)))
    alice_token = accounts.login("alice", "alice-owner-pass-123")
    done = owned.create(alice_token, filename="旧库合同.docx",
                        category="procurement", status="done", text="旧库正文。")
    assert admin is not None and alice is not None   # 夹具自检
    attempts = OwnedAskAttempts(accounts, ttl_seconds=_TTL)   # 旧库升级
    result = attempts.reserve(alice_token, done, request_id="up-1", fingerprint=_FP)
    assert result["status"] == "reserved"
    again = OwnedAskAttempts(accounts, ttl_seconds=_TTL)   # 幂等
    assert again.get_attempts(alice_token, done)[0]["request_id"] == "up-1"


# ---------- 预算：默认拒绝 / 显式配置 ----------

def test_budget_default_deny_and_fail_fast(env, monkeypatch):
    monkeypatch.delenv("OWNED_ASK_OUTBOUND_BUDGET", raising=False)
    assert configured_ask_outbound_budget() == 0
    assert outbound_budget_configured() is False, "未配置预算 = 默认不得真实外发"
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "0")
    assert configured_ask_outbound_budget() == 0 and outbound_budget_configured() is False
    monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", "  7 ")
    assert configured_ask_outbound_budget() == 7 and outbound_budget_configured() is True
    # ⚠️ 配置非零 ≠ 授权真实调用：扣减/校验/网络层归未来接线（本模块无网络）
    for bad in ("", "abc", "-1", "1.5"):
        monkeypatch.setenv("OWNED_ASK_OUTBOUND_BUDGET", bad)
        with pytest.raises(RuntimeError):
            configured_ask_outbound_budget()   # 非法配置 fail-fast（沿既有先例）


# ---------- 审计读取：元数据视图 / 无 secret ----------

def test_audit_view_excludes_secret(env):
    attempts = env["attempts"]
    token, done = env["alice_token"], env["alice_done"]
    result = attempts.reserve(token, done, request_id="aud-1", fingerprint=_FP)
    attempts.settle(token, done, "aud-1", result["attempt_id"], result["secret"],
                    outcome="success")
    audit = attempts.get_attempts(token, done)
    assert audit[0]["request_id"] == "aud-1" and audit[0]["outcome"] == "success"
    blob = repr(audit)
    assert "secret" not in blob and result["secret"] not in blob, (
        "审计视图不得暴露 secret 明文或哈希")
    _expect_error("invalid", lambda: attempts.get_attempts(token, done, limit=0))


# ---------- 迁移登记：参考结构 / 成对标记校验 / 数据完整保留 ----------

def test_real_migration_preserves_attempts_and_rejects_corruption(tmp_path, monkeypatch):
    """真实迁移（create_migrated_copy）：pending/unknown/结算行完整保留
    （工具自带逐表复制+哈希核对）；标记篡改/引用违例 → 拒绝迁移。"""
    from app.services.account_review_migration import create_migrated_copy
    monkeypatch.setenv("STORE_DB_PATH", str(tmp_path / "review-source.sqlite"))
    account_db = tmp_path / "account-source.sqlite"
    review_db = tmp_path / "review-source.sqlite"
    accounts = AccountStore(account_db)
    accounts.bootstrap_admin("admin-user", "系统管理员", "bootstrap-admin-pass")
    admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
    alice = create_active_account(accounts, admin_token, "alice", "甲用户",
                                  "alice-owner-pass-123", "user")
    ReviewStore(str(review_db))   # review 源库（reviews 表）
    now = time.time()
    with sqlite3.connect(str(account_db)) as conn:
        # 参考对象助手建账本（参考/迁移源账户库没有 reviews 表——
        # 与迁移参考脚本同口径）
        OwnedAskAttempts.create_reference_objects(conn)
        conn.executemany(
            "INSERT INTO owned_ask_attempts (id,review_id,owner_user_id,session_hash,"
            "request_id,fingerprint,secret_hash,outcome,created_at,finished_at,"
            "input_tokens,output_tokens) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [("att-p", "rev-hist", alice["id"], "h", "rq-p", _FP, "sh", "pending",
              now, None, None, None),
             ("att-u", "rev-hist", alice["id"], "h", "rq-u", _FP, "sh", "unknown",
              now, now, None, None),
             ("att-s", "rev-hist", alice["id"], "h", "rq-s", _FP, "sh", "success",
              now, now, 11, 22),
             ("att-f", "rev-hist", alice["id"], "h", "rq-f", _FP, "sh", "failed",
              now, now, 0, 0)])
    target_dir = tmp_path / "migrated"
    target_dir.mkdir()
    summary = create_migrated_copy(account_db, review_db,
                                   target_dir / "agent-t.sqlite",
                                   maintenance_confirmed=True)
    # 契约：target 按**目录**发布（原子 rename），内含 _DATABASE_FILENAME
    assert summary["created"] is True
    assert summary["database_filename"] == "agent-t.sqlite"
    published = target_dir / "agent-t.sqlite"
    assert published.is_dir(), "迁移 target 发布为目录（publish 目录语义）"
    db_file = published / "agent-t.sqlite"
    assert db_file.is_file(), "目录内按真实 _DATABASE_FILENAME 落库"
    with sqlite3.connect(str(db_file)) as conn:
        rows = dict(conn.execute("SELECT id, outcome FROM owned_ask_attempts"))
        tokens = dict(conn.execute("SELECT id, input_tokens FROM owned_ask_attempts"))
    assert rows == {"att-p": "pending", "att-u": "unknown",
                    "att-s": "success", "att-f": "failed"}, (
        "迁移必须完整保留 pending/unknown/结算行（不丢证据）")
    assert tokens["att-s"] == 11
    # 部分损坏拒绝①：标记行内容篡改（与运行时 init 同口径）
    corrupt_db = tmp_path / "corrupt-account.sqlite"
    corrupt_db.write_bytes(account_db.read_bytes())
    with sqlite3.connect(str(corrupt_db)) as conn:
        conn.execute("UPDATE owned_ask_schema_markers SET attempts_sql='x' "
                     "WHERE name='owned_ask_attempts'")
    corrupt_target = tmp_path / "corrupt-target"
    corrupt_target.mkdir()
    with pytest.raises(ValueError):
        create_migrated_copy(corrupt_db, review_db,
                             corrupt_target / "agent-t.sqlite",
                             maintenance_confirmed=True)
    # 部分损坏拒绝②：引用违例（owner 不存在 → foreign_key_check）
    fk_db = tmp_path / "fk-account.sqlite"
    fk_db.write_bytes(account_db.read_bytes())
    with sqlite3.connect(str(fk_db)) as conn:
        conn.execute(
            "INSERT INTO owned_ask_attempts (id,review_id,owner_user_id,session_hash,"
            "request_id,fingerprint,secret_hash,outcome,created_at) "
            "VALUES ('att-bad','rev-x','no-such-user','h','rq-x',?,'sh','pending',?)",
            (_FP, now))
    fk_target = tmp_path / "fk-target"
    fk_target.mkdir()
    with pytest.raises(ValueError):
        create_migrated_copy(fk_db, review_db, fk_target / "agent-t.sqlite",
                             maintenance_confirmed=True)
