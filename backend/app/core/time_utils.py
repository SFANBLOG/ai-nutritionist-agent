"""统一时间工具:业务时间一律使用北京时间(Asia/Shanghai)。

为什么需要它
------------
原先所有模型都用 ``server_default=func.now()`` 让数据库提供"当前时间",
但"当前时间"的语义随数据库而异,且列本身不保存时区:

- SQLite: ``CURRENT_TIMESTAMP`` 恒为 **UTC**(与机器/容器时区无关);
- MySQL:  ``NOW()`` 取**会话时区**(docker-compose 里设了 ``TZ=Asia/Shanghai``);
- ``DATETIME`` 列不保存时区,读回来是 naive datetime,序列化后不带 ``Z``/偏移。

于是托管平台(SQLite)写入的时间比实际早 8 小时,前端又按本地时间原样渲染,
表现为"下午上传的报告显示成上午"。另外 ``DateTime(timezone=True)`` 只在
PostgreSQL 上生成 ``TIMESTAMP WITH TIME ZONE``,在 SQLite / MySQL 上会被
忽略,容易造成"时区已经处理过"的错觉。

约定
----
时间统一在后端 Python 侧显式取值,不再依赖数据库的当前时间;存库为
"北京时间墙钟 + naive datetime"(DATETIME 不保存时区),前端 ``new Date()``
按浏览器本地时间解析即可正确显示,无需改动前端。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

try:  # pragma: no cover - 仅在镜像缺少 tzdata 时才走到
    CN_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 退化为固定 UTC+8,避免应用启动失败
    CN_TZ = timezone(timedelta(hours=8), "CST")


def now_cn() -> datetime:
    """当前北京时间(naive,不带 tzinfo)。

    去掉 tzinfo 是因为 SQLite / MySQL 的 DATETIME 都不保存时区,保留
    tzinfo 只会在绑定参数时被静默丢弃,反而让调用方误以为时区已保留。
    """
    return datetime.now(CN_TZ).replace(tzinfo=None)


def today_cn() -> date:
    """当前北京日期,用于菜单起始日期等纯日期字段。"""
    return now_cn().date()
