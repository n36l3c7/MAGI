"""The structured view of an answer of Nik that people see (``tool_calls.result_view``).

Made from the answer as it arrived, never given to the model, put in a prompt or indexed. It is
content of another system: it is cleaned, capped and shown only to who is shown the result.
Every function here takes any value and does not raise.
"""

import json
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, Field

from magi.integrations.openapi import READ_ONLY_POSTS, shape
from magi.orchestrator.calls import clean_text

MAX_COLUMNS: Final = 30
MAX_ROWS: Final = 200
MAX_CELL_CHARS: Final = 500
MAX_FIELDS: Final = 60
MAX_NAME_CHARS: Final = 200
MAX_TEXT_CHARS: Final = 4000
MAX_VIEW_BYTES: Final = 64 * 1024

# Under these names an object holds the list it is really about, the first one found.
_LISTS: Final = (
    *("output", "results", "items", "hits", "data", "rows"),
    *("incidents", "alerts", "indicators", "iocs", "entries"),
)
_TOO_DEEP: Final = "[nested too deeply, not shown]"


class TableView(BaseModel):
    kind: Literal["table"]
    columns: list[str]
    rows: list[list[str]]
    # How many rows the answer has; ``shown`` of them are here.
    total: int
    shown: int


class FieldView(BaseModel):
    name: str
    value: str


class RecordView(BaseModel):
    kind: Literal["record"]
    fields: list[FieldView]


class TextView(BaseModel):
    kind: Literal["text"]
    text: str


ResultView = Annotated[TableView | RecordView | TextView, Field(discriminator="kind")]


def _cut(text: str, limit: int) -> str:
    # Cut before cleaning too: a value may be megabytes long.
    cleaned = clean_text(text[: limit * 2])
    if len(cleaned) <= limit and len(text) <= limit * 2:
        return cleaned
    return cleaned[: limit - 1] + "…"


def _compact(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (ValueError, RecursionError):
        return _TOO_DEEP


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return _cut(value if isinstance(value, str) else _compact(value), MAX_CELL_CHARS)


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _table(rows: list[dict[str, Any]], total: int) -> TableView:
    shown = rows[:MAX_ROWS]
    keys: dict[str, None] = {}
    for row in shown:
        keys.update(dict.fromkeys(row))
    columns = list(keys)[:MAX_COLUMNS]
    names = [_cut(c, MAX_NAME_CHARS) for c in columns]
    used = _size({"kind": "table", "columns": names, "rows": [], "total": total, "shown": MAX_ROWS})
    cells: list[list[str]] = []
    for row in shown:
        line = [_cell(row.get(c)) for c in columns]
        used += _size(line) + 2
        if used > MAX_VIEW_BYTES:
            break
        cells.append(line)
    return TableView(kind="table", columns=names, rows=cells, total=total, shown=len(cells))


def _record(value: dict[str, Any]) -> RecordView | None:
    fields: list[FieldView] = []
    used = _size({"kind": "record", "fields": []})
    for key, inner in value.items():
        flat = isinstance(inner, dict) and bool(inner)
        pairs = [(f"{key}.{k}", v) for k, v in inner.items()] if flat else [(key, inner)]
        for name, found in pairs:
            item = FieldView(name=_cut(name, MAX_NAME_CHARS), value=_cell(found))
            used += _size(item.model_dump()) + 2
            if len(fields) >= MAX_FIELDS or used > MAX_VIEW_BYTES:
                return RecordView(kind="record", fields=fields)
            fields.append(item)
    return RecordView(kind="record", fields=fields) if fields else None


def text_view(text: str) -> TextView | None:
    cut = _cut(text, MAX_TEXT_CHARS)
    return TextView(kind="text", text=cut) if cut else None


def _count(value: Any, least: int) -> int:
    """The number of items a wrapper or a header states, never less than are there."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return max(value, least)
    return least


def _rows(value: Any) -> list[dict[str, Any]] | None:
    if isinstance(value, list) and all(isinstance(v, dict) for v in value):
        return value
    return None


def build(value: Any, total: str | None = None) -> TableView | RecordView | TextView | None:
    """The view of a JSON answer. ``total``: the count stated beside it (``X-Total-Count``)."""
    if (rows := _rows(value)) is not None:
        return _table(rows, _count(total, len(rows)))
    if isinstance(value, dict):
        # One with an ``id`` is a thing itself, whatever lists it carries.
        if "id" not in value:
            for name in _LISTS:
                rows = _rows(value.get(name))
                # An empty list beside an error is not what the answer is about.
                if rows is None or (not rows and value.get("error")):
                    continue
                return _table(rows, _count(value.get("total", total), len(rows)))
        return _record(value)
    if value is None or value == "":
        return None
    return text_view(value if isinstance(value, str) else _compact(value))


# --- categories ------------------------------------------------------------------------

Category = Literal["query", "incident", "search", "action", "other"]

# Templates with the names of their parameters taken out; the first that fits counts.
_QUERIES: Final = ("/api/playground/query", "/api/playground/queries")
_SEARCHES: Final = ("/api/search", "/api/model-view/search", "/api/query", "/api/query/schema")
_INCIDENTS: Final = ("/api/incidents", "/api/alerts", "/api/model-view")


def category(method: str | None, template: str | None) -> Category:
    """What a call to Nik was about. No request behind it (the search of the operations, a
    refused call): ``other``."""
    if method is None or template is None:
        return "other"
    path = shape(template)
    if path in _QUERIES:
        return "query"
    last = path.rsplit("/", 1)[-1]
    if method not in ("GET", "HEAD") and not (method == "POST" and last in READ_ONLY_POSTS):
        return "action"
    if path in _SEARCHES or last == "search":
        return "search"
    if any(path == p or path.startswith(p + "/") for p in _INCIDENTS):
        return "incident"
    return "other"
