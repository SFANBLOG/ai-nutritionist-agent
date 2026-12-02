from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from app.core.config import settings
from .prompts import *

logger = logging.getLogger(__name__)

class NutritionPlanningAgent:
    def _nutrition_planning_agent(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """营养规划 Agent:结合知识库制定营养方案"""
        health_analysis = state.get("health_analysis", "")
        metrics = state.get("parsed_metrics") or {}
        preferences = state.get("preferences") or []
        profile = state.get("user_profile") or {}

        query = f"{health_analysis} {metrics.get('summary', '')} 饮食建议"
        snippets: List[Dict[str, Any]] = []
        try:
            for item in self.knowledge_base.search(query, n_results=4):
                meta = item.get("metadata") or {}
                snippets.append(
                    {
                        "content": item["content"],
                        "source": meta.get("source", ""),
                        "evidence_level": meta.get("evidence_level", ""),
                        "category": meta.get("category", ""),
                    }
                )
        except Exception as exc:  # pragma: no cover
            logger.warning("知识库检索失败: %s", exc)

        target_calories = self.generator.estimate_target_calories(profile)
        pref_text = "；".join(
            f"{p.get('preference_type')}:{p.get('preference_value')}" for p in preferences
        ) or "无特殊偏好"

        user_prompt = (
            f"健康分析:{health_analysis}\n\n"
            f"检索到的营养学知识:\n"
            + "\n---\n".join(self._render_snippet(s) for s in snippets)
            + "\n\n"
            f"用户偏好:{pref_text}\n"
            f"每日目标热量参考:{target_calories} kcal"
        )
        plan = self._chat(_NUTRITION_PLAN_PROMPT, user_prompt) or self._fallback_plan(
            metrics, snippets, target_calories
        )
        return {
            "nutrition_plan": plan,
            "knowledge_snippets": snippets,
            "target_calories": target_calories,
            "log": (state.get("log") or []) + [f"营养规划 Agent 完成(知识库召回 {len(snippets)} 条)"],
        }

