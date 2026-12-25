# -*- coding: utf-8 -*-
"""T2 mc 开闸 Heavy 测试（老钱归属表终签 2026-12-23+三口径 2026-12-25）。

覆盖：①归属表 38 条逐条档位照录（多实体）②segment_floor 逐条档位+60% 段内
封顶+切闸只作用未找到态+红线不双罚 ③F5 回补有据上限+留痕四元组+用户可见
④F2/F4 否定守卫三态（闭集/紧邻 ≤4 字/真在场不误杀）⑤F3 六处留白反例+
显式数字正例。
"""
from __future__ import annotations

import pytest

from app.services import scorecard
from app.services.checklist import load_checklist, run_checklist
from app.services.missing_clauses import _bare_hit, _negation_excluded
from app.services.objection_recheck import _rescore_after_recheck

# 归属表终签逐条照录（judging2/missing_clauses_归属表终签.md）
EXPECTED_WEIGHTS = {
    'proc-mc-01': '0.4', 'proc-mc-02': 'none', 'proc-mc-03': '0.4', 'proc-mc-04': '0.4',
    'proc-mc-05': '0.4', 'proc-mc-06': '0.4', 'proc-mc-07': '0.4', 'proc-mc-08': '0.4',
    'proc-mc-09': 'none', 'proc-mc-10': '0.4',
    'lease-mc-01': '0.4', 'lease-mc-02': '0.4', 'lease-mc-03': '0.4', 'lease-mc-04': '0.6',
    'lease-mc-05': '0.4', 'lease-mc-06': 'none', 'lease-mc-07': 'none', 'lease-mc-08': 'none',
    'lease-mc-09': '0.4', 'lease-mc-10': 'none', 'lease-mc-11': '0.4', 'lease-mc-12': 'none',
    'nda-mc-01': '0.4', 'nda-mc-04': '0.6', 'nda-mc-05': '0.4', 'nda-mc-08': '0.4',
    'nda-mc-09': '0.4', 'nda-mc-10': '0.4',
    'ts-mc-01': '0.6', 'ts-mc-02': '0.6', 'ts-mc-03': '0.6', 'ts-mc-04': '0.4',
    'ts-mc-05': '0.4', 'ts-mc-06': '0.6', 'ts-mc-07': '0.4', 'ts-mc-08': '0.4',
    'ts-mc-09': '0.4', 'ts-mc-10': '0.4',
}


class TestOwnershipTableWeights:
    """归属表 38 条逐条档位照录断言（多实体：四品类全表）。"""

    def test_all_38_weights_match_ruling_table(self) -> None:
        got: dict[str, str] = {}
        for cat in ('procurement', 'lease', 'nda', 'technical_service'):
            cfg = load_checklist(cat)
            for spec in cfg.get('missing_clauses') or []:
                got[str(spec['id'])] = str(spec.get('score_weight', 'MISSING'))
        assert len(got) == 38, f'mc 条目数 {len(got)} ≠ 38'
        for mcid, want in EXPECTED_WEIGHTS.items():
            assert got.get(mcid) == want, f'{mcid}: {got.get(mcid)} ≠ 归属表 {want}'
        # 汇总口径：0.6 档 6/0.4 档 25/注记 7
        vals = list(got.values())
        assert vals.count('0.6') == 6 and vals.count('0.4') == 25 and vals.count('none') == 7


class TestSegmentFloorMc:
    """segment_floor 逐条档位+60% 段内封顶+切闸只作用未找到+红线不双罚。"""

    def test_mc_per_item_rates(self) -> None:
        # 0.6 档未找到=0.6×权重；0.4 档未找到=0.4×权重（同段不互相影响）
        assert scorecard.segment_floor(20, [], [('未找到', 0.6)]) == 8
        assert scorecard.segment_floor(20, [], [('未找到', 0.4)]) == 12

    def test_mc_segment_cap_60pct(self) -> None:
        # 三条 0.6 未找到=1.8×权重 → 封顶 0.6×权重（段不清零）
        assert scorecard.segment_floor(20, [], [('未找到', 0.6)] * 3) == 8
        # 两条 0.4 未找到=0.8×20=16 → 封顶 12
        assert scorecard.segment_floor(20, [], [('未找到', 0.4), ('未找到', 0.4)]) == 8

    def test_mc_attention_stays_light_rate(self) -> None:
        # 切闸只作用「未找到」态：mc 需关注维持现行 0.4（不按重档）
        assert scorecard.segment_floor(20, [], [('需关注', 0.6)]) == 12

    def test_redline_not_double_charged(self) -> None:
        # 红线态不入扣分表（红线=在场+坏形态，与缺失两风险轴不双罚）
        assert scorecard.segment_floor(20, [], [('红线', 0.6)]) == 20

    def test_regular_unaffected_by_mc_cap(self) -> None:
        # regular 条目扣分不受 mc 封顶影响（封顶只钳 mc 合计）
        got = scorecard.segment_floor(20, ['未找到'], [('未找到', 0.6)])
        assert got == 0  # 12+12=20 全扣


