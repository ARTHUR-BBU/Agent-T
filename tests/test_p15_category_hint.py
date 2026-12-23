"""P1-5 品类存疑警示行：预审 suspect/summary 透传 quality/objection 提示词。

覆盖测试线规格 TC1-TC6（.scratch-laneC/_p15_prep/test_cases.md）：
- TC1 suspect=true+summary 非空 → 两层提示词均含锚词「品类存疑」+摘要串
- TC2 suspect=false / hint=None → 锚词全量缺席
- TC3 suspect=true+summary 空 → 降级警示行（无空括号对/占位符残留）
- TC4 pipeline state 透传（run_review → node_quality/node_objection）
- TC5a/5b/5c 三条调用方路径接线（账户非确认流/账户确认流/共享路）
- TC6 PROMPT_VERSION 自动派生钉（source_version 随源码 bump）

锚词/摘要串均为造出来的明显假串（「样例品类存疑摘要」），禁真实规则名。
"""
from __future__ import annotations

import hashlib
import json
import time
from threading import Event

import pytest

from app.prompts import objection as objection_prompts
from app.prompts import quality as quality_prompts
from app.prompts.versioning import source_version
from app.services import owned_llm_transport
from app.services import objection as objection_service
from app.services import quality as quality_module
from app.services import quality as quality_service
from app.services.account_store import AccountStore
from app.services.owned_llm_ledger import OwnedLLMLedger
from app.services.owned_review_worker import OwnedReviewWorker
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_versions import RuleVersionStore
from tests.test_objection import _CONTRACT, _ITEMS
from tests.test_owned_review_jobs import jobs  # noqa: F401
from tests.test_quality import CONTRACT, _chat_returning, _good_obs, _long_text, _obs_payload

_ANCHOR = "品类存疑"
_FAKE_SUMMARY = "样例品类存疑摘要"
_HINT_FULL = {"suspect": True, "summary": _FAKE_SUMMARY}
_HINT_EMPTY = {"suspect": True, "summary": ""}


# ---------- TC1：suspect=true + summary 非空 ----------

def test_tc1_quality_short_contract_prompt_has_hint(monkeypatch):
    monkeypatch.setenv("QUALITY_ENABLED", "true")
    seen: list[tuple[str, str]] = []
    chat = _chat_returning(_obs_payload([_good_obs()]), seen=seen)
    out = quality_service.run_quality(
        text=CONTRACT, items=[], chat_fn=chat, precheck_hint=_HINT_FULL)
    assert out["available"] is True
    assert seen, "短合同必须发起调用"
    for system, _user in seen:
        assert _ANCHOR in system and _FAKE_SUMMARY in system, "整文档轮警示行缺席"


def test_tc1_quality_segmented_prompts_have_hint(monkeypatch):
    monkeypatch.setenv("QUALITY_ENABLED", "true")
    systems: list[str] = []

    def chat(system: str, user: str) -> str:
        systems.append(system)
        if "一致性轮" in user:
            return _obs_payload([
                _good_obs(dimension="consistency", title="第二条第（一）款与付款条款矛盾",
                          quote="任何修改须经书面协商一致后生效。",
                          comment="口头修改效力与书面要求冲突，建议统一为书面形式。"),
            ])
        return _obs_payload([
            _good_obs(quote="双方确认本条款为格式条款，双方均已知悉并同意其全部内容，任何修改须经书面协商一致后生效。"),
        ])

    out = quality_service.run_quality(
        text=_long_text(), items=[], chat_fn=chat, precheck_hint=_HINT_FULL)
    assert out["available"] is True
    assert len(systems) >= 3, "分段轮（map+一致性）必须多段调用"
    for system in systems:
        assert _ANCHOR in system and _FAKE_SUMMARY in system, "分段轮警示行缺席"


