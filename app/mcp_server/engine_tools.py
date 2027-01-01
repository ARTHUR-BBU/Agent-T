# -*- coding: utf-8 -*-
"""引擎层判定逻辑 → MCP 工具的只读封装（骨架第一批三件）。

只调 app/services/ 里现成的纯函数（零 LLM、零品类依赖），不复制判定口径、
不改存量文件。资产外放边界（老钱裁决选 C）在本层落实：
scan_consistency 返回前把主题锚点词替换为稳定不透明 topic_id，
词表本体不过 MCP 边界。
"""
from __future__ import annotations

import hashlib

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
from app.services.consistency_scan import scan_clauses
from app.services.evidence import build_evidence
from app.services.semantic_gate import gate_fallback_evidence

# 老钱裁决（2026-12-24 选 C）落地点：主题锚点词表=规则底稿，不过 MCP 边界。
# note 用通用话术，主题语义由 topic_id 承载（跨调用稳定可去重）。
_CONSISTENCY_NOTE = (
    "同一事项在不同条款中出现互不相同的期限数值，条款间疑似互斥，"
    "请对照原文坐标裁决。"
)


def _topic_id(topic_name: str) -> str:
    """主题词 → 稳定不透明标识（sha256 前 6 位十六进制）。"""
    digest = hashlib.sha256(topic_name.encode("utf-8")).hexdigest()[:6]
    return f"topic-{digest}"


def anchor_quote(payload: AnchorQuoteInput) -> AnchorQuoteOutput:
    """摘句锚定：在原文定位摘句坐标，产出证据票据（含稳定 evidence_id）。

    复用 app/services/evidence.py::build_evidence（内部 locate_quote_span，
    硬契约：text[start:end] 去空白后 == 规范化摘句）。"""
    ref = build_evidence(text=payload.text, quote=payload.quote, parse_source="rules")
    return AnchorQuoteOutput(
        start=ref["start"],
        end=ref["end"],
        verification=ref["verification"],
        document_version=ref["document_version"],
        evidence_id=ref["evidence_id"],
    )


def semantic_gate_l1(payload: SemanticGateInput) -> SemanticGateOutput:
    """语义闸 L1 三档判定：给定一段命中坐标，判形态上是否可作证据。

    复用 app/services/semantic_gate.py::gate_fallback_evidence（零 LLM，
    L1 性能预算 <5ms/条）。坐标越界=入参校验失败，不进引擎。"""
    if payload.end > len(payload.text):
        raise ValueError(
            f"end 坐标越界：end={payload.end} 超过文本长度 {len(payload.text)}"
        )
    result = gate_fallback_evidence(payload.text, {"start": payload.start, "end": payload.end})
    verdict = result.get("verdict")
    if verdict not in ("reject", "low_conf", "pass"):
        raise ValueError(f"引擎返回未知 verdict：{verdict!r}")
    return SemanticGateOutput(
        verdict=verdict,
        reason=str(result.get("reason", "")),
        features=[str(f) for f in result.get("features", [])],
    )


def scan_consistency(payload: ConsistencyScanInput) -> ConsistencyScanOutput:
    """条款间一致性扫描：同主题期限数值冲突清单（观察素材，不下发档位）。

    复用 app/services/consistency_scan.py::scan_clauses；主题锚点词在返回
    前替换为稳定不透明 topic_id（词表不外放）。扫描故障=空清单（引擎自身
    保守口径），不抛错。"""
    raw = scan_clauses(payload.text)
    findings: list[ConsistencyFinding] = []
    for f in raw:
        entries = [
            ConsistencyEntry(
                value=int(e["value"]),
                unit=str(e["unit"]),
                quote=str(e["quote"]),
                start=int(e["start"]),
                end=int(e["end"]),
            )
            for e in f.get("entries", [])
        ]
        values = sorted({e.value for e in entries})
        findings.append(
            ConsistencyFinding(
                topic_id=_topic_id(str(f.get("topic", ""))),
                distinct_values=values,
                entries=entries,
                note=_CONSISTENCY_NOTE,
            )
        )
    return ConsistencyScanOutput(findings=findings)
