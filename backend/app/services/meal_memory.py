"""饮食记录记忆(Phase 2:数据库持久化)

蓝图 3.3 节长期记忆:逐餐饮食日志落 meal_records 表,
重启进程/多实例共享同一份数据;DB 不可用时自动回退进程内存储,
保证离线测试与降级场景可用。

对外接口与 Phase 1 保持不变:
  add(user_id, meal_type, foods, nutrition, date) -> record dict
  query(user_id, date_from=None, days=None)       -> [record dict]
"""
from __future__ import annotations

import threading
from collections import defaultdict
from datetime import date as _date
from datetime import timedelta
from typing import Any, Dict, List, Optional

# MCP/分析层使用的中文字段 ↔ meal_records 表列
FIELD_MAP = {
    "热量": "calories",
    "蛋白质": "protein",
    "脂肪": "fat",
    "碳水": "carbohydrate",
    "膳食纤维": "fiber",
}
_MAP_BACK = {v: k for k, v in FIELD_MAP.items()}

MAX_RECORDS_PER_USER = 500  # 仅回退模式使用


class MealMemory:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fallback: Dict[int, List[Dict[str, Any]]] = defaultdict(list)

    # ------------------------------------------------------------ 写
    def add(
        self,
        user_id: int,
        meal_type: str,
        foods: List[str],
        nutrition: Dict[str, float],
        date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """写入一餐记录;优先落库,失败回退进程内"""
        record_date = _date.fromisoformat(date) if date else _date.today()
        try:
            from app.core.database import SessionLocal
            from app.models.memory import MealRecord
            from app.models.recipe import MealType

            values = {col: float((nutrition or {}).get(cn, 0) or 0) for cn, col in FIELD_MAP.items()}
            db = SessionLocal()
            try:
                row = MealRecord(
                    user_id=user_id,
                    record_date=record_date,
                    meal_type=MealType(meal_type),
                    foods=list(foods or []),
                    source="text",
                    **values,
                )
                db.add(row)
                db.commit()
            finally:
                db.close()
        except Exception:
            # 表不存在/连接失败等 → 回退进程内,保证链路不断
            with self._lock:
                bucket = self._fallback[user_id]
                bucket.append(
                    {
                        "date": record_date.isoformat(),
                        "meal_type": meal_type,
                        "foods": list(foods or []),
                        "nutrition": dict(nutrition or {}),
                    }
                )
                if len(bucket) > MAX_RECORDS_PER_USER:
                    del bucket[: len(bucket) - MAX_RECORDS_PER_USER]
        return {
            "date": record_date.isoformat(),
            "meal_type": meal_type,
            "foods": list(foods or []),
            "nutrition": dict(nutrition or {}),
        }

    # ------------------------------------------------------------ 读
    def query(self, user_id: int, date_from: Optional[str] = None, days: Optional[int] = None) -> List[Dict[str, Any]]:
        """查询历史记录(DB + 回退桶合并),返回与 Phase 1 同结构的 dict 列表"""
        records: List[Dict[str, Any]] = []
        try:
            from app.core.database import SessionLocal
            from app.models.memory import MealRecord

            db = SessionLocal()
            try:
                rows = (
                    db.query(MealRecord)
                    .filter(MealRecord.user_id == user_id)
                    .order_by(MealRecord.record_date.asc(), MealRecord.id.asc())
                    .all()
                )
                for r in rows:
                    records.append(
                        {
                            "date": r.record_date.isoformat() if r.record_date else None,
                            "meal_type": r.meal_type.value if r.meal_type else None,
                            "foods": list(r.foods or []),
                            "nutrition": {
                                cn: float(getattr(r, col, 0) or 0) for cn, col in FIELD_MAP.items()
                            },
                        }
                    )
            finally:
                db.close()
        except Exception:
            pass  # DB 不可用时仅返回回退桶
        with self._lock:
            records.extend(dict(r) for r in self._fallback.get(user_id, []))
        if days:
            cutoff = (_date.today() - timedelta(days=days)).isoformat()
            records = [r for r in records if (r.get("date") or "") >= cutoff]
        if date_from:
            records = [r for r in records if r.get("date") == date_from]
        return records


_meal_memory: Optional[MealMemory] = None


def get_meal_memory() -> MealMemory:
    global _meal_memory
    if _meal_memory is None:
        _meal_memory = MealMemory()
    return _meal_memory
