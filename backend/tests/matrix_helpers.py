"""Shared scaffolding for the rule matrix tests (``test_rule_matrix_*.py``).

``build_world`` arranges one reproducible scene: seven actors, the author's documents
(personal, shared, soft-deleted, restricted by collection, restricted by document) and
two answered sessions of the author (one private, one shared). Probes are plain data
(method, path template, body) so the same request can be aimed at a hidden object and at
a random id, and the two answers compared.
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import User
from magi.casper.permissions import ALL_PERMISSIONS
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_orchestrator_api import KERBEROS, ask, collection, new_session
from tests.test_search import make_doc
from tests.test_sources_api import assistant_id

API = "/api/v1"
TOPIC = "kerberoasting detection"

# Identifiers that exist only inside the author's personal documents.
IP_P = "203.0.113.77"
IP_DP = "203.0.113.78"
HASH_P = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
HASH_DP = "60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752"
CVE_P = "CVE-2099-4242"
CVE_DP = "CVE-2099-4343"
CANARY_P = "PERSONALCANARYALPHA"
CANARY_DP = "DELETEDPERSONALCANARYBETA"
CANARY_S = "SHAREDCANARYGAMMA"
CANARY_DS = "DELETEDSHAREDCANARYDELTA"
CANARY_CD = "CLOUDONLYCANARYEPSILON"
CANARY_DD = "DOCRESTRICTEDCANARYZETA"
TITLE_WORD = "Zephyrquartz"

ACTORS = ("other_editor", "reader", "admin", "allperm", "deactivated", "anonymous")
LOGGED_IN = ("other_editor", "reader", "admin", "allperm")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def shape(r: Any) -> tuple[int, str]:
    """Status code and body with every UUID blanked: what two answers must share when
    one is about a hidden object and the other about an object that never existed."""
    body = r.text
    if "json" in r.headers.get("content-type", ""):
        body = json.dumps(r.json(), sort_keys=True)
    return int(r.status_code), _UUID.sub("<uuid>", body)


@dataclass
class Actor:
    name: str
    user: User | None
    client: AsyncClient
    session_id: str | None = None  # a private session of its own


@dataclass
class World:
    author: Actor
    actors: dict[str, Actor]
    general: str
    cloud: str  # collection that refuses ``local``
    both: str  # collection that allows ``local`` and ``claude``
    docs: dict[str, str] = field(default_factory=dict)
    sid_private: str = ""
    sid_shared: str = ""
    mid_private: str = ""
    mid_shared: str = ""
    db: Any = None

    @property
    def forbidden(self) -> list[str]:
        """Strings that must never appear in any response meant for someone else."""
        return [
            self.docs["personal"],
            self.docs["deleted_personal"],
            CANARY_P,
            CANARY_DP,
            TITLE_WORD,
            IP_P,
            IP_DP,
            HASH_P,
            HASH_DP,
            CVE_P,
            CVE_DP,
        ]


def leaks(body: str, forbidden: list[str]) -> list[str]:
    low = body.lower()
    return [f for f in forbidden if f.lower() in low]


def probe_path(template: str, **ids: str) -> str:
    return API + template.format(**ids)


async def send(c: AsyncClient, method: str, template: str, ids: dict[str, str], **kw: Any) -> Any:
    return await c.request(method, probe_path(template, **ids), **kw)


async def build_world(
    make_user: MakeUser,
    client_for: ClientFor,
    api_client: AsyncClient,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> World:
    author_user = await make_user("author", role="editor")
    author = Actor("author", author_user, await client_for(author_user))
    admin_user = await make_user("matrix-admin", role="admin")
    users: dict[str, User] = {
        "other_editor": await make_user("other-editor", role="editor"),
        "reader": await make_user("matrix-reader", role="reader"),
        "admin": admin_user,
        "allperm": await make_user("all-permissions", permissions=sorted(ALL_PERMISSIONS)),
        "deactivated": await make_user("soon-deactivated", role="editor"),
    }
    actors: dict[str, Actor] = {
        name: Actor(name, user, await client_for(user)) for name, user in users.items()
    }
    actors["anonymous"] = Actor("anonymous", None, api_client)
    await db_session.execute(
        text("UPDATE users SET is_active = false WHERE username = 'soon-deactivated'")
    )
    await db_session.commit()

    admin = actors["admin"].client
    cloud = await collection(admin, "Cloud only", ["claude"])
    both = await collection(admin, "Both providers", ["local", "claude"])

    w = World(author, actors, general_id, cloud, both, db=db_session)
    a = author.client
    body = KERBEROS + " "
    docs = w.docs
    docs["personal"] = await make_doc(
        a,
        general_id,
        f"{TITLE_WORD} private playbook. {body}{CANARY_P} "
        f"address {IP_P} digest {HASH_P} flaw {CVE_P}",
        title=f"{TITLE_WORD} private playbook",
        visibility="personal",
    )
    docs["deleted_personal"] = await make_doc(
        a,
        general_id,
        f"{TITLE_WORD} deleted private. {body}{CANARY_DP} "
        f"address {IP_DP} digest {HASH_DP} flaw {CVE_DP}",
        title=f"{TITLE_WORD} deleted private",
        visibility="personal",
    )
    docs["shared"] = await make_doc(
        a,
        general_id,
        f"{body}{CANARY_S} address 198.51.100.9",
        title="Team kerberoasting runbook",
        visibility="shared",
    )
    docs["deleted_shared"] = await make_doc(
        a,
        general_id,
        f"{body}{CANARY_DS}",
        title="Retired team runbook",
        visibility="shared",
    )
    docs["cloud_only"] = await make_doc(
        a, cloud, f"{body}{CANARY_CD}", title="Cloud only runbook", visibility="shared"
    )
    docs["doc_restricted"] = await make_doc(
        a,
        both,
        f"{body}{CANARY_DD}",
        title="Restricted runbook",
        visibility="shared",
        allowed_providers=["claude"],
    )
    for key in ("deleted_personal", "deleted_shared"):
        r = await a.delete(f"{API}/documents/{docs[key]}")
        assert r.status_code == 204, r.text

    fake_provider.deltas = ["Both agree [S1] [S2]."]
    for attr, mid_attr, share in (
        ("sid_private", "mid_private", False),
        ("sid_shared", "mid_shared", True),
    ):
        sid = await new_session(a)
        r = await a.put(
            f"{API}/sessions/{sid}/sources/{docs['personal']}", json={"state": "pinned"}
        )
        assert r.status_code == 200, r.text
        await ask(a, sid, TOPIC)
        setattr(w, attr, sid)
        setattr(w, mid_attr, await assistant_id(a, sid))
        if share:
            r = await a.patch(
                f"{API}/sessions/{sid}",
                json={"visibility": "shared", "acknowledge_personal_sources": True},
            )
            assert r.status_code == 200, r.text
    for name in LOGGED_IN:
        w.actors[name].session_id = await new_session(w.actors[name].client)
    return w


def new_id() -> str:
    return str(uuid.uuid4())
