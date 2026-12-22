# -*- coding: utf-8 -*-
"""语义闸 L1（件二）单元测试——正反例取自封存档
docs/semantic-gate-corpus-sealed.md（spec v1.0 老钱签认）。"""
from app.services.semantic_gate import gate_fallback_evidence


def _gate(text, start, end):
    return gate_fallback_evidence(text, {"start": start, "end": end, "text": "x"})


# ---------- 反例：必须放行（N 系列） ----------

def test_n1_signature_block_real_text_passes():
    """N1：签署栏真实文字（定作人（章）…）= 真证据 → pass。"""
    text = "本合同经双方协商一致签订。\n定作人（章）：住所：法定代表人：委托代理人：张三。\n"
    st = text.index("定作人（章）")
    g = _gate(text, st, st + 6)
    assert g["verdict"] == "pass"


def test_n2_long_body_sentence_passes():
    """N2：正文完整句 → pass。"""
    text = "第十二条 违约责任：任何一方违约应向守约方支付违约金，定金不予返还并另行赔偿损失。"
    st = text.index("违约金")
    assert _gate(text, st, st + 3)["verdict"] == "pass"


def test_n3a_short_label_line_low_conf_not_rejected():
    """N3a（17 卷误杀受害者）：短标签行「标的物」→ 降置信放行不拒杀。"""
    text = "第一条 标的物\n本合同项下货物详见附件清单。"
    st = text.index("标的物")
    g = _gate(text, st, st + 3)
    assert g["verdict"] == "low_conf"
    assert "title_like" in g["features"]


# ---------- 正例：必须拦（P 系列） ----------

def test_p1_toc_range_rejected():
    """P1：目录区间命中 → reject（区间级兜底）。"""
    text = "目录\n第一条 返还与销毁 ........ 5\n\n正文开始。\n"
    st = text.index("返还")
    g = _gate(text, st, st + 2)
    assert g["verdict"] == "reject"
    assert g["features"] == ["toc_range"]


def test_p3_blank_placeholder_rejected():
    """P3：空白占位行（签署栏空位）→ reject。"""
    text = "甲方（签字/盖章）：______________\n签署日期：____年__月__日\n"
    st = text.index("甲方（签字")
    g = _gate(text, st, st + 6)
    assert g["verdict"] == "reject"
    assert "blank_placeholder" in g["features"]


def test_p3b_adjacent_placeholder_rejected():
    """P3b（#196 codex P2 正例）：证据即空栏标签（解除条件：____）→ reject。"""
    text = "解除条件：____\n甲方享有解除权，具体依法律规定执行。"
    st = text.index("解除条件")
    g = _gate(text, st, st + 4)
    assert g["verdict"] == "reject"
    assert "blank_placeholder" in g["features"]


def test_n4_unrelated_placeholder_on_same_line_passes():
    """N4（#196 codex P2 反例）：同行远处无关空白栏不连坐实质条款。"""
    text = "乙方享有解除权；通知送达地址为____。"
    st = text.index("解除权")
    g = _gate(text, st, st + 3)
    assert g["verdict"] == "pass"


# ---------- 接线：checklist 层行为 ----------

def test_checklist_reject_falls_back_to_not_found():
    """reject 命中 → 该命中不算 → 条目落回未找到（不为空白占位升档）。"""
    from app.services.checklist import run_checklist
    text = "甲方（签字/盖章）：______________\n"
    cfg_data = {
        "items": [{"id": "signature", "name": "签署与印章", "segment": "G",
                   "existence_fallback": {"keywords": ["签字/盖章"], "note": "签署"}}],
    }
    r = run_checklist(text, "procurement", configuration=cfg_data)
    it = next(i for i in r["items"] if i["id"] == "signature")
    assert it["status"] == "未找到"


def test_checklist_low_conf_flagged_and_ledgered():
    """low_conf：放行升档+标记+审计账（宁放行勿误杀）。"""
    from app.services.checklist import run_checklist
    text = "第一条 标的物\n本合同项下货物详见附件清单。"
    cfg_data = {
        "items": [{"id": "subject_matter", "name": "标的物", "segment": "B",
                   "existence_fallback": {"keywords": ["标的物"], "note": "标的"}}],
    }
    r = run_checklist(text, "procurement", configuration=cfg_data)
    it = next(i for i in r["items"] if i["id"] == "subject_matter")
    assert it["status"] == "需关注"
    assert it.get("semantic_gate") == "low_conf"
    assert any(row["id"] == "subject_matter" for row in r.get("semantic_gate_ledger") or [])


def test_checklist_rejected_occurrence_continues_search():
    """#196 codex P2-1：首个命中被拒后继续搜后续 occurrence/关键词——
    「解除条件：____」被拒不丢弃第二行真证据（甲方享有解除权…）。"""
    from app.services.checklist import run_checklist
    text = "解除条件：____\n甲方享有解除权，具体依法律规定执行。"
    cfg_data = {
        "items": [{"id": "termination", "name": "解除条件", "segment": "E",
                   "existence_fallback": {"keywords": ["解除条件", "解除权"], "note": "解除"}}],
    }
    r = run_checklist(text, "procurement", configuration=cfg_data)
    it = next(i for i in r["items"] if i["id"] == "termination")
    assert it["status"] == "需关注"
    assert it.get("semantic_gate") == "pass"
    assert "甲方享有解除权" in (it.get("quote") or "")


def test_checklist_unrelated_placeholder_preserves_clause():
    """#196 codex P2-2：同行无关地址空位不否定解除权约定（不降未找到）。"""
    from app.services.checklist import run_checklist
    text = "乙方享有解除权；通知送达地址为____。"
    cfg_data = {
        "items": [{"id": "termination", "name": "解除条件", "segment": "E",
                   "existence_fallback": {"keywords": ["解除权"], "note": "解除"}}],
    }
    r = run_checklist(text, "procurement", configuration=cfg_data)
    it = next(i for i in r["items"] if i["id"] == "termination")
    assert it["status"] == "需关注"
    assert it.get("semantic_gate") == "pass"
