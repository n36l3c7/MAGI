"""The API as it is frozen: the OpenAPI document, the error codes, the events of the streams
and which routes an API key may call. No database.

To accept a change of the OpenAPI document, rewrite the snapshot and review its diff:

    MAGI_UPDATE_SNAPSHOT=1 uv run pytest tests/test_api_contract.py
"""

import ast
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from magi.casper import api_keys, deps, permissions
from magi.main import create_app
from tests.error_codes import SOURCE, error_codes
from tests.test_rule_matrix_permissions import _routes

SNAPSHOT = Path(__file__).resolve().parent / "data" / "openapi.snapshot.json"
PAGE = Path(__file__).resolve().parents[2] / "docs" / "api.md"
UPDATE = "MAGI_UPDATE_SNAPSHOT=1 uv run pytest tests/test_api_contract.py"
METHODS = ("get", "post", "put", "patch", "delete")


# --- the OpenAPI document --------------------------------------------------------------


def _without_texts(node: Any) -> Any:
    # A property called ``description`` is a schema (an object); a documentation text is not.
    if isinstance(node, dict):
        return {
            key: _without_texts(value)
            for key, value in node.items()
            if not (key in ("description", "summary") and isinstance(value, str))
        }
    if isinstance(node, list):
        return [_without_texts(item) for item in node]
    return node


def _current() -> dict[str, Any]:
    document = _without_texts(create_app().openapi())
    del document["info"]["version"]
    # Through JSON, so that it compares with what was read from the file.
    loaded: dict[str, Any] = json.loads(json.dumps(document))
    return loaded


def _snapshot() -> dict[str, Any]:
    if os.environ.get("MAGI_UPDATE_SNAPSHOT"):
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(
            json.dumps(_current(), indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    loaded: dict[str, Any] = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return loaded


def _fields(
    document: dict[str, Any],
    schema: dict[str, Any],
    path: str = "",
    seen: frozenset[str] = frozenset(),
) -> Iterator[tuple[str, str, bool]]:
    """(path, type, required) of a schema and of everything in it."""
    if ref := schema.get("$ref"):
        name = ref.rsplit("/", 1)[1]
        if name not in seen:
            target = document["components"]["schemas"][name]
            yield from _fields(document, target, path, seen | {name})
        return
    for variant in [*schema.get("anyOf", []), *schema.get("oneOf", []), *schema.get("allOf", [])]:
        yield from _fields(document, variant, path, seen)
    if kind := schema.get("type"):
        yield path, kind, False
    required = set(schema.get("required", []))
    for name, inner in schema.get("properties", {}).items():
        child = f"{path}.{name}"
        yield child, "", name in required
        yield from _fields(document, inner, child, seen)
    if "items" in schema:
        yield from _fields(document, schema["items"], f"{path}[]", seen)
    if isinstance(extra := schema.get("additionalProperties"), dict):
        yield from _fields(document, extra, f"{path}{{}}", seen)


def _shape(
    document: dict[str, Any], content: dict[str, Any]
) -> tuple[dict[str, set[str]], set[str]]:
    types: dict[str, set[str]] = {}
    required: set[str] = set()
    for media, body in content.items():
        for path, kind, needed in _fields(document, body.get("schema", {}), media):
            found = types.setdefault(path, set())
            if kind:
                found.add(kind)
            if needed:
                required.add(path)
    return types, required


def _parent(path: str) -> str:
    return path.rsplit(".", 1)[0]


def _operations(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        f"{method.upper()} {path}": operation
        for path, item in document["paths"].items()
        for method, operation in item.items()
        if method in METHODS
    }


def breaking_changes(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    found: list[str] = []
    before, after = _operations(old), _operations(new)
    for name, was in before.items():
        now = after.get(name)
        if now is None:
            found.append(f"{name}: removed")
            continue
        # Answers: nothing may disappear or change its type.
        for status, response in was["responses"].items():
            if not status.startswith("2"):
                continue
            if status not in now["responses"]:
                found.append(f"{name}: no longer answers {status}")
                continue
            then, _ = _shape(old, response.get("content", {}))
            today, _ = _shape(new, now["responses"][status].get("content", {}))
            for path, kinds in then.items():
                if path not in today:
                    found.append(f"{name}: response field {path} removed")
                elif kinds != today[path]:
                    found.append(f"{name}: response field {path} changed type")
        # Requests: nothing new may be required, no type may change.
        then, needed = _shape(old, was.get("requestBody", {}).get("content", {}))
        today, needs = _shape(new, now.get("requestBody", {}).get("content", {}))
        for path in sorted(needs - needed):
            if _parent(path) in then:
                found.append(f"{name}: request field {path} is now required")
        for path, kinds in then.items():
            if path in today and not kinds <= today[path]:
                found.append(f"{name}: request field {path} changed type")
        if now.get("requestBody", {}).get("required") and not was.get("requestBody", {}).get(
            "required"
        ):
            found.append(f"{name}: a body is now required")
        parameters = {(p["in"], p["name"]): p for p in was.get("parameters", [])}
        for parameter in now.get("parameters", []):
            key = (parameter["in"], parameter["name"])
            earlier = parameters.get(key)
            if parameter.get("required") and not (earlier and earlier.get("required")):
                found.append(f"{name}: parameter {key[1]} is now required")
            if earlier is None:
                continue
            was_type = {k for _, k, _ in _fields(old, earlier.get("schema", {})) if k}
            is_type = {k for _, k, _ in _fields(new, parameter.get("schema", {})) if k}
            if not was_type <= is_type:
                found.append(f"{name}: parameter {key[1]} changed type")
    return found


def test_no_breaking_change() -> None:
    found = breaking_changes(_snapshot(), _current())
    assert not found, (
        "breaking change of the API (paths under /api/v1 are stable from 1.0.0):\n"
        + "\n".join(found)
    )


def test_the_openapi_document_is_the_snapshot() -> None:
    assert _current() == _snapshot(), (
        f"the OpenAPI document changed. If that is meant, run `{UPDATE}` and review the diff"
    )


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda d: d["paths"]["/api/v1/collections"].pop("get"), "removed"),
        (
            lambda d: d["components"]["schemas"]["CollectionOut"]["properties"].pop("name"),
            "response field",
        ),
        (
            lambda d: d["components"]["schemas"]["CollectionOut"]["properties"]["name"].update(
                type="integer"
            ),
            "changed type",
        ),
        (
            lambda d: d["components"]["schemas"]["LoginRequest"]["required"].append("transport"),
            "now required",
        ),
    ],
)
def test_the_comparison_sees_a_breaking_change(change: Any, expected: str) -> None:
    changed = _current()
    change(changed)
    assert any(expected in line for line in breaking_changes(_current(), changed))


