from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from app.core.config import settings
from .prompts import *

logger = logging.getLogger(__name__)

class RecipeGenerationAgent:
    def _recipe_generation_agent(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """食谱生成 Agent:输出结构化食谱(支持按审核意见返工 / 按天多样性 / 人工修订意见)"""
        metrics = state.get("parsed_metrics") or {}
        profile = state.get("user_profile") or {}
        preferences = state.get("preferences") or []
        snippets = state.get("knowledge_snippets") or []
        revision_notes = state.get("revision_notes") or []
        extra_instruction = state.get("extra_instruction") or ""
        target_calories = state.get("target_calories") or self.generator.estimate_target_calories(profile)

        recipe: Optional[Dict[str, Any]] = None
        if self.llm is not None:
            user_prompt = (
                f"健康分析:{state.get('health_analysis', '')}\n\n"
                f"营养方案:{state.get('nutrition_plan', '')}\n\n"
                f"用户偏好:{json.dumps(preferences, ensure_ascii=False, default=str)}\n"
                f"每日目标热量:{target_calories} kcal\n"
                f"知识库要点:\n"
                + "\n".join(self._render_snippet(s)[:200] for s in snippets[:3])
            )
            if extra_instruction:
                user_prompt += f"\n\n{extra_instruction}"
            if revision_notes:
                user_prompt += "\n\n上一版食谱审核未通过,请务必修正以下问题:\n- " + "\n- ".join(revision_notes)
            raw = self._chat(_RECIPE_PROMPT, user_prompt)
            data = self.generator.extract_json(raw) if raw else None
            if data:
                recipe = self.generator.normalize(data)

        if recipe is None or not recipe.get("meals"):
            day_index = int(state.get("day_index", 0) or 0)
            recipe = self.generator.build_template_recipe(
                metrics, profile, preferences, snippets, day_index=day_index
            )

        return {
            "recipe": recipe,
            "log": (state.get("log") or [])
            + [f"食谱生成 Agent 完成(第 {state.get('iteration_count', 0) + 1} 版)"],
        }

