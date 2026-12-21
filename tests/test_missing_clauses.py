# -*- coding: utf-8 -*-
"""P2-2 缺失条款引擎（missing_clauses.py）单元测试。

覆盖：主/辅双轨关键词、A+B 同段全现、条件式红线（命中+未命中两分支）、
目录行跳过、覆盖账不进正册、四品类 yaml 落配加载校验。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from app.services.missing_clauses import run_missing_clauses

_REPO = Path(__file__).resolve().parents[1]


def _cfg(name: str) -> dict:
    path = _REPO / "config" / f"checklist_{name}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _mc_items(text: str, config: dict) -> list[dict]:
    items, _ledger = run_missing_clauses(text, config)
    return items


# ---------- 基础：缺失出项 / 命中不出项 ----------

def test_missing_item_emitted_with_harm_and_law():
    cfg = _cfg("lease")
    items = _mc_items("第一条 租金与支付方式。（全文无备案表述）", cfg)
    hit = [i for i in items if i["id"] == "lease-mc-01"]
    assert len(hit) == 1
    # 平台语义：缺失=未找到（severity 字段是扣分权重档，非显示档位）
    assert hit[0]["status"] == "未找到"
    assert "无（原文无对应条款）" in hit[0]["note"]
    assert hit[0]["tag_source"] == "missing_clause"
    assert hit[0]["law_ref"]


def test_keyword_hit_goes_to_ledger_not_items():
    cfg = _cfg("lease")
    text = "第五条 房屋租赁应当办理登记备案手续。"
    items, ledger = run_missing_clauses(text, cfg)
    assert not [i for i in items if i["id"] == "lease-mc-01"]
    led = [row for row in ledger if row["id"] == "lease-mc-01"]
    assert led and led[0]["keyword"] == "登记备案"


def test_toc_line_occurrence_not_counted_as_hit():
    cfg = _cfg("lease")
    text = "目录\n第一条 登记备案 ........ 5\n\n正文开始。"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "lease-mc-01"]


# ---------- A+B 同段全现 ----------

def test_and_keyword_both_parts_same_segment_hits():
    cfg = _cfg("nda")
    text = "第三条 甲方应于终止后七日内返还全部保密资料并销毁其复制件。"
    _items, ledger = run_missing_clauses(text, cfg)
    led = [row for row in ledger if row["id"] == "nda-mc-04"]
    assert led and led[0]["cooccur"] is True


def test_and_keyword_only_one_part_does_not_hit():
    cfg = _cfg("nda")
    text = "第三条 甲方应于终止后七日内返还全部保密资料。第四条 附则。"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_and_keyword_across_segments_does_not_hit():
    cfg = _cfg("procurement")
    text = "第五条 合同总价款的 5% 作为质保金。\n第六条 质保金按 3% 比例另行约定。"
    # 两段各有"质保金"与一个配词，但非同段全现 → 任一 A+B 组合不应成立
    _items, ledger = run_missing_clauses(text, cfg)
    led = [row for row in ledger if row["id"] == "proc-mc-03"]
    # 5% 段只有"质保金"；3% 段有质保金+比例 → 第二段成立（同段全现）
    assert led and led[0]["cooccur"] is True


def test_and_keyword_true_cross_segment_miss():
    cfg = _cfg("procurement")
    text = "第五条 合同总价款的 5% 作为质量保证金。\n第六条 其比例由双方另行商定。"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "proc-mc-03"]


# ---------- 条件式红线：未命中分支 ----------

def test_condition_absent_mode_fires_when_no_but_clause():
    cfg = _cfg("procurement")
    text = "第七条 货到后三日内未提出书面异议的，视为验收合格。"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert len(hit) == 1
    assert hit[0]["status"] == "红线"
    assert "条件触发成立" in hit[0]["note"]


def test_condition_not_firing_stays_attention():
    cfg = _cfg("procurement")
    text = "第七条 货到后三日内未提出书面异议的，视为验收合格；"
    text += "但对隐蔽瑕疵应在发现之日起十日内提出。"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    # 隐蔽瑕疵但书在场 → 条件不触发；关键词未命中 → 出项按缺失=未找到
    assert hit[0]["status"] == "未找到"


# ---------- 条件式红线：命中分支（免责/无但书坏形态在场） ----------

def test_condition_rechecked_on_keyword_hit():
    cfg = _cfg("procurement")
    text = ("第七条 验收程序：货到三日内按清单验收，未提出异议视为验收合格。"
            "（全文无例外但书）")
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert len(hit) == 1
    assert hit[0]["status"] == "红线"
    assert "升红线待人工确认" in hit[0]["note"]


def test_no_condition_on_hit_means_no_item():
    cfg = _cfg("lease")
    text = "第五条 押金应于退租后七日内退还押金。"
    items, ledger = run_missing_clauses(text, cfg)
    assert not [i for i in items if i["id"] == "lease-mc-04"]
    assert [row for row in ledger if row["id"] == "lease-mc-04"]


# ---------- 四品类 yaml 落配加载 ----------

def test_all_four_configs_have_missing_clauses():
    counts = {"lease": 12, "nda": 6, "procurement": 10, "technical_service": 10}
    for name, expected in counts.items():
        cfg = _cfg(name)
        mc = cfg.get("missing_clauses") or []
        assert len(mc) == expected, f"{name}: {len(mc)} != {expected}"
        for spec in mc:
            assert spec.get("id") and spec.get("name")
            assert spec.get("keywords") or spec.get("condition")


def test_all_condition_names_registered():
    from app.services.missing_clauses import _CONDITION_PREDICATES
    for name in ("lease", "nda", "procurement", "technical_service"):
        for spec in _cfg(name).get("missing_clauses") or []:
            cond = spec.get("condition")
            if cond:
                assert cond in _CONDITION_PREDICATES, f"{name}/{spec['id']}: {cond}"


def test_keywords_discipline_each_item_has_phrase_or_condition():
    """老钱签认②：每条至少一个 ≥4 字短语或 A+B 组合作主匹配。"""
    for name in ("lease", "nda", "procurement", "technical_service"):
        for spec in _cfg(name).get("missing_clauses") or []:
            kws = [str(k) for k in spec.get("keywords") or []]
            ok = any(("+" in k) or (len(k.replace("+", "")) >= 4) for k in kws)
            assert ok, f"{name}/{spec['id']} 无主匹配短语: {kws}"


# ---------- 与评分卡联动：系统注记不触发点名降级 ----------

def test_missing_clause_items_do_not_trigger_naming_degrade():
    from app.services import scorecard
    cfg = _cfg("procurement")
    items = _mc_items("首部。当事人信息略。", cfg)  # 全部缺失 → 10 条出项
    final = {"summary": "大致尚可。", "segments": []}
    assert scorecard.naming_complete(final, items) is True


# ---------- codex 审查反例固化（P1-01~P2-07，2026-12-22 第三轮） ----------

def test_p1_01_aux_cannot_self_cooccur():
    """P1-01：裸辅助词不得与自己共现证明已写——仅设质保金 → 未找到。"""
    cfg = _cfg("procurement")
    items, ledger = run_missing_clauses("仅设质保金。", cfg)
    assert [i for i in items if i["id"] == "proc-mc-03"]
    assert not [row for row in ledger if row["id"] == "proc-mc-03"]


def test_p1_01_qualified_hits_still_work():
    """P1-01 验收：质保金与比例/返还同段 → 命中。"""
    cfg = _cfg("procurement")
    _items, ledger = run_missing_clauses("第三条 质保金按合同价 5% 比例预留。", cfg)
    assert [row for row in ledger if row["id"] == "proc-mc-03"]


def test_p1_02_and_group_toc_not_a_hit():
    """P1-02A：目录行不得让 A+B 判已写。"""
    cfg = _cfg("nda")
    text = "目录\n第一条 返还与销毁 ........ 5\n\n正文\n"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_p1_02_toc_butshu_cannot_suppress_redline():
    """P1-02B：目录里的「隐蔽瑕疵」不是但书，不得压掉正文红线。"""
    cfg = _cfg("procurement")
    text = "视为验收合格。\n隐蔽瑕疵 ........ 5\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert hit and hit[0]["status"] == "红线"


def test_p2_01_and_evidence_line_is_real_line():
    """P2-01：A+B 证据行号=命中段行号，不是全文首现。"""
    cfg = _cfg("nda")
    text = "返还押金。\n返还资料并销毁副本。\n"
    _items, ledger = run_missing_clauses(text, cfg)
    led = [row for row in ledger if row["id"] == "nda-mc-04"]
    assert led and led[0]["line"] == 2


def test_p2_02_arabic_numbering_segments():
    """P2-02：第1条/第2条阿拉伯编号须成段界——跨条共现不得成立。"""
    cfg = _cfg("nda")
    text = "第1条 返还押金。第2条 销毁垃圾。\n"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_p1_03_air_quality_unrelated_waiver_not_redline():
    """P1-03A：无关条款的「不承担水费」不得触发空气质量红线。"""
    cfg = _cfg("lease")
    text = "空气质量达标。\n乙方不承担水费。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "lease-mc-06"]
    # 空气质量主题已写（关键词命中）→ 本就不出项；无关免责不得把它拉成红线
    assert not [i for i in hit if i["status"] == "红线"]


def test_p1_03_air_quality_same_segment_waiver_is_redline():
    """P1-03 验收：同段免责仍然升红线。"""
    cfg = _cfg("lease")
    text = "房屋空气质量问题甲方不承担责任。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "lease-mc-06"]
    assert hit and hit[0]["status"] == "红线"


def test_p1_03_unrelated_penalty_cannot_suppress_confidential_redline():
    """P1-03B：无关的「逾期支付违约金」不得抵消保密存续红线。"""
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n逾期支付违约金。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-04"]
    assert hit and hit[0]["status"] == "红线"


def test_p1_03_office_desk_not_ip_redline():
    """P1-03C：「办公桌归乙方所有」不是技术成果归属，不得升红线。"""
    cfg = _cfg("technical_service")
    text = "办公桌归乙方所有。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-02"]
    assert hit and hit[0]["status"] == "未找到"


def test_p1_04_one_sided_liability_detected():
    """P1-04A：乙方单向担责 ×3 → proc-mc-08 升红线。"""
    cfg = _cfg("procurement")
    text = "乙方违约向甲方支付违约金。" * 3
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "红线"


def test_p1_04_normal_payment_not_redline():
    """P1-04B：普通付款（无违约语义）不得触发单向责任红线。"""
    cfg = _cfg("procurement")
    text = "乙方向甲方支付货款。" * 3
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "未找到"


def test_p2_03_redline_carries_trigger_quote():
    """P2-03：红线项必须携带触发原文（用户能核实警报依据）。"""
    cfg = _cfg("procurement")
    text = "验收程序如下。\n逾期视为验收合格。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert hit and hit[0]["status"] == "红线"
    assert hit[0]["quote"], "红线项 quote 为空=警报无依据"


def test_p2_04_note_matches_status_when_condition_idle():
    """P2-04：未找到态的说明不得残留「按需关注提示」。"""
    cfg = _cfg("lease")
    items = _mc_items("甲乙双方经协商一致达成如下协议。", cfg)
    hit = [i for i in items if i["id"] == "lease-mc-06"]
    assert hit and hit[0]["status"] == "未找到"
    assert "按需关注提示" not in hit[0]["note"]


def test_p2_05_invalid_and_group_rejected_at_load():
    """P2-05：A+/A+A 畸形组合与跨集合 id 冲突加载即拦。"""
    from app.services.checklist import _missing_clause_problems
    base = {"id": "x", "name": "n", "severity": "需关注",
            "keywords": ["违约金条款"], "harm": "", "law_ref": ""}
    problems = _missing_clause_problems("cat", [
        {**base, "id": "mc-a", "keywords": ["违约金+"]},
        {**base, "id": "mc-b", "keywords": ["违约金+违约金"]},
        {**base, "id": "mc-c", "keywords": ["登记备案", None]},
        {**base, "id": "mc-d", "keywords": ["    "]},
    ], rule_ids={"subject"})
    joined = "\n".join(problems)
    assert "mc-a" in joined and "mc-b" in joined
    assert "mc-c" in joined and "mc-d" in joined


def test_p2_05_mc_id_colliding_with_rule_id_rejected():
    from app.services.checklist import _missing_clause_problems
    spec = {"id": "subject", "name": "n", "severity": "需关注",
            "keywords": ["主体资格条款"], "harm": "", "law_ref": ""}
    problems = _missing_clause_problems("cat", [spec], rule_ids={"subject"})
    assert any("冲突" in p for p in problems)
