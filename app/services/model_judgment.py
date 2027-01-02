# -*- coding: utf-8 -*-
"""层 2 模型判定服务（卡 B 层 2-S2，Heavy 级）。

战略令（2026-12-27）：规则与模型平等互补——规则退位为事实侦查层，模型在
层 1 事实清单+规则档位+规则原文要求包+用户补充要求+合同原文之上逐条定档、
给七段分、给四档总评。输出按 Schema v0.16（docs/design/
layer2-model-judgment-schema-draft.md，PR #242）落库 `model_judgment` 键；
用户面零变化（S3 才切）。

范式铁律（v0.15/v0.16，老板 2027-01-01 指令）：
- **程序不替用户否决模型意见**：意见分歧（缺四要件/缺证据/判本类不适用）
  一律回填标记+pending_user_confirm=true 交用户，规则意见与模型意见并列；
- 程序否决权仅限**事实校验与结构非法**：枚举/结构/全集/引文逐字——
  定向重问一次；结构修不了→整卷降级（rule_fallback）；引文修不了→
  quote_mismatch=true 交用户（不丢条目、不整卷降级）。

红线提醒（老钱 P8 过目件条件②，2027-01-01 签认）：留白映射是**严格的
视图层映射**——引擎结果、金标断言、分数路径零改动；若层 2 视图结论回流
影响档位或分数，必须重新过目签认。本模块对 items/scorecard 只读，永不写回。

Entry: run_model_judgment(...)（pipeline.node_model_judgment 调用）；
开关 is_model_judgment_enabled()（MODEL_JUDGMENT_ENABLED，默认关、
生产不置位；关=判定服务不被调用，无任何新键落库）。
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Optional

from app.prompts import model_judgment as judgment_prompts
from app.services import llm_ask, scorecard
from app.services.reason_codes import Reason

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "0.16"

MODEL_STATUS_ENUM = ("通过", "需关注", "未找到", "本类不适用")
SEVERITY_ENUM = ("需关注", "红线")
TIER_ENUM = ("未见实质风险", "有几处要留心", "有实质风险", "风险很大")
# tier 区间下界（贴线值按贴线处理——高区间优先匹配）
TIER_BOUNDS = (("未见实质风险", 90), ("有几处要留心", 70), ("有实质风险", 50), ("风险很大", 0))
DISPUTE_CATEGORIES = ("否定句", "例外约定", "等价合规写法", "未归类")
DISPUTE_REQUIRED_KEYS = ("quote", "span", "category", "reason")

# 在场命中形态（硬约束 4：禁判「未找到」）
_PRESENT_HIT_KINDS = frozenset({"hit", "condition_hit", "exempted_hit", "superseded_hit"})
# hardline_hit 参与形态（按写法判：facts 数组存在 rule_class=hardline 的命中事实）
_HARDLINE_KINDS = frozenset({"hit", "condition_hit", "superseded_hit"})

# 核心段（两道上限语义之二；与 scorecard.CORE_SEGMENTS 同源口径）
_CORE_SEGMENTS = frozenset({"B", "D"})

# ---------- 固定句（呈现文案，S3 消费；文案在案=Pass P4） ----------
FIXED_BLANK_SENTENCE = "骨架在场、内容空白、签署前须填写"
FIXED_DISPUTE_INCOMPLETE = "模型持异议但未给出完整依据（引文/分类缺一），请用户自行核对原文"
FIXED_HARDLINE_NA = "规则命中硬红线，模型判本类不适用，两边意见相反，请用户核对"
FIXED_UPGRADE_MISSING = "模型改判通过但未引用合同原文，请用户自行核对规则所指条款"
FIXED_QUOTE_MISMATCH = "模型所引原文与合同不符，请用户核对"
FIXED_UNANSWERED_NOTE = "模型未执行，补充要求未作答"

# 降级（rule_fallback）临时总评折算映射（冻结带版本——改映射必须升版本号）
FALLBACK_TIER_MAPPING_VERSION = "rule-fallback-v1"
FIXED_FALLBACK_OVERALL = "规则折算·模型未执行；硬红线命中 {n} 处置顶，未获模型复核"


def is_model_judgment_enabled() -> bool:
    """层 2 判定开关（MODEL_JUDGMENT_ENABLED）。默认**关闭**且生产不置位；
    关=判定服务不被调用、无任何新键落库（零行为变化）。"""
    return os.getenv("MODEL_JUDGMENT_ENABLED", "").strip().lower() in {"1", "true", "on"}


# ---------- 主入口 ----------


def run_model_judgment(
    *,
    text: str,
    fact_inventory: dict[str, Any],
    items: list[dict[str, Any]],
    category: str,
    configuration: Optional[dict[str, Any]] = None,
    stance: str = "neutral",
    rule_version_hash: str = "",
    user_requirements: str = "",
    budget: Optional[Any] = None,
    chat_fn: Optional[Any] = None,
    model: str = "",
    review_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """判定调用：输入五件套 → Schema v0.16 结构（失败走降级链）。

    返回 None 仅当清单为空/结构非 dict（无可判定对象——调用方不落键）。"""
    if not isinstance(fact_inventory, dict) or not (fact_inventory.get("entries") or []):
        return None
    entries = fact_inventory["entries"]
    roster_ids = [str(e.get("id") or "") for e in entries]
    roster_set = set(roster_ids)
    segments = scorecard.load_scorecard_config(category, configuration=configuration)["segments"]
    segment_keys = [str(s.get("key") or "") for s in segments]
    # 补充要求归一化（与现行入口同零件）：「无」类→空串=「无」补充要求态
    # （硬约束 9）；超长在入口已校验，此处防御性回落为截断原文
    try:
        from app.services.user_requirements import normalize_user_requirements
        user_requirements = normalize_user_requirements(user_requirements)["text"]
    except ValueError:
        user_requirements = str(user_requirements or "").strip()[:2000]

    run_meta = {
        "run_id": uuid.uuid4().hex,
        "batch_id": uuid.uuid4().hex,
        "model": model or _model_name(),
        "prompt_version": judgment_prompts.PROMPT_VERSION,
        "rule_version_hash": rule_version_hash,
        "stance": stance,
        "schema_version": SCHEMA_VERSION,
        "review_id": review_id or "",
    }

    deepseek = llm_ask._deepseek_key()
    zhipu = llm_ask._zhipu_key()
    xai = llm_ask._xai_key()
    if not deepseek and not zhipu and not xai and chat_fn is None:
        return _rule_fallback(entries, roster_ids, reason=Reason.NO_LLM_KEY.value,
                              run_meta=run_meta)

    # 预算纪律：判定与现行评分链共享预算对象——给下游保留最后 1 次额度
    # （复用 model_review map 段预留口径），保证开关开=scorecard 逐键不变
    if budget is not None:
        remaining = budget.remaining()
        if remaining >= 0 and remaining <= 1:
            logger.warning("Model judgment skipped: reserving last budget credit for scorecard")
            return _rule_fallback(entries, roster_ids, reason=Reason.BUDGET_EXCEEDED.value,
                                  run_meta=run_meta)
        if not budget.try_consume():
            return _rule_fallback(entries, roster_ids, reason=Reason.BUDGET_EXCEEDED.value,
                                  run_meta=run_meta)

    system = judgment_prompts.build_system_prompt(
        segments, [], hardline_note=_hardline_note(entries))
    user = judgment_prompts.build_user_prompt(
        text or "", fact_inventory, configuration,
        user_requirements=(user_requirements or "").strip())

    counters = _zero_counters()

    payload = None
    violations: list[str] = []
    best_payload: Optional[dict[str, Any]] = None
    best_violations: list[str] = []
    traced_first_output = False
    for attempt in (0, 1):
        use_system = system
        if attempt == 1:
            counters["schema_rejected_retry"] += 1
            # 定向重问：把上一轮具体违规逐条点名（C4 探针 2027-01-01 实证：
            # 通用「结构问题」重问修不动系统性缺项——如 absent 判需关注缺
            # evidence_span 4/5 卷连败；点名违规后模型可针对性补坐标）
            use_system = system + "\n\n" + judgment_prompts.build_retry_system_prompt(
                "上一轮输出存在以下具体违规，逐条修正：\n- "
                + "\n- ".join(violations[:8])) if violations else system
        try:
            raw = _call_llm(zhipu, xai, use_system, user, chat_fn, deepseek=deepseek)
        except Exception:  # noqa: BLE001 — 判定失败不吞规则主链（先建后删）
            logger.exception("Model judgment LLM error; falling back to rule tiers")
            return _rule_fallback(entries, roster_ids, reason=Reason.LLM_ERROR.value,
                                  run_meta=run_meta, counters=counters)
        parsed = scorecard._loads_lenient(raw)  # C4 语法容错零件复用（尾逗号）
        if not isinstance(parsed, dict):
            continue
        # 首发缺失率 trace（老钱观察项 4；codex P2 #5118474352：打点必须在
        # 相容性拒绝/重问**之前**的首个可解析响应上——放在循环后会被修正过
        # 的重试掩盖首次遗漏、未修正走 fallback 又到不了打点，首发率恒 0）。
        # 首个可解析响应只打一次；响应完全不可解析则无 items 可打，顺延到
        # 下一个首个可解析响应（首发语义=首个有内容的输出）。
        if not traced_first_output:
            _trace_absent_span_first_output(parsed, entries,
                                            str(run_meta.get("run_id") or ""))
            traced_first_output = True
        violations = _structural_violations(parsed, roster_set, segment_keys,
                                            user_requirements)
        violations += _fact_compatibility_violations(parsed, entries)
        violations += _redline_finding_violations(parsed)
        # absent 判需关注缺有效 span（复跑前最后一修）：**不进结构非法清单**
        # ——只作定向重问理由（给模型补坐标机会），重问不改走条目级标记
        # 通道 evidence_span_missing（条目照常输出、计数单列、整卷不降级）
        absent_span_ids = _absent_span_missing_ids(parsed, entries)
        retry_only = [f"{iid} absent 判「需关注」未带有效 evidence_span，请补 [起,止] 坐标"
                      for iid in absent_span_ids]
        if not violations and not retry_only:
            payload = parsed
            break
        if violations:
            # 红线级跨字段违规单独留底：重问不改=程序侧保守压留痕（codex P2
            # #339 口径——分歧并列不整卷降级），不进结构非法降级通道
            redline_only = _redline_finding_violations(parsed)
            if redline_only and not [v for v in violations if v not in redline_only] \
                    and best_payload is None:
                best_payload, best_violations = parsed, redline_only
            logger.warning("Model judgment payload rejected (%d violations): %s",
                           len(violations), "; ".join(violations[:5]))
        elif retry_only and best_payload is None:
            # 仅缺 span（无任何结构/事实/红线违规）：首发载荷留底——重问补出
            # 坐标用新版，补不出用首发+条目级标记（不降级）
            best_payload, best_violations = parsed, retry_only
            logger.warning("Model judgment payload missing absent evidence_span "
                           "(%d items): %s", len(absent_span_ids),
                           "、".join(absent_span_ids))

    if payload is None and best_payload is not None:
        # 仅红线级跨字段违规 / 仅缺 absent span：接受载荷——红线走程序侧
        # 保守压+retier 留痕、缺 span 走条目级 evidence_span_missing 标记
        # （均分歧并列不整卷降级）
        payload = best_payload
        logger.warning("Model judgment kept payload with marking-only "
                       "violations (program-side conservative fix/marking): %s",
                       "; ".join(best_violations))
    if payload is None:
        return _rule_fallback(entries, roster_ids, reason=Reason.PARSE_FAILED.value,
                              run_meta=run_meta, counters=counters)

    # 引文逐字校验（硬约束 6，只对模型产出的 quote；程序回填的 fact.quote
    # 不校验——v0.9 收窄；覆盖面含条目异议/升级证据/额外发现/补充要求结论
    # ——codex P2 #345）：第一次不符→定向重问一次；仍不符→逐条 quote_mismatch
    # 标记交用户（不丢条目、不整卷降级）
    mismatched = _quote_mismatch_items(payload, text or "")
    if mismatched:
        counters["quote_mismatch_rejected"] += len(mismatched)
        if budget is None or budget.try_consume():
            retry_reason = ("以下位置的 quote 与合同原文不符，必须改为原文连续逐字摘录："
                            + "、".join(mismatched))
            try:
                raw = _call_llm(
                    zhipu, xai,
                    system + "\n\n" + judgment_prompts.build_retry_system_prompt(retry_reason),
                    user, chat_fn, deepseek=deepseek)
            except Exception:  # noqa: BLE001
                logger.exception("Model judgment quote-retry LLM error")
                raw = None
            reparsed = scorecard._loads_lenient(raw) if isinstance(raw, str) else None
            if isinstance(reparsed, dict) and not (
                    _structural_violations(reparsed, roster_set, segment_keys, user_requirements)
                    + _fact_compatibility_violations(reparsed, entries)
                    + _redline_finding_violations(reparsed)):
                payload = reparsed

    # 重问后仍不符 → 逐条 quote_mismatch 标记 + 未解决计数（单列报；不丢
    # 条目/发现/结论，不整卷降级）
    item_ids, finding_idx, conc_idx = _split_mismatch_tokens(
        _quote_mismatch_items(payload, text or ""))
    counters["quote_mismatch_unresolved"] += len(item_ids) + len(finding_idx) + len(conc_idx)

    return _assemble(payload, entries, roster_ids, segment_keys, text or "",
                     user_requirements, run_meta, counters, item_ids,
                     segment_weights={str(s.get("key") or ""): int(s.get("weight") or 0)
                                      for s in segments},
                     finding_mismatch_idx=finding_idx,
                     conclusion_mismatch_idx=conc_idx)


# ---------- 结构校验（程序否决权：仅限事实校验与结构非法） ----------


def _structural_violations(
    payload: dict[str, Any],
    roster_set: set[str],
    segment_keys: list[str],
    user_requirements: str,
) -> list[str]:
    """Schema v0.16 硬约束的**结构/枚举面**检查（0/1/4/7/9/10-红线要件/无态）。

    注意边界（v0.16 定法）：缺四要件、缺升级证据、硬红线判本类不适用、
    引文不符**不在**本检查——它们走标记链交用户（不硬拒意见）。"""
    bad: list[str] = []
    # 硬约束 0：items 全集且唯一
    rows = payload.get("items")
    if not isinstance(rows, list) or not rows:
        return ["items 缺失或非数组"]
    ids: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            bad.append("items 存在非对象条目")
            continue
        iid = str(row.get("item_id") or "")
        ids.append(iid)
        # 硬约束 1：枚举。注意边界（v0.16 定法）：hardline_dispute/upgrade_evidence
        # **缺项不走结构拒**——那是标记链（dispute_incomplete /
        # upgrade_evidence_missing）交用户，不硬拒意见
        if row.get("model_status") not in MODEL_STATUS_ENUM:
            bad.append(f"{iid or '?'} model_status 非法")
        span = row.get("evidence_span")
        if span is not None and not _span_ok(span):
            bad.append(f"{iid or '?'} evidence_span 非法")
    if set(ids) != roster_set or len(ids) != len(set(ids)):
        bad.append("items 与清单不一致（缺/多/重复）")
    # 硬约束 4：事实-档位相容（由服务侧对 facts 数组生效，输入经派生表传入）
    # ——见 _fact_compatibility_violations（在 _assemble 前由 run 主体调用）
    # 硬约束 7（结构面）：segments 全覆盖+整数；tier 枚举；reference_score 整数
    segs = payload.get("segments")
    if not isinstance(segs, dict):
        bad.append("segments 非对象")
    else:
        for key in segment_keys:
            s = segs.get(key)
            if not isinstance(s, dict) or not isinstance(s.get("score"), int) or isinstance(s.get("score"), bool):
                bad.append(f"段 {key} 缺失或 score 非整数")
    if payload.get("tier") not in TIER_ENUM:
        bad.append("tier 非法")
    ref = payload.get("reference_score")
    if not isinstance(ref, int) or isinstance(ref, bool):
        bad.append("reference_score 非整数")
    # 硬约束 10：额外发现红线档要件（quote/span/reason 强制缺一即拒）
    findings = payload.get("extra_findings") or []
    if not isinstance(findings, list):
        bad.append("extra_findings 非数组")
    else:
        for i, f in enumerate(findings):
            if not isinstance(f, dict):
                bad.append(f"extra_findings[{i}] 非对象")
                continue
            if f.get("severity_hint") not in SEVERITY_ENUM:
                bad.append(f"extra_findings[{i}] severity_hint 非法")
            elif f.get("severity_hint") == "红线" and not (
                    isinstance(f.get("quote"), str) and f.get("quote")
                    and _span_ok(f.get("span")) and isinstance(f.get("reason"), str) and f.get("reason")):
                bad.append(f"extra_findings[{i}] 红线档缺 quote/span/reason")
    # 硬约束 9：「无」补充要求态
    if not (user_requirements or "").strip():
        urc = payload.get("user_requirements_conclusion")
        conclusions = (urc or {}).get("conclusions") if isinstance(urc, dict) else None
        if conclusions:
            bad.append("无补充要求态不得输出 conclusions")
        for row in rows:
            if isinstance(row, dict) and row.get("user_req_tagged"):
                bad.append(f"{row.get('item_id') or '?'} 无补充要求态 user_req_tagged=true")
    return bad


def _fact_compatibility_violations(payload: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """硬约束 4：事实-档位相容（对 facts 数组每项生效）。"""
    bad: list[str] = []
    facts_by_id = {str(e.get("id") or ""): e.get("facts") or [] for e in entries}
    for row in payload.get("items") or []:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or "")
        status = row.get("model_status")
        facts = facts_by_id.get(iid) or []
        kinds = {str(f.get("fact_type") or "") for f in facts}
        if (kinds & _PRESENT_HIT_KINDS) and status == "未找到":
            bad.append(f"{iid} 在场形态禁判未找到")
        # absent 判需关注缺 evidence_span 不再走结构非法（复跑前最后一修，
        # 项目经理 2027-01-02：盲评 33 run 实证 absent 给不出 span 是常态，
        # 结构拒绝=一条目陪葬全卷降级，违 v0.16 范式）——移条目级标记通道
        # evidence_span_missing（标记+计数+pending，条目照常输出，见
        # _assemble_item）
    return bad


def _span_ok(span: Any) -> bool:
    """有效 span=[起,止) 左闭右开且非空（老钱盲评挂账：upgrade_evidence
    span=[0,0] 形态——33 run 实扫 15 处/6 records 全在 upgrade_evidence，
    [0,0) 是空区间=无有效定位，违反「每条结论可追溯到合同原文」铁律）。
    空 span 记 upgrade_evidence_missing（标记交用户）而非升级成功。"""
    return (isinstance(span, (list, tuple)) and len(span) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in span)
            and 0 <= span[0] < span[1])


def _span_locates(text: str, span: Any, quote: Any) -> bool:
    """span 定位有效性（项目经理 2027-01-02 补充令——span=[0,0] 形态
    33 run 21 处：upgrade_evidence 7 + extra_findings 14）：
    ①span 本身有效（_span_ok：非零长）②落全文范围内 ③有 quote 时切片与
    引文一致（互为子串容许模型掐头去尾）。无效 → 与引文不符同款处置：
    定向重问一次 → 仍无效打 quote_mismatch 同款标记交用户。"""
    if not _span_ok(span):
        return False
    s, e = int(span[0]), int(span[1])
    if e > len(text):
        return False
    if not isinstance(quote, str) or not quote:
        return True
    slice_text = text[s:e]
    return bool(slice_text) and (quote in slice_text or slice_text in quote)


def _span_bad_tokens(payload: dict[str, Any], text: str) -> list[str]:
    """模型产出 span 的定位无效清单（记号与引文不符同款，进同一重问/标记
    通道）：条目级 `条目id.块名`、发现级 `extra:N`、结论级 `conc:N`。"""
    bad: list[str] = []
    for row in payload.get("items") or []:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or "")
        for key in ("hardline_dispute", "upgrade_evidence"):
            block = row.get(key)
            if isinstance(block, dict) and isinstance(block.get("span"), list) \
                    and not _span_locates(text, block.get("span"), block.get("quote")):
                bad.append(f"{iid}.{key}.span")
    for i, f in enumerate(payload.get("extra_findings") or []):
        if isinstance(f, dict) and isinstance(f.get("span"), list) \
                and not _span_locates(text, f.get("span"), f.get("quote")):
            bad.append(f"extra:{i}")
    urc = payload.get("user_requirements_conclusion")
    if isinstance(urc, dict):
        for i, c in enumerate(urc.get("conclusions") or []):
            if isinstance(c, dict) and isinstance(c.get("span"), list) \
                    and not _span_locates(text, c.get("span"), c.get("quote")):
                bad.append(f"conc:{i}")
    return bad


def _absent_span_missing_ids(payload: dict[str, Any],
                             entries: list[dict[str, Any]]) -> list[str]:
    """absent 判「需关注」却未带有效 evidence_span 的条目 id 列表（定向重问
    理由；标记本体在 _assemble_item 的 evidence_span_missing）。条件与原
    硬约束 4 相容性检查一致：facts 数组纯 absent。"""
    facts_by_id = {str(e.get("id") or ""): e.get("facts") or [] for e in entries}
    missing: list[str] = []
    for row in payload.get("items") or []:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or "")
        kinds = {str(f.get("fact_type") or "") for f in facts_by_id.get(iid) or []}
        if (kinds and kinds <= {"absent"} and "absent" in kinds
                and row.get("model_status") == "需关注"
                and not _span_ok(row.get("evidence_span"))):
            missing.append(iid)
    return missing


def _trace_absent_span_first_output(payload: dict[str, Any],
                                    entries: list[dict[str, Any]],
                                    run_id: str) -> None:
    """首发缺失率 trace（老钱观察项 4）：首个合法输出里 absent 判「需关注」
    却未带有效 evidence_span 的条目逐个打点（服务日志按 run_id 可追）。
    覆盖面与硬约束 4 相容性检查一致（facts 数组纯 absent）。"""
    facts_by_id = {str(e.get("id") or ""): e.get("facts") or [] for e in entries}
    missing: list[str] = []
    for row in payload.get("items") or []:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or "")
        kinds = {str(f.get("fact_type") or "") for f in facts_by_id.get(iid) or []}
        if (kinds and kinds <= {"absent"} and "absent" in kinds
                and row.get("model_status") == "需关注"
                and not _span_ok(row.get("evidence_span"))):
            missing.append(iid)
    if missing:
        logger.warning("Absent-span first-output missing (run_id=%s): %s",
                       run_id, "、".join(missing))


# ---------- 引文逐字校验（硬约束 6） ----------


def _has_redline_finding(payload: dict[str, Any]) -> bool:
    """额外发现中存在红线档（硬约束 10 跨字段自洽面——codex P2 #339）。"""
    return any(isinstance(f, dict) and f.get("severity_hint") == "红线"
               for f in payload.get("extra_findings") or [])


