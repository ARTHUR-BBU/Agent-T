"""账户工作台修改建议（revision）与连带影响（impact）——账户化服务。

设计稿：docs/spec-owned-revision-design-20261205.md（D1-D4 已裁决）。
§6.5 两约束：
1. 模型调用一律在数据库事务外——调用前**短事务**校验并原子预留额度，
   拿到结果后另起**短事务**核验会话/有效期/选定状态再落库；
2. 合同正文版别（document_version）与草案版别（stance）分别绑定——
   生成/选定/影响分析/导出逐版登记，分析期间换版旧结果不挂新版。

红线：不触 STORE_DB_PATH 旧共享库——全部读写走账户库连接。
四类表（草案/选定/影响报告/请求额度）在账户库独立使用（D1 裁决），
与旧共享库同名表互不相干（不同文件）；所有权经审查单 owner 校验
同事务绑定（表内不设 owner 列，见各函数 docstring）。
额度（D2/D3 裁决）：修改建议与影响分析**各自默认 0**；已发出或可能
已发出的调用占额度（success/failed/pending/unknown 全占），确认发送
前被拦截的请求零扣；超时记 unknown——同编号只回看状态（回放优先于
额度，与 ask 轮 9 关账项同款）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from typing import Optional

import httpx

from app.services import llm_ask, llm_call_log, owned_llm_transport
from app.prompts import impact_prompts, revision_prompts
from app.services.account_store import (
    AccountStore,
    AuthenticationError,
    AuthorizationError,
)
from app.services.impact import (
    _default_llm_call as _impact_llm_call,
    _draft_stances,
    _exclude_ranges_for_item,
    _findings_output_check,
    _load_families,
    _parse_findings,
    _uncovered_code,
    derive_keywords_from_quote,
    find_related_clauses,
)
from app.services.revision import (
    _Degraded,
    _banned_hit,
    _default_llm_call as _revision_llm_call,
    _parse_versions,
)


class OwnedRevisionError(Exception):
    """服务层受控错误：code ∈ not_found/unauthorized/unavailable/invalid。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---- 额度环境（D2 裁决：各自默认 0 = 显式配置才放行对应模型调用） ----

