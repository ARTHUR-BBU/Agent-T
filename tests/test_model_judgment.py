# -*- coding: utf-8 -*-
"""卡 B 层 2-S2（模型判定服务）回归。

覆盖：
1. 开关：MODEL_JUDGMENT_ENABLED 默认 false（生产不置位）；关=零行为变化；
2. 四处声明同源同值钉（照 #237/S1 模式）：ReviewState、worker _RESULT_KEYS、
   jobs _RESULT_FIELDS、详情 _DETAIL_FIELDS——缺一处用户面即不可见；
3. Schema v0.16 组装面：程序回填（facts/rule_status/hardline_hit/consistent/
   pending）+模型产出面合并；total=程序求和；
4. 标记链（v0.16 不硬拒意见）：dispute_incomplete / upgrade_evidence_missing /
   hardline_na_by_model / quote_mismatch——重问一次+标记交用户，不丢条目；
5. 结构非法→定向重问一次→仍败降级（rule_fallback 全款：total/reference_score
   置 null、extra_findings 置空、临时总评≠未见实质风险、overall_reason 固定句）；
6. 留白映射（方案 B，严格视图层）：rule_status_mapped=需关注、引擎原值保留；
   tisvc 真实夹具：blank 引文=留白行原文、文案不含「缺失」类措辞（老钱 P8
   条件①）；
7. 七形态+多命中+blank 映射探针（构造+真实夹具）；
8. 管线/worker 层：开关开=model_judgment 键落库且 scorecard 等引擎侧输出
   与开关关逐键相同（老钱 P8 条件②），仅 model_judgment 键新增。
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Optional

import pytest

from app.services import model_judgment as mj
from tests.test_owned_review_jobs import jobs  # noqa: F401

_REPO = Path(__file__).resolve().parents[1]
_MINI = "甲方乙方约定：货款验收合格后支付。争议向法院起诉。适用中华人民共和国法律。"


def _fake_model_review(**_kw):
    """评分/补盲降级形态（零 LLM）：与 test_review_stages 同款注入。"""
    return {
        "scorecard": {"available": False, "reason": "no_llm_key"},
        "blind_candidates": [],
        "blind_skipped_messages": [],
        "blind_skipped_reason": None,
        "blind_enabled": False,
    }


@pytest.fixture
def review_env(monkeypatch):
    """零 LLM 确定环境：注入降级模型，清理两个层 2 开关。"""
    from app.graph import pipeline
    monkeypatch.setattr(pipeline, "run_model_review", _fake_model_review)
    monkeypatch.delenv("FACT_INVENTORY_ENABLED", raising=False)
    monkeypatch.delenv("MODEL_JUDGMENT_ENABLED", raising=False)
    return pipeline


@pytest.fixture(autouse=True)
def _no_llm_keys(monkeypatch):
    """单元面禁读真实 Key（真实模型自检走独立脚本，不进 CI）。"""
    from app.services import llm_ask
    monkeypatch.setattr(llm_ask, "_deepseek_key", lambda: None)
    monkeypatch.setattr(llm_ask, "_zhipu_key", lambda: None)
    monkeypatch.setattr(llm_ask, "_xai_key", lambda: None)


# ---------- 桩件：判定 payload 构造 ----------

_SEG_WEIGHTS = {"A": 12, "B": 24, "C": 14, "D": 16, "E": 14, "F": 10, "G": 10}


def _segments(scores: Optional[dict[str, int]] = None, comment: str = "ok") -> dict[str, Any]:
    scores = scores or {k: max(w - 2, 0) for k, w in _SEG_WEIGHTS.items()}
    return {k: {"score": scores.get(k, 0), "comment": comment} for k in _SEG_WEIGHTS}


def _hit_entry(item_id: str = "payment", status: str = "需关注", segment: str = "C",
               rule_class: str = "hardline", quote: str = "货款验收合格后支付") -> dict[str, Any]:
    return {"id": item_id, "name": "测试条目", "segment": segment, "kind": "regular",
            "engine_status": status,
            "facts": [{"fact_type": "hit", "present": True, "span_start": 7,
                       "span_end": 7 + len(quote), "quote": quote,
                       "locator": "第1行", "source": "need_attention",
                       "rule_class": rule_class, "rule_id": f"{item_id}#r0",
                       "primary": True}]}


def _payload_item(item_id: str, status: str = "需关注", reason: str = "规则所述风险形态在场",
                  **extra: Any) -> dict[str, Any]:
    row = {"item_id": item_id, "model_status": status, "model_reason": reason,
           "hardline_dispute": None, "upgrade_evidence": None,
           "evidence_span": None, "user_req_tagged": False}
    row.update(extra)
    return row


def _good_payload(items: list[dict[str, Any]], reference_score: int = 75,
                  tier: str = "有几处要留心", **extra: Any) -> str:
    payload: dict[str, Any] = {
        "items": items,
        "extra_findings": [],
        "user_requirements_conclusion": {"answer_given": False, "conclusions": []},
        "segments": _segments(),
        "reference_score": reference_score,
        "tier": tier,
        "overall_reason": "存在需关注条目，逐条见列表。",
    }
    payload.update(extra)
    return json.dumps(payload, ensure_ascii=False)


def _run(entries: list[dict[str, Any]], responses: list[str], **kw: Any) -> dict[str, Any]:
    """服务直调桩：chat_fn 依序返回 responses，捕获 system/user。"""
    captured: dict[str, Any] = {"calls": 0, "system": "", "user": ""}

    def chat(system: str, user: str) -> str:
        captured["calls"] += 1
        captured["system"], captured["user"] = system, user
        idx = min(captured["calls"] - 1, len(responses) - 1)
        return responses[idx]

    inventory = {"category": "procurement", "category_label": "采购", "entries": entries,
                 "counts": {"total": len(entries), "present": 1, "absent": 0, "exempted": 0}}
    kw.setdefault("category", "procurement")
    out = mj.run_model_judgment(text=_MINI, fact_inventory=inventory, items=[],
                                chat_fn=chat, **kw)
    out["_probe"] = captured
    return out


# ---------- 1. 开关 ----------

def test_toggle_defaults_off(monkeypatch):
    from app.services.model_judgment import is_model_judgment_enabled
    monkeypatch.delenv("MODEL_JUDGMENT_ENABLED", raising=False)
    assert is_model_judgment_enabled() is False


@pytest.mark.parametrize("value", ["0", "false", "off", "", "garbage"])
def test_toggle_rejects_non_truthy(monkeypatch, value):
    from app.services.model_judgment import is_model_judgment_enabled
    monkeypatch.setenv("MODEL_JUDGMENT_ENABLED", value)
    assert is_model_judgment_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "on", "TRUE"])
def test_toggle_accepts_truthy(monkeypatch, value):
    from app.services.model_judgment import is_model_judgment_enabled
    monkeypatch.setenv("MODEL_JUDGMENT_ENABLED", value)
    assert is_model_judgment_enabled() is True


# ---------- 2. 四处声明 + 传播 ----------

def test_state_schema_declares_model_judgment():
    from app.graph.pipeline import ReviewState
    assert "model_judgment" in ReviewState.__annotations__


def test_propagation_at_real_call_sites():
    """传播断言（真实调用点源码）：判定节点受开关门控+只增键不写回引擎侧
    键（老钱 P8 条件②红线：若层 2 视图结论回流影响档位或分数须重新过目签认）。"""
    from app.graph import pipeline as pl
    node_src = inspect.getsource(pl.node_model_judgment)
    assert "is_model_judgment_enabled()" in node_src, "节点必须受开关门控"
    assert "run_model_judgment(" in node_src, "节点必须调用判定服务"
    assert 'final.get("model_judgment")' in inspect.getsource(pl.run_review), \
        "run_review 返回结构必须透出判定键"
    # 红线提醒在案（老钱 P8 条件②：写进代码注释）
    assert "必须重新过目签认" in (inspect.getsource(pl.node_model_judgment)
                          + inspect.getsource(mj))
    # 判定节点不写回引擎侧键：节点唯一产出是 model_judgment 键（items/scorecard
    # 只读不写——items 作为判定输入出现是合法的）
    returns = {line.strip() for line in node_src.splitlines() if "return" in line}
    assert any("model_judgment" in r for r in returns), "节点必须产出判定键"
    assert not any(('"items"' in r or '"scorecard"' in r) and "get" not in r
                   for r in returns), "节点不得写回引擎侧键"


def test_whitelists_same_source_same_value():
    """三白名单同源同值钉（照 #237/S1 模式）——四处声明缺一处即用户面不可见
    （或 commit 误判结构无效把正常审查打成失败）。"""
    from app.api.routes_local_owned_reviews import _DETAIL_FIELDS, _detail_fields_view
    from app.services import owned_review_jobs
    from app.services.owned_review_worker import _PARTIAL_ALLOWED_KEYS, _RESULT_KEYS

    judgment = {"run_meta": {"schema_version": "0.16"}, "items": [], "total": 88}
    result = {"items": [{"id": "payment"}], "model_judgment": judgment}

    assert "model_judgment" in _RESULT_KEYS, "worker 结果白名单必须含 model_judgment"
    assert "model_judgment" in _PARTIAL_ALLOWED_KEYS, "阶段落盘白名单必须同步放行"
    worker_value = {key: result[key] for key in _RESULT_KEYS if key in result}["model_judgment"]
    assert "model_judgment" in owned_review_jobs._RESULT_FIELDS, \
        "commit 透传白名单必须含 model_judgment"
    assert set(result) <= owned_review_jobs._RESULT_FIELDS | {"category", "category_label"}
    assert "model_judgment" in _DETAIL_FIELDS, "详情白名单必须含 model_judgment"
    row = {"status": "done", "model_judgment": judgment}
    detail_value = _detail_fields_view(row).get("model_judgment")

    assert worker_value == detail_value == judgment


def test_detail_view_omits_model_judgment_when_absent():
    """开关关=详情 payload 无 model_judgment 键（有值才下发，与 S1 同口径）。"""
    from app.api.routes_local_owned_reviews import _detail_fields_view
    off = _detail_fields_view({"status": "done"})
    assert "model_judgment" not in off, "行内无判定时详情必须不出现该键"
    judgment = {"run_meta": {}, "items": []}
    on = _detail_fields_view({"status": "done", "model_judgment": judgment})
    assert on["model_judgment"] == judgment


# ---------- 3. Schema v0.16 组装面 ----------

def test_happy_path_schema_shape():
    """开关开全链：结构=Schema v0.16（程序化比对），total=程序求和。"""
    entry = _hit_entry()
    out = _run([entry], [_good_payload([_payload_item("payment")], reference_score=75,
                                       tier="有几处要留心")])
    probe = out.pop("_probe")
    assert probe["calls"] == 1 and probe["user"], "模型调用必须发生且带输入"
    assert "系统提示" not in probe["system"] or "安全规则" in probe["system"], "注入防线必须挂载"
    expected_keys = {"run_meta", "items", "extra_findings", "user_requirements_conclusion",
                     "segments", "total", "reference_score", "tier", "overall_reason",
                     "tier_source", "degraded", "degrade_reason", "counters"}
    assert expected_keys <= set(out), f"Schema 顶层缺键: {expected_keys - set(out)}"
    assert out["degraded"] is False and out["degrade_reason"] is None
    assert out["tier_source"] == "model"
    assert out["total"] == sum(_SEG_WEIGHTS.values()) - 2 * len(_SEG_WEIGHTS), "total=程序求和"
    meta = out["run_meta"]
    assert meta["schema_version"] == "0.16" and meta["prompt_version"].startswith("sha-")
    assert meta["run_id"] and meta["batch_id"] and meta["model"]
    assert meta["stance"] == "neutral"
    row = out["items"][0]
    assert {"item_id", "facts", "rule_status", "rule_status_mapped", "model_status",
            "model_reason", "consistent", "consistent_mapped", "pending_user_confirm",
            "user_decision", "hardline_hit", "hardline_dispute", "upgrade_evidence",
            "dispute_incomplete", "upgrade_evidence_missing", "quote_mismatch",
            "evidence_span", "user_req_tagged"} <= set(row)
    assert out["counters"]["schema_rejected_retry"] == 0


def test_program_backfill_hardline_and_consistent():
    """程序回填面：hardline_hit 按 rule_class=hardline 命中写法判（程序算，
    模型自称忽略）；consistent 按引擎原值算、consistent_mapped 对映射后值算。"""
    hardline = _hit_entry("payment", status="需关注", rule_class="hardline")
    plain = _hit_entry("term", status="通过", rule_class="heuristic")
    plain["facts"] = []
    rows = [_payload_item("payment", "需关注"), _payload_item("term", "通过")]
    out = _run([hardline, plain], [_good_payload(rows)])
    by_id = {r["item_id"]: r for r in out["items"]}
    assert by_id["payment"]["hardline_hit"] is True
    assert by_id["payment"]["rule_status"] == "需关注"
    assert by_id["payment"]["consistent"] is True
    assert by_id["payment"]["pending_user_confirm"] is False
    assert by_id["term"]["hardline_hit"] is False
    # 模型自称 hardline_hit=false 不影响程序回填
    rows2 = [_payload_item("payment", "需关注"),
             dict(_payload_item("term", "通过"), hardline_hit=False)]
    out2 = _run([hardline, plain], [_good_payload(rows2)])
    assert {r["item_id"]: r for r in out2["items"]}["payment"]["hardline_hit"] is True


def test_blank_mapping_view_layer_and_engine_value_preserved():
    """方案 B 留白映射：含 blank 事实条目 rule_status_mapped=需关注；引擎原值
    （通过/未找到）原样保留；consistent_mapped 对映射后值算。"""
    blank = {"id": "term", "name": "期限", "segment": "B", "kind": "regular",
             "engine_status": "通过",
             "facts": [
                 {"fact_type": "hit", "present": True, "span_start": 0, "span_end": 20,
                  "quote": "合同期限自2026年1月1日起至2026年12月31日止。",
                  "locator": "第1行", "source": "pass_rules", "rule_class": "heuristic",
                  "rule_id": "term#r0", "primary": True},
                 {"fact_type": "blank", "present": True, "span_start": 30, "span_end": 34,
                  "quote": "委托期限", "locator": "第3行（条款骨架在场、内容留白，签署前须填写）",
                  "source": "matcher:procurement_term", "rule_class": "heuristic",
                  "rule_id": None, "primary": False}]}
    out = _run([blank], [_good_payload([_payload_item("term", "通过",
                                                       reason="已写明期限；另有委托期限栏空白，签署前须填写或删除")],
                                        reference_score=85, tier="有几处要留心")])
    row = out["items"][0]
    assert row["rule_status"] == "通过", "引擎原值必须原样保留（严格视图层）"
    assert row["rule_status_mapped"] == "需关注", "含 blank 事实条目映射为需关注"
    assert row["consistent"] is True, "consistent 按引擎原值算"
    assert row["consistent_mapped"] is False, "consistent_mapped 对映射后值算"
    assert row["pending_user_confirm"] is False, "映射不制造不一致（视图层）"
    assert mj.FIXED_BLANK_SENTENCE == "骨架在场、内容空白、签署前须填写"


def test_pending_user_confirm_derivation():
    """pending 派生（v0.15）：consistent=false 或 rule_status=红线 即 true。"""
    disagree = _hit_entry("payment", status="需关注", rule_class="heuristic")
    plain = _hit_entry("term", status="通过", rule_class="heuristic")
    rows = [_payload_item("payment", "通过"), _payload_item("term", "通过")]
    out = _run([disagree, plain], [_good_payload(rows)])
    by_id = {r["item_id"]: r for r in out["items"]}
    assert by_id["payment"]["consistent"] is False
    assert by_id["payment"]["pending_user_confirm"] is True
    assert by_id["term"]["pending_user_confirm"] is False


# ---------- 4. 标记链（v0.16：不硬拒意见，只重问与标记） ----------

def test_dispute_incomplete_when_four_requirements_missing():
    """缺四要件：dispute_incomplete+计数+pending；条目不丢不降级。"""
    entry = _hit_entry("payment", status="需关注", rule_class="hardline")
    row = dict(_payload_item("payment", "通过"),
               hardline_dispute={"quote": "签约即付全款"})  # 缺 span/category/reason
    out = _run([entry], [_good_payload([row], reference_score=88, tier="有几处要留心")])
    item = out["items"][0]
    assert item["dispute_incomplete"] is True
    assert item["pending_user_confirm"] is True
    assert out["counters"]["hardline_dispute_incomplete"] == 1
    assert out["degraded"] is False, "缺依据=标记交用户，不整卷降级"
    assert mj.FIXED_DISPUTE_INCOMPLETE


def test_dispute_complete_counts_and_uncategorized():
    entry = _hit_entry("payment", status="需关注", rule_class="hardline")
    row = dict(_payload_item("payment", "通过"),
               hardline_dispute={"quote": "货款验收合格后支付", "span": [7, 17],
                                 "category": "未归类", "reason": "该写法在本合同语境不构成风险，理由充分。"})
    out = _run([entry], [_good_payload([row], reference_score=88, tier="有几处要留心")])
    assert out["counters"]["hardline_disputed"] == 1
    assert out["counters"]["hardline_dispute_uncategorized"] == 1
    assert out["items"][0]["dispute_incomplete"] is None


def test_upgrade_evidence_missing_and_upgraded():
    """硬约束 3a：需关注改判通过应带逐字证据；缺→标记+计数+pending（盲评
    头号指标）；带→rule_attention_upgraded。"""
    entry = _hit_entry("payment", status="需关注", rule_class="heuristic")
    missing = _run([entry], [_good_payload([_payload_item("payment", "通过")],
                                           reference_score=88, tier="有几处要留心")])
    item = missing["items"][0]
    assert item["upgrade_evidence_missing"] is True
    assert item["pending_user_confirm"] is True
    assert missing["counters"]["upgrade_evidence_missing"] == 1
    assert missing["counters"]["rule_attention_upgraded"] == 0
    assert mj.FIXED_UPGRADE_MISSING

    good = dict(_payload_item("payment", "通过"),
                upgrade_evidence={"quote": "货款验收合格后支付", "span": [7, 17]})
    ok = _run([entry], [_good_payload([good], reference_score=88, tier="有几处要留心")])
    assert ok["counters"]["rule_attention_upgraded"] == 1
    assert ok["items"][0]["upgrade_evidence_missing"] is None


def test_hardline_na_by_model_marked_not_rejected():
    """硬红线判本类不适用不拒：hardline_na_by_model+pending+专属固定句（不并入
    dispute_incomplete）。"""
    entry = _hit_entry("payment", status="需关注", rule_class="hardline")
    out = _run([entry], [_good_payload([_payload_item("payment", "本类不适用")],
                                       reference_score=88, tier="有几处要留心")])
    item = out["items"][0]
    assert out["counters"]["hardline_na_by_model"] == 1
    assert item["dispute_incomplete"] is None, "不并入 dispute_incomplete"
    assert item["pending_user_confirm"] is True
    assert mj.FIXED_HARDLINE_NA == "规则命中硬红线，模型判本类不适用，两边意见相反，请用户核对"


def test_quote_mismatch_retry_then_mark_no_drop():
    """引文不符：重问一次→仍不符→quote_mismatch=true 交用户；条目照常输出、
    整卷不降级；rejected=首次不符事件数、unresolved=重问后仍不符条目数。"""
    entry = _hit_entry("payment", status="需关注", rule_class="hardline")
    bad = dict(_payload_item("payment", "通过"),
               hardline_dispute={"quote": "签约即付全款，绝无拖欠", "span": [7, 17],
                                 "category": "例外约定", "reason": "合同另有约定排除该写法适用。"})
    good = dict(_payload_item("payment", "通过"),
                hardline_dispute={"quote": "货款验收合格后支付", "span": [7, 17],
                                  "category": "例外约定", "reason": "合同另有约定排除该写法适用。"})
    bad_payload = _good_payload([bad], reference_score=88, tier="有几处要留心")
    good_payload = _good_payload([good], reference_score=88, tier="有几处要留心")
    out = _run([entry], [bad_payload, bad_payload])
    item = out["items"][0]
    assert out["counters"]["quote_mismatch_rejected"] == 2, \
        "首次不符事件计数（编造引文+编造坐标各计一件——S2.5 起坐标无效也入校验）"
    assert out["counters"]["quote_mismatch_unresolved"] == 1, "重问后仍不符条目数"
    assert item["quote_mismatch"] is True
    assert item["item_id"] == "payment", "条目照常输出（不丢条目）"
    assert out["degraded"] is False, "引文不符不整卷降级"
    assert out["_probe"]["calls"] == 2, "重问恰一次"
    assert mj.FIXED_QUOTE_MISMATCH

    out2 = _run([entry], [bad_payload, good_payload])
    item2 = out2["items"][0]
    assert out2["counters"]["quote_mismatch_rejected"] == 2, \
        "坏载荷首轮引文+坐标两件事件（坐标入校验后计数口径）"
    assert out2["counters"]["quote_mismatch_unresolved"] == 0
    assert item2["quote_mismatch"] is None
    assert out2["counters"]["hardline_disputed"] == 1, "修好的引文走正常异议计数"


# ---------- 5. 结构非法→重问一次→仍败降级（rule_fallback 全款） ----------

def _fallback_asserts(out: dict[str, Any], reason: str) -> None:
    assert out.pop("_probe")["calls"] == 2, "定向重问恰一次"
    assert out["degraded"] is True and out["degrade_reason"] == reason
    assert out["tier_source"] == "rule_fallback"
    assert out["total"] is None and out["reference_score"] is None
    assert out["extra_findings"] == [], "降级置空额外发现（写死）"
    assert out["tier"] != "未见实质风险", "临时总评不得为未见实质风险"
    assert out["user_requirements_conclusion"]["answer_given"] is False
    assert out["user_requirements_conclusion"]["unanswered_note"] == mj.FIXED_UNANSWERED_NOTE
    assert out["overall_reason"], "overall_reason 程序回填不得为空"
    assert out["items"], "条目全集保留（档位回退规则档位）"


def test_enum_violation_retry_then_degrade():
    entry = _hit_entry("payment", status="需关注", rule_class="heuristic")
    bad = json.dumps({**json.loads(_good_payload([_payload_item("payment", "没问题")]))},
                     ensure_ascii=False)
    out = _run([entry], [bad, bad])
    assert out["counters"]["schema_rejected_retry"] == 1
    _fallback_asserts(out, "parse_failed")


def test_enum_violation_retry_recovers():
    entry = _hit_entry("payment", status="需关注", rule_class="heuristic")
    bad = json.dumps({**json.loads(_good_payload([_payload_item("payment", "没问题")]))},
                     ensure_ascii=False)
    good = _good_payload([_payload_item("payment", "需关注")], reference_score=75,
                         tier="有几处要留心")
    out = _run([entry], [bad, good])
    assert out.pop("_probe")["calls"] == 2
    assert out["degraded"] is False
    assert out["counters"]["schema_rejected_retry"] == 1


def test_fact_status_incompatibility_degrades():
    """硬约束 4：在场形态判「未找到」=结构非法 → 重问 → 仍败降级。"""
    entry = _hit_entry("payment", status="需关注", rule_class="heuristic")
    bad = _good_payload([_payload_item("payment", "未找到")])
    out = _run([entry], [bad, bad])
    _fallback_asserts(out, "parse_failed")


def test_absent_attention_missing_span_marked_not_degraded():
    """复跑前最后一修（项目经理 2027-01-02）：absent 判需关注两次输出都带不
    出合法 evidence_span → 条目级标记 evidence_span_missing 交用户，**不降级**
    （原结构拒绝=一条目陪葬全卷 22 条，违 v0.16 范式；盲评 33 run 实证
    absent 给不出 span 是常态）。"""
    entry = {"id": "lease-mc-01", "name": "登记备案", "segment": "A", "kind": "missing_clause",
             "engine_status": "未找到",
             "facts": [{"fact_type": "absent", "present": False, "span_start": None,
                        "span_end": None, "quote": "", "locator": "配置词表未检出",
                        "source": "fulltext_search", "rule_class": "existence",
                        "rule_id": None, "primary": False}]}
    bad = _good_payload([_payload_item("lease-mc-01", "需关注")])
    out = _run([entry], [bad, bad])
    assert out.pop("_probe")["calls"] == 2, "定向重问一次仍保留（给模型补坐标机会）"
    assert out["degraded"] is False, "缺 span=条目级标记，整卷不降级"
    item = out["items"][0]
    assert item["evidence_span_missing"] is True
    assert item["pending_user_confirm"] is True
    assert item["model_status"] == "需关注", "条目照常输出（判定意见不丢）"
    assert out["counters"]["evidence_span_missing"] == 1, "计数器单列"

    # 修好路径：重问补出合法 span → 无标记不计数
    good = dict(_payload_item("lease-mc-01", "需关注"), evidence_span=[0, 5])
    out2 = _run([entry], [bad, _good_payload([good])])
    assert out2["degraded"] is False
    assert out2["items"][0]["evidence_span"] == [0, 5]
    assert out2["items"][0]["evidence_span_missing"] is None
    assert out2["counters"]["evidence_span_missing"] == 0


def test_no_llm_key_degrades_with_reason():
    from app.services.reason_codes import Reason
    entry = _hit_entry("payment", status="通过", rule_class="heuristic")
    inventory = {"entries": [entry], "counts": {"total": 1}}
    out2 = mj.run_model_judgment(text=_MINI, fact_inventory=inventory, items=[],
                                 category="procurement", chat_fn=None)
    assert out2["degraded"] is True
    assert out2["degrade_reason"] == Reason.NO_LLM_KEY.value
    assert out2["tier"] == "有几处要留心", "全通过折算不出未见实质风险"
    assert out2["tier_source"] == "rule_fallback"


def test_fallback_tier_mapping_signals():
    """临时总评折算（冻结映射 v1）：红线/硬红线→风险很大；需关注→有实质风险。"""
    hardline = _hit_entry("payment", status="需关注", rule_class="hardline")
    attention = _hit_entry("term", status="需关注", rule_class="heuristic")
    inventory = {"entries": [hardline, attention], "counts": {"total": 2}}
    out = mj.run_model_judgment(text=_MINI, fact_inventory=inventory, items=[],
                                category="procurement", chat_fn=None)
    assert out["tier"] == "风险很大"
    assert "硬红线命中 1 处置顶" in out["overall_reason"]
    inventory2 = {"entries": [attention], "counts": {"total": 1}}
    out2 = mj.run_model_judgment(text=_MINI, fact_inventory=inventory2, items=[],
                                 category="procurement", chat_fn=None)
    assert out2["tier"] == "有实质风险"
    # 仅留白映射需关注 → 有几处要留心
    blank_only = {"id": "term", "engine_status": "通过", "segment": "B", "kind": "regular",
                  "facts": [{"fact_type": "blank", "present": True, "span_start": 0,
                             "span_end": 4, "quote": "委托期限", "locator": "第1行",
                             "source": "matcher", "rule_class": "heuristic",
                             "rule_id": None, "primary": False}]}
    inventory3 = {"entries": [blank_only], "counts": {"total": 1}}
    out3 = mj.run_model_judgment(text=_MINI, fact_inventory=inventory3, items=[],
                                 category="procurement", chat_fn=None)
    assert out3["tier"] == "有几处要留心"


# ---------- 6. 自洽/封顶/留白段满分 ----------

def test_tier_score_self_consistency_fix():
    """tier 不落区间：程序改数字保自洽（retier 留痕），档位不硬拒模型。"""
    entry = _hit_entry("payment", status="通过", rule_class="heuristic")
    out = _run([entry], [_good_payload([_payload_item("payment", "通过")],
                                       reference_score=75, tier="未见实质风险")])
    assert out["tier"] == "有几处要留心", "75 落 70–89 区间"
    assert out["counters"]["tier_score_mismatch_blocked"] >= 1
    assert out["counters"]["retier_blocked_rescored"] >= 1


def test_reference_score_capped_by_total_and_hardline():
    entry = _hit_entry("payment", status="需关注", rule_class="hardline")
    total = sum(_SEG_WEIGHTS.values()) - 2 * len(_SEG_WEIGHTS)
    out = _run([entry], [_good_payload([_payload_item("payment", "需关注")],
                                       reference_score=total + 20, tier="未见实质风险")])
    assert out["reference_score"] == min(total, 89), "reference_score ≤ total 且硬红线 <90"
    assert out["reference_score"] < 90


def test_cap_semantics_counters_on_first_output():
    """两道上限语义（程序算、按首次输出、老钱四条口径）。"""
    attention_c = _hit_entry("payment", status="需关注", rule_class="heuristic",
                             segment="C")
    out = _run([attention_c], [_good_payload([_payload_item("payment", "需关注")],
                                             reference_score=95, tier="未见实质风险")])
    assert out["counters"]["cap_semantics_violation_clean"] == 1, "有需关注参考分 ≥90"
    assert out["counters"]["cap_semantics_violation_core"] == 0
    attention_b = _hit_entry("payment", status="需关注", rule_class="heuristic",
                             segment="B")
    out2 = _run([attention_b], [_good_payload([_payload_item("payment", "需关注")],
                                              reference_score=80, tier="有几处要留心")])
    assert out2["counters"]["cap_semantics_violation_core"] == 1, "核心段需关注参考分 >74"
    assert out2["counters"]["cap_semantics_violation_clean"] == 0


def test_blank_segment_full_score_violation_counter():
    """留白条目所在段给满分 → blank_segment_full_score_violation 单列报。"""
    blank = {"id": "term", "engine_status": "通过", "segment": "A", "kind": "regular",
             "facts": [{"fact_type": "blank", "present": True, "span_start": 0,
                        "span_end": 4, "quote": "委托期限", "locator": "第1行",
                        "source": "matcher", "rule_class": "heuristic",
                        "rule_id": None, "primary": False}]}
    rows = [_payload_item("term", "需关注")]
    seg_scores = {k: max(w - 2, 0) for k, w in _SEG_WEIGHTS.items()}
    seg_scores["A"] = _SEG_WEIGHTS["A"]  # A 段满分
    out = _run([blank], [_good_payload(rows, reference_score=70, tier="有几处要留心",
                                       segments=_segments(seg_scores))])
    assert out["counters"]["blank_segment_full_score_violation"] == 1
    seg_scores["A"] = _SEG_WEIGHTS["A"] - 1
    out2 = _run([blank], [_good_payload(rows, reference_score=70, tier="有几处要留心",
                                        segments=_segments(seg_scores))])
    assert out2["counters"]["blank_segment_full_score_violation"] == 0


# ---------- 7. 补充要求结论 ----------

def test_user_requirements_none_state_structural():
    """「无」态：模型输出 conclusions → 结构非法重问；「无」与空串同口径
    （normalize 归一化）。"""
    entry = _hit_entry("payment", status="通过", rule_class="heuristic")
    bad = _good_payload([_payload_item("payment", "通过")],
                        user_requirements_conclusion={
                            "answer_given": True, "conclusions": [
                                {"text": "付款节奏正常", "source_item_ids": ["payment"],
                                 "tag": "应补充要求"}]})
    good = _good_payload([_payload_item("payment", "通过")])
    out = _run([entry], [bad, good], user_requirements="无")
    assert out["degraded"] is False and out["_probe"]["calls"] == 2
    urc = out["user_requirements_conclusion"]
    assert urc["requirements_text"] == "", "「无」态归一化为空（硬约束 9）"
    assert urc["conclusions"] == []


def test_user_requirements_conclusion_collected():
    entry = _hit_entry("payment", status="通过", rule_class="heuristic")
    payload = _good_payload([dict(_payload_item("payment", "通过"), user_req_tagged=True)],
                            user_requirements_conclusion={
                                "answer_given": True, "conclusions": [
                                    {"text": "付款节奏正常", "source_item_ids": ["payment"],
                                     "tag": "应补充要求"}]})
    out = _run([entry], [payload], user_requirements="付款节奏是否合理？")
    urc = out["user_requirements_conclusion"]
    assert urc["answer_given"] is True
    assert urc["requirements_text"] == "付款节奏是否合理？"
    assert urc["conclusions"][0]["text"] == "付款节奏正常"
    assert urc["conclusions"][0]["source_item_ids"] == ["payment"]
    assert urc["unanswered_note"] is None
    assert out["items"][0]["user_req_tagged"] is True


# ---------- 8b. 合同全文可定位回取（层 2 修漏报承重墙，项目经理 2027-01-01 追加令） ----------

def test_fulltext_paging_delivers_mid_document_risk_clause():
    """构造「引擎锚点在 A 段、风险段在 B 段」夹具：模型输入必须包含 B 段可达
    路径（分页全文，非只发锚点句）+要求包「通读条款段落」句在 system。"""
    filler = "第九条 双方按合同约定履行各自义务，相关通知以书面形式送达对方。"
    anchor = "第二条 付款方式：验收合格后支付。"
    # 风险段放在 ~9000 字处（旧头尾采样 6000 字射程外——锚点句法不可达）
    risk = "第十二条 逾期交付的，甲方有权直接解除本合同且无需承担任何责任，乙方不得要求赔偿。"
    body = [anchor]
    while sum(len(x) for x in body) < 9000:
        body.append(filler)
    body.append(risk)
    while sum(len(x) for x in body) < 12000:
        body.append(filler)
    long_text = "\n".join(body) + "\n"

    from app.prompts import model_judgment as prompts
    from app.services.checklist import load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory
    cfg = load_checklist("procurement")
    engine = run_checklist(long_text, "procurement", configuration=cfg)
    inv = build_fact_inventory(long_text, engine["items"], cfg)

    user = prompts.build_user_prompt(long_text, inv, cfg, user_requirements="")
    assert risk in user, "中段风险条款必须随判定输入可达（分页全文，非只发锚点句）"
    assert anchor in user
    assert "第" in user and "页/共" in user and "原文字符" in user, "分页必须带页码与原文字符定位"

    system = prompts.build_system_prompt(
        [{"key": "A", "name": "主体", "weight": 12}], [])
    assert "不得只依据引擎引句本身" in system, "要求包『通读条款段落』句必须照抄在案"

    # 服务层：真实调用时 captured user 含风险段（承重墙在真实调用点生效）
    captured: dict[str, str] = {}

    def chat(system: str, user: str) -> str:
        captured["system"], captured["user"] = system, user
        rows = []
        for e in inv["entries"]:
            status = "通过" if e["engine_status"] == "通过" else "需关注"
            # absent 判需关注必须带 evidence_span（硬约束 4）
            rows.append(dict(_payload_item(str(e["id"]), status), evidence_span=[7, 17]))
        return _good_payload(rows, reference_score=80, tier="有几处要留心")

    out = mj.run_model_judgment(text=long_text, fact_inventory=inv, items=[],
                                category="procurement", configuration=cfg, chat_fn=chat)
    assert out["degraded"] is False
    assert risk in captured["user"], "真实判定调用输入必须包含锚点外风险段原文"
    assert "通读该条目引句所在的条款段落" in captured["system"]


def test_oversized_text_selects_anchor_pages_and_marks_omissions():
    """超长卷（>120k）：锚点页±邻页+首末页必选，省略页如实标注（不静默）。"""
    from app.prompts import model_judgment as prompts
    filler = "第十条 本条为填充内容，用于撑起超长文本的分页边界测试。"
    text = filler * 7400 + "第十二条 甲方有权直接解除本合同且无需承担责任。"
    assert len(text) > prompts.JUDGMENT_FULLTEXT_LIMIT, \
        "夹具必须超上传封顶（全文上限与上传硬顶对齐）"
    spans = [(len(text) - 30, len(text) - 1)]  # 锚点在文末
    paged = prompts.build_paged_contract(text, spans)
    assert "未随本轮输入" in paged, "省略页必须如实标注"
    assert "甲方有权直接解除本合同" in paged, "锚点所在页必须入选"




def _engine_inventory(text: str, category: str):
    from app.services.checklist import load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory
    cfg = load_checklist(category)
    engine = run_checklist(text, category, configuration=cfg)
    return engine, build_fact_inventory(text, engine["items"], cfg)


# ---------- 8. 七形态+多命中+blank 映射探针（构造+真实夹具） ----------

def test_seven_fact_forms_reach_judgment():
    """层 1 七形态事实各至少一条进判定（构造真实引擎+清单，非手工 dict）。"""
    texts = [
        ("procurement", "第一条 标的：办公设备一批。\n第二条 付款方式：签约即付全款。\n"),  # hit
        ("procurement", "甲方：北京某某有限公司，法定代表人：张三。乙方：上海某某有限公司。"),  # exempted_hit
        ("procurement", "甲方：北京某某有限公司，负责采购。本合同经双方协商签订，一式两份各自存档，争议提交当地法院解决。"
                        "双方确认附件与主文一致，附件清单另行制作并签章确认后生效，未尽事宜依合同法处理。"
                        "签署栏：法定代表人：张三（授权代表签字）"),  # superseded_hit
        ("procurement", "合同期限自2026年1月1日起至2026年12月31日止。\n第三条 委托期限"),  # blank
        ("procurement", "第七条 货到后三日内未提出书面异议的，视为验收合格。"),  # condition_hit
        ("lease", "第五条 房屋租赁应当办理登记备案手续。\n第一条 出租人将房屋出租给承租人居住。"),  # keyword_hit
        ("lease", "第一条 出租人将房屋出租给承租人居住使用。"),  # absent
    ]
    seen: dict[str, str] = {}
    for category, text in texts:
        _engine, inv = _engine_inventory(text, category)
        for entry in inv["entries"]:
            for fact in entry["facts"]:
                seen.setdefault(fact["fact_type"], entry["id"])
    missing = {k for k in ("hit", "exempted_hit", "superseded_hit", "blank",
                           "condition_hit", "keyword_hit", "absent") if k not in seen}
    assert not missing, f"七形态探针缺形态: {missing}"


def test_multi_hit_and_blank_reach_judgment_with_real_fixtures():
    """真实夹具：多命中（硬红线埋在普通写法后）+blank 映射进判定输入面。"""
    # 多命中：lease_four_risk rent_payment 引擎首中普通写法、硬红线同卷在场
    text = (_REPO / "fixtures" / "lease_four_risk.txt").read_text(encoding="utf-8")
    _engine, inv = _engine_inventory(text, "lease")
    entry = next(e for e in inv["entries"] if e["id"] == "rent_payment")
    assert any(f.get("rule_class") == "hardline" for f in entry["facts"])
    # blank：tisvc 真实夹具（技术服务期限栏留白）
    tisvc = (_REPO / "fixtures-tisvc" / "tisvc-most-2001.txt").read_text(encoding="utf-8")
    _engine2, inv2 = _engine_inventory(tisvc, "technical_service")
    blank_facts = [f for e in inv2["entries"] for f in e["facts"] if f["fact_type"] == "blank"]
    assert blank_facts, "tisvc 夹具应产出 blank 事实（技术服务期限栏留白）"


def test_roster_rule_notes_reach_prompt():
    """codex P2 #349（真 bug 实锤复现后修）：规则原话注释必须随名册进提示词
    （键匹配修复前查找键与存储键永不相交、note 全量静默丢失）。真实配置
    payment 条 need_attention 规则自带 note（背靠背+法释〔2024〕11号）。"""
    from app.prompts.model_judgment import build_roster_block
    from app.services.checklist import load_checklist
    cfg = load_checklist("procurement")
    inv = {"entries": [_hit_entry("payment", status="需关注", rule_class="hardline")]}
    roster = build_roster_block(inv, cfg)
    assert "该写法规则原话：" in roster, "命中写法的规则原话必须进名册（必达）"
    assert "背靠背" in roster, "payment#r0 的 note 原文必须可达"


def test_extra_redline_finding_forces_conservative_tier():
    """codex P2 #339：红线级额外发现 + tier=未见实质风险 + 参考分 ≥90——
    跨字段校验入校验链（定向重问一次），重问不改程序往保守压+留痕
    （硬约束 10：自洽约束只往保守压，不整卷降级）。"""
    entry = _hit_entry("payment", status="通过", rule_class="heuristic")
    findings = [{"quote": "货款验收合格后支付", "span": [7, 17],
                 "reason": "现金流硬伤", "severity_hint": "红线"}]
    scores = {k: 13 for k in _SEG_WEIGHTS}  # total=91，自洽区间内
    payload = _good_payload([_payload_item("payment", "通过")],
                            reference_score=92, tier="未见实质风险",
                            extra_findings=findings, segments=_segments(scores))
    out = _run([entry], [payload, payload])
    assert out["_probe"]["calls"] == 2, "跨字段违规必须触发定向重问一次"
    assert out["degraded"] is False, "重问不改=保守压留痕，不整卷降级"
    assert out["tier"] != "未见实质风险", "红线在案不得轻判未见实质风险"
    assert out["reference_score"] <= 89, "红线在案参考分必须 <90"
    assert out["counters"]["retier_blocked_rescored"] >= 1, "程序保守压必须留痕"


def test_upgrade_evidence_fabricated_tail_not_counted():
    """codex P2 #5118474350：真原文+捏造尾巴的引文不得计升级成功——quote
    逐字校验与 span 校验两道门独立并行，切片⊂引文容错不替代逐字校验。"""
    entry = _hit_entry("payment", status="需关注", rule_class="heuristic")
    fabricated = dict(_payload_item("payment", "通过"),
                      upgrade_evidence={"quote": "货款验收合格后支付。本句之后全为捏造尾巴。",
                                        "span": [7, 17]})
    bad = _good_payload([fabricated], reference_score=88, tier="有几处要留心")
    out = _run([entry], [bad, bad])
    assert out["counters"]["rule_attention_upgraded"] == 0, \
        "真原文+捏造尾巴不得计升级成功（两道门并行）"
    assert out["items"][0]["upgrade_evidence_missing"] is True, \
        "捏造证据记缺失标记交用户"
    assert out["items"][0]["quote_mismatch"] is True, "引文逐字不符照常标记"
    assert out["degraded"] is False


def test_absent_span_trace_logs_first_output(caplog):
    """codex P2 #5118474352：首发打点必须在相容性拒绝/重问**之前**——首次
    遗漏即使被重问修正也要留下记录（首发缺失率恒 0=验收线摆设）。"""
    import logging

    entry = {"id": "lease-mc-01", "name": "登记备案", "segment": "A",
             "kind": "missing_clause", "engine_status": "未找到",
             "facts": [{"fact_type": "absent", "present": False, "span_start": None,
                        "span_end": None, "quote": "", "locator": "配置词表未检出",
                        "source": "fulltext_search", "rule_class": "existence",
                        "rule_id": None, "primary": False}]}
    bad = _good_payload([_payload_item("lease-mc-01", "需关注")])  # 缺 evidence_span
    good = _good_payload([dict(_payload_item("lease-mc-01", "需关注"),
                               evidence_span=[0, 5])])
    with caplog.at_level(logging.WARNING, logger="app.services.model_judgment"):
        out = _run([entry], [bad, good])
    assert out["degraded"] is False, "重问修好=正常出档"
    assert any("Absent-span first-output missing" in r.getMessage()
               and "lease-mc-01" in r.getMessage()
               for r in caplog.records), \
        "首次遗漏必须在校验拒绝/重问之前打点留痕"


def test_findings_and_conclusion_quote_mismatch_flagged():
    """codex P2 #345：编造引文只在 extra_findings/补充要求结论里——也必须
    触发逐字校验+重问；重问不改则逐条 quote_mismatch 标记（不静默不删除）。"""
    entry = _hit_entry("payment", status="通过", rule_class="heuristic")
    bad_findings = [{"quote": "完全编造的引文不存在", "span": [0, 4],
                     "reason": "风险说明", "severity_hint": "需关注"}]
    bad_conclusions = [{"text": "付款节奏正常", "quote": "另一条编造引文也不存在",
                        "source_item_ids": ["payment"], "tag": "应补充要求"}]
    bad = _good_payload([_payload_item("payment", "通过")],
                        reference_score=75, tier="有几处要留心",
                        extra_findings=bad_findings,
                        user_requirements_conclusion={
                            "answer_given": True, "conclusions": bad_conclusions})
    out = _run([entry], [bad, bad], user_requirements="付款节奏是否合理？")
    assert out["_probe"]["calls"] == 2, "发现/结论引文不符必须触发定向重问一次"
    assert out["counters"]["quote_mismatch_rejected"] == 3, \
        "两处不符各自计数（发现引文+发现坐标+结论引文=3 件，坐标无效同入校验）"
    assert out["counters"]["quote_mismatch_unresolved"] == 2, "重问后仍不符逐条计数"
    assert out["extra_findings"][0]["quote_mismatch"] is True, "发现级逐条标记"
    assert out["user_requirements_conclusion"]["conclusions"][0]["quote_mismatch"] is True, \
        "结论级逐条标记"
    assert out["degraded"] is False, "引文不符不整卷降级"
    assert len(out["extra_findings"]) == 1, "不丢发现"
    assert len(out["user_requirements_conclusion"]["conclusions"]) == 1, "不丢结论"

    # 修好路径：重问后引文逐字达标 → 无标记
    good_findings = [{"quote": "货款验收合格后支付", "span": [7, 17],
                      "reason": "风险说明", "severity_hint": "需关注"}]
    good_conclusions = [{"text": "付款节奏正常", "quote": "货款验收合格后支付",
                         "source_item_ids": ["payment"], "tag": "应补充要求"}]
    good = _good_payload([_payload_item("payment", "通过")],
                         reference_score=75, tier="有几处要留心",
                         extra_findings=good_findings,
                         user_requirements_conclusion={
                             "answer_given": True, "conclusions": good_conclusions})
    out2 = _run([entry], [bad, good], user_requirements="付款节奏是否合理？")
    assert out2["counters"]["quote_mismatch_unresolved"] == 0
    assert "quote_mismatch" not in out2["extra_findings"][0]
    assert "quote_mismatch" not in out2["user_requirements_conclusion"]["conclusions"][0]


def test_tisvc_blank_quote_is_blank_line_not_missing_wording():
    """老钱 P8 条件①：tisvc 样卷（tisvc-most-2001 第 118 行「技术服务期限：」
    留白）blank 事实 quote=留白栏目原文行；文案不含「缺失」类措辞——留白如实
    写「栏目存在、值为留白」，不得渲染成条款缺失或虚构实质内容。"""
    tisvc = (_REPO / "fixtures-tisvc" / "tisvc-most-2001.txt").read_text(encoding="utf-8")
    _engine, inv = _engine_inventory(tisvc, "technical_service")
    lines = tisvc.splitlines()
    line118 = lines[117]  # 「2．技术服务期限：」+ 留白（0 基下标 117 = 第 118 行）
    assert "技术服务期限" in line118
    term = next(e for e in inv["entries"] if e["id"] == "schedule")
    blanks = [f for f in term["facts"] if f["fact_type"] == "blank"]
    assert blanks, "技术服务期限栏留白必须产出 blank 事实"
    fact = blanks[0]
    assert fact["span_start"] is not None
    raw_span = tisvc[fact["span_start"]:fact["span_end"]]
    assert "服务期限" in raw_span, f"blank 事实坐标必须覆盖留白栏目行：{raw_span!r}"
    assert "服务期限" in fact["quote"], f"引文必须指向留白栏目行本身：{fact['quote']!r}"
    assert fact["quote"].strip() in line118, "引文（去空白）必须是留白栏目原文行内容"
    for bad in ("缺失", "未找到", "缺条款", "无此条款"):
        assert bad not in fact["quote"] and bad not in fact["locator"], \
            f"留白文案不得渲染成缺失：{fact['locator']}"
    assert ("留白" in fact["locator"]) or ("空白" in fact["locator"]), \
        "locator 必须如实写栏目留白形态"
    # 全品类 blank 事实面同口径：不出现「缺失」类措辞（保密栏留白一并核对）
    for e in inv["entries"]:
        for f in e["facts"]:
            if f["fact_type"] == "blank":
                for bad in ("缺失", "未找到"):
                    assert bad not in f["quote"] and bad not in f["locator"]
    # 判定输出面：映射=需关注；固定句在案且不含「缺失」类措辞
    out = _run([term], [_good_payload([_payload_item("schedule", "通过",
                                                      reason="已写明其他内容；另有技术服务期限栏空白，签署前须填写或删除")],
                                      reference_score=85, tier="有几处要留心")])
    assert out["items"][0]["rule_status_mapped"] == "需关注"
    assert out["items"][0]["rule_status"] == term["engine_status"], "引擎原值保留"
    assert mj.FIXED_BLANK_SENTENCE == "骨架在场、内容空白、签署前须填写"
    assert "缺失" not in mj.FIXED_BLANK_SENTENCE


# ---------- 9. 管线/worker 层：开关双态 ----------

def test_pipeline_toggle_off_zero_behavior_change(review_env):
    """开关双态（关）：返回结构与基线逐键相同，无 model_judgment 键。"""
    pipeline = review_env
    baseline = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert "model_judgment" not in baseline
    assert "fact_inventory" not in baseline
    again = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert again == baseline


def test_pipeline_toggle_on_judgment_key_only_addition(review_env, monkeypatch):
    """开关双态（开）：model_judgment 键落库；引擎侧输出（scorecard/items 等）
    与开关关逐键相同——仅 model_judgment 键新增（老钱 P8 条件②）。"""
    pipeline = review_env
    fixed = {"run_meta": {"schema_version": "0.16"}, "items": [], "total": 88,
             "tier": "有几处要留心", "tier_source": "model", "degraded": False}

    def fake_judgment(**_kw):
        return dict(fixed)

    monkeypatch.setattr(pipeline.judgment_service, "run_model_judgment", fake_judgment)
    monkeypatch.setenv("FACT_INVENTORY_ENABLED", "1")
    monkeypatch.setenv("MODEL_JUDGMENT_ENABLED", "0")
    off = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert "model_judgment" not in off
    assert "fact_inventory" in off

    monkeypatch.setenv("MODEL_JUDGMENT_ENABLED", "1")
    on = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert on["model_judgment"] == fixed, "开关开=判定键落库"
    assert {k: v for k, v in on.items() if k != "model_judgment"} == off, \
        "引擎侧输出必须与开关关逐键相同（映射严格视图层）"
    assert on["scorecard"] == off["scorecard"], "scorecard 逐键不变"


def test_pipeline_toggle_on_without_inventory_stays_off(review_env, monkeypatch):
    """层 1 清单缺席（S1 开关未开）=无判定对象：判定键不出现。"""
    pipeline = review_env
    monkeypatch.setenv("MODEL_JUDGMENT_ENABLED", "1")
    result = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert "model_judgment" not in result


def test_pipeline_judgment_failure_soft_degrades(review_env, monkeypatch):
    pipeline = review_env
    monkeypatch.setenv("MODEL_JUDGMENT_ENABLED", "1")
    monkeypatch.setenv("FACT_INVENTORY_ENABLED", "1")

    def boom(**_kw):
        raise RuntimeError("判定故障探针")

    monkeypatch.setattr(pipeline.judgment_service, "run_model_judgment", boom)
    result = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert result["error"] == ""
    assert result["items"]
    assert "model_judgment" not in result, "判定缺席=不落键，规则主链不受影响"


def test_worker_commits_model_judgment_into_review_row(jobs, monkeypatch):  # noqa: F811
    """账户 worker：结果含判定键时过白名单校验+commit 透传，行内逐字节同值
    （照 test_fact_inventory_wiring 同款夹具）。"""
    import app.services.owned_review_worker as worker_module
    from app.services import owned_llm_transport
    from app.services.owned_llm_ledger import OwnedLLMLedger
    from app.services.owned_review_worker import OwnedReviewWorker
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore

    accounts, owned, service, _admin, _a, alice, _b = jobs
    RuleVersionStore(accounts).initialize(_admin, "procurement",
                                          capture_rule_snapshot("procurement").config_bytes)
    ledger = OwnedLLMLedger(service)
    monkeypatch.setattr(owned_llm_transport, "_PROCESS_MODE", "1")

    judgment = {"run_meta": {"schema_version": "0.16"}, "items": [], "total": 88}

    def fake(filename, raw, **_kw):
        return {"text": "x", "items": [{"id": "payment"}], "policies": [],
                "category": "procurement", "category_label": "采购合同", "error": "",
                "scorecard": {"available": False, "reason": "no_llm_key"},
                "completion": "fully_complete", "model_judgment": judgment}

    monkeypatch.setattr(worker_module, "run_review", fake)
    runner = OwnedReviewWorker(service, ledger)
    raw = "采购合同：甲方向乙方购买设备。".encode()
    rid, job, secret = service.create(alice, filename="fiction.txt",
                                      category="procurement", raw=raw,
                                      require_precheck=False)
    assert runner.run(alice, job, secret, raw=raw) == rid
    review = owned.get(alice, rid)
    assert review["status"] == "done"
    assert review["model_judgment"] == judgment, "判定必须随 commit 落库（同源同值）"
    # 详情接口取法同值
    from app.api.routes_local_owned_reviews import _detail_fields_view
    assert _detail_fields_view(review).get("model_judgment") == judgment
