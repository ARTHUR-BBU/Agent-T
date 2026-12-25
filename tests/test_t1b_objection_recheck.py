"""T1b 异议采纳后档位联动（老钱终审 B+A 裁决）机制测试——测试线四探针。

裁决背景：规则层误报被异议层纠回但条目档位不变=纸面失真。B 机制=
accepted false_positive 异议只当触发信号（路由键 item_id），引擎用自身
词表独立反证复核，通过才降档；A 机制=改档条目附 recheck 依据标注；
红线①=复核输入禁止包含异议采纳结论；红线②=复核不通过维持原档+留痕。

测试纪律（CLAUDE.md）：fixture 词表/条目一律用明显造出来的名字
（样例质保金条款等），禁止真实规则名；不依赖 T1a 词表补全分支的词条。
"""
from __future__ import annotations

from app.api.schemas import ChecklistItemResult
from app.graph import pipeline as pipeline_module
from app.services import objection as objection_service
from app.services.objection_recheck import apply_recheck, trigger_item_ids

# —— 自造 fixture（机制验证不依赖任何真实品类词表，防 T1a 并行分支耦合） ——

# 原文：风险规则命中「剩余百分之十」（把质保金留存误挂为付款风险），
# 引擎兜底词表「质保金」同段在场 = 引擎自身认得等价质保安排
_TEXT_RETENTION = (
    "第八条 货款支付：验收合格后支付货款总额的百分之九十；"
    "剩余百分之十作为质保金，质保期满无质量问题后七个工作日内付清。"
)

# 原文二：兜底词表（质保金/尾款保障）全文不在场——异议说「误报」也纠不回
_TEXT_ABSENT = "第九条 结算方式：货到验收合格后一次性付清全款，不留任何尾款。"


def _spec_retention() -> dict:
    """样例条目规格：风险规则 + P0-1 兜底词表（等价在场形态）。"""
    return {
        "id": "sample_retention_a",
        "name": "样例质保金条款",
        "segment": "C",
        "rules": {
            "need_attention": [
                {"any_of": ["剩余百分之十"], "note": "付款留存安排需关注"},
            ],
        },
        "existence_fallback": {"keywords": ["质保金"], "note": "等价质保安排"},
    }


def _spec_absent() -> dict:
    return {
        "id": "sample_retention_b",
        "name": "样例尾款保障条款",
        "segment": "C",
        "rules": {
            "need_attention": [
                {"any_of": ["尾款保留"], "note": "尾款留存需关注"},
            ],
        },
        "existence_fallback": {"keywords": ["尾款保障"]},
    }


def _spec_plain() -> dict:
    """无兜底词表的条目（次通道=完整重放）。"""
    return {
        "id": "sample_plain_c",
        "name": "样例付款期限条款",
        "segment": "C",
        "rules": {
            "need_attention": [
                {"any_of": ["验收合格后支付"], "note": "付款期限需关注"},
            ],
        },
    }


def _item_retention() -> dict:
    return {
        "id": "sample_retention_a",
        "name": "样例质保金条款",
        "segment": "C",
        "status": "需关注",
        "note": "付款留存安排需关注",
        "quote": "剩余百分之十作为质保金",
        "hits": ["剩余百分之十"],
        "rule_id": "sample_retention_a#r0",
        "rule_class": "heuristic",
    }


def _configuration(*specs: dict) -> dict:
    return {"category": "procurement", "items": list(specs)}


# ---------- 探针 1：反向纠错回归（纠回且档位改） ----------

def test_probe1_false_positive_downgrades_attention_to_pass():
    """数据卷质保金案例的机制镜像：accepted false_positive 触发 → 引擎兜底
    词表独立命中 → 需关注降为「通过」+ objection_trigger 标注。fixture
    自造词表，不依赖 T1a 词表补全（依赖关系：生产数据卷的复核通过依赖
    T1a 给 payment 类条目补等价兜底词，机制本测试已独立钉死）。"""
    items = [_item_retention()]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION,
        configuration=_configuration(_spec_retention()),
    )
    it = out_items[0]
    assert it["status"] == "通过", "复核通过必须降档（纸面失真病灶修复）"
    assert it["recheck_by"] == "objection_trigger"
    assert it["recheck_result"] == "downgraded"
    assert it["recheck_original_status"] == "需关注"
    assert "质保金" in it["recheck_basis"], "复核依据必须含命中词"


