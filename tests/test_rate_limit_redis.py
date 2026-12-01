"""Token bucket against a real Redis: atomicity, TTL, and outage behavior."""

import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
import redis
from app.rate_limit.bucket import MAX_MEMORY_KEYS, MemoryTokenBucket, RedisTokenBucket
from app.rate_limit.middleware import build_store

URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/0")
DEAD_URL = "redis://127.0.0.1:1/0"


@pytest.fixture
def key():
    client = redis.from_url(URL)
    name = f"test:{uuid.uuid4().hex}"
    yield name
    client.delete(name)
    client.close()


def bucket(capacity: int, refill: float) -> RedisTokenBucket:
    store, backend = build_store(redis_url=URL, capacity=capacity, refill_per_second=refill)
    assert backend == "redis"
    return store


def test_concurrent_consumers_never_exceed_capacity(key):
    # Blocking pool: a connection burst must not push the bucket onto its fallback.
    connections = redis.BlockingConnectionPool.from_url(URL, max_connections=8, timeout=10)
    client = redis.Redis(connection_pool=connections)
    store = RedisTokenBucket(client, capacity=10, refill_per_second=0.0001)
    with ThreadPoolExecutor(50) as pool:
        futures = [pool.submit(store.consume, key) for _ in range(200)]
        allowed = sum(future.result().allowed for future in futures)
    assert allowed == 10


def test_reports_remaining_and_retry_after(key):
    store = bucket(2, 1.0)
    assert [store.consume(key).remaining for _ in range(2)] == [1, 0]
    denied = store.consume(key)
    assert not denied.allowed
    assert denied.limit == 2
    assert 900 < denied.retry_after_ms <= 1000


def test_refills_over_time(key):
    store = bucket(1, 5.0)
    assert store.consume(key).allowed
    assert not store.consume(key).allowed
    time.sleep(0.25)
    assert store.consume(key).allowed


def test_zero_refill_retries_in_a_minute(key):
    store = bucket(1, 0.0)
    assert store.consume(key).allowed
    assert store.consume(key).retry_after_ms == 60_000


def test_bucket_expires_after_it_would_be_full(key):
    bucket(10, 1.0).consume(key)
    assert 18_000 < redis.from_url(URL).pttl(key) <= 20_000


def test_outage_still_limits_using_process_memory():
    store, _ = build_store(redis_url=DEAD_URL, capacity=2, refill_per_second=0.0)
    assert [store.consume("k").allowed for _ in range(3)] == [True, True, False]


@pytest.mark.parametrize("error", [redis.ConnectionError("down"), AttributeError("client bug")])
def test_client_error_falls_back_without_redialing_every_request(monkeypatch, error):
    store, _ = build_store(redis_url=DEAD_URL, capacity=5, refill_per_second=0.0)
    calls = []

    def _fail(*_a, **_k):
        calls.append(1)
        raise error

    monkeypatch.setattr(store, "_script", _fail)
    store.consume("k")
    store.consume("k")
    assert len(calls) == 1
    store._retry_at = 0.0
    store.consume("k")
    assert len(calls) == 2


def test_memory_bucket_is_bounded_and_evicts_oldest():
    store = MemoryTokenBucket(capacity=1, refill_per_second=0.0)
    store.consume("first")
    for i in range(MAX_MEMORY_KEYS):
        store.consume(f"k{i}")
    assert len(store._buckets) == MAX_MEMORY_KEYS
    assert "first" not in store._buckets
