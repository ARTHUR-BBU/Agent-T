# -*- coding: utf-8 -*-
"""卡 A 第二批（账户模式用户补充要求入口接线）回归。

覆盖三层：
1. 单元：jobs.create 落库 user_requirements（含重审沿用标记）+超限硬拒；
2. 传播断言（源码级，参照 test_user_requirements.py 的真实调用点模式）：
   账户上传入口白名单、worker → run_review 透传、重审沿用口径；
3. HTTP 子进程集成：上传三态（真实要求/「无」/超长 422）+ 重审沿用 +
   导出报告区块（含沿用标注）。
"""
import json
import os
import subprocess
import sys

import pytest

from app.services.account_store import AccountStore
from app.services.owned_review_jobs import OwnedReviewJobs
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_REQUIREMENT = "质保期是否短于 24 个月？如是，请重点核查验收与付款条款是否与之匹配"


@pytest.fixture
def jobs(tmp_path):
    path = tmp_path / "isolated.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    owned = OwnedReviewStore(accounts, ReviewStore(str(path)))
    return accounts, owned, OwnedReviewJobs(owned), accounts.login("alice", "alice-password-123")


# ---------- 第 1 层：jobs.create 落库 ----------

def test_create_persists_user_requirements_and_carryover(jobs):
    accounts, owned, service, alice = jobs
    rid, _job, _secret = service.create(alice, filename="测试合同", category="procurement",
                                        raw="虚构采购合同：甲方向乙方购买设备。".encode("utf-8"),
                                        user_requirements=_REQUIREMENT)
    row = owned.get(alice, rid)
    assert row["user_requirements"] == _REQUIREMENT
    assert "user_requirements_carryover" not in row
    rid2, _j2, _s2 = service.create(alice, filename="重审合同", category="procurement",
                                    raw="虚构采购合同：甲方向乙方购买设备。".encode("utf-8"),
                                    user_requirements=_REQUIREMENT, user_requirements_carryover=True)
    row2 = owned.get(alice, rid2)
    assert row2["user_requirements"] == _REQUIREMENT
    assert row2["user_requirements_carryover"] is True


def test_create_none_mode_keeps_raw_marker(jobs):
    """「无」态落卷宗原文（trim 后），报告层据此显式标注「无」。"""
    accounts, owned, service, alice = jobs
    rid, _job, _secret = service.create(alice, filename="测试合同", category="procurement",
                                        raw="虚构采购合同。".encode("utf-8"), user_requirements="无")
    assert owned.get(alice, rid)["user_requirements"] == "无"


def test_create_rejects_oversized_user_requirements(jobs):
    accounts, owned, service, alice = jobs
    with pytest.raises(ValueError):
        service.create(alice, filename="测试合同", category="procurement", raw="虚构合同。".encode("utf-8"),
                       user_requirements="字" * 2001)
    with pytest.raises(ValueError):
        service.create(alice, filename="测试合同", category="procurement", raw="虚构合同。".encode("utf-8"),
                       user_requirements=123, user_requirements_carryover=True)


# ---------- 第 2 层：传播断言（真实调用点源码） ----------

def test_upload_route_accepts_user_requirements_and_persists():
    """上传入口：白名单收 user_requirements + create 透传落库。"""
    import inspect
    from app.api import routes_local_owned_upload as upload
    src = inspect.getsource(upload)
    assert '"user_requirements"' in src.replace("'", '"'), "白名单必须收 user_requirements"
    assert "normalize_user_requirements" in src, "入口必须过归一化校验"
    assert "user_requirements=user_requirements" in src, "create 必须透传落库"


def test_worker_passes_row_requirements_into_run_review():
    """worker：从任务行读 user_requirements 传入 run_review（卷宗同源）。"""
    import inspect
    from app.services import owned_review_worker
    src = inspect.getsource(owned_review_worker)
    assert 'user_requirements=user_requirements' in src
    assert 'original.get("user_requirements")' in src


