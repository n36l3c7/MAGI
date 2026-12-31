"""The integration with Nik, as administrators set it up: address, trust, key, what its tools may
do, and who is who on the two sides. Needs ``integrations.manage`` and a person signed in: an API
key is never let in here (``api_keys``).

The key of Nik goes in and never comes out: answers say whether there is one. It is sent only to
the address it was given for, so another address needs it again.
"""

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import AfterValidator, BaseModel, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, live, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.models import Message, MessageStatus, Role, User
from magi.casper.routes import runs
from magi.casper.routes.chat_sessions import validate_selection
from magi.casper.schemas import Page, StrictModel, no_nul
from magi.config import get_settings
from magi.integrations import client, nik
from magi.integrations.client import Certificate, ClientError
from magi.integrations.models import (
    NIK,
    Integration,
    IntegrationAccount,
    IntegrationRun,
    IntegrationSession,
    IntegrationSnapshot,
    TlsTrust,
)
from magi.integrations.nik import AccountState
from magi.integrations.openapi import Catalogue, Operation
from magi.melchior.models import Tlp
from magi.orchestrator import runs as run_state
from magi.orchestrator.models import ToolSetting
from magi.orchestrator.tools import Tool, registry

router = APIRouter(prefix="/integrations/nik", tags=["integrations"])

Admin = Annotated[AuthContext, Depends(require(permissions.INTEGRATIONS_MANAGE))]

# What the service user needs to do what playbooks ask. More than this is told as a warning.
NEEDED = permissions.PLAYBOOK_PERMISSIONS | {permissions.API_KEYS_USE}
_KEY = re.compile(r"[\x21-\x7e]{8,500}")


def _unprocessable(code: str, message: str) -> HTTPException:
    return api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, code, message)


def _origin(url: str) -> str:
    try:
        return client.origin_of(url)
    except ValueError as exc:
        raise _unprocessable("invalid_url", str(exc)) from None


def _failed(exc: ClientError) -> HTTPException:
    """Codes only: neither the address nor the text of an error."""
    return api_error(status.HTTP_502_BAD_GATEWAY, exc.code, "Nik could not be used")


async def _loaded(db: AsyncSession, *, lock: bool = False) -> Integration:
    row = await nik.load(db, lock=lock)
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "integration_not_found", "Nik is not configured")
    return row


# --- settings --------------------------------------------------------------------------


