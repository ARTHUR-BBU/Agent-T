# -*- coding: utf-8 -*-
"""Owned 账户模式问答存储/授权服务——合成双账户全路径测试（阶段 0 · 四审修订）。

被测对象：``app/services/owned_ask_service.OwnedAskService``（无路由、
无真实外发——responder 由测试注入**合成桩**，回答一律带「合成应答桩」
标记；responder 为任意 callable、可联网与否由注入方负责，本套测试不断
言「技术禁网」，只断言库内无账本/任务行与调用计数）。

覆盖（boss 指令 + 四审 P1 逐项）：
- 状态契约：completed 仅在 T2 实际写入并提交成功时出现；行删除/TTL/
  资格漂移/会话失效/turn 消失 → unresolved（不谎报成功）；
- 同库事务 session/owner/TTL：失效会话 unauthorized、TTL 过期
  not_found、管理员对他人行读写 not_found（不泄露存在性）；
- item 资格门（与共享口径一致）：未知条目/AI 发现撤回/「未找到」负类目
  （signature：即使有草稿也拒）/一般类目有草稿放行（breach，含
  skip_status_gate/remediation_draft 进上下文）/观点条目（finding_key
  经服务同款派生函数取得——disputed → not_found，未争议 → 放行）；
- **资格漂移 fail-closed**：T1 基于最新数据/statuses 全量重走（statuses
  注入漂移 → conflict、responder 不调用、turn 不落档）；**T2 写事务内
  资格重验 + claim_hash/所有权比对**——生成期间 statuses 变 disputed →
  unresolved、turn 不写答案、保守清扫后如实 failed；
- **注册表纪律（四审 P1①）**：T1 前登记、entry 含本次 op；整个在途段
  try/finally 只释放本次 op 持有的登记（成功/失败/重放/异常全出口零
  泄漏——重放路径回归验证）；清扫以 turn.claim_op 精确比对（防旧 claim
  被新登记误判存活）；跨进程保守：他实例 processing 原样保留、同编号
  再到达诚实阻断；本实例死操作清扫如实 failed；
- failed 轮复活重试：**同事务清除旧 answer/error 并刷新所有权/资格
  绑定**（四审 P1②）；
- responder 结果白名单：字符串键值对、键数/键长/单值/总长有界、非字符
  串值丢弃、error ≤500；无效/空/超长 answer → 固定文案失败（内部异常
  细节不泄漏）；超长问题直接拒绝（不截断）；
- 对话上限 50（零费用）与双账户隔离；撤权在途 → unresolved → 清扫如实
  failed（不伪造完成）。

CSRF/HTTP 归未来路由；本服务不声称技术禁网。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any

import pytest

from app.services import llm_ask
from app.services.account_store import AccountStore
from app.services.ai_findings import review_findings
from app.services.evidence import derive_claims_view
from app.services.owned_ask_service import (_ANSWER_VALUE_LIMIT,
                                            OwnedAskError, OwnedAskService)
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_TEXT = "甲方应在验收合格后十日内支付合同总价款。卖方送货上门。"
_SYNTHETIC_NOTE = "合成应答桩（stub，非模型）"
_MARK_DA = "E2E-哨兵-丁A-付款条款独有标记"


def _done_fields(filename: str) -> dict:
    return {
        "filename": filename, "category": "procurement",
        "category_label": "采购合同", "status": "done", "stance": "neutral",
        "text": _TEXT, "text_preview": _TEXT[:500],
        "document_version": "dv-ask-0001",
        "items": [
            {"id": "payment", "name": "付款条件", "status": "需关注",
             "note": _MARK_DA, "quote": "十日内支付合同总价款",
             "clause_ids": ["c1"], "primary_clause_id": "c1"},
            # breach ∈ llm_remediate._GENERAL_IDS（一般类目）：有草稿可追问
            {"id": "breach", "name": "违约责任", "status": "未找到",
             "note": "", "quote": ""},
            # signature ∈ llm_remediate._NEGATIVE_IDS（负类目）：即使有草稿也拒
            {"id": "signature", "name": "签署与盖章", "status": "未找到",
             "note": "", "quote": ""},
            {"id": "ai_withdrawn", "name": "AI 发现（已撤回）", "status": "通过",
             "tag_source": "ai_finding", "note": "", "quote": ""},
            # 普通条目（无 tag_source）：与共享 ask 资格门一致——仅 需关注 可问
            {"id": "passed_item", "name": "已通过条目", "status": "通过",
             "note": "", "quote": ""},
            {"id": "na_item", "name": "不适用条目", "status": "本类不适用",
             "note": "", "quote": ""},
        ],
        "remediations": {
            "breach": {"mode": "draft", "draft": {"clause_draft": "合成示范"}},
            "signature": {"mode": "draft", "draft": {"clause_draft": "不应生效"}},
        },
        "quality": {"observations": [
            # impact 维度 = fact_type False = 观点条目（review_findings 派生）
            {"dimension": "impact", "title": "押金退还条件空悬",
             "comment": "退还触发条件不明确，请先核对。", "quote": "验收合格后",
             "evidence": None}]},
        "objections": {"objections": []}, "verify": {"questions": []},
        "scorecard": {"available": False, "reason": "未生成", "disclaimer": "",
                      "caps_applied": []},
        "policies": [], "facts": [], "completion": {"completed": True},
    }


def _synthetic_responder(calls: list) -> Any:
    """合成应答桩：回答符合 ``llm_ask.OUTPUT_FIELDS`` 真实契约并显式
    标注「合成应答桩（stub，非模型）」；记录上下文。"""

    def responder(context):
        calls.append(context)
        return {"ok": True,
                "answer": {"风险等级": "中",
                           "这条在查啥": context.item.get("name") or "",
                           "原文在哪": "十日内支付合同总价款",
                           "问题是啥": _SYNTHETIC_NOTE,
                           "建议怎么改": "合成应答桩不产出改写稿",
                           "改写稿": "",
                           "还想问": "付款期限如何约定？"},
                "raw_text": _SYNTHETIC_NOTE,
                "quote_verified": False, "error": None}

    return responder


def _blocking_responder(calls: list, entered: threading.Event,
                        release: threading.Event):
    """合成阻塞桩：进入即发信号、等待放行（回答符合 OUTPUT_FIELDS 契约）。"""

    def responder(context):
        calls.append(context)
        entered.set()
        release.wait(timeout=10)
        return {"ok": True, "answer": {"问题是啥": _SYNTHETIC_NOTE},
                "raw_text": _SYNTHETIC_NOTE, "quote_verified": False,
                "error": None}

    return responder


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """每测独立合成库：bootstrap 管理员 + alice(user) + bob(admin) +
    dana(user)；alice 拥有 done/processing/error 三种行。"""
    monkeypatch.setenv("STORE_DB_PATH", str(tmp_path / "shared-unused.sqlite"))
    account_db = tmp_path / "account.sqlite"
    accounts = AccountStore(account_db)
    admin = accounts.bootstrap_admin("admin-user", "系统管理员",
                                     "bootstrap-admin-pass")
    admin_token = accounts.login("admin-user", "bootstrap-admin-pass")
    alice = create_active_account(accounts, admin_token, "alice", "甲用户",
                                  "alice-owner-pass-123", "user")
    create_active_account(accounts, admin_token, "bobsys", "乙管理员",
                          "bob-admin-pass-456", "admin")
    dana = create_active_account(accounts, admin_token, "dana", "丁用户",
                                 "dana-owner-pass-000", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(account_db)))
    alice_token = accounts.login("alice", "alice-owner-pass-123")
    bob_token = accounts.login("bobsys", "bob-admin-pass-456")
    dana_token = accounts.login("dana", "dana-owner-pass-000")
    alice_done = owned.create(alice_token, **_done_fields("采购合同-样例.docx"))
    alice_processing = owned.create(
        alice_token, **{**_done_fields("处理中.docx"), "status": "processing"})
    alice_error = owned.create(
        alice_token, **{"filename": "失败.docx", "status": "error",
                        "error": "审查任务未完成"})
    dana_done = owned.create(dana_token, **_done_fields("丁的合同.docx"))
    return {"accounts": accounts, "owned": owned, "admin_id": admin["id"],
            "alice_id": alice["id"], "dana_id": dana["id"],
            "alice_token": alice_token, "bob_token": bob_token,
            "dana_token": dana_token, "alice_done": alice_done,
            "alice_processing": alice_processing, "alice_error": alice_error,
            "dana_done": dana_done, "account_db": account_db}


def _service(env) -> OwnedAskService:
    return OwnedAskService(env["owned"])


def _expect_error(code: str, fn):
    with pytest.raises(OwnedAskError) as exc_info:
        fn()
    assert exc_info.value.code == code, (
        f"期待 {code}，实际 {exc_info.value.code}：{exc_info.value}")
    return exc_info.value


# ---------- 基本完成 + 状态契约 + responder 契约 ----------

def test_begin_ask_completes_and_archives_turn(env):
    svc = _service(env)
    calls: list = []
    result = svc.begin_ask(env["alice_token"], env["alice_done"],
                           item_id="payment", question="付款时间有什么风险？",
                           request_id="req-0001",
                           responder=_synthetic_responder(calls))
    assert result["status"] == "completed", "T2 实际写入并提交成功才返回 completed"
    assert result["deduped"] is False and result["turn_no"] == 1
    assert result["answer"]["问题是啥"] == _SYNTHETIC_NOTE
    assert result["error"] is None, "成功路径 error 必须为空"
    assert len(calls) == 1
    ctx = calls[0]
    assert ctx.review_id == env["alice_done"]
    assert ctx.question == "付款时间有什么风险？"
    assert ctx.item["id"] == "payment"
    assert ctx.contract_text == _TEXT
    assert ctx.category == "procurement" and ctx.stance == "neutral"
    assert ctx.skip_status_gate is False and ctx.remediation_draft == {}
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    assert len(conversation) == 1
    assert conversation[0]["state"] == "success"
    assert conversation[0]["answer"]["问题是啥"] == _SYNTHETIC_NOTE
    # 所有权/资格版本标记（审计可追踪）
    assert conversation[0]["claim_instance"] == svc.instance_id
    assert isinstance(conversation[0].get("claim_op"), str) and conversation[0]["claim_op"]
    assert str(conversation[0].get("claim_hash", "")).startswith("qh-")


def test_remediate_context_flags_and_draft(env):
    """一般类目「未找到」（有补写草稿）：上下文带 skip_status_gate 与草稿。"""
    svc = _service(env)
    calls: list = []
    result = svc.begin_ask(env["alice_token"], env["alice_done"],
                           item_id="breach", question="违约条款怎么理解？",
                           request_id="breach0",
                           responder=_synthetic_responder(calls))
    assert result["status"] == "completed"
    assert calls[0].skip_status_gate is True
    assert calls[0].remediation_draft == {"clause_draft": "合成示范"}
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    assert next(t for t in conversation
                if t["request_id"] == "breach0").get("source") == "remediate"


def test_turn_history_feeds_next_context(env):
    svc = _service(env)
    calls: list = []
    svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                  question="第一问", request_id="r1",
                  responder=_synthetic_responder(calls))
    svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                  question="第二问", request_id="r2",
                  responder=_synthetic_responder(calls))
    assert calls[1].history and calls[1].history[0]["question"] == "第一问"


# ---------- 幂等 / 冲突 / 并发（注册表先于 T1，窗口消除） ----------

def test_success_replay_does_not_recall_and_registry_released(env):
    """成功重放：responder 不二次调用；**注册表必须已释放**——否则同编号
    后续重放会被「正在处理中」永久拒绝（四审 P1① 泄漏回归验证）。"""
    svc = _service(env)
    calls: list = []
    svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                  question="同一问", request_id="r1",
                  responder=_synthetic_responder(calls))
    for _ in range(2):
        replay = svc.begin_ask(env["alice_token"], env["alice_done"],
                               item_id="payment", question="同一问",
                               request_id="r1",
                               responder=_synthetic_responder(calls))
        assert replay["status"] == "replayed" and replay["deduped"] is True
        assert replay["answer"]["问题是啥"] == _SYNTHETIC_NOTE
    assert len(calls) == 1, "成功重放不得二次调用 responder（不自动重放外发）"
    assert (env["alice_done"], "r1") not in svc._inflight, "注册表必须零泄漏"


def test_conflicting_question_same_request_id_rejected(env):
    svc = _service(env)
    calls: list = []
    svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                  question="第一问", request_id="r1",
                  responder=_synthetic_responder(calls))
    _expect_error("conflict", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="换个问法", request_id="r1",
        responder=_synthetic_responder(calls)))


def test_concurrent_same_request_id_honestly_blocked(env):
    """并发重复编号（T1 前登记）：第二个到达诚实拒绝——不自动重试、不
    二次调用 responder。"""
    svc = _service(env)
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    results: dict = {}

    def run_first():
        results["first"] = svc.begin_ask(
            env["alice_token"], env["alice_done"], item_id="payment",
            question="并发问", request_id="rc1", responder=blocking)

    thread = threading.Thread(target=run_first)
    thread.start()
    assert entered.wait(timeout=10), "responder 未进入"
    _expect_error("conflict", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="并发问", request_id="rc1",
        responder=_synthetic_responder(calls)))
    release.set()
    thread.join(timeout=10)
    assert results["first"]["status"] == "completed"
    assert len(calls) == 1, "并发重复编号不得二次调用 responder"


def test_failed_turn_retry_revives_clears_stale_and_rebinds(env):
    """失败统一安全文案（responder 的 error 原文可能含密钥/内部堆栈——
    一律不落档，统一「处理失败，请重试」）；失败轮复活：**同事务清除旧
    answer/error 并刷新所有权/上下文绑定**（四审 P1②）。"""
    svc = _service(env)

    def broken(context):
        # 故意携带疑似密钥/堆栈的原文——统一文案下必须零落档
        return {"ok": False,
                "error": "sk-liveSECRETKEY Traceback (most recent call last)"}

    first = svc.begin_ask(env["alice_token"], env["alice_done"],
                          item_id="payment", question="会失败的一问",
                          request_id="rf1", responder=broken)
    assert first["status"] == "failed"
    assert first["error"] == "处理失败，请重试", "失败必须统一安全文案"
    assert first["raw_text"] is None
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    archived = json.dumps(conversation[0], ensure_ascii=False, default=str)
    assert "sk-liveSECRETKEY" not in archived, "疑似密钥原文不得落档"
    assert "Traceback" not in archived, "堆栈原文不得落档"
    assert conversation[0]["error"] == "处理失败，请重试"
    calls: list = []
    retry = svc.begin_ask(env["alice_token"], env["alice_done"],
                          item_id="payment", question="会失败的一问",
                          request_id="rf1", responder=_synthetic_responder(calls))
    assert retry["status"] == "completed" and retry["turn_no"] == 1
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    turn = conversation[0]
    assert turn["state"] == "success"
    assert turn["error"] is None, "旧失败文案必须随复活清除（四审 P1②）"
    assert turn["answer"]["问题是啥"] == _SYNTHETIC_NOTE
    assert turn["claim_op"] and turn["claim_instance"] == svc.instance_id
    assert svc._inflight == {}, "重试完成出口必须释放本次登记"


def test_retry_chain_fail_retry_then_replay(env):
    """全链（复测 -x 阻断的回归）：失败 → 复活重试成功 → 重放——每个
    出口都释放登记；reponder 调用计数 1+1+0（重放不二次调用）。"""
    svc = _service(env)
    calls: list = []

    def broken(context):
        calls.append(context)
        return {"ok": False}

    svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                  question="全链问", request_id="chain1", responder=broken)
    assert svc._inflight == {}, "失败出口必须释放登记（不留长期 processing 阻断）"
    retry = svc.begin_ask(env["alice_token"], env["alice_done"],
                          item_id="payment", question="全链问",
                          request_id="chain1",
                          responder=_synthetic_responder(calls))
    assert retry["status"] == "completed"
    assert svc._inflight == {}, "重试成功出口必须释放登记"
    replay = svc.begin_ask(env["alice_token"], env["alice_done"],
                           item_id="payment", question="全链问",
                           request_id="chain1",
                           responder=_synthetic_responder(calls))
    assert replay["status"] == "replayed" and replay["deduped"] is True
    assert replay["answer"]["问题是啥"] == _SYNTHETIC_NOTE
    assert len(calls) == 2 and svc._inflight == {}


def test_baseexception_midflight_cleanup_and_honest_sweep(env):
    """responder 抛 BaseException（如 KeyboardInterrupt）：异常向上传播
    不被吞掉；finally 清理注册表；turn 保守清扫如实 failed（不伪造完成、
    不留错误状态）。"""
    calls: list = []

    def interrupting(context):
        calls.append(context)
        raise KeyboardInterrupt("用户中断")

    svc = _service(env)
    with pytest.raises(KeyboardInterrupt):
        svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                      question="中断问", request_id="kb1",
                      responder=interrupting)
    assert svc._inflight == {}, "BaseException 出口必须释放登记"
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    turn = next(t for t in conversation if t["request_id"] == "kb1")
    assert turn["state"] == "failed"
    assert turn["error"] == "上次追问未完成，请重试"
    assert turn.get("answer") is None


# ---------- answer 白名单 / 超长问题 ----------

def test_answer_output_fields_contract(env):
    """responder 结果必须符合 ``llm_ask.OUTPUT_FIELDS`` 真实契约：未知
    字段整体拒绝（不静默投影）；非字符串值拒绝；全空拒绝、**任一契约
    字段非空即兼容**（延续共享 ``_parse_structured`` 语义，不擅自更严）；
    单值/总长超限拒绝（**不截断、不静默篡改法律建议**）；失败统一安全
    文案且原文不落档；契约形状完整的回答逐字段保真落档。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]

    def unknown_field(context):
        return {"ok": True, "answer": {"问题是啥": "内容", "自定义字段": "x"}}

    unknown = svc.begin_ask(token, done, item_id="payment", question="未知字段问",
                            request_id="ct1", responder=unknown_field)
    assert unknown["status"] == "failed", "契约外字段必须整体拒绝"
    assert unknown["error"] == "处理失败，请重试" and unknown["answer"] is None

    def all_empty(context):
        return {"ok": True, "answer": {field: "" for field in llm_ask.OUTPUT_FIELDS}}

    empty = svc.begin_ask(token, done, item_id="payment", question="全空问",
                          request_id="ct2", responder=all_empty)
    assert empty["status"] == "failed" and empty["answer"] is None

    def only_suggestion(context):
        # 共享 _parse_structured 允许「问题是啥」为空而其他字段有内容：
        # 延续原产品语义——仅「建议怎么改」非空也必须兼容（不擅自更严）
        return {"ok": True, "answer": {"建议怎么改": "仅建议字段有内容也应兼容"}}

    compat = svc.begin_ask(token, done, item_id="payment", question="单字段兼容问",
                           request_id="ct3", responder=only_suggestion)
    assert compat["status"] == "completed", "任一契约字段非空即兼容共享语义"
    assert compat["answer"] == {"建议怎么改": "仅建议字段有内容也应兼容"}, (
        "兼容回答逐字保真（不补写、不篡改）")

    def non_string_value(context):
        return {"ok": True, "answer": {"问题是啥": "x", "风险等级": 3}}

    non_string = svc.begin_ask(token, done, item_id="payment", question="非字符串问",
                               request_id="ct4", responder=non_string_value)
    assert non_string["status"] == "failed" and non_string["answer"] is None

    def oversize_value(context):
        return {"ok": True, "answer": {"问题是啥": "y" * (_ANSWER_VALUE_LIMIT + 1)}}

    oversize = svc.begin_ask(token, done, item_id="payment", question="单值超限问",
                             request_id="ct5", responder=oversize_value)
    assert oversize["status"] == "failed", "单值超限必须拒绝（不得截断）"
    assert oversize["answer"] is None

    def oversize_total(context):
        return {"ok": True, "answer": {
            "问题是啥": "a" * 1500, "建议怎么改": "b" * 1500,
            "原文在哪": "c" * 1500, "这条在查啥": "d" * 1500,
            "还想问": "e" * 1500, "改写稿": "f" * 1500}}   # 9000 > 8000

    total = svc.begin_ask(token, done, item_id="payment", question="总长超限问",
                          request_id="ct6", responder=oversize_total)
    assert total["status"] == "failed", "总长超限必须拒绝（不得截断）"
    assert total["answer"] is None

    def long_error(context):
        return {"ok": False, "error": "e" * 600, "raw_text": "sk-liveSECRETKEY"}

    failed = svc.begin_ask(token, done, item_id="payment", question="错误长度问",
                           request_id="ct7", responder=long_error)
    assert failed["status"] == "failed"
    assert failed["error"] == "处理失败，请重试", "失败必须统一安全文案"
    assert failed["raw_text"] is None, "失败原文（疑似密钥）不得落档"

    def contract_answer(context):
        return {"ok": True,
                "answer": {"风险等级": "高", "这条在查啥": "付款条件",
                           "原文在哪": "十日内支付合同总价款",
                           "问题是啥": _SYNTHETIC_NOTE,
                           "建议怎么改": "建议明确付款期限与逾期责任",
                           "改写稿": "", "还想问": "逾期利息如何约定？"},
                "raw_text": _SYNTHETIC_NOTE, "quote_verified": True}

    good = svc.begin_ask(token, done, item_id="payment", question="契约完整问",
                         request_id="ct8", responder=contract_answer)
    assert good["status"] == "completed"
    assert good["answer"]["问题是啥"] == _SYNTHETIC_NOTE, "契约字段逐字保真（不截断）"
    assert good["answer"]["风险等级"] == "高"
    assert good["answer"]["改写稿"] == ""
    assert good["quote_verified"] is True and good["error"] is None


