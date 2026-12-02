"""AI Agent 工作流模块(LangGraph 多 Agent 协作)

工作流拓扑:
    健康分析 → 营养规划 → 食谱生成 → 质量审核
                                        ├── 审核通过 → END
                                        └── 审核不通过 → 回到「食谱生成」重做
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, TypedDict

from langgraph.graph import END, StateGraph

from .health_analysis import HealthAnalysisAgent
from .nutrition_planning import NutritionPlanningAgent
from .recipe_generation import RecipeGenerationAgent
from .quality_review import QualityReviewAgent

from app.core.config import settings
from app.services.health_report_parser import HealthReportParser
from app.services.knowledge_base import KnowledgeBase, get_knowledge_base
from app.services.recipe_generator import MEAL_LABELS, RecipeGenerator

logger = logging.getLogger(__name__)


class NutritionState(TypedDict, total=False):
    """Agent 工作流状态"""

    # 输入
    report_content: str
    parsed_metrics: Dict[str, Any]
    user_profile: Dict[str, Any]
    preferences: List[Dict[str, Any]]

    # 中间产物
    health_analysis: str
    knowledge_snippets: List[str]
    nutrition_plan: str
    target_calories: int

    # 多日菜单 / HITL 透传字段(必须声明,否则 LangGraph 状态通道会丢弃)
    day_index: int
    extra_instruction: str
    awaiting_human: bool

    # 输出
    recipe: Dict[str, Any]
    review_result: Dict[str, Any]
    review_passed: bool
    iteration_count: int
    revision_notes: List[str]
    llm_enabled: bool
    log: List[str]


# --------------------------------------------------------------------------
# 提示词
# --------------------------------------------------------------------------


class NutritionAgentWorkflow(HealthAnalysisAgent, NutritionPlanningAgent, RecipeGenerationAgent, QualityReviewAgent):
    """营养师 Agent 工作流"""

    def __init__(
        self,
        knowledge_base: Optional[KnowledgeBase] = None,
        llm: Any = None,
        human_gate: bool = False,
    ):
        self.generator = RecipeGenerator()
        self.parser = HealthReportParser()
        self.knowledge_base = knowledge_base or get_knowledge_base()
        self.llm = llm if llm is not None else self._build_llm()
        self.human_gate = human_gate
        self.workflow = self._build_workflow()

    # ------------------------------------------------------------------ 构建
    def _build_llm(self):
        if not settings.llm_configured:
            logger.warning("未配置可用的 LLM API Key,Agent 将使用规则引擎模式运行")
            return None
        try:
            from langchain_openai import ChatOpenAI

            return ChatOpenAI(
                model=settings.LLM_MODEL,
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_BASE_URL,
                temperature=settings.LLM_TEMPERATURE,
                timeout=settings.LLM_TIMEOUT,
                max_retries=1,
            )
        except Exception as exc:  # pragma: no cover
            logger.warning("LLM 初始化失败,回退规则引擎模式: %s", exc)
            return None

    def _chat(self, system_prompt: str, user_prompt: str) -> Optional[str]:
        """统一的 LLM 调用封装,失败返回 None"""
        if self.llm is None:
            return None
        try:
            from langchain_core.messages import HumanMessage, SystemMessage

            resp = self.llm.invoke(
                [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
            )
            content = getattr(resp, "content", "")
            if isinstance(content, list):  # 部分模型返回多段内容
                content = "".join(
                    part.get("text", "") if isinstance(part, dict) else str(part)
                    for part in content
                )
            return (content or "").strip() or None
        except Exception as exc:
            logger.warning("LLM 调用失败,使用规则引擎兜底: %s", exc)
            return None

    def _build_workflow(self) -> Any:
        workflow = StateGraph(NutritionState)

        workflow.add_node("health_analysis", self._health_analysis_agent)
        workflow.add_node("nutrition_planning", self._nutrition_planning_agent)
        workflow.add_node("recipe_generation", self._recipe_generation_agent)
        workflow.add_node("quality_review", self._quality_review_agent)

        workflow.set_entry_point("health_analysis")
        workflow.add_edge("health_analysis", "nutrition_planning")
        workflow.add_edge("nutrition_planning", "recipe_generation")
        workflow.add_edge("recipe_generation", "quality_review")
        if self.human_gate:
            # HITL 闸门开启:审核节点产出结果后交由人工决策,不再自动回边重做
            # (避免无人工介入时无限重试;人工可在界面「请求修订」触发受控重做)
            workflow.add_edge("quality_review", END)
        else:
            workflow.add_conditional_edges(
                "quality_review",
                self._should_revise,
                {"revise": "recipe_generation", "complete": END},
            )
        return workflow.compile()

    # ------------------------------------------------------------------ 节点
    def _should_revise(self, state: NutritionState) -> str:
        """条件边:判断是否需要退回重做"""
        if state.get("review_passed"):
            return "complete"
        if int(state.get("iteration_count", 0)) >= settings.MAX_REVIEW_ITERATIONS:
            return "complete"
        return "revise"

    # ------------------------------------------------------------------ 兜底
    def _fallback_health_analysis(self, metrics: Dict[str, Any]) -> str:
        indicators = metrics.get("indicators") or []
        if not indicators:
            return "未从体检报告中解析到标准指标,建议补充完整报告后重新分析。"
        lines = ["【体检指标解读】"]
        for item in indicators:
            level = item.get("level", "-")
            mark = "✔" if level == "正常" else "⚠"
            lines.append(
                f"{mark} {item['name']}:{item['value']}{item.get('unit', '')}"
                f"(参考 {item.get('reference', '-')},评估:{level})"
            )
        abnormal = [i for i in indicators if i.get("level") != "正常"]
        lines.append("\n【饮食关注重点】")
        if abnormal:
            for item in abnormal[:3]:
                lines.append(f"· {item['name']}({item['level']}):{item.get('advice', '')}")
        else:
            lines.append("· 各项指标正常,建议保持均衡饮食、规律作息与适量运动。")
        return "\n".join(lines)

    def _fallback_plan(
        self, metrics: Dict[str, Any], snippets: List[str], target_calories: int
    ) -> str:
        lines = [
            f"【每日能量目标】约 {target_calories} kcal",
            "【三大营养素供能比】碳水化合物 50%~55%,蛋白质 15%~20%,脂肪 25%~30%",
            "【三餐能量分配】早餐 30%、午餐 40%、晚餐 30%",
        ]
        conditions = _match_condition_tags(metrics)
        if conditions:
            lines.append(f"【重点关注】{'、'.join(conditions)}相关饮食调理")
        if snippets:
            lines.append("【营养学依据】")
            for s in snippets[:3]:
                head = (
                    f"{s.get('source', '')}（{s.get('evidence_level', '')}级证据）"
                    if s.get("source")
                    else "营养学依据"
                )
                lines.append(f"· {head}:{(s.get('content') or '')[:120]}")
        lines.append("【基本原则】少盐少油控糖、粗细搭配、荤素均衡、定时定量。")
        return "\n".join(lines)

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def _render_snippet(snippet: Dict[str, Any]) -> str:
        """把结构化知识片段渲染为带来源与证据等级的文本(供注入 LLM / 兜底方案)"""
        content = snippet.get("content") or ""
        source = snippet.get("source") or ""
        level = snippet.get("evidence_level") or ""
        if not source:
            return content
        tag = f"【{source}" + (f"·{level}级证据】" if level else "】")
        return f"{tag} {content}"

    # ------------------------------------------------------------------ 运行
    def run(
        self,
        health_report: Any = None,
        preferences: Optional[List[Any]] = None,
        user_info: Any = None,
        report_content: Optional[str] = None,
        parsed_metrics: Optional[Dict[str, Any]] = None,
        user_profile: Optional[Dict[str, Any]] = None,
        preference_dicts: Optional[List[Dict[str, Any]]] = None,
        day_index: int = 0,
        extra_instruction: Optional[str] = None,
    ) -> Dict[str, Any]:
        """运行 Agent 工作流,返回完整执行结果

        day_index: 多日菜单中当天序号(0 起),用于模板轮换与 LLM 多样性提示
        extra_instruction: 注入食谱生成环节的额外指令(如多日轮换 / 人工修订意见)
        """
        # 兼容两种入参:ORM 对象(旧签名) 与 纯 dict(推荐)
        if health_report is not None:
            content = getattr(health_report, "report_content", None) or report_content or ""
            metrics = getattr(health_report, "analysis_result", None) or parsed_metrics
        else:
            content = report_content or ""
            metrics = parsed_metrics or {}

        if not metrics:
            metrics = self.parser.parse(content or "")

        if user_profile is None:
            if user_info is not None:
                user_profile = _orm_to_profile(user_info)
            else:
                user_profile = {}

        if preference_dicts is None:
            preference_dicts = []
            for p in preferences or []:
                if isinstance(p, dict):
                    preference_dicts.append(p)
                else:
                    preference_dicts.append(
                        {
                            "preference_type": getattr(p, "preference_type", ""),
                            "preference_value": getattr(p, "preference_value", ""),
                        }
                    )

        initial: NutritionState = {
            "report_content": content,
            "parsed_metrics": metrics,
            "user_profile": user_profile,
            "preferences": preference_dicts,
            "day_index": day_index,
            "extra_instruction": extra_instruction or "",
            "log": [],
        }
        result = dict(self.workflow.invoke(initial))
        result.setdefault("recipe", {})
        return result


# --------------------------------------------------------------------------
def _orm_to_profile(user: Any) -> Dict[str, Any]:
    """把 User ORM 对象转换为普通字典"""
    return {
        "username": getattr(user, "username", None),
        "age": getattr(user, "age", None),
        "gender": getattr(getattr(user, "gender", None), "value", getattr(user, "gender", None)),
        "height": getattr(user, "height", None),
        "weight": getattr(user, "weight", None),
    }


def _match_condition_tags(metrics: Dict[str, Any]) -> List[str]:
    text = " ".join(metrics.get("risk_tags") or []) + " " + str(metrics.get("summary") or "")
    tags = []
    for kw, tag in (("血糖", "血糖"), ("血压", "血压"), ("尿酸", "尿酸"), ("胆固醇", "血脂"),
                    ("甘油三酯", "血脂")):
        if kw in text and tag not in tags:
            tags.append(tag)
    return tags


__all__ = ["NutritionAgentWorkflow", "NutritionState", "MEAL_LABELS"]
