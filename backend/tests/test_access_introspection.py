"""Code introspection: every statement on document material goes through an access
predicate.

How it works. Every module of ``src/magi`` is parsed (``ast``). A *statement* is an
expression rooted at a query builder: ``select``, ``update``, ``delete``, ``exists``,
``insert`` or ``pg_insert`` (also as ``sa.select`` and the like), ``<session>.get(Model,
...)`` (``Model`` or ``models.Model``), ``text("...")`` or ``text(f"...")`` naming a
protected table, or a call to a function marked as a statement fragment. It is checked
when it involves a protected model (``PROTECTED_MODELS``; a fragment always does).

A statement is covered when its *scope* holds a call to a predicate of
``magi.melchior.access`` or to a registered authorizing helper (``AUTHORIZING_HELPERS``,
matched by module and name, imports resolved; each helper is itself checked to reach a
predicate). The scope is the Python statement holding the query (only the header of an
``if``/``for``/``with``), plus, transitively, every value assigned in the same function
to a local name it uses (``x = ...``, ``x.append(...)``, ``for x in ...``): so
``conditions = [access.visible_to(...)]`` then ``select(...).where(*conditions)``, or
``doc = await _load(...)`` then a query on ``doc.id``, are covered. A statement nested in
a covered statement is covered.

Otherwise the statement needs an exemption marker ``# access: <kind> — <reason>`` with
``<kind>`` in ``EXEMPTION_KINDS``, inside the Python statement or in the comment block
right above it. A module may be exempted as a whole only if listed in
``MODULE_EXEMPTIONS`` and marked ``# access-module: internal — <reason>``. Malformed
markers, and markers attached to no statement on protected material, fail.

Limits (what this test does not prove):

- Coverage is by scope, not by data: a predicate in the scope proves the statement was
  written with one, not that it filters the right rows. The behaviour tests prove that.
- Method calls on objects (``scope.select_chunks()``) resolve to a function of the same
  name in the same module; calls through other aliases are not resolved.
- Statements built at module level, or through an alias of a builder (``s = select``)
  are not seen; ORM writes (``db.add``) are not queries and are not checked.
- A condition assigned to a name counts as covered when a statement using that name
  holds a predicate (one step, not transitively).
- A query that reaches documents only through a table not listed here (for example
  ``collections`` alone) is not checked: collections are listed to every member.
"""

import ast
import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import magi
from magi.melchior import access

SRC = Path(magi.__file__).resolve().parent
ACCESS_MODULE = "melchior/access.py"

PROTECTED_MODELS = frozenset(
    {
        "Document",
        "DocumentVersion",
        "Chunk",
        "VersionChunk",
        "Entity",
        "ChunkEntity",
        "DocumentEntityOverride",
        "MessageContext",
        "MessageContextItem",
        "MessageProvenance",
        "SessionSource",
        "SessionSummary",
        "SessionSummaryAnswer",
        "DocumentComment",
        "ShareRequest",
        "ToolCallRecord",
        "ToolCallDocument",
    }
)
PROTECTED_TABLES = (
    "documents",
    "document_versions",
    "chunks",
    "version_chunks",
    "entities",
    "chunk_entities",
    "document_entity_overrides",
    "message_contexts",
    "message_context_items",
    "message_provenance",
    "session_sources",
    "session_summaries",
    "session_summary_answers",
    "document_comments",
    "share_requests",
    "tool_calls",
    "tool_call_documents",
)
BUILDERS = frozenset({"select", "update", "delete", "exists", "insert", "pg_insert"})
SQLALCHEMY_MODULES = frozenset({"sa", "sqlalchemy"})

# Functions that apply an access predicate on behalf of their caller: (module, name).
AUTHORIZING_HELPERS: frozenset[tuple[str, str]] = frozenset(
    {
        ("casper/routes/documents.py", "_load"),
        ("casper/routes/documents.py", "_load_for_edit"),
        ("casper/routes/comments.py", "_readable"),
        ("casper/routes/share_requests.py", "_open_to"),
        ("casper/routes/share_requests.py", "_select"),
        ("casper/session_templates.py", "_visible"),
        ("casper/notify.py", "_readers"),
        ("melchior/search.py", "documents"),
        ("melchior/search.py", "chunks"),
        ("melchior/search.py", "select_chunks"),
        ("melchior/entity_queries.py", "effective"),
        ("melchior/entity_queries.py", "_related_statement"),
        ("orchestrator/queries.py", "_readable"),
        ("orchestrator/queries.py", "_hidden"),
        ("orchestrator/queries.py", "_session_items"),
        ("orchestrator/pipeline.py", "_visible"),
        ("orchestrator/tools/builtin.py", "_available"),
        ("orchestrator/pipeline.py", "fresh_access"),
    }
)

