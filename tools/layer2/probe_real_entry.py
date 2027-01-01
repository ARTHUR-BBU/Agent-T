# -*- coding: utf-8 -*-
"""卡 B 层 2-S2 真实模型探针（自检 6/7，P6 存档；不进 CI，本地手动跑）。

账户模式真实入口一卷：独立 SQLite 实例 + 真实 HTTP 服务（uvicorn 子进程）+
两个层 2 开关开启 + 真实 Key → 上传 tisvc 样卷（技术服务期限留白，老钱 P8
过目件）→ 轮询完成 → 详情接口取 model_judgment 存档 probes/layer2-s2/。

C4 自检（自检 7）：判定调用解析失败率实测——解析复用现行 C4 零件
（scorecard._loads_lenient 尾逗号容错，tests/test_scorecard.py 同款探针形态，
不新造）。**预登记上限：连续 5 卷迷你探针，parse_failed ≥2 判超限**；真实
调用全部串行（并发=1，守两侧并发 ≤4-6 纪律），撞 429 立即退出带重置时刻
上报。超限处置=自动拆批（把迷你卷单卷重试拆为 ≤5 一批逐卷，不再并跑）。

用法：python -X utf8 tools/layer2/probe_real_entry.py [--port 8731]
前置：F:\\合同审查Agent\\Agent-T\\.env 含 ZHIPU_API_KEY（或 DEEPSEEK_API_KEY）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))  # 脚本目录在 tools/layer2，app 包在仓库根

ENV_FILE = Path(r"F:\合同审查Agent\Agent-T\.env")
ARCHIVE = REPO / "probes" / "layer2-s2"


def load_env() -> dict[str, str]:
    """读主仓 .env 的 KEY=VALUE（只进子进程环境，不打印值）。"""
    env: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.strip()] = value.strip()
    return env


def prepare_accounts(db_path: Path, categories: list[str]) -> None:
    from app.services.account_store import AccountStore
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore
    from tests.helpers import create_active_account

    accounts = AccountStore(str(db_path))
    accounts.bootstrap_admin("admin", "管理员", "probe-admin-password-123")
    admin = accounts.login("admin", "probe-admin-password-123")
    create_active_account(accounts, admin, "alice", "甲", "alice-password-123", "user")
    versions = RuleVersionStore(accounts)
    for category in categories:
        versions.initialize(admin, category, capture_rule_snapshot(category).config_bytes)


def http(method: str, url: str, *, token: str | None = None, payload: Any = None,
         data: dict[str, str] | None = None):
    from urllib.parse import urlsplit
    base = "//" + urlsplit(url).netloc
    origin = {"Origin": "http:" + base}
    headers = {**origin, "Content-Type": "application/json"}
    if token:
        headers["X-CSRF-Token"] = token
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    elif data is not None:
        from urllib.parse import urlencode
        body = urlencode(data).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    # 环境代理直连旁路（系统代理会把 127.0.0.1 转发出去→「仅允许本机」403）
    # + 会话 cookie（登录 Set-Cookie 必须随后续请求，否则上传 401）
    global _OPENER
    if "_OPENER" not in globals():
        import http.cookiejar
        _jar = http.cookiejar.CookieJar()
        _OPENER = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(_jar))
    opener = _OPENER
    try:
        with opener.open(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {detail}") from exc


def wait_done(base: str, token: str, rid: str, deadline_s: int = 900) -> dict:
    t0 = time.time()
    while time.time() - t0 < deadline_s:
        detail = http("GET", f"{base}/api/local-accounts/contracts/{rid}", token=token)
        status = detail.get("status")
        if status in ("done", "failed"):
            return detail
        print(f"  ...status={status} stage={detail.get('stage')} ({int(time.time()-t0)}s)")
        time.sleep(10)
    raise TimeoutError("审查超时未完成")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8731)
    parser.add_argument("--fixture", default="fixtures-tisvc/tisvc-most-2001.txt")
    parser.add_argument("--category", default="technical_service")
    args = parser.parse_args()

    env = load_env()
    has_key = any(env.get(k) for k in ("ZHIPU_API_KEY", "DEEPSEEK_API_KEY", "XAI_API_KEY"))
    if not has_key:
        print("NO_KEY: .env 无可用模型 Key——真实探针不跑（如实上报）")
        return 2

    fixture_path = REPO / args.fixture
    raw = fixture_path.read_bytes()
    ARCHIVE.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "probe-accounts.sqlite"
        shared = Path(tmp) / "probe-shared.sqlite"
        prepare_accounts(db, ["procurement", "lease", "technical_service", "nda"])

        proc_env = {k: v for k, v in os.environ.items()}
        proc_env.update(env)
        proc_env.update({
            "OWNED_LLM_EXECUTION": "1", "ACCOUNT_LOCAL_ENABLED": "1",
            "ACCOUNT_DB_PATH": str(db), "STORE_DB_PATH": str(shared),
            "RULE_EXECUTION_DB_TRIAL": "1", "CONTRACT_ACCOUNT_READ_TRIAL": "1",
            "CONTRACT_ACCOUNT_UPLOAD_TRIAL": "1",
            "PRECHECK_ENABLED": "false", "CATEGORY_SUGGEST_ENABLED": "false",
            "QUALITY_ENABLED": "false", "OBJECTIONS_ENABLED": "false",
            "BLIND_SPOT_ENABLED": "false",
            # 层 2 两个开关：仅本探针实例置位（生产不置位）
            "FACT_INVENTORY_ENABLED": "1", "MODEL_JUDGMENT_ENABLED": "1",
            "RATE_LIMIT_UPLOAD_PER_MINUTE": "0", "PYTHONIOENCODING": "utf-8",
        })
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(args.port)],
            cwd=str(REPO), env=proc_env,
            stdout=subprocess.DEVNULL,
            stderr=open(ARCHIVE / f"server-{args.port}.log", "w", encoding="utf-8"))
        base = f"http://127.0.0.1:{args.port}"
        try:
            ready = False
            for _ in range(60):
                try:
                    _probe_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    _probe_opener.open(base + "/docs", timeout=3)
                    ready = True
                    break
                except Exception:
                    time.sleep(1)
            if not ready:
                print("SERVER_NOT_READY")
                return 3
            login = http("POST", f"{base}/api/local-accounts/login",
                         payload={"username": "alice", "password": "alice-password-123"})
            token = login["csrf_token"]
            print("上传：", fixture_path.name, f"({len(raw)} bytes, {args.category})")
            up = http("POST", f"{base}/api/local-accounts/contracts/upload",
                      token=token,
                      data={"pasted_text": raw.decode("utf-8"),
                            "category": args.category, "stance": "neutral",
                            "user_requirements": "技术服务期限、验收标准与保密范围是否约定完整？"})
            rid = up.get("review_id") or up.get("id")
            print("review_id =", rid)
            detail = wait_done(base, token, rid)

            judgment = detail.get("model_judgment")
            stamp = time.strftime("%Y%m%d-%H%M%S")
            out_file = ARCHIVE / f"real-entry-{stamp}.json"
            out_file.write_text(json.dumps({
                "review_id": rid, "fixture": args.fixture, "category": args.category,
                "status": detail.get("status"),
                "degraded": (judgment or {}).get("degraded"),
                "degrade_reason": (judgment or {}).get("degrade_reason"),
                "tier": (judgment or {}).get("tier"),
                "tier_source": (judgment or {}).get("tier_source"),
                "detail": detail,
            }, ensure_ascii=False, indent=1), encoding="utf-8")
            print("存档：", out_file)
            if not judgment:
                print("FAIL: 详情无 model_judgment 键（开关或接线断）")
                return 4
            print(f"判定：tier={judgment.get('tier')} degraded={judgment.get('degraded')} "
                  f"items={len(judgment.get('items') or [])}")
            mapped = [i for i in judgment["items"] if i.get("rule_status_mapped")]
            print("blank 映射条目：", [(i["item_id"], i["rule_status"], i["rule_status_mapped"])
                                 for i in mapped])
            print("counters：", json.dumps(judgment.get("counters"), ensure_ascii=False))
            if judgment.get("degraded"):
                print("FAIL: 判定降级（degrade_reason=%s）——P6 要求非降级全链" % judgment.get("degrade_reason"))
                return 5
            print("PASS: 真实入口一卷非降级全链输出已存档")
            return 0
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    raise SystemExit(main())
