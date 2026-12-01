"""Token-bucket rate limiter: atomic Redis script or in-process memory fallback."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BucketResult:
    allowed: bool
    remaining: int
    limit: int
    retry_after_ms: int


def _apply_consume(
    *,
    available: float,
    ts_ms: float,
    now_ms: float,
    capacity: float,
    refill_per_ms: float,
    requested: int,
) -> tuple[bool, float, float, int]:
    """Refill from elapsed time, then take `requested` tokens if available."""
    elapsed = max(0.0, now_ms - ts_ms)
    refilled = available + elapsed * refill_per_ms
    available = min(capacity, refilled)
    retry_after_ms = 0
    allowed = available >= requested
    if allowed:
        available = available - requested
    elif refill_per_ms > 0:
        missing = requested - available
        retry_after_ms = int((missing / refill_per_ms) + 0.999)
    else:
        retry_after_ms = 60_000
    return allowed, available, now_ms, retry_after_ms


def _bucket_ttl_ms(*, capacity: float, refill_per_ms: float) -> int:
    if refill_per_ms <= 0:
        return 60_000
    ttl_ms = int((capacity / refill_per_ms) * 2 + 0.999)
    return max(1000, ttl_ms)


MAX_MEMORY_KEYS = 10_000


class MemoryTokenBucket:
    """Process-local buckets for tests / Redis-less demos."""

    def __init__(self, *, capacity: int, refill_per_second: float) -> None:
        self._capacity = capacity
        self._refill_per_ms = refill_per_second / 1000.0
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def consume(self, key: str, *, tokens: int = 1) -> BucketResult:
        now_ms = time.time() * 1000.0
        with self._lock:
            state = self._buckets.pop(key, None)  # reinserted below: newest last
            capacity_f = float(self._capacity)
            if state is None:
                available = capacity_f
                ts = now_ms
            else:
                available, ts = state
            allowed, available, ts, retry_after_ms = _apply_consume(
                available=available,
                ts_ms=ts,
                now_ms=now_ms,
                capacity=capacity_f,
                refill_per_ms=self._refill_per_ms,
                requested=tokens,
            )
            self._buckets[key] = (available, ts)
            if len(self._buckets) > MAX_MEMORY_KEYS:
                keys = iter(self._buckets)
                oldest = next(keys)
                del self._buckets[oldest]
            remaining = int(available)
        return BucketResult(
            allowed=allowed,
            remaining=remaining,
            limit=self._capacity,
            retry_after_ms=retry_after_ms,
        )


# Read, refill, take, and write in one step: separate HMGET/HSET calls let concurrent
# requests all spend the same token.
_LUA_CONSUME = """
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local now_ms = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(data[1]) or capacity
local ts = tonumber(data[2]) or now_ms
tokens = math.min(capacity, tokens + math.max(0, now_ms - ts) * refill_per_ms)
local allowed = 0
local retry_after_ms = 0
if tokens >= requested then
  tokens = tokens - requested
  allowed = 1
elseif refill_per_ms > 0 then
  retry_after_ms = math.ceil((requested - tokens) / refill_per_ms)
else
  retry_after_ms = 60000
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now_ms)
redis.call('PEXPIRE', KEYS[1], ARGV[5])
return {allowed, math.floor(tokens), retry_after_ms}
"""

_OUTAGE_RETRY_SECONDS = 5.0


class RedisTokenBucket:
    """Distributed token bucket; limits per process while Redis is unreachable."""

    def __init__(self, redis_client, *, capacity: int, refill_per_second: float) -> None:
        self._script = redis_client.register_script(_LUA_CONSUME)
        self._capacity = capacity
        self._refill_per_ms = refill_per_second / 1000.0
        self._fallback = MemoryTokenBucket(capacity=capacity, refill_per_second=refill_per_second)
        self._retry_at = 0.0

    def consume(self, key: str, *, tokens: int = 1) -> BucketResult:
        if time.monotonic() < self._retry_at:
            return self._fallback.consume(key, tokens=tokens)
        now_ms = time.time() * 1000.0
        ttl_ms = _bucket_ttl_ms(capacity=self._capacity, refill_per_ms=self._refill_per_ms)
        args = [self._capacity, self._refill_per_ms, now_ms, tokens, ttl_ms]
        try:
            allowed, remaining, retry_after_ms = self._script(keys=[key], args=args)
        except Exception as exc:  # any client failure: limiting must not break requests
            self._retry_at = time.monotonic() + _OUTAGE_RETRY_SECONDS
            _log.warning("rate_limit_redis_unavailable error=%s", exc)
            return self._fallback.consume(key, tokens=tokens)
        return BucketResult(
            allowed=allowed == 1,
            remaining=remaining,
            limit=self._capacity,
            retry_after_ms=retry_after_ms,
        )