def _redline_finding_violations(payload: dict[str, Any]) -> list[str]:
    """硬约束 10 跨字段校验：任一红线级额外发现 ⇒ tier≠未见实质风险 且
    参考分 <90（自洽约束只往保守压）。违反入定向重问链；重问不改由
    _self_consistency_fix 程序侧保守压+留痕（分歧并列，不整卷降级）。"""
    if not _has_redline_finding(payload):
        return []
    bad: list[str] = []
    if payload.get("tier") == "未见实质风险":
        bad.append("存在红线级额外发现（severity_hint=红线），tier 不得为「未见实质风险」")
    ref = payload.get("reference_score")
    if isinstance(ref, int) and not isinstance(ref, bool) and ref >= 90:
        bad.append("存在红线级额外发现（severity_hint=红线），参考分不得 ≥90")
    return bad


def _quote_mismatch_items(payload: dict[str, Any], text: str) -> list[str]:
    """模型产出 quote 的逐字校验（程序回填的 fact.quote 不校验——v0.9 收窄）。

    覆盖**全部**模型产出引文面（codex P2 #345：编造引文若只在 extra_findings
    或补充要求结论里，原实现返空→不重问不标记）：
    - 条目级 → `条目id.hardline_dispute` / `条目id.upgrade_evidence`
    - 额外发现 → `extra:下标`
    - 补充要求结论 → `conc:下标`
    返回不符位置的记号列表（重问点名+重问后逐条标记都按它定位）。"""
    mismatched: list[str] = []
    for row in payload.get("items") or []:
        if not isinstance(row, dict):
            continue
        iid = str(row.get("item_id") or "")
        for key in ("hardline_dispute", "upgrade_evidence"):
            block = row.get(key)
            if isinstance(block, dict) and isinstance(block.get("quote"), str) \
                    and block.get("quote") and block["quote"] not in text:
                mismatched.append(f"{iid}.{key}")
    for i, f in enumerate(payload.get("extra_findings") or []):
        if isinstance(f, dict) and isinstance(f.get("quote"), str) \
                and f.get("quote") and f["quote"] not in text:
            mismatched.append(f"extra:{i}")
    urc = payload.get("user_requirements_conclusion")
    if isinstance(urc, dict):
        for i, c in enumerate(urc.get("conclusions") or []):
            if isinstance(c, dict) and isinstance(c.get("quote"), str) \
                    and c.get("quote") and c["quote"] not in text:
                mismatched.append(f"conc:{i}")
    # span 定位无效（零长/越界/与切片不一致）并入同一重问+标记通道
    # （项目经理 2027-01-02 补充令：33 run 21 处 [0,0] 形态，Schema 不拦）
    mismatched.extend(_span_bad_tokens(payload, text))
    return mismatched


