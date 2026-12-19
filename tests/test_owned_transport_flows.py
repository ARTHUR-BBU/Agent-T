"""后审流程（追问/修改建议/补写）在账户执行模式（OWNED_LLM_EXECUTION=1）下的
transport 闸门兼容测试——codex 旧 P1（「为审查后模型调用提供授权 transport
上下文」）收口的回归钉：生产模式下三条流程的真实代码路径必须走通，而上传
审查管线未挂任务上下文的调用必须仍被闸门拒绝。

子进程运行：OWNED_LLM_EXECUTION 等门禁 env 在 **import 前定格**（与生产同构；
进程内 monkeypatch 无法改变 import 时读取的 _PROCESS_MODE）。网络层
（httpx.Client.post）打桩，transport 闸门/白名单/flow_context 分发/
llm_call_log 全走真实代码。"""
import json
import os
import subprocess
import sys



_SCRIPT = r'''
import json, os
from pathlib import Path
tmp = Path(os.environ["ACCOUNT_DB_PATH"]).parent
for f in (os.environ["ACCOUNT_DB_PATH"], os.environ["STORE_DB_PATH"]):
    for suffix in ("", "-wal", "-shm"):
        try: os.remove(f + suffix)
        except OSError: pass

from app.services.account_store import AccountStore
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore
from tests.helpers import create_active_account

_REVIEW_TEXT = "甲方应按约定支付货款。乙方应按期交付设备。"
_REMEDIATION_RAW = json.dumps({
    "elsewhere": {"found": False, "summary": "", "quotes": []},
    "draft": {"needed": True, "clause_draft": "保证金应在验收后____（待填写：期限）内无息退还。",
              "placement": "建议放在交付条款之后。", "related": [], "blanks": ["期限"]}},
    ensure_ascii=False)
_ASK_RAW = json.dumps({
    "风险等级": "中", "这条在查啥": "付款期限有没有写清楚",
    "原文在哪": "甲方应按约定支付货款", "问题是啥": "未写明付款期限",
    "建议怎么改": "补充约定付款日期", "改写稿": "", "还想问": ""},
    ensure_ascii=False)
_REVISION_RAW = json.dumps({"versions": [
    {"stance": "稳妥", "text": "甲方应于验收后七日内支付货款", "note": "保守口径"},
    {"stance": "平衡", "text": "甲方应于验收后五日内支付货款", "note": "折中口径"},
    {"stance": "进取", "text": "甲方应于验收后三日内支付货款", "note": "激进口径"}],
    "rationale": "按验收节点给付款期设三档", "assumptions": []}, ensure_ascii=False)

posts = []
def fake_post(self, url, headers=None, payload=None, **kwargs):
    posts.append(url)
    payload = kwargs.get("json") or payload or {}   # httpx 关键字参数名是 json
    system = str(payload.get("messages", [{}])[0].get("content", ""))
    if "检查项显示「未找到」" in system:          # 补写（精确判别，防误吞追问分支）
        raw = _REMEDIATION_RAW
    elif "合同文本起草辅助" in system:            # 修改建议
        raw = _REVISION_RAW
    else:                                        # 追问（默认）
        raw = _ASK_RAW
    class _Resp:
        status_code = 200
        text = "ok"
        request = None
        def json(self):
            return {"choices": [{"message": {"content": raw}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20}}
    return _Resp()

import httpx
_real_post = httpx.Client.post
def _dispatch_post(self, url, headers=None, payload=None, **kwargs):
    # 只截模型供应商域名；TestClient/其余 HTTP 一律放行走真实 httpx
    if not any(host in str(url) for host in ("api.deepseek.com", "open.bigmodel.cn", "api.x.ai")):
        return _real_post(self, url, headers=headers, **kwargs)
    return fake_post(self, url, headers=headers, payload=kwargs.get("json") or payload)
httpx.Client.post = _dispatch_post

from fastapi.testclient import TestClient
from app.main import app
from app.services import owned_remediation, owned_revision
from app.services.owned_llm_transport import OwnedTransportError
from app.services import llm_client

accounts = AccountStore(Path(os.environ["ACCOUNT_DB_PATH"]))
accounts.bootstrap_admin("admin", "管理员", "testing-password-123")
admin = accounts.login("admin", "testing-password-123")
create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
owned = OwnedReviewStore(accounts, ReviewStore(os.environ["ACCOUNT_DB_PATH"]))
alice = accounts.login("alice", "alice-password-123")
rid = owned.create(alice, filename="闸门兼容合同", status="done", text=_REVIEW_TEXT,
                   document_version="dv-t1", category="procurement",
                   items=[{"id": "rule-1", "name": "付款条款", "status": "需关注",
                           "quote": "甲方应按约定支付货款"},
                          {"id": "deposit", "name": "保证金条款", "status": "未找到"}])
out = {}

# ① 补写：直连走通（修复前 OwnedTransportError → 永远「暂时不可用」）
result = owned_remediation.generate(accounts, alice, rid, "deposit", ttl=86400.0)
assert result.get("mode") == "draft", ("remediate", result)
assert posts, "补写模型请求必须真的发出"
out["remediate"] = "ok"

# ② 修改建议：三版生成走通
rev = owned_revision.generate_revision(accounts, alice, rid, "rule-1",
                                       "req-rev-1", ttl=86400.0)
assert rev.get("status") == "ok" and (rev.get("draft") or {}).get("versions"), ("revision", rev)
out["revision"] = "ok"

# ③ 追问：经 HTTP 路由（真实 responder 授权链）
with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345)) as a:
    origin = {"Origin": "http://127.0.0.1:8000"}
    r = a.post("/api/local-accounts/login",
               json={"username": "alice", "password": "alice-password-123"}, headers=origin)
    assert r.status_code == 200 and "csrf_token" in r.json(), ("login", r.status_code, r.text[:200])  # noqa: E501
    ah = {"X-CSRF-Token": r.json()["csrf_token"]}
    ans = a.post(f"/api/local-accounts/contracts/{rid}/ask",
                 json={"item_id": "rule-1", "question": "付款期限是怎么约定的？"},
                 headers={**ah, **origin}).json()
    assert ans.get("status") == "completed", ("ask", ans)
    out["ask"] = "ok"

# ④ 闸门未弱化负例：无 flow/job 上下文 → 必须仍被拒绝
try:
    llm_client.chat_completion(api_key="sk-test-fake",
                               url="https://api.deepseek.com/chat/completions",
                               model="deepseek-v4-flash", system="s", user="u",
                               temperature=0.2, timeout=30.0)
    raise AssertionError("闸门未拦截无上下文调用")
except OwnedTransportError:
    out["gate"] = "ok"

# ⑤ 白名单不弱化：flow 直连打非白名单目标 → 必须拒绝
from app.services.owned_llm_transport import flow_context
try:
    with flow_context("remediate", rid, alice):
        llm_client.chat_completion(api_key="sk-test-fake",
                                   url="https://evil.example.com/v1/chat/completions",
                                   model="ghost-model", system="s", user="u",
                                   temperature=0.2, timeout=30.0)
    raise AssertionError("白名单未拦截")
except OwnedTransportError:
    out["allowlist"] = "ok"

# ⑥ 流程名收口（审计 P3-1）：未知 flow 名必须拒绝，防未来新流程
# 「先挂载后预留」或错名静默放行
try:
    with flow_context("ghost-flow", rid, alice):
        pass
    raise AssertionError("未知流程名未被拒绝")
except OwnedTransportError:
    out["flowname"] = "ok"

# ⑦ 双上下文嵌套拒绝（审计 P3-2）：job 在场时挂 flow 必须显式报错，
# 不允许 flow 静默胜出跳过 job 账本 begin/settle
from app.services.owned_review_jobs import OwnedReviewJobs
from app.services.owned_llm_ledger import OwnedLLMLedger
from app.services.owned_llm_transport import job_context
try:
    with job_context(OwnedLLMLedger(OwnedReviewJobs(owned)), alice, "job-x", "secret-x"), \
         flow_context("ask", rid, alice):
        pass
    raise AssertionError("双上下文嵌套未被拒绝")
except OwnedTransportError:
    out["nesting"] = "ok"

# ⑧ 嵌套对称收口：flow 在场时挂 job 同样必须拒绝（审计复核对称性观察）
_ledger = OwnedLLMLedger(OwnedReviewJobs(owned))
try:
    with flow_context("ask", rid, alice), \
         job_context(_ledger, alice, "job-y", "secret-y"):
        pass
    raise AssertionError("flow 内挂 job 未被拒绝")
except OwnedTransportError:
    out["nesting_sym"] = "ok"

print(json.dumps({"ok": True, "checks": out}, ensure_ascii=False))
'''