def revision_budget_from_env() -> int:
    raw = (os.getenv("OWNED_REVISION_BUDGET") or "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(0, value)


def impact_budget_from_env() -> int:
    raw = (os.getenv("OWNED_IMPACT_BUDGET") or "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(0, value)


# ---- 表 DDL（**只在写入路径**执行；账户库与共享库同名表互不相干） ----
# 草案/选定/影响报告沿用共享 schema + document_version 列（§6.5 约束 2：
# 正文版别逐行登记）；选定再加 document_version（选定绑定正文版别）。

_DRAFTS_DDL = (
    "CREATE TABLE IF NOT EXISTS revision_drafts ("
    "id TEXT PRIMARY KEY, review_id TEXT NOT NULL, item_id TEXT NOT NULL,"
    " created_at REAL NOT NULL, trace_id TEXT, original_quote TEXT NOT NULL,"
    " payload TEXT NOT NULL, status TEXT NOT NULL)")
_SELECTED_DDL = (
    "CREATE TABLE IF NOT EXISTS selected_drafts ("
    "review_id TEXT NOT NULL, item_id TEXT NOT NULL, draft_id TEXT NOT NULL,"
    " stance TEXT NOT NULL, selected_at REAL NOT NULL,"
    " document_version TEXT NOT NULL DEFAULT '',"
    " PRIMARY KEY(review_id, item_id))")
_IMPACT_DDL = (
    "CREATE TABLE IF NOT EXISTS impact_reports ("
    "id TEXT PRIMARY KEY, review_id TEXT NOT NULL, item_id TEXT NOT NULL,"
    " draft_id TEXT NOT NULL, created_at REAL NOT NULL, trace_id TEXT,"
    " payload TEXT NOT NULL, status TEXT NOT NULL,"
    " reason TEXT NOT NULL DEFAULT '', stance TEXT NOT NULL DEFAULT '')")
_REQUESTS_DDL = (
    "CREATE TABLE IF NOT EXISTS owned_revision_requests ("
    "id TEXT PRIMARY KEY, review_id TEXT NOT NULL, owner_user_id TEXT NOT NULL,"
    " kind TEXT NOT NULL CHECK (kind IN ('revision','impact')),"
    " item_id TEXT NOT NULL,"
    " request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,"
    " outcome TEXT NOT NULL CHECK (outcome IN ('pending','success','failed','unknown')),"
    " created_at REAL NOT NULL, finished_at REAL,"
    " detail TEXT NOT NULL DEFAULT '')")
_REQUESTS_PENDING_UNIQUE = (
    "CREATE UNIQUE INDEX IF NOT EXISTS owned_revision_requests_pending_unique "
    "ON owned_revision_requests(review_id, request_id) WHERE outcome='pending'")
_REQUESTS_REVIEW_INDEX = (
    "CREATE INDEX IF NOT EXISTS owned_revision_requests_review "
    "ON owned_revision_requests(review_id, request_id)")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """写路径建表/补列（幂等；读侧绝不调用——codex #163 纪律）。"""
    conn.execute(_DRAFTS_DDL)
    conn.execute(_SELECTED_DDL)
    conn.execute(_IMPACT_DDL)
    conn.execute(_REQUESTS_DDL)
    conn.execute(_REQUESTS_PENDING_UNIQUE)
    conn.execute(_REQUESTS_REVIEW_INDEX)
    # 补列（老账户库若带共享旧 schema）：document_version 逐行登记正文版别
    for table, column in (("revision_drafts", "document_version TEXT NOT NULL DEFAULT ''"),
                          ("selected_drafts", "document_version TEXT NOT NULL DEFAULT ''"),
                          ("impact_reports", "document_version TEXT NOT NULL DEFAULT ''"),
                          ("owned_revision_requests", "item_id TEXT NOT NULL DEFAULT ''")):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if cols and column.split()[0] not in cols:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower():
                    raise


# ---- 事务内公共件 ----

def _session(conn: sqlite3.Connection, token: str) -> sqlite3.Row:
    try:
        return AccountStore._session(conn, token)
    except Exception as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc


def _load_live_review(conn: sqlite3.Connection, actor_id: str,
                      review_id: str, ttl: float) -> dict:
    """owner+TTL 双门（与详情/导出同口径）：过期或非本人一律 not_found。"""
    cutoff = time.time() - ttl if ttl > 0 else None
    row = conn.execute(
        "SELECT data FROM reviews WHERE id=? AND owner_user_id=?"
        " AND (? IS NULL OR created_at>=?)",
        (review_id, actor_id, cutoff, cutoff)).fetchone()
    if row is None:
        raise OwnedRevisionError("not_found", "审查记录不存在或已过期")
    try:
        data = json.loads(str(row["data"]))
    except (ValueError, TypeError) as exc:
        raise OwnedRevisionError("unavailable", "审查数据结构无效") from exc
    if not isinstance(data, dict):
        raise OwnedRevisionError("unavailable", "审查数据结构无效")
    return data


def _fingerprint(review_id: str, item_id: str, kind: str, stance: str = "",
                 draft_id: str = "", document_version: str = "") -> str:
    """请求指纹绑定四元组（codex 复核 74dffd4）：检查项+草案+选定版别+
    正文版本——换对象复用同编号 = 指纹失配 → conflict 拒绝回放。"""
    return "rv-" + hashlib.sha256(json.dumps(
        {"review_id": review_id, "item_id": item_id, "kind": kind,
         "stance": stance, "draft_id": draft_id,
         "document_version": document_version}, ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")).hexdigest()[:16]


def _quota_used(conn: sqlite3.Connection, review_id: str, owner_id: str,
                kind: str) -> int:
    """全结局占额度（D3：已发出或可能已发出的调用一律占）。"""
    return conn.execute(
        "SELECT count(*) FROM owned_revision_requests "
        "WHERE review_id=? AND owner_user_id=? AND kind=? AND outcome IN "
        "('success','failed','pending','unknown')",
        (review_id, owner_id, kind)).fetchone()[0]


def _reserve_in_conn(conn: sqlite3.Connection, owner_id: str, review_id: str,
                     kind: str, item_id: str, request_id: str,
                     fingerprint: str, budget: int) -> dict:
    """原子预留（须已在 BEGIN IMMEDIATE 事务内）——**回放优先于额度**
    （codex 轮 9 关账项同款）：同编号历史先行，只有新编号才查额度。
    返回 reserved / replay（同编号已留档终态，携带 detail）/ inflight /
    unconfirmed（同编号存在 unknown 历史：只回看状态）。"""
    rid_request = (request_id or "").strip()
    if not rid_request or len(rid_request) > 128:
        raise OwnedRevisionError("invalid", "请求编号无效")
    prior = conn.execute(
        "SELECT id, outcome, fingerprint, detail FROM owned_revision_requests "
        "WHERE review_id=? AND request_id=? ORDER BY created_at DESC, id DESC",
        (review_id, rid_request)).fetchall()
    for row in prior:
        if row["fingerprint"] != fingerprint:
            raise OwnedRevisionError(
                "conflict", "该请求编号已绑定其他内容，不能改变指纹重新发起")
        if row["outcome"] == "pending":
            return {"status": "inflight"}
        if row["outcome"] == "success":
            return {"status": "replay", "outcome": "success",
                    "detail": row["detail"] or ""}
        if row["outcome"] == "failed":
            return {"status": "replay", "outcome": "failed",
                    "detail": row["detail"] or ""}
        if row["outcome"] == "unknown":
            return {"status": "unconfirmed"}
    if budget <= 0 or _quota_used(conn, review_id, owner_id, kind) >= budget:
        raise OwnedRevisionError("budget_exceeded", "本合同该操作的额度已用尽或未开启")
    attempt_id = uuid.uuid4().hex
    try:
        conn.execute(
            "INSERT INTO owned_revision_requests (id, review_id, owner_user_id,"
            " kind, item_id, request_id, fingerprint, outcome, created_at,"
            " finished_at, detail) VALUES (?,?,?,?,?,?,?,'pending',?,NULL,'')",
            (attempt_id, review_id, owner_id, kind, item_id, rid_request,
             fingerprint, time.time()))
    except sqlite3.IntegrityError as exc:
        raise OwnedRevisionError("conflict", "该请求编号已在途，不能重复发起") from exc
    return {"status": "reserved", "attempt_id": attempt_id}


def _settle_in_conn(conn: sqlite3.Connection, owner_id: str, review_id: str,
                    attempt_id: str, outcome: str, detail: str = "") -> bool:
    """终态结算（须已在事务内）：只收口 pending；0 行=迟到/已收口，不推断。"""
    cur = conn.execute(
        "UPDATE owned_revision_requests SET outcome=?, finished_at=?, detail=? "
        "WHERE id=? AND owner_user_id=? AND outcome='pending'",
        (outcome, time.time(), detail, attempt_id, owner_id))
    return cur.rowcount > 0


# ---- 生成（revision） ----

def generate_revision(accounts: AccountStore, token: str, review_id: str,
                      item_id: str, request_id: str, *, ttl: float) -> dict:
    """生成三版改写（D4 用户逐项触发）。三段形态：
    短事务①（校验+预留）→ 事务外模型调用 → 短事务②（核验+落库+结算）。"""
    budget = revision_budget_from_env()
    api_key = llm_ask._deepseek_key()
    # 短事务①：会话+owner+TTL+可改写判据+原子预留（同一 BEGIN IMMEDIATE）
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn)  # 写路径建表（预留/选定读口要表在场）
            actor = _session(conn, token)
            data = _load_live_review(conn, actor["id"], review_id, ttl)
            item = next((i for i in data.get("items") or []
                         if isinstance(i, dict) and i.get("id") == item_id), None)
            if item is None:
                raise OwnedRevisionError("not_found", "检查项不存在")
            if item.get("tag_source") == "ai_finding" \
                    and item.get("status") != "需关注":
                raise OwnedRevisionError(
                    "invalid", "该 AI 发现已争议撤回，不可生成修改建议（可恢复确认后再操作）")
            if item.get("status") != "需关注" or not (item.get("quote") or "").strip():
                raise OwnedRevisionError(
                    "invalid", "该项无可改写的原文依据（仅「需关注」且有原文引句的项支持生成修改建议）")
            if budget <= 0:
                # D2：默认 0=未开启（发送前拦截，零扣额）；额度门先于通道门
                return {"status": "budget_exceeded",
                        "message": "修改建议生成未开启（外发额度未配置）"}
            if not api_key:
                # 无 Key=调用必不发生：零扣额（D3 发送前拦截不占额度）
                return {"status": "degraded", "reason": "no_llm_key",
                        "message": "修改建议生成未配置模型通道，暂不可用"}
            current_dv = str(data.get("document_version") or "")
            reserved = _reserve_in_conn(
                conn, actor["id"], review_id, "revision", item_id, request_id,
                _fingerprint(review_id, item_id, "revision",
                             document_version=current_dv), budget)
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "修改建议暂不可用") from exc

    if reserved["status"] == "inflight":
        return {"status": "inflight", "message": "上次请求仍在处理中，请稍后刷新回看"}
    if reserved["status"] == "unconfirmed":
        return {"status": "unconfirmed",
                "message": "上次生成结果未确认（处理超时），请在历史记录中查看状态"}
    if reserved["status"] == "replay":
        return _replay_result(accounts, token, review_id, ttl,
                              reserved["outcome"], reserved["detail"])

    # 事务外：模型调用（prompt/解析/禁语复用共享内核，零改动）
    # 记账重定向账户库（codex 复核：共享库零写入）
    document_version = current_dv
    category_label = str(data.get("category_label") or "")
    trace_id = uuid.uuid4().hex[:16]
    system = revision_prompts.build_system()
    user = revision_prompts.build_user(item, category_label)
    degraded: Optional[_Degraded] = None
    parsed: Optional[dict] = None
    try:
        with llm_call_log.record_account_db(accounts.path), \
                llm_call_log.record_node(
                    "revision", review_id=review_id,
                    prompt_version=revision_prompts.PROMPT_VERSION,
                    trace_id=trace_id,
                ), \
                owned_llm_transport.flow_context("revision", review_id, token):
            raw = _revision_llm_call(api_key, system, user)
        parsed = _parse_versions(raw)
        joined = json.dumps(parsed, ensure_ascii=False)
        hit = _banned_hit(joined)
        if hit:
            degraded = _Degraded(f"redline_banned:{hit}")
            parsed = None
        else:
            for pat in revision_prompts.FULL_SCOPE_CLAIM_PATTERNS:
                if pat in joined:
                    degraded = _Degraded(f"redline_full_scope_claim:{pat}")
                    parsed = None
                    break
    except httpx.TimeoutException:
        # 超时=调用可能已发出（D3）：落 unknown，同编号只回看状态
        try:
            with closing(accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor = _session(conn, token)
                _settle_in_conn(conn, actor["id"], review_id,
                                reserved["attempt_id"], "unknown", "timeout")
        except (OwnedRevisionError, sqlite3.Error):
            pass  # 结算被拒：pending 留待维护收口，不影响本轮返回
        return {"status": "unconfirmed",
                "message": "生成结果未确认（处理超时），请在历史记录中查看状态"}
    except _Degraded as exc:
        degraded = exc
    except Exception:  # noqa: BLE001  诚实降级（调用已发生，占额度）
        degraded = _Degraded("llm_error")

    # 短事务②：核验会话/有效期 → 落库 → 结算（核验不通过不落库不顶替）
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            data2 = _load_live_review(conn, actor["id"], review_id, ttl)  # 有效期核验
            _ensure_schema(conn)
            # 落库前复核业务状态（codex 复核 74dffd4）：条目资格在发送后
            # 可能变化（AI 发现被撤回等）——变化则不落库，响应如实「未写入」
            item_now = next((i for i in data2.get("items") or []
                             if isinstance(i, dict) and i.get("id") == item_id), None)
            if (item_now is None or item_now.get("status") != "需关注"
                    or not (item_now.get("quote") or "").strip()):
                _settle_in_conn(conn, actor["id"], review_id,
                                reserved["attempt_id"], "failed",
                                "item_changed_after_send")
                return {"status": "degraded", "reason": "item_changed_after_send",
                        "message": "生成期间该检查项状态已变化，结果未写入"
                                   "（调用已发生，已计入额度）"}
            current_dv_now = str(data2.get("document_version") or "")
            if degraded is not None or parsed is None:
                _save_draft(conn, review_id, item_id, trace_id,
                            str(item.get("quote") or ""), {}, "degraded",
                            degraded.reason if degraded else "unknown",
                            document_version)
                _settle_in_conn(conn, actor["id"], review_id,
                                reserved["attempt_id"], "failed",
                                degraded.reason if degraded else "unknown")
                return {"status": "degraded",
                        "reason": degraded.reason if degraded else "unknown",
                        "message": "修改建议生成失败，请稍后重试（已留痕，不影响审查结论）"}
            payload = {
                "declaration": revision_prompts.DECLARATION,
                "versions": parsed["versions"],
                "rationale": parsed["rationale"],
                "assumptions": parsed["assumptions"],
                "original_quote": item.get("quote") or "",
                "item_note": item.get("note") or "",
                "evidence": {
                    "evidence_start": item.get("evidence_start"),
                    "evidence_end": item.get("evidence_end"),
                    "primary_clause_id": item.get("primary_clause_id") or "",
                    "clause_ids": item.get("clause_ids") or [],
                },
            }
            draft_id = _save_draft(conn, review_id, item_id, trace_id,
                                   payload["original_quote"], payload, "ok",
                                   "", document_version)
            _settle_in_conn(conn, actor["id"], review_id,
                            reserved["attempt_id"], "success", draft_id)
            used = _quota_used(conn, review_id, actor["id"], "revision")
    except OwnedRevisionError as exc:
        # 会话失效/过期（迟到回调）：调用已发生但无法落档——留 pending 待维护
        raise exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "修改建议暂不可用") from exc
    return {"status": "ok", "draft": payload, "draft_id": draft_id,
            "trace_id": trace_id, "document_version": document_version,
            # 正文版本在生成期间被换：行仍绑生成时的版本（历史留档），
            # 响应明确标记，不冒充现行版结论（codex 复核）
            "version_changed": current_dv_now != document_version,
            "remaining": max(0, budget - used)}


def _save_draft(conn: sqlite3.Connection, review_id: str, item_id: str,
                trace_id: str, original_quote: str, payload: dict,
                status: str, reason: str, document_version: str) -> str:
    draft_id = uuid.uuid4().hex[:16]
    conn.execute(
        "INSERT INTO revision_drafts (id, review_id, item_id, created_at,"
        " trace_id, original_quote, payload, status, document_version)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (draft_id, review_id, item_id, time.time(), trace_id, original_quote,
         json.dumps({"reason": reason, **payload}, ensure_ascii=False),
         status, document_version))
    return draft_id


def _replay_result(accounts: AccountStore, token: str, review_id: str,
                   ttl: float, outcome: str, detail: str) -> dict:
    """同编号已留档终态回放（codex：先回放同编号已有结果，零二次调用）。"""
    if outcome == "success" and detail:
        with closing(accounts._connect()) as conn:
            conn.execute("BEGIN")
            _session(conn, token)
            row = conn.execute(
                "SELECT payload, status, document_version FROM revision_drafts "
                "WHERE id=? AND review_id=?", (detail, review_id)).fetchone()
        if row is not None and row["status"] == "ok":
            try:
                payload = json.loads(row["payload"])
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                return {"status": "ok", "draft": payload,
                        "draft_id": detail, "replayed": True,
                        "document_version": row["document_version"] or ""}
    if outcome == "failed":
        return {"status": "degraded", "reason": detail or "unknown",
                "message": "上次生成失败（已留痕），请更换操作后重试", "replayed": True}
    raise OwnedRevisionError("unavailable", "请求状态暂不可用")


# ---- 选定（select） ----

def select_draft(accounts: AccountStore, token: str, review_id: str,
                 item_id: str, draft_id: str, stance: str, *,
                 ttl: float) -> dict:
    """选定草案的具体版别（D4：选定≠分析，两个动作）。单短事务闭环：
    会话+owner+TTL+草案归属+版别校验同事务，落选定行绑定正文版别。"""
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            data = _load_live_review(conn, actor["id"], review_id, ttl)
            sel_item = next((i for i in data.get("items") or []
                             if isinstance(i, dict) and i.get("id") == item_id), None)
            if sel_item is None:
                raise OwnedRevisionError("not_found", "检查项不存在")
            if sel_item.get("tag_source") == "ai_finding" \
                    and sel_item.get("status") != "需关注":
                raise OwnedRevisionError(
                    "invalid", "该 AI 发现已争议撤回，不可选定草案（可恢复确认后再操作）")
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT review_id, item_id, status, payload FROM revision_drafts"
                " WHERE id=?", (draft_id,)).fetchone()
            if row is None or row["review_id"] != review_id \
                    or row["item_id"] != item_id:
                raise OwnedRevisionError("not_found", "草案不存在")
            if row["status"] != "ok":
                raise OwnedRevisionError("invalid", "降级草案没有可选定对象")
            try:
                payload = json.loads(row["payload"])
            except ValueError as exc:
                raise OwnedRevisionError("unavailable", "草案数据无效") from exc
            valid = _draft_stances(payload)
            if not isinstance(stance, str) or stance.strip() not in valid:
                raise OwnedRevisionError("invalid", "版别无效")
            conn.execute(
                "INSERT OR REPLACE INTO selected_drafts"
                " (review_id, item_id, draft_id, stance, selected_at,"
                "  document_version) VALUES (?,?,?,?,?,?)",
                (review_id, item_id, draft_id, stance.strip(), time.time(),
                 str(data.get("document_version") or "")))
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "选定暂不可用") from exc
    return {"status": "selected", "draft_id": draft_id,
            "stance": stance.strip(),
            "document_version": str(data.get("document_version") or "")}


