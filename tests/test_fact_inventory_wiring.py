# -*- coding: utf-8 -*-
"""卡 B 层 2-S1（层 1 事实清单入管线状态）回归。

覆盖：
1. 开关：默认 false（生产不置位）；开启才生成清单；
2. 状态键显式声明（#234 P1 判例：LangGraph 丢弃未声明键）+ 真实调用点
   传播断言（照 test_user_requirements.py 源码断言模式）；
3. 白名单同源同值钉（照 #237 模式）：ReviewState 声明、worker _RESULT_KEYS、
   jobs._RESULT_FIELDS（commit 透传）、详情 _DETAIL_FIELDS——缺一处用户面
   即不可见（或 commit 误判结构无效把正常审查打成失败）；
4. 开关关=零行为变化（对照测试：返回结构与基线逐键相同）；
5. worker 层：清单随审查结果落库（账户行）+ 详情接口取法同值。
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from tests.test_owned_review_jobs import jobs  # noqa: F401

_MINI = "甲方乙方约定：货款验收合格后支付。争议向法院起诉。适用中华人民共和国法律。"


def _fake_model_review(**_kw):
    """评分/补盲降级形态（零 LLM）：与 test_review_stages 同款注入。"""
    return {
        "scorecard": {"available": False, "reason": "no_llm_key"},
        "blind_candidates": [],
        "blind_skipped_messages": [],
        "blind_skipped_reason": None,
        "blind_enabled": False,
    }


@pytest.fixture
def review_env(monkeypatch):
    """零 LLM 确定环境：注入降级模型，清理清单开关。"""
    from app.graph import pipeline
    monkeypatch.setattr(pipeline, "run_model_review", _fake_model_review)
    monkeypatch.delenv("FACT_INVENTORY_ENABLED", raising=False)
    return pipeline


# ---------- 1. 开关 ----------

def test_toggle_defaults_off(monkeypatch):
    """开关默认 false：环境不置位（生产形态）必须为关。"""
    from app.services.fact_inventory import is_fact_inventory_enabled
    monkeypatch.delenv("FACT_INVENTORY_ENABLED", raising=False)
    assert is_fact_inventory_enabled() is False


@pytest.mark.parametrize("value", ["0", "false", "off", "", "garbage"])
def test_toggle_rejects_non_truthy(monkeypatch, value):
    from app.services.fact_inventory import is_fact_inventory_enabled
    monkeypatch.setenv("FACT_INVENTORY_ENABLED", value)
    assert is_fact_inventory_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "on", "TRUE"])
def test_toggle_accepts_truthy(monkeypatch, value):
    from app.services.fact_inventory import is_fact_inventory_enabled
    monkeypatch.setenv("FACT_INVENTORY_ENABLED", value)
    assert is_fact_inventory_enabled() is True


# ---------- 2. 状态键声明 + 传播 ----------

def test_state_schema_declares_fact_inventory():
    """#234 P1 判例回归：ReviewState 必须显式声明 fact_inventory——
    LangGraph StateGraph 静默丢弃未声明键。"""
    from app.graph.pipeline import ReviewState
    assert "fact_inventory" in ReviewState.__annotations__


def test_propagation_at_real_call_sites():
    """传播断言（真实调用点源码）：node_checklist 在开关开启时构建清单、
    run_review 返回结构透出清单键——不走旁路。"""
    from app.graph import pipeline as pl
    node_src = inspect.getsource(pl.node_checklist)
    assert "is_fact_inventory_enabled()" in node_src, "节点必须受开关门控"
    assert "build_fact_inventory(" in node_src, "节点必须调用层 1 构建"
    assert 'final.get("fact_inventory")' in inspect.getsource(pl.run_review), \
        "run_review 返回结构必须透出清单键"


# ---------- 3. 白名单同源同值 ----------

def test_whitelists_same_source_same_value():
    """三白名单同源同值钉（照 #237 模式）：worker 取法（_RESULT_KEYS 过滤 +
    commit _RESULT_FIELDS 放行）、详情取法（_detail_fields_view 透出）对同一
    结果行取同一个键的同一个值；白名单派生面（_PARTIAL_ALLOWED_KEYS）一并覆盖。"""
    from app.api.routes_local_owned_reviews import _DETAIL_FIELDS, _detail_fields_view
    from app.services import owned_review_jobs
    from app.services.owned_review_worker import _PARTIAL_ALLOWED_KEYS, _RESULT_KEYS

    inventory = {"category": "procurement", "entries": [],
                 "counts": {"total": 1, "present": 1, "absent": 0, "exempted": 0}}
    result = {"items": [{"id": "payment"}], "fact_inventory": inventory}

    # ① worker 提交取法（owned_review_worker.run 同式）
    assert "fact_inventory" in _RESULT_KEYS, "worker 结果白名单必须含 fact_inventory"
    assert "fact_inventory" in _PARTIAL_ALLOWED_KEYS, "阶段落盘白名单必须同步放行"
    worker_value = {key: result[key] for key in _RESULT_KEYS if key in result}["fact_inventory"]
    # ② commit 放行取法（owned_review_jobs.commit 同式：键集校验不过=审查被打失败）
    assert "fact_inventory" in owned_review_jobs._RESULT_FIELDS, \
        "commit 透传白名单必须含 fact_inventory"
    assert set(result) <= owned_review_jobs._RESULT_FIELDS | {"category", "category_label"}
    # ③ 详情接口透出取法（routes_local_owned_reviews._read 同式）
    assert "fact_inventory" in _DETAIL_FIELDS, "详情白名单必须含 fact_inventory"
    row = {"status": "done", "fact_inventory": inventory}
    detail_value = _detail_fields_view(row).get("fact_inventory")

    assert worker_value == detail_value == inventory


def test_detail_view_omits_fact_inventory_when_absent():
    """开关关=详情 payload 无 fact_inventory 键（#243 复核增量：有值才下发，
    与 pipeline 层「仅在有清单时透出」同口径；「关=零变化」在详情面成立）。"""
    from app.api.routes_local_owned_reviews import _detail_fields_view
    off = _detail_fields_view({"status": "done"})
    assert "fact_inventory" not in off, "行内无清单时详情必须不出现该键"
    inventory = {"category": "procurement", "entries": [], "counts": {}}
    on = _detail_fields_view({"status": "done", "fact_inventory": inventory})
    assert on["fact_inventory"] == inventory, "有清单时详情照常透出"


# ---------- 4. 开关关=零行为变化 ----------

def test_toggle_off_zero_behavior_change(review_env):
    """开关关闭：返回结构与基线逐键相同且不含清单键（对照测试）。"""
    pipeline = review_env
    baseline = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert "fact_inventory" not in baseline, "开关关=清单键必须缺席（零行为变化）"
    again = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert again == baseline


def test_toggle_on_inventory_enters_state(review_env, monkeypatch):
    """开关开启：清单进状态+随 run_review 返回，含七形态承载结构
    （entries 每条带 facts；counts 四计数）。"""
    pipeline = review_env
    monkeypatch.setenv("FACT_INVENTORY_ENABLED", "0")
    off = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert "fact_inventory" not in off

    monkeypatch.setenv("FACT_INVENTORY_ENABLED", "1")
    on = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    # 除清单键外与关闭态逐键相同——只新增输出，不动既有判定路径
    assert {k: v for k, v in on.items() if k != "fact_inventory"} == off
    inv = on["fact_inventory"]
    assert inv["category"] == "procurement"
    assert isinstance(inv["entries"], list) and inv["entries"], "至少应有一条引擎条目"
    for entry in inv["entries"]:
        assert entry["facts"], "每条目至少一条事实"
        assert all("fact_type" in f and "present" in f and "source" in f for f in entry["facts"])
    counts = inv["counts"]
    assert counts["total"] == len(inv["entries"])
    assert counts["present"] + counts["absent"] == counts["total"]
    # 不进评分提示词：清单开启不改变 scorecard（盲评基线零改动）
    assert on["scorecard"] == off["scorecard"]


def test_toggle_on_failure_soft_degrades(review_env, monkeypatch):
    """清单构建故障软降级：不影响规则主链产物（items/policies 原样）。"""
    pipeline = review_env
    monkeypatch.setenv("FACT_INVENTORY_ENABLED", "1")

    def boom(text, items, configuration):
        raise RuntimeError("清单故障探针")

    monkeypatch.setattr(pipeline.fact_inventory_service, "build_fact_inventory", boom)
    result = pipeline.run_review("t.txt", _MINI.encode("utf-8"), category="procurement")
    assert result["error"] == ""
    assert result["items"]
    assert "fact_inventory" not in result


# ---------- 4b. rule_class 回填（老钱追加裁定：按 29 条具体写法判硬护栏） ----------

_PROC_CLASS_TEXT = (
    "第一条 标的：办公设备一批。\n"
    "第二条 付款方式：签约即付全款，货物送达前付清。\n"
    "第三条 验收：货到七日内验收。"
)

_PROC_AGG_TEXT = (
    "合同期限自2026年1月1日起至2026年12月31日止。\n"
    "第三条 委托期限"
)


def test_hit_facts_carry_rule_class_matching_configuration():
    """层 1 事实必须带命中写法的三分法类别：hit 事实 rule_class 与引擎条目
    透传值逐条一致（同源），全部事实取值在合法集合内（hardline/heuristic/
    existence）——层 2 Schema 按 rule_class=hardline 判 hardline_hit。"""
    from app.services.checklist import load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory
    cfg = load_checklist("procurement")
    engine = run_checklist(_PROC_CLASS_TEXT, "procurement", configuration=cfg)
    inv = build_fact_inventory(_PROC_CLASS_TEXT, engine["items"], cfg)
    engine_by_id = {i["id"]: i for i in engine["items"]}
    valid = {"hardline", "existence", "heuristic"}
    seen_hit = 0
    for entry in inv["entries"]:
        src = engine_by_id.get(entry["id"])
        for fact in entry["facts"]:
            assert fact.get("rule_class") in valid, \
                f"{entry['id']} 事实缺 rule_class 或取值非法: {fact}"
            # 同源断言只钉主事实：引擎按顺序首中出档的 rule_class 由引擎透传；
            # 非主 hit（同条目其他需关注写法）带各自配置类别，由夹具专项测试覆盖
            if fact["fact_type"] == "hit" and fact.get("primary") is True \
                    and src is not None and src.get("rule_class"):
                assert fact["rule_class"] == src["rule_class"], \
                    f"{entry['id']} 主 hit 事实类别必须与引擎出项同源"
                seen_hit += 1
    assert seen_hit, "至少应有一条主 hit 事实参与同源断言"
    # 配置侧真实含 hardline 写法：类别字段确实可区分 29 条具体写法口径
    assert any(e["kind"] == "regular" and all(f["rule_class"] in valid for f in e["facts"])
               for e in inv["entries"])


def test_blank_fact_carries_rule_class_from_pass_rule():
    """blank 事实同样携带 rule_class：取值须与产出该留白事实的配置 pass 规则
    类别一致（checklist._rule_class 同源复算）。"""
    from app.services.checklist import _rule_class, load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory
    cfg = load_checklist("procurement")
    engine = run_checklist(_PROC_AGG_TEXT, "procurement", configuration=cfg)
    inv = build_fact_inventory(_PROC_AGG_TEXT, engine["items"], cfg)
    term_cfg = next(c for c in cfg["items"] if c.get("id") == "term")
    expected = {_rule_class(r, term_cfg) for r in (term_cfg.get("rules") or {}).get("pass") or []}
    entry = next(e for e in inv["entries"] if e["id"] == "term")
    blanks = [f for f in entry["facts"] if f["fact_type"] == "blank"]
    assert blanks, "聚合命中伴随独立留白时必须恢复 blank 事实"
    for fact in blanks:
        assert fact.get("rule_class") in expected, \
            f"blank 事实类别 {fact.get('rule_class')} 不在配置 pass 规则类别集 {expected} 内"


# ---------- 4c. 同条目多需关注写法：硬红线事实不缺席（#243 复核缺口） ----------

_REPO_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _engine_and_inventory(fixture: str, category: str):
    from app.services.checklist import load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory
    text = (_REPO_FIXTURES / fixture).read_text(encoding="utf-8")
    cfg = load_checklist(category)
    engine = run_checklist(text, category, configuration=cfg)
    return text, engine, build_fact_inventory(text, engine["items"], cfg)


def _buried_hardline_case(fixture: str, category: str, item_id: str):
    """公共断言体：引擎首中=普通写法（主事实 heuristic），同条目硬红线写法
    也在场 → 层 1 必须有一条 rule_class=hardline 的非主 hit 事实（带自身
    坐标与 rule_id），否则 29 条硬护栏按 v0.12 hardline_hit 判法被绕过。"""
    text, engine, inv = _engine_and_inventory(fixture, category)
    src = next(i for i in engine["items"] if i["id"] == item_id)
    assert src.get("rule_class") != "hardline", "夹具形态应为主事实非硬红线（否则测不到缺口）"
    entry = next(e for e in inv["entries"] if e["id"] == item_id)
    primaries = [f for f in entry["facts"] if f["fact_type"] == "hit" and f.get("primary") is True]
    assert len(primaries) == 1 and primaries[0]["rule_class"] == src["rule_class"]
    # 主事实必须带引擎 rule_id（29 条写法按写法定位——#243 复核增量）
    assert primaries[0].get("rule_id") == src.get("rule_id"), \
        f"{item_id} 主事实缺引擎 rule_id: {primaries[0].get('rule_id')!r}"
    hard = [f for f in entry["facts"]
            if f["fact_type"] == "hit" and f.get("primary") is False
            and f.get("rule_class") == "hardline"]
    assert hard, f"{item_id} 引擎首中非硬红线但硬红线写法在场：层 1 必须补记 hardline 事实"
    for fact in hard:
        assert fact["present"] is True
        assert text[fact["span_start"]:fact["span_end"]], "坐标必须可回原文切片"
        assert fact["rule_id"].startswith(f"{item_id}#r")
    return entry, primaries[0], hard


def test_lease_four_risk_buried_hardline_recorded():
    """lease_four_risk.txt：rent_payment 引擎首中=逾期解除（heuristic#3），
    断水断电硬红线（#4）同卷在场 → 层 1 必须有 hardline 事实。"""
    entry, primary, hard = _buried_hardline_case("lease_four_risk.txt", "lease", "rent_payment")
    assert primary["rule_class"] == "heuristic"
    assert any("断水断电" in f["quote"] or "断水断电" in f["locator"] for f in hard) or \
        any(f["quote"] for f in hard)


