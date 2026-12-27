# -*- coding: utf-8 -*-
"""mc 封顶路径一致性强形式回归（老钱读码发现+测试线实跑复现 2026-12-27）。

缺陷：开闸态（missing_clauses_scoring on）下，非注记档 mc 条目的「未找到」
在复核重算路径（_rescore_after_recheck）会进全局硬封顶名单（89/74）和默认
评语名单，在常规评分路径（scorecard.postprocess）不会——同组条目两条路径
结果不同（实测：lease-mc-09 在 D 段未找到 + lessor_title 异议纠回通过，
总分 87→复核重算 92→被压 74 并写封顶提示；同组直接走常规路径=92）。

裁决口径（老钱 2026-12-27 意见书第二节第 2 条）：以常规路径为准——mc 只做
段内扣分、不触发全卷封顶。本回归钉死：同一组条目、两条路径、开闸态，
total / caps_applied / 各段 comment / tier **逐字相等**。

夹具=真实引擎对真实合同 fixtures-real/zhejiang-vehicle-lease-2024.docx 的
出条（探针 .scratch-laneC/probes/probe-cap-parity-1227.py 同形态），零 LLM。

组合覆盖表（评分池成员档位 × 段位 × 状态，详见 PR 报告）：
- 0.4 档 × D 段（核心）× 未找到 → test_parity_mc04_d_notfound
- 0.6 档 × D 段（核心）× 未找到 → test_parity_mc06_d_notfound
- 0.4 档 × A 段（普通段）× 未找到 + 同段降档共存 → test_parity_mc02_a_notfound
- 0.4 档 × D 段 × 未找到 + 同段 regular 需关注共存（caps+评语逐字格）→
  test_parity_caps_and_comment_verbatim
- 0.4 档 × D 段 × 未找到 + 同段降档与硬伤共存（评语重写分支真实触发）→
  test_parity_comment_rewrite_same_segment
- 「模型原分低于地板」分支（A 段，模型分 5 < 地板）→
  test_parity_model_score_below_floor
- 关闸态两路径等值（行为不变）→ test_parity_flag_off
- 有意不覆盖：none 注记档（tests/test_t228_mc_none_recheck.py 已盖）；
  需关注态 mc（引擎对 mc 只出未找到/红线，需关注态生产不可达——防御态
  见 objection_recheck.py 需关注封顶钳注释，「探针形态生产不可达」判例）；
  缺省不写 score_weight（四品类 yaml 38 条全部显式写档位无一缺省——老钱
  意见书第一节查证在案）；「模型原分落在旧下限与新下限之间」的同段纠回格
  ——已知不等值带（F5 方案 b 固有局限，#225 既有挂账，详见裁决书
  AUDIT_228_a9a1fcd.md 第七节，本 PR 不修不扩范围）。
"""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import model_review, scorecard
from app.services.checklist import load_checklist, run_checklist
from app.services.extract import extract_text
from app.services.objection_recheck import _rescore_after_recheck

# 七段权重照 checklist_lease.yaml（与探针/裁决书一致）
_W = {"A": 12, "B": 24, "C": 14, "D": 20, "E": 10, "F": 10, "G": 10}
_SEGS = [{"key": k, "name": k, "weight": w} for k, w in _W.items()]

_FIXTURE = (Path(__file__).resolve().parents[1]
            / "fixtures-real" / "zhejiang-vehicle-lease-2024.docx")
_text = extract_text(_FIXTURE.name, _FIXTURE.read_bytes())
_engine_out = run_checklist(_text, category="lease")
_engine_by_id = {i["id"]: i for i in _engine_out["items"]}


def _mk_payload(scores=None, comments=None):
    """七段评分卡 payload。模型给满分为默认——地板算术完全由规则侧钉死，
    零模型噪声；comments 缺省全空串=默认评语分支。"""
    scores = scores or {k: w for k, w in _W.items()}
    comments = comments or {}
    return {"scorecard": {"segments": [
        {"key": k, "score": scores.get(k, w), "comment": comments.get(k, "")}
        for k, w in _W.items()
    ]}}


def _mc(mc_id: str, **overrides) -> dict:
    """真实引擎出条（含 tag_source=missing_clause / score_weight / segment）。"""
    it = dict(_engine_by_id[mc_id])
    it.update(overrides)
    return it


def _regular(item_id: str, status: str, **overrides) -> dict:
    it = dict(_engine_by_id[item_id])
    assert it.get("tag_source") != "missing_clause", f"{item_id} 不是 regular 条目"
    it["status"] = status
    it.update(overrides)
    return it


