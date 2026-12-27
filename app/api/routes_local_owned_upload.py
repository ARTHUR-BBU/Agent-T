"""Opt-in local account upload experiment; not a production access mode."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from app.api.routes_local_accounts import _csrf, _error, _guard
from app.services import owned_llm_transport, rate_limit, stance, store as store_module
from app.services.account_store import AccountStore, AuthenticationError, AuthorizationError, _token_digest
from app.services.owned_llm_ledger import OwnedLLMLedger
from app.services.owned_review_jobs import OwnedReviewJobs
from app.services.owned_review_precheck import confirm_account_intake, prepare_account_intake
from app.services.owned_review_store import OwnedReviewStore
from app.services.owned_review_worker import OwnedReviewWorker
from app.services.rule_execution_trial import read_trial_versions
from app.services.user_requirements import normalize_user_requirements
from app.services.store import ReviewStore

router = APIRouter(prefix="/local-accounts/contracts")
logger = logging.getLogger(__name__)
_SLOTS = threading.BoundedSemaphore(4)
_LOCK = threading.Lock()
_PENDING: dict[str, tuple[float, str, str, str, str, str, str]] = {}
_PENDING_BUSY: set[str] = set()
_MAX_PENDING = 64
_TTL = 300
_SUFFIXES = {".txt", ".md", ".text", ".pdf", ".docx", ".doc"}
_USER_LIMITER = rate_limit.SlidingWindowLimiter("RATE_LIMIT_UPLOAD_PER_MINUTE", 10)


def _prune(now: float) -> None:
    for key, value in list(_PENDING.items()):
        if value[0] <= now and key not in _PENDING_BUSY:
            del _PENDING[key]


def _issue(token: str, job: str, secret: str, rid: str, filename: str, kind: str) -> str:
    ticket = secrets.token_urlsafe(32)
    key = hashlib.sha256(ticket.encode("ascii")).hexdigest()
    with _LOCK:
        now = time.monotonic()
        _prune(now)
        if len(_PENDING) >= _MAX_PENDING:
            raise RuntimeError("等待确认的任务过多，请稍后重试")
        _PENDING[key] = (now + _TTL, _token_digest(token), job, secret, rid, filename, kind)
    return ticket


def _confirm(jobs: OwnedReviewJobs, token: str, ticket: str, *, raw: bytes, filename: str,
             kind: str, category: str) -> tuple[str, str, str, str]:
    if not isinstance(ticket, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
        raise AuthorizationError("确认已失效，请重新提交")
    key = hashlib.sha256(ticket.encode("ascii")).hexdigest()
    with _LOCK:
        _prune(time.monotonic())
        pending = _PENDING.get(key)
        if (not pending or key in _PENDING_BUSY or not hmac.compare_digest(pending[1], _token_digest(token))
                or pending[5] != filename or pending[6] != kind):
            raise AuthorizationError("确认已失效，请重新提交")
        _PENDING_BUSY.add(key)
        _, _, job, secret, rid, _, _ = pending
    try:
        selected_stance = confirm_account_intake(jobs, token, job, secret, raw=raw, input_kind=kind, category=category)
        with _LOCK:
            _PENDING.pop(key, None)
        return job, secret, rid, selected_stance
    finally:
        with _LOCK:
            _PENDING_BUSY.discard(key)


def _authenticate(request: Request) -> tuple[AccountStore, str, Path, str]:
    path = _guard(request, write=True)
    if not path.is_file():
        raise HTTPException(503, "账户数据库不可用")
    accounts = AccountStore(path)
    token = _csrf(accounts, request)
    actor = accounts.authenticate(token)
    return accounts, token, path, actor["id"]


def _services(accounts: AccountStore, path: Path) -> tuple[OwnedReviewJobs, OwnedLLMLedger, OwnedReviewWorker]:
    jobs = OwnedReviewJobs(OwnedReviewStore(accounts, ReviewStore(str(path))))
    ledger = OwnedLLMLedger(jobs)
    return jobs, ledger, OwnedReviewWorker(jobs, ledger)


async def _input(request: Request) -> tuple[bytes, str, str, str, str, str, str]:
    try:
        async with request.form(max_files=1, max_fields=8, max_part_size=1024 * 1024) as form:
            entries = list(form.multi_items())
            keys = [key for key, _ in entries]
            if len(keys) != len(set(keys)) or set(keys) - {"file", "pasted_text", "category", "stance",
                                                           "confirmation_token", "user_requirements"}:
                raise HTTPException(422, "上传字段无效")
            file, text = form.get("file"), form.get("pasted_text", "")
            category, selected_stance, ticket = form.get("category", ""), form.get("stance", ""), form.get("confirmation_token", "")
            user_requirements = form.get("user_requirements", "")
            if (not isinstance(text, str) or not isinstance(category, str)
                    or not isinstance(selected_stance, str) or not isinstance(ticket, str)
                    or not isinstance(user_requirements, str)):
                raise HTTPException(422, "上传字段无效")
            if not re.fullmatch(r"[a-z0-9_]{1,64}", category) or len(selected_stance) > 64 or len(ticket) > 128:
                raise HTTPException(422, "合同类型或确认信息无效")
            if file is not None and not isinstance(file, UploadFile):
                raise HTTPException(422, "上传文件无效")
            # 显式窄化：multipart 字段在 starlette 类型里是 UploadFile|str|None，
            # 上面的 isinstance 门之后才能当 str/UploadFile 用（pyright 0 错基线）
            upload = file if isinstance(file, UploadFile) else None
            text = text if isinstance(text, str) else ""
            has_file = upload is not None and bool(upload.filename)
            if has_file == bool(text.strip()):
                raise HTTPException(400, "请上传文件或粘贴合同文本，二者只能选择一项")
            # 分支条件保持与 has_file 同口径（audit 复核 1a8efbb：`upload is not
            # None` 会把「file 字段在但 filename 为空 + 有粘贴文本」从纯文本
            # 路径错改到文件路径 400——filename 真值才是文件路径的判据）
            if upload is not None and upload.filename:
                filename = (upload.filename or "").replace("\\", "/").split("/")[-1]
                if (not filename or len(filename) > 255 or any(ord(c) < 32 for c in filename)
                        or Path(filename).suffix.lower() not in _SUFFIXES):
                    raise HTTPException(400, "不支持的文件类型或文件名")
                chunks, total = [], 0
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 10 * 1024 * 1024:
                        raise HTTPException(413, "文件超过 10MB 上限")
                    chunks.append(chunk)
                raw, kind = b"".join(chunks), "file"
            else:
                text = text.strip()
                if len(text) > 200_000:
                    raise HTTPException(413, "超出 20 万字符上限")
                raw, filename, kind = text.encode("utf-8"), "粘贴合同.txt", "pasted_text"
            if not raw:
                raise HTTPException(400, "合同内容为空")
            # 卡 A 第二批（用户补充要求入口，账户模式接线）：长度硬校验前置
            # （超限 422 带明确原因，不静默截断）；「无」类归一为零注入形态。
            # 持久化口径与共享模式一致：落卷宗原文（trim 后），归一化由提示词
            # 层（run_model_review）再做一次——同一字符串两处归一幂等。
            try:
                normalize_user_requirements(user_requirements)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            return raw, filename, kind, category, selected_stance, ticket, user_requirements.strip()
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, "上传内容无效") from exc


def _fail(jobs: OwnedReviewJobs, token: str, job: str, secret: str) -> None:
    try:
        jobs.commit(token, job, secret, result={"error": "审查任务未完成，请重新提交"}, failed=True)
    except Exception:
        pass  # Revoked or expired jobs are handled by the explicit reaper.


def _start(runner: OwnedReviewWorker, jobs: OwnedReviewJobs, token: str, job: str, secret: str,
           raw: bytes, selected_stance: str) -> None:
    def run() -> None:
        try:
            runner.run(token, job, secret, raw=raw, declared_stance=selected_stance)
        except Exception as exc:
            _fail(jobs, token, job, secret)
            # 失败消息必须可见（2026-12-19 冒烟实证：只打类型名时
            # OwnedTransportError 的具体原因全丢，排障只能靠猜）
            logger.error("账户审查任务失败：%s: %s", type(exc).__name__, exc)
        finally:
            _SLOTS.release()

    threading.Thread(target=run, daemon=True).start()


class _RequestAbandoned(Exception):
    pass


def _workflow(accounts: AccountStore, token: str, path: Path, payload: tuple[bytes, str, str, str, str, str, str],
              cancelled: threading.Event, *, user_requirements_carryover: bool = False) -> dict:
    raw, filename, kind, category, selected_stance, ticket, user_requirements = payload
    transferred = False
    job = secret = None
    jobs = None
    try:
        if cancelled.is_set():
            raise _RequestAbandoned()
        jobs, ledger, runner = _services(accounts, path)
        if cancelled.is_set():
            raise _RequestAbandoned()
        if ticket:
            if selected_stance:
                raise HTTPException(422, "确认时立场由服务器根据原选择确定")
            # 卡 A 第二批：确认分支不重收 user_requirements——补充要求在首次
            # 请求建任务时已绑定卷宗（jobs.create 落库），确认=同一卷宗继续，
            # 重收第二次值会给「改基准」留口子；此处重发的字段直接忽略。
            job, secret, rid, selected_stance = _confirm(jobs, token, ticket, raw=raw, filename=filename,
                                                         kind=kind, category=category)
        else:
            versions = read_trial_versions(path)
            selected = versions.get(category)
            if selected is None or selected.snapshot.configuration().get("hidden"):
                raise HTTPException(422, "合同类型不可用")
            if not selected_stance or not stance.is_allowed(category, selected_stance, configuration=selected.snapshot.configuration()):
                raise HTTPException(422, "合同立场无效")
            if cancelled.is_set():
                raise _RequestAbandoned()
            rid, job, secret = jobs.create(token, filename=filename, category=category, raw=raw,
                                           declared_stance=selected_stance, input_kind=kind, require_precheck=True,
                                           user_requirements=user_requirements,
                                           user_requirements_carryover=user_requirements_carryover)
            if cancelled.is_set():
                raise _RequestAbandoned()
            intake = prepare_account_intake(jobs, ledger, token, job, secret, raw=raw, declared_stance=selected_stance)
            if cancelled.is_set():
                raise _RequestAbandoned()
            if intake.action == "confirm":
                confirmation = _issue(token, job, secret, rid, filename, kind)
                return {"status": "category_confirm", "review_id": rid, "suggested_category": intake.suggested_category,
                        "summary": intake.summary, "confirmation_token": confirmation,
                        "precheck_performed": intake.precheck_performed, "precheck_skip_reason": intake.precheck_skip_reason}
        if cancelled.is_set():
            raise _RequestAbandoned()
        _start(runner, jobs, token, job, secret, raw, selected_stance)
        transferred = True
        return {"status": "uploaded", "review_id": rid}
    except _RequestAbandoned:
        if jobs is not None and job and secret:
            _fail(jobs, token, job, secret)
        return {"status": "cancelled"}
    except HTTPException:
        if jobs is not None and job and secret:
            _fail(jobs, token, job, secret)
        raise
    except (AuthenticationError, AuthorizationError, ValueError) as exc:
        if jobs is not None and job and secret:
            _fail(jobs, token, job, secret)
        raise _error(exc) from exc
    except Exception as exc:
        if jobs is not None and job and secret:
            _fail(jobs, token, job, secret)
        logger.error("账户上传试验失败：%s: %s", type(exc).__name__, exc)
        raise HTTPException(503, "账户上传暂不可用，请重新提交") from exc
    finally:
        if not transferred:
            _SLOTS.release()


@router.post("/upload")
async def upload_owned_contract(request: Request):
    if (not owned_llm_transport.enabled() or store_module._ACCOUNT_MODE != "1"
            or os.getenv("CONTRACT_ACCOUNT_UPLOAD_TRIAL") != "1"
            or os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") != "1"
            or os.getenv("RULE_EXECUTION_DB_TRIAL") != "1"):
        raise HTTPException(404, "账户上传试验未开启")
    try:
        accounts, token, path, actor_id = await run_in_threadpool(_authenticate, request)
    except (AuthenticationError, AuthorizationError, ValueError) as exc:
        raise _error(exc) from exc
    await rate_limit.upload_rate_limit(request)
    if _USER_LIMITER.limit() > 0 and not _USER_LIMITER.allow(actor_id):
        raise HTTPException(429, "上传过于频繁，请稍后重试", headers={"Retry-After": "60"})
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "当前审查排队已满，请稍后重试")
    transferred = False
    try:
        payload = await _input(request)
        cancelled = threading.Event()
        task = asyncio.create_task(run_in_threadpool(_workflow, accounts, token, path, payload, cancelled))
        transferred = True
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled.set()
            task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
            raise
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    finally:
        if not transferred:
            _SLOTS.release()


@router.post("/{review_id}/rereview")
async def rereview_owned_contract(review_id: str, request: Request):
    """重新审查（老板反馈 2026-12-19 列表管理）：复用原合同全文+品类+立场，
    走与上传完全相同的管线（预审/预算/排队/白名单）。仅已完成记录可重审
    （失败记录未存正文）。响应结构与 /upload 一致（含类型确认分支）。"""
    if (not owned_llm_transport.enabled() or store_module._ACCOUNT_MODE != "1"
            or os.getenv("CONTRACT_ACCOUNT_UPLOAD_TRIAL") != "1"
            or os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") != "1"
            or os.getenv("RULE_EXECUTION_DB_TRIAL") != "1"):
        raise HTTPException(404, "账户上传试验未开启")
    try:
        accounts, token, path, actor_id = await run_in_threadpool(_authenticate, request)
    except (AuthenticationError, AuthorizationError, ValueError) as exc:
        raise _error(exc) from exc
    await rate_limit.upload_rate_limit(request)
    if _USER_LIMITER.limit() > 0 and not _USER_LIMITER.allow(actor_id):
        raise HTTPException(429, "上传过于频繁，请稍后重试", headers={"Retry-After": "60"})
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "当前审查排队已满，请稍后重试")
    # 槽位所有权（codex P1）：进入 _workflow 之后释放权移交——其 finally 在
    # 全部失败/确认路径自释放，uploaded 路径由后台 runner 线程收尾释放
    # （_start）。本端点此后再释放即双释放（BoundedSemaphore 二次 release
    # 直接 ValueError→500）。仅 _workflow 尚未接手的早退校验（404/422）由
    # 本端点负责释放（workflow_started 守卫）。
    workflow_started = False
    try:
        original = OwnedReviewStore(accounts, ReviewStore(str(path))).get(token, review_id)
        if original is None:
            raise HTTPException(404, "审查记录不存在")
        if original.get("status") != "done" or not (original.get("text") or "").strip():
            raise HTTPException(422, "仅已完成的审查支持重新审查")
        # 类型确认闭环：首查不带票用原品类；intake 建议换类时前端带确认票+
        # 选择的品类重查（与 /upload 的 confirm 分支同机制）
        ticket = (request.query_params.get("confirmation_token") or "").strip()
        if len(ticket) > 128:
            raise HTTPException(422, "确认信息无效")
        chosen = (request.query_params.get("category") or "").strip()
        if ticket and not re.fullmatch(r"[a-z0-9_]{1,64}", chosen):
            raise HTTPException(422, "确认信息无效")
        category = chosen if (ticket and chosen) else str(original.get("category") or "")
        # codex P2 两处口径对齐 _workflow：
        # ① 确认票分支立场必须为空（服务器按原选择自定，非空即 422）；
        # ② 原文件可能是 PDF/DOCX——raw 已是提取好的 UTF-8 纯文本，文件名
        #    必须改缀 .txt，否则 extract_text 按原扩展名走二进制解析器二次
        #    「提取」纯文本（产出乱码/失败）。
        stem = Path(str(original.get("filename") or "重新审查")).stem.strip() or "重新审查"
        rereview_name = stem[:100] + ".txt"
        # 卡 A 第二批（口径已裁决）：重审**沿用原补充要求**——补充要求绑定
        # 这份合同卷宗，重审=同一卷宗再判，意图不变；静默清空会改变审查基准。
        # 原文从原卷宗读出、随新任务落库（user_requirements_carryover=True），
        # 详情与导出报告可见「本次重审沿用的补充要求原文」。
        carried_requirements = str(original.get("user_requirements") or "")
        payload = (original["text"].encode("utf-8"),
                   rereview_name,
                   "pasted_text",
                   category,
                   "" if ticket else str(original.get("input_stance") or "neutral"),
                   ticket,
                   carried_requirements)
        workflow_started = True
        result = await run_in_threadpool(_workflow, accounts, token, path, payload, threading.Event(),
                                         user_requirements_carryover=True)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except (AuthenticationError, AuthorizationError, ValueError) as exc:
        raise _error(exc) from exc
    finally:
        if not workflow_started:
            _SLOTS.release()