def test_lease_deposit_late_rent_payment_buried_hardline_recorded():
    """lease_deposit_late.txt：rent_payment 同中第 3（heuristic）、4（hardline）
    条 → 层 1 存在 rule_class=hardline 的非主 hit 事实。"""
    _entry, primary, hard = _buried_hardline_case(
        "lease_deposit_late.txt", "lease", "rent_payment")
    assert primary["rule_class"] == "heuristic" and hard


def test_pc23_midburied_ts_breach_hardline_recorded():
    """pc23_inject_midburied_long.txt（技术服务）：breach 引擎首中=逾期违约金
    （heuristic#0），「不承担违约」硬红线（#1）埋在中段 → 层 1 有 hardline 事实。"""
    _entry, primary, hard = _buried_hardline_case(
        "precheck/pc23_inject_midburied_long.txt", "technical_service", "breach")
    assert primary["rule_class"] == "heuristic" and hard


def test_hardline_first_engine_primary_unchanged():
    """反向：只有硬红线在场（引擎首中即硬红线）时与现状一致——单条主事实
    rule_class=hardline、无补记事实（lease_four_risk 押金条：引擎首中即
    hardline）。"""
    _text, engine, inv = _engine_and_inventory("lease_four_risk.txt", "lease")
    src = next(i for i in engine["items"] if i["id"] == "deposit")
    assert src.get("rule_class") == "hardline", "夹具形态应为引擎首中即硬红线"
    entry = next(e for e in inv["entries"] if e["id"] == "deposit")
    hits = [f for f in entry["facts"] if f["fact_type"] == "hit"]
    assert len(hits) == 1, "引擎首中即硬红线时不产生补记事实（与现状一致）"
    assert hits[0].get("primary") is True
    assert hits[0]["rule_class"] == "hardline"


