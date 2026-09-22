"""MCP Server(FastAPI 路由)

把 13 个营养工具以 HTTP 端点的形式暴露出去,等价于 MCP 协议的
tools/list 与 tools/call 两个核心方法:
  GET  /mcp/tools            工具发现(可按 owner Agent 过滤)
  GET  /mcp/tools/openai     导出 OpenAI Function Calling schema(供 LLM 绑定)
  POST /mcp/tools/call       统一调用入口 {tool, arguments}
真实部署为独立 MCP 服务时,仅需把 registry 换装为 mcp SDK 的
Server 实例(@server.tool 装饰),业务函数零改动。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.mcp.tools import registry

router = APIRouter(prefix="/mcp", tags=["MCP 工具层"])


class ToolCallRequest(BaseModel):
    tool: str = Field(description="工具名,如 query_nutrition_database")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="工具参数(JSON)")


@router.get("/tools", summary="工具发现(tools/list)")
def list_tools(owner: Optional[str] = None):
    tools = registry.list_tools(owner)
    return {
        "count": len(tools),
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "owner": t.owner,
                "source": t.source,
                "parameters": t.parameters,
            }
            for t in tools
        ],
    }


@router.get("/tools/openai", summary="导出 OpenAI Function Calling schema")
def openai_schema(owner: Optional[str] = None):
    return {"tools": registry.to_openai_tools(owner)}


@router.post("/tools/call", summary="工具调用(tools/call)")
def call_tool(req: ToolCallRequest):
    if registry.get(req.tool) is None:
        raise HTTPException(status_code=404, detail=f"未知工具: {req.tool}")
    return registry.call(req.tool, **req.arguments)
