"""Gold-standard: procurement fixture must flag 7× 需关注."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services.checklist import run_checklist
from tests.helpers import candidate_check

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "procurement_sample.txt"

# Acceptance: these MUST be 需关注
MUST_ATTENTION = {
    "payment": "价款与支付",
    "breach": "违约责任",
    "unfair_terms": "格式条款/明显单方不公平",
    "subject": "主体",
    "subject_matter": "标的",
    "governing_law": "适用法律",
    "signature": "签署与印章",
}

# 管辖与争议 can 通过
MAY_PASS = {"jurisdiction": "管辖与争议"}


@pytest.fixture(scope="module")
def procurement_text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def result(procurement_text: str):
    return run_checklist(procurement_text, "procurement")


@pytest.fixture(scope="module")
def by_id(result):
    return {i["id"]: i for i in result["items"]}


def test_fixture_exists():
    assert FIXTURE.exists()
    text = FIXTURE.read_text(encoding="utf-8")
    assert "长江有限公司办公设备采购合同" in text
    assert "甲方不得追究乙方违约责任" in text


def test_twelve_items(result):
    # 候选回归沙箱内活配置=被测候选（可能新增条目）：按 test_nda_gold 先例只钉下界
    # P2-7：两分支同口径排除 mc 后钉规则条目数
    _rule_n = len([i for i in result["items"] if i.get("tag_source") != "missing_clause"])
    assert _rule_n >= 12 if candidate_check() else _rule_n == 12


@pytest.mark.parametrize("item_id,name", list(MUST_ATTENTION.items()))
def test_must_attention(by_id, item_id, name):
    item = by_id[item_id]
    assert item["name"] == name
    assert item["status"] == "需关注", (
        f"{name} ({item_id}) expected 需关注, got {item['status']}: {item.get('note')}"
    )


def test_jurisdiction_can_pass(by_id):
    item = by_id["jurisdiction"]
    assert item["status"] == "通过", (
        f"管辖与争议 expected 通过, got {item['status']}: {item.get('note')}"
    )


def test_all_seven_attention_count(by_id):
    flagged = [iid for iid in MUST_ATTENTION if by_id[iid]["status"] == "需关注"]
    assert len(flagged) == 7


def test_pipeline_on_fixture():
    from app.graph.pipeline import run_review

    raw = FIXTURE.read_bytes()
    out = run_review("procurement_sample.txt", raw, "procurement")
    assert not out.get("error")
    by = {i["id"]: i for i in out["items"]}
    for iid in MUST_ATTENTION:
        assert by[iid]["status"] == "需关注"
    assert by["jurisdiction"]["status"] == "通过"


def test_nda_payment_na():
    nda = (ROOT / "fixtures" / "nda_public_template.txt").read_text(encoding="utf-8")
    out = run_checklist(nda, "nda")
    by = {i["id"]: i for i in out["items"]}
    assert by["payment"]["status"] == "本类不适用"


def test_quote_context_fields_window_offset_and_newline():
    """宽窗上下文+命中段（老板反馈 2026-12-19 摘录增强回归钉）：±160 窗、
    边缘省略号、offset 精确（含换行平化 1:1 不位移）、窄窗不加速度。"""
    from app.services.checklist import _quote_context_fields
    filler = "甲" * 200
    hit = "乙方应于验收后七日内支付货款"
    text = filler + hit + "。" + "乙" * 200
    start = len(filler)
    fields = _quote_context_fields(text, {"start": start, "end": start + len(hit)})
    ctx = fields["quote_context"]
    assert ctx.startswith("…") and ctx.endswith("…")
    assert fields["quote_hit"] == hit
    assert ctx[fields["quote_hit_offset"]:fields["quote_hit_offset"] + len(hit)] == hit
    # 精确性不变式：唯一命中段，offset 必指唯一一次（200 填充裁 160 窗→命中前 40 甲+省略号=161）
    assert ctx.count(hit) == 1 and fields["quote_hit_offset"] == 161
    # 换行平化 1:1（\n→空格）不位移：命中段含换行时 offset 仍准
    text2 = filler + "丙方\n" + hit + "。" + "乙" * 200
    fields2 = _quote_context_fields(text2, {"start": start + 3, "end": start + 3 + len(hit)})
    ctx2 = fields2["quote_context"]
    assert ctx2, "宽窗不得为空"
    assert ctx2[fields2["quote_hit_offset"]:fields2["quote_hit_offset"] + len(fields2["quote_hit"])] == fields2["quote_hit"]
    assert "\n" not in ctx2
    # 空命中（异常证据）→ 空字典，不加字段
    assert _quote_context_fields(text, {"start": 5, "end": 5}) == {}


def test_run_checklist_items_carry_quote_context(result):
    """接线钉：凡有 quote 的条目必带宽窗三件套（防 fields 漏挂载静默跳过）。"""
    quoted = [item for item in result["items"] if item.get("quote")]
    assert quoted, "夹具必有命中条目"
    for item in quoted:
        assert "quote_context" in item and "quote_hit" in item, item["id"]
        assert isinstance(item.get("quote_hit_offset"), int), item["id"]


def test_quote_context_leading_whitespace_offset_shift():
    """审计 P2-1 回归钉：锚点类命中段以行首 \\n+缩进开头时，strip 砍掉的
    前导空白必须同步前移 offset——否则行首条款高亮静默丢失。"""
    from app.services.checklist import _quote_context_fields
    filler = "甲" * 200
    hit = "乙方应于验收后七日内支付货款"
    lead = "\n  "
    text = filler + lead + hit + "。" + "乙" * 200
    s0 = len(filler)
    fields = _quote_context_fields(text, {"start": s0, "end": s0 + len(lead) + len(hit)})
    ctx = fields["quote_context"]
    off = fields["quote_hit_offset"]
    assert ctx[off:off + len(hit)] == hit, "offset 必须精确落在 strip 后的命中段上"


def test_quote_context_offset_is_utf16_units():
    """codex 机器人评审 P2 回归钉：offset 按 UTF-16 码元计数——命中前含
    非 BMP 字符（emoji）时 JS slice 恒精确（模拟 JS 语义切片断言）。"""
    from app.services.checklist import _quote_context_fields

    def js_slice(s, a, b):
        raw = s.encode("utf-16-le")
        return raw[2 * a:2 * b].decode("utf-16-le")

    def js_len(s):
        return len(s.encode("utf-16-le")) // 2

    hit = "甲方不得追究乙方违约责任"
    text = "备注😀" + "甲" * 160 + hit + "。" + "乙" * 200
    fields = _quote_context_fields(text, {"start": 165, "end": 165 + len(hit)})
    ctx = fields["quote_context"]
    off = fields["quote_hit_offset"]
    assert js_slice(ctx, off, off + js_len(fields["quote_hit"])) == fields["quote_hit"]


# ---------- P0-1 存在性兜底（盲测整改 PRD，2026-12-21） ----------

def test_existence_fallback_upgrades_miss_to_attention():
    """盲测病灶变异用例：违约/解除/签署在原文俱在仍判「未找到」——配置了
    existence_fallback 的条目，词表全未命中时全文检索兜底命中即升「需关注」
    （带坐标引句，交人工复核；命中≠实质存在，绝不翻「通过」）。
    三句都是刻意绕开 need_attention/pass 词表的写法（否则走不到兜底）。"""
    text = (
        "订购书\n"
        "第一条 价款：合同总价人民币十万元，验收后一次付清。\n"
        "双方就违约责任另行协商。\n"
        "任一方有权解除本订购关系。\n"
        "本订购书经双方签字盖章后生效。\n"
    )
    out = run_checklist(text, "procurement")
    by = {it["id"]: it for it in out["items"]}
    for iid in ("breach", "termination", "signature"):
        assert by[iid]["status"] == "需关注", f"{iid} 不得再判未找到（盲测病灶）"
        assert by[iid]["quote"], f"{iid} 兜底命中必须带坐标引句"


def test_existence_fallback_hit_shape_and_no_hit_unchanged():
    """兜底命中的形状钉：status=需关注、note 走 fallback note、quote/坐标来自
    关键词命中处；未命中关键词时未找到行为与旧码逐字段一致（零变化）。"""
    text = "订购书。双方约定另行协商解决方案。（本合同不含签署页示例）签署栏见附录。"
    out = run_checklist(text, "procurement")
    by = {it["id"]: it for it in out["items"]}
    sig = by["signature"]
    assert sig["status"] == "需关注"
    assert "人工" in sig["note"] or "签署" in sig["note"]
    assert sig["quote"] and "签署" in sig["quote"]
    assert sig["hits"] == ["签署"]
    assert isinstance(sig["evidence_start"], int) and sig["evidence_start"] < sig["evidence_end"]
    # 未命中关键词：signature 在不含任何签署字样的文本里仍是未找到
    bare = run_checklist("仅约定货物与价款。", "procurement")
    bare_by = {it["id"]: it for it in bare["items"]}
    assert bare_by["signature"]["status"] == "未找到"
    assert bare_by["signature"]["quote"] == "" and bare_by["signature"]["hits"] == []


def test_existence_fallback_validation_fail_closed():
    """existence_fallback 结构坏=加载即报错（与 signal_gate 同制度）：
    keywords 缺失/非数组/空串/超长都拦在 load 期，不静默失效。"""
    from app.services.checklist import _validate_category_config

    base = {"scorecard": {"segments": [{"key": "A", "items": ["x"]}]}}

    def _cfg(fallback):
        item = {"id": "x", "segment": "A", "name": "样例交付条款",
                "rules": {"pass": [{"any_of": ["货款"]}]}}
        if fallback is not None:
            item["existence_fallback"] = fallback
        return [item]

    _validate_category_config("procurement", {**base, "items": _cfg({"keywords": ["签署"]})})
    for bad in ("签署", {}, {"keywords": []}, {"keywords": ["ok", " "]},
                {"keywords": ["x" * 65]}, {"keywords": ["ok"], "note": "n" * 201}):
        with pytest.raises(ValueError):
            _validate_category_config("procurement", {**base, "items": _cfg(bad)})


def test_existence_fallback_missing_as_attention_untouched():
    """missing_as=需关注 的条目不进兜底路径（幂等：状态同档且 note 走
    missing_note 原口径，兜底 note 不覆写）。"""
    import yaml
    from app.services import checklist as cl

    cfg = yaml.safe_load((ROOT / "config" / "checklist_procurement.yaml").read_text(encoding="utf-8"))
    target = next(it for it in cfg["items"] if it["id"] == "signature")
    target["missing_as"] = "需关注"
    text = "仅约定货物与价款。签署栏见附录。"
    out = cl.run_checklist(text, "procurement", configuration=cfg)
    sig = next(it for it in out["items"] if it["id"] == "signature")
    assert sig["status"] == "需关注"
    assert sig["note"] == "未在合同中找到相关约定", "missing_as=需关注 的条目不得被兜底 note 覆写"


# ---------- P0-3 目录行排除（盲测整改 PRD，2026-12-21） ----------

def test_toc_line_occurrence_excluded_from_evidence():
    """目录行不算证据（盲测五批实证「目录行当知产/签署证据」）：命中所在行
    是「标题……页码」形态时该 occurrence 跳过（continue 不 break，同
    pattern 后续正文命中照常取证）；只剩目录行命中时等同未命中。"""
    from app.services import checklist as cl

    cfg = {
        "items": [{"id": "x", "segment": "A", "name": "样例交付条款",
                   "rules": {"pass": [{"pattern": "交付"}]}}],
        "scorecard": {"segments": [{"key": "A", "items": ["x"]}]},
    }
    # 目录行 + 正文都有命中：证据坐标必须落在正文（先跳目录行，continue 后
    # 取正文首处；40 窗摘句跨行包含目录文本属正常，钉坐标不钉窗文本）
    both = "第五条 样例交付……4\n货物交付后由订购方验收。\n"
    out = cl.run_checklist(both, "procurement", configuration=cfg)
    item = out["items"][0]
    assert item["status"] == "通过"
    body_start = both.index("货物交付")
    assert item["evidence_start"] >= body_start, "证据坐标必须落在正文命中处，不得指向目录行"
    # 只有目录行：等同未命中 → 未找到（旧行为会把目录行当证据判通过）
    toc_only = "第五条 样例交付……4\n第六条 验收标准……5\n"
    out2 = cl.run_checklist(toc_only, "procurement", configuration=cfg)
    assert out2["items"][0]["status"] == "未找到"


def test_existence_fallback_skips_toc_lines():
    """审计 P2-1 回归：全文只有目录条目（「第九条 违约责任……6」）时兜底不得
    以目录行为证据升「需关注」——目录-only 应保持「未找到」（P0-3 病灶不得
    在兜底路径复活）。"""
    text = (
        "订购目录\n"
        "第九条 违约责任……6\n"
        "第十条 解除与终止……7\n"
        "第十一条 签署与印章……8\n"
    )
    out = run_checklist(text, "procurement")
    by = {it["id"]: it for it in out["items"]}
    for iid in ("breach", "termination", "signature"):
        assert by[iid]["status"] == "未找到", f"{iid} 不得以目录行为兜底证据升档"
        assert "……" not in (by[iid]["quote"] or ""), f"{iid} 引句不得指向目录行"


def test_signature_fallback_covers_tabular_seal_block():
    """C4 复判缺口（考卷承揽签署✗）：签署栏表格化措辞「（章）/住所/法定代表人/
    授权代表」不在旧词表 → 承揽签署治愈率 75% 差最后一口。扩词表后全表格块
    （无任何签字/盖章字样）也升需关注交人工复核。"""
    text = "订购书。总价人民币十万元。\n买受人：（章）\t委托代理人：\n出卖人：（章）\t住所：某某市。\n法定代表人：张三。"
    sig = next(i for i in run_checklist(text, "procurement")["items"] if i["id"] == "signature")
    assert sig["status"] == "需关注", "表格化签署栏不得再判未找到（老钱处置①）"
