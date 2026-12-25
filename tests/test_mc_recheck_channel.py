"""mc 复核通道（T1b follow-up P1 卡点修复，老钱四项签认落地）。

红线继承：复核输入只 item_id+原文+词表（异议结论不进）；不通过 maintained 留痕。
四探针（测试线 mc 版）：阳性纠回半档/对抗断言/多实体/留痕。
词表机制用自造 fixture 注入（老钱权威底稿到位前，通道与数据解耦）。
"""
from __future__ import annotations

from app.services.objection_recheck import apply_recheck, trigger_item_ids


def _cfg():
    """自造 fixture 配置：mc 条目（带词表）+regular 条目（无词表）——机制测试
    不依赖老钱权威词表（依赖关系在 T1b 施工单已注明）。"""
    return {
        "items": [
            {"id": "reg_plain", "name": "普通条目", "status": "未找到"},
        ],
        "missing_clauses": [
            {"id": "proc-mc-03", "segment": "C", "name": "质保金留存",
             "severity": "需关注",
             "existence_fallback": {"keywords": ["质量保证金", "工程质量保证金"]}},
            {"id": "proc-mc-04", "segment": "C", "name": "发票开具义务",
             "severity": "需关注"},  # 词表位留空=次通道（诚实 maintained）
        ],
    }


def _items(*ids_status):
    return [{"id": i, "status": st, "name": i} for i, st in ids_status]


def _objection(item_id, direction="omission"):
    # mc 条目生产异议方向恒为 omission（objection._eligible_direction：
    # rule_class=existence+未找到→omission）；direction 参数留给 false_positive
    # 路由面探针（#221 codex P1 修复配套）
    return {"objections": [{"item_id": item_id, "direction": direction,
                            "accepted": True}]}


TEXT_GUARANTEE = "第五条 质量保证金为合同总价的5%，验收满一年后无息退还。"

# 探针 1（阳性）：裸质保金形态——复核纠回未找到→需关注+命中证据回写
def test_probe1_mc_positive_downgrade_to_attention():
    items = _items(("proc-mc-03", "未找到"))
    sc = {"segments": []}
    out_items, out_sc = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=_cfg()),
        text=TEXT_GUARANTEE, configuration=_cfg(), scorecard_out=sc)
    it = out_items[0]
    assert it["status"] == "需关注", "mc 词表命中必须降半档（永不直达通过）"
    assert it["recheck_by"] == "objection_trigger"
    assert "质量保证金" in it["recheck_basis"], "命中证据必须回写"


# 探针 1b（老钱③封顶）：mc 词表命中永不升「通过」
def test_probe1b_mc_never_reaches_pass():
    items = _items(("proc-mc-03", "未找到"))
    out_items, _ = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=_cfg()),
        text=TEXT_GUARANTEE, configuration=_cfg())
    assert out_items[0]["status"] != "通过", "档位封顶需关注（老钱③红线）"


# 探针 2（对抗断言）：条款真不在场——引擎复核顶回维持
def test_probe2_adversarial_false_claim_maintained():
    text_no = "本合同一式两份，双方各执一份。"  # 无质保金
    items = _items(("proc-mc-03", "未找到"))
    out_items, _ = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=_cfg()),
        text=text_no, configuration=_cfg())
    it = out_items[0]
    assert it["status"] == "未找到", "异议说在场但引擎复核未命中必须顶回"
    assert it["recheck_result"] == "maintained"


# 探针 3（多实体）：mc 一降一维持
def test_probe3_multi_entity_one_down_one_maintain():
    items = _items(("proc-mc-03", "未找到"), ("proc-mc-04", "未找到"))
    out_items, _ = apply_recheck(
        items=items,
        trigger_item_ids=trigger_item_ids(
            _objection("proc-mc-03") | {"objections": [{"item_id": "proc-mc-04",
             "direction": "false_positive", "accepted": True}]}) if False else
            trigger_item_ids({"objections": [
                {"item_id": "proc-mc-03", "direction": "false_positive", "accepted": True},
                {"item_id": "proc-mc-04", "direction": "false_positive", "accepted": True}]}),
        text=TEXT_GUARANTEE, configuration=_cfg())
    by_id = {it["id"]: it for it in out_items}
    assert by_id["proc-mc-03"]["status"] == "需关注", "有词表有命中：降档"
    assert by_id["proc-mc-04"]["status"] == "未找到", "词表留空：次通道诚实维持"


