"""Rule 5 matrix: every mutation in a representative flow writes an audit event with its
author and time, no event carries content or secrets, and the log cannot be rewritten.
"""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.matrix_helpers import API, TOPIC
from tests.test_orchestrator_api import KERBEROS, ask

pytestmark = pytest.mark.integration

BODY_CANARY = "AUDITBODYCANARYONE"
EDIT_CANARY = "AUDITEDITCANARYTWO"
TITLE_CANARY = "AUDITSESSIONTITLETHREE"
PASSWORD_CANARY = "AuditPasswordCanary-Four-91"  # noqa: S105
RESET_CANARY = "AuditResetCanary-Five-77"  # noqa: S105
WRONG_CANARY = "AuditWrongLoginCanary-Six-55"  # noqa: S105
KEY_CANARY = "sk-ant-AUDITAPIKEYCANARYSEVEN0123456789"
IP = "203.0.113.55"
SECRETS = [
    BODY_CANARY,
    EDIT_CANARY,
    TITLE_CANARY,
    PASSWORD_CANARY,
    RESET_CANARY,
    WRONG_CANARY,
    KEY_CANARY,
    DEFAULT_PASSWORD,
    KERBEROS[:40],
]


class Flow:
    """Runs one request at a time and checks the audit events it produced."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.steps: list[tuple[str, str, str]] = []

    async def step(
        self,
        who: str,
        expected: str,
        response_fn: Any,
        *,
        ok: tuple[int, ...] = (200, 201, 202, 204),
    ) -> Any:
        before = {e.id for e in await audit_events(self.db)}
        response = await response_fn
        assert response.status_code in ok, (expected, response.status_code, response.text)
        await self.db.commit()
        new = [e for e in await audit_events(self.db) if e.id not in before]
        assert any(e.action == expected for e in new), (expected, [e.action for e in new])
        for e in new:
            assert e.at is not None and e.at.tzinfo is not None, e.action
            assert e.actor_username == who, (e.action, e.actor_username)
            assert e.actor_id is not None, e.action
            assert e.target_type, e.action
        self.steps.append((who, expected, response.request.method))
        return response


async def test_representative_flow_is_fully_audited_without_content_or_secrets(
    make_user: MakeUser,
    client_for: ClientFor,
    api_client: AsyncClient,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    admin = await client_for(await make_user("boss", role="admin"))
    author = await client_for(await make_user("author", role="editor"))
    flow = Flow(db_session)
    step = flow.step

    # --- documents (author) ---
    created = await author.post(
        f"{API}/documents",
        json={
            "title": "Audit subject",
            "collection_id": general_id,
            "content": f"{KERBEROS} {BODY_CANARY} address {IP}",
        },
    )
    assert created.status_code == 201
    did = created.json()["id"]
    await db_session.commit()
    assert any(e.action == "document.created" for e in await audit_events(db_session))
    await step(
        "author",
        "document.content_updated",
        author.put(f"{API}/documents/{did}/content", json={"content": f"{KERBEROS} {EDIT_CANARY}"}),
    )
    await step(
        "author",
        "document.metadata_updated",
        author.patch(f"{API}/documents/{did}", json={"tags": ["audit"], "tlp": "green"}),
    )
    await step(
        "author",
        "document.visibility_changed",
        author.patch(f"{API}/documents/{did}", json={"visibility": "shared"}),
    )
    await step(
        "author",
        "document.visibility_changed",
        author.patch(f"{API}/documents/{did}", json={"visibility": "personal"}),
    )
    await step(
        "author", "document.reindex_requested", author.post(f"{API}/documents/{did}/reindex")
    )
    await step(
        "author",
        "entity.override_added",
        author.post(
            f"{API}/documents/{did}/entities/overrides",
            json={"type": "ip", "value": IP, "action": "add"},
        ),
    )
    await step(
        "author",
        "entity.override_removed",
        author.delete(
            f"{API}/documents/{did}/entities/overrides", params={"type": "ip", "value": IP}
        ),
    )
    await step("author", "document.deleted", author.delete(f"{API}/documents/{did}"))
    await step("author", "document.restored", author.post(f"{API}/documents/{did}/restore"))
    imported = await step(
        "author",
        "document.imported",
        author.post(
            f"{API}/documents/import",
            files={"file": ("note.md", f"# Note\n\n{BODY_CANARY}".encode(), "text/markdown")},
            data={"collection_id": general_id},
        ),
    )
    assert imported.json()["kind"] == "imported"

    # --- sessions (author) ---
    session = await step(
        "author",
        "session.created",
        author.post(
            f"{API}/sessions", json={"title": TITLE_CANARY, "provider": "local", "model": "llama3"}
        ),
    )
    sid = session.json()["id"]
    await step(
        "author",
        "session.updated",
        author.patch(f"{API}/sessions/{sid}", json={"title": TITLE_CANARY + "2"}),
    )
    await step(
        "author",
        "session.model_changed",
        author.patch(f"{API}/sessions/{sid}", json={"provider": "claude", "model": "m1"}),
    )
    await step(
        "author",
        "session.source_pinned",
        author.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"}),
    )
    await step(
        "author",
        "session.source_excluded",
        author.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "excluded"}),
    )
    await step(
        "author",
        "session.source_cleared",
        author.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "none"}),
    )
    await step(
        "author",
        "session.collections_updated",
        author.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": [general_id]}),
    )
    fake_provider.deltas = ["Answer [S1]."]
    await ask(author, sid, TOPIC)
    await step(
        "author",
        "session.saved_as_document",
        author.post(
            f"{API}/sessions/{sid}/save-as-document",
            json={"title": "Saved", "collection_id": general_id},
        ),
    )
    await step(
        "author",
        "session.shared",
        author.patch(f"{API}/sessions/{sid}", json={"visibility": "shared"}),
    )
    await step(
        "author",
        "session.unshared",
        author.patch(f"{API}/sessions/{sid}", json={"visibility": "private"}),
    )
    await step("author", "session.deleted", author.delete(f"{API}/sessions/{sid}"))

    # --- collections, providers, roles, users (admin) ---
    made = await step(
        "boss",
        "collection.created",
        admin.post(f"{API}/collections", json={"name": "Audit", "allowed_providers": ["local"]}),
    )
    cid = made.json()["id"]
    await step(
        "boss",
        "collection.updated",
        admin.patch(
            f"{API}/collections/{cid}", json={"name": "Audit 2", "allowed_providers": ["claude"]}
        ),
    )
    await step(
        "boss",
        "collection.updated",
        admin.patch(f"{API}/collections/{cid}", json={"archived": True}),
    )
    await step("boss", "collection.deleted", admin.delete(f"{API}/collections/{cid}"))
    await step(
        "boss",
        "provider.updated",
        admin.patch(f"{API}/providers/claude", json={"api_key": KEY_CANARY, "enabled": True}),
    )
    role = await step(
        "boss",
        "role.created",
        admin.post(f"{API}/roles", json={"name": "audit-role", "permissions": ["sessions.use"]}),
    )
    rid = role.json()["id"]
    await step(
        "boss",
        "role.updated",
        admin.patch(f"{API}/roles/{rid}", json={"permissions": ["sessions.use", "audit.read"]}),
    )
    spare = (
        await admin.post(f"{API}/roles", json={"name": "spare-role", "permissions": []})
    ).json()["id"]
    user = await step(
        "boss",
        "user.created",
        admin.post(
            f"{API}/users",
            json={
                "username": "audited",
                "display_name": "Audited",
                "role_id": rid,
                "password": PASSWORD_CANARY,
            },
        ),
    )
    uid = user.json()["id"]
    await step(
        "boss", "user.updated", admin.patch(f"{API}/users/{uid}", json={"display_name": "Renamed"})
    )
    await step("boss", "role.assigned", admin.patch(f"{API}/users/{uid}", json={"role_id": spare}))
    await step(
        "boss",
        "password.reset",
        admin.post(f"{API}/users/{uid}/reset-password", json={"password": RESET_CANARY}),
    )
    await step(
        "boss", "user.deactivated", admin.patch(f"{API}/users/{uid}", json={"is_active": False})
    )
    await step("boss", "role.deleted", admin.delete(f"{API}/roles/{rid}"))

    # --- login (anonymous caller, then the author) ---
    bad = await api_client.post(
        f"{API}/auth/login", json={"username": "author", "password": WRONG_CANARY}
    )
    assert bad.status_code == 401
    good = await api_client.post(
        f"{API}/auth/login", json={"username": "author", "password": DEFAULT_PASSWORD}
    )
    assert good.status_code == 200
    await db_session.commit()
    actions = {e.action for e in await audit_events(db_session)}
    assert {"login.failed", "login.succeeded"} <= actions

    # --- the log, read through the API by an auditor, holds no secret either ---
    listing = await admin.get(f"{API}/audit", params={"limit": 200})
    assert listing.status_code == 200
    body = listing.text
    assert not [s for s in SECRETS if s in body], [s for s in SECRETS if s in body]

    # --- the last one: it changes how everyone signs in ---
    await step(
        "boss",
        "settings.security_changed",
        admin.put(f"{API}/settings/security", json={"mfa_required_for_all": True}),
    )

    everything = await audit_events(db_session)
    dump = " ".join(str(e.details) + str(e.target_id) + str(e.actor_username) for e in everything)
    assert not [s for s in SECRETS if s in dump], [s for s in SECRETS if s in dump]
    # Every action the flow exercised exists at least once, with its actor.
    seen = {(e.actor_username, e.action) for e in everything}
    for who, action, _ in flow.steps:
        assert (who, action) in seen
    assert len(flow.steps) >= 35


# --- append only ----------------------------------------------------------------------


@pytest.fixture
async def one_event(make_user: MakeUser, client_for: ClientFor) -> str:
    c = await client_for(await make_user("writer", role="admin"))
    r = await c.post(f"{API}/collections", json={"name": "Seed", "allowed_providers": ["local"]})
    assert r.status_code == 201
    return str(r.json()["id"])


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET action = 'tampered'",
        "UPDATE audit_events SET details = '{}'::jsonb",
        "UPDATE audit_events SET actor_username = 'someone-else'",
        "UPDATE audit_events SET at = now()",
        "DELETE FROM audit_events",
        "DELETE FROM audit_events WHERE action = 'collection.created'",
    ],
)
async def test_audit_rows_cannot_be_changed_or_removed_through_sql(
    db_session: AsyncSession, one_event: str, statement: str
) -> None:
    from sqlalchemy import func, select, text

    before = (await db_session.execute(select(func.count()).select_from(AuditEvent))).scalar_one()
    assert before >= 1
    with pytest.raises(DBAPIError, match="append-only"):
        await db_session.execute(text(statement))
    await db_session.rollback()
    after = (await db_session.execute(select(func.count()).select_from(AuditEvent))).scalar_one()
    assert after == before
    assert (await audit_events(db_session, "collection.created"))[0].details["name"] == "Seed"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_the_api_has_no_write_path_for_the_log(
    make_user: MakeUser, client_for: ClientFor, one_event: str, method: str
) -> None:
    admin = await client_for(await make_user("auditor", permissions=["audit.read"]))
    for path in ("/audit", "/audit/1", f"/audit/{one_event}"):
        r = await admin.request(method, API + path, json={})
        assert r.status_code in (404, 405), (method, path, r.status_code)