def test_invalid_or_empty_answer_cannot_succeed(env):
    svc = _service(env)

    def empty_answer(context):
        return {"ok": True, "answer": {}}

    first = svc.begin_ask(env["alice_token"], env["alice_done"],
                          item_id="payment", question="空回答问",
                          request_id="ia1", responder=empty_answer)
    assert first["status"] == "failed"
    assert first["error"] == "处理失败，请重试", "失败必须统一安全文案"
    assert first["answer"] is None

    def none_answer(context):
        return {"ok": True, "answer": None}

    second = svc.begin_ask(env["alice_token"], env["alice_done"],
                           item_id="payment", question="空回答问二",
                           request_id="ia2", responder=none_answer)
    assert second["status"] == "failed"
    assert second["error"] == "处理失败，请重试"
    assert second["answer"] is None


def test_overlong_question_rejected_not_truncated(env):
    svc = _service(env)
    calls: list = []
    limit = llm_ask.MAX_QUESTION_CHARS
    _expect_error("invalid", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="x" * (limit + 1), responder=_synthetic_responder(calls)))
    ok = svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                       question="x" * limit, request_id="qlen",
                       responder=_synthetic_responder(calls))
    assert ok["status"] == "completed"
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    assert len(conversation[0]["question"]) == limit, "边界长度不截断"


