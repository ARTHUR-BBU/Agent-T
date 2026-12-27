# -*- coding: utf-8 -*-
"""Sprint T1a 规则层等价写法词表扩容测试（老钱终判 P1-1，2026-12-23 意见书）。

范围纪律（施工单铁律）：
  - 只收「与现有命中语义等价」的写法，每条新词必须有原文逐字验证的正例
    + 防误命中反例（把真缺失误判已写 = 反向事故，老钱签认②红线）；
  - mc 条目（proc-mc-* / lease-mc-* / nda-mc-*）不在本件范围（铁律 4）。

改动面：
  1. 采购 term blank 档升「需关注」（YAML need_attention + require_hit_type:
     [blank]，老钱三分法「条款存在、日期留白」≠「未找到」）；tisvc schedule
     金标锁定（2026-10-16 签认）维持 blank=未找到+旗标原样，引擎不做全局映射。
  2. matcher 标签族：有效期至 / 托管期 / 起始日期 / 完成日期（原文逐字验证）
     + 保函/担保头部排除门（防「保函有效期至…」洗白主合同期限）。
  3. 采购 term 援引式等价：合同一年一签 / 期限与招投标文件保持一致。
  4. 采购 governing_law 援引式等价：援引《中华人民共和国××法》+ 境内争议解决
     （all_of 两要素同证）。
  5. NDA agreement_term 起止锚定式等价：本协议签订之日起…（解除/终止/合作）
     后＿年止。
"""
from __future__ import annotations

import pathlib

import pytest

from app.services import checklist
from app.services.extract import extract_text


def _item(text: str, category: str, item_id: str) -> dict:
    out = checklist.run_checklist(text, category=category)
    return next(i for i in out["items"] if i["id"] == item_id)


def _term(text: str) -> dict:
    return _item(text, "procurement", "term")


# ============================================================
# 1. 采购 term blank 档 → 需关注（老钱三分法：条款在场、日期留白）
# ============================================================

class TestTermBlankStatusMapping:
    def test_blank_label_upgrades_to_attention(self) -> None:
        """留白期限标签 → 需关注（原为「未找到+旗标」，三分法升档）。"""
        it = _term("第三条 委托期限")
        assert it["status"] == "需关注"
        assert "留白" in it["note"]

    def test_data_volume_effective_date_sentence(self) -> None:
        """数据卷原文（第十八条逐字）：有效期至＿年＿月＿日止 → 需关注。"""
        text = "1.本合同自双方签字并盖章之日起生效，有效期至    年    月    日止。"
        it = _term(text)
        assert it["status"] == "需关注"
        assert "留白" in it["note"]
        assert "有效期至" in it["quote"]

    def test_anchored_still_passes(self) -> None:
        """实质锚定照旧通过（不因 blank 通道升档而放松）。"""
        it = _term("交付期限为2026年6月30日。")
        assert it["status"] == "通过"

    def test_no_label_still_not_found(self) -> None:
        """真无期限条款照旧「未找到」（不因升档误放真缺失）。"""
        it = _term("本合同经双方签署后生效。甲方应按约支付货款。")
        assert it["status"] == "未找到"
        assert it["blank_flag"] is False

    def test_confidentiality_blank_flag_does_not_upgrade(self) -> None:
        """A2 非回归：保密空栏 blank_flag_pattern 旗标不升档（旗标≠风险警报）。"""
        it = _item("保密要求\n第五条 验收标准：合格", "procurement", "confidentiality")
        assert it["status"] == "未找到"
        assert it["blank_flag"] is True

    def test_tisvc_schedule_gold_lock_untouched(self) -> None:
        """tisvc schedule 金标锁定非回归：blank 维持「未找到+旗标」原落点
        （2026-10-16 老钱签认 65 格直锁，T1a 不得静默翻格）。"""
        text = pathlib.Path("fixtures-tisvc/tisvc-most-2001.txt").read_text(
            encoding="utf-8")
        it = _item(text, "technical_service", "schedule")
        assert it["status"] == "未找到"
        assert it["blank_flag"] is True


# ============================================================
# 2. matcher 标签族扩容：有效期至 / 托管期 / 起始日期 / 完成日期
# ============================================================