def test_post_review_flows_work_under_account_transport_mode(tmp_path):
    # 账户库/规则基线/全部装配都在子进程内完成（env 在 import 前定格）；
    # 进程外只负责准备运行目录与凭据 env
    path = tmp_path / "accounts.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                                            "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE")
           if key in os.environ}
    env.update(OWNED_LLM_EXECUTION="1", ACCOUNT_LOCAL_ENABLED="1", ACCOUNT_DB_PATH=str(path),
               STORE_DB_PATH=str(tmp_path / "shared.sqlite"), RULE_EXECUTION_DB_TRIAL="1",
               CONTRACT_ACCOUNT_READ_TRIAL="1", CONTRACT_ACCOUNT_UPLOAD_TRIAL="1",
               PRECHECK_ENABLED="false", CATEGORY_SUGGEST_ENABLED="false", QUALITY_ENABLED="false",
               OBJECTIONS_ENABLED="false", RATE_LIMIT_UPLOAD_PER_MINUTE="0",
               RATE_LIMIT_ASK_PER_MINUTE="0", OWNED_ASK_OUTBOUND_BUDGET="3",
               OWNED_REMEDIATION_CALL_BUDGET="3", OWNED_REVISION_BUDGET="3", OWNED_IMPACT_BUDGET="3",
               DEEPSEEK_API_KEY="sk-test-fake", PYTHONIOENCODING="utf-8")
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", _SCRIPT], env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert result.returncode == 0, result.stderr[-2000:]
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True and set(payload["checks"]) == {
        "remediate", "revision", "ask", "gate", "allowlist", "flowname", "nesting",
        "nesting_sym"}
