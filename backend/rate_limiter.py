"""
In-memory sliding-window rate limiter for abuse protection.

Designed to protect CPU-intensive OpenCV redaction, quota-limited VLM endpoints,
and SMTP dispatch from single-client flooding.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import deque
from typing import Callable

from fastapi import HTTPException, Request

DEFAULT_MAX_TRACKED_KEYS = 10_000


def env_positive_int(name: str, default: int, minimum: int = 1) -> int:
    """Parse a positive integer environment variable safely."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by scope and client IP."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = DEFAULT_MAX_TRACKED_KEYS,
    ) -> None:
        self._clock = clock
        self._max_keys = max(100, int(max_keys))
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check_and_record(
        self,
        key: str,
        limit: int,
        window_seconds: float,
    ) -> tuple[bool, int]:
        """
        Check whether a request for ``key`` is within ``limit`` over ``window_seconds``.

        Returns:
            (allowed, retry_after_seconds)
        """
        now = self._clock()
        cutoff = now - max(1.0, float(window_seconds))

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self._max_keys:
                    self._prune_empty_locked(cutoff)
                if len(self._buckets) >= self._max_keys:
                    oldest_key = next(iter(self._buckets))
                    del self._buckets[oldest_key]
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, math.ceil(bucket[0] + window_seconds - now))
                return False, retry_after

            bucket.append(now)
            return True, 0

    def _prune_empty_locked(self, cutoff: float) -> None:
        stale = []
        for k, bucket in self._buckets.items():
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                stale.append(k)
        for k in stale:
            del self._buckets[k]

    def clear(self) -> None:
        """Clear all rate-limit buckets. Intended for tests."""
        with self._lock:
            self._buckets.clear()


def extract_client_ip(request: Request) -> str:
    """
    Resolve client IP from the ASGI connection, honoring X-Forwarded-For only
    when ``TRUST_PROXY_HEADERS=1`` to avoid trivial header spoofing.
    """
    if os.getenv("TRUST_PROXY_HEADERS", "").strip() in ("1", "true", "yes"):
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            first_ip = forwarded.split(",")[0].strip()
            if first_ip:
                return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def enforce_rate_limit(
    request: Request,
    *,
    scope: str,
    limit: int,
    window_seconds: float,
    limiter: SlidingWindowRateLimiter | None = None,
) -> None:
    """Enforce a per-IP sliding-window limit or raise HTTP 429 with Retry-After."""
    active_limiter = limiter or RATE_LIMITER
    client_ip = extract_client_ip(request)
    allowed, retry_after = active_limiter.check_and_record(
        key=f"{scope}:{client_ip}",
        limit=limit,
        window_seconds=window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded for {scope}. Retry after {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )


RATE_LIMITER = SlidingWindowRateLimiter()
