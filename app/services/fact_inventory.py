# -*- coding: utf-8 -*-
"""层 1：规则事实清单（战略令卡 B，v3.2 §二「规则退位为事实侦查层」）。

铁律：**只新增输出，不删不改任何现有判定路径**（先建后删——费率/封顶/上限/
求和等评分逻辑原样保留，退役是盲评之后的事）。判定手段（正则/词表/matcher/
existence_fallback/unless）全部复用 app/services/checklist.py 与
missing_clauses.py 的现有函数，本模块不重写任何判定。

build_fact_inventory(text, items, configuration) -> dict：

    {
      "category": str,            # 透传 configuration.category
      "category_label": str,      # 透传 configuration.label
      "entries": [                # 每个引擎条目一条
        {
          "id": str,              # 引擎条目 id（regular 与 mc 不重号，加载期校验保证）
          "name": str,
          "segment": str,
          "kind": "regular" | "missing_clause",   # mc 注记条目 tag_source 透传
          "engine_status": str,   # 引擎档位留痕（层 2 对拍/回放用，不参与判定）
          "facts": [ ... ]        # 见下方事实结构
        }, ...
      ],
      "counts": {"total": int, "present": int, "absent": int, "exempted": int}
    }

事实（fact）结构（docstring 规范——正式 Schema 层 2 一起落）：

    {
      "fact_type": "hit"            # 引擎命中的主事实（证据坐标同源）
                  | "exempted_hit"  # unless/否定上下文/豁免链保护的命中形态
                  | "superseded_hit"  # 完备型兜底（pass_fulltext_fallback）下
                                      # 风险形态在场但补全信息全文命中
                  | "blank"         # 条款在场但内容留白（P2 期限锚定旗标形态）
                  | "condition_hit" # mc 条件式红线触发（与判断同源坐标）
                  | "keyword_hit"   # mc 词表命中（词形在场，未触发条件红线）
                  | "absent",       # 未命中（缺失类）
      "present": bool,              # 命中形态在原文中是否存在
      "span_start": int | None,     # 原文绝对坐标（present=False 时为 None）
      "span_end": int | None,
      "quote": str,                 # 候选句摘句（present=False 时为 ""）
      "locator": str,               # 「第 N 行」；缺失类固定「配置词表未检出」
      "source": str,                # 事实来源判定手段留痕
      "rule_class": str,            # 命中写法的三分法类别（hardline/existence/
                                    # heuristic；复用 checklist._rule_class 从
                                    # 配置回填——层 2 按 19 条目 29 条具体写法
                                    # 判硬护栏，Schema 按 rule_class=hardline
                                    # 判 hardline_hit；mc 侧与引擎同口径恒
                                    # existence）
      "primary": bool,              # hit 事实专用：引擎按顺序首中出档的主事实
                                    # =True（档位由它承载，rule_id 透传引擎出项
                                    # 如 rent_payment#r3）；同条目其他需关注
                                    # 写法的无保护命中=False（#243 复核缺口：
                                    # 普通写法排前时不补记则硬红线事实缺席）
      ...                           # source 相关附加字段（rule_id/exempted 等）
    }

各 kind 的事实来源（全部复用现有判定，坐标与引擎同源）：
- regular 命中：引擎条目 evidence_start/end 直取（不重定位——P1-N01 铁律）；
- regular 未命中：absent 事实。若 item 配了 unless/否定敏感词表且风险形态
  原文在场但被豁免保护 → 附加 exempted_hit 事实（层 2「等价合规写法/例外
  约定」的证据面）；完备型兜底 superseded_hit 同理；
- regular 未找到 + blank_flag（期限/栏目留白）→ blank 事实（坐标复用
  matcher / blank_flag_pattern 重放取得，判定本体仍是引擎的）；
- missing_clause：引擎出项（未找到/红线）按状态出 absent / condition_hit
  事实；引擎未出项的 spec（词表命中、未触发条件）复用 _keyword_hit 出
  keyword_hit 事实——事实清单对全部 mc spec 保持完备，层 2 不需回读 ledger；
- 本类不适用（category_na / signal_gate 零信号）不出条目：没有可侦查的事实。

纯函数零 LLM；失败语义与引擎同源（非法正则=无命中留痕，不抛裸异常）。
"""
from __future__ import annotations

import os
import re
from typing import Any, Optional

from app.services.checklist import (
    STATUS_ATTENTION,
    STATUS_NOT_FOUND,
    _first_unprotected_occurrence,
    _is_toc_line_occurrence,
    _patterns_from_spec,
    _quote_from_evidence,
    _rule_class,
    _run_matcher,
)

