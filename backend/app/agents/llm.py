"""共享 LLM 工厂:各 Agent 统一从这里取 ChatOpenAI 实例

未配置 Key 时返回 None,调用方须走规则引擎兜底(与 workflow.py 行为一致)。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

_llm_cache: Dict[Any, Any] = {}


def get_chat_llm(temperature: Optional[float] = None) -> Any:
    """构建(并缓存)ChatOpenAI 实例;不可用时返回 None"""
    key = (settings.LLM_MODEL, temperature)
    if key in _llm_cache:
        return _llm_cache[key]
    if not settings.llm_configured:
        return None
    try:
        from langchain_openai import ChatOpenAI

        llm = ChatOpenAI(
            model=settings.LLM_MODEL,
            api_key=settings.OPENAI_API_KEY,
            base_url=settings.OPENAI_BASE_URL,
            temperature=settings.LLM_TEMPERATURE if temperature is None else temperature,
            timeout=settings.LLM_TIMEOUT,
            max_retries=1,
        )
        _llm_cache[key] = llm
        return llm
    except Exception as exc:  # pragma: no cover
        logger.warning("LLM 初始化失败: %s", exc)
        return None


def chat_text(llm: Any, system_prompt: str, user_prompt: str) -> Optional[str]:
    """统一 LLM 调用封装,失败返回 None"""
    if llm is None:
        return None
    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        resp = llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])
        content = getattr(resp, "content", "")
        if isinstance(content, list):
            content = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        return (content or "").strip() or None
    except Exception as exc:
        logger.warning("LLM 调用失败,使用兜底: %s", exc)
        return None