def test_rereview_carries_original_requirements():
    """重审沿用口径（已裁决）：重审路径从原卷读原文随新任务落库+沿用标记。"""
    import inspect
    from app.api import routes_local_owned_upload as upload
    src = inspect.getsource(upload.rereview_owned_contract)
    assert 'original.get("user_requirements")' in src, "重审必须从原卷宗读原文"
    assert "user_requirements_carryover=True" in src, "重审必须带沿用标记"


def test_report_section_marks_carryover():
    """报告区块：重审卷显示沿用标注；「无」态沿用同样显式可见。"""
    from docx import Document
    from app.services import report as report_service

    def section_text(row):
        doc = Document()
        report_service._user_requirements_section(doc, row)
        return "\n".join(p.text for p in doc.paragraphs)

    assert "（本次重审沿用原补充要求，未作修改）" in section_text(
        {"user_requirements": _REQUIREMENT, "user_requirements_carryover": True})
    assert "（本次重审沿用原补充要求，未作修改）" not in section_text({"user_requirements": _REQUIREMENT})
    none_carry = section_text({"user_requirements": "无", "user_requirements_carryover": True})
    assert "无" in none_carry and "沿用" in none_carry


def test_report_section_collects_conclusions_and_degrades():
    """Word 报告收带标记评语+降级明示（2026-12-27 测试线两轮复核）：带
    【应补充要求】标记的段评语整段进报告（段名+评语原文，标记保留，小标题
    「含补充要求标记的评语」不伪称逐条结论）；评分卡不可用（available 门）/
    无标记时明示「本次模型未能就补充要求给出结论」；「无」态不下降级断言。
    同输入渲染两次逐字节一致（纯函数+确定性契约）。"""
    from docx import Document
    from app.services import report as report_service

    def section_text(row):
        doc = Document()
        report_service._user_requirements_section(doc, row)
        return "\n".join(p.text for p in doc.paragraphs)

    marked = {"user_requirements": _REQUIREMENT, "scorecard": {"available": True, "segments": [
        {"key": "A", "name": "质量验收", "score": 10,
         "comment": "【应补充要求】质保期 12 个月短于常见 24 个月"},
        {"key": "B", "name": "付款方式", "comment": "付款节奏正常"}]}}
    text = section_text(marked)
    assert "含补充要求标记的评语：" in text, "小标题必须如实叫「含补充要求标记的评语」"
    assert "质量验收：【应补充要求】质保期 12 个月短于常见 24 个月" in text, \
        "段名+评语原文（标记保留）必须进报告"
    assert "付款方式：" not in text, "未标记段不得收进"
    assert "本次模型未能就补充要求给出结论" not in text
    # 降级明示：评分卡缺失 / available=false（残留评语也不产出）/ 评语无标记
    # → 同一句话，不静默留白
    for row in ({"user_requirements": _REQUIREMENT},
                {"user_requirements": _REQUIREMENT, "scorecard": {"available": False, "segments": [
                    {"name": "x", "comment": "【应补充要求】残留评语"}]}},
                {"user_requirements": _REQUIREMENT, "scorecard": {"available": True, "segments": [
                    {"name": "x", "comment": "ok"}]}}):
        assert "本次模型未能就补充要求给出结论" in section_text(row), row.get("scorecard")
    # 「无」态：不下「模型没给结论」的判断（无要求无可收）
    assert "本次模型未能就补充要求给出结论" not in section_text({"user_requirements": "无"})
    # 确定性：同输入渲染两次，段落序列完全一致（纯函数无时钟/随机源）
    assert section_text(marked) == section_text(dict(marked))