# ---- 连带影响分析（impact，D4：选定后显式触发） ----

_STALE_RESULT = {"status": "stale", "reason": "selection_or_version_changed",
                 "message": "合同正文或选定版别已变化，请刷新页面后重新发起分析"}


def _selection_current(conn: sqlite3.Connection, review_id: str, item_id: str,
                       draft_id: str, stance: str, document_version: str) -> bool:
    """发送前核对（codex 复核 800416b）：当前正文版本 == 草案对应的正文
    版本 == 选定行登记时的正文版本，且选定仍是 (draft_id, stance)。
    任一不符 = 调用对象已过期，调用方必须零调用、零扣额并提示刷新。"""
    drow = conn.execute(
        "SELECT document_version FROM revision_drafts WHERE id=?",
        (draft_id,)).fetchone()
    if drow is None or (drow["document_version"] or "") != document_version:
        return False
    srow = conn.execute(
        "SELECT draft_id, stance, document_version FROM selected_drafts"
        " WHERE review_id=? AND item_id=?", (review_id, item_id)).fetchone()
    return (srow is not None and srow["draft_id"] == draft_id
            and srow["stance"] == stance
            and (srow["document_version"] or "") == document_version)


_STALE_ITEM_RESULT = {
    "status": "stale", "reason": "item_changed",
    "message": "该检查项的状态已变化（已撤回或不再需关注），请刷新页面后确认"}