def test_probe1b_not_found_conservative_downgrade_to_attention():
    """未找到原档保守降半档到「需关注」（P0-1 fail-safe：兜底词命中只证
    字面在场不证实质约定——二选一裁定写在 objection_recheck 模块注释）。"""
    spec = _spec_absent()
    items = [{
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "未在合同中找到相关约定",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "existence",
    }]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_b"],
        text="第十条 质保安排：本合同设尾款保障机制，具体另议。",
        configuration=_configuration(spec),
    )
    it = out_items[0]
    assert it["status"] == "需关注", "未找到只保守降半档，不翻通过"
    assert it["recheck_result"] == "downgraded"
    assert it["recheck_original_status"] == "未找到"


# ---------- 探针 2：对抗断言（异议说错话，引擎顶回来） ----------

def test_probe2_fabricated_objection_maintains_original():
    """红线①验证法：伪造 accepted 异议说「误报」，但条款（兜底词表）
    真不在场 → 引擎复核必须顶回来维持原档。若引擎被异议结论带偏就会
    降档，本测试即红——异议采纳结论确实没进复核输入。"""
    items = [{
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "未在合同中找到相关约定",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "existence",
    }]
    # 触发信号给足（accepted false_positive 的 item_id），异议说什么不重要——
    # 复核通道根本拿不到（apply_recheck 入参只有 item_id 字符串）
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_b"],
        text=_TEXT_ABSENT,
        configuration=_configuration(_spec_absent()),
    )
    it = out_items[0]
    assert it["status"] == "未找到", "异议说错话，引擎复核必须维持原档"
    assert it["recheck_attempted"] is True
    assert it["recheck_result"] == "maintained"
    assert "recheck_by" not in it, "维持原判不得带降档标记"


def test_probe2b_secondary_channel_replay_is_honest():
    """次通道（无兜底词表）：完整重放与原判一致=复核不通过（诚实维持）
    ——异议层受理的 false_positive 不足以让引擎改口。"""
    items = [{
        "id": "sample_plain_c", "name": "样例付款期限条款", "segment": "C",
        "status": "需关注", "note": "付款期限需关注",
        "quote": "验收合格后支付", "hits": ["验收合格后支付"],
        "rule_id": "sample_plain_c#r0", "rule_class": "heuristic",
    }]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_plain_c"],
        text=_TEXT_ABSENT.replace("第九条 结算方式", "第九条 付款期限：货到验收合格后支付"),
        configuration=_configuration(_spec_plain()),
    )
    it = out_items[0]
    assert it["status"] == "需关注"
    assert it["recheck_result"] == "maintained"
    assert "重放" in it["recheck_basis"]


def test_probe2c_secondary_channel_path_bug_guard_downgrades():
    """次通道防御面：重放判定与原档不一致（不应发生的路径 bug）→ 以重放
    为准算复核通过（#209 式单实体假绿的对向保险）。"""
    spec = _spec_plain()
    # 给规格加 pass 词表，使重放判「通过」而传入条目谎报「需关注」
    spec["rules"]["pass"] = [{"any_of": ["一次性付清全款"], "note": "付款清晰"}]
    items = [{
        "id": "sample_plain_c", "name": "样例付款期限条款", "segment": "C",
        "status": "需关注", "note": "付款期限需关注",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "heuristic",
    }]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_plain_c"],
        text=_TEXT_ABSENT,
        configuration=_configuration(spec),
    )
    it = out_items[0]
    assert it["status"] == "通过"
    assert it["recheck_result"] == "downgraded"
    assert "次通道" in it["recheck_basis"]


# ---------- 探针 3：多实体覆盖（同卷一降一维持） ----------

def test_probe3_multi_entity_one_downgraded_one_maintained():
    """同卷 ≥2 条目一降一维持（防 #209 式单实体假绿）。"""
    items = [_item_retention(), {
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "未在合同中找到相关约定",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "existence",
    }]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_a", "sample_retention_b"],
        text=_TEXT_RETENTION,  # 质保金在场、尾款保障词不在场
        configuration=_configuration(_spec_retention(), _spec_absent()),
    )
    by_id = {it["id"]: it for it in out_items}
    assert by_id["sample_retention_a"]["status"] == "通过"
    assert by_id["sample_retention_a"]["recheck_result"] == "downgraded"
    assert by_id["sample_retention_b"]["status"] == "未找到"
    assert by_id["sample_retention_b"]["recheck_result"] == "maintained"


