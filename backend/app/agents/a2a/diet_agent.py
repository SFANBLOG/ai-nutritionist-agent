"""DietAgent:膳食规划子代理

蓝图对应:第五章 —— 负责营养问答、食材查询与膳食方案生成。
生成方案的标准链路(复杂任务):
  ① query_body_metrics(经编排器传入)→ ② nutrition_model 算需求
  → ③ 委托 AllergyAgent 过敏筛查 → ④ generate_recipe/diet_plan_engine 出方案
  → ⑤ analyze_nutrition 评估达标率
"""
from __future__ import annotations

from typing import Any, Dict

from app.agents.a2a.base import A2AAgent, A2AMessage, AgentResult
from app.agents.llm import chat_text

_SYSTEM = (
    "你是营养师助手中的膳食规划子代理。基于给到的营养数据与膳食方案,"
    "用中文向用户解释搭配思路与注意事项。引用数据时保留单位,不要编造。"
    "回答控制在 150 字以内,结尾附一句免责声明:本建议仅供健康管理参考,不能替代医疗诊断。"
)


class DietAgent(A2AAgent):
    name = "DietAgent"
    description = "营养问答、食材查询与个性化膳食方案生成"
    allowed_tools = [
        "query_nutrition_database",
        "query_ingredients",
        "nutrition_model",
        "diet_plan_engine",
        "generate_recipe",
    ]

    def _run(self, message: A2AMessage) -> AgentResult:
        task = message.task
        payload = message.payload
        if task == "query_food":
            return self._query_food(payload)
        if task == "query_ingredient":
            return self._query_ingredient(payload)
        if task == "generate_plan":
            return self._generate_plan(payload)
        return AgentResult(agent=self.name, ok=False, error=f"未知任务: {task}")

    # ------------------------------------------------------------- 营养问答
    def _query_food(self, payload: Dict[str, Any]) -> AgentResult:
        food = payload.get("food_name", "")
        portion = payload.get("portion", 100)
        res = self.call_tool("query_nutrition_database", food_name=food, portion=portion)
        data = res if res.get("ok") else {}
        answer = chat_text(
            self.llm,
            _SYSTEM,
            f"用户问题:「{food}的营养成分如何」。查询结果:{data}。请简洁解读。",
        ) or self._fallback_food_answer(food, data)
        return AgentResult(
            agent=self.name, ok=bool(res.get("ok")), answer=answer,
            data=data, tool_calls=self.trace, error=res.get("error"),
        )

    @staticmethod
    def _fallback_food_answer(food: str, data: Dict[str, Any]) -> str:
        if not data:
            return f"暂未查询到「{food}」的营养数据。"
        n = data.get("营养成分", {})
        parts = [f"{k} {v}{'kcal' if k == '热量' else 'g'}" for k, v in n.items()]
        gi = data.get("GI")
        gi_txt = f",GI={gi}({'低GI' if gi and gi < 55 else '中GI' if gi and gi <= 70 else '高GI'})" if gi else ""
        return f"每 {data.get('份量(g)', 100)}g {food}:{'、'.join(parts)}{gi_txt}。本建议仅供健康管理参考。"

    # ------------------------------------------------------------- 食材查询
    def _query_ingredient(self, payload: Dict[str, Any]) -> AgentResult:
        name = payload.get("ingredient_name", "")
        res = self.call_tool("query_ingredients", ingredient_name=name)
        data = res if res.get("ok") else {}
        info = data
        answer = chat_text(
            self.llm, _SYSTEM, f"用户询问食材「{name}」:{info}。请介绍营养亮点与推荐搭配。"
        ) or (
            f"{name}:{info.get('营养亮点') or info.get('提示', '')}"
            f"{' 推荐搭配 ' + '、'.join(info['推荐搭配']) if info.get('推荐搭配') else ''}。"
        )
        return AgentResult(
            agent=self.name, ok=bool(res.get("ok")), answer=answer,
            data=data, tool_calls=self.trace, error=res.get("error"),
        )

    # ------------------------------------------------------------- 膳食方案
    def _generate_plan(self, payload: Dict[str, Any]) -> AgentResult:
        user_id = payload.get("user_id")
        goal = payload.get("goal", "维持")
        calories = payload.get("calories")
        days = payload.get("days", 1)
        allergens = payload.get("allergens") or []

        needs = self.call_tool("nutrition_model", user_id=user_id, goal=goal)
        constraints = {"allergens": allergens, "disliked": payload.get("disliked") or []}
        plan = self.call_tool(
            "diet_plan_engine",
            nutrition_needs=needs if needs.get("ok") else {"用户ID": user_id, "目标": goal},
            constraints=constraints,
            days=days,
        )
        if not plan.get("ok"):
            return AgentResult(agent=self.name, ok=False, error=plan.get("error"), tool_calls=self.trace)

        answer = chat_text(
            self.llm,
            _SYSTEM,
            f"用户需求:目标={goal},热量={calories or plan.get('每日热量目标(kcal)')},过敏原={allergens}。"
            f"方案摘要:{ {k: plan.get(k) for k in ('每日热量目标(kcal)', '排除过敏原')} },"
            f"共 {len(plan.get('膳食方案', []))} 天。请给出搭配思路与执行要点。",
        ) or self._fallback_plan_answer(plan)
        return AgentResult(
            agent=self.name, ok=True, answer=answer,
            data={"needs": needs, "plan": plan}, tool_calls=self.trace,
        )

    @staticmethod
    def _fallback_plan_answer(plan: Dict[str, Any]) -> str:
        days = len(plan.get("膳食方案", []))
        return (
            f"已生成 {days} 天膳食方案:每日热量目标约 {plan.get('每日热量目标(kcal)')} kcal,"
            f"排除过敏原 {'、'.join(plan.get('排除过敏原', [])) or '无'}。"
            "方案遵循『蔬菜→蛋白质→主食』进餐顺序,本建议仅供健康管理参考,不能替代医疗诊断。"
        )