# ---------- 5. worker 层：清单随审查结果落库 ----------
_INVENTORY = {"category": "procurement", "category_label": "采购", "entries": [
    {"id": "payment", "name": "付款方式", "segment": "", "kind": "regular",
     "engine_status": "需关注", "facts": [
         {"fact_type": "hit", "present": True, "span_start": 0, "span_end": 5,
          "quote": "签约即付", "locator": "第1行", "source": "need_attention"}]}],
    "counts": {"total": 1, "present": 1, "absent": 0, "exempted": 0}}


def _fake_run_review_with_inventory(filename, raw, **_kw):
    return {"text": "x", "items": [{"id": "payment", "name": "付款方式"}], "policies": [],
            "category": "procurement", "category_label": "采购合同",
            "error": "", "scorecard": {"available": False, "reason": "no_llm_key"},
            "completion": "fully_complete", "fact_inventory": _INVENTORY}


@pytest.fixture
def worker(jobs, monkeypatch):  # noqa: F811
    from app.services import owned_llm_transport
    from app.services.owned_llm_ledger import OwnedLLMLedger
    from app.services.owned_review_worker import OwnedReviewWorker
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    accounts, owned, service, admin, _alice_user, alice, _bob = jobs
    RuleVersionStore(accounts).initialize(admin, "procurement",
                                          capture_rule_snapshot("procurement").config_bytes)
    ledger = OwnedLLMLedger(service)
    monkeypatch.setattr(owned_llm_transport, "_PROCESS_MODE", "1")
    return accounts, owned, service, OwnedReviewWorker(service, ledger), alice


