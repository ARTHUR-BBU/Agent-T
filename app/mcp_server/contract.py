# -*- coding: utf-8 -*-
"""MCP 工具边界契约（Pydantic schema）。

仓库铁律「LLM/外部输出必须过 Schema 校验」同样适用于 MCP 边界：工具入参
与返回值都走这里的模型；server 层返回前 model_dump，不裸传 dict。
docx/text 进 → 结构化判定结果出（复用引擎层原语，不另造判定口径）。
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

# 单次调用文本上限（防整包拉取+防误传超大文档；骨架期保守值，
# 后续按试点读数调整）。超限=入参校验失败，不进入引擎。
MAX_TEXT_CHARS = 2_000_000
# 摘句上限：与引擎层 EvidenceRef.quote 截断口径（[:300]）对齐。
MAX_QUOTE_CHARS = 300


class AnchorQuoteInput(BaseModel):
    """anchor_quote 入参：合同原文 + 摘句。"""

    text: str = Field(description="合同原文全文（纯文本）", max_length=MAX_TEXT_CHARS)
    quote: str = Field(description="待锚定的摘句", max_length=MAX_QUOTE_CHARS)


class AnchorQuoteOutput(BaseModel):
    """anchor_quote 返回：摘句在原文中的坐标与核验态。"""

    start: int | None = Field(description="命中起始坐标（字符偏移）；missing 时为 null")
    end: int | None = Field(description="命中结束坐标（不含）；missing 时为 null")
    verification: Literal["verified", "ambiguous", "missing"] = Field(
        description="核验态：verified=唯一精确命中；ambiguous=多命中/压缩命中取首处；"
        "missing=未能定位"
    )
    document_version: str = Field(description="文档版本指纹（同文稳定，改字即变）")
    evidence_id: str = Field(
        description="证据票据稳定 ID（missing 时为空——无证据资格不给 ID）"
    )


class SemanticGateInput(BaseModel):
    """semantic_gate_l1 入参：合同原文 + 一段证据命中坐标。"""

    text: str = Field(description="合同原文全文（纯文本）", max_length=MAX_TEXT_CHARS)
    start: int = Field(description="命中起始坐标（字符偏移）", ge=0)
    end: int = Field(description="命中结束坐标（不含，须大于 start）", gt=0)

    @model_validator(mode="after")
    def _span_within_text(self) -> "SemanticGateInput":
        """跨字段校验（codex P2 #5117780962 整改）：坐标必须构成原文内的
        真实区间 0<=start<end<=len(text)。单字段独立校验拦不住倒序
        （start>=end）与超长（start>len），底层引擎对不存在片段会返回
        pass——MCP 对外边界 fail-closed：非法输入在契约层报错，不进引擎。
        （engine_tools 里第二道 end<=len 检查保留作纵深防御。）"""
        n = len(self.text)
        if self.start >= self.end:
            raise ValueError(
                f"坐标倒序/空区间：start={self.start} 必须小于 end={self.end}"
            )
        if self.end > n:
            raise ValueError(
                f"坐标越界：end={self.end} 超过文本长度 {n}"
            )
        return self


class SemanticGateOutput(BaseModel):
    """semantic_gate_l1 返回：L1 三档判定（零 LLM，<5ms/条）。"""

    verdict: Literal["reject", "low_conf", "pass"] = Field(
        description="reject=形态上确定非证据（拦下）；low_conf=标题形态疑似"
        "（降置信放行）；pass=正文形态正常"
    )
    reason: str = Field(description="判定理由（机制说明，非词表）")
    features: list[str] = Field(description="命中的形态特征标记")


class ConsistencyEntry(BaseModel):
    """一致性发现中的单条数值记录（坐标+原句引自调用方文本）。"""

    value: int = Field(description="期限数值")
    unit: str = Field(description="归一化单位（天/月/年）")
    quote: str = Field(description="所在句摘录（截断自调用方文本）")
    start: int = Field(description="数值起始坐标")
    end: int = Field(description="数值结束坐标（不含）")


class ConsistencyFinding(BaseModel):
    """同主题数值冲突发现。

    topic_id 为稳定不透明标识（由服务端主题词表派生哈希）——主题锚点词表
    属规则底稿，按裁决不外放；同一主题跨调用 ID 一致可去重。
    """

    topic_id: str = Field(description="主题稳定不透明标识（形如 topic-xxxxxx）")
    distinct_values: list[int] = Field(description="该主题下互不相同的期限数值（升序）")
    entries: list[ConsistencyEntry] = Field(description="全部命中记录")
    note: str = Field(description="通用说明（不含服务端词表）")


class ConsistencyScanInput(BaseModel):
    """scan_consistency 入参：合同原文。"""

    text: str = Field(description="合同原文全文（纯文本）", max_length=MAX_TEXT_CHARS)


class ConsistencyScanOutput(BaseModel):
    """scan_consistency 返回：条款间数值冲突清单（观察素材，不下发档位）。"""

    findings: list[ConsistencyFinding] = Field(
        default_factory=list, description="冲突发现清单；空=无冲突或扫描失败"
    )
