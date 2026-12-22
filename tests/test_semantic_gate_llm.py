# -*- coding: utf-8 -*-
"""语义闸 L2 测试：批量判定 Schema 校验+失败=放行矩阵。"""
from app.services.semantic_gate_llm import _parse_verdicts, batch_judge, is_llm_gate_enabled


def test_parse_verdicts_valid():
    rows = _parse_verdicts('{"verdicts": [{"no": 1, "substantive": false, "reason": "纯标题"},'
                           ' {"no": 2, "substantive": true, "reason": "有义务内容"}]}')
    assert rows == [{"no": 1, "substantive": False, "reason": "纯标题"},
                    {"no": 2, "substantive": True, "reason": "有义务内容"}]


def test_parse_verdicts_bad_shapes_fail_closed():
    """坏 JSON/缺字段/类型错 → 空（失败=放行原样）。"""
    assert _parse_verdicts("不是 JSON") == []
    assert _parse_verdicts('{"verdicts": "x"}') == []
    assert _parse_verdicts('{"verdicts": [{"no": "1", "substantive": true}]}') == []
    assert _parse_verdicts('{"verdicts": [{"no": 1, "substantive": "yes"}]}') == []


def test_batch_judge_chat_failure_releases():
    """chat 抛异常 → 空结果=放行原样（宁放行勿误杀）。"""
    def bad_chat(_s, _u):
        raise RuntimeError("llm down")
    assert batch_judge([{"no": 1, "text": "第一条 标的物"}], chat_fn=bad_chat) == []


def test_batch_judge_ok():
    def chat(_s, _u):
        return '{"verdicts": [{"no": 1, "substantive": false, "reason": "标题"}]}'
    rows = batch_judge([{"no": 1, "text": "第一条 标的物"}], chat_fn=chat)
    assert rows and rows[0]["substantive"] is False


def test_gate_llm_switch_default_off():
    import os
    old = os.environ.pop("SEMANTIC_GATE_LLM", None)
    try:
        assert is_llm_gate_enabled() is False
        os.environ["SEMANTIC_GATE_LLM"] = "1"
        assert is_llm_gate_enabled() is True
    finally:
        if old is None:
            os.environ.pop("SEMANTIC_GATE_LLM", None)
        else:
            os.environ["SEMANTIC_GATE_LLM"] = old