def _pre_send_check(conn: sqlite3.Connection, actor_id: str, review_id: str,
                    item_id: str, draft_id: str, stance: str,
                    ttl: float) -> dict | None:
    """定位后两个出口共用的发送前核验（codex 复核 588e0c2；须在事务内
    调用，与随后的写入/额度登记同一事务）：条目仍可分析（在册、仍
    「需关注」、有原文引句）+ 正文/草案/选定版别仍一致。
    返回 None = 可继续；否则返回应直接响应的 stale 结果——调用方必须
    零调用、零扣额、零报告写入。"""
    data = _load_live_review(conn, actor_id, review_id, ttl)
    item = next((i for i in data.get("items") or []
                 if isinstance(i, dict) and i.get("id") == item_id), None)
    if (item is None or item.get("status") != "需关注"
            or not (item.get("quote") or "").strip()):
        return dict(_STALE_ITEM_RESULT)
    if not _selection_current(conn, review_id, item_id, draft_id, stance,
                              str(data.get("document_version") or "")):
        return dict(_STALE_RESULT)
    return None


def analyze_impact(accounts: AccountStore, token: str, review_id: str,
                   item_id: str, draft_id: str, request_id: str, *,
                   ttl: float) -> dict:
    """连带影响分析（只分析选定版别）。形态：
    短事务①（资格+选定+快照）→ 纯 CPU 定位（未覆盖=发送前拦截零扣额）
    → 短事务②（会话复核+原子预留）→ 事务外模型 → 短事务③（核验+落库）。"""
    budget = impact_budget_from_env()
    api_key = llm_ask._deepseek_key()
    # 短事务①：资格门+选定读取+正文快照
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn)  # 写路径建表（预留/选定读口要表在场）
            actor = _session(conn, token)
            data = _load_live_review(conn, actor["id"], review_id, ttl)
            item = next((i for i in data.get("items") or []
                         if isinstance(i, dict) and i.get("id") == item_id), None)
            if item is None:
                raise OwnedRevisionError("not_found", "检查项不存在")
            if item.get("tag_source") == "ai_finding" \
                    and item.get("status") != "需关注":
                raise OwnedRevisionError(
                    "invalid", "该 AI 发现已争议撤回，不可发起连带影响分析（可恢复确认后再操作）")
            srow = conn.execute(
                "SELECT draft_id, stance, document_version FROM selected_drafts"
                " WHERE review_id=? AND item_id=?", (review_id, item_id)).fetchone()
            if srow is None:
                raise OwnedRevisionError(
                    "invalid", "请先选定草案（含版别），再发起连带影响分析")
            sel_draft, sel_stance = srow["draft_id"], srow["stance"]
            if sel_draft != draft_id:
                raise OwnedRevisionError(
                    "invalid", "连带影响只分析已选定的草案版本")
            drow = conn.execute(
                "SELECT payload, status FROM revision_drafts WHERE id=?",
                (draft_id,)).fetchone()
            if drow is None or drow["status"] != "ok":
                raise OwnedRevisionError("not_found", "草案不存在")
            draft_text = None
            try:
                payload = json.loads(drow["payload"])
            except ValueError as exc:
                raise OwnedRevisionError("unavailable", "草案数据无效") from exc
            for v in payload.get("versions") or []:
                if isinstance(v, dict) and v.get("stance") == sel_stance:
                    draft_text = str(v.get("text") or "")
                    break
            if draft_text is None:
                raise OwnedRevisionError("not_found", "选定版别草案缺失")
            contract_text = str(data.get("text") or "")
            clause_index = data.get("clause_index") \
                if isinstance(data.get("clause_index"), dict) else None
            document_version = str(data.get("document_version") or "")
            # 发送前核对①：正文已换版仍拿旧选定草案发起 → 提示刷新，
            # 零调用零扣额（也不写 uncovered 行——否则会盖上新版本的标记）
            if not _selection_current(conn, review_id, item_id, draft_id,
                                      sel_stance, document_version):
                return dict(_STALE_RESULT)
            excl_ranges, excl_ids = _exclude_ranges_for_item(item, clause_index)
            reliable = bool(clause_index) and bool(excl_ids) and any(
                _clause_span_ok(clause_index, cid) for cid in excl_ids)
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "影响分析暂不可用") from exc

    # 定位（事务外·纯 CPU，零费用）：不可靠/未覆盖 → 发送前拦截，零扣额（D3）
    if not (contract_text and reliable):
        report = {"covered": False,
                  "uncovered_reason": ("无法可靠定位被修改条款的完整范围（缺条款索引或无法"
                                       "定位条款边界），为避免把原条款误当关联条款，本次不"
                                       "进行关联分析（不代表没有冲突）"),
                  "uncovered_code": "missing_source",
                  "notice": impact_prompts.RE_REVIEW_NOTICE,
                  "findings": []}
        stale = _save_impact(accounts, token, review_id, item_id, draft_id, "",
                             report, "uncovered", "", sel_stance,
                             document_version, ttl)
        if stale is not None:
            return stale  # 定位期间已变化：零报告写入
        return {"status": "uncovered", "report": report}
    derived_kw: list[str] = []
    if item.get("tag_source") == "ai_finding" \
            and not (_load_families().get(item_id) or []):
        derived_kw = derive_keywords_from_quote(str(item.get("quote") or ""))
    excerpts = find_related_clauses(
        contract_text, item_id, exclude_positions=excl_ranges,
        clause_index=clause_index, exclude_clause_ids=excl_ids,
        keywords_override=derived_kw or None)
    if not excerpts:
        report = {"covered": False,
                  "uncovered_code": "no_match",
                  "uncovered_reason": ("未在合同全文检索到该条款之外可能与草案联动的其他条款"
                                       "（不代表没有冲突）"),
                  "notice": impact_prompts.RE_REVIEW_NOTICE,
                  "findings": []}
        stale = _save_impact(accounts, token, review_id, item_id, draft_id, "",
                             report, "uncovered", "", sel_stance,
                             document_version, ttl)
        if stale is not None:
            return stale  # 定位期间已变化：零报告写入
        return {"status": "uncovered", "report": report}

    # 短事务②：会话+有效期复核 + 发送前核对 + 原子预留（同一事务）
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            # 出口②（登记额度）：与 uncovered 写入共用同一次发送前核验
            # （codex 复核 588e0c2），核验与额度登记同一事务——定位期间
            # 条目被撤回/换选定/换版 → 提示刷新，零调用零扣额。
            # 模型已发出后才变化的，由事务③按历史标记处理（已验证）。
            stale = _pre_send_check(conn, actor["id"], review_id, item_id,
                                    draft_id, sel_stance, ttl)
            if stale is not None:
                return stale
            if budget <= 0:
                # D2：默认 0=未开启（发送前拦截，零扣额）；额度门先于通道门
                return {"status": "budget_exceeded",
                        "message": "连带影响分析未开启（外发额度未配置）"}
            if not api_key:
                return {"status": "degraded", "reason": "no_llm_key",
                        "message": "影响分析未配置模型通道，暂不可用"}
            reserved = _reserve_in_conn(
                conn, actor["id"], review_id, "impact", item_id, request_id,
                _fingerprint(review_id, item_id, "impact", sel_stance,
                             draft_id=draft_id,
                             document_version=document_version), budget)
    except OwnedRevisionError:
        raise
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "影响分析暂不可用") from exc

    if reserved["status"] == "inflight":
        return {"status": "inflight", "message": "上次请求仍在处理中，请稍后刷新回看"}
    if reserved["status"] == "unconfirmed":
        return {"status": "unconfirmed",
                "message": "上次分析结果未确认（处理超时），请在历史记录中查看状态"}
    if reserved["status"] == "replay":
        return _replay_impact(accounts, token, review_id, item_id, ttl,
                              reserved["outcome"], reserved["detail"])

    # 事务外：模型调用
    trace_id = uuid.uuid4().hex[:16]
    system = impact_prompts.build_system()
    user = impact_prompts.build_user(draft_text, excerpts)
    degraded: Optional[_Degraded] = None
    findings: Optional[list] = None
    try:
        with llm_call_log.record_account_db(accounts.path), \
                llm_call_log.record_node(
                    "impact", review_id=review_id,
                    prompt_version=impact_prompts.PROMPT_VERSION,
                    trace_id=trace_id,
                ), \
                owned_llm_transport.flow_context("impact", review_id, token):
            raw = _impact_llm_call(api_key, system, user)
        findings = _parse_findings(raw, len(excerpts))
    except httpx.TimeoutException:
        try:
            with closing(accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor = _session(conn, token)
                _settle_in_conn(conn, actor["id"], review_id,
                                reserved["attempt_id"], "unknown", "timeout")
        except (OwnedRevisionError, sqlite3.Error):
            pass
        return {"status": "unconfirmed",
                "message": "分析结果未确认（处理超时），请在历史记录中查看状态"}
    except _Degraded as exc:
        degraded = exc
    except Exception:  # noqa: BLE001
        degraded = _Degraded("llm_error")

    # 短事务③：核验会话/有效期 → 落库（绑定选定版别+正文版别）→ 结算。
    # 选定在分析期间被切换：行仍绑**当时的** (draft, stance, 版别)——忠实
    # 记录分析对象，绝不顶替新选定的结论（§6.5 约束 2）。
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            data3 = _load_live_review(conn, actor["id"], review_id, ttl)
            _ensure_schema(conn)
            # 落库前复核（codex 复核 74dffd4）：条目资格+选定版别。
            # 选定在分析期间被切换：行仍绑**当时的** (draft, stance, 版别)
            # ——忠实记录分析对象留作历史，响应明确标记 selected_changed，
            # 绝不冒充当前选定的结论（§6.5 约束 2）。
            item_now = next((i for i in data3.get("items") or []
                             if isinstance(i, dict) and i.get("id") == item_id), None)
            selected_now = conn.execute(
                "SELECT draft_id, stance FROM selected_drafts"
                " WHERE review_id=? AND item_id=?", (review_id, item_id)).fetchone()
            selected_changed = not (selected_now is not None
                                    and selected_now["draft_id"] == draft_id
                                    and selected_now["stance"] == sel_stance)
            if (item_now is None or item_now.get("status") != "需关注"
                    or not (item_now.get("quote") or "").strip()):
                _settle_in_conn(conn, actor["id"], review_id,
                                reserved["attempt_id"], "failed",
                                "item_changed_after_send")
                return {"status": "degraded", "reason": "item_changed_after_send",
                        "message": "分析期间该检查项状态已变化，结果未写入"
                                   "（调用已发生，已计入额度）"}
            if degraded is not None or findings is None:
                reason = degraded.reason if degraded else "unknown"
                _save_impact_in_conn(conn, review_id, item_id, draft_id,
                                     trace_id, {}, "degraded", reason,
                                     sel_stance, document_version)
                _settle_in_conn(conn, actor["id"], review_id,
                                reserved["attempt_id"], "failed", reason)
                return {"status": "degraded", "reason": reason,
                        "message": "连带影响分析失败，请稍后重试（已留痕，不影响审查结论）"}
            report = {
                "covered": True,
                "excerpts": excerpts,
                "findings": findings,
                "selected_draft_id": draft_id,
                "selected_stance": sel_stance,
                **({"keywords_source": "derived_from_quote"} if derived_kw else {}),
                "declaration": ("以下为一致性定位说明，不构成法律意见；"
                                "逐例语义核对以真实文本为准。"),
                "notice": impact_prompts.RE_REVIEW_NOTICE,
            }
            _save_impact_in_conn(conn, review_id, item_id, draft_id, trace_id,
                                 report, "ok", "", sel_stance, document_version)
            _settle_in_conn(conn, actor["id"], review_id,
                            reserved["attempt_id"], "success", trace_id)
            used = _quota_used(conn, review_id, actor["id"], "impact")
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "影响分析暂不可用") from exc
    return {"status": "ok", "report": report, "trace_id": trace_id,
            "document_version": document_version,
            "selected_changed": selected_changed,
            "version_changed": str(data3.get("document_version") or "") != document_version,
            "remaining": max(0, budget - used)}


