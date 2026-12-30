"""What an answer needs to go on after the process that wrote it stopped.

Kept while it runs, in the transactions that write its steps:

- ``message_runs.input``: whose rights it runs with, at most which (``open_run``);
- ``message_runs.checkpoint``: the context its first step was sent, exactly as it was
  (``save_base``), written with its provenance before the provider is called;
- ``message_steps.model_turn``: the calls a step made and the turn as the provider wrote it,
  written when the step ends (``model_turn``);
- ``tool_calls.found``: the sources a result added to the context, written with the result.

The rest is read from the columns people are shown: the text of the steps, ``result_text``,
statuses and times. ``restore`` puts them together: the messages the next step is sent are those
an uninterrupted run would have sent. An answer without a finished step has nothing to restore:
its context is assembled again.

These copies follow the rules of the saved contexts (``MessageContext``): no route returns them,
they go with the answer, and whatever erases a document, a file or a name from the saved contexts
erases them (``forget``). An answer whose context is gone cannot be resumed.
"""

import json
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from sqlalchemy import ColumnElement, not_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from magi.balthasar.types import ChatMessage, ProviderPayload, ToolCall, ToolResult, Usage
from magi.casper.api_keys import KeyRef
from magi.casper.models import Message, RunLimit
from magi.melchior import access
from magi.melchior.models import Document
from magi.orchestrator import attachments, queries, tool_provenance
from magi.orchestrator.context import (
    Assembly,
    AttachedFile,
    Item,
    Passage,
    SentFile,
    Summary,
)
from magi.orchestrator.history import estimate_tokens
from magi.orchestrator.models import (
    CallStatus,
    MessageProvenance,
    MessageRun,
    MessageStep,
    MessageToolProvenance,
    StepStatus,
    ToolCallDocument,
    ToolCallRecord,
    ToolKind,
)
from magi.orchestrator.pipeline import PreparedContext, Retrieval, TurnInput
from magi.orchestrator.tools import Tool

# Refusals of calls that never got as far as being counted as made.
_NOT_COUNTED = ("too_many_calls", "unknown_tool", "invalid_arguments", "unknown_operation")


class NotResumable(Exception):
    """What the next step would be built from is gone."""


def message_tokens(messages: Sequence[ChatMessage]) -> int:
    return sum(
        estimate_tokens(m.content)
        + sum(estimate_tokens(str(c.arguments)) for c in m.tool_calls)
        + sum(estimate_tokens(r.content) for r in m.tool_results)
        for m in messages
    )


# --- saving --------------------------------------------------------------------------


def open_run(
    db: AsyncSession,
    message_id: uuid.UUID,
    claim_id: uuid.UUID,
    instance_id: uuid.UUID,
    inp: Mapping[str, Any],
) -> None:
    """Record, with the question, which process writes its answer (the caller's transaction)."""
    db.add(
        MessageRun(
            message_id=message_id, claim_id=claim_id, instance_id=instance_id, input=dict(inp)
        )
    )


def asked_with(
    *,
    asker_id: uuid.UUID,
    include_shared: bool,
    session_shared: bool,
    api_key: KeyRef | None,
    max_tokens: int,
    max_steps: int | None,
    vision: bool | None,
) -> dict[str, Any]:
    """``MessageRun.input``."""
    return {
        "asker_id": str(asker_id),
        "include_shared": include_shared,
        "session_shared": session_shared,
        "api_key": None
        if api_key is None
        else {
            "id": str(api_key.id),
            "public_id": api_key.public_id,
            "acting": api_key.acting,
        },
        "max_tokens": max_tokens,
        "max_steps": max_steps,
        "vision": vision,
    }


def key_of(saved: Mapping[str, Any]) -> KeyRef | None:
    key = saved["api_key"]
    return None if key is None else KeyRef(uuid.UUID(key["id"]), key["public_id"], key["acting"])


def _item(item: Item) -> dict[str, Any]:
    saved = asdict(item)
    # The text as sent is ``content``.
    saved["passage"]["text"] = ""
    return saved


def dump_items(items: Sequence[Item]) -> str | None:
    return json.dumps([_item(i) for i in items], default=str) if items else None


