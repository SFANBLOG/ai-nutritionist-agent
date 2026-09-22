"""滑动窗口限流器(零第三方依赖)

蓝图 Web 服务层:限流防刷,支撑日均 8000+ 次营养咨询。
按「用户 + 场景」维度计数,窗口内超出配额返回 429。
生产多实例部署时,把 _buckets 换成 Redis ZSET 即可(接口不变)。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple

from fastapi import Depends, HTTPException, Request, status

from app.core.config import settings
from app.core.security import get_current_user
from app.models.user import User


class SlidingWindowLimiter:
    """线程安全的滑动窗口计数器:check(key) 返回窗口内是否还有配额"""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window = window_seconds
        self._lock = threading.Lock()
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, key: str) -> Tuple[bool, int, float]:
        """记录一次请求;返回 (是否放行, 剩余配额, 建议重试秒数)"""
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets[key]
            cutoff = now - self.window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry = round(bucket[0] + self.window - now, 1)
                return False, 0, max(0.1, retry)
            bucket.append(now)
            return True, self.limit - len(bucket), 0.0

    def remaining(self, key: str) -> int:
        with self._lock:
            bucket = self._buckets.get(key)
            if not bucket:
                return self.limit
            cutoff = time.monotonic() - self.window
            return max(0, self.limit - sum(1 for t in bucket if t > cutoff))


# 对话接口专用限流器(配额来自 Settings,可在 .env 覆盖)
chat_limiter = SlidingWindowLimiter(
    limit=settings.RATE_LIMIT_CHAT_REQUESTS,
    window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
)


def rate_limit_chat(request: Request, current_user: User = Depends(get_current_user)) -> User:
    """FastAPI 依赖:对话接口限流(按用户隔离),超限 429 + Retry-After"""
    if not settings.RATE_LIMIT_ENABLED:
        return current_user
    key = f"chat:{current_user.id}"
    ok, remaining, retry = chat_limiter.check(key)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"请求过于频繁,请 {retry} 秒后重试(限流 {chat_limiter.limit} 次/{int(chat_limiter.window)}s)",
            headers={"Retry-After": str(int(retry) + 1)},
        )
    request.state.rate_limit_remaining = remaining
    return current_user
