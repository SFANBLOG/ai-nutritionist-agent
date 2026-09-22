"""MCP 工具层包

registry: 13 个营养工具的注册表(见 tools.py)
server:   FastAPI 路由,暴露工具发现与调用端点
"""
from app.mcp.tools import MCPTool, MCPToolRegistry, registry  # noqa: F401
