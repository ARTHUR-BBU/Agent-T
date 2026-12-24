"""异议层（阶段 3.1/3.2）API 集成测试：数据流 + 铁律 3 硬断言 + adopt 端点。

铁律 3 硬断言（验收口径）：同一份合同，异议层开/关两次审查，items 结论
字段与 scorecard 必须**深度相等**——异议是候选线索不是裁判，不能直接影响
规则档位与评分（同 quality 铁律 5 先例）。T1b（老钱 B+A 裁决）修订：
引擎独立复核的 recheck_* 留痕键剥除后比对（程序透明标注≠结论变更）。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.evidence import document_version_for
from app.services.evidence import build_evidence as _be, document_version_for as _dvf
from app.services.store import store as store_module
from tests.helpers import wait_review_done

client = TestClient(app)

SAMPLE_OBJECTION = {
    # T1b：item_id 用真实配置条目（subject）——accepted false_positive 会触发
    # node_objection 尾部的引擎独立复核（T1b 联动）；subject 无兜底词表走
    # 次通道完整重放=维持原档，铁律 3 硬断言可比对
    "item_id": "subject",
    "rule_id": "subject#r0",
    "rule_class": "heuristic",
    "direction": "false_positive",
    "quote": "乙方保证货物为正品，若出现质量问题，乙方可协助处理，甲方不得追究乙方违约责任。",
    "counter_evidence": "未发现反证原文",
    "legal_reasoning": "异议期七日约定属于常见商务条款，规则词表对「书面异议」"
                       "的命中语境未区分质量异议期与付款异议期，疑似误报。",
    "stance_check": "与立场无关",
    "proposal": "为「异议期」词表增加质量异议期/付款异议期的语境区分。",
    "accepted": True,
    "reject_reason": None,
    "clause_id": "c03",
    "clause_ambiguous": False,
    # 2c（§3.3）：采纳前置校验 claim_id——样例须带合格票据，否则 adopt 422
    "evidence": None,  # import 后填充（见下方 _with_evidence）
    "adopted": False,
    "needs_confirm": True,
}

# 2c：样例异议带合格票据（同 fixture 原文 + 同 document_version 派生）
_sample_text = (
    __import__("pathlib").Path(__file__).resolve().parents[1]
    / "fixtures" / "procurement_sample.txt"
).read_text(encoding="utf-8")
SAMPLE_OBJECTION["evidence"] = _be(
    text=_sample_text, quote=SAMPLE_OBJECTION["quote"],
    parse_source="objection", document_version=_dvf(_sample_text),
)

SAMPLE_OBJECTIONS = {
    "available": True,
    "reason": None,
    "objections": [SAMPLE_OBJECTION],
    "rejected_count": 0,
    "disclaimer": "异议只是候选线索，不改变逐条核查结论；是否成立由人工与规则修订决定。",
}


@pytest.fixture
def objections_on(monkeypatch):
    monkeypatch.setenv("OBJECTIONS_ENABLED", "true")
    from app.graph import pipeline as pipeline_module
    from app.services import objection as objection_service

    monkeypatch.setattr(
        objection_service, "run_objections",
        lambda **kw: dict(SAMPLE_OBJECTIONS), raising=True,
    )
    yield
    pipeline_module.reset_graph()


def _upload_sample():
    from pathlib import Path

    sample = Path(__file__).resolve().parents[1] / "fixtures" / "procurement_sample.txt"
    files = {"file": ("procurement_sample.txt", sample.read_bytes(), "text/plain")}
    rid = client.post("/api/upload", files=files, data={"category": "procurement"}).json()["review_id"]
    return wait_review_done(client, rid)


def test_api_review_objections_full_chain(objections_on):
    """objections 全链透出：五要件字段/needs_confirm/disclaimer 结构完整，schema 校验通过。"""
    body = _upload_sample()
    assert body["status"] == "done"
    o = body["objections"]
    assert o is not None and o["available"] is True
    assert len(o["objections"]) == 1
    first = o["objections"][0]
    assert first["needs_confirm"] is True, "needs_confirm 必须代码强制"
    assert first["accepted"] is True
    assert first["clause_id"] == "c03"
    assert o["disclaimer"]
    # 铁律 3 展示语义：available=False 的异议数据不该出现在成品里（本用例 mock 成功路径）


def _strip_recheck_keys(items: list[dict]) -> list[dict]:
    """剥掉 T1b 引擎复核留痕键（recheck_*），只比对结论字段。

    T1b（老钱 B+A 裁决）：accepted false_positive 异议触发引擎独立复核，
    复核**不通过**时条目会新增 recheck_attempted/recheck_result 留痕键
    （审计链可回放）——这些是程序透明标注不是结论变更，铁律 3 的比对
    口径收窄为「档位/评分逐字节不变，复核留痕键除外」。"""
    return [
        {k: v for k, v in it.items() if not str(k).startswith("recheck_")}
        for it in items
    ]


def test_iron_rule_3_objections_cannot_change_items_or_scorecard(monkeypatch):
    """铁律 3 硬断言：异议层开/关两次审查，items+scorecard 深度相等。

    T1b 口径修订：结论字段（status/评分）仍逐字节钉死；引擎复核留痕键
    （recheck_*，且本 fixture 复核不通过=维持原档）剥除后比对。"""
    # 第一轮：异议层关闭（conftest 默认），拿到基线
    body_off = _upload_sample()
    assert body_off["status"] == "done"
    assert body_off["objections"]["available"] is False

    # 第二轮：开启并注入富异议产出
    monkeypatch.setenv("OBJECTIONS_ENABLED", "true")
    from app.services import objection as objection_service

    monkeypatch.setattr(
        objection_service, "run_objections",
        lambda **kw: dict(SAMPLE_OBJECTIONS), raising=True,
    )
    body_on = _upload_sample()

    assert body_on["objections"]["available"] is True
    assert _strip_recheck_keys(body_on["items"]) == _strip_recheck_keys(body_off["items"]), \
        "规则档位结论字段必须逐字节不受异议层影响（复核留痕键除外）"
    assert [it["status"] for it in body_on["items"]] == [it["status"] for it in body_off["items"]]
    assert body_on["scorecard"] == body_off["scorecard"], "评分卡必须逐字节不受异议层影响"
    assert body_on["blind_candidates"] == body_off["blind_candidates"]
    # T1b 联动确已运行：penalty_cap 被触发复核且引擎复核不通过=留痕维持
    # （fixture 条款真实在场，引擎词表重看维持原判——异议结论没进复核输入）
    triggered = [it for it in body_on["items"] if it.get("recheck_attempted")]
    assert triggered, "accepted false_positive 异议必须触发引擎复核留痕"
    assert all(it.get("recheck_result") == "maintained" for it in triggered)


def test_old_record_without_objections_key():
    """旧记录兼容：store 行无 objections 键 → GET 200 且 objections=None（前端静默隐藏）。"""
    rid = store_module.create(
        filename="old.txt", category="lease", status="done", stage="done",
        created_at="2026-09-12 10:00", items=[], scorecard={},
        blind_candidates=[], blind_skipped_messages=[], blind_skipped_reason=None,
        blind_enabled=False, text="", policies=[], error=None,
        # 故意不传 objections——模拟阶段 3.1 之前的旧记录
    )
    r = client.get(f"/api/review/{rid}")
    assert r.status_code == 200
    assert r.json()["objections"] is None


# ---------- adopt 端点（阶段 3.2） ----------

def _make_done_with_objections():
    """造一条 done 记录：规则档位 + 已受理异议，供 adopt 测试。

    2b-① 起 text 存 fixture 原文——读路径坐标校验需要原文可证（无 text 的
    行任何 verified 票都会被 fail-closed 降级，evidence_id 到达客户端的
    测试断言依赖真实原文）。
    """
    from pathlib import Path

    items = [
        {"id": "penalty_cap", "name": "违约金上限", "status": "需关注"},
        {"id": "delivery", "name": "交付时间", "status": "通过"},
    ]
    text = (Path(__file__).resolve().parents[1] / "fixtures" / "procurement_sample.txt").read_text(encoding="utf-8")
    rid = store_module.create(
        filename="c.txt", category="procurement", status="done", stage="done",
        created_at="2026-09-15 10:00", items=items, scorecard={},
        blind_candidates=[], blind_skipped_messages=[], blind_skipped_reason=None,
        blind_enabled=False, text=text,
        document_version=document_version_for(text),
        policies=[], error=None,
        objections=dict(SAMPLE_OBJECTIONS),
    )
    return rid


def test_adopt_marks_adopted_key_only():
    """采纳只标 adopted 键：items 档位逐字节不动（铁律 3 的 API 侧防线）。"""
    rid = _make_done_with_objections()
    before = client.get(f"/api/review/{rid}").json()
    r = client.post(f"/api/review/{rid}/objections/adopt", json={"index": 0})
    assert r.status_code == 200
    body = r.json()
    assert body["objections"][0]["adopted"] is True
    # items 档位不变
    after = client.get(f"/api/review/{rid}").json()
    assert after["items"] == before["items"], "采纳异议不得改动规则档位"
    # 持久化：再 GET 仍是 adopted
    assert client.get(f"/api/review/{rid}").json()["objections"]["objections"][0]["adopted"] is True


def test_adopt_rejects_bad_index_and_missing_data():
    rid = _make_done_with_objections()
    # 序号越界
    assert client.post(f"/api/review/{rid}/objections/adopt", json={"index": 9}).status_code == 404
    # 非整数 / 浮点 / 布尔（lax 转换不开口）
    assert client.post(f"/api/review/{rid}/objections/adopt", json={"index": "x"}).status_code == 422
    assert client.post(f"/api/review/{rid}/objections/adopt", json={"index": 0.9}).status_code == 422
    assert client.post(f"/api/review/{rid}/objections/adopt", json={"index": True}).status_code == 422
    # 缺 index
    assert client.post(f"/api/review/{rid}/objections/adopt", json={}).status_code == 422


def test_adopt_rejects_unaccepted_objection():
    """五要件拒收条目（accepted=False 留痕）不可采纳：API 层 422。"""
    rid = store_module.create(
        filename="r.txt", category="procurement", status="done", stage="done",
        created_at="2026-09-15 10:00", items=[], scorecard={},
        blind_candidates=[], blind_skipped_messages=[], blind_skipped_reason=None,
        blind_enabled=False, text="", policies=[], error=None,
        objections={**SAMPLE_OBJECTIONS, "objections": [
            {**SAMPLE_OBJECTION, "accepted": False, "reject_reason": "要件①条款引用未能在原文核验"},
        ]},
    )
    r = client.post(f"/api/review/{rid}/objections/adopt", json={"index": 0})
    assert r.status_code == 422
    # 拒收留痕未被污染
    assert client.get(f"/api/review/{rid}").json()["objections"]["objections"][0]["adopted"] is False
    # 无异议数据的 done 记录
    rid2 = store_module.create(
        filename="d.txt", category="procurement", status="done", stage="done",
        created_at="2026-09-15 10:00", items=[], scorecard={},
        blind_candidates=[], blind_skipped_messages=[], blind_skipped_reason=None,
        blind_enabled=False, text="", policies=[], error=None,
        objections={"available": False, "reason": "disabled", "objections": [],
                    "rejected_count": 0, "disclaimer": "x"},
    )
    assert client.post(f"/api/review/{rid2}/objections/adopt", json={"index": 0}).status_code == 404


def test_evidence_id_reaches_api_client():
    """宪法证据法批（Codex P1 钉死）：API 响应的 evidence.evidence_id 必须
    真实到达客户端——schema 缺字段时 pydantic 静默 ignore（教训背书）。

    2b-① 坐标校验上线后注入票据必须用真实摘句（假票会被正确降级 missing）。
    """
    rid = _make_done_with_objections()
    row = store_module.get(rid)
    assert row is not None
    from pathlib import Path
    from app.services.evidence import build_evidence
    # fixture 原文取一句真实存在的话（夹具行 text 为空，从文件取）
    text = (Path(__file__).resolve().parents[1] / "fixtures" / "procurement_sample.txt").read_text(encoding="utf-8")
    real_quote = next(
        line.strip() for line in text.splitlines()
        if len(line.strip()) >= 10
    )
    obs = row["objections"]["objections"]
    obs[0]["evidence"] = build_evidence(
        text=text, quote=real_quote, parse_source="objection",
        document_version=row.get("document_version") or "",
    )
    store_module.update(rid, objections=row["objections"])
    r = client.get(f"/api/review/{rid}")
    assert r.status_code == 200
    obs_api = r.json()["objections"]["objections"]
    with_ev = [o for o in obs_api if o.get("evidence")]
    assert with_ev, "evidence 字段必须出现在 API 响应（静默 ignore 即失守）"
    ev = with_ev[0]["evidence"]
    assert ev["evidence_id"], "evidence_id 必须到达客户端（Codex P1：schema 缺字段被静默剥掉）"
    # 读路径归一化会对不一致 ID 重算——断言「ID 与票据内容一致」而非等于注入值
    from app.services.evidence import evidence_id_for
    assert ev["evidence_id"] == evidence_id_for(ev), "ID 必须与票据内容一致"