def _split_mismatch_tokens(
    tokens: list[str],
) -> tuple[set[str], set[int], set[int]]:
    """不符记号 → （条目 id 集, 额外发现下标集, 结论下标集）——逐条标记用。"""
    item_ids: set[str] = set()
    finding_idx: set[int] = set()
    conclusion_idx: set[int] = set()
    for t in tokens:
        if t.startswith("extra:"):
            finding_idx.add(int(t[len("extra:"):]))
        elif t.startswith("conc:"):
            conclusion_idx.add(int(t[len("conc:"):]))
        else:
            item_ids.add(t.split(".", 1)[0])
    return item_ids, finding_idx, conclusion_idx


# ---------- 组装（落库=模型输出 Schema+程序回填的合并体） ----------


def _assemble(
    payload: dict[str, Any],
    entries: list[dict[str, Any]],
    roster_ids: list[str],
    segment_keys: list[str],
    text: str,
    user_requirements: str,
    run_meta: dict[str, Any],
    counters: dict[str, Any],
    quote_mismatch_ids: Optional[set[str]] = None,
    segment_weights: Optional[dict[str, int]] = None,
    finding_mismatch_idx: Optional[set[int]] = None,
    conclusion_mismatch_idx: Optional[set[int]] = None,
) -> dict[str, Any]:
    model_rows = {}
    for row in payload.get("items") or []:
        if isinstance(row, dict):
            model_rows[str(row.get("item_id") or "")] = row

    first_output = dict(payload)  # cap 语义按首次输出计（老钱四条口径）
    _cap_semantics_counters(first_output, entries, counters)

    # tier/参考分自洽（硬约束 7+要求包第 8/9 条+硬约束 10 跨字段面——codex
    # P2 #339：红线级额外发现时 tier 不得为未见实质风险、参考分 <90）：不符
    # 重问一次（外层已对结构非法重问；此处为程序侧终检）——修不了程序往
    # 保守压并留痕（自洽约束只往保守压，不防漏报防自相矛盾）
    counters.update(_self_consistency_fix(payload, segment_keys, hardline_ids(entries),
                                          _has_redline_finding(payload)))

    # 留白条目所在段不得给满分（要求包显式要求，违反计数——非硬拦；
    # 「满分」按该段配置权重计）
    segs_payload = payload.get("segments") or {}
    counters["blank_segment_full_score_violation"] = _blank_full_score_violations(
        entries, segs_payload, segment_weights or {})

    now_ids = set(roster_ids)
    out_items: list[dict[str, Any]] = []
    for entry in entries:
        out_items.append(_assemble_item(entry, model_rows.get(str(entry.get("id") or "")),
                                        text, counters,
                                        quote_mismatch_ids or set()))
    # 防御：组装后 id 集与清单严格相等（结构校验已保证，双保险）
    assert {it["item_id"] for it in out_items} == now_ids

    extra_findings = _scrub_findings(payload.get("extra_findings") or [],
                                     finding_mismatch_idx or set())
    urc = _user_requirements_conclusion(payload.get("user_requirements_conclusion"),
                                        user_requirements,
                                        conclusion_mismatch_idx or set())

    total = _sum_segments(segs_payload, segment_keys)
    reference_score = payload.get("reference_score")
    if isinstance(reference_score, int) and not isinstance(reference_score, bool):
        if reference_score > total:
            reference_score = total  # 硬约束 7：reference_score ≤ total（程序侧保自洽）
    tier = payload.get("tier")

    return {
        "run_meta": run_meta,
        "items": out_items,
        "extra_findings": extra_findings,
        "user_requirements_conclusion": urc,
        "segments": {key: {
            "score": (segs_payload.get(key) or {}).get("score"),
            "comment": scorecard.scrub_forbidden(
                scorecard._as_text((segs_payload.get(key) or {}).get("comment"))),
        } for key in segment_keys},
        "total": total,
        "reference_score": reference_score,
        "tier": tier,
        "overall_reason": scorecard.scrub_forbidden(
            scorecard._as_text(payload.get("overall_reason"))),
        "tier_source": "model",
        "degraded": False,
        "degrade_reason": None,
        "counters": counters,
    }


