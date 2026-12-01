from __future__ import annotations

import io
import logging
import time

import pytest
from app.db import engine as app_engine
from app.log_pii import (
    REDACTED,
    PiiRedactingFilter,
    ScrubbingSpanExporter,
    _redact_value,
    install_pii_log_filter,
    redact_text,
    scrub_db_statement,
    scrub_span_attributes,
)
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, SpanKind, TraceFlags
from opentelemetry.trace.status import Status, StatusCode
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from uvicorn.logging import AccessFormatter


def test_redact_text_masks_email_jwt_bearer_and_fields():
    raw = (
        "user=office@acme.example.com "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.e30.sig "
        "password=hunter2 "
        "jwt_secret=dev-only-change-me-32bytes-min!! "
        "access_token=abc.def.ghi"
    )
    out = redact_text(raw)
    assert "office@acme.example.com" not in out
    assert "eyJhbGciOiJIUzI1NiJ9" not in out
    assert "hunter2" not in out
    assert "dev-only-change-me-32bytes-min!!" not in out
    assert "abc.def.ghi" not in out
    assert REDACTED in out


def test_filter_redacts_msg_and_args(caplog):
    logger = logging.getLogger("test.pii.filter")
    logger.addFilter(PiiRedactingFilter())
    logger.setLevel(logging.INFO)
    with caplog.at_level(logging.INFO, logger="test.pii.filter"):
        logger.info("note=%s email=%s", 'password="secret chart"', "a@b.co")
        logger.info("payload %s", {"display_name": "too visible", "ok": "keep"})
        logger.info("list %s", ["user@example.com"])
        logger.info("tuple %s", ("password=hunter2",))
    text = caplog.text
    assert "secret chart" not in text
    assert "a@b.co" not in text
    assert "too visible" not in text
    assert "hunter2" not in text
    assert "user@example.com" not in text
    assert "keep" in text
    assert REDACTED in text


def test_filter_non_string_msg_and_empty_args():
    record = logging.LogRecord(
        name="test.pii",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=42,
        args=(),
        exc_info=None,
    )
    assert PiiRedactingFilter().filter(record) is True
    assert record.msg == 42


def test_filter_getmessage_failure_falls_back():
    record = logging.LogRecord(
        name="test.pii",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="password=%d",
        args=("not-an-int",),
        exc_info=None,
    )
    assert PiiRedactingFilter().filter(record) is True
    assert "not-an-int" not in record.msg
    assert REDACTED in record.msg


def test_redact_value_passthrough_and_containers():
    assert _redact_value(7) == 7
    assert _redact_value(("a@b.co",)) == (REDACTED,)
    assert _redact_value(["a@b.co"]) == [REDACTED]


HASH = "$2b$12$" + "a" * 53


@pytest.fixture
def emitted():
    """Child logger -> propagation -> root handler, as in production."""
    install_pii_log_filter()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield stream
    finally:
        root.removeHandler(handler)


def test_child_logger_output_is_redacted(emitted):
    logging.getLogger("app.users.service").error("email=%s password=%s", "jane@corp.com", "s3cret")
    out = emitted.getvalue()
    assert REDACTED in out
    assert "jane@corp.com" not in out
    assert "s3cret" not in out


def test_install_twice_wraps_factory_once():
    install_pii_log_filter()
    before = logging.getLogRecordFactory()
    install_pii_log_filter()
    assert logging.getLogRecordFactory() is before


def test_logged_exception_is_redacted_but_keeps_traceback(emitted):
    try:
        raise ValueError(f"Key (email)=(jane@corp.com)\npassword=s3cret\nrow ({HASH})")
    except ValueError:
        logging.getLogger("app.users.service").exception("create failed")
    out = emitted.getvalue()
    assert "Traceback" in out
    assert "ValueError" in out
    assert "jane@corp.com" not in out
    assert "s3cret" not in out
    assert HASH not in out


def test_exception_object_as_message_is_redacted(emitted):
    try:
        raise ValueError("Key (email)=(jane@corp.com)")
    except ValueError as exc:
        logging.getLogger("app.users.service").exception(exc)
    out = emitted.getvalue()
    assert "Traceback" in out
    assert "jane@corp.com" not in out


def test_badly_formatted_record_still_hides_exception(emitted):
    try:
        raise ValueError("Key (email)=(jane@corp.com)")
    except ValueError:
        logging.getLogger("app.users.service").exception("count=%d", "not-an-int")
    out = emitted.getvalue()
    assert "Traceback" in out
    assert "jane@corp.com" not in out


@pytest.mark.parametrize("path", ["/v1/users", "/x?email=jane@corp.com", "/x?password=s3cret"])
def test_uvicorn_access_formatter_still_works(path: str):
    install_pii_log_filter()
    args = ("127.0.0.1:1", "GET", path, "1.1", 200)
    record = logging.getLogger("uvicorn.access").makeRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None
    )
    line = AccessFormatter("%(request_line)s %(status_code)s", use_colors=False).format(record)
    assert "200 OK" in line
    assert "jane@corp.com" not in line
    assert "s3cret" not in line


