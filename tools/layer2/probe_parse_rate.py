# -*- coding: utf-8 -*-
"""卡 B 层 2-S2 C4 自检探针（自检 7；不进 CI，本地手动跑）。

批量调用解析失败率实测：判定服务真实 Key 连跑 5 个迷你卷（串行，并发=1），
逐卷记录：首次输出结构合法=ok / 重问后合法=retry_ok / 仍败=parse_failed。
解析零件复用现行 C4 形态（scorecard._loads_lenient 尾逗号容错，
tests/test_scorecard.py::test_parse_model_payload_tolerates_trailing_comma
同款，不新造）。

预登记上限：parse_failed ≥2/5 判超限——处置=把失败卷拆成单卷逐个重试一批
（每批 ≤5，串行），复测仍超限则如实上报（不平均不掉账）。

用法：python -X utf8 tools/layer2/probe_parse_rate.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))  # 脚本目录在 tools/layer2，app 包在仓库根
ARCHIVE = REPO / "probes" / "layer2-s2"

CASES = [
    ("procurement", "第一条 标的：办公设备一批。\n第二条 付款方式：验收合格后支付。\n第三条 验收：货到七日内验收。"),
    ("lease", "第一条 出租人将房屋出租给承租人居住。\n第二条 租金每月五千元，押金两个月。\n第三条 租期一年。"),
    ("technical_service", "第一条 服务内容：设备巡检。\n第二条 服务期限：\n第三条 费用：每年五万元。"),
    ("nda", "甲方与乙方就合作项目达成保密约定。\n保密范围：合作期间知悉的商业信息。\n保密期限：三年。"),
    ("procurement", "第一条 标的：服务器一批。\n第二条 违约：逾期每日千分之一违约金。\n第三条 争议：提交仲裁。"),
]

THRESHOLD = 2  # 预登记上限：parse_failed ≥2/5 判超限


def _load_env() -> None:
    """读主仓 .env 进 os.environ（只读不打印；与真实入口同一来源）。"""
    env_file = Path(r"F:\合同审查Agent\Agent-T\.env")
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def main() -> int:

    from app.services import llm_ask, model_judgment as mj
    from app.services.checklist import load_checklist, run_checklist
    from app.services.fact_inventory import build_fact_inventory

    _load_env()
    if not (llm_ask._deepseek_key() or llm_ask._zhipu_key() or llm_ask._xai_key()):
        print("NO_KEY")
        return 2
    rows = []
    failures = 0
    for idx, (category, text) in enumerate(CASES, start=1):
        cfg = load_checklist(category)
        engine = run_checklist(text, category, configuration=cfg)
        inv = build_fact_inventory(text, engine["items"], cfg)
        t0 = time.time()
        out = mj.run_model_judgment(
            text=text, fact_inventory=inv, items=[], category=category,
            rule_version_hash="probe", user_requirements="")
        took = round(time.time() - t0, 1)
        if out is None:
            rows.append({"case": idx, "outcome": "no_inventory", "seconds": took})
            continue
        outcome = "parse_failed" if out.get("degraded") else (
            "retry_ok" if out["counters"]["schema_rejected_retry"] else "ok")
        quote_flags = sum(1 for i in out["items"] if i.get("quote_mismatch"))
        rows.append({"case": idx, "outcome": outcome, "seconds": took,
                     "tier": out.get("tier"), "degraded": out.get("degraded"),
                     "degrade_reason": out.get("degrade_reason"),
                     "quote_mismatch_items": quote_flags,
                     "counters": out["counters"]})
        if outcome == "parse_failed":
            failures += 1
        print(f"case {idx}: {outcome} ({took}s) tier={out.get('tier')} "
              f"reason={out.get('degrade_reason')}")
    over = failures >= THRESHOLD
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    out_file = ARCHIVE / f"c4-parse-rate-{stamp}.json"
    out_file.write_text(json.dumps({
        "cases": len(CASES), "parse_failed": failures,
        "threshold": THRESHOLD, "over_limit": over, "rows": rows,
        "note": "解析复用现行 C4 零件（尾逗号容错）；批量=逐卷串行（并发1）",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("存档：", out_file)
    print(f"结果：{failures}/{len(CASES)} parse_failed，上限 {THRESHOLD}，"
          f"{'超限' if over else '未超限'}")
    return 3 if over else 0


if __name__ == "__main__":
    raise SystemExit(main())
