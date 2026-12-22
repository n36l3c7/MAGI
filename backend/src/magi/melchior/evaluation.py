"""Retrieval evaluation: cases, the runner and its metrics, and the YAML exchange format.

A run evaluates retrieval only (no provider call, no tokens). It acts as a synthetic
reader of **live shared documents only**: ``SearchRequest.shared_only`` replaces the
user filter with ``access.shared_live()``, so nobody's personal document can match, and
the AT Field of the chosen provider is applied through ``provider_id``. Searches are
grouped by document: a result holds the best chunk of each of the first ten documents.

A case passes when:

- ``off_topic``: the search returns nothing. The search already drops semantic-only
  matches below ``MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY``, so that is "nothing above the
  relevance threshold";
- it has expected documents: one of them is among the ten documents;
- it has only expected phrases: the best chunk of one of the ten documents contains every
  phrase (case-insensitive); ``hit_rank`` is that document's rank.

Metrics are fractions in 0..1, overall and by kind: ``recall_at_5``, ``recall_at_10`` and
``mrr`` over the cases that expect something, ``off_topic_rejection`` over the off-topic
cases (``null`` where there is no such case).
"""

import asyncio
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, Self

import anyio.to_thread
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from magi.casper import instance_settings
from magi.melchior import access, search
from magi.melchior.embedding import get_runner, verify_model
from magi.melchior.eval_models import EvalCase, EvalCaseKind, EvalResult, EvalRun, EvalRunStatus
from magi.melchior.models import Chunk, Collection, Document

log = logging.getLogger(__name__)

RESULT_LIMIT = 10
MAX_CASES = 1000
MAX_YAML_BYTES = 1024 * 1024
YAML_VERSION = 1
CODE_EXPECTED_NOT_SHARED = "expected_document_not_shared"
CODE_COLLECTION_NOT_FOUND = "collection_not_found"
CODE_CASE_NOT_FOUND = "eval_case_not_found"
CODE_INVALID_CASE = "invalid_case"
CODE_INVALID_YAML = "invalid_yaml"
# A reader that is nobody: ``shared_only`` never consults it.
_NOBODY = uuid.UUID(int=0)