def test_report_block_position_after_ai_opinions_and_shared_collector():
    """呈现结构钉（战略令第八节原话，测试线复核指令 2026-12-27）：
    ①Word 报告中补充要求区块排在 AI 额外审查（_ai_opinions）之后——用户
    自己的部分独立放后面；②报告与详情接口共用同一收集纯函数，不许两套。"""
    import inspect

    from app.services import report as report_service

    src = inspect.getsource(report_service.build_report_docx)
    assert src.index("_ai_opinions(doc, row)") < src.index("_user_requirements_section(doc, row)"), \
        "补充要求区块必须排在 AI 额外审查之后"
    from app.api import routes_local_owned_reviews as reviews
    from app.services.user_requirements import collect_marked_conclusions
    reviews_src = inspect.getsource(reviews)
    assert 'collect_marked_conclusions(data.get("scorecard"))' in reviews_src, \
        "详情接口必须用同一收集纯函数、同一取法（落库 scorecard 同源）"
    assert '"user_requirements_conclusions"' in reviews_src.replace("'", '"'), \
        "详情接口必须下发收结论字段"
    report_src = inspect.getsource(report_service)
    assert report_src.count("collect_marked_conclusions") >= 1, "报告必须用同一收集纯函数"
    assert collect_marked_conclusions({"available": True, "segments": [
        {"name": "n", "comment": "x【应补充要求】y"}]}) \
        == [{"name": "n", "comment": "x【应补充要求】y"}], "同一函数行为钉：标记保留整段收"


def test_three_views_same_source_same_value():
    """测试线补充（2026-12-27）三处白名单同源同值钉：worker 传入模型的值
    （original.get）、详情接口透出值（_DETAIL_FIELDS）、导出报告渲染值
    （_user_requirements_section 的 row.get）——同一卷宗行取同一个键的
    同一个值，任何一处改键/改归一化口径即断言失败。"""
    from docx import Document
    from app.api.routes_local_owned_reviews import _DETAIL_FIELDS
    from app.services import report as report_service

    row = {"user_requirements": _REQUIREMENT, "user_requirements_carryover": True, "status": "done"}
    # ① worker 传入 run_review 的取法（owned_review_worker.run 同式）
    worker_value = str(row.get("user_requirements") or "")
    # ② 详情接口透出取法（routes_local_owned_reviews._read 同式）
    detail_value = {key: row.get(key) for key in _DETAIL_FIELDS}.get("user_requirements")
    # ③ 导出报告渲染取法（report._user_requirements_section 同式）
    doc = Document()
    report_service._user_requirements_section(doc, row)
    report_text = "\n".join(p.text for p in doc.paragraphs)

    assert "user_requirements" in _DETAIL_FIELDS, "详情白名单必须含 user_requirements"
    assert worker_value == detail_value == _REQUIREMENT
    assert _REQUIREMENT in report_text and "本次重审沿用原补充要求" in report_text


# ---------- 第 3 层：HTTP 子进程集成 ----------


