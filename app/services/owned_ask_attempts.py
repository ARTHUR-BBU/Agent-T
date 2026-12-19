# -*- coding: utf-8 -*-
"""Owned 账户模式问答的专属持久 attempt/调用账本（仅本地实验地基）。

**⚠️ 实验组件（显著标记，如实）**：未接入任何业务路由，**不得用于
真实外发**（无网络能力 + 预算默认拒绝；未知收口完整语义/预算扣减/
坏时间收口公平均未完成）。``ttl_seconds`` 虽必填，调用方仍可传 0 或
不同值——**真实接线必须使用与 OwnedReviewStore 同源的
``ReviewStore.ttl_seconds`` 并在接线层验证一致**（本层无法强制）。

职责与边界（boss 指令 + 只读勘察，见 docs/handoff-87e4573-owned-ask-attempts-before.md）：
- **只做**：同 ``ACCOUNT_DB_PATH`` 内的问答 attempt 持久账本——BEGIN
  IMMEDIATE 原子绑定 owner/review/session/request_id+内容指纹；随机
  attempt secret **仅存哈希**；并发同请求不重复预留（BEGIN IMMEDIATE
  串行化 + pending 唯一部分索引纵深防御）；**发送前仅模拟 pending**；
  超时/崩溃/发送是否发生不明 → 持久 ``unknown``（持有者声明或维护
  收口），**禁止自动重发**（unknown 旧行使新预留 conflict）；撤权与
  TTL 在每次调用时重验；完成/失败状态严格受限（仅 pending 可结算、
  仅持有 secret 且同 session 者可结算）；
- **不做**：默认无路由入口、无网络/模型调用、不写旧共享库
  （STORE_DB_PATH 旧库零触达）；账本自身不设提示词/回答/凭据列——
  但 **request_id 与内容指纹由调用方提供、可携带任意字符串，不能
  声称「绝不存合同内容」**；生产接线必须由服务端生成随机 request_id、
  指纹固定为服务端计算的摘要；**预算策略不做决策**——额度必须由
  用户显式配置（``OWNED_ASK_OUTBOUND_BUDGET``），未配置默认 0 =
  **不得真实外发**（``outbound_budget_configured`` 只表示「已显式配置
  非零额度」——**不授权任何真实调用**：扣减/校验/网络层归未来接线，
  本模块无网络能力，也不声称已有授权或预算；内容指纹由调用方传入，
  **当前无可信上游绑定，不构成授权或预算证明**）；本块不触发外发。

结构完整性（成对 marker fail-closed）：``owned_ask_attempts`` 表与
``owned_ask_schema_markers`` 的标记行**成对**存在且 DDL 与标记一致——
任一半缺失/被篡改 → 初始化 RuntimeError（fail-closed，需离线迁移）；
两者皆无 = 旧库/全新库 → 成对创建（升级路径）。**如实边界（不可
消除）**：若有权者把表与标记一起删除，库退化为「旧库」形态并被重新
创建——系统无法区分「被有权者删除」与「从未存在」，审计连续性不对抗
库所有者。

**证据保全（数据保全裁定）**：账本行**不设 reviews 外键**——合同随
TTL 删除（隐私目标）时，**无专用合同原文字段**的账本行（编号/指纹/
结局/用量）作为调用证据**安全保留**；但 request_id/指纹等**值由调用
方传入，须由可信上游约束，尚不能保证不含敏感信息**。review_id 降级
为历史引用；绝不假装持久、也绝不随合同删除而丢证据。reconcile 的
公平窗口（坏记录损伤优先/持续积压公平）**未完成——本块明示不得
上线**，仅限本地实验。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import closing
from typing import Any

from app.services.account_store import AccountStore, AuthenticationError, AuthorizationError, _token_digest

_ATTEMPTS_SCHEMA = """CREATE TABLE owned_ask_attempts (
                id TEXT PRIMARY KEY, review_id TEXT NOT NULL,
                owner_user_id TEXT NOT NULL REFERENCES account_users(id),
                session_hash TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                secret_hash TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK(outcome IN ('pending','success','failed','unknown')),
                created_at REAL NOT NULL, finished_at REAL,
                input_tokens INTEGER, output_tokens INTEGER
            )"""
_PENDING_UNIQUE_INDEX = ("CREATE UNIQUE INDEX owned_ask_attempts_pending_unique "
                         "ON owned_ask_attempts(review_id, request_id) WHERE outcome='pending'")
_REVIEW_REQUEST_INDEX = ("CREATE INDEX owned_ask_attempts_review_request "
                         "ON owned_ask_attempts(review_id, request_id)")
_MARKER_SCHEMA = """CREATE TABLE owned_ask_schema_markers (
                name TEXT PRIMARY KEY, attempts_sql TEXT NOT NULL, pending_index_sql TEXT NOT NULL,
                created_at REAL NOT NULL
            )"""
_MARKER_NAME = "owned_ask_attempts"
_ATTEMPT_COLUMNS = {"id", "review_id", "owner_user_id", "session_hash", "request_id",
                    "fingerprint", "secret_hash", "outcome", "created_at",
                    "finished_at", "input_tokens", "output_tokens"}
_TERMINAL_OUTCOMES = ("success", "failed")   # 结算终点（严格受限；unknown 只能由收口产生）
# 收口阈值下限：必须大于最长可能发送时长（真实 LLM 调用超时可达 180s+），
# 防止把仍在途的合法 attempt 误收口为 unknown
_MIN_RECONCILE_AGE = 600.0
_FINGERPRINT_RE = re.compile(r"[A-Za-z0-9_-]{8,128}")

_MAX_TOKEN_VALUE = 100_000_000   # 与 OwnedLLMLedger 同口径


class OwnedAskLedgerError(Exception):
    """账本层受控错误；code 供未来路由映射 HTTP 状态（本层不发 HTTP）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code  # invalid | not_found | conflict | unauthorized | unavailable


