"""Context assembly within a token budget. Pure: no database, no provider.

Priority: instructions, question, the files attached to it, pinned documents (the whole current
version if it fits, otherwise its best chunks for the question), retrieved chunks by fused score,
then history (the summary of older turns if there is one, then turns, newest first). What does not
fit is dropped and counted.

Attached files: the images of the question first, then its texts, which share what is
left of ``ATTACHMENT_SHARE`` of the budget (a longer one is cut); the files of the turns
kept as history get what remains of that share, newest first. A file that does not fit is
still named, so the model can say that it did not see it.

Retrieved chunks are de-duplicated against pinned material and against each other.
Passages of the same document form one source with one label; inside it they are in
document order, and the overlap a chunk repeats from the one before it is sent once.
"""

import enum
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from magi.balthasar.images import MAX_REQUEST_BYTES
from magi.balthasar.types import ChatMessage
from magi.orchestrator import prompt
from magi.orchestrator.history import Pair, TokenEstimator, estimate_tokens
from magi.orchestrator.models import ItemOrigin

# Overlap looked for between consecutive chunks (characters). Shorter repeats are a
# coincidence, not the chunker's overlap.
MAX_OVERLAP_CHARS = 4000
MIN_OVERLAP_CHARS = 16

DROP_PINNED_UNAVAILABLE = "pinned_unavailable"
# Personal pins of the owner, ignored while the session is shared.
DROP_PINNED_PERSONAL = "pinned_personal"
DROP_PINNED_TOO_LARGE = "pinned_too_large"
DROP_PINNED_CHUNKS = "pinned_chunks"
DROP_RETRIEVED_BUDGET = "retrieved_budget"
DROP_DUPLICATE = "duplicate"
DROP_HISTORY_BUDGET = "history_budget"
DROP_HISTORY_AT_FIELD = "history_at_field"
# Answers built from documents of a collection archived since.
DROP_HISTORY_ARCHIVED = "history_archived"
# Answers without a saved context: what they were built from cannot be checked.
DROP_HISTORY_NO_CONTEXT = "history_no_context"
# Answers withheld from whoever asks (their provenance holds documents the asker may
# not read), with their questions. For the owner, only answers others asked count.
DROP_HISTORY_UNREADABLE = "history_unreadable"
# Answers built from an attachment whose TLP does not allow the provider, with their
# questions.
DROP_HISTORY_ATTACHMENT = "history_attachment_tlp"

# The most the attached texts, and the files of older turns, may take of the budget.
ATTACHMENT_SHARE = 0.5
# A file of an older turn is not cut to less than this many tokens.
MIN_CUT_TOKENS = 500


@dataclass(frozen=True, slots=True)
class Passage:
    """A candidate piece of document text (raw, not yet escaped)."""

    document_id: uuid.UUID
    version_id: uuid.UUID
    collection_id: uuid.UUID
    title: str
    text: str
    # Chunk of the current version; None for a whole document.
    chunk_id: uuid.UUID | None = None
    # Position in the version (chunk ordinal); -1 for a whole document.
    ordinal: int = -1
    heading_path: str = ""
    reasons: tuple[str, ...] = ()
    scores: dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    # Order given by the second stage of the search (lower first); 0 everywhere without it.
    rank: int = 0


@dataclass(frozen=True, slots=True)
class PinnedDocument:
    whole: Passage
    # Best chunks for the question, best first; used when ``whole`` does not fit.
    fallback: Sequence[Passage] = ()


@dataclass(frozen=True, slots=True)
class Item:
    """A passage as sent: ``content`` is the exact (escaped) text in the prompt."""

    ordinal: int
    label: str
    origin: str
    passage: Passage
    content: str
    token_count: int
    # The first step of the answer whose request holds it (later than 1: found by a tool).
    step: int = 1


class FileStatus(enum.StrEnum):
    """What became of an attachment in a request."""

    SENT = "sent"
    CUT = "cut"  # only the beginning of its text
    LEFT_OUT = "left_out"  # named only: no room, or an image this model cannot take
    UNREADABLE = "unreadable"  # named only: no text could be read from it


