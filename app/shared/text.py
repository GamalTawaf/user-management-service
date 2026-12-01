"""Validators for text that Postgres or bcrypt cannot store."""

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


Text = Annotated[str, AfterValidator(reject_nul)]
Password = Annotated[
    Text,
    Field(min_length=8, max_length=MAX_PASSWORD_BYTES),
    AfterValidator(limit_password_bytes),
]