# 探针 4（留痕）：maintained 可回放
def test_probe4_maintained_auditable():
    items = _items(("proc-mc-04", "未找到"))
    out_items, _ = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-04"), configuration=_cfg()),
        text=TEXT_GUARANTEE, configuration=_cfg())
    it = out_items[0]
    assert it.get("recheck_attempted") is True
    assert it.get("recheck_result") == "maintained"
    assert it.get("recheck_original_status") == "未找到"


# mc spec 携带 existence_fallback 时 _missing_clause_problems 校验（加载面）
def test_load_validation_mc_fallback_structure():
    from app.services.checklist import _missing_clause_problems
    good = [{"id": "proc-mc-03", "segment": "C", "name": "质保金", "severity": "需关注",
             "keywords": ["质量保证金"], "existence_fallback": {"keywords": ["质量保证金"]}}]
    assert _missing_clause_problems("procurement", good) == []
    bad = [{"id": "proc-mc-03", "segment": "C", "name": "质保金", "severity": "需关注",
            "keywords": ["质量保证金"], "existence_fallback": {"keywords": ["质保"]}}]
    problems = _missing_clause_problems("procurement", bad)
    # 2026-12-24 纪律对齐 _keyword_hit 主辅双轨：纯短词表=主通道必空转，拒
    # （消息从「过短」改「短词…主短语同表」，拦截语义不变）
    assert problems and "短词" in problems[0] and "主短语" in problems[0]


# 探针 2b（反向红线验证，老钱批注）：宽泛词不收录的实证——「尾款」在场
# 但无质保金 → 必须维持未找到（验证红线没被施工放宽）
def test_probe2b_tail_payment_never_washes():
    text_tail = "第八条 尾款保障：工程验收合格后支付尾款，尾款比例为合同总价的10%。"
    items = _items(("proc-mc-03", "未找到"))
    out_items, _ = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=_cfg()),
        text=text_tail, configuration=_cfg())
    assert out_items[0]["status"] == "未找到", "尾款表述不得洗成质保金在场"
    assert out_items[0]["recheck_result"] == "maintained"


# 探针 5（引擎侧禁令）：命中词含「定金」→ 禁令拦截留痕（词表扩容自动生效）
def test_probe5_forbidden_token_intercepted():
    cfg = _cfg()
    # 「定金」2 字在加载层即被过短纪律拒（双保险之一）；引擎侧禁令针对
    # ≥4 字含禁词前缀形态（如词表误收「定金担保」）
    cfg["missing_clauses"][0]["existence_fallback"]["keywords"].append("定金担保")
    text_dingjin = "第九条 甲方交付定金担保五千元作为履约保证。"
    items = _items(("proc-mc-03", "未找到"))
    out_items, _ = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=cfg),
        text=text_dingjin, configuration=cfg)
    it = out_items[0]
    assert it["status"] == "未找到", "定金禁词命中必须拦截（586-588 独立担保制度）"
    assert "禁令" in it.get("recheck_basis", ""), "拦截原因必须留痕"


# mc 权威词表形态回归（老钱批注 A+B 共现窗）：要素词共现才命中
def test_mc_cooccur_window_semantics():
    cfg = _cfg()
    cfg["missing_clauses"][0]["existence_fallback"]["keywords"] = ["验收标准+程序"]
    text_loose = "第十二条 验收标准按国家规范执行。"  # 有验收标准无程序
    items = _items(("proc-mc-03", "未找到"))
    out_items, _ = apply_recheck(
        items=items, trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=cfg),
        text=text_loose, configuration=cfg)
    assert out_items[0]["status"] == "未找到", "共现窗缺一不命中"
    text_full = "第十二条 验收标准与验收程序按国家规范执行，逾期视为认可。"
    out_items2, _ = apply_recheck(
        items=_items(("proc-mc-03", "未找到")),
        trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=cfg),
        text=text_full, configuration=cfg)
    assert out_items2[0]["status"] == "需关注", "共现窗双词在场应命中半档"


