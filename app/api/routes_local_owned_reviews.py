"""Read-only, isolated account-owned review experiment; not application-wide auth."""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from app.api.routes_local_accounts import _error, _guard, _token
from app.services.account_store import AccountStore, AuthenticationError, AuthorizationError, _token_digest
from app.services.store import store as review_store

router = APIRouter(prefix="/local-accounts/contracts")
logger = logging.getLogger(__name__)
_DETAIL_FIELDS = ("filename", "category", "category_label", "status", "stage", "stance", "items",
                  "scorecard", "text_preview", "rule_provenance", "completion")
_PRECHECK_REASONS = frozenset({"disabled", "no_llm_key", "llm_error", "parse_failed", "budget_exceeded", "busy", "category_confirmation"})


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


def _read(request: Request, *, review_id: str | None = None, limit: int = 50):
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
                rows = conn.execute("SELECT id,created_at,data FROM reviews WHERE owner_user_id=? "
                                    "AND (? IS NULL OR created_at>=?) ORDER BY created_at DESC,id DESC LIMIT ?",
                                    (actor["id"], cutoff, cutoff, limit)).fetchall()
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
            return {"id": row["id"], **{key: data.get(key) for key in _DETAIL_FIELDS},
                    "precheck": _precheck_view(data), "scope": "isolated_read_trial"}
    except (AuthenticationError, AuthorizationError) as exc:
        raise _error(exc) from exc
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(503, "账户合同试验暂不可用") from exc


@router.get("")
def list_owned_reviews(request: Request, limit: int = Query(default=50, ge=1, le=50)):
    return JSONResponse(_read(request, limit=limit), headers={"Cache-Control": "no-store"})


@router.get("/{review_id}")
def get_owned_review(review_id: str, request: Request):
    return JSONResponse(_read(request, review_id=review_id), headers={"Cache-Control": "no-store"})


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


def _load_owned_row_text(request: Request,
                         review_id: str) -> tuple[str, dict[str, str]]:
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
        return data_text, statuses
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
        data_text, finding_statuses = _load_owned_row_text(request, review_id)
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
        _rems = data.get("remediations") or {}
        view["remediation_records"] = [
            {"item_id": iid,
             "item_name": next((it.get("name") or "" for it in (data.get("items") or [])
                                if isinstance(it, dict) and it.get("id") == iid), ""),
             **(r if isinstance(r, dict) else {})}
            for iid, r in (_rems.items() if isinstance(_rems, dict) else [])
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
            "。账户模式试验暂不含修订历史章节。"
        )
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
        final_text, final_statuses = _load_owned_row_text(request, review_id)
        if final_text != data_text or final_statuses != finding_statuses:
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
