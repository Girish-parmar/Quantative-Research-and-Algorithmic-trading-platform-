"""Request handling around every route.

The order is fixed in the design: trace ID, errors, size limit, safe headers and origins, login,
rate limit, cross-site check, permission, audit. The audit layer surrounds the permission check, so a
refusal is recorded too.
"""

import logging
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import IPv4Address, ip_address, ip_network

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from quantdesk.access.api import SESSION_COOKIE
from quantdesk.access.audit_trail import AuditTrail
from quantdesk.access.service import AccessService
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import Clock
from quantdesk.core.domain import Permission
from quantdesk.core.errors import AccessError, AppError, ErrorCode, InputError, SystemProblem
from quantdesk.core.ids import new_trace_id
from quantdesk.core.logging import current_trace_id, log_event, trace_context

_LOGGER = logging.getLogger(__name__)
_FIELD = re.compile(r"[a-z_]{1,40}|\d{1,6}|Idempotency-Key")
"""How this program names its own fields, and a place in a list."""
_READ_ONLY = {"GET", "HEAD", "OPTIONS"}
_ZERO = re.compile(rb"(?<!\\)(?:\\\\)*\\u0000")  # as JSON writes it, but not the text of a backslash
_MINUTE = timedelta(minutes=1)
_MAX_CALLERS = 10_000
_ANSWERED = {"http", "websocket"}
BACKGROUND = "X-Background"
"""A page sends this when nobody used it lately. Such a request does not keep the login alive."""

SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}

_STATUS = {
    ErrorCode.INPUT_INVALID: 422,
    ErrorCode.INPUT_NOT_FOUND: 404,
    ErrorCode.INPUT_TOO_LARGE: 413,
    ErrorCode.PARAM_OUT_OF_RANGE: 422,
    ErrorCode.DATA_BAD_PRICE: 422,
    ErrorCode.ACCESS_DENIED: 403,
    ErrorCode.ACCESS_CONFIRM_NEEDED: 403,
    ErrorCode.ACCESS_TOO_MANY_REQUESTS: 429,
    ErrorCode.LOGIN_EXPIRED: 401,
    ErrorCode.BROKER_DOWN: 503,
    ErrorCode.BROKER_RATE_LIMIT: 503,
    ErrorCode.BROKER_LOGIN_NEEDED: 503,
    ErrorCode.SYSTEM_UNAVAILABLE: 503,
    ErrorCode.SYSTEM_UNEXPECTED: 500,
    ErrorCode.SYSTEM_CONFIG: 500,
}
_REFUSED = 409


# ---- the one error format ------------------------------------------------


class FailedRequest(BaseModel):
    """The shape of every failed request."""

    code: ErrorCode
    message: str
    action: str
    trace_id: str | None
    retryable: bool


def error_response(error: AppError, status: int | None = None) -> JSONResponse:
    body = {
        "code": error.code,
        "message": error.message,
        "action": error.action,
        "trace_id": current_trace_id(),
        "retryable": error.retryable,
    }
    headers = {} if error.retry_after is None else {"Retry-After": str(math.ceil(error.retry_after))}
    return JSONResponse(body, status or _STATUS.get(error.code, _REFUSED), headers)


async def _http_error(_: Request, error: Exception) -> Response:
    status = error.status_code if isinstance(error, HTTPException) else 500
    if status == 404:
        return error_response(InputError("This address does not exist.", code=ErrorCode.INPUT_NOT_FOUND))
    return error_response(InputError("This request is not allowed here."), status)


def _field(name: str) -> str:
    return name if _FIELD.fullmatch(name) else "?"


async def _validation_error(_: Request, error: Exception) -> Response:
    """Name each wrong field. The value is left out, because it may be a secret.

    So is a name that the caller made up. It may be a key that was pasted into the wrong place.
    """
    problems = error.errors() if isinstance(error, RequestValidationError) else []
    places = [[_field(str(part)) for part in item["loc"][1:]] for item in problems]
    names = sorted({".".join(place) or "request" for place in places})
    return error_response(
        InputError(
            f"These fields are missing or wrong: {', '.join(names)}.", action="Correct them and try again."
        )
    )


# ---- middleware, outermost first -----------------------------------------


class TraceMiddleware:
    def __init__(self, app: ASGIApp, clock: Clock) -> None:
        self._app = app
        self._clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        trace_id = new_trace_id(self._clock)
        started = self._clock.now()
        status = 0

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Trace-Id"] = trace_id
            await send(message)

        with trace_context(trace_id):
            await self._app(scope, receive, send_with_id)
            milliseconds = round((self._clock.now() - started) / timedelta(milliseconds=1))
            log_event(
                _LOGGER,
                logging.INFO,
                "http.request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=milliseconds,
            )


