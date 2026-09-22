"""MCP 工具层:13 个营养工具的统一注册表

蓝图对应:《智能营养师 Agent》3.4 节 MCP 工具清单
  外部工具(10): query_nutrition_database / generate_recipe / query_ingredients /
                query_allergens / check_food_allergen / nutritionist_consult /
                record_diet / query_body_metrics / query_health_goal /
                meal_photo_recognition
  内部工具(3):  nutrition_model / diet_plan_engine / analyze_nutrition

设计原则(与蓝图一致):
  - Agent 不直连数据库/搜索引擎,一切数据访问统一经 MCP 工具;
  - 每个工具 = 名称 + 描述 + JSON Schema 参数 + Python 实现,
    可导出为 OpenAI Function Calling 格式,供 LLM 自主选型;
  - 外部工具当前包装本地数据(food_data.py),真实对接甲方平台时,
    仅需把实现体换成 httpx 调用 + 字段映射,注册表与 Agent 层零改动。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select

from app.core.database import SessionLocal
from app.mcp import food_data
from app.models.health_report import HealthReport
from app.models.recipe import TastePreference
from app.models.user import User

logger = logging.getLogger(__name__)


@dataclass
class MCPTool:
    """一个 MCP 工具的完整描述"""

    name: str
    description: str
    parameters: Dict[str, Any]  # JSON Schema
    handler: Callable[..., Dict[str, Any]]
    owner: str = "DietAgent"  # 所属 Agent
    source: str = "external"  # external=对接甲方系统 / internal=自有算法
    tags: List[str] = field(default_factory=list)

    def to_openai(self) -> Dict[str, Any]:
        """导出为 OpenAI Function Calling 的工具 schema"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class MCPToolRegistry:
    """MCP 工具注册表:注册、发现、调用、导出 schema"""

    def __init__(self) -> None:
        self._tools: Dict[str, MCPTool] = {}

    def register(self, tool: MCPTool) -> None:
        self._tools[tool.name] = tool

    def tool(self, **kwargs):
        """装饰器:把函数注册为 MCP 工具"""

        def deco(fn: Callable) -> Callable:
            self.register(MCPTool(handler=fn, **kwargs))
            return fn

        return deco

    def get(self, name: str) -> Optional[MCPTool]:
        return self._tools.get(name)

    def list_names(self, owner: Optional[str] = None) -> List[str]:
        return [t.name for t in self._tools.values() if owner is None or t.owner == owner]

    def list_tools(self, owner: Optional[str] = None) -> List[MCPTool]:
        return [t for t in self._tools.values() if owner is None or t.owner == owner]

    def to_openai_tools(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        return [t.to_openai() for t in self.list_tools(owner)]

    def call(self, name: str, **kwargs) -> Dict[str, Any]:
        """统一调用入口:校验工具存在 → 执行 → 异常包装为结构化错误"""
        tool = self._tools.get(name)
        if tool is None:
            return {"ok": False, "error": f"未知工具: {name}", "available": list(self._tools)}
        try:
            result = tool.handler(**kwargs)
            if isinstance(result, dict) and "ok" not in result:
                result = {"ok": True, **result}
            return result
        except TypeError as exc:
            return {"ok": False, "error": f"参数错误: {exc}", "schema": tool.parameters}
        except Exception as exc:  # pragma: no cover
            logger.exception("MCP 工具 %s 执行失败", name)
            return {"ok": False, "error": f"工具执行失败: {exc}"}


registry = MCPToolRegistry()


# ====================================================================== 辅助
def _user_profile_dict(db, user_id: int) -> Optional[Dict[str, Any]]:
    user = db.get(User, user_id)
    if user is None:
        return None
    gender = getattr(user.gender, "value", user.gender)
    return {
        "user_id": user.id,
        "age": user.age,
        "gender": gender,
        "height": user.height,
        "weight": user.weight,
    }


def _user_preferences(db, user_id: int) -> List[Dict[str, str]]:
    rows = db.scalars(
        select(TastePreference).where(TastePreference.user_id == user_id)
    ).all()
    return [{"preference_type": r.preference_type, "preference_value": r.preference_value} for r in rows]


# ====================================================================== 外部工具(10)
registry.register(
    MCPTool(
        name="query_nutrition_database",
        description="查询食物营养成分(热量/蛋白质/脂肪/碳水/膳食纤维/微量营养素),数据基准为《中国食物成分表》每100g可食部",
        owner="DietAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "food_name": {"type": "string", "description": "食物名称,如 鸡蛋/燕麦/三文鱼"},
                "portion": {"type": "number", "description": "份量(克),默认 100g", "default": 100},
            },
            "required": ["food_name"],
        },
        handler=lambda food_name, portion=100: _query_nutrition_database(food_name, portion),
    )
)


