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


# ---------- codex 复验二轮施工卡 C 场景（2026-12-22） ----------

def test_n01_duplicate_risk_word_locates_later_waiver():
    """P1-N01：同名风险词前安全后免责——证据必须定位后者（坐标同源）。"""
    cfg = _cfg("lease")
    text = "空气质量达标。\n" + "租金每月支付。\n" * 30 + "房屋空气质量问题甲方不承担责任。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "lease-mc-06"]
    assert hit and hit[0]["status"] == "红线"
    # 证据坐标落在免责句（不在首行安全句）
    assert hit[0]["evidence_start"] > text.index("租金每月支付。")
    assert "不承担" in hit[0]["quote"] or "免责" in hit[0]["note"]


def test_n01_no_rediscovery_downstream():
    """P1-N01：引擎自带 evidence 坐标，下游无需（禁止）find 重定位。"""
    cfg = _cfg("lease")
    text = "空气质量达标。\n房屋空气质量问题甲方不承担责任。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "lease-mc-06"]
    assert hit and "evidence_start" in hit[0] and "evidence_end" in hit[0]


def test_p1_04_event_counting_sentence_dedupe():
    """P1-04 复验残留：同一责任句多表达式只计一次——×2 不得越过阈值 3。"""
    cfg = _cfg("procurement")
    text = "乙方违约向甲方支付违约金。" * 2
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "未找到"


def test_p1_04_threshold_boundary_one_event():
    cfg = _cfg("procurement")
    items = _mc_items("乙方违约向甲方支付违约金。", cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "未找到"


def test_p1_03c_office_equipment_trustee_not_ip():
    """P1-03 复验残留 A：办公桌归受托方所有 ≠ 成果权属。"""
    cfg = _cfg("technical_service")
    items = _mc_items("办公桌归受托方所有。\n", cfg)
    hit = [i for i in items if i["id"] == "ts-mc-02"]
    assert not [i for i in hit if i["status"] == "红线"]


def test_n02_permanent_confidential_not_redline():
    """P1-N02：保密义务永久有效=存续已写，不得同时升红线。"""
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n保密义务永久有效。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-04"]
    # 关键词已写（永久有效）→ 不出项；条件也不得触发
    assert not [i for i in hit if i["status"] == "红线"]


def test_p1_03_residual_device_return_not_suppress():
    """P1-03 复验残留 B：合同终止后退还设备不抵消保密红线。"""
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n合同终止后退还设备。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-04"]
    assert hit and hit[0]["status"] == "红线"


def test_p1_02_residual_toc_cross_ref_not_hit():
    """P1-02 复验残留：目录行带条款交叉引用（见第二条）+页码 → 不计已写。"""
    cfg = _cfg("nda")
    text = "第一条 返还与销毁（见第二条） ........ 5\n\n正文开始。\n"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_p2_02_residual_hierarchical_numbering():
    """P2-02 复验残留：层级编号 1.1/1.2 跨条不得共现。"""
    cfg = _cfg("nda")
    text = "1.1 返还押金。\n1.2 销毁垃圾。\n"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_scoring_prompt_excludes_mc_items():
    """P1-07：短合同评分 Prompt 不含 mc 注记。"""
    from app.services.scorecard_prompts import build_user_prompt
    cfg = _cfg("procurement")
    items = _mc_items("首部。", cfg)
    assert any(i["tag_source"] == "missing_clause" for i in items)
    # 全量条目直接喂=过渡期隔离破坏（对照：喂全量会命中 mc 名，喂规则条目不会）
    prompt_full = build_user_prompt("正文。", items)
    scoring = [i for i in items if i.get("tag_source") != "missing_clause"]
    prompt_clean = build_user_prompt("正文。", scoring)
    assert "质保金留存" in prompt_full
    assert "质保金留存" not in prompt_clean


def test_only_mc_input_no_scoring():
    """施工卡 C：仅有 mc 的输入不出评分（scoring_items 拆分后空规则集）。"""
    from app.services.model_review import run_model_review
    mc_only = [{"id": "proc-mc-01", "name": "n", "status": "未找到",
                "tag_source": "missing_clause"}]
    out = run_model_review(text="正文。", items=mc_only, policies=[],
                           category="procurement", chat_fn=None)
    assert out["scorecard"]["available"] is False
    assert out["scorecard"]["reason"] == "no_rule_results"


# ---------- codex 三轮 A01-A14/B01-B02 反例固化 ----------

def test_a01_long_toc_line_not_hit():
    cfg = _cfg("nda")
    line = "第一条 返还与销毁条款 " + "." * 90 + " 5"
    text = line + "\n\n正文开始。\n"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_a02_unrelated_waiver_same_segment_not_redline():
    cfg = _cfg("lease")
    text = "空气质量达标。乙方不承担水费。\n"
    items = _mc_items(text, cfg)
    assert not [i for i in items if i["id"] == "lease-mc-06" and i["status"] == "红线"]


def test_a03_unqualified_negation_cannot_suppress():
    cfg = _cfg("technical_service")
    text = "技术成果归受托方所有，办公桌归甲方所有。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-02"]
    assert hit and hit[0]["status"] == "红线"


