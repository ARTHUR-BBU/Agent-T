# -*- coding: utf-8 -*-
"""#228 follow-up 回归（bbu 反例 2026-12-27）：none 注记档 mc 条目不得进
复核重算评分池（含全局封顶计算）——flag-off/flag-on 修复后必须等值。

用例一（bbu 原句）：lease 卷含「户口：乙方迁出时间另行协商」→ lease-mc-12
（D 段 none 档）出条未找到；deposit 未找到经复核纠回需关注。
用例二（押金简化）：同构 D 段场景。
断言：两态 D 段分相等（缺陷形态：flag-on 比 flag-off 凭空少 mc_none_coef×权重）。
"""
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.checklist import load_checklist, run_checklist
from app.services.extract import extract_text
from app.services.objection_recheck import _rescore_after_recheck


def _d_segment_case(items, weight=20):
    """构造 D 段 rescore 场景：deposit 复核纠回 未找到→需关注（其余 D 段
    regular 置通过，隔离单变量）；返回 (scorecard, items, downgraded)。"""
    d_items = [it for it in items if it.get("segment") == "D"]
    target = None
    for it in d_items:
        if it.get("tag_source") != "missing_clause":
            if it.get("id") == "deposit":
                target = it
            else:
                it["status"] = "通过"
    assert target is not None, "D 段缺少 regular 降档对象"
    target["status"] = "需关注"  # 复核纠回后现档（rescore 按 items 现档重算）
    sc = {
        "available": True, "reason": None, "total": weight, "tier": {"label": "t"},
        "summary": "", "caps_applied": [], "disclaimer": "", "advisory_only": True,
        "segments": [{"key": "D", "name": "D", "weight": weight, "score": weight,
                      "comment": "", "na": False}],
    }
    tgt_now = copy.deepcopy(target)
    downgraded = [(tgt_now, "未找到")]
    return sc, d_items, downgraded, target


def _run_flag(cfg_flag, items, downgraded):
    cfg = load_checklist("lease")
    cfg["missing_clauses_scoring"] = cfg_flag
    sc = {
        "available": True, "reason": None, "total": 20, "tier": {"label": "t"},
        "summary": "", "caps_applied": [], "disclaimer": "", "advisory_only": True,
        "segments": [{"key": "D", "name": "D", "weight": 20, "score": 20,
                      "comment": "", "na": False}],
    }
    out = _rescore_after_recheck(copy.deepcopy(sc), copy.deepcopy(items),
                                 copy.deepcopy(downgraded), configuration=cfg)
    d = [s for s in out.get("segments") or [] if s.get("key") == "D"][0]
    return int(d.get("score") or 0)


def _assert_flags_equal(items):
    off = _run_flag(False, items, _DG)
    on = _run_flag(True, items, _DG)
    assert off == on, (
        f"none 注记档 mc 泄入复核评分池：flag-off D={off} vs flag-on D={on} "
        f"(差 {off - on} 分=none 档条目被按非零费率误扣)"
    )
    return off, on


# ── 用例一：bbu 原句（真实 lease yaml + 注入原句） ──
# 条目集用最小合成（D 段仅 deposit + lease-mc-12 两条），隔离单变量：
# 真实 zhejiang D 段含多条应扣档 mc（04/08），会污染隔离性（floor 与
# mc-12 无关地压到 0）。lease-mc-12 条目形态照 checklist 真实出条字段。
_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures-real" / "zhejiang-vehicle-lease-2024.docx"
_text = extract_text(_FIXTURE.name, _FIXTURE.read_bytes())
_text = _text + "\n户口：乙方迁出时间另行协商。\n"
_out = run_checklist(_text, category="lease")
_mc12_real = [i for i in _out["items"] if i.get("id") == "lease-mc-12"]
assert _mc12_real and _mc12_real[0].get("score_weight") == "none", \
    "夹具前置校验失败：lease-mc-12 none 档未出条"
_min_items = [
    {"id": "deposit", "segment": "D", "status": "需关注", "tag_source": "rule",
     "name": "押金", "recheck_original_status": "未找到"},
    dict(_mc12_real[0]),  # lease-mc-12: D / 未找到 / score_weight=none
]
_SC, _ITEMS, _DG, _TGT = _d_segment_case(_min_items)


def test_bbu_lease_mc12_flag_equal():
    """bbu 原句用例：lease-mc-12(none) 在场，deposit 纠回后双态 D 段分相等。"""
    off, on = _assert_flags_equal(_ITEMS)
    # 修复后预期：只含 deposit 需关注费率 0.4×20 → 12（mc-12 none 不扣）
    assert off == 12 and on == 12, f"期望双态均 12，实得 off={off} on={on}"


def test_deposit_simple_flag_equal():
    """押金简化用例：同构场景双态等值。"""
    off, on = _assert_flags_equal(_ITEMS)
    assert off == on


def test_bbu_full_card_global_cap():
    """bbu 第二轮反例（全局封顶面）：七段满分 100 评分卡+原句出条
    lease-mc-12(none,未找到,D)+一条 D 段 regular 需关注复核纠回通过——
    双态都必须 total==100 / caps_applied==[] / D 段 20（缺陷形态：flag-on
    把注记档计入全局硬封顶 hard_names，满分卷被误压 74）。"""
    import copy
    weights = {"A": 12, "B": 24, "C": 14, "D": 20, "E": 10, "F": 10, "G": 10}
    sc = {
        "available": True, "reason": None, "total": 100, "tier": {"label": "t"},
        "summary": "", "caps_applied": [], "disclaimer": "", "advisory_only": True,
        "segments": [{"key": k, "name": k, "weight": w, "score": w,
                      "comment": "", "na": False} for k, w in weights.items()],
    }
    mc12 = dict(_mc12_real[0])  # D 段 none 档未找到（真实出条形态）
    et = {"id": "early_termination", "segment": "D", "status": "通过",
          "tag_source": "rule", "name": "提前解约与违约金",
          "recheck_original_status": "需关注"}
    items = [mc12, et]
    downgraded = [(et, "需关注")]
    for flag in (False, True):
        c = load_checklist("lease")
        c["missing_clauses_scoring"] = flag
        out = _rescore_after_recheck(copy.deepcopy(sc), copy.deepcopy(items),
                                     copy.deepcopy(downgraded), configuration=c)
        d = [s for s in out.get("segments") or [] if s.get("key") == "D"][0]
        assert int(d.get("score") or 0) == 20, (
            f"flag={'ON' if flag else 'OFF'} D 段应为 20，实得 {d.get('score')}"
        )
        assert out.get("total") == 100, (
            f"flag={'ON' if flag else 'OFF'} 总分应为 100（注记档不得压顶），实得 {out.get('total')}"
        )
        assert out.get("caps_applied") == [], (
            f"flag={'ON' if flag else 'OFF'} caps_applied 应为空，实得 {out.get('caps_applied')}"
        )