def _clause_span_ok(clause_index: dict, cid: str) -> bool:
    from app.services.impact import _clause_span
    return _clause_span(clause_index, cid) is not None


def _save_impact_in_conn(conn: sqlite3.Connection, review_id: str,
                         item_id: str, draft_id: str, trace_id: str,
                         payload: dict, status: str, reason: str,
                         stance: str, document_version: str) -> str:
    report_id = uuid.uuid4().hex[:16]
    conn.execute(
        "INSERT INTO impact_reports (id, review_id, item_id, draft_id,"
        " created_at, trace_id, payload, status, reason, stance,"
        " document_version) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (report_id, review_id, item_id, draft_id, time.time(), trace_id,
         json.dumps(payload, ensure_ascii=False), status, reason, stance,
         document_version))
    return report_id


def _save_impact(accounts: AccountStore, token: str, review_id: str,
                 item_id: str, draft_id: str, trace_id: str, payload: dict,
                 status: str, reason: str, stance: str,
                 document_version: str, ttl: float) -> dict | None:
    """出口①（未覆盖写入）：同一事务内先过发送前核验再落 uncovered 行。
    条目/正文/草案/选定在定位期间变化 → 返回 stale 结果且零报告写入
    （codex 复核 588e0c2）；核验通过返回 None。无额度登记可结算。"""
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            stale = _pre_send_check(conn, actor["id"], review_id, item_id,
                                    draft_id, stance, ttl)
            if stale is not None:
                return stale
            _ensure_schema(conn)
            _save_impact_in_conn(conn, review_id, item_id, draft_id, trace_id,
                                 payload, status, reason, stance,
                                 document_version)
    except OwnedRevisionError:
        raise
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "影响分析暂不可用") from exc


