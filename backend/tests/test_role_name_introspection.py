"""Code introspection: no authorization decision depends on a role name.

The backend checks permissions, never role names; the system administrator role is
identified by ``roles.is_admin_role``. This test parses every module of ``src/magi``
and fails on:

- a comparison (``==``, ``!=``, ``in``, ``not in``) where one side is the ``name`` of a
  role (an attribute ``name`` on an expression whose text mentions ``role``, such as
  ``role.name``, ``Role.name`` or ``ctx.role.name``);
- ``<role>.name.in_(...)``;
- a comparison against a system role name (``"admin"``, ``"editor"``, ``"reader"``),
  alone or inside a tuple, list or set literal.

A line may be exempted with ``# role-name: <reason>``. One is used today: the role
rename check in ``casper/routes/roles.py`` compares old and new names to detect a
rename, which is not an authorization decision.

Limits: a role name copied into a differently named variable first (``n = role.name``
then ``n == "x"``) is only caught when compared with a system role name literal; names
compared through a helper function are not seen.
"""

import ast
import io
import tokenize
from pathlib import Path

import magi

SRC = Path(magi.__file__).resolve().parent
SYSTEM_ROLE_NAMES = frozenset({"admin", "editor", "reader"})
MARKER = "# role-name:"


def _is_role_name(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "name"
        and "role" in ast.unparse(node.value).lower()
    )


def _is_system_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and node.value.lower() in SYSTEM_ROLE_NAMES
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return any(_is_system_name(e) for e in node.elts)
    return False


def offenders(source: str) -> list[int]:
    tree = ast.parse(source)
    exempt = {
        tok.start[0]
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT and tok.string.startswith(MARKER)
    }
    lines: list[int] = []
    for node in ast.walk(tree):
        bad = False
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            bad = any(_is_role_name(o) for o in operands) or any(
                _is_system_name(o) for o in operands
            )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "in_"
        ):
            bad = _is_role_name(node.func.value)
        line = getattr(node, "lineno", 0)
        if bad and line not in exempt:
            lines.append(line)
    return lines


def test_no_decision_compares_role_names() -> None:
    found = [
        f"{path.relative_to(SRC).as_posix()}:{line}"
        for path in sorted(SRC.rglob("*.py"))
        for line in offenders(path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_checker_catches_role_name_comparisons() -> None:
    assert offenders("if role.name == ADMIN: pass\n")
    assert offenders("select(Role).where(Role.name == 'x')\n")
    assert offenders("ok = ctx.role.name in allowed\n")
    assert offenders("ok = name in ('admin', 'editor')\n")
    assert offenders("ok = 'reader' != value\n")
    assert offenders("select(Role).where(Role.name.in_(names))\n")
    assert not offenders("if role.is_admin_role: pass\n")
    assert not offenders("order = func.lower(Role.name)\n")
    assert not offenders("ok = user.name == other.name\n")
    assert not offenders("if role.name == x:  # role-name: display only\n    pass\n")