class TestTermLabelCompounds:
    @pytest.mark.parametrize(
        ("text", "want_type"),
        [
            # 数据卷原文（留白 → blank）
            ("有效期至    年    月    日止。", "blank"),
            # 填写后即实质锚定（E2 真实数字日期 → 通过等价）
            ("有效期至2026年12月31日止。", "anchored"),
            # 能源卷 2.6 原文（托管期留白 → blank）
            ("2.6本项目能源托管期为：        。", "blank"),
            # 政采卷「合同履行」填写栏原文（留白 → blank）
            ("（1）起始日期：    年   月   日，完成日期：    年   月   日。", "blank"),
            # 政采卷填写态（真实数字日期 → anchored）
            ("（1）起始日期：2026年1月1日，完成日期：2026年3月1日。", "anchored"),
        ],
    )
    def test_label_hit_types(self, text: str, want_type: str) -> None:
        res = checklist._match_procurement_term(text)
        assert res.matched and res.hit_type == want_type

    @pytest.mark.parametrize(
        "text",
        [
            # 防误命中：保函/担保存续期不是主合同期限（头部排除门）
            "履约保函有效期至2027年1月1日。",
            "银行保函的有效期到      年    月    日。",
            # 防误命中：从属担保语境下的有效期
            "本担保有效期自预付款支付之日起生效。",
        ],
    )
    def test_guarantee_head_guard(self, text: str) -> None:
        res = checklist._match_procurement_term(text)
        assert not res.matched or res.hit_type not in ("anchored", "unlabeled_numeric")

    def test_product_validity_not_anchored(self) -> None:
        """「产品有效期不少于18个月」不产生期限标签命中（无「有效期至」）。"""
        res = checklist._match_procurement_term("产品有效期不少于18个月。")
        assert not res.matched

    def test_narrative_nei_excluded(self) -> None:
        """「托管期内」叙述形态照旧被排除（叙述门不因新标签失效）。"""
        res = checklist._match_procurement_term("托管期内乙方应当每日巡检现场。")
        assert not res.matched


# ============================================================
# 3. 采购 term 援引式等价（食材卷异议建议原文）
# ============================================================

class TestTermReferencedTermRule:
    def test_reference_rule_without_label_passes(self) -> None:
        """援引式写法且无期限标签 → 通过（词表等价：可确定规则替代具体日期）。"""
        it = _term("本合同一年一签，到期后双方协商续签。")
        assert it["status"] == "通过"
        assert "援引式" in it["note"]

    def test_bidding_reference_with_blank_label_is_attention(self) -> None:
        """食材卷原文：期限标签在场且日期留白 → 三分法落需关注（blank 档优先，
        援引式不等同具体日期已锚定，留白仍须人工补全核对）。"""
        it = _term("如采用招投标方式确定管理服务对象的，则本合同期限与招投标文件保持一致。")
        assert it["status"] == "需关注"
        assert "留白" in it["note"]

    def test_no_reference_words_still_not_found(self) -> None:
        """无援引式写法且无期限标签 → 未找到（反向事故防线）。"""
        it = _term("验收合格后10日内支付货款，逾期按日千分之五计违约金。")
        assert it["status"] == "未找到"


# ============================================================
# 4. 采购 governing_law 援引式等价（能源卷异议建议原文）
# ============================================================

_GL_CITATION = "根据《中华人民共和国民法典》《中华人民共和国政府采购法》等法律法规的规定，达成如下协议。"


class TestGoverningLawCitationEquivalence:
    def test_citation_plus_domestic_dispute_passes(self) -> None:
        """援引具体法律 + 境内争议解决（能源卷 1.2+8.7 等价结构）→ 通过。"""
        text = _GL_CITATION + "协商不成时，依法向人民法院提起诉讼或向仲裁委员会申请仲裁。"
        it = _item(text, "procurement", "governing_law")
        assert it["status"] == "通过"
        assert "援引" in it["note"]

    def test_citation_without_dispute_stays_attention(self) -> None:
        """只有法律援引、无境内争议解决 → 两要素不全，不通过（防误放）。"""
        it = _item(_GL_CITATION, "procurement", "governing_law")
        assert it["status"] == "需关注"

    def test_dispute_without_citation_stays_attention(self) -> None:
        """只有境内争议解决、无具体法律援引（水泥卷实况）→ 不通过（防误放）。"""
        text = "争议解决：协商不成时，依法向有管辖权的人民法院起诉。"
        it = _item(text, "procurement", "governing_law")
        assert it["status"] == "需关注"


# ============================================================
# 5. NDA agreement_term 起止锚定式等价（NDA 卷异议建议原文）
# ============================================================

