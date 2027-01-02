# -*- coding: utf-8 -*-
"""卡 B 层 2 修复轮 S2.5：规则层形态词组（hardline 写法级分母）+提示词六族
形态清单回归。

夹具纪律（章程）：按「生产管线造得出来的形态」构造——全部取自老钱终裁意见
书（2027-01-02）点名的 12 组异议真实条款形态，逐族一正一反（对抗变换措辞
仍应命中/无形态不得误伤）。规则只报形态在场不判档（战略令）——断言引擎
档位（在场即需关注、无形态回落通过/未找到），不假设模型判定。

意见书条目级对应：
- A 软条件架空（意见书 1/6 条，P1.payment/X1.payment）→ procurement payment
- B 违约比例性（意见书 4 条，N2/T2.breach）→ technical_service/nda breach
- E 权利证据（意见书 8 条，L1/X2.lessor_title）→ lease lessor_title
- A 变体（意见书 7 条，T2.payment 词表漏检）→ technical_service payment pass 词
- 验收标准悬空（意见书 10 条，X3.acceptance）→ technical_service acceptance
- 押金没收叠加（意见书 5 条，L2.rent_payment）→ lease rent_payment
"""
from __future__ import annotations

import pytest

from app.services.checklist import load_checklist, run_checklist
from tests.test_model_judgment import _good_payload, _payload_item, _run


def _statuses(text: str, category: str, item_id: str) -> str:
    cfg = load_checklist(category)
    engine = run_checklist(text, category, configuration=cfg)
    return next((str(i.get("status")) for i in engine["items"] if i.get("id") == item_id),
                "本类不适用")


# ---------- A 族：付款/对价=到期日可执行性（软条件架空，procurement payment） ----------

_PROC_POSITIVE = (
    "付款期限届满，如甲方内部审批流程尚未完成，乙方不得计取逾期利息；"
    "付款自审批完成之日起算。"
)
_PROC_NEGATIVE = "验收合格后十日内支付货款。"


def test_proc_payment_soft_condition_approval_pos():
    """审批前不计逾期/逾期自审批完成起算=到期日不可执行（P1.payment 同形态）。"""
    assert _statuses(_PROC_POSITIVE, "procurement", "payment") == "需关注"


def test_proc_payment_clean_neg():
    assert _statuses(_PROC_NEGATIVE, "procurement", "payment") == "通过"


def test_proc_payment_release_and_unilateral_settlement_pos():
    """尾款释放无客观标准+结算以甲方系统为准短异议期视为认可（X1.payment 同形态）。"""
    text = ("尾款5%于质保期满后无未处理完毕的质量争议释放，"
            "结算以甲方系统数据为准，逾期三个工作日视为认可。"
            "服务费总额为：100000元。")
    assert _statuses(text, "procurement", "payment") == "需关注"


# ---------- A 族变体：ts payment 词表漏检补盲 + 发票重置/单方结算 ----------

def test_ts_payment_standard_words_pass_and_shape_attention():
    """按月结算/质保金=标准付款安排（pass 词表补盲——T2 词表漏检教训）；
    同卷发票重置起算形态由 hardline 词组拦截为需关注。"""
    std = "技术服务费按月结算，每月结算金额为20000元，另按合同总额收取20%质保金。"
    assert _statuses(std, "technical_service", "payment") == "通过", \
        "标准付款安排在场应回 pass 词表（T2 词表漏检教训）"
    shaped = ("技术服务费按月结算，每月结算金额为20000元。"
              "付款自甲方收到正确发票之日起算，发票有误的，付款期限重新起算。")
    assert _statuses(shaped, "technical_service", "payment") == "需关注"


# ---------- B 族：违约比例性（ts/nda breach） ----------

_TS_BREACH_POS = ("乙方每违反一次保密义务，应支付违约金50万元，按次累计；"
                  "不足弥补损失的，另行赔偿包括商誉、商业机会在内的全部损失。")
_TS_BREACH_NEG_CAP = "违约金累计不超过合同总额的20%。违约金按次支付。"


def test_ts_breach_punitive_no_cap_pos():
    assert _statuses(_TS_BREACH_POS, "technical_service", "breach") == "需关注"


def test_ts_breach_capped_neg():
    assert _statuses(_TS_BREACH_NEG_CAP, "technical_service", "breach") == "通过"