def test_tc1_objection_prompt_has_hint(monkeypatch):
    monkeypatch.setenv("OBJECTIONS_ENABLED", "true")
    systems: list[str] = []

    def chat(system: str, user: str) -> str:
        systems.append(system)
        return json.dumps({"objections": []}, ensure_ascii=False)

    out = objection_service.run_objections(
        text=_CONTRACT, items=_ITEMS, chat_fn=chat, precheck_hint=_HINT_FULL)
    assert out["reason"] is None or out.get("available") is not False
    assert len(systems) == 1
    assert _ANCHOR in systems[0] and _FAKE_SUMMARY in systems[0]


# ---------- TC2：suspect=false / hint=None → 无警示行 ----------

def test_tc2_quality_no_hint_when_not_suspect(monkeypatch):
    monkeypatch.setenv("QUALITY_ENABLED", "true")
    for hint in ({"suspect": False, "summary": _FAKE_SUMMARY}, None):
        seen: list[tuple[str, str]] = []
        chat = _chat_returning(_obs_payload([_good_obs()]), seen=seen)
        quality_service.run_quality(text=CONTRACT, items=[], chat_fn=chat, precheck_hint=hint)
        for system, user in seen:
            assert _ANCHOR not in system and _ANCHOR not in user, f"hint={hint!r} 不应注入警示行"
            assert _FAKE_SUMMARY not in system


def test_tc2_objection_no_hint_when_none(monkeypatch):
    monkeypatch.setenv("OBJECTIONS_ENABLED", "true")
    systems: list[str] = []

    def chat(system: str, user: str) -> str:
        systems.append(system)
        return json.dumps({"objections": []}, ensure_ascii=False)

    objection_service.run_objections(text=_CONTRACT, items=_ITEMS, chat_fn=chat, precheck_hint=None)
    assert _ANCHOR not in systems[0] and _FAKE_SUMMARY not in systems[0]


# ---------- TC3：suspect=true + summary 空 → 降级警示行 ----------

def test_tc3_quality_empty_summary_fallback(monkeypatch):
    monkeypatch.setenv("QUALITY_ENABLED", "true")
    seen: list[tuple[str, str]] = []
    chat = _chat_returning(_obs_payload([_good_obs()]), seen=seen)
    quality_service.run_quality(text=CONTRACT, items=[], chat_fn=chat, precheck_hint=_HINT_EMPTY)
    for system, _user in seen:
        assert _ANCHOR in system, "降级警示行缺席"
        assert "（ ）" not in system and "（）" not in system, "空 summary 拼出空括号对"
        assert "{summary}" not in system, "占位符残留"


def test_tc3_objection_empty_summary_fallback():
    prompt = objection_prompts.build_system_prompt("neutral", precheck_hint=_HINT_EMPTY)
    assert _ANCHOR in prompt
    assert "（）" not in prompt and "{summary}" not in prompt


def test_tc3_quality_prompt_builder_variants_direct():
    full = quality_prompts.build_system_prompt(
        [], category="procurement", precheck_hint=_HINT_FULL)
    empty = quality_prompts.build_system_prompt(
        [], category="procurement", precheck_hint=_HINT_EMPTY)
    plain = quality_prompts.build_system_prompt([], category="procurement")
    assert _ANCHOR in full and _FAKE_SUMMARY in full
    assert _ANCHOR in empty and _FAKE_SUMMARY not in empty
    assert _ANCHOR not in plain


# ---------- TC4：pipeline state 透传 ----------

def test_tc4_pipeline_passes_hint_to_both_nodes(monkeypatch):
    from app.graph.pipeline import run_review
    import app.services.objection as objection_module

    captured_q: list[dict] = []
    captured_o: list[dict] = []

    def fake_quality(**kwargs):
        captured_q.append(kwargs)
        return quality_service.outcome_unavailable("error")

    def fake_objection(**kwargs):
        captured_o.append(kwargs)
        return objection_service.outcome_unavailable("error")

    monkeypatch.setattr(quality_module, "run_quality", fake_quality)
    monkeypatch.setattr(objection_module, "run_objections", fake_objection)

    run_review("样例品类存疑卷.txt", b"raw", category="procurement",
               parsed_text=CONTRACT, precheck_hint=_HINT_FULL)
    assert captured_q and captured_o
    assert captured_q[0].get("precheck_hint") == _HINT_FULL
    assert captured_o[0].get("precheck_hint") == _HINT_FULL

    # 对照组：不传 hint → 两节点收到 None（state.get 默认口径统一）
    captured_q.clear()
    captured_o.clear()
    run_review("样例品类存疑卷.txt", b"raw", category="procurement", parsed_text=CONTRACT)
    assert captured_q[0].get("precheck_hint") is None
    assert captured_o[0].get("precheck_hint") is None