def _query_nutrition_database(food_name: str, portion: float = 100) -> Dict[str, Any]:
    entry = food_data.find_food(food_name)
    if entry is None:
        est = food_data.estimate_dish(food_name, portion / 100.0)
        return {
            "食物名称": food_name,
            "份量(g)": portion,
            "数据来源": "模型估算(低置信)",
            "营养成分": est,
            "提示": "该食物不在成分库中,以下为按中式家常菜均值的估算,仅供参考",
        }
    scale = portion / 100.0
    nutrients = {k: round(v * scale, 1) for k, v in entry["nutrients"].items() if isinstance(v, (int, float))}
    return {
        "食物名称": entry["food_name"],
        "类别": entry["category"],
        "份量(g)": portion,
        "GI": entry.get("gi"),
        "营养成分": nutrients,
        "微量营养素": entry.get("micro", {}),
        "所含过敏原": food_data.allergens_of(entry["food_name"]),
        "数据来源": "《中国食物成分表(第6版)》",
    }


registry.register(
    MCPTool(
        name="generate_recipe",
        description="根据用户目标、热量约束与过敏原生成个性化食谱(规则引擎兜底,LLM 可用时由上层 Agent 增强)",
        owner="DietAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "goal": {"type": "string", "description": "健康目标,如 减脂/增肌/控糖/维持"},
                "calories": {"type": "integer", "description": "每日热量目标(kcal),缺省按用户体测自动估算"},
                "allergens": {"type": "array", "items": {"type": "string"}, "description": "需排除的过敏原列表"},
                "days": {"type": "integer", "description": "生成天数,默认 1", "default": 1},
            },
            "required": ["user_id"],
        },
        handler=lambda **kw: _generate_recipe(**kw),
    )
)


def _generate_recipe(
    user_id: int,
    goal: str = "维持",
    calories: Optional[int] = None,
    allergens: Optional[List[str]] = None,
    days: int = 1,
) -> Dict[str, Any]:
    from app.services.recipe_generator import RecipeGenerator

    db = SessionLocal()
    try:
        profile = _user_profile_dict(db, user_id) or {"age": 30, "height": 170, "weight": 65}
        prefs = _user_preferences(db, user_id)
    finally:
        db.close()

    user_allergens = {p["preference_value"] for p in prefs if p["preference_type"] == "allergy"}
    for a in allergens or []:
        user_allergens.add(a)

    target = calories or RecipeGenerator.estimate_target_calories(profile)
    # 构造禁忌:把过敏原并入 parsed_metrics.risk_tags,复用生成器的禁忌净化
    parsed_metrics = {"risk_tags": sorted(user_allergens), "summary": goal}
    gen = RecipeGenerator()
    plan: List[Dict[str, Any]] = []
    for day in range(max(1, min(days, 7))):
        recipe = gen.build_template_recipe(parsed_metrics, profile, prefs, day_index=day)
        recipe["日期"] = f"第 {day + 1} 天"
        plan.append(recipe)
    return {
        "用户ID": user_id,
        "目标": goal,
        "每日热量目标(kcal)": target,
        "排除过敏原": sorted(user_allergens),
        "膳食方案": plan,
    }


registry.register(
    MCPTool(
        name="query_ingredients",
        description="查询食材信息:产地、季节、营养亮点、价格区间、推荐搭配与注意事项",
        owner="DietAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "ingredient_name": {"type": "string", "description": "食材名称,如 燕麦/西兰花/三文鱼"},
            },
            "required": ["ingredient_name"],
        },
        handler=lambda ingredient_name: _query_ingredients(ingredient_name),
    )
)


