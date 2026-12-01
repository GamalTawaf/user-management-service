from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException
from starlette.types import Scope

TRACE_ID_HEADER = "X-Trace-Id"


class FieldError(BaseModel):
    error_code: str
    field: str
    message: str


def field_errors_from_pydantic(errors: list[Any]) -> list[FieldError]:
    mapped: list[FieldError] = []
    for err in errors:
        loc = err.get("loc", ())
        parts = [str(part) for part in loc if part != "body"]
        field = ".".join(parts) if parts else "body"
        raw_message = err.get("msg") or "Invalid value"
        message = raw_message if isinstance(raw_message, str) else repr(raw_message)
        mapped.append(
            FieldError(
                error_code="invalid_type",
                field=field,
                message=message,
            )
        )
    return mapped


class ProblemBody(BaseModel):
    detail: str
    errors: list[FieldError] = Field(default_factory=list)
    correlation_id: str | None = None


IDEMPOTENCY_KEY_REUSE_EXAMPLE = {
    "detail": "Idempotency-Key was already used with a different request body",
    "errors": [
        {
            "error_code": "idempotency_key_reuse",
            "field": "Idempotency-Key",
            "message": "Same Idempotency-Key must replay the same request body",
        }
    ],
}

OPENAPI_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"description": "Bad request", "model": ProblemBody},
    401: {"description": "Missing or invalid bearer token", "model": ProblemBody},
    403: {"description": "Forbidden", "model": ProblemBody},
    404: {"description": "Resource not found", "model": ProblemBody},
    409: {
        "description": "Conflict",
        "model": ProblemBody,
        "content": {"application/json": {"example": IDEMPOTENCY_KEY_REUSE_EXAMPLE}},
    },
    422: {
        "description": "Validation failed — `errors[]` with `error_code` / `field` / `message`",
        "model": ProblemBody,
    },
}


class ValidationFailure(Exception):
    def __init__(self, errors: list[FieldError], detail: str = "Validation failed"):
        self.errors = errors
        self.detail = detail
        super().__init__(detail)


def raise_validation(
    errors: list[FieldError],
    *,
    detail: str = "Validation failed",
) -> NoReturn:
    raise ValidationFailure(errors=errors, detail=detail)


def raise_field(error_code: str, field: str, message: str) -> NoReturn:
    raise_validation([FieldError(error_code=error_code, field=field, message=message)])


class BadRequestError(Exception):
    def __init__(self, errors: list[FieldError], detail: str = "Bad request"):
        self.errors = errors
        self.detail = detail
        super().__init__(detail)


def raise_bad_request(errors: list[FieldError], *, detail: str = "Bad request") -> NoReturn:
    raise BadRequestError(errors=errors, detail=detail)


class ConflictError(Exception):
    def __init__(self, detail: str = "Conflict", *, errors: list[FieldError] | None = None):
        self.detail = detail
        self.errors = errors or []
        super().__init__(detail)


class NotFoundError(Exception):
    def __init__(self, detail: str = "Not found"):
        self.detail = detail
        super().__init__(detail)


class ForbiddenError(Exception):
    def __init__(self, detail: str = "Forbidden"):
        self.detail = detail
        super().__init__(detail)


def problem_response(
    scope: Scope,
    status_code: int,
    detail: str,
    *,
    errors: list[FieldError] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    state = scope.get("state") or {}
    trace_id = state.get("trace_id")
    listed = errors or []
    body = ProblemBody(detail=detail, errors=listed, correlation_id=trace_id)
    content = body.model_dump()
    return JSONResponse(status_code=status_code, content=content, headers=headers)


async def validation_failure_handler(request: Request, exc: ValidationFailure) -> JSONResponse:
    return problem_response(request.scope, 422, exc.detail, errors=exc.errors)


async def request_validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    pydantic_errors = exc.errors()
    errors = field_errors_from_pydantic(pydantic_errors)
    return problem_response(request.scope, 422, "Validation failed", errors=errors)


async def bad_request_handler(request: Request, exc: BadRequestError) -> JSONResponse:
    return problem_response(request.scope, 400, exc.detail, errors=exc.errors)


async def conflict_handler(request: Request, exc: ConflictError) -> JSONResponse:
    return problem_response(request.scope, 409, exc.detail, errors=exc.errors)


async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
    return problem_response(request.scope, 404, exc.detail)


async def forbidden_handler(request: Request, exc: ForbiddenError) -> JSONResponse:
    return problem_response(request.scope, 403, exc.detail)


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
    given = exc.headers or {}
    headers = dict(given)
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return problem_response(request.scope, exc.status_code, detail, headers=headers)


async def unhandled_error_handler(request: Request, _exc: Exception) -> JSONResponse:
    # Runs outside TraceIdMiddleware, so it sets the header itself.
    trace_id = request.state.trace_id
    headers = {TRACE_ID_HEADER: trace_id}
    return problem_response(request.scope, 500, "Internal server error", headers=headers)
