"""Login attempt limits, per client IP and per account, on top of the global limiter.

The account limit lets an attacker slow a victim's logins; in exchange, guessing one
account from many IPs is capped at ACCOUNT_REFILL_PER_SECOND.
"""

from __future__ import annotations

import hashlib

from fastapi import HTTPException, Request, status

from app.config import settings
from app.rate_limit.middleware import build_store, client_ip

IP_CAPACITY = 30
IP_REFILL_PER_SECOND = 0.5
ACCOUNT_CAPACITY = 10
ACCOUNT_REFILL_PER_SECOND = 1 / 30

_ip_store, _ = build_store(
    redis_url=settings.redis_url,
    capacity=IP_CAPACITY,
    refill_per_second=IP_REFILL_PER_SECOND,
)
_account_store, _ = build_store(
    redis_url=settings.redis_url,
    capacity=ACCOUNT_CAPACITY,
    refill_per_second=ACCOUNT_REFILL_PER_SECOND,
)


def _consume(store, key: str) -> None:
    if not settings.rate_limit_enabled:
        return
    result = store.consume(f"{settings.rate_limit_key_prefix}login:{key}")
    if result.allowed:
        return
    retry_s = max(1, (result.retry_after_ms + 999) // 1000)
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many login attempts",
        headers={"Retry-After": str(retry_s)},
    )


def limit_account(email: str) -> None:
    normalized = email.strip().lower().encode()
    # Hashed so emails stay out of Redis and traces.
    digest = hashlib.sha256(normalized).hexdigest()
    _consume(_account_store, f"account:{digest}")


def limit_login(request: Request, email: str) -> None:
    ip = client_ip(request.scope, trust_x_forwarded_for=settings.trust_x_forwarded_for)
    _consume(_ip_store, f"ip:{ip}")
    limit_account(email)
