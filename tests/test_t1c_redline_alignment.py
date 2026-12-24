"""T1c 红线对位修复（老钱终判 P2-2 升 P1）：判据正向词锚定验收语义+句内但书纳入论证。

双向断言纪律（测试线指定探针）：
- 正向：施工卷「视为认可」6 处误报（变更估价审批默示认可）清零
- 反向：真拟制验收形态仍触发（误伤清零≠检测清零）
- 75 卷形态：触发句含句内但书时，reason 必须纳入但书（论证完整性）
"""
from __future__ import annotations

from pathlib import Path

from app.services.extract import extract_text
from app.services.missing_clauses import _condition_result

_FIX = Path(__file__).resolve().parent.parent / "fixtures-real"
_CONSTRUCTION = "construction-work-contract-2017.docx"


def _construction_text() -> str:
    return extract_text(_CONSTRUCTION, (_FIX / _CONSTRUCTION).read_bytes())


def test_production_construction_volume_no_deemed_misreport():
    """生产同口径实跑（章程自检①）：施工卷 proc_acceptance_deemed 不再触发。

    修复前：6 处「视为认可…变更估价申请/材料/试车」审批默示认可被当验收
    拟制正向形态 → 红线误报（验收程序在场 52 处照挂）。
    """
    assert _condition_result("proc_acceptance_deemed", _construction_text()) is None


def test_genuine_deemed_acceptance_still_triggers():
    """反向断言：真拟制验收形态必须仍触发（防止把误报修成全放行）。"""
    text = "乙方提交验收申请，甲方逾期未提出异议的，视为验收合格。"
    r = _condition_result("proc_acceptance_deemed", text)
    assert r is not None, "真拟制验收句不得漏检"
    assert "正向形态在场" in r["reason"]


def test_acceptance_anchored_shiwei_renke_still_triggers():
    """带验收语义锚的「视为认可」仍触发（正向词收紧只去裸词）。"""
    text = "验收结果以甲方书面确认为准，甲方逾期未答复的，视为认可乙方提交的验收结果。"
    r = _condition_result("proc_acceptance_deemed", text)
    assert r is not None, "验收语义锚定的视为认可不得漏检"


def test_cost_adjustment_deemed_recognition_not_triggered():
    """变更估价申请审批默示认可不触发（施工卷误报的最小复现形态）。"""
    text = "发包人逾期未完成审批或未提出异议的，视为认可承包人提交的变更估价申请。"
    assert _condition_result("proc_acceptance_deemed", text) is None


def test_ts_deemed_predicate_also_tightened():
    """技服卷拟制叠加判据同口径收紧：裸「视为认可」不计数。"""
    text = "甲方逾期未答复的，视为认可承包人提交的变更估价申请。" * 3
    assert _condition_result("ts_deemed_acceptance_double", text) is None
    text2 = "验收逾期视为验收合格。甲方逾期未答复的，视为验收合格。" * 2
    assert _condition_result("ts_deemed_acceptance_double", text2) is not None


def test_intra_sentence_caveat_in_reason():
    """75 卷形态：触发句含句内但书时 reason 必须纳入（论证完整性）。"""
    text = ("乙方提交验收申请，甲方逾期未提出异议的，视为验收合格，"
            "但乙方在交付时知道质量不符合约定的除外。")
    r = _condition_result("proc_acceptance_deemed", text)
    assert r is not None, "句内但书限文义范围，实质担忧未消解，红线保留"
    assert "句内但书" in r["reason"], f"reason 未纳入句内但书: {r['reason']}"
    assert "除外" in r["reason"]


def test_no_caveat_reason_unchanged():
    """无但书句 reason 维持原口径（不引入无关文案）。"""
    text = "乙方提交验收申请，甲方逾期未提出异议的，视为验收合格。"
    r = _condition_result("proc_acceptance_deemed", text)
    assert r is not None
    assert "句内但书" not in r["reason"]


# ---------- codex 迟到 P2 双修回归（追认制闭环） ----------

def test_adjacent_dual_deemed_counted_independently():
    """codex P2-1：相邻双拟制须独立计数（贪婪窗口曾吞成一处致 count2 漏检）。"""
    text = "验收结果视为认可，验收报告视为认可。"
    assert _condition_result("ts_deemed_acceptance_double", text) is not None, \
        "相邻双拟制不得被贪婪窗口吞成一个 match"


def test_semicolon_boundary_anchors_trigger_sentence():
    """codex P2-2：分号句界下证据与但书扫描须锚定「视为认可」本词所在句。"""
    text = "验收以书面为准；逾期视为认可，但已知质量不符合约定的除外。"
    r = _condition_result("proc_acceptance_deemed", text)
    assert r is not None
    assert "视为认可" in r["quote"], f"证据未锚定触发词所在句: {r['quote']}"
    assert "句内但书" in r["reason"], f"但书扫描未覆盖真触发句: {r['reason']}"
