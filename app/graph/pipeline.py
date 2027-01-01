"""LangGraph library pipeline: parse → checklist → merged model pass → 质量层。

M3.5: model pass = scorecard + targeted blind-spot (model_review)。
阶段 1.2 起调用结构分两档：短合同单次合并调用；长合同 map-reduce 分段
阅读（详见 model_review 模块 docstring）。阶段 2.1 追加第 4 节点 quality
（AI 质量分析：三维度参考观察，铁律 5——不计分、不改档位）。
Uses langgraph as a library only — not LangGraph Platform.
"""
from __future__ import annotations

from app.services.owned_llm_transport import OwnedTransportError

import logging
from typing import Any, Callable, TypedDict, cast

from langgraph.graph import END, StateGraph

from app.prompts import objection as objection_prompts
from app.prompts import quality as quality_prompts
from app.services.llm_call_log import record_node
from app.services import scorecard_prompts
from app.services.reason_codes import Reason
from app.services import quality as quality_service
from app.services import fact_inventory as fact_inventory_service
from app.services import model_judgment as judgment_service
from app.services import stance as stance_service
from app.services import objection as objection_service
from app.services import objection_recheck
from app.services.blind_spot import annotate_rule_items
from app.services.checklist import run_checklist
from app.services.clause_index import build_clause_index, map_items_to_clauses
from app.services.evidence import attach_evidence_to_item, document_version_for
from app.services import facts as facts_service
from app.services import verify as verify_service
from app.services.extract import ExtractionError, extract_text
from app.services.model_review import run_model_review
from app.services.rule_snapshot import RuleSnapshot, capture_rule_snapshot


class ReviewState(TypedDict, total=False):
    review_id: str  # 宪法 P0-D1：LLM 调用账本的关联键
    filename: str
    raw_bytes: bytes
    category: str
    # A4：用户声明立场（仅透传 quality/ask 解释；不进 checklist）
    stance: str
    text: str
    items: list[dict[str, Any]]
    policies: list[str]
    category_label: str
    error: str
    scorecard: dict[str, Any]
    blind_candidates: list[dict[str, Any]]
    blind_skipped_messages: list[str]
    blind_skipped_reason: str
    blind_enabled: bool
    # P2-1 条款间一致性扫描发现（纯规则观察素材，codex P1 整改：必须过
    # 管线状态面到终局结果，否则报告章节永远空）
    consistency_findings: list[dict[str, Any]]
    # 阶段 2.1 质量层：quality_service.run_quality 产物（QualityInfo 形状 dict）
    quality: dict[str, Any]
    # 阶段 3.1 异议层：objection_service.run_objections 产物（ObjectionInfo 形状 dict）
    objections: dict[str, Any]
    # 阶段 0.5：单次审查 LLM 预算对象（llm_budget.ReviewBudget | None），
    # 由 upload 请求创建、贯穿预审与审查线程；放 state 仅为透传给 model_review
    budget: Any
    # P1-5 品类存疑警示：预审 suspect/summary 裁剪形态 {"suspect": bool, "summary": str}，
    # 由调用方从 precheck_record 注入，node_quality/node_objection 透传到提示词警示行
    precheck_hint: dict[str, Any] | None
    # 卡 A（战略令开发件 A）：用户补充要求——codex P1（2026-12-27）：必须在
    # State schema 声明，否则 LangGraph 静默丢弃未声明键，node_model_review
    # 恒读空 fallback（worker 落库与 Word 展示正常=失效被掩盖）
    user_requirements: str
    # 卡 B 层 2-S1（战略令第九节）：层 1 规则事实清单（fact_inventory.
    # build_fact_inventory 产物）——#234 P1 判例同款：必须在 State schema
    # 显式声明，否则 LangGraph 静默丢弃未声明键。开关 FACT_INVENTORY_
    # ENABLED 默认关=本键恒缺省（零行为变化）；唯一消费方是 S2 判定调用
    # （禁进现有评分提示词——盲评基线零改动）
    fact_inventory: dict[str, Any]
    # 卡 B 层 2-S2（战略令第九节）：模型判定（model_judgment.run_model_
    # judgment 产物，Schema v0.16）——#234 判例同款：必须显式声明，否则
    # LangGraph 静默丢弃未声明键。开关 MODEL_JUDGMENT_ENABLED 默认关=
    # 本键恒缺省（零行为变化，生产不置位）；层 2 视图切换前不对用户展示
    # （硬约束 11，只用于盲评与内部对照），唯一后续消费方是 S3 切换
    model_judgment: dict[str, Any]
    # 阶段 1.1：条款索引（clause_index.build_clause_index 产物），由 node_parse
    # 基于入库同款全文构建，坐标锚定该 text；纯展示增强，error 路径不产出
    clause_index: Any
    # 阶段 0.2 补课：stage 进度回调（Callable[[str], None] | None），由 routes
    # worker 注入（写 store.stage），pipeline 自身不感知持久化
    on_stage: Any
    # 架构 batch3 / A5：阶段性结果回调（completion, partial_fields）
    # completion ∈ rules_complete | ai_partial | quality_complete | fully_complete
    on_partial: Any
    # 上传预审已解析的全文：复用一次解析产物，避免 silent double-parse
    parsed_text: str
    document_version: str
    completion: str
    rule_snapshot: RuleSnapshot
    rule_pack: dict[str, str]
    # A6 有界主动核验状态
    verify: dict[str, Any]