class ServiceUserOut(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    active: bool
    # What it lacks for some of what playbooks can ask, and what it has beyond that: a warning.
    # The runs of playbooks never use the latter; whoever signs in as this user does.
    missing_permissions: list[str]
    extra_permissions: list[str]


class CatalogueStateOut(BaseModel):
    api_version: str
    fetched_at: datetime
    operations: int
    unavailable: int
    # Of the document, left out by a rule: they are never tools.
    excluded: int
    # Why the last refresh failed; the catalogue is the one before it.
    refresh_error: str | None


class CheckOut(BaseModel):
    name: Literal["tls", "health", "account", "openapi", "public_url"]
    ok: bool
    # A code when it failed; with ``ok``, a warning about something to set.
    error: str | None = None


class NikAccountOut(BaseModel):
    username: str
    display_name: str
    roles: list[str]


class TestOut(BaseModel):
    ok: bool
    checks: list[CheckOut]
    # Behind the key of the integration.
    account: NikAccountOut | None
    api_version: str | None
    operations: int | None
    at: datetime


class IntegrationOut(BaseModel):
    kind: Literal["nik"] = "nik"
    enabled: bool
    base_url: str
    has_api_key: bool
    tlp: Literal["clear", "green", "amber", "amber_strict", "red"]
    tls_trust: Literal["system", "pinned"]
    certificate_fingerprint: str | None
    service_user: ServiceUserOut | None
    default_provider: str | None
    default_model: str | None
    add_assignee: bool
    add_followers: bool
    # Playbooks may ask for runs that go on by themselves.
    allow_autonomy: bool
    # Null: the API description was never read, so there are no tools.
    catalogue: CatalogueStateOut | None
    last_test: TestOut | None
    updated_at: datetime


async def _service_user(db: AsyncSession, user_id: uuid.UUID | None) -> ServiceUserOut | None:
    if user_id is None:
        return None
    row = (
        await db.execute(
            select(User, Role.permissions)
            .join(Role, Role.id == User.role_id)
            .where(User.id == user_id)
        )
    ).one_or_none()
    return None if row is None else _as_service_user(row[0], row[1])


def _as_service_user(user: User, granted: list[str]) -> ServiceUserOut:
    held = permissions.effective(granted)
    return ServiceUserOut(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        active=user.is_active and user.deleted_at is None,
        missing_permissions=sorted(NEEDED - held),
        extra_permissions=sorted(held - NEEDED),
    )


async def _catalogue(db: AsyncSession, integration_id: uuid.UUID) -> Catalogue | None:
    found = await nik.catalogue_of(db, integration_id)
    return None if found is None else found[1]


async def _out(db: AsyncSession, row: Integration) -> IntegrationOut:
    state = await nik.snapshot(db, row.id)
    found = await _catalogue(db, row.id)
    return IntegrationOut(
        enabled=row.enabled,
        base_url=row.base_url,
        has_api_key=row.api_key_encrypted is not None,
        tlp=row.tlp,  # type: ignore[arg-type]  # database checked
        tls_trust=row.tls_trust,  # type: ignore[arg-type]  # database checked
        certificate_fingerprint=row.certificate_fingerprint,
        service_user=await _service_user(db, row.service_user_id),
        default_provider=row.default_provider,
        default_model=row.default_model,
        add_assignee=row.add_assignee,
        add_followers=row.add_followers,
        allow_autonomy=row.allow_autonomy,
        catalogue=(
            None
            if state is None or found is None
            else CatalogueStateOut(
                api_version=state.api_version,
                fetched_at=state.fetched_at,
                operations=len(found.operations),
                unavailable=sum(o.parameters is None for o in found.operations),
                excluded=found.excluded,
                refresh_error=state.refresh_error,
            )
        ),
        last_test=None if row.last_check is None else TestOut.model_validate(row.last_check),
        updated_at=row.updated_at,
    )


@router.get("")
async def get_integration(ctx: Admin, db: DbSession) -> IntegrationOut | None:
    """Null when Nik was never set up."""
    row = await nik.load(db)
    return None if row is None else await _out(db, row)


Fingerprint = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^[0-9A-Fa-f]{2}(?::?[0-9A-Fa-f]{2}){31}$"),
]


class IntegrationPatch(StrictModel):
    """What is not given stays as it is. The first one creates the integration and needs
    ``base_url``."""

    enabled: bool | None = None
    base_url: Annotated[str, Field(min_length=1, max_length=300)] | None = None
    # Null removes it.
    api_key: SecretStr | None = None
    tlp: Tlp | None = None
    # ``pinned`` with the fingerprint a probe showed; ``system`` drops it.
    tls_trust: TlsTrust | None = None
    certificate_fingerprint: Fingerprint | None = None
    service_user_id: uuid.UUID | None = None
    # Both or neither. Null: every playbook names its own.
    default_provider: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    default_model: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    add_assignee: bool | None = None
    add_followers: bool | None = None
    allow_autonomy: bool | None = None

    @model_validator(mode="after")
    def _together(self) -> Self:
        given = self.model_fields_set
        for name in (
            *("enabled", "base_url", "tlp", "tls_trust"),
            *("add_assignee", "add_followers", "allow_autonomy"),
        ):
            if name in given and getattr(self, name) is None:
                raise ValueError(f"null is not accepted for {name}")
        if (self.tls_trust is TlsTrust.PINNED) != (self.certificate_fingerprint is not None):
            raise ValueError("tls_trust pinned goes with certificate_fingerprint")
        if (("default_provider" in given) != ("default_model" in given)) or (
            (self.default_provider is None) != (self.default_model is None)
        ):
            raise ValueError("default_provider and default_model go together")
        return self


def _state(row: Integration) -> dict[str, Any]:
    """For the audit log. Of the key, only whether there is one."""
    return {
        "enabled": row.enabled,
        "base_url": row.base_url,
        "has_key": row.api_key_encrypted is not None,
        "tlp": row.tlp,
        "tls_trust": row.tls_trust,
        "certificate_fingerprint": row.certificate_fingerprint,
        "service_user_id": None if row.service_user_id is None else str(row.service_user_id),
        "default_provider": row.default_provider,
        "default_model": row.default_model,
        "add_assignee": row.add_assignee,
        "add_followers": row.add_followers,
        "allow_autonomy": row.allow_autonomy,
    }


