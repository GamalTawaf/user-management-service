"""Validators for text that Postgres or bcrypt cannot store."""

import unicodedata
from typing import Annotated

from pydantic import AfterValidator, Field

MAX_PASSWORD_BYTES = 72  # bcrypt's input limit


def reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Must not contain NUL characters")
    return value


def limit_password_bytes(value: str) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must be at most {MAX_PASSWORD_BYTES} bytes")
    return value


def reject_control_characters(value: str) -> str:
    # Includes NUL (Postgres rejects it) and newlines (invalid in email headers).
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Must not contain control characters")
    return value


Text = Annotated[str, AfterValidator(reject_control_characters)]
Password = Annotated[
    str,
    Field(min_length=8, max_length=MAX_PASSWORD_BYTES),
    AfterValidator(reject_nul),
    AfterValidator(limit_password_bytes),
]