def _post_state(items, downgraded_ids):
    """复核纠回后的条目终态（与 apply_recheck 降档落码同形态）。"""
    out = copy.deepcopy(items)
    for iid, old_st in downgraded_ids:
        tgt = next(p for p in out if p["id"] == iid)
        tgt["status"] = "通过"
        tgt["recheck_original_status"] = old_st
    return out


def _regular_path(items, flag, payload=None):
    """常规评分路径：与 run_model_review 同口径的评分输入 + postprocess。"""
    cfg = load_checklist("lease")
    cfg["missing_clauses_scoring"] = flag
    sc_items = model_review._scoring_items(copy.deepcopy(items), cfg)
    return scorecard.postprocess(
        copy.deepcopy(payload or _mk_payload()), sc_items, copy.deepcopy(_SEGS))


def _recheck_path(pre_items, downgraded_ids, flag, payload=None):
    """复核重算路径：先按复核前条目走常规评分，再做复核纠回重算。

    注意：_rescore_after_recheck 原地改写传入评分卡，先 deepcopy 隔离
    （探针脚本曾因此把「复核前」打印成复核后形态，本回归不受此坑）。"""
    pre = _regular_path(pre_items, flag, payload)
    cfg = load_checklist("lease")
    cfg["missing_clauses_scoring"] = flag
    post_items = copy.deepcopy(pre_items)
    dg = []
    for iid, old_st in downgraded_ids:
        tgt = next(p for p in post_items if p["id"] == iid)
        tgt["status"] = "通过"
        tgt["recheck_original_status"] = old_st
        dg.append((tgt, old_st))
    return copy.deepcopy(_rescore_after_recheck(pre, post_items, dg, configuration=cfg))


def _brief(sc):
    return {
        "total": sc.get("total"),
        "tier": sc.get("tier"),
        "caps_applied": sc.get("caps_applied"),
        "comments": {s["key"]: s.get("comment") for s in sc.get("segments") or []},
    }


def _assert_parity(items, downgraded_ids, *, flag=True, payload=None):
    """强形式断言：同一组条目（复核纠回后终态），复核重算路径与常规路径
    的 total / caps_applied / 各段 comment / tier 逐字相等。"""
    post = _recheck_path(items, downgraded_ids, flag, payload)
    again = _regular_path(_post_state(items, downgraded_ids), flag, payload)
    b_post, b_again = _brief(post), _brief(again)
    assert b_post == b_again, (
        "两路径结果不一致（mc 封顶路径一致性缺陷回归）：\n"
        f"  复核重算路径={b_post!r}\n"
        f"  常规评分路径={b_again!r}"
    )
    return b_post


# ── 场景一：老钱举的例子——mc 在 D 段未找到 + A 段 regular 纠回 ──

def test_parity_mc04_d_notfound():
    """lease-mc-09（0.4 档）D 段未找到 + lessor_title（A 段）纠回通过：
    两路径逐字相等，且总分=92（缺陷形态：复核路径 74+封顶提示）。"""
    items = [_mc("lease-mc-09", status="未找到"), _regular("lessor_title", "需关注")]
    brief = _assert_parity(items, [("lessor_title", "需关注")])
    assert brief["total"] == 92, f"期望 92（mc 只段内扣 8 分），实得 {brief['total']}"
    assert brief["caps_applied"] == [], f"不得封顶，实得 {brief['caps_applied']}"
    assert brief["tier"]["label"] == "未见实质风险"
    assert brief["comments"]["D"] == "", "mc 不得进默认评语"


def test_parity_mc06_d_notfound():
    """lease-mc-04（0.6 档）同形（缺陷形态实测 74 对 88）：期望总分 88。"""
    items = [_mc("lease-mc-04", status="未找到"), _regular("lessor_title", "需关注")]
    brief = _assert_parity(items, [("lessor_title", "需关注")])
    assert brief["total"] == 88, f"期望 88（0.6 档段内扣 12 分），实得 {brief['total']}"
    assert brief["caps_applied"] == []


def test_parity_mc02_a_notfound():
    """真实 A 段 mc（lease-mc-02，A/0.4）未找到 + A 段降档（lessor_title）
    同段共存：两路径逐字相等。bbu 07:33Z 指认原版夹具 lease-mc-09 实际在
    D 段、「普通段 mc 同段共存」名不副实——改用真实 A 段条目，并断言两者
    段位（防夹具再漂移）。"""
    mc = _mc("lease-mc-02", status="未找到")
    sj = _regular("lessor_title", "需关注")
    assert mc.get("segment") == "A" and mc.get("score_weight") == "0.4", (
        f"夹具前置校验：lease-mc-02 应在 A 段 0.4 档，实得 "
        f"段={mc.get('segment')} 档={mc.get('score_weight')}"
    )
    assert sj.get("segment") == "A", (
        f"夹具前置校验：降档对象应与 mc 同段（A），实得 {sj.get('segment')}"
    )
    brief = _assert_parity([mc, sj], [("lessor_title", "需关注")])
    assert brief["caps_applied"] == []
    assert brief["comments"]["A"] == "", "mc 不得借默认评语点名"