def test_nda_breach_fixed_penalty_no_cap_pos():
    """NDA 无合同金额时定额违约金天然可疑（N2.breach 同形态）。"""
    text = ("乙方每违反一次保密义务，应支付定额违约金50万元，按次累计，"
            "不足部分另行赔偿包括商誉在内的损失。")
    assert _statuses(text, "nda", "breach") == "需关注"


# --- codex P2 #5119712169 回归钉：原累计词组与短词形**并存不替换** ---
# 教训：S2.5.2 加 N2 短词形时替换了原「(每|按)+次/日/天/月+违约金+累计」
# 全形态词组，「按日支付违约金1000元，累计计算」倒退成 pass（原有面零回退
# +新增面命中，两侧都要实证——词表增删两侧都查）。

def test_nda_breach_daily_cumulative_no_regression_pos():
    """按日违约金+累计计算=原有全形态词组命中面（倒退案例回归钉）。"""
    assert _statuses("乙方按日支付违约金1000元，累计计算。",
                     "nda", "breach") == "需关注"


def test_nda_breach_monthly_cumulative_pos():
    """按月违约金+累计计算=原有全形态词组命中面第二形态。"""
    assert _statuses("乙方按月支付违约金5000元，累计计算。",
                     "nda", "breach") == "需关注"


def test_nda_breach_short_form_cross_sentence_pos():
    """N2 真实措辞族（短词形新增面）：跨句「按次累计计算」单句正则够不着，
    短词形单独收——原全形态词组够不着本卷，证明是并存新增而非重叠。"""
    text = ("乙方每违反一次保密义务，应支付违约金伍拾万元整。"
            "违约金按次累计计算。")
    assert _statuses(text, "nda", "breach") == "需关注"


def test_ts_breach_short_form_cross_sentence_pos():
    """ts 侧同款短词形并存（与 nda 对齐）：N2 跨句措辞命中需关注。"""
    text = ("乙方每违反一次服务义务，应支付违约金伍拾万元整。"
            "违约金按次累计计算。")
    assert _statuses(text, "technical_service", "breach") == "需关注"


def test_nda_breach_capped_neg():
    """pass 正例（nda 侧）：封顶族 unless 放行——并存不扩误伤面。"""
    assert _statuses("违约金累计不超过合同总额的20%。",
                     "nda", "breach") == "通过"


def test_ts_breach_perdiem_batch_value_not_hardline():
    """短词形「次」必须语义锚定（pc23 判例回归钉）：「每日按逾期批次货款
    0.1%」是正常逾期条款——裸间隔窗会让「批次」的「次」顶替「每次」误命中
    hardline（8db9e2a CI 红实证）。断言引擎条目 rule_class 非 hardline，
    不钉档位（逾期违约金 heuristic 词族命中需关注属正常）。"""
    text = "乙方逾期交货的，每日按逾期批次货款的 0.1% 支付违约金。"
    cfg = load_checklist("technical_service")
    engine = run_checklist(text, "technical_service", configuration=cfg)
    breach = next(i for i in engine["items"] if i.get("id") == "breach")
    assert breach.get("rule_class") != "hardline", \
        "按日批次比例逾期条款不得误命中 N2 按次定额形态（pc23 判例）"


# ---------- E 族：主体/标的=权利证据而非保证句（lease lessor_title） ----------

def test_lease_lessor_title_guarantee_sentence_pos():
    """概括保证句≠产权（L1.lessor_title 同形态：无证号无授权只有保证句）。"""
    assert _statuses("甲方保证其对租赁场地享有合法权利。", "lease", "lessor_title") == "需关注"


def test_lease_lessor_title_with_evidence_neg():
    """有权利证据（不动产权证号）在场→保证句不触发本形态（unless 放行）。"""
    text = "甲方保证其对租赁场地享有合法权利（不动产权证号：沪2026第001号）。"
    assert _statuses(text, "lease", "lessor_title") == "通过"


# ---------- L2 族：押金没收与违约金叠加（lease rent_payment） ----------

def test_lease_rent_deposit_penalty_stack_pos():
    """押金全额抵违约金+逾期即收车=后果与欠付额脱钩（L2.rent_payment 同形态）。"""
    text = ("乙方逾期支付租金超过15日的，甲方有权收回房屋，"
            "押金全额抵作违约金，不予退还。")
    assert _statuses(text, "lease", "rent_payment") == "需关注"