# ---------- 探针 4：留痕可回放 ----------

def test_probe4_audit_trail_fields_queryable():
    """复核不通过条目的 recheck_attempted/recheck_result 字段可查，降档
    条目附原档+依据（审计链可回放）。"""
    items = [_item_retention(), {
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "未在合同中找到相关约定",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "existence",
    }]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_a", "sample_retention_b"],
        text=_TEXT_RETENTION,
        configuration=_configuration(_spec_retention(), _spec_absent()),
    )
    by_id = {it["id"]: it for it in out_items}
    d = by_id["sample_retention_a"]
    m = by_id["sample_retention_b"]
    assert d["recheck_attempted"] is True and m["recheck_attempted"] is True
    assert d["recheck_result"] == "downgraded" and m["recheck_result"] == "maintained"
    assert d["recheck_original_status"] == "需关注" and d["recheck_basis"]
    assert m["recheck_basis"], "不通过留痕也要带原因（主通道未命中）"
    # 未触发条目零打扰
    untouched = {"id": "other", "name": "无关条目", "status": "通过"}
    out2, _ = apply_recheck(
        items=[untouched], trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION, configuration=_configuration(_spec_retention()),
    )
    assert out2[0] == untouched


# ---------- 触发信号提取（红线①实现锚点） ----------

def test_trigger_ids_only_routes_item_id():
    """路由键只取 accepted 的 item_id（双方向，#221 codex P1 修复）：omission
    accepted 触发（mc/existence 生产形态）、未受理不触发、去重保序——异议
    其余内容（quote/理由）根本不在此通道（红线①不变）。"""
    out = {
        "objections": [
            {"item_id": "a", "direction": "false_positive", "accepted": True},
            {"item_id": "b", "direction": "omission", "accepted": True},
            {"item_id": "c", "direction": "false_positive", "accepted": False},
            {"item_id": "d", "direction": "omission", "accepted": False},
            {"item_id": "a", "direction": "false_positive", "accepted": True},
        ],
    }
    # omission 只对 mc 归属路由（#227 dot/bbu P1：regular omission 兜底词
    # 二次背书防线）——b 需 mc 身份才路由
    cfg = {"missing_clauses": [{"id": "b"}]}
    assert trigger_item_ids(out, configuration=cfg) == ["a", "b"]
    # regular omission（无 mc 归属）不路由
    assert trigger_item_ids(out) == ["a"]
    assert trigger_item_ids(None) == []
    assert trigger_item_ids({"objections": []}) == []


# ---------- 评分联动（分数反映纠回） ----------

def _scorecard_two_segments() -> dict:
    return {
        "available": True,
        "reason": None,
        "total": 42,
        "tier": {"label": "风险很大", "hint": "x"},
        "summary": "规则结果汇总评分 42 分。",
        "segments": [
            {"key": "C", "name": "价款", "weight": 20, "score": 12,
             "comment": "存在需关注/未找到项：样例质保金条款", "na": False},
            {"key": "A", "name": "主体", "weight": 20, "score": 30,
             "comment": "", "na": False},
        ],
        "caps_applied": [],
        "advisory_only": True,
    }


def test_scorecard_rescore_reflects_downgrade():
    """降档释放强制扣分回补分段分 + 总分/tier 重算；确定性默认 summary
    重写、自动段评语随纠回清空。"""
    sc = _scorecard_two_segments()
    items = [_item_retention()]  # 需关注→通过，C 段释放 0.4×20=8 分
    _items, out_sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION,
        configuration=_configuration(_spec_retention()),
        scorecard_out=sc,
    )
    seg_c = next(s for s in out_sc["segments"] if s["key"] == "C")
    assert seg_c["score"] == 20, "旧分 12=旧地板（压过分）：整段重算取新地板 20（codex P1 口径）"
    assert out_sc["segments"][1]["score"] == 30, "未受影响分段逐字节不动"
    assert out_sc["total"] == 50
    assert out_sc["tier"]["label"] == "有实质风险", "42→50 分 tier 必须随总分重算"
    assert out_sc["summary"] == "规则结果汇总评分 50 分。"
    assert seg_c["comment"] == "", "自动段评语随纠回重算（无剩余硬伤项）"


