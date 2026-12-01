"""Redact PII/secrets from stdlib logs and OTel ``db.statement`` / ``db.query.text``."""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Mapping, Sequence
from typing import Any

from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status

REDACTED = "[REDACTED]"
_DB_STATEMENT_KEYS = frozenset({"db.statement", "db.query.text"})
# SQL single-quoted literals (including doubled '' escapes).
_SQL_STRING_LITERAL = re.compile(r"'(?:[^']|'')*'")

# These run on the event loop against attacker-controlled text (access logs), so they
# must stay linear: start only at the head of a run, and never backtrack into it (`++`).
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]++(?:@|%40)[\w.-]+\.[^\W\d_]{2,}")
_JWT = re.compile(r"(?<![\w-])eyJ[\w-]++\.[\w-]++\.[\w-]++")
_BEARER = re.compile(r"(?i)\bBearer\s++\S+")
_BCRYPT = re.compile(r"\$2[abxy]\$\d\d\$[./A-Za-z0-9]{53}")
# Email/display_name are handled via `_EMAIL` / `_SENSITIVE_KEYS` so dict reprs
# like `{'display_name': …, 'ok': 'keep'}` are not swallowed here.
_FIELD_KEY = re.compile(
    r"(?i)[\"']?(?:password|password_hash|pwd|jwt_secret|api_key|authorization"
    r"|access_token|refresh_token)[\"']?\s*+[:=]\s*+"
)


def redact_text(text: str) -> str:
    # Per line: the field pattern stops at end of text, not at a newline.
    return "\n".join([_redact_line(line) for line in text.split("\n")])


def _redact_line(text: str) -> str:
    out = _EMAIL.sub(REDACTED, text)
    out = _JWT.sub(REDACTED, out)
    out = _BCRYPT.sub(REDACTED, out)
    out = _BEARER.sub(f"Bearer {REDACTED}", out)
    return _redact_fields(out)


def _redact_fields(line: str) -> str:
    """Replace each known field's value, which runs to the next known field or line end."""
    keys = [*_FIELD_KEY.finditer(line)]
    if not keys:
        return line
    ends = [*[key.start() for key in keys[1:]], len(line)]
    parts = [line[: keys[0].start()]]
    for key, end in zip(keys, ends, strict=True):
        value = line[key.end() : end]
        content = value.rstrip(", \t")
        masked = REDACTED if content else ""
        parts += [key.group(), masked, value[len(content) :]]
    return "".join(parts)


def scrub_db_statement(statement: str) -> str:
    """Mask secrets/PII in SQL text: known field patterns, then all quoted literals."""
    out = redact_text(statement)
    sql_placeholder = f"'{REDACTED}'"
    out = _SQL_STRING_LITERAL.sub(sql_placeholder, out)
    return out


def scrub_span_attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    if not attributes:
        return {}
    out = dict(attributes)
    for key in _DB_STATEMENT_KEYS:
        value = out.get(key)
        if isinstance(value, str):
            out[key] = scrub_db_statement(value)
    return out


def _scrub_event(event: Event) -> Event:
    attributes = event.attributes or {}
    scrubbed = {key: _redact_value(value) for key, value in attributes.items()}
    return Event(event.name, scrubbed, event.timestamp)


def _scrub_status(status: Status) -> Status:
    if status.description is None:
        return status
    description = redact_text(status.description)
    return Status(status.status_code, description)


def _clone_span_with_scrubbed_attrs(span: ReadableSpan) -> ReadableSpan:
    scrubbed_attrs = scrub_span_attributes(span.attributes)
    events = [_scrub_event(event) for event in span.events]
    status = _scrub_status(span.status)
    context = span.get_span_context()
    return ReadableSpan(
        name=span.name,
        context=context,
        parent=span.parent,
        resource=span.resource,
        attributes=scrubbed_attrs,
        events=events,
        links=span.links,
        kind=span.kind,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class ScrubbingSpanExporter(SpanExporter):
    """Wrap a SpanExporter and scrub ``db.statement`` / ``db.query.text`` before export."""

    def __init__(self, delegate: SpanExporter) -> None:
        self._delegate = delegate

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        scrubbed = [_clone_span_with_scrubbed_attrs(span) for span in spans]
        return self._delegate.export(scrubbed)

    def shutdown(self) -> None:
        self._delegate.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._delegate.force_flush(timeout_millis)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {key: _redact_mapped(key, item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        redacted = [_redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(redacted)
        return redacted
    return value


_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "jwt_secret",
        "authorization",
        "email",
        "display_name",
        "access_token",
        "refresh_token",
    }
)


def _redact_mapped(key: Any, value: Any) -> Any:
    key_text = str(key).lower()
    if key_text in _SENSITIVE_KEYS:
        return REDACTED
    return _redact_value(value)


class PiiRedactingFilter(logging.Filter):
    """Mutates the record in place so every handler sees redacted text."""

    def filter(self, record: logging.LogRecord) -> bool:
        # Redact structured args first, then format, then scrub the rendered line.
        # Avoids mangling templates like ``email=%s`` before %-args apply.
        if record.args:
            record.args = _redact_value(record.args)
        # msg may be any object, e.g. ``logger.exception(exc)``.
        try:
            original = record.getMessage()
        except Exception:
            original = None  # bad %-args: log the bare template instead
        rendered = str(record.msg) if original is None else original
        if record.exc_info:
            trace_lines = traceback.format_exception(*record.exc_info)
            rendered += "\n" + "".join(trace_lines).rstrip()
            # Inline the redacted traceback: handlers would render exc_info unredacted.
            record.exc_info = None
        redacted = redact_text(rendered)
        # uvicorn's AccessFormatter unpacks args, so its records must keep them.
        if redacted == original or record.name == "uvicorn.access":
            return True
        record.msg = redacted
        record.args = ()
        return True


_filter_installed = False


def install_pii_log_filter() -> None:
    """Redact every record at creation.

    Logger filters skip records propagated from child loggers, and handlers come
    and go, so the record factory is the one place every record passes through.
    """
    global _filter_installed
    if _filter_installed:
        return
    make_record = logging.getLogRecordFactory()
    pii_filter = PiiRedactingFilter()

    def _redacted_record(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make_record(*args, **kwargs)
        pii_filter.filter(record)
        return record

    logging.setLogRecordFactory(_redacted_record)
    _filter_installed = True
