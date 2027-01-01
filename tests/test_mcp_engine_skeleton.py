# -*- coding: utf-8 -*-
"""MCP 引擎层骨架单测：三工具判定逻辑 + 边界契约 + HTTP 鉴权 fail-closed。

零 LLM、零网络（HTTP 用 starlette TestClient 内存态）；真实 stdio 进程
调用见 probes/mcp-skeleton/run_probe.py（验收探针，不进 CI）。
"""
from __future__ import annotations

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from app.mcp_server.contract import (
    AnchorQuoteInput,
    ConsistencyScanInput,
    MAX_TEXT_CHARS,
    SemanticGateInput,
)
from app.mcp_server.engine_tools import anchor_quote, scan_consistency, semantic_gate_l1
from app.mcp_server.server import TOKEN_ENV, build_http_app, build_server
from mcp.server.mcpserver.exceptions import ToolError

# 约定：测试夹具手写样例一律用明显造出来的名字（禁真实规则名）
_SAMPLE = (
    "样例服务协议\n"
    "一、付款：样例付款期限为30天。\n"
    "二、变更：样例付款期限为7天（以补充协议为准）。\n"
    "三、其他：本协议自双方盖章之日起生效。\n"
)


# ---------- anchor_quote ----------

def test_anchor_quote_verified_unique_hit():
    out = anchor_quote(AnchorQuoteInput(text=_SAMPLE, quote="样例付款期限为30天"))
    assert out.verification == "verified"
    assert out.start is not None and out.end is not None
    assert _SAMPLE[out.start : out.end] == "样例付款期限为30天"
    assert out.evidence_id  # verified 票据必须有 ID
    assert out.document_version


def test_anchor_quote_missing_gives_no_evidence_id():
    out = anchor_quote(AnchorQuoteInput(text=_SAMPLE, quote="这句原文里不存在"))
    assert out.verification == "missing"
    assert out.start is None and out.end is None
    assert out.evidence_id == ""  # 无证据资格不给 ID（第三轮审计 P1 口径）


# ---------- semantic_gate_l1 ----------

def test_semantic_gate_rejects_blank_placeholder():
    text = "解除条件：____"
    start = text.find("解除条件")
    out = semantic_gate_l1(SemanticGateInput(text=text, start=start, end=start + 4))
    assert out.verdict == "reject"
    assert "blank_placeholder" in out.features


def test_semantic_gate_low_conf_on_title_like_line():
    text = "第二条 样例标的物"
    out = semantic_gate_l1(SemanticGateInput(text=text, start=0, end=9))
    assert out.verdict == "low_conf"
    assert "title_like" in out.features


def test_semantic_gate_passes_normal_body():
    text = "双方约定，样例交付完成后七日内完成验收并出具书面确认文件。"
    out = semantic_gate_l1(SemanticGateInput(text=text, start=0, end=20))
    assert out.verdict == "pass"


def test_semantic_gate_rejects_out_of_range_end():
    with pytest.raises(ValueError, match="越界"):
        semantic_gate_l1(SemanticGateInput(text="短文本", start=0, end=99))


def test_semantic_gate_contract_rejects_inverted_span():
    """对抗面（codex P2 #5117780962）：start>=end 契约层拒绝，不进引擎。"""
    with pytest.raises(Exception, match="倒序"):
        SemanticGateInput(text="正文。", start=3, end=2)


def test_semantic_gate_contract_rejects_span_beyond_text():
    """对抗面（codex P2 #5117780962 复现例）：start 超长+倒序组合，
    契约层拒绝——修复前底层引擎对不存在片段返回 pass。"""
    with pytest.raises(Exception, match="倒序"):
        SemanticGateInput(text="正文。", start=100, end=1)
    # 纯超长形态（start 在界内、end 越界）
    with pytest.raises(Exception, match="越界"):
        SemanticGateInput(text="正文。", start=1, end=99)


