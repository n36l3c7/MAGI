"""Sources with more tools than can be declared to a model.

Such a source marks most of its tools as not ``declared`` and offers, beside them, the two made
here: one that searches them and one that calls one of them. The loop carries both out itself,
no code of the source is involved, and neither is a way around anything:

- the search returns only tools the runner may use at that moment, for that provider;
- a call through ``call_operation`` becomes a call of the tool it names before anything else
  happens (``tool_runner``): the arguments are checked against the schema of that tool, and its
  kind, permission, fingerprint, confirmation, record and audit are the ones of that tool.
"""

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from magi.orchestrator.models import ToolKind
from magi.orchestrator.tools import SEPARATOR, Tool

FIND: Final = "find"
CALL: Final = "call"

MAX_FOUND = 8
# Schemas longer than this are left out of a list of several: search again by the exact name.
MAX_LISTED_SCHEMA_CHARS = 3000
_WORD = re.compile(r"[a-z0-9]+")


def doors(
    source: str,
    label: str,
    *,
    permission: str,
    result_tlp: str,
    allowed_providers: frozenset[str],
) -> list[Tool]:
    """The two tools through which the others of ``source`` are reached."""

    def tool(role: str, title: str, description: str, properties: dict[str, Any]) -> Tool:
        return Tool(
            name=f"{source}{SEPARATOR}{role}_operation",
            title=title,
            description=description,
            parameters={
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
            kind=ToolKind.READ,
            permission=permission,
            handler=None,
            result_tlp=result_tlp,
            allowed_providers=allowed_providers,
            implementation="loop",
            catalogue=role,
        )

    return [
        tool(
            FIND,
            f"Find a {label} operation",
            f"Search the operations of {label} you can call, beyond the declared tools. Returns "
            "name, description and the JSON Schema of the arguments of the best matches. Search "
            "with English words for the thing and the action (for example: incident notes add), "
            "or with an exact name.",
            {"query": {"type": "string", "minLength": 1, "maxLength": 200}},
        ),
        tool(
            CALL,
            f"Call a {label} operation",
            f"Call one operation of {label} found with the search. `operation` is its exact "
            "name, `arguments` an object that fits its schema. Operations that change something "
            "are shown to a person, who confirms or refuses them.",
            {
                "operation": {"type": "string", "minLength": 1, "maxLength": 64},
                "arguments": {"type": "object"},
            },
        ),
    ]


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _score(tool: Tool, wanted: Sequence[str]) -> int:
    name, title = set(_words(tool.name)), set(_words(tool.title))
    body = _words(tool.description)
    score = 0
    for word in wanted:
        stem = word[:-1] if len(word) > 3 and word.endswith("s") else word
        for words, weight in ((name, 4), (title, 3), (body, 1)):
            if any(w == word or w.startswith(stem) for w in words):
                score += weight
    return score


def search(tools: Sequence[Tool], query: str) -> list[Tool]:
    """The best matches for ``query``; one alone when it is an exact name."""
    if exact := [t for t in tools if t.name == query.strip()]:
        return exact
    wanted = list(dict.fromkeys(_words(query)))
    scored = [(s, t) for t in tools if (s := _score(t, wanted)) > 0]
    # What reads comes before what writes, then by name: the same question, the same answer.
    scored.sort(key=lambda p: (-p[0], p[1].kind is ToolKind.WRITE, p[1].name))
    return [t for _, t in scored[:MAX_FOUND]]


def describe(found: Sequence[Tool], total: int) -> str:
    """Plain text for the model."""
    if not found:
        return f"Nothing matches. {total} operations can be searched: try other words."
    parts = []
    for tool in found:
        effect = (
            "changes something, needs a confirmation" if tool.kind is ToolKind.WRITE else "read"
        )
        text = json.dumps(tool.parameters, ensure_ascii=False, separators=(",", ":"))
        if len(found) > 1 and len(text) > MAX_LISTED_SCHEMA_CHARS:
            text = "(long: search for the exact name to see it)"
        parts.append(f"{tool.name} ({effect})\n{tool.description}\narguments: {text}")
    return "\n\n".join(parts)


def target(arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The tool a call through ``call_operation`` names, and the arguments for it. The arguments
    were checked against the schema of ``call_operation``."""
    return str(arguments["operation"]).strip(), dict(arguments["arguments"])