# ---------- TC5：三条调用方路径 ----------

@pytest.fixture
def worker_env(jobs, monkeypatch):  # noqa: F811
    accounts, owned, service, admin, alice_user, alice, _bob = jobs
    RuleVersionStore(accounts).initialize(admin, "procurement",
                                          capture_rule_snapshot("procurement").config_bytes)
    ledger = OwnedLLMLedger(service)
    monkeypatch.setattr(owned_llm_transport, "_PROCESS_MODE", "1")
    runner = OwnedReviewWorker(service, ledger)
    return accounts, owned, service, runner, admin, alice_user, alice


def _seed_precheck_result(accounts: AccountStore, job_id: str, *, suspect: int,
                          summary: str, category: str, digest: str) -> None:
    """种一条 state='ready' 的预审结果行（模拟确认后的消费现场）。"""
    from app.services.owned_review_precheck import _CLAIM_SCHEMA, _RESULT_SCHEMA
    with accounts._connect() as conn:
        conn.execute(_CLAIM_SCHEMA)
        conn.execute(_RESULT_SCHEMA)
    with accounts._connect() as conn:
        actual = [[r["category"], r["version_id"], r["generation"], r["sha256"]]
                  for r in conn.execute(
                      "SELECT a.category,a.version_id,a.generation,v.sha256 "
                      "FROM rule_active_versions a JOIN rule_versions v "
                      "ON v.id=a.version_id AND v.category=a.category ORDER BY a.category")]
        conn.execute(
            "INSERT INTO owned_review_precheck_claims (job_id, created_at) VALUES (?,?)",
            (job_id, time.time()))
        conn.execute(
            "INSERT INTO owned_review_precheck_results (job_id,state,original_category,"
            "original_stance,choices_json,versions_json,input_sha256,input_kind,"
            "summary,suspect,performed,precheck_performed,precheck_skip_reason,"
            "suggestion_performed,required_confirmation,selected_category,selected_stance,"
            "budget_limit,budget_remaining,created_at) VALUES ("
            "?, 'ready',?, 'neutral','[]',?,?, 'file',"
            "?, ?, 1, 1, NULL, 0, 0, ?, 'neutral', NULL, NULL, ?)",
            (job_id, category, json.dumps(actual), digest, summary, suspect,
             category, time.time()))


def test_tc5a_worker_non_confirm_flow_hint_none(worker_env, monkeypatch):
    import app.services.owned_review_worker as worker_module
    accounts, _owned, service, runner, _admin, _alice_user, alice = worker_env
    raw = "采购合同：甲方向乙方购买设备。".encode()
    rid, job, secret = service.create(alice, filename="样例品类存疑卷.txt",
                                      category="procurement", raw=raw, require_precheck=False)
    captured: dict = {}

    def fake_run_review(*args, **kwargs):
        captured.update(kwargs)
        return {"category": "procurement", "items": [], "error": ""}

    monkeypatch.setattr(worker_module, "run_review", fake_run_review)
    assert runner.run(alice, job, secret, raw=raw) == rid
    assert "precheck_hint" in captured
    assert captured["precheck_hint"] is None, "非确认流（无预审结果）不得注入警示"


