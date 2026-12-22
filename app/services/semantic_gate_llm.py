# -*- coding: utf-8 -*-
"""语义闸 L2（件二第二步）：low_conf 子集 LLM 批量辅助。

spec v1.0（老钱签认）：L1 规则特征降置信的标题形态命中，批量送 LLM 判
「该摘句是否为条款实质约定」——
- LLM 判「非约定」（纯标题/引用他文）→ 保持需关注但标记 llm_rejected
  （审计计数，档位不变——宁放行勿误杀，不自动降档：铁律 3）
- LLM 判「实质约定」→ 清除标题疑点标记
- LLM 失败/解析失败 → 全部放行原样（失败=放行+标记+审计计数，宁放行勿误杀）

cfg 开关 `semantic_gate_llm`（默认 false）：开启需显式配置（观察层成本闸
同款口径）；批量一次调用，不逐条发（费用纪律）。纯批处理，失败矩阵全部
落 verdict 原样返回。
"""
from __future__ import annotations

import json
import os
from typing import Any, Optional

SYSTEM = (
    "你是合同条款判定助手。输入为若干从合同中摘出的文本行（编号）。"
    "逐条判断该行是否为「条款实质约定」（有主语、有义务或权利内容、可执行），"
    "还是「非实质约定」（纯标题、目录条目、引用他文、空白模板句）。"
    "只输出 JSON 对象（不要 markdown 围栏），结构："
    '{"verdicts": [{"no": 1, "substantive": true, "reason": "≤20字"}, ...]}。'
    "不得输出任何合同外的建议或背书。"
)


def is_llm_gate_enabled() -> bool:
    return os.getenv("SEMANTIC_GATE_LLM", "").strip().lower() in {
        "1", "true", "on"}


def batch_judge(
    rows: list[dict[str, Any]],
    chat_fn: Optional[Any] = None,
) -> list[dict[str, Any]]:
    """rows = [{no, text}]；返回 [{no, substantive, reason}]（失败=空 + 落账）。"""
    if not rows:
        return []
    if chat_fn is None:
        return []
    user = "\n".join(f"{r['no']}. {str(r.get('text') or '')[:200]}" for r in rows)
    try:
        raw = chat_fn(SYSTEM, user)
    except Exception:  # noqa: BLE001 — 失败=放行（宁放行勿误杀）
        return []
    return _parse_verdicts(raw)


def _parse_verdicts(raw: str) -> list[dict[str, Any]]:
    """Schema 校验（禁裸 json.loads 后裸用）：verdicts 数组、no int、
    substantive bool；坏形态=失败=放行原样。"""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    verdicts = data.get("verdicts") if isinstance(data, dict) else None
    if not isinstance(verdicts, list):
        return []
    out: list[dict[str, Any]] = []
    for v in verdicts:
        if not isinstance(v, dict):
            continue
        no = v.get("no")
        sub = v.get("substantive")
        if not isinstance(no, int) or not isinstance(sub, bool):
            continue
        out.append({"no": no, "substantive": sub,
                    "reason": str(v.get("reason") or "")[:40]})
    return out


def _default_chat() -> Optional[Any]:
    """默认发送器（复用异议层同款取钥顺序；无 key 返回 None=放行原样）。"""
    from app.services import objection as _obj
    return _obj._default_chat_fn()
