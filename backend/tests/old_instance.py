"""An instance as 0.20.0 left it: a database at 0024 with rows in every table that lasts.

Nothing here is built from the models of today: the tables are reflected from the database,
and the secrets were made by the code of 0.20.0.
"""

import asyncio
import hashlib
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pgvector.sqlalchemy  # noqa: F401  (the vector type, for the reflection)
from sqlalchemy import MetaData, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from magi.melchior.embedding import FakeEmbedder

HEAD_OF_0_20 = "0024"

# Written by the code of 0.20.0 with this key, password, TOTP secret and provider key.
SECRET_KEY = "upgrade-test-secret-key-of-0.20.0-0123456789"  # noqa: S105
PASSWORD = "the old admin passphrase"  # noqa: S105
PASSWORD_HASH = (
    "$argon2id$v=19$m=1024,t=1,p=1$A9332lr2ri31YcdumWbtYA"  # noqa: S105
    "$j4a90Ie+vMMYvHA8xR/hLA1ip4fvRtcTDJSp8LUj9So"
)
TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"  # noqa: S105
TOTP_ENCRYPTED = (
    "gAAAAABrNW-48zrxr6cqMLfP1Jam3rHjeQnB3gn2JrC1OO24q9WlrEHXIqfBYEUmmm6gJOM46kQreAUq7yGg6UN9"
    "XUFlvRVxEnIVg3jq8ce7U2FG4U8wdZICprBnj4RruCiZMZoQSs4I"
)
PROVIDER_KEY = "sk-not-a-real-key-0.20"
PROVIDER_KEY_ENCRYPTED = (
    "gAAAAABrNW-4p9toxpFpZEb392IXSyfVl3en211nGmEIabVefdnMsVFZ2k_uOX3Idfesc5mIRL7P6b9Pzvws83Yh"
    "xjujeZEX1YL_ALbhGqXkIa02nPSsF_4="
)

LOGIN_TOKEN = "a-login-token-issued-by-0.20.0"  # noqa: S105
KEY_SECRET = "K" * 43
API_KEY = f"magi_oldkey01_{KEY_SECRET}"
REVOKED_KEY = f"magi_oldkey02_{KEY_SECRET}"

ORIGINAL = b"%PDF-1.4 the original file, as imported by 0.20.0"
ATTACHED = b"attached to a question in 0.20.0"

Row = dict[str, Any]


def digest_of(value: str | bytes) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def stored_path(content: bytes) -> str:
    digest = digest_of(content)
    return f"originals/{digest[:2]}/{digest[2:4]}/{digest}"


class Filler:
    """Inserts into the tables as they are in the database. A column that is not there fails."""

    def __init__(self, conn: AsyncConnection, tables: MetaData, ids: dict[str, uuid.UUID]) -> None:
        self.conn, self.tables, self.ids = conn, tables, ids

    async def add(self, table: str, name: str | None = None, /, **values: Any) -> uuid.UUID:
        """One row; ``name`` gives it an id to refer to it by."""
        new = uuid.uuid4()
        if name is not None:
            self.ids[name] = values["id"] = new
        await self.conn.execute(self.tables.tables[table].insert().values(**values))
        return new

    async def id_of(self, table: str, name: str) -> uuid.UUID:
        found = await self.conn.execute(
            text(f'SELECT id FROM "{table}" WHERE name = :n'),  # noqa: S608
            {"n": name},
        )
        self.ids[name] = found.scalar_one()
        return self.ids[name]

    async def allowed(self, table: str, constraint: str) -> list[str]:
        """The values a CHECK of the form ``column IN (...)`` lets in."""
        found = await self.conn.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = :c AND conrelid = CAST(:t AS regclass)"
            ),
            {"c": constraint, "t": table},
        )
        return re.findall(r"'([^']+)'::character varying", found.scalar_one())


@asynccontextmanager
async def filler(url: URL, ids: dict[str, uuid.UUID]) -> AsyncIterator[Filler]:
    """In one transaction, on the tables as they are now."""
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            tables = MetaData()
            await conn.run_sync(tables.reflect)
            yield Filler(conn, tables, ids)
    finally:
        await engine.dispose()


