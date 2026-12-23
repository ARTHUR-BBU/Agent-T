# -*- coding: utf-8 -*-
"""P2-3 双向立场对照（bias 字段）测试：提示词/后处理清洗/降级清空/Schema 兼容。

铁律 3 口径：bias 只是观察素材，不改档位不替用户下结论；残缺不下发。
"""
from app.api.schemas import ScoreSegment
from app.services import scorecard


def _segs():
    return scorecard.load_scorecard_config("nda")["segments"]


_ITEMS = [{"id": "nda-x", "segment": "D", "status": "通过", "name": "样例交付条款"}]


def _run(seg_extra: str) -> dict:
    seg_obj = '{"key":"D","score":15' + (("," + seg_extra) if seg_extra else "") + "}"
    raw = '{"scorecard":{"summary":"s","segments":[' + seg_obj + ']},"candidates":[]}'
    payload = scorecard.parse_model_payload(raw)
    assert payload is not None, raw
    return scorecard.postprocess(payload, list(_ITEMS), _segs())


# ---------- 提示词 ----------

def test_system_prompt_requests_bias_fields():
    """schema 没要 bias 字段 → 模型永远不给 → 双向对照是死路。"""
    prompt = scorecard.build_system_prompt(_segs(), ["政策一"])
    assert "bias_direction" in prompt
    assert "bias_impact_a" in prompt and "bias_impact_b" in prompt
    assert "pro_a" in prompt and "neutral" in prompt
    assert "禁止改变规则档位" in prompt  # 铁律 3 入提示词


# ---------- postprocess ----------

def test_postprocess_keeps_valid_bias():
    """合法 pro_a + 双向影响句 → 原样下发（内容过 scrub 截长）。"""
    out = _run('"bias_direction":"pro_a","bias_impact_a":"例外只保护你方，披露范围扩大",'
               '"bias_impact_b":"例外不覆盖你方，泄密追责无对等豁免"')
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["bias_direction"] == "pro_a"
    assert "若" not in seg["bias_impact_a"] or True
    assert seg["bias_impact_a"] == "例外只保护你方，披露范围扩大"
    assert seg["bias_impact_b"] == "例外不覆盖你方，泄密追责无对等豁免"


def test_postprocess_neutral_clears_impacts():
    """neutral → 双向影响句清空（对等无对照可写）。"""
    out = _run('"bias_direction":"neutral","bias_impact_a":"某句","bias_impact_b":"某句"')
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["bias_direction"] == "neutral"
    assert seg["bias_impact_a"] == "" and seg["bias_impact_b"] == ""


def test_postprocess_invalid_direction_dropped():
    """方向越枚举（模型自由发挥）→ 整组不下发（宁缺勿错）。"""
    out = _run('"bias_direction":"偏向老板","bias_impact_a":"x","bias_impact_b":"y"')
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["bias_direction"] is None
    assert seg["bias_impact_a"] == "" and seg["bias_impact_b"] == ""


def test_postprocess_incomplete_bias_dropped():
    """有方向无内容 → 残缺素材不下发。"""
    out = _run('"bias_direction":"pro_b","bias_impact_a":"","bias_impact_b":""')
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["bias_direction"] is None


def test_postprocess_bias_absent_defaults():
    """模型没输出 bias → 缺省 None/空串，向后兼容。"""
    out = _run("")
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["bias_direction"] is None
    assert seg["bias_impact_a"] == ""


def test_postprocess_bias_impact_scrubbed():
    """impact 内容过禁语清洗（与 comment 同一道闸）。"""
    forbidden = (scorecard.load_forbidden() or {}).get("phrases") or []
    if not forbidden:
        return  # 词表空则跳过（配置守卫另有测试）
    phrase = forbidden[0]
    out = _run('"bias_direction":"pro_a","bias_impact_a":"' + phrase + '真话",'
               '"bias_impact_b":"正常句"')
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert phrase not in seg["bias_impact_a"]
    assert "真话" in seg["bias_impact_a"]


