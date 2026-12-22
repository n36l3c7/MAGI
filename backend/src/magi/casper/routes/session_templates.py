"""Session templates: personal ones for whoever uses sessions, shared ones written by
holders of ``templates.manage`` and offered to everybody (rules in
``magi.casper.session_templates``).

A personal template of someone else answers 404, to admins too. The collections and
documents shown are those the caller may use now.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import func, select

from magi.casper import audit, instance_settings, permissions, session_templates
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require_any
from magi.casper.models import SessionTemplate, User
from magi.casper.routes.chat_sessions import validate_selection
from magi.casper.routes.common import Pagination
from magi.casper.routes.documents import _no_nul
from magi.casper.schemas import ModelName, Page, ProviderName, StrictModel
from magi.casper.session_templates import MAX_INSTRUCTIONS_CHARS, SHARED
from magi.melchior.models import Collection
from magi.orchestrator import store
from magi.orchestrator.prompt import strip_invisible_keeping_emoji

router = APIRouter(prefix="/session-templates", tags=["session templates"])

# A personal template needs ``sessions.use``, writing a shared one ``templates.manage``:
# checked against the template.
Member = Annotated[
    AuthContext,
    Depends(require_any(permissions.SESSIONS_USE, permissions.TEMPLATES_MANAGE)),
]

VisibilityName = Literal["personal", "shared"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Instructions = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=MAX_INSTRUCTIONS_CHARS)
]
FirstMessage = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
_NULLABLE = {"model_knowledge", "suggestions_enabled", "provider_id", "model", "first_message"}


class _Fields(StrictModel):
    # Before the length checks: whoever uses the template must see all of what it says.
    @field_validator(
        "name", "description", "instructions", "first_message", mode="before", check_fields=False
    )
    @classmethod
    def _invisible(cls, value: Any) -> Any:
        return strip_invisible_keeping_emoji(value) if isinstance(value, str) else value

    @field_validator("name", "description", "instructions", "first_message", check_fields=False)
    @classmethod
    def _nul(cls, value: str | None) -> str | None:
        return None if value is None else _no_nul(value)

    @field_validator("collection_ids", "pinned_document_ids", check_fields=False)
    @classmethod
    def _unique(cls, value: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return None if value is None else list(dict.fromkeys(value))


class TemplateCreate(_Fields):
    name: Name
    visibility: VisibilityName = "personal"
    description: Description = ""
    # Sent to the model with every question of the sessions created from it.
    instructions: Instructions = ""
    # Empty: every collection, like a session.
    collection_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    pinned_document_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    # Null: whatever a new session gets without a template.
    model_knowledge: bool | None = None
    suggestions_enabled: bool | None = None
    provider_id: ProviderName | None = None
    model: ModelName | None = None
    first_message: FirstMessage | None = None

    @model_validator(mode="after")
    def _pair(self) -> "TemplateCreate":
        if (self.provider_id is None) != (self.model is None):
            raise ValueError("provider_id and model are chosen together")
        return self


class TemplatePatch(_Fields):
    name: Name | None = None
    visibility: VisibilityName | None = None
    description: Description | None = None
    instructions: Instructions | None = None
    collection_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    pinned_document_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    model_knowledge: bool | None = None
    suggestions_enabled: bool | None = None
    provider_id: ProviderName | None = None
    model: ModelName | None = None
    first_message: FirstMessage | None = None

    @model_validator(mode="after")
    def _check(self) -> "TemplatePatch":
        for name in self.model_fields_set - _NULLABLE:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        chosen = self.model_fields_set & {"provider_id", "model"}
        if len(chosen) == 1 or (self.provider_id is None) != (self.model is None):
            raise ValueError("provider_id and model are changed together")
        return self


class PinnedOut(BaseModel):
    document_id: uuid.UUID
    title: str


class SessionTemplateOut(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    owner_display_name: str
    owner_deleted: bool
    owned: bool
    visibility: VisibilityName
    can_edit: bool
    name: str
    description: str
    instructions: str
    # Those still in use, and the documents the caller may read.
    collection_ids: list[uuid.UUID]
    pinned_documents: list[PinnedOut]
    # How many of either are stored but gone (deleted, archived, made personal, not
    # readable by the caller): only for who may edit the template, else null.
    collections_unavailable: int | None
    pins_unavailable: int | None
    model_knowledge: bool | None
    suggestions_enabled: bool | None
    provider_id: str | None
    model: str | None
    first_message: str | None
    created_at: datetime
    updated_at: datetime


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "template_not_found", "Template not found")


def _denied(message: str) -> Exception:
    return api_error(status.HTTP_403_FORBIDDEN, "permission_denied", message)


async def _build(
    db: DbSession, ctx: AuthContext, rows: list[tuple[SessionTemplate, store.Person]]
) -> list[SessionTemplateOut]:
    wanted = {c for t, _ in rows for c in t.collection_ids}
    active = set(
        (
            await db.execute(
                select(Collection.id).where(
                    Collection.id.in_(wanted), Collection.archived_at.is_(None)
                )
            )
        ).scalars()
    )
    titles = {
        shared: await session_templates.readable_documents(
            db,
            ctx,
            list(
                {
                    d
                    for t, _ in rows
                    if (t.visibility == SHARED) is shared
                    for d in t.pinned_document_ids
                }
            ),
            shared=shared,
        )
        for shared in (True, False)
    }
    result = []
    for t, owner in rows:
        known = titles[t.visibility == SHARED]
        collections = [c for c in t.collection_ids if c in active]
        pins = [
            PinnedOut(document_id=d, title=known[d]) for d in t.pinned_document_ids if d in known
        ]
        editable = session_templates.may_edit(ctx, t)
        result.append(
            SessionTemplateOut(
                id=t.id,
                owner_id=t.owner_id,
                owner_display_name=owner.display_name,
                owner_deleted=owner.deleted,
                owned=t.owner_id == ctx.user.id,
                visibility=t.visibility,  # type: ignore[arg-type]
                can_edit=editable,
                name=t.name,
                description=t.description,
                instructions=t.instructions,
                collection_ids=collections,
                pinned_documents=pins,
                collections_unavailable=(
                    len(t.collection_ids) - len(collections) if editable else None
                ),
                pins_unavailable=len(t.pinned_document_ids) - len(pins) if editable else None,
                model_knowledge=t.model_knowledge,
                suggestions_enabled=t.suggestions_enabled,
                provider_id=t.provider_id,
                model=t.model,
                first_message=t.first_message,
                created_at=t.created_at,
                updated_at=t.updated_at,
            )
        )
    return result


async def _one(db: DbSession, ctx: AuthContext, template: SessionTemplate) -> SessionTemplateOut:
    owners = await store.people_of(db, [template.owner_id])
    return (await _build(db, ctx, [(template, owners[template.owner_id])]))[0]


async def _check_collections(db: DbSession, ids: list[uuid.UUID]) -> None:
    if set(ids) - await session_templates.active_collections(db, ids):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "collection_not_found",
            "A collection does not exist or is archived",
        )


async def _check_pins(
    db: DbSession, ctx: AuthContext, ids: list[uuid.UUID], *, shared: bool
) -> None:
    """422 unless the caller may read every document and, for a shared template, each is
    shared. One answer per kind of template, whatever is wrong with the document."""
    if set(ids) - set(await session_templates.readable_documents(db, ctx, ids, shared=shared)):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "pinned_document_not_shared" if shared else "pinned_document_not_found",
            "A shared template can only pin shared documents"
            if shared
            else "A pinned document does not exist",
        )
    if len(ids) > instance_settings.effective().session_max_pinned:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "pinned_limit_reached",
            "More documents than a session may pin",
        )


def _record(
    db: DbSession,
    ctx: AuthContext,
    action: AuditAction,
    template: SessionTemplate,
    *,
    personal: bool,
    **details: object,
) -> None:
    # Never its name, its text or the documents it pins.
    audit.record(
        db,
        ctx.user,
        action,
        AuditTarget.SESSION_TEMPLATE,
        template.id,
        {"visibility": template.visibility, **details},
        at=ctx.now,
        personal=personal,
    )


@router.get("")
async def list_templates(
    ctx: Member,
    db: DbSession,
    page: Pagination,
    scope: Literal["all", "mine", "shared"] = "all",
) -> Page[SessionTemplateOut]:
    """The caller's own templates and the shared ones, by name."""
    conditions = [session_templates.readable_by(ctx.user.id)]
    if scope == "mine":
        conditions.append(SessionTemplate.owner_id == ctx.user.id)
    elif scope == "shared":
        conditions.append(SessionTemplate.visibility == SHARED)
    total = (
        await db.execute(select(func.count()).select_from(SessionTemplate).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(SessionTemplate, User.display_name, User.deleted_at)
            .join(User, User.id == SessionTemplate.owner_id)
            .where(*conditions)
            .order_by(func.lower(SessionTemplate.name), SessionTemplate.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=await _build(
            db, ctx, [(t, store.Person(name, gone is not None)) for t, name, gone in rows]
        ),
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_template(body: TemplateCreate, ctx: Member, db: DbSession) -> SessionTemplateOut:
    shared = body.visibility == SHARED
    if not ctx.has(permissions.TEMPLATES_MANAGE if shared else permissions.SESSIONS_USE):
        raise _denied(
            "Shared templates need the templates.manage permission"
            if shared
            else "Personal templates need the sessions.use permission"
        )
    if body.provider_id is not None and body.model is not None:
        await validate_selection(db, body.provider_id, body.model)
    await hold_account(db, ctx)
    await _check_collections(db, body.collection_ids)
    await _check_pins(db, ctx, body.pinned_document_ids, shared=shared)
    template = SessionTemplate(
        owner_id=ctx.user.id,
        **body.model_dump(exclude={"first_message"}),
        first_message=body.first_message or None,
        created_at=ctx.now,
        updated_at=ctx.now,
    )
    db.add(template)
    await db.flush()
    _record(db, ctx, AuditAction.SESSION_TEMPLATE_CREATED, template, personal=not shared)
    await db.commit()
    return await _one(db, ctx, template)


@router.get("/{template_id}")
async def get_template(template_id: uuid.UUID, ctx: Member, db: DbSession) -> SessionTemplateOut:
    template = await session_templates.load(db, ctx, template_id)
    if template is None:
        raise _not_found()
    return await _one(db, ctx, template)


async def _load_for_edit(
    db: DbSession, ctx: AuthContext, template_id: uuid.UUID, *, lock: bool = True
) -> SessionTemplate:
    if lock:
        await hold_account(db, ctx)
    template = await session_templates.load(db, ctx, template_id, lock=lock)
    if template is None:
        raise _not_found()
    if not session_templates.may_edit(ctx, template):
        raise _denied("Shared templates need the templates.manage permission")
    return template


@router.patch("/{template_id}")
async def update_template(
    template_id: uuid.UUID, body: TemplatePatch, ctx: Member, db: DbSession
) -> SessionTemplateOut:
    """Only what changes is checked again: a template with a document that is gone can
    still be renamed. Sessions already created from it do not change."""
    fields = body.model_fields_set
    if body.provider_id is not None and body.model is not None:
        # Contacts the provider: before taking the lock, for who may edit it.
        await _load_for_edit(db, ctx, template_id, lock=False)
        await validate_selection(db, body.provider_id, body.model)
    template = await _load_for_edit(db, ctx, template_id)
    was_shared = template.visibility == SHARED
    shared = was_shared if body.visibility is None else body.visibility == SHARED
    if shared != was_shared:
        if template.owner_id != ctx.user.id:
            raise _denied("Only its owner can change who sees a template")
        if not ctx.has(permissions.TEMPLATES_MANAGE):
            raise _denied("Shared templates need the templates.manage permission")
    if body.collection_ids is not None:
        await _check_collections(db, body.collection_ids)
    if body.pinned_document_ids is not None:
        await _check_pins(db, ctx, body.pinned_document_ids, shared=shared)
    elif shared and not was_shared:
        await _check_pins(db, ctx, list(template.pinned_document_ids), shared=True)

    values: dict[str, Any] = {name: getattr(body, name) for name in fields}
    if "first_message" in values:
        values["first_message"] = values["first_message"] or None
    changed = sorted(name for name, value in values.items() if getattr(template, name) != value)
    if changed:
        for name in changed:
            setattr(template, name, values[name])
        _record(
            db,
            ctx,
            AuditAction.SESSION_TEMPLATE_UPDATED,
            template,
            personal=not (shared or was_shared),
            changed=changed,
        )
        await db.commit()
        await db.refresh(template)
    return await _one(db, ctx, template)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_template(template_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    """The template is not offered any more. Sessions created from it do not change."""
    template = await _load_for_edit(db, ctx, template_id)
    template.archived_at = ctx.now
    _record(
        db,
        ctx,
        AuditAction.SESSION_TEMPLATE_DELETED,
        template,
        personal=template.visibility != SHARED,
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
