"""Authentication endpoints: login, MFA, logout, password, recovery, current user."""

from datetime import datetime, timedelta
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from magi.casper import audit, auth_service, bootstrap, instance_settings, live, recovery
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError, LoginOutcome
from magi.casper.client_address import limit_subject, request_address
from magi.casper.deps import (
    SESSION_COOKIE,
    AuthContext,
    ClockDep,
    CurrentLogin,
    CurrentUser,
    DbSession,
    SelfService,
    api_error,
    hold_account,
)
from magi.casper.models import LoginState
from magi.casper.schemas import (
    BootstrapCreated,
    BootstrapRequest,
    BootstrapStatus,
    Capabilities,
    LoginRequest,
    LoginResponse,
    MeResponse,
    MeUpdate,
    MfaConfirmRequest,
    MfaDisableRequest,
    MfaEnrollRequest,
    MfaEnrollResponse,
    MfaVerifyRequest,
    PasswordChangeRequest,
    PersonalInstructionsBody,
    PreferencesBody,
    RecoveryAccepted,
    RecoveryCheck,
    RecoveryCheckResponse,
    RecoveryCodesRequest,
    RecoveryCodesResponse,
    RecoveryCompleteRequest,
    RecoveryRequest,
    RoleRef,
    SessionInfo,
    SessionStateResponse,
    UserOut,
)
from magi.casper.shared_limits import SlidingWindow
from magi.config import get_settings
from magi.integrations import nik

router = APIRouter(prefix="/auth", tags=["auth"])

_INVALID_LOGIN = (status.HTTP_401_UNAUTHORIZED, "invalid_credentials", "Invalid credentials")

# Password recovery: requests per address, per name from one address and per name from
# anywhere (so that one address cannot use up a name's), uses of a link per address.
_REQUESTS_BY_ADDRESS = SlidingWindow("recovery_address", 5, timedelta(minutes=15))
_REQUESTS_BY_PAIR = SlidingWindow("recovery_pair", 3, timedelta(hours=1))
_REQUESTS_BY_NAME = SlidingWindow("recovery_name", 10, timedelta(days=1))
_LINKS_BY_ADDRESS = SlidingWindow("recovery_link", 20, timedelta(minutes=15))


def _client_info(request: Request) -> tuple[str | None, str | None]:
    return request.headers.get("User-Agent"), request_address(request)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _set_session_cookie(
    response: Response, token: str, expires_at: datetime, now: datetime
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max(0, int((expires_at - now).total_seconds())),
        path="/",
        httponly=True,
        samesite="strict",
        secure=not get_settings().is_development,
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="strict",
        secure=not get_settings().is_development,
    )


def _login_response(
    response: Response, outcome: LoginOutcome, *, use_cookie: bool, now: datetime
) -> LoginResponse:
    _no_store(response)
    issued = outcome.issued
    if use_cookie:
        _set_session_cookie(response, issued.token, issued.login_session.expires_at, now)
    return LoginResponse(
        state=outcome.state,
        token=None if use_cookie else issued.token,
        expires_at=issued.login_session.expires_at,
    )


async def _fail(db: DbSession, exc: AuthServiceError) -> NoReturn:
    """Answer with the service error, first committing the failure if it changed state."""
    if exc.persist:
        await db.commit()
    raise api_error(exc.status_code, exc.code, exc.message) from exc


def _state_response(ctx: AuthContext) -> SessionStateResponse:
    return SessionStateResponse(state=ctx.state, restriction=ctx.restriction)


async def _refresh(db: DbSession, ctx: AuthContext) -> None:
    ctx.mfa_required = await auth_service.mfa_required_for(db, ctx.role)
    await auth_service.refresh_login_state(db, ctx.login_session, ctx.user, ctx.role)


async def _not_set_up(db: DbSession) -> None:
    """A dependency, so that it answers before the body is validated."""
    if await bootstrap.users_exist(db):
        raise api_error(status.HTTP_409_CONFLICT, "already_set_up", "MAGI is already set up")


def _known_host(request: Request) -> None:
    """``Host`` as the client sent it (the web server passes it on); never a forwarded one."""
    if not bootstrap.host_allowed(request.headers.get("host", ""), get_settings().public_url):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "host_not_allowed",
            "The first administrator cannot be created under this host name. Open MAGI by IP "
            "address or as localhost, set MAGI_PUBLIC_URL to this address, or use the command "
            "line: python -m magi.cli create-admin --username admin",
        )


@router.get("/bootstrap")
async def bootstrap_status(db: DbSession) -> BootstrapStatus:
    """Public: whether the first administrator has still to be created."""
    return BootstrapStatus(needed=not await bootstrap.users_exist(db))