# 探针 10（老钱批注③回字落实）：禁令匹配语义=整词/词首前缀，不得子串
def test_forbidden_semantics_prefix_not_substring():
    from app.services.missing_clauses import _mc_hit_forbidden
    # 定金：词首前缀拦截
    assert _mc_hit_forbidden("定金") is True
    assert _mc_hit_forbidden("定金担保") is True
    # 定金：中段子串不牵连（老钱点名的「约定金额/规定金额/预定金额」面）
    assert _mc_hit_forbidden("约定金额") is False
    assert _mc_hit_forbidden("规定金额上限") is False
    assert _mc_hit_forbidden("预定金额") is False
    # 保证金：严格同义前缀放行
    assert _mc_hit_forbidden("质量保证金") is False
    assert _mc_hit_forbidden("履约保证金") is False
    # 保证金：裸词/非前缀形态禁收
    assert _mc_hit_forbidden("保证金") is True
    assert _mc_hit_forbidden("留置保证金") is True
    assert _mc_hit_forbidden("保证金退还") is True
    # 保证金：共现组内锚定形态放行（lease-mc-04 老钱批注款）
    assert _mc_hit_forbidden("租赁期满退还+保证金") is False
    # 共现组内件仍逐段过禁令：「A+定金担保」组内件词首前缀命中
    assert _mc_hit_forbidden("交付担保+定金担保") is True


# 探针 11（加载层双保险）：existence_fallback 词表含禁收词=加载期拒绝
def test_load_validation_forbidden_keyword_rejected():
    from app.services.checklist import _missing_clause_problems
    bad = [{"id": "proc-mc-03", "segment": "C", "name": "质保金", "severity": "需关注",
            "keywords": ["质量保证金"],
            "existence_fallback": {"keywords": ["质量保证金", "留置保证金"]}}]
    problems = _missing_clause_problems("procurement", bad)
    assert problems and "禁收词" in problems[0]
    # 共现锚定形态在加载层放行（与引擎侧同源语义）
    ok = [{"id": "lease-mc-04", "segment": "C", "name": "押金返还", "severity": "需关注",
           "keywords": ["押金返还"],
           "existence_fallback": {"keywords": ["租赁期满退还+保证金"]}}]
    assert _missing_clause_problems("lease", ok) == []


# 尾款反向探针（老钱明确不收录清单实证）：「尾款保障」/「保证金」裸词
# 不得把 proc-mc-03 复核纠回——词表不在场=主通道不命中=maintained 留痕
def test_reverse_probe_weikuan_and_bare_deposit_not_washed():
    cfg = _cfg()  # 真实入仓词表经 _cfg 注入见上；此处用入仓形态词表
    cfg["missing_clauses"][0]["existence_fallback"] = {
        "keywords": ["质量保证金", "工程质量保证金", "缺陷责任期保证金", "质保金"]}
    items = _items(("proc-mc-03", "未找到"))
    trig = trigger_item_ids(_objection("proc-mc-03"), configuration=cfg)
    # 反向 1：只有「尾款保障」（尾款≠质保金，法理性质不同——老钱红线示范）
    out1, _ = apply_recheck(items=items, trigger_item_ids=trig,
                            text="第九条 尾款保障：验收合格后支付合同尾款。",
                            configuration=cfg)
    assert out1[0]["status"] == "未找到", "尾款保障不得洗成质保金在场"
    assert "复核不通过" in out1[0].get("recheck_basis", ""), "不纠回必须留痕（maintained 留痕口径）"
    # 反向 2：只有「保证金」裸词（泛禁——履约/投标/定金全沾）
    out2, _ = apply_recheck(items=_items(("proc-mc-03", "未找到")), trigger_item_ids=trig,
                            text="第十条 保证金金额为合同总价的5%。",
                            configuration=cfg)
    assert out2[0]["status"] == "未找到", "保证金裸词不得纠回"
    assert "复核不通过" in out2[0].get("recheck_basis", "")
    # 正面对照：真实质保金形态（严格同义前缀词在场）→ 半档纠回
    out3, _ = apply_recheck(items=_items(("proc-mc-03", "未找到")), trigger_item_ids=trig,
                            text=TEXT_GUARANTEE, configuration=cfg)
    assert out3[0]["status"] == "需关注", "真实形态应半档纠回"


