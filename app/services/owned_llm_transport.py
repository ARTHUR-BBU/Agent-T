"""Opt-in account-bound transport; not a complete account worker or access mode."""
from __future__ import annotations

import contextvars
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from app.services.owned_llm_ledger import OwnedLLMLedger


class OwnedTransportError(RuntimeError):
    """Account-mode transport cannot safely continue."""


@dataclass(frozen=True, repr=False)
class _JobContext:
    ledger: OwnedLLMLedger
    token: str = field(repr=False)
    job_id: str = field(repr=False)
    secret: str = field(repr=False)


@dataclass(frozen=True, repr=False)
class _FlowContext:
    """后审流程（追问/修改建议/补写）的 transport 上下文（codex 旧 P1 收口）。

    这些流程的模型调用不走上传任务账本，而在调用前**已在各自账本完成
    授权预留**（ask 外发预算原子预留+call-time 会话复核；补写额度登记+
    逐次发送前核验；修订账本预留——均经独立审计）。transport 据此放行
    其直连路径，仍强制供应商/模型白名单；授权语义不弱化。"""

    flow: str
    review_id: str
    token: str = field(repr=False)


_context: contextvars.ContextVar[_JobContext | None] = contextvars.ContextVar("owned_llm_job", default=None)
_flow_context: contextvars.ContextVar[_FlowContext | None] = contextvars.ContextVar("owned_llm_flow", default=None)
_PROCESS_MODE = os.getenv("OWNED_LLM_EXECUTION", "0")
_TRUSTED_CF_ACCOUNT = os.getenv("CF_ACCOUNT_ID", "")


def enabled() -> bool:
    mode = _PROCESS_MODE
    if mode not in ("", "0", "1"):
        raise OwnedTransportError("账户模型执行配置无效")
    return mode == "1"


@contextmanager
def job_context(ledger: OwnedLLMLedger, token: str, job_id: str, secret: str):
    if not enabled() or not isinstance(ledger, OwnedLLMLedger):
        raise OwnedTransportError("账户模型执行上下文无效")
    if _flow_context.get() is not None:
        # 对称收口（审计 P3-2 反向入口）：flow 在场时挂 job 同样拒绝——
        # 分发上 flow 优先，嵌套会跳过 job 账本 begin/settle
        raise OwnedTransportError("flow 与 job 上下文不可嵌套")
    marker = _context.set(_JobContext(ledger, token, job_id, secret))
    try:
        yield
    finally:
        _context.reset(marker)


_FLOW_NAMES = frozenset({"ask", "revision", "impact", "remediate"})


@contextmanager
def flow_context(flow: str, review_id: str, token: str):
    """后审流程（追问/修改建议/补写）的模型调用上下文：仅在 OWNED_LLM_EXECUTION=1
    且流程**已完成各自账本的授权预留**后由服务层挂载（见 _FlowContext 说明）。
    非账户执行模式下挂载是无害空操作（直连路径本就生效）。
    流程名收口+嵌套拒绝（审计 P3-1/P3-2 收口）：未知流程名与 job/flow 双上下文
    同时在场一律拒绝——防未来新流程「先挂载后预留」或错名静默放行。"""
    if flow not in _FLOW_NAMES:
        raise OwnedTransportError(f"未知后审流程上下文：{flow!r}")
    if _context.get() is not None:
        raise OwnedTransportError("job 与 flow 上下文不可嵌套")
    marker = _flow_context.set(_FlowContext(flow=flow, review_id=review_id, token=token))
    try:
        yield
    finally:
        _flow_context.reset(marker)


def post_review_flow() -> _FlowContext | None:
    """chat_completion 分发用：当前是否有后审流程上下文。"""
    return _flow_context.get()


def validate_provider(url: str, model: str) -> None:
    """后审流程直连路径的供应商/模型白名单校验（与 upload 路径同一张表）。"""
    _provider(url, model, decision=False)


