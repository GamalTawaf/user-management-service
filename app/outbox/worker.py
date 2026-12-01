"""Poll pending outbox rows and deliver via SMTP.

Run: ``python -m app.outbox.worker`` (Compose service ``outbox-worker``).
Delivery is at least once. SKIP LOCKED lets several workers run without double-sending.
"""

from __future__ import annotations

import logging
import time

from app.config import settings
from app.db import SessionLocal
from app.outbox.service import process_batch
from app.telemetry import configure_telemetry

_log = logging.getLogger(__name__)


def run_once() -> int:
    with SessionLocal() as db:
        delivered = process_batch(db)
    if delivered:
        _log.info("outbox delivered batch_size=%s", delivered)
    return delivered


def run_loop(*, once: bool = False) -> None:
    while True:
        run_once()
        if once:
            return
        time.sleep(settings.outbox_poll_seconds)  # pragma: no cover


def main() -> None:
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST must be set to run the outbox worker")
    _start()


def _start() -> None:  # pragma: no cover
    configure_telemetry()
    poll = settings.outbox_poll_seconds
    _log.info("outbox worker starting poll_seconds=%s", poll)
    run_loop()


if __name__ == "__main__":  # pragma: no cover
    main()