# ---------- 上限 / 资格门 / 状态门 ----------

def test_conversation_turn_cap_50(env):
    svc = _service(env)
    calls: list = []
    responder = _synthetic_responder(calls)
    for index in range(50):
        svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                      question=f"第{index}问", request_id=f"c{index}",
                      responder=responder)
    _expect_error("cap", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="第51问", request_id="c50", responder=responder))
    assert len(calls) == 50, "超限请求不得调用 responder（零费用）"


def test_status_and_item_gates(env):
    """资格门（llm_remediate 语义实测口径）：
    - signature ∈ _NEGATIVE_IDS → 即使有草稿也拒（门在草稿检查之前）；
    - breach ∈ _GENERAL_IDS + 有草稿 → 放行；
    - 未知条目 not_found；AI 发现撤回 conflict；processing 行 conflict；
    - error 行（无 items 清单）→ not_found（如实口径）。"""
    svc = _service(env)
    calls: list = []
    responder = _synthetic_responder(calls)
    token, done = env["alice_token"], env["alice_done"]
    _expect_error("not_found", lambda: svc.begin_ask(
        token, done, item_id="不存在", question="q", responder=responder))
    _expect_error("conflict", lambda: svc.begin_ask(
        token, done, item_id="ai_withdrawn", question="q", responder=responder))
    _expect_error("conflict", lambda: svc.begin_ask(
        token, env["alice_processing"], item_id="payment", question="q",
        responder=responder))
    _expect_error("not_found", lambda: svc.begin_ask(
        token, env["alice_error"], item_id="payment", question="q",
        responder=responder))
    # 负类目：即使有补写草稿也拒（权限门在草稿检查之前）
    _expect_error("conflict", lambda: svc.begin_ask(
        token, done, item_id="signature", question="负类目问",
        responder=responder))
    # 普通「通过/本类不适用」：与共享 llm_ask 资格门一致——T1 fail closed
    _expect_error("conflict", lambda: svc.begin_ask(
        token, done, item_id="passed_item", question="已通过也问？",
        responder=responder))
    _expect_error("conflict", lambda: svc.begin_ask(
        token, done, item_id="na_item", question="不适用也问？",
        responder=responder))
    assert calls == [], "资格门拒绝不得调用 responder（零费用）"
    # 一般类目 + 草稿：放行
    ok = svc.begin_ask(token, done, item_id="breach", question="违约条款怎么理解？",
                       request_id="breach1", responder=responder)
    assert ok["status"] == "completed"
    assert len(calls) == 1


