"""记忆系统长期存储模型(蓝图 3.3 节 长期记忆 4 表)

表映射说明:
  - user_profiles      → 由现有 users 表承担(年龄/性别/身高/体重等身体档案)
  - diet_plans         → 本模块 DietPlan(A2A 生成的膳食方案持久化)
  - nutrition_analysis → 本模块 NutritionAnalysis(营养分析结果快照)
  - meal_records       → 本模块 MealRecord(逐餐饮食日志)
"""
import enum

from sqlalchemy import (
    JSON,
    Column,
    Date,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from app.core.database import Base
from app.core.time_utils import now_cn
from app.models.recipe import MealType


def _enum(enum_cls):
    """统一使用 VARCHAR + CHECK 存储枚举,兼容 SQLite / MySQL"""
    return SAEnum(enum_cls, native_enum=False, values_callable=lambda e: [m.value for m in e])


class MealRecord(Base):
    """饮食记录表:用户逐餐打卡,是营养分析闭环的数据源"""

    __tablename__ = "meal_records"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    record_date = Column(Date, nullable=False, comment="用餐日期")
    meal_type = Column(_enum(MealType), nullable=False)
    foods = Column(JSON, nullable=False, comment="食物清单,如 ['鸡蛋','牛奶']")
    calories = Column(Float, default=0, comment="本餐热量(kcal)")
    protein = Column(Float, default=0, comment="蛋白质(g)")
    fat = Column(Float, default=0, comment="脂肪(g)")
    carbohydrate = Column(Float, default=0, comment="碳水(g)")
    fiber = Column(Float, default=0, comment="膳食纤维(g)")
    source = Column(String(20), default="text", comment="来源: text / manual / photo")
    note = Column(Text, comment="备注")
    created_at = Column(DateTime(timezone=True), default=now_cn)

    user = relationship("User", backref="meal_records")

    __table_args__ = (Index("ix_meal_records_user_date", "user_id", "record_date"),)


class NutritionAnalysis(Base):
    """营养分析结果表:一段时间窗口的摄入统计与达标率快照"""

    __tablename__ = "nutrition_analysis"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    date_from = Column(Date, nullable=False, comment="统计起始日")
    date_to = Column(Date, nullable=False, comment="统计截止日")
    days = Column(Integer, default=1, comment="统计天数")
    avg_intake = Column(JSON, comment="日均摄入 {热量, 蛋白质, 脂肪, 碳水}")
    targets = Column(JSON, comment="日均目标")
    compliance = Column(JSON, comment="达标率 {营养素: 百分比}")
    conclusion = Column(Text, comment="结论摘要")
    created_at = Column(DateTime(timezone=True), default=now_cn)

    user = relationship("User", backref="nutrition_analyses")

    __table_args__ = (Index("ix_nutrition_analysis_user_range", "user_id", "date_from", "date_to"),)


class DietPlanStatus(str, enum.Enum):
    ACTIVE = "active"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class DietPlan(Base):
    """膳食计划表:A2A 生成的方案落库,支持执行进度跟踪"""

    __tablename__ = "diet_plans"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(200), nullable=False, comment="计划名称")
    goal = Column(String(50), comment="健康目标: 减脂/增肌/控糖/维持")
    daily_calories = Column(Integer, default=0, comment="每日热量目标(kcal)")
    macro_targets = Column(JSON, comment="宏量目标 {碳水, 蛋白质, 脂肪}")
    allergens = Column(JSON, comment="排除的过敏原列表")
    start_date = Column(Date, nullable=False)
    days = Column(Integer, default=1, comment="计划天数")
    plan_data = Column(JSON, comment="完整膳食方案(按天/餐次/菜品)")
    status = Column(_enum(DietPlanStatus), default=DietPlanStatus.ACTIVE)
    source = Column(String(20), default="a2a", comment="来源: a2a / workflow")
    created_at = Column(DateTime(timezone=True), default=now_cn)
    updated_at = Column(DateTime(timezone=True), default=now_cn, onupdate=now_cn)

    user = relationship("User", backref="diet_plans")

    __table_args__ = (Index("ix_diet_plans_user_status", "user_id", "status"),)
