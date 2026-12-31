"""What 0.21.0 and later store: rows in every table added since 0.20.0, unlogged ones too,
on top of ``tests.old_instance``."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import URL

from magi.casper import mail
from magi.integrations import nik
from magi.orchestrator import checkpoint
from tests.old_instance import Filler, digest_of, filler, stored_path, write_file

NIK_KEY = "nik-not-a-real-key"
SMTP_PASSWORD = "smtp-not-a-real-password"  # noqa: S105
RECOVERY_BODY = "https://magi.example.org/recover#token=not-a-real-token"
RECOVERY_TOKEN = "not-a-real-token"  # noqa: S105

KEPT = b"a file of a deleted user, still kept"
SENT = b"sent with a question since 0.21.0"
UNSENT = b"uploaded and not sent yet"


def write_files(data_dir: Path) -> None:
    for content in (KEPT, SENT, UNSENT):
        write_file(data_dir, content)


async def _attachment(f: Filler, name: str, content: bytes, message: str | None) -> None:
    await f.add(
        "attachments",
        name,
        session_id=f.ids["of bob"],
        message_id=None if message is None else f.ids[message],
        author_id=f.ids["bob"],
        filename=f"{name}.txt",
        media_type="text/plain",
        kind="file",
        size=len(content),
        sha256=digest_of(content),
        stored_path=stored_path(content),
    )


async def _deleted_user(f: Filler, now: datetime) -> None:
    await f.add(
        "user_deletions",
        user_id=f.ids["gone"],
        username="gina",
        display_name="Gina",
        role_id=f.ids["reader"],
        deleted_by=f.ids["ada"],
        deleted_at=now - timedelta(days=5),
        purge_at=now + timedelta(days=25),
    )
    await f.add(
        "documents",
        "kept",
        collection_id=f.ids["General"],
        author_id=f.ids["gone"],
        title="Notes of Gina",
        kind="imported",
        original_path=stored_path(KEPT),
        original_sha256=digest_of(KEPT),
    )
    await f.add(
        "user_restore_requests",
        user_id=f.ids["gone"],
        username="gina",
        role_id=f.ids["reader"],
        requested_by=f.ids["ada"],
        requested_at=now,
        expires_at=now + timedelta(days=3),
    )


async def _running_answer(f: Filler, now: datetime) -> None:
    """Of Bob, after one step, waiting for a person to allow a write, by a process that a
    restored database does not know."""
    at = {"created_at": now - timedelta(hours=1), "updated_at": now - timedelta(hours=1)}
    session = {"session_id": f.ids["of bob"]}
    await f.add(
        "messages",
        "second question",
        seq=3,
        role="user",
        content="And now?",
        status="complete",
        author_id=f.ids["bob"],
        **session,
        **at,
    )
    await f.add(
        "messages",
        "running",
        seq=4,
        role="assistant",
        status="streaming",
        provider="claude",
        model="old-model",
        tools="available",
        **session,
        **at,
    )
    message = {"message_id": f.ids["running"]}
    f.ids["process"] = uuid.uuid4()
    await f.add(
        "message_runs",
        claim_id=uuid.uuid4(),
        instance_id=f.ids["process"],
        input=checkpoint.asked_with(
            asker_id=f.ids["bob"],
            include_shared=True,
            session_shared=True,
            api_key=None,
            max_tokens=1000,
            max_steps=None,
            vision=None,
        ),
        checkpoint="{}",
        **message,
    )
    await f.add(
        "message_steps",
        step=1,
        status="complete",
        started_at=now,
        completed_at=now,
        model_turn='{"calls": []}',
        **message,
    )
    for ordinal, tool, kind, status in (
        (1, "search", "read", "done"),
        (2, "nik.close", "write", "awaiting_confirmation"),
    ):
        await f.add(
            "tool_calls",
            tool,
            step=1,
            ordinal=ordinal,
            tool=tool,
            kind=kind,
            status=status,
            arguments={"query": "quokka"},
            result_text="found" if kind == "read" else "",
            result_view={"rows": [[1]]},
            found="[]",
            requested_at=now,
            **message,
        )
    await f.add(
        "tool_call_documents",
        tool_call_id=f.ids["search"],
        document_id=f.ids["runbook"],
        version_id=f.ids["runbook v2"],
    )
    await f.add("message_tool_provenance", tool_call_id=f.ids["search"], **message)


async def _tools_and_nik(f: Filler, now: datetime) -> None:
    await f.add("tool_settings", name="search", enabled=False, needs_review=True)
    await f.add(
        "session_tool_approvals",
        session_id=f.ids["of bob"],
        tool="nik.close",
        fingerprint="f",
        approved_by=f.ids["bob"],
        approved_at=now,
    )
    await f.add(
        "session_verdicts",
        session_id=f.ids["of bob"],
        verdict="true_positive",
        confidence=90,
        severity="high",
        set_by=f.ids["bob"],
        created_at=now,
    )
    await f.add("integrations", "nik", kind="nik", base_url="https://nik.example.org")
    await f.conn.execute(
        text("UPDATE integrations SET api_key_encrypted = :k WHERE id = :i"),
        {"k": nik.encrypt_key(f.ids["nik"], NIK_KEY), "i": f.ids["nik"]},
    )
    owned = {"integration_id": f.ids["nik"]}
    await f.add(
        "integration_snapshots",
        document={"openapi": "3.1.0"},
        digest="d",
        fetched_at=now,
        attempted_at=now,
        **owned,
    )
    await f.add("integration_accounts", user_id=f.ids["bob"], external_username="robert", **owned)
    await f.add(
        "integration_sessions",
        session_id=f.ids["of bob"],
        kind="nik",
        incident_id="42",
        tlp="amber",
        created_at=now,
        **owned,
    )
    await f.add(
        "integration_runs",
        session_id=f.ids["of bob"],
        message_id=f.ids["running"],
        request_key="playbook-1",
        request_hash="h",
        starts_session=True,
        created_at=now,
        **owned,
    )


async def _mail(f: Filler, now: datetime) -> None:
    await f.add(
        "mail_settings",
        id=1,
        enabled=True,
        host="smtp.example.org",
        from_address="magi@example.org",
        password_encrypted=mail.encrypt_password(SMTP_PASSWORD),
    )
    soon = now + timedelta(minutes=30)
    await f.add(
        "mail_outbox",
        "recovery mail",
        kind="recovery",
        to_address="bob@example.org",
        user_id=f.ids["bob"],
        body=mail.encrypt_body(RECOVERY_BODY),
        expires_at=soon,
    )
    await f.add(
        "mail_outbox",
        kind="password_changed",
        to_address="ada@example.org",
        expires_at=now,
        sent_at=now,
    )
    await f.add(
        "password_recoveries",
        "recovery",
        user_id=f.ids["bob"],
        token_hash=digest_of(RECOVERY_TOKEN),
        created_at=now,
        expires_at=soon,
    )


async def _of_running_processes(f: Filler, now: datetime) -> None:
    later = now + timedelta(hours=1)
    await f.add("api_instances", id=f.ids["process"])
    await f.add(
        "live_presence",
        instance_id=f.ids["process"],
        session_id=f.ids["of bob"],
        user_id=f.ids["bob"],
        level="write",
    )
    await f.add(
        "live_answers",
        message_id=f.ids["running"],
        session_id=f.ids["of bob"],
        instance_id=f.ids["process"],
        asker_id=f.ids["bob"],
        owner_id=f.ids["bob"],
    )
    await f.add(
        "live_drafts", session_id=f.ids["of bob"], author_id=f.ids["bob"], text="being typed"
    )
    await f.add(
        "model_calls_in_flight",
        provider_id="claude",
        model="old-model",
        purpose="summary",
        max_tokens=10,
        expires_at=later,
    )
    await f.add(
        "shared_windows",
        name="login",
        subject="bob",
        hits=[now],
        admitted=False,
        expires_at=later,
    )
    await f.add(
        "shared_leases",
        id=uuid.uuid4(),
        name="uploads",
        subject="bob",
        active=True,
        expires_at=later,
    )


async def fill(url: URL, ids: dict[str, uuid.UUID]) -> None:
    """On a database filled by ``tests.old_instance`` and upgraded; ``ids`` are its names."""
    now = datetime.now(UTC)
    async with filler(url, ids) as f:
        await f.add("folders", "folder", collection_id=f.ids["General"], name="Runbooks")
        await f.conn.execute(
            text("UPDATE documents SET folder_id = :f WHERE id = :d"),
            {"f": f.ids["folder"], "d": f.ids["runbook"]},
        )
        await _attachment(f, "sent", SENT, "of bob question")
        await _attachment(f, "unsent", UNSENT, None)
        await _deleted_user(f, now)
        await _running_answer(f, now)
        await _tools_and_nik(f, now)
        await _mail(f, now)
        await _of_running_processes(f, now)
