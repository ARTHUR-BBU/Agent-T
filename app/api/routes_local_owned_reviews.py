"""Read-only, isolated account-owned review experiment; not application-wide auth."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import time

from app.services import owned_llm_transport
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from app.api.schemas import (
    AiFindingStatusRequest,
    RemediateContextResponse,
    RemediateResponse,
)
from pydantic import BaseModel, Field

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from app.api.routes_local_accounts import _database_path, _error, _guard, _token
from app.services.account_store import AccountStore, AuthenticationError, AuthorizationError, _token_digest
from app.services.evidence import (
    _QUOTE_TRIM,
    _canon_for_compare,
    _find_compressed_spans,
    locate_quote_span,
)
from app.services.store import store as review_store
from app.services.user_requirements import collect_marked_conclusions

router = APIRouter(prefix="/local-accounts/contracts")
logger = logging.getLogger(__name__)
_DETAIL_FIELDS = ("filename", "category", "category_label", "status", "stage", "stance", "items",
                  "scorecard", "text_preview", "rule_provenance", "completion",
                  # 卡 A 第二批：补充要求原文随详情下发（重审沿用时前端可见
                  # 「本次重审按什么基准审的」；carryover 标记只重审卷携带）
                  "user_requirements", "user_requirements_carryover",
                  # 卡 B 层 2-S1：层 1 事实清单随详情透出（开关默认关=行内无此键
                  # 透出 None 零变化；与 worker _RESULT_KEYS、jobs _RESULT_FIELDS
                  # 同源同值——#234 判例：缺一处用户面即不可见）
                  "fact_inventory",
                  # 卡 B 层 2-S2：模型判定（Schema v0.16）同 S1 口径——层 2 视图
                  # 切换前（S3）不对用户展示，透出仅供盲评与内部对照
                  "model_judgment")


def _detail_fields_view(data) -> dict:
    """详情基础字段视图（详情组装唯一出口，合并 #241 后收编）。fact_inventory
    有值才下发（#243 复核增量：开关关闭时行内无清单，键也不出现——「关=零
    变化」在详情面同口径成立，前端 payload 与改动前逐键一致）；补充要求段
    结论随详情下发（卡 A 战略令第八节，收集与 Word 报告共用同一纯函数）；其余
    字段维持原透出行为。"""
    view = {key: data.get(key) for key in _DETAIL_FIELDS}
    if view.get("fact_inventory") is None:
        view.pop("fact_inventory", None)
    if view.get("model_judgment") is None:
        view.pop("model_judgment", None)
    view["user_requirements_conclusions"] = collect_marked_conclusions(data.get("scorecard"))
    return view


_PRECHECK_REASONS = frozenset({"disabled", "no_llm_key", "llm_error", "parse_failed", "budget_exceeded", "busy", "category_confirmation"})
# 能力模块运行态判别（任务书「如实区分已有内容、无命中、未运行、模型失败、锚点缺失」）：
# reason ∈ {disabled, not_attempted, no_llm_key} = 没跑（功能关/未配置模型）；
# 其余 reason（llm_error/parse_failed/budget_exceeded/error/incomplete_model_output…）= 跑了但失败；
# available=True 时按内容分 found / empty（跑了、无命中 ≠ 没跑）。
_MODULE_NOT_RUN_REASONS = frozenset({"disabled", "not_attempted", "no_llm_key"})
# 模型调用失败类 reason（评分卡与补盲共用同一次调用，codex 组3：llm_error 时
# run_model_review 只标 scorecard.unavailable、blind_skipped_reason 保持 None、
# 候选为空——借 scorecard 的失败原因给补盲如实判 failed，不冒充「已检查无命中」）
_MODEL_FAIL_REASONS = frozenset({"llm_error", "parse_failed", "budget_exceeded",
                                 "incomplete_model_output", "error", "map_fail_fallback"})
# 证据原文定位边界：摘句周围有界上下文，多处命中不猜测位置（同补写查证口径）
_SNIPPET_RADIUS = 160
_MAX_SNIPPETS = 3
_CLAUSE_SNIPPET_MAX = 1200


def _precheck_view(data):
    value = data.get("precheck")
    if not isinstance(value, dict):
        return None
    reason = value.get("skip_reason")
    if reason is not None and (not isinstance(reason, str) or reason not in _PRECHECK_REASONS):
        reason = "unknown"
    result = {key: value.get(key) if type(value.get(key)) is bool else None
              for key in ("performed", "suggestion_performed", "suspect")}
    result["skip_reason"] = reason
    for key in ("summary", "original_category", "original_stance", "selected_category", "selected_stance"):
        field_value = value.get(key)
        result[key] = field_value[:300] if isinstance(field_value, str) else None
    return result


def _module_view(data, key, items_key, extra=()):
    """规则监督类模块（quality/objections/verify）统一视图：按页面所需字段
    透出 + 运行态判别（found/empty/not_run/failed，见 _MODULE_NOT_RUN_REASONS）。
    数据缺席（节点没跑到）= not_attempted；不可用且 reason 不在未跑名单 = 失败。"""
    obj = data.get(key)
    if not isinstance(obj, dict):
        return {"state": "not_run", "reason": "not_attempted", "available": False}
    available = obj.get("available") is True
    reason = obj.get("reason")
    out = {"available": available, "reason": reason}
    for name in extra:
        value = obj.get(name)
        out[name] = value if isinstance(value, (list, str)) else None
    if available:
        content = obj.get(items_key) or []
        out["state"] = "found" if content else "empty"
    elif reason in _MODULE_NOT_RUN_REASONS:
        out["state"] = "not_run"
    else:
        # reason 缺失/未知失败码一律按失败处理（codex 组3：宁说未完成，不冒充未运行）
        out["state"] = "failed"
    return out


def _blind_view(data):
    """补盲视图：blind_candidates 在行数据顶层（非模块对象形状），单独判态。
    - 评分卡失败（llm_error 等）时补盲与评分共用同一次调用 → 同判 failed；
    - no_rule_results（规则清单无可评分条目，引擎短路）→ 模型**没跑** →
      not_run，绝不判「已检查无命中」（codex 复核轮2 组3）；
    - 只有评分卡真出了结果（available=True）才允许 empty。"""
    candidates = [c for c in (data.get("blind_candidates") or []) if isinstance(c, dict)]
    enabled = data.get("blind_enabled") is True
    skipped = data.get("blind_skipped_reason")
    scorecard = data.get("scorecard")
    scorecard_ok = isinstance(scorecard, dict) and scorecard.get("available") is True
    scorecard_reason = scorecard.get("reason") if isinstance(scorecard, dict) else None
    if not enabled or skipped:
        state, reason = "not_run", (skipped or "disabled")
    elif candidates:
        state, reason = "found", None
    elif scorecard_reason in _MODEL_FAIL_REASONS:
        # 降级原因优先（codex 复核轮3 组2）：incomplete_model_output 时引擎
        # 保留参考分数（available=True）但补盲没跑完——不得判「已检查无命中」
        state, reason = "failed", scorecard_reason
    elif scorecard_ok:
        state, reason = "empty", None
    else:
        # no_rule_results / 未知短路：模型未执行，如实判未运行
        state, reason = "not_run", (scorecard_reason or "not_attempted")
    return {"enabled": enabled, "skipped_reason": skipped, "state": state, "reason": reason,
            "skipped_messages": [m for m in (data.get("blind_skipped_messages") or [])
                                 if isinstance(m, str)],
            "candidates": candidates}


def _attach_anchor_warnings(data, findings):
    """证据锚定对位警告（盲测整改 P0-3，2026-12-21）：发现条目声明指向的
    条款（clause_id）与摘句在全文实际定位到的条款不一致时，随行下发
    anchor_warning 供前端呈现——**只警告不改判**（证据坐标/evidence_id
    不可变宪法：改坐标=ID 重算=跨层引用链断裂）。覆盖模型 clause_id 直通
    的漏网面（materialize 不校验 quote 落点）。"""
    try:
        from app.services.clause_index import locate_quote_clauses
        idx = data.get("clause_index") if isinstance(data.get("clause_index"), dict) else {}
        text = str(data.get("text") or "")
        if not idx.get("clauses") or not text:
            return
        for f in findings or []:
            if not isinstance(f, dict) or f.get("anchor_warning"):
                continue
            ev = f.get("evidence") if isinstance(f.get("evidence"), dict) else None
            quote = str((ev or {}).get("quote") or f.get("quote") or "").strip()
            claimed = str(f.get("clause_id") or "").strip()
            if not quote or not claimed:
                continue
            located = locate_quote_clauses(text, quote, idx)
            if located and claimed not in located:
                shown = "、".join(located[:2])
                f["anchor_warning"] = (f"摘句定位在条款 {shown}，与条目指向条款 "
                                       f"{claimed} 不一致，请人工核对证据是否错位")
    except Exception:  # noqa: BLE001 — 警告派生失败不阻断详情读取
        logger.exception("证据对位警告派生失败")


def _mc_section(data: dict) -> dict:
    """缺失条款章节派生（设计稿 docs/missing-clauses-section-design.md §一）：
    mc 注记按评分段分组；无 mc 出项返回 {"available": False}。只读展示，
    无操作位（mc 不开追问/修订，资格规则不因新章节扩大）。"""
    items = [i for i in (data.get("items") or [])
             if isinstance(i, dict) and i.get("tag_source") == "missing_clause"]
    if not items:
        return {"available": False, "groups": [], "total": 0,
                "redline_count": 0}
    segments = {}
    try:
        from app.services.scorecard import load_scorecard_config
        sc = load_scorecard_config(str(data.get("category") or "")) or {}
        segments = {str(sg.get("key")): str(sg.get("name"))
                    for sg in (sc.get("segments") or []) if isinstance(sg, dict)}
    except Exception:  # noqa: BLE001 — 段名映射失败降级为 key 展示
        segments = {}
    groups: dict[str, dict] = {}
    for it in items:
        seg = str(it.get("segment") or "未归属")
        g = groups.setdefault(seg, {"segment": seg,
                                    "segment_name": segments.get(seg, seg),
                                    "items": [], "count": 0})
        g["items"].append({
            "id": it.get("id"), "name": it.get("name"),
            "status": it.get("status"), "note": it.get("note"),
            "quote": it.get("quote"), "law_ref": it.get("law_ref"),
        })
        g["count"] += 1
    ordered = [groups[k] for k in sorted(groups)]
    return {"available": True, "groups": ordered,
            "total": len(items),
            "redline_count": sum(1 for i in items if i.get("status") == "红线")}


def _ai_view(data, statuses):
    """账户详情的 AI 能力视图（第一批：只读呈现，写操作后续批次）。
    统一发现清单复用账户报告同款派生（ai_findings.review_findings，
    statuses=同一只读事务的账户库快照，不触共享状态库）；派生异常如实
    报 failed，不让详情接口 503。"""
    try:
        from app.services import ai_findings as ai_findings_service
        derived = ai_findings_service.review_findings(data, statuses=dict(statuses))
        findings = [f for f in (derived.get("findings") or []) if isinstance(f, dict)]
        # P0-2b 资格闸账本透出（C6 A/B 第六样读数面，测试线 2026-12-22 指认）：
        # ce_gate_ledger 此前只在派生内存里，详情接口不带=外部观测不到
        ce_gate_ledger = derived.get("ce_gate_ledger")
        _attach_anchor_warnings(data, findings)
    except Exception:  # noqa: BLE001 — 派生失败不阻断详情读取
        logger.exception("账户详情 AI 发现派生失败")
        findings = None
        ce_gate_ledger = None
    quality_view = _module_view(data, "quality", "observations",
                                extra=("observations", "facts", "pending_questions", "disclaimer"))
    blind_failed = _blind_view(data).get("state") == "failed"
    # P1-2 降级横幅（盲测整改 PRD）：观察层（AI 观察/补盲）任一真跑失败 →
    # 头部显式横幅「结果以规则底线检为准」，不做小字沉默降级
    observation_degraded = quality_view.get("state") == "failed" or blind_failed
    # 横幅分级（C5 复判病灶③，老钱聚焦令 2026-12-22）：观察层健康但异议/核实
    # 单腿真跑失败 → 黄横幅「部分模块缺失」；与全缺席红横幅并存互斥
    partial_degraded = not observation_degraded and (
        _module_view(data, "objections", "objections",
                     extra=("objections", "disclaimer")).get("state") == "failed"
        or _module_view(data, "verify", "questions",
                        extra=("questions", "disclaimer")).get("state") == "failed")
    mc_section = _mc_section(data)
    return {
        "findings": findings,
        "findings_state": "failed" if findings is None else None,
        # P0-2b 改档建议资格闸审计账（六道闸逐次 drop 留痕，观测面透出）
        "ce_gate_ledger": ce_gate_ledger,
        # 独立缺失条款章节（老钱形态③：独立章节为主+段内只透计数）
        "missing_clauses_section": mc_section,
        "observation_degraded": observation_degraded,
        "observation_partial_degraded": partial_degraded,
        "blind": _blind_view(data),
        "quality": quality_view,
        "objections": _module_view(data, "objections", "objections",
                                   extra=("objections", "disclaimer")),
        "verify": _module_view(data, "verify", "questions",
                               extra=("questions", "disclaimer")),
    }


def _iter_evidence_refs(obj):
    """递归收集行数据内全部证据引用（dict 且带非空 evidence_id）——纯只读。"""
    if isinstance(obj, dict):
        if isinstance(obj.get("evidence_id"), str) and obj.get("evidence_id"):
            yield obj
        for value in obj.values():
            yield from _iter_evidence_refs(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _iter_evidence_refs(value)


def _clause_heading(data, clause_id):
    idx = data.get("clause_index")
    if isinstance(idx, dict):
        for entry in (idx.get("clauses") or []):
            if isinstance(entry, dict) and entry.get("id") == clause_id:
                return {"id": clause_id, "heading": entry.get("heading") or ""}
    return None


def _quote_occurrences(text, quote):
    """规范化定位摘句全部命中（codex 复核轮3 组1）：精确命中 + 压缩匹配
    （引擎 _find_compressed_spans 同款，忽略空白——「只差空格的另一处命中」
    也要算数），返回去重后的真实区间。"""
    bare = (quote or "").strip().strip(_QUOTE_TRIM).strip()
    positions = []
    if bare:
        begin = 0
        while len(positions) <= 50:
            found = text.find(bare, begin)
            if found < 0:
                break
            positions.append((found, found + len(bare)))
            begin = found + 1
        compact = re.sub(r"\s+", "", bare.replace("…", "").replace("...", ""))
        if len(compact) >= 6:
            for span in _find_compressed_spans(text, compact):
                if span not in positions:
                    positions.append(span)
    return positions


def _locate_evidence(text, ref):
    """证据定位（codex 组2：坐标必须指向真正的摘句，不能只查范围合法）。

    - 有坐标：**先做内容校验**——text[start:end] 与摘句按引擎同口径规范化
      （evidence._canon_for_compare）相等才采信；不实（错坐标/文档漂移）
      一律弃用旧坐标，交引擎 locate_quote_span 重新定位；
    - **坐标对得上也不自动升级 verified**：唯一性检查用规范化匹配（含空白
      差异命中，复核轮3 组1）——摘句在全文出现多次是客观事实，保留
      ambiguous 并列全部候选位置交用户核对；
    - 重新定位结论 verified=唯一命中；ambiguous=多处命中；missing=锚点缺失。
    返回 (positions[(s,e)...], located_status)。"""
    quote = str(ref.get("quote") or "")
    start, end = ref.get("start"), ref.get("end")
    if (type(start) is int and type(end) is int and 0 <= start < end <= len(text)
            and _canon_for_compare(text[start:end]) == _canon_for_compare(quote)):
        # 坐标内容一致：再查唯一性（规范化匹配）——多处命中不升级 verified
        occurrences = _quote_occurrences(text, quote)
        if len(occurrences) > 1:
            return occurrences, "ambiguous"
        return [(start, end)], "verified"
    s, e, status = locate_quote_span(text or "", quote)
    if status == "missing" or s is None or e is None:
        return [], "missing"
    # 引擎结论之后仍过同一套规范化唯一性复核（codex 第二批前置）：引擎对
    # 无坐标票据只做精确匹配多命中判定，空白差异命中由规范化匹配补齐
    positions = _quote_occurrences(text, quote)
    if len(positions) > 1:
        return positions, "ambiguous"
    return ([(s, e)] if status == "verified" else (positions or [(s, e)])), \
        ("ambiguous" if status == "ambiguous" else "verified")


def _read(request: Request, *, review_id: str | None = None, limit: int = 50, view: str = "active"):
    if os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") != "1":
        raise HTTPException(404, "账户合同试验未开启")
    try:
        path = _guard(request)
        if not path.is_file():
            raise HTTPException(503, "账户合同试验数据库不可用")
    except OSError as exc:
        raise HTTPException(503, "账户合同试验数据库不可用") from exc
    token = _token(request)
    csrf = request.headers.get("x-csrf-token", "")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            actor = AccountStore._session(conn, token)
            session = conn.execute("SELECT csrf_token FROM account_sessions WHERE token_hash=?", (_token_digest(token),)).fetchone()
            if (not session or not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf)
                    or not hmac.compare_digest(csrf, session["csrf_token"])):
                raise AuthorizationError("请求验证失败")
            ttl = review_store.ttl_seconds
            cutoff = time.time() - ttl if ttl > 0 else None
            # FB-29：reviews 表由首次上传创建——新部署尚无上传时表不存在，「还没有
            # 记录」是正常状态而非故障：列表回空数组、按 id 查回 404；只读连接不建表
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviews'").fetchone() is None:
                if review_id is None:
                    return {"reviews": [], "scope": "isolated_read_trial"}
                raise HTTPException(404, "审查记录不存在")
            if review_id is None:
                # 归档过滤必须在 SQL LIMIT 之前（审计 P1-1 假修复纠偏 2026-12-21）：
                # 先 LIMIT 后 Python 过滤会让「最新 limit 条全在工作区」的账号
                # 档案区看不到任何更老的归档卷（归档功能失明）。archived 是
                # JSON 字段：COALESCE 兜底（无键=未归档）。
                rows = conn.execute("SELECT id,created_at,data FROM reviews WHERE owner_user_id=? "
                                    "AND (? IS NULL OR created_at>=?) "
                                    "AND COALESCE(json_extract(data,'$.archived'),0) = ? "
                                    "ORDER BY created_at DESC,id DESC LIMIT ?",
                                    (actor["id"], cutoff, cutoff,
                                     1 if view == "archived" else 0, limit)).fetchall()
                result = []
                for row in rows:
                    data = json.loads(row["data"])
                    result.append({"id": row["id"], "created_at": row["created_at"],
                                   **{key: data.get(key) for key in ("filename", "category", "category_label", "status")}})
                return {"reviews": result, "scope": "isolated_read_trial"}
            row = conn.execute("SELECT id,data FROM reviews WHERE id=? AND owner_user_id=? "
                               "AND (? IS NULL OR created_at>=?)", (review_id, actor["id"], cutoff, cutoff)).fetchone()
            if row is None:
                raise HTTPException(404, "审查记录不存在")
            data = json.loads(row["data"])
            statuses = _load_owned_finding_statuses(conn, review_id)
            # 补充参考视图（刷新恢复）：与共享版读侧同规则——受保护条目的
            # 历史草稿按行动指引呈现，不展示旧草稿
            from app.services.owned_remediation import read_view as _remediation_view
            return {"id": row["id"], **_detail_fields_view(data),
                    "remediations": _remediation_view(data),
                    "remediation_states": _load_owned_remediation_states(conn, review_id),
                    "precheck": _precheck_view(data),
                    "stance_label": data.get("stance_label"),
                    "stance_declaration": data.get("stance_declaration"),
                    # codex P2：归档态必须随详情下发——否则确认/异议触发重读后
                    # 管理条按钮回退成「归档」，下一次点击误发重复归档而非恢复
                    "archived": bool(data.get("archived")),
                    "clause_index": data.get("clause_index")
                    if isinstance(data.get("clause_index"), dict) else None,
                    "ai": _ai_view(data, statuses),
                    "scope": "isolated_read_trial"}
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc


@router.get("")
def list_owned_reviews(request: Request, limit: int = Query(default=50, ge=1, le=50),
                       view: str = Query(default="active")):
    if view not in ("active", "archived"):
        raise HTTPException(422, "列表视图无效")
    return JSONResponse(_read(request, limit=limit, view=view), headers={"Cache-Control": "no-store"})


@router.get("/{review_id}")
def get_owned_review(review_id: str, request: Request):
    return JSONResponse(_read(request, review_id=review_id), headers={"Cache-Control": "no-store"})


# ---------- 列表管理：删除 / 归档（老板反馈 2026-12-19） ----------

def _write_owned(request: Request):
    """写语义边界（Origin/host/代理头全套+CSRF），返回 (owned store, token)。"""
    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1" or os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") != "1":
        raise HTTPException(404, "账户合同试验未开启")
    try:
        path = _guard(request, write=True)
        if not path.is_file():
            raise HTTPException(503, "账户合同试验数据库不可用")
    except OSError as exc:
        raise HTTPException(503, "账户合同试验数据库不可用") from exc
    token = _token(request)
    _csrf_or_403(request, path, token)
    from app.services.owned_review_store import OwnedReviewStore
    from app.services.store import ReviewStore
    accounts = AccountStore(path)
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    return owned, token


class OwnedArchiveBody(BaseModel):
    archived: bool


@router.delete("/{review_id}")
def delete_owned_review(review_id: str, request: Request):
    """删除审查记录：所有者硬删，卫星数据（追问/补写/修订/影响）与任务链
    （经外键级联含调用账本）单事务清干净；进行中不可删。删除不可恢复。"""
    owned, token = _write_owned(request)
    try:
        deleted = owned.delete_review(token, review_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    if not deleted:
        raise HTTPException(404, "审查记录不存在")
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


@router.post("/{review_id}/archive")
def archive_owned_review(review_id: str, body: OwnedArchiveBody, request: Request):
    """归档/取消归档（可逆）：归档行在默认列表隐藏，「已归档」视图可见。"""
    owned, token = _write_owned(request)
    try:
        data = owned.mutate(token, review_id, lambda d: d.update(archived=bool(body.archived)))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    if data is None:
        raise HTTPException(404, "审查记录不存在")
    return JSONResponse({"ok": True, "archived": bool(data.get("archived"))},
                        headers={"Cache-Control": "no-store"})


# ---------- M2：本人报告导出（仅 owner；管理员不得越权） ----------

def _open_owned_read(request: Request) -> tuple[sqlite3.Connection, sqlite3.Row, float | None]:
    """既有 owned 读防护的共享前缀（与 _read 逐字同口径）：试验开关 →
    本机+独立账户库 → 会话（TTL/active/受限密码）→ CSRF → 只读事务。
    返回 (只读连接, actor, TTL 截断时间)；任何失败路径都先关连接再抛
    （失败即闭，不留持锁连接），成功则由调用方关闭。"""
    if os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") != "1":
        raise HTTPException(404, "账户合同试验未开启")
    try:
        path = _guard(request)
        if not path.is_file():
            raise HTTPException(503, "账户合同试验数据库不可用")
    except OSError as exc:
        raise HTTPException(503, "账户合同试验数据库不可用") from exc
    token = _token(request)
    csrf = request.headers.get("x-csrf-token", "")
    try:
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        actor = AccountStore._session(conn, token)
        session = conn.execute("SELECT csrf_token FROM account_sessions WHERE token_hash=?", (_token_digest(token),)).fetchone()
        if (not session or not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf)
                or not hmac.compare_digest(csrf, session["csrf_token"])):
            raise AuthorizationError("请求验证失败")
        ttl = review_store.ttl_seconds
        cutoff = time.time() - ttl if ttl > 0 else None
        return conn, actor, cutoff
    except BaseException:
        # 连接生命周期（Codex 双审 P2）：任何失败路径——401/403、SQL 异常
        # 乃至 KeyboardInterrupt——都先关连接再抛。只读事务泄漏会持
        # SHARED 锁卡住账户库后续写入（BEGIN 未提交不自动释放）。
        conn.close()
        raise


def _load_owned_finding_statuses(conn: sqlite3.Connection,
                                 review_id: str) -> dict[str, str]:
    """owner 授权数据：同一只读事务内读**账户库**的 ai_finding_status
    （表不存在 = 无状态数据，返回 {}——绝不触 STORE_DB_PATH 旧共享库，
    也不静默丢弃账户库内已迁移的历史状态）。"""
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='ai_finding_status'").fetchone()
    if has_table is None:
        return {}
    rows = conn.execute(
        "SELECT finding_key, status FROM ai_finding_status WHERE review_id=?",
        (review_id,)).fetchall()
    return {r[0]: r[1] for r in rows
            if isinstance(r[0], str) and isinstance(r[1], str)}


def _load_owned_remediation_states(conn: sqlite3.Connection,
                                   review_id: str) -> dict[str, str]:
    """各检查项的补写任务状态（processing/success/failed/interrupted/
    unconfirmed）：详情刷新后据此显示「处理中」「结果未确认」。表不存在
    （从未发起过）返回 {}——只读连接不建表。"""
    if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='remediation_calls'").fetchone() is None:
        return {}
    return {r[0]: r[1] for r in conn.execute(
        "SELECT item_id, state FROM remediation_calls WHERE review_id=?",
        (review_id,)).fetchall() if isinstance(r[0], str) and isinstance(r[1], str)}


def _load_owned_row_text(request: Request,
                         review_id: str) -> tuple[str, dict[str, str], dict]:
    """阶段 A/C 共用的行取数：同一防护链在**同一只读事务**内取行原文与
    该 owner 账户库内的 AI 发现状态（同快照、同授权）。连接随返回/异常
    立即关闭（生命周期不跨阶段持有）。返回 (data 原文, 发现状态表)。"""
    conn, actor, cutoff = _open_owned_read(request)
    try:
        row = conn.execute(
            "SELECT data FROM reviews WHERE id=? AND owner_user_id=? "
            "AND (? IS NULL OR created_at>=?)",
            (review_id, actor["id"], cutoff, cutoff)).fetchone()
        if row is None:
            raise HTTPException(404, "审查记录不存在")
        data_text = str(row["data"])
        statuses = _load_owned_finding_statuses(conn, review_id)
        # 修订快照同一事务同取（§6.5 约束：Word 发送前复核同一份修订快照）
        from app.services.owned_revision import load_revision_snapshot
        revision_snapshot = load_revision_snapshot(conn, review_id)
        return data_text, statuses, revision_snapshot
    finally:
        conn.close()


@router.get("/{review_id}/export")
def export_owned_review(review_id: str, request: Request):
    """M2 本人报告导出（三阶段；Codex 双审两轮修订）：

    阶段 A：防护链 + 只读事务**同快照**取行原文与该 owner **账户库**内
      的 AI 发现状态 → 关连接；
    阶段 B：纯行内报告流水线生成 docx（不触任何库；AI 发现状态来自
      阶段 A 的账户库快照——``review_findings`` 默认会打开并建表
      STORE_DB_PATH 旧共享状态库，账户模式红线，绝不走该默认路径）；
    阶段 C：发送前最终重验（同一防护链重开只读事务）：会话+CSRF、
      owner+TTL、行原文与 AI 发现状态逐项比对。

    **授权线性化点 = 阶段 C 读事务的首次会话读取（快照建立）时刻。**
    - 该点之前已提交的变更（撤权/登出/改密/TTL 过期/删除/内容改写）
      → 必拒；错误响应不含任何合同数据，无泄露；
    - **该点之后提交的变更不声称必拒**（Codex 复核：WAL 下阶段 C 首个
      SELECT 即固定快照）：本事务按线性化点快照继续——WAL 日志下新提交
      对本事务不可见，响应按快照状态发出；非 WAL（回滚日志）下并发写方
      会阻塞到本事务关闭后才能提交，可观察结果相同（响应按线性化点状态
      发出）。后续变更由下一次请求体现。

    - **仅 owner**：查询强制 ``owner_user_id=actor``——管理员同样只能
      导出自己的审查（越权一律 404，不泄露存在性）；
    - **完整行**：报告基于该行全部字段构建，非摘要裁剪视图；账户库无
      对应数据的能力（修订历史/追问/补写）按共享流程同一语义
      「无数据→整节不渲染」，绝不以空节冒充；
    - 输出 ``Cache-Control: no-store``，禁止中间层缓存。"""
    if os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") != "1":
        raise HTTPException(404, "账户合同试验未开启")
    # 阶段 A：同快照取行原文 + owner 账户库内的 AI 发现状态
    try:
        data_text, finding_statuses, revision_snapshot = _load_owned_row_text(request, review_id)
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc
    try:
        data = json.loads(data_text)
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc
    # 合法非对象 JSON（null/[]/123）不得裸抛 AttributeError（Codex 审查
    # 点 3）：显式类型校验，安全 503 而非未控制 500
    if not isinstance(data, dict):
        raise HTTPException(503, "审查数据结构无效，暂不能导出报告")
    status = data.get("status") or "pending"
    if status == "error":
        raise HTTPException(status_code=409, detail="审查失败，请重新上传合同后再导出报告")
    if status != "done":
        raise HTTPException(status_code=409, detail="审查尚未完成，暂不能导出报告")
    # 阶段 B：纯行内生成（期间不做任何读库——见阶段 C 兜底）
    try:
        from app.services.evidence import derive_claims_view
        from app.services import ai_findings as ai_findings_service
        from app.services import report as report_service
        view, warnings, _claim_warnings = derive_claims_view(data)
        # statuses=阶段A账户库快照（owner 授权数据；Codex 审查点 4）：
        # 已迁移到账户库的历史状态如实注入纯派生，不静默丢失；共享库
        # （STORE_DB_PATH）依旧零触达，同 review_id 也不可能从旧库串状态
        obs_findings = ai_findings_service.review_findings(
            view, statuses=finding_statuses).get("findings") or []
        view["ai_finding_records"] = [
            {"title": f.get("title") or "", "status": f.get("status") or ""}
            for f in obs_findings
            if not f.get("question_id") and f.get("status") in ("confirmed", "disputed")
        ]
        _dim_labels = {"completeness": "有没有漏写", "consistency": "有没有自相矛盾",
                       "impact": "对您的影响"}
        view["ai_finding_opinions"] = [
            {"title": f.get("title") or "", "comment": f.get("comment") or "",
             "dimension_label": _dim_labels.get(f.get("dimension") or "", "观点")}
            for f in obs_findings if f.get("fact_type") is False
        ]
        # 与详情读侧同一安全视图：受保护条目的历史草稿页面上不展示，
        # 报告里同样不得写出（存储不变，只改呈现）
        from app.services.owned_remediation import read_view as _export_remediation_view
        _rems = _export_remediation_view(data) or {}
        view["remediation_records"] = [
            {"item_id": iid,
             "item_name": next((it.get("name") or "" for it in (data.get("items") or [])
                                if isinstance(it, dict) and it.get("id") == iid), ""),
             **(r if isinstance(r, dict) else {})}
            for iid, r in _rems.items()
        ]
        _thread = data.get("ask_thread") or {}
        _t_list = _thread.get("turns") if isinstance(_thread, dict) else None
        view["ask_thread_section"] = [
            {"item_name": t.get("item_name") or "", "question": t.get("question") or "",
             "state": t.get("state") or "", "error": t.get("error"),
             "answer": t.get("answer") if isinstance(t.get("answer"), dict) else None,
             "source": t.get("source")}
            for t in (_t_list or []) if isinstance(t, dict)
        ]
        view["export_scope_note"] = data.get("export_scope_note") or (
            "报告只含本账户该次审查已读取并展示的内容；未读部分不写入结论"
            "。修订历史章节只含已选定草案与连带影响分析；与当前合同版别"
            "不一致的历史记录如实标注。"
        )
        # 修订章节（快照组装零库访问；全卷无修订活动 → [] → 整章不渲染，
        # M4 报告字节契约不受影响）
        from app.services.owned_revision import revision_section_entries
        view["revision_section"] = revision_section_entries(data, revision_snapshot)
        docx_bytes = report_service.build_report_docx(view, warnings)
    except ImportError:
        raise HTTPException(status_code=503, detail="服务器未安装 python-docx，无法生成报告") from None
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        # 异常详情只进服务端日志，不回给客户端（同共享报告口径）
        logger.exception("账户报告导出失败 review_id=%s", review_id)
        raise HTTPException(status_code=500, detail="报告生成失败，请稍后重试") from None
    # 阶段 C：发送前最终重验（授权线性化点 = 本事务首次会话读取；见
    # docstring）。行原文**与发现状态**都须与阶段 A 快照一致——生成期间
    # 人工确认/争议结论变化（confirmed→disputed）时，旧人工结论不得随
    # 旧快照发出（Codex 双审 P1）
    try:
        final_text, final_statuses, final_revision = _load_owned_row_text(request, review_id)
        if (final_text != data_text or final_statuses != finding_statuses
                or final_revision != revision_snapshot):
            raise HTTPException(status_code=409, detail="审查内容已变化，请刷新后重新导出")
    except HTTPException:
        raise
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc
    base = Path(data.get("filename") or "合同").stem or "合同"
    filename = f"审查报告-{base}-{review_id}.docx"
    return Response(
        content=docx_bytes,
        media_type=report_service.DOCX_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f"attachment; filename=\"report.docx\"; "
                                   f"filename*=UTF-8''{quote(filename)}",
        },
    )


@router.get("/{review_id}/evidence/context")
def evidence_context(review_id: str, request: Request,
                     evidence_id: str = Query(default="", max_length=128),
                     clause_id: str = Query(default="", max_length=128)):
    """本人证据原文定位（第一批：有界上下文，全文不下发）。

    - 同款防护链（_open_owned_read）：试验开关→本机+独立账户库→会话/TTL→CSRF→
      owner+有效期，同一只读事务取行；跨账号/过期一律 404 不泄露存在性；
    - evidence_id 与 clause_id 二选一；证据引用递归自查行数据，绑定校验
      document_version（codex 校正①：证据号必须绑到同一份合同同一版本）；
    - 有界上下文：摘句周围 ±160 字；多处命中不猜测位置（同补写查证口径），
      返回 ambiguous=true + 最多 3 段候选；锚点缺失时如实返回引用本身；
    - 响应只含有界片段，绝不携带整篇合同正文。"""
    try:
        conn, actor, cutoff = _open_owned_read(request)
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    try:
        row = conn.execute(
            "SELECT data FROM reviews WHERE id=? AND owner_user_id=? "
            "AND (? IS NULL OR created_at>=?)",
            (review_id, actor["id"], cutoff, cutoff)).fetchone()
        if row is None:
            raise HTTPException(404, "审查记录不存在")
        data_text = str(row["data"])
    except sqlite3.Error as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc
    finally:
        conn.close()
    try:
        data = json.loads(data_text)
    except (ValueError, TypeError) as exc:
        raise HTTPException(503, "审查数据结构无效") from exc
    if not isinstance(data, dict):
        raise HTTPException(503, "审查数据结构无效")
    text = data.get("text") or ""
    if not isinstance(text, str):
        text = ""
    doc_version = data.get("document_version") or ""
    snippets: list[dict] = []
    ambiguous = False
    clause = None
    if clause_id:
        if evidence_id:
            raise HTTPException(422, "evidence_id 与 clause_id 只能提供一项")
        idx = data.get("clause_index")
        found = None
        if isinstance(idx, dict):
            for entry in (idx.get("clauses") or []):
                if isinstance(entry, dict) and entry.get("id") == clause_id:
                    found = entry
                    break
        if found is None:
            raise HTTPException(404, "条款不存在或已过期")
        start, end = found.get("start"), found.get("end")
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(text)):
            raise HTTPException(409, "条款坐标与文档版本不符，请刷新后重试")
        snippet = text[start:min(len(text), end)]
        if len(snippet) > _CLAUSE_SNIPPET_MAX:
            snippet = snippet[:_CLAUSE_SNIPPET_MAX] + "…"
        snippets.append({"start": start, "end": end, "text": snippet})
        clause = {"id": clause_id, "heading": found.get("heading") or ""}
        return JSONResponse(
            {"evidence_id": None, "verification": None, "parse_source": None,
             "quote": None, "snippets": snippets, "ambiguous": False,
             "clause": clause, "document_version": doc_version},
            headers={"Cache-Control": "no-store"})
    if not evidence_id:
        raise HTTPException(422, "请提供 evidence_id 或 clause_id")
    refs = [r for r in _iter_evidence_refs(data) if r.get("evidence_id") == evidence_id]
    if not refs:
        raise HTTPException(404, "证据不存在或已过期")
    # 主张实例（claims）里的证据副本不带 document_version（方案C 生产实证
    # 2026-12-21：同一证据票 3 权威+3 存根 → 版本集合判等恒 409，查看原文
    # 按钮静默失效）。空版本引用是存根不是票据：版本判等只看权威票据；
    # 全员无版本仍 409（fail-closed 不放行）。
    versions = {str(r["document_version"]) for r in refs if r.get("document_version")}
    if versions != {doc_version}:
        raise HTTPException(409, "证据与当前文档版本不符，请刷新后重试")
    ref = refs[0]
    quote_text = str(ref.get("quote") or "")
    positions, located = _locate_evidence(text, ref)
    if located == "missing" or not positions:
        # 锚点缺失（无坐标且摘句在存档正文中无命中）：如实返回引用本身，
        # 不猜测位置、不冒充「已定位」
        snippets.append({"start": None, "end": None, "text": quote_text})
    elif len(positions) == 1:
        start, end = positions[0]
        lo, hi = max(0, start - _SNIPPET_RADIUS), min(len(text), end + _SNIPPET_RADIUS)
        snippets.append({"start": start, "end": end, "text": text[lo:hi]})
    else:
        ambiguous = True
        for start, end in positions[:_MAX_SNIPPETS]:
            lo, hi = max(0, start - _SNIPPET_RADIUS), min(len(text), end + _SNIPPET_RADIUS)
            snippets.append({"start": start, "end": end, "text": text[lo:hi]})
    clause_ids = {str(r.get("clause_id")) for r in refs
                  if isinstance(r.get("clause_id"), str) and r.get("clause_id")}
    clause = _clause_heading(data, next(iter(clause_ids))) if len(clause_ids) == 1 else None
    return JSONResponse(
        {"evidence_id": evidence_id,
         "verification": located,
         "parse_source": ref.get("parse_source"),
         "quote": quote_text or None,
         "snippets": snippets, "ambiguous": ambiguous,
         "clause": clause, "document_version": doc_version},
        headers={"Cache-Control": "no-store"})


# ---------- 第二批：本人 AI 发现状态写口（确认/争议/已阅） ----------

@router.post("/{review_id}/ai-finding/status")
def set_owned_ai_finding_status(review_id: str, body: AiFindingStatusRequest,
                                request: Request):
    """本人 AI 发现状态写口（第二批，codex 任务书：确认/争议/采纳）。

    与演示版同一语义（复用 apply_confirmation/compose_decision/materialize
    纯函数与同一物化判据），差异只在持久化边界：**状态表与审查行同在账户库**
    ——决定链+状态表+检查项物化+证据索引重建单事务闭环（演示版跨两库分写）。
    导出（_load_owned_finding_statuses）读同一张表：详情/导出/状态表三处一致。
    并发纪律与演示版同源：全程 verify_service.lock_for(review_id)（review_id
    全局唯一，与共享流无碰撞）。规则档位 Design B 校验照搬（items 不动）。"""
    from app.services.verify import apply_confirmation, lock_for
    from app.services.ai_findings import has_verified_anchor, materialize

    if body.status not in ("viewed", "confirmed", "disputed"):
        raise HTTPException(422, "非法状态")
    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1":
        raise HTTPException(404, "本机账户试验未开启")
    try:
        path = _guard(request, write=True)
        if not path.is_file():
            raise HTTPException(503, "账户数据库不可用")
    except OSError as exc:
        raise HTTPException(503, "账户数据库不可用") from exc
    token = _token(request)
    csrf = request.headers.get("x-csrf-token", "")
    with lock_for(review_id):
        try:
            conn = sqlite3.connect(str(path), timeout=10)
            conn.row_factory = sqlite3.Row  # _session 等复用代码需要 Row 行
        except sqlite3.Error as exc:
            raise HTTPException(503, "账户数据库暂不可用") from exc
        try:
            conn.execute("BEGIN IMMEDIATE")
            actor = AccountStore._session(conn, token)
            session = conn.execute(
                "SELECT csrf_token FROM account_sessions WHERE token_hash=?",
                (_token_digest(token),)).fetchone()
            if (not session or not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf)
                    or not hmac.compare_digest(csrf, session["csrf_token"])):
                raise AuthorizationError("请求验证失败")
            # 有效期与读口共用同一来源（codex 复核轮5：review_store.ttl_seconds
            # 公开口径）——过期合同写口一律 404，不得写已过期审查
            ttl = review_store.ttl_seconds
            cutoff = time.time() - ttl if ttl > 0 else None
            row = conn.execute(
                "SELECT data FROM reviews WHERE id=? AND owner_user_id=? "
                "AND (? IS NULL OR created_at>=?)",
                (review_id, actor["id"], cutoff, cutoff)).fetchone()
            if row is None:
                raise HTTPException(404, "审查记录不存在")
            try:
                data = json.loads(str(row["data"]))
            except (ValueError, TypeError) as exc:
                raise HTTPException(503, "审查数据结构无效") from exc
            if not isinstance(data, dict) or data.get("status") != "done":
                raise HTTPException(409, "审查尚未完成，暂不能操作")
            if not isinstance(data.get("items"), list):
                data["items"] = []

            # 键解析与详情页同源：统一在 derive_claims_view 归一化视图上解析
            from app.services.evidence import (
                compose_decision,
                derive_claims_view,
                normalize_review_evidence,
                rebuild_evidence_index,
            )
            norm_row, _w, _cw = derive_claims_view(data)
            from app.services import ai_findings as ai_findings_service
            finding = next(
                (f for f in ai_findings_service.review_findings(norm_row).get("findings") or []
                 if f["finding_key"] == body.finding_key), None)
            if finding is None:
                conn.rollback()
                return JSONResponse({"ok": False, "error": "finding_not_found"},
                                    headers={"Cache-Control": "no-store"})
            anchored = (bool(finding.get("quote") or finding.get("clause_id"))
                        if finding.get("fact_type")
                        else has_verified_anchor(finding, norm_row))
            if body.status == "confirmed" and not anchored:
                conn.rollback()
                return JSONResponse(
                    {"ok": False, "error": "该发现无原文引句与坐标，不能作为清单条目（无原文依据）"},
                    headers={"Cache-Control": "no-store"})

            # 派生问题的确认/争议走决定链（B7-6b 老钱复议 1.1 同判据）
            if (finding.get("question_id")
                    and (finding.get("fact_type")
                         or finding.get("quote") or finding.get("clause_id"))
                    and body.status in ("confirmed", "disputed")):
                try:
                    updated = apply_confirmation(
                        data.get("verify") or {},
                        question_id=str(finding["question_id"]),
                        choice="confirm" if body.status == "confirmed" else "dispute",
                        human_note="",
                    )
                except KeyError:
                    conn.rollback()
                    return JSONResponse({"ok": False, "error": "问题不存在"},
                                        headers={"Cache-Control": "no-store"})
                except ValueError as exc:
                    conn.rollback()
                    return JSONResponse({"ok": False, "error": str(exc)},
                                        headers={"Cache-Control": "no-store"})
                status_snap = {str(i.get("id")): i.get("status")
                               for i in data["items"] if isinstance(i, dict) and i.get("id")}
                claim_view, _vw, _vcw = derive_claims_view({
                    "text": data.get("text") or "",
                    "document_version": data.get("document_version") or "",
                    "rule_pack": data.get("rule_pack"),
                    "items": data["items"],
                    "verify": updated,
                })
                vq = next((q for q in (claim_view.get("verify") or {}).get("questions") or []
                           if isinstance(q, dict) and q.get("id") == finding["question_id"]), None)
                claim_id = (vq or {}).get("claim_id") or ""
                if claim_id and isinstance(vq, dict):
                    existing_decision = None
                    u_note = u_quote = ""
                    for q in updated.get("questions") or []:
                        if isinstance(q, dict) and q.get("id") == finding["question_id"]:
                            existing_decision = (q.get("decision")
                                                 if isinstance(q.get("decision"), dict) else None)
                            u_note = q.get("human_note") or ""
                            u_quote = q.get("revised_quote") or ""
                    from datetime import datetime, timezone
                    decision = compose_decision(
                        document_version=data.get("document_version") or "",
                        claim_id=claim_id,
                        claim_content_hash=vq.get("claim_content_hash") or "",
                        evidence_ids=[r.get("evidence_id") for r in vq.get("evidence_refs") or []],
                        decision_type="human_confirm" if body.status == "confirmed" else "human_dispute",
                        choice=body.status,
                        human_note=u_note,
                        revised_quote=u_quote,
                        decided_at=datetime.now(timezone.utc).isoformat(),
                        existing=existing_decision,
                    )
                    for q in updated.get("questions") or []:
                        if isinstance(q, dict) and q.get("id") == finding["question_id"]:
                            q["decision"] = decision
                # Design B：verify 更新不带 items（规则档位绝不动）
                data["verify"] = updated
                after_snap = {str(i.get("id")): i.get("status")
                              for i in data["items"] if isinstance(i, dict) and i.get("id")}
                if after_snap != status_snap:
                    conn.rollback()
                    logger.error("Design B violation on owned confirm review_id=%s", review_id)
                    raise HTTPException(status_code=500, detail="内部错误：规则档位被意外改动")

            # 检查项物化/停用/复活（B7-6b 老钱复议 1.1：物化判据=有无原文锚点）
            items = list(data["items"])
            existing_item = next((i for i in items if isinstance(i, dict)
                                  and i.get("finding_key") == body.finding_key
                                  and i.get("tag_source") == "ai_finding"), None)
            item_id = (existing_item or {}).get("id")
            if body.status == "confirmed" and (finding.get("fact_type") or anchored):
                if existing_item is None:
                    new_item = materialize(
                        finding_key=body.finding_key,
                        quote=(finding.get("quote") or "") if finding.get("fact_type")
                        else "",
                        evidence=finding.get("evidence"),
                        clause_id=finding.get("clause_id") or "",
                        note=finding.get("comment") or "",
                        title=finding.get("title") or "")
                    items.append(new_item)
                    item_id = new_item["id"]
                else:
                    existing_item["status"] = "需关注"
                data["items"] = items
            elif body.status == "disputed" and existing_item is not None:
                existing_item["status"] = "已争议撤回"
                data["items"] = items

            # 证据索引重建（行内缓存，可丢弃可重建；失败不影响状态落档）
            try:
                index = rebuild_evidence_index(normalize_review_evidence(data))
                data["evidence_index"] = {"version": index.get("version", 1),
                                          "by_span": index.get("by_span") or {}}
            except Exception:  # noqa: BLE001
                logger.exception("owned evidence_index rebuild failed review_id=%s", review_id)

            # 最终落库前同一事务重新核验（codex 复核轮5→轮6：处理期间跨过期点
            # 的路径——会话与有效期任一失效即整体回滚 404，两处数据零变化；
            # 截止时间按当前时刻**重新计算**，不沿用请求开始的旧值）
            actor2 = AccountStore._session(conn, token)
            cutoff2 = time.time() - ttl if ttl > 0 else None
            row2 = conn.execute(
                "SELECT 1 FROM reviews WHERE id=? AND owner_user_id=? "
                "AND (? IS NULL OR created_at>=?)",
                (review_id, actor2["id"], cutoff2, cutoff2)).fetchone()
            if row2 is None:
                conn.rollback()
                raise HTTPException(404, "审查记录不存在")
            conn.execute("UPDATE reviews SET data=? WHERE id=?",
                         (json.dumps(data, ensure_ascii=False), review_id))
            # 状态表（账户库——导出读同一张表，三处一致）
            conn.execute(ai_findings_service._STATUS_DDL)
            conn.execute(
                "INSERT OR REPLACE INTO ai_finding_status"
                " (review_id, finding_key, status, updated_at) VALUES (?,?,?,?)",
                (review_id, body.finding_key, body.status, time.time()))
            conn.commit()
            return JSONResponse({"ok": True, "finding_status": body.status,
                                 "item_id": item_id,
                                 "materialized": bool(item_id and body.status == "confirmed"
                                                      and (finding.get("fact_type") or anchored))},
                                headers={"Cache-Control": "no-store"})
        except (AuthenticationError, AuthorizationError) as exc:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise _error(exc) from exc
        except HTTPException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise HTTPException(503, "账户数据库暂不可用") from exc
        finally:
            conn.close()


# ---------- 第二批：本人追问（ask）——OwnedAskService 路由层 ----------

class OwnedAskBody(BaseModel):
    item_id: str
    question: str
    request_id: str = ""  # 客户端幂等键；缺省服务端生成


_ASK_SERVICE = None


def _ask_service():
    """进程级单例：OwnedAskService 的在途注册表必须跨请求共享（幂等/清扫）。"""
    global _ASK_SERVICE
    if _ASK_SERVICE is None:
        from app.services.owned_ask_service import OwnedAskService
        from app.services.owned_review_store import OwnedReviewStore
        from app.services.store import ReviewStore
        accounts = AccountStore(_database_path())
        _ASK_SERVICE = OwnedAskService(OwnedReviewStore(accounts, ReviewStore(str(accounts.path))))
    return _ASK_SERVICE


def _csrf_or_403(request: Request, path: Path, token: str) -> None:
    """写语义路由的会话+CSRF 前置（服务层 mutate 只管 owner/TTL，CSRF 归 HTTP 层）。"""
    csrf = request.headers.get("x-csrf-token", "")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        try:
            AccountStore._session(conn, token)  # 会话有效性（active/受限密码/TTL）
            session = conn.execute(
                "SELECT csrf_token FROM account_sessions WHERE token_hash=?",
                (_token_digest(token),)).fetchone()
            if (not session or not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf)
                    or not hmac.compare_digest(csrf, session["csrf_token"])):
                raise AuthorizationError("请求验证失败")
        except (AuthenticationError, AuthorizationError) as exc:
            raise _error(exc) from exc
    finally:
        conn.close()


@router.post("/{review_id}/ask")
def owned_ask(review_id: str, body: OwnedAskBody, request: Request):
    """本人追问（第二批；codex 任务书：同一检查项追问并回看历史）。

    全部资格门/幂等/上下文指纹/隔离在 OwnedAskService（T1/responder/T2）；
    路由只做 HTTP 边界：CSRF 前置、responder 注入（共享 llm_ask 真实实现，
    与生产模型通道同源）、错误码映射。turn 持久化在 owner 行内 ask_thread
    （零新 schema）；跨账号（含管理员）一律 not_found。"""
    from app.services.owned_ask_service import AskRequestContext, OwnedAskError

    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1":
        raise HTTPException(404, "本机账户试验未开启")
    try:
        path = _guard(request, write=True)  # 写语义：来源校验全套（Origin/host/代理头）
    except OSError as exc:
        raise HTTPException(503, "账户数据库不可用") from exc
    token = _token(request)
    _csrf_or_403(request, path, token)
    service = _ask_service()

    rid_request = (body.request_id or "").strip() or uuid.uuid4().hex

    def responder(context: AskRequestContext) -> dict:
        # 外发闸（codex 复核轮8 组1）：①显式预算（默认 0=不得真实外发）
        # ②call-time 会话复核（撤权/登出零调用）③调用账本 reserve/settle。
        # 指纹为服务端计算摘要（不收客户端原文）。任何拒绝都零调用零扣额。
        from contextlib import closing as _closing
        from app.services import llm_ask as llm_ask_module, llm_call_log, stance as stance_service
        from app.services.owned_ask_attempts import (
            OwnedAskAttempts,
            OwnedAskLedgerError,
            configured_ask_outbound_budget,
        )
        budget = configured_ask_outbound_budget()
        if budget <= 0:
            # 未开启=请求没有发出：带原因码，由服务层给固定的如实文案
            # （前端接线实测：通用「处理失败，请重试」会诱导无谓重试）
            return {"ok": False, "blocked": "not_enabled"}
        gate_accounts = AccountStore(path)
        ledger = OwnedAskAttempts(gate_accounts, ttl_seconds=review_store.ttl_seconds)
        try:
            with _closing(gate_accounts._connect()) as conn:
                conn.execute("BEGIN")
                AccountStore._session(conn, token)  # call-time 撤权/登出复核
        except (AuthenticationError, AuthorizationError, sqlite3.Error):
            return {"ok": False}  # 会话已失效：零调用
        fingerprint = "qh-" + hashlib.sha256(json.dumps(
            {"review_id": review_id, "item_id": context.item.get("id") or "",
             "question": context.question}, ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()[:16]
        # 原子预算预留（codex 复核轮9 组1）：额度检查与登记同一写事务，
        # 并发请求由 BEGIN IMMEDIATE 串行化——预算不被并发击穿
        try:
            reserved = ledger.reserve_with_budget(token, review_id, request_id=rid_request,
                                                  fingerprint=fingerprint, budget=budget)
        except OwnedAskLedgerError as exc:
            if exc.code == "conflict":
                # 同编号存在未确定/已成功历史（codex 复核轮9 组3）：重发被阻止，
                # 用户如实看到「结果未确认」而非诱导重试的「处理失败」
                return {"ok": False, "unconfirmed": True}
            if exc.code == "budget_exceeded":
                # 额度已用尽=请求没有发出：带原因码，由服务层给固定的如实文案
                return {"ok": False, "blocked": "exhausted"}
            return {"ok": False}  # 会话失效等：零调用零登记
        if reserved.get("status") != "reserved":
            return {"ok": False}
        unconfirmed = False
        try:
            # 记账重定向账户库（codex 复核：账户合同调用记录共享库零写入）
            with llm_call_log.record_account_db(path), \
                    llm_call_log.record_node(
                        "ask", review_id,
                        prompt_version=llm_ask_module.PROMPT_VERSION,
                        trace_id=llm_call_log.new_call_id(),
                    ), \
                    owned_llm_transport.flow_context("ask", review_id, token):
                result = llm_ask_module.ask_about_item(
                    question=context.question,
                    item=context.item,
                    contract_text=context.contract_text,
                    policies=context.policies,
                    clause_context=context.clause_context,
                    category=context.category,
                    stance=context.stance,
                    stance_label=stance_service.stance_label(context.category, context.stance),
                    history=context.history,
                    skip_status_gate=context.skip_status_gate,
                    remediation_draft=context.remediation_draft or None,
                )
        except Exception:
            # 异常=发送结果无法确认（超时/连接中断后可能已送达）→ mark_unknown：
            # 同编号阻止重复外发（codex 复核轮9 组3），向用户如实显示结果未确认
            unconfirmed = True
            try:
                ledger.mark_unknown(token, review_id, rid_request,
                                    reserved["attempt_id"], reserved["secret"])
            except OwnedAskLedgerError:
                pass  # 撤权/过期拒绝收口 → pending 留待 reconcile
            result = {"ok": False, "unconfirmed": True}
        if not unconfirmed and isinstance(result, dict) \
                and result.get("timeout") is True:
            # 调用层超时标记（codex 复核轮9 阻塞2）：请求已发出、响应未达
            # → 与异常同路径落 unknown，向用户如实显示结果未确认
            unconfirmed = True
            try:
                ledger.mark_unknown(token, review_id, rid_request,
                                    reserved["attempt_id"], reserved["secret"])
            except OwnedAskLedgerError:
                pass  # 撤权/过期拒绝收口 → pending 留待 reconcile
            result = {"ok": False, "unconfirmed": True}
        if not unconfirmed and isinstance(result, dict) \
                and result.get("ok") is True \
                and result.get("answer_structured") is False:
            # 模型没有按约定 JSON 结构回答（非 JSON 兜底包装，codex 复核
            # ca7a49f 裁决：账户端按结构校验失败处理）——如实「未获得有效
            # 回答」；调用照常结算（ok=False → settle failed，已发生的调用
            # 计入额度）
            result = {"ok": False, "unusable": True}
        if not unconfirmed and isinstance(result, dict) \
                and result.get("ok") is True:
            answer_obj = result.get("answer")
            if isinstance(answer_obj, dict) and "quote_verified" in answer_obj:
                # 接线处字段对齐（codex 复核 800416b）：共享 ask_about_item 的
                # 原文核验会把布尔 quote_verified 写进回答对象；账户校验规定
                # 回答只能含七个契约字段，内层重复字段会让有效回答被判失败。
                # 只摘除这一个核验标记、原样保留在结果外层；其余契约外字段
                # 不做投影，仍由账户校验整体拒绝。
                inner_verified = answer_obj["quote_verified"]
                result = {**result,
                          "answer": {k: v for k, v in answer_obj.items()
                                     if k != "quote_verified"}}
                if result.get("quote_verified") is None \
                        and type(inner_verified) is bool:
                    result["quote_verified"] = inner_verified
        if not unconfirmed:
            # 已确认结局才结算；unknown 保持 unknown（不落 failed）
            try:
                ledger.settle(token, review_id, rid_request, reserved["attempt_id"],
                              reserved["secret"],
                              outcome="success" if result.get("ok") else "failed")
            except OwnedAskLedgerError:
                pass  # 结算被拒（撤权/过期）：pending 留待收口，不影响本轮返回
        if unconfirmed:
            result["unconfirmed"] = True
        return result

    try:
        out = service.begin_ask(token, review_id, item_id=body.item_id,
                                question=body.question,
                                request_id=rid_request, responder=responder)
    except OwnedAskError as exc:
        status = {"not_found": 404, "invalid": 422, "cap": 409,
                  "conflict": 409, "unauthorized": 401}.get(exc.code, 503)
        detail = str(exc) if exc.code != "unauthorized" else "会话已失效，请重新登录"
        raise HTTPException(status, detail) from exc
    headers = {"Cache-Control": "no-store"}
    if out.get("status") == "unresolved":
        return JSONResponse({"ok": False, "unresolved": True,
                             "turn_no": out.get("turn_no"),
                             "item_id": out.get("item_id"),
                             "item_name": out.get("item_name"),
                             "error": out.get("error")}, headers=headers)
    # ok 只代表「这次提问有了答案」：未确认的回放（同编号只回看）不算成功，
    # 否则前端会当成功分支吞掉、用户看不到「结果未确认」
    payload = {"ok": out["status"] in ("completed", "replayed")
               and not out.get("unconfirmed"),
               "deduped": out.get("deduped", False),
               "status": out["status"],
               "turn_no": out.get("turn_no"),
               "item_id": out.get("item_id"),
               "item_name": out.get("item_name"),
               "answer": out.get("answer"),
               "raw_text": out.get("raw_text"),
               "error": out.get("error"),
               "quote_verified": out.get("quote_verified")}
    # 结构化结局（仅未确认/未发送带，成功响应不带空键；前端据此判定，
    # 不靠文案匹配——588e0c2 复核后前端接线实测对齐）
    if out.get("unconfirmed"):
        payload["unconfirmed"] = True
    if out.get("outcome"):
        payload["outcome"] = out["outcome"]
    if out.get("blocked_reason"):
        payload["blocked_reason"] = out["blocked_reason"]
    return JSONResponse(payload, headers=headers)


@router.get("/{review_id}/ask/thread")
def owned_ask_thread(review_id: str, request: Request):
    """本人对话回看（刷新/历史回看恢复；claim_* 内部字段永不下发）。"""
    from app.services.owned_ask_service import OwnedAskError

    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1":
        raise HTTPException(404, "本机账户试验未开启")
    try:
        path = _guard(request)
    except OSError as exc:
        raise HTTPException(503, "账户数据库不可用") from exc
    token = _token(request)
    # 纯读（codex 复核轮8 组2）：只读事务 + 结构校验；保守清扫只发生在
    # 受控写入路径（追问 T1/T2），GET 不动行数据
    from app.services.owned_ask_service import _thread_turns
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        try:
            actor = AccountStore._session(conn, token)
            # 有效期与详情同口径（codex 复核轮9 组2：过期合同回看 404，不漏对话）
            ttl = review_store.ttl_seconds
            cutoff = time.time() - ttl if ttl > 0 else None
            row = conn.execute(
                "SELECT data FROM reviews WHERE id=? AND owner_user_id=? "
                "AND (? IS NULL OR created_at>=?)",
                (review_id, actor["id"], cutoff, cutoff)).fetchone()
            if row is None:
                raise OwnedAskError("not_found", "审查记录不存在或已过期")
            try:
                _, turns = _thread_turns(json.loads(str(row["data"])))
            except OwnedAskError as exc:
                raise OwnedAskError("unavailable", "账户问答暂不可用") from exc
        except (AuthenticationError, AuthorizationError) as exc:
            raise _error(exc) from exc
        except OwnedAskError as exc:
            status = 404 if exc.code == "not_found" else 503
            raise HTTPException(status, str(exc)) from exc
    finally:
        conn.close()
    safe = [{k: v for k, v in turn.items() if not k.startswith("claim_")}
            for turn in turns if isinstance(turn, dict)]
    return JSONResponse({"turns": safe}, headers={"Cache-Control": "no-store"})


# ---- 修改建议（revision）账户端点（设计稿 D1-D4 + §6.5；codex 放行施工） ----

class OwnedRevisionBody(BaseModel):
    item_id: str
    draft_id: str = ""
    stance: str = ""
    request_id: str = ""


def _revision_error(exc) -> HTTPException:
    """OwnedRevisionError → HTTP 映射（str(exc)，不裸抛）。"""
    mapping = {"not_found": 404, "unauthorized": 401, "invalid": 422,
               "conflict": 409, "budget_exceeded": 409}
    return HTTPException(mapping.get(exc.code, 503), str(exc))


def _revision_gate(request: Request) -> tuple[Path, str, "AccountStore"]:
    """写语义端点公共防护链：账户开关+写级 Origin+CSRF 前置。"""
    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1":
        raise HTTPException(404, "本机账户试验未开启")
    try:
        path = _guard(request, write=True)
    except OSError as exc:
        raise HTTPException(503, "账户数据库不可用") from exc
    token = _token(request)
    _csrf_or_403(request, path, token)
    return path, token, AccountStore(path)


@router.post("/{review_id}/revision")
def owned_revision_generate(review_id: str, body: OwnedRevisionBody,
                            request: Request):
    """生成三版改写（D4 用户逐项触发；短事务①预留→事务外模型→短事务②落库）。"""
    from app.services.owned_revision import OwnedRevisionError, generate_revision
    path, token, accounts = _revision_gate(request)
    rid_request = (body.request_id or "").strip() or uuid.uuid4().hex
    try:
        result = generate_revision(accounts, token, review_id, body.item_id,
                                   rid_request, ttl=review_store.ttl_seconds)
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/{review_id}/revision")
def owned_revision_state(review_id: str, request: Request,
                         item_id: str = Query(max_length=128)):
    """聚合状态回看（刷新恢复；纯读零 AI 零扣额零 schema 变更）。"""
    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1":
        raise HTTPException(404, "本机账户试验未开启")
    try:
        path = _guard(request)
    except OSError as exc:
        raise HTTPException(503, "账户数据库不可用") from exc
    from app.services.owned_revision import OwnedRevisionError, revision_state
    token = _token(request)
    try:
        result = revision_state(AccountStore(path), token, review_id,
                                item_id, ttl=review_store.ttl_seconds)
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/{review_id}/revision/select")
def owned_revision_select(review_id: str, body: OwnedRevisionBody,
                          request: Request):
    """选定草案的具体版别（D4：选定≠分析，两个动作）。"""
    from app.services.owned_revision import OwnedRevisionError, select_draft
    path, token, accounts = _revision_gate(request)
    try:
        result = select_draft(accounts, token, review_id, body.item_id,
                              body.draft_id, body.stance,
                              ttl=review_store.ttl_seconds)
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/{review_id}/impact")
def owned_impact_analyze(review_id: str, body: OwnedRevisionBody,
                         request: Request):
    """连带影响分析（D4：先选定版别，用户再点「分析影响」；显式 POST）。"""
    from app.services.owned_revision import OwnedRevisionError, analyze_impact
    path, token, accounts = _revision_gate(request)
    rid_request = (body.request_id or "").strip() or uuid.uuid4().hex
    try:
        result = analyze_impact(accounts, token, review_id, body.item_id,
                                body.draft_id, rid_request,
                                ttl=review_store.ttl_seconds)
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
# ---- 补写（remediate）账户端点（docs/spec-owned-remediate-design-20261206.md） ----

class OwnedRemediateEditBody(BaseModel):
    clause_draft: str = Field(min_length=1, max_length=6000)
    expected_draft: str = Field(max_length=6000)


class OwnedRemediateBody(BaseModel):
    # 用户显式另起一次（上一次结果未确认时）；缺省只回看该次状态、不重发
    retry_unconfirmed: bool = False
    # 本次重试的操作编号（客户端为该次点击生成）：同一编号的重复提交只回看
    request_id: str = Field(default="", max_length=128)


class OwnedRemediateAdoptBody(BaseModel):
    # 用户看到的那一版草稿正文：与当前草稿不符（旧页面）→ 409
    expected_draft: str = Field(max_length=6000)


def _remediate_guard(request: Request) -> tuple[str, AccountStore]:
    """补写写端点公共防护链（写级 Origin + CSRF）；读端点由服务层核会话。"""
    _path, token, accounts = _revision_gate(request)
    return token, accounts


@router.post("/{review_id}/items/{item_id}/remediate")
def owned_remediate_generate(review_id: str, item_id: str, request: Request,
                             body: OwnedRemediateBody | None = None):
    """生成补充参考（负清单类目只给行动指引；其余先查「写在别处」再出草稿）。
    按检查项缓存，重复请求不重调模型；全程不改检查项档位。
    上一次调用结果未确认（超时）时重复提交只回看；另起一次须显式带
    retry_unconfirmed。"""
    from app.services.owned_remediation import generate
    from app.services.owned_revision import OwnedRevisionError
    token, accounts = _remediate_guard(request)
    try:
        result = generate(accounts, token, review_id, item_id,
                          ttl=review_store.ttl_seconds,
                          retry_unconfirmed=bool(body and body.retry_unconfirmed),
                          retry_op=(body.request_id if body else "") or "")
        # 输出走共享版同一 Schema 校验（与共享版响应契约一致）；
        # unconfirmed 是账户端专有标记（共享 Schema 之外），校验后补回
        unconfirmed = result.pop("unconfirmed", False) is True
        result = RemediateResponse(**result).model_dump()
        if unconfirmed:
            result["unconfirmed"] = True
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    except ValueError as exc:  # Schema 校验不通过：不把未校验的结果发给客户端
        raise HTTPException(503, "补充参考暂不可用") from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/{review_id}/items/{item_id}/remediate/context/{quote_index}")
def owned_remediate_context(review_id: str, item_id: str, request: Request,
                            quote_index: int):
    """已保存摘句周围的有限原文（多处命中不猜位置）；纯读。"""
    if os.getenv("ACCOUNT_LOCAL_ENABLED") != "1":
        raise HTTPException(404, "本机账户试验未开启")
    try:
        path = _guard(request)
    except OSError as exc:
        raise HTTPException(503, "账户数据库不可用") from exc
    from app.services.owned_remediation import context
    from app.services.owned_revision import OwnedRevisionError
    token = _token(request)
    try:
        result = context(AccountStore(path), token, review_id, item_id,
                         quote_index, ttl=review_store.ttl_seconds)
        result = RemediateContextResponse(**result).model_dump()
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/{review_id}/items/{item_id}/remediate/edit")
def owned_remediate_edit(review_id: str, item_id: str,
                         body: OwnedRemediateEditBody, request: Request):
    """调整示范文本：只保存用户自己改的内容，不调模型、不改档位；
    expected_draft 防并发覆盖。"""
    from app.services.owned_remediation import edit
    from app.services.owned_revision import OwnedRevisionError
    token, accounts = _remediate_guard(request)
    try:
        result = edit(accounts, token, review_id, item_id, body.clause_draft,
                      body.expected_draft, ttl=review_store.ttl_seconds)
        result = RemediateResponse(**result).model_dump()
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(503, "补充参考暂不可用") from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/{review_id}/items/{item_id}/remediate/adopt")
def owned_remediate_adopt(review_id: str, item_id: str,
                          body: OwnedRemediateAdoptBody, request: Request):
    """标记选用：只表态不核查；不改档位是铁律。
    绑定用户看到的那一版草稿（expected_draft），旧页面提交 → 409。"""
    from app.services.owned_remediation import adopt
    from app.services.owned_revision import OwnedRevisionError
    token, accounts = _remediate_guard(request)
    try:
        result = adopt(accounts, token, review_id, item_id, body.expected_draft,
                       ttl=review_store.ttl_seconds)
    except OwnedRevisionError as exc:
        raise _revision_error(exc) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
