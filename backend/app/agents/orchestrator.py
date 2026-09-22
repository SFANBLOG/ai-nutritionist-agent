"""A2A 主助手编排器

蓝图对应:第五章 5.2 节 —— 主助手接收用户消息:
  ① intent.route() 识别 9 类意图并选定子代理
  ② 简单任务:一次 A2A 消息直达子代理
  ③ 复杂任务(膳食计划):多步协作链
       DietAgent 出方案 → AllergyAgent 过敏筛查(剔除+替换)→ 汇总
  ④ 聚合各代理 answer/tool_calls 返回,供 SSE/对话接口消费
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from app.agents.a2a.analysis_agent import AnalysisAgent
from app.agents.a2a.allergy_agent import AllergyAgent
from app.agents.a2a.base import A2AMessage, AgentResult
from app.agents.a2a.diet_agent import DietAgent
from app.agents.intent import route
from app.agents.llm import get_chat_llm
from app.services import chat_memory

logger = logging.getLogger(__name__)

DISCLAIMER = "\n\n> 本内容由 AI 营养师助手生成,仅供健康管理参考,不能替代医疗诊断。"


class NutritionOrchestrator:
    """主助手:意图路由 + A2A 子代理调度"""

    def __init__(self, llm: Any = None) -> None:
        self.llm = llm if llm is not None else get_chat_llm()
        self.diet_agent = DietAgent(llm=self.llm)
        self.allergy_agent = AllergyAgent(llm=self.llm)
        self.analysis_agent = AnalysisAgent(llm=self.llm)
        self._agents = {
            self.diet_agent.name: self.diet_agent,
            self.allergy_agent.name: self.allergy_agent,
            self.analysis_agent.name: self.analysis_agent,
        }

    # ------------------------------------------------------------- 工具方法
    def _ask(self, agent_name: str, task: str, **payload) -> AgentResult:
        agent = self._agents[agent_name]
        msg = A2AMessage(sender="Orchestrator", recipient=agent_name, task=task, payload=payload)
        reply = agent.handle(msg)
        r = reply.payload.get("result", {})
        return AgentResult(
            agent=r.get("agent", agent_name),
            ok=r.get("ok", False),
            answer=r.get("answer", ""),
            data=r.get("data", {}),
            tool_calls=r.get("tool_calls", []),
            error=r.get("error"),
        )

    # ------------------------------------------------------------- 主入口
    def handle(self, text: str, user_id: Optional[int] = None) -> Dict[str, Any]:
        """处理一条用户消息,返回 {intent, agent, answer, steps, tool_calls, context_turns}"""
        # 短期记忆:取会话上下文(蓝图 3.3,供多轮指代消解/LLM 增强)
        session_key = f"user:{user_id}" if user_id is not None else "anonymous"
        context = chat_memory.get_context(session_key)
        routing = route(text, llm=self.llm)
        intent = routing["intent"]
        params = routing["params"]
        steps: List[str] = [f"意图识别 → {routing['intent_label']}({intent}) → {routing['agent']}"]
        tool_calls: List[Dict[str, Any]] = []

        def collect(*results: AgentResult) -> None:
            for r in results:
                tool_calls.extend(r.tool_calls or [])

        # ---- 意图 → 任务链映射
        if intent == "meal_plan":
            result = self._plan_with_screening(user_id, params, steps, text)
            collect(result)
            answer = result.answer
            # 长期记忆:方案落库 diet_plans
            if user_id is not None and result.ok and result.data.get("plan"):
                plan_id = chat_memory.save_diet_plan(
                    user_id, result.data["plan"], needs=result.data.get("needs")
                )
                if plan_id:
                    steps.append(f"记忆落库: diet_plans#{plan_id}")
        elif intent == "allergy_check":
            r1 = self._ask("AllergyAgent", "check_food", user_id=user_id, food_name=_extract_food_mention(text))
            collect(r1)
            answer = r1.answer or r1.error or "过敏检测完成。"
            steps.append("AllergyAgent: query_allergens → check_food_allergen")
        elif intent == "nutrition_query":
            r1 = self._ask("DietAgent", "query_food", food_name=_extract_food_mention(text))
            collect(r1)
            answer = r1.answer
            steps.append("DietAgent: query_nutrition_database")
        elif intent == "ingredient_query":
            r1 = self._ask("DietAgent", "query_ingredient", ingredient_name=_extract_food_mention(text))
            collect(r1)
            answer = r1.answer
            steps.append("DietAgent: query_ingredients")
        elif intent == "diet_record":
            foods = _extract_foods(text)
            meal_type = _infer_meal_type(text)
            r1 = self._ask("AnalysisAgent", "record_meal", user_id=user_id, meal_type=meal_type, foods=foods)
            collect(r1)
            answer = r1.answer or r1.error or "未识别到食物名称,请补充。"
            steps.append(f"AnalysisAgent: record_diet({meal_type}, {foods})")
        elif intent == "nutrition_analysis":
            days = params.get("date_range", 7)
            r1 = self._ask("AnalysisAgent", "analyze_intake", user_id=user_id, date_range=days)
            collect(r1)
            answer = r1.answer or r1.error
            steps.append("AnalysisAgent: analyze_nutrition")
            # 长期记忆:分析结果快照落库 nutrition_analysis
            if user_id is not None and r1.ok and r1.data.get("日均摄入"):
                from datetime import date as _d, timedelta as _td

                snap_id = chat_memory.save_nutrition_analysis(
                    user_id=user_id,
                    date_from=_d.today() - _td(days=days - 1),
                    date_to=_d.today(),
                    days=r1.data.get("统计区间(天)", days),
                    avg_intake=r1.data.get("日均摄入", {}),
                    targets=r1.data.get("日均目标", {}),
                    compliance=r1.data.get("达标率(%)", {}),
                    conclusion=r1.data.get("结论", ""),
                )
                if snap_id:
                    steps.append(f"记忆落库: nutrition_analysis#{snap_id}")
        elif intent == "body_metrics":
            r1 = self._ask("AnalysisAgent", "query_metrics", user_id=user_id)
            collect(r1)
            answer = r1.answer or r1.error
            steps.append("AnalysisAgent: query_body_metrics")
        elif intent == "health_goal":
            r1 = self._ask("AnalysisAgent", "query_goal", user_id=user_id)
            collect(r1)
            answer = r1.answer or r1.error
            steps.append("AnalysisAgent: query_health_goal")
        elif intent == "meal_photo":
            r1 = self._ask("AnalysisAgent", "recognize_photo", image_url="")
            collect(r1)
            answer = r1.answer or "请上传餐食照片后重试。"
            steps.append("AnalysisAgent: meal_photo_recognition")
        else:  # general 综合营养:营养问答 + 目标联动的组合
            food = _extract_food_mention(text)
            parts: List[str] = []
            if food:
                r1 = self._ask("DietAgent", "query_food", food_name=food)
                collect(r1)
                parts.append(r1.answer)
                steps.append("DietAgent: query_nutrition_database")
            if user_id is not None:
                r2 = self._ask("AnalysisAgent", "query_goal", user_id=user_id)
                collect(r2)
                if r2.answer:
                    parts.append(r2.answer)
                steps.append("AnalysisAgent: query_health_goal")
            answer = "\n".join(p for p in parts if p) or (
                "我可以帮你:生成膳食计划、查食物营养、排查过敏原、记录与分析饮食。请描述你的需求。"
            )

        full_answer = answer + DISCLAIMER
        # 短期记忆:写入本轮对话(用户 + 助手)
        chat_memory.remember_turn(session_key, text, full_answer)
        return {
            "intent": intent,
            "intent_label": routing["intent_label"],
            "agent": routing["agent"],
            "params": params,
            "answer": full_answer,
            "steps": steps,
            "tool_calls": tool_calls,
            "context_turns": len(context) // 2,  # 本轮之前的历史轮数
        }

    # ----------------------------------------------------- 复杂任务:方案+筛查链
    def _plan_with_screening(
        self, user_id: Optional[int], params: Dict[str, Any], steps: List[str], text: str
    ) -> AgentResult:
        goal = _infer_goal(text)
        r1 = self._ask(
            "DietAgent", "generate_plan",
            user_id=user_id, goal=goal, calories=params.get("calories"), days=params.get("days", 1),
        )
        steps.append("DietAgent: nutrition_model → diet_plan_engine")
        if not r1.ok:
            return r1
        plan = r1.data.get("plan") or {}
        # 过敏前置筛查(蓝图 5.2:生成方案后必经 AllergyAgent 排查)
        r2 = self._ask("AllergyAgent", "screen_plan", user_id=user_id, plan=plan)
        collect = r2.tool_calls or []
        steps.append(f"AllergyAgent: query_allergens → check_food_allergen ×{len(collect)}")
        answer = r1.answer
        if r2.ok and r2.data.get("removed"):
            removed = r2.data["removed"]
            answer += (
                f"\n\n过敏筛查:已剔除 {len(removed)} 道风险菜品("
                + "；".join(f"{d['菜品']} 含 {'、'.join(d['命中过敏原'])}" for d in removed[:3])
                + ")并给出替代建议。"
            )
        if r2.ok and r2.data.get("consult"):
            answer += "\n检测到多重过敏,建议转接真人营养师复核方案。"
        merged = AgentResult(agent="DietAgent+AllergyAgent", ok=True, answer=answer,
                             data={"plan": plan, "needs": r1.data.get("needs"), "screening": r2.data})
        merged.tool_calls = (r1.tool_calls or []) + collect
        return merged


# ------------------------------------------------------------------ 话术抽取(规则)
_FOOD_HINTS = [
    "鸡蛋", "鸡胸肉", "三文鱼", "虾", "糙米", "燕麦", "白粥", "西兰花", "菠菜", "牛奶", "酸奶",
    "豆腐", "花生", "核桃", "苹果", "牛油果", "红薯", "蛋糕", "米饭", "红烧肉", "清蒸鱼",
    "番茄炒蛋", "全麦面包", "乳糖",
]


def _extract_food_mention(text: str) -> str:
    for f in _FOOD_HINTS:
        if f in (text or ""):
            return f
    return ""


def _extract_foods(text: str) -> List[str]:
    found = [f for f in _FOOD_HINTS if f in (text or "")]
    return found or []


def _infer_meal_type(text: str) -> str:
    t = text or ""
    if any(k in t for k in ("早餐", "早上", "早饭")):
        return "breakfast"
    if any(k in t for k in ("午餐", "中午", "午饭")):
        return "lunch"
    if any(k in t for k in ("晚餐", "晚上", "晚饭", "夜里")):
        return "dinner"
    return "snack"


def _infer_goal(text: str) -> str:
    t = text or ""
    if any(k in t for k in ("减脂", "减肥", "减重", "瘦")):
        return "减脂"
    if any(k in t for k in ("增肌", "练", "壮")):
        return "增肌"
    if any(k in t for k in ("血糖", "控糖", "糖尿")):
        return "控糖"
    return "维持"


_orchestrator: Optional[NutritionOrchestrator] = None


def get_orchestrator() -> NutritionOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = NutritionOrchestrator()
    return _orchestrator
