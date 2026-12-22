"""Markdown-aware chunker. Pure and deterministic.

The text is split into sections at ATX headings (``#`` .. ``######``); each chunk
carries the path of headings above it (``"Incident > Containment"``). A section that
fits the hard cap is one chunk. A longer section is packed from its blocks
(paragraphs, lists, fenced code, tables), which are never split while they fit.

Boundaries are chosen so that an edit only changes the chunks around it:

- sections are independent, so an edit never moves a boundary in another section;
- inside a long section a boundary is placed after a block whose *content hash* marks
  it as an anchor, once the chunk holds at least ``min_tokens`` (content-defined
  chunking, as in FastCDC, at block granularity), not at running offsets. After an
  edit, packing realigns at the next anchor both versions cut at: usually only the
  edited chunk and at most its neighbour change. The hard cap forces a cut when no
  anchor comes in time.

Only chunks produced by splitting a section by size start with a short overlap: the
last sentences of the previous chunk, at most ``overlap_tokens``.

A chunk's identity is the SHA-256 of its heading path and normalized content.
Token counts include the heading path, because that is what gets embedded
(``embedding_text``).
"""

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

TokenCounter = Callable[[str], int]
# End character offset of every token of a text, in order.
TokenEnds = Callable[[str], list[int]]


class ChunkLimitExceeded(ValueError):
    """The text would produce more chunks than allowed."""


DEFAULT_TARGET_TOKENS = 350
DEFAULT_MAX_TOKENS = 480
DEFAULT_OVERLAP_TOKENS = 48
HEADING_SEPARATOR = " > "
MAX_HEADING_PATH_CHARS = 300
# One block in this many is a boundary anchor: chunks average min_tokens plus a few blocks.
_ANCHOR_MODULUS = 4


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    content: str
    heading_path: str
    content_hash: str
    token_count: int
    # Leading characters repeated from the previous chunk (0 when there is no overlap).
    overlap_chars: int = 0


def embedding_text(heading_path: str, content: str) -> str:
    """The text that is embedded for a chunk: its heading path, then its content."""
    return f"{heading_path}\n\n{content}" if heading_path else content


def chunk_hash(heading_path: str, content: str) -> str:
    return hashlib.sha256(f"{heading_path}\n\x1f\n{content}".encode()).hexdigest()


_WORD = re.compile(r"\w+|[^\w\s]")


def simple_token_count(text: str) -> int:
    """Deterministic stand-in for a tokenizer: words and punctuation marks."""
    return len(_WORD.findall(text))


def simple_token_ends(text: str) -> list[int]:
    """Token end offsets matching ``simple_token_count``."""
    return [m.end() for m in _WORD.finditer(text)]


# --- parsing -------------------------------------------------------------------------

_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_TABLE_ROW = re.compile(r"^\s*\|")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}")

_TEXT, _CODE, _TABLE, _HEADING_KIND = "text", "code", "table", "heading"


@dataclass(frozen=True, slots=True)
class _Block:
    kind: str
    text: str
    level: int = 0
    title: str = ""