def _assemble_item(
    entry: dict[str, Any],
    model_row: Optional[dict[str, Any]],
    text: str,
    counters: dict[str, Any],
    quote_mismatch_ids: set[str],
) -> dict[str, Any]:
    """条目组装：程序回填面（facts/rule_status/hardline_hit/consistent/标记链）
    +模型产出面（model_status/model_reason/hardline_dispute/upgrade_evidence/…）。"""
    item_id = str(entry.get("id") or "")
    facts_in = entry.get("facts") or []
    facts_out = [{
        "kind": str(f.get("fact_type") or ""),
        "span": ([f["span_start"], f["span_end"]]
                 if f.get("span_start") is not None and f.get("span_end") is not None else None),
        "quote": str(f.get("quote") or ""),
        "locator": str(f.get("locator") or ""),
        "note": str(f.get("source") or ""),
        "rule_class": str(f.get("rule_class") or ""),
        "rule_id": f.get("rule_id"),
        "primary": bool(f.get("primary")),
        # present 必达（S2.5.2 修复：比对工具 compare_blind.py 写法级分母按
        # 「rule_class=hardline 且 present is True」计数——组装层曾丢此键，
        # 33 run 分母全 0=写法级硬护栏零覆盖，老钱明裁 S3 前置必修）
        "present": bool(f.get("present")),
    } for f in facts_in]

    rule_status = entry.get("engine_status")
    # 方案 B 留白映射（老钱二轮签认，严格视图层——红线提醒见模块 docstring）：
    # 含 blank 事实的条目映射档位=「需关注」；引擎原值原样保留；只改档位
    # 不进封顶不改分
    has_blank = any(f["kind"] == "blank" for f in facts_out)
    rule_status_mapped = "需关注" if has_blank else None

    hardline_hit = any(
        f["kind"] in _HARDLINE_KINDS and f["rule_class"] == "hardline" for f in facts_out)

    model_status = model_row.get("model_status") if model_row else None
    model_reason = scorecard.scrub_forbidden(
        scorecard._as_text(model_row.get("model_reason"))) if model_row else ""
    hardline_dispute = model_row.get("hardline_dispute") if model_row else None
    if not isinstance(hardline_dispute, dict):
        hardline_dispute = None
    upgrade_evidence = model_row.get("upgrade_evidence") if model_row else None
    if not isinstance(upgrade_evidence, dict):
        upgrade_evidence = None
    evidence_span = model_row.get("evidence_span") if model_row else None
    if not _span_ok(evidence_span):
        evidence_span = None
    user_req_tagged = bool(model_row.get("user_req_tagged")) if model_row else False

    # ---- 标记链（v0.16：程序只重问与标记，否决权仅限事实校验与结构非法） ----
    dispute_incomplete = False
    upgrade_evidence_missing = False
    quote_mismatch = item_id in quote_mismatch_ids
    # absent 判「需关注」却未带有效 evidence_span = 缺依据（非引文造假）：
    # 走独立标记通道（与 upgrade_evidence_missing/dispute_incomplete 同族，
    # 不并入 quote_mismatch——后者口径是「产出的引文/坐标与原文不符」的
    # 事实校验失败，两回事；复跑前最后一修，见 _fact_compatibility_violations
    # 处注释）。条目照常输出、计数单列、整卷不降级
    facts_kinds = {f["kind"] for f in facts_out}
    evidence_span_missing = (
        facts_kinds and facts_kinds <= {"absent"} and "absent" in facts_kinds
        and model_status == "需关注" and not _span_ok(evidence_span))

    if hardline_hit and model_status == "通过":
        # 硬护栏异议路径：四要件是可追溯质量要求，缺项不再拒——标记交用户
        dispute = hardline_dispute if isinstance(hardline_dispute, dict) else {}
        complete = bool(dispute) and all(
            dispute.get(k) not in (None, "") for k in DISPUTE_REQUIRED_KEYS) \
            and _span_ok(dispute.get("span"))
        if complete:
            counters["hardline_disputed"] += 1
            if dispute.get("category") == "未归类":
                counters["hardline_dispute_uncategorized"] += 1
        else:
            dispute_incomplete = True
            counters["hardline_dispute_incomplete"] += 1
    if hardline_hit and model_status == "本类不适用":
        # 模型判本类不适用不拒：走标记路径交用户（不并入 dispute_incomplete，
        # 专属固定句 FIXED_HARDLINE_NA，计数 hardline_na_by_model）
        counters["hardline_na_by_model"] += 1
    if rule_status == "需关注" and not hardline_hit and model_status == "通过":
        # 非硬红线规则需关注改判通过应带证据（硬约束 3a——盲评头号指标）。
        # 两道独立校验**并行都过**才算升级成功（codex P2 #5118474350：
        # _span_locates 的「切片⊂引文」容错会被「真原文+捏造尾巴」绕过——
        # 引文逐字校验（quote in text）必须独立保留，span 校验（_span_locates：
        # 有效+落全文+切片一致）不替代它。span=[0,0] 形态 33 run 21 处教训同源）
        if isinstance(upgrade_evidence, dict) and upgrade_evidence.get("quote") \
                and upgrade_evidence["quote"] in text \
                and _span_locates(text, upgrade_evidence.get("span"),
                                  upgrade_evidence.get("quote")):
            counters["rule_attention_upgraded"] += 1
        else:
            upgrade_evidence_missing = True
            counters["upgrade_evidence_missing"] += 1

    consistent = (rule_status == model_status)
    mapped_value = rule_status_mapped if rule_status_mapped is not None else rule_status
    consistent_mapped = (mapped_value == model_status)

    # pending_user_confirm（程序派生，v0.15）：consistent=false 或存在
    # hardline_dispute 或 rule_status=红线——条目进「待用户确认」列；
    # v0.16 标记链（dispute_incomplete/upgrade_evidence_missing/quote_mismatch/
    # 硬红线判本类不适用）同入待确认
    if evidence_span_missing:
        counters["evidence_span_missing"] += 1
    pending = (not consistent) or bool(hardline_dispute) or rule_status == "红线" \
        or dispute_incomplete or upgrade_evidence_missing or quote_mismatch \
        or evidence_span_missing \
        or (hardline_hit and model_status == "本类不适用")

    return {
        "item_id": item_id,
        "facts": facts_out,
        "rule_status": rule_status,
        "rule_status_mapped": rule_status_mapped,
        "model_status": model_status,
        "model_reason": model_reason,
        "consistent": consistent,
        "consistent_mapped": consistent_mapped,
        "pending_user_confirm": bool(pending),
        "user_decision": None,
        "hardline_hit": hardline_hit,
        "hardline_dispute": hardline_dispute,
        "upgrade_evidence": upgrade_evidence,
        "dispute_incomplete": dispute_incomplete or None,
        "upgrade_evidence_missing": upgrade_evidence_missing or None,
        "quote_mismatch": quote_mismatch or None,
        "evidence_span_missing": evidence_span_missing or None,
        "evidence_span": evidence_span,
        "user_req_tagged": user_req_tagged,
    }