def configured_ask_outbound_budget() -> int:
    """显式配置的问答真实外发额度（attempt 次数上限）。

    未设置 → 0（**默认不得真实外发**）；已设置但非法（空串/非整数/
    负数）→ RuntimeError fail-fast（沿 MAX_ASK_EVIDENCE_ENTRIES 先例）。
    额度策略本身由用户决定；本函数只提供「默认拒绝」的配置读取。"""
    raw = os.getenv("OWNED_ASK_OUTBOUND_BUDGET")
    if raw is None:
        return 0
    raw = raw.strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(
            f"OWNED_ASK_OUTBOUND_BUDGET 配置非法：{raw!r}（须为 ≥0 的整数）") from exc
    if value < 0:
        raise RuntimeError(
            f"OWNED_ASK_OUTBOUND_BUDGET 配置非法：{raw!r}（负数无意义；未配置=禁止）")
    return value


def outbound_budget_configured() -> bool:
    """是否已**显式配置非零**外发额度。⚠️ 这**不授权任何真实调用**：
    真实外发还需未来接线块的预算扣减/校验/网络层；本模块无网络能力，
    也不声称已有授权或预算。默认（未配置）False = 不得真实外发。"""
    return configured_ask_outbound_budget() > 0


def _normalize_sql(sql: str) -> str:
    return " ".join(sql.split()).lower()


