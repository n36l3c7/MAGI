"""The error codes the API can answer, read from the source. ``docs/api.md`` lists them and
``tests/test_api_contract.py`` compares the two: a new way of raising an error has to be added
here (``RAISERS``), or the codes it raises stay invisible."""

import ast
import re
from pathlib import Path

from magi.casper import accounts, auth_service
from magi.casper.routes import auth as auth_routes
from magi.orchestrator.turn import ERROR_MESSAGES

SOURCE = Path(__file__).resolve().parents[1] / "src" / "magi"

# What refuses with a code. The code is the first argument that looks like one.
RAISERS = frozenset(
    {
        "api_error",
        "AuthServiceError",
        "BadDocument",
        "ClientError",
        "EvaluationError",
        "ExtractionError",
        "FormatError",
        "MelchiorError",
        "ProviderUnavailable",
        "_conflict",
        "_refused",
        "_unprocessable",
    }
)

# Command line only: nothing of it answers a request.
_SKIPPED = ("backup/", "cli.py")

_CODE = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")


def _constants(tree: ast.Module) -> dict[str, str]:
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name) and isinstance(node.value.value, str):
                    found[target.id] = node.value.value
    return found


def _scan() -> set[str]:
    trees = {
        path.relative_to(SOURCE).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(SOURCE.rglob("*.py"))
    }
    constants = {name: _constants(tree) for name, tree in trees.items()}
    modules = {"magi." + name.removesuffix(".py").replace("/", "."): name for name in trees}
    found: set[str] = set()
    for name, tree in trees.items():
        if name.startswith(_SKIPPED):
            continue
        names = dict(constants[name])
        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module is None:
                continue
            for alias in node.names:
                local = alias.asname or alias.name
                if f"{node.module}.{alias.name}" in modules:
                    aliases[local] = modules[f"{node.module}.{alias.name}"]
                elif node.module in modules:
                    value = constants[modules[node.module]].get(alias.name)
                    if value is not None:
                        names[local] = value

        def values(node: ast.expr, names: dict[str, str], aliases: dict[str, str]) -> list[str]:
            if isinstance(node, ast.Constant):
                return [node.value] if isinstance(node.value, str) else []
            if isinstance(node, ast.Name):
                return [names[node.id]] if node.id in names else []
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                module = aliases.get(node.value.id)
                value = constants[module].get(node.attr) if module else None
                return [] if value is None else [value]
            if isinstance(node, ast.IfExp):
                return values(node.body, names, aliases) + values(node.orelse, names, aliases)
            return []

        for node in ast.walk(tree):
            candidates: list[ast.expr] = []
            if isinstance(node, ast.Dict):
                candidates = [
                    value
                    for key, value in zip(node.keys, node.values, strict=True)
                    if isinstance(key, ast.Constant) and key.value == "code"
                ]
            elif isinstance(node, ast.Call):
                called = getattr(node.func, "id", getattr(node.func, "attr", ""))
                candidates = [k.value for k in node.keywords if k.arg == "code"]
                if called in RAISERS:
                    for argument in node.args:
                        if any(map(_CODE.fullmatch, values(argument, names, aliases))):
                            candidates.append(argument)
                            break
            for candidate in candidates:
                found |= {v for v in values(candidate, names, aliases) if _CODE.fullmatch(v)}
    return found


def error_codes() -> set[str]:
    # Set through a variable or a tuple: named here.
    indirect = {
        *(code for _, code, _ in accounts.GUARDED_PERMISSIONS),
        auth_service.RESTRICTION_PASSWORD_CHANGE,
        auth_service.RESTRICTION_MFA_ENROLLMENT,
        auth_routes._INVALID_LOGIN[1],
        "update_failed",
        *ERROR_MESSAGES,
    }
    return _scan() | indirect
