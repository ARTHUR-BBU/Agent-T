"""T1b 异议采纳后档位联动（老钱终审 B+A 裁决落地，2026-12-24）。

## 病灶与裁决

盲测数据卷实证：规则层误报被异议层当场纠回且法理扎实，但条目档位不变
= 纸面失真（结论说纠回了、卷面上还挂着）。铁律 3=异议**永不直接变更
档位**。老钱终审 B+A 机制：

- **B 引擎复核联动**：accepted 的 false_positive 异议只当**触发信号**
  （路由键 item_id），引擎对该条目**用自身词表独立反证复核**，复核通过
  才降档。类比审判监督：申请再审只是启动事由，改判仍须法院独立作出
  ——复核是引擎自身行为，异议不直接改档，B 不违铁律 3。
- **A 呈现标注**：改档条目附 objection_trigger 复核依据（程序透明
  ≠结论放行），条目内新增可选标记字段，不动输出 schema 结构。
- **C 否决（本模块不做）**：个案异议不得自动变全局规则候选
  （那是 rule_candidate_builder 的人工评审管道，入口不在此）。

## 实现红线（钦定两条）

① 复核输入**禁止包含**异议采纳结论——连「已采纳」标志都不给引擎：
  `apply_recheck` 的复核入参只有 item_id 路由集合 + 原条目规格（规则包
  configuration）+ 原文。异议的 quote/legal_reasoning/counter_evidence
  在 pipeline 接线处就被丢弃，只留 item_id 字符串。引擎只回答一个问题：
  「拿我自己的词表重看这份原文，我认不认这个条目原判？」
② 复核不通过 → 档位维持原判 + 留痕（recheck_attempted/recheck_result
  =maintained），不沉默降档也不硬升，审计链可回放。

## 复核通道

- **主通道**：条目规格配了 `existence_fallback.keywords`（P0-1 兜底词表，
  语义=「主词表漏识时的等价在场形态」）→ 对原文做存在性检索（复用
  checklist._existence_fallback_evidence，含目录行排除+语义闸 L1）。命中
  =引擎自身找到在场证据=复核通过。命中≠实质约定的风险由 P0-1 的 fail-safe
  语义承接：**未找到原档只保守降半档到「需关注」**（兜底词命中只证字面
  在场，不证实质安排——与 P0-1「只升档不通过」同一段法理）；**需关注
  原档（受理矩阵下 false_positive 的真实落点，如质保金被货物政策误挂）
  降到「通过」**——条目已是需关注，兜底词表命中即引擎等价形态认可，
  「保守降为需关注」等于没降，无意义。
- **次通道**：无 existence_fallback 的条目 → 用原规格完整重放
  （checklist._eval_item）。重放与原判一致=复核不通过（诚实维持——
  防御面：异议说「误报」但引擎重看还是原判，顶回来）；重放与原判不一致
  （正常不应发生，防 #209 式单路径 bug）也算通过，以重放为准。

## 评分联动

降档会改分数——这正是联动目的（分数反映纠回），不是副作用。降档释放的
强制扣分（需关注 0.4×权重 / 未找到 0.6×权重，scorecard.DEDUCTION_*）
按段回补进分段得分（封顶段权重），再按更新后的条目全量重算硬性封顶
（89/74）与总分/tier。只回补被复核释放的扣分、不碰模型给分与未受影响
分段——评分卡其余字段逐字节不动。

失败软降级：复核异常不阻断异议层主链（pipeline 侧 catch，日志留痕）。
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from app.services import scorecard
from app.services.checklist import (
    STATUS_ATTENTION,
    STATUS_NOT_FOUND,
    STATUS_PASS,
    _eval_item,
    _existence_fallback_evidence,
)

logger = logging.getLogger(__name__)

# 老钱钦定标记值：复核触发来源=异议信号（A 呈现标注）
RECHECK_BY = "objection_trigger"

# 条目内新增可选标记字段（不动输出 schema 结构；API ChecklistItemResult
# 以可选字段同步透出，旧记录无这些键=行为零变化）
KEY_ATTEMPTED = "recheck_attempted"        # True=引擎复核已尝试（含不通过留痕）
KEY_RESULT = "recheck_result"              # "downgraded" | "maintained"
KEY_BY = "recheck_by"                      # "objection_trigger"（降档条目）
KEY_BASIS = "recheck_basis"                # 复核依据（命中词+原文摘句 / 不通过原因）
KEY_ORIGINAL = "recheck_original_status"   # 原档留痕（降档条目可回放）

RESULT_DOWNGRADED = "downgraded"
RESULT_MAINTAINED = "maintained"

# 复核依据摘句的上下文窗（命中词前后各取字数，与 note 引句口径一致）
_BASIS_CONTEXT = 20


def trigger_item_ids(objections_out: Any) -> list[str]:
    """路由键提取：accepted 的 false_positive 异议的 item_id（去重保序）。

    红线①的实现锚点：本函数是异议层产物进入复核通道的**唯一**入口，
    只取 item_id 字符串——异议的引用/理由/反证等内容到这里就被丢弃，
    引擎复核拿不到任何异议结论（test_t1b 用「异议说错话仍维持原档」
    对抗断言钉死）。"""
    ids: list[str] = []
    for o in (objections_out or {}).get("objections") or []:
        if not isinstance(o, dict):
            continue
        if o.get("accepted") is True and o.get("direction") == "false_positive":
            iid = str(o.get("item_id") or "")
            if iid and iid not in ids:
                ids.append(iid)
    return ids


def _recheck_one(
    text: str, spec: Any, original_status: str
) -> tuple[bool, str]:
    """对单个条目做引擎独立反证复核。返回 (复核通过?, 依据文本)。

    输入只有原文 + 条目规格（红线①）：没有异议内容、没有「已采纳」标志。
    """
    if not isinstance(spec, dict):
        # mc 注记等不在规则包 items 里的条目：无规格可重放，诚实不通过
        return False, "复核通道不可用：条目规格不在当前规则包（含缺项注记条目）"
    fb = spec.get("existence_fallback")
    if isinstance(fb, dict) and isinstance(fb.get("keywords"), list) and fb.get("keywords"):
        # 主通道：P0-1 兜底词表存在性检索（目录行排除+语义闸 L1 同源复用）
        ev = _existence_fallback_evidence(text, fb)
        if ev is not None:
            start = max(0, int(ev["start"]) - _BASIS_CONTEXT)
            end = min(len(text), int(ev["end"]) + _BASIS_CONTEXT)
            excerpt = text[start:end].replace("\n", " ")
            return True, f"兜底词表命中「{ev['text']}」，原文摘句：「{excerpt}」"
        return False, "主通道复核不通过：兜底词表全文检索未命中"
    # 次通道：原规格完整重放（确定性，防 #209 式路径 bug 的对照面）
    replay_status = _eval_item(text, spec).get("status")
    if replay_status == original_status:
        return False, f"次通道复核不通过：规格完整重放与原判一致（{original_status}）"
    return True, (
        f"次通道复核通过：规格完整重放判定 {replay_status}，与原档 "
        f"{original_status} 不一致（以重放为准——路径缺陷防御面）"
    )


def apply_recheck(
    *,
    items: list[dict[str, Any]],
    trigger_item_ids: list[str],
    text: str,
    configuration: Optional[dict[str, Any]] = None,
    scorecard_out: Optional[dict[str, Any]] = None,
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    """B+A 联动主入口：对触发条目做引擎独立复核，降档/留痕并联动评分。

    items 原地更新（条目内新增可选键）并原样返回；评分卡仅在确有降档时
    重算（_rescore_after_recheck），否则逐字节不动。绝不 raise——调用方
    （node_objection）另有 catch 兜底。
    """
    triggers = {str(i) for i in trigger_item_ids or [] if str(i)}
    if not triggers:
        return items, scorecard_out
    spec_by_id = {
        str(it.get("id")): it
        for it in (configuration or {}).get("items") or []
        if isinstance(it, dict)
    }
    downgraded: list[tuple[dict[str, Any], str]] = []
    for item in items or []:
        if not isinstance(item, dict) or item.get("category_na"):
            continue
        iid = str(item.get("id") or "")
        if iid not in triggers:
            continue
        original_status = str(item.get("status") or "")
        if original_status not in (STATUS_ATTENTION, STATUS_NOT_FOUND):
            continue  # 通过/NA/其他档位无可纠回面，不打扰
        item["recheck_attempted"] = True
        item["recheck_original_status"] = original_status
        passed, basis = _recheck_one(text, spec_by_id.get(iid), original_status)
        item["recheck_basis"] = basis
        if not passed:
            # 红线②：不通过=维持原判+留痕，不沉默降档也不硬升
            item["recheck_result"] = RESULT_MAINTAINED
            logger.info("Objection recheck maintained item %s: %s", iid, basis)
            continue
        # 降档目标（注释=裁决口径，见模块 docstring「复核通道」节）：
        # 需关注（false_positive 真实落点）→ 通过；未找到 → 保守降半档到需关注
        # （P0-1 fail-safe 语义：兜底词命中只证字面在场不证实质约定）
        item["status"] = (
            STATUS_PASS if original_status == STATUS_ATTENTION else STATUS_ATTENTION
        )
        item["recheck_result"] = RESULT_DOWNGRADED
        item["recheck_by"] = RECHECK_BY
        downgraded.append((item, original_status))
        logger.info("Objection recheck downgraded item %s: %s -> %s (%s)",
                    iid, original_status, item["status"], basis)
    if downgraded:
        scorecard_out = _rescore_after_recheck(
            scorecard_out, items, downgraded, configuration=configuration
        )
    return items, scorecard_out


def _released_deduction(old_status: str, weight: int) -> int:
    """降档释放的强制扣分（scorecard.postprocess 同一费率表）。"""
    if old_status == STATUS_ATTENTION:
        return int(round(scorecard.DEDUCTION_ATTENTION * weight))
    if old_status == STATUS_NOT_FOUND:
        return int(round(scorecard.DEDUCTION_NOT_FOUND * weight))
    return 0


def _rescore_after_recheck(
    sc: Any,
    items: list[dict[str, Any]],
    downgraded: list[tuple[dict[str, Any], str]],
    *,
    configuration: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """评分联动：回补被复核释放的强制扣分 + 按更新后条目重算硬性封顶。

    确定性规则（与 scorecard.postprocess 同费率同口径）：
    - 受影响分段 score = min(weight, score + 释放扣分)。分段得分本就是
      min(模型分, 扣分下限地板) 被强制压下来的结果，扣分因复核纠回而消失
      时按同一费率回补——强制扣分双向代码强制，不捏造模型意见；
    - 封顶/总分/tier 按更新后全量条目重算（mc 注记是否进评分沿用
      missing_clauses_scoring 切闸，与 model_review._scoring_items 同口径）；
    - 仅确定性默认 summary 文案按新总分重写；模型评语一字不动。
    评分卡不可用/无分段（降级形态）时原样返回，不做半截改写。
    """
    if not isinstance(sc, dict) or not sc.get("available"):
        return sc
    segments = sc.get("segments")
    if not isinstance(segments, list) or not segments:
        return sc
    released: dict[str, int] = {}
    for item, old_status in downgraded:
        seg = next(
            (s for s in segments if str(s.get("key")) == str(item.get("segment") or "")),
            None,
        )
        if seg is None:
            continue
        weight = int(seg.get("weight") or 0)
        released[str(seg.get("key"))] = released.get(str(seg.get("key")), 0) + _released_deduction(
            old_status, weight
        )
    for s in segments:
        key = str(s.get("key"))
        if key in released and not s.get("na"):
            weight = int(s.get("weight") or 0)
            s["score"] = max(0, min(weight, int(s.get("score") or 0) + released[key]))
        # 自动生成段评语随复核纠回重算（模型自有评语不含该标记，一字不动）
        comment = str(s.get("comment") or "")
        if comment.startswith("存在需关注/未找到项：") and not s.get("na"):
            names = [
                str(it.get("name") or str(it.get("id") or ""))
                for it in items or []
                if str(it.get("segment") or "") == key
                and it.get("status") in (STATUS_ATTENTION, STATUS_NOT_FOUND)
            ]
            s["comment"] = ("存在需关注/未找到项：" + "、".join(names)) if names else ""
    total = sum(int(s.get("score") or 0) for s in segments)
    old_total = int(sc.get("total") or 0)
    # 硬性封顶按更新后全量条目重算（mc 切闸与 model_review 评分输入同口径）
    scoring_pool = [
        it for it in items or []
        if configuration is None
        or configuration.get("missing_clauses_scoring") is True
        or it.get("tag_source") != "missing_clause"
    ]
    hard_names: list[str] = []
    core_hard = False
    for it in scoring_pool:
        if it.get("status") in (STATUS_ATTENTION, STATUS_NOT_FOUND):
            hard_names.append(str(it.get("name") or str(it.get("id") or "")))
            if str(it.get("segment") or "") in scorecard.CORE_SEGMENTS:
                core_hard = True
    cap: Optional[int] = None
    if hard_names:
        cap = scorecard.CAP_ANY_ATTENTION
    if core_hard:
        cap = min(cap if cap is not None else 100, scorecard.CAP_CORE_ATTENTION)
    caps_applied: list[str] = []
    if cap is not None and total > cap:
        total = cap
        name_block = "".join(f"【{n}】" for n in hard_names)
        caps_applied.append(
            f"因存在{name_block}需关注/未找到项，总分已按上限 {cap} 封顶（失分不能互相抵扣）"
        )
    sc["caps_applied"] = caps_applied
    sc["total"] = total
    sc["tier"] = scorecard.tier_of(total)
    if str(sc.get("summary") or "") == f"规则结果汇总评分 {old_total} 分。":
        sc["summary"] = f"规则结果汇总评分 {total} 分。"
    return sc
