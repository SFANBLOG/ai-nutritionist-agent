"""AllergyAgent:过敏筛查子代理

蓝图对应:第五章 —— 膳食方案生成前,由 AllergyAgent 做过敏原前置排查:
  ① query_allergens 加载用户过敏档案
  ② check_food_allergen 逐一检查方案食材
  ③ 命中过敏原 → 剔除并替换;≥3 种过敏原的重度案例 → 建议转接真人营养师
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.agents.a2a.base import A2AAgent, A2AMessage, AgentResult
from app.agents.llm import chat_text

_SYSTEM = (
    "你是营养师助手中的过敏筛查子代理。基于给到的过敏原检测数据,用中文向用户"
    "解释风险并推荐安全的替代食物。涉及严重过敏(过敏性休克史)必须建议就医。"
    "回答控制在 120 字以内,语气专业克制。"
)


class AllergyAgent(A2AAgent):
    name = "AllergyAgent"
    description = "过敏档案加载、食物过敏原检测与转接决策"
    allowed_tools = ["query_allergens", "check_food_allergen", "nutritionist_consult"]

    # 常见过敏原的安全替代(剔除后补位)
    _SUBSTITUTES: Dict[str, List[str]] = {
        "甲壳类": ["三文鱼", "鳕鱼", "鸡胸肉"],
        "花生": ["核桃(若无坚果过敏)", "南瓜子", "鹰嘴豆"],
        "坚果": ["南瓜子", "葵花籽", "牛油果"],
        "乳制品": ["豆腐", "无糖豆浆", "燕麦奶"],
        "鸡蛋": ["豆腐", "鸡胸肉", "酸奶(若无乳糖不耐)"],
        "小麦": ["糙米", "燕麦", "红薯"],
        "鱼类": ["鸡胸肉", "豆腐", "虾仁(若无甲壳类过敏)"],
    }

    def _run(self, message: A2AMessage) -> AgentResult:
        task = message.task
        payload = message.payload
        if task == "screen_plan":
            return self._screen_plan(payload)
        if task == "check_food":
            return self._check_food(payload)
        return AgentResult(agent=self.name, ok=False, error=f"未知任务: {task}")

    # ------------------------------------------------------------- 方案级筛查
    def _screen_plan(self, payload: Dict[str, Any]) -> AgentResult:
        """对一份膳食方案做全量过敏筛查,返回安全方案(剔除+替换)"""
        user_id = payload.get("user_id")
        plan = payload.get("plan") or {}
        profile = self.call_tool("query_allergens", user_id=user_id)
        allergens: List[str] = profile.get("用户过敏列表", []) if profile.get("ok") else []
        extra = payload.get("allergens") or []
        allergens = sorted(set(allergens) | set(extra))

        removed: List[Dict[str, Any]] = []
        safe_dishes = 0
        for day in plan.get("膳食方案", []):
            for meal in day.get("meals", []):
                kept = []
                for dish in meal.get("dishes", []):
                    check = self.call_tool(
                        "check_food_allergen",
                        food_name=dish.get("name", ""),
                        allergens=allergens,
                    )
                    hits = check.get("检出过敏原", []) if check.get("ok") else []
                    if hits:
                        subs = [s for a in hits for s in self._SUBSTITUTES.get(a, [])]
                        removed.append({"菜品": dish.get("name"), "命中过敏原": hits, "建议替代": subs[:3]})
                    else:
                        kept.append(dish)
                        safe_dishes += 1
                meal["dishes"] = kept

        heavy = len(allergens) >= 3
        consult = (
            self.call_tool(
                "nutritionist_consult", user_id=user_id, reason="多重过敏(≥3种),需真人营养师复核方案"
            )
            if heavy
            else None
        )

        answer = (
            f"已完成过敏筛查:排除过敏原 {len(allergens)} 项,剔除风险菜品 {len(removed)} 道,"
            f"保留安全菜品 {safe_dishes} 道。"
        )
        if heavy:
            answer += " 该用户为多重过敏,已同步生成真人营养师转接建议。"
        return AgentResult(
            agent=self.name,
            ok=True,
            answer=answer,
            data={
                "allergens": allergens,
                "removed": removed,
                "safe_plan": plan,
                "consult": (consult or {}).get("data"),
            },
            tool_calls=self.trace,
        )

    # ------------------------------------------------------------- 单食物咨询
    def _check_food(self, payload: Dict[str, Any]) -> AgentResult:
        food = payload.get("food_name", "")
        user_id = payload.get("user_id")
        allergens = payload.get("allergens")
        if allergens is None and user_id is not None:
            profile = self.call_tool("query_allergens", user_id=user_id)
            allergens = (profile.get("data") or {}).get("用户过敏列表", []) if profile.get("ok") else []
        allergens = allergens or []
        check = self.call_tool("check_food_allergen", food_name=food, allergens=allergens)
        data = check.get("data") or {}
        answer = ""
        if check.get("ok"):
            llm_answer = chat_text(
                self.llm,
                _SYSTEM,
                f"用户问题:「{food}能不能吃」。检测数据:{data}。用户过敏原:{allergens}。请给出解释与替代建议。",
            )
            answer = llm_answer or str(data.get("结论", ""))
        return AgentResult(
            agent=self.name,
            ok=bool(check.get("ok")),
            answer=answer,
            data={"check": data, "allergens": allergens},
            tool_calls=self.trace,
            error=check.get("error"),
        )