async def _people(f: Filler, now: datetime) -> None:
    await f.id_of("roles", "admin")
    await f.id_of("roles", "editor")
    await f.id_of("roles", "reader")
    await f.add(
        "roles", "analyst", name="analyst", permissions=["sessions.use", "documents.read_shared"]
    )
    await f.add(
        "roles",
        "team lead",
        name="team lead",
        permissions=["sessions.use", "users.manage"],
        mfa_required=True,
    )
    user: Row = {"password_hash": PASSWORD_HASH, "created_at": now - timedelta(days=30)}
    for name, role in (("ada", "admin"), ("bob", "editor"), ("cleo", "reader"), ("dan", "analyst")):
        await f.add(
            "users",
            name,
            username=name,
            display_name=name.title(),
            email=f"{name}@example.org",
            role_id=f.ids[role],
            answer_language="it" if name == "bob" else None,
            personal_instructions="Short answers." if name == "bob" else "",
            **user,
        )
    await f.add(
        "users",
        "mia",
        username="mia",
        display_name="Mia",
        role_id=f.ids["team lead"],
        totp_secret_encrypted=TOTP_ENCRYPTED,
        totp_enabled_at=now,
        **user,
    )
    await f.add(
        "users",
        "off",
        username="off",
        display_name="Off",
        role_id=f.ids["reader"],
        is_active=False,
        **user,
    )
    # 0.20.0 kept nothing of a deleted user but a tombstone.
    gone = uuid.uuid4()
    f.ids["gone"] = gone
    await f.add(
        "users",
        id=gone,
        username=f"deleted-{gone}",
        display_name="Deleted user",
        role_id=f.ids["reader"],
        is_active=False,
        deleted_at=now - timedelta(days=5),
    )
    await f.add("recovery_codes", user_id=f.ids["mia"], code_hash=digest_of("code"))
    await f.add(
        "login_sessions",
        user_id=f.ids["bob"],
        token_hash=digest_of(LOGIN_TOKEN),
        state="full",
        created_at=now - timedelta(minutes=5),
        last_seen_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(days=1),
    )
    for public_id, revoked in (("oldkey01", None), ("oldkey02", now)):
        await f.add(
            "api_keys",
            user_id=f.ids["bob"],
            public_id=public_id,
            secret_hash=digest_of(KEY_SECRET),
            name=public_id,
            scopes=["sessions.use", "documents.read_shared"],
            created_at=now - timedelta(days=1),
            expires_at=now + timedelta(days=30),
            revoked_at=revoked,
        )


async def _document(
    f: Filler, name: str, author: str, collection: str, versions: list[str], **values: Any
) -> None:
    """A document with its versions, each indexed as one chunk with its entities."""
    await f.add(
        "documents",
        name,
        collection_id=f.ids[collection],
        author_id=f.ids[author],
        title=name,
        index_status="ready",
        **{"kind": "native", "visibility": "shared", **values},
    )
    for number, content in enumerate(versions, start=1):
        version, chunk = f"{name} v{number}", f"{name} c{number}"
        await f.add(
            "document_versions",
            version,
            document_id=f.ids[name],
            number=number,
            content=content,
            content_hash=digest_of(content),
            created_by=f.ids[author],
        )
        await f.add(
            "chunks",
            chunk,
            document_id=f.ids[name],
            content=content,
            content_hash=digest_of(content),
            heading_path="Notes",
            token_count=len(content.split()),
            embedding=FakeEmbedder.vector(content),
        )
        await f.add("version_chunks", version_id=f.ids[version], ordinal=0, chunk_id=f.ids[chunk])
    await f.conn.execute(
        text("UPDATE documents SET current_version_id = :v WHERE id = :d"),
        {"v": f.ids[f"{name} v{len(versions)}"], "d": f.ids[name]},
    )


async def _knowledge(f: Filler, now: datetime) -> None:
    await f.id_of("collections", "General")
    await f.add(
        "collections",
        "Restricted",
        name="Restricted",
        allowed_providers=["local"],
        created_by=f.ids["ada"],
        review_interval_days=90,
    )
    await _document(
        f,
        "runbook",
        "ada",
        "General",
        ["Draft of the quokka containment runbook", "Quokka containment runbook for 203.0.113.7"],
        tlp="green",
        tags=["ir"],
        doc_type="runbook",
    )
    await _document(
        f,
        "report",
        "bob",
        "General",
        ["Extracted wombat report"],
        kind="imported",
        tlp="green",
        text_source="extracted",
        original_path=stored_path(ORIGINAL),
        original_mime="application/pdf",
        original_sha256=digest_of(ORIGINAL),
        original_size=len(ORIGINAL),
        text_modified=True,
    )
    await _document(f, "restricted", "ada", "Restricted", ["Numbat procedure"], tlp="green")
    # Rule 1: Bob's alone, administrators excluded.
    await _document(f, "private", "bob", "General", ["Axolotl notes of Bob"], visibility="personal")
    await _document(f, "trashed", "ada", "General", ["Dugong page"], deleted_at=now)
    await f.add("entities", "address", type="ip", value="203.0.113.7")
    await f.add("chunk_entities", chunk_id=f.ids["runbook c2"], entity_id=f.ids["address"])
    await f.add(
        "document_entity_overrides",
        document_id=f.ids["runbook"],
        entity_id=f.ids["address"],
        action="add",
    )
    await f.add(
        "document_comments",
        document_id=f.ids["runbook"],
        version_number=2,
        author_id=f.ids["bob"],
        body="Still true?",
        written_while_personal=False,
        mentions=[f.ids["ada"]],
    )
    await f.add(
        "share_requests",
        document_id=f.ids["private"],
        version_number=1,
        title="private",
        doc_type="other",
        tags=[],
        tlp="amber",
        collection_id=f.ids["General"],
        collection_name="General",
        requested_by=f.ids["bob"],
    )
    await f.add("file_removals", path=stored_path(b"waiting to be removed"))


