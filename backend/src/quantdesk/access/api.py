"""Login routes and the audit trail."""

from datetime import datetime
from typing import Annotated, cast
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from quantdesk.access.audit_trail import AuditTrail
from quantdesk.access.service import AccessService
from quantdesk.core.domain import Mode, Permission, Principal, requires

SESSION_COOKIE = "__Host-session"

Name = Annotated[str, StringConstraints(min_length=1, max_length=50)]
Text = Annotated[str, StringConstraints(max_length=128)]
NewPassword = Annotated[str, StringConstraints(min_length=12, max_length=128)]
Code = Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginBody(_Body):
    name: Name
    password: Text
    code: Code


class TokenBody(_Body):
    token: Text


class FinishBody(TokenBody):
    password: NewPassword
    code: Code


class CodeBody(_Body):
    code: Code


class Me(BaseModel):
    user_id: UUID
    name: str
    role: str
    permissions: list[Permission]
    confirmed_at: datetime


class InvitationStart(BaseModel):
    """The only time the secret of the phone is shown."""

    name: str
    code_secret: str
    code_address: str


class SessionView(BaseModel):
    mode: Mode
    prices: str
    """Where live prices come from. `sample` means that they are made up."""
    person: Me | None


class AuditLine(BaseModel):
    at: datetime
    user_id: UUID | None
    action: str
    outcome: str
    trace_id: str | None
    address: str | None


def _principal(request: Request) -> Principal:
    return cast(Principal, request.state.principal)


def access_router(access: AccessService, audit: AuditTrail, mode: Mode, prices: str) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["access"])

    @router.post("/auth/login")
    @requires(Permission.PUBLIC)
    async def login(body: LoginBody, response: Response) -> dict[str, str]:
        token = await access.login(body.name, body.password, body.code)
        response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=True, samesite="strict", path="/")
        return {"status": "signed in"}

    @router.post("/auth/invitation/start")
    @requires(Permission.PUBLIC)
    async def start(body: TokenBody) -> InvitationStart:
        name, secret = await access.start_invitation(body.token)
        address = f"otpauth://totp/QuantDesk:{quote(name)}?secret={secret}&issuer=QuantDesk"
        return InvitationStart(name=name, code_secret=secret, code_address=address)

    @router.post("/auth/invitation/finish")
    @requires(Permission.PUBLIC)
    async def finish(body: FinishBody) -> dict[str, str]:
        await access.finish_invitation(body.token, body.password, body.code)
        return {"status": "ready to sign in"}

    @router.post("/auth/logout")
    @requires(Permission.SIGNED_IN)
    async def logout(request: Request, response: Response) -> dict[str, str]:
        await access.logout(_principal(request))
        response.delete_cookie(SESSION_COOKIE, httponly=True, secure=True, samesite="strict", path="/")
        return {"status": "signed out"}

    @router.post("/auth/confirm")
    @requires(Permission.SIGNED_IN)
    async def confirm(body: CodeBody, request: Request) -> dict[str, str]:
        await access.confirm(_principal(request), body.code)
        return {"status": "confirmed"}

    @router.get("/auth/me")
    @requires(Permission.SIGNED_IN)
    async def me(request: Request) -> Me:
        return Me.model_validate(_principal(request), from_attributes=True)

    @router.get("/auth/session")
    @requires(Permission.PUBLIC)
    async def session(request: Request) -> SessionView:
        """For the first page. Nobody signed in is a normal answer here."""
        person = request.state.principal
        return SessionView(
            mode=mode,
            prices=prices,
            person=Me.model_validate(person, from_attributes=True) if person else None,
        )

    @router.get("/audit")
    @requires(Permission.READ_AUDIT)
    async def latest() -> list[AuditLine]:
        return [AuditLine.model_validate(event, from_attributes=True) for event in await audit.latest()]

    return router
