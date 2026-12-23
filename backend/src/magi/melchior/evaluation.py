"""Evaluation: cases, the runner and its metrics, and the YAML exchange format.

A ``retrieval`` run makes no provider call and spends no tokens; an ``answer`` run also has
each case answered by a model and scored by a judge (``orchestrator.answer_eval``), and
stops (``stopped_budget``, keeping what is done) when a monthly budget runs out.

A run acts as a synthetic reader of **live shared documents only**:
``SearchRequest.shared_only`` replaces the user filter with ``access.shared_live()``, so
nobody's personal document can match, and the AT Field of the chosen provider is applied
through ``provider_id``. Searches are grouped by document: a result holds the best chunk
of each of the first ten documents.

A case passes when:

- ``off_topic``: the search returns nothing. The search already drops semantic-only
  matches below ``MAGI_SEARCH_SEMANTIC_MIN_SIMILARITY``, so that is "nothing above the
  relevance threshold";
- it has expected documents: one of them is among the ten documents;
- it has only expected phrases: the best chunk of one of the ten documents contains every
  phrase (case-insensitive); ``hit_rank`` is that document's rank.

Metrics are fractions in 0..1, overall and by kind: ``recall_at_5``, ``recall_at_10`` and
``mrr`` over the cases that expect something, ``off_topic_rejection`` over the off-topic
cases (``null`` where there is no such case). An ``answer`` run adds ``answer``: the mean
``faithfulness`` and ``coverage`` over the cases scored, and how many ended in each way.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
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
from magi.melchior import access, rerank, search
from magi.melchior.embedding import get_runner, verify_model
from magi.melchior.eval_models import (
    EvalCase,
    EvalCaseKind,
    EvalResult,
    EvalRun,
    EvalRunMode,
    EvalRunStatus,
    JudgeStatus,
)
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
# Cases take four levels.
MAX_YAML_DEPTH = 20
# A reader that is nobody: ``shared_only`` never consults it.
NOBODY = uuid.UUID(int=0)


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
Fact = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Mode = Literal["retrieval", "answer"]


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
    # Answer runs only: statements a good answer contains, and notes for the judge.
    expected_facts: list[Fact] = Field(default_factory=list, max_length=30)
    expected_answer_notes: Notes = ""

    @field_validator(
        "collection_ids", "expected_document_ids", "expected_phrases", "expected_facts"
    )
    @classmethod
    def _no_repeats(cls, value: list[Any]) -> list[Any]:
        return _unique(value)

    @field_validator("notes", "expected_answer_notes", mode="before")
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
        "expected_facts": list(body.expected_facts),
        "expected_answer_notes": body.expected_answer_notes or None,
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
        "expected_facts": list(row.expected_facts),
        "expected_answer_notes": row.expected_answer_notes or "",
    }


def shown_fields(row: EvalCase, live: Set[uuid.UUID]) -> tuple[dict[str, Any], bool]:
    """The case for a reader or an export, and whether its facts and notes were held back:
    expected documents that are not ``live`` and shared any more are left out, and so is the
    text that restates them."""
    fields = stored_fields(row)
    shown = [d for d in row.expected_document_ids if d in live]
    withheld = len(shown) < len(row.expected_document_ids) and bool(
        row.expected_facts or row.expected_answer_notes
    )
    fields["expected_document_ids"] = shown
    if withheld:
        fields |= {"expected_facts": [], "expected_answer_notes": ""}
    return fields, withheld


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
                # Only when set: a file without them is also read by older versions.
                **({"expected_facts": list(b.expected_facts)} if b.expected_facts else {}),
                **(
                    {"expected_answer_notes": b.expected_answer_notes}
                    if b.expected_answer_notes
                    else {}
                ),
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
        # So is deep nesting, which the parser takes minutes to read: here it stops at once.
        depth = 0
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > MAX_YAML_DEPTH:
                    raise _invalid("The file is nested too deeply")
            elif isinstance(event, yaml.CollectionEndEvent):
                depth -= 1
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
class AnswerPlan:
    """The models of an ``answer`` run."""

    provider_id: str
    model: str
    judge_provider: str
    judge_model: str


@dataclass(slots=True)
class AnswerOutcome:
    answer: str | None = None
    answer_error: str | None = None
    judge_status: JudgeStatus | None = None
    faithfulness: float | None = None
    faithfulness_reason: str | None = None
    coverage: float | None = None
    coverage_reason: str | None = None
    # Documents behind the answer and the judge's reasons.
    document_ids: list[uuid.UUID] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Outcome:
    case_id: uuid.UUID | None
    question: str
    kind: str
    hit_rank: int | None
    retrieved: list[dict[str, Any]]
    passed: bool
    answer: AnswerOutcome | None = None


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


def _mean(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _answer_metrics(answers: Sequence[AnswerOutcome]) -> dict[str, Any]:
    def ended(status: JudgeStatus) -> int:
        return sum(1 for a in answers if a.judge_status is status)

    return {
        "faithfulness": _mean([a.faithfulness for a in answers if a.faithfulness is not None]),
        "coverage": _mean([a.coverage for a in answers if a.coverage is not None]),
        "judged": ended(JudgeStatus.JUDGED),
        "judge_partial": ended(JudgeStatus.PARTIAL),
        "judge_skipped": ended(JudgeStatus.SKIPPED),
        "judge_failed": ended(JudgeStatus.FAILED),
        "answer_errors": sum(1 for a in answers if a.answer_error is not None),
    }


def compute_metrics(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    """``{overall, by_kind}`` of the outcomes of a run, and ``answer`` for an answer run."""
    kinds = [k.value for k in EvalCaseKind]
    answers = [o.answer for o in outcomes if o.answer is not None]
    return {
        **({"answer": _answer_metrics(answers)} if answers else {}),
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
        "rerank": rerank.snapshot(),
    }


def audit_details(run: EvalRun, cases: int) -> dict[str, Any]:
    """What the audit log keeps of a started run."""
    details: dict[str, Any] = {"cases": cases, "provider": run.provider_id, "mode": run.mode}
    if run.mode == EvalRunMode.ANSWER.value:
        details |= {
            "model": run.model,
            "judge_provider": run.judge_provider,
            "judge_model": run.judge_model,
        }
    return details


async def create_run(
    db: AsyncSession,
    *,
    label: str | None,
    provider_id: str | None,
    case_ids: Sequence[uuid.UUID] | None,
    started_by: uuid.UUID | None,
    now: datetime,
    mode: Mode = "retrieval",
    model: str | None = None,
) -> tuple[EvalRun, list[uuid.UUID]]:
    """Save a pending run and return it with the cases it will evaluate (the enabled ones,
    or the chosen ones). The caller commits, then starts it."""
    from magi.melchior import service
    from magi.orchestrator import answer_eval

    if mode == EvalRunMode.RETRIEVAL.value and model is not None:
        raise EvaluationError(422, "model_not_used", "A retrieval run uses no model")
    if provider_id is not None:
        try:
            await service.validate_provider_ids(db, [provider_id])
        except service.MelchiorError as exc:
            raise EvaluationError(exc.status_code, exc.code, exc.message) from None
    plan: AnswerPlan | None = None
    if mode == EvalRunMode.ANSWER.value:
        plan = await answer_eval.plan(db, provider_id, model)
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
        mode=mode,
        model=model,
        judge_provider=plan.judge_provider if plan else None,
        judge_model=plan.judge_model if plan else None,
        steps={"cases": len(chosen), "search": 0, "answer": 0, "judge": 0, "save": 0},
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
    maker: async_sessionmaker[AsyncSession],
    case: EvalCase,
    provider_id: str | None,
    rerank_used: list[bool],
) -> tuple[Outcome, list[float] | None]:
    """The retrieval outcome of a case, and the embedding of its question. Appends to
    ``rerank_used`` whether the second stage ordered the results."""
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
                limit=rerank.candidates(RESULT_LIMIT),
                group_by_document=True,
                shared_only=True,
            ),
            user_id=NOBODY,
            include_shared=True,
            semantic=vector is not None,
            query_vector=vector,
        )
    if hits:
        ranked = await rerank.rerank(case.question, hits, RESULT_LIMIT, patient=True)
        hits = ranked.hits
        rerank_used.append(ranked.applied)
    async with maker() as db:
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
    return Outcome(case.id, case.question, case.kind, hit_rank, retrieved, passed), vector


def _answer_columns(answer: AnswerOutcome | None) -> dict[str, Any]:
    if answer is None:
        return {}
    return {
        "answer": answer.answer,
        "answer_error": answer.answer_error,
        "judge_status": answer.judge_status.value if answer.judge_status else None,
        "faithfulness": answer.faithfulness,
        "faithfulness_reason": answer.faithfulness_reason,
        "coverage": answer.coverage,
        "coverage_reason": answer.coverage_reason,
        "answer_document_ids": list(answer.document_ids),
    }


# --- progress ------------------------------------------------------------------------

StepStatus = Literal["pending", "running", "done", "failed", "stopped"]
# Progress is announced at most this often; the end of a run always is.
ANNOUNCE_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class Step:
    key: str
    status: StepStatus
    done: int
    total: int


def run_steps(run: EvalRun) -> list[Step]:
    """The steps of a run and where each one is. Empty for runs made before steps were
    counted."""
    counts = run.steps
    if not counts:
        return []
    cases = counts["cases"]
    keys = ["search", "answer", "judge"] if run.mode == EvalRunMode.ANSWER.value else ["search"]
    totals = [(key, cases) for key in keys] + [("save", 1)]
    live = run.status in (EvalRunStatus.PENDING.value, EvalRunStatus.RUNNING.value)
    steps: list[Step] = []
    before: int | None = None
    stopped = False
    for key, total in totals:
        done = counts.get(key, 0)
        status: StepStatus = "pending"
        if done >= total:
            status = "done"
        elif live:
            started = run.status == EvalRunStatus.RUNNING.value and (
                before is None or before > done
            )
            # Saving waits for every case.
            if key == "save":
                started = all(s.status == "done" for s in steps)
            status = "running" if started else "pending"
        elif not stopped:
            stopped = True
            status = "stopped" if run.status == EvalRunStatus.STOPPED_BUDGET.value else "failed"
        steps.append(Step(key, status, done, total))
        before = done
    return steps


class _Progress:
    def __init__(
        self, maker: async_sessionmaker[AsyncSession], run_id: uuid.UUID, cases: int
    ) -> None:
        self.maker, self.run_id = maker, run_id
        self.counts = {"cases": cases, "search": 0, "answer": 0, "judge": 0, "save": 0}
        self._announced = 0.0

    async def advance(self, *keys: str) -> None:
        """One more case through ``keys``. Never fails the run."""
        for key in keys:
            self.counts[key] += 1
        try:
            async with self.maker() as db:
                await db.execute(
                    update(EvalRun)
                    .where(
                        EvalRun.id == self.run_id,
                        EvalRun.status == EvalRunStatus.RUNNING.value,
                    )
                    .values(steps=dict(self.counts))
                )
                await db.commit()
        except Exception as exc:
            log.warning("Progress of an evaluation run not saved (%s)", type(exc).__name__)
            return
        if time.monotonic() - self._announced >= ANNOUNCE_SECONDS:
            self._announced = time.monotonic()
            _announce(self.run_id)


def _announce(run_id: uuid.UUID) -> None:
    """Tell open notification streams, here and in the other processes: an id only."""
    from magi.casper import notification_stream

    notification_stream.run_progressed(run_id)


async def _finish(
    maker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    status: EvalRunStatus,
    error: str | None = None,
    metrics: dict[str, Any] | None = None,
    outcomes: Sequence[Outcome] = (),
    settings: dict[str, Any] | None = None,
    steps: dict[str, int] | None = None,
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
                    **({"settings": settings} if settings is not None else {}),
                    **({"steps": steps} if steps is not None else {}),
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
                        **_answer_columns(o.answer),
                    )
                )
        await db.commit()
    _announce(run_id)


async def execute_run(
    run_id: uuid.UUID,
    case_ids: Sequence[uuid.UUID],
    *,
    maker: async_sessionmaker[AsyncSession] | None = None,
) -> EvalRun:
    """Run the evaluation and save its results. Ends ``done``, ``stopped_budget`` (with the
    results so far) or ``failed``, whatever happens (a cancelled run is ``failed`` too)."""
    from magi.casper.budget import CODE_BUDGET_EXCEEDED, BudgetExceeded
    from magi.db import get_sessionmaker
    from magi.orchestrator import answer_eval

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
            provider_id, started_by, settings = run.provider_id, run.started_by, run.settings
            plan: AnswerPlan | None = None
            if run.mode == EvalRunMode.ANSWER.value:
                plan = AnswerPlan(
                    run.provider_id or "",
                    run.model or "",
                    run.judge_provider or "",
                    run.judge_model or "",
                )
            order = {cid: i for i, cid in enumerate(case_ids)}
            cases = sorted(
                (
                    await db.execute(select(EvalCase).where(EvalCase.id.in_(list(case_ids))))
                ).scalars(),
                key=lambda c: order[c.id],
            )
            await db.commit()
        status, error = EvalRunStatus.DONE, None
        rerank_used: list[bool] = []
        progress = _Progress(maker, run_id, len(cases))
        _announce(run_id)
        for case in cases:
            outcome, vector = await _evaluate_case(maker, case, provider_id, rerank_used)
            await progress.advance("search")
            if plan is None:
                outcomes.append(outcome)
                continue
            answer = AnswerOutcome()
            try:
                await answer_eval.evaluate(
                    case,
                    vector,
                    plan,
                    answer,
                    started_by,
                    answered=lambda: progress.advance("answer"),
                )
            except BudgetExceeded:
                # An answer already paid for is kept, without its scores.
                if answer.answer is not None:
                    outcomes.append(replace(outcome, answer=answer))
                status, error = EvalRunStatus.STOPPED_BUDGET, CODE_BUDGET_EXCEEDED
                break
            # A case that got no answer is through both steps all the same.
            if answer.answer is None:
                await progress.advance("answer", "judge")
            else:
                await progress.advance("judge")
            outcomes.append(replace(outcome, answer=answer))
        # What really happened, next to what was configured: searches the second stage
        # could not order (its model missing or too slow).
        settings = {
            **settings,
            "rerank": {**settings.get("rerank", {}), "fallbacks": rerank_used.count(False)}
            if settings.get("rerank", {}).get("enabled")
            else settings.get("rerank"),
        }
        await _finish(
            maker,
            run_id,
            status=status,
            error=error,
            metrics=compute_metrics(outcomes),
            outcomes=outcomes,
            settings=settings,
            steps={**progress.counts, "save": 1},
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
