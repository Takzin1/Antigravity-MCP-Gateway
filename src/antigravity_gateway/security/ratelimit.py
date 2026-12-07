"""In-process token-bucket rate limiter (per agent)."""

from __future__ import annotations

import threading
import time

from ..errors import GatewayError


class RateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, per_minute: int) -> None:
        if per_minute <= 0:
            return
        capacity = float(per_minute)
        rate = per_minute / 60.0
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (capacity, now))
            tokens = min(capacity, tokens + (now - last) * rate)
            if tokens < 1.0:
                retry = (1.0 - tokens) / rate
                self._buckets[key] = (tokens, now)
                raise GatewayError("RATE_LIMITED", f"rate limit {per_minute}/min exceeded", {"retry_after_s": round(retry, 2)})
            self._buckets[key] = (tokens - 1.0, now)
