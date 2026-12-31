"""Nik as a source of tools, and what administrators set about it.

The tools are made from the stored API description (``openapi``) and are called with the key of
the integration: Nik has no access control for single incidents, so the gate is the permissions
of MAGI. ``integrations.nik.use`` is needed for every tool, and to see what one was asked and
answered; ``integrations.nik.write`` as well for those that change something, each call of which
is confirmed by the rules of ``orchestrator.tool_runner``.

What comes back has the TLP of the integration, or the strictest one the answer states. An answer
about one incident that states none takes the one of the incident, asked for on the spot.
"""

import asyncio
import logging
import math
import re
import time
import uuid
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Final, Literal

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, SecretStr
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from magi.balthasar.models import ProviderRow
from magi.casper import audit, instance_settings, permissions, security
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.models import User
from magi.casper.security import SecretDecryptionError
from magi.db import get_sessionmaker
from magi.integrations import client, openapi, results, views
from magi.integrations.client import Answer, BadArgument, ClientError, Connection
from magi.integrations.models import NIK, Integration, IntegrationSession, IntegrationSnapshot
from magi.integrations.openapi import Catalogue, Operation
from magi.orchestrator import runs
from magi.orchestrator.calls import clean_text
from magi.orchestrator.models import (
    CallStatus,
    SessionToolApproval,
    ToolCallRecord,
    ToolKind,
    ToolSetting,
)
from magi.orchestrator.tools import (
    EffectUnknown,
    Tool,
    ToolContext,
    ToolFailed,
    ToolOutput,
    ToolRegistry,
    ToolScope,
    catalogue,
)

log = logging.getLogger(__name__)

_HKDF_INFO_PREFIX = b"magi/integration-api-key/v1/"
REFRESH_AFTER = timedelta(hours=24)
RETRY_AFTER = timedelta(hours=1)
ADMIN_SECONDS: Final = 20.0
DOCUMENT_SECONDS: Final = 60.0
MAX_ERROR_CHARS = 2000
# 4xx answers that do not say that nothing was done.
_UNSURE = frozenset({408, 425, 499})
_OF_INCIDENT = re.compile(r"(/api/incidents/(?:by-number/)?\{[^/{}]+\})/.+")
_INCIDENT = frozenset({"/api/incidents/{}", "/api/incidents/by-number/{}"})

AccountState = Literal["exists", "missing", "disabled", "unknown"]


# --- the integration -------------------------------------------------------------------


def encrypt_key(integration_id: uuid.UUID, api_key: str) -> str:
    """Ciphertext for ``integrations.api_key_encrypted``, bound to the row."""
    fernet = security.fernet_for(_HKDF_INFO_PREFIX + str(integration_id).encode())
    return fernet.encrypt(api_key.encode()).decode("ascii")


def decrypt_key(integration_id: uuid.UUID, stored: str) -> str:
    fernet = security.fernet_for(_HKDF_INFO_PREFIX + str(integration_id).encode())
    try:
        return fernet.decrypt(stored.encode("ascii")).decode()
    except InvalidToken as exc:
        raise SecretDecryptionError("Stored integration key cannot be decrypted") from exc


async def load(db: AsyncSession, *, lock: bool = False) -> Integration | None:
    stmt = select(Integration).where(Integration.kind == NIK)
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()


def connection(row: Integration) -> Connection:
    """How to reach the instance. ``ClientError`` without a key that can be read."""
    if row.api_key_encrypted is None:
        raise ClientError("no_key")
    try:
        key = SecretStr(decrypt_key(row.id, row.api_key_encrypted))
    except SecretDecryptionError:
        raise ClientError("key_unreadable") from None
    return Connection(row.base_url, key, row.certificate_fingerprint)


# --- the catalogue ---------------------------------------------------------------------

_built: OrderedDict[str, Catalogue] = OrderedDict()
_MAX_BUILT = 4


def _keep(digest: str, found: Catalogue) -> Catalogue:
    _built[digest] = found
    _built.move_to_end(digest)
    while len(_built) > _MAX_BUILT:
        _built.popitem(last=False)
    return found