class EvaluationError(Exception):
    """A rule was not met. Carries the HTTP status, a machine code and a safe message."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


# --- cases ---------------------------------------------------------------------------

Kind = Literal["exact", "semantic", "entity", "off_topic"]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Notes = Annotated[str, StringConstraints(max_length=2000)]


def _unique[T](values: list[T]) -> list[T]:
    return list(dict.fromkeys(values))


class CaseBody(BaseModel):
    """A case as created, imported and exported."""

    model_config = ConfigDict(extra="forbid")

    question: Question
    kind: Kind
    collection_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    expected_document_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    expected_phrases: list[Phrase] = Field(default_factory=list, max_length=50)
    notes: Notes = ""
    enabled: bool = True

    @field_validator("collection_ids", "expected_document_ids", "expected_phrases")
    @classmethod
    def _no_repeats(cls, value: list[Any]) -> list[Any]:
        return _unique(value)

    @field_validator("notes", mode="before")
    @classmethod
    def _null_notes(cls, value: object) -> object:
        return "" if value is None else value

    @model_validator(mode="after")
    def _has_an_expectation(self) -> Self:
        expects = bool(self.expected_document_ids or self.expected_phrases)
        if self.kind == EvalCaseKind.OFF_TOPIC.value and expects:
            raise ValueError("an off_topic case expects nothing: no documents, no phrases")
        if self.kind != EvalCaseKind.OFF_TOPIC.value and not expects:
            raise ValueError("a case needs expected documents or expected phrases")
        return self


async def shared_live_ids(db: AsyncSession, ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    """Of ``ids``, the documents that exist, are live and shared."""
    if not ids:
        return set()
    found = await db.execute(
        select(Document.id).where(Document.id.in_(list(set(ids))), access.shared_live())
    )
    return set(found.scalars())


async def check_references(
    db: AsyncSession, collection_ids: Sequence[uuid.UUID], expected_ids: Sequence[uuid.UUID]
) -> None:
    """422 unless every collection exists and every expected document is a live shared
    one. A personal or unknown document gets the same code, so nothing is revealed."""
    wanted = set(collection_ids)
    if wanted:
        known = set(
            (await db.execute(select(Collection.id).where(Collection.id.in_(wanted)))).scalars()
        )
        if wanted - known:
            raise EvaluationError(422, CODE_COLLECTION_NOT_FOUND, "A collection does not exist")
    if set(expected_ids) - await shared_live_ids(db, expected_ids):
        raise EvaluationError(
            422,
            CODE_EXPECTED_NOT_SHARED,
            "Expected documents must be live shared documents",
        )


def case_values(body: CaseBody) -> dict[str, Any]:
    return {
        "question": body.question,
        "kind": body.kind,
        "collection_ids": list(body.collection_ids),
        "expected_document_ids": list(body.expected_document_ids),
        "expected_phrases": list(body.expected_phrases),
        "notes": body.notes or None,
        "enabled": body.enabled,
    }


def stored_fields(row: EvalCase) -> dict[str, Any]:
    """The stored case with the field names of ``CaseBody`` (stored ids as they are)."""
    return {
        "question": row.question,
        "kind": row.kind,
        "collection_ids": list(row.collection_ids),
        "expected_document_ids": list(row.expected_document_ids),
        "expected_phrases": list(row.expected_phrases),
        "notes": row.notes or "",
        "enabled": row.enabled,
    }


# --- YAML ----------------------------------------------------------------------------


def dump_cases(bodies: Sequence[CaseBody]) -> str:
    data = {
        "version": YAML_VERSION,
        "cases": [
            {
                "question": b.question,
                "kind": b.kind,
                "collection_ids": [str(c) for c in b.collection_ids],
                "expected_document_ids": [str(d) for d in b.expected_document_ids],
                "expected_phrases": list(b.expected_phrases),
                "notes": b.notes,
                "enabled": b.enabled,
            }
            for b in bodies
        ],
    }
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)


def _invalid(message: str) -> EvaluationError:
    return EvaluationError(422, CODE_INVALID_YAML, message)


def _parse_yaml(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid("The file is not UTF-8 text") from None
    try:
        # Anchors and aliases can expand a small file into a huge structure: refused.
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
                raise _invalid("Anchors and aliases are not allowed")
        return yaml.safe_load(text)
    except EvaluationError:
        raise
    except (yaml.YAMLError, RecursionError, ValueError):
        raise _invalid("The file is not valid YAML") from None


async def parse_cases(raw: bytes) -> list[CaseBody]:
    """Cases of a YAML document, all validated; one invalid entry refuses the file."""
    if len(raw) > MAX_YAML_BYTES:
        raise EvaluationError(413, "payload_too_large", "The file is too large")
    data = await anyio.to_thread.run_sync(_parse_yaml, raw)
    if not isinstance(data, Mapping) or set(data) - {"version", "cases"}:
        raise _invalid("Expected a mapping with `version` and `cases`")
    if data.get("version", YAML_VERSION) != YAML_VERSION:
        raise _invalid("Unsupported version")
    entries = data.get("cases")
    if not isinstance(entries, list):
        raise _invalid("`cases` must be a list")
    if len(entries) > MAX_CASES:
        raise _invalid(f"At most {MAX_CASES} cases")
    bodies: list[CaseBody] = []
    for position, entry in enumerate(entries, start=1):
        if not isinstance(entry, Mapping):
            raise _invalid(f"Case {position} is not a mapping")
        try:
            bodies.append(CaseBody.model_validate(dict(entry)))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"]) or "case"
            raise EvaluationError(
                422, CODE_INVALID_CASE, f"Case {position}: {where}: {first['msg']}"
            ) from None
    return bodies


# --- metrics -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Outcome:
    case_id: uuid.UUID | None
    question: str
    kind: str
    hit_rank: int | None
    retrieved: list[dict[str, Any]]
    passed: bool


def _fraction(hits: int, of: int) -> float | None:
    return round(hits / of, 4) if of else None


def _metrics_of(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    positive = [o for o in outcomes if o.kind != EvalCaseKind.OFF_TOPIC.value]
    off_topic = [o for o in outcomes if o.kind == EvalCaseKind.OFF_TOPIC.value]
    reciprocal = sum(1 / o.hit_rank for o in positive if o.hit_rank)
    return {
        "recall_at_5": _fraction(
            sum(1 for o in positive if o.hit_rank and o.hit_rank <= 5), len(positive)
        ),
        "recall_at_10": _fraction(
            sum(1 for o in positive if o.hit_rank and o.hit_rank <= 10), len(positive)
        ),
        "mrr": round(reciprocal / len(positive), 4) if positive else None,
        "off_topic_rejection": _fraction(sum(1 for o in off_topic if o.passed), len(off_topic)),
        "cases": len(outcomes),
    }


def compute_metrics(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    """``{overall, by_kind}`` of the outcomes of a run."""
    kinds = [k.value for k in EvalCaseKind]
    return {
        "overall": _metrics_of(outcomes),
        "by_kind": {
            kind: _metrics_of([o for o in outcomes if o.kind == kind])
            for kind in kinds
            if any(o.kind == kind for o in outcomes)
        },
    }


# --- running -------------------------------------------------------------------------


def settings_snapshot(provider_id: str | None) -> dict[str, Any]:
    s = instance_settings.effective()
    return {
        "provider_id": provider_id,
        "reader": "shared",
        "results_per_case": RESULT_LIMIT,
        "grouped_by_document": True,
        "rrf_k": s.search_rrf_k,
        "weight_exact": s.search_weight_exact,
        "weight_semantic": s.search_weight_semantic,
        "weight_entity": s.search_weight_entity,
        "branch_limit": s.search_branch_limit,
        "semantic_min_similarity": s.search_semantic_min_similarity,
        "embedding_model": s.embedding_model,
    }


async def create_run(
    db: AsyncSession,
    *,
    label: str | None,
    provider_id: str | None,
    case_ids: Sequence[uuid.UUID] | None,
    started_by: uuid.UUID | None,
    now: datetime,
) -> tuple[EvalRun, list[uuid.UUID]]:
    """Save a pending run and return it with the cases it will evaluate (the enabled ones,
    or the chosen ones). The caller commits, then starts it."""
    from magi.melchior import service

    if provider_id is not None:
        try:
            await service.validate_provider_ids(db, [provider_id])
        except service.MelchiorError as exc:
            raise EvaluationError(exc.status_code, exc.code, exc.message) from None
    stmt = select(EvalCase.id).order_by(EvalCase.created_at, EvalCase.id)
    if case_ids is not None:
        wanted = list(dict.fromkeys(case_ids))
        stmt = stmt.where(EvalCase.id.in_(wanted))
    else:
        stmt = stmt.where(EvalCase.enabled.is_(True))
    chosen = list((await db.execute(stmt)).scalars())
    if case_ids is not None and len(chosen) != len(set(case_ids)):
        raise EvaluationError(422, CODE_CASE_NOT_FOUND, "A case does not exist")
    if not chosen:
        raise EvaluationError(422, "no_cases", "There is no case to evaluate")
    running = await db.execute(
        select(EvalRun.id)
        .where(EvalRun.status.in_([EvalRunStatus.PENDING.value, EvalRunStatus.RUNNING.value]))
        .limit(1)
    )
    if running.first() is not None:
        raise EvaluationError(409, "run_in_progress", "Another run is still in progress")
    run = EvalRun(
        label=label,
        status=EvalRunStatus.PENDING.value,
        provider_id=provider_id,
        started_by=started_by,
        started_at=now,
        settings=settings_snapshot(provider_id),
    )
    db.add(run)
    try:
        await db.flush()
    except IntegrityError:
        # The partial unique index: another run started between the check and now.
        await db.rollback()
        raise EvaluationError(409, "run_in_progress", "Another run is still in progress") from None
    return run, chosen


async def _chunk_texts(db: AsyncSession, chunk_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not chunk_ids:
        return {}
    rows = await db.execute(
        select(Chunk.id, Chunk.content)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_(list(chunk_ids)), access.shared_live())
    )
    return {r[0]: r[1] for r in rows.all()}


async def _evaluate_case(
    maker: async_sessionmaker[AsyncSession], case: EvalCase, provider_id: str | None
) -> Outcome:
    runner = get_runner()
    vector: list[float] | None = None
    async with maker() as db:
        # Raises when the model does not match the index: the run then fails, it does not
        # silently skip the semantic branch.
        if await verify_model(db, runner.model_name, runner.dimension):
            vector = await runner.embed_query(case.question)
    async with maker() as db:
        hits = await search.search(
            db,
            search.SearchRequest(
                query=case.question,
                collection_ids=list(case.collection_ids) or None,
                provider_id=provider_id,
                limit=RESULT_LIMIT,
                group_by_document=True,
                shared_only=True,
            ),
            user_id=_NOBODY,
            include_shared=True,
            semantic=vector is not None,
            query_vector=vector,
        )
        texts: dict[uuid.UUID, str] = {}
        if case.expected_phrases and not case.expected_document_ids:
            texts = await _chunk_texts(db, [h.chunk_id for h in hits])
    retrieved = [
        {
            "document_id": str(h.document_id),
            "title": h.title,
            "score": h.score,
            "reason": h.reasons[0] if h.reasons else search.REASON_SEMANTIC,
        }
        for h in hits
    ]
    hit_rank: int | None = None
    if case.kind == EvalCaseKind.OFF_TOPIC.value:
        passed = not hits
    else:
        if case.expected_document_ids:
            expected = set(case.expected_document_ids)
            hit_rank = next((i for i, h in enumerate(hits, 1) if h.document_id in expected), None)
        else:
            phrases = [p.lower() for p in case.expected_phrases]
            hit_rank = next(
                (
                    i
                    for i, h in enumerate(hits, 1)
                    if all(p in texts.get(h.chunk_id, "").lower() for p in phrases)
                ),
                None,
            )
        passed = hit_rank is not None
    return Outcome(case.id, case.question, case.kind, hit_rank, retrieved, passed)


async def _finish(
    maker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    status: EvalRunStatus,
    error: str | None = None,
    metrics: dict[str, Any] | None = None,
    outcomes: Sequence[Outcome] = (),
) -> None:
    from magi.casper import notify

    async with maker() as db:
        # Only a run still pending or running is closed: one already marked failed (the
        # startup sweep) keeps its state and gets no results.
        closed = (
            await db.execute(
                update(EvalRun)
                .where(
                    EvalRun.id == run_id,
                    EvalRun.status.in_([EvalRunStatus.PENDING.value, EvalRunStatus.RUNNING.value]),
                )
                .values(
                    status=status.value,
                    error=error,
                    metrics=metrics,
                    finished_at=datetime.now(UTC),
                )
                .returning(EvalRun.started_by)
            )
        ).one_or_none()
        if closed is not None:
            starter = closed[0]
            if starter is not None:
                # Runs started through the API: their starter hears of the end.
                await notify.guarded(
                    db,
                    "evaluation.run_finished",
                    lambda: notify.evaluation_run_finished(db, run_id=run_id, starter_id=starter),
                )
            for position, o in enumerate(outcomes):
                db.add(
                    EvalResult(
                        run_id=run_id,
                        position=position,
                        case_id=o.case_id,
                        question=o.question,
                        kind=o.kind,
                        hit_rank=o.hit_rank,
                        passed=o.passed,
                        retrieved=o.retrieved,
                    )
                )
        await db.commit()


async def execute_run(
    run_id: uuid.UUID,
    case_ids: Sequence[uuid.UUID],
    *,
    maker: async_sessionmaker[AsyncSession] | None = None,
) -> EvalRun:
    """Run the evaluation and save its results. Ends ``done`` or ``failed``, whatever
    happens (a cancelled run is ``failed`` too)."""
    from magi.db import get_sessionmaker

    maker = maker or get_sessionmaker()
    outcomes: list[Outcome] = []
    try:
        async with maker() as db:
            await db.execute(
                update(EvalRun)
                .where(EvalRun.id == run_id)
                .values(status=EvalRunStatus.RUNNING.value)
            )
            run = (await db.execute(select(EvalRun).where(EvalRun.id == run_id))).scalar_one()
            provider_id = run.provider_id
            order = {cid: i for i, cid in enumerate(case_ids)}
            cases = sorted(
                (
                    await db.execute(select(EvalCase).where(EvalCase.id.in_(list(case_ids))))
                ).scalars(),
                key=lambda c: order[c.id],
            )
            await db.commit()
        for case in cases:
            outcomes.append(await _evaluate_case(maker, case, provider_id))
        await _finish(
            maker,
            run_id,
            status=EvalRunStatus.DONE,
            metrics=compute_metrics(outcomes),
            outcomes=outcomes,
        )
    except asyncio.CancelledError:
        await asyncio.shield(_finish(maker, run_id, status=EvalRunStatus.FAILED, error="cancelled"))
        raise
    except Exception as exc:
        log.warning("Evaluation run failed (%s)", type(exc).__name__)
        # Only the kind of failure is kept: messages may carry text from the database.
        await _finish(maker, run_id, status=EvalRunStatus.FAILED, error=type(exc).__name__)
    async with maker() as db:
        return (await db.execute(select(EvalRun).where(EvalRun.id == run_id))).scalar_one()


STALE_AFTER = timedelta(hours=1)


async def fail_stale_runs(
    maker: async_sessionmaker[AsyncSession] | None = None,
    *,
    older_than: timedelta = STALE_AFTER,
) -> int:
    """Close runs left ``pending`` or ``running`` by a process that stopped. Only runs
    started longer ago than ``older_than``: a run of another process that is still
    working is left alone."""
    from magi.db import get_sessionmaker

    maker = maker or get_sessionmaker()
    async with maker() as db:
        result = await db.execute(
            update(EvalRun)
            .where(
                EvalRun.status.in_([EvalRunStatus.PENDING.value, EvalRunStatus.RUNNING.value]),
                EvalRun.started_at < datetime.now(UTC) - older_than,
            )
            .values(
                status=EvalRunStatus.FAILED.value,
                error="interrupted",
                finished_at=datetime.now(UTC),
            )
        )
        await db.commit()
        return int(result.rowcount)  # type: ignore[attr-defined]


@dataclass
class RunManager:
    """Runs started by this process, as background tasks owned by it."""

    _tasks: set[asyncio.Task[EvalRun]] = field(default_factory=set)

    def start(self, run_id: uuid.UUID, case_ids: Sequence[uuid.UUID]) -> None:
        task = asyncio.get_running_loop().create_task(execute_run(run_id, case_ids))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def join(self) -> None:
        """Wait for the runs in progress."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def shutdown(self) -> None:
        """Stop the runs in progress (they end ``failed``)."""
        for task in list(self._tasks):
            task.cancel()
        await self.join()


manager = RunManager()
