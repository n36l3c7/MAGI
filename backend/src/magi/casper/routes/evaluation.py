"""Retrieval evaluation: cases, runs and the YAML exchange.

Reading needs ``evaluation.read``, changing anything ``evaluation.manage``. Neither gives
access to a document or an answer: expected documents must be live shared documents, a
draft built from feedback starts only from an answer the caller may read, and run results
show the title of a document only while it is still live and shared.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, StringConstraints, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, require
from magi.casper.models import User
from magi.casper.routes.common import Pagination
from magi.casper.schemas import StrictModel
from magi.melchior import access, evaluation
from magi.melchior.eval_models import EvalCase, EvalResult, EvalRun
from magi.melchior.evaluation import CaseBody, EvaluationError, Kind
from magi.melchior.models import Document
from magi.orchestrator import feedback as feedback_queries
from magi.orchestrator.models import MessageContextItem
from magi.orchestrator.queries import Viewer

# Cases and results name shared documents, so every route also needs to read them.
router = APIRouter(
    prefix="/evaluation",
    tags=["evaluation"],
    dependencies=[Depends(require(permissions.DOCUMENTS_READ_SHARED))],
)

Reader = Annotated[AuthContext, Depends(require(permissions.EVALUATION_READ))]
Manager = Annotated[AuthContext, Depends(require(permissions.EVALUATION_MANAGE))]

YAML_TYPE = "application/yaml"
CODE_FEEDBACK_NOT_FOUND = "feedback_not_found"
CODE_UNSUPPORTED_MEDIA = "unsupported_media_type"
CODE_TOO_LARGE = "payload_too_large"


def _error(exc: EvaluationError) -> Exception:
    return api_error(exc.status_code, exc.code, exc.message)


# --- schemas -------------------------------------------------------------------------


class CaseOut(BaseModel):
    id: uuid.UUID
    question: str
    kind: Kind
    collection_ids: list[uuid.UUID]
    expected_document_ids: list[uuid.UUID]
    expected_phrases: list[str]
    notes: str
    enabled: bool


class CaseList(BaseModel):
    items: list[CaseOut]
    total: int


class CasePatch(StrictModel):
    question: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
        | None
    ) = None
    kind: Kind | None = None
    collection_ids: list[uuid.UUID] | None = None
    expected_document_ids: list[uuid.UUID] | None = None
    expected_phrases: list[str] | None = None
    notes: str | None = None
    enabled: bool | None = None


class CaseCreate(CaseBody):
    # The feedback the case was drafted from: kept in the audit details only.
    source_feedback_id: uuid.UUID | None = None


class FromFeedback(StrictModel):
    feedback_id: uuid.UUID


class CaseDraft(BaseModel):
    question: str
    kind: Kind
    collection_ids: list[uuid.UUID]
    expected_document_ids: list[uuid.UUID]
    expected_phrases: list[str]
    notes: str


class Imported(BaseModel):
    imported: int


class RunCreate(StrictModel):
    provider_id: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    case_ids: list[uuid.UUID] | None = None
    label: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


class RetrievedOut(BaseModel):
    document_id: uuid.UUID
    title: str
    score: float
    reason: str


class ResultOut(BaseModel):
    case_id: uuid.UUID | None
    question: str
    kind: Kind
    hit_rank: int | None
    retrieved: list[RetrievedOut]
    passed: bool


class RunOut(BaseModel):
    id: uuid.UUID
    label: str | None
    status: str
    provider_id: str | None
    started_at: datetime
    finished_at: datetime | None
    started_by: str | None
    settings: dict[str, Any]
    metrics: dict[str, Any] | None
    error: str | None
    results: list[ResultOut] | None = None


class RunList(BaseModel):
    items: list[RunOut]
    total: int


# --- cases ---------------------------------------------------------------------------


async def _case_out(db: AsyncSession, rows: list[EvalCase]) -> list[CaseOut]:
    """Cases for display: expected documents that are no longer live and shared are left
    out (their ids are not the reader's to know)."""
    live = await evaluation.shared_live_ids(db, [d for r in rows for d in r.expected_document_ids])
    return [
        CaseOut(
            id=r.id,
            question=r.question,
            kind=r.kind,  # type: ignore[arg-type]
            collection_ids=list(r.collection_ids),
            expected_document_ids=[d for d in r.expected_document_ids if d in live],
            expected_phrases=list(r.expected_phrases),
            notes=r.notes or "",
            enabled=r.enabled,
        )
        for r in rows
    ]


async def _get_case(db: AsyncSession, case_id: uuid.UUID, *, lock: bool = False) -> EvalCase:
    stmt = select(EvalCase).where(EvalCase.id == case_id)
    if lock:
        stmt = stmt.with_for_update()
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, evaluation.CODE_CASE_NOT_FOUND, "Case not found")
    return row


