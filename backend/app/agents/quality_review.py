from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from app.core.config import settings
from .prompts import *

logger = logging.getLogger(__name__)

class QualityReviewAgent:
    def _quality_review_agent(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """质量审核 Agent:审核食谱合理性"""
        recipe = state.get("recipe") or {}
        metrics = state.get("parsed_metrics") or {}
        target_calories = state.get("target_calories") or 1800

        rule_result = self.generator.rule_review(recipe, metrics, target_calories, state.get("preferences") or [])
        issues = list(rule_result["issues"])

        llm_verdict = self._chat(
            _REVIEW_PROMPT,
            f"健康分析:{state.get('health_analysis', '')}\n\n"
            f"体检指标:{json.dumps(metrics, ensure_ascii=False)}\n\n"
            f"用户偏好及忌口:{json.dumps(state.get('preferences') or [], ensure_ascii=False)}\n\n"
            f"营养方案:{state.get('nutrition_plan', '')}\n\n"
            f"待审核食谱(JSON):{json.dumps(recipe, ensure_ascii=False)[:4000]}",
        )
        if llm_verdict:
            if not llm_verdict.strip().upper().startswith("PASS"):
                issues.append(llm_verdict)
        elif not rule_result["passed"]:
            issues = rule_result["issues"]

        iteration = int(state.get("iteration_count", 0)) + 1
        passed = not issues
        forced_pass = False
        if not passed and iteration >= settings.MAX_REVIEW_ITERATIONS:
            # 达到上限时停止自动返工，保留未通过结果并要求人工复核
            forced_pass = True

        awaiting_human = bool(self.human_gate)
        verdict = "通过" if passed else "不通过"
        log_msg = f"质量审核 Agent 第 {iteration} 轮:{verdict}"
        if awaiting_human:
            log_msg += "(待人工确认)"

        return {
            "review_result": {
                "passed": passed,
                "forced_pass": forced_pass,
                "issues": issues,
                "iteration": iteration,
                "llm_verdict": llm_verdict or "（规则引擎审核）",
                "rule_summary": rule_result["summary"],
                "awaiting_human": awaiting_human,
            },
            "review_passed": passed,
            # HITL 闸门开启时不自动回边:以 awaiting_human 标记,由人工决定后续
            "awaiting_human": awaiting_human,
            "iteration_count": iteration,
            "revision_notes": issues,
            "log": (state.get("log") or []) + [log_msg],
        }