def _emit_stage(state: ReviewState, stage: str) -> None:
    """向 worker 回调上报进度；回调异常绝不影响审查主流程。"""
    cb = state.get("on_stage")
    if not cb:
        return
    try:
        cb(stage)
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("on_stage callback failed for stage=%s", stage, exc_info=True)


def _emit_partial(state: ReviewState, completion: str, **fields: Any) -> None:
    """阶段结果落盘（A5）：规则完成 / AI 部分完成 / 全部完成。异常不影响主流程。"""
    cb = state.get("on_partial")
    if not cb:
        return
    try:
        cb(completion, fields)
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning(
            "on_partial callback failed for completion=%s", completion, exc_info=True
        )


def node_parse(state: ReviewState) -> ReviewState:
    # scanning 从解析入口起算：大 PDF 的 Docling 提取可达数十秒，算进「规则扫描」
    # 才不会让等待页卡在上一段（triage 在 routes 的预审阶段已是完成态）
    _emit_stage(state, "scanning")
    # A5：优先复用上传预审已解析全文，避免二次解析浪费
    reused = (state.get("parsed_text") or "").strip()
    try:
        if reused:
            text = reused
        else:
            text = extract_text(state.get("filename") or "", state.get("raw_bytes") or b"")
        doc_ver = document_version_for(text)
        return cast(ReviewState, {
            "text": text,
            "error": "",
            "clause_index": build_clause_index(text),
            "document_version": doc_ver,
        })
    except ExtractionError as exc:
        return {"text": "", "error": str(exc)}
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Unhandled extraction failure")
        return {"text": "", "error": "文档解析失败，请重新上传或转换格式后再试"}