def _query_ingredients(ingredient_name: str) -> Dict[str, Any]:
    key = food_data.normalize_food_name(ingredient_name)
    info = food_data.INGREDIENT_INFO.get(key)
    if info is None:
        candidates = [k for k in food_data.INGREDIENT_INFO if k in ingredient_name or ingredient_name in k]
        if candidates:
            info = food_data.INGREDIENT_INFO[candidates[0]]
            key = candidates[0]
    if info is None:
        return {"食材名称": ingredient_name, "结果": None, "提示": "食材库暂无该条目,可用 query_nutrition_database 查营养成分"}
    return {"食材名称": key, **info}


registry.register(
    MCPTool(
        name="query_allergens",
        description="查询用户过敏档案,以及常见过敏原的隐藏来源与严重程度",
        owner="AllergyAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "allergen_type": {"type": "string", "description": "可选,聚焦某类过敏原,如 花生/甲壳类"},
            },
            "required": ["user_id"],
        },
        handler=lambda user_id, allergen_type=None: _query_allergens(user_id, allergen_type),
    )
)


def _query_allergens(user_id: int, allergen_type: Optional[str] = None) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        rows = db.scalars(
            select(TastePreference).where(
                TastePreference.user_id == user_id,
                TastePreference.preference_type == "allergy",
            )
        ).all()
    finally:
        db.close()
    user_allergens = [r.preference_value for r in rows]
    library: Dict[str, Any] = {}
    names = [allergen_type] if allergen_type else list(food_data.ALLERGEN_LIBRARY)
    for n in names:
        if n and n in food_data.ALLERGEN_LIBRARY:
            library[n] = food_data.ALLERGEN_LIBRARY[n]
    return {
        "用户ID": user_id,
        "用户过敏列表": user_allergens,
        "过敏原详情": library,
        "多重过敏提示": "该用户过敏原≥3种,复杂案例建议转接真人营养师" if len(user_allergens) >= 3 else None,
    }


registry.register(
    MCPTool(
        name="check_food_allergen",
        description="检查某食物是否含有指定过敏原,返回命中项、风险等级与替代建议",
        owner="AllergyAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "food_name": {"type": "string", "description": "食物名称,如 蛋糕/虾滑"},
                "allergens": {"type": "array", "items": {"type": "string"}, "description": "待排查的过敏原列表"},
            },
            "required": ["food_name", "allergens"],
        },
        handler=lambda food_name, allergens: _check_food_allergen(food_name, allergens),
    )
)


def _check_food_allergen(food_name: str, allergens: List[str]) -> Dict[str, Any]:
    contained = food_data.allergens_of(food_name)
    hits = [a for a in allergens if a in contained]
    risk = "high" if any(food_data.ALLERGEN_LIBRARY.get(h, {}).get("severity") == "high" for h in hits) else (
        "medium" if hits else "none"
    )
    hidden = [a for a in hits if food_data.ALLERGEN_LIBRARY.get(a, {}).get("hidden_in") and a not in food_name]
    return {
        "食物名称": food_name,
        "待排查过敏原": list(allergens),
        "检出过敏原": hits,
        "风险等级": risk,
        "可食用": not hits,
        "结论": (
            f"不建议食用:含您的过敏原 {'、'.join(hits)}" if hits else "未检出所列过敏原,可适量食用"
        ),
        "隐藏来源提示": [
            {"过敏原": a, "常见隐藏于": food_data.ALLERGEN_LIBRARY[a]["hidden_in"]} for a in hidden
        ],
    }


registry.register(
    MCPTool(
        name="nutritionist_consult",
        description="转接真人营养师(复杂案例/疾病相关/多重过敏),返回排班与预约信息",
        owner="AllergyAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "reason": {"type": "string", "description": "转接原因,如 多重过敏/妊娠营养/慢病饮食"},
            },
            "required": ["user_id", "reason"],
        },
        handler=lambda user_id, reason: _nutritionist_consult(user_id, reason),
    )
)


