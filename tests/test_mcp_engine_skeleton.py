# -*- coding: utf-8 -*-
"""MCP 引擎层骨架单测：三工具判定逻辑 + 边界契约 + HTTP 鉴权 fail-closed。

零 LLM、零网络（HTTP 用 starlette TestClient 内存态）；真实 stdio 进程
调用见 probes/mcp-skeleton/run_probe.py（验收探针，不进 CI）。
"""
from __future__ import annotations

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
from app.mcp_server.server import TOKEN_ENV, build_http_app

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
    client = TestClient(app)
    # /health 豁免
    assert client.get("/health").status_code == 200
    # 无 token / 错 token → 401
    assert client.post("/mcp", json={}).status_code == 401
    bad = client.post(
        "/mcp", json={}, headers={"Authorization": "Bearer wrong-token"}
    )
    assert bad.status_code == 401
