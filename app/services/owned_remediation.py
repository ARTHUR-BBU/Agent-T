"""账户工作台补写（remediate）——账户化服务。

设计记录：docs/spec-owned-remediate-design-20261206.md。
- 生成内核零改动复用 ``llm_remediate.remediate_item``（提示词/Schema 校验/
  三道后处理）；额度与锁协议复用 ``remediation_budget``（传入账户库连接）。
- 结果存本人审查单行内 ``remediations``（与共享版同形状——账户版 Word
  导出已在读该字段）；额度表 ``remediation_calls`` 建在账户库。
- 模型调用一律在数据库事务外：读事务 → 预留事务（与额度登记同一事务
  内核验会话/条目资格/正文版本/额度）→ 事务外模型 → 落库事务（重新
  核验后才写入）。
- 额度 ``OWNED_REMEDIATION_CALL_BUDGET``：每份合同模型调用上限，默认 0
  =只开放零模型的行动指引；仍受共享版硬上限（尝试次数/调用总数）约束。
- 红线：全程不改检查项档位；补盲候选不提供补写；共享库零触达。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from typing import Any, Optional

import httpx

from app.services import llm_ask, llm_call_log, llm_remediate, owned_llm_transport, remediation_budget
from app.services.account_store import (
    AccountStore,
    AuthenticationError,
    AuthorizationError,
)
from app.services.clause_index import build_clause_context
from app.services.evidence import locate_quote_span
from app.services.owned_revision import (
    OwnedRevisionError,
    _load_live_review,
    _session,
)

_SAVED_MODES = ("guidance", "elsewhere", "draft")
_MAX_QUOTES = 3


def remediation_call_budget_from_env() -> int:
    """每份合同的模型调用上限（默认 0=未开启）；封顶共享版单合同调用上限。"""
    raw = (os.getenv("OWNED_REMEDIATION_CALL_BUDGET") or "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(0, min(value, remediation_budget.MAX_CALLS_PER_REVIEW))


class _Stale(Exception):
    """发送前核验：条目/正文/所属路径已变化（零调用零登记）。"""


class _Budget(Exception):
    """发送前核验：账户额度不足以覆盖本次最坏路径的调用数。"""


class _Unconfirmed(Exception):
    """同一条目上一次调用结果未确认（超时）：重复提交只回看，不重发。"""


class _Replayed(Exception):
    """已提交过的操作编号重发：只回看，不再调用（与上一次结局无关——
    codex 复核 c8c3f7d：确定失败后重发同编号不得再次扣额）。"""


class _SendBlocked(Exception):
    """逐次调用的发送前核验未通过（撤权/过期/条目或正文变化）：中止后续调用。
    ``cause`` 是应当如实返回给客户端的受控错误。"""

    def __init__(self, cause: OwnedRevisionError) -> None:
        super().__init__(str(cause))
        self.cause = cause


# 超时=调用可能已发出并计费：不按确定失败处理（codex 复核 b869441）
_UNCONFIRMED_ERROR = ("上次补写结果未确认（处理超时），已发出的模型请求可能已计费；"
                      "如需重新检查，请明确发起重试")
# 允许向客户端展示/写入报告的条目字段；其余（如 previous_record 历史工件）
# 只留库内，不出接口（codex 复核 b869441：详情只返回允许展示的字段）
_ENTRY_FIELDS = ("mode", "guidance", "elsewhere", "draft", "quote_verified",
                 "adopted", "adopted_at", "user_edited", "user_edited_at",
                 "created_at", "initial_draft", "past_adoptions")


# ---- 事务内公共件 ----

def _saved(data: dict) -> dict:
    rems = data.get("remediations")
    return rems if isinstance(rems, dict) else {}


def _find_item(data: dict, item_id: str) -> Optional[dict]:
    return next((i for i in data.get("items") or []
                 if isinstance(i, dict) and i.get("id") == item_id), None)


def _eligible_item(data: dict, item_id: str) -> dict:
    """生成的条目资格（须在事务内调用；不合格抛受控错误，零调用）。"""
    if (data.get("status") or "") != "done":
        raise OwnedRevisionError("conflict", "审查尚未完成，暂不能生成补充参考")
    item = _find_item(data, item_id)
    if item is None:
        raise OwnedRevisionError("not_found", "清单项不存在")
    if item.get("status") != "未找到":
        raise OwnedRevisionError("conflict", "仅「未找到」条目提供补写参考")
    if item.get("tag_source") == "blind":
        raise OwnedRevisionError("conflict", "补盲候选不提供补写参考")
    return item


def _draftable_item(data: dict, item_id: str, message: str, *,
                    code: str = "conflict") -> dict:
    """调整/选用/看原文的条目资格：仅非负清单、非保护领域的「未找到」条目。
    ``code`` 缺省 conflict（写动作，与共享版 409 一致）；看原文是只读端点，
    传 not_found（与共享版 404「没有可查看的查证原文」一致）。"""
    item = _find_item(data, item_id)
    if (item is None or item.get("status") != "未找到"
            or llm_remediate.is_negative_item(item)
            or llm_remediate.needs_specialist(item, data.get("text") or "")):
        raise OwnedRevisionError(code, message)
    return item


def _same_source(data: dict, document_version: str, text: str) -> bool:
    """正文未变（版别与原文逐字一致）——调用对象仍是发起时的那份正文。"""
    return (str(data.get("document_version") or "") == document_version
            and str(data.get("text") or "") == text)


def _error_response(item_id: str, item_name: str, error: str) -> dict:
    return {"ok": False, "item_id": item_id, "item_name": item_name,
            "mode": "error", "error": error}


def _project_entry(entry: dict) -> dict:
    """条目只保留允许展示的字段（存储不变）。"""
    return {key: entry[key] for key in _ENTRY_FIELDS if key in entry}


def _entry_response(item_id: str, item_name: str, entry: dict) -> dict:
    return {"ok": True, "item_id": item_id, "item_name": item_name,
            **_project_entry(entry)}


def _unconfirmed_response(item_id: str, item_name: str) -> dict:
    return {"ok": False, "item_id": item_id, "item_name": item_name,
            "mode": "error", "unconfirmed": True, "error": _UNCONFIRMED_ERROR}


def _result_response(item_id: str, item_name: str, result: dict) -> dict:
    ok = bool(result.get("ok"))
    elsewhere = result.get("elsewhere")
    if result.get("mode") == "elsewhere" and isinstance(elsewhere, dict):
        elsewhere = {**elsewhere, "context_available": True}
    return {"ok": ok, "item_id": item_id, "item_name": item_name,
            "mode": result.get("mode") or "error",
            "guidance": result.get("guidance"),
            "elsewhere": elsewhere if ok else None,
            "draft": result.get("draft") if ok else None,
            "quote_verified": result.get("quote_verified"),
            "error": result.get("error")}


# ---- 生成 ----

def generate(accounts: AccountStore, token: str, review_id: str, item_id: str,
             *, ttl: float, retry_unconfirmed: bool = False,
             retry_op: str = "") -> dict:
    """生成补充参考：负清单/保护领域只给行动指引（零模型）；其余先查
    「写在别处」，确缺失出中性示范草稿。按检查项缓存，重复请求不重调。
    上一次调用结果未确认（超时）时，重复提交只回看该状态；只有用户
    显式带 ``retry_unconfirmed`` 才另起一次——每次显式重试须绑定操作
    编号 ``retry_op``（客户端为该次点击生成）：同一编号只回看，不再
    调用（codex 复核 614bae1：同一次提交的网络重发不得重复扣额）。"""
    budget = remediation_call_budget_from_env()
    # 读事务：会话+本人+有效期+资格+缓存
    try:
        with closing(accounts._connect()) as conn:
            conn.execute("BEGIN")
            actor = _session(conn, token)
            data = _load_live_review(conn, actor["id"], review_id, ttl)
            item = _eligible_item(data, item_id)
            text = str(data.get("text") or "")
            no_llm = (llm_remediate.is_negative_item(item)
                      or llm_remediate.needs_specialist(item, text))
            cached = _saved(data).get(item_id)
            if (isinstance(cached, dict) and cached.get("mode") in _SAVED_MODES
                    and (not no_llm or cached.get("mode") == "guidance")):
                return _entry_response(item_id, str(item.get("name") or ""), cached)
            document_version = str(data.get("document_version") or "")
            category = data.get("category") or "procurement"
            raw_index = data.get("clause_index")
            clause_index: dict[str, Any] = raw_index if isinstance(raw_index, dict) else {}
            clause_context = build_clause_context(
                text,
                clause_index,
                [str(c) for c in (item.get("clause_ids") or []) if c],
                primary_clause_id=str(item.get("primary_clause_id") or ""),
            )
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "补充参考暂不可用") from exc

    item_name = str(item.get("name") or "")
    if no_llm:
        # 负清单/保护领域：入口级拦截，零模型零费用，直接给行动指引
        result = llm_remediate.remediate_item(
            item=item, contract_text=text, category=category)
        return _land(accounts, token, review_id, item_id, item_name, result,
                     document_version, text, ttl, no_llm=True)

    # 发送前拦截（零调用零登记）：正文不可用/超长/额度未开启/通道未配置
    if not text.strip():
        return _error_response(item_id, item_name, "合同正文不可用，无法核查补充参考")
    required_calls = llm_remediate.calls_needed(text)
    if required_calls is None:
        return _error_response(item_id, item_name, "合同超过补写查证的长度上限，请人工核对")
    if budget <= 0:
        return _error_response(item_id, item_name, "补写建议未开启（外发额度未配置）")
    if not (llm_ask._deepseek_key() or llm_ask._zhipu_key()
            or llm_ask._xai_key()):
        return _error_response(item_id, item_name, "补写建议暂未开通")

    connect = accounts._connect

    def is_expired(created_at: float) -> bool:
        # 与 ReviewStore._is_expired 同口径，TTL 取调用方传入的同源值
        return bool(ttl > 0 and created_at < time.time() - ttl)

    def precheck(conn: sqlite3.Connection) -> None:
        """预留事务内（与额度登记同一事务）的发送前核验。"""
        live_actor = _session(conn, token)  # 撤权/登出复核
        fresh = _load_live_review(conn, live_actor["id"], review_id, ttl)
        # 回放优先（codex 复核 b869441）：同一条目上一次结果未确认 →
        # 只回看，不新登记不调用；显式 retry_unconfirmed 才另起一次
        state_row = conn.execute(
            "SELECT state FROM remediation_calls WHERE review_id=? AND item_id=?",
            (review_id, item_id)).fetchone()
        retry_pending = (state_row is not None
                         and state_row["state"] == "unconfirmed")
        if retry_pending and not retry_unconfirmed:
            raise _Unconfirmed
        # 操作编号（codex 复核 614bae1/97ebb95 阻塞1/c8c3f7d）：已提交过
        # 的编号**与上一次结局无关**——成功、确定失败、未确认三种结局下
        # 重发同一编号都只回看，不再调用不再登记（成功结局的缓存回放在
        # 读事务已完成，这里兜住失败/未确认两种落点）。同一写事务内判断，
        # 与额度登记原子生效。
        ops = fresh.get("remediate_retry_ops")
        ops = dict(ops) if isinstance(ops, dict) else {}
        prev = ops.get(item_id)
        # 兼容旧版单值字符串编号（升级路径）：当作单元素清单读取——
        # 直接迭代字符串会拆成单字，判重永远不中
        used_ops = ([prev] if isinstance(prev, str)
                    else [o for o in (prev or []) if isinstance(o, str)])
        op = (retry_op or "").strip()
        if len(op) > 128:
            raise OwnedRevisionError(
                "invalid", "重试须携带本次操作的编号（请刷新页面后重试）")
        if op in used_ops:
            if retry_pending:
                raise _Unconfirmed  # 未确认结局：回看未确认状态
            raise _Replayed  # 失败等终局：如实回看，不再调用不再扣额
        if retry_pending and retry_unconfirmed and not op:
            # 显式另起一次：须绑定操作编号（缺编号=无法与重复提交区分）
            raise OwnedRevisionError(
                "invalid", "重试须携带本次操作的编号（请刷新页面后重试）")
        if op:
            # 新编号：本次提交登记入册（同一写事务，与额度登记原子生效）
            # ——已登记的编号**逐个保留**（清单，非单值）：旧编号在刷新、
            # 重启或另一次重试之后仍只回放，不被新编号覆盖（codex 复核
            # 97ebb95 阻塞1：单值存储被 B 覆盖 A 后，重发 A 会再次调用扣额）
            used_ops.append(op)
            ops[item_id] = used_ops[-20:]  # 只留最近 20 个，防审查单无限膨胀
            fresh["remediate_retry_ops"] = ops
            conn.execute(
                "UPDATE reviews SET data=? WHERE id=? AND owner_user_id=?",
                (json.dumps(fresh, ensure_ascii=False), review_id, live_actor["id"]))
        live_item = _eligible_item(fresh, item_id)
        now_no_llm = (llm_remediate.is_negative_item(live_item)
                      or llm_remediate.needs_specialist(live_item, fresh.get("text") or ""))
        if now_no_llm != no_llm or not _same_source(fresh, document_version, text):
            raise _Stale
        used = conn.execute(
            "SELECT COALESCE(SUM(reserved_calls),0) FROM remediation_calls"
            " WHERE review_id=?", (review_id,)).fetchone()[0]
        if used + required_calls > budget:
            raise _Budget

    with remediation_budget.item_lock(review_id, item_id, db_path=accounts.path) as guard:
        if guard is None:
            raise OwnedRevisionError("conflict", "该条补写正在处理或系统繁忙，请稍后刷新查看")
        try:
            reservation = remediation_budget.reserve(
                review_id, item_id, calls=required_calls, guard=guard,
                connect=connect, is_expired=is_expired, precheck=precheck)
        except _Stale as exc:
            raise OwnedRevisionError(
                "conflict", "条目或合同正文已变化，请刷新页面后重试") from exc
        except _Budget as exc:
            raise OwnedRevisionError(
                "budget_exceeded",
                "本次审查剩余的补写调用额度不足以完成查证，请重新提交合同审查或联系管理员") from exc
        except _Unconfirmed:
            return _unconfirmed_response(item_id, item_name)
        except _Replayed:
            return _error_response(
                item_id, item_name,
                "该编号的补写请求已提交过；如需重新检查，请刷新页面后重新发起")
        if reservation == "expired":
            raise OwnedRevisionError("not_found", "审查记录已过期")
        if reservation == "interrupted":
            raise OwnedRevisionError(
                "conflict",
                "上次补写已中断，已发出的模型请求可能已计费；如需重新检查，请点击重试。")
        if reservation == "legacy_processing":
            raise OwnedRevisionError(
                "conflict", "旧版任务状态无法安全确认，请重新提交合同审查，避免重复调用。")
        if reservation == "exhausted":
            with llm_call_log.record_account_db(accounts.path):
                llm_call_log.emit_skip(
                    node="remediate", provider="not_called", model="not_called",
                    review_id=review_id, prompt_version=llm_remediate.PROMPT_VERSION,
                    outcome="budget_exceeded",
                    error_detail=(f"remediation budget exhausted (attempts={remediation_budget.MAX_ATTEMPTS_PER_REVIEW}, "
                                  f"calls={remediation_budget.MAX_CALLS_PER_REVIEW}, requested={required_calls})"))
        if reservation == "success":
            entry = _saved(_load_owned(accounts, token, review_id, ttl)).get(item_id)
            if isinstance(entry, dict):
                return _entry_response(item_id, item_name, entry)
        if reservation != "reserved":
            message = ("该条补写正在处理，请稍后刷新查看" if reservation == "processing"
                       else "本次审查的补写调用额度已用完或结果不可用，请重新提交合同审查")
            raise OwnedRevisionError("conflict", message)

        def before_call() -> None:
            """逐次调用的发送前核验（codex 复核 b869441：分段补写在撤权后
            不得继续发出）：每次发送前核验会话、有效期、正文与条目资格，
            **与该次调用的登记同一写事务**（codex 复核 614bae1：核验通过
            后、登记前的空隙会让撤权后的请求仍然发出）；不通过则整体回滚，
            该次调用不登记也不发出。"""
            def verify(conn: sqlite3.Connection) -> None:
                live_actor = _session(conn, token)
                fresh = _load_live_review(conn, live_actor["id"], review_id, ttl)
                _eligible_item(fresh, item_id)
                if not _same_source(fresh, document_version, text):
                    raise OwnedRevisionError(
                        "conflict", "合同正文已变化，已停止后续调用，请刷新页面后重试")
            try:
                remediation_budget.note_call_started(
                    guard, connect=connect, verify=verify)
            except OwnedRevisionError as exc:
                raise _SendBlocked(exc) from exc
            except sqlite3.Error as exc:
                raise _SendBlocked(OwnedRevisionError(
                    "unavailable", "补充参考暂不可用")) from exc

        # 事务外：模型调用（记账落账户库）
        seen = {}
        try:
            with llm_call_log.record_account_db(accounts.path), \
                    llm_call_log.record_node(
                        "remediate", review_id,
                        prompt_version=llm_remediate.PROMPT_VERSION,
                        trace_id=llm_call_log.new_call_id()), \
                    owned_llm_transport.flow_context("remediate", review_id, token):
                result = llm_remediate.remediate_item(
                    item=item, contract_text=text, clause_context=clause_context,
                    category=category, before_call=before_call,
                    error_sink=lambda exc: seen.__setitem__("exc", exc))
        except Exception:
            remediation_budget.finish(review_id, item_id, success=False, connect=connect)
            raise
        failure = seen.get("exc")
        if isinstance(failure, _SendBlocked):
            # 发送前核验未通过：中止后的收口（已发出的调用照常计额）
            remediation_budget.finish(review_id, item_id, success=False, connect=connect)
            raise failure.cause
        if isinstance(failure, httpx.TimeoutException):
            # 超时=请求可能已发出并计费：记「结果未确认」，不按确定失败收口
            try:
                with closing(connect()) as conn, conn:
                    conn.execute(
                        "UPDATE remediation_calls SET state='unconfirmed'"
                        " WHERE review_id=? AND item_id=? AND state='processing'",
                        (review_id, item_id))
            except sqlite3.Error as exc:
                raise OwnedRevisionError("unavailable", "补充参考暂不可用") from exc
            return _unconfirmed_response(item_id, item_name)
        landed = None
        try:
            landed = _land(accounts, token, review_id, item_id, item_name, result,
                           document_version, text, ttl, no_llm=False)
        finally:
            remediation_budget.finish(
                review_id, item_id,
                success=bool(landed and landed.get("ok")
                             and landed.get("mode") in ("elsewhere", "draft")),
                connect=connect)
        return landed or _error_response(item_id, item_name, "补充参考暂不可用")


def _load_owned(accounts: AccountStore, token: str, review_id: str, ttl: float) -> dict:
    with closing(accounts._connect()) as conn:
        conn.execute("BEGIN")
        actor = _session(conn, token)
        return _load_live_review(conn, actor["id"], review_id, ttl)


def _land(accounts: AccountStore, token: str, review_id: str, item_id: str,
          item_name: str, result: dict, document_version: str, text: str,
          ttl: float, *, no_llm: bool) -> dict:
    """落库事务：重新核验会话/有效期/条目资格/正文未变后才写入审查单行。
    变化则不写入、如实回「结果未写入」；不覆盖已保存的结果或选用状态。"""
    mode = result.get("mode") or "error"
    if mode not in _SAVED_MODES:
        return _result_response(item_id, item_name, result)
    entry = {
        "mode": mode,
        "elsewhere": result.get("elsewhere") or {},
        "draft": result.get("draft") or {},
        "guidance": result.get("guidance"),
        "quote_verified": result.get("quote_verified"),
        "adopted": False,
        "created_at": time.time(),
    }
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            fresh = _load_live_review(conn, actor["id"], review_id, ttl)
            live_item = _eligible_item(fresh, item_id)
            live_no_llm = (llm_remediate.is_negative_item(live_item)
                           or llm_remediate.needs_specialist(live_item, fresh.get("text") or ""))
            # 模型结果只在条目仍可补写、正文未变时写入（调用期间变成受保护
            # 类目=已不该有草稿）；行动指引路径不受此限
            if (not no_llm) and (live_no_llm or not _same_source(fresh, document_version, text)):
                raise _Stale
            rems = dict(_saved(fresh))
            previous = rems.get(item_id)
            if no_llm and isinstance(previous, dict) and previous.get("mode") != "guidance":
                # 保留旧工件供审计，不再作为当前可选用草稿展示
                entry["previous_record"] = previous
                rems[item_id] = entry
            else:
                rems.setdefault(item_id, entry)
            fresh["remediations"] = rems
            conn.execute(
                "UPDATE reviews SET data=? WHERE id=? AND owner_user_id=?",
                (json.dumps(fresh, ensure_ascii=False), review_id, actor["id"]))
    except OwnedRevisionError as exc:
        if exc.code == "conflict":
            # 条目在调用期间变化：不写入，如实告知；not_found（过期/已删除）如实 404
            return _error_response(
                item_id, item_name,
                "条目状态已改变，结果未写入；如已调用模型，已计入额度。请刷新后重试")
        raise  # 过期/会话失效/库故障：如实上报
    except _Stale:
        return _error_response(
            item_id, item_name,
            "合同正文已变化，结果未写入；如已调用模型，已计入额度。请刷新后重试")
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "补充参考暂不可用") from exc
    return _result_response(item_id, item_name, result)


# ---- 看原文（已保存摘句周围的有限原文） ----

def context(accounts: AccountStore, token: str, review_id: str, item_id: str,
            quote_index: int, *, ttl: float) -> dict:
    """仅返回已保存摘句周围的有限原文；多处命中时不猜测位置。"""
    try:
        with closing(accounts._connect()) as conn:
            conn.execute("BEGIN")
            actor = _session(conn, token)
            data = _load_live_review(conn, actor["id"], review_id, ttl)
            _draftable_item(data, item_id, "该条目没有可查看的补写查证原文",
                            code="not_found")
            rem = _saved(data).get(item_id)
            elsewhere = (rem.get("elsewhere")
                         if isinstance(rem, dict) and rem.get("mode") == "elsewhere" else None)
            quotes = elsewhere.get("quotes") if isinstance(elsewhere, dict) else None
            if not isinstance(quotes, list) or not 0 <= quote_index < min(len(quotes), _MAX_QUOTES):
                raise OwnedRevisionError("not_found", "原文摘句不存在")
            quote = quotes[quote_index]
            if not isinstance(quote, str) or not quote.strip():
                raise OwnedRevisionError("not_found", "原文摘句不存在")
            text = str(data.get("text") or "")
            start, end, status = locate_quote_span(text, quote)
            if status != "verified" or start is None or end is None:
                return {"status": "ambiguous" if status == "ambiguous" else "missing",
                        "heading": "", "before": "", "match": "", "after": "",
                        "truncated": False}
            heading = ""
            raw_index = data.get("clause_index")
            index: dict[str, Any] = raw_index if isinstance(raw_index, dict) else {}
            for clause in index.get("clauses") or []:
                if not isinstance(clause, dict):
                    continue
                left, right = clause.get("start"), clause.get("end")
                if (isinstance(left, int) and isinstance(right, int)
                        and 0 <= left <= start < end <= right <= len(text)):
                    candidate = str(clause.get("heading") or "")[:200]
                    needle = "".join(candidate.rstrip("…").split())
                    if needle and needle in "".join(text[left:min(right, left + 400)].split()):
                        heading = candidate
                    break
            match_end = min(end, start + 1200)
            before_start = max(0, start - 500)
            after_end = min(len(text), end + 500)
            return {"status": "verified", "heading": heading,
                    "before": text[before_start:start], "match": text[start:match_end],
                    "after": text[end:after_end] if match_end == end else "",
                    "truncated": before_start > 0 or after_end < len(text) or match_end < end}
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "补写查证原文暂不可用") from exc
    return {"status": "missing", "heading": "", "before": "", "match": "", "after": "",
            "truncated": False}


# ---- 调整草稿（只保存用户自己改的示范文本；不调模型、不改档位） ----

def edit(accounts: AccountStore, token: str, review_id: str, item_id: str,
         clause_draft: str, expected_draft: str, *, ttl: float) -> dict:
    updated_text = (clause_draft or "").strip()
    if not updated_text:
        raise OwnedRevisionError("invalid", "补充参考不能为空")
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            fresh = _load_live_review(conn, actor["id"], review_id, ttl)
            item = _draftable_item(fresh, item_id, "该条目不能调整补写草稿")
            rems = dict(_saved(fresh))
            rem = rems.get(item_id)
            if not isinstance(rem, dict) or rem.get("mode") != "draft":
                raise OwnedRevisionError("conflict", "该条目暂无补写草稿")
            rem = dict(rem)
            draft = rem.get("draft") or {}
            if not isinstance(draft, dict) or draft.get("clause_draft") != expected_draft:
                raise OwnedRevisionError("conflict", "草稿已在其他地方更改，请刷新后再调整")
            draft = dict(draft)
            if rem.get("adopted") and updated_text != expected_draft:
                history = list(rem.get("past_adoptions") or [])
                if len(history) >= 10:
                    raise OwnedRevisionError("conflict", "历史选用记录已达上限，请重新审查合同")
                history.append({"clause_draft": expected_draft,
                                "adopted_at": rem.get("adopted_at")})
                rem["past_adoptions"] = history
                rem["adopted"] = False
                rem.pop("adopted_at", None)
            if "initial_draft" not in rem:
                rem["initial_draft"] = dict(draft)
            draft["clause_draft"] = updated_text
            # 原先由 AI 提供的留空与关联提示可能已不适用于用户修改的文本
            draft["blanks"] = []
            draft["related"] = []
            draft["placement"] = ""
            rem["draft"] = draft
            rem["user_edited"] = True
            rem["user_edited_at"] = time.time()
            rems[item_id] = rem
            fresh["remediations"] = rems
            conn.execute(
                "UPDATE reviews SET data=? WHERE id=? AND owner_user_id=?",
                (json.dumps(fresh, ensure_ascii=False), review_id, actor["id"]))
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "补充参考暂不可用") from exc
    return {"ok": True, "item_id": item_id,
            "item_name": str(item.get("name") or ""), **_project_entry(rem)}


# ---- 标记选用（只表态不核查；不改档位是铁律） ----

def adopt(accounts: AccountStore, token: str, review_id: str, item_id: str,
          expected_draft: str, *, ttl: float) -> dict:
    """选用绑定用户看到的那一版草稿：``expected_draft`` 与当前草稿正文
    不符（旧页面）→ 409，不把没看过的版本标成已选用（codex 复核 b869441）。"""
    try:
        with closing(accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = _session(conn, token)
            fresh = _load_live_review(conn, actor["id"], review_id, ttl)
            _draftable_item(fresh, item_id, "该条目不能标记选用补写草稿")
            rems = dict(_saved(fresh))
            rem = rems.get(item_id)
            if not isinstance(rem, dict) or rem.get("mode") != "draft":
                raise OwnedRevisionError("conflict", "该条目暂无补写草稿，不能标记选用")
            draft = rem.get("draft")
            if not isinstance(draft, dict) or draft.get("clause_draft") != expected_draft:
                raise OwnedRevisionError("conflict", "草稿已在其他地方更改，请刷新后再标记选用")
            rem = {**rem, "adopted": True, "adopted_at": time.time()}
            rems[item_id] = rem
            fresh["remediations"] = rems
            conn.execute(
                "UPDATE reviews SET data=? WHERE id=? AND owner_user_id=?",
                (json.dumps(fresh, ensure_ascii=False), review_id, actor["id"]))
    except OwnedRevisionError:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise OwnedRevisionError("unauthorized", "会话已失效，请重新登录") from exc
    except sqlite3.Error as exc:
        raise OwnedRevisionError("unavailable", "补充参考暂不可用") from exc
    return {"ok": True, "item_id": item_id, "adopted": True, "error": None}


# ---- 详情读侧视图（刷新恢复；与共享版读侧同规则） ----

def read_view(data: dict) -> Optional[dict]:
    """详情/Word 导出共用的补充参考视图；无记录返回 None。
    历史草稿可能早于当前禁止清单——条目现在是负清单/保护领域时按行动
    指引呈现，不展示旧草稿；条目只保留允许展示的字段（含行动指引条目
    携带的历史工件 previous_record 一律不出接口）。存储不变，只改呈现。"""
    saved = _saved(data)
    if not saved:
        return None
    safe = dict(saved)
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        iid = item.get("id")
        old = safe.get(iid)
        if not isinstance(old, dict):
            continue
        if (old.get("mode") != "guidance"
                and (llm_remediate.is_negative_item(item)
                     or llm_remediate.needs_specialist(item, data.get("text") or ""))):
            guidance = llm_remediate.remediate_item(
                item=item, contract_text=data.get("text") or "")
            safe[iid] = {"mode": "guidance", "guidance": guidance.get("guidance")}
        elif old.get("mode") == "elsewhere":
            raw = old.get("elsewhere")
            elsewhere = dict(raw) if isinstance(raw, dict) else {}
            elsewhere["context_available"] = True
            safe[iid] = {**old, "elsewhere": elsewhere}
    return {iid: _project_entry(entry) for iid, entry in safe.items()}
