"""意图识别与路由

蓝图对应:《智能营养师 Agent》3.2 节 —— 9 类意图自动路由:
  膳食计划 / 过敏查询 / 营养分析 / 饮食记录 / 体测查询 /
  健康目标 / 食材查询 / 餐食识别 / 综合营养

策略:先走关键词规则(零延迟、可解释),命中即路由;
未命中且 LLM 可用时,用一次轻量分类调用兜底;仍不确定 → 综合营养。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class Intent:
    name: str  # 英文标识
    label: str  # 中文展示名
    agent: str  # 路由到的 A2A 子代理
    keywords: List[str]
    tools: List[str]  # 该意图关联的 MCP 工具


# 顺序即优先级:先具体后宽泛,「综合营养」永远兜底
INTENTS: List[Intent] = [
    Intent(
        name="allergy_check",
        label="过敏查询",
        agent="AllergyAgent",
        keywords=["过敏", "不耐受", "不能吃", "忌口", "过敏原", "花生", "乳糖", "麸质", "海鲜会不会"],
        tools=["query_allergens", "check_food_allergen", "nutritionist_consult"],
    ),
    Intent(
        name="meal_photo",
        label="餐食识别",
        agent="AnalysisAgent",
        keywords=["拍照", "识别", "这盘", "这碗", "这份", "图片", "照片", "看图"],
        tools=["meal_photo_recognition", "record_diet"],
    ),
    Intent(
        name="diet_record",
        label="饮食记录",
        agent="AnalysisAgent",
        keywords=["记录", "吃了", "吃过", "早餐是", "午餐是", "晚餐是", "刚喝", "刚吃", "记一下"],
        tools=["record_diet"],
    ),
    Intent(
        name="nutrition_analysis",
        label="营养分析",
        agent="AnalysisAgent",
        keywords=["摄入", "达标", "够不够", "蛋白质够", "热量超", "营养分析", "这周", "最近几天", "统计"],
        tools=["analyze_nutrition", "record_diet", "query_health_goal"],
    ),
    Intent(
        name="body_metrics",
        label="体测查询",
        agent="AnalysisAgent",
        keywords=["体测", "体重多少", "BMI", "bmi", "体脂", "身高体重", "血压", "血糖", "尿酸", "胆固醇", "体检"],
        tools=["query_body_metrics"],
    ),
    Intent(
        name="health_goal",
        label="健康目标",
        agent="AnalysisAgent",
        keywords=["目标", "减重目标", "增肌", "减脂目标", "想瘦", "想增重", "目标体重"],
        tools=["query_health_goal", "nutrition_model"],
    ),
    Intent(
        name="ingredient_query",
        label="食材查询",
        agent="DietAgent",
        keywords=["食材", "产地", "应季", "季节", "多少钱", "价格", "怎么挑", "选购", "搭配什么"],
        tools=["query_ingredients", "query_nutrition_database"],
    ),
    Intent(
        name="meal_plan",
        label="膳食计划",
        agent="DietAgent",
        keywords=["食谱", "膳食", "计划", "方案", "三餐", "菜单", "怎么吃", "安排", "一日", "七天", "一周", "生成"],
        tools=["generate_recipe", "nutrition_model", "diet_plan_engine", "query_nutrition_database"],
    ),
    Intent(
        name="nutrition_query",
        label="营养问答",
        agent="DietAgent",
        keywords=["营养", "蛋白质高吗", "热量", "卡路里", "碳水", "脂肪高", "维生素", "GI", "升糖"],
        tools=["query_nutrition_database"],
    ),
    Intent(
        name="general",
        label="综合营养",
        agent="Orchestrator",
        keywords=[],
        tools=["query_nutrition_database", "analyze_nutrition", "generate_recipe"],
    ),
]

_BY_NAME: Dict[str, Intent] = {i.name: i for i in INTENTS}

# 数字+单位的热量抽取(如 1500大卡 / 1500kcal)
_CAL_RE = re.compile(r"(\d{3,4})\s*(?:大卡|千卡|kcal|Kcal|KCAL)")
# 天数/周数抽取(如 三天 / 1周 / 7天)
_DAYS_RE = re.compile(r"([一二三四五六七八九\d]+)\s*(天|周)")
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def classify_rule(text: str) -> Optional[Intent]:
    """关键词规则分类:命中得分最高的意图"""
    if not text:
        return None
    best: Optional[Intent] = None
    best_score = 0
    for intent in INTENTS:
        score = sum(1 for kw in intent.keywords if kw in text)
        if score > best_score:
            best, best_score = intent, score
    return best if best_score >= 1 else None


def classify_with_llm(text: str, llm: Any = None) -> Optional[Intent]:
    """LLM 兜底分类(仅在规则未命中且 LLM 可用时)"""
    if llm is None:
        return None
    try:
        from langchain_core.messages import HumanMessage, SystemMessage

        names = " / ".join(i.name for i in INTENTS[:-1])
        prompt_labels = "\n".join(f"- {i.name}: {i.label}" for i in INTENTS[:-1])
        resp = llm.invoke(
            [
                SystemMessage(
                    content=(
                        "你是营养健康助手的意图分类器。只输出一个意图英文标识,不要解释。\n"
                        f"可选意图:\n{prompt_labels}\n无法归类时输出 general"
                    )
                ),
                HumanMessage(content=text),
            ]
        )
        out = (getattr(resp, "content", "") or "").strip().lower()
        for name in _BY_NAME:
            if name in out:
                return _BY_NAME[name]
    except Exception as exc:  # pragma: no cover
        logger.warning("意图 LLM 分类失败,回退规则: %s", exc)
    return None


def extract_params(text: str) -> Dict[str, Any]:
    """从用户话术中抽取常见参数(热量目标/天数/食物名线索)"""
    params: Dict[str, Any] = {}
    m = _CAL_RE.search(text or "")
    if m:
        params["calories"] = int(m.group(1))
    dm = _DAYS_RE.search(text or "")
    if dm:
        num = dm.group(1)
        n = int(num) if num.isdigit() else _CN_NUM.get(num, 0)
        if n:
            params["days"] = n * 7 if dm.group(2) == "周" else n
    return params


def route(text: str, llm: Any = None) -> Dict[str, Any]:
    """统一入口:返回 {intent, agent, tools, params}"""
    intent = classify_rule(text) or classify_with_llm(text, llm) or _BY_NAME["general"]
    return {
        "intent": intent.name,
        "intent_label": intent.label,
        "agent": intent.agent,
        "tools": intent.tools,
        "params": extract_params(text),
    }
