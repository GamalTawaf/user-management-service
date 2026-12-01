from __future__ import annotations

import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.shared.errors import TRACE_ID_HEADER, problem_response

_MAX_TRACE_ID_LEN = 128


def resolve_trace_id(request: Request) -> str:
    raw = request.headers.get(TRACE_ID_HEADER)
    if raw is not None:
        cleaned = raw.strip()
        if cleaned and len(cleaned) <= _MAX_TRACE_ID_LEN:
            return cleaned
    return uuid.uuid4().hex


class TraceIdMiddleware(BaseHTTPMiddleware):
    """Echo or mint `X-Trace-Id` on every response (including early rejects)."""

    async def dispatch(self, request: Request, call_next) -> Response:
        trace_id = resolve_trace_id(request)
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers[TRACE_ID_HEADER] = trace_id
        return response


class LimitRequestBodyMiddleware:
    """Buffer the body up to the limit, so chunked uploads cannot exceed it either."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        messages: list[Message] = []
        size = 0
        more = True
        while more:
            message = await receive()
            messages.append(message)
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > settings.max_request_body_bytes:
                response = problem_response(scope, 413, "Request body too large")
                await response(scope, receive, send)
                return
            more = message.get("more_body", False)
        replay = iter(messages)

        async def _receive() -> Message:
            buffered = next(replay, None)
            if buffered is not None:
                return buffered
            return await receive()

        await self.app(scope, _receive, send)