@router.post(
    "/bootstrap",
    status_code=status.HTTP_201_CREATED,
    # In this order: once set up, the answer is the same under any host name.
    dependencies=[Depends(_not_set_up), Depends(_known_host)],
)
async def bootstrap_admin(
    body: BootstrapRequest, request: Request, db: DbSession
) -> BootstrapCreated:
    """Public, while there is no user at all. Creates the administrator and signs nobody in."""
    # The check again, under the lock: of two requests at once, one creates.
    await bootstrap.lock(db)
    await _not_set_up(db)
    try:
        user = await bootstrap.create_admin(
            db,
            body.username,
            body.password,
            display_name=body.display_name,
            actor="bootstrap",
            details={"ip": request_address(request)},
        )
    except AuthServiceError as exc:
        raise api_error(exc.status_code, exc.code, exc.message) from exc
    await db.commit()
    return BootstrapCreated(username=user.username)


@router.post("/login")
async def login(
    body: LoginRequest, request: Request, response: Response, db: DbSession, clock: ClockDep
) -> LoginResponse:
    now = clock.now()
    user_agent, ip = _client_info(request)
    outcome = await auth_service.authenticate(
        db, body.username, body.password, now, user_agent=user_agent, ip=ip
    )
    await db.commit()
    if outcome is None:
        raise api_error(*_INVALID_LOGIN)
    return _login_response(response, outcome, use_cookie=body.transport == "cookie", now=now)


@router.post("/mfa/verify")
async def mfa_verify(
    body: MfaVerifyRequest, request: Request, response: Response, ctx: CurrentLogin, db: DbSession
) -> LoginResponse:
    if ctx.state is not LoginState.MFA_PENDING:
        raise api_error(status.HTTP_409_CONFLICT, "mfa_not_pending", "No MFA verification pending")
    user_agent, ip = _client_info(request)
    outcome = await auth_service.complete_mfa_login(
        db,
        ctx.login_session,
        ctx.user,
        ctx.now,
        code=body.code,
        recovery_code=body.recovery_code,
        user_agent=user_agent,
        ip=ip,
    )
    await db.commit()
    if outcome is None:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "invalid_code", "The code is not valid")
    return _login_response(response, outcome, use_cookie=ctx.via_cookie, now=ctx.now)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(ctx: CurrentLogin, db: DbSession) -> Response:
    await auth_service.revoke_session(db, ctx.login_session, ctx.now)
    await db.commit()
    # Live streams opened with this login end now.
    live.hub.recheck_user(ctx.user.id)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_session_cookie(response)
    return response


@router.get("/me")
async def me(ctx: SelfService, db: DbSession) -> MeResponse:
    settings = instance_settings.effective()
    linked = await nik.load(db) if ctx.state == LoginState.FULL else None
    return MeResponse(
        user=UserOut.model_validate(ctx.user),
        role=RoleRef.model_validate(ctx.role),
        permissions=sorted(ctx.permissions),
        capabilities=Capabilities.of(ctx.permissions),
        mfa_required=ctx.mfa_required,
        model_knowledge_default=settings.model_knowledge_default,
        suggestions_enabled=settings.suggestions_enabled,
        answer_language=ctx.user.answer_language,  # type: ignore[arg-type]
        answer_language_default=settings.answer_language,
        personal_instructions=ctx.user.personal_instructions,
        sharing_review_required=settings.sharing_review_required,
        tool_steps_manual=settings.tool_steps_manual,
        tool_steps_default=settings.tool_steps_default,
        tool_steps_investigation=settings.tool_steps_investigation,
        verdict_confidence_floor=settings.verdict_confidence_floor,
        nik_origin=linked.base_url if linked is not None and linked.enabled else None,
        session=SessionInfo(
            state=ctx.state,
            restriction=ctx.restriction,
            expires_at=ctx.login_session.expires_at,
        ),
    )


@router.put("/me/instructions", status_code=status.HTTP_204_NO_CONTENT)
async def put_instructions(
    body: PersonalInstructionsBody, ctx: CurrentUser, db: DbSession
) -> Response:
    """The caller's own preferences for the answers to their questions."""
    await hold_account(db, ctx)
    ctx.user.personal_instructions = body.instructions.strip()
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/me/preferences", status_code=status.HTTP_204_NO_CONTENT)
async def put_preferences(body: PreferencesBody, ctx: CurrentUser, db: DbSession) -> Response:
    await hold_account(db, ctx)
    ctx.user.answer_language = body.answer_language
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password")
async def change_password(
    body: PasswordChangeRequest, ctx: SelfService, db: DbSession
) -> SessionStateResponse:
    try:
        await auth_service.change_own_password(
            db, ctx.user, ctx.login_session, body.current_password, body.new_password, ctx.now
        )
    except AuthServiceError as exc:
        await _fail(db, exc)
    await _refresh(db, ctx)
    await db.commit()
    # Other login sessions were revoked: their live streams end now.
    live.hub.recheck_user(ctx.user.id)
    return _state_response(ctx)


