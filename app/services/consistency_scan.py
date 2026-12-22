# -*- coding: utf-8 -*-
"""P2-1 条款间一致性扫描（盲测整改 PRD「最重」项；病灶=同一事项多条款
数值/期限互斥 46 卷零捕获——意见书体最高分动作，清单制看不见体系）。

机制（PRD 指定：规则对=影响关键词对+数值提取比对，纯函数零 LLM）：
- 主题词表（义务锚点，如「开工通知」「保修期」）逐句扫描
- 同一句内主题+期限数值（X 日/天/个月/年）→ 记一条 (主题, 数值, 坐标, 原句)
- 同主题出现 ≥2 个不同数值（单位可换算）→ 体系冲突发现
- 不下发档位、不改分——观察素材（铁律 3 同构），交人工裁决

保守口径（红测验收=施工卷 90/7 天开工通知冲突）：
- 相同数值+单位等价（90 日=90 天）不算冲突；不同义务（90 日完工 vs 7 日
  开工）主题词不同不算冲突；单位换算只做等价（个月=月），不做近似
  （1 个月 vs 30 天不判冲突——近似换算会误伤）

失败=返回空清单（扫描自身出错不得影响主流程）。
"""
from __future__ import annotations

import re
from typing import Any

# 句切分（含换行——条款正文常逐行成句）
_SENT_SPLIT = re.compile(r"[。；！？\n]")
# 子句切分（逗号/顿号——「付款应在验收后30天内完成，逾期7天应付违约金」
# 中付款期限与违约触发是两个义务，同句不等于同事项，codex P2 反例）
_CLAUSE_SPLIT = re.compile(r"[，,、]")
# 区间标记：同子句内两个数值之间存在=区间约定不是互斥（「保修期限不少于
# 2年且不超过5年」是一条约定，codex P2 反例）
_RANGE_MARK = re.compile(r"不少于|不超过|至少|至多|之间|以上|以下|且|或")

# 期限数值：数字+单位（日/天等价、个月/月等价、年）
_DURATION = re.compile(r"(\d{1,4})\s*(个\s*月|月|日|天|年)")

# 义务主题词表（ starter 集；品类扩展走 config 后续接入）。
# 键=主题名，值=该句必须全部命中的关键词（「开工通知」类锚点词组）
_TOPICS: list[tuple[str, tuple[str, ...]]] = [
    ("开工通知期限", ("开工通知",)),
    ("竣工期限", ("竣工",)),
    ("完工期限", ("完工",)),
    ("保修期限", ("保修",)),
    ("质保期限", ("质保",)),
    ("保密期限", ("保密",)),
    ("提前通知期限", ("提前", "通知")),
    ("付款期限", ("付款",)),
    ("支付期限", ("支付", "期限")),
    ("租金支付日", ("租金",)),
]

_UNIT_NORM = {"日": "天", "天": "天", "个月": "月", "月": "月", "年": "年"}


def scan_clauses(text: str) -> list[dict[str, Any]]:
    """扫描条款间一致性冲突。返回发现清单：
    [{topic, entries: [{value, unit, quote, start, end}], note}]
    空=无冲突或扫描失败。"""
    findings: list[dict[str, Any]] = []
    try:
        body = text or ""
        # (topic, norm_unit) -> entries
        by_topic: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for sent, s_off in _sentences(body):
            # 子句粒度比对（codex P2 整改）：主题关键词必须与期限数值同子句
            # ——「付款…30天内完成，逾期7天应付违约金」中违约触发子句没有
            # 付款关键词，不冒充付款期限的第二值
            for clause, c_off in _clauses(sent):
                for topic_name, keywords in _TOPICS:
                    if not all(k in clause for k in keywords):
                        continue
                    matches = list(_DURATION.finditer(clause))
                    # 区间守卫：同子句 ≥2 数值且带区间标记 = 一条区间约定
                    if len(matches) >= 2 and _RANGE_MARK.search(clause):
                        continue
                    for m in matches:
                        raw_unit = re.sub(r"\s+", "", m.group(2))
                        unit = _UNIT_NORM.get(raw_unit)
                        if unit is None:
                            continue
                        value = int(m.group(1))
                        abs_start = s_off + c_off + m.start()
                        by_topic.setdefault((topic_name, unit), []).append({
                            "value": value,
                            "unit": unit,
                            "quote": sent.strip()[:120],
                            "start": abs_start,
                            "end": abs_start + (m.end() - m.start()),
                        })
        for (topic_name, unit), entries in by_topic.items():
            values = sorted({e["value"] for e in entries})
            if len(values) < 2:
                continue
            findings.append({
                "topic": topic_name,
                "entries": entries,
                "note": f"「{topic_name}」在同一合同中出现 {len(values)} 个不同数值"
                        f"（{'、'.join(str(v) for v in values)}{unit}），条款间疑似互斥，请对照原文裁决。",
            })
    except Exception:  # noqa: BLE001 — 扫描故障不影响主流程，返回空
        return []
    return findings


def _clauses(sent: str) -> list[tuple[str, int]]:
    """子句切分，返回 (子句文本, 句内偏移)。"""
    out: list[tuple[str, int]] = []
    pos = 0
    for part in _CLAUSE_SPLIT.split(sent):
        if part.strip():
            out.append((part, pos))
        pos += len(part) + 1
    return out


def _sentences(body: str) -> list[tuple[str, int]]:
    """句切分，返回 (句文本, 全文偏移)。偏移对齐句首。"""
    out: list[tuple[str, int]] = []
    pos = 0
    for part in _SENT_SPLIT.split(body):
        if part.strip():
            out.append((part, pos))
        pos += len(part) + 1  # +1 补回被 split 吃掉的分隔符
    return out