ABSENT_LOCATOR = "配置词表未检出"

_NA_PHASE = "need_attention"
_PASS_PHASE = "pass"


def is_fact_inventory_enabled() -> bool:
    """卡 B 层 2-S1 接线开关（环境变量 FACT_INVENTORY_ENABLED）。

    默认**关闭**且生产配置不置位：关闭=清单不生成、不落流程状态、
    不进任何用户可见面（零行为变化）。开启时也只把清单写进流程状态，
    唯一消费方是 S2 判定调用（尚未开工，不预接）——禁进现有评分提示词
    （现行公式路径是盲评基线，零改动）。"""
    return os.getenv("FACT_INVENTORY_ENABLED", "").strip().lower() in {"1", "true", "on"}


def build_fact_inventory(
    text: str,
    items: list[dict[str, Any]],
    configuration: dict[str, Any],
) -> dict[str, Any]:
    """对 checklist 引擎产出条目（含 missing_clauses 注记条目）构建事实清单。

    items：run_checklist(...)["items"]（regular + mc 注记条目混排）；
    configuration：load_checklist(...) 的品类配置（供 mc spec 完备性回填与
    regular 条目的规则形态探查）。本函数不修改 items/configuration。
    """
    entries: list[dict[str, Any]] = []
    covered_mc_ids: set[str] = set()
    for item in items:
        if item.get("category_na") or item.get("status") == "本类不适用":
            continue  # 本类不适用：无事实可侦查，不出条目
        if item.get("tag_source") == "missing_clause":
            covered_mc_ids.add(str(item.get("id") or ""))
            facts = _mc_facts(text, item)
            kind = "missing_clause"
        else:
            facts = _regular_facts(
                text, item, _find_cfg_item(configuration, str(item.get("id") or "")))
            kind = "regular"
        entries.append({
            "id": item.get("id"),
            "name": item.get("name"),
            "segment": item.get("segment", ""),
            "kind": kind,
            "engine_status": item.get("status"),
            "facts": facts,
        })
    entries.extend(_uncovered_mc_entries(text, configuration, covered_mc_ids))
    return {
        "category": configuration.get("category"),
        "category_label": configuration.get("label"),
        "entries": entries,
        "counts": _count_facts(entries),
    }


# ---------- regular 条目 ----------