def _nutritionist_consult(user_id: int, reason: str) -> Dict[str, Any]:
    today = date.today()
    slots = [
        {"营养师": "李静(注册营养师 RD)", "时间": f"{(today + timedelta(days=1)).isoformat()} 10:00-10:45"},
        {"营养师": "王哲(临床营养师)", "时间": f"{(today + timedelta(days=2)).isoformat()} 15:00-15:45"},
    ]
    return {
        "用户ID": user_id,
        "转接原因": reason,
        "排班信息": slots,
        "预约方式": "在「我的-营养师咨询」中选择时段,或回复时段序号由助手代约",
        "说明": "涉及疾病诊疗的饮食方案须由持证营养师/医师复核后执行",
    }


registry.register(
    MCPTool(
        name="record_diet",
        description="记录用户一餐饮食(action=record),或查询历史饮食(action=query)",
        owner="AnalysisAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "action": {"type": "string", "enum": ["record", "query"], "description": "record=写入 / query=查询", "default": "record"},
                "meal_type": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"], "description": "餐次"},
                "foods": {"type": "array", "items": {"type": "string"}, "description": "食物名称列表,如 ['鸡蛋','牛奶']"},
                "date": {"type": "string", "description": "日期 YYYY-MM-DD,默认今天"},
            },
            "required": ["user_id"],
        },
        handler=lambda **kw: _record_diet(**kw),
    )
)


def _record_diet(
    user_id: int,
    action: str = "record",
    meal_type: Optional[str] = None,
    foods: Optional[List[str]] = None,
    date: Optional[str] = None,
) -> Dict[str, Any]:
    from app.services.meal_memory import get_meal_memory

    mem = get_meal_memory()
    if action == "query":
        records = mem.query(user_id, date_from=date)
        return {"用户ID": user_id, "日期": date, "饮食记录": records, "记录数": len(records)}
    if not meal_type or not foods:
        return {"ok": False, "error": "record 需要 meal_type 与 foods 参数"}
    est = [food_data.estimate_dish(f) for f in foods]
    total = {
        k: round(sum(e.get(k, 0) for e in est), 1)
        for k in ("热量", "蛋白质", "脂肪", "碳水")
    }
    rec = mem.add(user_id, meal_type=meal_type, foods=foods, nutrition=total, date=date)
    return {"用户ID": user_id, "已记录": rec, "本餐营养估算": total}


registry.register(
    MCPTool(
        name="query_body_metrics",
        description="查询用户体测数据(身高/体重/BMI/BMR)与最近体检指标趋势",
        owner="AnalysisAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "date_range": {"type": "integer", "description": "回溯天数,默认 90", "default": 90},
            },
            "required": ["user_id"],
        },
        handler=lambda user_id, date_range=90: _query_body_metrics(user_id, date_range),
    )
)


def _query_body_metrics(user_id: int, date_range: int = 90) -> Dict[str, Any]:
    from app.services.recipe_generator import RecipeGenerator

    db = SessionLocal()
    try:
        profile = _user_profile_dict(db, user_id)
        if profile is None:
            return {"ok": False, "error": f"用户 {user_id} 不存在"}
        reports = db.scalars(
            select(HealthReport)
            .where(HealthReport.user_id == user_id)
            .order_by(HealthReport.created_at.desc())
            .limit(5)
        ).all()
    finally:
        db.close()
    h, w = profile.get("height") or 170, profile.get("weight") or 65
    bmi = round(w / ((h / 100) ** 2), 1)
    bmr = round(10 * w + 6.25 * h - 5 * (profile.get("age") or 30) + (5 if profile.get("gender") == "male" else -161))
    return {
        "用户ID": user_id,
        "身高(cm)": h,
        "体重(kg)": w,
        "BMI": bmi,
        "BMR(kcal/日)": bmr,
        "目标热量(kcal/日)": RecipeGenerator.estimate_target_calories(profile),
        "最近体检": [
            {
                "日期": r.created_at.date().isoformat() if r.created_at else None,
                "血糖": r.blood_glucose,
                "收缩压": r.blood_pressure_systolic,
                "舒张压": r.blood_pressure_diastolic,
                "尿酸": r.uric_acid,
                "总胆固醇": r.cholesterol,
                "甘油三酯": r.triglycerides,
            }
            for r in reports
        ],
    }


