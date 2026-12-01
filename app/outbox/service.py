from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.clock import utc_now
from app.config import settings
from app.identity.models import User
from app.orgs.models import Organization
from app.outbox.mailer import send_smtp
from app.outbox.models import OutboxEvent, OutboxKind, OutboxStatus

_log = logging.getLogger(__name__)

_BASE_BACKOFF = timedelta(seconds=30)
_MAX_BACKOFF = timedelta(hours=1)


def enqueue_user_welcome(db: Session, user: User) -> OutboxEvent:
    to_addr = user.email
    org = db.get(Organization, user.org_id) if user.org_id else None
    org_line = f" Organization: {org.name}." if org is not None else ""
    subject = f"Welcome, {user.display_name}"
    body = (
        f"Hello {user.display_name},\n\n"
        f"An account was created for {user.email} with role {user.role.value}."
        f"{org_line}\n"
        f"Status: {user.status.value}.\n"
    )
    event = OutboxEvent(
        kind=OutboxKind.user_welcome,
        subject_user_id=user.uuid,
        org_id=user.org_id,
        payload={"to": to_addr, "subject": subject, "body": body},
        status=OutboxStatus.pending,
        attempts=0,
    )
    db.add(event)
    return event


def enqueue_status_notice(db: Session, user: User, *, previous: str) -> OutboxEvent:
    subject = f"Account status updated: {user.status.value}"
    body = (
        f"Hello {user.display_name},\n\n"
        f"Your account status changed from {previous} to {user.status.value}.\n"
    )
    event = OutboxEvent(
        kind=OutboxKind.user_status,
        subject_user_id=user.uuid,
        org_id=user.org_id,
        payload={"to": user.email, "subject": subject, "body": body},
        status=OutboxStatus.pending,
        attempts=0,
    )
    db.add(event)
    return event


def claim_next(db: Session) -> OutboxEvent | None:
    """Lock the oldest due event, skipping any another worker is already sending."""
    pending = OutboxEvent.status == OutboxStatus.pending
    # Database clock on both sides: app and database clocks may differ.
    now = func.now()
    due = OutboxEvent.next_attempt_at <= now
    stmt = (
        select(OutboxEvent)
        .where(pending, due)
        .order_by(OutboxEvent.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    return db.scalar(stmt)


def mark_sent(db: Session, event: OutboxEvent) -> None:
    event.status = OutboxStatus.sent
    event.attempts = event.attempts + 1
    event.sent_at = utc_now()
    event.last_error = None


def mark_failed(db: Session, event: OutboxEvent, error: str) -> None:
    """Record a send error; keep pending until attempts reach outbox_max_attempts."""
    event.attempts = event.attempts + 1
    event.last_error = error[:2000]
    max_attempts = settings.outbox_max_attempts
    if event.attempts >= max_attempts:
        event.status = OutboxStatus.failed
        return
    backoff = min(_MAX_BACKOFF, _BASE_BACKOFF * 2 ** (event.attempts - 1))
    event.next_attempt_at = func.now() + backoff


def process_batch(db: Session, *, send_fn=send_smtp, limit: int | None = None) -> int:
    """Send due events one transaction each, so a crash can resend only the one in flight."""
    batch_size = limit if limit is not None else settings.outbox_batch_size
    for processed in range(batch_size):
        event = claim_next(db)
        if event is None:
            return processed
        _deliver(db, event, send_fn)
        db.commit()
    return batch_size


def _deliver(db: Session, event: OutboxEvent, send_fn) -> None:
    payload = event.payload
    event_id = str(event.uuid)
    try:
        send_fn(payload["to"], payload["subject"], payload["body"])
    except Exception as exc:
        err = str(exc)
        mark_failed(db, event, err)
        gave_up = event.status == OutboxStatus.failed
        outcome = "failed" if gave_up else "retry"
        _log.warning(
            "outbox_send_%s event_id=%s attempts=%s error=%s",
            outcome,
            event_id,
            event.attempts,
            err,
        )
    else:
        mark_sent(db, event)
        _log.info("outbox_send_ok event_id=%s kind=%s", event_id, event.kind)
