# -*- coding: utf-8 -*-
"""层 1 规则事实清单（fact_inventory.py）单元测试。

覆盖：命中条目 span/quote 与引擎证据同源、缺失条目 present=false +
「配置词表未检出」、unless 豁免形态的事实呈现、mc 词表命中未出项的完备
回填、lease 与 procurement 两品类管线各一、清单结构契约、事实层措辞不越界
（bbu 四句：规则只报事实，判定交模型）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services.checklist import load_checklist, run_checklist
from app.services.fact_inventory import ABSENT_LOCATOR, build_fact_inventory

_REPO = Path(__file__).resolve().parents[1]


def _cfg(name: str) -> dict:
    return load_checklist(name)


# ---------- 命中条目：span/quote 与引擎证据同源（procurement） ----------

_PROC_HIT_TEXT = (
    "第一条 标的：办公设备一批。\n"
    "第二条 付款方式：签约即付全款，货物送达前付清。\n"
    "第三条 验收：货到七日内验收。"
)


def test_hit_fact_span_and_quote_match_engine_evidence():
    cfg = _cfg("procurement")
    engine = run_checklist(_PROC_HIT_TEXT, "procurement", configuration=cfg)
    inv = build_fact_inventory(_PROC_HIT_TEXT, engine["items"], cfg)

    hit_entries = [e for e in inv["entries"]
                   if any(f["fact_type"] == "hit" for f in e["facts"])]
    assert hit_entries, "至少应有一条命中事实"

    payment = next(e for e in inv["entries"] if e["id"] == "payment")
    fact = next(f for f in payment["facts"] if f["fact_type"] == "hit")
    assert fact["present"] is True
    # span 与引擎证据坐标同源（P1-N01：判断与证据定位同一份坐标）
    assert _PROC_HIT_TEXT[fact["span_start"]:fact["span_end"]]
    engine_payment = next(i for i in engine["items"] if i["id"] == "payment")
    assert fact["quote"] == engine_payment["quote"]  # 摘句不重定位
    assert fact["locator"].startswith("第") and fact["locator"].endswith("行")

    # 全部 hit 事实与引擎条目 evidence 逐条对齐
    engine_by_id = {i["id"]: i for i in engine["items"] if i.get("evidence_start") is not None}
    for e in hit_entries:
        src = engine_by_id.get(e["id"])
        assert src is not None
        f = next(f for f in e["facts"] if f["fact_type"] == "hit")
        assert (f["span_start"], f["span_end"]) == (src["evidence_start"], src["evidence_end"])
        assert f["quote"] == src["quote"]


# ---------- 缺失条目：present=false + 「配置词表未检出」 ----------

_LEASE_MISSING_TEXT = (
    "第一条 出租人将房屋出租给承租人居住使用。\n"
    "第二条 租金每月五千元，押金为两个月租金。\n"
    "第三条 租赁期限自签订之日起一年。"
)


def test_missing_clause_entry_present_false():
    cfg = _cfg("lease")
    engine = run_checklist(_LEASE_MISSING_TEXT, "lease", configuration=cfg)
    inv = build_fact_inventory(_LEASE_MISSING_TEXT, engine["items"], cfg)

    mc = next(e for e in inv["entries"] if e["id"] == "lease-mc-01")
    assert mc["kind"] == "missing_clause"
    assert mc["engine_status"] == "未找到"
    fact = mc["facts"][0]
    assert fact["present"] is False
    assert fact["fact_type"] == "absent"
    assert fact["span_start"] is None and fact["span_end"] is None
    assert fact["quote"] == ""
    assert fact["locator"] == ABSENT_LOCATOR == "配置词表未检出"


def test_regular_missing_entry_present_false():
    cfg = _cfg("procurement")
    engine = run_checklist(_PROC_HIT_TEXT, "procurement", configuration=cfg)
    inv = build_fact_inventory(_PROC_HIT_TEXT, engine["items"], cfg)
    missing = [e for e in inv["entries"] if e["engine_status"] == "未找到"
               and e["kind"] == "regular" and not any(f.get("present") for f in e["facts"])]
    assert missing, "无豁免/留白形态的未找到条目应出 absent 事实"
    for e in missing:
        assert all(f["fact_type"] == "absent" and f["locator"] == ABSENT_LOCATOR
                   for f in e["facts"])


# ---------- unless 豁免形态的事实呈现（procurement subject 完备型） ----------

_PROC_EXEMPT_TEXT = "甲方：北京某某有限公司，法定代表人：张三。乙方：上海某某有限公司。"


def test_unless_exempted_form_presented_as_fact():
    cfg = _cfg("procurement")
    engine = run_checklist(_PROC_EXEMPT_TEXT, "procurement", configuration=cfg)
    subject = next(i for i in engine["items"] if i["id"] == "subject")
    assert subject["status"] != "需关注"  # 引擎被 unless 豁免+完备型兜底洗为通过

    inv = build_fact_inventory(_PROC_EXEMPT_TEXT, engine["items"], cfg)
    entry = next(e for e in inv["entries"] if e["id"] == "subject")
    assert entry["engine_status"] == subject["status"]
    # 风险词形（甲方/有限公司）在原文在场：事实清单必须呈现豁免形态
    ex = [f for f in entry["facts"] if f["fact_type"] == "exempted_hit"]
    assert ex, "unless 豁免形态应呈现为 exempted_hit 事实"
    for f in ex:
        assert f["present"] is True and f["exempted"] is True
        slice_text = _PROC_EXEMPT_TEXT[f["span_start"]:f["span_end"]]
        assert slice_text and slice_text in _PROC_EXEMPT_TEXT
        assert "豁免" in f["locator"]
        assert f["rule_id"].startswith("subject#r")


# ---------- codex P2 回归：聚合期限命中不吞并独立留白事实 ----------

_PROC_AGG_TEXT = (
    "合同期限自2026年1月1日起至2026年12月31日止。\n"
    "第三条 委托期限"
)


def test_aggregated_term_hit_keeps_independent_blank_fact():
    cfg = _cfg("procurement")
    engine = run_checklist(_PROC_AGG_TEXT, "procurement", configuration=cfg)
    term = next(i for i in engine["items"] if i["id"] == "term")
    # 引擎侧形态钉住：聚合 anchored 通过 + blank_flag 旗标在场（codex 原例场景）
    assert term["status"] == "通过"
    assert term.get("blank_flag") is True

    inv = build_fact_inventory(_PROC_AGG_TEXT, engine["items"], cfg)
    entry = next(e for e in inv["entries"] if e["id"] == "term")
    blanks = [f for f in entry["facts"] if f["fact_type"] == "blank"]
    assert blanks, "聚合 hit_type=anchored 伴随独立空白时必须恢复 blank 事实"
    f = blanks[0]
    assert f["present"] is True
    assert _PROC_AGG_TEXT[f["span_start"]:f["span_end"]] == "委托期限"
    assert "留白" in f["locator"]
    # populated 期限主事实同时在场（两边都不丢）
    assert any(x["fact_type"] == "hit" and x["present"] for x in entry["facts"])


# ---------- mc 词表命中未出项：完备回填（lease-mc-01） ----------

def test_mc_keyword_hit_covered_without_engine_item():
    cfg = _cfg("lease")
    text = "第五条 房屋租赁应当办理登记备案手续。\n" + _LEASE_MISSING_TEXT
    engine = run_checklist(text, "lease", configuration=cfg)
    # 引擎侧：命中不出项（只进覆盖账）
    assert not [i for i in engine["items"] if i["id"] == "lease-mc-01"]

    inv = build_fact_inventory(text, engine["items"], cfg)
    mc = next(e for e in inv["entries"] if e["id"] == "lease-mc-01")
    assert mc["kind"] == "missing_clause"
    assert mc["engine_status"] is None  # 引擎未出项（覆盖账命中）
    fact = mc["facts"][0]
    assert fact["fact_type"] == "keyword_hit"
    assert fact["present"] is True
    assert text[fact["span_start"]:fact["span_end"]] == "登记备案"
    assert fact["source"] == "mc_keyword"


# ---------- 两品类管线各一 ----------

def test_procurement_pipeline_entry_shape():
    cfg = _cfg("procurement")
    engine = run_checklist(_PROC_HIT_TEXT, "procurement", configuration=cfg)
    inv = build_fact_inventory(_PROC_HIT_TEXT, engine["items"], cfg)
    assert inv["category"] == "procurement"
    engine_ids = {i["id"] for i in engine["items"] if i.get("status") != "本类不适用"}
    inv_ids = {e["id"] for e in inv["entries"]}
    assert engine_ids <= inv_ids  # 引擎每个非 na 条目都有清单条目
    assert all(e["kind"] in ("regular", "missing_clause") for e in inv["entries"])
    assert inv["counts"]["total"] == len(inv["entries"])


def test_lease_pipeline_entry_shape():
    cfg = _cfg("lease")
    engine = run_checklist(_LEASE_MISSING_TEXT, "lease", configuration=cfg)
    inv = build_fact_inventory(_LEASE_MISSING_TEXT, engine["items"], cfg)
    assert inv["category"] == "lease"
    engine_ids = {i["id"] for i in engine["items"] if i.get("status") != "本类不适用"}
    inv_ids = {e["id"] for e in inv["entries"]}
    assert engine_ids <= inv_ids
    assert inv["counts"]["present"] + inv["counts"]["absent"] == inv["counts"]["total"]
    assert inv["counts"]["total"] >= len(engine_ids)


# ---------- bbu 四句回归：事实层措辞不越界（真实采购 YAML，零 LLM） ----------
# 卡 B 立论：规则只报事实，判定交模型——locator 不得替模型下「已写/确无」结论
# （bbu 反例：「乙方无需开具发票」词形在场≠开具义务在场）

_BBU_SENTENCES = [
    # (原文, mc id, 预期事实形态)
    ("乙方无需开具发票。", "proc-mc-04", "keyword_hit"),  # 否定句：词形在场非义务在场
    ("乙方在付款前开具发票。", "proc-mc-04", "keyword_hit"),
    ("第七条 乙方应向甲方提供税票。", "proc-mc-04", "absent"),  # 词表未检出≠确无
    ("第十条 双方约定不设质保金比例。", "proc-mc-03", "keyword_hit"),  # 不设+词形同段
]


@pytest.mark.parametrize("sentence,mc_id,expected_type", _BBU_SENTENCES)
def test_bbu_fact_layer_wording_never_judges(sentence, mc_id, expected_type):
    cfg = _cfg("procurement")
    engine = run_checklist(sentence, "procurement", configuration=cfg)
    inv = build_fact_inventory(sentence, engine["items"], cfg)
    entry = next(e for e in inv["entries"] if e["id"] == mc_id)
    for f in entry["facts"]:
        assert "已写" not in f["locator"]
        assert "确认无" not in f["locator"]
    fact = entry["facts"][0]
    assert fact["fact_type"] == expected_type
    if expected_type == "keyword_hit":
        assert fact["present"] is True
        assert "仅为字面检索结果" in fact["locator"]
        assert fact["note"].startswith("present 指词形在场")
    else:
        assert fact["present"] is False
        assert fact["locator"] == ABSENT_LOCATOR


# ---------- 结构契约 ----------

def test_inventory_structure_contract():
    cfg = _cfg("lease")
    engine = run_checklist(_LEASE_MISSING_TEXT, "lease", configuration=cfg)
    inv = build_fact_inventory(_LEASE_MISSING_TEXT, engine["items"], cfg)
    for e in inv["entries"]:
        assert {"id", "name", "segment", "kind", "engine_status", "facts"} <= set(e)
        assert e["facts"], "每个条目至少一条事实"
        for f in e["facts"]:
            assert {"fact_type", "present", "span_start", "span_end",
                    "quote", "locator", "source"} <= set(f)
            if f["present"]:
                assert isinstance(f["span_start"], int)
                assert isinstance(f["span_end"], int)
                assert f["span_start"] < f["span_end"]
            else:
                assert f["span_start"] is None and f["span_end"] is None
                assert f["locator"] == ABSENT_LOCATOR


def test_na_items_excluded_from_inventory():
    cfg = _cfg("procurement")
    engine = run_checklist(_PROC_HIT_TEXT, "procurement", configuration=cfg)
    inv = build_fact_inventory(_PROC_HIT_TEXT, engine["items"], cfg)
    na_ids = {i["id"] for i in engine["items"] if i.get("status") == "本类不适用"}
    assert not na_ids & {e["id"] for e in inv["entries"]}