def test_operation_ids_are_unique_and_no_schema_is_named_after_a_module() -> None:
    document = _current()
    ids = [operation["operationId"] for operation in _operations(document).values()]
    assert len(ids) == len(set(ids))
    assert not [name for name in document["components"]["schemas"] if "__" in name]


# --- error codes -----------------------------------------------------------------------


def test_every_error_code_is_documented_and_no_other() -> None:
    text = PAGE.read_text(encoding="utf-8")
    table = text.split("\n## Error codes\n", 1)[1].split("\n## ", 1)[0]
    listed = re.findall(r"^\| `([a-z0-9_]+)` \|", table, re.MULTILINE)
    codes = error_codes()
    assert codes - set(listed) == set(), "add these codes to docs/api.md"
    assert set(listed) - codes == set(), "docs/api.md lists codes nothing answers"
    assert len(listed) == len(set(listed)), "docs/api.md lists a code twice"


# --- stream events ---------------------------------------------------------------------

_EMITTERS = frozenset({"send", "publish", "sse_event", "_direct", "_answer"})
_SOURCES = (
    "orchestrator/turn.py",
    "casper/live.py",
    "casper/notification_stream.py",
)
# Passed between the run and the live channel, never sent to a client.
_INTERNAL = frozenset({"run", "saved", "closed"})


