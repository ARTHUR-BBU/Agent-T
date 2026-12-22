# -*- coding: utf-8 -*-
"""语义闸 L1 规则层（件二，spec v1.0 老钱签认；正反例封存档
docs/semantic-gate-corpus-sealed.md）。

作用点：P0-1 存在性兜底（existence_fallback）命中的第二道语义相关闸——
兜底词表命中 ≠ 条款实质存在（17 卷门禁 4 误杀实证：短标签行「标的物/
装修情况」形态上与章节标题不可靠区分）。三档判定：
- reject   = 形态上确定非证据（目录区间/空白占位）→ 拦下（该命中不算）
- low_conf = 标题形态疑似（宁放行勿误杀）→ 放行升档 + 标记 + 审计留痕
- pass     = 正文形态正常

纯函数零 LLM；性能预算 L1 < 5ms/条（纯正则+行扫描）。目录区间复用
missing_clauses._toc_ranges（先于分段圈定，六轮复验打磨过的原语）。
L2 LLM 批量辅助（low_conf 子集语义相关性）为第二步，cfg 开关另接。
"""
from __future__ import annotations

import re
from typing import Any, Optional

from app.services.missing_clauses import _in_toc, _toc_ranges

# 空白占位（P3 反例）：连续下划线/底线字符 ≥4（签署栏空位形态）
_BLANK_PLACEHOLDER = re.compile(r"[_＿﹍﹎﹏]{4,}")
# 占位符连坐半径（#196 codex P2）：占位符与命中证据紧邻（间隔 ≤6 字符）
# 才判「证据本身是空栏标签」（「解除条件：____」/「甲方（签字/盖章）：____」
# 形态）——同行远处的无关空白栏不连坐实质条款（「乙方享有解除权；通知送达
# 地址为____」中地址空位距命中 8 字符，不否定解除权约定）
_PLACEHOLDER_ADJACENCY = 6

# 标题形态线索：无句读标点（。；！？，、）且行短
_SENTENCE_PUNCT = re.compile(r"[。；！？，、]")


def gate_fallback_evidence(
    text: str, ev: dict[str, Any],
    toc_ranges: Optional[list[tuple[int, int]]] = None,
) -> dict[str, Any]:
    """L1 三档判定。返回 {verdict, reason, features}；不改判定主流程
    （reject 由调用方跳过该命中，low_conf 只加标记）。"""
    ranges = toc_ranges if toc_ranges is not None else _toc_ranges(text)
    start = int(ev.get("start") or 0)
    end = int(ev.get("end") or 0)
    features: list[str] = []

    # 1) 目录区间（兜底检索已有行级 skip，这里区间级再兜一道）
    if _in_toc(ranges, start):
        return {"verdict": "reject", "reason": "命中落在目录区间",
                "features": ["toc_range"]}

    # 2) 空白占位：命中与占位紧邻（证据本身是空栏标签，如「解除条件：____」）
    s_line = text.rfind("\n", 0, start) + 1
    e_line = text.find("\n", end)
    e_line = len(text) if e_line < 0 else e_line
    line = text[s_line:e_line]
    for pm in _BLANK_PLACEHOLDER.finditer(line):
        p_s = s_line + pm.start()
        p_e = s_line + pm.end()
        if p_s < end + _PLACEHOLDER_ADJACENCY and p_e > start - _PLACEHOLDER_ADJACENCY:
            features.append("blank_placeholder")
            return {"verdict": "reject", "reason": "命中紧邻空白占位（证据即空栏标签）",
                    "features": features}

    # 3) 标题形态：行短 + 无句读（「第二条 标的物」类短标签行）→ 降置信放行
    #    （宁放行勿误杀——17 卷 4 误杀教训：硬拦会错杀真证据）
    stripped = line.strip()
    if stripped and len(stripped) <= 30 and not _SENTENCE_PUNCT.search(stripped):
        features.append("title_like")
        return {"verdict": "low_conf", "reason": "命中行为短无句读标题形态，降置信放行",
                "features": features}

    return {"verdict": "pass", "reason": "", "features": features}