def node_checklist(state: ReviewState) -> ReviewState:
    if state.get("error"):
        return {}
    text = state.get("text") or ""
    snapshot = state.get("rule_snapshot")
    result = run_checklist(text, state.get("category") or "procurement",
                           configuration=snapshot.configuration() if snapshot else None)
    items = annotate_rule_items(result["items"])
    _semantic_gate_llm_pass(items, text, result)
    clause_index = state.get("clause_index") or {}
    if clause_index:
        map_items_to_clauses(items, clause_index, text)
    doc_ver = state.get("document_version") or document_version_for(text)
    # A1：规则命中挂统一证据引用（不改 status——Design B）
    for it in items:
        attach_evidence_to_item(
            it, text=text, parse_source="rules",
            document_version=doc_ver, clause_index=clause_index,
        )
    out = {
        "items": items,
        "policies": result.get("policies") or [],
        "category_label": result.get("category_label") or "",
        "category": result.get("category") or state.get("category") or "procurement",
        "document_version": doc_ver,
        "completion": "rules_complete",
    }
    # 卡 B 层 2-S1：层 1 事实清单接线（开关默认关=不生成不落状态零行为变化）。
    # 只写流程状态，不进现有评分提示词（现行公式路径是盲评基线零改动）；
    # 唯一消费方是 S2 判定调用。清单故障软降级：不影响规则主链产物。
    if fact_inventory_service.is_fact_inventory_enabled() and snapshot is not None:
        try:
            out["fact_inventory"] = fact_inventory_service.build_fact_inventory(
                text, items, snapshot.configuration())
        except Exception:  # noqa: BLE001 — 清单失败不吞规则结果（先建后删）
            logging.getLogger(__name__).exception("Fact inventory failed; keeping rule items")
    # A5：规则完成即落盘，前端可显示「规则已出、AI 未完成」
    _emit_partial(
        state,
        "rules_complete",
        items=items,
        policies=out["policies"],
        category=out["category"],
        category_label=out["category_label"],
        text=text,
        clause_index=clause_index,
        document_version=doc_ver,
        rule_pack=state.get("rule_pack"),
        text_preview=text[:500],
        **({"fact_inventory": out["fact_inventory"]} if "fact_inventory" in out else {}),
    )
    return cast(ReviewState, out)


def _scan_consistency(state: ReviewState) -> list[dict[str, Any]]:
    """P2-1 一致性扫描兜底（codex P1 整改）：run_model_review 未走到时
    （解析失败/模型异常路径）节点自身补扫——纯规则零 LLM，文本在就能扫。"""
    try:
        from app.services.consistency_scan import scan_clauses
        return scan_clauses(state.get("text") or "")
    except Exception:  # noqa: BLE001 — 扫描故障不吞主流程
        return []


def node_model_judgment(state: ReviewState) -> ReviewState:
    """卡 B 层 2-S2：模型判定节点（战略令第九节——档位/分数/总评由模型定）。

    铁律：只新增 model_judgment 键，**不写回 items/scorecard 任何键**（老钱
    P8 条件②：映射严格视图层——引擎结果、金标断言、分数路径零改动；若层 2
    视图结论回流影响档位或分数，必须重新过老钱目签认）。开关默认关=本节点
    直通零行为变化；层 1 清单缺席（S1 开关未开/构建失败）=无判定对象，同样
    直通。判定内部失败走自家降级链（rule_fallback），绝不影响现行评分主链。"""
    if state.get("error") or not judgment_service.is_model_judgment_enabled():
        return {}
    inventory = state.get("fact_inventory")
    if not isinstance(inventory, dict) or not (inventory.get("entries") or []):
        return {}
    snapshot = state.get("rule_snapshot")
    try:
        # LLM 调用账本关联（宪法 P0-D1 同款）+费用闸节点键（llm_client 按
        # llm_call_log.current_node() 取 model_judgment 的输出上限）
        from app.services.llm_call_log import record_node
        from app.prompts import model_judgment as judgment_prompts
        with record_node("model_judgment", state.get("review_id"),
                         prompt_version=judgment_prompts.PROMPT_VERSION):
            out = judgment_service.run_model_judgment(
                text=state.get("text") or "",
                fact_inventory=inventory,
                items=state.get("items") or [],
                category=state.get("category") or "procurement",
                configuration=snapshot.configuration() if snapshot else None,
                stance=state.get("stance") or "neutral",
                rule_version_hash=getattr(snapshot, "content_version", "") or "",
                user_requirements=state.get("user_requirements") or "",
                budget=state.get("budget"),
                review_id=state.get("review_id"),
            )
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001 — 判定缺席不吞规则主链产物（先建后删）
        logging.getLogger(__name__).exception("Model judgment failed; skipping key")
        return {}
    if out is None:
        return {}
    return cast(ReviewState, {"model_judgment": out})