def test_lease_rent_deposit_clean_neg():
    assert _statuses("租赁期满，押金在结清费用后无息退还。", "lease", "rent_payment") in (
        "通过", "未找到")


# ---------- 验收标准悬空（technical_service acceptance） ----------

def test_ts_acceptance_criteria_in_missing_attachment_pos():
    """验收标准全推给附件、正文无可测指标（X3.acceptance 同形态）。"""
    assert _statuses("验收标准详见附件一，以附件一为准执行。",
                     "technical_service", "acceptance") == "需关注"


# ---------- 提示词六族形态清单（A-F 原文级在案+铁律句） ----------

def test_prompt_requirement_pack_contains_six_families_and_iron_line():
    """意见书第三条逐族照落：六族形态清单+「未找到永不升通过」铁律句+
    坐标纪律句原文级入包（提示词=Agent 行为改动面，版本随内容哈希）。"""
    from app.prompts.model_judgment import build_system_prompt
    system = build_system_prompt([{"key": "A", "name": "主体", "weight": 12}], [])
    for anchor in (
        # A 付款/对价=到期日可执行性
        "到期日可执行", "拨款延迟免责", "发票重置起算", "视为认可",
        # B 违约责任=比例性
        "比例性", "押金没收", "催告",
        # C NDA 知产红线四查
        "归属范围", "人身权", "担保", "合作未定",
        # D 成组累积失衡
        "累积", "解除权",
        # E 权利证据而非保证句
        "保证句", "权利证据",
        # F 明确≠公平 + 铁律句原文
        "明确≠公平",
        "对规则「未找到」的条目，永不许可升「通过」",
        # 口径落定（拿不准件 4）
        "法定默认完全兜底且举证路径通畅",
        # 坐标纪律（拿不准件 2 升级版修复面）
        "[0,0]",
    ):
        assert anchor in system, f"要求包缺形态锚点: {anchor}"


# ---------- S2.5.2：G 族验收标准在场性 + 写法级分母 present 键 ----------

def test_prompt_family_g_acceptance_criteria_in_pack():
    """G 族（X3.acceptance 3/3 系统性残留，老钱标注唯一可议形态）：验收标准
    在场性与可测性入要求包——拟制验收救程序不救标准要写明。"""
    from app.prompts.model_judgment import build_system_prompt
    system = build_system_prompt([{"key": "A", "name": "主体", "weight": 12}], [])
    for anchor in ("在场性与可测性", "可测验收指标", "拟制验收", "视为通过"):
        assert anchor in system, f"G 族缺锚点: {anchor}"


def test_facts_carry_present_key_rule_level_denominator_nonzero():
    """S2.5.2 关键修复（上轮遗留）：组装 facts 必带 present 键——比对工具
    compare_blind.py 写法级分母按 rule_class=hardline 且 present is True
    计数，组装层曾丢键致 33 run 分母全 0（老钱：修好非 0 之前写法级硬护栏
    =零覆盖）。P1 真实语料实测分母非 0。"""
    from pathlib import Path

    from app.services.checklist import load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory

    p1 = Path(r"F:/合同审查Agent/Agent-T/.scratch-laneC/test-corpus/P1.txt")
    if not p1.exists():
        pytest.skip("P1 语料不在本机（CI 环境）")
    text = p1.read_text(encoding="utf-8")
    cfg = load_checklist("procurement")
    engine = run_checklist(text, "procurement", configuration=cfg)
    inv = build_fact_inventory(text, engine["items"], cfg)
    rows = []
    for e in inv["entries"]:
        status = "需关注" if e["engine_status"] in ("需关注", "红线") else "通过"
        rows.append(_payload_item(str(e["id"]), status))
    out = _run(inv["entries"], [_good_payload(rows, reference_score=55,
                                              tier="有实质风险")],
               configuration=cfg)
    assert out["degraded"] is False
    hard_present = [f for it in out["items"] for f in it["facts"]
                    if f.get("rule_class") == "hardline" and f.get("present") is True]
    assert hard_present, "写法级分母必须非 0（present 键必达——compare 口径）"
    # P1 正文 4.5 审批不计逾期形态在案（意见书第 1 条写法级证据）
    assert any(it["item_id"] == "payment" for it in out["items"]
               for f in it["facts"]
               if f.get("rule_class") == "hardline" and f.get("present") is True)