def test_scorecard_rescore_multiple_hard_items_same_segment_capped():
    """codex #217 P1-①：条目与剩余风险同段，重算不得突破剩余条目扣分上限。
    权重 20 段 3 条需关注（地板 0 分、旧分 0），复核清 1 条 → 剩 2 条上限
    只允许 20-2×8=4 分——增量加回会得 8 分（越界），整体重算=4。"""
    sc = {
        "available": True, "reason": None, "total": 0,
        "tier": {"label": "风险很大", "hint": "x"},
        "summary": "规则结果汇总评分 0 分。",
        "segments": [
            {"key": "C", "name": "价款", "weight": 20, "score": 0,
             "comment": "存在需关注/未找到项：甲、乙、丙", "na": False},
        ],
        "caps_applied": [], "advisory_only": True,
    }
    items = [
        {"id": "a1", "name": "甲", "segment": "C", "status": "需关注"},
        {"id": "a2", "name": "乙", "segment": "C", "status": "需关注"},
        {"id": "a3", "name": "丙", "segment": "C", "status": "需关注"},
    ]
    specs = [
        {"id": "a1", "name": "甲", "segment": "C",
         "rules": {"need_attention": [{"any_of": ["甲条款"]}]},
         "existence_fallback": {"keywords": ["甲在场"]}},
        {"id": "a2", "name": "乙", "segment": "C",
         "rules": {"need_attention": [{"any_of": ["乙条款"]}]},
         "existence_fallback": {"keywords": ["乙保证金安排"]}},
    ]
    _items, out_sc = apply_recheck(
        items=items,
        trigger_item_ids=["a1", "a2"],
        text="正文含甲条款与甲在场，另有无关联的其他约定内容。",
        configuration=_configuration(*specs),
        scorecard_out=sc,
    )
    assert _items[0]["status"] == "通过"      # a1 复核通过降档
    assert _items[1]["status"] == "需关注"    # a2 复核不通过维持
    assert out_sc["segments"][0]["score"] == 4, "剩余 2 条需关注上限=20-2×8=4，不得加回 8 分"


def test_scorecard_rescore_model_score_below_floor_not_credited():
    """codex #217 P1-②：原模型分低于旧扣分上限（地板从未实际压到它）→
    复核纠回不得按名义扣分白送分，分段分保持模型原始分。"""
    sc = {
        "available": True, "reason": None, "total": 5,
        "tier": {"label": "风险很大", "hint": "x"},
        "summary": "规则结果汇总评分 5 分。",
        "segments": [
            {"key": "C", "name": "价款", "weight": 20, "score": 5,
             "comment": "模型自有评语。", "na": False},
        ],
        "caps_applied": [], "advisory_only": True,
    }
    # 1 条需关注 → 旧地板=12；旧分 5<12=模型原始分即 5，地板没压过它
    items = [{
        "id": "sample_retention_a", "name": "样例质保金条款", "segment": "C",
        "status": "需关注", "note": "付款留存安排需关注", "quote": "", "hits": [],
        "rule_id": "sample_retention_a#r0", "rule_class": "heuristic",
    }]
    _items, out_sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION,
        configuration=_configuration(_spec_retention()),
        scorecard_out=sc,
    )
    assert _items[0]["status"] == "通过"
    assert out_sc["segments"][0]["score"] == 5, "地板从未压分，保持模型原始分不白送"
    assert out_sc["total"] == 5