def node_model_review(state: ReviewState) -> ReviewState:
    """Merged model pass: scorecard + targeted blind candidates.

    Additive only — never mutates rule item statuses; score is advisory.
    """
    snapshot = state.get("rule_snapshot")
    _emit_stage(state, "scoring")
    if state.get("error"):
        return cast(ReviewState, {
            # 解析已失败，与「有规则结果才出分」的 no_rule_results 门禁区分开（肉饼审查 P3-4）
            "scorecard": {"available": False, "reason": Reason.ERROR.value},
            "blind_candidates": [],
            "blind_skipped_messages": [],
            "blind_skipped_reason": None,
            "blind_enabled": False,
            "consistency_findings": _scan_consistency(state),
        })
    out: dict[str, Any] | None = None
    try:
        with record_node("model_review", state.get("review_id"),
                             prompt_version=scorecard_prompts.PROMPT_VERSION):
            out = run_model_review(
                text=state.get("text") or "",
                items=state.get("items") or [],
                policies=state.get("policies") or [],
                category=state.get("category") or "procurement",
                clause_index=state.get("clause_index"),
                budget=state.get("budget"),
                rule_config=snapshot.configuration() if snapshot else None,
                user_requirements=state.get("user_requirements") or "",
            )
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001 — F03：模型坏输出不得抹掉已完成规则结果
        logging.getLogger(__name__).exception("Model review failed; keeping rule items")
        return {
            "scorecard": {"available": False, "reason": Reason.INCOMPLETE_MODEL_OUTPUT.value},
            "blind_candidates": [],
            "blind_skipped_messages": [],
            "blind_skipped_reason": Reason.INCOMPLETE_MODEL_OUTPUT.value,
            "blind_enabled": False,
            "consistency_findings": ((out or {}).get("consistency_findings")
                                     or _scan_consistency(state)),
        }
    candidates = (out or {}).get("blind_candidates") or []
    # 补盲候选同样标注条款归属（它们正是「中段条款被点名」的主要载体）
    clause_index = state.get("clause_index") or {}
    if candidates and clause_index:
        map_items_to_clauses(candidates, clause_index, state.get("text") or "")
    # A1：补盲候选挂证据引用（status 仍为候选需确认，不碰规则档位）
    text = state.get("text") or ""
    doc_ver = state.get("document_version") or document_version_for(text)
    for cand in candidates:
        attach_evidence_to_item(
            cand, text=text, parse_source="blind",
            document_version=doc_ver, clause_index=clause_index,
        )
    payload = {
        "scorecard": out.get("scorecard") or {},
        "blind_candidates": candidates,
        "blind_skipped_messages": out.get("blind_skipped_messages") or [],
        "blind_skipped_reason": out.get("blind_skipped_reason"),
        "blind_enabled": bool(out.get("blind_enabled")),
        "consistency_findings": out.get("consistency_findings") or [],
        "completion": "ai_partial",
    }
    _emit_partial(
        state,
        "ai_partial",
        items=state.get("items") or [],
        scorecard=payload["scorecard"],
        blind_candidates=candidates,
        blind_skipped_messages=payload["blind_skipped_messages"],
        blind_skipped_reason=payload["blind_skipped_reason"],
        blind_enabled=payload["blind_enabled"]
    )
    return cast(ReviewState, payload)