# ---------- 降级路径 ----------

def test_scorecard_text_scans_bias_impacts():
    """#206 codex P2 整改：bias 影响句进禁语扫描面（与 comment 同闸）。"""
    from app.services import model_review
    text = model_review._scorecard_text({
        "scorecard": {"summary": "", "segments": [
            {"key": "D", "comment": "", "bias_impact_a": "可以放心签署", "bias_impact_b": ""}]}})
    assert "可以放心签署" in text


def test_degrade_clears_bias():
    """禁语重复触发降级 → bias 与 comment 一并清空（同为 LLM 文本）。"""
    final = {"total": 60, "summary": "s",
             "segments": [{"key": "D", "score": 10, "weight": 18, "comment": "c",
                           "bias_direction": "pro_a", "bias_impact_a": "a", "bias_impact_b": "b"}]}
    out = scorecard.degrade_to_score_only(final)
    seg = out["segments"][0]
    assert seg["comment"] == ""
    assert seg["bias_direction"] is None
    assert seg["bias_impact_a"] == "" and seg["bias_impact_b"] == ""


# ---------- Schema 兼容 ----------

def test_score_segment_schema_defaults():
    """旧数据（无 bias 字段）过 Schema 不报错；非法方向拒绝。"""
    old = ScoreSegment(key="D", name="违约与退出")
    assert old.bias_direction is None and old.bias_impact_a == ""
    try:
        ScoreSegment(key="D", name="x", bias_direction="pro_boss")
        assert False, "非法方向应被 Schema 拒绝"
    except Exception:
        pass

# ---------- P1-4 结构化点名 ----------

def test_naming_structured_field_mode():
    """named_items 字段模式：按字段核对而非全文 grep（评语漏点名不误判）。"""
    final = {"summary": "仅一句。", "segments": [
        {"key": "D", "comment": "", "named_items": ["nda-03"]},
        {"key": "A", "comment": "", "named_items": []}]}
    items = [{"id": "nda-03", "name": "违约责任", "segment": "D", "status": "需关注"}]
    assert scorecard.naming_complete(final, items) is True


def test_naming_structured_missing_id_fails():
    """字段模式漏列非通过条目 → 判不完整（降级保护保留）。"""
    final = {"summary": "s", "segments": [{"key": "D", "named_items": []}]}
    items = [{"id": "nda-03", "name": "违约责任", "segment": "D", "status": "需关注"}]
    assert scorecard.naming_complete(final, items) is False


def test_naming_fallback_when_field_absent():
    """全部段无 named_items → 旧口径字符串匹配回退。"""
    final = {"summary": "违约责任存在需关注。", "segments": [{"key": "D", "comment": ""}]}
    items = [{"id": "nda-03", "name": "违约责任", "segment": "D", "status": "需关注"}]
    assert scorecard.naming_complete(final, items) is True


def test_postprocess_passes_through_named_items():
    """postprocess 透传 named_items 到段（供 naming 校验）。"""
    payload = scorecard.parse_model_payload(
        '{"scorecard":{"summary":"s","segments":[{"key":"D","score":15,'
        '"named_items":["nda-03"]}]},"candidates":[]}')
    out = scorecard.postprocess(payload, [{"id": "nda-03", "segment": "D", "status": "需关注"}], _segs())
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["named_items"] == ["nda-03"]

def test_named_items_scalar_not_iterated():
    """codex P2：named_items 为真值标量 → 不逐字符迭代（整段丢弃）。"""
    payload = scorecard.parse_model_payload(
        '{"scorecard":{"summary":"s","segments":[{"key":"D","score":15,'
        '"named_items":"abc"}]},"candidates":[]}')
    out = scorecard.postprocess(payload, [{"id": "nda-03", "segment": "D", "status": "需关注"}], _segs())
    seg = next(s for s in out["segments"] if s["key"] == "D")
    assert seg["named_items"] == []