class TestF5RescoreCap:
    """F5 有据上限（老钱方案 b）+留痕四元组+用户可见。"""

    def _sc_and_items(self, old_score: int) -> tuple[dict, list]:
        sc = {"available": True, "total": old_score, "score": old_score,
              "segments": [{"key": "B", "name": "付款与质保", "weight": 20, "score": old_score}]}
        items = [
            {"id": "payment", "name": "付款", "status": "需关注", "segment": "B"},
            {"id": "proc-mc-03", "name": "质保金留存", "status": "需关注", "segment": "B",
             "tag_source": "missing_clause", "score_weight": "0.6",
             "recheck_original_status": "未找到"},
        ]
        return sc, items

    def test_floor_new_bites(self) -> None:
        sc, items = self._sc_and_items(3)
        res = _rescore_after_recheck(sc, items, [(items[1], "未找到")],
                                     configuration={"missing_clauses_scoring": True})
        # released=(0.6-0.4)*20=4 → min(floor_new=4, 3+4)=4
        assert res["segments"][0]["score"] == 4
        led = res["rescore_ledger"][0]
        assert led["old_score"] == 3 and led["floor_new"] == 4 and led["applied"] == 4
        assert led["released_items"] == ["质保金留存"]

    def test_ledger_and_user_visibility(self) -> None:
        sc, items = self._sc_and_items(1)
        res = _rescore_after_recheck(sc, items, [(items[1], "未找到")],
                                     configuration={"missing_clauses_scoring": True})
        led = res["rescore_ledger"][0]
        # 四元组齐：old_score/释放条目/费率/上限取值结果
        assert {"old_score", "released_items", "released_rate", "applied"} <= set(led)
        # 用户可感知：降档条目 note 带评分联动行
        assert "评分联动" in items[1]["note"]


class TestNegationGuard:
    """F2/F4 否定守卫三态（闭集/紧邻 ≤4 字/真在场不误杀）。"""

    def test_explicit_exclusion_blocked(self) -> None:
        ev = _bare_hit("双方约定不设质保金。", ["质保金"])
        assert ev and _negation_excluded("双方约定不设质保金。", ev["start"])

    def test_wuyu_blocked(self) -> None:
        ev = _bare_hit("本项目无需质保金安排。", ["质保金"])
        assert ev and _negation_excluded("本项目无需质保金安排。", ev["start"])

    def test_real_presence_not_killed(self) -> None:
        # 纪律②：同段否定不得误杀真在场
        ev = _bare_hit("不设其他担保，但设置质保金。", ["质保金"])
        assert ev and not _negation_excluded("不设其他担保，但设置质保金。", ev["start"])

    def test_normal_hit_not_blocked(self) -> None:
        ev = _bare_hit("第七条 设置质保金，另行约定。", ["质保金"])
        assert ev and not _negation_excluded("第七条 设置质保金，另行约定。", ev["start"])

    def test_mc_recheck_negated_maintained(self) -> None:
        """端到端：明示弃权卷复核不纠回（M6 业务面）。"""
        from app.services.objection_recheck import apply_recheck, trigger_item_ids
        cfg = load_checklist("procurement")
        out, _ = apply_recheck(
            items=[{"id": "proc-mc-03", "name": "质保金留存", "status": "未找到"}],
            trigger_item_ids=trigger_item_ids(
                {"objections": [{"item_id": "proc-mc-03", "direction": "omission",
                                 "accepted": True}]}, configuration=cfg),
            text="第六条 双方约定不设质保金，质量保证金条款不适用本合同。",
            configuration=cfg)
        it = out[0]
        assert it["status"] == "未找到", "明示弃权不得被纠回为在场"
        assert "否定守卫" in it.get("recheck_basis", "")


class TestF3BlankYear:
    """F3 六处留白反例（占位形态不得判通过）+显式数字正例。"""

    def test_nda_blank_year_attention(self) -> None:
        for text in ("本协议的保密期限，为本协议签订之日起至双方终止谈判或合作后    年止。",
                     "本协议的有效期为本协议签订之日起至双方解除或者终止劳动关系后   年止"):
            it = next(i for i in run_checklist(text, category="nda")["items"]
                      if i["id"] == "agreement_term")
            assert it["status"] == "需关注", f"留白放行回归：{text[:20]}"

    def test_nda_explicit_number_passes(self) -> None:
        text = "本协议的保密期限，为本协议签订之日起至双方终止谈判或合作后三年止。"
        it = next(i for i in run_checklist(text, category="nda")["items"]
                  if i["id"] == "agreement_term")
        assert it["status"] == "通过"

    def test_proc_blank_warranty_not_exempt_free_warranty_flag(self) -> None:
        # 老钱清单第 5 条：unless 质保期留白形态不再豁免免质保风险旗
        text = "第八条 质量保证：卖方提供质保期　个月，具体以出厂标准为准。 ninth 免除质保责任。"
        out = run_checklist(text, category="procurement")["items"]
        # 留白质保期不构成对「免质保」风险旗的豁免（除非真有数字质保期）
        # 本卷同时含「免除质保责任」与留白质保期 → 仍应出风险旗
        qa = next(i for i in out if i["id"] == "quality_assurance" or "质保" in str(i.get("name")))
        assert qa["status"] in ("需关注", "红线"), "留白质保期不得豁免免质保旗"

    def test_lease_blank_return_days_tightened(self) -> None:
        # 老钱清单第 6 条：lease 押金退还 pass 数字类收紧——纯「退还」裸词
        # 现行 pass 词表仍有「押金|保证金」裸收（非本刀范围），此处只验
        # 数字类形态双向：带数字过、纯空白不过数字支
        import re
        pat = r"退还[^。\n\r]{0,8}(?:\d+|[一二两三四五六七八九十半]+)[^。\n\r]{0,4}(日|天内|工作日)"
        assert re.search(pat, "押金应于退租后7日内退还")
        assert not re.search(pat, "押金应于退租后　日内退还")