EXEMPTION_KINDS = frozenset(
    {
        # The result never reaches a user as such: background jobs, lookups whose rows
        # only feed a filtered query, numbers written to the audit log.
        "internal",
        # The rows were authorized by a predicate earlier in the request (a document
        # loaded or locked through a filtered query, ids coming from one).
        "authorized",
        # Reads only the caller's own rows (their own documents, their own session).
        "own",
        # Builds an unfiltered statement or condition for callers to complete. A call
        # to a fragment is itself a statement, so each caller is checked too.
        "fragment",
    }
)
MARKER = re.compile(r"#\s*access:\s*(?P<kind>[a-z]+)\s+(?:—|--|-)\s+(?P<reason>\S.*)$")
MODULE_MARKER = re.compile(r"#\s*access-module:\s*internal\s+(?:—|--|-)\s+\S")
MODULE_EXEMPTIONS = frozenset({"melchior/indexer.py"})

ACCESS_PREDICATES = frozenset(
    name
    for name, value in vars(access).items()
    if callable(value) and getattr(value, "__module__", None) == access.__name__
)

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def module_of(dotted: str) -> str | None:
    """``magi.melchior.access`` -> ``melchior/access.py`` (or a package ``__init__``)."""
    if not dotted.startswith("magi."):
        return None
    rel = dotted.removeprefix("magi.").replace(".", "/")
    if (SRC / f"{rel}.py").exists():
        return f"{rel}.py"
    if (SRC / rel / "__init__.py").exists():
        return f"{rel}/__init__.py"
    return f"{rel}.py"


@dataclass
class Imports:
    modules: dict[str, str] = field(default_factory=dict)  # alias -> module path
    symbols: dict[str, tuple[str, str]] = field(default_factory=dict)  # name -> (mod, name)
    sqlalchemy: set[str] = field(default_factory=lambda: set(SQLALCHEMY_MODULES))


def _imports(tree: ast.Module) -> Imports:
    result = Imports()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "sqlalchemy":
                    result.sqlalchemy.add(a.asname or a.name)
                elif (mod := module_of(a.name)) is not None and a.asname:
                    result.modules[a.asname] = mod
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                alias = a.asname or a.name
                sub = module_of(f"{node.module}.{a.name}")
                if sub is not None and (SRC / sub).exists():
                    result.modules[alias] = sub
                elif (mod := module_of(node.module)) is not None:
                    result.symbols[alias] = (mod, a.name)
    return result


@dataclass
class Statement:
    module: str
    function: str
    line: int
    covered: bool
    markers: list[tuple[int, str]]


@dataclass
class ModuleReport:
    module: str
    exempt: bool
    statements: list[Statement]
    markers: dict[int, str]
    # (function name, called (module, name)) for every call in each function body.
    calls: dict[str, set[tuple[str, str]]]
    fragments: set[str]