def _provider(url: str, model: str, *, decision: bool) -> str:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.query or parsed.fragment):
            raise ValueError
        host, path = parsed.hostname, parsed.path
        if decision:
            if (host == "api.cloudflare.com" and model == "clef-flash"
                    and re.fullmatch(r"[a-f0-9]{32}", _TRUSTED_CF_ACCOUNT)
                    and path == f"/client/v4/accounts/{_TRUSTED_CF_ACCOUNT}/ai/run/@cf/cloudflare/clef-flash"):
                return "cloudflare"
        elif host == "api.deepseek.com" and path in {"/chat/completions", "/v1/chat/completions"} and model == "deepseek-v4-flash":
            return "deepseek"
        elif host == "open.bigmodel.cn" and path in {"/api/paas/v4/chat/completions", "/api/coding/paas/v4/chat/completions"} and model in {"glm-5.2", "glm-5.3-flash"}:
            return "zhipu"
        elif host == "api.x.ai" and path == "/v1/chat/completions" and model == "grok-2-latest":
            return "xai"
    except ValueError:
        pass
    raise OwnedTransportError("账户模型请求目标或模型不受支持")


def execute(*, url: str, model: str, api_key: str, payload: dict, timeout: float,
            node: str | None, review_id: str | None, decision: bool, fallback_reasoning: bool = False):
    ctx = _context.get()
    if ctx is None or not node or not review_id:
        raise OwnedTransportError("账户模型任务缺少授权上下文")
    if not isinstance(payload, dict) or payload.get("model") != model:
        raise OwnedTransportError("账户模型请求内容与授权模型不匹配")
    provider = _provider(url, model, decision=decision)
    try:
        if ctx.ledger.jobs.authorize_outbound(ctx.token, ctx.job_id, ctx.secret) != review_id:
            raise OwnedTransportError("账户模型任务不匹配")
        call_id = ctx.ledger.begin(ctx.token, ctx.job_id, ctx.secret, node=node, provider=provider, model=model)
    except OwnedTransportError:
        raise
    except Exception as exc:
        raise OwnedTransportError("账户模型任务授权或记账失败") from exc
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            response = client.post(url, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, json=payload)
            if response.status_code >= 300:
                raise OwnedTransportError("账户模型请求失败")
            data = response.json()
            if not isinstance(data, dict):
                raise OwnedTransportError("账户模型返回格式无效")
            if decision:
                value = decision_text(data)
            else:
                choices = data.get("choices")
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict) or not isinstance(choices[0].get("message"), dict):
                    raise OwnedTransportError("账户模型返回格式无效")
                message = choices[0]["message"]
                value = message.get("content")
                if value is None or value == "":
                    value = message.get("reasoning_content") if fallback_reasoning else ""
                if value is None:
                    value = ""
                if not isinstance(value, str):
                    raise OwnedTransportError("账户模型返回格式无效")
                value = value.strip()
                if not value:
                    raise OwnedTransportError("账户模型返回为空")
        usage = data.get("usage") or (data.get("result") or {}).get("usage") or {}
        if not isinstance(usage, dict):
            raise OwnedTransportError("账户模型返回格式无效")
        input_tokens = usage.get("input_tokens" if decision else "prompt_tokens")
        output_tokens = usage.get("output_tokens" if decision else "completion_tokens")
        ctx.ledger.settle(ctx.token, ctx.job_id, ctx.secret, call_id, outcome="success",
                          input_tokens=input_tokens, output_tokens=output_tokens)
        return call_id, value
    except Exception as exc:
        try:
            ctx.ledger.settle(ctx.token, ctx.job_id, ctx.secret, call_id,
                              outcome="timeout" if isinstance(exc, httpx.TimeoutException) else "provider_error")
        except Exception:
            pass  # A revoked/expired job leaves pending; reconcile reports unknown.
        raise OwnedTransportError("账户模型请求未完成") from exc


def decision_text(data: dict) -> str:
    result = data.get("result") or {}
    if not isinstance(result, dict):
        raise OwnedTransportError("账户模型返回格式无效")
    answers = data.get("answers") or result.get("answers")
    if (not isinstance(answers, dict) or "category" not in answers or not isinstance(answers["category"], dict)
            or not answers["category"]):
        raise OwnedTransportError("账户模型返回格式无效")
    return json.dumps(answers.get("category", {}), ensure_ascii=False)


def settle_decision(call_id: str, outcome: str, raw_output: str | None) -> bool:
    ctx = _context.get()
    if ctx is None or outcome not in ("success", "parse_failed") or (outcome == "success" and raw_output is None):
        raise OwnedTransportError("账户模型业务结算无效")
    try:
        ctx.ledger.settle_business(ctx.token, ctx.job_id, ctx.secret, call_id, outcome=outcome)
    except Exception as exc:
        raise OwnedTransportError("账户模型业务结算失败") from exc
    return True