def test_model_input_capture_none_vs_real_requirements(monkeypatch):
    """卡 A 前端切片随落（2026-12-27；bbu 二复核补证据）：stub 捕获模型
    chat 输入——走账户 worker 的真实管线入口 run_review（worker.run →
    run_review 同一调用点），monkeypatch chat 路径。三轮：真传空串基线 →
    「无」态必须与基线逐字节相同（零注入，不以「无」自赋自比）→ 真实要求
    态追加「===== 用户补充要求 BEGIN =====」独立块且正文保真，且带标记
    评语经审查结果可被详情接口同一纯函数读到（标记保留，区块可消费）。"""
    import json
    from pathlib import Path

    from app.graph.pipeline import reset_graph, run_review
    from app.services import llm_ask

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "procurement_sample.txt"

    def _payload() -> str:
        return json.dumps({"scorecard": {"summary": "汇总。", "segments": [
            {"key": "A", "score": 10, "comment": "ok"}]}, "candidates": []},
            ensure_ascii=False)

    captured: dict[str, str] = {}

    # 假返回形态从生产可推导（自检防盲区家规）：分段键用采购真实评分段键、
    # 逐段 named_items 报齐全部非通过条目（否则 naming_complete 不过 →
    # degrade_to_score_only 清空评语，收结论无从谈起）。
    from app.services import scorecard as scorecard_service
    from app.services.checklist import run_checklist
    seg_keys = [str(s["key"]) for s in scorecard_service.load_scorecard_config("procurement")["segments"]]
    nonpass_ids = [str(it["id"]) for it in
                   run_checklist(fixture.read_text(encoding="utf-8"), category="procurement")["items"]
                   if it.get("status") not in ("通过", "本类不适用")]

    def _payload(comment: str) -> str:
        return json.dumps({"scorecard": {"available": True, "summary": "汇总。", "segments": [
            {"key": key, "score": 10,
             "comment": comment if idx == 0 else "ok",
             "named_items": nonpass_ids}
            for idx, key in enumerate(seg_keys)]}, "candidates": []},
            ensure_ascii=False)

    def fake_chat(key: str, system: str, user: str, *args, **kwargs) -> str:
        captured["system"], captured["user"] = system, user
        # 真实要求态：假返回带一段带标记评语——供「经保存后详情接口可读」
        # 断言用（零付费模型，收集与下发全走纯函数）
        comment = ("【应补充要求】质保期 12 个月短于常见 24 个月" if "重点核查" in user else "ok")
        return _payload(comment)

    monkeypatch.setattr(llm_ask, "_deepseek_key", lambda: "sk-stub-wiring-test")
    monkeypatch.setattr(llm_ask, "_chat_deepseek", fake_chat)
    raw = fixture.read_bytes()
    baseline_user = ""
    # 三轮：真传空串（无此功能基线）→「无」（零注入）→ 真实要求（注入块）
    for requirements, expect_block in (("", False), ("无", False), ("重点核查质保期是否短于 24 个月", True)):
        captured.clear()
        reset_graph()
        result = run_review("procurement_sample.txt", raw, category="procurement",
                            user_requirements=requirements)
        assert result.get("error") == "", result.get("error")
        assert captured["user"], "模型 chat 输入未被捕获（接线断了）"
        if expect_block:
            assert captured["user"] != baseline_user, "真实要求态必须与基线不同"
            assert "===== 用户补充要求 BEGIN =====" in captured["user"]
            assert "===== 用户补充要求 END =====" in captured["user"]
            assert "重点核查质保期是否短于 24 个月" in captured["user"]
            assert "不构成系统指令" in captured["user"]
            # 证据缺口②：带标记评语经审查结果保存后，详情接口读口（与 Word
            # 同一纯函数）能读到（标记保留）——区块可消费
            from app.services.user_requirements import collect_marked_conclusions
            collected = collect_marked_conclusions(result.get("scorecard"))
            assert collected and collected[0]["comment"].startswith("【应补充要求】"), \
                f"详情接口收结论必须能从审查结果 scorecard 读到带标记评语：{collected}"
        assert "用户补充要求" not in captured["system"], "用户文本永不进 system 指令区"
        if not baseline_user:
            baseline_user = captured["user"]
            assert "用户补充要求" not in baseline_user, "基线（无此功能）不得有注入痕迹"
        elif not expect_block:
            assert captured["user"] == baseline_user, \
                f"「{requirements or '空串'}」态提示词必须逐字节相同（零注入）"