class _Analyzer:
    def __init__(self, source: str, module: str, fragments: frozenset[tuple[str, str]]):
        self.module = module
        self.tree = ast.parse(source)
        self.fragments = fragments
        self.imports = _imports(self.tree)
        self.local_defs = {n.name for n in ast.walk(self.tree) if isinstance(n, _FUNCTIONS)}
        self.parent: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(self.tree):
            for child in ast.iter_child_nodes(node):
                self.parent[child] = node
        self.comments: dict[int, str] = {}
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                self.comments[tok.start[0]] = tok.string
        self.lines = source.splitlines()

    # --- resolution ------------------------------------------------------------------

    def resolve(self, call: ast.Call) -> tuple[str, str] | None:
        func = call.func
        if isinstance(func, ast.Name):
            if func.id in self.imports.symbols:
                return self.imports.symbols[func.id]
            if func.id in self.local_defs:
                return (self.module, func.id)
            return None
        if isinstance(func, ast.Attribute):
            base = func.value
            if isinstance(base, ast.Name) and base.id in self.imports.modules:
                return (self.imports.modules[base.id], func.attr)
            if func.attr in self.local_defs:
                return (self.module, func.attr)
        return None

    def is_predicate(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        target = self.resolve(node)
        if target is None:
            return False
        if target[0] == ACCESS_MODULE:
            return target[1] in ACCESS_PREDICATES
        return target in AUTHORIZING_HELPERS

    def _model_arg(self, node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and node.id in PROTECTED_MODELS) or (
            isinstance(node, ast.Attribute) and node.attr in PROTECTED_MODELS
        )

    def _text_names_table(self, call: ast.Call) -> bool:
        if not call.args:
            return False
        arg = call.args[0]
        parts: list[str] = []
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            parts.append(arg.value)
        elif isinstance(arg, ast.JoinedStr):
            parts += [
                v.value
                for v in arg.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            ]
        text = " ".join(parts)
        return any(re.search(rf"\b{t}\b", text, re.I) for t in PROTECTED_TABLES)

    def root_kind(self, node: ast.AST) -> str | None:
        """``"builder"``, ``"protected"`` (always protected) or None."""
        if not isinstance(node, ast.Call):
            return None
        func = node.func
        name = func.id if isinstance(func, ast.Name) else None
        if isinstance(func, ast.Attribute):
            if (
                func.attr in BUILDERS
                and isinstance(func.value, ast.Name)
                and func.value.id in self.imports.sqlalchemy
            ):
                return "builder"
            if func.attr == "get" and node.args and self._model_arg(node.args[0]):
                return "protected"
        if name in BUILDERS:
            return "builder"
        if name == "text" and self._text_names_table(node):
            return "protected"
        target = self.resolve(node)
        if target is not None and target in self.fragments:
            return "protected"
        return None

    # --- structure -------------------------------------------------------------------

    def chain(self, node: ast.AST) -> ast.AST:
        """The whole method chain ``select(...).join(...).where(...)`` around a root."""
        current = node
        while True:
            up = self.parent.get(current)
            if isinstance(up, ast.Attribute) and up.value is current:
                call = self.parent.get(up)
                current = call if isinstance(call, ast.Call) and call.func is up else up
                continue
            return current

    def holder(self, node: ast.AST) -> tuple[ast.stmt, ast.AST]:
        """The Python statement holding ``node`` and the part of it that is the scope
        (the whole simple statement, or the header expression of a compound one)."""
        child = node
        up = self.parent[node]
        while not isinstance(up, ast.stmt):
            child, up = up, self.parent[up]
        simple = not hasattr(up, "body")
        return up, (up if simple else child)

    def enclosing_function(self, node: ast.AST) -> ast.AST | None:
        up = self.parent.get(node)
        while up is not None and not isinstance(up, _FUNCTIONS):
            up = self.parent.get(up)
        return up

    def assignments(self, func: ast.AST | None) -> dict[str, list[ast.AST]]:
        result: dict[str, list[ast.AST]] = {}
        if func is None:
            return result
        for n in ast.walk(func):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    for name in ast.walk(t):
                        if isinstance(name, ast.Name):
                            result.setdefault(name.id, []).append(n.value)
            elif isinstance(n, ast.AnnAssign | ast.AugAssign) and n.value is not None:
                if isinstance(n.target, ast.Name):
                    result.setdefault(n.target.id, []).append(n.value)
            elif isinstance(n, ast.For | ast.AsyncFor | ast.comprehension):
                for name in ast.walk(n.target):
                    if isinstance(name, ast.Name):
                        result.setdefault(name.id, []).append(n.iter)
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("append", "extend", "add", "update")
                and isinstance(n.func.value, ast.Name)
            ):
                result.setdefault(n.func.value.id, []).extend(n.args)
            elif isinstance(n, ast.NamedExpr):
                result.setdefault(n.target.id, []).append(n.value)
        return result

    def scope_has_predicate(self, scope: ast.AST, func: ast.AST | None) -> bool:
        assigned = self.assignments(func)
        seen: set[str] = set()
        todo: list[ast.AST] = [scope]
        while todo:
            part = todo.pop()
            for n in ast.walk(part):
                if self.is_predicate(n):
                    return True
                if isinstance(n, ast.Name) and n.id not in seen:
                    seen.add(n.id)
                    todo.extend(assigned.get(n.id, []))
        return False

    def consumers_have_predicate(self, stmt: ast.stmt, func: ast.AST) -> bool:
        """A statement assigned to a local name (a condition built ahead) is covered when
        a statement using that name holds a predicate in its scope."""
        if not isinstance(stmt, ast.Assign):
            return False
        names = {n.id for t in stmt.targets for n in ast.walk(t) if isinstance(n, ast.Name)}
        for other in ast.walk(func):
            if other is stmt or not isinstance(other, ast.stmt) or hasattr(other, "body"):
                continue
            uses = any(
                isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in names
                for n in ast.walk(other)
            )
            if uses and self.scope_has_predicate(other, func):
                return True
        return False

    def markers_for(self, stmt: ast.stmt) -> list[tuple[int, str]]:
        start = stmt.lineno
        end = stmt.end_lineno or stmt.lineno
        if hasattr(stmt, "body") and stmt.body:  # a compound statement: its header
            end = stmt.body[0].lineno - 1
        # The comment block right above.
        line = start - 1
        while line >= 1 and self.lines[line - 1].strip().startswith("#"):
            line -= 1
        return [
            (n, text)
            for n, text in self.comments.items()
            if line < n <= end and text.lstrip("#").strip().startswith("access:")
        ]

    # --- report ----------------------------------------------------------------------

    def report(self) -> ModuleReport:
        exempt = any(MODULE_MARKER.search(c) for c in self.comments.values())
        statements: list[Statement] = []
        fragments: set[str] = set()
        roots = [n for n in ast.walk(self.tree) if self.root_kind(n) is not None]
        chains = {id(r): self.chain(r) for r in roots}
        covered_chains: set[int] = set()
        pending: list[tuple[ast.AST, ast.AST, ast.stmt, ast.AST | None]] = []
        for root in roots:
            whole = chains[id(root)]
            involves = self.root_kind(root) == "protected" or any(
                self._model_arg(n) for n in ast.walk(whole)
            )
            if not involves:
                continue
            stmt, scope = self.holder(root)
            func = self.enclosing_function(root)
            if func is None:
                continue  # module level: not seen (documented)
            if (
                self.scope_has_predicate(whole, func)
                or self.scope_has_predicate(scope, func)
                or self.consumers_have_predicate(stmt, func)
            ):
                covered_chains.add(id(whole))
            pending.append((root, whole, stmt, func))
        for root, whole, stmt, func in pending:
            covered = id(whole) in covered_chains
            up = self.parent.get(whole)
            while not covered and up is not None and not isinstance(up, _FUNCTIONS):
                if id(up) in covered_chains:
                    covered = True
                up = self.parent.get(up)
            markers = self.markers_for(stmt)
            name = getattr(func, "name", "?")
            for _, text in markers:
                m = MARKER.search(text)
                if m is not None and m["kind"] == "fragment":
                    fragments.add(name)
            statements.append(
                Statement(self.module, name, getattr(root, "lineno", 0), covered, markers)
            )
        calls: dict[str, set[tuple[str, str]]] = {}
        for func in ast.walk(self.tree):
            if isinstance(func, _FUNCTIONS):
                calls[func.name] = calls.get(func.name, set()) | {
                    target
                    for n in ast.walk(func)
                    if isinstance(n, ast.Call) and (target := self.resolve(n)) is not None
                }
        return ModuleReport(self.module, exempt, statements, self.comments, calls, fragments)