def _self_consistency_fix(
    payload: dict[str, Any],
    segment_keys: list[str],
    hardline_id_list: list[str],
    redline_finding: bool = False,
) -> dict[str, int]:
    """tier 落区间 + reference_score ≤ total + 硬红线置顶参考分 <90 + 红线级
    额外发现保守压（硬约束 10 跨字段面，codex P2 #339：tier≠未见实质风险、
    参考分 <90——重问不改后程序侧只往保守压并留痕，分歧并列不整卷降级）。

    程序侧终检：不符时改**数字**保自洽（retier_blocked_rescored 留痕改的是
    哪个——档位始终由模型定的口径不破：区间映射是签认的确定函数）。"""
    fixed = {"tier_score_mismatch_blocked": 0, "retier_blocked_rescored": 0}
    total = _sum_segments(payload.get("segments") or {}, segment_keys)
    ref = payload.get("reference_score")
    original = ref if isinstance(ref, int) and not isinstance(ref, bool) else None
    if original is None:
        return fixed
    new_ref = original
    if new_ref > total:
        new_ref = total
    if (hardline_id_list or redline_finding) and new_ref >= 90:
        new_ref = 89
    if new_ref != original:
        payload["reference_score"] = new_ref
        fixed["retier_blocked_rescored"] += 1
    tier = payload.get("tier")
    expected = _tier_of(new_ref)
    if redline_finding and expected == "未见实质风险":
        expected = "有几处要留心"  # 红线级发现在场：保守压出「未见实质风险」
    if tier != expected:
        payload["tier"] = expected
        fixed["tier_score_mismatch_blocked"] += 1
        fixed["retier_blocked_rescored"] += 1
    return fixed


