"""Behaviour of the routes as they are frozen: what is refused now and was accepted before."""

import uuid
from typing import Any

import pytest

from magi.casper import api_keys
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_orchestrator_api import ask, new_session
from tests.test_sources_api import assistant_id

API = "/api/v1"


@pytest.mark.parametrize(
    "path",
    [
        "/auth/login",
        "/auth/mfa/verify",
        "/auth/password",
        "/auth/mfa/enroll",
        "/auth/mfa/confirm",
        "/auth/mfa/disable",
        "/auth/mfa/recovery-codes",
    ],
)
async def test_auth_bodies_refuse_unknown_fields(
    path: str, make_user: MakeUser, client_for: ClientFor
) -> None:
    client = await client_for(await make_user())
    response = await client.post(API + path, json={"surprise": 1})
    assert response.status_code == 422, response.text
    assert any(
        e["type"] == "extra_forbidden" and e["loc"][-1] == "surprise"
        for e in response.json()["detail"]
    )


@pytest.mark.parametrize("what", ["context", "entities"])
async def test_a_message_is_only_found_in_its_session(
    what: str,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> None:
    client = await client_for(await make_user(role="editor"))
    sid, other = await new_session(client), await new_session(client)
    await ask(client, sid, "kerberoasting detection")
    mid = await assistant_id(client, sid)
    assert (await client.get(f"{API}/sessions/{sid}/messages/{mid}/{what}")).status_code == 200
    for where, message in ((other, mid), (sid, str(uuid.uuid4()))):
        response = await client.get(f"{API}/sessions/{where}/messages/{message}/{what}")
        assert response.status_code == 404
        assert response.json()["detail"] == {
            "code": "message_not_found",
            "message": "Message not found",
        }


@pytest.mark.parametrize(
    "body",
    [{"visibility": "shared"}, {"reasoning": "on"}, {"reasoning": True}, {"reasoning": False}],
)
async def test_legacy_session_inputs_are_refused(
    body: dict[str, object],
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
) -> None:
    client = await client_for(await make_user(role="editor"))
    sid = await new_session(client)
    response = await client.patch(f"{API}/sessions/{sid}", json=body)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("path", ["/api/v1/users/x/delete", "/api/v1/users/deletions/x/purge"])
def test_the_new_deletion_routes_refuse_api_keys(path: str) -> None:
    assert api_keys.is_excluded("POST", path)
