"""A2A(Agent-to-Agent)协作层

蓝图对应:《智能营养师 Agent》第五章 —— 主助手把子任务分发给
DietAgent / AllergyAgent / AnalysisAgent,代理间以统一消息协议通信。

Phase 1 采用进程内消息传递(同契约、零网络开销);
部署为多进程/多机时,把 A2AMessage 换成 HTTP/gRPC 传输即可,代理代码不变。
"""
from app.agents.a2a.base import A2AMessage, A2AAgent, AgentResult  # noqa: F401
from app.agents.a2a.analysis_agent import AnalysisAgent  # noqa: F401
from app.agents.a2a.allergy_agent import AllergyAgent  # noqa: F401
from app.agents.a2a.diet_agent import DietAgent  # noqa: F401