# ---------- 自洽/封顶/留白段满分 ----------


def _tier_of(score: int) -> str:
    for label, min_score in TIER_BOUNDS:
        if score >= min_score:
            return label
    return TIER_ENUM[-1]


def _cap_semantics_counters(
    first_output: dict[str, Any],
    entries: list[dict[str, Any]],
    counters: dict[str, Any],
) -> None:
    """两道上限语义计数（3-①②，程序算、按首次输出、本类不适用剔除）。

    clean=任一需关注参考分不得 ≥89+1（≤89 上限被破的次数）；
    core=核心段 B/D 需关注参考分不得 ≥74+1。留白映射不进封顶（条件 2）——
    按引擎**原值**需关注计。"""
    ref = first_output.get("reference_score")
    if not isinstance(ref, int) or isinstance(ref, bool):
        return
    attention_ids: list[str] = []
    core_hit = False
    for entry in entries:
        if entry.get("engine_status") != "需关注":
            continue
        attention_ids.append(str(entry.get("id") or ""))
        if str(entry.get("segment") or "") in _CORE_SEGMENTS:
            core_hit = True
    if attention_ids and ref > 89:
        counters["cap_semantics_violation_clean"] += 1
    if core_hit and ref > 74:
        counters["cap_semantics_violation_core"] += 1