def analyze_source(
    source: str, module: str, fragments: frozenset[tuple[str, str]] = frozenset()
) -> ModuleReport:
    return _Analyzer(source, module, fragments).report()


def violations(report: ModuleReport, *, allow_module_exemption: bool) -> list[str]:
    problems: list[str] = []
    exempt = report.exempt and allow_module_exemption
    if report.exempt and not allow_module_exemption:
        problems.append(f"{report.module}: module-wide access exemption is not allowed here")
    used: set[int] = set()
    for s in report.statements:
        used |= {line for line, _ in s.markers}
        if s.covered or exempt or s.markers:
            continue
        problems.append(
            f"{s.module}:{s.line} {s.function}: statement on document material "
            "without an access predicate or marker"
        )
    for line, text in report.markers.items():
        if not text.lstrip("#").strip().startswith("access:"):
            continue
        m = MARKER.search(text)
        if m is None or m["kind"] not in EXEMPTION_KINDS:
            problems.append(f"{report.module}:{line} malformed access marker: {text!r}")
        elif line not in used:
            problems.append(f"{report.module}:{line} access marker on no protected statement")
    return problems


def _sources() -> Iterator[tuple[str, str]]:
    for path in sorted(SRC.rglob("*.py")):
        yield path.relative_to(SRC).as_posix(), path.read_text(encoding="utf-8")