def _replay_impact(accounts: AccountStore, token: str, review_id: str,
                   item_id: str, ttl: float, outcome: str, detail: str) -> dict:
    if outcome == "success" and detail:
        with closing(accounts._connect()) as conn:
            conn.execute("BEGIN")
            _session(conn, token)
            row = conn.execute(
                "SELECT payload, status, stance, document_version, trace_id "
                "FROM impact_reports WHERE trace_id=? AND review_id=?"
                " ORDER BY created_at DESC LIMIT 1", (detail, review_id)).fetchone()
        if row is not None and row["status"] == "ok":
            try:
                report = json.loads(row["payload"])
            except ValueError:
                report = None
            if isinstance(report, dict):
                return {"status": "ok", "report": report, "replayed": True,
                        "trace_id": detail,
                        "document_version": row["document_version"] or ""}
    if outcome == "failed":
        return {"status": "degraded", "reason": detail or "unknown",
                "message": "上次分析失败（已留痕），请更换操作后重试", "replayed": True}
    raise OwnedRevisionError("unavailable", "请求状态暂不可用")


def _dv_select(conn: sqlite3.Connection, table: str) -> str:
    """读口 SELECT 列表里的正文版别列：旧结构（迁移副本里的共享版表，尚无
    该列）用空串占位——读侧不改 schema，旧行照常读出、版别按「未登记」。"""
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    return "document_version" if "document_version" in cols else "'' AS document_version"