def _parse(text: str) -> list[_Block]:
    lines = [line.rstrip() for line in text.split("\n")]
    blocks: list[_Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            blocks.append(_Block(_TEXT, "\n".join(para)))
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            flush()
            i += 1
            continue
        fence = _FENCE.match(line)
        if fence:
            flush()
            marker = fence.group(1)
            body = [line]
            i += 1
            while i < len(lines):
                body.append(lines[i])
                closing = _FENCE.match(lines[i])
                i += 1
                if (
                    closing
                    and closing.group(1)[0] == marker[0]
                    and len(closing.group(1)) >= len(marker)
                    and not lines[i - 1].strip()[len(closing.group(1)) :].strip()
                ):
                    break
            blocks.append(_Block(_CODE, "\n".join(body)))
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            title = " ".join((heading.group(2) or "").split())
            blocks.append(_Block(_HEADING_KIND, line.strip(), len(heading.group(1)), title))
            i += 1
            continue
        if _TABLE_ROW.match(line):
            flush()
            rows = []
            while i < len(lines) and _TABLE_ROW.match(lines[i]):
                rows.append(lines[i])
                i += 1
            blocks.append(_Block(_TABLE, "\n".join(rows)))
            continue
        para.append(line)
        i += 1
    flush()
    return blocks


@dataclass(slots=True)
class _Section:
    path: str
    level: int
    units: list[_Block]


def _sections(blocks: list[_Block]) -> list[_Section]:
    """Group blocks under their headings. A heading with no body of its own is carried
    into the first child section; if no child follows, it stands alone."""
    sections: list[_Section] = []
    stack: list[tuple[int, str]] = []
    current = _Section("", 0, [])
    has_body = False

    def path() -> str:
        joined = HEADING_SEPARATOR.join(t for _, t in stack if t)
        return joined[:MAX_HEADING_PATH_CHARS]

    for block in blocks:
        if block.kind != _HEADING_KIND:
            current.units.append(block)
            has_body = True
            continue
        carried: list[_Block] = []
        if has_body:
            sections.append(current)
        elif current.units and block.level > current.level:
            carried = current.units  # headings only: carry them into the child
        elif current.units:
            sections.append(current)
        while stack and stack[-1][0] >= block.level:
            stack.pop()
        stack.append((block.level, block.title))
        current = _Section(path(), block.level, [*carried, block])
        has_body = False
    if current.units:
        sections.append(current)
    return sections


# --- heading ids ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Heading:
    id: str
    level: int
    title: str
    # As in ``Chunk.heading_path``.
    path: str
    # 1-based line of the content.
    line: int


def heading_id(path: str) -> str:
    """The id of the section at ``path``: the same for as long as its headings are."""
    return "h-" + hashlib.sha256(path.encode()).hexdigest()[:12] if path else ""


def headings(content: str) -> list[Heading]:
    """The headings the chunks are filed under, with their ids. A path met again gets
    ``-2``, ``-3``; a search result points at the first one."""
    found: list[Heading] = []
    stack: list[tuple[int, str]] = []
    seen: Counter[str] = Counter()
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    fence = ""
    for number, line in enumerate(lines, start=1):
        if fence:
            closing = _FENCE.match(line)
            if (
                closing
                and closing.group(1)[0] == fence[0]
                and len(closing.group(1)) >= len(fence)
                and not line.strip()[len(closing.group(1)) :].strip()
            ):
                fence = ""
            continue
        if opening := _FENCE.match(line):
            fence = opening.group(1)
            continue
        if not (match := _HEADING.match(line)):
            continue
        level, title = len(match.group(1)), " ".join((match.group(2) or "").split())
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        path = HEADING_SEPARATOR.join(t for _, t in stack if t)[:MAX_HEADING_PATH_CHARS]
        if not path:
            continue
        seen[path] += 1
        ident = heading_id(path) + (f"-{seen[path]}" if seen[path] > 1 else "")
        found.append(Heading(ident, level, title, path, number))
    return found


# --- splitting -----------------------------------------------------------------------

_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+")


def _is_anchor(text: str) -> bool:
    digest = hashlib.sha256(text.encode()).digest()
    return int.from_bytes(digest[:4], "big") % _ANCHOR_MODULUS == 0


def _pack_greedy(parts: list[str], sep: str, budget: int, count: TokenCounter) -> list[str]:
    """Join consecutive parts up to ``budget`` tokens; a part over budget is split by
    characters."""
    pieces: list[str] = []
    current: list[str] = []
    used = 0
    for part in parts:
        n = count(part)
        if n > budget:
            if current:
                pieces.append(sep.join(current))
                current, used = [], 0
            pieces.extend(_split_chars(part, budget, count))
            continue
        if current and used + n + 1 > budget:
            pieces.append(sep.join(current))
            current, used = [], 0
        current.append(part)
        used += n + (1 if len(current) > 1 else 0)
    if current:
        pieces.append(sep.join(current))
    return pieces


class _Counter:
    """A token counter, optionally with token end offsets (to split long runs from a
    single tokenization instead of re-counting the remainder)."""

    def __init__(self, count: TokenCounter, ends: TokenEnds | None) -> None:
        self.count = count
        self.ends = ends

    def __call__(self, text: str) -> int:
        return self.count(text)


def _split_chars(text: str, budget: int, count: TokenCounter) -> list[str]:
    """Last resort for a single run without spaces (a long base64 blob, a URL)."""
    ends = count.ends(text) if isinstance(count, _Counter) and count.ends else None
    if not ends:
        return _split_chars_search(text, budget, count)
    pieces: list[str] = []
    start = 0
    for k in range(budget - 1, len(ends) - 1, budget):
        cut = min(len(text), max(start + 1, ends[k]))
        if cut >= len(text):
            break
        pieces.append(text[start:cut])
        start = cut
    pieces.append(text[start:])
    result: list[str] = []
    for piece in pieces:  # offsets may be approximate: verify, fix the rare miss
        if piece and count(piece) > budget:
            result.extend(_split_chars_search(piece, budget, count))
        elif piece:
            result.append(piece)
    return result


def _split_chars_search(text: str, budget: int, count: TokenCounter) -> list[str]:
    pieces: list[str] = []
    rest = text
    while rest:
        if count(rest) <= budget:
            pieces.append(rest)
            break
        lo, hi = 1, len(rest)
        while lo < hi:  # longest prefix within budget
            mid = (lo + hi + 1) // 2
            if count(rest[:mid]) <= budget:
                lo = mid
            else:
                hi = mid - 1
        pieces.append(rest[:lo])
        rest = rest[lo:]
    return pieces


def _split_text(text: str, budget: int, count: TokenCounter) -> list[str]:
    """Split prose by lines, then sentences, then words."""
    if count(text) <= budget:
        return [text]
    lines = text.split("\n")
    if len(lines) > 1:
        parts: list[str] = []
        for line in lines:
            parts.extend(_split_text(line, budget, count) if count(line) > budget else [line])
        return _pack_greedy(parts, "\n", budget, count)
    sentences = _SENTENCE_END.split(text)
    if len(sentences) > 1:
        parts = []
        for sentence in sentences:
            if count(sentence) > budget:
                parts.extend(_pack_greedy(sentence.split(" "), " ", budget, count))
            else:
                parts.append(sentence)
        return _pack_greedy(parts, " ", budget, count)
    return _pack_greedy(text.split(" "), " ", budget, count)


def _split_code(text: str, budget: int, count: TokenCounter) -> list[str]:
    lines = text.split("\n")
    opening = lines[0]
    closing = lines[-1] if len(lines) > 1 and _FENCE.match(lines[-1]) else ""
    inner = lines[1:-1] if closing else lines[1:]
    fence_marker = _FENCE.match(opening)
    close = closing or (fence_marker.group(1) if fence_marker else "```")
    inner_budget = max(1, budget - count(opening) - count(close) - 2)
    bodies = _pack_greedy(inner, "\n", inner_budget, count) or [""]
    return [f"{opening}\n{body}\n{close}" for body in bodies]


def _split_table(text: str, budget: int, count: TokenCounter) -> list[str]:
    rows = text.split("\n")
    header: list[str] = []
    if len(rows) > 2 and _TABLE_SEPARATOR.match(rows[1]):
        header, rows = rows[:2], rows[2:]
    head = "\n".join(header)
    row_budget = max(1, budget - (count(head) + 1 if head else 0))
    bodies = _pack_greedy(rows, "\n", row_budget, count)
    return [f"{head}\n{body}" if head else body for body in bodies]


def _split_block(block: _Block, budget: int, count: TokenCounter) -> list[_Block]:
    if block.kind == _CODE:
        texts = _split_code(block.text, budget, count)
    elif block.kind == _TABLE:
        texts = _split_table(block.text, budget, count)
    else:
        texts = _split_text(block.text, budget, count)
    return [_Block(block.kind, t) for t in texts]


def _overlap(block: _Block, limit: int, count: TokenCounter) -> str:
    """The last sentences of a prose block, at most ``limit`` tokens."""
    if block.kind != _TEXT or limit <= 0:
        return ""
    sentences = _SENTENCE_END.split(block.text.replace("\n", " "))
    taken: list[str] = []
    used = 0
    for sentence in reversed(sentences):
        n = count(sentence)
        if used + n > limit:
            break
        taken.insert(0, sentence)
        used += n
    if len(taken) == len(sentences):
        return ""  # the whole block: repeating it would duplicate, not overlap
    return " ".join(taken)


@dataclass(frozen=True, slots=True)
class _Params:
    target: int
    cap: int
    overlap: int
    min_tokens: int


def _split_section(section: _Section, p: _Params, count: TokenCounter) -> list[ChunkDraft]:
    whole = "\n\n".join(u.text for u in section.units)
    n = count(embedding_text(section.path, whole))
    if n <= p.cap:
        return [_draft(section.path, whole, n)]

    path_cost = count(section.path) + 2 if section.path else 0
    budget = max(8, p.cap - path_cost - 2)
    units: list[tuple[_Block, int]] = []
    for unit in section.units:
        size = count(unit.text)
        if size > budget:
            units.extend((u, count(u.text)) for u in _split_block(unit, budget, count))
        else:
            units.append((unit, size))

    groups: list[tuple[str, list[_Block]]] = []  # (overlap prefix, blocks)
    prefix = ""
    current: list[_Block] = []
    used = 0
    for unit, size in units:
        if current and used + size + 1 > budget:  # hard cap: forced cut
            groups.append((prefix, current))
            prefix = _overlap(current[-1], min(p.overlap, budget - size - 2), count)
            current, used = [], count(prefix) + 1 if prefix else 0
        current.append(unit)
        used += size + 1
        if used >= p.min_tokens and _is_anchor(unit.text):  # content-defined cut
            groups.append((prefix, current))
            prefix = _overlap(unit, p.overlap, count)
            current, used = [], count(prefix) + 1 if prefix else 0
    if current:
        groups.append((prefix, current))

    drafts: list[ChunkDraft] = []
    for prefix, blocks in groups:
        body = "\n\n".join(b.text for b in blocks)
        content = f"{prefix}\n\n{body}" if prefix else body
        overlap_chars = len(prefix) + 2 if prefix else 0
        tokens = count(embedding_text(section.path, content))
        if tokens > p.cap and prefix:  # the estimate was off: drop the overlap first
            content, overlap_chars = body, 0
            tokens = count(embedding_text(section.path, content))
        if tokens > p.cap:  # still over: split the body as prose with a tighter budget
            for piece in _split_text(body, max(4, budget * 3 // 4), count):
                drafts.extend(_enforce(section.path, piece, p.cap, count))
            continue
        drafts.append(_draft(section.path, content, tokens, overlap_chars))
    return drafts


def _enforce(path: str, content: str, cap: int, count: TokenCounter) -> list[ChunkDraft]:
    tokens = count(embedding_text(path, content))
    if tokens <= cap:
        return [_draft(path, content, tokens)]
    pieces = _split_chars_search(content, max(1, len(content) // 2), len)
    return [d for piece in pieces for d in _enforce(path, piece, cap, count)]


def _draft(path: str, content: str, tokens: int, overlap_chars: int = 0) -> ChunkDraft:
    return ChunkDraft(content, path, chunk_hash(path, content), tokens, overlap_chars)


def normalize(text: str) -> str:
    """NFC, ``\\n`` line endings, no trailing spaces, no leading or trailing blank lines."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip("\n")


def chunk_markdown(
    text: str,
    count_tokens: TokenCounter,
    *,
    target_tokens: int = DEFAULT_TARGET_TOKENS,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
    min_tokens: int | None = None,
    token_ends: TokenEnds | None = None,
    max_chunks: int | None = None,
) -> list[ChunkDraft]:
    """Chunks of ``text`` in document order. Empty or blank text gives no chunks.

    ``token_ends`` (optional) gives token end offsets so long unbroken runs are split
    from one tokenization. Raises ``ChunkLimitExceeded`` beyond ``max_chunks``.
    """
    if max_tokens < 16 or not 0 < target_tokens <= max_tokens:
        raise ValueError("Need 0 < target_tokens <= max_tokens and max_tokens >= 16")
    params = _Params(
        target=target_tokens,
        cap=max_tokens,
        overlap=max(0, min(overlap_tokens, target_tokens // 4)),
        min_tokens=min_tokens if min_tokens is not None else target_tokens // 2,
    )
    counter = _Counter(count_tokens, token_ends)
    drafts: list[ChunkDraft] = []
    for section in _sections(_parse(normalize(text))):
        drafts.extend(_split_section(section, params, counter))
        if max_chunks is not None and len(drafts) > max_chunks:
            raise ChunkLimitExceeded(f"More than {max_chunks} chunks")
    result = [d for d in drafts if d.content.strip()]
    if max_chunks is not None and len(result) > max_chunks:
        raise ChunkLimitExceeded(f"More than {max_chunks} chunks")
    return result