@router.get("/cases")
async def list_cases(ctx: Reader, db: DbSession) -> CaseList:
    rows = list(
        (await db.execute(select(EvalCase).order_by(EvalCase.created_at, EvalCase.id))).scalars()
    )
    return CaseList(items=await _case_out(db, rows), total=len(rows))


@router.get("/cases/export")
async def export_cases(ctx: Reader, db: DbSession) -> Response:
    rows = list(
        (await db.execute(select(EvalCase).order_by(EvalCase.created_at, EvalCase.id))).scalars()
    )
    shown = await _case_out(db, rows)
    bodies = [
        CaseBody.model_construct(
            question=c.question,
            kind=c.kind,
            collection_ids=c.collection_ids,
            expected_document_ids=c.expected_document_ids,
            expected_phrases=c.expected_phrases,
            notes=c.notes,
            enabled=c.enabled,
        )
        for c in shown
    ]
    return Response(
        content=evaluation.dump_cases(bodies),
        media_type=YAML_TYPE,
        headers={"Content-Disposition": 'attachment; filename="magi-evaluation-cases.yaml"'},
    )


@router.post("/cases/import")
async def import_cases(request: Request, ctx: Manager, db: DbSession, clock: ClockDep) -> Imported:
    """A YAML file as the raw body (``Content-Type: application/yaml``, at most 1 MiB),
    validated whole: one invalid entry refuses everything."""
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media != YAML_TYPE:
        raise api_error(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            CODE_UNSUPPORTED_MEDIA,
            f"Send the file with Content-Type: {YAML_TYPE}",
        )
    # The middleware (see ``create_app``) already cuts off a body far over the limit.
    raw = await request.body()
    if len(raw) > evaluation.MAX_YAML_BYTES:
        raise api_error(status.HTTP_413_CONTENT_TOO_LARGE, CODE_TOO_LARGE, "The file is too large")
    try:
        bodies = await evaluation.parse_cases(raw)
        await evaluation.check_references(
            db,
            [c for b in bodies for c in b.collection_ids],
            [d for b in bodies for d in b.expected_document_ids],
        )
    except EvaluationError as exc:
        raise _error(exc) from None
    for body in bodies:
        db.add(EvalCase(created_by=ctx.user.id, **evaluation.case_values(body)))
    audit.record(
        db,
        ctx.user,
        AuditAction.EVALUATION_CASES_IMPORTED,
        AuditTarget.EVALUATION_CASE,
        None,
        {"imported": len(bodies)},
        at=clock.now(),
    )
    await db.commit()
    return Imported(imported=len(bodies))