def test_opinion_item_gate_by_statuses(env):
    """观点条目（与共享 /ask 口径一致）：finding_key 经**服务同款派生
    函数**（derive_claims_view + review_findings）取得——夹具保证条目
    真实存在；disputed → not_found（未晋级）；未争议 → 放行。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    row = env["owned"].get(token, done)
    assert row is not None
    view, _, _ = derive_claims_view(row)
    findings = (review_findings(view, statuses={}).get("findings") or [])
    opinion = next(f for f in findings if not f.get("fact_type"))
    item_id = "opinion:" + str(opinion["finding_key"])
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, "
            "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY (review_id, finding_key))")
        conn.execute("INSERT OR REPLACE INTO ai_finding_status VALUES (?,?,?,?)",
                     (done, opinion["finding_key"], "disputed", time.time()))
    _expect_error("not_found", lambda: svc.begin_ask(
        token, done, item_id=item_id, question="观点怎么回事？",
        responder=_synthetic_responder([])))
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DELETE FROM ai_finding_status WHERE review_id=?", (done,))
    ok = svc.begin_ask(token, done, item_id=item_id, question="观点怎么回事？",
                       request_id="op1", responder=_synthetic_responder([]))
    assert ok["status"] == "completed"
    conversation = svc.get_conversation(token, done)
    assert next(t for t in conversation
                if t["request_id"] == "op1").get("source") == "opinion"


def test_eligibility_drift_in_t1_fails_closed(env, monkeypatch):
    """三审 P1③：T1 内基于最新 statuses 全量重走资格——预检与 T1 之间
    statuses 漂移（未争议→disputed）→ conflict、responder 不调用、
    turn 不落档（回滚）。"""
    svc = _service(env)
    row = env["owned"].get(env["alice_token"], env["alice_done"])
    assert row is not None
    view, _, _ = derive_claims_view(row)
    opinion = next(f for f in (review_findings(view, statuses={})
                               .get("findings") or []) if not f.get("fact_type"))
    disputed_key = opinion["finding_key"]
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, "
            "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY (review_id, finding_key))")
    state = {"calls": 0}

    def drifting_statuses(self, review_id):
        state["calls"] += 1
        if state["calls"] == 1:
            return {}  # 预检：未争议
        return {disputed_key: "disputed"}  # T1：已漂移为 disputed

    monkeypatch.setattr(OwnedAskService, "_load_statuses", drifting_statuses)
    calls: list = []
    # 漂移为 disputed → 与共享口径一致的受控拒绝（not_found）——fail-closed
    _expect_error("not_found", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="opinion:" + disputed_key,
        question="漂移问", responder=_synthetic_responder(calls)))
    assert calls == [], "资格漂移必须 fail-closed：不得把旧资格内容送 responder"
    assert svc.get_conversation(env["alice_token"], env["alice_done"]) == [], (
        "漂移回滚不得落 turn")


# ---------- 隔离 / 越权 / 失效会话 / TTL ----------

def test_cross_account_and_admin_isolated(env):
    svc = _service(env)
    calls: list = []
    svc.begin_ask(env["alice_token"], env["alice_done"], item_id="payment",
                  question="甲的问题", request_id="iso1",
                  responder=_synthetic_responder(calls))
    _expect_error("not_found", lambda: svc.begin_ask(
        env["bob_token"], env["alice_done"], item_id="payment",
        question="越权问", responder=_synthetic_responder([])))
    _expect_error("not_found", lambda: svc.get_conversation(
        env["bob_token"], env["alice_done"]))
    _expect_error("not_found", lambda: svc.get_conversation(
        env["dana_token"], env["alice_done"]))
    ok = svc.begin_ask(env["dana_token"], env["dana_done"], item_id="payment",
                       question="丁的问题", request_id="iso2",
                       responder=_synthetic_responder(calls))
    assert ok["status"] == "completed"
    dana_turns = svc.get_conversation(env["dana_token"], env["dana_done"])
    assert len(dana_turns) == 1 and dana_turns[0]["question"] == "丁的问题"
    assert all(_MARK_DA not in json.dumps(t, ensure_ascii=False, default=str)
               for t in dana_turns), "他人行内容不得进入本账户对话"


def test_invalid_session_unauthorized(env):
    svc = _service(env)
    _expect_error("unauthorized", lambda: svc.begin_ask(
        "garbage-token-value-not-real", env["alice_done"], item_id="payment",
        question="q", responder=_synthetic_responder([])))
    _expect_error("unauthorized", lambda: svc.get_conversation(
        "garbage-token-value-not-real", env["alice_done"]))


def test_expired_review_not_found(env):
    svc = _service(env)
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE reviews SET created_at=? WHERE id=?",
                     (time.time() - 25 * 3600, env["alice_done"]))
    _expect_error("not_found", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="q", responder=_synthetic_responder([])))


# ---------- 四审 P1①：跨进程保守策略（claim_op 精确比对） ----------

def test_foreign_instance_claim_preserved_and_unknown_blocked(env):
    """其他实例的 processing turn：claim_op 不匹配本实例注册表 → 保守
    保留 processing 原样（不清扫、不置败、不推断进程死亡）；同编号再
    到达诚实阻断（不重复 responder）；原实例（所有权在途）最终正常写回。"""
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc_a = _service(env)
    results: dict = {}

    def run():
        results["r"] = svc_a.begin_ask(env["alice_token"], env["alice_done"],
                                       item_id="payment", question="跨实例问",
                                       request_id="fx1", responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    svc_b = _service(env)
    conversation_b = svc_b.get_conversation(env["alice_token"], env["alice_done"])
    turn_b = next(t for t in conversation_b if t["request_id"] == "fx1")
    assert turn_b["state"] == "processing", "他实例归属必须保守保留 processing"
    assert turn_b["claim_instance"] == svc_a.instance_id
    assert turn_b["claim_op"] == svc_a._inflight[(env["alice_done"], "fx1")]["op"]
    _expect_error("conflict", lambda: svc_b.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="跨实例问", request_id="fx1",
        responder=_synthetic_responder(calls)))
    assert len(calls) == 1, "结果未确定时不得重复调用 responder（禁止自动重试/外发）"
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "completed", "原实例（所有权在途）最终正常写回"


def test_own_instance_dead_op_swept_failed(env):
    """本实例自有、已结束未写回（claim_op 不在注册表）→ 清扫如实置
    failed；迟到 responder 结果不得写回（unresolved，不伪造完成）。"""
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc = _service(env)
    results: dict = {}

    def run():
        results["r"] = svc.begin_ask(env["alice_token"], env["alice_done"],
                                     item_id="payment", question="中止窗口问",
                                     request_id="dead1", responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    # 模拟本实例内操作已结束但未写回（移除本次 op 登记条目 → 清扫依据成立）
    svc._inflight.pop((env["alice_done"], "dead1"), None)
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    turn = next(t for t in conversation if t["request_id"] == "dead1")
    assert turn["state"] == "failed"
    assert turn["error"] == "上次追问未完成，请重试"
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "unresolved", "未实际写入不得谎报成功"
    assert results["r"].get("answer") is None
    conversation = svc.get_conversation(env["alice_token"], env["alice_done"])
    assert next(t for t in conversation
                if t["request_id"] == "dead1")["state"] == "failed"


# ---------- 四审 P1②③：行消失 / T2 资格漂移 → unresolved（不谎报成功） ----------

def test_row_deleted_midflight_returns_unresolved(env):
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc = _service(env)
    results: dict = {}

    def run():
        results["r"] = svc.begin_ask(env["alice_token"], env["alice_done"],
                                     item_id="payment", question="删除窗口问",
                                     request_id="del1", responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("DELETE FROM reviews WHERE id=?", (env["alice_done"],))
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "unresolved", "行已删除：不得谎报成功"
    assert results["r"].get("answer") is None
    _expect_error("not_found", lambda: svc.get_conversation(
        env["alice_token"], env["alice_done"]))


def test_t2_qualification_drift_rejects_success(env):
    """四审 P1③：生成期间（T2 之前）statuses 漂移为 disputed → T2 写事务
    内资格重验失败 → unresolved（旧答案不得提交为成功）；turn 不写答案；
    保守清扫（本实例注册表已释放）后如实 failed。"""
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    row = env["owned"].get(token, done)
    assert row is not None
    view, _, _ = derive_claims_view(row)
    opinion = next(f for f in (review_findings(view, statuses={})
                               .get("findings") or []) if not f.get("fact_type"))
    item_id = "opinion:" + str(opinion["finding_key"])
    results: dict = {}

    def run():
        results["r"] = svc.begin_ask(token, done, item_id=item_id,
                                     question="T2 漂移问", request_id="t2d1",
                                     responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    # 生成期间撤回该观点（statuses 落库 disputed）
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_finding_status (review_id TEXT NOT NULL, "
            "finding_key TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL, "
            "PRIMARY KEY (review_id, finding_key))")
        conn.execute("INSERT OR REPLACE INTO ai_finding_status VALUES (?,?,?,?)",
                     (done, opinion["finding_key"], "disputed", time.time()))
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "unresolved", (
        "T2 资格漂移：旧答案不得提交为成功")
    assert results["r"].get("answer") is None
    # turn 未写答案，保守保留 processing；本实例清扫（注册表已释放）如实置败
    conversation = svc.get_conversation(token, done)
    turn = next(t for t in conversation if t["request_id"] == "t2d1")
    assert turn.get("answer") is None, "漂移答案不得写入对话档案"
    assert turn["state"] == "failed"
    assert turn["error"] == "上次追问未完成，请重试"


# ---------- 撤权在途：unresolved → 清扫如实 failed ----------

def test_revoked_midflight_turn_left_processing_then_swept(env):
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc = _service(env)
    stale_token = env["alice_token"]
    results: dict = {}

    def run():
        results["r"] = svc.begin_ask(stale_token, env["alice_done"],
                                     item_id="payment", question="撤权窗口问",
                                     request_id="rv1", responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    env["accounts"].logout(stale_token)   # 撤权：会话随删除
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "unresolved", "撤权后写回被拒必须如实报告未完成"
    assert results["r"].get("answer") is None
    _expect_error("unauthorized", lambda: svc.get_conversation(
        stale_token, env["alice_done"]))
    new_token = env["accounts"].login("alice", "alice-owner-pass-123")
    conversation = svc.get_conversation(new_token, env["alice_done"])
    turn = next(t for t in conversation if t["request_id"] == "rv1")
    assert turn["state"] == "failed"
    assert turn["error"] == "上次追问未完成，请重试"
    assert turn.get("answer") is None, "撤权在途的答案不得写回（不伪造完成）"


# ---------- 输入校验 ----------

def test_invalid_inputs(env):
    svc = _service(env)
    _expect_error("invalid", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="   ", responder=_synthetic_responder([])))
    _expect_error("invalid", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="q", request_id="x" * 200, responder=_synthetic_responder([])))
    _expect_error("invalid", lambda: svc.begin_ask(
        env["alice_token"], env["alice_done"], item_id="payment",
        question="q", responder=None))  # type: ignore[arg-type]


# ---------- 五审：正文/草稿内容漂移（不改状态）→ unresolved ----------

def _mutate_row_data(env, review_id, change):
    with sqlite3.connect(str(env["account_db"])) as conn:
        row = conn.execute("SELECT data FROM reviews WHERE id=?",
                           (review_id,)).fetchone()
        data = json.loads(row[0])
        change(data)
        conn.execute("UPDATE reviews SET data=? WHERE id=?",
                     (json.dumps(data, ensure_ascii=False), review_id))


def test_contract_text_drift_midflight_unresolved(env):
    """正文漂移（不改状态）：responder 在途期间行内合同正文被改 → T2
    同构造器重建上下文指纹不一致 → unresolved；turn 不写答案，保守清扫
    后如实 failed。"""
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    results: dict = {}

    def run():
        results["r"] = svc.begin_ask(token, done, item_id="payment",
                                     question="正文漂移问", request_id="drift-t",
                                     responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    _mutate_row_data(env, done, lambda d: d.update(text=_TEXT + "附加条款。"))
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "unresolved", "正文漂移：旧答案不得提交为成功"
    assert results["r"].get("answer") is None
    conversation = svc.get_conversation(token, done)
    turn = next(t for t in conversation if t["request_id"] == "drift-t")
    assert turn.get("answer") is None, "漂移答案不得写入对话档案"
    assert turn["state"] == "failed"
    assert turn["error"] == "上次追问未完成，请重试"


def test_draft_content_drift_midflight_unresolved(env):
    """草稿内容漂移（不改状态）：remediated 问在途期间补写草稿内容被改 →
    T2 重建的 remediation_draft 指纹不一致 → unresolved。"""
    calls: list = []
    release = threading.Event()
    entered = threading.Event()
    blocking = _blocking_responder(calls, entered, release)
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    results: dict = {}

    def run():
        results["r"] = svc.begin_ask(token, done, item_id="breach",
                                     question="草稿漂移问", request_id="drift-d",
                                     responder=blocking)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(timeout=10)
    assert calls[0].remediation_draft == {"clause_draft": "合成示范"}

    def flip_draft(data):
        data["remediations"]["breach"]["draft"]["clause_draft"] = "被改动的草稿内容"

    _mutate_row_data(env, done, flip_draft)
    release.set()
    thread.join(timeout=10)
    assert results["r"]["status"] == "unresolved", "草稿内容漂移：旧答案不得提交为成功"
    assert results["r"].get("answer") is None
    conversation = svc.get_conversation(token, done)
    turn = next(t for t in conversation if t["request_id"] == "drift-d")
    assert turn.get("answer") is None
    assert turn["state"] == "failed"


# ---------- 坏结构 fail-closed（数据保全：受控 unavailable，原始数据字节不变） ----------

def _raw_row_data(env, review_id) -> str:
    """直接读库取行 ``data`` 原文（before/after 字节对照基线；不走服务路径）。"""
    with sqlite3.connect(str(env["account_db"])) as conn:
        row = conn.execute("SELECT data FROM reviews WHERE id=?",
                           (review_id,)).fetchone()
    assert row is not None
    return row[0]


def test_corrupt_ask_thread_fail_closed_and_bytes_preserved(env):
    """ask_thread 已存在但类型异常（字符串）：读取与追问一律受控
    unavailable——不静默当空、不覆盖损坏历史/在途 processing；事务回滚
    后原始 data 字段 before/after 字节对照一致；responder 零调用。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    _mutate_row_data(env, done,
                     lambda d: d.update({"ask_thread": "坏数据-不是字典"}))
    before = _raw_row_data(env, done)
    _expect_error("unavailable", lambda: svc.get_conversation(token, done))
    _expect_error("unavailable", lambda: svc.begin_ask(
        token, done, item_id="payment", question="坏结构问",
        responder=_synthetic_responder(calls)))
    assert calls == [], "坏结构 fail-closed：不得把内容送 responder（不自动重试）"
    assert before == _raw_row_data(env, done), "回滚后原始数据必须字节级不变"
    assert svc._inflight == {}, "unavailable 出口必须释放登记"