async def _forget_instance(db: AsyncSession, row: Integration) -> None:
    """Nothing chosen for one instance holds for another: neither its operations nor which of
    them were switched on."""
    await db.execute(
        delete(IntegrationSnapshot).where(IntegrationSnapshot.integration_id == row.id)
    )
    await nik.drop_settings(db)


async def _leave_sessions(db: AsyncSession, row: Integration) -> None:
    """The sessions and runs so far are about incidents of the instance before, and the ids mean
    something else on another: they belong to no integration, as when it is deleted. Their
    incident is never looked up again (``nik.tlp_of_session``: the strictest TLP)."""
    for table in (IntegrationSession, IntegrationRun):
        await db.execute(
            update(table).where(table.integration_id == row.id).values(integration_id=None)
        )


@router.patch("")
async def update_integration(body: IntegrationPatch, ctx: Admin, db: DbSession) -> IntegrationOut:
    given = body.model_fields_set
    if body.default_provider is not None and body.default_model is not None:
        await validate_selection(db, body.default_provider, body.default_model)
    await hold_account(db, ctx)
    # One at a time, the first one included.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext("magi-integration-nik"))))
    row = await nik.load(db, lock=True)
    origin = None if body.base_url is None else _origin(body.base_url)
    created = row is None
    running: list[uuid.UUID] = []
    if row is None:
        if origin is None:
            raise _unprocessable("url_required", "Give the address of Nik first")
        row = Integration(
            id=uuid.uuid4(),
            kind=NIK,
            base_url=origin,
            enabled=False,
            tlp=Tlp.AMBER.value,
            tls_trust=TlsTrust.SYSTEM.value,
            add_assignee=True,
            add_followers=True,
            allow_autonomy=True,
        )
        db.add(row)
        before: dict[str, Any] = {}
    else:
        before = _state(row)
        if origin is not None and origin != row.base_url:
            if row.api_key_encrypted is not None and "api_key" not in given:
                raise _unprocessable("api_key_required", "Another address needs the API key again")
            row.base_url = origin
            row.tls_trust, row.certificate_fingerprint = TlsTrust.SYSTEM.value, None
            row.last_check = row.last_check_at = None
            running = await _running(db, row)
            await _forget_instance(db, row)
            await _leave_sessions(db, row)
    key_changed = "api_key" in given
    if key_changed:
        key = None if body.api_key is None else body.api_key.get_secret_value().strip()
        if key is not None and _KEY.fullmatch(key) is None:
            raise _unprocessable("invalid_api_key", "This cannot be an API key of Nik")
        row.api_key_encrypted = None if key is None else nik.encrypt_key(row.id, key)
    if body.tls_trust is not None:
        row.tls_trust = body.tls_trust.value
        pin = body.certificate_fingerprint
        row.certificate_fingerprint = None if pin is None else pin.replace(":", "").lower()
    if body.tlp is not None:
        row.tlp = body.tlp.value
    if "service_user_id" in given:
        if body.service_user_id is not None:
            await _check_service_user(db, body.service_user_id)
        row.service_user_id = body.service_user_id
    if "default_provider" in given:
        row.default_provider, row.default_model = body.default_provider, body.default_model
    if body.add_assignee is not None:
        row.add_assignee = body.add_assignee
    if body.add_followers is not None:
        row.add_followers = body.add_followers
    if body.allow_autonomy is not None:
        row.allow_autonomy = body.allow_autonomy
    if body.enabled is not None:
        row.enabled = body.enabled
    if row.enabled and row.api_key_encrypted is None:
        raise _unprocessable("api_key_required", "Nik needs an API key to be switched on")
    after = _state(row)
    if created or key_changed or after != before:
        row.updated_at, row.updated_by = ctx.now, ctx.user.id
        audit.record(
            db,
            ctx.user,
            AuditAction.INTEGRATION_CREATED if created else AuditAction.INTEGRATION_UPDATED,
            AuditTarget.INTEGRATION,
            NIK,
            {"before": before, "after": after, "key_changed": key_changed},
            at=ctx.now,
        )
    # Off, or of somebody else: what playbooks asked for with the rights of before ends.
    ended = [n for n in ("enabled", "service_user_id") if before.get(n) and before[n] != after[n]]
    if ended:
        running += await _running(db, row)
    await db.commit()
    await _stop(running)
    return await _out(db, await _loaded(db))