@router.post("/cases/from-feedback")
async def case_from_feedback(
    body: FromFeedback, ctx: Manager, db: DbSession, clock: ClockDep
) -> CaseDraft:
    """An unsaved case draft from feedback on an answer the caller may read: the question
    of that turn and the shared, live documents the answer cited."""
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    basis = await feedback_queries.answer_basis(db, viewer, body.feedback_id)
    if basis is None:
        raise api_error(status.HTTP_404_NOT_FOUND, CODE_FEEDBACK_NOT_FOUND, "Feedback not found")
    # Ids only, never text; shown to every auditor only when the session is shared.
    audit.record(
        db,
        ctx.user,
        AuditAction.EVALUATION_CASE_DRAFTED,
        AuditTarget.EVALUATION_CASE,
        None,
        {"feedback_id": str(body.feedback_id), "session_id": str(basis.session_id)},
        at=clock.now(),
        personal=basis.private,
    )
    await db.commit()
    cited = (
        await db.execute(
            select(MessageContextItem.document_id, func.min(MessageContextItem.ordinal))
            .join(Document, Document.id == MessageContextItem.document_id)
            .where(
                MessageContextItem.message_id == basis.message_id,
                MessageContextItem.cited.is_(True),
                access.shared_live(),
            )
            .group_by(MessageContextItem.document_id)
            .order_by(func.min(MessageContextItem.ordinal))
        )
    ).all()
    return CaseDraft(
        question=basis.question,
        kind="semantic",
        collection_ids=basis.collection_ids,
        expected_document_ids=[r[0] for r in cited],
        expected_phrases=[],
        notes="",
    )


@router.post("/cases", status_code=status.HTTP_201_CREATED)
async def create_case(body: CaseCreate, ctx: Manager, db: DbSession, clock: ClockDep) -> CaseOut:
    try:
        await evaluation.check_references(db, body.collection_ids, body.expected_document_ids)
    except EvaluationError as exc:
        raise _error(exc) from None
    row = EvalCase(created_by=ctx.user.id, **evaluation.case_values(body))
    db.add(row)
    await db.flush()
    audit.record(
        db,
        ctx.user,
        AuditAction.EVALUATION_CASE_CREATED,
        AuditTarget.EVALUATION_CASE,
        row.id,
        {
            "kind": body.kind,
            **(
                {"source_feedback_id": str(body.source_feedback_id)}
                if body.source_feedback_id
                else {}
            ),
        },
        at=clock.now(),
    )
    await db.commit()
    return (await _case_out(db, [row]))[0]


@router.get("/cases/{case_id}")
async def get_case(case_id: uuid.UUID, ctx: Reader, db: DbSession) -> CaseOut:
    return (await _case_out(db, [await _get_case(db, case_id)]))[0]


@router.patch("/cases/{case_id}")
async def update_case(
    case_id: uuid.UUID, body: CasePatch, ctx: Manager, db: DbSession, clock: ClockDep
) -> CaseOut:
    row = await _get_case(db, case_id, lock=True)
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if any(v is None for v in changes.values()):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            evaluation.CODE_INVALID_CASE,
            "Null is not allowed",
        )
    stored = evaluation.stored_fields(row)
    # Ids of documents no longer live and shared are dropped before anything is merged:
    # a refusal or a result must never depend on a document the caller cannot see.
    live = await evaluation.shared_live_ids(db, stored["expected_document_ids"])
    stored["expected_document_ids"] = [d for d in stored["expected_document_ids"] if d in live]
    merged = {**stored, **changes}
    try:
        try:
            full = CaseBody.model_validate(merged)
        except ValidationError as exc:
            first = exc.errors()[0]
            raise EvaluationError(422, evaluation.CODE_INVALID_CASE, f"{first['msg']}") from None
        # Only what the caller changes is checked again: a document that became personal
        # since must not keep the rest of the case from being edited.
        await evaluation.check_references(
            db,
            full.collection_ids if "collection_ids" in changes else [],
            full.expected_document_ids if "expected_document_ids" in changes else [],
        )
    except EvaluationError as exc:
        raise _error(exc) from None
    for name, value in evaluation.case_values(full).items():
        setattr(row, name, value)
    audit.record(
        db,
        ctx.user,
        AuditAction.EVALUATION_CASE_UPDATED,
        AuditTarget.EVALUATION_CASE,
        row.id,
        {"fields": sorted(changes)},
        at=clock.now(),
    )
    await db.commit()
    await db.refresh(row)
    return (await _case_out(db, [row]))[0]


