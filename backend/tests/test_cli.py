"""Command line: create-admin."""

import os
import subprocess
import sys
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi import cli
from magi.casper import auth_service, security
from magi.casper.models import AuditEvent, Role, User
from magi.cli import CliError, create_admin

pytestmark = pytest.mark.integration

ADMIN_PASSWORD = "an admin passphrase"  # noqa: S105


def run_cli(*args: str, password: str | None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("MAGI_ADMIN_PASSWORD", None)
    if password is not None:
        env["MAGI_ADMIN_PASSWORD"] = password
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "magi.cli", *args],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )


async def test_create_admin(db_session: AsyncSession, api_client: AsyncClient) -> None:
    user = await create_admin(db_session, "Root", ADMIN_PASSWORD)
    role = await db_session.get(Role, user.role_id)
    assert role is not None and role.name == "admin" and role.is_system
    assert user.is_active and not user.must_change_password
    assert security.verify_password(user.password_hash, ADMIN_PASSWORD)

    event = (await db_session.execute(select(AuditEvent))).scalar_one()
    assert event.action == "user.created" and event.actor_username == "cli"
    assert ADMIN_PASSWORD not in str(event.details)

    r = await api_client.post(
        "/api/v1/auth/login", json={"username": "root", "password": ADMIN_PASSWORD}
    )
    assert r.status_code == 200 and r.json()["state"] == "full"


async def test_create_admin_refuses_duplicate_case_insensitive(db_session: AsyncSession) -> None:
    await create_admin(db_session, "root", ADMIN_PASSWORD)
    with pytest.raises(CliError, match="already exists"):
        await create_admin(db_session, "ROOT", ADMIN_PASSWORD)


async def test_create_admin_enforces_password_policy(db_session: AsyncSession) -> None:
    with pytest.raises(CliError, match="at least 12"):
        await create_admin(db_session, "root", "short")
    assert (await db_session.execute(select(User))).first() is None


def test_cli_main_end_to_end(clean_db: None) -> None:
    ok = run_cli("create-admin", "--username", "root", password=ADMIN_PASSWORD)
    assert ok.returncode == 0, ok.stderr
    assert "root" in ok.stdout and ADMIN_PASSWORD not in ok.stdout + ok.stderr

    dup = run_cli("create-admin", "--username", "root", password=ADMIN_PASSWORD)
    assert dup.returncode == 1 and "already exists" in dup.stderr


def test_password_without_terminal_or_env_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAGI_ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(CliError, match="MAGI_ADMIN_PASSWORD"):
        cli._read_password()


def test_prompted_passwords_must_match(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAGI_ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter(["first passphrase", "second passphrase"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(answers))
    with pytest.raises(CliError, match="do not match"):
        cli._read_password()


async def test_unlock(db_session: AsyncSession, make_user: Any, clock: Any) -> None:
    from datetime import timedelta

    user = await make_user("alice")
    user.failed_logins = 3
    user.locked_until = clock.now() + timedelta(days=1)
    await db_session.commit()
    await cli.unlock(db_session, "ALICE")
    await db_session.refresh(user)
    assert user.failed_logins == 0 and user.locked_until is None
    event = (await db_session.execute(select(AuditEvent))).scalar_one()
    assert event.action == "user.unlocked" and event.actor_username == "cli"
    assert event.actor_id is None and event.target_id == str(user.id)
    with pytest.raises(CliError, match="does not exist"):
        await cli.unlock(db_session, "nobody")


async def test_reset_password(
    db_session: AsyncSession, make_user: Any, client_for: Any, api_client: AsyncClient
) -> None:
    user = await make_user("alice")
    old = await client_for(user)
    with pytest.raises(CliError, match="at least 12"):
        await cli.reset_password(db_session, "alice", "short")
    await cli.reset_password(db_session, "alice", ADMIN_PASSWORD)
    await db_session.refresh(user)
    assert user.must_change_password
    assert (await old.get("/api/v1/auth/me")).status_code == 401
    r = await api_client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": ADMIN_PASSWORD}
    )
    assert r.status_code == 200 and r.json()["state"] == "restricted"
    events = (await db_session.execute(select(AuditEvent))).scalars().all()
    resets = [e for e in events if e.action == "password.reset"]
    assert len(resets) == 1 and resets[0].actor_username == "cli"
    assert ADMIN_PASSWORD not in str(resets[0].details)


def test_cli_unlock_and_reset_end_to_end(clean_db: None) -> None:
    assert run_cli("create-admin", "--username", "root", password=ADMIN_PASSWORD).returncode == 0
    r = run_cli("unlock", "--username", "root", password=None)
    assert r.returncode == 0, r.stderr
    r = run_cli("reset-password", "--username", "root", password="a fresh admin phrase")
    assert r.returncode == 0, r.stderr
    r = run_cli("unlock", "--username", "ghost", password=None)
    assert r.returncode == 1 and "does not exist" in r.stderr


@pytest.mark.parametrize("key", ["CHANGE_ME", "too-short"])
def test_cli_fails_fast_on_bad_secret_key(key: str) -> None:
    env = dict(os.environ, MAGI_SECRET_KEY=key)
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "magi.cli", "unlock", "--username", "x"],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    assert r.returncode == 1
    assert "MAGI_SECRET_KEY" in r.stderr and key not in r.stderr.replace("MAGI_SECRET_KEY", "")


async def test_create_admin_names_who_is_already_there(
    db_session: AsyncSession, capsys: pytest.CaptureFixture[str]
) -> None:
    await create_admin(db_session, "root", ADMIN_PASSWORD)
    assert capsys.readouterr().err == ""
    await create_admin(db_session, "second", ADMIN_PASSWORD)
    assert capsys.readouterr().err == (
        "notice: 1 account(s) already exist; administrators: 'root'\n"
    )
    assert await auth_service.get_user_by_username(db_session, "second") is not None
