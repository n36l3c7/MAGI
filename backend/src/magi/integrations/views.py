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
MAX_META: Final = 6
# A nested object of a nested object is flattened too when it has no more plain values than this.
_SMALL: Final = 8
# A larger count than this is not believed.
_MAX_COUNT: Final = 10**12

# Under these names an object holds the list it is really about, the first one found.
_LISTS: Final = (
    *("output", "results", "items", "hits", "data", "rows"),
    *("incidents", "alerts", "indicators", "iocs", "entries"),
)
_TOO_DEEP: Final = "[nested too deeply, not shown]"


class FieldView(BaseModel):
    name: str
    value: str


class _View(BaseModel):
    # What is said beside the answer: the run of a command, the plain values beside a list.
    meta: list[FieldView] = Field(default_factory=list)


class TableView(_View):
    kind: Literal["table"]
    columns: list[str]
    rows: list[list[str]]
    # How many rows the answer has; ``shown`` of them are here.
    total: int
    shown: int


class RecordView(_View):
    kind: Literal["record"]
    fields: list[FieldView]


class TextView(_View):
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


def _plain(value: Any) -> bool:
    return value is None or isinstance(value, str | int | float)


def _table_cell(value: Any) -> str:
    """As ``_cell``, but a list of plain values is its items."""
    if not isinstance(value, list) or not all(map(_plain, value)):
        return _cell(value)
    # More items than this cannot be in a cell anyway.
    items = value[: MAX_CELL_CHARS + 1]
    return _cell(
        ", ".join(
            v[: MAX_CELL_CHARS * 2] if isinstance(v, str) else "" if v is None else _compact(v)
            for v in items
        )
    )


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _meta(pairs: list[tuple[str, Any]]) -> list[FieldView]:
    return [
        FieldView(name=_cut(name, MAX_NAME_CHARS), value=_cell(value))
        for name, value in pairs[:MAX_META]
    ]


def _scalars(value: dict[str, Any], *without: str) -> list[tuple[str, Any]]:
    return [
        (k, v) for k, v in value.items() if k not in without and _plain(v) and v not in (None, "")
    ]


def _table(
    columns: list[str], lines: list[list[Any]], total: int, meta: list[FieldView]
) -> TableView:
    """``lines``: the values of each row, in the order of ``columns``."""
    names = [_cut(c, MAX_NAME_CHARS) for c in columns[:MAX_COLUMNS]]
    view = TableView(kind="table", columns=names, rows=[], total=total, shown=MAX_ROWS, meta=meta)
    used = _size(view.model_dump())
    cells: list[list[str]] = []
    for values in lines[:MAX_ROWS]:
        line = [_table_cell(v) for v in values[: len(names)]]
        line += [""] * (len(names) - len(line))
        used += _size(line) + 2
        if used > MAX_VIEW_BYTES:
            break
        cells.append(line)
    view.rows, view.shown = cells, len(cells)
    return view


def _objects(rows: list[dict[str, Any]], total: int, meta: list[FieldView]) -> TableView:
    shown = rows[:MAX_ROWS]
    keys: dict[str, None] = {}
    for row in shown:
        keys.update(dict.fromkeys(row))
    columns = list(keys)[:MAX_COLUMNS]
    return _table(columns, [[row.get(c) for c in columns] for row in shown], total, meta)


def _flat(key: str, value: Any) -> list[tuple[str, Any]]:
    """One level of an object, and one more for a small object of plain values inside it."""
    if not isinstance(value, dict) or not value:
        return [(key, value)]
    pairs: list[tuple[str, Any]] = []
    for name, inner in value.items():
        small = isinstance(inner, dict) and 0 < len(inner) <= _SMALL
        if small and all(map(_plain, inner.values())):
            pairs += [(f"{key}.{name}.{k}", v) for k, v in inner.items()]
        else:
            pairs.append((f"{key}.{name}", inner))
    return pairs