# ── 场景二：总分相同、文案不同的格子（测试线补格①）——D 段 regular 硬伤
#    共存时，缺陷形态两路径 total 同为 74，但复核路径 caps/评语混入 mc 名 ──

def test_parity_caps_and_comment_verbatim():
    """D 段 deposit 保持需关注：total 同为 74，caps_applied 与 D 段默认评语
    必须逐字相等且不含 mc 条目名（缺陷形态：复核路径写「不可抗力与租金/
    押金清算、押金」+封顶提示混入 mc 名，常规路径只有「押金」）。"""
    items = [
        _mc("lease-mc-09", status="未找到"),
        _regular("deposit", "需关注"),
        _regular("lessor_title", "需关注"),
    ]
    brief = _assert_parity(items, [("lessor_title", "需关注")])
    assert brief["total"] == 74, f"期望 74（deposit 核心段硬伤封顶），实得 {brief['total']}"
    assert brief["caps_applied"] == [
        "因存在【押金】需关注/未找到项，总分已按上限 74 封顶（失分不能互相抵扣）"
    ], f"封顶提示只准点名 regular 硬伤，实得 {brief['caps_applied']}"
    assert brief["comments"]["D"] == "存在需关注/未找到项：押金", (
        f"D 段默认评语不得混入 mc 名，实得 {brief['comments']['D']!r}"
    )


def test_parity_comment_rewrite_same_segment():
    """评语重写分支被真实触发：降档对象与剩余硬伤同段（D）——降档前 D 段
    默认评语带「存在需关注/未找到项：」前缀（含降档条目名），纠回后重写
    名单必须与常规路径逐字相等（mc 排除在外）。"""
    items = [
        _mc("lease-mc-09", status="未找到"),
        _regular("deposit", "需关注"),
        _regular("early_termination", "需关注"),  # D 段降档对象（与硬伤同段）
    ]
    pre = _regular_path(copy.deepcopy(items), True)
    pre_d = [s for s in pre["segments"] if s["key"] == "D"][0]
    assert pre_d["comment"] == "存在需关注/未找到项：押金、提前解约与违约金", (
        f"前置校验：复核前 D 评语形态不符，实得 {pre_d['comment']!r}"
    )
    brief = _assert_parity(items, [("early_termination", "需关注")])
    assert brief["total"] == 74
    assert brief["comments"]["D"] == "存在需关注/未找到项：押金"
    assert brief["caps_applied"] == [
        "因存在【押金】需关注/未找到项，总分已按上限 74 封顶（失分不能互相抵扣）"
    ]


# ── 「模型原分低于地板」分支（测试线补格②，#229 三测试全是满分卡）──

def test_parity_model_score_below_floor():
    """A 段模型原分 5 < floor_old（lessor_title 需关注扣 4.8 → 地板 7.2）：
    地板从未实际压分，复核纠回后 A 段保持模型原始分 5（不白送）——
    该分支的两路径终态也必须逐字相等。"""
    scores = dict(_W, A=5)
    items = [
        _mc("lease-mc-09", status="未找到"),
        _regular("lessor_title", "需关注"),
    ]
    payload = _mk_payload(scores=scores)
    pre = _regular_path(copy.deepcopy(items), True, payload)
    pre_a = [s for s in pre["segments"] if s["key"] == "A"][0]
    assert int(pre_a["score"]) == 5, (
        f"前置校验：复核前 A 段应为模型原始分 5（低于地板不被抬高），实得 {pre_a['score']}"
    )
    brief = _assert_parity(items, [("lessor_title", "需关注")], payload=payload)
    post = _recheck_path(items, [("lessor_title", "需关注")], True, payload)
    assert int([s for s in post["segments"] if s["key"] == "A"][0]["score"]) == 5, (
        "地板从未压分：A 段应保持模型原始分 5（不白送）"
    )
    assert brief["caps_applied"] == []


# ── 关闸态不回归（mc 本就不进池，行为不变）──

@pytest.mark.parametrize("mc_id", ["lease-mc-09", "lease-mc-04"])
def test_parity_flag_off(mc_id):
    """关闸态：mc 不进评分输入，两路径都=纯 regular 结果，逐字相等。"""
    items = [_mc(mc_id, status="未找到"), _regular("lessor_title", "需关注")]
    brief = _assert_parity(items, [("lessor_title", "需关注")], flag=False)
    assert brief["total"] == 100  # mc 关闸不扣分