class ErrorMiddleware:
    """Turns every error into the one format. Unexpected errors are logged and never shown."""

    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str]) -> None:
        self._app = app
        self._allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await self._close_after_error(scope, receive, send)
            return
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        answered = False

        async def watch(message: Message) -> None:
            nonlocal answered
            answered = answered or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, receive, watch)
        except Exception as error:
            if answered:  # too late to send an error, so let the server cut the connection
                raise
            response = error_response(self._named(error))
            self._add_headers(response, Headers(scope=scope).get("origin"))
            await response(scope, receive, send)

    async def _close_after_error(self, scope: Scope, receive: Receive, send: Send) -> None:
        """A live connection has no answer to send, so the reason is in the closing number."""
        try:
            await self._app(scope, receive, send)
        except WebSocketDisconnect:
            return  # the page was closed, or its computer sleeps
        except Exception as error:  # noqa: BLE001 - _named logs it
            named = self._named(error)
            code = 4000 + _STATUS.get(named.code, _REFUSED)
            await send({"type": "websocket.close", "code": code, "reason": named.code})

    @staticmethod
    def _named(error: Exception) -> AppError:
        if isinstance(error, AppError):
            if _STATUS.get(error.code, _REFUSED) >= 500:
                _LOGGER.error("http.failed", exc_info=error)
            return error
        _LOGGER.error("http.unexpected_error", exc_info=error)
        return SystemProblem(
            "Something went wrong inside the application.",
            action="Search the log for this trace ID.",
        )

    def _add_headers(self, response: Response, origin: str | None) -> None:
        """This answer skipped the inner layers, so it gets their headers here."""
        response.headers.update(SAFE_HEADERS)
        if origin in self._allowed_origins:
            response.headers.update(
                {
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Credentials": "true",
                    "Vary": "Origin",
                }
            )


