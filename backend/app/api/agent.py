"""A2A 智能体对话接口

POST   /agent/chat          自然语言消息 → 意图路由 → 子代理协作 → 聚合回答(限流)
POST   /agent/chat/stream   SSE 流式对话:meta → delta(打字机) → done
POST   /agent/intent/route  仅做意图路由(调试/前端预分流用)
GET    /agent/memory        记忆概览:短期会话统计 + 长期(计划/分析快照/近7天饮食)
DELETE /agent/memory/session 清空当前用户短期记忆
"""
from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agents.intent import route
from app.agents.orchestrator import get_orchestrator
from app.core.rate_limit import rate_limit_chat
from app.core.security import get_current_user
from app.models.user import User
from app.services import chat_memory

router = APIRouter(prefix="/agent", tags=["A2A 智能体"])


class ChatRequest(BaseModel):
    message: str = Field(description="用户自然语言消息", min_length=1, max_length=2000)


class ChatResponse(BaseModel):
    intent: str
    intent_label: str
    agent: str
    answer: str
    steps: list
    tool_calls: list
    context_turns: int = 0  # 本轮之前的会话历史轮数(短期记忆)


@router.post("/chat", response_model=ChatResponse, summary="对话式营养助手(A2A 编排,限流)")
def chat(req: ChatRequest, current_user: User = Depends(rate_limit_chat)):
    result = get_orchestrator().handle(req.message, user_id=current_user.id)
    return result


def _sse(event: str, data: dict) -> str:
    """封装一条 SSE 帧"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat/stream", summary="SSE 流式对话(打字机)")
async def chat_stream(
    req: ChatRequest,
    current_user: User = Depends(rate_limit_chat),
):
    """编排器在线程池执行(同步 LLM/MCP),答案分块经 SSE 推送:
    meta(路由结果) → delta(逐段答案) → done(全文);异常 → error
    """
    orch = get_orchestrator()

    async def event_source() -> AsyncIterator[str]:
        try:
            result = await run_in_threadpool(orch.handle, req.message, user_id=current_user.id)
        except Exception as exc:  # pragma: no cover
            yield _sse("error", {"message": f"服务异常: {exc}"})
            return
        yield _sse(
            "meta",
            {
                "intent": result["intent"],
                "intent_label": result["intent_label"],
                "agent": result["agent"],
                "steps": result["steps"],
                "tool_calls": result["tool_calls"],
                "context_turns": result.get("context_turns", 0),
            },
        )
        answer = result["answer"]
        step = 14  # 每帧约 14 字,兼顾流畅度与帧数
        for i in range(0, len(answer), step):
            yield _sse("delta", {"text": answer[i : i + step]})
            await asyncio.sleep(0.03)
        yield _sse("done", {"answer": answer})

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.post("/intent/route", summary="意图路由(调试)")
def intent_route(req: ChatRequest, current_user: User = Depends(get_current_user)):
    return route(req.message)


@router.get("/memory", summary="记忆概览(短期统计 + 长期落库数据)")
def memory_overview(
    days: int = 7,
    current_user: User = Depends(get_current_user),
):
    return {
        "short_term": chat_memory.short_term_stats(),
        "session_turns": len(chat_memory.get_context(f"user:{current_user.id}")) // 2,
        "diet_plans": chat_memory.list_diet_plans(current_user.id),
        "latest_analysis": chat_memory.latest_analysis(current_user.id),
        "recent_meals": chat_memory.meal_records_summary(current_user.id, days=days),
    }


@router.delete("/memory/session", summary="清空当前用户短期记忆")
def clear_session_memory(current_user: User = Depends(get_current_user)):
    chat_memory.clear_session(f"user:{current_user.id}")
    return {"ok": True, "message": "短期记忆已清空(长期记忆保留)"}