@router.patch("/me")
async def update_me(body: MeUpdate, ctx: CurrentUser, db: DbSession) -> UserOut:
    """The caller's own e-mail address, with their password. Both addresses are told."""
    try:
        # Leaves the account row locked.
        await auth_service.verify_current_password(
            db,
            ctx.user,
            body.current_password,
            ctx.now,
            code="invalid_password",
            message="Current password is not correct",
            status_code=status.HTTP_403_FORBIDDEN,
            login_session=ctx.login_session,
        )
    except AuthServiceError as exc:
        await _fail(db, exc)
    old = ctx.user.email
    if body.email != old:
        ctx.user.email = body.email
        await recovery.email_changed(db, ctx.user, old, body.email, ctx.now)
        audit.record(
            db, ctx.user, AuditAction.USER_UPDATED, AuditTarget.USER, ctx.user.id,
            {"changed": ["email"]}, at=ctx.now,
        )  # fmt: skip
    await db.commit()
    await db.refresh(ctx.user)
    return UserOut.model_validate(ctx.user)


async def _within(db: DbSession, window: SlidingWindow, request: Request, now: datetime) -> str:
    """429 when the client address asked too often. Returns the address."""
    ip = request_address(request) or "unknown"
    wait = await window.take(db, limit_subject(ip), now)
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "too_many_requests", "message": "Too many attempts, try later"},
            headers={"Retry-After": str(wait)},
        )
    return ip


@router.post("/recovery", status_code=status.HTTP_202_ACCEPTED)
async def request_recovery(
    body: RecoveryRequest, request: Request, db: DbSession, clock: ClockDep
) -> RecoveryAccepted:
    """Public. The same answer for every name: the account is looked up after it."""
    now = clock.now()
    ip = await _within(db, _REQUESTS_BY_ADDRESS, request, now)
    name = body.username.strip().lower()[:150]
    limited = (
        await _REQUESTS_BY_PAIR.take(db, f"{limit_subject(ip)} {name}", now) is not None
        or await _REQUESTS_BY_NAME.take(db, name, now) is not None
    )
    recovery.schedule(body.username, ip, now, limited=limited)
    return RecoveryAccepted()


@router.post("/recovery/check")
async def check_recovery(
    body: RecoveryCheck, request: Request, db: DbSession, clock: ClockDep
) -> RecoveryCheckResponse:
    """Public. Whether a link still works."""
    now = clock.now()
    ip = await _within(db, _LINKS_BY_ADDRESS, request, now)
    try:
        await recovery.lookup(db, body.token, ip, now)
    except AuthServiceError as exc:
        await _fail(db, exc)
    return RecoveryCheckResponse()


@router.post("/recovery/complete", status_code=status.HTTP_204_NO_CONTENT)
async def complete_recovery(
    body: RecoveryCompleteRequest, request: Request, db: DbSession, clock: ClockDep
) -> Response:
    """Public. Sets the password and signs nobody in."""
    now = clock.now()
    ip = await _within(db, _LINKS_BY_ADDRESS, request, now)
    try:
        user_id = await recovery.complete(db, body.token, body.new_password, ip, now)
    except AuthServiceError as exc:
        # A refused password changed nothing: the link stays usable.
        await _fail(db, exc)
    await db.commit()
    live.hub.recheck_user(user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/mfa/enroll")
async def mfa_enroll(
    body: MfaEnrollRequest, ctx: SelfService, db: DbSession, response: Response
) -> MfaEnrollResponse:
    try:
        enrollment = await auth_service.start_mfa_enrollment(
            db, ctx.user, body.password, ctx.now, login_session=ctx.login_session
        )
    except AuthServiceError as exc:
        await _fail(db, exc)
    await db.commit()
    _no_store(response)
    return MfaEnrollResponse(secret=enrollment.secret, otpauth_uri=enrollment.otpauth_uri)


@router.post("/mfa/confirm")
async def mfa_confirm(
    body: MfaConfirmRequest, ctx: SelfService, db: DbSession, response: Response
) -> RecoveryCodesResponse:
    try:
        codes = await auth_service.confirm_mfa_enrollment(db, ctx.user, body.code, ctx.now)
    except AuthServiceError as exc:
        await _fail(db, exc)
    await _refresh(db, ctx)
    await db.commit()
    _no_store(response)
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/mfa/disable")
async def mfa_disable(
    body: MfaDisableRequest, ctx: SelfService, db: DbSession
) -> SessionStateResponse:
    try:
        await auth_service.disable_mfa(
            db,
            ctx.user,
            ctx.role,
            body.password,
            ctx.now,
            code=body.code,
            recovery_code=body.recovery_code,
            login_session=ctx.login_session,
        )
    except AuthServiceError as exc:
        await _fail(db, exc)
    await _refresh(db, ctx)
    await db.commit()
    return _state_response(ctx)


@router.post("/mfa/recovery-codes")
async def mfa_recovery_codes(
    body: RecoveryCodesRequest, ctx: SelfService, db: DbSession, response: Response
) -> RecoveryCodesResponse:
    try:
        codes = await auth_service.regenerate_recovery_codes(
            db, ctx.user, body.password, body.code, ctx.now, login_session=ctx.login_session
        )
    except AuthServiceError as exc:
        await _fail(db, exc)
    await db.commit()
    _no_store(response)
    return RecoveryCodesResponse(recovery_codes=codes)