def test_tc5b_worker_confirm_flow_hint_carried(worker_env, monkeypatch):
    import app.services.owned_review_worker as worker_module
    accounts, owned, service, runner, _admin, _alice_user, alice = worker_env
    raw = "租赁合同：甲方将房屋出租给乙方使用。".encode()
    digest = hashlib.sha256(raw).hexdigest()
    rid, job, secret = service.create(alice, filename="样例品类存疑卷.txt",
                                      category="procurement", raw=raw, require_precheck=True)
    _seed_precheck_result(accounts, job, suspect=1, summary=_FAKE_SUMMARY,
                          category="procurement", digest=digest)
    captured: dict = {}

    def fake_run_review(*args, **kwargs):
        captured.update(kwargs)
        return {"category": "procurement", "items": [], "error": ""}

    monkeypatch.setattr(worker_module, "run_review", fake_run_review)
    assert runner.run(alice, job, secret, raw=raw) == rid
    assert captured.get("precheck_hint") == _HINT_FULL, "确认流 suspect/summary 必须透传"
    review = owned.get(alice, rid)
    assert review["precheck"]["suspect"] is True and review["precheck"]["summary"] == _FAKE_SUMMARY


def test_tc5c_routes_worker_passes_hint(monkeypatch):
    import app.api.routes as routes_module
    captured: dict = {}
    entered = Event()

    def fake_run_review(*args, **kwargs):
        captured.update(kwargs)
        entered.set()
        return {"error": "测试短路"}

    monkeypatch.setattr(routes_module, "run_review", fake_run_review)
    routes_module._review_slots.acquire()  # 所有权转移给 worker finally
    try:
        rid = routes_module._start_review(
            filename="样例品类存疑卷.txt", raw="合同".encode(), category="procurement",
            stance="neutral", budget=None,
            precheck_record={"performed": True, "suspect": True, "summary": _FAKE_SUMMARY},
            parsed_text=CONTRACT, trace_id=None,
            rule_snapshot=capture_rule_snapshot("procurement"),
        )
        assert entered.wait(10)
        assert captured.get("precheck_hint") == _HINT_FULL, "共享路 precheck_record 必须透传"
        # 等线程收尾（status→error）再放行：槽位已由 worker finally 归还
        for _ in range(100):
            row = routes_module.store.get(rid)
            if row and row.get("status") == "error":
                break
            time.sleep(0.05)
        assert routes_module.store.get(rid)["status"] == "error"
    finally:
        pass  # 槽位由 worker finally 释放，测试不得重复归还


def test_tc5c_routes_worker_no_hint_without_suspect(monkeypatch):
    import app.api.routes as routes_module
    captured: dict = {}
    entered = Event()

    def fake_run_review(*args, **kwargs):
        captured.update(kwargs)
        entered.set()
        return {"error": "测试短路"}

    monkeypatch.setattr(routes_module, "run_review", fake_run_review)
    routes_module._review_slots.acquire()
    try:
        rid = routes_module._start_review(
            filename="正常卷.txt", raw="合同".encode(), category="procurement",
            stance="neutral", budget=None,
            precheck_record={"performed": True, "suspect": False, "summary": _FAKE_SUMMARY},
            parsed_text=CONTRACT, trace_id=None,
            rule_snapshot=capture_rule_snapshot("procurement"),
        )
        assert entered.wait(10)
        assert captured.get("precheck_hint") is None, "非 suspect 不得注入警示"
        for _ in range(100):
            row = routes_module.store.get(rid)
            if row and row.get("status") == "error":
                break
            time.sleep(0.05)
    finally:
        pass


# ---------- TC6：PROMPT_VERSION 自动派生 ----------

def test_tc6_prompt_versions_derived_from_source():
    # source_version 派生自 build_system_prompt 源码：警示行改动必须自动 bump
    assert quality_prompts.PROMPT_VERSION == source_version(quality_prompts.build_system_prompt)
    from app.prompts.objection import DIRECTION_LINES
    assert objection_prompts.PROMPT_VERSION == source_version(
        objection_prompts.build_system_prompt, DIRECTION_LINES)
    # 两版警示行同锚词（断言契约）
    q = quality_prompts.build_system_prompt([], category="procurement", precheck_hint=_HINT_FULL)
    o = objection_prompts.build_system_prompt("neutral", precheck_hint=_HINT_FULL)
    assert _ANCHOR in q and _ANCHOR in o
