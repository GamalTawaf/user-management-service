# User Management API — full reference

Public portfolio service: organizations + user accounts with role-based access, lifecycle state machine, same-transaction audit, and outbox email.

Stack: FastAPI, Postgres, Alembic, JWT RBAC from DB (not token claims), ProblemBody errors, keyset pagination, Idempotency-Key, OTel + Grafana LGTM, mutmut on hot services, path-filtered CI.

Synthetic seed data only. Demo JWT secret is intentional for local runs — never reuse in production.

Quick start: [`README.md`](README.md).

## Decisions

### State machine

```
invited ──activate──► active ──disable──► disabled
                         ▲                   │
                         └──────enable───────┘
```

- Disabled users cannot authenticate (`403 Account disabled`).
- Invited users cannot authenticate until activated.
- Admins cannot disable themselves or change their own role. Admin actions lock the actor and target in id order and recheck the actor, so at least one active admin always remains.
- Enabling restores the status the user had before being disabled.
- Tokens carry a version. Disabling a user or changing their password bumps it, which revokes every earlier token.
- An invited user needs a password before they can log in: an admin sets one (`POST /v1/users/{id}/password`), then activates. Users change their own with `POST /v1/me/password`.
- `disabled` ⇒ `disabled_at IS NOT NULL` (DB CHECK).

### Roles

| Role | Capabilities |
|------|----------------|
| admin | CRUD users/orgs, lifecycle, stats, audit |
| member | `/me` and get self |
| auditor | read users/orgs/audit (no mutations) |

### Audit

Every create / update / activate / disable / enable / password change / org_create writes `audit_events` in the **same transaction**. A trigger rejects UPDATE, DELETE and TRUNCATE on the table.

### Outbox

`user_welcome` on create; `user_status` on activate/disable/enable. Worker polls with `SKIP LOCKED` → MailDev. Each event is sent and committed on its own, so delivery is at least once and a crash can resend only the event in flight. Send errors back off from 30 s, doubling to a 1 h cap, until `OUTBOX_MAX_ATTEMPTS` (default 8, about an hour), then `failed`. The worker refuses to start without `SMTP_HOST`.

### Idempotency

`Idempotency-Key` on `POST /v1/users` only; scoped per admin. Same key + body → replay 201; different body → 409. The stored body hash is an HMAC keyed with `JWT_SECRET` (the body can hold a password), so rotating the secret makes retries of old keys return 409.

### Rate limiting

Token-bucket limiter runs as ASGI middleware (before auth):

- Key: client IP. By default the peer address only (`TRUST_X_FORWARDED_FOR=false`). Set `TRUST_X_FORWARDED_FOR=true` only behind a reverse proxy that **overwrites** `X-Forwarded-For`; then the first hop is used. Spoofable if enabled without a trusted proxy.
- Backend: Redis when `REDIS_URL` is set (atomic Lua script; if Redis is unreachable, each process limits in memory and redials after 5 s); otherwise in-process memory (tests / local without Redis). **Caveat:** the in-process store is per-process — multi-worker / multi-replica deploys need Redis for a shared bucket.
- Defaults: capacity `120`, refill `2` tokens/sec (`RATE_LIMIT_CAPACITY`, `RATE_LIMIT_REFILL_PER_SECOND`)
- Login: also 30 attempts per IP (refill 0.5/s) and 10 per account (refill 1 per 30 s). The account limit lets an attacker slow a victim's logins; the trade-off is that distributed guessing is capped.
- Exempt: `/v1/health`, `/v1/ready`, OpenAPI docs paths
- Responses: `X-RateLimit-Limit` / `X-RateLimit-Remaining`; on reject `429` ProblemBody (`rate_limited`) + `Retry-After`
- Telemetry: `ums.rate_limit.allowed` / `ums.rate_limit.rejected` counters, `rate_limit.consume` spans, Redis client instrumentation; stdlib/uvicorn logs via OTLP → Loki when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (`LOG_LEVEL`, default `INFO`)

### Orgs

Organizations group users (a label, not a tenancy boundary: admins and auditors see every org) (`POST/GET /v1/orgs`). Users may optionally belong to one org (`org_id`); auditors can read orgs, admins mutate.

### Cut list

No real IdP / SSO, self-service password reset (email link) / MFA, GraphQL, microservices, AWS deploy, SES. Local login uses bcrypt hashes (`POST /v1/auth/login`). `.env.example` documents knobs; Compose injects its own env.

## How to run

See [`README.md`](README.md). Compose services: `db`, `redis`, `api`, `outbox-worker`, `maildev`, `otel-lgtm`.

## Gates / CI

```bash
./scripts/gates.sh
```

ruff · call-style · FastAPI compile · Postman fresh · pytest 100% coverage. Mutmut: `./scripts/run_mutmut.sh` (`app/users/service.py`, `app/users/helpers.py`, `app/outbox/service.py`).

## AI usage

Planning/implementation assisted by Cursor agents; humans owned the domain decisions (user/org lifecycle, RBAC matrix, audit/outbox seams). Tests are mostly outside-in HTTP, plus unit tests and real Postgres/Redis concurrency tests.