# 探针 12（#221 codex P1 修复）：生产真实路由链——mc 条目 accepted omission
# 异议必须进入复核通道（此前只收 false_positive=通道生产不可达）
def test_omission_direction_routes_into_mc_channel():
    from app.services.objection import _eligible_direction
    # 受理矩阵实证：mc 条目（existence+未找到）→ omission
    it = {"id": "proc-mc-03", "rule_class": "existence", "status": "未找到"}
    assert _eligible_direction(it) == "omission"
    cfg = _cfg()
    trig = trigger_item_ids(_objection("proc-mc-03", direction="omission"),
                            configuration=cfg)
    assert trig == ["proc-mc-03"], "accepted omission（mc 归属）必须成为触发键"
    # 无 configuration=fail-safe：mc 归属未知不路由（#227 P1 收敛）
    assert trigger_item_ids(_objection("proc-mc-03", direction="omission")) == []
    out, _ = apply_recheck(items=_items(("proc-mc-03", "未找到")),
                           trigger_item_ids=trig, text=TEXT_GUARANTEE,
                           configuration=cfg)
    assert out[0]["status"] == "需关注", "生产真实路由链须走通半档纠回"
    # rejected omission 不触发
    rej = {"objections": [{"item_id": "proc-mc-03", "direction": "omission",
                           "accepted": False}]}
    assert trigger_item_ids(rej) == []


# 探针 13：regular 条目双方向路由兼容（false_positive 存量路径零变化）
def test_regular_false_positive_routing_unchanged():
    trig = trigger_item_ids(_objection("payment", direction="false_positive"))
    assert trig == ["payment"], "false_positive 路由不依赖 configuration（存量零变化）"


# 探针 14/15（老钦定全量清扫令 2026-12-24）：短同位词 bare 档裸收——
# 夹具=真实入仓词表（load_checklist），非合成形态（#221 判例纪律）
def _real_mc_cfg(cat: str) -> dict:
    from app.services.checklist import load_checklist
    return load_checklist(cat)


def test_probe14_bare_zhibaojin_real_lexicon():
    """探针 A 修复：裸质保金形态（3 字同位词 bare 档）→ 半档纠回。"""
    cfg = _real_mc_cfg("procurement")
    spec = next(s for s in cfg["missing_clauses"] if s["id"] == "proc-mc-03")
    assert spec["existence_fallback"]["bare"] == ["质保金"]
    out, _ = apply_recheck(
        items=_items(("proc-mc-03", "未找到")),
        trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=cfg),
        text="第七条 设置质保金，具体另行约定。",
        configuration=cfg)
    assert out[0]["status"] == "需关注", "bare 同位词裸收必须纠回（老钱签认待遇）"
    assert "同位裸收" in out[0].get("recheck_basis", ""), "命中证据必须回写"


def test_probe15_bare_hukou_alternative_target():
    """探针 A2 补靶：另一品类短同位词（户口 2 字）→ 防只修质保金的假修复。"""
    cfg = _real_mc_cfg("lease")
    spec = next(s for s in cfg["missing_clauses"] if s["id"] == "lease-mc-12")
    assert set(spec["existence_fallback"]["bare"]) == {"户口", "学籍", "落户"}
    out, _ = apply_recheck(
        items=_items(("lease-mc-12", "未找到")),
        trigger_item_ids=trigger_item_ids(_objection("lease-mc-12"), configuration=cfg),
        text="第八条 户口：乙方迁出时间另行协商。",
        configuration=cfg)
    assert out[0]["status"] == "需关注", "户口 bare 裸收必须纠回"
    assert "同位裸收" in out[0].get("recheck_basis", "")


def test_probe16_bare_miss_keeps_honest():
    """bare 词表在场但全不命中 → 主通道不通过留痕（不纠回）。"""
    cfg = _real_mc_cfg("procurement")
    out, _ = apply_recheck(
        items=_items(("proc-mc-03", "未找到")),
        trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=cfg),
        text="第九条 尾款保障：验收合格后支付尾款。",
        configuration=cfg)
    assert out[0]["status"] == "未找到"
    assert "复核不通过" in out[0].get("recheck_basis", "")