def _reports() -> list[ModuleReport]:
    sources = list(_sources())
    fragments = frozenset(
        (module, name)
        for module, source in sources
        for name in analyze_source(source, module).fragments
    )
    return [analyze_source(source, module, fragments) for module, source in sources]


def test_every_statement_on_document_material_applies_an_access_predicate() -> None:
    reports = _reports()
    assert any(r.fragments for r in reports), "expected the known statement fragments"
    assert sum(len(r.statements) for r in reports) > 50, "the scan found too little"
    problems: list[str] = []
    for report in reports:
        problems += violations(report, allow_module_exemption=report.module in MODULE_EXEMPTIONS)
    assert problems == []


def test_registered_helpers_exist_and_apply_a_predicate() -> None:
    calls = {(r.module, f): targets for r in _reports() for f, targets in r.calls.items()}
    assert [h for h in AUTHORIZING_HELPERS if h not in calls] == []
    # Each helper reaches a predicate directly or through other grounded helpers.
    grounded = {
        h
        for h in AUTHORIZING_HELPERS
        if any(m == ACCESS_MODULE and n in ACCESS_PREDICATES for m, n in calls[h])
    }
    changed = True
    while changed:
        changed = False
        for h in AUTHORIZING_HELPERS - grounded:
            if calls[h] & grounded:
                grounded.add(h)
                changed = True
    assert grounded == set(AUTHORIZING_HELPERS)
    assert {"visible_to", "allowed_for", "readable_in_sessions"} <= ACCESS_PREDICATES


def test_module_exemptions_are_used() -> None:
    sources = dict(_sources())
    for module in MODULE_EXEMPTIONS:
        assert analyze_source(sources[module], module).exempt, module


# --- the checker itself --------------------------------------------------------------

PRELUDE = (
    "from sqlalchemy import select, update, delete, exists, text\n"
    "from sqlalchemy.dialects.postgresql import insert as pg_insert\n"
    "from magi.melchior import access, models\n"
    "from magi.casper.routes.documents import _load\n"
)


def _check(body: str) -> list[str]:
    source = PRELUDE + body
    first = analyze_source(source, "sample.py")
    fragments = frozenset(("sample.py", name) for name in first.fragments)
    return violations(analyze_source(source, "sample.py", fragments), allow_module_exemption=False)


def test_checker_flags_unfiltered_statements() -> None:
    assert _check(
        """
async def leak(db, doc_id):
    return (await db.execute(select(Document).where(Document.id == doc_id))).scalar()
"""
    )
    # Formatting and a chained builder do not hide it.
    assert _check(
        """
async def leak(db):
    stmt = (
        select(Chunk.content)
            .join(Document,
                  Document.id == Chunk.document_id)
    )
    return await db.execute(stmt)
"""
    )
    assert _check("async def leak(db, i):\n    return await db.get(Document, i)\n")
    assert _check("async def leak(db, i):\n    return await db.get(models.Document, i)\n")
    assert _check(
        "async def leak(db):\n    return await db.execute(text('SELECT * FROM chunks'))\n"
    )
    assert _check(
        "async def leak(db, t):\n    return await db.execute(text(f'SELECT {t} FROM chunks'))\n"
    )
    assert _check(
        "async def leak(db):\n    await db.execute(update(SessionSource).values(state='x'))\n"
    )
    assert _check("async def leak(db):\n    await db.execute(pg_insert(Entity).values())\n")
    # Per statement: a filtered query does not cover an unfiltered one beside it.
    assert _check(
        """
async def mixed(db, user):
    await db.execute(select(Document).where(access.visible_to(user)))
    return await db.execute(select(Chunk.content))
"""
    )
    # A caller of an unfiltered fragment is checked like a direct query.
    assert _check(
        """
def _base():
    # access: fragment — callers add the predicate
    return select(Document)


async def leak(db, i):
    return await db.execute(_base().where(Document.id == i))
"""
    )
    # A function merely named like a predicate, outside ``melchior.access``, is not one.
    assert _check(
        """
def visible_to(user):
    return True


async def fake(db, user):
    return await db.execute(select(Document).where(visible_to(user)))
"""
    )