def _base(prepared: PreparedContext) -> str:
    assembly, retrieval = prepared.assembly, prepared.retrieval
    return json.dumps(
        {
            "budget": assembly.budget,
            "system": assembly.system,
            "user_turn": assembly.user_turn,
            "history": [[m.role, m.content] for m in assembly.history],
            "items": [_item(i) for i in assembly.items],
            "history_message_ids": assembly.history_message_ids,
            "composition": assembly.composition,
            "history_allowance": assembly.history_allowance,
            "summary": None
            if assembly.summary is None
            else {
                "id": assembly.summary.id,
                "text": assembly.summary.text,
                "answer_ids": sorted(assembly.summary.answer_ids, key=str),
            },
            "files": [{**asdict(f), "file": _file(f.file)} for f in assembly.files],
            "images": {i: [_file(f) for f in files] for i, files in assembly.images.items()},
            "search_query": retrieval.search_query,
            "warnings": retrieval.warnings,
            "at_field_excluded": retrieval.at_field_excluded,
            "retrieved": [p.document_id for p in retrieval.retrieved],
            "tools": [tool.declaration() for tool in retrieval.tools],
            "tool_tokens": retrieval.tool_tokens,
        },
        default=str,
    )


def _file(file: AttachedFile) -> dict[str, Any]:
    return asdict(replace(file, text=None))


async def lock_documents(db: AsyncSession, prepared: PreparedContext) -> bool:
    """Lock the documents behind a context until the commit: a deletion waits, and then finds
    what is saved here. Before the answer is locked, as a deletion does. Whether everything it
    quotes is still there."""
    quoted = {item.passage.document_id for item in prepared.assembly.items}
    # access: internal — ids of the documents the model is given; nothing is read
    held = await db.execute(
        select(Document.id)
        .where(Document.id.in_(quoted | prepared.provenance), not_(access.emptied_document()))
        .order_by(Document.id)
        .with_for_update(read=True, key_share=True)
    )
    return quoted <= set(held.scalars())


async def save_base(db: AsyncSession, message_id: uuid.UUID, prepared: PreparedContext) -> None:
    """Keep the context the answer starts from (the caller's transaction, which records its
    provenance first, and has locked its documents)."""
    await db.execute(
        update(MessageRun)
        .where(MessageRun.message_id == message_id)
        .values(checkpoint=_base(prepared))
    )


def model_turn(calls: Sequence[ToolCall], payload: ProviderPayload | None) -> str:
    """``MessageStep.model_turn``. Text, not JSONB: what a model writes may hold what JSONB
    refuses, and the order of the keys is part of it."""
    return json.dumps(
        {
            "calls": [asdict(c) for c in calls],
            "payload": None if payload is None else {"kind": payload.kind, "data": payload.data},
        }
    )


async def forget(db: AsyncSession, *conditions: ColumnElement[bool]) -> None:
    """Erase the saved context of the answers (``Message``) that meet ``conditions``: something
    it quotes is erased. One that runs goes on; it cannot be resumed from its steps."""
    # Locked like whoever writes them does (``store.hold``): the answer first.
    found = await db.execute(
        select(Message.id)
        .join(MessageRun, MessageRun.message_id == Message.id)
        .where(*conditions)
        .order_by(Message.id)
        .with_for_update(of=Message, key_share=True)
    )
    if not (answers := list(found.scalars())):
        return
    await db.execute(
        update(MessageRun).where(MessageRun.message_id.in_(answers)).values(checkpoint=None)
    )
    await db.execute(
        update(MessageStep)
        .where(MessageStep.message_id.in_(answers), MessageStep.model_turn.is_not(None))
        .values(model_turn=None)
    )
    # access: internal — erases copies of sources, nothing is read
    await db.execute(
        update(ToolCallRecord)
        .where(ToolCallRecord.message_id.in_(answers), ToolCallRecord.found.is_not(None))
        .values(found=None)
    )


async def forget_documents(db: AsyncSession, document_ids: set[uuid.UUID]) -> None:
    """``forget`` for the answers made from any of these documents."""
    # access: internal — documents being erased, by id; nothing is read
    behind = select(MessageProvenance.message_id).where(
        MessageProvenance.document_id.in_(document_ids)
    )
    await forget(db, Message.id.in_(behind))


# --- restoring -----------------------------------------------------------------------


@dataclass(slots=True)
class Calls:
    """What the calls so far leave to the ones to come (``ToolRunner``)."""

    documents: set[uuid.UUID] = field(default_factory=set)
    restricted: set[uuid.UUID] = field(default_factory=set)
    blocked: dict[str, str] = field(default_factory=dict)
    seen: Counter[tuple[str, str]] = field(default_factory=Counter)
    questions: int = 0
    looping: bool = False
    # Seconds the run waited for people, without the calls that still wait.
    waited: float = 0.0


@dataclass(slots=True)
class Last:
    """The last finished step: its calls are carried out as far as they are not."""

    step: int
    turn: ChatMessage
    known: dict[int, ToolCallRecord]