def _regular_facts(
    text: str,
    item: dict[str, Any],
    cfg_item: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    status = item.get("status")
    facts: list[dict[str, Any]] = []
    start = item.get("evidence_start")
    end = item.get("evidence_end")
    if start is not None and end is not None:
        # 命中事实：坐标与判断同源（引擎已算好，直接引用不重扫——P1-N01 口径）；
        # 引擎首中=主事实（primary=True，档位由它承载）；rule_id 透传引擎出项
        # （29 条写法按写法定位，主事实必须带——bbu/#243 复核增量）
        facts.append({
            **_fact("hit", True, start, end, str(item.get("quote") or ""),
                    _locator(text, start, end), _hit_source(item, status),
                    _engine_rule_class(item, "heuristic")),
            "rule_id": item.get("rule_id"),
            "primary": True,
        })
    # #243 复核缺口：引擎按顺序只取需关注首中出档，普通写法排在硬红线写法
    # 前面、两种都写了时主事实 rule_class=heuristic 而硬红线事实缺席——层 2
    # 按 29 条具体写法判硬护栏会被绕过。补记需关注规则里每一条无保护命中
    # （各带自身 rule_class 与坐标，判定原语与引擎同源；不改引擎判定）
    facts.extend(_attention_rule_facts(text, item, cfg_item))
    facts.extend(_exemption_facts(text, item, cfg_item))
    facts.extend(_superseded_facts(text, item, cfg_item))
    facts.extend(_blank_facts(text, item, cfg_item))
    if not facts:
        facts.append(_absent_fact(_engine_rule_class(item, "heuristic")))
    return facts


def _attention_rule_facts(
    text: str,
    item: dict[str, Any],
    cfg_item: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """需关注规则里**每一条**无保护命中的事实面（引擎首中之外的部分）。

    引擎只按顺序取首个需关注命中出档（判定路径零改动——先建后删铁律）；
    事实清单必须对全部需关注写法保持完备：同条目普通写法在前、硬红线写法
    在后且合同两种都写了时，硬红线写法的在场是硬护栏事实（老钱追加裁定，
    #243 复核缺口）。仅在引擎已出需关注档时补记（引擎未出档的形态由
    _exemption_facts/_superseded_facts 负责，不重复不抢戏）。"""
    if cfg_item is None or item.get("status") != STATUS_ATTENTION:
        return []
    item_id = str(cfg_item.get("id") or "")
    engine_rule_id = item.get("rule_id")
    facts: list[dict[str, Any]] = []
    for n, rule in enumerate(_phase_rules(cfg_item, _NA_PHASE)):
        rule_id = f"{item_id}#r{n}"
        if rule_id == engine_rule_id:
            continue  # 引擎首中=主事实，已按引擎坐标记录
        ev = _first_unprotected_occurrence(text, rule)
        if ev is None:
            continue
        facts.append({
            **_fact("hit", True, ev["start"], ev["end"],
                    _quote_from_evidence(text, ev),
                    _locator(text, ev["start"], ev["end"])
                    + "（引擎按顺序取首中出档，此处为该条目另一需关注写法的无保护命中，硬护栏判定按各自 rule_class 对号）",
                    _NA_PHASE, _rule_class(rule, cfg_item)),
            "rule_id": rule_id,
            "primary": False,
        })
    return facts


def _engine_rule_class(item: dict[str, Any], default: str) -> str:
    """引擎条目自带的三分法类别透传（checklist._eval_item / missing_clauses
    出项均带 rule_class）；缺省按引擎口径回落（regular=heuristic、mc=existence）。"""
    value = item.get("rule_class")
    return str(value).strip().lower() if value else default


def _hit_source(item: dict[str, Any], status: Any) -> str:
    """命中事实的判定手段留痕（与引擎分支一一对应，不重判定）。"""
    if item.get("rule_id") is None:
        if item.get("semantic_gate") is not None or status == STATUS_ATTENTION:
            return "existence_fallback"  # P0-1 兜底升档（rule_id 恒 None）
        return "not_found_branch"
    return "need_attention" if status == STATUS_ATTENTION else "pass_rules"


def _exemption_facts(
    text: str,
    item: dict[str, Any],
    cfg_item: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """unless/否定上下文/豁免链保护的命中形态（引擎未因此出需关注时）：
    风险词形在原文在场是事实——层 2 需要「例外约定/等价合规写法」的证据面
    （老钱条件①：防模型把在场判成缺失/把豁免形态当真命中）。"""
    if cfg_item is None or item.get("status") == STATUS_ATTENTION:
        return []  # 引擎已按风险出档：豁免未生效，无需补事实
    facts: list[dict[str, Any]] = []
    item_id = str(cfg_item.get("id") or "")
    for n, rule in enumerate(_phase_rules(cfg_item, _NA_PHASE)):
        if _first_unprotected_occurrence(text, rule) is not None:
            continue  # 存在无保护命中=真风险形态，由引擎主事实负责
        raw = _first_raw_occurrence(text, rule)
        if raw is None:
            continue
        facts.append({
            **_fact("exempted_hit", True, raw["start"], raw["end"],
                    _quote_from_evidence(text, raw),
                    _locator(text, raw["start"], raw["end"])
                    + "（命中形态在场，但被 unless/否定上下文/豁免规则保护，未触发风险判定）",
                    _NA_PHASE, _rule_class(rule, cfg_item)),
            "rule_id": f"{item_id}#r{n}",
            "exempted": True,
        })
    return facts


def _superseded_facts(
    text: str,
    item: dict[str, Any],
    cfg_item: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """完备型兜底（pass_fulltext_fallback）：风险形态无保护命中在先、补全
    信息全文命中在后 → 引擎未出需关注。两边形态都是事实，一并呈现。"""
    if cfg_item is None or not cfg_item.get("pass_fulltext_fallback"):
        return []
    if item.get("status") == STATUS_ATTENTION:
        return []
    facts: list[dict[str, Any]] = []
    item_id = str(cfg_item.get("id") or "")
    for n, rule in enumerate(_phase_rules(cfg_item, _NA_PHASE)):
        ev = _first_unprotected_occurrence(text, rule)
        if ev is None:
            continue  # 无保护命中不存在（豁免形态由 _exemption_facts 负责）
        facts.append({
            **_fact("superseded_hit", True, ev["start"], ev["end"],
                    _quote_from_evidence(text, ev),
                    _locator(text, ev["start"], ev["end"])
                    + "（风险形态在场，但补全信息全文命中，完备型兜底转由 pass 定档）",
                    _NA_PHASE, _rule_class(rule, cfg_item)),
            "rule_id": f"{item_id}#r{n}",
            "superseded": True,
        })
    return facts


def _blank_facts(
    text: str,
    item: dict[str, Any],
    cfg_item: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """条款在场但内容留白（P2 期限锚定 blank_flag / A2 空壳标签旗标）：
    引擎只给了旗标不给坐标，这里复用同一判定原语重放取坐标（判定本体仍是
    引擎的——空白范本口径「骨架在场、内容空白」的事实面）。"""
    if cfg_item is None or not item.get("blank_flag"):
        return []
    facts: list[dict[str, Any]] = []
    for n, rule in enumerate(_phase_rules(cfg_item, _PASS_PHASE)):
        if "matcher" in rule:
            res = _run_matcher(text, rule)
            if res.matched and res.hit_type == "blank" and res.start is not None and res.end is not None:
                facts.append(_fact(
                    "blank", True, res.start, res.end, res.evidence,
                    _locator(text, res.start, res.end)
                    + "（条款骨架在场、内容留白，签署前须填写）",
                    f"matcher:{rule.get('matcher')}", _rule_class(rule, cfg_item)))
            # 聚合伴随空白（codex P2 修复）：聚合 hit_type（anchored 等）伴随
            # 独立空白条款时，聚合结果不再吞并留白事实——按 blank_spans 恢复
            # 独立 blank 事实及其坐标（判定本体仍是引擎的，坐标同源直取）
            for bs, be, bq in res.blank_spans:
                facts.append(_fact(
                    "blank", True, bs, be, bq,
                    _locator(text, bs, be)
                    + "（条款骨架在场、内容留白，签署前须填写）",
                    f"matcher:{rule.get('matcher')}", _rule_class(rule, cfg_item)))
        elif "blank_flag_pattern" in rule:
            raw = _first_pattern_occurrence(text, str(rule["blank_flag_pattern"]))
            if raw is not None:
                facts.append(_fact(
                    "blank", True, raw["start"], raw["end"],
                    _quote_from_evidence(text, raw),
                    _locator(text, raw["start"], raw["end"])
                    + "（栏目存在但内容空白）",
                    "blank_flag_pattern", _rule_class(rule, cfg_item)))
    return facts


# ---------- missing_clause 条目 ----------


def _mc_facts(text: str, item: dict[str, Any]) -> list[dict[str, Any]]:
    status = item.get("status")
    start = item.get("evidence_start")
    end = item.get("evidence_end")
    if status == STATUS_NOT_FOUND:
        # 缺失=引擎词表全文检索（含目录排除）后无命中：present=False +
        # 「配置词表未检出」标记（措辞只陈述检索动作，不替模型下「确无」结论
        # ——卡 B 立论：规则只报事实，判定交模型）
        return [_absent_fact(_engine_rule_class(item, "existence"))]
    fact_type = "condition_hit" if status == "红线" else "hit"
    quote = str(item.get("quote") or "")
    if start is not None and end is not None:
        return [_fact(fact_type, True, start, end, quote,
                      _locator(text, start, end), "mc_condition",
                      _engine_rule_class(item, "existence"))]
    # 防御分支：引擎红线出项但无坐标（现有管线不可达，留痕不伪造坐标）
    return [{**_fact(fact_type, True, None, None, quote, "坐标缺省", "mc_condition",
                     _engine_rule_class(item, "existence")),
             "span_missing": True}]


def _uncovered_mc_entries(
    text: str,
    configuration: dict[str, Any],
    covered: set[str],
) -> list[dict[str, Any]]:
    """引擎未出项的 mc spec（词表命中、未触发条件红线→只进 ledger）：
    复用 _keyword_hit 出 keyword_hit 事实，保证事实清单对全部 mc spec 完备
    （层 2 不需回读覆盖账）。"""
    if not configuration.get("missing_clauses"):
        return []
    from app.services.missing_clauses import _keyword_hit
    entries: list[dict[str, Any]] = []
    for spec in configuration.get("missing_clauses") or []:
        if not isinstance(spec, dict):
            continue
        mc_id = str(spec.get("id") or "")
        if not mc_id or mc_id in covered:
            continue
        hit = _keyword_hit(text, [str(k) for k in spec.get("keywords") or []])
        # mc spec 无类别标注，引擎出项口径恒 existence（missing_clauses 同源）
        mc_rule_class = str(spec.get("class") or "existence").strip().lower()
        if hit is not None:
            kw = str(hit.get("keyword") or "")
            fact = _fact("keyword_hit", True, hit["start"], hit["end"],
                         text[hit["start"]:hit["end"]],
                         _locator(text, hit["start"], hit["end"])
                         + f"（词表命中「{kw}」，仅为字面检索结果，义务是否成立待模型判定）",
                         "mc_keyword", mc_rule_class)
            fact["keyword"] = kw
            # present 指词形在场（字面检索），非义务成立判定（措辞不越界，
            # bbu 反例：「乙方无需开具发票」词形在场≠开具义务在场）
            fact["note"] = "present 指词形在场（字面检索），非义务成立判定"
        else:
            fact = _absent_fact(mc_rule_class)
        entries.append({
            "id": mc_id,
            "name": spec.get("name") or mc_id,
            "segment": str(spec.get("segment") or ""),
            "kind": "missing_clause",
            "engine_status": None,  # 引擎未出项（覆盖账内命中）
            "facts": [fact],
        })
    return entries


# ---------- 原语复用（全部来自 checklist.py / missing_clauses.py） ----------


def _find_cfg_item(configuration: dict[str, Any], item_id: str) -> Optional[dict[str, Any]]:
    for cfg_item in configuration.get("items") or []:
        if isinstance(cfg_item, dict) and str(cfg_item.get("id") or "") == item_id:
            return cfg_item
    return None


def _phase_rules(cfg_item: dict[str, Any], phase: str) -> list[dict[str, Any]]:
    rules = (cfg_item.get("rules") or {}).get(phase) or []
    return [r for r in rules if isinstance(r, dict)]


def _first_pattern_occurrence(text: str, pattern: str) -> Optional[dict[str, Any]]:
    try:
        for m in re.finditer(pattern, text, flags=re.IGNORECASE | re.DOTALL):
            if _is_toc_line_occurrence(text, m.start(), m.end()):
                continue
            return {"start": m.start(), "end": m.end(), "text": m.group(0)}
    except re.error:
        pass  # 与引擎同口径：非法正则=无命中留痕（加载期已 fail-closed）
    return None


def _first_raw_occurrence(text: str, rule: dict[str, Any]) -> Optional[dict[str, Any]]:
    """规则原始形态（未套豁免保护）的首个原文出现——仅作豁免形态探查，
    判定权威仍是 _first_unprotected_occurrence。all_of 须全 conjunct 在场
    （缺 conjunct 的单边词形不是规则要找的风险形态，不进事实清单）。"""
    top = {k: rule[k] for k in ("pattern", "any_of", "all_of") if k in rule}
    if "all_of" in top:
        pats = _patterns_from_spec(top)
        if not pats or not all(_text_match(text, p) for p in pats):
            return None  # 缺 conjunct：单边词形不是该规则的风险形态
    if "hit_alternatives" in rule:
        pats = _patterns_from_spec(top) + [
            str(a.get("pattern") or "") for a in rule.get("hit_alternatives") or []]
    else:
        pats = _patterns_from_spec(top)
    for pat in pats:
        if not pat:
            continue
        raw = _first_pattern_occurrence(text, pat)
        if raw is not None:
            return raw
    return None


def _text_match(text: str, pattern: str) -> bool:
    try:
        return re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL) is not None
    except re.error:
        return pattern in text


# ---------- 事实/条目构造 ----------


def _fact(
    fact_type: str,
    present: bool,
    span_start: Optional[int],
    span_end: Optional[int],
    quote: str,
    locator: str,
    source: str,
    rule_class: str,
) -> dict[str, Any]:
    return {
        "fact_type": fact_type,
        "present": present,
        "span_start": span_start,
        "span_end": span_end,
        "quote": quote,
        "locator": locator,
        "source": source,
        # 命中写法的三分法类别（卡 B 层 2-S1 老钱追加裁定：层 2 按 19 条目
        # 29 条具体写法判硬护栏，Schema 按 rule_class=hardline 判 hardline_hit）
        "rule_class": rule_class,
    }


def _absent_fact(rule_class: str = "existence") -> dict[str, Any]:
    return _fact("absent", False, None, None, "", ABSENT_LOCATOR,
                 "fulltext_search", rule_class)


def _locator(text: str, start: int, end: int) -> str:
    return f"第{text.count(chr(10), 0, start) + 1}行"


def _count_facts(entries: list[dict[str, Any]]) -> dict[str, int]:
    present = sum(
        1 for e in entries if any(f.get("present") for f in e["facts"]))
    absent = sum(
        1 for e in entries if not any(f.get("present") for f in e["facts"]))
    exempted = sum(
        1 for e in entries for f in e["facts"] if f.get("fact_type") == "exempted_hit")
    return {"total": len(entries), "present": present, "absent": absent,
            "exempted": exempted}