async def _running(db: AsyncSession, row: Integration) -> list[uuid.UUID]:
    """The answers playbooks asked for that are being written."""
    found = await db.execute(
        select(Message.id)
        .join(IntegrationRun, IntegrationRun.message_id == Message.id)
        .where(
            IntegrationRun.integration_id == row.id,
            Message.status == MessageStatus.STREAMING.value,
        )
    )
    return list(found.scalars())


async def _stop(answer_ids: list[uuid.UUID]) -> None:
    """After the commit. One that is missed here ends by itself before its next step
    (``api_keys.acting_permissions``)."""
    for answer_id in answer_ids:
        await live.stop_answer(answer_id)


async def _check_service_user(db: AsyncSession, user_id: uuid.UUID) -> None:
    found = (
        await db.execute(
            select(User.id)
            .where(User.id == user_id, User.is_active.is_(True), User.deleted_at.is_(None))
            .with_for_update(read=True)
        )
    ).scalar_one_or_none()
    if found is None:
        raise _unprocessable("user_not_found", "The service user must be an active MAGI user")


@router.get("/service-user-candidates")
async def list_candidates(
    ctx: Admin,
    db: DbSession,
    q: Annotated[str | None, Query(max_length=150), AfterValidator(no_nul)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[ServiceUserOut]:
    """Who can be the service user: every active user, with what it lacks. Nik is not asked."""
    conditions = [User.deleted_at.is_(None), User.is_active.is_(True), *_named(q)]
    total = (
        await db.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    rows = await db.execute(
        select(User, Role.permissions)
        .join(Role, Role.id == User.role_id)
        .where(*conditions)
        .order_by(User.username)
        .limit(limit)
        .offset(offset)
    )
    return Page(
        items=[_as_service_user(user, granted) for user, granted in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def _named(q: str | None) -> list[ColumnElement[bool]]:
    if not q or not q.strip():
        return []
    text = q.strip()
    return [
        or_(
            User.username.icontains(text, autoescape=True),
            User.display_name.icontains(text, autoescape=True),
        )
    ]


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_integration(ctx: Admin, db: DbSession) -> Response:
    """Forget Nik: key, operations, accounts. The sessions its playbooks started stay, with the
    incident they are about."""
    await hold_account(db, ctx)
    row = await _loaded(db, lock=True)
    before = _state(row)
    running = await _running(db, row)
    await _forget_instance(db, row)
    await db.delete(row)
    audit.record(
        db,
        ctx.user,
        AuditAction.INTEGRATION_DELETED,
        AuditTarget.INTEGRATION,
        NIK,
        {"before": before},
        at=ctx.now,
    )
    await db.commit()
    await _stop(running)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- trust and test --------------------------------------------------------------------


class ProbeBody(StrictModel):
    # None: the address that is set.
    base_url: Annotated[str, Field(min_length=1, max_length=300)] | None = None


class CertificateOut(BaseModel):
    base_url: str
    # SHA-256, in hexadecimal: what to accept with ``tls_trust: pinned``.
    fingerprint: str
    subject: str
    issuer: str
    names: list[str]
    not_before: datetime
    not_after: datetime
    # The certificate authorities of the system vouch for it: there is nothing to accept.
    trusted: bool


@router.post("/probe")
async def probe(body: ProbeBody, ctx: Admin, db: DbSession) -> CertificateOut:
    """The certificate the address shows, for a person to compare and accept. Nothing is sent to
    it, and nothing is accepted by looking."""
    origin = (await _loaded(db)).base_url if body.base_url is None else _origin(body.base_url)
    await db.commit()
    found: Certificate | None = None
    failure: ClientError | None = None
    try:
        found = await client.probe(origin)
    except ClientError as exc:
        failure = exc
    await hold_account(db, ctx)
    audit.record(
        db,
        ctx.user,
        AuditAction.INTEGRATION_PROBED,
        AuditTarget.INTEGRATION,
        NIK,
        {
            "base_url": origin,
            "fingerprint": None if found is None else found.fingerprint,
            "error": None if failure is None else failure.code,
        },
        at=ctx.now,
    )
    await db.commit()
    if found is None:
        raise _failed(failure or ClientError("unreachable"))
    return CertificateOut(
        base_url=origin,
        fingerprint=found.fingerprint,
        subject=found.subject,
        issuer=found.issuer,
        names=list(found.names),
        not_before=found.not_before,
        not_after=found.not_after,
        trusted=found.trusted,
    )


# Codes that mean there was no trusted connection at all: the other checks would only repeat it.
_NO_CONNECTION = frozenset(
    {
        *("no_key", "key_unreadable", "tls_untrusted", "tls_failed", "tls_pin_mismatch"),
        *("unreachable", "timeout"),
    }
)


@router.post("/test")
async def test_connection(ctx: Admin, db: DbSession) -> TestOut:
    """Whether MAGI reaches Nik, trusts it, and is known to it. The outcome is stored."""
    row = await _loaded(db)
    integration_id, origin = row.id, row.base_url
    checks: list[CheckOut] = []
    account: nik.Account | None = None
    version: str | None = None
    operations: int | None = None
    try:
        to = nik.connection(row)
        await db.commit()
        try:
            await nik.health(to)
        except ClientError as exc:
            if exc.code in _NO_CONNECTION:
                raise
            checks += [CheckOut(name="tls", ok=True), _bad("health", exc)]
        else:
            checks += [CheckOut(name="tls", ok=True), CheckOut(name="health", ok=True)]
        try:
            account = await nik.account_behind(to)
            checks.append(CheckOut(name="account", ok=True))
        except ClientError as exc:
            checks.append(_bad("account", exc))
        try:
            _, found = await nik.build(await nik.fetch_document(to))
            version, operations = found.version, len(found.operations)
            checks.append(CheckOut(name="openapi", ok=True))
        except ClientError as exc:
            checks.append(_bad("openapi", exc))
    except ClientError as exc:
        checks = [_bad("tls", exc)]
    if not get_settings().public_url:
        # Not a failure: all works, but playbooks get no link to their sessions.
        checks.append(CheckOut(name="public_url", ok=True, error="public_url_not_set"))
    outcome = TestOut(
        ok=all(c.ok for c in checks),
        checks=checks,
        account=(
            None
            if account is None
            else NikAccountOut(
                username=account.username,
                display_name=account.display_name,
                roles=list(account.roles),
            )
        ),
        api_version=version,
        operations=operations,
        at=ctx.now,
    )
    await hold_account(db, ctx)
    current = await nik.load(db, lock=True)
    if current is not None and current.id == integration_id and current.base_url == origin:
        current.last_check = outcome.model_dump(mode="json")
        current.last_check_at = ctx.now
    audit.record(
        db,
        ctx.user,
        AuditAction.INTEGRATION_TESTED,
        AuditTarget.INTEGRATION,
        NIK,
        {"ok": outcome.ok, "failed": {c.name: c.error for c in checks if not c.ok}},
        at=ctx.now,
    )
    await db.commit()
    return outcome


def _bad(name: Literal["tls", "health", "account", "openapi"], exc: ClientError) -> CheckOut:
    return CheckOut(name=name, ok=False, error=exc.code)


# --- operations ------------------------------------------------------------------------


class NamesOut(BaseModel):
    count: int
    # The first 50.
    names: list[str]


class RenameOut(BaseModel):
    before: str = Field(alias="from")
    after: str = Field(alias="to")


class RenamesOut(BaseModel):
    count: int
    # The first 50.
    names: list[RenameOut]


class RefreshOut(BaseModel):
    operations: int
    added: NamesOut
    removed: NamesOut
    # Those with another definition: approvals and safe marks given before do not hold.
    changed: NamesOut
    # Those that were on and are not known to be what was approved (changed, or switched on by a
    # version of MAGI that did not compare all of it): off until somebody switches them on again.
    needs_review: NamesOut
    # Another name, the same method and path: the settings followed. Not in added nor removed.
    renamed: RenamesOut


@router.post("/refresh")
async def refresh(ctx: Admin, db: DbSession) -> RefreshOut:
    """Read the API description of Nik again. A failure keeps the one there was."""
    row = await _loaded(db)
    try:
        done = await nik.refresh(db, row, ctx.now, ctx.user, lambda: hold_account(db, ctx))
    except ClientError as exc:
        raise _failed(exc) from None
    return RefreshOut.model_validate(done.details)


class OperationOut(BaseModel):
    # Of the tool; the marks ``safe``, ``force_write`` and ``destructive`` are set at
    # ``PATCH /tools/{name}``.
    name: str
    method: str
    path: str
    title: str
    description: str
    tags: list[str]
    # As it is used, with what an administrator made stricter.
    kind: Literal["read", "write"]
    destructive: bool
    # As Nik says it.
    declared_kind: Literal["read", "write"]
    declared_destructive: bool
    # The model always sees it when it is on; the others it has to look for.
    pinned: bool
    available: bool
    # Why its arguments cannot be offered.
    unavailable_reason: str | None
    # What of its arguments MAGI does not check, and only Nik does (``pattern``, ``recursion``...).
    loosened: list[str]
    # What Nik says its key needs for it (one of these). Nothing is decided by it.
    nik_permission: list[str]
    enabled: bool
    force_write: bool
    safe: bool
    safe_outdated: bool
    # It was on and a refresh found another definition: switching it on accepts that.
    needs_review: bool
    # Of all that Nik publishes of it: given back to switch it on or make it less strict, so that
    # what is allowed is what was shown. Null: it cannot be made, and the operation is unavailable.
    definition: str | None


class TagOut(BaseModel):
    tag: str
    operations: int
    enabled: int


class OperationsOut(Page[OperationOut]):
    # Of the whole catalogue, whatever the filters.
    tags: list[TagOut]
    enabled: int
    available: int
    needs_review: int
    # Left out by a rule of MAGI: they cannot be switched on.
    excluded: int
    # Of the definitions of all the operations: given back to switch many on
    # (``operations/bulk``). Null: there are none yet.
    definition: str | None


async def _tools(db: AsyncSession) -> dict[str, Tool]:
    """The operations that are tools, as every source is taken in."""
    listed = await registry.collect(db, None)
    return {n: t for n, t in listed.items() if t.source == NIK and not t.catalogue}


def _operation_out(
    operation: Operation, tool: Tool | None, setting: ToolSetting | None
) -> OperationOut:
    shown = None if tool is None else run_state.as_set(tool, setting)
    safe = shown is not None and run_state.is_safe(shown, setting)
    return OperationOut(
        name=operation.name,
        method=operation.method,
        path=operation.template,
        title=operation.title,
        description=operation.description,
        tags=list(operation.tags),
        kind=(shown or operation).kind.value,  # type: ignore[arg-type]  # never interaction
        destructive=(shown or operation).destructive,
        declared_kind=operation.kind.value,  # type: ignore[arg-type]  # never interaction
        declared_destructive=operation.destructive,
        pinned=operation.pinned,
        available=tool is not None,
        unavailable_reason=(
            None if tool is not None else operation.unavailable or "refused by the rules on tools"
        ),
        loosened=list(operation.loosened),
        nik_permission=list(operation.nik_permission),
        enabled=shown is not None and setting is not None and setting.enabled,
        force_write=setting is not None and setting.force_write,
        safe=safe,
        safe_outdated=setting is not None and setting.safe_fingerprint is not None and not safe,
        needs_review=setting is not None and setting.needs_review,
        definition=operation.definition,
    )


@router.get("/operations")
async def list_operations(
    ctx: Admin,
    db: DbSession,
    tag: Annotated[str | None, Query(max_length=60), AfterValidator(no_nul)] = None,
    kind: Literal["read", "write"] | None = None,
    enabled: bool | None = None,
    available: bool | None = None,
    needs_review: bool | None = None,
    q: Annotated[str | None, Query(max_length=200), AfterValidator(no_nul)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OperationsOut:
    row = await _loaded(db)
    found = await _catalogue(db, row.id)
    everything: list[OperationOut] = []
    if found is not None:
        tools = await _tools(db)
        settings = await run_state.tool_settings(db)
        everything = [
            _operation_out(o, tools.get(o.name), settings.get(o.name)) for o in found.operations
        ]
        # One tag after the other, those without a tag last.
        everything.sort(key=lambda o: (not o.tags, o.tags[:1], o.name))
    words = (q or "").lower().split()

    def wanted(o: OperationOut) -> bool:
        text = f"{o.name} {o.method} {o.path} {o.title} {o.description}".lower()
        return (
            (tag is None or tag in o.tags)
            and (kind is None or o.kind == kind)
            and (enabled is None or o.enabled == enabled)
            and (available is None or o.available == available)
            and (needs_review is None or o.needs_review == needs_review)
            and all(w in text for w in words)
        )

    shown = [o for o in everything if wanted(o)]
    tags = sorted({t for o in everything for t in o.tags})
    return OperationsOut(
        items=shown[offset : offset + limit],
        total=len(shown),
        limit=limit,
        offset=offset,
        tags=[
            TagOut(
                tag=t,
                operations=sum(t in o.tags for o in everything),
                enabled=sum(t in o.tags and o.enabled for o in everything),
            )
            for t in tags
        ],
        enabled=sum(o.enabled for o in everything),
        available=sum(o.available for o in everything),
        needs_review=sum(o.needs_review for o in everything),
        excluded=0 if found is None else found.excluded,
        definition=None if found is None else found.definition,
    )


Definition = Annotated[str, Field(max_length=64)]


class EnabledBody(StrictModel):
    enabled: bool
    # To switch it on: the ``definition`` that was shown.
    definition: Definition | None = None


@router.patch("/operations/{name}")
async def switch_operation(name: str, body: EnabledBody, ctx: Admin, db: DbSession) -> OperationOut:
    await hold_account(db, ctx)
    # Not while a refresh replaces the operations: what is switched on is what was shown.
    row = await _loaded(db, lock=True)
    found = await _catalogue(db, row.id)
    operation = None if found is None else found.by_name.get(name)
    if found is None or operation is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "operation_not_found", "Operation not found")
    tool = (await _tools(db)).get(name)
    if tool is None:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "operation_unavailable",
            "MAGI cannot check the arguments of this operation",
        )
    if body.enabled:
        runs.as_shown(body.definition, operation.definition)
    setting = await runs.change_tool(db, ctx, tool, runs.ToolPatch(enabled=body.enabled))
    if body.enabled and setting is not None:
        setting.definition = operation.definition
    await db.commit()
    return _operation_out(operation, tool, setting)


class BulkBody(StrictModel):
    enabled: bool
    # Many are switched on only among those that read: ``{"enabled": true, "kind": "read"}``. A
    # tag narrows. What writes is switched on one by one.
    tag: Annotated[str, Field(min_length=1, max_length=60), AfterValidator(no_nul)] | None = None
    kind: Literal["read", "write"] | None = None
    # To switch on: the ``definition`` of the list that was shown. If any operation changed since,
    # nothing is switched on.
    definition: Definition | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if self.enabled and self.kind != "read":
            raise ValueError("only read operations are switched on together: give kind read")
        return self


class BulkOut(BaseModel):
    # Operations of the tag and kind that are now as asked.
    matched: int
    changed: int
    # Left off, of those matched: each has to be looked at and switched on by itself.
    needs_review: int = 0


@router.post("/operations/bulk")
async def switch_operations(body: BulkBody, ctx: Admin, db: DbSession) -> BulkOut:
    """Switch a whole group on or off; off, without a tag or a kind, is everything."""
    await hold_account(db, ctx)
    row = await _loaded(db, lock=True)
    found = await _catalogue(db, row.id)
    if body.enabled:
        runs.as_shown(body.definition, None if found is None else found.definition)
    if found is None:
        return BulkOut(matched=0, changed=0)
    tools = await _tools(db)
    settings = await run_state.tool_settings(db)
    matched = changed = skipped = 0
    for name in sorted(tools):
        tool, setting = tools[name], settings.get(name)
        kind = run_state.as_set(tool, setting).kind.value
        if body.tag is not None and body.tag not in found.by_name[name].tags:
            continue
        if body.kind is not None and kind != body.kind:
            continue
        matched += 1
        if body.enabled and setting is not None and setting.needs_review:
            skipped += 1
            continue
        if run_state.is_enabled(tool, setting) != body.enabled:
            saved = await runs.change_tool(db, ctx, tool, runs.ToolPatch(enabled=body.enabled))
            if body.enabled and saved is not None:
                saved.definition = found.by_name[name].definition
            changed += 1
    await db.commit()
    return BulkOut(matched=matched, changed=changed, needs_review=skipped)


# --- accounts --------------------------------------------------------------------------


class AccountOut(BaseModel):
    user_id: uuid.UUID
    username: str
    display_name: str
    active: bool
    # In Nik.
    external_username: str
    # Set by hand; else the account of Nik that states this username of MAGI, or has the same.
    mapped: bool
    state: AccountState
    is_service_user: bool


async def _states(
    db: AsyncSession, row: Integration, people: list[nik.Person]
) -> dict[nik.Person, nik.Match]:
    """Never fails: what cannot be told is ``unknown``."""
    try:
        to = nik.connection(row)
    except ClientError:
        return {}
    found = await _catalogue(db, row.id)
    await db.commit()
    return await nik.account_states(to, found, people)


@router.get("/accounts")
async def list_accounts(
    ctx: Admin,
    db: DbSession,
    q: Annotated[str | None, Query(max_length=150), AfterValidator(no_nul)] = None,
    user_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[AccountOut]:
    """The people of MAGI, their name in Nik, and whether it exists there: asked now, for those
    of the page only. ``user_id`` checks one again."""
    row = await _loaded(db)
    service_user_id = row.service_user_id
    conditions = [User.deleted_at.is_(None), *_named(q)]
    if user_id is not None:
        conditions.append(User.id == user_id)
    total = (
        await db.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(
                User.id,
                User.username,
                User.display_name,
                User.is_active,
                IntegrationAccount.external_username,
            )
            .outerjoin(
                IntegrationAccount,
                (IntegrationAccount.user_id == User.id)
                & (IntegrationAccount.integration_id == row.id),
            )
            .where(*conditions)
            .order_by(User.username)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    people = [nik.Person(r[4] or r[1], r[4] is not None) for r in rows]
    found = await _states(db, row, people)
    matches = [found.get(p) or nik.Match("unknown", p.name) for p in people]
    return Page(
        items=[
            AccountOut(
                user_id=person,
                username=username,
                display_name=display_name,
                active=active,
                external_username=match.username,
                mapped=external is not None,
                state=match.state,
                is_service_user=person == service_user_id,
            )
            for (person, username, display_name, active, external), match in zip(
                rows, matches, strict=True
            )
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


class AccountBody(StrictModel):
    # Null: back to the username of MAGI.
    external_username: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=150),
            AfterValidator(no_nul),
        ]
        | None
    )


@router.put("/accounts/{user_id}")
async def set_account(
    user_id: uuid.UUID, body: AccountBody, ctx: Admin, db: DbSession
) -> AccountOut:
    await hold_account(db, ctx)
    row = await _loaded(db, lock=True)
    user = (
        await db.execute(
            select(User)
            .where(User.id == user_id, User.deleted_at.is_(None))
            .with_for_update(read=True)
        )
    ).scalar_one_or_none()
    if user is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "user_not_found", "User not found")
    stored = await db.get(IntegrationAccount, (row.id, user_id))
    before = None if stored is None else stored.external_username
    wanted = body.external_username
    if wanted != before:
        if wanted is None:
            await db.delete(stored)
        elif stored is None:
            db.add(
                IntegrationAccount(
                    integration_id=row.id,
                    user_id=user_id,
                    external_username=wanted,
                    updated_at=ctx.now,
                )
            )
        else:
            stored.external_username, stored.updated_at = wanted, ctx.now
        audit.record(
            db,
            ctx.user,
            AuditAction.INTEGRATION_ACCOUNT_SET,
            AuditTarget.USER,
            user_id,
            {"integration": NIK, "before": before, "after": wanted},
            at=ctx.now,
        )
    name, is_service = wanted or user.username, row.service_user_id == user_id
    shown = (user.username, user.display_name, user.is_active)
    await db.commit()
    asked = nik.Person(name, wanted is not None)
    match = (await _states(db, await _loaded(db), [asked])).get(asked) or nik.Match("unknown", name)
    return AccountOut(
        user_id=user_id,
        username=shown[0],
        display_name=shown[1],
        active=shown[2],
        external_username=match.username,
        mapped=wanted is not None,
        state=match.state,
        is_service_user=is_service,
    )
