"""Migration 0029: from 0028 over a call and a setting that exist, down and up again."""

import pytest
from alembic import command
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.test_migration_0009 import columns, run
from tests.test_migration_0027 import ANSWER, CALL, _arrange, _clean

pytestmark = pytest.mark.integration

HTTP = {"http_method", "http_template", "http_path"}
SETTING = "SELECT enabled, needs_review FROM tool_settings WHERE name = 'nik__mig29'"
DECIDE = "UPDATE tool_calls SET decision = :d WHERE id = :c"


def test_0029_from_0028_and_back(test_database: URL) -> None:
    url, cfg = test_database, alembic_config()
    try:
        command.downgrade(cfg, "0028")
        assert not HTTP & set(columns(url, "tool_calls"))
        _arrange(url)
        run(
            url,
            "INSERT INTO tool_calls (id, message_id, step, ordinal, tool, kind, status, "
            "requested_at) VALUES (:c, :m, 1, 1, 'ask_user', 'interaction', 'done', now())",
            c=CALL,
            m=ANSWER,
        )
        run(url, "INSERT INTO tool_settings (name, enabled) VALUES ('nik__mig29', true)")
        run(url, "DELETE FROM integrations")
        run(url, "INSERT INTO integrations (kind, base_url) VALUES ('nik', 'https://nik.test')")
        with pytest.raises(IntegrityError):
            run(url, DECIDE, d="playbook", c=CALL)

        command.upgrade(cfg, "head")
        assert set(columns(url, "tool_calls")) >= HTTP
        assert "incident_severity" in columns(url, "integration_sessions")
        assert run(url, SETTING) == [(True, False)]
        assert run(url, "SELECT allow_autonomy FROM integrations") == [(True,)]
        run(url, DECIDE, d="playbook", c=CALL)

        command.downgrade(cfg, "0028")
        assert not HTTP & set(columns(url, "tool_calls"))
        assert "needs_review" not in columns(url, "tool_settings")
        assert "allow_autonomy" not in columns(url, "integrations")
        assert "incident_severity" not in columns(url, "integration_sessions")
        assert run(url, "SELECT decision FROM tool_calls WHERE id = :c", c=CALL) == [("answer",)]
        command.upgrade(cfg, "head")
        with pytest.raises(IntegrityError):
            run(url, DECIDE, d="nonsense", c=CALL)
    finally:
        command.upgrade(cfg, "head")
        run(url, "DELETE FROM integrations")
        run(url, "DELETE FROM tool_settings WHERE name = 'nik__mig29'")
        _clean(url)