@router.delete("/cases/{case_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_case(case_id: uuid.UUID, ctx: Manager, db: DbSession, clock: ClockDep) -> Response:
    row = await _get_case(db, case_id, lock=True)
    await db.execute(delete(EvalCase).where(EvalCase.id == row.id))
    audit.record(
        db,
        ctx.user,
        AuditAction.EVALUATION_CASE_DELETED,
        AuditTarget.EVALUATION_CASE,
        row.id,
        {"kind": row.kind},
        at=clock.now(),
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- runs ----------------------------------------------------------------------------


async def _run_out(
    db: AsyncSession, rows: list[tuple[EvalRun, str | None]], *, with_results: bool
) -> list[RunOut]:
    results: dict[uuid.UUID, list[EvalResult]] = {}
    titles: dict[uuid.UUID, str] = {}
    if with_results and rows:
        found = (
            await db.execute(
                select(EvalResult)
                .where(EvalResult.run_id.in_([r.id for r, _ in rows]))
                .order_by(EvalResult.run_id, EvalResult.position)
            )
        ).scalars()
        for result in found:
            results.setdefault(result.run_id, []).append(result)
        ids = {
            uuid.UUID(item["document_id"])
            for items in results.values()
            for result in items
            for item in result.retrieved
        }
        if ids:
            # A document deleted or made personal since shows without its title.
            titles = {
                d: t
                for d, t in (
                    await db.execute(
                        select(Document.id, Document.title).where(
                            Document.id.in_(list(ids)), access.shared_live()
                        )
                    )
                ).all()
            }
    out: list[RunOut] = []
    for run, starter in rows:
        items: list[ResultOut] | None = None
        if with_results:
            items = [
                ResultOut(
                    case_id=r.case_id,
                    question=r.question,
                    kind=r.kind,  # type: ignore[arg-type]
                    hit_rank=r.hit_rank,
                    retrieved=[
                        RetrievedOut(
                            document_id=uuid.UUID(i["document_id"]),
                            title=titles[uuid.UUID(i["document_id"])],
                            score=i["score"],
                            reason=i["reason"],
                        )
                        # A document no longer live and shared is left out altogether.
                        for i in r.retrieved
                        if uuid.UUID(i["document_id"]) in titles
                    ],
                    passed=r.passed,
                )
                for r in results.get(run.id, [])
            ]
        out.append(
            RunOut(
                id=run.id,
                label=run.label,
                status=run.status,
                provider_id=run.provider_id,
                started_at=run.started_at,
                finished_at=run.finished_at,
                started_by=starter,
                settings=dict(run.settings),
                metrics=run.metrics,
                error=run.error,
                results=items,
            )
        )
    return out


def _runs_select() -> Any:
    return select(EvalRun, User.display_name).outerjoin(User, User.id == EvalRun.started_by)


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_run(body: RunCreate, ctx: Manager, db: DbSession, clock: ClockDep) -> RunOut:
    """Save the run and evaluate it in the background: poll ``GET /evaluation/runs/{id}``."""
    try:
        run, case_ids = await evaluation.create_run(
            db,
            label=body.label or None,
            provider_id=body.provider_id,
            case_ids=body.case_ids,
            started_by=ctx.user.id,
            now=clock.now(),
        )
    except EvaluationError as exc:
        raise _error(exc) from None
    audit.record(
        db,
        ctx.user,
        AuditAction.EVALUATION_RUN_STARTED,
        AuditTarget.EVALUATION_RUN,
        run.id,
        {"cases": len(case_ids), "provider": body.provider_id},
        at=clock.now(),
    )
    await db.commit()
    evaluation.manager.start(run.id, case_ids)
    return (await _run_out(db, [(run, ctx.user.display_name)], with_results=False))[0]


@router.get("/runs")
async def list_runs(ctx: Reader, db: DbSession, page: Pagination) -> RunList:
    total = (await db.execute(select(func.count()).select_from(EvalRun))).scalar_one()
    rows = (
        await db.execute(
            _runs_select()
            .order_by(EvalRun.started_at.desc(), EvalRun.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return RunList(
        items=await _run_out(db, [(r, n) for r, n in rows], with_results=False), total=int(total)
    )


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, ctx: Reader, db: DbSession) -> RunOut:
    row = (await db.execute(_runs_select().where(EvalRun.id == run_id))).one_or_none()
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "eval_run_not_found", "Run not found")
    return (await _run_out(db, [(row[0], row[1])], with_results=True))[0]
