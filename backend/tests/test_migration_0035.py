"""Migration 0035: from 0034, down and up again; a session that reasoned asks for "high"."""

import uuid

import pytest
from alembic import command
from sqlalchemy.engine import URL

from tests.conftest import alembic_config
from tests.test_migration_0009 import run

pytestmark = pytest.mark.integration

COLUMNS = (
    "SELECT column_name FROM information_schema.columns "
    "WHERE table_name = 'model_settings' AND column_name LIKE 'tools%' ORDER BY 1"
)
LEVELS = (
    "SELECT s.title, s.reasoning FROM sessions s JOIN users u ON u.id = s.owner_id "
    "WHERE u.username = :n ORDER BY s.title"
)


def test_0035_from_0034_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    name = f"mig35-{uuid.uuid4().hex}"[:32]
    try:
        command.downgrade(cfg, "0034")
        assert run(url, COLUMNS) == []
        run(url, "INSERT INTO roles (name, permissions) VALUES (:n, '{}') RETURNING id", n=name)
        run(
            url,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT CAST(:n AS varchar), CAST(:n AS varchar), 'x', id FROM roles "
            "WHERE name = CAST(:n AS varchar) RETURNING id",
            n=name,
        )
        for title, flag in (("on", "true"), ("off", "false")):
            run(
                url,
                "INSERT INTO sessions (owner_id, title, provider, model, reasoning) "  # noqa: S608
                f"SELECT id, :t, 'local', 'm', {flag} FROM users WHERE username = :n "
                "RETURNING id",
                t=title,
                n=name,
            )
        command.upgrade(cfg, "head")
        assert [tuple(r) for r in run(url, LEVELS, n=name)] == [("off", "off"), ("on", "high")]
        assert [r[0] for r in run(url, COLUMNS)] == ["tools", "tools_refused"]
        command.downgrade(cfg, "0034")
        assert [tuple(r) for r in run(url, LEVELS, n=name)] == [("off", False), ("on", True)]
    finally:
        command.upgrade(cfg, "head")
        run(
            url,
            "DELETE FROM sessions WHERE owner_id IN (SELECT id FROM users WHERE username = :n) "
            "RETURNING id",
            n=name,
        )
        run(url, "DELETE FROM users WHERE username = :n RETURNING id", n=name)
        run(url, "DELETE FROM roles WHERE name = :n RETURNING id", n=name)