def _blank_full_score_violations(
    entries: list[dict[str, Any]],
    segs_payload: Any,
    segment_weights: dict[str, int],
) -> int:
    """留白条目所在段给满分（=该段配置权重）的计数（要求包显式要求，违反单列报）。"""
    if not isinstance(segs_payload, dict):
        return 0
    blank_segments = {str(e.get("segment") or "") for e in entries
                      if any(f.get("fact_type") == "blank" for f in e.get("facts") or [])}
    violations = 0
    for seg in blank_segments:
        s = segs_payload.get(seg)
        if isinstance(s, dict) and isinstance(s.get("score"), int) \
                and not isinstance(s["score"], bool) \
                and s["score"] >= segment_weights.get(seg, 10**9):
            violations += 1
    return violations


def _sum_segments(segs_payload: Any, segment_keys: list[str]) -> int:
    """total=程序求和（七段分之和；方向明写「分越高越安全」）。"""
    if not isinstance(segs_payload, dict):
        return 0
    keys = segment_keys or list(segs_payload)
    total = 0
    for key in keys:
        s = segs_payload.get(key)
        if isinstance(s, dict) and isinstance(s.get("score"), int) and not isinstance(s["score"], bool):
            total += s["score"]
    return total


def _scrub_findings(findings: Any, mismatch_idx: Optional[set[int]] = None) -> list[dict[str, Any]]:
    """额外发现清洗（禁语零件复用）+形态收敛+引文不符逐条标记（codex P2
    #345：重问后仍不符的发现带 quote_mismatch=true 交用户，不静默不删除）。"""
    out: list[dict[str, Any]] = []
    for i, f in enumerate(findings or []):
        if not isinstance(f, dict):
            continue
        span = f.get("span") if _span_ok(f.get("span")) else None
        entry = {
            "quote": scorecard.scrub_forbidden(scorecard._as_text(f.get("quote"))),
            "span": span,
            "reason": scorecard.scrub_forbidden(scorecard._as_text(f.get("reason"))),
            "severity_hint": f.get("severity_hint"),
        }
        if i in (mismatch_idx or set()):
            entry["quote_mismatch"] = True
        out.append(entry)
    return out


def _user_requirements_conclusion(
    raw: Any,
    user_requirements: str,
    mismatch_idx: Optional[set[int]] = None,
) -> dict[str, Any]:
    """补充要求结论组装；「无」态（硬约束 9）：conclusions=[] 且无标记。
    引文不符逐条标记（codex P2 #345）：quote 保留+quote_mismatch=true。"""
    text = (user_requirements or "").strip()
    if not text:
        return {"requirements_text": "", "answer_given": False,
                "unanswered_note": None, "conclusions": []}
    block = raw if isinstance(raw, dict) else {}
    conclusions: list[dict[str, Any]] = []
    for i, c in enumerate(block.get("conclusions") or []):
        if not isinstance(c, dict):
            continue
        body = scorecard.scrub_forbidden(scorecard._as_text(c.get("text")))
        if not body:
            continue
        item_ids = [str(i2) for i2 in c.get("source_item_ids") or [] if i2]
        entry: dict[str, Any] = {"text": body, "tag": scorecard._as_text(c.get("tag"))}
        if item_ids:
            entry["source_item_ids"] = item_ids
        elif _span_ok(c.get("span")):
            entry["span"] = list(c["span"])
        if isinstance(c.get("quote"), str) and c.get("quote"):
            entry["quote"] = scorecard.scrub_forbidden(c["quote"])
            if i in (mismatch_idx or set()):
                entry["quote_mismatch"] = True
        conclusions.append(entry)
    return {
        "requirements_text": text,
        "answer_given": bool(block.get("answer_given")) or bool(conclusions),
        "unanswered_note": None,
        "conclusions": conclusions,
    }


# ---------- 降级链（老钱第 8 件全款——新写，不碰现行评分降级路径） ----------


