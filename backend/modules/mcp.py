# -*- coding: utf-8 -*-
"""MCP 端点：POST /api/mcp（Streamable HTTP，JSON-RPC 2.0）。

协议与工具实现分别在 `backend/mcp_server.py` / `backend/mcp_service.py`；
这个模块只按项目约定把路由挂进 APIRouter。
"""
from backend.deps import *          # noqa: F401,F403
from fastapi import APIRouter       # noqa: F401

from backend import mcp_server

router = APIRouter()


@router.post("/api/mcp")
async def mcp_post(request: Request):
    return await mcp_server.mcp_http(request)


@router.get("/api/mcp")
def mcp_get():
    """没有服务端主动推送的 SSE 流：按 MCP Streamable HTTP 规范回 405。"""
    return JSONResponse({'detail': 'MCP 端点只接受 POST（JSON-RPC 2.0，无状态）'},
                        status_code=405, headers={'Allow': 'POST'})


@router.delete("/api/mcp")
def mcp_delete():
    """无状态实现，没有可终止的会话。"""
    return JSONResponse({'detail': '无状态 MCP 端点，没有会话可终止'},
                        status_code=405, headers={'Allow': 'POST'})
