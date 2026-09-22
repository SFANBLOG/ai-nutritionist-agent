#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一次性订正历史时间数据:把库中按 UTC 写入的时间改成北京时间(+8h)。

背景
----
修复前所有时间列都依赖数据库的 ``CURRENT_TIMESTAMP`` / ``NOW()`` 取值:

- SQLite 的 ``CURRENT_TIMESTAMP`` **恒为 UTC**(托管平台 PocketBay 走 SQLite);
- MySQL 的 ``NOW()`` 取会话时区(docker-compose 设了 ``TZ=Asia/Shanghai``,
  所以 Docker 环境本来就是北京时间)。

因此本脚本**只适用于以 UTC 写库的环境(如 PocketBay 上的 SQLite)**。
若你的 MySQL 一直按北京时间写入,再执行本脚本会把时间又推后 8 小时。
请务必先跑 ``--dry-run`` 核对输出值是否符合真实发生时间,再决定 ``--apply``。

用法(在 backend/ 目录下执行)::

    python scripts/fix_timezone_offset.py                  # 预览,不写库
    python scripts/fix_timezone_offset.py --apply          # 执行(SQLite 自动备份)
    python scripts/fix_timezone_offset.py --offset-hours 8 --apply

安全措施
--------
1. 默认只预览,必须显式 ``--apply`` 才写库;
2. SQLite 环境写库前自动备份 .db 文件;
3. 执行成功后在 ``audit_events`` 写入标记,重复执行会被拦截(除非 ``--force``);
4. 写回使用字面量 SQL,避免 SQLAlchemy 的 ``onupdate`` 在迁移过程中
   "顺手刷新" updated_at 造成二次偏移。

说明:本脚本只订正"已存在"的旧数据;修复后的新数据由 ``app.core.time_utils``
在后端按北京时间显式写入,不会再出现偏移。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import DateTime, bindparam, inspect, select, text  # noqa: E402

from app import models  # noqa: E402,F401  导入模型包以注册表结构到 Base.metadata
from app.core.config import settings  # noqa: E402
from app.core.database import Base, engine  # noqa: E402

#: 需要订正的表 -> 时间列(与 models/ 保持一致)
TARGETS: dict[str, list[str]] = {
    "users": ["created_at", "updated_at"],
    "health_reports": ["created_at"],
    "taste_preferences": ["created_at"],
    "recipes": ["created_at", "updated_at", "reviewed_at"],
    "daily_menus": ["created_at"],
    "meals": ["created_at"],
    "dishes": ["created_at"],
    "audit_events": ["created_at"],
}

#: 防重复执行的标记
MARKER_ACTION = "timezone_offset_fix"


def _sqlite_path() -> Path | None:
    """当前库是 SQLite 时返回其文件路径,否则 None"""
    if not settings.is_sqlite:
        return None
    return Path(settings.DATABASE_URL.split("///", 1)[-1])


def _backup_sqlite() -> Path | None:
    """写库前备份 SQLite 文件(非 SQLite 返回 None)"""
    path = _sqlite_path()
    if not path or not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_suffix(path.suffix + f".bak-{stamp}")
    shutil.copy2(path, backup)
    return backup


def _already_migrated(conn, tables: set[str]) -> bool:
    """检查 audit_events 中是否已有本次迁移的标记"""
    if "audit_events" not in tables:
        return False
    try:
        row = conn.execute(
            text("SELECT 1 FROM audit_events WHERE action = :a LIMIT 1"),
            {"a": MARKER_ACTION},
        ).first()
    except Exception:  # pragma: no cover - 老库可能缺列
        return False
    return row is not None


def _write_marker(conn, tables: set[str]) -> None:
    """写入迁移标记,防止脚本被重复执行"""
    if "audit_events" not in tables:
        return
    now = datetime.now().replace(microsecond=0)
    conn.execute(
        text(
            "INSERT INTO audit_events (actor_user_id, action, resource_type, resource_id, details, created_at) "
            "VALUES (NULL, :a, 'database', 'timezone', :d, :t)"
        ),
        {"a": MARKER_ACTION, "d": "historical timestamps shifted to Beijing time", "t": now},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="订正历史时间偏移(+8h 变北京时间)")
    parser.add_argument("--offset-hours", type=float, default=8.0, help="偏移小时数,默认 8")
    parser.add_argument("--apply", action="store_true", help="实际写库(默认只预览)")
    parser.add_argument("--force", action="store_true", help="忽略重复执行标记,强制再跑一次")
    parser.add_argument("--sample", type=int, default=3, help="每列预览几行,默认 3")
    args = parser.parse_args()

    delta = timedelta(hours=args.offset_hours)
    print("=" * 64)
    print(f"历史时间订正 [{'执行' if args.apply else '预览'}]  偏移 +{args.offset_hours}h")
    print(f"目标数据库: {settings.DATABASE_URL}")
    print("=" * 64)

    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names())
        migrated = _already_migrated(conn, tables)

    if migrated and not args.force:
        print("\n检测到本库已执行过时间订正(存在审计标记),为避免重复 +8h 已中止。")
        print("如确认需要再执行一次,请追加 --force。")
        return 1

    backup: Path | None = None
    if args.apply:
        backup = _backup_sqlite()
        print(f"备份: {backup}" if backup else "备份: 跳过(非 SQLite 或文件不存在)")

    total_rows = 0
    with engine.begin() as conn:
        for table_name, columns in TARGETS.items():
            if table_name not in tables:
                continue
            table = Base.metadata.tables.get(table_name)
            if table is None:
                continue

            snapshots: list[tuple[str, list[tuple[int, datetime]]]] = []
            for column_name in columns:
                column = table.c.get(column_name)
                if column is None:
                    continue
                rows = conn.execute(select(table.c.id, column)).all()
                pending = [(rid, value) for rid, value in rows if value is not None]
                if pending:
                    snapshots.append((column_name, pending))

            for column_name, pending in snapshots:
                print(f"\n[{table_name}.{column_name}] 命中 {len(pending)} 行")
                for rid, value in pending[: args.sample]:
                    print(f"    id={rid:<5} {value}  ->  {value + delta}")
                if len(pending) > args.sample:
                    print(f"    ... 其余 {len(pending) - args.sample} 行同理")

                if not args.apply:
                    total_rows += len(pending)
                    continue

                stmt = text(
                    f"UPDATE {table_name} SET {column_name} = :value WHERE id = :row_id"
                ).bindparams(bindparam("value", type_=DateTime()))
                for rid, value in pending:
                    conn.execute(stmt, {"value": value + delta, "row_id": rid})
                total_rows += len(pending)

        if args.apply and total_rows:
            _write_marker(conn, tables)

    print("\n" + "=" * 64)
    if args.apply:
        print(f"完成:共更新 {total_rows} 个时间字段")
        if backup:
            print(f"如需回滚,可用备份覆盖:{backup}")
    else:
        print(f"预览结束:待更新 {total_rows} 个时间字段(未写库)")
        print("确认无误后加 --apply 执行。")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