@dataclass(slots=True)
class Resumed:
    # The number of the next step, and how many before it never finished.
    step: int = 1
    unfinished: int = 0
    # None: no step finished, the answer starts again.
    prepared: PreparedContext | None = None
    # The turns before ``last``.
    added: list[ChatMessage] = field(default_factory=list)
    last: Last | None = None
    calls: Calls = field(default_factory=Calls)
    spent: list[Usage] = field(default_factory=list)
    tokens: int = 0
    # Seconds of work, waiting left out.
    active: float = 0.0
    # The limit a step that did not finish was told to conclude at.
    limit: RunLimit | None = None
    usage_event: uuid.UUID | None = None
    # Every document recorded behind the answer so far.
    provenance: frozenset[uuid.UUID] = frozenset()


def _uuid(value: Any) -> uuid.UUID | None:
    return None if value is None else uuid.UUID(value)


def _load_item(saved: dict[str, Any]) -> Item:
    passage = saved["passage"]
    return Item(
        **{
            **saved,
            "passage": Passage(
                **{
                    **passage,
                    "document_id": uuid.UUID(passage["document_id"]),
                    "version_id": uuid.UUID(passage["version_id"]),
                    "collection_id": uuid.UUID(passage["collection_id"]),
                    "chunk_id": _uuid(passage["chunk_id"]),
                    "reasons": tuple(passage["reasons"]),
                }
            ),
        }
    )


def _load_file(saved: dict[str, Any]) -> AttachedFile:
    return AttachedFile(**{**saved, "id": uuid.UUID(saved["id"])})


def _tools(declared: Sequence[dict[str, Any]], now: Sequence[Tool]) -> tuple[Tool, ...]:
    """The tools as they were declared: the model is sent the same request. Whether one may
    still be used, and as what, is read again at each call."""
    known = {t.name: t for t in now}
    gone = Tool(
        name="gone", description="", parameters={}, kind=ToolKind.READ, permission="", handler=None
    )
    return tuple(
        replace(
            known.get(d["name"], gone),
            name=d["name"],
            description=d["description"],
            parameters=d["parameters"],
        )
        for d in declared
    )


async def _load_base(
    db: AsyncSession, inp: TurnInput, saved: dict[str, Any], tools: Sequence[Tool]
) -> PreparedContext:
    summary = saved["summary"]
    assembly = Assembly(
        budget=saved["budget"],
        system=saved["system"],
        user_turn=saved["user_turn"],
        history=[ChatMessage(role, content) for role, content in saved["history"]],
        items=[_load_item(i) for i in saved["items"]],
        history_message_ids=[uuid.UUID(i) for i in saved["history_message_ids"]],
        composition=saved["composition"],
        history_allowance=saved["history_allowance"],
        summary=None
        if summary is None
        else Summary(
            uuid.UUID(summary["id"]),
            summary["text"],
            frozenset(uuid.UUID(i) for i in summary["answer_ids"]),
        ),
        files=[SentFile(**{**f, "file": _load_file(f["file"])}) for f in saved["files"]],
        images={int(i): [_load_file(f) for f in files] for i, files in saved["images"].items()},
    )
    past = assembly.past_answer_ids
    retrieval = Retrieval(
        search_query=saved["search_query"],
        warnings=saved["warnings"],
        at_field_excluded=saved["at_field_excluded"],
        # Only which documents they came from is still asked for.
        retrieved=[
            Passage(uuid.UUID(d), uuid.UUID(int=0), uuid.UUID(int=0), "", "")
            for d in saved["retrieved"]
        ],
        history_provenance=await queries.provenance_of(db, past),
        history_attachments=await attachments.provenance_of(db, past),
        history_calls=await tool_provenance.of_answers(db, past),
        tools=_tools(saved["tools"], tools),
        tool_tokens=saved["tool_tokens"],
    )
    return PreparedContext(inp, retrieval, assembly)


async def _calls(db: AsyncSession, message_id: uuid.UUID, rows: Sequence[ToolCallRecord]) -> Calls:
    result = Calls()
    # access: internal — ids of the documents behind the calls of this very run
    documents = await db.execute(
        select(ToolCallDocument.document_id).where(
            ToolCallDocument.tool_call_id.in_([r.id for r in rows])
        )
    )
    result.documents = set(documents.scalars())
    restricted = await db.execute(
        select(MessageToolProvenance.tool_call_id).where(
            MessageToolProvenance.message_id == message_id,
            MessageToolProvenance.tool_call_id.in_([r.id for r in rows]),
        )
    )
    result.restricted = set(restricted.scalars())
    for row in rows:
        if row.at_field_blocked:
            result.blocked[row.tool] = row.title
        if row.error not in _NOT_COUNTED:
            result.seen[(row.tool, row.arguments_hash)] += 1
        result.looping = result.looping or row.error == "loop"
        if row.question is not None or row.error == "too_many_questions":
            result.questions += 1
        # Only a call that waited has an expiry. One without a result is waited for again.
        if row.expires_at is not None and row.decided_at is not None and row.result_text:
            result.waited += (row.decided_at - row.requested_at).total_seconds()
    return result