async def _session(f: Filler, name: str, owner: str, now: datetime, **values: Any) -> None:
    await f.add(
        "sessions",
        name,
        owner_id=f.ids[owner],
        title=name,
        updated_at=now,
        **{"provider": "claude", "model": "old-model", **values},
    )


async def _turn(
    f: Filler, session: str, asker: str, documents: list[str], now: datetime, **answer: Any
) -> None:
    """The first question of a session and its answer, with the context sent and saved."""
    question, name = f"{session} question", f"{session} answer"
    at: Row = {"created_at": now, "updated_at": now}
    await f.add(
        "messages",
        question,
        session_id=f.ids[session],
        seq=1,
        role="user",
        content="How is it contained?",
        status="complete",
        author_id=f.ids[asker],
        **at,
    )
    await f.add(
        "messages",
        name,
        session_id=f.ids[session],
        seq=2,
        role="assistant",
        **{
            "content": "Isolate the host [1].",
            "status": "complete",
            "provider": "claude",
            "model": "old-model",
            "input_tokens": 100,
            "output_tokens": 20,
            "completed_at": now,
            "grounding": "sourced",
            **at,
            **answer,
        },
    )
    await f.add(
        "message_contexts",
        message_id=f.ids[name],
        question_message_id=f.ids[question],
        provider="claude",
        model="old-model",
        prompt_version="8",
        budget_tokens=8000,
        composition={"documents": 40, "question": 5},
        system_prompt="You are MAGI.",
        user_turn="How is it contained?",
    )
    for ordinal, document in enumerate(documents, start=1):
        version = 2 if document == "runbook" else 1
        await f.add(
            "message_context_items",
            message_id=f.ids[name],
            ordinal=ordinal,
            label=str(ordinal),
            origin="retrieved",
            document_id=f.ids[document],
            version_id=f.ids[f"{document} v{version}"],
            chunk_id=f.ids[f"{document} c{version}"],
            title=document,
            content=f"passage of {document}",
            token_count=6,
            reasons=["semantic"],
            scores={"semantic": 0.9},
            cited=True,
        )
        await f.add("message_provenance", message_id=f.ids[name], document_id=f.ids[document])


async def _sessions(f: Filler, now: datetime) -> None:
    await f.add(
        "session_templates",
        "template",
        owner_id=f.ids["ada"],
        name="Triage",
        visibility="shared",
        instructions="Be brief.",
    )
    await _session(f, "of ada", "ada", now, reasoning=True, template_id=f.ids["template"])
    await _turn(f, "of ada", "ada", ["runbook"], now)
    # Shared by Bob, with an answer that cites a document only he may read.
    await _session(
        f, "of bob", "bob", now, visibility="shared", answer_language="it", instructions="In short"
    )
    await f.add("session_members", session_id=f.ids["of bob"], user_id=f.ids["cleo"], level="read")
    await _turn(f, "of bob", "bob", ["runbook", "private"], now)
    # Being written when 0.20.0 was stopped for the upgrade.
    long_ago = now - timedelta(hours=1)
    await _session(f, "cut off", "dan", now)
    await _turn(
        f, "cut off", "dan", [], long_ago, status="streaming", content="Half", completed_at=None
    )

    for table in ("session_collections", "session_sources", "session_pins", "session_label_links"):
        values: Row = {"session_id": f.ids["of ada"]}
        if table == "session_collections":
            values["collection_id"] = f.ids["General"]
        elif table == "session_sources":
            values |= {"document_id": f.ids["runbook"], "state": "pinned"}
        elif table == "session_pins":
            values["user_id"] = f.ids["ada"]
        else:
            await f.add("session_labels", "label", user_id=f.ids["ada"], name="incident")
            values["label_id"] = f.ids["label"]
        await f.add(table, **values)
    await f.add(
        "session_summaries",
        "summary",
        session_id=f.ids["of ada"],
        up_to_message_id=f.ids["of ada answer"],
        up_to_seq=2,
        text="So far",
        provider="claude",
        model="old-model",
    )
    await f.add(
        "session_summary_answers",
        summary_id=f.ids["summary"],
        message_id=f.ids["of ada answer"],
    )
    await f.add(
        "attachments",
        "attachment",
        session_id=f.ids["of ada"],
        message_id=f.ids["of ada question"],
        author_id=f.ids["ada"],
        filename="log.txt",
        media_type="text/plain",
        kind="file",
        size=len(ATTACHED),
        sha256=digest_of(ATTACHED),
        stored_path=stored_path(ATTACHED),
        text_status="ready",
        extracted_text=ATTACHED.decode(),
        tlp="green",
    )
    link: Row = {"attachment_id": f.ids["attachment"]}
    await f.add(
        "message_attachments", message_id=f.ids["of ada question"], ordinal=1, status="sent", **link
    )
    await f.add("message_attachment_provenance", message_id=f.ids["of ada answer"], **link)
    await f.add(
        "answer_feedback",
        message_id=f.ids["of ada answer"],
        user_id=f.ids["ada"],
        rating="down",
        reasons=["incomplete"],
    )