def test_scorecard_rescore_half_tier_downgrade_binding_and_below_floor():
    """测试线追加验收②：模型分上界钳制覆盖半档降级（未找到→需关注）
    的两种算术形态——地板压过分时取新地板（8→12），没压过分时保持模型
    原始分（3 不动）；扣分上限算术走 scorecard.segment_floor 同源。"""
    spec = _spec_absent()  # 兜底词表「尾款保障」
    item = {
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "未在合同中找到相关约定",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "existence",
    }
    text = "第十条 质保安排：本合同设尾款保障机制，具体另议。"
    # 形态一（地板压过分）：1 条未找到 → 旧地板=20-12=8，旧分 8=地板
    # → 半档降级后新地板=20-8=12
    sc_bound = {
        "available": True, "reason": None, "total": 8,
        "tier": {"label": "风险很大", "hint": "x"},
        "summary": "规则结果汇总评分 8 分。",
        "segments": [
            {"key": "C", "name": "价款", "weight": 20, "score": 8,
             "comment": "存在需关注/未找到项：样例尾款保障条款", "na": False},
        ],
        "caps_applied": [], "advisory_only": True,
    }
    _items, out_bound = apply_recheck(
        items=[dict(item)], trigger_item_ids=["sample_retention_b"],
        text=text, configuration=_configuration(spec), scorecard_out=sc_bound,
    )
    assert _items[0]["status"] == "需关注", "半档降级：未找到→需关注"
    assert out_bound["segments"][0]["score"] == 12, "地板压过分：取新地板 20-0.4×20=12"
    assert out_bound["total"] == 12
    # 半档降级后条目仍是需关注（仍属硬伤点名对象）：自动段评语保留点名
    assert out_bound["segments"][0]["comment"] == "存在需关注/未找到项：样例尾款保障条款"
    # 形态二（地板没压过分）：旧分 3<8=模型原始分 → 半档降级后保持 3
    sc_below = {
        "available": True, "reason": None, "total": 3,
        "tier": {"label": "风险很大", "hint": "x"},
        "summary": "规则结果汇总评分 3 分。",
        "segments": [
            {"key": "C", "name": "价款", "weight": 20, "score": 3,
             "comment": "模型自有评语。", "na": False},
        ],
        "caps_applied": [], "advisory_only": True,
    }
    _items2, out_below = apply_recheck(
        items=[dict(item)], trigger_item_ids=["sample_retention_b"],
        text=text, configuration=_configuration(spec), scorecard_out=sc_below,
    )
    assert out_below["segments"][0]["score"] == 3, "地板没压过分：保持模型原始分不白送"
    assert out_below["total"] == 3


def test_downgrade_replaces_note_and_preserves_original_note():
    """codex #217 P2 展示一致性：降档条目旧风险 note 移入
    recheck_original_note 留痕，新 note=复核纠回说明（原判定+依据摘要）；
    维持条目 note 一字不动。"""
    items = [_item_retention(), {
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "未在合同中找到相关约定",
        "quote": "", "hits": [], "rule_id": None, "rule_class": "existence",
    }]
    out_items, _sc = apply_recheck(
        items=items,
        trigger_item_ids=["sample_retention_a", "sample_retention_b"],
        text=_TEXT_RETENTION,
        configuration=_configuration(_spec_retention(), _spec_absent()),
    )
    d, m = out_items[0], out_items[1]
    assert d["recheck_original_note"] == "付款留存安排需关注"
    assert d["note"].startswith("引擎复核纠回（原判定：需关注）")
    assert "质保金" in d["note"], "新 note 带复核依据摘要"
    assert m["note"] == "未在合同中找到相关约定", "维持条目 note 不动"
    assert "recheck_original_note" not in m


def test_scorecard_rescore_preserves_model_comment_and_unavailable():
    """模型自有评语（非自动标记前缀）一字不动；评分卡不可用/无分段原样返回。"""
    sc = _scorecard_two_segments()
    sc["segments"][0]["comment"] = "价款安排整体尚可，模型自有评语。"
    items = [_item_retention()]
    _items, out_sc = apply_recheck(
        items=items, trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION, configuration=_configuration(_spec_retention()),
        scorecard_out=sc,
    )
    assert out_sc["segments"][0]["comment"] == "价款安排整体尚可，模型自有评语。"
    # 不可用/降级形态：原样返回不做半截改写
    un = {"available": False, "reason": "no_llm_key"}
    _i, out_un = apply_recheck(
        items=list(items), trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION, configuration=_configuration(_spec_retention()),
        scorecard_out=un,
    )
    assert out_un == un
    _i, out_empty = apply_recheck(
        items=list(items), trigger_item_ids=["sample_retention_a"],
        text=_TEXT_RETENTION, configuration=_configuration(_spec_retention()),
        scorecard_out={"available": True, "segments": []},
    )
    assert out_empty == {"available": True, "segments": []}


# ---------- pipeline 接线（node_objection 尾部联动） ----------

