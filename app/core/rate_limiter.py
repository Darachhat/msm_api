import math
import threading
import time
from collections import deque
from typing      import Deque, Dict, Tuple

from fastapi import HTTPException, status

from app.core.config import settings


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding window rate limiter for login brute-force protection."""

    def __init__(self, max_attempts: int, window_seconds: int):
        self.max_attempts   = max_attempts
        self.window_seconds = window_seconds
        self._lock          = threading.Lock()
        self._attempts      : Dict[str, Deque[float]] = {}


    def _prune(self, bucket: Deque[float], now: float) -> None:
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()


    def is_limited(self, key: str) -> Tuple[bool, int]:
        """Return (is_limited, retry_after_seconds) for a rate-limit key."""
        now = time.monotonic()
        with self._lock:
            bucket = self._attempts.get(key)
            if not bucket:
                return False, 0
            self._prune(bucket, now)
            if not bucket:
                del self._attempts[key]
                return False, 0
            if len(bucket) >= self.max_attempts:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                return True, retry_after
            return False, 0


    def record_attempt(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            bucket = self._attempts.setdefault(key, deque())
            self._prune(bucket, now)
            bucket.append(now)


    def reset(self, key: str) -> bool:
        with self._lock:
            return self._attempts.pop(key, None) is not None


    def reset_all(self) -> int:
        with self._lock:
            count = len(self._attempts)
            self._attempts.clear()
            return count


    def snapshot(self, limiter_name: str = "login") -> list[dict]:
        """Return live state of all tracked rate-limit keys (pruning expired entries)."""
        now   = time.monotonic()
        items = []
        with self._lock:
            stale_keys = []
            for key, bucket in self._attempts.items():
                self._prune(bucket, now)
                if not bucket:
                    stale_keys.append(key)
                    continue
                attempts    = len(bucket)
                is_limited  = attempts >= self.max_attempts
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0]))) if is_limited else 0
                ttl_seconds = max(1, math.ceil(self.window_seconds - (now - bucket[-1])))
                items.append({
                    "limiter"             : limiter_name
                    , "key"               : key
                    , "attempts"          : attempts
                    , "max_attempts"      : self.max_attempts
                    , "window_seconds"    : self.window_seconds
                    , "is_limited"        : is_limited
                    , "retry_after_seconds": retry_after
                    , "ttl_seconds"       : ttl_seconds
                })
            for k in stale_keys:
                self._attempts.pop(k, None)
        items.sort(key = lambda x: (not x["is_limited"], -x["attempts"], -x["retry_after_seconds"]))
        return items


    def enforce(self, keys: list[str]) -> None:
        """Raise HTTP 429 with Retry-After header if any key exceeds the sliding window limit."""
        max_retry = 0
        for key in keys:
            limited, retry_after = self.is_limited(key)
            if limited and retry_after > max_retry:
                max_retry = retry_after
        if max_retry > 0:
            raise HTTPException(
                status_code = status.HTTP_429_TOO_MANY_REQUESTS
                , detail    = f"Too many login attempts. Please try again in {max_retry} seconds."
                , headers   = {"Retry-After": str(max_retry)}
            )


login_rate_limiter = SlidingWindowRateLimiter(
    max_attempts     = settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS
    , window_seconds = settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS
)

register_rate_limiter = SlidingWindowRateLimiter(
    max_attempts     = 10
    , window_seconds = 900
)