registry.register(
    MCPTool(
        name="query_health_goal",
        description="查询用户的健康目标(减重/增肌/维持/控糖等)与关联约束",
        owner="AnalysisAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
            },
            "required": ["user_id"],
        },
        handler=lambda user_id: _query_health_goal(user_id),
    )
)


def _query_health_goal(user_id: int) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        prefs = _user_preferences(db, user_id)
    finally:
        db.close()
    goals = [p["preference_value"] for p in prefs if p["preference_type"] == "goal"]
    return {
        "用户ID": user_id,
        "健康目标": goals or ["维持当前体重(未显式设置目标)"],
        "目标来源": "taste_preferences(goal)" if goals else "缺省",
        "关联偏好": [p for p in prefs if p["preference_type"] in ("disliked_food", "allergy")],
    }


registry.register(
    MCPTool(
        name="meal_photo_recognition",
        description="餐食拍照识别:从图片识别食材并估算热量(视觉模型未配置时返回降级提示)",
        owner="AnalysisAgent",
        source="external",
        parameters={
            "type": "object",
            "properties": {
                "image_url": {"type": "string", "description": "餐食图片 URL"},
            },
            "required": ["image_url"],
        },
        handler=lambda image_url: _meal_photo_recognition(image_url),
    )
)


def _meal_photo_recognition(image_url: str) -> Dict[str, Any]:
    from app.core.config import settings

    if not settings.llm_configured:
        return {
            "ok": False,
            "降级": True,
            "提示": "未配置多模态视觉模型,无法识别餐食图片。请改用文字描述食物,由 record_diet 记录",
        }
    # 真实实现:调用视觉大模型(如 GPT-4V / Qwen-VL)对 image_url 做食材检测。
    # Phase 1 保留接口与降级路径,识别逻辑在接入视觉模型后填充。
    return {
        "ok": True,
        "图片": image_url,
        "识别结果": None,
        "提示": "视觉识别通道已就绪,待接入多模态模型端点后生效",
    }


# ====================================================================== 内部工具(3)
registry.register(
    MCPTool(
        name="nutrition_model",
        description="营养模型引擎:基于用户身体数据与目标,计算每日所需热量与三大宏量营养素分配",
        owner="DietAgent",
        source="internal",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "body_data": {
                    "type": "object",
                    "description": "可选覆盖参数 {age,gender,height,weight};缺省读用户档案",
                },
                "goal": {"type": "string", "description": "目标:减脂/增肌/维持/控糖", "default": "维持"},
            },
            "required": ["user_id"],
        },
        handler=lambda user_id, body_data=None, goal="维持": _nutrition_model(user_id, body_data, goal),
    )
)


def _nutrition_model(user_id: int, body_data: Optional[Dict[str, Any]] = None, goal: str = "维持") -> Dict[str, Any]:
    from app.services.recipe_generator import RecipeGenerator

    profile = dict(body_data or {})
    if not {"age", "height", "weight"} <= profile.keys():
        db = SessionLocal()
        try:
            stored = _user_profile_dict(db, user_id) or {}
        finally:
            db.close()
        profile = {**stored, **profile}

    target = RecipeGenerator.estimate_target_calories(profile)
    adjust = {"减脂": 0.8, "增肌": 1.1, "维持": 1.0, "控糖": 1.0}.get(goal, 1.0)
    target = int(round(target * adjust / 50.0) * 50)
    ratios = {"减脂": (0.45, 0.25, 0.30), "增肌": (0.50, 0.25, 0.25)}.get(goal, (0.55, 0.18, 0.27))
    carb_pct, pro_pct, fat_pct = ratios
    return {
        "用户ID": user_id,
        "目标": goal,
        "每日热量(kcal)": target,
        "宏量分配": {
            "碳水(g)": round(target * carb_pct / 4),
            "蛋白质(g)": round(target * pro_pct / 4),
            "脂肪(g)": round(target * fat_pct / 9),
        },
        "供能比": f"碳水{int(carb_pct*100)}% / 蛋白{int(pro_pct*100)}% / 脂肪{int(fat_pct*100)}%",
        "算法": "Mifflin-St Jeor BMR × 活动系数 1.375 × 目标调节",
    }


