"""AnalysisAgent:营养分析子代理

蓝图对应:第五章 —— 负责饮食记录、体测查询、健康目标、餐食识别与
一段时间内的营养摄入达标分析。
"""
from __future__ import annotations

from typing import Any, Dict

from app.agents.a2a.base import A2AAgent, A2AMessage, AgentResult
from app.agents.llm import chat_text

_SYSTEM = (
    "你是营养师助手中的营养分析子代理。基于给到的摄入统计与目标数据,"
    "用中文向用户报告达标情况并给出可执行的小调整(具体到食物与克数)。"
    "回答控制在 150 字以内,结尾附一句:本建议仅供健康管理参考,不能替代医疗诊断。"
)


class AnalysisAgent(A2AAgent):
    name = "AnalysisAgent"
    description = "饮食记录、体测/目标查询、餐食识别与营养达标分析"
    allowed_tools = [
        "record_diet",
        "query_body_metrics",
        "query_health_goal",
        "meal_photo_recognition",
        "analyze_nutrition",
    ]

    def _run(self, message: A2AMessage) -> AgentResult:
        task = message.task
        payload = message.payload
        handlers = {
            "record_meal": self._record_meal,
            "query_metrics": self._query_metrics,
            "query_goal": self._query_goal,
            "recognize_photo": self._recognize_photo,
            "analyze_intake": self._analyze_intake,
        }
        handler = handlers.get(task)
        if handler is None:
            return AgentResult(agent=self.name, ok=False, error=f"未知任务: {task}")
        return handler(payload)

    # ------------------------------------------------------------- 饮食记录
    def _record_meal(self, payload: Dict[str, Any]) -> AgentResult:
        res = self.call_tool(
            "record_diet",
            user_id=payload.get("user_id"),
            action="record",
            meal_type=payload.get("meal_type"),
            foods=payload.get("foods"),
            date=payload.get("date"),
        )
        answer = ""
        if res.get("ok"):
            est = res.get("本餐营养估算", {})
            answer = (
                f"已记录{payload.get('meal_type', '')}:{ '、'.join(payload.get('foods', []))}。"
                f"本餐估算约 {est.get('热量', 0)} kcal,蛋白质 {est.get('蛋白质', 0)}g。"
            )
        return AgentResult(agent=self.name, ok=bool(res.get("ok")), answer=answer,
                           data=res, tool_calls=self.trace, error=res.get("error"))

    # ------------------------------------------------------------- 体测查询
    def _query_metrics(self, payload: Dict[str, Any]) -> AgentResult:
        res = self.call_tool("query_body_metrics", user_id=payload.get("user_id"),
                             date_range=payload.get("date_range", 90))
        data = res if res.get("ok") else {}
        answer = chat_text(self.llm, _SYSTEM, f"用户体测数据:{data}。请解读 BMI 与趋势。") or (
            f"BMI {data.get('BMI')},基础代谢约 {data.get('BMR(kcal/日)')} kcal,"
            f"建议每日热量 {data.get('目标热量(kcal/日)')} kcal。本建议仅供健康管理参考。"
            if data else str(res.get("error"))
        )
        return AgentResult(agent=self.name, ok=bool(res.get("ok")), answer=answer,
                           data=data, tool_calls=self.trace, error=res.get("error"))

    # ------------------------------------------------------------- 健康目标
    def _query_goal(self, payload: Dict[str, Any]) -> AgentResult:
        res = self.call_tool("query_health_goal", user_id=payload.get("user_id"))
        goals = res.get("健康目标", []) if res.get("ok") else []
        answer = f"当前健康目标:{ '、'.join(goals)}。" if goals else str(res.get("error", "未查询到目标"))
        return AgentResult(agent=self.name, ok=bool(res.get("ok")), answer=answer,
                           data=res, tool_calls=self.trace, error=res.get("error"))

    # ------------------------------------------------------------- 餐食识别
    def _recognize_photo(self, payload: Dict[str, Any]) -> AgentResult:
        res = self.call_tool("meal_photo_recognition", image_url=payload.get("image_url", ""))
        answer = res.get("提示", "") if not res.get("识别结果") else str(res.get("识别结果"))
        return AgentResult(agent=self.name, ok=bool(res.get("ok")), answer=answer,
                           data=res, tool_calls=self.trace, error=res.get("error"))

    # ------------------------------------------------------------- 营养分析
    def _analyze_intake(self, payload: Dict[str, Any]) -> AgentResult:
        res = self.call_tool(
            "analyze_nutrition",
            user_id=payload.get("user_id"),
            date_range=payload.get("date_range", 7),
            nutrients=payload.get("nutrients"),
        )
        data = res if res.get("ok") else {}
        answer = chat_text(
            self.llm, _SYSTEM,
            f"近{payload.get('date_range', 7)}天营养分析:{ {k: data.get(k) for k in ('日均摄入', '达标率(%)', '结论')} }。请给出改进建议。",
        ) or (data.get("结论") or res.get("提示") or str(res.get("error")))
        return AgentResult(agent=self.name, ok=bool(res.get("ok")), answer=answer,
                           data=data, tool_calls=self.trace, error=res.get("error"))