class OwnedAskAttempts:
    """问答专属持久 attempt 账本；同账户库事务域，零旧共享库触达。"""

    def __init__(self, accounts: AccountStore, *, ttl_seconds: float,
                 data_integrity_check: bool = True) -> None:
        # ttl_seconds **必填**：必须传入与 OwnedReviewStore 同源的 TTL 值
        # （review 库的同一过期口径），禁止默认 0 静默绕过过期合同；
        # 0 = 显式声明「不限制」，也必须写出来。**本层无法阻止调用方传
        # 0 或不同值**——真实接线必须使用同源 ReviewStore.ttl_seconds 并
        # 在接线层验证一致（如实声明，不能假装已强制）。
        # data_integrity_check=False 仅限维护恢复路径（沿 OwnedReviewJobs/
        # OwnedLLMLedger 先例）：行级 foreign_key_check 违例正是恢复要隔离
        # 的对象；结构 DDL/成对标记校验不放宽。
        if (type(ttl_seconds) not in (int, float) or isinstance(ttl_seconds, bool)
                or not math.isfinite(ttl_seconds) or ttl_seconds < 0):
            raise RuntimeError("问答调用账本 TTL 配置无效（须为 ≥0 的有限数，且必须显式传入同源值）")
        self.accounts = accounts
        self.ttl_seconds = float(ttl_seconds)
        with closing(self.accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(reviews)")}
            if not {"id", "created_at", "data", "owner_user_id"}.issubset(columns):
                raise RuntimeError("账户合同数据库尚未初始化")
            attempts = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                                    "AND name='owned_ask_attempts'").fetchone()
            index_rows = {row["name"]: row["sql"] for row in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='index' "
                "AND name IN ('owned_ask_attempts_pending_unique', 'owned_ask_attempts_review_request')")}
            pending_index_sql = index_rows.get("owned_ask_attempts_pending_unique")
            review_index_sql = index_rows.get("owned_ask_attempts_review_request")
            markers_table = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' "
                                         "AND name='owned_ask_schema_markers'").fetchone()
            marker_row = None
            if markers_table is not None:
                marker_row = conn.execute("SELECT attempts_sql, pending_index_sql FROM "
                                          "owned_ask_schema_markers WHERE name=?",
                                          (_MARKER_NAME,)).fetchone()
            if attempts is None and marker_row is None:
                # 旧库/全新库升级：成对创建（表+两个索引+标记行）
                conn.execute(_ATTEMPTS_SCHEMA)
                conn.execute(_PENDING_UNIQUE_INDEX)
                conn.execute(_REVIEW_REQUEST_INDEX)
                if markers_table is None:
                    conn.execute(_MARKER_SCHEMA)
                conn.execute("INSERT INTO owned_ask_schema_markers "
                             "(name,attempts_sql,pending_index_sql,created_at) VALUES (?,?,?,?)",
                             (_MARKER_NAME, _ATTEMPTS_SCHEMA, _PENDING_UNIQUE_INDEX, time.time()))
            else:
                # 成对校验：任一半缺失或 DDL 与标记不一致 → fail-closed
                if attempts is None or marker_row is None:
                    raise RuntimeError("问答调用账本结构与标记不成对，需要离线迁移")
                if (_normalize_sql(attempts["sql"]) != _normalize_sql(_ATTEMPTS_SCHEMA)
                        or _normalize_sql(marker_row["attempts_sql"]) != _normalize_sql(_ATTEMPTS_SCHEMA)
                        or _normalize_sql(marker_row["pending_index_sql"]) != _normalize_sql(_PENDING_UNIQUE_INDEX)
                        or pending_index_sql is None
                        or _normalize_sql(pending_index_sql) != _normalize_sql(_PENDING_UNIQUE_INDEX)
                        or review_index_sql is None
                        or _normalize_sql(review_index_sql) != _normalize_sql(_REVIEW_REQUEST_INDEX)):
                    raise RuntimeError("问答调用账本结构无效，需要离线迁移")
                live_columns = {row["name"] for row in conn.execute("PRAGMA table_info(owned_ask_attempts)")}
                if live_columns != _ATTEMPT_COLUMNS:
                    raise RuntimeError("问答调用账本列集无效，需要离线迁移")
                if (data_integrity_check and conn.execute(
                        "PRAGMA foreign_key_check(owned_ask_attempts)").fetchone() is not None):
                    raise RuntimeError("问答调用账本存在引用完整性违例，需要离线迁移")

    def reserve_with_budget(self, token: str, review_id: str, *, request_id: str,
                            fingerprint: str, budget: int) -> dict:
        """原子预算预留（codex 复核轮9 组1）：额度检查与 pending 登记在
        **同一写事务**内完成——并发同审查的两个请求由 BEGIN IMMEDIATE
        串行化，第二个在事务内看到第一个的 pending 行，预算不会被并发
        击穿。额度计数 = 该 owner 该审查**全部结局**的 SQL 全量 COUNT
        （success/failed/pending/unknown 全部占额度——codex 复核轮9
        阻塞1：unknown 意味着调用可能已发出且计费，额度必须继续占用；
        同编号再发被既有 unknown 冲突拦截，换编号也被额度挡住）。
        budget <= 0 或已用 >= budget → ``budget_exceeded``（零登记零调用）。
        **回放优先于额度**（codex 复核轮9 关账项）：同编号历史先行——
        最后一份额度被本编号的 unknown 用尽时，重发同编号仍回放「未确认」
        语义（conflict → 上层如实标记 unconfirmed），不被额度墙拦成
        「处理失败」；只有**新编号**才做额度检查。"""
        if type(budget) is not int or isinstance(budget, bool) or budget < 0:
            raise OwnedAskLedgerError("invalid", "外发额度配置无效")
        rid_request = self._clean_request_id(request_id)
        fp = self._clean_fingerprint(fingerprint)
        secret = secrets.token_urlsafe(32)
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        attempt_id = uuid.uuid4().hex
        try:
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor = self.accounts._session(conn, token)
                self._require_live_review(conn, actor["id"], review_id)
                # ① 同编号历史先行（回放语义）：幂等冲突判定不依赖剩余额度
                prior = conn.execute(
                    "SELECT id, outcome, fingerprint FROM owned_ask_attempts "
                    "WHERE review_id=? AND request_id=? ORDER BY created_at DESC, id DESC",
                    (review_id, rid_request)).fetchall()
                for row in prior:
                    if row["fingerprint"] != fp:
                        raise OwnedAskLedgerError(
                            "conflict", "该请求编号已绑定其他内容，不能改变指纹重新预留")
                    if row["outcome"] == "pending":
                        return {"status": "inflight", "attempt_id": row["id"]}
                    if row["outcome"] == "success":
                        raise OwnedAskLedgerError(
                            "conflict", "该请求已有成功调用记录，不能重复预留")
                    if row["outcome"] == "unknown":
                        raise OwnedAskLedgerError(
                            "conflict", "该请求存在结果未确定的历史调用，禁止重复预留")
                # ② 只有新编号才做额度检查（全结局占额度，含 unknown）
                used = conn.execute(
                    "SELECT count(*) FROM owned_ask_attempts "
                    "WHERE review_id=? AND owner_user_id=? AND outcome IN "
                    "('success','failed','pending','unknown')",
                    (review_id, actor["id"])).fetchone()[0]
                if budget <= 0 or used >= budget:
                    raise OwnedAskLedgerError(
                        "budget_exceeded",
                        "问答外发额度已用尽（当前额度 %d，已用 %d）" % (budget, used))
                try:
                    conn.execute(
                        "INSERT INTO owned_ask_attempts (id,review_id,owner_user_id,session_hash,"
                        "request_id,fingerprint,secret_hash,outcome,created_at,finished_at,"
                        "input_tokens,output_tokens) VALUES (?,?,?,?,?,?,?,'pending',?,NULL,NULL,NULL)",
                        (attempt_id, review_id, actor["id"], _token_digest(token),
                         rid_request, fp, secret_hash, time.time()))
                except sqlite3.IntegrityError as exc:
                    raise OwnedAskLedgerError("conflict", "该请求编号已在途，不能重复预留") from exc
        except (AuthenticationError, AuthorizationError) as exc:
            raise OwnedAskLedgerError("unauthorized", "会话已失效，请重新登录") from exc
        except sqlite3.Error as exc:
            raise OwnedAskLedgerError("unavailable", "问答调用账本暂不可用") from exc
        return {"status": "reserved", "attempt_id": attempt_id, "secret": secret}

    @classmethod
    def create_reference_objects(cls, conn: sqlite3.Connection) -> None:
        """在任意连接上创建表+索引+标记行——**仅供迁移参考库**使用（参考
        账户库没有 reviews 表，运行时 ``__init__`` 的完整校验不适用）。
        DDL 与运行时逐字同源，保证迁移 ``_check_schema`` 可比对。"""
        conn.execute(_ATTEMPTS_SCHEMA)
        conn.execute(_PENDING_UNIQUE_INDEX)
        conn.execute(_REVIEW_REQUEST_INDEX)
        conn.execute(_MARKER_SCHEMA)
        conn.execute("INSERT OR REPLACE INTO owned_ask_schema_markers "
                     "(name,attempts_sql,pending_index_sql,created_at) VALUES (?,?,?,?)",
                     (_MARKER_NAME, _ATTEMPTS_SCHEMA, _PENDING_UNIQUE_INDEX, time.time()))

    # ---------- 预留（发送前仅模拟 pending） ----------

    def reserve(self, token: str, review_id: str, *, request_id: str,
                fingerprint: str) -> dict:
        """原子预留一次问答 attempt（pending）。**全部历史先校验内容
        绑定**：同 (review_id, request_id) 的任何旧行指纹不一致 →
        conflict（防 failed 后换指纹重发）。并发同请求：第二个到达者得
        ``inflight``（不重复预留、不返回 secret）；success/unknown 旧行
        → conflict（unknown 禁止任何形式重发，与 ask 服务「诚实阻断」
        同口径）；``failed`` 旧行保留审计、允许用户主动发起新预留
        （用户主动重试≠自动重发）。**request_id/指纹由调用方提供，可
        携带任意字符串——生产接线必须服务端生成随机 ID、指纹固定为
        服务端摘要（不能由客户端原文直传）。**"""
        rid_request = self._clean_request_id(request_id)
        fp = self._clean_fingerprint(fingerprint)
        secret = secrets.token_urlsafe(32)
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        attempt_id = uuid.uuid4().hex
        try:
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor = self.accounts._session(conn, token)
                self._require_live_review(conn, actor["id"], review_id)
                prior = conn.execute(
                    "SELECT id, outcome, fingerprint FROM owned_ask_attempts "
                    "WHERE review_id=? AND request_id=? ORDER BY created_at DESC, id DESC",
                    (review_id, rid_request)).fetchall()
                for row in prior:
                    # **全部历史**先校验内容绑定：任何结局的旧行指纹不一致
                    # 一律 conflict（防「failed 后换指纹重发」绕过绑定）
                    if row["fingerprint"] != fp:
                        raise OwnedAskLedgerError(
                            "conflict", "该请求编号已绑定其他内容，不能改变指纹重新预留")
                    if row["outcome"] == "pending":
                        return {"status": "inflight", "attempt_id": row["id"]}
                    if row["outcome"] == "success":
                        raise OwnedAskLedgerError(
                            "conflict", "该请求已有成功调用记录，不能重复预留")
                    if row["outcome"] == "unknown":
                        raise OwnedAskLedgerError(
                            "conflict", "该请求存在结果未确定的历史调用，禁止重复预留")
                try:
                    conn.execute(
                        "INSERT INTO owned_ask_attempts (id,review_id,owner_user_id,session_hash,"
                        "request_id,fingerprint,secret_hash,outcome,created_at,finished_at,"
                        "input_tokens,output_tokens) VALUES (?,?,?,?,?,?,?,'pending',?,NULL,NULL,NULL)",
                        (attempt_id, review_id, actor["id"], _token_digest(token),
                         rid_request, fp, secret_hash, time.time()))
                except sqlite3.IntegrityError as exc:
                    # pending 唯一索引兜底（并发竞态的最后防线）
                    raise OwnedAskLedgerError("conflict", "该请求编号已在途，不能重复预留") from exc
        except (AuthenticationError, AuthorizationError) as exc:
            raise OwnedAskLedgerError("unauthorized", "会话已失效，请重新登录") from exc
        except sqlite3.Error as exc:
            raise OwnedAskLedgerError("unavailable", "问答调用账本暂不可用") from exc
        return {"status": "reserved", "attempt_id": attempt_id, "secret": secret}

    # ---------- 结算（严格受限：仅 pending / 仅持 secret / 同 session） ----------

    def settle(self, token: str, review_id: str, request_id: str, attempt_id: str,
               secret: str, *, outcome: str, input_tokens: int | None = None,
               output_tokens: int | None = None) -> None:
        """把 pending 结算为 ``success``/``failed``（唯一两个结算终点）。
        撤权/换会话/TTL 过期/凭证不符 → 拒绝且**行保持 pending**，留待
        收口为 unknown——不推断发送是否发生。"""
        if outcome not in _TERMINAL_OUTCOMES:
            raise OwnedAskLedgerError("invalid", "结算终点只能是 success 或 failed")
        if any(value is not None and (type(value) is not int or not 0 <= value <= _MAX_TOKEN_VALUE)
               for value in (input_tokens, output_tokens)):
            raise OwnedAskLedgerError("invalid", "用量数据无效")
        self._transition_pending(token, review_id, request_id, attempt_id, secret,
                                 target_outcome=outcome,
                                 input_tokens=input_tokens, output_tokens=output_tokens)

    def mark_unknown(self, token: str, review_id: str, request_id: str,
                     attempt_id: str, secret: str) -> None:
        """持有者声明 fate unknown（超时/异常后发送是否发生不明）：
        pending → unknown；不写任何用量（没有可信用量）。"""
        self._transition_pending(token, review_id, request_id, attempt_id, secret,
                                 target_outcome="unknown")

    def _transition_pending(self, token: str, review_id: str, request_id: str,
                            attempt_id: str, secret: str, *, target_outcome: str,
                            input_tokens: int | None = None,
                            output_tokens: int | None = None) -> None:
        rid_request = self._clean_request_id(request_id)
        if (not isinstance(attempt_id, str) or not attempt_id or len(attempt_id) > 64
                or not isinstance(secret, str) or not 1 <= len(secret) <= 128):
            raise OwnedAskLedgerError("invalid", "调用凭证无效")
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        try:
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor = self.accounts._session(conn, token)
                self._require_live_review(conn, actor["id"], review_id)
                row = conn.execute("SELECT * FROM owned_ask_attempts WHERE id=?",
                                   (attempt_id,)).fetchone()
                if (row is None or row["review_id"] != review_id
                        or row["request_id"] != rid_request
                        or row["owner_user_id"] != actor["id"]
                        or row["session_hash"] != _token_digest(token)):
                    # 同会话 owner 才可见；跨 owner/跨会话不泄露存在性
                    raise OwnedAskLedgerError("not_found", "调用记录不存在")
                if not hmac.compare_digest(row["secret_hash"], secret_hash):
                    raise OwnedAskLedgerError("unauthorized", "调用凭证无效")
                if row["outcome"] != "pending":
                    raise OwnedAskLedgerError(
                        "conflict", "调用已结算或已收口，不能重复结算")
                changed = conn.execute(
                    "UPDATE owned_ask_attempts SET outcome=?, finished_at=?, "
                    "input_tokens=?, output_tokens=? WHERE id=? AND outcome='pending'",
                    (target_outcome, time.time(), input_tokens, output_tokens,
                     attempt_id)).rowcount
                if changed != 1:
                    raise OwnedAskLedgerError("conflict", "调用已结算或已收口，不能重复结算")
        except (AuthenticationError, AuthorizationError) as exc:
            # 撤权/会话失效：拒绝结算，pending 留存 → reconcile 收口 unknown
            raise OwnedAskLedgerError("unauthorized", "会话已失效，请重新登录") from exc
        except sqlite3.Error as exc:
            raise OwnedAskLedgerError("unavailable", "问答调用账本暂不可用") from exc

    # ---------- 维护收口（崩溃/孤儿 pending → unknown；不推断是否发送） ----------

    def reconcile(self, *, older_than: float, limit: int = 100,
                  now: float | None = None) -> int:
        """把超过 ``older_than`` 秒仍 pending 的 attempt 收口为 unknown
        （崩溃后 secret 已丢失、永远无法结算的行）。不推断发送是否发生；
        **不存在任何自动重发路径**。``older_than`` 须 ≥600 秒（大于最长
        可能发送时长）；NaN/inf 等非有限数一律拒绝；坏时间行（类型
        异常/非有限数）一并入选（沿 OwnedLLMLedger 教训）。**公平窗口
        （坏记录损伤优先/持续积压公平）未完成——本工具明示不得上线，
        仅限本地实验。**"""
        if (type(older_than) not in (int, float) or isinstance(older_than, bool)
                or not math.isfinite(older_than) or older_than < _MIN_RECONCILE_AGE):
            raise OwnedAskLedgerError("invalid", "收口阈值无效（须为 ≥600 秒的有限数）")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise OwnedAskLedgerError("invalid", "收口数量无效")
        timestamp = time.time() if now is None else now
        if (type(timestamp) not in (int, float) or isinstance(timestamp, bool)
                or not math.isfinite(timestamp)):
            raise OwnedAskLedgerError("invalid", "收口时间无效（须为有限数）")
        try:
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                rows = conn.execute(
                    "SELECT id FROM owned_ask_attempts WHERE outcome='pending' AND ("
                    "typeof(created_at) NOT IN ('integer','real') "
                    "OR created_at >= 9e307 OR created_at <= -9e307 "
                    "OR created_at <= ?) ORDER BY created_at, id LIMIT ?",
                    (timestamp - older_than, limit)).fetchall()
                for row in rows:
                    conn.execute(
                        "UPDATE owned_ask_attempts SET outcome='unknown', finished_at=? "
                        "WHERE id=? AND outcome='pending'", (timestamp, row["id"]))
                return len(rows)
        except sqlite3.Error as exc:
            raise OwnedAskLedgerError("unavailable", "问答调用账本暂不可用") from exc

    # ---------- 审计读取（owner 范围；无 secret/原文） ----------

    def get_attempts(self, token: str, review_id: str, *, limit: int = 50) -> list[dict]:
        """本人审查的 attempt 审计视图（元数据：编号/指纹/结局/用量/
        时间）——不含 secret 哈希、不含任何提示词或回答内容。"""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise OwnedAskLedgerError("invalid", "读取数量无效")
        try:
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN")
                actor = self.accounts._session(conn, token)
                self._require_live_review(conn, actor["id"], review_id)
                rows = conn.execute(
                    "SELECT id, request_id, fingerprint, outcome, created_at, finished_at, "
                    "input_tokens, output_tokens FROM owned_ask_attempts "
                    "WHERE review_id=? AND owner_user_id=? ORDER BY created_at DESC, id DESC "
                    "LIMIT ?", (review_id, actor["id"], limit)).fetchall()
        except (AuthenticationError, AuthorizationError) as exc:
            raise OwnedAskLedgerError("unauthorized", "会话已失效，请重新登录") from exc
        except sqlite3.Error as exc:
            raise OwnedAskLedgerError("unavailable", "问答调用账本暂不可用") from exc
        return [{"id": row["id"], "request_id": row["request_id"],
                 "fingerprint": row["fingerprint"], "outcome": row["outcome"],
                 "created_at": row["created_at"], "finished_at": row["finished_at"],
                 "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"]}
                for row in rows]

    # ---------- 内部 ----------

    def _require_live_review(self, conn: Any, owner_user_id: str, review_id: str) -> None:
        """review 存在 + 归属 + 行内 id 一致 + TTL 未过期（每次调用重验）。
        损坏行 fail-closed（unavailable），绝不猜测改写。"""
        if not isinstance(review_id, str) or not review_id:
            raise OwnedAskLedgerError("not_found", "审查记录不存在或已过期")
        row = conn.execute("SELECT created_at, data FROM reviews WHERE id=? AND owner_user_id=?",
                           (review_id, owner_user_id)).fetchone()
        if row is None:
            raise OwnedAskLedgerError("not_found", "审查记录不存在或已过期")
        if self.ttl_seconds > 0 and row["created_at"] + self.ttl_seconds <= time.time():
            raise OwnedAskLedgerError("not_found", "审查记录不存在或已过期")
        try:
            data = json.loads(row["data"])
        except (ValueError, TypeError) as exc:
            raise OwnedAskLedgerError("unavailable", "审查记录数据无效") from exc
        if not isinstance(data, dict) or data.get("id") != review_id:
            raise OwnedAskLedgerError("unavailable", "审查记录数据无效")

    @staticmethod
    def _clean_request_id(request_id: str) -> str:
        rid = (request_id or "").strip()
        if not rid or len(rid) > 128:
            raise OwnedAskLedgerError("invalid", "请求编号无效")
        return rid

    @staticmethod
    def _clean_fingerprint(fingerprint: str) -> str:
        if (not isinstance(fingerprint, str)
                or not _FINGERPRINT_RE.fullmatch(fingerprint)):
            raise OwnedAskLedgerError("invalid", "内容指纹无效")
        return fingerprint