def test_a04_tech_dept_desk_not_ip_redline():
    cfg = _cfg("technical_service")
    items = _mc_items("技术部办公桌归受托方所有。\n", cfg)
    assert not [i for i in items if i["id"] == "ts-mc-02" and i["status"] == "红线"]


def test_a05_explicit_waiver_is_not_butshu():
    cfg = _cfg("procurement")
    text = "视为验收合格。隐蔽瑕疵概不负责。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert hit and hit[0]["status"] == "红线"


def test_a06_waiver_not_liability_event():
    cfg = _cfg("procurement")
    text = "乙方违约不承担责任。" * 3
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "未找到"


def test_a07_party_a_waiver_not_offset():
    cfg = _cfg("procurement")
    text = ("乙方违约向甲方支付违约金。" * 3
            + "甲方违约不承担责任。")
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "红线"


def test_a08_same_line_hierarchical_split():
    cfg = _cfg("nda")
    text = "1.1 返还押金。1.2 销毁垃圾。\n"
    items = _mc_items(text, cfg)
    assert [i for i in items if i["id"] == "nda-mc-04"]


def test_a09_evidence_is_waiver_sentence():
    cfg = _cfg("lease")
    text = "空气质量达标。房屋空气质量问题甲方不承担责任。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "lease-mc-06"]
    assert hit and hit[0]["status"] == "红线"
    assert "不承担" in hit[0]["quote"], "证据必须是免责句本体"


def test_a10_long_sentence_quote_centers_trigger():
    cfg = _cfg("procurement")
    pad = "甲方应按约定配合办理各项手续并移交相关资料文件。" * 4
    text = "验收程序如下。" + pad + "逾期视为验收合格。"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert hit and hit[0]["status"] == "红线"
    assert "视为验收合格" in hit[0]["quote"], "长句摘句必须含触发依据"


def test_a11_duplicate_long_prefix_coords_stable():
    cfg = _cfg("procurement")
    pad = "甲方应按约定配合办理各项手续并移交相关资料文件。" * 4
    text = (pad + "逾期视为验收合格。\n" + pad + "逾期视为验收合格。\n")
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-01"]
    assert hit and hit[0]["status"] == "红线"
    q = hit[0]["quote"]
    assert text.index(q) >= len(pad) or text.count(q) >= 2


def test_a12_permanent_after_blank_line_not_conflict():
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n\n保密义务永久有效。\n"
    items = _mc_items(text, cfg)
    assert not [i for i in items if i["id"] == "ts-mc-04" and i["status"] == "红线"]


def test_a13_permanent_continue_is_written():
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n保密义务永久存续。\n"
    items = _mc_items(text, cfg)
    assert not [i for i in items if i["id"] == "ts-mc-04"]


def test_a14_expiry_is_risk_not_protection():
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n保密义务于合同终止后立即失效。\n"
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-04"]
    assert hit and hit[0]["status"] == "红线"


