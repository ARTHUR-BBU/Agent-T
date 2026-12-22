# -*- coding: utf-8 -*-
"""扣分切闸 §四（盲测整改）：cfg missing_clauses_scoring 开关机制测试。

默认关=过渡期行为不变（mc 注记不进评分输入/不构成点名义务）；
显式 true=mc 条目整体进评分与点名义务（启用时机等老钱签认）。
"""
from app.services import model_review, scorecard


def _mc_item(status="未找到"):
    return {"id": "nda-mc-01", "name": "样例缺失条款", "segment": "D",
            "status": status, "tag_source": "missing_clause"}


def _normal_item(status="需关注"):
    return {"id": "nda-03", "name": "违约责任", "segment": "D", "status": status}


# ---------- _scoring_items ----------

def test_flag_absent_excludes_mc():
    """默认（flag 缺省）→ mc 注记不进评分输入（过渡期行为不变）。"""
    items = [_normal_item(), _mc_item()]
    out = model_review._scoring_items(items, None)
    assert [i["id"] for i in out] == ["nda-03"]


def test_flag_false_excludes_mc():
    items = [_normal_item(), _mc_item()]
    out = model_review._scoring_items(items, {"missing_clauses_scoring": False})
    assert [i["id"] for i in out] == ["nda-03"]


def test_flag_true_includes_mc():
    """切闸显式开启 → mc 注记整体进评分输入。"""
    items = [_normal_item(), _mc_item()]
    out = model_review._scoring_items(items, {"missing_clauses_scoring": True})
    assert [i["id"] for i in out] == ["nda-03", "nda-mc-01"]


# ---------- naming_complete 联动 ----------

def test_naming_default_skips_mc():
    """默认：评语未点名 mc 条目不触发降级（P2-2 双保险保留）。"""
    final = {"summary": "违约责任存在需关注。", "segments": []}
    assert scorecard.naming_complete(final, [_mc_item("需关注")]) is True


def test_naming_gate_on_requires_mc_named():
    """切闸开启：评语漏点名 mc 条目 → 判不完整（与普通条目同义务）。"""
    final = {"summary": "违约责任存在需关注。", "segments": []}
    assert scorecard.naming_complete(
        final, [_normal_item(), _mc_item("需关注")],
        include_missing_clauses=True) is False
    ok = {"summary": "违约责任与样例缺失条款存在需关注。", "segments": []}
    assert scorecard.naming_complete(
        ok, [_normal_item(), _mc_item("需关注")],
        include_missing_clauses=True) is True


def test_naming_gate_on_pass_status_still_exempt():
    """mc 条目为通过态时不进点名义务（与普通条目同口径）。"""
    final = {"summary": "无要点。", "segments": []}
    assert scorecard.naming_complete(
        final, [_mc_item("通过")], include_missing_clauses=True) is True
