"""Every mutating route writes an audit event with author and time.

The routes are enumerated from the application's OpenAPI table: every POST, PUT,
PATCH and DELETE under ``/api/v1``. Each one must either appear in ``NOT_AUDITED``
(with the reason it needs no event of its own) or have a recipe in ``RECIPES`` that
arranges what it needs, calls it successfully and lets the test check that at least
one new audit event was written, with the caller as actor and a timestamp. A new
mutating route without a recipe fails ``test_every_mutating_route_is_covered``.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

import anyio
import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import deps, mail, recovery
from magi.casper.clock import FakeClock
from magi.casper.mail_models import MailOutbox
from magi.casper.models import AuditEvent, Message, MessageStatus, User
from magi.config import get_settings
from magi.integrations import client
from magi.integrations.client import Certificate
from magi.main import create_app
from magi.orchestrator.models import MessageRun, MessageStep, SessionToolApproval, ToolCallRecord
from magi.orchestrator.tools import fingerprint
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import (
    role_id,
    settings_patch,
)
from tests.mock_nik import MockNik, served
from tests.nik_helpers import set_up
from tests.test_auth_mfa import code_for

pytestmark = pytest.mark.integration

API = "/api/v1"
MUTATING = ("post", "put", "patch", "delete")

# Mutating routes with no audit event of their own, and why.
NOT_AUDITED: dict[str, str] = {
    "POST /api/v1/auth/bootstrap": "no caller: writes user.created itself (test_bootstrap)",
    "POST /api/v1/auth/login": "writes login.succeeded / login.failed itself (no caller yet)",
    "POST /api/v1/auth/mfa/verify": "completes a login: login events, no caller identity yet",
    "POST /api/v1/auth/logout": "ends the caller's own login session; changes nothing else",
    "POST /api/v1/auth/mfa/enroll": "starts an enrolment; the change is audited at confirm",
    "POST /api/v1/search": "a read with a body",
    "POST /api/v1/sessions/{session_id}/messages": "a chat turn: stored as session history",
    "POST /api/v1/sessions/{session_id}/messages/{message_id}/stop": (
        "ends a chat turn: the answer is stored as cancelled in the session history"
    ),
    "PUT /api/v1/sessions/{session_id}/draft": "drafts are never stored, logged or audited",
    "DELETE /api/v1/sessions/{session_id}/draft": "drafts are never stored, logged or audited",
    "POST /api/v1/sessions/{session_id}/floor/take": "the floor is not audited (wave 8 design)",
    "POST /api/v1/evaluation/cases/from-feedback": "returns an unsaved draft; nothing changes",
    "POST /api/v1/notifications/read-all": "the caller's own notification state",
    "POST /api/v1/notifications/{notification_id}/read": "the caller's own notification state",
    "DELETE /api/v1/notifications/{notification_id}": "the caller's own notification state",
    "PATCH /api/v1/notifications/preferences": "the caller's own notification switches",
    "PATCH /api/v1/notifications/preferences/email": "the caller's own notification switches",
    "POST /api/v1/auth/recovery/check": (
        "a read with a body; a link that does not work is audited (test_recovery)"
    ),
    "PUT /api/v1/auth/me/instructions": "the caller's own preference; never written to the log",
    "PUT /api/v1/auth/me/preferences": "the caller's own preference",
    "POST /api/v1/session-labels": "the caller's own labels and pins",
    "PATCH /api/v1/session-labels/{label_id}": "the caller's own labels and pins",
    "DELETE /api/v1/session-labels/{label_id}": "the caller's own labels and pins",
    "PUT /api/v1/session-labels/{label_id}/sessions/{session_id}": "the caller's own labels",
    "DELETE /api/v1/session-labels/{label_id}/sessions/{session_id}": "the caller's own labels",
    "PUT /api/v1/sessions/{session_id}/pin": "the caller's own pins",
    "DELETE /api/v1/sessions/{session_id}/pin": "the caller's own pins",
}


@dataclass
class Env:
    c: httpx.AsyncClient
    admin: User
    db: AsyncSession
    clock: FakeClock
    general_id: str
    make_user: MakeUser
    client_for: ClientFor

    async def ok(self, r: httpx.Response) -> Any:
        assert r.status_code < 300, r.text
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            assert "event: done" in r.text, r.text
            return None
        return r.json() if r.content else None

    async def doc(self, **extra: Any) -> str:
        body = {"title": "Doc", "collection_id": self.general_id, "content": "text 10.0.0.1"}
        return str((await self.ok(await self.c.post(f"{API}/documents", json=body | extra)))["id"])

    async def session(self) -> str:
        body = {"title": "Triage", "provider": "local", "model": "llama3"}
        return str((await self.ok(await self.c.post(f"{API}/sessions", json=body)))["id"])

    async def collection(self) -> str:
        body = {"name": f"c-{uuid.uuid4().hex[:6]}", "allowed_providers": ["local"]}
        return str((await self.ok(await self.c.post(f"{API}/collections", json=body)))["id"])

    async def enroll(self) -> str:
        r = await self.c.post(f"{API}/auth/mfa/enroll", json={"password": DEFAULT_PASSWORD})
        return str((await self.ok(r))["secret"])

    async def enable_mfa(self) -> str:
        secret = await self.enroll()
        await self.ok(
            await self.c.post(
                f"{API}/auth/mfa/confirm", json={"code": code_for(secret, self.clock)}
            )
        )
        self.clock.advance(timedelta(seconds=60))  # the next code is not a replay
        return secret


Recipe = Callable[[Env], Awaitable[httpx.Response]]


async def _tlp_policy(e: Env) -> httpx.Response:
    body = {"red": "local", "amber_strict": "local", "amber": "trusted", "green": "any"}
    return await e.c.put(f"{API}/tlp-policy", json=body | {"clear": "any"})


async def _put_settings(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/settings", json=settings_patch({"context_retrieved_limit": 12}))


async def _reset_setting(e: Env) -> httpx.Response:
    await e.ok(
        await e.c.patch(f"{API}/settings", json=settings_patch({"context_retrieved_limit": 12}))
    )
    return await e.c.post(f"{API}/settings/context_retrieved_limit/reset")


async def _put_prices(e: Env) -> httpx.Response:
    item = {
        "provider_id": "claude",
        "model": "m1",
        "input_per_million": 3,
        "output_per_million": 15,
    }
    return await e.c.put(f"{API}/usage/prices", json=[item])


async def _put_budgets(e: Env) -> httpx.Response:
    item = {"provider_id": "claude", "monthly_limit": 100}
    return await e.c.put(f"{API}/usage/budgets", json=[item])


async def _password(e: Env) -> httpx.Response:
    body = {"current_password": DEFAULT_PASSWORD, "new_password": "a different long passphrase"}
    return await e.c.post(f"{API}/auth/password", json=body)


async def _own_email(e: Env) -> httpx.Response:
    body = {"email": "boss@example.org", "current_password": DEFAULT_PASSWORD}
    return await e.c.patch(f"{API}/auth/me", json=body)


# A port nothing listens on: the test message fails at once, and is recorded.
_PROOF = {"current_password": DEFAULT_PASSWORD}
_MAIL = {"host": "127.0.0.1", "port": 1, "security": "none", "from_address": "magi@example.org"}


async def _mail_settings(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/settings/mail", json=_MAIL | _PROOF)


async def _mail_password(e: Env) -> httpx.Response:
    body = _MAIL | _PROOF | {"password": "a passphrase"}
    await e.ok(await e.c.patch(f"{API}/settings/mail", json=body))
    return await e.c.post(f"{API}/settings/mail/password/clear", json=_PROOF)


async def _mail_test(e: Env) -> httpx.Response:
    await e.ok(await e.c.patch(f"{API}/settings/mail", json=_MAIL | _PROOF))
    body = {"to": "a@example.org"} | _PROOF
    return await e.c.post(f"{API}/settings/mail/test", json=body)


async def _recoverable(e: Env) -> None:
    e.admin.email = "boss@example.org"
    await e.db.merge(e.admin)
    await e.db.commit()
    await e.ok(await e.c.patch(f"{API}/settings/mail", json=_MAIL | _PROOF | {"enabled": True}))


async def _recovery_request(e: Env) -> httpx.Response:
    await _recoverable(e)
    response = await e.c.post(f"{API}/auth/recovery", json={"username": e.admin.username})
    await recovery.drain()
    return response


async def _recovery_complete(e: Env) -> httpx.Response:
    await _recovery_request(e)
    queued = (await e.db.execute(select(MailOutbox.body))).scalar_one()
    await e.db.commit()
    token = mail.decrypt_body(queued).split("#token=")[1].split()[0]
    body = {"token": token, "new_password": "a different long passphrase"}
    return await e.c.post(f"{API}/auth/recovery/complete", json=body)


async def _mfa_confirm(e: Env) -> httpx.Response:
    secret = await e.enroll()
    return await e.c.post(f"{API}/auth/mfa/confirm", json={"code": code_for(secret, e.clock)})


async def _mfa_disable(e: Env) -> httpx.Response:
    secret = await e.enable_mfa()
    body = {"password": DEFAULT_PASSWORD, "code": code_for(secret, e.clock)}
    return await e.c.post(f"{API}/auth/mfa/disable", json=body)


async def _recovery_codes(e: Env) -> httpx.Response:
    secret = await e.enable_mfa()
    body = {"password": DEFAULT_PASSWORD, "code": code_for(secret, e.clock)}
    return await e.c.post(f"{API}/auth/mfa/recovery-codes", json=body)


async def _create_user(e: Env) -> httpx.Response:
    body = {
        "username": "newbie",
        "display_name": "Newbie",
        "role_id": await role_id(e.db, "reader"),
        "password": "temporary long passphrase",
    }
    return await e.c.post(f"{API}/users", json=body)


async def _update_user(e: Env) -> httpx.Response:
    user = await e.make_user()
    return await e.c.patch(f"{API}/users/{user.id}", json={"display_name": "Renamed"})


async def _reset_password(e: Env) -> httpx.Response:
    user = await e.make_user()
    body = {"password": "temporary long passphrase"}
    return await e.c.post(f"{API}/users/{user.id}/reset-password", json=body)


async def _delete_user(e: Env) -> httpx.Response:
    user = await e.make_user()
    body = {"current_password": DEFAULT_PASSWORD}
    return await e.c.post(f"{API}/users/{user.id}/delete", json=body)


async def _deleted_user(e: Env) -> uuid.UUID:
    user = await e.make_user()
    body = {"current_password": DEFAULT_PASSWORD}
    await e.ok(await e.c.post(f"{API}/users/{user.id}/delete", json=body))
    return user.id


async def _restore_user(e: Env) -> httpx.Response:
    path = f"{API}/users/deletions/{await _deleted_user(e)}/restore"
    return await e.c.post(path, json={"current_password": DEFAULT_PASSWORD})


def _restore_decision(verdict: str) -> Recipe:
    async def recipe(e: Env) -> httpx.Response:
        path = f"{API}/users/deletions/{await _deleted_user(e)}/restore"
        other = await e.client_for(await e.make_user(role="admin"))
        proof = {"current_password": DEFAULT_PASSWORD}
        asked = await e.ok(await other.post(path, json=proof))
        body = proof | {"request_id": asked["request"]["id"]}
        return await e.c.post(f"{path}-request/{verdict}", json=body)

    return recipe


async def _withdraw_restore(e: Env) -> httpx.Response:
    path = f"{API}/users/deletions/{await _deleted_user(e)}/restore"
    await e.ok(await e.c.post(path, json={"current_password": DEFAULT_PASSWORD}))
    return await e.c.delete(f"{path}-request")


async def _purge_user(e: Env) -> httpx.Response:
    path = f"{API}/users/deletions/{await _deleted_user(e)}/purge"
    return await e.c.post(path, json={"current_password": DEFAULT_PASSWORD})


async def _reset_mfa(e: Env) -> httpx.Response:
    user = await e.make_user(mfa=True)
    return await e.c.post(f"{API}/users/{user.id}/reset-mfa")


async def _role_id(e: Env) -> str:
    r = await e.c.post(f"{API}/roles", json={"name": "analyst", "permissions": ["sessions.use"]})
    return str((await e.ok(r))["id"])


async def _create_role(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/roles", json={"name": "analyst", "permissions": []})


async def _update_role(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/roles/{await _role_id(e)}", json={"description": "x"})


async def _delete_role(e: Env) -> httpx.Response:
    return await e.c.delete(f"{API}/roles/{await _role_id(e)}")


async def _security_settings(e: Env) -> httpx.Response:
    return await e.c.put(f"{API}/settings/security", json={"mfa_required_for_all": True})


async def _create_session(e: Env) -> httpx.Response:
    body = {"title": "Triage", "provider": "local", "model": "llama3"}
    return await e.c.post(f"{API}/sessions", json=body)


async def _update_session(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/sessions/{await e.session()}", json={"title": "Renamed"})


async def _delete_session(e: Env) -> httpx.Response:
    return await e.c.delete(f"{API}/sessions/{await e.session()}")


async def _put_member(e: Env) -> httpx.Response:
    peer = await e.make_user()
    body = {"level": "write"}
    return await e.c.put(f"{API}/sessions/{await e.session()}/members/{peer.id}", json=body)


async def _delete_member(e: Env) -> httpx.Response:
    sid, peer = await e.session(), await e.make_user()
    url = f"{API}/sessions/{sid}/members/{peer.id}"
    await e.ok(await e.c.put(url, json={"level": "read"}))
    return await e.c.delete(url)


async def _set_source(e: Env) -> httpx.Response:
    sid, did = await e.session(), await e.doc()
    return await e.c.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "excluded"})


async def _session_collections(e: Env) -> httpx.Response:
    body = {"collection_ids": [e.general_id]}
    return await e.c.put(f"{API}/sessions/{await e.session()}/collections", json=body)


async def _save_as_document(e: Env) -> httpx.Response:
    sid = uuid.UUID(await e.session())
    now = e.clock.now()
    for seq, role in ((1, "user"), (2, "assistant")):
        e.db.add(
            Message(
                session_id=sid,
                seq=seq,
                role=role,
                content=f"{role} text",
                status=MessageStatus.COMPLETE.value,
                provider="local",
                model="llama3",
                created_at=now,
                updated_at=now,
                completed_at=now,
            )
        )
    await e.db.commit()
    body = {"title": "Research", "collection_id": e.general_id}
    return await e.c.post(f"{API}/sessions/{sid}/save-as-document", json=body)


async def _update_provider(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/providers/local", json={"base_url": "http://ollama:11434"})


async def _test_provider(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/providers/local/test")


async def _create_collection(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/collections", json={"name": "New", "allowed_providers": []})


async def _update_collection(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/collections/{await e.collection()}", json={"archived": True})


async def _delete_collection(e: Env) -> httpx.Response:
    return await e.c.delete(f"{API}/collections/{await e.collection()}")


async def _create_folder(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/collections/{e.general_id}/folders", json={"name": "New"})


async def _update_folder(e: Env) -> httpx.Response:
    folder = await e.ok(await _create_folder(e))
    return await e.c.patch(f"{API}/folders/{folder['id']}", json={"name": "Renamed"})


async def _delete_folder(e: Env) -> httpx.Response:
    folder = await e.ok(await _create_folder(e))
    return await e.c.delete(f"{API}/folders/{folder['id']}")


async def _create_document(e: Env) -> httpx.Response:
    body = {"title": "Doc", "collection_id": e.general_id, "content": "x"}
    return await e.c.post(f"{API}/documents", json=body)


async def _import_document(e: Env) -> httpx.Response:
    return await e.c.post(
        f"{API}/documents/import",
        files={"file": ("notes.md", b"# Notes\n\nSome text.", "application/octet-stream")},
        data={"collection_id": e.general_id},
    )


async def _update_document(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/documents/{await e.doc()}", json={"title": "Renamed"})


async def _bulk_documents(e: Env) -> httpx.Response:
    body = {"ids": [await e.doc()], "action": "delete"}
    return await e.c.post(f"{API}/documents/bulk", json=body)


async def _delete_document(e: Env) -> httpx.Response:
    return await e.c.delete(f"{API}/documents/{await e.doc()}")


async def _restore_document(e: Env) -> httpx.Response:
    did = await e.doc()
    await e.ok(await e.c.delete(f"{API}/documents/{did}"))
    return await e.c.post(f"{API}/documents/{did}/restore")


async def _put_content(e: Env) -> httpx.Response:
    return await e.c.put(f"{API}/documents/{await e.doc()}/content", json={"content": "new"})


async def _restore_version(e: Env) -> httpx.Response:
    did = await e.doc()
    await e.ok(await e.c.put(f"{API}/documents/{did}/content", json={"content": "new"}))
    return await e.c.post(f"{API}/documents/{did}/versions/1/restore")


async def _reindex(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/documents/{await e.doc()}/reindex")


async def _add_override(e: Env) -> httpx.Response:
    body = {"type": "ip", "value": "10.0.0.9", "action": "add"}
    return await e.c.post(f"{API}/documents/{await e.doc()}/entities/overrides", json=body)


async def _clear_override(e: Env) -> httpx.Response:
    did = await e.doc()
    body = {"type": "ip", "value": "10.0.0.9", "action": "add"}
    await e.ok(await e.c.post(f"{API}/documents/{did}/entities/overrides", json=body))
    return await e.c.delete(
        f"{API}/documents/{did}/entities/overrides", params={"type": "ip", "value": "10.0.0.9"}
    )


async def _answer(e: Env) -> tuple[str, str]:
    """A session with one complete answer (saved directly: no provider involved)."""
    sid = uuid.UUID(await e.session())
    now = e.clock.now()
    ids: list[uuid.UUID] = []
    for seq, role in ((1, "user"), (2, "assistant")):
        message = Message(
            session_id=sid,
            seq=seq,
            role=role,
            content=f"{role} text",
            status=MessageStatus.COMPLETE.value,
            provider="local",
            model="llama3",
            created_at=now,
            updated_at=now,
            completed_at=now,
        )
        e.db.add(message)
        await e.db.flush()
        ids.append(message.id)
    await e.db.commit()
    return str(sid), str(ids[1])


def _feedback_url(sid: str, mid: str) -> str:
    return f"{API}/sessions/{sid}/messages/{mid}/feedback"


async def _put_feedback(e: Env) -> httpx.Response:
    sid, mid = await _answer(e)
    return await e.c.put(_feedback_url(sid, mid), json={"rating": "up"})


async def _delete_feedback(e: Env) -> httpx.Response:
    sid, mid = await _answer(e)
    await e.ok(await e.c.put(_feedback_url(sid, mid), json={"rating": "down"}))
    return await e.c.delete(_feedback_url(sid, mid))


CASE = {"question": "something unrelated", "kind": "off_topic"}


async def _case_id(e: Env) -> str:
    return str((await e.ok(await e.c.post(f"{API}/evaluation/cases", json=CASE)))["id"])


async def _create_case(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/evaluation/cases", json=CASE)


async def _update_case(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/evaluation/cases/{await _case_id(e)}", json={"notes": "a note"})


async def _delete_case(e: Env) -> httpx.Response:
    return await e.c.delete(f"{API}/evaluation/cases/{await _case_id(e)}")


async def _import_cases(e: Env) -> httpx.Response:
    text = "version: 1\ncases:\n  - question: where is it\n    kind: off_topic\n"
    return await e.c.post(
        f"{API}/evaluation/cases/import",
        content=text.encode(),
        headers={"Content-Type": "application/yaml"},
    )


async def _start_run(e: Env) -> httpx.Response:
    from magi.melchior import evaluation

    await _case_id(e)
    response = await e.c.post(f"{API}/evaluation/runs", json={"label": "audited"})
    await evaluation.manager.join()
    return response


async def _delete_run(e: Env) -> httpx.Response:
    from magi.melchior import evaluation

    run = await e.ok(await _start_run(e))
    await evaluation.manager.join()
    return await e.c.delete(f"{API}/evaluation/runs/{run['id']}")


async def _add_model(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/providers/local/models", json={"model_id": "hand-made"})


async def _update_model(e: Env) -> httpx.Response:
    await e.ok(await _add_model(e))
    return await e.c.patch(f"{API}/providers/local/models/hand-made", json={"reasoning": True})


async def _delete_model(e: Env) -> httpx.Response:
    await e.ok(await _add_model(e))
    return await e.c.delete(f"{API}/providers/local/models/hand-made")


async def _create_key(e: Env) -> httpx.Response:
    return await e.c.post(
        f"{API}/api-keys",
        json={"name": "k", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD},
    )


async def _revoke_key(e: Env) -> httpx.Response:
    key = await e.ok(await _create_key(e))
    return await e.c.delete(f"{API}/api-keys/{key['id']}")


async def _revoke_user_key(e: Env) -> httpx.Response:
    key = await e.ok(await _create_key(e))
    return await e.c.delete(f"{API}/users/{e.admin.id}/api-keys/{key['id']}")


async def _comment(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/documents/{await e.doc()}/comments", json={"body": "why?"})


async def _comment_url(e: Env) -> str:
    return f"{API}/comments/{(await e.ok(await _comment(e)))['id']}"


async def _edit_comment(e: Env) -> httpx.Response:
    return await e.c.patch(await _comment_url(e), json={"body": "because"})


async def _delete_comment(e: Env) -> httpx.Response:
    return await e.c.delete(await _comment_url(e))


async def _resolve_comment(e: Env) -> httpx.Response:
    return await e.c.post(f"{await _comment_url(e)}/resolve")


async def _reopen_comment(e: Env) -> httpx.Response:
    url = await _comment_url(e)
    await e.ok(await e.c.post(f"{url}/resolve"))
    return await e.c.post(f"{url}/reopen")


async def _reviewed(e: Env) -> httpx.Response:
    return await e.c.post(f"{API}/documents/{await e.doc()}/reviewed")


async def _require_review(e: Env) -> None:
    await e.ok(
        await e.c.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": True}))
    )


async def _ask_to_share(e: Env) -> httpx.Response:
    await _require_review(e)
    return await e.c.post(f"{API}/documents/{await e.doc()}/share-requests", json={})


async def _request_of_another(e: Env) -> str:
    """A pending request the admin may decide."""
    await _require_review(e)
    c = await e.client_for(await e.make_user(role="editor"))
    body = {"title": "Theirs", "collection_id": e.general_id, "content": "x"}
    did = (await e.ok(await c.post(f"{API}/documents", json=body)))["id"]
    request = await e.ok(await c.post(f"{API}/documents/{did}/share-requests", json={}))
    return f"{API}/share-requests/{request['id']}"


async def _approve(e: Env) -> httpx.Response:
    return await e.c.post(f"{await _request_of_another(e)}/approve")


async def _reject(e: Env) -> httpx.Response:
    return await e.c.post(f"{await _request_of_another(e)}/reject", json={"note": "not yet"})


async def _withdraw(e: Env) -> httpx.Response:
    request = await e.ok(await _ask_to_share(e))
    return await e.c.post(f"{API}/share-requests/{request['id']}/withdraw")


async def _create_template(e: Env) -> httpx.Response:
    return await e.c.post(
        f"{API}/session-templates", json={"name": "Triage", "visibility": "shared"}
    )


async def _update_template(e: Env) -> httpx.Response:
    template = await e.ok(await _create_template(e))
    return await e.c.patch(f"{API}/session-templates/{template['id']}", json={"name": "Renamed"})


async def _delete_template(e: Env) -> httpx.Response:
    template = await e.ok(await _create_template(e))
    return await e.c.delete(f"{API}/session-templates/{template['id']}")


async def _attached(env: Env) -> tuple[str, str]:
    sid = await env.session()
    r = await env.c.post(f"{API}/sessions/{sid}/attachments", files={"file": ("a.txt", b"x")})
    return sid, str((await env.ok(r))["id"])


async def _upload_attachment(env: Env) -> httpx.Response:
    sid = await env.session()
    path = f"{API}/sessions/{sid}/attachments"
    return await env.c.post(path, files={"file": ("a.txt", b"x")})


async def _delete_attachment(env: Env) -> httpx.Response:
    sid, aid = await _attached(env)
    return await env.c.delete(f"{API}/sessions/{sid}/attachments/{aid}")


async def _mark_attachment(env: Env) -> httpx.Response:
    sid, aid = await _attached(env)
    return await env.c.patch(f"{API}/sessions/{sid}/attachments/{aid}", json={"tlp": "red"})


async def _save_attachment(env: Env) -> httpx.Response:
    sid, aid = await _attached(env)
    path = f"{API}/sessions/{sid}/attachments/{aid}/save-as-document"
    return await env.c.post(path, json={"collection_id": env.general_id})


async def _turn(env: Env) -> tuple[str, str, str]:
    sid = await env.session()
    await env.ok(await env.c.post(f"{API}/sessions/{sid}/messages", json={"content": "q"}))
    items = (await env.ok(await env.c.get(f"{API}/sessions/{sid}/messages")))["items"]
    return sid, str(items[0]["id"]), str(items[1]["id"])


async def _regenerate(env: Env) -> httpx.Response:
    sid, _, answer = await _turn(env)
    return await env.c.post(f"{API}/sessions/{sid}/messages/{answer}/regenerate")


async def _edit_question(env: Env) -> httpx.Response:
    sid, question, _ = await _turn(env)
    path = f"{API}/sessions/{sid}/messages/{question}/edit"
    return await env.c.post(path, json={"content": "better"})


async def _compare(env: Env) -> httpx.Response:
    sid, _, answer = await _turn(env)
    path = f"{API}/sessions/{sid}/messages/{answer}/compare"
    return await env.c.post(path, json={"provider": "local", "model": "llama3"})


async def _activate(env: Env) -> httpx.Response:
    sid, _, answer = await _turn(env)
    path = f"{API}/sessions/{sid}/messages/{answer}"
    await env.ok(await env.c.post(f"{path}/regenerate"))
    return await env.c.post(f"{path}/activate")


async def _waiting_call(e: Env, **values: Any) -> tuple[str, str]:
    """A session with an answer whose write tool waits for a confirmation."""
    sid, mid = await _answer(e)
    kind, state = values.get("kind", "write"), values.get("status", "awaiting_confirmation")
    return sid, await _waiting_in(e, uuid.UUID(mid), kind, state, values.get("question"))


async def _waiting_in(e: Env, mid: uuid.UUID, kind: str, state: str, question: Any) -> str:
    """The answer ``mid`` is made to wait for a call."""
    now = e.clock.now()
    await e.db.execute(update(Message).where(Message.id == mid).values(status="streaming"))
    e.db.add(MessageStep(message_id=mid, step=90, status="complete", started_at=now, text=""))
    await e.db.flush()
    call = ToolCallRecord(
        message_id=mid,
        step=90,
        ordinal=1,
        tool="isolate_host",
        title="Isolate",
        arguments={},
        arguments_hash=fingerprint({}),
        fingerprint="0" * 64,
        requested_at=now,
        expires_at=now + timedelta(hours=1),
        kind=kind,
        status=state,
        question=question,
    )
    e.db.add(call)
    await e.db.commit()
    return str(call.id)


async def _decide_call(e: Env) -> httpx.Response:
    sid, cid = await _waiting_call(e)
    return await e.c.post(
        f"{API}/sessions/{sid}/tool-calls/{cid}/decision",
        json={"decision": "deny", "arguments_hash": fingerprint({})},
    )


async def _answer_call(e: Env) -> httpx.Response:
    question = {"question": "Which?", "options": []}
    sid, cid = await _waiting_call(
        e, kind="interaction", status="awaiting_answer", question=question
    )
    return await e.c.post(f"{API}/sessions/{sid}/tool-calls/{cid}/answer", json={"text": "SECRET"})


async def _set_verdict(e: Env) -> httpx.Response:
    body = {"verdict": "false_positive", "severity": "low"}
    return await e.c.put(f"{API}/sessions/{await e.session()}/verdict", json=body)


async def _update_source(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/tools/sources/builtin", json={"enabled": False})


async def _revoke_approval(e: Env) -> httpx.Response:
    sid = await e.session()
    e.db.add(
        SessionToolApproval(
            session_id=uuid.UUID(sid),
            tool="isolate_host",
            title="Isolate",
            fingerprint="0" * 64,
            approved_by=e.admin.id,
            approved_at=e.clock.now(),
        )
    )
    await e.db.commit()
    return await e.c.delete(f"{API}/sessions/{sid}/tool-approvals/isolate_host")


async def _update_tool(e: Env) -> httpx.Response:
    return await e.c.patch(f"{API}/tools/ask_user", json={"enabled": False})


async def _continue_answer(e: Env) -> httpx.Response:
    sid, mid = await _answer(e)
    await e.db.execute(
        update(Message).where(Message.id == uuid.UUID(mid)).values(limit_reached="steps")
    )
    await e.db.commit()
    return await e.c.post(f"{API}/sessions/{sid}/messages/{mid}/continue")


NIK = f"{API}/integrations/nik"


async def _nik(e: Env) -> None:
    """Nik is set up, with the administrator as its service user."""
    body = {"service_user_id": str(e.admin.id), "default_provider": "local"}
    await set_up(e.c, reads=False, default_model="llama3", **body)


def _nik_recipe(method: str, path: str, body: Any = None, *, shown: bool = False) -> Recipe:
    """``shown``: with the definition of the operations the request is about."""

    async def recipe(e: Env) -> httpx.Response:
        with served(MockNik()):
            await _nik(e)
            sent = body
            if shown:
                listed = (await e.c.get(f"{NIK}/operations?limit=200")).json()
                one = [o for o in listed["items"] if path.endswith("/" + o["name"])]
                sent = {**body, "definition": (one or [listed])[0]["definition"]}
            url = NIK + path.format(user=e.admin.id)
            return await e.c.request(method, url, json=sent)

    return recipe


async def _nik_set_up(e: Env) -> httpx.Response:
    return await e.c.patch(NIK, json={"base_url": "https://nik.test:8443"})


async def _nik_probe(e: Env) -> httpx.Response:
    now = e.clock.now()

    async def probe(origin: str) -> Certificate:
        return Certificate("ab" * 32, "CN=nik", "CN=nik", now, now, (), False)

    original, client.probe = client.probe, probe
    try:
        return await e.c.post(f"{NIK}/probe", json={"base_url": "https://nik.test"})
    finally:
        client.probe = original


PLAYBOOK = {"question": "What is it?", "playbook_run_id": "r", "playbook_step_id": "s"}


def _playbook_recipe(path: str) -> Recipe:
    """As the service user, with the API key a playbook has."""

    async def recipe(e: Env) -> httpx.Response:
        with served(MockNik()):
            await _nik(e)
            made = await e.ok(
                await e.c.post(
                    f"{API}/api-keys",
                    json={
                        "name": "nik",
                        "expires_in_days": 5,
                        "current_password": DEFAULT_PASSWORD,
                        "scopes": ["integrations.nik.sessions"],
                    },
                )
            )
            by_key = {"Authorization": f"Bearer {made['key']}"}
            start = PLAYBOOK | {"incident_id": "inc-1"}
            if path == "/sessions":
                return await e.c.post(NIK + path, json=start, headers=by_key)
            started = await e.ok(await e.c.post(f"{NIK}/sessions", json=start, headers=by_key))
            run = uuid.UUID(started["run_id"])
            while (await live_status(e.db, run)) == "streaming":  # noqa: ASYNC110
                await anyio.sleep(0.02)
            if path == "/sessions/{session_id}/questions":
                body: Any = PLAYBOOK | {"playbook_step_id": "t"}
            else:
                question = {"question": "Which?", "options": []}
                await _waiting_in(e, run, "interaction", "awaiting_answer", question)
                body = {"text": "SECRET"} if path.endswith("answer") else None
                # Another process writes it, as each answer that runs has it recorded.
                e.db.add(
                    MessageRun(message_id=run, claim_id=uuid.uuid4(), input={"max_steps": None})
                )
                await e.db.commit()
            url = NIK + path.format(session_id=started["session_id"], run_id=run)
            return await e.c.post(url, json=body, headers=by_key)

    return recipe


async def live_status(db: AsyncSession, message_id: uuid.UUID) -> str:
    found = (await db.execute(select(Message.status).where(Message.id == message_id))).scalar_one()
    await db.commit()
    return str(found)


RECIPES: dict[str, Recipe] = {
    "PATCH /api/v1/integrations/nik": _nik_set_up,
    "DELETE /api/v1/integrations/nik": _nik_recipe("DELETE", ""),
    "POST /api/v1/integrations/nik/probe": _nik_probe,
    "POST /api/v1/integrations/nik/test": _nik_recipe("POST", "/test"),
    "POST /api/v1/integrations/nik/refresh": _nik_recipe("POST", "/refresh"),
    "PATCH /api/v1/integrations/nik/operations/{name}": _nik_recipe(
        "PATCH", "/operations/nik__search", {"enabled": True}, shown=True
    ),
    "POST /api/v1/integrations/nik/operations/bulk": _nik_recipe(
        "POST", "/operations/bulk", {"enabled": True, "kind": "read"}, shown=True
    ),
    "PUT /api/v1/integrations/nik/accounts/{user_id}": _nik_recipe(
        "PUT", "/accounts/{user}", {"external_username": "x"}
    ),
    **{
        f"POST /api/v1/integrations/nik{path}": _playbook_recipe(path)
        for path in (
            "/sessions",
            "/sessions/{session_id}/questions",
            "/runs/{run_id}/stop",
            "/runs/{run_id}/answer",
        )
    },
    "POST /api/v1/sessions/{session_id}/tool-calls/{call_id}/decision": _decide_call,
    "DELETE /api/v1/sessions/{session_id}/tool-approvals/{tool}": _revoke_approval,
    "PATCH /api/v1/tools/{name}": _update_tool,
    "PATCH /api/v1/tools/sources/{source}": _update_source,
    "POST /api/v1/sessions/{session_id}/tool-calls/{call_id}/answer": _answer_call,
    "PUT /api/v1/sessions/{session_id}/verdict": _set_verdict,
    "POST /api/v1/sessions/{session_id}/messages/{message_id}/continue": _continue_answer,
    "POST /api/v1/sessions/{session_id}/attachments": _upload_attachment,
    "PATCH /api/v1/sessions/{session_id}/attachments/{attachment_id}": _mark_attachment,
    "DELETE /api/v1/sessions/{session_id}/attachments/{attachment_id}": _delete_attachment,
    "POST /api/v1/sessions/{session_id}/attachments/{attachment_id}/save-as-document": (
        _save_attachment
    ),
    "POST /api/v1/sessions/{session_id}/messages/{message_id}/regenerate": _regenerate,
    "POST /api/v1/sessions/{session_id}/messages/{message_id}/edit": _edit_question,
    "POST /api/v1/sessions/{session_id}/messages/{message_id}/compare": _compare,
    "POST /api/v1/sessions/{session_id}/messages/{message_id}/activate": _activate,
    "POST /api/v1/documents/{doc_id}/comments": _comment,
    "PATCH /api/v1/comments/{comment_id}": _edit_comment,
    "DELETE /api/v1/comments/{comment_id}": _delete_comment,
    "POST /api/v1/comments/{comment_id}/resolve": _resolve_comment,
    "POST /api/v1/comments/{comment_id}/reopen": _reopen_comment,
    "POST /api/v1/documents/{doc_id}/reviewed": _reviewed,
    "POST /api/v1/documents/{doc_id}/share-requests": _ask_to_share,
    "POST /api/v1/share-requests/{request_id}/approve": _approve,
    "POST /api/v1/share-requests/{request_id}/reject": _reject,
    "POST /api/v1/share-requests/{request_id}/withdraw": _withdraw,
    "POST /api/v1/session-templates": _create_template,
    "PATCH /api/v1/session-templates/{template_id}": _update_template,
    "DELETE /api/v1/session-templates/{template_id}": _delete_template,
    "POST /api/v1/api-keys": _create_key,
    "DELETE /api/v1/api-keys/{key_id}": _revoke_key,
    "DELETE /api/v1/users/{user_id}/api-keys/{key_id}": _revoke_user_key,
    "PUT /api/v1/sessions/{session_id}/messages/{message_id}/feedback": _put_feedback,
    "DELETE /api/v1/sessions/{session_id}/messages/{message_id}/feedback": _delete_feedback,
    "POST /api/v1/evaluation/cases": _create_case,
    "PATCH /api/v1/evaluation/cases/{case_id}": _update_case,
    "DELETE /api/v1/evaluation/cases/{case_id}": _delete_case,
    "POST /api/v1/evaluation/cases/import": _import_cases,
    "POST /api/v1/evaluation/runs": _start_run,
    "DELETE /api/v1/evaluation/runs/{run_id}": _delete_run,
    "POST /api/v1/providers/{provider_id}/models": _add_model,
    "PATCH /api/v1/providers/{provider_id}/models/{model_id}": _update_model,
    "DELETE /api/v1/providers/{provider_id}/models/{model_id}": _delete_model,
    "POST /api/v1/auth/password": _password,
    "PATCH /api/v1/auth/me": _own_email,
    "POST /api/v1/auth/recovery": _recovery_request,
    "POST /api/v1/auth/recovery/complete": _recovery_complete,
    "PATCH /api/v1/settings/mail": _mail_settings,
    "POST /api/v1/settings/mail/password/clear": _mail_password,
    "POST /api/v1/settings/mail/test": _mail_test,
    "POST /api/v1/auth/mfa/confirm": _mfa_confirm,
    "POST /api/v1/auth/mfa/disable": _mfa_disable,
    "POST /api/v1/auth/mfa/recovery-codes": _recovery_codes,
    "POST /api/v1/users": _create_user,
    "PATCH /api/v1/users/{user_id}": _update_user,
    "POST /api/v1/users/{user_id}/reset-password": _reset_password,
    "POST /api/v1/users/{user_id}/delete": _delete_user,
    "POST /api/v1/users/{user_id}/reset-mfa": _reset_mfa,
    "POST /api/v1/users/deletions/{user_id}/restore": _restore_user,
    "POST /api/v1/users/deletions/{user_id}/purge": _purge_user,
    "DELETE /api/v1/users/deletions/{user_id}/restore-request": _withdraw_restore,
    "POST /api/v1/users/deletions/{user_id}/restore-request/approve": _restore_decision("approve"),
    "POST /api/v1/users/deletions/{user_id}/restore-request/reject": _restore_decision("reject"),
    "POST /api/v1/roles": _create_role,
    "PATCH /api/v1/roles/{role_id}": _update_role,
    "DELETE /api/v1/roles/{role_id}": _delete_role,
    "PUT /api/v1/settings/security": _security_settings,
    "POST /api/v1/sessions": _create_session,
    "PATCH /api/v1/sessions/{session_id}": _update_session,
    "DELETE /api/v1/sessions/{session_id}": _delete_session,
    "PUT /api/v1/sessions/{session_id}/members/{user_id}": _put_member,
    "DELETE /api/v1/sessions/{session_id}/members/{user_id}": _delete_member,
    "PUT /api/v1/sessions/{session_id}/sources/{document_id}": _set_source,
    "PUT /api/v1/sessions/{session_id}/collections": _session_collections,
    "POST /api/v1/sessions/{session_id}/save-as-document": _save_as_document,
    "PATCH /api/v1/providers/{provider_id}": _update_provider,
    "PUT /api/v1/tlp-policy": _tlp_policy,
    "PATCH /api/v1/settings": _put_settings,
    "POST /api/v1/settings/{key}/reset": _reset_setting,
    "PUT /api/v1/usage/prices": _put_prices,
    "PUT /api/v1/usage/budgets": _put_budgets,
    "POST /api/v1/providers/{provider_id}/test": _test_provider,
    "POST /api/v1/collections": _create_collection,
    "PATCH /api/v1/collections/{collection_id}": _update_collection,
    "DELETE /api/v1/collections/{collection_id}": _delete_collection,
    "POST /api/v1/collections/{collection_id}/folders": _create_folder,
    "PATCH /api/v1/folders/{folder_id}": _update_folder,
    "DELETE /api/v1/folders/{folder_id}": _delete_folder,
    "POST /api/v1/documents": _create_document,
    "POST /api/v1/documents/import": _import_document,
    "POST /api/v1/documents/bulk": _bulk_documents,
    "PATCH /api/v1/documents/{doc_id}": _update_document,
    "DELETE /api/v1/documents/{doc_id}": _delete_document,
    "POST /api/v1/documents/{doc_id}/restore": _restore_document,
    "PUT /api/v1/documents/{doc_id}/content": _put_content,
    "POST /api/v1/documents/{doc_id}/versions/{number}/restore": _restore_version,
    "POST /api/v1/documents/{doc_id}/reindex": _reindex,
    "POST /api/v1/documents/{doc_id}/entities/overrides": _add_override,
    "DELETE /api/v1/documents/{doc_id}/entities/overrides": _clear_override,
}


# No login: there is no caller whose account could be closed meanwhile (test_recovery
# covers a disabled account).
PUBLIC_RECIPES = {"POST /api/v1/auth/recovery", "POST /api/v1/auth/recovery/complete"}


@pytest.fixture(autouse=True)
def public_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Recovery needs the address of the instance."""
    monkeypatch.setattr(get_settings(), "public_url", "https://magi.example.org")


