# -*- coding: utf-8 -*-
"""MCP 引擎层骨架（T5 立项计划 v0.2 第一刀）。

把通用引擎层的三个成熟纯函数封装为 MCP 工具对外暴露：
- anchor_quote      摘句锚定/证据坐标校验（app/services/evidence.py）
- semantic_gate_l1  语义闸 L1 三档判定（app/services/semantic_gate.py）
- scan_consistency  条款间一致性扫描（app/services/consistency_scan.py）

边界纪律（老钱裁决 2026-12-24 选 C）：词表/规则底稿留服务端，工具返回值
不得出现完整词表明文（scan_consistency 的主题锚点词在返回中以稳定不透明
topic_id 替代）。零 LLM 调用——封装的是确定性引擎逻辑。
"""
from app.mcp_server.contract import (
    AnchorQuoteInput,
    AnchorQuoteOutput,
    ConsistencyEntry,
    ConsistencyFinding,
    ConsistencyScanInput,
    ConsistencyScanOutput,
    SemanticGateInput,
    SemanticGateOutput,
)
from app.mcp_server.engine_tools import (
    anchor_quote,
    scan_consistency,
    semantic_gate_l1,
)

__all__ = [
    "AnchorQuoteInput",
    "AnchorQuoteOutput",
    "ConsistencyEntry",
    "ConsistencyFinding",
    "ConsistencyScanInput",
    "ConsistencyScanOutput",
    "SemanticGateInput",
    "SemanticGateOutput",
    "anchor_quote",
    "scan_consistency",
    "semantic_gate_l1",
]
