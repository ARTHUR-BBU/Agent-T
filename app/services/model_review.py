"""M3.5 merged model pass: scorecard + targeted blind-spot.

调用结构（阶段 1.2 起废除「最多一次批量 LLM 调用」旧约束）：
- 短合同（≤ MAX_CONTRACT_CHARS）：单次合并调用（评分+补盲同 payload），与
  历史版本逐字节一致——现有全部测试 fixture 走此路径。
- 长合同（> MAX_CONTRACT_CHARS）：map-reduce 分段阅读——每块一次 map 调用
  产出观察素材（≤ LLM_REVIEW_MAX_SEGMENTS 块，默认 4，不重试），再一次
  reduce 汇总调用（复用既有 system prompt 与输出 schema，禁语重试/降级/
  封顶全链不变）。补盲候选仍由 reduce payload 承载、_quote_supported 对
  全文校验（blind_spot 零改动）。

Entry: run_model_review(text, items, policies, category, chat_fn=None).

Gating matrix (tests assert all of these):
- BLIND_SPOT_ENABLED=false → scorecard still produced; zero 补盲 payload.
- no LLM key → scorecard unavailable(no_llm_key) + blind skipped(no_llm_key).
- rule items empty → scorecard unavailable (有规则结果才出分).
- forbidden phrase hit → retry once; second hit → degrade to score-only.
- budget exhausted → unavailable(budget_exceeded)（阶段 0.5，软降级同 llm_error）.
"""
from __future__ import annotations

from app.services.owned_llm_transport import OwnedTransportError, enabled as owned_llm_enabled

import logging
import os
from typing import Any, Optional

from app.services.reason_codes import Reason
from app.services import blind_spot, llm_ask, scorecard

logger = logging.getLogger(__name__)

# 分段阅读块数上限（env 调用时点读取，垃圾值回退默认——项目惯例）
DEFAULT_MAX_SEGMENTS = 4


def _max_segments() -> int:
    raw = (os.getenv("LLM_REVIEW_MAX_SEGMENTS", "") or "").strip()
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_MAX_SEGMENTS
    return n if n >= 1 else DEFAULT_MAX_SEGMENTS


def _mc_scoring_enabled(rule_config: Optional[dict[str, Any]]) -> bool:
    """扣分切闸 §四：cfg missing_clauses_scoring 是否显式开启（默认关）。"""
    return (rule_config or {}).get("missing_clauses_scoring") is True


