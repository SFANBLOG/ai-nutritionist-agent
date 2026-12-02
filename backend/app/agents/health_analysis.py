from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from app.core.config import settings
from .prompts import *

logger = logging.getLogger(__name__)

class HealthAnalysisAgent:
    def _health_analysis_agent(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """健康分析 Agent:解读体检指标,评估健康状况"""
        metrics = state.get("parsed_metrics") or {}
        fallback = self._fallback_health_analysis(metrics)
        user_prompt = (
            f"体检指标明细(JSON):{json.dumps(metrics, ensure_ascii=False)}\n"
            f"体检报告原文:{state.get('report_content') or '无'}\n"
            f"用户基础信息:{json.dumps(state.get('user_profile') or {}, ensure_ascii=False, default=str)}"
        )
        analysis = self._chat(_HEALTH_ANALYSIS_PROMPT, user_prompt) or fallback
        return {
            "health_analysis": analysis,
            "iteration_count": 0,
            "llm_enabled": self.llm is not None,
            "log": (state.get("log") or []) + ["健康分析 Agent 完成"],
        }