def _record(value: dict[str, Any], meta: list[FieldView]) -> RecordView | None:
    view = RecordView(kind="record", fields=[], meta=meta)
    used = _size(view.model_dump())
    for key, inner in value.items():
        for name, found in _flat(key, inner):
            item = FieldView(name=_cut(name, MAX_NAME_CHARS), value=_cell(found))
            used += _size(item.model_dump()) + 2
            if len(view.fields) >= MAX_FIELDS or used > MAX_VIEW_BYTES:
                return view
            view.fields.append(item)
    return view if view.fields else None


def text_view(text: str) -> TextView | None:
    cut = _cut(text, MAX_TEXT_CHARS)
    return TextView(kind="text", text=cut) if cut else None


def _count(value: Any, least: int) -> int:
    """The number of items a wrapper or a header states, never less than are there."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value <= _MAX_COUNT:
        return max(value, least)
    return least


def _rows(value: Any) -> list[dict[str, Any]] | None:
    if isinstance(value, list) and all(isinstance(v, dict) for v in value):
        return value
    return None


def _columns_and_rows(value: dict[str, Any], meta: list[FieldView]) -> TableView | None:
    """A table given as the names of its columns and the values of each row."""
    columns, rows = value.get("columns"), value.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list) or (rows and not columns):
        return None
    if not all(isinstance(c, str) for c in columns) or not all(isinstance(r, list) for r in rows):
        return None
    beside = _meta([(m.name, m.value) for m in meta] + _scalars(value, "columns", "rows"))
    return _table(columns, rows, _count(value.get("count"), len(rows)), beside)


def _listed(value: dict[str, Any], total: str | None, meta: list[FieldView]) -> TableView | None:
    """The table of the list an object is about: the largest list of objects it holds, else an
    empty one under a name that says so."""
    lists = {name: rows for name, inner in value.items() if (rows := _rows(inner)) is not None}
    full = [name for name, rows in lists.items() if rows]
    if full:
        key = max(full, key=lambda name: len(lists[name]))
    elif not value.get("error"):
        # An empty list beside an error is not what the answer is about.
        empty = next((name for name in _LISTS if name in lists), None)
        if empty is None:
            return None
        key = empty
    else:
        return None
    # The count beside a list of any other name may be of something else.
    stated, used = total, ""
    if key in _LISTS and "total" in value:
        stated, used = value["total"], "total"
    count = _count(stated, len(lists[key]))
    also = [("also", f"{name} ({len(lists[name])})") for name in full if name != key]
    beside = [(m.name, m.value) for m in meta] + also + _scalars(value, used)
    return _objects(lists[key], count, _meta(beside))


def _answer(
    value: Any, total: str | None, meta: list[FieldView]
) -> TableView | RecordView | TextView | None:
    if (rows := _rows(value)) is not None:
        return _objects(rows, _count(total, len(rows)), meta)
    if isinstance(value, dict):
        if (table := _columns_and_rows(value, meta)) is not None:
            return table
        # One with an ``id`` is a thing itself, whatever lists it carries.
        if "id" not in value and (table := _listed(value, total, meta)) is not None:
            return table
        return _record(value, meta)
    if value is None or value == "":
        return None
    view = text_view(value if isinstance(value, str) else _compact(value))
    if view is not None:
        view.meta = meta
    return view


def build(value: Any, total: str | None = None) -> TableView | RecordView | TextView | None:
    """The view of a JSON answer. ``total``: the count stated beside it (``X-Total-Count``)."""
    if not (isinstance(value, dict) and {"command", "status", "output"} <= value.keys()):
        return _answer(value, total, [])
    # The run of a command: the answer is its output.
    error = value.get("error")
    said = [("command", value["command"]), ("status", value["status"])]
    if error:
        said.append(("error", error))
    meta = _meta(said)
    if value["status"] == "failed" and error:
        view = text_view(error if isinstance(error, str) else _compact(error))
        if view is not None:
            view.meta = meta
            return view
    return _answer(value["output"], total, meta)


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
