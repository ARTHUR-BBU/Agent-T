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

降档会改分数——这正是联动目的（分数反映纠回），不是副作用。受影响分段
按 scorecard.postprocess 同一费率与上限语义**整体重算**（codex #217 P1
追认制修复口径，不是增量加回——增量加回会突破剩余条目扣分上限、或在
地板从未压分时白送分，详见 _rescore_after_recheck docstring）：地板算术
调 scorecard.segment_floor（postprocess 常规评分与 T1b 复核重算共用唯一
权威实现）；复原旧扣分上限→按旧分段分与旧上限的关系判定地板是否实际
压过分→未压过分保持模型原始分上界、压过分取新上限；硬性封顶（89/74）
与总分/tier 按更新后条目全量重算。模型评语一字不动。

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
from app.services.missing_clauses import (_bare_hit, _keyword_hit,
                                          _mc_hit_forbidden, _negation_excluded)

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
KEY_ORIGINAL_NOTE = "recheck_original_note"  # 旧风险 note 留痕（P2 展示一致性）

RESULT_DOWNGRADED = "downgraded"
RESULT_MAINTAINED = "maintained"

# 复核依据摘句的上下文窗（命中词前后各取字数，与 note 引句口径一致）
_BASIS_CONTEXT = 20

# mc 复核命中词禁令（老钱批注增量建议落成引擎侧机制：未来词表扩容禁令
# 自动生效不靠人记）——实现收敛在 missing_clauses._mc_hit_forbidden（上方
# import；加载层 checklist._missing_clause_problems 与复核引擎双保险共用，
# 语义=定金整词/词首前缀 startswith 禁子串；保证金裸词泛禁+严格同义前缀/
# 共现锚定放行）。


def trigger_item_ids(objections_out: Any,
                     configuration: Any = None) -> list[str]:
    """路由键提取：accepted 异议的 item_id（去重保序）。

    红线①的实现锚点：本函数是异议层产物进入复核通道的**唯一**入口，
    只取 item_id 字符串——异议的引用/理由/反证等内容到这里就被丢弃，
    引擎复核拿不到任何异议结论（test_t1b 用「异议说错话仍维持原档」
    对抗断言钉死）。

    双方向路由（#221 codex P1 修复+#227 dot/bbu P1 收敛）：受理矩阵
    （objection._eligible_direction）里 false_positive=heuristic+需关注 有
    命中（误报→反证复核降档）；omission=existence 类（mc+普通兜底条目）。
    **omission 只对 mc 条目路由**（configuration.missing_clauses 归属白名单
    判定）：普通 existence 条目的兜底词已在 P0-1 升档时消耗过一次（判
    需关注+明示不得通过），若 accepted omission 再触发复核=**同一弱证据
    二次背书直发通过**（#221 增量复审实锤：termination/signature 兜底
    「解除/盖章」命中→改通过，违 P0-1 本意）。mc 条目词表是独立来源
    （老钱逐词签认）且落点封顶需关注，无二次背书问题。regular omission
    若未来开路须单独签认+守需关注封顶。"""
    mc_ids: set[str] = set()
    if isinstance(configuration, dict):
        for s in configuration.get("missing_clauses") or []:
            if isinstance(s, dict) and s.get("id"):
                mc_ids.add(str(s["id"]))
    ids: list[str] = []
    for o in (objections_out or {}).get("objections") or []:
        if not isinstance(o, dict):
            continue
        if o.get("accepted") is not True:
            continue
        direction = o.get("direction")
        iid = str(o.get("item_id") or "")
        if not iid or iid in ids:
            continue
        if direction == "false_positive":
            ids.append(iid)
        elif direction == "omission" and iid in mc_ids:
            ids.append(iid)
    return ids