def _scoring_items(items: list[dict[str, Any]],
                   rule_config: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """评分输入隔离（P1-07）+ 扣分切闸 §四（盲测整改）。

    默认：missing_clause 注记不进评分输入（过渡期口径，行为不变）。
    cfg missing_clauses_scoring=true → mc 注记整体进评分（未找到/需关注走
    既有段位扣分下限；红线 mc 条目的扣分权重待老钱归属表终签后在配置层
    定义，机制不写死）。"""
    if _mc_scoring_enabled(rule_config):
        # T2 归属表：注记条目（score_weight=none）不进扣分面（38 条放行 31，
        # 7 条注记只提示不伤总分——老钱终签）；无 score_weight 的存量 mc
        # 条目照旧进（现行 0.6 费率兜底在 segment_floor 分流侧）
        return [i for i in items
                if i.get("tag_source") != "missing_clause"
                or i.get("score_weight") != "none"]
    return [i for i in items if i.get("tag_source") != "missing_clause"]


def run_model_review(
    *,
    text: str,
    items: list[dict[str, Any]],
    policies: list[str] | None = None,
    category: str = "procurement",
    chat_fn: Optional[Any] = None,
    map_chat_fn: Optional[Any] = None,
    clause_index: Optional[dict[str, Any]] = None,
    budget: Optional[Any] = None,
    rule_config: Optional[dict[str, Any]] = None,
    user_requirements: str = "",
) -> dict[str, Any]:
    """Run the merged pass. Returns scorecard + blind halves.

    Never mutates rule item statuses. Score is advisory only.
    """
    if owned_llm_enabled() and (chat_fn is not None or map_chat_fn is not None):
        raise OwnedTransportError("账户模型模式不允许自定义发送器")
    blind_on = blind_spot.is_blind_spot_enabled()

    # P1-07 过渡期评分隔离（codex 2026-12-22）：mc 注记只进展示/报告，
    # 不进模型评分输入（提示词要求「存在未找到的段落不得给满分」——过渡期
    # 暂不计分的维度提前进 prompt=评分污染）。扣分切闸 §四：cfg
    # missing_clauses_scoring=true 显式放开（老钱归属表签认后由配置启用，
    # 默认关=过渡期行为不变，不许依赖"碰巧无 segment"）
    scoring_items = _scoring_items(items, rule_config)

    result: dict[str, Any] = {
        "scorecard": scorecard.unavailable("not_attempted"),
        "blind_candidates": [],
        "blind_skipped_messages": [],
        "blind_skipped_reason": None,
        "blind_enabled": blind_on,
    }

    if not scorecard.has_rule_results(scoring_items):
        result["scorecard"] = scorecard.unavailable("no_rule_results")
        return result

    deepseek = llm_ask._deepseek_key()
    zhipu = llm_ask._zhipu_key()
    xai = llm_ask._xai_key()
    if not deepseek and not zhipu and not xai and chat_fn is None:
        result["scorecard"] = scorecard.unavailable(Reason.NO_LLM_KEY.value)
        result["blind_skipped_reason"] = "no_llm_key" if blind_on else None
        return result

    # P2-1 条款间一致性扫描（盲测整改「最重」项）：同一事项多条款数值/期限
    # 互斥的规则对扫描（纯函数零 LLM，PRD 指定口径）——发现进结果面交下游
    # 报告/详情呈现，不下发档位不改分（观察素材，铁律 3 同构）。
    # 位置在 LLM 可用性/评分配置门槛之前（codex P2 整改）：纯规则扫描不
    # 应被「无 Key/无评分配置」短路——有互斥条款但没配模型的卷同样要扫
    try:
        from app.services.consistency_scan import scan_clauses
        result["consistency_findings"] = scan_clauses(text or "")
    except Exception:  # noqa: BLE001 — 扫描故障不吞主流程
        result["consistency_findings"] = []

    segments = scorecard.load_scorecard_config(category, configuration=rule_config)["segments"]
    if not segments:
        # 旧品类没配 scorecard: 块 → 评分未开通，且不浪费 LLM 调用
        result["scorecard"] = scorecard.unavailable("no_scorecard_config")
        return result

    # —— 路径选择：≤6000 字走历史单调用路径（逐字节保留）；超长走分段阅读 ——
    observations: list[dict[str, Any]] = []
    map_gap_ids: list[str] = []
    coverage: Optional[dict[str, Any]] = None
    chunks_total = chunks_ok = 0  # 非 segmented 路径不引用；初始化消 Unbound
    segmented = len(text or "") > scorecard.MAX_CONTRACT_CHARS
    if segmented:
        observations, map_gap_ids, chunks_ok, chunks_total, coverage = _run_map_pass(
            text or "", scoring_items, policies or [], clause_index,
            deepseek, zhipu, xai, chat_fn, map_chat_fn, budget,
        )
        if chunks_ok == 0:
            # map 全败（异常/解析失败）：可用性优先于覆盖 → 回退头尾采样单调用。
            # 注意与「解析成功但无风险观察」区分——后者是合法结果，照走 reduce。
            # 覆盖仍明示 limited（可信度 P1：回退头尾采样 ≠ 读完全文）
            logger.warning("Segmented map pass produced nothing; falling back to clipped single call")
            segmented = False
            if coverage is not None:
                coverage = scorecard.coverage_from_plan(
                    {
                        "original_chars": coverage.get("original_chars") or len(text or ""),
                        "chars_covered": 0,
                        "unread_ranges": coverage.get("unread_ranges") or [],
                        "truncation_reason": coverage.get("truncation_reason"),
                        "chunks_planned": coverage.get("chunks_total") or chunks_total,
                        "fully_covered": False,
                    },
                    chunks_reviewed=0,
                    reason=Reason.MAP_FAIL_FALLBACK.value,
                )

    # P2-4 数值主张复算闸：观察层倍数主张对照合同复算，不符打回（标记
    # numeric_mismatch+审计账，不删除——铁律 3 同构）。分段路径在 reduce
    # 前过闸（map 观察即将进汇总）；单调用路径无独立观察（模型直接打分），
    # 依赖评分层禁语+postprocess，不在本闸射程
    numeric_ledger: list[dict[str, Any]] = []
    if segmented and observations:
        from app.services.numeric_recheck import apply_gate
        observations, numeric_ledger = apply_gate(observations, text or "")
        if numeric_ledger:
            result["numeric_recheck_ledger"] = numeric_ledger

    if segmented:
        system = scorecard.build_system_prompt(segments, policies or [])
        user = scorecard.build_reduce_user_prompt(
            scoring_items, scorecard.format_observations(observations)
        )
    else:
        system = scorecard.build_system_prompt(segments, policies or [])
        user = scorecard.build_user_prompt(text or "", scoring_items)

    # 卡 A（用户补充要求入口，战略令 2026-12-27）：none 态零注入——block 为
    # 空串时 user 与无此功能时逐字节相同；text 态独立块尾拼（自带声明行+
    # BEGIN/END 标记，用户文本永不进 system 指令区）
    from app.services.user_requirements import (
        build_user_requirements_block,
        normalize_user_requirements,
    )
    _block = build_user_requirements_block(normalize_user_requirements(user_requirements))
    if _block:
        user = user + "\n\n" + _block

    # 预算检查点（阶段 0.5）：调用前扣减，耗尽走软降级（同 llm_error 形态，
    # 不硬失败）。重试前同样检查——「第 1 次成功、重试时预算尽」也正确降级
    if budget is not None and not budget.try_consume():
        logger.warning("Model-review skipped: LLM budget exhausted")
        result["scorecard"] = scorecard.unavailable(Reason.BUDGET_EXCEEDED.value)
        result["blind_skipped_reason"] = "budget_exceeded" if blind_on else None
        return result

    try:
        raw = _call_llm(zhipu, xai, system, user, chat_fn, deepseek=deepseek)
    except OwnedTransportError:
        raise
    except Exception:  # noqa: BLE001
        # reason 只给固定码：exc 含供应商 URL/响应体，会经 API 和 docx 报告外泄（肉饼门禁 P2-2）
        logger.exception("Model-review LLM error")
        result["scorecard"] = scorecard.unavailable(Reason.LLM_ERROR.value)
        return result

    payload = scorecard.parse_model_payload(raw)
    degraded = False

    # 禁语命中或解析失败 → 重试一次（更严格提醒）；再命中 → 降级为仅展示分数
    if payload is None or scorecard.check_forbidden(_scorecard_text(payload)):
        retry_system = system + "\n\n【再次提醒】上一轮输出包含禁止表述或结构错误。重新输出，严禁出现任何整体性背书/推翻规则档位的表述，只输出 JSON。"
        if budget is not None and not budget.try_consume():
            logger.warning("Model-review retry skipped: LLM budget exhausted")
            result["scorecard"] = scorecard.unavailable(Reason.BUDGET_EXCEEDED.value)
            return result
        try:
            raw = _call_llm(zhipu, xai, retry_system, user, chat_fn, deepseek=deepseek)
        except OwnedTransportError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Model-review retry LLM error")
            result["scorecard"] = scorecard.unavailable(Reason.LLM_ERROR.value)
            return result
        payload = scorecard.parse_model_payload(raw)
        if payload is None:
            result["scorecard"] = scorecard.unavailable(Reason.PARSE_FAILED.value)
            return result
        if scorecard.check_forbidden(_scorecard_text(payload)):
            degraded = True

    # F03：坏类型不得抛穿整次审查；受控降级，规则结果保留在 pipeline state
    try:
        final = scorecard.postprocess(payload, scoring_items, segments)
    except (TypeError, ValueError, OverflowError, AttributeError):
        logger.exception("Model-review postprocess failed on malformed payload")
        result["scorecard"] = scorecard.unavailable(Reason.INCOMPLETE_MODEL_OUTPUT.value)
        return result
    if degraded or not scorecard.naming_complete(
            final, scoring_items,
            include_missing_clauses=_mc_scoring_enabled(rule_config)):
        final = scorecard.degrade_to_score_only(final)
        if final.get("incomplete"):
            final["reason"] = final.get("reason") or "incomplete_model_output"
    # 覆盖明示（外部审计二轮 + 可信度 P1）：截断/抽样/map 失败/预算耗尽
    # 一律 limited=true；仅原文计划全覆盖且块全部审阅成功才 limited=false
    if coverage is not None:
        final["coverage"] = coverage
    elif segmented:
        final["coverage"] = {
            "chunks_total": chunks_total,
            "chunks_reviewed": chunks_ok,
            "limited": True if chunks_ok < chunks_total else False,
        }
    result["scorecard"] = final

    # ---- candidates half (定向补盲 v2) ----
    # 分段路径：map 观察点名的缺口并入靶点（中段条款的「通过但表述弱」也值得补盲）
    named_ids = _named_gap_ids(payload) + map_gap_ids
    if not blind_on:
        result["blind_skipped_reason"] = None
        return result

    # P1-07 复验补口：定向补盲同样只认规则条目（mc 不进补盲靶点）
    gaps = blind_spot.select_target_gaps(scoring_items, named_ids)
    if not gaps:
        return result

    raw_cands = (payload or {}).get("candidates") if payload else None
    if not isinstance(raw_cands, list):
        raw_cands = []
    candidates, skipped = blind_spot.normalize_candidates(
        raw_cands,
        text or "",
        gaps,
        named_source_ids=set(named_ids),
    )
    result["blind_candidates"] = candidates
    result["blind_skipped_messages"] = skipped
    return result


def _run_map_pass(
    text: str,
    items: list[dict[str, Any]],
    policies: list[str],
    clause_index: Optional[dict[str, Any]],
    deepseek: Optional[str],
    zhipu: Optional[str],
    xai: Optional[str],
    chat_fn: Optional[Any],
    map_chat_fn: Optional[Any],
    budget: Optional[Any],
) -> tuple[list[dict[str, Any]], list[str], int, int, dict[str, Any]]:
    """map 阶段：按块阅读产出观察素材。

    - 每块调用前预算检查，耗尽即停（已收观察直接进 reduce，reduce 额度优先）
    - 单块失败（异常/解析失败）不重试、跳过继续（延迟护栏，2026-09-07 教训）
    - 返回 (observations, gap ids, chunks_ok, chunks_total, coverage)
    """
    chunks, plan_meta = scorecard.build_review_plan(text, clause_index, max_segments=_max_segments())
    if not chunks:
        empty = scorecard.coverage_from_plan(plan_meta, chunks_reviewed=0, reason="error")
        return [], [], 0, 0, empty
    system = scorecard.build_map_system_prompt(policies)
    total = len(chunks)
    observations: list[dict[str, Any]] = []
    gap_ids: list[str] = []
    chunks_ok = 0
    stop_reason: Optional[str] = None
    for part_no, chunk in enumerate(chunks, start=1):
        # 预算预留：给 reduce 留最后 1 次额度（remaining()==-1 表示不限）——
        # 否则段数调大时 map 会把预算吃光，长合同评分卡恒 unavailable（门禁 P3）
        if budget is not None:
            remaining = budget.remaining()
            if remaining >= 0 and remaining <= 1:
                logger.warning(
                    "Map pass stopped: reserving last budget credit for reduce (%d/%d chunks)", part_no - 1, total
                )
                stop_reason = "budget_exhausted"
                break
            if not budget.try_consume():
                logger.warning("Map pass stopped early: LLM budget exhausted (%d/%d chunks)", part_no - 1, total)
                stop_reason = "budget_exhausted"
                break
        user = scorecard.build_map_user_prompt(chunk, items, part_no, total)
        try:
            raw = _call_llm(zhipu, xai, system, user, map_chat_fn or chat_fn, deepseek=deepseek)
        except OwnedTransportError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Map pass chunk %d/%d LLM error; skipping chunk", part_no, total)
            continue
        parsed = scorecard.parse_map_payload(raw)
        if parsed is None:
            # 调用成功但结构错误：该块按失败计，不跳过后续块
            logger.warning("Map pass chunk %d/%d returned unparseable payload", part_no, total)
            continue
        chunks_ok += 1
        for obs in parsed:
            observations.append(obs)
            ids = obs.get("gap_item_ids")
            if isinstance(ids, list):
                gap_ids.extend(str(g) for g in ids)
    coverage = scorecard.coverage_from_plan(
        plan_meta, chunks_reviewed=chunks_ok, reason=stop_reason
    )
    return observations, gap_ids, chunks_ok, total, coverage


def _named_gap_ids(payload: Optional[dict[str, Any]]) -> list[str]:
    """Item ids the scorecard names as gaps (表述弱/缺口) — blind v2 targets."""
    if not payload:
        return []
    named: list[str] = []
    sc = payload.get("scorecard") or {}
    if not isinstance(sc, dict):
        return []
    for key in ("gap_item_ids", "named_gaps"):
        v = sc.get(key)
        if isinstance(v, list):
            named.extend(str(x) for x in v)
    segs = sc.get("segments")
    if not isinstance(segs, list):
        return named
    for s in segs:
        if isinstance(s, dict) and isinstance(s.get("gap_item_ids"), list):
            named.extend(str(x) for x in s["gap_item_ids"])
    return named


def _scorecard_text(payload: Optional[dict[str, Any]]) -> str:
    """Flatten the scorecard half for forbidden-phrase scanning."""
    if not payload:
        return ""
    sc = payload.get("scorecard") or {}
    if not isinstance(sc, dict):
        return ""
    parts = [scorecard._as_text(sc.get("summary"))]
    segs = sc.get("segments")
    if not isinstance(segs, list):
        return " ".join(parts)
    for s in segs:
        if isinstance(s, dict):
            parts.append(scorecard._as_text(s.get("comment")))
            # P2-3（#206 codex P2 整改）：bias 双向影响句同为新用户可见模型
            # 文本，必须进同一道禁语重试/降级闸——漏扫=「可以放心签署」类
            # 短语只被兜底清洗（【已过滤】），跳过了重试与降级纪律
            parts.append(scorecard._as_text(s.get("bias_impact_a")))
            parts.append(scorecard._as_text(s.get("bias_impact_b")))
    return " ".join(parts)


def _call_llm(zhipu: Optional[str], xai: Optional[str], system: str, user: str, chat_fn: Optional[Any],
              deepseek: Optional[str] = None) -> str:
    if chat_fn is not None:
        return chat_fn(system, user)
    if deepseek:
        return llm_ask._chat_deepseek(deepseek, system, user)
    if zhipu:
        return llm_ask._chat_zhipu(zhipu, system, user)
    return llm_ask._chat_xai(xai, system, user)  # type: ignore[arg-type]
