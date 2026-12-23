"""Full-text search over the questions and answers of the sessions a user may read.

The query is split as for documents (``melchior.search.analyze``): identifier-like
tokens (``198.51.100.23``, hashes, ``CVE-2024-1234``) must match literally, with word
boundaries, through the trigram index on the text (the documents' exact path); the
other words must all match the stemmed Italian or English form, through ``messages.tsv``.

Every rule is applied inside the SQL, for the hits and for ``total`` alike:

- only the active variant of a turn is searched;
- the session is readable by the caller (``session_access.readable_by``), with no
  bypass for any role;
- a question is always readable inside a readable session (as in the message list);
- an answer counts only when complete and not withheld from the caller
  (``queries.answer_not_withheld``, the rule of the message list).

Snippets are plain text: the matched words are wrapped in ``MARK_START`` /
``MARK_STOP`` (control characters removed from the text first), never in HTML.
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Float, and_, cast, func, literal, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import session_access
from magi.casper.models import ChatSession, Message, MessageStatus
from magi.melchior.search import _boundary_regex, _like_pattern, analyze
from magi.orchestrator.queries import Viewer, answer_not_withheld

MARK_START = "\u0001"
MARK_STOP = "\u0002"
SNIPPET_CHARS = 240
# Characters of context kept before an identifier in its snippet.
_LEAD_CHARS = 80
_ELLIPSIS = "…"
_HEADLINE_OPTIONS = (
    f'StartSel="{MARK_START}", StopSel="{MARK_STOP}", MaxWords=35, MinWords=15, ShortWord=2'
)
_CONFIGS = ("italian", "english")
_NUMBER = re.compile(r"(?<![\w.:\-/])\d{3,}(?![\w.:\-/])")

Owner = Literal["mine", "shared", "all"]


@dataclass(frozen=True, slots=True)
class SessionHit:
    session_id: uuid.UUID
    title: str
    message_id: uuid.UUID
    role: str
    created_at: datetime
    snippet: str
    rank: float


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    literals: list[str]
    terms: list[str]

    @property
    def empty(self) -> bool:
        return not self.literals and not self.terms


def parse(text: str) -> ParsedQuery:
    """Literals and words of a query, as the document search splits them. Bare numbers
    of three digits or more (an event id, a port) count as literals: the document
    search leaves them out, and a session search for ``4769`` must find it."""
    analysis = analyze(text)
    literals = list(analysis.literals)
    known = {v.lower() for v in literals}
    rest = text
    for value in literals:
        rest = re.sub(re.escape(value), " ", rest, flags=re.IGNORECASE)
    for number in _NUMBER.findall(rest):
        if number not in known:
            known.add(number)
            literals.append(number)
    return ParsedQuery(literals=literals, terms=list(analysis.terms))


def _config(name: str) -> Any:
    return literal_column(f"'{name}'::regconfig")


def _tsquery(terms: Sequence[str]) -> Any:
    """Every word, in its Italian or its English form."""
    combined: Any = None
    for term in terms:
        either = func.plainto_tsquery(_config("italian"), literal(term)).op("||")(
            func.plainto_tsquery(_config("english"), literal(term))
        )
        combined = either if combined is None else combined.op("&&")(either)
    return combined


def _literal_match(value: str) -> ColumnElement[bool]:
    return and_(
        Message.content.ilike(_like_pattern(value), escape="\\"),
        Message.content.regexp_match(_boundary_regex(value), flags="i"),
    )


def _conditions(
    viewer: Viewer,
    parsed: ParsedQuery,
    tsquery: Any,
    *,
    owner: Owner,
    since: datetime | None,
    until: datetime | None,
) -> list[ColumnElement[bool]]:
    me = viewer.user_id
    conditions: list[ColumnElement[bool]] = [
        session_access.readable_by(me),
        Message.active.is_(True),
        or_(
            Message.role == "user",
            and_(
                Message.role == "assistant",
                Message.status == MessageStatus.COMPLETE.value,
                answer_not_withheld(viewer),
            ),
        ),
        *(_literal_match(v) for v in parsed.literals),
    ]
    if tsquery is not None:
        conditions.append(Message.tsv.op("@@")(tsquery))
    if owner == "mine":
        conditions.append(session_access.owned_by(me))
    elif owner == "shared":
        conditions.append(session_access.shared_with(me))
    if since is not None:
        conditions.append(Message.created_at >= since)
    if until is not None:
        conditions.append(Message.created_at < until)
    return conditions


def clean_text(text: str) -> str:
    """The text with the marker characters removed and blanks folded."""
    return " ".join(text.replace(MARK_START, "").replace(MARK_STOP, "").split())


def _cap(snippet: str) -> str:
    """At most about ``SNIPPET_CHARS``, never with a marker left open."""
    snippet = " ".join(snippet.split())
    if len(snippet) <= SNIPPET_CHARS:
        return snippet
    cut = snippet[:SNIPPET_CHARS]
    if cut.count(MARK_START) > cut.count(MARK_STOP):
        cut += MARK_STOP
    return cut + _ELLIPSIS


def _literal_pattern(values: Sequence[str]) -> re.Pattern[str]:
    parts = []
    for value in sorted(values, key=len, reverse=True):
        before = r"(?<![\w])" if (value[0].isalnum() or value[0] == "_") else ""
        after = r"(?![\w])" if (value[-1].isalnum() or value[-1] == "_") else ""
        parts.append(before + re.escape(value) + after)
    return re.compile("|".join(parts), re.IGNORECASE)


def literal_snippet(text: str, literals: Sequence[str]) -> str:
    """A window of the text around the first identifier found, every identifier in it
    marked."""
    body = clean_text(text)
    pattern = _literal_pattern(literals)
    first = pattern.search(body)
    if first is None:  # pragma: no cover - the SQL matched it
        return _cap(body)
    start = max(0, first.start() - _LEAD_CHARS)
    end = min(len(body), start + SNIPPET_CHARS)
    window = body[start:end]
    # A match cut by the end of the window is left unmarked.
    marked = pattern.sub(lambda m: f"{MARK_START}{m.group(0)}{MARK_STOP}", window)
    return (_ELLIPSIS if start > 0 else "") + marked + (_ELLIPSIS if end < len(body) else "")


def matching_sessions(viewer: Viewer, text: str) -> ColumnElement[bool]:
    """The filter of the session list: the title, or a question or answer the viewer may
    read (the rules of the search), matches ``text``. For a query on ``ChatSession``
    already limited to what the viewer may read."""
    in_title = ChatSession.title.ilike(_like_pattern(text), escape="\\")
    parsed = parse(text)
    if parsed.empty:
        return in_title
    tsquery = _tsquery(parsed.terms) if parsed.terms else None
    in_messages = (
        select(Message.session_id)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .where(*_conditions(viewer, parsed, tsquery, owner="all", since=None, until=None))
        .correlate(None)
    )
    return or_(in_title, ChatSession.id.in_(in_messages))


async def search_sessions(
    db: AsyncSession,
    viewer: Viewer,
    parsed: ParsedQuery,
    *,
    owner: Owner,
    since: datetime | None,
    until: datetime | None,
    limit: int,
    offset: int,
) -> tuple[list[SessionHit], int]:
    """Matching questions and answers the viewer may read, best first, and how many."""
    if parsed.empty:
        return [], 0
    tsquery = _tsquery(parsed.terms) if parsed.terms else None
    where = _conditions(viewer, parsed, tsquery, owner=owner, since=since, until=until)
    total = (
        await db.execute(
            select(func.count())
            .select_from(Message)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .where(*where)
        )
    ).scalar_one()
    if not total:
        return [], 0

    rank: Any = literal(0.0)
    if tsquery is not None:
        raw = cast(func.ts_rank_cd(Message.tsv, tsquery), Float)
        rank = raw / (1.0 + raw)
    if parsed.literals:
        # A hit on an identifier ranks above any hit on words only.
        rank = rank + 1.0
    page = (
        select(
            Message.id.label("message_id"),
            Message.session_id.label("session_id"),
            ChatSession.title.label("title"),
            Message.role.label("role"),
            Message.created_at.label("created_at"),
            rank.label("rank"),
            func.translate(Message.content, MARK_START + MARK_STOP, "").label("body"),
        )
        .select_from(Message)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .where(*where)
        .order_by(rank.desc(), Message.created_at.desc(), Message.id)
        .limit(limit)
        .offset(offset)
        .subquery("page")
    )
    columns: list[Any] = [
        page.c.message_id,
        page.c.session_id,
        page.c.title,
        page.c.role,
        page.c.created_at,
        page.c.rank,
        page.c.body,
    ]
    use_headline = tsquery is not None and not parsed.literals
    if use_headline:
        # Only for the rows of the page, once per language: the best one is kept.
        columns += [
            func.ts_headline(_config(name), page.c.body, tsquery, literal(_HEADLINE_OPTIONS))
            for name in _CONFIGS
        ]
    rows = (
        await db.execute(
            select(*columns).order_by(
                page.c.rank.desc(), page.c.created_at.desc(), page.c.message_id
            )
        )
    ).all()
    hits: list[SessionHit] = []
    for row in rows:
        if use_headline:
            headlines = [h or "" for h in row[7:]]
            best = next((h for h in headlines if MARK_START in h), headlines[0])
            snippet = _cap(best)
        else:
            snippet = _cap(literal_snippet(row.body or "", parsed.literals))
        hits.append(
            SessionHit(
                session_id=row.session_id,
                title=row.title,
                message_id=row.message_id,
                role=row.role,
                created_at=row.created_at,
                snippet=snippet,
                rank=round(float(row.rank), 6),
            )
        )
    return hits, int(total)