class SizeLimitMiddleware:
    """Reads the whole body first and stops at the limit, whatever size the caller claims.

    It also refuses the zero character: PostgreSQL cannot store it, and nobody types it.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        claimed = Headers(scope=scope).get("content-length", "")
        if claimed.isdecimal():
            self._check(int(claimed))
        body = await self._read(receive)
        if body is None:
            return
        if "\0" in scope["path"] or b"%00" in scope["query_string"] or _ZERO.search(body):
            raise InputError("A text may not contain the zero character.")
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self._app(scope, replay, send)

    async def _read(self, receive: Receive) -> bytes | None:
        """None means that the caller left before finishing."""
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            body += message.get("body", b"")
            self._check(len(body))
            if not message.get("more_body", False):
                return bytes(body)

    def _check(self, size: int) -> None:
        if size > self._max_bytes:
            raise InputError(
                f"The request is larger than {self._max_bytes} bytes.",
                action="Send less data.",
                code=ErrorCode.INPUT_TOO_LARGE,
            )


class SafeHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(SAFE_HEADERS)
            await send(message)

        await self._app(scope, receive, send_with_headers)


class LoginMiddleware:
    """Finds out who is asking. It refuses nobody; the permission check does that."""

    def __init__(self, app: ASGIApp, access: AccessService) -> None:
        self._app = app
        self._access = access

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in _ANSWERED:
            caller = HTTPConnection(scope)
            in_use = scope["type"] == "http" and BACKGROUND not in caller.headers
            token = caller.cookies.get(SESSION_COOKIE)
            scope.setdefault("state", {})["principal"] = (
                await self._access.principal(token, in_use=in_use) if token else None
            )
        await self._app(scope, receive, send)


def caller_of(scope: Scope) -> str:
    """One line with IPv6 has very many addresses, so there the first half counts."""
    if not scope.get("client"):
        return "unknown"
    text = str(scope["client"][0])
    try:
        address = ip_address(text)
    except ValueError:
        return text
    if isinstance(address, IPv4Address):
        return text
    return str(address.ipv4_mapped or ip_network((address, 64), strict=False))


@dataclass(slots=True)
class _Allowance:
    left: float
    updated: datetime


def _is_emergency(scope: Scope) -> bool:
    """The owner can always stop trading, also when something else uses up the allowance."""
    person = scope["state"]["principal"]
    return (
        scope["path"].startswith("/api/v1/emergency")
        and person is not None
        and Permission.MANAGE_BROKERS in person.permissions
    )


class RateLimitMiddleware:
    """Each caller has an allowance that refills steadily. One API process, so memory is enough.

    With a `prefix`, only changes sent to addresses that start with it are counted.
    """

    def __init__(self, app: ASGIApp, clock: Clock, per_minute: int, prefix: str = "") -> None:
        self._app = app
        self._prefix = prefix
        self._clock = clock
        self._per_minute = per_minute
        self._callers: dict[str, _Allowance] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in _ANSWERED and self._counts(scope) and not _is_emergency(scope):
            self._count(caller_of(scope))
        await self._app(scope, receive, send)

    def _counts(self, scope: Scope) -> bool:
        return not self._prefix or (
            scope["type"] == "http"
            and scope["path"].startswith(self._prefix)
            and scope["method"] not in _READ_ONLY
        )

    def _count(self, caller: str) -> None:
        now = self._clock.now()
        if len(self._callers) >= _MAX_CALLERS:
            self._callers = {c: a for c, a in self._callers.items() if now - a.updated < _MINUTE}
        allowance = self._callers.setdefault(caller, _Allowance(self._per_minute, now))
        refill = (now - allowance.updated) / _MINUTE * self._per_minute
        allowance.left = min(self._per_minute, allowance.left + max(refill, 0))
        allowance.updated = now
        if allowance.left < 1:
            raise AccessError(
                "Too many requests.",
                action="Wait a moment and try again.",
                code=ErrorCode.ACCESS_TOO_MANY_REQUESTS,
                retry_after=(1 - allowance.left) * 60 / self._per_minute,
            )
        allowance.left -= 1


class CrossSiteMiddleware:
    """A change must come from our own page. Programs without a cookie have no login to abuse."""

    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str]) -> None:
        self._app = app
        self._allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        is_live = scope["type"] == "websocket"
        if is_live or (scope["type"] == "http" and scope["method"] not in _READ_ONLY):
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            missing_but_safe = origin is None and "cookie" not in headers
            if origin not in self._allowed_origins and not missing_but_safe:
                raise AccessError(
                    "This request came from another website.", action="Use the application itself."
                )
        await self._app(scope, receive, send)


class AuditMiddleware:
    """Records each change before it runs and how it ended. Without a record, nothing runs."""

    def __init__(self, app: ASGIApp, audit: AuditTrail) -> None:
        self._app = app
        self._audit = audit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        is_change = scope["method"] not in _READ_ONLY
        outcome = "unfinished"

        async def watch(message: Message) -> None:
            nonlocal outcome
            if message["type"] == "http.response.start":
                outcome = str(message["status"])
            await send(message)

        if is_change:
            await self._record(scope, "started")
        try:
            await self._app(scope, receive, watch)
        except Exception as error:
            outcome = error.code if isinstance(error, AppError) else ErrorCode.SYSTEM_UNEXPECTED
            raise
        finally:
            if is_change or outcome in {ErrorCode.ACCESS_DENIED, ErrorCode.ACCESS_CONFIRM_NEEDED}:
                await self._record(scope, outcome)

    async def _record(self, scope: Scope, outcome: str) -> None:
        principal = scope["state"]["principal"]
        await self._audit.record(
            f"{scope['method']} {scope['path']}",
            outcome,
            user_id=principal.user_id if principal else None,
            address=caller_of(scope),
        )


def permission_check(access: AccessService) -> Callable[[HTTPConnection], None]:
    """Runs before every route. A route without a permission is closed."""

    def check(request: HTTPConnection) -> None:
        endpoint = request.scope["route"].endpoint
        access.check(request.state.principal, getattr(endpoint, "permission", None))

    return check


def install_middleware(app: FastAPI, container: Container) -> None:
    """FastAPI puts the last one added on the outside, so this list is in reverse."""
    settings, clock = container.settings.api, container.clock
    origins = settings.allowed_origins
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_middleware(AuditMiddleware, audit=container.audit)
    app.add_middleware(CrossSiteMiddleware, allowed_origins=origins)
    app.add_middleware(RateLimitMiddleware, clock=clock, per_minute=settings.requests_per_minute)
    app.add_middleware(
        RateLimitMiddleware,
        clock=clock,
        per_minute=container.settings.security.logins_per_minute,
        prefix="/api/v1/auth/",
    )
    app.add_middleware(LoginMiddleware, access=container.access)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Idempotency-Key", BACKGROUND],
        expose_headers=["X-Trace-Id", "Retry-After"],
    )
    app.add_middleware(SafeHeadersMiddleware)
    app.add_middleware(SizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(ErrorMiddleware, allowed_origins=origins)
    app.add_middleware(TraceMiddleware, clock=clock)