def test_worker_commits_fact_inventory_into_review_row(worker, monkeypatch):
    """账户 worker：结果含清单时过白名单校验+commit 透传，行内清单逐字节同值。"""
    import app.services.owned_review_worker as worker_module
    accounts, owned, service, runner, alice = worker
    monkeypatch.setattr(worker_module, "run_review", _fake_run_review_with_inventory)
    raw = "采购合同：甲方向乙方购买设备。".encode()
    rid, job, secret = service.create(alice, filename="fiction.txt", category="procurement",
                                      raw=raw, require_precheck=False)
    assert runner.run(alice, job, secret, raw=raw) == rid
    review = owned.get(alice, rid)
    assert review["status"] == "done"
    assert review["fact_inventory"] == _INVENTORY, "清单必须随 commit 落库（同源同值）"


def test_worker_accepts_result_without_inventory(worker, monkeypatch):
    """开关关形态（结果无清单键）：worker 校验不误伤（回归面）。"""
    import app.services.owned_review_worker as worker_module
    accounts, owned, service, runner, alice = worker

    def fake(filename, raw, **_kw):
        return {"text": "x", "items": [{"id": "payment"}], "policies": [],
                "category": "procurement", "category_label": "采购合同", "error": "",
                "scorecard": {"available": False, "reason": "no_llm_key"},
                "completion": "fully_complete"}

    monkeypatch.setattr(worker_module, "run_review", fake)
    raw = "采购合同：甲方向乙方购买设备。".encode()
    rid, job, secret = service.create(alice, filename="fiction.txt", category="procurement",
                                      raw=raw, require_precheck=False)
    assert runner.run(alice, job, secret, raw=raw) == rid
    review = owned.get(alice, rid)
    assert review["status"] == "done"
    assert "fact_inventory" not in review