registry.register(
    MCPTool(
        name="diet_plan_engine",
        description="膳食计划引擎:按营养需求与约束(过敏/忌口/预算)组合出均衡膳食方案",
        owner="DietAgent",
        source="internal",
        parameters={
            "type": "object",
            "properties": {
                "nutrition_needs": {"type": "object", "description": "nutrition_model 的输出(热量与宏量分配)"},
                "constraints": {
                    "type": "object",
                    "description": "约束 {allergens:[], disliked:[], budget:低/中/高}",
                },
                "days": {"type": "integer", "description": "计划天数,默认 1", "default": 1},
            },
            "required": ["nutrition_needs"],
        },
        handler=lambda nutrition_needs, constraints=None, days=1: _diet_plan_engine(nutrition_needs, constraints, days),
    )
)


def _diet_plan_engine(
    nutrition_needs: Dict[str, Any],
    constraints: Optional[Dict[str, Any]] = None,
    days: int = 1,
) -> Dict[str, Any]:
    constraints = constraints or {}
    user_id = nutrition_needs.get("用户ID", 0)
    avoid = list(set(constraints.get("allergens", []) + constraints.get("disliked", [])))
    result = _generate_recipe(
        user_id=user_id,
        goal=nutrition_needs.get("目标", "维持"),
        calories=nutrition_needs.get("每日热量(kcal)"),
        allergens=avoid,
        days=days,
    )
    result["约束"] = {"排除项": avoid, "预算": constraints.get("budget", "中")}
    result["营养需求"] = {
        "每日热量(kcal)": nutrition_needs.get("每日热量(kcal)"),
        "宏量分配": nutrition_needs.get("宏量分配"),
    }
    return result


registry.register(
    MCPTool(
        name="analyze_nutrition",
        description="营养分析算法:统计一段时间内(默认近7天)的营养摄入并计算对目标的达标率",
        owner="AnalysisAgent",
        source="internal",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {"type": "integer", "description": "用户ID"},
                "date_range": {"type": "integer", "description": "统计天数,默认 7", "default": 7},
                "nutrients": {"type": "array", "items": {"type": "string"}, "description": "关注营养素,默认热量/蛋白质/脂肪/碳水"},
            },
            "required": ["user_id"],
        },
        handler=lambda user_id, date_range=7, nutrients=None: _analyze_nutrition(user_id, date_range, nutrients),
    )
)


def _analyze_nutrition(
    user_id: int, date_range: int = 7, nutrients: Optional[List[str]] = None
) -> Dict[str, Any]:
    from app.services.meal_memory import get_meal_memory

    nutrients = nutrients or ["热量", "蛋白质", "脂肪", "碳水"]
    records = get_meal_memory().query(user_id, days=date_range)
    if not records:
        return {
            "用户ID": user_id,
            "统计区间(天)": date_range,
            "结果": None,
            "提示": "区间内没有饮食记录,请先用 record_diet 记录餐食",
        }
    days = max(1, len({r["date"] for r in records}))
    totals = {
        n: round(sum((r.get("nutrition") or {}).get(n, 0) for r in records) / days, 1) for n in nutrients
    }
    needs = _nutrition_model(user_id, goal="维持")
    targets = {"热量": needs["每日热量(kcal)"]}
    for k, v in (needs.get("宏量分配") or {}).items():
        targets[k.rstrip("(g)")] = v
    rates = {
        n: round(min(150.0, totals[n] / targets[n] * 100), 1)
        for n in nutrients
        if targets.get(n)
    }
    return {
        "用户ID": user_id,
        "统计区间(天)": days,
        "日均摄入": totals,
        "日均目标": {k: targets.get(k) for k in nutrients if k in targets},
        "达标率(%)": rates,
        "结论": "；".join(
            f"{n}达标率 {rates[n]}%{'(偏低,建议增加)' if rates[n] < 80 else '(超量,建议控制)' if rates[n] > 120 else '(正常)'}"
            for n in rates
        ),
    }