def mutating_routes() -> set[str]:
    schema = create_app().openapi()
    return {
        f"{method.upper()} {path}"
        for path, operations in schema["paths"].items()
        if path.startswith(API + "/")
        for method in operations
        if method in MUTATING
    }


def test_every_mutating_route_is_covered() -> None:
    routes = mutating_routes()
    assert routes, "no mutating route found: the enumeration is broken"
    uncovered = routes - set(RECIPES) - set(NOT_AUDITED)
    assert uncovered == set(), "add a recipe (or a justified NOT_AUDITED entry)"
    assert set(RECIPES) & set(NOT_AUDITED) == set()
    # No stale entries for routes that no longer exist.
    assert (set(RECIPES) | set(NOT_AUDITED)) - routes == set()


class _Answered(Exception):
    pass


@pytest.mark.parametrize("route", sorted(set(RECIPES) - PUBLIC_RECIPES))
async def test_an_account_closed_meanwhile_changes_nothing(
    route: str,
    app: FastAPI,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> None:
    """The caller is let in, then their account is closed, then the route runs: no route
    completes the change (``deps.hold_account``)."""
    admin = await make_user("boss", role="admin")
    env = Env(await client_for(admin), admin, db_session, clock, general_id, make_user, client_for)
    method, template = route.split(" ", 1)
    target = re.compile(re.sub(r"\{\w+\}", "[^/]+", template))
    closing = False

    async def let_in(ctx: Annotated[deps.AuthContext, Depends(deps.current_login)]) -> Any:
        if closing and ctx.user.id == admin.id:
            await db_session.execute(
                update(User).where(User.id == admin.id).values(is_active=False)
            )
            await db_session.commit()
        return await deps.current_self_service(ctx)

    app.dependency_overrides[deps.current_self_service] = let_in
    original = env.c.send
    before: set[uuid.UUID] = set()

    async def send(request: httpx.Request, **kwargs: Any) -> httpx.Response:
        nonlocal closing, before
        if request.method != method or not target.fullmatch(request.url.path):
            return await original(request, **kwargs)
        before = await _event_ids(db_session)
        closing = True
        response = await original(request, **kwargs)
        assert response.status_code == 401, (route, response.status_code, response.text)
        raise _Answered

    env.c.send = send  # type: ignore[method-assign]
    with pytest.raises(_Answered):
        await RECIPES[route](env)
    new = await db_session.execute(
        select(AuditEvent.action).where(
            AuditEvent.id.not_in(before), AuditEvent.actor_id == admin.id
        )
    )
    # Checking a provider is not undone, only not recorded as the caller's doing.
    assert list(new.scalars()) == []


async def _event_ids(db: AsyncSession) -> set[uuid.UUID]:
    ids = set((await db.execute(select(AuditEvent.id))).scalars())
    await db.commit()
    return ids


@pytest.mark.parametrize("route", sorted(RECIPES))
async def test_mutating_route_writes_an_audit_event(
    route: str,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> None:
    admin = await make_user("boss", role="admin")
    env = Env(await client_for(admin), admin, db_session, clock, general_id, make_user, client_for)
    recipe = RECIPES[route]
    # The recipe arranges what it needs (writing events of its own) and makes the call
    # under test last: snapshot the event ids right before every request it sends.
    snapshots: list[set[uuid.UUID]] = []
    original = env.c.send

    async def snapshot_send(request: httpx.Request, **kwargs: Any) -> httpx.Response:
        snapshots.append(await _event_ids(db_session))
        return await original(request, **kwargs)

    env.c.send = snapshot_send  # type: ignore[method-assign]
    response = await recipe(env)
    assert response.status_code < 300, response.text
    events = (
        (
            await db_session.execute(
                select(AuditEvent)
                .where(AuditEvent.id.not_in(snapshots[-1]))
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert events, f"{route} wrote no audit event"
    assert all(e.at is not None for e in events)
    assert any(e.actor_id == admin.id for e in events), [e.action for e in events]