# 探针 17（#222 codex P2 修复）：bare 校验独立于 keywords 分支——
# bare-only 配置的非法成员/禁收词必须在加载期全量过检
def test_bare_only_config_fully_validated():
    from app.services.checklist import _missing_clause_problems
    # bare-only + 非字符串成员 → 拒
    bad1 = [{"id": "lease-mc-12", "segment": "D", "name": "户口学籍", "severity": "需关注",
             "keywords": ["学位占用"], "existence_fallback": {"bare": [123]}}]
    p1 = _missing_clause_problems("lease", bad1)
    assert p1 and "非字符串" in p1[0], p1
    # bare-only + 空串成员 → 拒
    bad2 = [{"id": "lease-mc-12", "segment": "D", "name": "户口学籍", "severity": "需关注",
             "keywords": ["学位占用"], "existence_fallback": {"bare": ["户口", ""]}}]
    p2 = _missing_clause_problems("lease", bad2)
    assert p2 and "非字符串" in p2[0], p2
    # bare-only + 禁收词（定金前缀）→ 拒
    bad3 = [{"id": "lease-mc-12", "segment": "D", "name": "户口学籍", "severity": "需关注",
             "keywords": ["学位占用"], "existence_fallback": {"bare": ["定金担保"]}}]
    p3 = _missing_clause_problems("lease", bad3)
    assert p3 and "禁收词" in p3[0], p3
    # bare-only + 全合法 → 过
    ok = [{"id": "lease-mc-12", "segment": "D", "name": "户口学籍", "severity": "需关注",
           "keywords": ["学位占用"], "existence_fallback": {"bare": ["户口", "学籍", "落户"]}}]
    assert _missing_clause_problems("lease", ok) == []


# 探针 18（2026-12-25 测试线实产③问钉出）：mc 封顶钳——需关注原档（理论态）
# +bare 命中 → 维持需关注+maintained，不得走 PASS 分支（老钱③红线防御）
def test_mc_ceiling_cap_attention_never_pass():
    cfg = _real_mc_cfg("procurement")
    out, _ = apply_recheck(
        items=[{"id": "proc-mc-03", "name": "质保金留存", "status": "需关注"}],
        trigger_item_ids=trigger_item_ids(_objection("proc-mc-03"), configuration=cfg),
        text="第七条 设置质保金，具体另行约定。",
        configuration=cfg)
    it = out[0]
    assert it["status"] == "需关注", "mc 封顶：词表命中永不直达通过（老钱③）"
    assert it.get("recheck_result") == "maintained", "封顶维持必须标 maintained"
    assert "封顶" in it.get("recheck_basis", ""), "留痕必须写明封顶口径"


# 探针 19（#227 dot/bbu P1 修复反向测试）：真实 config regular existence
# 兜底形态（termination/signature 需关注）+ accepted omission → 不得复核
# （同一弱证据不得二次背书直发通过——P0-1「兜底命中不得通过」本意）
def test_regular_omission_fallback_not_double_used():
    from app.services.checklist import load_checklist, run_checklist
    cfg = load_checklist("procurement")
    text = ("第十二条 任何一方不得单方面解除本合同，解除事宜另行协商。"
            "第九条 双方签字盖章后生效。")
    items = run_checklist(text, category="procurement")["items"]
    for iid in ("termination", "signature"):
        orig = next(i for i in items if i["id"] == iid and i["status"] == "需关注")
        trig = trigger_item_ids({"objections": [{"item_id": iid, "direction": "omission",
                                                 "accepted": True}]},
                                configuration=cfg)
        assert trig == [], f"{iid} regular omission 不得路由（兜底词二次背书防线）"
        # 生产端到端保证：node_objection 用同一 trigger_item_ids(out, configuration)
        # 计算路由键——路由层排除即整链排除（apply_recheck 信任 trigger 列表，
        # 手工强制 trigger 不属生产形态，不在此测）
        assert orig["status"] == "需关注", "前置：P0-1 兜底升档形态在场"