def node_quality(state: ReviewState) -> ReviewState:
    """阶段 2.1 质量层：三维度参考观察。

    铁律 5：输出只进 quality 键，不计分、不改档位；任何失败软降级
    （QualityInfo.available=False），绝不影响既有链路。
    """
    if state.get("error") or not (state.get("text") or "").strip():
        # 解析已失败：quality 走 error 短路，语义不掩盖上游错误
        return {"quality": quality_service.outcome_unavailable(Reason.ERROR.value)}
    # 只在真要跑时点亮 analyzing 段位——关闭态不让等待页闪过一段
    if quality_service.is_quality_enabled():
        _emit_stage(state, "analyzing")
    snapshot = state.get("rule_snapshot")   # total=False 键用 .get（pyright 禁 [] 直取非必键）
    try:
        with record_node("quality", state.get("review_id"),
                             prompt_version=quality_prompts.PROMPT_VERSION):
            out = quality_service.run_quality(
                text=state.get("text") or "",
                items=state.get("items") or [],
                policies=state.get("policies") or [],
                category=state.get("category") or "procurement",
                stance=state.get("stance") or "neutral",
                stance_label=stance_service.stance_label(
                    state.get("category") or "procurement", state.get("stance") or "neutral",
                    configuration=snapshot.configuration() if snapshot else None),
                clause_index=state.get("clause_index"),
                budget=state.get("budget"),
                precheck_hint=state.get("precheck_hint"),
            )
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Quality pass failed")
        out = quality_service.outcome_unavailable(Reason.ERROR.value)
    # 质量关闭/失败时仍落确定性事实材料（A2）；规则 items 绝不动（Design B）
    if not (out.get("facts") or []):
        text_body = state.get("text") or ""
        doc_ver = state.get("document_version") or document_version_for(text_body)
        seeded = facts_service.extract_deterministic_facts(
            text_body,
            document_version=doc_ver,
            clause_index=state.get("clause_index"),
        )
        out = {**out, "facts": seeded}
    facts_out = out.get("facts") or []
    # A6：规则/观察落定后跑一轮有界核验（确定性；不改档位）
    try:
        verify_out = verify_service.run_bounded_verify(
            text=state.get("text") or "",
            items=state.get("items") or [],
            quality=out,
            blind_candidates=state.get("blind_candidates") or [],
            facts=facts_out,
            clause_index=state.get("clause_index"),
            document_version=state.get("document_version") or "",
            prior=None,
        )
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Bounded verify failed")
        verify_out = verify_service.empty_verify(
            reason=Reason.ERROR.value,
            document_version=state.get("document_version") or "",
        )
    _emit_partial(
        state,
        "quality_complete",
        quality=out,
        facts=facts_out,
        verify=verify_out,
    )
    return cast(ReviewState, {
        "quality": out,
        "verify": verify_out,
    })


def node_objection(state: ReviewState) -> ReviewState:
    """阶段 3.1 异议层：独立 graph 节点（外审批 3）。

    拆出动机（审计）：此前 objections 在 node_quality 内部尾部跑，而
    fully_complete 在 objections 真正执行前就已发出——生命周期名不符实；
    且 node_quality 实际负责 quality→facts→verify→objections 四件事，
    模块职责重新粘在一起的信号。拆出后 fully_complete 只能在异议层
    结束后出现。铁律 3：异议永不**直接**改档位；失败软降级不阻断。
    T1b（老钱 B+A 裁决）：节点尾部接引擎独立复核联动——accepted
    false_positive 异议仅作触发信号，降档是引擎复核通过后的自身行为。"""
    if state.get("error") or not (state.get("text") or "").strip():
        # 解析已失败：异议层 error 短路（与 quality 同语义，不掩盖上游错误）
        return {"objections": objection_service.outcome_unavailable(Reason.ERROR.value)}
    try:
        with record_node("objection", state.get("review_id"),
                             prompt_version=objection_prompts.PROMPT_VERSION):
            out = objection_service.run_objections(
                text=state.get("text") or "",
                items=state.get("items") or [],
                stance=state.get("stance") or "neutral",
                clause_index=state.get("clause_index"),
                budget=state.get("budget"),
                document_version=state.get("document_version") or "",
                precheck_hint=state.get("precheck_hint"),
            )
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Objection pass failed")
        out = objection_service.outcome_unavailable(Reason.ERROR.value)
    # T1b 异议采纳后档位联动（老钱终审 B+A 裁决，2026-12-24）：accepted 的
    # false_positive 异议只当**触发信号**（路由键 item_id），引擎对该条目用
    # 自身词表独立反证复核，复核通过才降档——异议不直接改档（铁律 3 不破：
    # 申请再审只是启动事由，改判仍须法院独立作出）。复核输入禁止包含异议
    # 采纳结论（红线①：只传 item_id，quote/理由/反证在此丢弃）；不通过=
    # 维持原档+留痕（红线②）。评分联动=分数反映纠回（联动目的非副作用）。
    # 失败软降级：复核故障不影响异议层主链产物。
    items_out = state.get("items") or []
    scorecard_out = state.get("scorecard") or {}
    snapshot = state.get("rule_snapshot")
    configuration = snapshot.configuration() if snapshot else None
    # T1b（#227 dot/bbu P1 收敛）：路由层带 configuration 归属白名单——
    # omission 只扩 mc 条目（regular 兜底词二次背书防线）
    trigger_ids = objection_recheck.trigger_item_ids(out, configuration=configuration)
    if trigger_ids:
        try:
            items_out, scorecard_out = objection_recheck.apply_recheck(
                items=items_out,
                trigger_item_ids=trigger_ids,
                text=state.get("text") or "",
                configuration=snapshot.configuration() if snapshot else None,
                scorecard_out=scorecard_out,
            )
        except OwnedTransportError:
            raise
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("Objection recheck failed; keeping original items")
    _emit_partial(state, "fully_complete", objections=out)
    return cast(ReviewState, {
        "objections": out,
        "items": items_out,
        "scorecard": scorecard_out,
        "completion": "fully_complete",
    })