def test_turns_none_allowed_but_wrong_type_fail_closed(env):
    """turns 明确 None = 允许的空初始化（读取按空、追问照常）；turns
    已存在但非 list（字符串/dict/数字）→ 受控 unavailable + 字节不变 +
    responder 零调用。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    _mutate_row_data(env, done,
                     lambda d: d.update({"ask_thread": {"turns": None}}))
    assert svc.get_conversation(token, done) == [], "turns=None 是允许的空初始化"
    ok = svc.begin_ask(token, done, item_id="payment", question="None 初始化问",
                       request_id="none-ok", responder=_synthetic_responder(calls))
    assert ok["status"] == "completed" and ok["turn_no"] == 1
    calls.clear()   # 正例已消耗一次调用；负例断言「零调用」需先清零
    for index, bad_turns in enumerate(("不是列表", {"误用": "字典"}, 42)):
        _mutate_row_data(env, done,
                         lambda d: d.update({"ask_thread": {"turns": bad_turns}}))
        before = _raw_row_data(env, done)
        _expect_error("unavailable", lambda: svc.get_conversation(token, done))
        _expect_error("unavailable", lambda: svc.begin_ask(
            token, done, item_id="payment", question="坏列表问",
            request_id=f"bad-turns-{index}",
            responder=_synthetic_responder(calls)))
        assert calls == [], f"turns={bad_turns!r} 不得送 responder"
        assert before == _raw_row_data(env, done), (
            f"turns={bad_turns!r}：回滚后字节不变")


def test_garbage_or_unknown_state_turns_fail_closed(env):
    """turns 内非对象项 / 未知状态（含 state 为 None 或键缺失）：读取与
    追问一律受控 unavailable——不静默丢弃、不覆盖；字节对照一致；
    responder 零调用。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    bad_threads = (
        {"turns": ["垃圾字符串", 42, None]},
        {"turns": [{"request_id": "w1", "state": "神秘状态",
                    "question": "q", "item_id": "payment"}]},
        {"turns": [{"request_id": "w2", "state": None}]},   # state 显式 None
        {"turns": [{"request_id": "w3"}]},                  # state 键缺失
    )
    for index, bad_thread in enumerate(bad_threads):
        _mutate_row_data(env, done, lambda d: d.update({"ask_thread": bad_thread}))
        before = _raw_row_data(env, done)
        _expect_error("unavailable", lambda: svc.get_conversation(token, done))
        _expect_error("unavailable", lambda: svc.begin_ask(
            token, done, item_id="payment", question="未知状态问",
            request_id=f"unk-{index}", responder=_synthetic_responder(calls)))
        assert calls == [], f"坏轮 {index} 不得送 responder"
        assert before == _raw_row_data(env, done), (
            f"坏轮 {index}：回滚后字节不变")


