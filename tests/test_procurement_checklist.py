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
    assert len(result["items"]) >= 12 if candidate_check() else len(result["items"]) == 12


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