# ---- 聚合状态回看（刷新恢复；纯读零 AI 零扣额零 schema 变更） ----

def revision_state(accounts: AccountStore, token: str, review_id: str,
                   item_id: str, *, ttl: float) -> dict:
    """页面刷新恢复所需全部态。在共享 revision_state 语义基础上追加：
    - requests：模型请求账本终态（unknown→前端如实「结果未确认」；
      pending→处理中）——超时不落草案，账本是唯一痕迹；
    - 版别一致性：行内 document_version 与审查单当前版别比对——
      一致「现行」，不一致「历史记录（版别不一致）」不冒充现行。"""
    try:
        with closing(accounts._connect()) as conn:
            conn.execute("BEGIN")
            actor = _session(conn, token)
            data = _load_live_review(conn, actor["id"], review_id, ttl)
            item = next((i for i in data.get("items") or []
                         if isinstance(i, dict) and i.get("id") == item_id), None)
            if item is None:
                raise OwnedRevisionError("not_found", "检查项不存在")
            current_dv = str(data.get("document_version") or "")
            sel = None
            drows: list = []
            irow = None
            req_rows: list = []
            try:
                srow = conn.execute(
                    "SELECT draft_id, stance, " + _dv_select(conn, "selected_drafts") +
                    " FROM selected_drafts"
                    " WHERE review_id=? AND item_id=?", (review_id, item_id)).fetchone()
                if srow is not None:
                    sel = {"draft_id": srow["draft_id"], "stance": srow["stance"],
                           "document_version": srow["document_version"] or "",
                           "version_changed": (srow["document_version"] or "") != current_dv}
            except sqlite3.OperationalError:
                pass  # selected_drafts 未建（从未选过）
            try:
                drows = conn.execute(
                    "SELECT id, created_at, status, payload, " + _dv_select(conn, "revision_drafts") +
                    " FROM revision_drafts WHERE review_id=? AND item_id=?"
                    " ORDER BY created_at DESC, id DESC",
                    (review_id, item_id)).fetchall()
            except sqlite3.OperationalError:
                drows = []
            try:
                if sel is not None:
                    irow = conn.execute(
                        "SELECT draft_id, stance, status, payload, reason,"
                        " created_at, " + _dv_select(conn, "impact_reports") +
                        " FROM impact_reports"
                        " WHERE review_id=? AND item_id=? AND draft_id=? AND stance=?"
                        " ORDER BY created_at DESC, id DESC LIMIT 1",
                        (review_id, item_id, sel["draft_id"], sel["stance"])).fetchone()
            except sqlite3.OperationalError:
                irow = None
            try:
                # 请求历史按检查项筛选（codex 复核 74dffd4：A 项的请求
                # 不得混入 B 项回看）；额度仍按合同汇总（查询见上）
                req_rows = conn.execute(
                    "SELECT kind, request_id, outcome, detail, created_at,"
                    " finished_at FROM owned_revision_requests"
                    " WHERE review_id=? AND owner_user_id=? AND item_id=?"
                    " ORDER BY created_at DESC LIMIT 20",
                    (review_id, actor["id"], item_id)).fetchall()
            except sqlite3.OperationalError:
                req_rows = []
            used_rev = used_imp = 0
            try:
                for row in conn.execute(
                        "SELECT kind, count(*) FROM owned_revision_requests"
                        " WHERE review_id=? AND owner_user_id=? AND outcome IN"
                        " ('success','failed','pending','unknown') GROUP BY kind",
                        (review_id, actor["id"])).fetchall():
                    if row[0] == "revision":
                        used_rev = row[1]
                    elif row[0] == "impact":
                        used_imp = row[1]
            except sqlite3.OperationalError:
                pass
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "修改建议状态暂不可用") from exc

    drafts: list[dict] = []
    for row in drows:
        entry: dict = {"draft_id": row["id"], "created_at": row["created_at"],
                       "status": row["status"],
                       "document_version": row["document_version"] or "",
                       "version_changed": (row["document_version"] or "") != current_dv,
                       "is_selected": bool(sel and sel["draft_id"] == row["id"]),
                       "selected_stance": sel["stance"] if sel and sel["draft_id"] == row["id"] else None}
        if row["status"] == "ok":
            try:
                pl = json.loads(row["payload"])
            except ValueError:
                entry["status"] = "degraded"
            else:
                entry.update({
                    "versions": pl.get("versions") or [],
                    "rationale": pl.get("rationale") or "",
                    "assumptions": pl.get("assumptions") or [],
                    "declaration": pl.get("declaration") or "",
                })
        drafts.append(entry)

    impact: Optional[dict] = None
    if irow is not None:
        pl = {}
        try:
            pl = json.loads(irow["payload"]) if irow["payload"] else {}
        except ValueError:
            pl = {}
        entry = {
            "bound": {"draft_id": irow["draft_id"],
                      "stance": irow["stance"] or None,
                      "document_version": irow["document_version"] or ""},
            "state": irow["status"],
            "created_at": irow["created_at"],
            "version_changed": (irow["document_version"] or "") != current_dv,
        }
        if irow["status"] == "uncovered":
            entry["uncovered_reason"] = str(pl.get("uncovered_reason") or irow["reason"] or "")
            entry["uncovered_code"] = _uncovered_code(pl)
        elif irow["status"] == "ok":
            findings, hidden, hidden_indexes = _findings_output_check(pl.get("findings") or [])
            entry.update({
                "findings": findings, "hidden_findings": hidden,
                "hidden_indexes": hidden_indexes,
                "notice": pl.get("notice") or "",
                "excerpts": pl.get("excerpts") or [],
                "covered": bool(pl.get("covered", True)),
                "stale": not (sel and irow["draft_id"] == sel["draft_id"]
                              and irow["stance"] == sel["stance"]),
            })
        elif irow["status"] == "degraded":
            entry["reason"] = irow["reason"] or str(pl.get("reason") or "")
        impact = entry

    requests: dict = {}
    for row in req_rows:
        kind = row["kind"]
        if kind in requests:
            continue  # 只留每类最新一条
        requests[kind] = {"request_id": row["request_id"],
                          "outcome": row["outcome"],
                          "created_at": row["created_at"],
                          "finished_at": row["finished_at"]}

    budget_r = revision_budget_from_env()
    budget_i = impact_budget_from_env()
    return {"status": "ok", "item_id": item_id,
            "document_version": current_dv,
            "drafts": drafts, "selected": sel, "impact": impact,
            "requests": requests,
            "remaining": {"revision": max(0, budget_r - used_rev) if budget_r else 0,
                          "impact": max(0, budget_i - used_imp) if budget_i else 0},
            # 两类模型调用是否已开启：剩余为 0 时据此区分「未开启」与「已用尽」
            # （默认 0=未开启；前端接线实测两者文案无法区分）
            "enabled": {"revision": budget_r > 0, "impact": budget_i > 0}}