def test_corrupt_row_json_and_non_dict_snapshot_map_unavailable(env):
    """行 data 损坏 JSON / 合法 JSON 但非对象：owned.get 异常与非 dict
    快照统一映射固定文案 unavailable（不含敏感内容）；responder 零调用、
    数据不变（不得误判为 failed 后重试）。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE reviews SET data=? WHERE id=?", ("{损坏的JSON", done))
    _expect_error("unavailable", lambda: svc.begin_ask(
        token, done, item_id="payment", question="损坏行问",
        responder=_synthetic_responder(calls)))
    _expect_error("unavailable", lambda: svc.get_conversation(token, done))
    assert calls == [] and svc._inflight == {}
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE reviews SET data=? WHERE id=?", ("[]", done))
    before = _raw_row_data(env, done)
    _expect_error("unavailable", lambda: svc.begin_ask(
        token, done, item_id="payment", question="非对象行问",
        responder=_synthetic_responder(calls)))
    # 合法 JSON 但非对象：T1/读路径一致受控（不得裸抛 AttributeError）
    _expect_error("unavailable", lambda: svc.get_conversation(token, done))
    assert calls == []
    assert before == _raw_row_data(env, done), "非对象快照：数据不变"
    with sqlite3.connect(str(env["account_db"])) as conn:
        conn.execute("UPDATE reviews SET data=? WHERE id=?",
                     ('"合法JSON但为字符串"', done))
    before = _raw_row_data(env, done)
    _expect_error("unavailable", lambda: svc.begin_ask(
        token, done, item_id="payment", question="字符串行问",
        responder=_synthetic_responder(calls)))
    _expect_error("unavailable", lambda: svc.get_conversation(token, done))
    assert calls == []
    assert before == _raw_row_data(env, done), "非对象快照（字符串）：数据不变"


def test_resolve_item_unexpected_error_maps_unavailable(env, monkeypatch):
    """资格派生的非受控异常（观点派生内部错误）→ 统一固定文案
    unavailable（敏感内容不外泄）；responder 零调用、turn 不落档。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []

    def exploding_findings(*args, **kwargs):
        raise RuntimeError("内部派生错误 sk-liveSECRETKEY")

    monkeypatch.setattr("app.services.owned_ask_service.review_findings",
                        exploding_findings)
    with pytest.raises(OwnedAskError) as exc_info:
        svc.begin_ask(token, done, item_id="opinion:whatever-key",
                      question="派生错误问", responder=_synthetic_responder(calls))
    assert exc_info.value.code == "unavailable"
    assert "sk-liveSECRETKEY" not in str(exc_info.value), "敏感内容不得外泄"
    assert calls == [] and svc._inflight == {}
    assert svc.get_conversation(token, done) == [], "异常路径不得落档"