def _events() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for name in _SOURCES:
        for node in ast.walk(ast.parse((SOURCE / name).read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if called == "append" and node.args and isinstance(node.args[0], ast.Tuple):
                # The changes of a run, collected as (event, step, call).
                first = node.args[0].elts[0]
            elif called == "send" and name != "orchestrator/turn.py":
                continue  # ``bus.send``: between processes.
            elif called in _EMITTERS and node.args:
                first = node.args[0]
            else:
                continue
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                continue
            event = first.value
            if event in _INTERNAL or not re.fullmatch(r"[a-z_]+(\.[a-z_]+)*", event):
                continue
            keys = found.setdefault(event, set())
            if len(node.args) > 1 and isinstance(node.args[1], ast.Dict):
                keys |= {str(k.value) for k in node.args[1].keys if isinstance(k, ast.Constant)}
    return found


def _returned_keys(module: str, function: str) -> set[str]:
    for node in ast.walk(ast.parse((SOURCE / module).read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef) and node.name == function:
            returned = next(n.value for n in ast.walk(node) if isinstance(n, ast.Return))
            assert isinstance(returned, ast.Dict)
            return {str(k.value) for k in returned.keys if isinstance(k, ast.Constant)}
    raise AssertionError(f"{function} is gone")


def test_the_stream_events_are_pinned() -> None:
    assert _events() == PINNED_EVENTS


def test_the_data_of_done_and_error_is_pinned() -> None:
    assert _returned_keys("orchestrator/turn.py", "_done_payload") == DONE_KEYS
    assert _returned_keys("orchestrator/turn.py", "error_event") == {"code", "message"}


def test_every_stream_event_is_documented() -> None:
    text = PAGE.read_text(encoding="utf-8")
    missing = {e for e in PINNED_EVENTS if f"`{e}`" not in text}
    assert not missing, "add these events to docs/api.md"


# --- API keys --------------------------------------------------------------------------

_ROW = re.compile(
    r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)` \| [^|]*\| ([^|]*)\|", re.MULTILINE
)
_ONLY_KEYS = re.compile(r"/api/v1/integrations/nik/(ping|sessions|runs)(/|$)")


def _calls(dependant: Any) -> Iterator[Any]:
    for inner in dependant.dependencies:
        yield inner.call
        yield from _calls(inner)


def test_the_key_column_is_what_the_guard_does() -> None:
    """The guard is a deny list, so a new route is open to keys unless somebody decides
    otherwise: the row in ``docs/api.md`` is that decision, and it has to be true."""
    listed = {(m, p): k.strip() for m, p, k in _ROW.findall(PAGE.read_text(encoding="utf-8"))}
    wrong = []
    for path, route in _routes(create_app().router):
        if not path.startswith("/api/"):
            continue
        wanted = [p for c in _calls(route.dependant) if (p := deps.required_permission(c))]
        for method in route.methods or ():
            refused = api_keys.is_excluded(method, re.sub(r"\{[^}]+\}", "x", path)) or any(
                not set(p.split("|")) & permissions.KEY_ALLOWED_PERMISSIONS for p in wanted
            )
            real = "no" if refused else "only" if _ONLY_KEYS.match(path) else "yes"
            if listed.get((method, path)) != real:
                wrong.append(f"{method} {path}: the guard says {real!r}")
    assert not wrong, "the Key column of docs/api.md: " + "; ".join(sorted(wrong))


DONE_KEYS = {
    "message_id",
    "stop_reason",
    "usage",
    "citations",
    "grounding",
    "step_count",
    "tools",
    "limit_reached",
    "context",
    "attachments",
}

# Event name: the top-level keys of its data, where the source spells them out. The others
# take them from a model or a variable.
PINNED_EVENTS: dict[str, set[str]] = {
    "answer.delta": {"text"},
    "answer.done": {"grounding", "status"},
    "answer.error": set(),
    "answer.phase": set(),
    "answer.reset": set(),
    "answer.snapshot": {"limit", "retrieved_count", "steps", "text"},
    "answer.started": {"message_id"},
    "answer.suggestions": {"suggestions"},
    "answer.withheld": set(),
    "delta": {"text"},
    "done": set(),
    "draft": {"author_id", "text"},
    "error": set(),
    "evaluation.progress": {"run_id"},
    "floor": set(),
    "limit_reached": set(),
    "message": {"message"},
    "notifications.sync": {"unread"},
    "phase": {
        "excluded",
        "personal_sources_disabled",
        "phase",
        "retrieved_count",
        "step",
        "warnings",
    },
    "presence": {"participants"},
    "reset": set(),
    "revoked": set(),
    "session": {"reason"},
    "step": set(),
    "tool_call": set(),
    "tool_result": set(),
}