class TestNdaAgreementTermAnchored:
    # 【F3 终态覆盖 T1a（老钱 2026-12-25 签认：留白≠已约定）】两卷原文的
    # 「后　　年止」本就是空格留白——T1a 时的「→ 通过」断言建立在宽松
    # 正则的留白放行上，F3 显式数字类修复后正确落需关注（人工补全）
    def test_business_nda_sentence_blank_now_attention(self) -> None:
        """商务合作 NDA 第五条原文逐字（保密期限起止锚定+年数留白）→ 需关注。"""
        text = "本协议的保密期限，为本协议签订之日起至双方终止谈判或合作后    年止。"
        it = _item(text, "nda", "agreement_term")
        assert it["status"] == "需关注"
        assert "留白" in it["note"]

    def test_trade_secret_nda_sentence_blank_now_attention(self) -> None:
        """trade-secret NDA 原文逐字（解除/终止劳动关系后＿年止留白）→ 需关注。"""
        text = "本协议的有效期为本协议签订之日起至双方解除或者终止劳动关系后   年止"
        it = _item(text, "nda", "agreement_term")
        assert it["status"] == "需关注"

    def test_nda_anchored_with_explicit_number_still_passes(self) -> None:
        """显式数字形态仍判通过（F3 数字类正例，防一刀切误伤）。"""
        text = "本协议的保密期限，为本协议签订之日起至双方终止谈判或合作后三年止。"
        it = _item(text, "nda", "agreement_term")
        assert it["status"] == "通过"

    def test_short_deadline_not_misidentified(self) -> None:
        """「签订之日起×日内付款」等非年止写法不命中（反向事故防线）。"""
        it = _item("自本协议签订之日起3日内，接收方应支付资料整理费用。", "nda", "agreement_term")
        assert it["status"] == "未找到"


# ============================================================
# 6. 全量回归锚：真实语料逐卷抽验（run_checklist 全品类跑）
# ============================================================

class TestRealCorpusStatuses:
    """真实语料逐卷钉档（防回归）：每条断言对应意见书点名漏识的修后落点。"""

    CASES: list[tuple[str, str, str, str]] = [
        # (fixture, category, item_id, 修后档位)
        ("data-processing-service-2025", "procurement", "term", "需关注"),
        ("school-uniform-procurement-guangzhou", "procurement", "term", "需关注"),
        ("construction-work-contract-2017", "procurement", "term", "需关注"),
        ("energy-hosting-service-2026", "procurement", "term", "需关注"),
        ("gov-procurement-goods-mof-2024", "procurement", "term", "需关注"),
        ("food-procurement-xinjiang-2025", "procurement", "term", "需关注"),
        ("work-contract-gf-2000", "procurement", "term", "需关注"),
        ("raw-milk-purchase-2016", "procurement", "term", "需关注"),
        ("mandate-contract-samr-2025", "procurement", "term", "需关注"),
        # 真缺失不误放：水泥卷无期限条款、无援引 → 未找到 / gl 需关注
        ("cement-sale-gf-2008", "procurement", "term", "未找到"),
        ("cement-sale-gf-2008", "procurement", "governing_law", "需关注"),
        # 农副卷：交货时间写法未被老钱点名为等价（宁缺勿滥）→ 维持未找到
        ("agri-produce-sale-samr-2025", "procurement", "term", "未找到"),
        # governing_law 援引式（能源卷点名 + 同写法五卷）
        ("energy-hosting-service-2026", "procurement", "governing_law", "通过"),
        ("data-processing-service-2025", "procurement", "governing_law", "通过"),
        ("school-uniform-procurement-guangzhou", "procurement", "governing_law", "通过"),
        ("food-procurement-xinjiang-2025", "procurement", "governing_law", "通过"),
        ("raw-milk-purchase-2016", "procurement", "governing_law", "通过"),
        # 承揽卷无具体法律援引（老钱总评「补适用法律」）→ 维持需关注
        ("work-contract-gf-2000", "procurement", "governing_law", "需关注"),
        # NDA 起止锚定式——F3 终态覆盖 T1a（老钱 2026-12-25：留白≠已约定，
        # 两卷原文「后　年止」即留白，正确落需关注）
        ("business-cooperation-nda-guangdong", "nda", "agreement_term", "需关注"),
        ("trade-secret-nda-guangdong", "nda", "agreement_term", "需关注"),
    ]

    @pytest.mark.parametrize("fixture,category,item_id,expected", CASES)
    def test_status(self, fixture: str, category: str, item_id: str,
                    expected: str) -> None:
        raw = (pathlib.Path("fixtures-real") / f"{fixture}.docx").read_bytes()
        text = extract_text(f"{fixture}.docx", raw)
        out = checklist.run_checklist(text, category=category)
        it = next(i for i in out["items"] if i["id"] == item_id)
        assert it["status"] == expected, (
            f"{fixture}/{item_id}: 期望 {expected}，实际 {it['status']}（note={it['note'][:60]}）"
        )