def test_processing_turn_identity_fields_fail_closed(env):
    """processing 轮身份/claim 字段缺失或无效：读取与追问一律受控
    unavailable——缺 claim 无法证明安全时不自动清除/不重试；真实库
    before/after 字节不变；responder 零调用。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    base = {"state": "processing", "question": "在途问", "item_id": "payment",
            "turn_no": 1, "created_at": time.time()}
    bad_turns = (
        {**base},                                                       # request_id 缺失
        {**base, "request_id": ""},                                     # 空 request_id
        {**base, "request_id": None},                                   # request_id None
        {**base, "request_id": "x1", "claim_instance": None,
         "claim_op": "op", "claim_hash": "qh-x"},                       # claim_instance 缺失
        {**base, "request_id": "x2", "claim_instance": "inst",
         "claim_op": "", "claim_hash": "qh-x"},                         # 空 claim_op
        {**base, "request_id": "x3", "claim_instance": "inst"},         # claim_op/hash 缺失
        {**base, "request_id": "x4", "turn_no": 0},                     # turn_no 非正
        {**base, "request_id": "x5", "turn_no": "3"},                   # turn_no 非整数
        {**base, "request_id": "x6", "turn_no": True},                  # bool 冒充整数
        {**base, "request_id": "x7", "item_id": ""},                    # item_id 空
        {**base, "request_id": "x8", "question": None},                 # question 缺失
    )
    for index, bad_turn in enumerate(bad_turns):
        _mutate_row_data(env, done,
                         lambda d: d.update({"ask_thread": {"turns": [bad_turn]}}))
        before = _raw_row_data(env, done)
        _expect_error("unavailable", lambda: svc.get_conversation(token, done))
        _expect_error("unavailable", lambda: svc.begin_ask(
            token, done, item_id="payment", question="身份校验问",
            request_id=f"idv-{index}", responder=_synthetic_responder(calls)))
        assert calls == [], f"坏身份轮 {index} 不得送 responder"
        assert before == _raw_row_data(env, done), f"坏身份轮 {index}：字节不变"


def test_duplicate_request_id_or_turn_no_fail_closed(env):
    """request_id 重复 / turn_no 重复（唯一性破坏）：读取与追问受控
    unavailable——不静默去重、不覆盖；字节不变；responder 零调用。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    turn_a = {"request_id": "dup1", "state": "success", "question": "问A",
              "item_id": "payment", "item_name": "付款条件", "turn_no": 1,
              "answer": {"要点": _SYNTHETIC_NOTE}, "raw_text": None,
              "error": None, "quote_verified": None,
              "created_at": time.time(), "finished_at": time.time()}
    turn_b = {**turn_a, "question": "问B", "turn_no": 2}      # request_id 重复
    turn_c = {**turn_a, "question": "问C", "turn_no": 1}      # turn_no 重复
    for index, bad_pair in enumerate(((turn_a, turn_b), (turn_a, turn_c))):
        _mutate_row_data(env, done,
                         lambda d: d.update({"ask_thread": {"turns": list(bad_pair)}}))
        before = _raw_row_data(env, done)
        _expect_error("unavailable", lambda: svc.get_conversation(token, done))
        _expect_error("unavailable", lambda: svc.begin_ask(
            token, done, item_id="payment", question="重复编号问",
            request_id=f"dup-{index}", responder=_synthetic_responder(calls)))
        assert calls == [], f"重复唯一性用例 {index} 不得送 responder"
        assert before == _raw_row_data(env, done), f"唯一性用例 {index}：字节不变"