def build_graph():
    g = StateGraph(ReviewState)
    g.add_node("parse", node_parse)
    g.add_node("checklist", node_checklist)
    # 卡 B 层 2-S2：判定节点插在 checklist 与 model_review 之间——消费层 1
    # 清单；开关关=节点直通（返回空 dict），图拓扑变化对结果零影响
    g.add_node("model_judgment", node_model_judgment)
    g.add_node("model_review", node_model_review)
    g.add_node("quality", node_quality)
    g.add_node("objection", node_objection)
    g.set_entry_point("parse")
    g.add_edge("parse", "checklist")
    g.add_edge("checklist", "model_judgment")
    g.add_edge("model_judgment", "model_review")
    g.add_edge("model_review", "quality")
    g.add_edge("quality", "objection")
    g.add_edge("objection", END)
    return g.compile()


_graph = None


def get_graph():
    global _graph
    if _graph is None:
        _graph = build_graph()
    return _graph


def reset_graph() -> None:
    """Test helper: rebuild graph after code changes / env toggles."""
    global _graph
    _graph = None


def precheck_hint_from(record: Any) -> dict[str, Any] | None:
    """P1-5：从预审记录裁剪出品类警示行所需形态（{"suspect": bool, "summary": str}）。

    两路调用方（routes 共享模式 / owned_review_worker 账户模式）的 precheck
    记录字段一致（suspect/summary），在此统一收口；非 suspect 或非 dict 返回
    None（不注入警示行）。"""
    if not isinstance(record, dict) or not record.get("suspect"):
        return None
    return {"suspect": True, "summary": str(record.get("summary") or "")}