@dataclass(frozen=True, slots=True)
class AttachedFile:
    """An attachment of a question, as far as it may go into the request."""

    id: uuid.UUID
    filename: str
    media_type: str
    sha256: str
    tlp: str
    size: int
    stored_path: str
    is_image: bool = False
    # Its text (raw, not yet escaped), or its beginning; None: none, or not loaded.
    text: str | None = None
    # There is more text than ``text``.
    partial: bool = False
    # No text could be read from the file.
    unreadable: bool = False
    # What the image costs; None: the model or the provider does not take it.
    image_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class SentFile:
    file: AttachedFile
    status: str
    tokens: int
    # Attached to the question being asked, not to an older one.
    current: bool

    def record(self) -> dict[str, Any]:
        """The entry of the saved context."""
        return {
            "id": str(self.file.id),
            "sha256": self.file.sha256,
            "filename": self.file.filename,
            "kind": "image" if self.file.is_image else "file",
            "tlp": self.file.tlp,
            "tokens": self.tokens,
            "current": self.current,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class Summary:
    """The stored summary sent in place of older turns, with the answers it was made
    from: their provenance is the summary's (see ``orchestrator.summary``)."""

    id: uuid.UUID
    text: str
    answer_ids: frozenset[uuid.UUID]


def summary_cost(text: str, estimate: TokenEstimator = estimate_tokens) -> int:
    return estimate(prompt.summary_block(text)) + estimate(prompt.SUMMARY_NOTE)


def pair_cost(pair: Pair, estimate: TokenEstimator = estimate_tokens) -> int:
    return estimate(prompt.asker_line(pair.asker) + pair.question) + estimate(pair.answer)


@dataclass(slots=True)
class Assembly:
    budget: int
    system: str
    user_turn: str
    history: list[ChatMessage]
    items: list[Item]
    # Assistant message ids of the history pairs sent.
    history_message_ids: list[uuid.UUID]
    composition: dict[str, Any]
    # Tokens history (summary included) could use.
    history_allowance: int = 0
    summary: Summary | None = None
    files: list[SentFile] = field(default_factory=list)
    # The images of each message, by its position in ``messages``: read from the disk only
    # when the request leaves (``orchestrator.attachments.with_images``).
    images: dict[int, list[AttachedFile]] = field(default_factory=dict)

    @property
    def past_answer_ids(self) -> list[uuid.UUID]:
        """Every earlier answer whose text, whole or summarized, is in the request."""
        summarized = self.summary.answer_ids if self.summary is not None else frozenset()
        return [*self.history_message_ids, *sorted(summarized, key=str)]

    @property
    def messages(self) -> list[ChatMessage]:
        return [*self.history, ChatMessage(role="user", content=self.user_turn)]

    def labels(self) -> list[str]:
        seen: list[str] = []
        for item in self.items:
            if item.label not in seen:
                seen.append(item.label)
        return seen


def trim_overlap(previous: str, current: str, limit: int = MAX_OVERLAP_CHARS) -> str:
    """``current`` without the longest prefix (of at least ``MIN_OVERLAP_CHARS``) that
    ``previous`` ends with."""
    longest = min(len(previous), len(current), limit)
    for size in range(longest, MIN_OVERLAP_CHARS - 1, -1):
        if previous.endswith(current[:size]):
            return current[size:].lstrip()
    return current


@dataclass(slots=True)
class _Group:
    document_id: uuid.UUID
    origin: str
    title: str
    passages: list[Passage] = field(default_factory=list)


def _overhead(title: str, origin: str, estimate: TokenEstimator) -> int:
    return estimate(prompt.source_open("S000", title, origin) + prompt.source_close()) + 1


def _cost(passage: Passage, estimate: TokenEstimator) -> int:
    return estimate(prompt.section_line(passage.heading_path) + prompt.escape_text(passage.text))


def _file_open(file: AttachedFile, estimate: TokenEstimator) -> int:
    """What naming the file costs, whatever becomes of it."""
    shell = prompt.RenderedFile(file.filename, file.media_type, "", cut=True, left_out=True)
    return estimate(prompt.render_file(shell)) + 1


def _cut(text: str, tokens: int, estimate: TokenEstimator) -> str:
    """The escaped beginning of ``text``, within ``tokens``."""
    text = text[: tokens * 4]
    escaped = prompt.escape_text(text)
    # The limit is on the escaped text: escaping makes some texts much longer.
    while text and (cost := estimate(escaped)) > tokens:
        text = text[: min(len(text) - 1, len(text) * tokens // cost)]
        escaped = prompt.escape_text(text)
    return escaped


class _Files:
    """Places the attached files of one request."""

    def __init__(self, budget: int, max_images: int, estimate: TokenEstimator) -> None:
        self.share = int(budget * ATTACHMENT_SHARE)
        self.estimate = estimate
        self.images_left = max_images
        self.bytes_left = MAX_REQUEST_BYTES
        self.sent: list[SentFile] = []
        self.tokens = 0
        self.text_tokens = 0

    def _take(self, file: AttachedFile, status: FileStatus, tokens: int, current: bool) -> None:
        self.sent.append(SentFile(file, status.value, tokens, current))
        self.tokens += tokens

    def _image(self, file: AttachedFile, room: int) -> bool:
        if (
            file.image_tokens is None
            or file.image_tokens > room
            or self.images_left < 1
            or file.size > self.bytes_left
        ):
            return False
        self.images_left -= 1
        self.bytes_left -= file.size
        return True

    def place(
        self, files: Sequence[AttachedFile], room: int, *, current: bool
    ) -> tuple[list[prompt.RenderedFile], list[AttachedFile]]:
        """What to write about ``files`` within ``room`` tokens, and the images to send. The
        files of older turns get no more than what is left of the share, except for being
        named."""
        first = len(self.sent)
        named: list[AttachedFile] = []
        for file in files:
            cost = _file_open(file, self.estimate)
            if cost > room:  # not even its name fits
                self._take(file, FileStatus.LEFT_OUT, 0, current)
                continue
            room -= cost
            self.tokens += cost
            named.append(file)
        if not current:
            room = min(room, max(0, self.share - self.tokens))
        rendered: dict[uuid.UUID, prompt.RenderedFile] = {}
        images: list[AttachedFile] = []
        texts: list[tuple[int, AttachedFile]] = []
        for file in named:
            shell = prompt.RenderedFile(file.filename, file.media_type, left_out=True)
            if file.is_image:
                if self._image(file, room):
                    images.append(file)
                    room -= file.image_tokens or 0
                    shell = replace(shell, image=len(images), left_out=False)
                    self._take(file, FileStatus.SENT, file.image_tokens or 0, current)
                else:
                    self._take(file, FileStatus.LEFT_OUT, 0, current)
            elif file.unreadable:
                self._take(file, FileStatus.UNREADABLE, 0, current)
            elif file.text is None:
                self._take(file, FileStatus.LEFT_OUT, 0, current)
            else:
                texts.append((self.estimate(prompt.escape_text(file.text)), file))
            rendered[file.id] = shell
        # The shortest first: what they do not need goes to the longer ones.
        room = min(room, max(0, self.share - self.text_tokens))
        for index, (cost, file) in enumerate(sorted(texts, key=lambda t: t[0])):
            each = room // (len(texts) - index)
            text = file.text or ""
            whole = cost <= each
            if not whole and each < (1 if current else MIN_CUT_TOKENS):
                self._take(file, FileStatus.LEFT_OUT, 0, current)
                continue
            escaped = prompt.escape_text(text) if whole else _cut(text, each, self.estimate)
            tokens = self.estimate(escaped)
            room -= tokens
            self.text_tokens += tokens
            cut = file.partial or not whole
            rendered[file.id] = prompt.RenderedFile(
                file.filename, file.media_type, escaped, cut=cut
            )
            self._take(file, FileStatus.CUT if cut else FileStatus.SENT, tokens, current)
        order = {f.id: i for i, f in enumerate(files)}
        self.sent[first:] = sorted(self.sent[first:], key=lambda s: order[s.file.id])
        return [rendered[f.id] for f in named], images


def assemble(
    *,
    budget: int,
    question: str,
    pinned: Sequence[PinnedDocument],
    retrieved: Sequence[Passage],
    pairs: Sequence[Pair],
    history_cap: int,
    dropped: dict[str, int] | None = None,
    estimate: TokenEstimator = estimate_tokens,
    model_knowledge: bool = True,
    at_field_excluded: Sequence[str] = (),
    summary: Summary | None = None,
    template_instructions: str = "",
    asker: str = "",
    files: Sequence[AttachedFile] = (),
    history_files: Mapping[uuid.UUID, Sequence[AttachedFile]] | None = None,
    max_images: int = 0,
    answer_language: str = "auto",
    personal_instructions: str = "",
    tools: bool = False,
    tool_tokens: int = 0,
) -> Assembly:
    """Fill ``budget`` tokens. ``dropped`` carries counts decided earlier (pinned
    documents no longer available, history pairs refused by the AT Field).
    ``model_knowledge`` and ``at_field_excluded`` (collection names the asker may see)
    shape the system prompt, and so do ``template_instructions`` (the session's own).
    ``answer_language`` and ``personal_instructions`` are those of this turn's asker.
    ``asker`` is the display name put before the question. ``files`` are the attachments of
    the question; ``history_files`` those of older questions, by answer. ``tools``: tools are
    declared with the request; ``tool_tokens``: what they take, kept free either way."""
    drops: dict[str, int] = {
        DROP_PINNED_UNAVAILABLE: 0,
        DROP_PINNED_PERSONAL: 0,
        DROP_PINNED_TOO_LARGE: 0,
        DROP_PINNED_CHUNKS: 0,
        DROP_RETRIEVED_BUDGET: 0,
        DROP_DUPLICATE: 0,
        DROP_HISTORY_BUDGET: 0,
        DROP_HISTORY_AT_FIELD: 0,
        DROP_HISTORY_ARCHIVED: 0,
        DROP_HISTORY_NO_CONTEXT: 0,
        DROP_HISTORY_ATTACHMENT: 0,
    }
    for key, value in (dropped or {}).items():
        drops[key] = drops.get(key, 0) + value

    # The system prompt variant depends on whether material is sent; reserve the longer.
    instructions = max(
        estimate(v) for v in prompt.system_prompt_variants(at_field_excluded, answer_language)
    )
    block_overhead = estimate(f"<{prompt.BLOCK_TAG}>\n\n</{prompt.BLOCK_TAG}>\n\n")
    question_tokens = estimate(prompt.asker_line(asker) + question)
    template_note = prompt.instructions_note(template_instructions)
    template_tokens = estimate(template_note) if template_note else 0
    older_files = history_files or {}
    note_tokens = estimate(prompt.ATTACHMENTS_NOTE) if files or older_files else 0
    preferences_note = prompt.preferences_note(personal_instructions)
    preferences_tokens = estimate(preferences_note) if preferences_note else 0
    used = instructions + template_tokens + block_overhead + question_tokens + note_tokens
    used += preferences_tokens + tool_tokens

    placed = _Files(budget, max_images, estimate)
    current_files, current_images = placed.place(files, max(0, budget - used), current=True)
    used += placed.tokens

    groups: list[_Group] = []
    by_doc: dict[uuid.UUID, _Group] = {}
    taken_chunks: set[uuid.UUID] = set()
    taken_texts: set[str] = set()
    whole_docs: set[uuid.UUID] = set()

    def admit(passage: Passage, origin: str) -> bool:
        nonlocal used
        group = by_doc.get(passage.document_id)
        cost = _cost(passage, estimate)
        if group is None:
            cost += _overhead(passage.title, origin, estimate)
        if used + cost > budget:
            return False
        used += cost
        if group is None:
            group = _Group(passage.document_id, origin, passage.title)
            by_doc[passage.document_id] = group
            groups.append(group)
        group.passages.append(passage)
        if passage.chunk_id is not None:
            taken_chunks.add(passage.chunk_id)
        taken_texts.add(passage.text.strip())
        return True

    for doc in pinned:
        if admit(doc.whole, ItemOrigin.PINNED.value):
            whole_docs.add(doc.whole.document_id)
            continue
        admitted = 0
        for passage in doc.fallback:
            if passage.chunk_id in taken_chunks:
                continue
            if admit(passage, ItemOrigin.PINNED.value):
                admitted += 1
            else:
                drops[DROP_PINNED_CHUNKS] += 1
        if admitted == 0:
            drops[DROP_PINNED_TOO_LARGE] += 1

    for passage in sorted(retrieved, key=lambda p: (p.rank, -p.score)):
        if (
            passage.document_id in whole_docs
            or passage.chunk_id in taken_chunks
            or passage.text.strip() in taken_texts
        ):
            drops[DROP_DUPLICATE] += 1
            continue
        group = by_doc.get(passage.document_id)
        if group is not None and group.origin != ItemOrigin.RETRIEVED.value:
            drops[DROP_DUPLICATE] += 1
            continue
        if not admit(passage, ItemOrigin.RETRIEVED.value):
            drops[DROP_RETRIEVED_BUDGET] += 1

    # History: newest first, contiguous, within what is left and the history cap.
    allowance = max(0, min(budget - used, history_cap))
    summary_tokens = summary_cost(summary.text, estimate) if summary is not None else 0
    if summary_tokens > allowance:
        summary, summary_tokens = None, 0
    kept: list[Pair] = []
    history_tokens = 0
    for index, pair in enumerate(reversed(pairs)):
        cost = pair_cost(pair, estimate)
        if summary_tokens + history_tokens + cost > allowance:
            drops[DROP_HISTORY_BUDGET] += len(pairs) - index
            break
        history_tokens += cost
        kept.append(pair)
    kept.reverse()

    # Render: labels in order (pinned first, then retrieved by best score).
    sources: list[prompt.RenderedSource] = []
    items: list[Item] = []
    part_tokens = {ItemOrigin.PINNED.value: 0, ItemOrigin.RETRIEVED.value: 0}
    for number, group in enumerate(groups, start=1):
        label = f"S{number}"
        ordered = sorted(group.passages, key=lambda p: p.ordinal)
        parts: list[prompt.RenderedPart] = []
        previous: Passage | None = None
        for passage in ordered:
            raw = passage.text
            if previous is not None and passage.ordinal == previous.ordinal + 1:
                raw = trim_overlap(previous.text, raw)
            content = prompt.escape_text(raw)
            parts.append(prompt.RenderedPart(passage.heading_path, content))
            tokens = estimate(content)
            items.append(
                Item(
                    ordinal=len(items),
                    label=label,
                    origin=group.origin,
                    passage=passage,
                    content=content,
                    token_count=tokens,
                )
            )
            previous = passage
        source = prompt.RenderedSource(label, group.title, group.origin, parts)
        sources.append(source)
        part_tokens[group.origin] += estimate(prompt.render_source(source))

    # The files of the turns kept, with what is left of their share: newest first.
    room = budget - used - summary_tokens - history_tokens
    older: dict[uuid.UUID, tuple[list[prompt.RenderedFile], list[AttachedFile]]] = {}
    for pair in reversed(kept):
        if pair.answer_id is not None and older_files.get(pair.answer_id):
            before = placed.tokens
            older[pair.answer_id] = placed.place(
                older_files[pair.answer_id], max(0, room), current=False
            )
            room -= placed.tokens - before

    system = prompt.system_prompt(
        bool(sources),
        model_knowledge,
        at_field_excluded,
        summary=summary is not None,
        attachments=bool(placed.sent),
        instructions=template_instructions,
        language=answer_language,
        preferences=personal_instructions,
        tools=tools,
    )
    turn = prompt.user_turn(
        sources,
        question,
        summary.text if summary is not None else None,
        asker,
        current_files,
    )
    history: list[ChatMessage] = []
    images: dict[int, list[AttachedFile]] = {}
    for pair in kept:
        with_pair, pair_images = older.get(pair.answer_id, ([], [])) if pair.answer_id else ([], [])
        if pair_images:
            images[len(history)] = pair_images
        # Old turns may hold delimiter-like text (an answer quoting a source): neutralized
        # like the live question, so they can never open or close the reference block.
        history.append(
            ChatMessage(
                role="user",
                content=prompt.files_block(with_pair)
                + prompt.asker_line(pair.asker)
                + prompt.neutralize_delimiters(pair.question),
            )
        )
        history.append(
            ChatMessage(role="assistant", content=prompt.neutralize_delimiters(pair.answer))
        )

    if current_images:
        images[len(history)] = current_images
    attachment_tokens = placed.tokens + (note_tokens if placed.sent else 0)
    declared = tool_tokens if tools else 0

    # The summary's own note counts as part of the summary, that of the files as theirs.
    plain_system = prompt.system_prompt(
        bool(sources), model_knowledge, at_field_excluded, language=answer_language
    )
    instructions_tokens = estimate(plain_system) + (block_overhead if sources else 0)
    composition: dict[str, Any] = {
        "instructions": instructions_tokens,
        "template_instructions": template_tokens,
        "pinned": part_tokens[ItemOrigin.PINNED.value],
        "retrieved": part_tokens[ItemOrigin.RETRIEVED.value],
        "summary": summary_tokens,
        "history": history_tokens,
        "question": question_tokens,
        **({"attachments": attachment_tokens} if attachment_tokens else {}),
        **({"tools": declared} if declared else {}),
        # For the asker alone: ``queries.viewer_composition`` leaves it out.
        **({"personal_instructions": preferences_tokens} if preferences_tokens else {}),
        "total": instructions_tokens
        + preferences_tokens
        + declared
        + attachment_tokens
        + template_tokens
        + part_tokens[ItemOrigin.PINNED.value]
        + part_tokens[ItemOrigin.RETRIEVED.value]
        + summary_tokens
        + history_tokens
        + question_tokens,
        "history_pairs": len(kept),
        "dropped": drops,
    }
    return Assembly(
        budget=budget,
        system=system,
        user_turn=turn,
        history=history,
        items=items,
        history_message_ids=[p.answer_id for p in kept if p.answer_id is not None],
        composition=composition,
        history_allowance=allowance,
        summary=summary,
        files=placed.sent,
        images=images,
    )