def test_legacy_valid_turns_remain_compatible(env):
    """合法旧数据明确兼容：完整字段的成功/失败/他实例在途（含完整
    claim）轮直接注入行内——读取原样返回、他实例在途保守保留不置败、
    新追问照常完成且历史喂给 responder；严格校验不拒绝合法数据。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    legacy = [
        {"request_id": "old-1", "state": "success", "question": "旧成功问",
         "item_id": "payment", "item_name": "付款条件", "turn_no": 1,
         "answer": {"要点": _SYNTHETIC_NOTE}, "raw_text": _SYNTHETIC_NOTE,
         "error": None, "quote_verified": False,
         "created_at": time.time(), "finished_at": time.time()},
        {"request_id": "old-2", "state": "failed", "question": "旧失败问",
         "item_id": "payment", "item_name": "付款条件", "turn_no": 2,
         "answer": None, "raw_text": None, "error": "上次追问未完成，请重试",
         "quote_verified": None, "created_at": time.time(),
         "finished_at": time.time()},
        {"request_id": "old-3", "state": "processing", "question": "他实例在途问",
         "item_id": "payment", "item_name": "付款条件", "turn_no": 3,
         "answer": None, "raw_text": None, "error": None, "quote_verified": None,
         "created_at": time.time(), "finished_at": None,
         "claim_instance": "其他实例的instance-id", "claim_op": "其他实例的op",
         "claim_hash": "qh-其他实例指纹"},
    ]
    _mutate_row_data(env, done, lambda d: d.update({"ask_thread": {"turns": legacy}}))
    conversation = svc.get_conversation(token, done)
    assert [t["request_id"] for t in conversation] == ["old-1", "old-2", "old-3"], (
        "合法旧轮必须原样兼容读取（严格校验不拒合法数据）")
    assert conversation[2]["state"] == "processing", "他实例在途轮保守保留（不自动置败）"
    result = svc.begin_ask(token, done, item_id="payment", question="兼容问",
                           request_id="new-1", responder=_synthetic_responder(calls))
    assert result["status"] == "completed" and result["turn_no"] == 4
    assert calls[0].history[0]["question"] == "旧成功问", "合法旧成功轮进入历史上下文"


def _turn_fixture(request_id: str, no: int, *, state: str = "success",
                  answer: dict | None = None, error: str | None = None) -> dict:
    """合法轮次夹具（不含 claim 字段——success/failed 合法兼容形态）。"""
    return {"request_id": request_id, "state": state, "question": f"问{no}",
            "item_id": "payment", "item_name": "付款条件", "turn_no": no,
            "answer": answer if state == "success" else None,
            "raw_text": None, "error": error, "quote_verified": None,
            "created_at": time.time(), "finished_at": time.time()}


def test_turn_no_order_fail_closed_and_gaps_allowed(env):
    """历史 turn_no 必须严格递增（允许不连续）：逆序 [2,1] 与 [1,3,2]
    → 读取与追问受控 unavailable、非法顺序原文保留、responder 零调用
    （T1 不得先写重复编号再靠 T2 兜底）；不连续递增 [1,5,9] 合法，
    新轮编号取已验证最大尾值 9+1=10，不撞历史。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    bad_orders = (
        [_turn_fixture("b2", 2), _turn_fixture("a1", 1)],                # 逆序
        [_turn_fixture("a1", 1), _turn_fixture("b3", 3),
         _turn_fixture("c2", 2)],                                        # 中途回落
    )
    for index, bad_order in enumerate(bad_orders):
        _mutate_row_data(env, done,
                         lambda d: d.update({"ask_thread": {"turns": list(bad_order)}}))
        before = _raw_row_data(env, done)
        _expect_error("unavailable", lambda: svc.get_conversation(token, done))
        _expect_error("unavailable", lambda: svc.begin_ask(
            token, done, item_id="payment", question="逆序问",
            request_id=f"ord-{index}", responder=_synthetic_responder(calls)))
        assert calls == [], f"逆序用例 {index} 不得调用 responder"
        assert before == _raw_row_data(env, done), f"逆序用例 {index}：原文保留"
    _mutate_row_data(env, done, lambda d: d.update({"ask_thread": {"turns": [
        _turn_fixture("g1", 1), _turn_fixture("g5", 5), _turn_fixture("g9", 9)]}}))
    conversation = svc.get_conversation(token, done)
    assert [t["turn_no"] for t in conversation] == [1, 5, 9], "不连续递增合法兼容"
    result = svc.begin_ask(token, done, item_id="payment", question="跳跃问",
                           request_id="gap-1", responder=_synthetic_responder(calls))
    assert result["status"] == "completed" and result["turn_no"] == 10, (
        "新轮编号必须取自已验证的严格递增尾值（9+1），不产生重复编号")


def test_processing_claim_boundary_blocking(env):
    """旧 processing 缺 claim 的兼容边界确认：success/failed 轮无 claim
    → 合法兼容（读取照常、新追问照常完成）；同一历史追加无 claim 的
    processing 轮 → 读取与追问保守 unavailable（无法证明安全：不自动
    清除/不重试/不外发），原文字节保留、responder 零调用。"""
    svc = _service(env)
    token, done = env["alice_token"], env["alice_done"]
    calls: list = []
    done_turn = _turn_fixture("lg-1", 1, answer={"要点": _SYNTHETIC_NOTE})
    failed_turn = _turn_fixture("lg-2", 2, state="failed",
                                error="上次追问未完成，请重试")
    _mutate_row_data(env, done, lambda d: d.update(
        {"ask_thread": {"turns": [done_turn, failed_turn]}}))
    conversation = svc.get_conversation(token, done)
    assert [t["state"] for t in conversation] == ["success", "failed"], (
        "无 claim 的合法完成轮必须兼容")
    ok = svc.begin_ask(token, done, item_id="payment", question="边界问",
                       request_id="bd-1", responder=_synthetic_responder(calls))
    assert ok["status"] == "completed"
    calls_before = len(calls)
    orphan = {**_turn_fixture("lg-3", 3, state="processing")}   # 无任何 claim 字段
    _mutate_row_data(env, done, lambda d: d.update(
        {"ask_thread": {"turns": [done_turn, failed_turn, orphan]}}))
    before = _raw_row_data(env, done)
    _expect_error("unavailable", lambda: svc.get_conversation(token, done))
    _expect_error("unavailable", lambda: svc.begin_ask(
        token, done, item_id="payment", question="孤儿在途问",
        request_id="bd-2", responder=_synthetic_responder(calls)))
    assert len(calls) == calls_before, "缺 claim 在途轮不得调用 responder"
    assert before == _raw_row_data(env, done), "保守阻断不改动原文"