async def snapshot(db: AsyncSession, integration_id: uuid.UUID) -> IntegrationSnapshot | None:
    """The state of the stored description, without the description."""
    return (
        await db.execute(
            select(IntegrationSnapshot)
            .where(IntegrationSnapshot.integration_id == integration_id)
            .options(
                load_only(
                    IntegrationSnapshot.digest,
                    IntegrationSnapshot.api_version,
                    IntegrationSnapshot.fetched_at,
                    IntegrationSnapshot.refresh_error,
                    IntegrationSnapshot.attempted_at,
                )
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def catalogue_of(db: AsyncSession, integration_id: uuid.UUID) -> tuple[str, Catalogue] | None:
    """(digest, the operations) of the stored description; built once for each."""
    digest = (
        await db.execute(
            select(IntegrationSnapshot.digest).where(
                IntegrationSnapshot.integration_id == integration_id
            )
        )
    ).scalar_one_or_none()
    if digest is None:
        return None
    if (known := _built.get(digest)) is not None:
        return digest, known
    row = (
        await db.execute(
            select(IntegrationSnapshot.digest, IntegrationSnapshot.document).where(
                IntegrationSnapshot.integration_id == integration_id
            )
        )
    ).one_or_none()
    if row is None:  # pragma: no cover - deleted meanwhile
        return None
    # What an earlier version stored may have numbers in another form.
    return row[0], _keep(row[0], await asyncio.to_thread(lambda: openapi.build(_storable(row[1]))))


def _storable(value: Any) -> Any:
    """As the database gives it back, so that a hash of it is the same before and after. NUL and
    lone surrogates cannot be stored; a whole number is written in full there, whatever its form
    (``1e16``, ``1.0``, ``-0.0``). ``ValueError``: a number that is none, or too large."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Not a number JSON has")
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "ignore").decode()
    if isinstance(value, dict):
        return {_storable(k): _storable(v) for k, v in value.items()}
    return [_storable(v) for v in value] if isinstance(value, list) else value


async def fetch_document(to: Connection) -> dict[str, Any]:
    """The API description of the instance. ``ClientError`` when there is none MAGI can use."""
    answer = await client.request(
        to,
        "GET",
        "/api/openapi.json",
        seconds=DOCUMENT_SECONDS,
        max_bytes=openapi.MAX_DOCUMENT_BYTES,
    )
    if not answer.ok:
        raise ClientError(f"http_{answer.status}")
    if answer.truncated:
        raise ClientError("document_too_large")
    if answer.lost:
        raise ClientError("connection_lost")
    _, document = results.parse(answer.text)
    if not isinstance(document, dict):
        raise ClientError("not_openapi")
    try:
        return dict(_storable(document))
    except (RecursionError, ValueError):
        raise ClientError("not_openapi") from None


async def build(document: Mapping[str, Any]) -> tuple[str, Catalogue]:
    """``ClientError`` when the document is not one MAGI can work with."""
    try:
        return openapi.digest(document), await asyncio.to_thread(openapi.build, document)
    except openapi.BadDocument as exc:
        raise ClientError(exc.code) from None
    except (RecursionError, ValueError):
        raise ClientError("not_openapi") from None


@dataclass(frozen=True, slots=True)
class Carried:
    """What followed one renamed operation."""

    before: str
    after: str
    setting: bool
    approvals: int
    # Calls not started yet.
    calls: int

    @property
    def details(self) -> dict[str, object]:
        return {
            "from": self.before,
            "to": self.after,
            "setting": self.setting,
            "approvals": self.approvals,
            "calls": self.calls,
        }


# ``changed``: Nik defines it otherwise. ``not_compared``: it was switched on by a version of MAGI
# that did not keep the whole definition, and something of it was left out.
ReviewReason = Literal["changed", "not_compared"]


@dataclass(frozen=True, slots=True)
class Refreshed:
    operations: int
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    # Those that were on and are not known to be what was approved, by name, and why: they are
    # off until somebody looks at them.
    reviewed: tuple[tuple[str, ReviewReason], ...] = ()
    # (before, now): the same method and path under another name. Not in added nor removed.
    renamed: tuple[tuple[str, str], ...] = ()
    # Of the renames, those that took something along. For the audit log only, every one.
    carried: tuple[Carried, ...] = ()

    @property
    def needs_review(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.reviewed)

    @property
    def details(self) -> dict[str, object]:
        """For the audit log and the answer: names, a bounded number of them."""
        return {
            "operations": self.operations,
            **{
                name: {"count": len(names), "names": list(names[:50])}
                for name, names in (
                    ("added", self.added),
                    ("removed", self.removed),
                    ("changed", self.changed),
                    ("needs_review", self.needs_review),
                )
            },
            "renamed": {
                "count": len(self.renamed),
                "names": [{"from": a, "to": b} for a, b in self.renamed[:50]],
            },
        }


def _renames(before: Catalogue, after: Catalogue) -> dict[str, str]:
    """Old name to new name of the operations that only took another name: the one that went and
    the one that came with a method and path. Where there is more than one of either, none."""

    def moved(of: Catalogue, other: Catalogue) -> dict[tuple[str, str], list[str]]:
        found: dict[tuple[str, str], list[str]] = {}
        for o in of.operations:
            place = (o.method, o.template)
            there = other.by_name.get(o.name)
            if there is None or (there.method, there.template) != place:
                found.setdefault(place, []).append(o.name)
        return found

    gone, came = moved(before, after), moved(after, before)
    return {
        names[0]: came[place][0]
        for place, names in sorted(gone.items())
        if len(names) == 1 and len(came.get(place, ())) == 1
    }


def _difference(
    before: Catalogue | None, after: Catalogue, renames: Mapping[str, str]
) -> Refreshed:
    old = {} if before is None else before.by_name
    targets = set(renames.values())
    return Refreshed(
        operations=len(after.operations),
        added=tuple(n for n in after.by_name if n not in old and n not in targets),
        removed=tuple(n for n in old if n not in after.by_name and n not in renames),
        changed=tuple(n for n, o in after.by_name.items() if n in old and old[n] != o),
        renamed=tuple(renames.items()),
    )


def _defined(operation: Operation) -> Operation:
    """What an administrator agreed to by switching an operation on: all of it but its tags, with
    the hash of what Nik publishes (``Operation.definition``) for what MAGI leaves out. The
    version of the API is not part of it: it makes approvals and safe marks lapse
    (``Tool.fingerprint``), and says nothing of the operation."""
    return replace(operation, tags=())


async def _to_review(
    db: AsyncSession, old: Catalogue, new: Catalogue, now: datetime
) -> tuple[str, ...]:
    """Switch off the operations that are not what they were, and say so on their settings, which
    stay: what an administrator made stricter is still stricter when it is on again."""
    rows = await db.execute(
        select(ToolSetting)
        .where(
            ToolSetting.name.in_([n for n in old.by_name if n in new.by_name]),
            ToolSetting.enabled,
        )
        .order_by(ToolSetting.name)
        .with_for_update()
    )
    found = [
        s
        for s in rows.scalars()
        if _defined(new.by_name[s.name]) != _defined(old.by_name[s.name])
        or _is_another(s, new.by_name[s.name])
    ]
    for setting in found:
        _switch_off(setting, now)
    return tuple(setting.name for setting in found)


def _is_another(setting: ToolSetting, operation: Operation) -> bool:
    """Whether the setting was made for another definition than that of ``operation``."""
    return setting.definition is not None and setting.definition != operation.definition


async def _take_in(
    db: AsyncSession, old: Catalogue, tools: Mapping[str, Tool], now: datetime
) -> list[str]:
    """Settings from before the whole definition was kept: only what MAGI offers of an operation
    was compared then. Where that was all of it, the setting, a "safe" mark and the approvals of
    sessions that hold are for the stored definition. Where something was left out, a change of it
    may have gone unseen: what is on is switched off. The names of those."""
    rows = await db.execute(
        select(ToolSetting)
        .where(ToolSetting.name.in_(list(old.by_name)), ToolSetting.definition.is_(None))
        .order_by(ToolSetting.name)
        .with_for_update()
    )
    known: dict[str, ToolSetting] = {}
    doubted: list[str] = []
    for setting in rows.scalars():
        operation = old.by_name[setting.name]
        if operation.name in tools and not operation.cut:
            known[setting.name] = setting
            setting.definition = operation.definition
        elif setting.enabled:
            _switch_off(setting, now)
            doubted.append(setting.name)

    def taken_in[Mark: str | None](name: str, mark: Mark) -> Mark | str:
        tool = runs.as_set(tools[name], known[name])
        before = tool.implementation.removesuffix(_as_defined(old.by_name[name]))
        held = replace(tool, implementation=before).fingerprint
        return tool.fingerprint if mark == held else mark

    for name, setting in known.items():
        setting.safe_fingerprint = taken_in(name, setting.safe_fingerprint)
    approvals = await db.execute(
        select(SessionToolApproval)
        .where(SessionToolApproval.tool.in_(list(known)))
        .with_for_update()
    )
    for approval in approvals.scalars():
        approval.fingerprint = taken_in(approval.tool, approval.fingerprint)
    await db.flush()
    return doubted


def _switch_off(setting: ToolSetting, now: datetime) -> None:
    setting.enabled, setting.needs_review = False, True
    setting.safe_fingerprint = None
    setting.updated_at, setting.updated_by = now, None


def _redefined(old: Catalogue, new: Catalogue, renames: Mapping[str, str]) -> set[str]:
    """The new names of the renamed operations that changed in more than their name."""
    return {
        to
        for name, to in renames.items()
        if _defined(replace(new.by_name[to], name=name)) != _defined(old.by_name[name])
    }


async def _carried(
    db: AsyncSession,
    renames: Mapping[str, str],
    old: Mapping[str, Tool],
    new: Mapping[str, Tool],
) -> tuple[list[ToolSetting], tuple[Carried, ...]]:
    """The settings of the renamed operations, to be stored under their new names, and the
    references that are still in use (approvals of sessions, calls not started yet) moved to
    them. A "safe" mark or an approval follows only where it held and the name is all that
    differs: otherwise it stays as it was, which is not valid for the new name."""
    if not renames:
        return [], ()
    rows = await db.execute(
        select(ToolSetting).where(ToolSetting.name.in_(list(renames))).with_for_update()
    )
    settings = {row.name: row for row in rows.scalars()}

    def fingerprint[Mark: str | None](name: str, mark: Mark) -> Mark | str:
        to = renames[name]
        if name not in old or to not in new:
            return mark
        setting = settings.get(name)
        now_is = runs.as_set(new[to], setting)
        held = runs.as_set(old[name], setting).fingerprint
        same = replace(now_is, name=name).fingerprint == held
        return now_is.fingerprint if same and mark == held else mark

    carried = [
        ToolSetting(
            name=renames[name],
            enabled=s.enabled,
            force_write=s.force_write,
            force_destructive=s.force_destructive,
            safe_fingerprint=fingerprint(name, s.safe_fingerprint),
            needs_review=s.needs_review,
            definition=s.definition,
            updated_at=s.updated_at,
            updated_by=s.updated_by,
        )
        for name, s in settings.items()
    ]
    approvals = list(
        (
            await db.execute(
                select(SessionToolApproval)
                .where(SessionToolApproval.tool.in_(list(renames)))
                .with_for_update()
            )
        ).scalars()
    )
    moved = [
        SessionToolApproval(
            session_id=a.session_id,
            tool=renames[a.tool],
            title=a.title,
            fingerprint=fingerprint(a.tool, a.fingerprint),
            approved_by=a.approved_by,
            approved_at=a.approved_at,
        )
        for a in approvals
    ]
    # All out before any is in: names may be swapped.
    await db.execute(
        delete(SessionToolApproval).where(
            SessionToolApproval.tool.in_([*renames, *renames.values()])
        )
    )
    db.add_all(moved)
    # One statement: a call is renamed once, also where names are swapped.
    calls = await db.execute(
        # access: internal — the name of calls not carried out yet; nothing of them is read
        update(ToolCallRecord)
        .where(
            ToolCallRecord.tool.in_(list(renames)),
            ToolCallRecord.status.in_(
                [CallStatus.AWAITING_CONFIRMATION.value, CallStatus.APPROVED.value]
            ),
        )
        .values(tool=case(dict(renames), value=ToolCallRecord.tool))
        .returning(ToolCallRecord.tool)
    )
    called = Counter(calls.scalars())
    approved = Counter(a.tool for a in moved)
    took = tuple(
        Carried(name, to, name in settings, approved[to], called[to])
        for name, to in renames.items()
        if name in settings or approved[to] or called[to]
    )
    return carried, took


async def _drop_orphans(db: AsyncSession, old: Catalogue, new: Catalogue) -> None:
    """Delete the settings of Nik under a name that neither catalogue knows. The two doors to
    the operations are in none."""
    doors = (openapi.PREFIX + "find_operation", openapi.PREFIX + "call_operation")
    await db.execute(
        delete(ToolSetting).where(
            ToolSetting.name.startswith(openapi.PREFIX, autoescape=True),
            ToolSetting.name.not_in([*old.by_name, *new.by_name, *doors]),
        )
    )


async def drop_settings(db: AsyncSession, names: Sequence[str] | None = None) -> None:
    """Switch operations off as if they were new; all of them without ``names``."""
    which = (
        ToolSetting.name.startswith(openapi.PREFIX, autoescape=True)
        if names is None
        else ToolSetting.name.in_(names)
    )
    await db.execute(delete(ToolSetting).where(which))


async def refresh(
    db: AsyncSession,
    row: Integration,
    now: datetime,
    actor: User | None,
    hold: Callable[[], Awaitable[None]] | None = None,
) -> Refreshed:
    """Read the description of the instance again and store it, with what changed in the audit
    log. ``ClientError`` leaves the one there was. Commits; no transaction is open while the
    instance answers. ``hold`` checks and holds the account of the actor before anything is
    stored."""
    integration_id, origin = row.id, row.base_url
    failed: ClientError | None = None
    document: dict[str, Any] = {}
    digest, found = "", None
    try:
        to = connection(row)
        await db.commit()
        document = await fetch_document(to)
        digest, found = await build(document)
    except ClientError as exc:
        failed = exc
    if hold is not None:
        await hold()
    current = await load(db, lock=True)
    if current is None or current.id != integration_id or current.base_url != origin:
        await db.rollback()
        raise ClientError("changed_meanwhile")
    # What was stored is read under the lock: another refresh may have replaced it meanwhile.
    try:
        before = await catalogue_of(db, integration_id)
    except openapi.BadDocument:  # stored by a version with other rules
        before = None
    stored = await db.get(
        IntegrationSnapshot, integration_id, with_for_update=True, populate_existing=True
    )
    if failed is not None or found is None:
        code = failed.code if failed is not None else "unreachable"
        if stored is not None:
            stored.refresh_error, stored.attempted_at = code[:32], now
        await db.commit()
        raise failed or ClientError(code)
    if stored is None:
        stored = IntegrationSnapshot(integration_id=integration_id)
        db.add(stored)
    changed = stored.digest != digest
    if changed:
        stored.document, stored.digest = document, digest
        stored.api_version = found.version
    stored.fetched_at = stored.attempted_at = now
    stored.refresh_error = None
    old = None if before is None else before[1]
    renames = {} if old is None else _renames(old, found)
    difference = _difference(old, found, renames)
    # A name that went, or that is now the name of something else, is a new operation when it is
    # seen again: off. So is everything when there is nothing to compare with.
    if old is None or before is None:
        await drop_settings(db)
    else:
        providers = frozenset((await db.execute(select(ProviderRow.id))).scalars())
        # With the source the registry gives them: it is part of what a mark was given to.
        tools = [
            {
                t.name: replace(t, source=NIK)
                for t in tools_of(*of, current.base_url, current.tlp, providers)
            }
            for of in (before, (digest, found))
        ]
        doubted = await _take_in(db, old, tools[0], now)
        carried, took = await _carried(db, renames, *tools)
        other = [
            name
            for name, o in old.by_name.items()
            if (now_is := found.by_name.get(name)) is None
            or (now_is.method, now_is.template) != (o.method, o.template)
        ]
        if other or renames:
            await drop_settings(db, [*other, *renames.values()])
        await _drop_orphans(db, old, found)
        off: dict[str, ReviewReason] = {
            renames.get(name, name): "not_compared"
            for name in doubted
            if name in renames or name not in other
        }
        off |= dict.fromkeys(await _to_review(db, old, found, now), "changed")
        redefined = _redefined(old, found, renames)
        for setting in carried:
            if setting.enabled and (
                setting.name in redefined or _is_another(setting, found.by_name[setting.name])
            ):
                _switch_off(setting, now)
                off[setting.name] = "changed"
            db.add(setting)
        difference = replace(
            difference,
            changed=tuple(sorted({*difference.changed, *redefined})),
            reviewed=tuple(sorted(off.items())),
            carried=took,
        )
    if changed or actor is not None or difference.renamed or difference.reviewed:
        audit.record(
            db,
            actor,
            AuditAction.INTEGRATION_REFRESHED,
            AuditTarget.INTEGRATION,
            NIK,
            {
                "api_version": found.version,
                **difference.details,
                "carried": [c.details for c in difference.carried],
                "reviewed": [{"name": n, "reason": why} for n, why in difference.reviewed],
            },
            actor_username="system" if actor is None else None,
            at=now,
        )
    await db.commit()
    _keep(digest, found)
    return difference


async def refresh_due(now: datetime | None = None) -> int:
    """Once a day, for an integration that is on (``ExpirySweep``), by one process: the others
    find the lock taken, or then what it stored. Never raises."""
    now = now or datetime.now(UTC)
    try:
        # ``guard`` only holds the lock, until it is closed; ``db`` commits meanwhile.
        async with get_sessionmaker()() as guard, get_sessionmaker()() as db:
            lock = func.pg_try_advisory_xact_lock(func.hashtext("magi-nik-refresh"))
            if not (await guard.execute(select(lock))).scalar_one():
                return 0
            row = await load(db)
            if row is None or not row.enabled:
                return 0
            state = await snapshot(db, row.id)
            if state is not None and (
                state.fetched_at > now - REFRESH_AFTER or state.attempted_at > now - RETRY_AFTER
            ):
                return 0
            await refresh(db, row, now, None)
            return 1
    except ClientError as exc:
        log.warning("The API description of Nik was not refreshed: %s", exc.code)
    except Exception as exc:
        log.warning("The API description of Nik was not refreshed: %s", type(exc).__name__)
    return 0


# --- tools -----------------------------------------------------------------------------

_tools: OrderedDict[tuple[str, str, str, frozenset[str]], list[Tool]] = OrderedDict()


def _as_defined(operation: Operation) -> str:
    """The end of ``Tool.implementation``: an approval holds for this definition alone."""
    return f" as {operation.definition}"


def tools_of(
    digest: str, found: Catalogue, origin: str, tlp: str, providers: frozenset[str]
) -> list[Tool]:
    """The tools of a catalogue. The same objects as long as nothing changes."""
    key = (digest, origin, tlp, providers)
    if (known := _tools.get(key)) is not None:
        return known
    made = catalogue.doors(
        NIK, "Nik", permission=permissions.NIK_USE, result_tlp=tlp, allowed_providers=providers
    )
    for operation in found.operations:
        if operation.parameters is None:
            continue
        made.append(
            Tool(
                name=operation.name,
                title=operation.title,
                description=operation.description,
                parameters=operation.parameters,
                kind=operation.kind,
                permission=permissions.NIK_USE,
                requires=(
                    frozenset({permissions.NIK_WRITE})
                    if operation.kind is ToolKind.WRITE
                    else frozenset()
                ),
                handler=partial(_call, operation, found, origin),
                result_tlp=tlp,
                allowed_providers=providers,
                destructive=operation.destructive,
                implementation=f"{operation.method} {operation.template} "
                f"v{found.version} at {origin}{_as_defined(operation)}",
                http=(operation.method, operation.template),
                declared=operation.pinned,
            )
        )
    _tools[key] = made
    while len(_tools) > _MAX_BUILT:
        _tools.popitem(last=False)
    return made


class NikTools:
    """The source ``nik`` (``orchestrator.tools.ToolProvider``)."""

    id = NIK

    async def tools(self, db: AsyncSession, scope: ToolScope | None) -> Sequence[Tool]:
        row = await load(db)
        # The administrators' list shows what there would be; nobody is offered it.
        if row is None or (
            scope is not None and (not row.enabled or row.api_key_encrypted is None)
        ):
            return ()
        found = await catalogue_of(db, row.id)
        if found is None:
            return ()
        # Every provider: which of them may receive the results is up to the TLP policy.
        providers = frozenset((await db.execute(select(ProviderRow.id))).scalars())
        return tools_of(*found, row.base_url, row.tlp, providers)


def register(registry: ToolRegistry) -> None:
    """Idempotent: there may be several applications in one process."""
    registry.unregister(NIK)
    registry.register(NikTools())


# --- calling ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Request:
    path: str
    query: list[tuple[str, str]] = field(default_factory=list)


def build_request(operation: Operation, found: Catalogue, arguments: Mapping[str, Any]) -> _Request:
    """Where a call goes. ``BadArgument`` when a value would lead anywhere but to ``operation``."""
    path = operation.template
    for name in operation.in_path:
        value = arguments.get(name)
        if value is None:
            raise BadArgument(f"{name}: missing")
        path = path.replace("{" + name + "}", client.path_segment(name, value))
    if not openapi.fits(operation, path) or found.another_route(operation, path):
        raise BadArgument("a value given would lead to another operation")
    query: list[tuple[str, str]] = []
    for argument, name in operation.in_query:
        value = arguments.get(argument)
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                query.append((name, client.plain(item)))
    return _Request(path, query)


async def _people(
    db: AsyncSession, ctx: ToolContext, writes: bool
) -> tuple[str | None, str | None]:
    """The usernames of who asked and, for a write, of who confirmed the call."""
    asker = await db.get(User, ctx.inp.asker_id)
    approver = None
    if writes:
        approver = (
            await db.execute(
                # access: internal — who confirmed the call that runs, for the audit log of Nik
                select(User.username)
                .join(ToolCallRecord, ToolCallRecord.decided_by == User.id)
                .where(ToolCallRecord.id == ctx.call_id)
            )
        ).scalar_one_or_none()
    return (None if asker is None else asker.username), approver


async def _call(
    operation: Operation,
    found: Catalogue,
    origin: str,
    ctx: ToolContext,
    arguments: dict[str, Any],
) -> ToolOutput:
    settings = instance_settings.effective()
    # Before the loop loses its patience: the outcome is better told from here.
    deadline = time.monotonic() + max(1.0, settings.tool_timeout_seconds - 1.0)
    writes = operation.kind is ToolKind.WRITE
    headers = {
        "X-MAGI-Session": str(ctx.inp.session_id),
        "X-MAGI-Run": str(ctx.message_id),
    }
    async with get_sessionmaker()() as db:
        row = await load(db)
        if row is None or not row.enabled or row.base_url != origin:
            raise ToolFailed("not_available", "The connection to Nik changed. Not carried out.")
        tlp = row.tlp
        try:
            to = connection(row)
        except ClientError as exc:
            raise ToolFailed(exc.code, "MAGI has no key it can use for Nik.") from None
        asker, approver = await _people(db, ctx, writes)
    if asker:
        headers["X-MAGI-On-Behalf-Of"] = client.header_text(asker)
    if approver:
        headers["X-MAGI-Approved-By"] = client.header_text(approver)
    try:
        request = build_request(operation, found, arguments)
        if (tag := arguments.get("if_match")) is not None:
            headers["If-Match"] = client.if_match(str(tag))
    except BadArgument as exc:
        raise ToolFailed("invalid_arguments", f"Not carried out. {exc}.") from None
    async with get_sessionmaker()() as db:
        # Before it is sent, so that it is known also when the answer is lost.
        # access: internal — the call that runs, about itself
        await db.execute(
            update(ToolCallRecord)
            .where(ToolCallRecord.id == ctx.call_id)
            .values(http_path=request.path)
        )
        await db.commit()
    if operation.method == "POST":
        headers["Idempotency-Key"] = f"magi-{ctx.call_id}"
    try:
        answer = await client.request(
            to,
            operation.method,
            request.path,
            seconds=deadline - time.monotonic(),
            query=request.query,
            body=arguments.get("body"),
            has_body="body" in arguments,
            headers=headers,
        )
    except ClientError as exc:
        failure = EffectUnknown if exc.sent else ToolFailed
        raise failure(exc.code, _reason(exc.code)) from None
    return await _outcome(operation, found, to, request.path, answer, tlp, deadline)


_REASONS = {
    "timeout": "Nik did not answer in time.",
    "unreachable": "Nik cannot be reached.",
    "tls_untrusted": "The certificate of Nik is not the one MAGI trusts.",
    "tls_failed": "There is no secure connection to Nik.",
    "connection_lost": "The connection to Nik was lost.",
}


def _reason(code: str) -> str:
    return _REASONS.get(code, "The request to Nik failed.")


async def _of_incident(
    operation: Operation, found: Catalogue, to: Connection, path: str, deadline: float
) -> tuple[str | None, str | None]:
    """For a call about something of one incident: (the TLP of the incident, its screen). The
    strictest TLP when it cannot be read."""
    match = _OF_INCIDENT.fullmatch(operation.template)
    if match is None:
        return None, None
    template = match.group(1)
    left = deadline - time.monotonic()
    if not found.offers("GET", openapi.shape(template)) or left <= 0:
        return results.STRICTEST, None
    parent = "/".join(path.split("/")[: template.count("/") + 1])
    try:
        answer = await client.request(to, "GET", parent, seconds=left)
    except ClientError:
        return results.STRICTEST, None
    known, value = results.parse(answer.text)
    if not answer.ok or not known or not results.states_own_tlp(value):
        return results.STRICTEST, None
    return results.found_tlp(value), _screen(to.origin, value, incident=True)


def _screen(origin: str, value: Any, *, incident: bool) -> str | None:
    if not isinstance(value, dict):
        return None
    if (url := results.own_url(origin, value.get("web_url"))) is not None:
        return url
    return results.incident_url(origin, value.get("id")) if incident else None


def _view(build: Callable[[], BaseModel | None]) -> dict[str, Any] | None:
    """The view people are shown. The call and what the model is given do not depend on it:
    one that cannot be made is left out."""
    try:
        made = build()
        return None if made is None else made.model_dump()
    except Exception as exc:
        # The type only: the message may quote the answer.
        log.warning("The view of an answer of Nik could not be made: %s", type(exc).__name__)
        return None


async def _outcome(
    operation: Operation,
    found: Catalogue,
    to: Connection,
    path: str,
    answer: Answer,
    tlp: str,
    deadline: float,
) -> ToolOutput:
    """What the model gets for an answer, or the failure it stands for."""
    writes = operation.kind is ToolKind.WRITE
    known, value = results.parse(answer.text) if answer.text else (False, None)
    url = _screen(to.origin, value, incident=openapi.shape(operation.template) in _INCIDENT)
    stated = results.found_tlp(value) if known else None
    if answer.truncated or answer.lost:
        # The part that is missing may state a stricter level.
        stated = results.STRICTEST
    if answer.text and stated != results.STRICTEST and not results.states_own_tlp(value):
        above, screen = await _of_incident(operation, found, to, path, deadline)
        stated, url = results.strictest(stated, above) if stated or above else None, url or screen
    tlp = results.strictest(tlp, stated)
    room = instance_settings.effective().tool_result_max_chars - 300

    if not answer.ok:
        text = f"Nik answered {answer.status}."
        if answer.status == 412:
            text += " It was changed since you read it: read it again."
        if answer.status == 429:
            text += " It takes no more requests for now."
        if answer.text:
            body = results.render(value, MAX_ERROR_CHARS) if known else answer.text
            text += "\n" + body[:MAX_ERROR_CHARS]
        nothing_done = 400 <= answer.status < 500 and answer.status not in _UNSURE
        failure = ToolFailed if nothing_done or not writes else EffectUnknown
        raise failure(f"http_{answer.status}", text, tlp=tlp)
    if answer.lost and not writes:
        raise ToolFailed("connection_lost", _reason("connection_lost"), tlp=tlp)

    head = [f"HTTP {answer.status}"]
    if answer.etag:
        head.append(f"etag: {answer.etag}")
    if answer.total:
        head.append(f"total: {answer.total}")
    summary = f"HTTP {answer.status}"
    view = None
    if answer.is_file:
        size = "of unknown size" if answer.size is None else f"of {answer.size} bytes"
        body = (
            f"The answer is a file ({answer.content_type or 'unknown type'}, {size}). MAGI does "
            "not download files from Nik: people open it there."
        )
        summary = f"A file {size}, not read"
    elif answer.lost:
        body = "It was carried out; the rest of the answer was lost."
    elif not answer.text:
        body = "Done. There is no content."
    elif known:
        body = results.render(value, room)
        view = _view(lambda: views.build(value, answer.total))
        if isinstance(value, list):
            summary += f", {len(value)} items"
    else:
        body = answer.text
        view = _view(lambda: views.text_view(answer.text))
        if answer.truncated:
            head.append("truncated: only the beginning of the answer was read")
    return ToolOutput(
        "; ".join(head) + "\n" + body,
        summary=summary,
        tlp=tlp,
        web_url=url,
        view=view,
    )


# --- people on both sides --------------------------------------------------------------


def _name_of(value: Any) -> str:
    return clean_text(str(value), one_line=True)[:150] if isinstance(value, (str, int)) else ""


@dataclass(frozen=True, slots=True)
class Account:
    username: str
    display_name: str
    roles: tuple[str, ...]


async def account_behind(to: Connection) -> Account:
    """The Nik account of the key. ``ClientError`` when it cannot be told."""
    answer = await client.request(to, "GET", "/api/auth/me", seconds=ADMIN_SECONDS)
    if not answer.ok:
        raise ClientError(f"http_{answer.status}")
    _, value = results.parse(answer.text)
    if isinstance(value, dict) and isinstance(value.get("user"), dict):
        value = {**value["user"], **{k: v for k, v in value.items() if k != "user"}}
    if not isinstance(value, dict) or not _name_of(value.get("username")):
        raise ClientError("unexpected_answer")
    roles = value.get("roles", value.get("role", []))
    listed = roles if isinstance(roles, list) else [roles]
    names = [_name_of(r.get("name") if isinstance(r, dict) else r) for r in listed]
    return Account(
        username=_name_of(value["username"]),
        display_name=_name_of(value.get("display_name") or value.get("name") or ""),
        roles=tuple(n for n in names[:20] if n),
    )


def _is_disabled(value: Mapping[str, Any]) -> bool:
    return value.get("disabled") is True or any(
        value.get(k) is False for k in ("enabled", "active", "is_active")
    )


@dataclass(frozen=True, slots=True)
class Person:
    """A name to check in Nik. ``mapped``: an administrator set it as the username in Nik;
    else it is the username in MAGI."""

    name: str
    mapped: bool


@dataclass(frozen=True, slots=True)
class Match:
    state: AccountState
    # In Nik.
    username: str


_LOOKUPS_AT_ONCE = 5
_USERS_PAGE = 200
_MAX_USERS = 5000


async def account_states(
    to: Connection, found: Catalogue | None, people: Sequence[Person]
) -> dict[Person, Match]:
    """Which account of Nik each person has: by its lookup when it has one, else in the list of
    users when the key may read it, else ``unknown``. The lookup is asked for who is not mapped
    by their username in MAGI first, as written on an account of Nik, and then, when no account
    has it, by the username. Never raises."""
    wanted = list(dict.fromkeys(p for p in people if p.name))
    if not wanted:
        return {}
    deadline = time.monotonic() + ADMIN_SECONDS
    try:
        if found is not None and found.offers("GET", "/api/users/lookup"):
            limit = asyncio.Semaphore(_LOOKUPS_AT_ONCE)

            async def one(person: Person) -> tuple[Person, Match]:
                async with limit:
                    return person, await _match(to, person, deadline)

            return dict(await asyncio.gather(*(one(p) for p in wanted)))
        listed = await _listed_users(to, deadline)
    except ClientError:
        listed = None
    if listed is None:
        return {p: Match("unknown", p.name) for p in wanted}
    return {p: Match(listed.get(p.name.lower(), "missing"), p.name) for p in wanted}


async def _match(to: Connection, person: Person, deadline: float) -> Match:
    if not person.mapped:
        state, value = await _looked_up(to, "magi_username", person.name, deadline)
        # Only "no account has it" leads on: after a failure the username could be another's.
        if state != "missing":
            return Match(state, _name_of(value.get("username")) or person.name)
    state, _ = await _looked_up(to, "username", person.name, deadline)
    return Match(state, person.name)


async def _looked_up(
    to: Connection, by: str, name: str, deadline: float
) -> tuple[AccountState, Mapping[str, Any]]:
    left = deadline - time.monotonic()
    if left <= 0:
        return "unknown", {}
    try:
        answer = await client.request(
            to, "GET", "/api/users/lookup", seconds=left, query=[(by, name)]
        )
    except ClientError:
        return "unknown", {}
    if answer.status == 404:
        return "missing", {}
    _, value = results.parse(answer.text)
    if not answer.ok or not isinstance(value, dict) or not isinstance(value.get("exists"), bool):
        return "unknown", {}
    if not value["exists"]:
        return "missing", {}
    return ("disabled" if _is_disabled(value) else "exists"), value


async def _listed_users(to: Connection, deadline: float) -> dict[str, AccountState] | None:
    """Every user by name in lower case; None when the list cannot be read to its end."""
    known: dict[str, AccountState] = {}
    for offset in range(0, _MAX_USERS, _USERS_PAGE):
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        answer = await client.request(
            to,
            "GET",
            "/api/users",
            seconds=left,
            query=[("limit", str(_USERS_PAGE)), ("offset", str(offset))],
        )
        _, value = results.parse(answer.text)
        rows = value.get("items", value.get("users")) if isinstance(value, dict) else value
        if not answer.ok or not isinstance(rows, list):
            return None
        before = len(known)
        for row in rows:
            if isinstance(row, dict) and (name := _name_of(row.get("username"))):
                known[name.lower()] = "disabled" if _is_disabled(row) else "exists"
        # The last page, or an instance that does not page.
        if len(rows) < _USERS_PAGE or len(known) == before:
            return known
    return None


# --- one incident, for the sessions of playbooks ---------------------------------------


@dataclass(frozen=True, slots=True)
class Incident:
    tlp: str
    number: str | None
    severity: str | None
    assignee: str | None
    url: str | None


# Before each step of an answer: not longer than this.
INCIDENT_SECONDS: Final = 10.0


async def tlp_of_session(session_id: uuid.UUID) -> str | None:
    """The TLP of the incident a session is about, read in Nik now; None for any other session.
    What is stored with the session is only ever raised. An incident that cannot be read (Nik does
    not answer, is switched off or gone) counts as the strictest, for as long as it cannot."""
    async with get_sessionmaker()() as db:
        link = await db.get(IntegrationSession, session_id)
        if link is None:
            return None
        row = await load(db)
        if row is None or row.id != link.integration_id or not row.enabled:
            return results.STRICTEST
        incident_id, stored, severity = link.incident_id, link.tlp, link.incident_severity
        known = results.strictest(stored, row.tlp)
        try:
            to = connection(row)
        except ClientError:
            return results.STRICTEST
    found = await read_incident(to, incident_id, INCIDENT_SECONDS)
    if found is None:
        return results.STRICTEST
    level = results.strictest(known, found.tlp)
    if level == stored and found.severity == severity:
        return level
    async with get_sessionmaker()() as db:
        # It may have been raised further meanwhile.
        link = await db.get(IntegrationSession, session_id, with_for_update=True)
        if link is not None:
            level = link.tlp = results.strictest(link.tlp, level)
            link.incident_severity = found.severity
        await db.commit()
    return level


async def read_incident(
    to: Connection, incident_id: str, seconds: float = ADMIN_SECONDS
) -> Incident | None:
    """What MAGI needs of an incident; None when it cannot be read or states no TLP."""
    try:
        path = f"/api/incidents/{client.path_segment('incident_id', incident_id)}"
        answer = await client.request(to, "GET", path, seconds=seconds)
    except (BadArgument, ClientError):
        return None
    _, value = results.parse(answer.text)
    if not answer.ok or not isinstance(value, dict) or not results.states_own_tlp(value):
        return None
    assignee = value.get("assignee")
    if isinstance(assignee, dict):
        assignee = assignee.get("username")
    number = _name_of(value.get("number"))[:50]
    return Incident(
        tlp=results.found_tlp(value) or results.STRICTEST,
        number=number or None,
        severity=_name_of(value.get("severity"))[:50] or None,
        assignee=_name_of(assignee) or None,
        url=_screen(to.origin, value, incident=True),
    )


async def health(to: Connection) -> str:
    """What the instance says of itself. ``ClientError`` when it does not answer well."""
    answer = await client.request(to, "GET", "/api/health", seconds=ADMIN_SECONDS)
    if not answer.ok:
        raise ClientError(f"http_{answer.status}")
    _, value = results.parse(answer.text)
    state = value.get("status") if isinstance(value, dict) else None
    return _name_of(state)[:50] or "ok"
