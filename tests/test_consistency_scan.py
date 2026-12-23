# -*- coding: utf-8 -*-
"""P2-1 条款间一致性扫描测试。红测验收=施工卷 90/7 天开工通知冲突（PRD）。"""
from app.services.consistency_scan import scan_clauses


def test_acceptance_90_vs_7_conflict_caught():
    """红测（PRD 验收口径）：开工通知 90 天 vs 7 天互斥必须被捕获。"""
    text = ("第一条 开工。发包人应在开工通知送达后90天内完成场地移交。\n"
            "第三条 进度。承包人应在开工通知送达后7天内提交施工组织设计。")
    out = scan_clauses(text)
    assert len(out) == 1
    f = out[0]
    assert f["topic"] == "开工通知期限"
    assert sorted(e["value"] for e in f["entries"]) == [7, 90]
    assert "疑似互斥" in f["note"]


def test_same_value_no_conflict():
    """两处同值（含单位等价 90 日=90 天）不算冲突。"""
    text = ("发包人应在开工通知送达后90天内移交场地。\n"
            "承包人应在开工通知送达后90日内进场。")
    assert scan_clauses(text) == []


def test_different_obligations_no_conflict():
    """不同义务（90 日完工 vs 7 日开工）主题不同，不判冲突。"""
    text = ("承包人应在开工通知送达后7天内开工。\n"
            "承包人应在开工通知送达后90天内完工。")
    out = scan_clauses(text)
    # 「开工」句不含「完工」关键词→不进完工期限；完工句只有 90 一个值→无冲突
    assert not any(f["topic"] == "完工期限" for f in out)


def test_month_unit_equivalence():
    """个月/月 等价：同值不判冲突；异值判冲突且单位归一。"""
    same = ("保证金应在合同解除后1个月内返还。\n"
            "保证金应在合同解除后1个月返还。")
    assert scan_clauses(same) == []
    diff = ("保密义务自签署起保密期限为2年。\n"
            "补充协议约定保密期限为5年。")
    out = scan_clauses(diff)
    assert len(out) == 1 and out[0]["topic"] == "保密期限"
    assert {e["value"] for e in out[0]["entries"]} == {2, 5}


def test_near_units_not_converted():
    """保守口径：1 个月 vs 30 天不做近似换算，不判冲突。"""
    text = ("保修期为1个月。\n"
            "保修期为30天。")
    assert scan_clauses(text) == []


def test_failure_returns_empty():
    """扫描故障不影响主流程：异常入参返回空清单。"""
    assert scan_clauses(None) == []
    assert scan_clauses("") == []


# ---------- codex P2 反例固化 ----------

def test_payment_deadline_vs_penalty_trigger_no_conflict():
    """同句两数值不同义务（付款 30 天 vs 逾期 7 天违约触发）不判冲突。"""
    text = "付款应在验收后30天内完成，逾期7天应支付违约金。"
    assert scan_clauses(text) == []


def test_warranty_range_not_conflict():
    """区间约定（保修不少于2年且不超过5年）是一条约定不是互斥。"""
    text = "保修期限不少于2年且不超过5年，具体以合同附件为准。"
    assert scan_clauses(text) == []


def test_subclause_topic_binding():
    """主题绑定到子句：只有与主题同子句的期限才计入该主题。"""
    text = ("发包人应在开工通知送达后90天内完成场地移交，逾期1天应支付违约金。")
    out = scan_clauses(text)
    # 90 进开工通知期限；「逾期1天」子句无开工通知关键词 → 不产生第二值
    for f in out:
        assert sorted(e["value"] for e in f["entries"]) == [90]