def test_clean_record_keeps_template_and_args():
    install_pii_log_filter()
    record = logging.getLogger("x").makeRecord("x", 20, __file__, 1, "port %d", (8000,), None)
    assert (record.msg, record.args) == ("port %d", (8000,))


def test_engine_errors_hide_bound_parameters():
    stmt = text("SELECT 1 FROM no_such_table WHERE a = :v")
    with app_engine.connect() as conn, pytest.raises(ProgrammingError) as caught:
        conn.execute(stmt, {"v": "bound-secret"})
    assert "bound-secret" not in str(caught.value)


def test_span_exception_events_and_status_are_scrubbed():
    captured: list[ReadableSpan] = []

    class Capture:
        def export(self, spans):
            captured.extend(spans)
            return SpanExportResult.SUCCESS

    message = f"Key (email)=(jane@corp.com) {HASH}"
    attributes = {"exception.message": message, "count": 1}
    span = ReadableSpan(
        name="INSERT",
        events=[Event("exception", attributes, 5), Event("bare", None, 6)],
        status=Status(StatusCode.ERROR, message),
    )
    ScrubbingSpanExporter(Capture()).export([span])
    (out,) = captured
    event_attributes = [dict(event.attributes) for event in out.events]
    exported = f"{event_attributes} {out.status.description}"
    assert REDACTED in exported
    assert "jane@corp.com" not in exported
    assert HASH not in exported
    assert out.events[0].attributes["count"] == 1
    assert out.events[0].timestamp == 5
    assert out.status.status_code is StatusCode.ERROR


def test_scrub_db_statement_masks_sql_literals_and_fields():
    sql = (
        "INSERT INTO user_mgmt.users (email, display_name) "
        "VALUES ('patient@example.com', 'diabetes patient')"
    )
    out = scrub_db_statement(sql)
    assert "patient@example.com" not in out
    assert "diabetes patient" not in out
    assert f"'{REDACTED}'" in out


def test_scrub_span_attributes_targets_statement_keys_only():
    assert scrub_span_attributes(None) == {}
    attrs = scrub_span_attributes(
        {
            "db.statement": "UPDATE t SET n='secret note'",
            "db.query.text": "SELECT 'token-value' FROM t",
            "db.system": "postgresql",
            "http.method": "GET",
        }
    )
    assert "secret note" not in attrs["db.statement"]
    assert "token-value" not in attrs["db.query.text"]
    assert attrs["db.system"] == "postgresql"
    assert attrs["http.method"] == "GET"


def test_scrubbing_span_exporter_delegates():
    captured: list = []

    class FakeExporter:
        def export(self, spans):
            captured.extend(spans)
            return SpanExportResult.SUCCESS

        def shutdown(self):
            captured.append("shutdown")

        def force_flush(self, timeout_millis: int = 30000):
            captured.append(("flush", timeout_millis))
            return True

    ctx = SpanContext(
        trace_id=1,
        span_id=2,
        is_remote=False,
        trace_flags=TraceFlags(0x01),
    )
    status = Status(StatusCode.UNSET)
    span = ReadableSpan(
        name="SELECT",
        context=ctx,
        attributes={"db.statement": "SELECT 'phi-here'"},
        kind=SpanKind.CLIENT,
        status=status,
    )
    exporter = ScrubbingSpanExporter(FakeExporter())
    result = exporter.export([span])
    assert result is SpanExportResult.SUCCESS
    assert len(captured) == 1
    assert "phi-here" not in captured[0].attributes["db.statement"]
    assert f"'{REDACTED}'" in captured[0].attributes["db.statement"]
    exporter.force_flush(1000)
    exporter.shutdown()
    assert ("flush", 1000) in captured
    assert "shutdown" in captured


@pytest.mark.parametrize(
    "unit",
    ["a.", "eyJ-", "eyJa.", "a@", "a@a.", "a@1.", "a%40", "password=", "Bearer ", "é.", "password"],
)
@pytest.mark.parametrize("filler", ["", " "])
def test_redaction_time_is_linear_on_hostile_input(unit: str, filler: str):
    # Runs on the event loop for every access-log line, before auth and rate limiting.
    hostile = (unit + filler) * (60_000 // len(unit + filler))
    started = time.perf_counter()
    redact_text(hostile)
    assert time.perf_counter() - started < 0.5


def test_redaction_time_is_linear_on_space_runs():
    started = time.perf_counter()
    redact_text("password=x" + " " * 60_000 + "y")
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize(
    "secret",
    [
        "jane%40corp.com",
        "jané@corp.com",
        "a" * 70 + "@corp.com",
        "pwd=hunter2",
        "api_key=abc123",
        "password='a' b",
    ],
)
def test_redacts(secret: str):
    out = redact_text(f"before {secret}")
    assert out.startswith("before ")
    assert out.endswith(REDACTED)
    assert not any(part in out for part in ("jan", "aaa", "corp", "hunter2", "abc123", "'a'"))


def test_each_field_in_a_line_is_redacted():
    out = redact_text("password=one, access_token='two' password_hash: three")
    assert out == (f"password={REDACTED}, access_token={REDACTED} password_hash: {REDACTED}")


def test_field_with_no_value_is_unchanged():
    assert redact_text("password=") == "password="