def run_review(
    filename: str,
    raw_bytes: bytes,
    category: str = "procurement",
    budget: Any = None,
    on_stage: Callable[[str], None] | None = None,
    on_partial: Callable[[str, dict], None] | None = None,
    parsed_text: str | None = None,
    stance: str = "neutral",
    review_id: str | None = None,
    rule_snapshot: RuleSnapshot | None = None,
    precheck_hint: dict[str, Any] | None = None,
    user_requirements: str = "",
) -> dict[str, Any]:
    from app.services.evidence import rule_engine_version

    snapshot = rule_snapshot or capture_rule_snapshot(category or "procurement")
    if snapshot.category != (category or "procurement"):
        raise ValueError("snapshot category does not match review category")
    rule_pack = {
        "rule_pack_id": snapshot.category,
        "rule_pack_content_version": snapshot.content_version,
        "rule_engine_version": rule_engine_version(),
    }
    graph = get_graph()
    final = cast(ReviewState, graph.invoke(
        cast(ReviewState, {
            "review_id": review_id,
            "filename": filename,
            "raw_bytes": raw_bytes,
            "category": category or "procurement",
            "stance": stance or "neutral",
            "budget": budget,
            "on_stage": on_stage,
            "on_partial": on_partial,
            "parsed_text": parsed_text or "",
            "rule_snapshot": snapshot,
            "rule_pack": rule_pack,
            "precheck_hint": precheck_hint,
            "user_requirements": user_requirements,
        })
    ))
    # 批 2b-①：落库前做一次读路径同源归一化（canonical 化：坐标校验 +
    # quote 收敛为原文切片）——存进 store 的就是收敛后的形态，读路径零改写；
    # span 索引（可重建缓存，by_span 主键）随行持久化，供 done 后写方
    # （verify 再核 / 2b-③ ask）锁内查重合并。
    from app.services.evidence import (
        annotate_review_claims,
        normalize_review_evidence,
        rebuild_evidence_index,
    )
    _normalized = normalize_review_evidence({
        "text": final.get("text") or "",
        "document_version": final.get("document_version") or "",
        "items": final.get("items") or [],
        "blind_candidates": final.get("blind_candidates") or [],
        "quality": final.get("quality") or {},
        "objections": final.get("objections") or {},
        "verify": final.get("verify") or {},
    })
    # 批 2b-②：主张标注（claim_id/content_hash/evidence_refs）——在规范化
    # 之后执行（编号派生自已收敛票据，约束 2 顺序），scope 取 rule_pack
    _normalized["rule_pack"] = rule_pack
    annotate_review_claims(_normalized)
    _index = rebuild_evidence_index(_normalized)
    result = {
        "text": final.get("text") or "",
        "items": _normalized.get("items") or [],
        "policies": final.get("policies") or [],
        "category": final.get("category") or category,
        "category_label": final.get("category_label") or category,
        "error": final.get("error") or "",
        "clause_index": final.get("clause_index"),
        "scorecard": final.get("scorecard") or {},
        "consistency_findings": final.get("consistency_findings") or [],
        "blind_candidates": _normalized.get("blind_candidates") or [],
        "blind_skipped_messages": final.get("blind_skipped_messages") or [],
        "blind_skipped_reason": final.get("blind_skipped_reason"),
        "blind_enabled": bool(final.get("blind_enabled")),
        "quality": _normalized.get("quality") or {},
        "objections": _normalized.get("objections") or {},
        "document_version": final.get("document_version") or "",
        "completion": final.get("completion") or (
            "fully_complete" if not final.get("error") else ""
        ),
        "facts": (_normalized.get("quality") or {}).get("facts") or [],
        "verify": _normalized.get("verify") or {},
        "rule_pack": _normalized.get("rule_pack"),
        "evidence_index": {
            "version": _index.get("version", 1),
            "by_span": _index.get("by_span") or {},
        },
    }
    # 卡 B 层 2-S1：清单键只在开关开启且生成成功时出现——开关关=返回结构
    # 与改前逐键相同（零行为变化，worker 白名单校验不感知新键）
    _fact_inventory = final.get("fact_inventory")
    if _fact_inventory is not None:
        result["fact_inventory"] = _fact_inventory
    # 卡 B 层 2-S2：判定键同口径——开关关=键不出现（返回结构逐键同改前）
    _model_judgment = final.get("model_judgment")
    if _model_judgment is not None:
        result["model_judgment"] = _model_judgment
    return result


def _semantic_gate_llm_pass(items: list, text: str, result: dict) -> None:
    """语义闸 L2 接线（件二第二步）：SEMANTIC_GATE_LLM=1 且存在 low_conf
    兜底命中时，批量送 LLM 判实质约定；verdict 只做标记不改档位
    （铁律 3：模型提议、用户裁决、永不自动改档；失败=放行原样）。"""
    import os

    from app.services.semantic_gate_llm import _default_chat, batch_judge
    if os.getenv("SEMANTIC_GATE_LLM", "").strip().lower() not in {"1", "true", "on"}:
        return
    low = [i for i in items if i.get("semantic_gate") == "low_conf"]
    if not low:
        return
    rows = [{"no": n + 1,
             "text": (i.get("quote") or (i.get("note") or ""))[:200]}
            for n, i in enumerate(low)]
    verdicts = batch_judge(rows, chat_fn=_default_chat())
    by_no = {v["no"]: v for v in verdicts}
    judged: list[dict] = []
    for n, i in enumerate(low):
        v = by_no.get(n + 1)
        if not v:
            continue  # 判定缺席=放行原样
        i["semantic_gate_llm"] = "substantive" if v["substantive"] else "non_substantive"
        judged.append({"id": i.get("id"), "verdict": i["semantic_gate_llm"],
                       "reason": v.get("reason")})
    if judged:
        result.setdefault("semantic_gate_llm_ledger", []).extend(judged)
