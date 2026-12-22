# -*- coding: utf-8 -*-
"""thinking 第五刀（C6 A/B 终局读数裁定切默认，2026-12-22）测试。

决策树情形 1：B 版异议 parse 5/5 vs A 版 1/5（截断 A 8 vs B 0），质量平
（Δ 均值 B+2.75 在噪声带）→ 异议节点默认 thinking disabled。
逃生门 OBJECTION_THINKING_ENABLED=1 回 A 版行为。
附：ce_gate_ledger 观测面透出（第六样读数，测试线指认）。
"""
from app.services import ai_findings, llm_ask, objection


def _capture_zhipu(monkeypatch, enabled_env: bool) -> dict:
    """驱动 _default_chat_fn 的 zhipu 分支，捕获 thinking 实参。"""
    captured: dict = {}

    def fake_chat(key, s, u, timeout=None, thinking=None):
        captured["thinking"] = thinking
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(llm_ask, "_zhipu_key", lambda: "k")
    monkeypatch.setattr(llm_ask, "_deepseek_key", lambda: None)
    monkeypatch.setattr(llm_ask, "_xai_key", lambda: None)
    monkeypatch.setattr(llm_ask, "_chat_zhipu", fake_chat)
    if enabled_env:
        monkeypatch.setenv("OBJECTION_THINKING_ENABLED", "1")
    else:
        monkeypatch.delenv("OBJECTION_THINKING_ENABLED", raising=False)
    monkeypatch.delenv("OBJECTION_THINKING_DISABLED", raising=False)
    fn = objection._default_chat_fn()
    assert fn is not None
    fn("sys", "user")
    return captured


def test_default_objection_thinking_disabled(monkeypatch):
    """默认=thinking disabled（第五刀切默认）。"""
    assert _capture_zhipu(monkeypatch, enabled_env=False)["thinking"] == {"type": "disabled"}


def test_escape_hatch_restores_thinking(monkeypatch):
    """逃生门 OBJECTION_THINKING_ENABLED=1 → 不传 thinking（回 A 版行为）。"""
    captured = _capture_zhipu(monkeypatch, enabled_env=True)
    assert captured["thinking"] is None


def test_account_mode_payload_carries_thinking(monkeypatch):
    """#204 codex P2 整改：账户模式分支（生产 OWNED_LLM_EXECUTION=1 路径）
    payload 必须同样携带 thinking——漏带=第五刀在生产不生效。"""
    from app.services import llm_client as lc
    from app.services import owned_llm_transport as t

    monkeypatch.setattr(t, "enabled", lambda: True)
    monkeypatch.setattr(t, "post_review_flow", lambda: None)
    captured: dict = {}

    def fake_execute(**kwargs):
        captured["payload"] = kwargs["payload"]
        return ({"attempt_id": "x"}, "ok")

    monkeypatch.setattr(t, "execute", fake_execute)
    out = lc.chat_completion(
        api_key="k", url="https://open.bigmodel.cn/api/paas/v4/chat/completions",
        model="glm-5.3-flash", system="s", user="u", temperature=0, timeout=2,
        thinking={"type": "disabled"})
    assert out == "ok"
    assert captured["payload"]["thinking"] == {"type": "disabled"}


def test_account_mode_payload_omits_thinking_when_none(monkeypatch):
    """thinking=None（逃生门开）时账户模式 payload 不带该键（供应商默认）。"""
    from app.services import llm_client as lc
    from app.services import owned_llm_transport as t

    monkeypatch.setattr(t, "enabled", lambda: True)
    monkeypatch.setattr(t, "post_review_flow", lambda: None)
    captured: dict = {}

    def fake_execute(**kwargs):
        captured["payload"] = kwargs["payload"]
        return ({"attempt_id": "x"}, "ok")

    monkeypatch.setattr(t, "execute", fake_execute)
    lc.chat_completion(api_key="k", url="https://open.bigmodel.cn/api/paas/v4/chat/completions",
                       model="glm-5.3-flash", system="s", user="u", temperature=0, timeout=2,
                       thinking=None)
    assert "thinking" not in captured["payload"]


# ---------- ce_gate_ledger 观测面透出 ----------

def test_ai_view_exposes_ce_gate_ledger(monkeypatch):
    """详情 AI 视图带出资格闸账本（此前只在派生内存里）。"""
    from app.api import routes_local_owned_reviews as routes
    monkeypatch.setattr(ai_findings, "review_findings",
                        lambda row, statuses=None: {
                            "available": True, "findings": [],
                            "ce_gate_ledger": [{"gate": "quality_degraded", "id": "x"}]})
    monkeypatch.setattr(routes, "_mc_section", lambda d: {"available": False})
    monkeypatch.setattr(routes, "_blind_view", lambda d: {"state": "ok"})
    monkeypatch.setattr(routes, "_module_view", lambda *a, **k: {"state": "ok"})
    monkeypatch.setattr(routes, "_attach_anchor_warnings", lambda d, f: None)
    out = routes._ai_view({}, statuses={})
    assert out["ce_gate_ledger"] == [{"gate": "quality_degraded", "id": "x"}]


def test_ai_view_ledger_none_on_derive_failure(monkeypatch):
    """派生失败 → 账本与发现一并如实 None（不阻断详情读取）。"""
    from app.api import routes_local_owned_reviews as routes

    def boom(row, statuses=None):
        raise RuntimeError("derive fail")

    monkeypatch.setattr(ai_findings, "review_findings", boom)
    monkeypatch.setattr(routes, "_mc_section", lambda d: {"available": False})
    monkeypatch.setattr(routes, "_blind_view", lambda d: {"state": "ok"})
    monkeypatch.setattr(routes, "_module_view", lambda *a, **k: {"state": "ok"})
    out = routes._ai_view({}, statuses={})
    assert out["findings"] is None
    assert out["ce_gate_ledger"] is None
