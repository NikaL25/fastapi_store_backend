from __future__ import annotations

from collections import defaultdict, deque
import logging
import threading
import time
from typing import Any, Callable, Optional
import json

from fastapi import HTTPException, Request, status
import redis

from ..config import settings

logger = logging.getLogger(__name__)


class RedisOrMemoryStore:
    """
    Provides Redis-backed caching and sliding-window rate limiting with automatic
    thread-safe in-memory fallback when REDIS_URL is unset or temporarily unreachable.
    """

    def __init__(self) -> None:
        self._redis_client: Optional[redis.Redis] = None
        self._redis_checked = False
        self._lock = threading.Lock()
        self._memory_cache: dict[str, tuple[float, str]] = {}
        self._memory_windows: dict[str, deque[float]] = defaultdict(deque)

    def _get_redis(self) -> Optional[redis.Redis]:
        if not settings.redis_url:
            return None
        if self._redis_client is not None:
            return self._redis_client
        if not self._redis_checked:
            self._redis_checked = True
            try:
                client = redis.Redis.from_url(
                    settings.redis_url,
                    decode_responses=True,
                    socket_connect_timeout=2,
                    socket_timeout=2,
                )
                client.ping()
                self._redis_client = client
                logger.info("Connected to Redis successfully.")
            except Exception as exc:
                logger.warning("Redis unavailable (%s); falling back to in-memory store.", exc)
                self._redis_client = None
        return self._redis_client

    def reset_in_memory(self) -> None:
        with self._lock:
            self._memory_cache.clear()
            self._memory_windows.clear()

    # ---- Caching ----

    def get_json(self, key: str) -> Optional[Any]:
        client = self._get_redis()
        if client is not None:
            try:
                raw = client.get(key)
                return json.loads(raw) if raw is not None else None
            except Exception as exc:
                logger.warning("Redis GET failed for %s: %s", key, exc)

        now = time.monotonic()
        with self._lock:
            entry = self._memory_cache.get(key)
            if entry is None:
                return None
            expires_at, raw_val = entry
            if now >= expires_at:
                del self._memory_cache[key]
                return None
            return json.loads(raw_val)

    def set_json(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> None:
        ttl = ttl_seconds or settings.cache_ttl_seconds
        serialized = json.dumps(value, default=str)
        client = self._get_redis()
        if client is not None:
            try:
                client.setex(key, ttl, serialized)
                return
            except Exception as exc:
                logger.warning("Redis SETEX failed for %s: %s", key, exc)

        with self._lock:
            self._memory_cache[key] = (time.monotonic() + ttl, serialized)

    def invalidate_prefix(self, prefix: str) -> None:
        client = self._get_redis()
        if client is not None:
            try:
                keys = list(client.scan_iter(match=f"{prefix}*", count=100))
                if keys:
                    client.delete(*keys)
            except Exception as exc:
                logger.warning("Redis cache invalidation failed for %s*: %s", prefix, exc)

        with self._lock:
            to_delete = [k for k in self._memory_cache if k.startswith(prefix)]
            for k in to_delete:
                del self._memory_cache[k]

    # ---- Rate Limiting ----

    def check_rate_limit(self, bucket_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """
        Returns (allowed, retry_after_seconds).
        """
        if settings.app_env == "testing" and bucket_key.startswith("rl:bypass:"):
            return True, 0

        client = self._get_redis()
        if client is not None:
            try:
                pipe = client.pipeline()
                pipe.incr(bucket_key)
                pipe.ttl(bucket_key)
                current_count, ttl = pipe.execute()
                if current_count == 1 or ttl < 0:
                    client.expire(bucket_key, window_seconds)
                    ttl = window_seconds
                if current_count > limit:
                    return False, max(1, int(ttl))
                return True, 0
            except Exception as exc:
                logger.warning("Redis rate limit failed (%s); using memory fallback.", exc)

        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._memory_windows[bucket_key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(window_seconds - (now - dq[0])))
                return False, retry_after
            dq.append(now)
            return True, 0


runtime_store = RedisOrMemoryStore()


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_dependency(scope: str, limit: int, window_seconds: int = 60) -> Callable[[Request], None]:
    def _enforce(request: Request) -> None:
        client_ip = get_client_ip(request)
        key = f"rl:{scope}:{client_ip}"
        allowed, retry_after = runtime_store.check_rate_limit(key, limit, window_seconds)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many requests. Please try again in {retry_after} seconds.",
                headers={"Retry-After": str(retry_after)},
            )

    return _enforce
