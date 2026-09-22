"""对话记忆服务(蓝图 3.3 节 记忆系统)

两层结构:
  短期记忆: 进程内 TTL 缓存(默认 30 分钟),保存会话上下文窗口,
            用于多轮对话指代消解("把上面那个方案改成七天")。
  长期记忆: MySQL/SQLite 持久化 —— meal_records / nutrition_analysis /
            diet_plans 三张表(身体档案 user_profiles 由 users 表承担)。

蓝图映射: TTLCache(maxsize=256, ttl=1800) → 本模块 _TTLCache(零第三方依赖)。
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from datetime import date as _date
from typing import Any, Dict, List, Optional

SHORT_TERM_TTL_SECONDS = 30 * 60  # 蓝图: 30 分钟
SHORT_TERM_MAX_SESSIONS = 256  # 蓝图: maxsize=256
MAX_TURNS_PER_SESSION = 20  # 会话上下文窗口上限(轮)


class _TTLCache:
    """线程安全的 TTL + LRU 缓存(等价 cachetools.TTLCache,零依赖实现)"""

    def __init__(self, maxsize: int, ttl: float) -> None:
        self.maxsize = maxsize
        self.ttl = ttl
        self._data: "OrderedDict[Any, tuple]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key, default=None):
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return default
            value, expire_at = item
            if time.monotonic() > expire_at:
                del self._data[key]
                return default
            self._data.move_to_end(key)
            return value

    def set(self, key, value):
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
            self._data[key] = (value, time.monotonic() + self.ttl)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def __contains__(self, key):
        return self.get(key, _MISSING) is not _MISSING

    def __len__(self):
        with self._lock:
            now = time.monotonic()
            return sum(1 for _, (_, exp) in self._data.items() if now <= exp)


_MISSING = object()

# 会话短期记忆: session_key(user_id 或 session_id) → [{"role","content","ts"}]
_short_term = _TTLCache(maxsize=SHORT_TERM_MAX_SESSIONS, ttl=SHORT_TERM_TTL_SECONDS)


# ------------------------------------------------------------------ 短期记忆
def remember_turn(session_key: str, user_text: str, assistant_text: str) -> None:
    """记录一轮对话(用户 + 助手),超出窗口自动丢弃最旧轮次"""
    now = time.time()
    turns = _short_term.get(session_key, [])
    turns = turns + [
        {"role": "user", "content": user_text, "ts": now},
        {"role": "assistant", "content": assistant_text, "ts": now},
    ]
    _short_term.set(session_key, turns[-MAX_TURNS_PER_SESSION * 2:])


def get_context(session_key: str, last_n_turns: int = 5) -> List[Dict[str, Any]]:
    """取最近 N 轮对话上下文(供 LLM 消解指代)"""
    turns = _short_term.get(session_key, [])
    return turns[-last_n_turns * 2:]


def clear_session(session_key: str) -> None:
    _short_term.set(session_key, [])


def short_term_stats() -> Dict[str, Any]:
    return {
        "active_sessions": len(_short_term),
        "ttl_seconds": int(SHORT_TERM_TTL_SECONDS),
        "max_sessions": SHORT_TERM_MAX_SESSIONS,
    }


# ------------------------------------------------------------------ 长期记忆:饮食记录概览
def meal_records_summary(user_id: int, days: int = 7) -> List[Dict[str, Any]]:
    """近 N 天逐日摄入聚合(热量/蛋白质/脂肪/碳水),供记忆概览接口展示"""
    from app.services.meal_memory import get_meal_memory

    by_day: Dict[str, Dict[str, Any]] = {}
    for r in get_meal_memory().query(user_id, days=days):
        d = r.get("date")
        if not d:
            continue
        day = by_day.setdefault(
            d,
            {"date": d, "餐次": 0, "热量": 0.0, "蛋白质": 0.0, "脂肪": 0.0, "碳水": 0.0, "膳食纤维": 0.0},
        )
        day["餐次"] += 1
        n = r.get("nutrition") or {}
        for k in ("热量", "蛋白质", "脂肪", "碳水", "膳食纤维"):
            day[k] = round(day[k] + float(n.get(k, 0) or 0), 1)
    return [by_day[k] for k in sorted(by_day)]


# ------------------------------------------------------------------ 长期记忆:膳食计划
def save_diet_plan(
    user_id: int,
    plan: Dict[str, Any],
    needs: Optional[Dict[str, Any]] = None,
    name: Optional[str] = None,
    source: str = "a2a",
) -> Optional[int]:
    """把 A2A 生成的膳食方案落库 diet_plans,返回计划 ID"""
    from app.core.database import SessionLocal
    from app.models.memory import DietPlan

    days = len(plan.get("膳食方案", [])) or 1
    record = DietPlan(
        user_id=user_id,
        name=name or f"{plan.get('目标', '维持')}膳食方案({days}天)",
        goal=plan.get("目标"),
        daily_calories=plan.get("每日热量目标(kcal)") or (needs or {}).get("每日热量(kcal)"),
        macro_targets=(needs or {}).get("宏量分配"),
        allergens=plan.get("排除过敏原", []),
        start_date=_date.today(),
        days=days,
        plan_data=plan,
        source=source,
    )
    db = SessionLocal()
    try:
        db.add(record)
        db.commit()
        db.refresh(record)
        return record.id
    except Exception:
        db.rollback()
        return None
    finally:
        db.close()


def list_diet_plans(user_id: int, limit: int = 20) -> List[Dict[str, Any]]:
    from app.core.database import SessionLocal
    from app.models.memory import DietPlan

    db = SessionLocal()
    try:
        rows = (
            db.query(DietPlan)
            .filter(DietPlan.user_id == user_id)
            .order_by(DietPlan.created_at.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": r.id,
                "name": r.name,
                "goal": r.goal,
                "daily_calories": r.daily_calories,
                "days": r.days,
                "status": r.status.value if r.status else None,
                "start_date": r.start_date.isoformat() if r.start_date else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    finally:
        db.close()


# ------------------------------------------------------------------ 长期记忆:分析快照
def save_nutrition_analysis(
    user_id: int,
    date_from: _date,
    date_to: _date,
    days: int,
    avg_intake: Dict[str, float],
    targets: Dict[str, Any],
    compliance: Dict[str, float],
    conclusion: str,
) -> Optional[int]:
    from app.core.database import SessionLocal
    from app.models.memory import NutritionAnalysis

    record = NutritionAnalysis(
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        days=days,
        avg_intake=avg_intake,
        targets=targets,
        compliance=compliance,
        conclusion=conclusion,
    )
    db = SessionLocal()
    try:
        db.add(record)
        db.commit()
        db.refresh(record)
        return record.id
    except Exception:
        db.rollback()
        return None
    finally:
        db.close()


def latest_analysis(user_id: int) -> Optional[Dict[str, Any]]:
    from app.core.database import SessionLocal
    from app.models.memory import NutritionAnalysis

    db = SessionLocal()
    try:
        row = (
            db.query(NutritionAnalysis)
            .filter(NutritionAnalysis.user_id == user_id)
            .order_by(NutritionAnalysis.created_at.desc())
            .first()
        )
        if row is None:
            return None
        return {
            "id": row.id,
            "date_from": row.date_from.isoformat() if row.date_from else None,
            "date_to": row.date_to.isoformat() if row.date_to else None,
            "days": row.days,
            "avg_intake": row.avg_intake,
            "targets": row.targets,
            "compliance": row.compliance,
            "conclusion": row.conclusion,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
    finally:
        db.close()