# ---- Word 导出：修订章节快照组装（发送前复核同一份修订快照） ----

def load_revision_snapshot(conn: sqlite3.Connection, review_id: str) -> dict:
    """导出阶段 A/C 共用：同一只读事务内取修订三类行的账户库快照
    （纯读，零 DDL；缺表按空态——绝不触旧共享库）。"""
    snapshot: dict = {"drafts": [], "selected": [], "impacts": []}
    try:
        snapshot["drafts"] = conn.execute(
            "SELECT id, item_id, created_at, payload, status, " + _dv_select(conn, "revision_drafts") +
            " FROM revision_drafts WHERE review_id=?"
            " ORDER BY created_at DESC, id DESC", (review_id,)).fetchall()
    except sqlite3.OperationalError:
        pass  # 从未生成过草案
    try:
        snapshot["selected"] = conn.execute(
            "SELECT item_id, draft_id, stance, " + _dv_select(conn, "selected_drafts") + ", selected_at"
            " FROM selected_drafts WHERE review_id=?", (review_id,)).fetchall()
    except sqlite3.OperationalError:
        pass
    try:
        snapshot["impacts"] = conn.execute(
            "SELECT id, item_id, draft_id, stance, status, payload, reason,"
            " created_at, " + _dv_select(conn, "impact_reports") +
            " FROM impact_reports"
            " WHERE review_id=? ORDER BY created_at DESC, id DESC",
            (review_id,)).fetchall()
    except sqlite3.OperationalError:
        pass
    return snapshot


def revision_section_entries(data: dict, snapshot: dict) -> list[dict]:
    """从快照组装报告「AI 修改建议」章节数据（同共享
    revision_report_section 渲染规则；零 LLM 零扣额零 schema）。
    追加 §6.5 约束 2：选定/分析与当前正文版别不一致 → declaration
    前缀如实标注「历史记录（版别不一致）」，不冒充现行版结论。"""
    from app.services.impact import _version_hits_banned as _hits_banned
    current_dv = str(data.get("document_version") or "")
    sel_by_item: dict = {}
    for s in snapshot["selected"]:
        sel_by_item.setdefault(str(s["item_id"]), s)
    drafts_by_item: dict = {}
    for d in snapshot["drafts"]:
        drafts_by_item.setdefault(str(d["item_id"]), []).append(d)
    impact_by_item: dict = {}
    for i in snapshot["impacts"]:
        impact_by_item.setdefault(str(i["item_id"]), []).append(i)
    out: list[dict] = []
    for item in data.get("items") or []:
        if not isinstance(item, dict) or not item.get("quote"):
            continue  # 无原文对照锚不进章节
        item_id = str(item.get("id") or "")
        selected = sel_by_item.get(item_id)
        drafts = drafts_by_item.get(item_id) or []
        impacts = impact_by_item.get(item_id) or []
        if not drafts and not selected and not impacts:
            continue  # 无修订活动：不占报告篇幅
        entry: dict = {"item_id": item_id,
                       "item_name": str(item.get("name") or ""),
                       "item_status": str(item.get("status") or ""),
                       "quote": str(item.get("quote") or ""),
                       "draft": None, "impact": None}
        # 选定草案：绑定版别缺失→missing；禁语→banned 整版不入（宁缺勿污）
        if selected is not None:
            batch_row = next((d for d in drafts if d["id"] == selected["draft_id"]), None)
            ver = None
            batch_like: dict = {}
            if batch_row is not None and batch_row["status"] == "ok":
                try:
                    pl = json.loads(batch_row["payload"])
                except ValueError:
                    pl = {}
                if isinstance(pl, dict):
                    batch_like = {"rationale": pl.get("rationale") or "",
                                  "assumptions": pl.get("assumptions") or []}
                    ver = next((v for v in pl.get("versions") or []
                                if isinstance(v, dict) and v.get("stance") == selected["stance"]), None)
            if batch_row is None or ver is None:
                entry["draft"] = {"banned": False, "missing": True,
                                  "stance": selected["stance"] or ""}
            else:
                banned = _hits_banned(ver, batch_like)
                declaration = str(pl.get("declaration") or "")
                version_note = ""
                if (selected["document_version"] or "") != current_dv:
                    version_note = ("【历史记录（版别不一致）】该选定与分析基于较早版本"
                                    "的合同正文，仅供历史参考，不冒充当前版别的结论。")
                entry["draft"] = {
                    "banned": banned, "missing": False,
                    "stance": str(ver.get("stance") or ""),
                    "text": "" if banned else str(ver.get("text") or ""),
                    "note": "" if banned else str(ver.get("note") or ""),
                    "rationale": "" if banned else str(batch_like.get("rationale") or ""),
                    "assumptions": ([] if banned else
                                    [str(a) for a in batch_like.get("assumptions") or []]),
                    "declaration": ("" if banned else
                                    (version_note + declaration).strip()),
                }
        # 牵连：取「当前选定版别」的最新一次；无选定→最新一条 degraded/uncovered
        # 如实渲染（不硬配不猜）；版别不一致→state 透传 + declaration 已标注
        irow = None
        if selected is not None:
            irow = next((i for i in impacts
                         if i["draft_id"] == selected["draft_id"]
                         and i["stance"] == selected["stance"]), None)
        if irow is None and selected is None:
            irow = impacts[0] if impacts else None
        if irow is not None:
            try:
                pl = json.loads(irow["payload"]) if irow["payload"] else {}
            except ValueError:
                pl = {}
            imp_entry: dict = {"state": irow["status"],
                               "legacy": not bool(irow["stance"]),
                               "version_changed": (irow["document_version"] or "") != current_dv}
            if irow["status"] == "uncovered":
                imp_entry["uncovered_code"] = _uncovered_code(pl)
            elif irow["status"] == "ok":
                findings, hidden, hidden_indexes = _findings_output_check(
                    pl.get("findings") or [])
                imp_entry.update({
                    "findings": findings, "hidden_findings": hidden,
                    "hidden_indexes": hidden_indexes,
                    "notice": pl.get("notice") or "",
                    "excerpts": pl.get("excerpts") or [],
                })
            entry["impact"] = imp_entry
        out.append(entry)
    return out