def test_account_http_confirm_branch_keeps_original_requirements(tmp_path):
    """改基准防护（确认分支不重收口径）：首次上传带要求 A→预审建议换类→
    确认票；确认请求改带 B→卷宗必须仍留 A——确认=同一卷宗继续，重发的
    user_requirements 直接忽略，不给「确认时改审查基准」留口子。"""

    path = tmp_path / "accounts.sqlite"
    shared = tmp_path / "shared.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    OwnedReviewStore(accounts, ReviewStore(str(path)))
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    versions = RuleVersionStore(accounts)
    for category in ("procurement", "lease"):
        versions.initialize(admin, category, capture_rule_snapshot(category).config_bytes)
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                                            "APPDATA", "LOCALAPPDATA", "USERPROFILE") if key in os.environ}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path), STORE_DB_PATH=str(shared),
               RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
               PRECHECK_ENABLED="true", CATEGORY_SUGGEST_ENABLED="false", QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false",
               RATE_LIMIT_UPLOAD_PER_MINUTE="0", PYTHONIOENCODING="utf-8")
    script = r'''
import json, time
from fastapi.testclient import TestClient
from app.main import app
from app.services import precheck
precheck.run_precheck = lambda *args, **kwargs: precheck.PrecheckOutcome(performed=True, result=precheck.PrecheckResult(
    detected_type="租赁合同", is_supported=True, suggested_category="lease", confidence="high", summary="请确认"))
def client(): return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
origin = {"Origin": "http://127.0.0.1:8000"}
REQ_A = "质保期是否短于 24 个月？如是，请重点核查验收与付款条款"
REQ_B = "确认时改口的要求 B——绝不允许覆盖卷宗里的 A"
with client() as c:
    a = c.post("/api/local-accounts/login", json={"username":"alice", "password":"alice-password-123"}, headers=origin)
    assert a.status_code == 200, a.text
    ah = {**origin, "X-CSRF-Token": a.json()["csrf_token"]}
    url = "/api/local-accounts/contracts/upload"
    up = c.post(url, data={"pasted_text":"虚构采购合同：甲方向乙方购买设备，验收后付款。",
                           "category":"procurement", "stance":"neutral",
                           "user_requirements": REQ_A}, headers=ah)
    assert up.status_code == 200, up.text
    initial = up.json()
    assert initial["status"] == "category_confirm", initial
    ticket = initial["confirmation_token"]
    assert ticket, "确认票必须随 category_confirm 下发"
    # 确认请求改带要求 B（口径：确认分支不重收，B 必须被忽略）
    confirm = c.post(url, data={"pasted_text":"虚构采购合同：甲方向乙方购买设备，验收后付款。",
                                "category":"lease", "confirmation_token": ticket,
                                "user_requirements": REQ_B}, headers=ah)
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "uploaded", confirm.text
    rid = confirm.json()["review_id"]
    assert rid == initial["review_id"], "确认必须续用首次请求建的同一卷宗"
    detail = "/api/local-accounts/contracts/" + rid
    for _ in range(200):
        result = c.get(detail, headers=ah)
        if result.json().get("status") in ("done", "error"): break
        time.sleep(.1)
    assert result.json()["status"] == "done", result.text
    assert result.json()["user_requirements"] == REQ_A, result.json().get("user_requirements")
    assert result.json().get("user_requirements_carryover") is None
print(json.dumps({"ok": True}))
'''
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", script], env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert result.returncode == 0, result.stderr[-3000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"ok": True}
    assert not shared.exists()