class _FakeSnapshot:
    def __init__(self, cfg: dict) -> None:
        self._cfg = cfg

    def configuration(self) -> dict:
        return self._cfg


def test_node_objection_wiring_end_to_end(monkeypatch):
    """node_objection 尾部接线：accepted false_positive 产物 → 引擎复核
    降档 → 更新后的 items+scorecard 随节点返回（异议产物本身不动）。"""
    monkeypatch.setattr(
        objection_service, "run_objections",
        lambda **kw: {
            "available": True, "reason": None,
            "objections": [{
                "item_id": "sample_retention_a", "direction": "false_positive",
                "accepted": True, "needs_confirm": True,
            }],
            "rejected_count": 0, "disclaimer": "x",
        },
        raising=True,
    )
    items = [_item_retention()]
    sc = _scorecard_two_segments()
    state = {
        "text": _TEXT_RETENTION,
        "items": items,
        "scorecard": sc,
        "rule_snapshot": _FakeSnapshot(_configuration(_spec_retention())),
        "review_id": "t1b-wiring",
    }
    out = pipeline_module.node_objection(state)  # type: ignore[arg-type]
    assert out["completion"] == "fully_complete"
    assert out["objections"]["available"] is True
    assert out["items"][0]["status"] == "通过"
    assert out["items"][0]["recheck_by"] == "objection_trigger"
    assert out["scorecard"]["total"] == 50


def test_node_objection_no_triggers_leaves_items_untouched(monkeypatch):
    """无触发信号（异议层不可用/全 omission/全拒收）→ 条目与评分卡零打扰。"""
    monkeypatch.setattr(
        objection_service, "run_objections",
        lambda **kw: {"available": False, "reason": "disabled",
                      "objections": [], "rejected_count": 0, "disclaimer": "x"},
        raising=True,
    )
    items = [_item_retention()]
    sc = _scorecard_two_segments()
    state = {
        "text": _TEXT_RETENTION, "items": items, "scorecard": sc,
        "rule_snapshot": _FakeSnapshot(_configuration(_spec_retention())),
        "review_id": "t1b-noop",
    }
    out = pipeline_module.node_objection(state)  # type: ignore[arg-type]
    assert out["items"][0]["status"] == "需关注"
    assert out["items"][0] == items[0], "无触发时条目逐字节不动"
    assert out["scorecard"] == sc


# ---------- A 呈现标注：schema 可选字段透出 ----------

def test_schema_transparency_fields_optional_and_backward_compatible():
    """新 recheck_* 键是条目内可选字段：带键透出、旧记录无键零变化。"""
    with_keys = ChecklistItemResult.model_validate({
        "id": "sample_retention_a", "name": "样例质保金条款", "status": "通过",
        "recheck_attempted": True, "recheck_result": "downgraded",
        "recheck_by": "objection_trigger", "recheck_basis": "兜底词表命中「质保金」",
        "recheck_original_status": "需关注",
        "recheck_original_note": "付款留存安排需关注",
    })
    assert with_keys.recheck_result == "downgraded"
    assert with_keys.recheck_by == "objection_trigger"
    assert with_keys.recheck_original_note == "付款留存安排需关注"
    legacy = ChecklistItemResult.model_validate({
        "id": "legacy", "name": "旧记录条目", "status": "需关注",
    })
    assert legacy.recheck_attempted is False
    assert legacy.recheck_result is None
    assert legacy.recheck_basis == ""
    assert legacy.recheck_original_note == ""


# ---------- 铁律 3 防回归：无降档则评分卡逐字节不动 ----------

def test_maintained_recheck_never_touches_scorecard():
    """复核全维持（无降档）→ 评分卡原样返回（探针 2 的评分侧对应断言）。"""
    sc = _scorecard_two_segments()
    items = [{
        "id": "sample_retention_b", "name": "样例尾款保障条款", "segment": "C",
        "status": "未找到", "note": "", "quote": "", "hits": [],
        "rule_id": None, "rule_class": "existence",
    }]
    _items, out_sc = apply_recheck(
        items=items, trigger_item_ids=["sample_retention_b"],
        text=_TEXT_ABSENT, configuration=_configuration(_spec_absent()),
        scorecard_out=sc,
    )
    assert out_sc == sc