def test_semantic_gate_contract_accepts_valid_span_at_boundaries():
    """合法对照：全文名段与末尾段（end==len）必须正常受理。"""
    text = "正文。"
    SemanticGateInput(text=text, start=0, end=3)  # 全文
    SemanticGateInput(text=text, start=1, end=3)  # end==len(text) 边界合法


# ---------- scan_consistency ----------

def test_scan_consistency_finds_conflict():
    out = scan_consistency(ConsistencyScanInput(text=_SAMPLE))
    assert len(out.findings) >= 1
    values = [f.distinct_values for f in out.findings]
    assert [7, 30] in values


def test_scan_consistency_topic_id_is_opaque_and_stable():
    """词表不外放（老钱裁决选 C）：主题词不得出现在 topic_id/note。"""
    out = scan_consistency(ConsistencyScanInput(text=_SAMPLE))
    assert out.findings, "夹具应至少命中一个主题"
    for f in out.findings:
        assert re.fullmatch(r"topic-[0-9a-f]{6}", f.topic_id)
        assert f.note
        # note 为通用话术，不含服务端词表词
        assert "付款" not in f.note
    # 同主题跨调用 ID 稳定
    again = scan_consistency(ConsistencyScanInput(text=_SAMPLE))
    assert [f.topic_id for f in out.findings] == [f.topic_id for f in again.findings]


def test_scan_consistency_empty_on_clean_text():
    out = scan_consistency(ConsistencyScanInput(text="本协议自双方盖章之日起生效。"))
    assert out.findings == []


# ---------- 边界契约 ----------

def test_contract_rejects_oversize_text():
    with pytest.raises(Exception):  # pydantic ValidationError
        AnchorQuoteInput(text="x" * (MAX_TEXT_CHARS + 1), quote="摘句")


# ---------- HTTP 形态 fail-closed 鉴权 ----------

def test_http_requires_token_env_to_start(monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    with pytest.raises(RuntimeError, match=TOKEN_ENV):
        build_http_app()


def test_http_bearer_auth(monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, "probe-token-123")
    app = build_http_app()
    # with 形式触发 lifespan（streamable_http 会话管理器需要 run 初始化）
    with TestClient(app) as client:
        # /health 豁免
        assert client.get("/health").status_code == 200
        # 无 token / 错 token → 401
        assert client.post("/mcp", json={}).status_code == 401
        bad = client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer wrong-token"}
        )
        assert bad.status_code == 401


def test_http_bad_token_rejected_pinned(monkeypatch):
    """对抗面（项目经理复核重点①）：坏 token 逐形态钉死 401，防鉴权被改松。"""
    monkeypatch.setenv(TOKEN_ENV, "probe-token-123")
    with TestClient(build_http_app()) as client:
        cases = [
            {},  # 完全无 Authorization 头
            {"Authorization": "Bearer"},  # 缺 token 体
            {"Authorization": "Bearer wrong-token"},  # 错 token
            {"Authorization": "bearer probe-token-123"},  # scheme 大小写错（HTTP 规范不区分，但中间件字面匹配）
            {"Authorization": "Bearer probe-token-123extra"},  # 前缀撞对整体错
        ]
        for headers in cases:
            resp = client.post("/mcp", json={}, headers=headers)
            assert resp.status_code == 401, f"应 401：{headers}"
        # 对 token 仍放行到 /mcp（401 只拦鉴权，不拦业务）——用非 JSON 体探：
        # 鉴权过了会进协议层报解析错而非 401
        ok = client.post(
            "/mcp",
            content=b"not-json",
            headers={"Authorization": "Bearer probe-token-123",
                     "Content-Type": "application/json"},
        )
        assert ok.status_code != 401


def test_unknown_tool_call_rejected(monkeypatch):
    """对抗面（项目经理复核重点①）：未注册工具名调用必须被拒，不得静默空结果。"""
    server = build_server()
    with pytest.raises(ToolError):
        asyncio.run(server.call_tool("no_such_tool", {}))