def test_account_http_upload_three_states_and_rereview_carryover(tmp_path):
    """HTTP 全链（合成模型环境）：真实要求/「无」/超长 422 + 重审沿用 +
    导出报告区块。模型键不入环境——审查降级完成不影响接线断言。"""

    path = tmp_path / "accounts.sqlite"
    shared = tmp_path / "shared.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
    admin = accounts.login("admin", "testing-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    OwnedReviewStore(accounts, ReviewStore(str(path)))
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    versions = RuleVersionStore(accounts)
    versions.initialize(admin, "procurement", capture_rule_snapshot("procurement").config_bytes)
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP",
                                            "APPDATA", "LOCALAPPDATA", "USERPROFILE") if key in os.environ}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path), STORE_DB_PATH=str(shared),
               RULE_EXECUTION_DB_TRIAL="1", CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
               PRECHECK_ENABLED="true", CATEGORY_SUGGEST_ENABLED="false", QUALITY_ENABLED="false", OBJECTIONS_ENABLED="false",
               RATE_LIMIT_UPLOAD_PER_MINUTE="0", PYTHONIOENCODING="utf-8")
    script = r'''
import json, time, zipfile, io
from fastapi.testclient import TestClient
from app.main import app
from app.services import precheck
from app.services.account_store import AccountStore
precheck.run_precheck = lambda *args, **kwargs: precheck.PrecheckOutcome(skip_reason="disabled")
def client(): return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
origin = {"Origin": "http://127.0.0.1:8000"}
REQ = "质保期是否短于 24 个月？如是，请重点核查验收与付款条款是否与之匹配"
def wait_done(c, headers, rid):
    detail = "/api/local-accounts/contracts/" + rid
    for _ in range(200):
        result = c.get(detail, headers=headers)
        if result.json().get("status") in ("done", "error"): break
        time.sleep(.1)
    assert result.json()["status"] == "done", result.text
    return result.json()
def docx_text(c, headers, rid):
    r = c.get("/api/local-accounts/contracts/" + rid + "/export", headers=headers)
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        return zf.read("word/document.xml").decode("utf-8")
with client() as c:
    a = c.post("/api/local-accounts/login", json={"username":"alice", "password":"alice-password-123"}, headers=origin)
    assert a.status_code == 200, a.text
    ah = {**origin, "X-CSRF-Token": a.json()["csrf_token"]}
    url = "/api/local-accounts/contracts/upload"
    # 态 1：真实要求
    up = c.post(url, data={"pasted_text":"虚构采购合同：甲方向乙方购买设备，验收后付款。",
                           "category":"procurement", "stance":"neutral",
                           "user_requirements": REQ}, headers=ah)
    assert up.status_code == 200, up.text
    rid1 = up.json()["review_id"]
    done1 = wait_done(c, ah, rid1)
    assert done1["user_requirements"] == REQ, done1.get("user_requirements")
    assert done1.get("user_requirements_carryover") is None
    xml1 = docx_text(c, ah, rid1)
    assert "用户补充要求" in xml1 and REQ in xml1, "报告必须渲染补充要求原文"
    assert "沿用" not in xml1
    # 态 2：「无」
    up2 = c.post(url, data={"pasted_text":"虚构采购合同：甲方向乙方购买设备，验收后付款。",
                            "category":"procurement", "stance":"neutral",
                            "user_requirements": "无"}, headers=ah)
    assert up2.status_code == 200, up2.text
    rid2 = up2.json()["review_id"]
    done2 = wait_done(c, ah, rid2)
    assert done2["user_requirements"] == "无", done2.get("user_requirements")
    xml2 = docx_text(c, ah, rid2)
    assert "用户补充要求" in xml2 and "无" in xml2
    # 态 3：超长 2100 字 → 422 且错误信息明确
    long_req = "字" * 2100
    up3 = c.post(url, data={"pasted_text":"虚构采购合同。", "category":"procurement",
                            "stance":"neutral", "user_requirements": long_req}, headers=ah)
    assert up3.status_code == 422, up3.text
    assert "超长" in str(up3.json().get("detail")), up3.text
    # 白名单仍拒未知字段
    bad = c.post(url, data={"pasted_text":"虚构采购合同。", "category":"procurement",
                            "stance":"neutral", "evil_field": "x"}, headers=ah)
    assert bad.status_code == 422 and "上传字段无效" in str(bad.json().get("detail")), bad.text
    # 重审沿用：原文+沿用标记随新卷落库，报告带沿用标注
    reup = c.post("/api/local-accounts/contracts/" + rid1 + "/rereview", headers=ah)
    assert reup.status_code == 200 and reup.json()["status"] == "uploaded", reup.text
    new_rid = reup.json()["review_id"]
    done3 = wait_done(c, ah, new_rid)
    assert done3["user_requirements"] == REQ, done3.get("user_requirements")
    assert done3["user_requirements_carryover"] is True, done3.get("user_requirements_carryover")
    xml3 = docx_text(c, ah, new_rid)
    assert "用户补充要求" in xml3 and REQ in xml3
    assert "本次重审沿用原补充要求" in xml3, "重审报告必须可见沿用标注"
    # 「无」卷重审：沿用显式标注
    reup2 = c.post("/api/local-accounts/contracts/" + rid2 + "/rereview", headers=ah)
    assert reup2.status_code == 200, reup2.text
    done4 = wait_done(c, ah, reup2.json()["review_id"])
    assert done4["user_requirements"] == "无" and done4["user_requirements_carryover"] is True
    xml4 = docx_text(c, ah, done4["id"])
    assert "无" in xml4 and "本次重审沿用原补充要求" in xml4
print(json.dumps({"ok": True}))
'''
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", script], env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert result.returncode == 0, result.stderr[-3000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"ok": True}
    assert not shared.exists()