def _recheck_one(
    text: str, spec: Any, original_status: str, is_mc: bool = False
) -> tuple[bool, str]:
    """对单个条目做引擎独立反证复核。返回 (复核通过?, 依据文本)。

    输入只有原文 + 条目规格（红线①）：没有异议内容、没有「已采纳」标志。
    is_mc=True（missing_clauses 源）→ 主通道走 _keyword_hit（A+B 共现窗
    语义，老钱 mc 批注总则）；regular 条目（items 源）→ 原通道
    _existence_fallback_evidence（P0-1 语义闸 L1）零变化。
    """
    if not isinstance(spec, dict):
        # 两条源（items+missing_clauses）都查无：诚实不通过（仅理论路径，
        # mc 复核通道接入后 mc 条目从 missing_clauses 源取到规格）
        return False, "复核通道不可用：条目规格不在当前规则包（含缺项注记条目）"
    if is_mc:
        # mc 复核主通道（老钱 mc 批注总则）：词分两类——同位词（等价称谓）
        # 裸匹配；要素词「A+B」共现窗（A+B 语义=同段各词都在，复用
        # _keyword_hit 主辅双轨原语：目录排除+A+B 组合+≥4 字短语纪律）。
        # 命中词过引擎侧禁令（定金前缀/保证金裸词，机制不靠人记）。
        #
        # bare 档（老钱法理分类标记，2026-12-24 实产探针 A 判例）：existence_
        # fallback.bare = 老钱签认「同位词裸收」的词（如 3 字「质保金」）——
        # 分类跟老钱的法理分类走，不是引擎字数启发；bare 词裸收不受 ≥4 字
        # 主短语启发约束（无 bare 键=零变化，yaml 未落 bare 清单前本档不激活）。
        fb = spec.get("existence_fallback") if isinstance(spec, dict) else None
        kws = fb.get("keywords") if isinstance(fb, dict) else None
        bare = fb.get("bare") if isinstance(fb, dict) else None
        if not (isinstance(kws, list) and kws) and not (isinstance(bare, list) and bare):
            return False, ("mc 复核通道就绪但权威词表未配置（老钱底稿工程照录禁增删，"
                           "词表到位即启主通道）——诚实维持")
        if isinstance(bare, list) and bare:
            ev_b = _bare_hit(text, [str(w) for w in bare])
            if ev_b is not None:
                kw = str(ev_b.get("keyword") or "")
                if _negation_excluded(text, int(ev_b["start"])):
                    return False, (f"主通道命中被否定守卫拦截：命中词「{kw}」紧邻"
                                   "否定前缀=明确排除不构成在场证据（老钱 F2/F4 口径，"
                                   "误纠即把明示弃权写成在场）")
                if _mc_hit_forbidden(kw):
                    return False, (f"主通道命中被禁令拦截：命中词「{kw}」含定金前缀"
                                   "或保证金裸词（老钱红线，词表扩容自动生效）")
                start = max(0, int(ev_b["start"]) - _BASIS_CONTEXT)
                end = min(len(text), int(ev_b["end"]) + _BASIS_CONTEXT)
                excerpt = text[start:end].replace("\n", " ")
                return True, f"词表同位裸收命中「{kw}」，原文摘句：「{excerpt}」"
        if isinstance(kws, list) and kws:
            ev = _keyword_hit(text, kws)
            if ev is not None:
                kw = str(ev.get("keyword") or "")
                if _negation_excluded(text, int(ev["start"])):
                    return False, (f"主通道命中被否定守卫拦截：命中词「{kw}」紧邻"
                                   "否定前缀=明确排除不构成在场证据（老钱 F2/F4 口径，"
                                   "误纠即把明示弃权写成在场）")
                if _mc_hit_forbidden(kw):
                    return False, (f"主通道命中被禁令拦截：命中词「{kw}」含定金前缀"
                                   "或保证金裸词（老钱红线，词表扩容自动生效）")
                start = max(0, int(ev["start"]) - _BASIS_CONTEXT)
                end = min(len(text), int(ev["end"]) + _BASIS_CONTEXT)
                excerpt = text[start:end].replace("\n", " ")
                cooccur = "共现" if ev.get("cooccur") else "同位"
                return True, f"词表{cooccur}命中「{kw}」，原文摘句：「{excerpt}」"
        return False, "主通道复核不通过：mc 兜底词表全文检索未命中"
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
    # mc 复核通道（老钱四项签认 2026-12-24）：spec 双源查表——规则条目
    # （cfg.items）+ 缺项注记条目（cfg.missing_clauses）。mc 条目此前查无
    # 规格=复核诚实不通过（实产探针 P1 卡点），现接入同通道：mc spec 携带
    # existence_fallback 词表（老钱底稿、工程照录禁增删）即走主通道；
    # 词表位留空=次通道重放（同正则必同判，诚实 maintained 等词表到位）。
    spec_by_id = {
        str(it.get("id")): it
        for it in (configuration or {}).get("items") or []
        if isinstance(it, dict)
    }
    mc_spec_by_id = {
        str(it.get("id")): it
        for it in (configuration or {}).get("missing_clauses") or []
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
        is_mc = iid in mc_spec_by_id
        spec = mc_spec_by_id.get(iid) if is_mc else spec_by_id.get(iid)
        passed, basis = _recheck_one(text, spec, original_status, is_mc=is_mc)
        item["recheck_basis"] = basis
        if not passed:
            # 红线②：不通过=维持原判+留痕，不沉默降档也不硬升
            item["recheck_result"] = RESULT_MAINTAINED
            logger.info("Objection recheck maintained item %s: %s", iid, basis)
            continue
        # 降档目标（注释=裁决口径，见模块 docstring「复核通道」节）：
        # 需关注（false_positive 真实落点）→ 通过；未找到 → 保守降半档到需关注
        # （P0-1 fail-safe 语义：兜底词命中只证字面在场不证实质约定）
        # mc 条目同分支落点（老钱③签认）：mc 词表命中只证制度字面在场，
        # 比例/返还/期限实质完整性正则通道无力判断——封顶需关注**永不直达
        # 通过**（升通过=让词表匹配背书法律实质判断，越权违「不盖章」红线）；
        # 「实质完整→通过」属于未来完整条款解析路径，不归本通道。
        # mc 封顶钳（2026-12-25 测试线实产③问钉出的潜在越权）：mc 条目若
        # 原档已是需关注，复核通过也维持需关注+maintained（已达封顶，复核
        # 确认在场），不得走 PASS 分支。可达性口径更正（老钱 2026-12-27
        # C3 定向确认）：引擎初次出条确实只出未找到/红线，但需关注态 mc
        # 在生产**可达**——第 277 行下方分流把纠回成功的缺失条款降半档为
        # 需关注，该条目再被异议时即落入本钳（并非「此态当前不可达」）
        if is_mc and original_status == STATUS_ATTENTION:
            item["recheck_result"] = RESULT_MAINTAINED
            item["recheck_basis"] = f"已达需关注封顶（老钱③：mc 词表命中永不直达通过），复核确认在场——{basis}"
            logger.info("Objection recheck capped item %s: 需关注已封顶，维持", iid)
            continue
        item["status"] = (
            STATUS_PASS if original_status == STATUS_ATTENTION else STATUS_ATTENTION
        )
        item["recheck_result"] = RESULT_DOWNGRADED
        item["recheck_by"] = RECHECK_BY
        # P2 展示一致性（codex #217）：旧 note 是风险文案，app.js/report.py
        # 直接渲染 note——降档后保留原文进 recheck_original_note（审计），
        # 新 note 写复核纠回说明（原判定+依据），消费方零改动即显示新文案
        item["recheck_original_note"] = str(item.get("note") or "")
        item["note"] = (
            f"引擎复核纠回（原判定：{original_status}）——{basis}"
        )[:200]
        downgraded.append((item, original_status))
        logger.info("Objection recheck downgraded item %s: %s -> %s (%s)",
                    iid, original_status, item["status"], basis)
    if downgraded:
        scorecard_out = _rescore_after_recheck(
            scorecard_out, items, downgraded, configuration=configuration
        )
    return items, scorecard_out



def _mc_deduction_rate(item: dict[str, Any], status: str) -> float:
    """条目扣分费率（F5 回补上限与 ledger 共用）：与 scorecard.segment_floor
    分流口径同源——mc 条目按归属表逐条 coef（切闸只作用未找到态：需关注
    维持现行轻费率），其余走通用费率。通过/其他档位=0。"""
    if status == "需关注":
        return 0.4
    if status == "未找到":
        if item.get("tag_source") == "missing_clause":
            sw = item.get("score_weight")
            if sw == "none":
                # #228 follow-up：注记档零费率（none 不进扣分面，与其不进
                # 评分池一致——原兜底漏网会虚增释放额）
                return 0.0
            if sw is not None:
                try:
                    return float(sw)
                except (TypeError, ValueError):
                    pass
        return 0.6
    return 0.0


def _rescore_after_recheck(
    sc: Any,
    items: list[dict[str, Any]],
    downgraded: list[tuple[dict[str, Any], str]],
    *,
    configuration: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """评分联动：受影响分段按 postprocess 同一逻辑**整体重算**（codex #217
    P1 追认制修复，取代初版增量加回——增量加回有两处越界：

    ① 条目与剩余风险同段时，加回会突破该段**剩余**条目的扣分上限
      （权重 20 段 3 条需关注=0 分，清 1 条按加法得 8 分，但剩 2 条上限
      只允许 4 分）；
    ② 原模型分本就低于旧扣分上限时（地板从未实际压到它），按名义扣分
      加回=白送分。

    整体重算口径（与 postprocess 同费率同上限语义——**同一套函数**：
    地板算术调 scorecard.segment_floor，postprocess 常规评分与 T1b 复核
    重算共用唯一权威实现，无平行实现）：
    - 复原旧扣分上限 floor_old（按复核**前**各条目档位——降档条目用
      recheck_original_status 留痕，其余条目用现档）与新上限 floor_new
      （按复核后现档）；
    - 旧分段分 < floor_old：地板从未实际压分，模型原始分=旧分段分 →
      新分=旧分段分（保持模型原始分上界，不白送）；
    - 旧分段分 ≥ floor_old（地板实际压过分）：模型原始分不可复原但
      ≥floor_old → 新分=floor_new（剩余条目重新套扣分上限，既不突破
      剩余风险上限，也如实恢复被复核释放的强制扣分——强制扣分双向
      代码强制，不捏造模型意见）。
    未受影响分段逐字节不动；封顶/总分/tier 按更新后全量条目重算（mc
    注记是否进评分沿用 missing_clauses_scoring 切闸，与
    model_review._scoring_items 同口径；mc 只做段内扣分、不进全局
    89/74 封顶名单与默认评语名单——与常规路径 scorecard.postprocess
    的 continue 语义对齐，老钱 2026-12-27 裁定）；仅确定性默认 summary
    文案按新总分重写，模型评语一字不动。评分卡不可用/无分段（降级形
    态）时原样返回，不做半截改写。
    """
    if not isinstance(sc, dict) or not sc.get("available"):
        return sc
    segments = sc.get("segments")
    if not isinstance(segments, list) or not segments:
        return sc
    # mc 切闸（与 model_review._scoring_items 同口径）：pool 是**唯一评分输入**
    # （floor 分流共用；全局硬封顶 hard_names 与默认扣分评语 names 在 pool 之
    # 上再排 mc，见下方两处分流注记）——
    # #228 follow-up（bbu 反例 2026-12-27 第二轮）：原实现在 flag-on 时 pool
    # 不排 none 档，导致 473-489 全局硬封顶把注记档未找到计入 hard_names
    # （满分卷被误压 74 封顶）+458-467 默认评语混入注记条目。修复：开闸态
    # 同样排除 none 档（与 _scoring_items 只排 'none' 精确对齐）；configuration
    # 为 None（仅测试直调路径，生产 pipeline 恒传 snapshot）按关闸保守口径。
    flag_on = bool(configuration) and configuration.get("missing_clauses_scoring") is True
    scoring_pool = [
        it for it in items or []
        if it.get("tag_source") != "missing_clause"
        or (flag_on and it.get("score_weight") != "none")
    ]
    affected = {str(it.get("segment") or "") for it, _old in downgraded}
    for s in segments:
        key = str(s.get("key"))
        if key in affected and not s.get("na"):
            weight = int(s.get("weight") or 0)
            if weight > 0:
                statuses_orig: list[str] = []
                statuses_now: list[str] = []
                mc_orig: list[tuple[str, float]] = []
                mc_now: list[tuple[str, float]] = []
                for it in scoring_pool:
                    if str(it.get("segment") or "") != key:
                        continue
                    st_now = str(it.get("status") or "")
                    st_orig = str(it.get("recheck_original_status") or st_now)
                    if it.get("tag_source") == "missing_clause":
                        # mc 分流（T2 归属表逐条档位，与 postprocess 同口径）
                        # #228 follow-up（bbu 反例 2026-12-27）：注记档（none）
                        # 不进复核评分池——原 397 行兜底 `else 0.6` 把下面的
                        # None 打回 0.6，none 排除被自己的 fallback 杀死；
                        # 对齐 _scoring_items：只排 'none'，缺省 None 存量条目
                        # 照旧 0.6 进池（不越权改缺省语义）
                        if it.get("score_weight") == "none":
                            continue
                        coef = _mc_deduction_rate(it, "未找到")
                        mc_now.append((st_now, coef))
                        mc_orig.append((st_orig, coef))
                        continue
                    statuses_now.append(st_now)
                    statuses_orig.append(st_orig)
                # 地板算术与 postprocess 同源：scorecard.segment_floor 唯一实现
                # （带 mc 逐条档位+段内 60% 封顶）
                floor_old = scorecard.segment_floor(weight, statuses_orig, mc_orig or None)
                floor_new = scorecard.segment_floor(weight, statuses_now, mc_now or None)
                old_score = int(s.get("score") or 0)
                if old_score < floor_old:
                    s["score"] = old_score  # 地板从未实际压分：模型原始分上界
                else:
                    # F5 老钱方案 b（2026-12-25 签认）：回补=不当得利返还，
                    # 上限=min(整段重算地板, 旧分+本次释放费率)——原判不可复原
                    # 时不得当满分恢复；虚增比误扣更伤基准可信度
                    released = 0.0
                    released_names: list[str] = []
                    for it, old_st in downgraded:
                        if str(it.get("segment") or "") != key:
                            continue
                        rate = max(
                            0.0,
                            _mc_deduction_rate(it, old_st)
                            - _mc_deduction_rate(it, str(it.get("status") or "")),
                        )
                        released += rate * weight
                        released_names.append(str(it.get("name") or it.get("id")))
                    new_score = int(round(min(float(floor_new), old_score + released)))
                    capped_by_f5 = new_score < floor_new
                    s["score"] = new_score
                    # 留痕四元组（old_score/释放条目/费率/上限取值结果）——
                    # 回补是用户可感知变动，不许静默（老钱落码附一条）
                    sc.setdefault("rescore_ledger", []).append({
                        "segment": key,
                        "old_score": old_score,
                        "released_items": released_names,
                        "released_rate": round(released, 4),
                        "floor_new": floor_new,
                        "applied": new_score,
                        "cap_source": "F5 有据上限" if capped_by_f5 else "整段重算",
                    })
                    # 异议回复可见：降档条目 note 追加评分联动一行
                    for it, _old in downgraded:
                        if str(it.get("segment") or "") != key:
                            continue
                        it["note"] = (str(it.get("note") or "")
                                      + f"；评分联动：{key} 段 {old_score}→{new_score} 分"
                                      f"（释放 {len(released_names)} 条费率 {round(released, 2)}，"
                                      f"{'F5 有据上限' if capped_by_f5 else '整段重算'}）")[:300]
        # 自动生成段评语随复核纠回重算（模型自有评语不含该标记，一字不动）
        # mc 封顶路径一致性（老钱读码发现 2026-12-27，以常规路径为准）：
        # scorecard.postprocess（常规路径）的默认评语名单 seg_hard_names 在 mc
        # 分流处 continue，不含 mc 条目名——此处对齐：mc 不进默认评语名单
        # （只做段内扣分，不点名；否则用户会看到常规路径从未提示过的 mc 名）
        comment = str(s.get("comment") or "")
        if comment.startswith("存在需关注/未找到项：") and not s.get("na"):
            names = [
                str(it.get("name") or str(it.get("id") or ""))
                for it in scoring_pool
                if str(it.get("segment") or "") == key
                and it.get("tag_source") != "missing_clause"
                and it.get("status") in (STATUS_ATTENTION, STATUS_NOT_FOUND)
            ]
            s["comment"] = ("存在需关注/未找到项：" + "、".join(names)) if names else ""
    total = sum(int(s.get("score") or 0) for s in segments)
    old_total = int(sc.get("total") or 0)
    # 硬性封顶按更新后全量条目重算。
    # mc 封顶路径一致性（老钱读码发现 2026-12-27，裁决口径=以常规路径为准）：
    # 明文口径=老钱 2026-12-27 意见书（.scratch-laneC/laoqian-229-confirm.md）
    # 第二节第 2 条「以常规路径为准，mc 只做段内扣分、不触发全局封顶」；
    # 沉默证据=T2 开工卡（.scratch-laneC/t2-open-card.md）第二节施工内容
    # 第 2 条只设段内 60% 封顶，全文无 mc 进全局 89/74 名单的明文。
    # 代码对齐面：scorecard.postprocess（常规路径）463-477 行 mc 进段内
    # 扣分表后 continue——不入 seg_hard_names（全局名单）也不触发 core 段
    # 判定；缺省 None 存量条目虽按 0.6 进池，同样按 tag_source 在此排除
    # （口径跟条目身份走，不跟档位走；关闸态 mc 本就不在池，行为不变）。
    hard_names: list[str] = []
    core_hard = False
    for it in scoring_pool:
        if it.get("tag_source") == "missing_clause":
            continue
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