async def _instance(f: Filler, now: datetime) -> None:
    await f.conn.execute(
        text("UPDATE providers SET enabled = true, api_key_encrypted = :k WHERE id = 'openai'"),
        {"k": PROVIDER_KEY_ENCRYPTED},
    )
    await f.add(
        "model_settings",
        provider_id="local",
        model_id="old-thinker",
        manual=True,
        display_name="Old thinker",
        vision=False,
        reasoning=True,
    )
    await f.add("model_prices", provider_id="claude", model="old-model", input_per_million=3)
    await f.add("provider_budgets", provider_id="claude", monthly_limit=50)
    embedder = {"name": FakeEmbedder.model_name, "dimension": FakeEmbedder.dimension}
    for key, value in (
        ("max_upload_mb", 77),
        ("context_token_budget", 9000),
        ("embedding_model", embedder),
    ):
        await f.add("instance_settings", key=key, value=value, updated_by=f.ids["ada"])
    for purpose in await f.allowed("usage_events", "ck_usage_events_purpose"):
        await f.add(
            "usage_events",
            provider_id="claude",
            model="old-model",
            user_id=f.ids["ada"],
            input_tokens=100,
            output_tokens=20,
            created_at=now,
            purpose=purpose,
        )
    # Every kind 0.20.0 knew: a migration that writes the list again may forget one.
    for kind in await f.allowed("notifications", "ck_notifications_kind"):
        await f.add("notifications", user_id=f.ids["ada"], kind=kind)
    for kind in await f.allowed("notification_preferences", "ck_notification_preferences_kind"):
        await f.add("notification_preferences", user_id=f.ids["bob"], kind=kind, enabled=False)
    await f.add(
        "audit_events",
        "audit",
        actor_id=f.ids["ada"],
        actor_username="ada",
        action="user.created",
        target_type="user",
        target_id=str(f.ids["bob"]),
        details={"role": "editor"},
    )
    await f.add(
        "status_events", at=now, module="balthasar", check_name="claude", to_state="operational"
    )
    await f.add("eval_cases", "case", question="Where?", kind="semantic")
    await f.add("eval_runs", "eval", status="done", provider_id="claude", metrics={"hit": 1})
    await f.add(
        "eval_results",
        run_id=f.ids["eval"],
        position=1,
        case_id=f.ids["case"],
        question="Where?",
        kind="semantic",
        passed=True,
    )


async def fill(url: URL, ids: dict[str, uuid.UUID]) -> None:
    """``ids``: filled with the id of every row that has a name."""
    now = datetime.now(UTC)
    async with filler(url, ids) as f:
        await _people(f, now)
        await _knowledge(f, now)
        await _sessions(f, now)
        await _instance(f, now)


def write_files(data_dir: Path) -> None:
    for content in (ORIGINAL, ATTACHED):
        write_file(data_dir, content)


def write_file(data_dir: Path, content: bytes) -> None:
    file = data_dir / stored_path(content)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content)


def rows_of(url: URL, *, unlogged: bool = False) -> dict[str, list[Row]]:
    """Every row of every table, as JSON. ``unlogged``: of the tables that hold only what
    running processes tell each other, instead of the ones that last."""

    async def read() -> dict[str, list[Row]]:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                names = await conn.execute(
                    text(
                        "SELECT relname FROM pg_class "
                        "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' "
                        "AND CAST(relpersistence AS text) = :p AND relname <> 'alembic_version'"
                    ),
                    {"p": "u" if unlogged else "p"},
                )
                found = {}
                for name in names.scalars().all():
                    rows = await conn.execute(
                        text(f'SELECT to_jsonb(t) FROM "{name}" t')  # noqa: S608
                    )
                    found[name] = list(rows.scalars())
                return found
        finally:
            await engine.dispose()

    return asyncio.run(read())


def on_server(url: URL, statement: str) -> None:
    """Outside any transaction, connected to another database of the same server."""

    async def go() -> None:
        engine = create_async_engine(
            url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
        )
        try:
            async with engine.connect() as conn:
                await conn.execute(text(statement))
        finally:
            await engine.dispose()

    asyncio.run(go())
