"""A2A 协议基类:消息定义 + 代理基类 + MCP 调用桥"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.mcp.tools import registry

logger = logging.getLogger(__name__)


@dataclass
class A2AMessage:
    """代理间通信的统一消息体(任务分发/结果回传共用)"""

    sender: str
    recipient: str
    task: str  # 任务类型,如 generate_plan / screen_allergens / analyze_intake
    payload: Dict[str, Any] = field(default_factory=dict)
    msg_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    ts: float = field(default_factory=time.time)

    def reply(self, sender: str, **payload) -> "A2AMessage":
        return A2AMessage(sender=sender, recipient=self.sender, task=self.task, payload=payload)


@dataclass
class AgentResult:
    """代理执行结果(供编排器聚合)"""

    agent: str
    ok: bool
    answer: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None


class A2AAgent:
    """子代理基类:声明名字/职责,统一封装 MCP 工具调用与执行日志"""

    name: str = "A2AAgent"
    description: str = ""
    allowed_tools: List[str] = []  # 空表示不限制

    def __init__(self, llm: Any = None) -> None:
        self.llm = llm
        self._trace: List[Dict[str, Any]] = []

    # ------------------------------------------------------------- MCP 桥
    def call_tool(self, tool_name: str, **arguments) -> Dict[str, Any]:
        """经注册表调用 MCP 工具,并记录调用轨迹(可观测性)"""
        if self.allowed_tools and tool_name not in self.allowed_tools:
            result = {
                "ok": False,
                "error": f"{self.name} 无权调用工具 {tool_name}(越权防护)",
                "allowed": self.allowed_tools,
            }
        else:
            result = registry.call(tool_name, **arguments)
        self._trace.append({"agent": self.name, "tool": tool_name, "arguments": arguments, "ok": result.get("ok", False)})
        return result

    @property
    def trace(self) -> List[Dict[str, Any]]:
        return list(self._trace)

    def reset_trace(self) -> None:
        self._trace = []

    # ------------------------------------------------------------- 执行入口
    def handle(self, message: A2AMessage) -> A2AMessage:
        """处理一条 A2A 消息并回复(子类实现 _run)"""
        self.reset_trace()
        try:
            result = self._run(message)
        except Exception as exc:  # pragma: no cover
            logger.exception("%s 处理消息失败", self.name)
            result = AgentResult(agent=self.name, ok=False, error=str(exc))
        return message.reply(self.name, result=_asdict(result))

    def _run(self, message: A2AMessage) -> AgentResult:  # pragma: no cover
        raise NotImplementedError


def _asdict(r: AgentResult) -> Dict[str, Any]:
    return {
        "agent": r.agent,
        "ok": r.ok,
        "answer": r.answer,
        "data": r.data,
        "tool_calls": r.tool_calls,
        "error": r.error,
    }