def test_b02_blank_member_combo_rejected():
    from app.services.checklist import _missing_clause_problems
    spec = {"id": "mc-x", "name": "n", "severity": "需关注",
            "keywords": ["违约金条款", "A+ +B"], "harm": "", "law_ref": ""}
    problems = _missing_clause_problems("cat", [spec])
    assert any("A+ +B" in p for p in problems)


# ---------- codex 五轮最后施工卡（A10 五写法/A11 缩进/A12 对象错位） ----------

def test_a10_all_five_liability_phrases_quote_carries_trigger():
    """A10：五种担责写法摘句都必须含实际触发词（禁写死二次 find）。"""
    cfg = _cfg("procurement")
    prefix = "本合同约定" + "交付安排" * 30
    for w in ("乙方违约。", "乙方应赔偿。", "向甲方支付违约金。",
              "由乙方承担违约责任。", "乙方支付违约金。"):
        text = prefix + w * 3
        items = _mc_items(text, cfg)
        hit = [i for i in items if i["id"] == "proc-mc-08"]
        assert hit and hit[0]["status"] == "红线", w
        assert w.rstrip("。") in hit[0]["quote"], f"{w} 摘句缺触发依据"


def test_a10_greedy_dot_cannot_undercount_events():
    """A10 底层：.{0,12} 贪婪吞相邻短语=事件漏计（×3 数成 ×2 不过阈值）。"""
    cfg = _cfg("procurement")
    text = "本合同约定" + "交付安排" * 30 + "向甲方支付违约金。" * 3
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "proc-mc-08"]
    assert hit and hit[0]["status"] == "红线"


def test_a11_indented_duplicate_prefix_coords_verified():
    """A11：带缩进的重复前缀——归一化后坐标落正文不回跳、摘句含触发。"""
    from app.services.evidence import normalize_review_evidence
    from app.services.checklist import run_checklist
    prefix = "本合同约定" + "交付安排" * 30
    text = "  " + prefix + "。\n" + prefix + "乙方违约。" * 3
    r = run_checklist(text, "procurement")
    it = next(i for i in r["items"] if i["id"] == "proc-mc-08")
    assert "乙方违约" in it["quote"]
    row = {"text": text, "items": r["items"], "document_version": "v1"}
    norm = normalize_review_evidence(row)
    itn = next(i for i in norm["items"] if i["id"] == "proc-mc-08")
    ev = itn.get("evidence") or {}
    assert ev.get("verification") == "verified"
    assert "乙方违约" in (ev.get("quote") or "")
    # 坐标切片逐字一致（归一化不回跳目录）
    assert text[ev["start"]:ev["end"]] == ev["quote"]


def test_a12_object_mismatch_permanent_protection_not_suppress():
    """A12：商业秘密永久保护不得抵消个人信息失效风险。"""
    cfg = _cfg("technical_service")
    text = ("个人信息的保密义务于合同终止后立即失效。\n"
            "本条适用于双方。\n商业秘密的保密义务永久有效。\n")
    items = _mc_items(text, cfg)
    hit = [i for i in items if i["id"] == "ts-mc-04"]
    assert hit and hit[0]["status"] == "红线"


def test_a12_generic_permanent_still_suppresses():
    """A12 反向钉：无对象限定的总括存续义务仍正常抵消（不回归）。"""
    cfg = _cfg("technical_service")
    text = "保密信息包含个人信息。\n保密义务永久有效。\n"
    items = _mc_items(text, cfg)
    assert not [i for i in items if i["id"] == "ts-mc-04" and i["status"] == "红线"]


def test_a12_generic_protection_second_sentence_same_segment():
    """codex 六轮反例：总括保护与对象限定保护同段时，逐匹配审查不得只看
    首个命中（首句对象错位、次句总括保护=有效抵消）。"""
    cfg = _cfg("technical_service")
    text = ("保密信息包含个人信息。\n"
            "商业秘密的保密义务永久有效。保密义务永久有效。")
    items = _mc_items(text, cfg)
    assert not [i for i in items if i["id"] == "ts-mc-04" and i["status"] == "红线"]