def _seconds(started: Any, ended: Any) -> float:
    return 0.0 if started is None or ended is None else max(0.0, (ended - started).total_seconds())


async def restore(
    db: AsyncSession, message_id: uuid.UUID, inp: TurnInput, tools: Sequence[Tool]
) -> Resumed:
    """The state of an interrupted answer, from the database. ``tools``: those that would be
    declared now. ``NotResumable`` when its context was erased."""
    run = (
        await db.execute(
            select(MessageRun)
            .where(MessageRun.message_id == message_id)
            .options(undefer(MessageRun.checkpoint))
        )
    ).scalar_one_or_none()
    if run is None:
        raise NotResumable
    steps = list(
        (
            await db.execute(
                select(MessageStep)
                .where(MessageStep.message_id == message_id)
                .order_by(MessageStep.step)
                .options(undefer(MessageStep.model_turn))
            )
        ).scalars()
    )
    # access: internal — the calls of this very run, for the one who runs it
    rows = list(
        (
            await db.execute(
                select(ToolCallRecord)
                .where(ToolCallRecord.message_id == message_id)
                .order_by(ToolCallRecord.step, ToolCallRecord.ordinal)
                .options(undefer(ToolCallRecord.found))
            )
        ).scalars()
    )
    finished = [s for s in steps if s.status == StepStatus.COMPLETE.value]
    # access: internal — ids of the documents behind this very run
    recorded = await db.execute(
        select(MessageProvenance.document_id).where(MessageProvenance.message_id == message_id)
    )
    state = Resumed(
        step=steps[-1].step + 1 if steps else 1,
        unfinished=len(steps) - len(finished),
        calls=await _calls(db, message_id, rows),
        usage_event=run.usage_event_id,
        provenance=frozenset(recorded.scalars()),
    )
    base = 0
    if finished:
        if run.checkpoint is None or any(s.model_turn is None for s in finished):
            raise NotResumable
        state.prepared = await _load_base(db, inp, json.loads(run.checkpoint), tools)
        state.prepared.earlier = state.provenance
        assembly = state.prepared.assembly
        base = estimate_tokens(assembly.system) + message_tokens(assembly.messages)
        for row in rows:
            assembly.items.extend(_load_item(i) for i in json.loads(row.found or "[]"))
    turns: list[ChatMessage] = []
    by_step: dict[int, dict[int, ToolCallRecord]] = {}
    for row in rows:
        by_step.setdefault(row.step, {})[row.ordinal] = row
    for step in steps:
        state.active += _seconds(step.started_at, step.completed_at)
        sent, written = step.input_tokens, step.output_tokens
        if step.status != StepStatus.COMPLETE.value:
            # Estimated when it was cut off (``store.interrupt``).
            state.tokens += (sent or 0) + (written or 0)
            continue
        state.spent.append(Usage(sent, written, step.reasoning_tokens))
        turn = json.loads(step.model_turn or "{}")
        payload = turn["payload"]
        spoken = ChatMessage(
            "assistant",
            step.text,
            tool_calls=tuple(ToolCall(**c) for c in turn["calls"]),
            payload=None if payload is None else ProviderPayload(payload["kind"], payload["data"]),
        )
        state.tokens += base + message_tokens(turns) if sent is None else sent
        state.tokens += message_tokens([spoken]) if written is None else written
        known = by_step.get(step.step, {})
        turns.append(spoken)
        if step is finished[-1]:
            state.last = Last(step.step, spoken, known)
            continue
        turns.append(
            ChatMessage(
                "user",
                "",
                tool_results=tuple(
                    ToolResult(c.id, c.name, *result_of(known[ordinal]))
                    for ordinal, c in enumerate(spoken.tool_calls, start=1)
                ),
            )
        )
    state.added = turns[:-1] if finished else []
    for row in rows:
        state.active += _seconds(row.started_at, row.completed_at)
    if steps and steps[-1].status != StepStatus.COMPLETE.value and steps[-1].tool_choice == "none":
        limit = await db.scalar(select(Message.limit_reached).where(Message.id == message_id))
        state.limit = None if limit is None else RunLimit(limit)
    return state


def result_of(row: ToolCallRecord) -> tuple[str, bool]:
    """What the model was given for a call, and whether it had failed."""
    return row.result_text, row.status != CallStatus.DONE.value
