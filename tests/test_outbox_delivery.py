"""Outbox delivery on real, separately committed Postgres connections."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from app.clock import utc_now
from app.config import settings
from app.db import Base
from app.outbox import mailer, worker
from app.outbox.models import OutboxEvent, OutboxStatus
from app.outbox.service import claim_next, process_batch
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from tests.conftest import role_headers


@pytest.fixture
def sessions(engine):
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    tables = ", ".join(str(table) for table in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables}"))


def enqueue(sessions, count: int) -> list[uuid.UUID]:
    start = utc_now() - timedelta(hours=1)
    events = [
        OutboxEvent(
            uuid=uuid.uuid4(),
            kind="user_welcome",
            payload={"to": f"{i}@example.com", "subject": "s", "body": "b"},
            created_at=start - timedelta(seconds=i),
            next_attempt_at=start - timedelta(seconds=i),
        )
        for i in range(count)
    ]
    with sessions() as db:
        db.add_all(events)
        db.commit()
    return [event.uuid for event in events]


def succeed(*_a):
    return None


def recorder(sent: list[str]):
    def _send(to, *_):
        sent.append(to)

    return _send


def fail(*_a):
    raise OSError("smtp down")


def test_second_worker_skips_a_locked_event(sessions):
    older, newer = reversed(enqueue(sessions, 2))
    with sessions() as first, sessions() as second:
        second.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert claim_next(first).uuid == older
        assert claim_next(second).uuid == newer


def test_batch_stops_at_limit_and_sends_oldest_first(sessions):
    enqueue(sessions, 3)
    sent = []
    with sessions() as db:
        # Heap order is newest first here; an index scan would hide a missing ORDER BY.
        db.execute(text("SET enable_indexscan = off"))
        db.execute(text("SET enable_bitmapscan = off"))
        db.commit()
        processed = process_batch(db, send_fn=recorder(sent), limit=2)
        db.execute(text("RESET ALL"))
        db.commit()
    assert processed == 2
    assert sent == ["2@example.com", "1@example.com"]


def test_default_batch_size_comes_from_settings(sessions, monkeypatch):
    monkeypatch.setattr(settings, "outbox_batch_size", 1)
    enqueue(sessions, 2)
    with sessions() as db:
        assert process_batch(db, send_fn=succeed) == 1


def test_crash_resends_at_most_the_event_in_flight(sessions):
    enqueue(sessions, 5)
    sent = []

    class Crash(BaseException):
        pass

    def _crash_on_third(to, *_):
        sent.append(to)
        if len(sent) == 3:
            raise Crash

    with sessions() as db, pytest.raises(Crash):
        process_batch(db, send_fn=_crash_on_third)
    with sessions() as db:
        process_batch(db, send_fn=recorder(sent))
    assert len(sent) == 6


def test_failed_send_backs_off_exponentially(sessions):
    (event_id,) = enqueue(sessions, 1)
    waits = []
    for _ in range(3):
        before = utc_now()
        with sessions() as db:
            assert process_batch(db, send_fn=fail) == 1
            event = db.get(OutboxEvent, event_id)
            waits.append(round((event.next_attempt_at - before).total_seconds()))
            assert process_batch(db, send_fn=fail) == 0
            event.next_attempt_at = utc_now() - timedelta(seconds=1)
            db.commit()
    assert waits == [30, 60, 120]


def test_default_budget_survives_a_half_hour_outage(sessions):
    (event_id,) = enqueue(sessions, 1)
    waited = timedelta()
    while True:
        before = utc_now()
        with sessions() as db:
            process_batch(db, send_fn=fail)
            event = db.get(OutboxEvent, event_id)
            if event.status == OutboxStatus.failed:
                break
            wait = event.next_attempt_at - before
            assert wait <= timedelta(hours=1, seconds=1)
            waited += wait
            event.next_attempt_at = utc_now() - timedelta(seconds=1)
            db.commit()
    assert waited > timedelta(minutes=30)
    assert event.last_error == "smtp down"


def test_sent_event_records_outcome(sessions):
    (event_id,) = enqueue(sessions, 1)
    with sessions() as db:
        process_batch(db, send_fn=succeed)
        event = db.get(OutboxEvent, event_id)
    assert (event.status, event.attempts, event.last_error) == ("sent", 1, None)
    assert event.sent_at is not None


def test_missing_smtp_host_is_never_recorded_as_sent(sessions, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "")
    enqueue(sessions, 1)
    with sessions() as db:
        process_batch(db)
        assert db.scalar(select(OutboxEvent.status)) == OutboxStatus.pending


def test_worker_refuses_to_start_without_smtp_host(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "")
    with pytest.raises(RuntimeError, match="SMTP_HOST"):
        worker.main()


def test_worker_starts_with_smtp_host(monkeypatch):
    started = []

    def _start():
        started.append(True)

    monkeypatch.setattr(settings, "smtp_host", "mail")
    monkeypatch.setattr(worker, "_start", _start)
    worker.main()
    assert started == [True]


def test_smtp_connection_has_a_timeout(monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "mail")
    seen = {}

    class _Client:
        def __init__(self, host, port, **kwargs):
            seen.update(kwargs, host=host, port=port)

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def send_message(self, msg):
            seen.update(to=msg["To"], subject=msg["Subject"], body=msg.get_content())

    monkeypatch.setattr(mailer.smtplib, "SMTP", _Client)
    mailer.send_smtp("a@b.co", "subject", "body")
    assert seen == {
        "host": "mail",
        "port": 1025,
        "timeout": 10,
        "to": "a@b.co",
        "subject": "subject",
        "body": "body\n",
    }


@pytest.mark.parametrize("char", ["\n", "\r", "\t", "\x1b", "\x7f", "\x85"])
@pytest.mark.parametrize("field", ["display_name", "email"])
def test_control_characters_are_rejected(client: TestClient, char: str, field: str):
    body = {"email": "ok@example.com", "display_name": "Ok"}
    body[field] = body[field][:1] + char + body[field][1:]
    response = client.post("/v1/users", headers=role_headers(client, "admin"), json=body)
    assert response.status_code == 422


def outbox_row(db, kind: str) -> OutboxEvent:
    return db.scalars(select(OutboxEvent).where(OutboxEvent.kind == kind)).one()


@pytest.mark.parametrize("in_org", [True, False])
def test_welcome_mail_content(client: TestClient, db, in_org: bool):
    org_id = client.seed["org"].uuid if in_org else None
    body = {"email": "new@example.com", "display_name": "New"}
    if in_org:
        body["org_id"] = str(org_id)
    created = client.post("/v1/users", headers=role_headers(client, "admin"), json=body).json()
    row = outbox_row(db, "user_welcome")
    org_line = " Organization: Acme Workspace." if in_org else ""
    assert row.payload == {
        "to": "new@example.com",
        "subject": "Welcome, New",
        "body": (
            "Hello New,\n\nAn account was created for new@example.com with role member."
            f"{org_line}\nStatus: invited.\n"
        ),
    }
    assert (str(row.subject_user_id), row.org_id) == (created["uuid"], org_id)
    assert (row.status, row.attempts) == ("pending", 0)


def test_status_mail_content(client: TestClient, db):
    invited = client.seed["invited"]
    client.post(f"/v1/users/{invited.uuid}/activate", headers=role_headers(client, "admin"))
    row = outbox_row(db, "user_status")
    assert row.payload == {
        "to": "invited@example.com",
        "subject": "Account status updated: active",
        "body": "Hello Invited User,\n\nYour account status changed from invited to active.\n",
    }
    assert (row.subject_user_id, row.org_id) == (invited.uuid, invited.org_id)


def test_sender_gets_payload_and_outcomes_are_logged(sessions, caplog):
    (event_id,) = enqueue(sessions, 1)
    calls = []

    def _record_then_fail(*args):
        calls.append(args)
        raise OSError("x" * 3000)

    with caplog.at_level("INFO", logger="app.outbox.service"), sessions() as db:
        process_batch(db, send_fn=_record_then_fail)
        event = db.get(OutboxEvent, event_id)
        assert event.last_error == "x" * 2000
        event.next_attempt_at = utc_now() - timedelta(seconds=1)
        db.commit()
        process_batch(db, send_fn=succeed)
    assert calls == [("0@example.com", "s", "b")]
    retry, ok = [record.getMessage() for record in caplog.records]
    assert retry == f"outbox_send_retry event_id={event_id} attempts=1 error={'x' * 3000}"
    assert ok == f"outbox_send_ok event_id={event_id} kind=user_welcome"
