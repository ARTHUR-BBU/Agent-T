# -*- coding: utf-8 -*-
"""MCP 引擎层骨架 server：stdio（本地 agent）+ HTTP（公网预留）两种形态。

用法：
- stdio：``python -m app.mcp_server.server --transport stdio``
- HTTP：``python -m app.mcp_server.server --transport http --port 8410``

鉴权口径：
- stdio 无需 token（本地子进程，与本地用户同一信任边界）；
- HTTP 强制 Bearer token，环境变量 ``AGENT_T_MCP_TOKEN``，**未配置拒绝启动**
  （fail-closed，同 app/auth.py 肉饼审计纪律：认证静默失效=公网裸奔）。
  token 只存服务端环境变量，不进代码、不用任何前端可见前缀。

零 LLM 调用：三个工具均为确定性引擎逻辑封装，不产生 API 费用。
"""
from __future__ import annotations

import argparse
import os
import secrets
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mcp.server.mcpserver import MCPServer

from app.mcp_server.contract import (
    AnchorQuoteInput,
    AnchorQuoteOutput,
    ConsistencyScanInput,
    ConsistencyScanOutput,
    SemanticGateInput,
    SemanticGateOutput,
)
from app.mcp_server.engine_tools import anchor_quote, scan_consistency, semantic_gate_l1

# token 环境变量名（服务端专用；禁 NEXT_PUBLIC/VITE 类前端可见前缀）
TOKEN_ENV = "AGENT_T_MCP_TOKEN"
# 探活路径不设防（无业务数据）
_HEALTH_PATH = "/health"

SERVER_NAME = "agent-t-engine"
SERVER_VERSION = "0.1.0"


def build_server() -> MCPServer:
    """组装 MCPServer：注册三个引擎层判定工具（返回值过 contract schema）。"""
    server = MCPServer(
        name=SERVER_NAME,
        title="Agent-T 引擎层判定工具（骨架）",
        instructions=(
            "合同审查引擎层只读工具集：摘句锚定/证据坐标校验、语义闸 L1 三档判定、"
            "条款间一致性扫描。全部为确定性规则逻辑，零 LLM 调用。"
            "输入 docx/text 的纯文本形态，输出结构化判定结果。"
        ),
        version=SERVER_VERSION,
    )

    @server.tool(
        name="anchor_quote",
        description="摘句锚定/证据坐标校验：在合同原文中定位摘句起止坐标，"
        "返回核验态（verified/ambiguous/missing）+ 文档版本指纹 + 稳定证据 ID。",
    )
    def tool_anchor_quote(payload: AnchorQuoteInput) -> AnchorQuoteOutput:
        return anchor_quote(payload)

    @server.tool(
        name="semantic_gate_l1",
        description="语义闸 L1 三档判定：给定一段命中坐标，判其形态上能否作证据"
        "（reject=确定非证据 / low_conf=标题形态降置信 / pass=正文正常）。零 LLM。",
    )
    def tool_semantic_gate_l1(payload: SemanticGateInput) -> SemanticGateOutput:
        return semantic_gate_l1(payload)

    @server.tool(
        name="scan_consistency",
        description="条款间一致性扫描：找出同一事项在不同条款中期限数值互斥的"
        "冲突（观察素材，不下发档位）。主题以稳定不透明 topic_id 标识。",
    )
    def tool_scan_consistency(payload: ConsistencyScanInput) -> ConsistencyScanOutput:
        return scan_consistency(payload)

    return server


def _load_token() -> str:
    """逐请求读取 token 环境变量（运行时可改）；启动校验在 run_http 里做。"""
    return os.environ.get(TOKEN_ENV, "")


class BearerTokenMiddleware(BaseHTTPMiddleware):
    """Bearer token 鉴权（/health 豁免；逐请求读环境变量，重启生效）。"""

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.url.path == _HEALTH_PATH:
            return await call_next(request)
        expected = _load_token()
        header = request.headers.get("Authorization", "")
        if header.startswith("Bearer ") and secrets.compare_digest(
            header[7:], expected
        ):
            return await call_next(request)
        return JSONResponse(
            {"error": "unauthorized", "detail": "缺少或无效的 Bearer token"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )


async def _health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": SERVER_NAME})


def build_http_app(host: str = "127.0.0.1", port: int = 8410) -> "Starlette":
    """HTTP 形态：streamable-http app + Bearer 鉴权 + /health 探活。"""
    token = _load_token()
    if not token:
        raise RuntimeError(
            f"HTTP 形态要求配置 {TOKEN_ENV}（Bearer token）。未配置即拒绝启动"
            "（fail-closed）：静默无鉴权等于把判定入口裸奔给公网。"
        )
    server = build_server()
    app = server.streamable_http_app(stateless_http=True)
    app.add_middleware(BearerTokenMiddleware)
    from starlette.routing import Route

    app.routes.append(Route(_HEALTH_PATH, _health, methods=["GET"]))
    # host/port 仅供 uvicorn 启动用（run_http 里传入），此处留参数签名对齐
    _ = host, port
    return app


def run_http(host: str, port: int) -> None:
    import uvicorn

    app = build_http_app(host=host, port=port)
    uvicorn.run(app, host=host, port=port, log_level="info")


def main() -> None:
    parser = argparse.ArgumentParser(description="Agent-T MCP 引擎层骨架 server")
    parser.add_argument(
        "--transport", choices=("stdio", "http"), default="stdio",
        help="stdio=本地 agent 子进程调用；http=streamable-http（需 AGENT_T_MCP_TOKEN）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP 绑定地址")
    parser.add_argument("--port", type=int, default=8410, help="HTTP 端口（默认 8410，避开生产 8000）")
    args = parser.parse_args()
    if args.transport == "stdio":
        build_server().run("stdio")
    else:
        run_http(args.host, args.port)


if __name__ == "__main__":
    main()
