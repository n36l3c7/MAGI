"""The steps and tool calls of an answer as one reader may see them.

The one place that turns ``orchestrator.runs`` into what leaves the server: the API, the live
channel and the exports all use it. Two rules, on top of who may read the answer (which the
callers check: what the model wrote, its arguments included, follows the answer):

- the result, the summary and the arguments of a call are shown only to who may read, now,
  every document behind it and holds the permission of the tool; anybody else learns that
  there was a call and that it is withheld;
- a document is named only to who may read it.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.schemas import AskerOut
from magi.integrations.models import NIK
from magi.integrations.views import ResultView
from magi.melchior.models import Document
from magi.orchestrator import prompt, queries, runs, store
from magi.orchestrator.models import SessionVerdict, ToolCallRecord
from magi.orchestrator.pipeline import TLP_SEVERITY
from magi.orchestrator.queries import Viewer
from magi.orchestrator.runs import RunState
from magi.orchestrator.tools import BUILTIN, SEPARATOR

ToolKindName = Literal["read", "write", "interaction"]
CallStatusName = Literal[
    "running",
    "awaiting_confirmation",
    "awaiting_answer",
    "approved",
    "denied",
    "done",
    "failed",
    "cancelled",
    "effect_unknown",
]
DecisionName = Literal[
    "once", "session", "deny", "expired", "safe", "remembered", "answer", "playbook"
]
LimitName = Literal["steps", "time", "context", "loop", "budget", "tokens", "waiting"]
ToolsName = Literal["available", "unsupported"]


class QuestionOut(BaseModel):
    question: str
    options: list[str]


class CallVersionOut(BaseModel):
    id: uuid.UUID
    number: int


class CallDocumentOut(BaseModel):
    id: uuid.UUID
    title: str
    tlp: str
    # The version that was read. None: the tool did not say, or it is gone.
    version: CallVersionOut | None = None


class HttpTargetOut(BaseModel):
    method: str
    # As it was sent; until then with the parameters in braces, whose values are in the arguments.
    path: str


class ToolCallOut(BaseModel):
    id: uuid.UUID
    step: int
    ordinal: int
    tool: str
    title: str
    kind: ToolKindName
    # Confirmed call by call: not for the rest of the session.
    destructive: bool = False
    status: CallStatusName
    # The caller may not read a document behind the result, or does not hold the permission
    # of the tool: arguments, summary and result are left out.
    withheld: bool = False
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Of the arguments as stored: sent back with a decision.
    arguments_hash: str
    question: QuestionOut | None = None
    summary: str = ""
    # As people read it. None in lists and live events that do not carry results.
    result: str | None = None
    truncated: bool = False
    error: str | None = None
    # The strictest of the result's own and of the documents behind it.
    tlp: str | None = None
    at_field_blocked: bool = False
    # Where the caller finds it in the system it came from.
    web_url: str | None = None
    # The request behind the call, for a tool that is one to another system: what will really be
    # called, whatever its title says.
    http: HttpTargetOut | None = None
    # Who offers the tool: ``nik``, ``builtin`` or another source. None: there is no such tool.
    source: str | None = None
    # The request to Nik, for its calls. Omitted like the arguments.
    operation: HttpTargetOut | None = None
    # The result structured, for the calls of Nik that have one. Omitted exactly when
    # ``result`` is.
    result_view: ResultView | None = None
    documents: list[CallDocumentOut] = Field(default_factory=list)
    # ``playbook``: a question answered by a playbook; ``decided_by`` is null.
    decision: DecisionName | None = None
    # The note of a refusal, or the reply to a question.
    decision_note: str | None = None
    decided_by: AskerOut | None = None
    requested_at: datetime
    expires_at: datetime | None = None
    decided_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class StepOut(BaseModel):
    step: int
    status: Literal["running", "complete", "error", "cancelled"]
    # What the model wrote in the step. The text of the last one is the answer.
    text: str
    # The server stopped while the step was written: it was made again as the next one.
    interrupted: bool = False
    # The model was told to conclude (a limit).
    closing: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    started_at: datetime
    completed_at: datetime | None = None
    calls: list[ToolCallOut] = Field(default_factory=list)


class VerdictOut(BaseModel):
    id: uuid.UUID
    origin: Literal["model", "person"]
    # The answer that set it, and the step. None: a person did.
    message_id: uuid.UUID | None
    step: int | None
    verdict: Literal["false_positive", "undetermined", "true_positive"]
    confidence: int
    severity: Literal["low", "medium", "high", "critical"]
    # Who set it, or whose answer did.
    set_by: AskerOut | None
    created_at: datetime


def person_out(user_id: uuid.UUID | None, people: dict[Any, store.Person]) -> AskerOut | None:
    if user_id is None:
        return None
    person = people.get(user_id, store.Person())
    return AskerOut(id=user_id, display_name=person.display_name, deleted=person.deleted)


async def _documents(
    db: AsyncSession, document_ids: Iterable[uuid.UUID], viewer: Viewer
) -> dict[uuid.UUID, CallDocumentOut]:
    readable = await queries.readable_documents(db, list(document_ids), viewer)
    if not readable:
        return {}
    # access: authorized — ids that ``readable_documents`` just admitted for the viewer
    rows = await db.execute(
        select(Document.id, Document.title, Document.tlp).where(Document.id.in_(readable))
    )
    return {row[0]: CallDocumentOut(id=row[0], title=row[1], tlp=row[2]) for row in rows.all()}


def _strictest(levels: Iterable[str | None]) -> str | None:
    known = [level for level in levels if level in TLP_SEVERITY]
    return min(known, key=TLP_SEVERITY.index) if known else None


def _of_version(
    document: CallDocumentOut, version: tuple[uuid.UUID, int] | None
) -> CallDocumentOut:
    if version is None:
        return document
    read = CallVersionOut(id=version[0], number=version[1])
    return document.model_copy(update={"version": read})


_VIEW: TypeAdapter[ResultView] = TypeAdapter(ResultView)


def _source(row: ToolCallRecord) -> str | None:
    if row.tool.startswith(NIK + SEPARATOR):
        return NIK
    if not row.permission:  # there is no such tool
        return None
    source, found, _ = row.tool.partition(SEPARATOR)
    return source if found else BUILTIN


def _call(
    call: runs.CallState,
    documents: dict[uuid.UUID, CallDocumentOut],
    people: dict[Any, store.Person],
    results: bool,
    viewer: Viewer,
) -> ToolCallOut:
    row: ToolCallRecord = call.row
    shown = sorted(
        (_of_version(documents[d], v) for d, v in call.documents.items() if d in documents),
        key=lambda d: (d.title, str(d.id)),
    )
    withheld = len(shown) != len(call.documents) or not runs.may_see(row, viewer)
    out = ToolCallOut(
        id=row.id,
        step=row.step,
        ordinal=row.ordinal,
        tool=row.tool,
        title=row.title,
        kind=row.kind,  # type: ignore[arg-type]  # database checked, like the ones below
        destructive=row.destructive,
        status=row.status,  # type: ignore[arg-type]
        source=_source(row),
        withheld=withheld,
        arguments_hash="" if withheld else row.arguments_hash,
        error=row.error,
        at_field_blocked=row.at_field_blocked,
        documents=shown,
        decision=row.decision,  # type: ignore[arg-type]
        decision_note=row.decision_note,
        decided_by=person_out(row.decided_by, people),
        requested_at=row.requested_at,
        expires_at=row.expires_at,
        decided_at=row.decided_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
    )
    if withheld:
        return out
    http = (
        None
        if row.http_method is None
        else HttpTargetOut(method=row.http_method, path=row.http_path or row.http_template or "")
    )
    view = row.result_view if results else None
    return out.model_copy(
        update={
            "arguments": row.arguments,
            "question": None if row.question is None else QuestionOut(**row.question),
            "summary": row.summary,
            "result": prompt.plain_result(row.result_text) if results else None,
            "truncated": row.truncated,
            "web_url": row.web_url,
            "http": http,
            "operation": http if out.source == NIK else None,
            "result_view": None if view is None else _VIEW.validate_python(view),
            "tlp": _strictest([row.result_tlp, *(d.tlp for d in shown)]),
        }
    )


async def steps_out(
    db: AsyncSession, states: Sequence[RunState], viewer: Viewer, *, results: bool
) -> list[list[StepOut]]:
    """The steps of each answer for ``viewer``, who may read those answers."""
    calls = [call for state in states for step in state.steps for call in step.calls]
    documents = await _documents(db, {d for c in calls for d in c.documents}, viewer)
    people = await store.people_of(db, [c.row.decided_by for c in calls])
    return [
        [
            StepOut(
                step=step.row.step,
                status=step.row.status,  # type: ignore[arg-type]  # database checked
                text=step.row.text,
                interrupted=step.row.error_kind == store.ERROR_INTERRUPTED,
                closing=step.row.tool_choice == "none",
                input_tokens=step.row.input_tokens,
                output_tokens=step.row.output_tokens,
                reasoning_tokens=step.row.reasoning_tokens,
                started_at=step.row.started_at,
                completed_at=step.row.completed_at,
                calls=[_call(call, documents, people, results, viewer) for call in step.calls],
            )
            for step in state.steps
        ]
        for state in states
    ]


async def verdicts_out(db: AsyncSession, rows: Sequence[SessionVerdict]) -> list[VerdictOut]:
    """Verdicts of people, and of answers the reader may read."""
    people = await store.people_of(db, [row.set_by for row in rows])
    return [
        VerdictOut(
            id=row.id,
            origin="person" if row.message_id is None else "model",
            message_id=row.message_id,
            step=row.step,
            verdict=row.verdict,  # type: ignore[arg-type]  # database checked
            confidence=row.confidence,
            severity=row.severity,  # type: ignore[arg-type]
            set_by=person_out(row.set_by, people),
            created_at=row.created_at,
        )
        for row in rows
    ]