def _rule_fallback(
    entries: list[dict[str, Any]],
    roster_ids: list[str],
    *,
    reason: str,
    run_meta: dict[str, Any],
    counters: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """整卷回退：tier_source=rule_fallback、条目档位回退规则档位、
    total/reference_score 置 null、临时总评≠未见实质风险、extra_findings 置空、
    补充要求明示未作答、overall_reason 程序回填固定句不得为空。"""
    counter = counters or _zero_counters()
    hardline_count = 0
    out_items: list[dict[str, Any]] = []
    tier_signals: list[str] = []
    for entry in entries:
        facts = entry.get("facts") or []
        kinds = {str(f.get("fact_type") or "") for f in facts}
        hit = any(f.get("rule_class") == "hardline" and f.get("fact_type") in _HARDLINE_KINDS
                  for f in facts)
        hardline_count += 1 if hit else 0
        if hit:
            tier_signals.append("红线")  # 硬红线命中→临时总评风险很大（冻结映射 v1）
        rule_status = entry.get("engine_status")
        # rule_status=null（引擎未出项）按事实形态回退：absent/keyword_hit→未找到，
        # 命中形态→需关注（硬约束 8 降级显示口径）
        if rule_status is None:
            rule_status = "未找到" if (kinds <= {"absent", "keyword_hit"}) else "需关注"
        has_blank = any(f.get("fact_type") == "blank" for f in facts)
        mapped = "需关注" if has_blank else None
        model_status = mapped if mapped is not None else rule_status
        if rule_status in ("需关注", "未找到", "红线"):
            tier_signals.append(rule_status)
        # 仅留白映射需关注（引擎原值通过）不抬档——折算仍为「有几处要留心」
        # （映射严格视图层：不进封顶不改分，同样不改临时总评档）
        out_items.append({
            "item_id": str(entry.get("id") or ""),
            "facts": [{
                "kind": str(f.get("fact_type") or ""),
                "span": ([f["span_start"], f["span_end"]]
                         if f.get("span_start") is not None and f.get("span_end") is not None else None),
                "quote": str(f.get("quote") or ""),
                "locator": str(f.get("locator") or ""),
                "note": str(f.get("source") or ""),
                "rule_class": str(f.get("rule_class") or ""),
                "rule_id": f.get("rule_id"),
                "primary": bool(f.get("primary")),
                "present": bool(f.get("present")),  # present 必达（同上：比对分母口径）
            } for f in facts],
            "rule_status": entry.get("engine_status"),
            "rule_status_mapped": mapped,
            "model_status": model_status,
            "model_reason": "",
            "consistent": entry.get("engine_status") == model_status,
            "consistent_mapped": (mapped if mapped is not None else entry.get("engine_status")) == model_status,
            "pending_user_confirm": False,
            "user_decision": None,
            "hardline_hit": hit,
            "hardline_dispute": None,
            "upgrade_evidence": None,
            "dispute_incomplete": None,
            "upgrade_evidence_missing": None,
            "quote_mismatch": None,
            "evidence_span_missing": None,
            "evidence_span": None,
            "user_req_tagged": False,
        })
    tier = _fallback_tier(tier_signals)
    return {
        "run_meta": {**run_meta, "fallback_tier_mapping_version": FALLBACK_TIER_MAPPING_VERSION},
        "items": out_items,
        "extra_findings": [],
        "user_requirements_conclusion": {
            "requirements_text": "", "answer_given": False,
            "unanswered_note": FIXED_UNANSWERED_NOTE, "conclusions": []},
        "segments": {},
        "total": None,
        "reference_score": None,
        "tier": tier,
        "overall_reason": FIXED_FALLBACK_OVERALL.format(n=hardline_count),
        "tier_source": "rule_fallback",
        "degraded": True,
        "degrade_reason": reason,
        "counters": counter,
    }


def _fallback_tier(signals: list[str]) -> str:
    """临时总评折算（冻结映射 v1）：红线/硬红线→风险很大；需关注/未找到→
    有实质风险；仅留白映射需关注→有几处要留心；全部通过→**有几处要留心**
    （折算不得出「未见实质风险」——老钱第 8 件）。"""
    if any(s in ("红线",) for s in signals):
        return "风险很大"
    if any(s in ("需关注", "未找到") for s in signals):
        return "有实质风险"
    return "有几处要留心"


def _zero_counters() -> dict[str, int]:
    return {
        "schema_rejected_retry": 0,
        "tier_score_mismatch_blocked": 0,
        "retier_blocked_rescored": 0,
        "hardline_disputed": 0,
        "hardline_dispute_uncategorized": 0,
        "rule_attention_upgraded": 0,
        "upgrade_evidence_missing": 0,
        "hardline_dispute_incomplete": 0,
        "hardline_na_by_model": 0,
        "quote_mismatch_unresolved": 0,
        "cap_semantics_violation_clean": 0,
        "cap_semantics_violation_core": 0,
        # S2.5 修复轮增补（超出 v0.16 计数器集，比对工具需知悉）：absent 判
        # 需关注缺有效 evidence_span 的条目数——从结构非法降级通道移入条目级
        # 标记通道（复跑前最后一修），条目照常输出整卷不降级
        "evidence_span_missing": 0,
        "quote_mismatch_rejected": 0,
        "blank_segment_full_score_violation": 0,
    }


# ---------- LLM 调用（复用现行供应商链） ----------


def _call_llm(zhipu: Optional[str], xai: Optional[str], system: str, user: str,
              chat_fn: Optional[Any], deepseek: Optional[str] = None) -> str:
    """供应商调用（判定专用口径：**thinking 显式关闭**）。

    实证（2027-01-01，probes/layer2-s2/）：deepseek-v4-flash 在判定大 prompt
    下默认把 max_tokens 全部烧在 reasoning_tokens（finish=length、content 空、
    两次调用均空→整卷降级）。请求体 `thinking={"type":"disabled"}` 供应商
    接受：finish=stop、content 7074 字符、completion 2662 tokens。输出上限
    按费用闸节点键 `model_judgment`（NODE_MAX_OUTPUT_TOKENS 已登记）取
    llm_call_log 当前节点——调用必须在 record_node("model_judgment") 上下文
    内（pipeline 节点负责）。"""
    if chat_fn is not None:
        return chat_fn(system, user)
    if deepseek:
        from app.services import llm_client
        return llm_client.chat_completion(
            api_key=deepseek, url=llm_ask._deepseek_chat_url(),
            model=llm_ask._model_for("DEEPSEEK_MODEL", llm_ask.DEFAULT_DEEPSEEK_MODEL, "review"),
            system=system, user=user, temperature=0.3,
            timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "180")),
            thinking={"type": "disabled"})
    if zhipu:
        return llm_ask._chat_zhipu(zhipu, system, user, thinking={"type": "disabled"})
    return llm_ask._chat_xai(xai, system, user)  # type: ignore[arg-type]


def _model_name() -> str:
    """落库留痕用模型名——按 _call_llm 同一供应商优先级取实际将用的模型
    （run_meta.model 必须是实际调用供应商的模型，不留「名义 GLM」假账；
    chat_fn 在场时模型名由调用方经 model 参数传入）。"""
    if llm_ask._deepseek_key():
        return llm_ask._model_for("DEEPSEEK_MODEL", llm_ask.DEFAULT_DEEPSEEK_MODEL, "review")
    if llm_ask._zhipu_key():
        return llm_ask._model_for("GLM_MODEL", llm_ask.DEFAULT_GLM_MODEL, "review")
    if llm_ask._xai_key():
        return llm_ask._model_for("GROK_MODEL", "grok-2-latest", "review")
    return "unknown"


# ---------- 事实相容终检（硬约束 4，组装前对外暴露） ----------


def hardline_ids(entries: list[dict[str, Any]]) -> list[str]:
    """硬红线命中条目 id（按写法判：facts 存在 rule_class=hardline 的命中事实）。"""
    ids: list[str] = []
    for entry in entries:
        facts = entry.get("facts") or []
        if any(f.get("fact_type") in _HARDLINE_KINDS and f.get("rule_class") == "hardline"
               for f in facts):
            ids.append(str(entry.get("id") or ""))
    return ids


def _hardline_note(entries: list[dict[str, Any]]) -> str:
    """硬红线置顶提示行（进 system prompt；空=无命中）。"""
    ids = hardline_ids(entries)
    if not ids:
        return ""
    return ("【硬护栏置顶】以下条目存在 rule_class=hardline 的命中写法（硬红线），"
            "默认按「需关注」；你的参考分不得 ≥90；总评理由必须提到："
            + "、".join(ids))