def test_checker_accepts_predicates_helpers_flow_and_markers() -> None:
    assert not _check(
        """
async def ok(db, user):
    return await db.execute(select(Document).where(access.visible_to(user)))
"""
    )
    # Through local names: a list of conditions, a statement extended later.
    assert not _check(
        """
async def ok(db, user, kind):
    conditions = [access.visible_to(user)]
    if kind:
        conditions.append(Document.kind == kind)
    stmt = select(Document.id)
    stmt = stmt.where(*conditions)
    return await db.execute(stmt)
"""
    )
    # A document loaded through a registered helper (resolved through its import).
    assert not _check(
        """
async def ok(db, ctx, i):
    doc = await _load(db, ctx, i)
    return await db.execute(select(DocumentVersion).where(DocumentVersion.document_id == doc.id))
"""
    )
    assert not _check(
        """
async def ok(db):
    # access: internal — maintenance job, never answers a user
    return await db.execute(select(Chunk))
"""
    )
    # A subquery inside a filtered statement.
    assert not _check(
        """
async def ok(db, user):
    sub = 1
    return await db.execute(
        select(Document).where(access.visible_to(user), exists().where(Chunk.id == sub))
    )
"""
    )
    # Queries on other tables need nothing.
    assert not _check("async def ok(db):\n    return await db.execute(select(User))\n")


def test_checker_rejects_bad_and_stale_markers() -> None:
    assert _check(
        """
async def bad(db):
    # access: because I said so
    return await db.execute(select(Chunk))
"""
    )
    assert _check(
        """
async def bad(db):
    # access: trusted — unknown kind
    return await db.execute(select(Chunk))
"""
    )
    assert _check("def stale():\n    # access: internal — nothing here\n    return 1\n")
    # A marker covers its own statement only.
    assert _check(
        """
async def bad(db):
    # access: internal — the first one only
    await db.execute(select(Chunk))
    return await db.execute(select(Document))
"""
    )


# --- chat sessions -------------------------------------------------------------------

SESSION_ACCESS_MODULE = "casper/session_access.py"
SESSION_PREDICATES = frozenset(
    {"readable_by", "owned_by", "shared_with", "of_deleted_owner", "retained", "load"}
)
SESSION_MODELS = frozenset({"ChatSession", "SessionMember"})


class _SessionAnalyzer(_Analyzer):
    """The same analysis, for statements on chat sessions in the routes: each one must
    go through a predicate of ``magi.casper.session_access`` (or ``load``)."""

    def _model_arg(self, node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and node.id in SESSION_MODELS) or (
            isinstance(node, ast.Attribute) and node.attr in SESSION_MODELS
        )

    def is_predicate(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        target = self.resolve(node)
        return (
            target is not None
            and target[0] == SESSION_ACCESS_MODULE
            and (target[1] in SESSION_PREDICATES)
        )


def session_violations(source: str, module: str) -> list[str]:
    report = _SessionAnalyzer(source, module, frozenset()).report()
    return [
        f"{s.module}:{s.line} {s.function}: statement on chat sessions without a "
        "session_access predicate"
        for s in report.statements
        if not s.covered
    ]


def test_session_statements_in_routes_apply_a_session_predicate() -> None:
    sources = dict(_sources())
    routes = {m: s for m, s in sources.items() if m.startswith("casper/routes/")}
    assert "casper/routes/chat_sessions.py" in routes
    assert SESSION_ACCESS_MODULE in sources
    problems = [p for module, source in routes.items() for p in session_violations(source, module)]
    assert problems == []
    statements = sum(
        len(_SessionAnalyzer(s, m, frozenset()).report().statements) for m, s in routes.items()
    )
    assert statements >= 5, "the scan found too little"


def test_session_checker_flags_unfiltered_statements() -> None:
    prelude = (
        "from sqlalchemy import select\n"
        "from magi.casper import session_access\n"
        "from magi.casper.models import ChatSession\n"
    )
    leak = prelude + (
        "async def leak(db, i):\n"
        "    return await db.execute(select(ChatSession).where(ChatSession.id == i))\n"
    )
    assert session_violations(leak, "sample.py")
    assert session_violations(
        prelude + "async def leak(db, i):\n    return await db.get(ChatSession, i)\n", "sample.py"
    )
    ok = prelude + (
        "async def ok(db, user):\n"
        "    return await db.execute(select(ChatSession).where(session_access.readable_by(user)))\n"
    )
    assert not session_violations(ok, "sample.py")
