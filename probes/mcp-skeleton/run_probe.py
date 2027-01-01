# -*- coding: utf-8 -*-
"""MCP 引擎层骨架验收探针：本地真实 stdio 进程 + 真实工具调用。

- 起一个真实 server 子进程（``python -m app.mcp_server.server --transport stdio``）；
- 走 MCP 客户端握手 initialize → tools/list → 每个工具各一次真实 tools/call；
- 输入输出全部存档 JSON 到 probes/mcp-skeleton/（验收尺①，可复查）。

用法（仓库根）：
    python -X utf8 probes/mcp-skeleton/run_probe.py

零 LLM 调用；夹具为明显造出来的样例文本（禁真实规则名约定）。
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ARCHIVE_DIR = Path(__file__).resolve().parent

# 明显造出来的样例合同（不指向任何真实语料）
SAMPLE_CONTRACT = (
    "样例服务协议（探针夹具）\n"
    "一、付款：样例付款期限为30天。\n"
    "二、变更：样例付款期限为7天（以补充协议为准）。\n"
    "三、解除：解除条件：____（双方协商）。"
    "四、生效：本协议自双方盖章之日起生效。\n"
)

QUOTE_TO_ANCHOR = "样例付款期限为30天"


async def run() -> dict:
    import sys as _sys

    py = _sys.executable
    params = StdioServerParameters(
        command=py,
        args=["-X", "utf8", "-m", "app.mcp_server.server", "--transport", "stdio"],
        cwd=str(Path(__file__).resolve().parents[2]),
    )
    transcript: dict = {
        "probe": "mcp-skeleton",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "server_command": [params.command, *params.args],
        "steps": [],
    }

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            transcript["steps"].append({
                "step": "initialize",
                "server_info": {
                    "name": getattr(init.server_info, "name", None),
                    "version": getattr(init.server_info, "version", None),
                },
                "protocol_version": str(init.protocol_version),
            })

            tools = await session.list_tools()
            transcript["steps"].append({
                "step": "tools/list",
                "tools": [t.name for t in tools.tools],
            })

            # 真实调用 1：anchor_quote
            r1 = await session.call_tool(
                "anchor_quote",
                {"payload": {"text": SAMPLE_CONTRACT, "quote": QUOTE_TO_ANCHOR}},
            )
            transcript["steps"].append({
                "step": "tools/call anchor_quote",
                "is_error": bool(r1.is_error),
                "structured_content": _structured(r1),
            })

            # 真实调用 2：semantic_gate_l1（空白占位 → 预期 reject）
            gate_start = SAMPLE_CONTRACT.find("解除条件")
            r2 = await session.call_tool(
                "semantic_gate_l1",
                {"payload": {"text": SAMPLE_CONTRACT, "start": gate_start,
                             "end": gate_start + 4}},
            )
            transcript["steps"].append({
                "step": "tools/call semantic_gate_l1",
                "is_error": bool(r2.is_error),
                "structured_content": _structured(r2),
            })

            # 真实调用 3：scan_consistency（30天 vs 7天冲突 → 预期 1 条发现）
            r3 = await session.call_tool(
                "scan_consistency",
                {"payload": {"text": SAMPLE_CONTRACT}},
            )
            transcript["steps"].append({
                "step": "tools/call scan_consistency",
                "is_error": bool(r3.is_error),
                "structured_content": _structured(r3),
            })

    transcript["finished_at"] = datetime.now(timezone.utc).isoformat()
    transcript["verdict"] = _verdict(transcript)
    return transcript


def _structured(result) -> dict | None:
    """提取 structured_content（工具返回过 contract schema 后的产物；
    v2 SDK 属性为 snake_case，兼容旧 camelCase）。"""
    sc = getattr(result, "structured_content", None)
    if sc is None:
        sc = getattr(result, "structuredContent", None)
    if sc is None:
        return None
    return sc if isinstance(sc, dict) else sc.model_dump()


def _verdict(t: dict) -> str:
    """机械判据：3 工具在 tools/list 出现 + 3 次调用全部 is_error=False
    + anchor verified + gate reject + scan 至少 1 条发现。"""
    names = next((s["tools"] for s in t["steps"] if s["step"] == "tools/list"), [])
    need = {"anchor_quote", "semantic_gate_l1", "scan_consistency"}
    if not need.issubset(set(names)):
        return "FAIL: tools/list 缺工具"
    calls = [s for s in t["steps"] if s["step"].startswith("tools/call")]
    if len(calls) != 3 or any(c["is_error"] for c in calls):
        return "FAIL: 调用出错"
    a = calls[0]["structured_content"] or {}
    g = calls[1]["structured_content"] or {}
    s = calls[2]["structured_content"] or {}
    if a.get("verification") != "verified" or not a.get("evidence_id"):
        return "FAIL: anchor 未 verified 或无 evidence_id"
    if g.get("verdict") != "reject":
        return "FAIL: gate 未按预期 reject"
    if not s.get("findings"):
        return "FAIL: scan 无发现"
    return "PASS"


def main() -> int:
    transcript = asyncio.run(run())
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = ARCHIVE_DIR / f"transcript-{ts}.json"
    out.write_text(
        json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"transcript -> {out}")
    print(f"verdict: {transcript['verdict']}")
    return 0 if transcript["verdict"].startswith("PASS") else 1


if __name__ == "__main__":
    sys.exit(main())
