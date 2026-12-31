"""What an upload may do: the TLP marked in the file, the room and the number of uploads of one
user, and files made to break the reader."""

import json
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.backup import database
from magi.casper import attachments
from magi.config import get_settings
from magi.melchior import extraction
from magi.melchior.file_marking import _PIECE, marking_in_file
from magi.melchior.formats import base
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events, set_locality
from tests.image_factory import png
from tests.pdf_factory import make_pdf
from tests.test_attachments import attach, code, digest, originals, send, send_ok, upload
from tests.test_orchestrator_api import new_session
from tests.test_participant_asking import invite

API = "/api/v1"
GUEST = ["sessions.use", "sessions.collaborate"]
FORM = {"content-type": "multipart/form-data; boundary=b"}
HEAD = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n\r\n'

integration = pytest.mark.integration


@pytest.fixture
def _fakes(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    return fake_provider


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor, _fakes: FakeProvider) -> AsyncClient:
    return await client_for(await make_user("ann", role="editor"))


async def patch_tlp(c: AsyncClient, sid: str, aid: str, tlp: str) -> Any:
    return await c.patch(f"{API}/sessions/{sid}/attachments/{aid}", json={"tlp": tlp})


# --- TLP marked in the file ----------------------------------------------------------


@integration
@pytest.mark.parametrize(
    ("name", "data", "asked", "tlp", "marked", "raised"),
    [
        ("a.txt", b"TLP:RED\nplan", None, "red", "red", True),
        ("a.txt", b"TLP:RED\nplan", "red", "red", "red", False),
        # Never lowered.
        ("a.txt", b"TLP:CLEAR\nplan", None, "amber", "clear", False),
        ("a.txt", b"TLP:GREEN\nplan", "red", "red", "green", False),
        ("a.pdf", make_pdf("TLP:RED"), "green", "red", "red", True),
        # Only mentioned in a sentence: as in an import, no marking.
        ("a.txt", b"We never send TLP:RED files to them.", "green", "green", None, False),
        ("a.png", png(), None, "amber", None, False),
    ],
)
async def test_a_marking_raises_the_level_and_never_lowers_it(
    ann: AsyncClient,
    name: str,
    data: bytes,
    asked: str | None,
    tlp: str,
    marked: str | None,
    raised: bool,
) -> None:
    sid = await new_session(ann)
    r = await upload(ann, sid, data, name, tlp=asked)
    assert r.status_code == 201, r.text
    found = r.json()
    assert (found["tlp"], found["tlp_marked"], found["tlp_raised"]) == (tlp, marked, raised)
    (kept,) = (await ann.get(f"{API}/sessions/{sid}/attachments")).json()["items"]
    assert kept == found


def marking(folder: Path, name: str, content: str) -> str | None:
    path = folder / "file"
    path.write_text(content, encoding="utf-8", newline="")
    return marking_in_file(path, name)


def misp(attributes: int, tag: str | None = "tlp:red") -> dict[str, Any]:
    """An event with its tag after the attributes, so at the end of the file."""
    values = [
        {"type": "domain", "value": f"host{i}.example.com", "comment": "x" * 40}
        for i in range(attributes)
    ]
    tags = [] if tag is None else [{"name": tag}]
    return {"Event": {"info": "x", "threat_level_id": "1", "Attribute": values, "Tag": tags}}


def bundle(objects: int, level: str = "red", *, used: bool = True) -> dict[str, Any]:
    """A bundle whose marking definition, of its own id, is the last object."""
    mark = f"marking-definition--{uuid.UUID(int=7)}"
    refs = {"object_marking_refs": [mark]} if used else {}
    return {
        "type": "bundle",
        "objects": [
            *({"type": "note", "id": f"note--{i}", "a": [i, i, i]} | refs for i in range(objects)),
            {"type": "marking-definition", "id": mark, "definition": {"tlp": level}},
        ],
    }


def minified(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"))


def test_the_fields_of_an_indicator_format_are_a_marking(tmp_path: Path) -> None:
    event = {"Event": {"info": "x", "Attribute": [], "Tag": [{"name": "tlp:red"}]}}
    assert marking(tmp_path, "e.json", json.dumps(event)) == "red"
    # Not one after all: read as plain text.
    assert marking(tmp_path, "e.json", '{"Event": \nTLP:RED\n') == "red"


@integration
async def test_a_red_file_sent_as_amber_is_kept_from_the_provider(
    ann: AsyncClient, _fakes: FakeProvider, db_session: AsyncSession
) -> None:
    # Trusted: it reads AMBER, and not RED.
    await set_locality(db_session, "claude", "trusted")
    sid = await new_session(ann, "claude")
    amber = await attach(ann, sid, b"plain", tlp="amber")
    await send_ok(ann, sid, "read", [amber])
    before = len(_fakes.requests)
    red = await attach(ann, sid, b"TLP:RED\nREDCANARY", tlp="amber")
    r = await send(ann, sid, "read", [red])
    assert (r.status_code, code(r)) == (409, "attachment_tlp_blocked")
    r = await patch_tlp(ann, sid, red, "amber")
    assert (r.status_code, code(r)) == (422, "tlp_too_low")
    assert (await send(ann, sid, "read", [red])).status_code == 409
    assert len(_fakes.requests) == before
    (event,) = [
        e
        for e in await audit_events(db_session, "attachment.uploaded")
        if e.details["attachment_id"] == red
    ]
    assert (event.details["tlp"], event.details["requested_tlp"]) == ("red", "amber")


@integration
async def test_the_level_of_an_unsent_file_can_be_changed(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    bob_user = await make_user("bob", permissions=GUEST)
    bob = await client_for(bob_user)
    sid, other = await new_session(ann), await new_session(ann)
    await invite(ann, sid, bob_user)
    aid = await attach(ann, sid, b"TLP:GREEN\nplan", "NAMECANARY.txt", tlp="clear")
    r = await patch_tlp(ann, sid, aid, "red")
    assert (r.status_code, r.json()["tlp"], r.json()["tlp_raised"]) == (200, "red", False)
    assert (await patch_tlp(ann, sid, aid, "red")).status_code == 200  # nothing to record
    assert (await patch_tlp(ann, sid, aid, "green")).json()["tlp"] == "green"
    for value, expected in (("clear", "tlp_too_low"), ("purple", "invalid_tlp")):
        r = await patch_tlp(ann, sid, aid, value)
        assert (r.status_code, code(r)) == (422, expected)
    # Nobody else's, and nowhere else.
    for r in (await patch_tlp(bob, sid, aid, "red"), await patch_tlp(ann, other, aid, "red")):
        assert (r.status_code, code(r)) == (404, "attachment_not_found")
    events = await audit_events(db_session, "attachment.tlp_changed")
    changes = [(e.details["before"], e.details["after"]) for e in events]
    assert sorted(changes) == [("green", "red"), ("red", "green")]
    assert "CANARY" not in json.dumps([e.details for e in events])
    await send_ok(ann, sid, "read", [aid])
    for c in (ann, bob):
        r = await patch_tlp(c, sid, aid, "red")
        assert (r.status_code, code(r)) == (409, "attachment_sent")


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("event.misp", minified(misp(1))),
        ("event", minified(misp(1))),
        ("event.json", minified(misp(12_000))),
        ("event.txt", minified(misp(base.MAX_OBJECTS + 1))),
        ("bundle.stix", minified(bundle(3))),
        ("bundle.json", minified(bundle(60_000))),
        ("bundle.json", json.dumps(bundle(60_000), indent=1)),
        # Past what is parsed at all.
        ("event.json", minified(misp(95_000))),
        # The well-known definition of RED is only named, not in the file.
        (
            "bundle.json",
            minified(bundle(60_000, "green")).replace(
                str(uuid.UUID(int=7)), "5e57c739-391a-4eb3-b6be-7d15ca92d5ed", 1
            ),
        ),
        # Too deep.
        ("event.json", minified(misp(1))[:-1] + ',"x":' + "[" * 30 + "]" * 30 + "}"),
        ("event.json", minified(misp(1))[:-1] + ',"x":' + "[" * 200_000 + "]" * 200_000 + "}"),
        # As any JSON writer may put it.
        ("event.json", minified(misp(30_000)).replace("tlp:red", "\\u0074LP:\\u0072ed")),
        ("event.json", minified(misp(30_000)).replace('"name":"tlp:red"', '"name" : "TLP:RED"')),
        # Several documents in one file.
        ("events.jsonl", minified(misp(1, None)) + "\n" + minified(misp(1))),
        # Damaged: what is missing may have been the marking.
        ("event.json", minified(misp(20, "tlp:green"))[:-60]),
        ("event.misp", minified(misp(95_000, None))[:-60]),
        ("bundle.json", minified(bundle(20, "green"))[:-20]),
    ],
)
def test_no_indicator_file_hides_that_it_is_red(tmp_path: Path, name: str, content: str) -> None:
    assert marking(tmp_path, name, content) == "red"


@pytest.mark.parametrize(
    ("name", "content", "level"),
    [
        ("event.misp", minified(misp(1, "tlp:amber+strict")), "amber_strict"),
        ("event.misp", minified(misp(30_000, "tlp:amber+strict")), "amber_strict"),
        ("bundle.json", minified(bundle(60_000, "amber")), "amber"),
        ("event.misp", minified(misp(30_000, "tlp:white")), "clear"),
        ("event.misp", minified(misp(1, None)), None),
        ("event.misp", minified(misp(30_000, None)), None),
        # A definition no object is marked with says nothing of the file.
        ("bundle.stix", minified(bundle(3, used=False)), None),
        # No indicator format: a log, damaged JSON, a Markdown link.
        ("log.jsonl", '{"Event":{"System":1}}\n{"Event":{"System":2}}\n{"Event":', None),
        ("a.json", '{"a": [1, 2', None),
        ("a.md", "[link](https://example.com) says TLP:RED is for others, not for us.", None),
        ("a.json", "", None),
        ("a.txt", " \n ", None),
    ],
)
def test_other_files_are_not_taken_for_red(
    tmp_path: Path, name: str, content: str, level: str | None
) -> None:
    assert marking(tmp_path, name, content) == level


@pytest.mark.parametrize("line", ["\n", "word " * 30 + "\n", "x" * 997 + "\n", "x"])
def test_a_marking_is_found_wherever_it_is_in_a_long_text(tmp_path: Path, line: str) -> None:
    filler = line * (_PIECE // len(line))
    for before, after in ((0, 4), (1, 3), (2, 2), (3, 1), (4, 0)):
        text_ = filler * before + "\nTLP:RED\n" + filler * after
        assert marking(tmp_path, "a.log", text_) == "red", (before, after)
    # At the border of a piece.
    for shift in range(-12, 13, 3):
        text_ = "y" * (_PIECE + shift - 1) + "\nTLP:RED\n" + filler * 2
        assert marking(tmp_path, "a.log", text_) == "red", shift
    # In a sentence far from both ends it is a mention, as in a short file.
    sentence = "\nThe files that they sent us - TLP:RED - went to nobody else\n"
    assert marking(tmp_path, "a.log", filler * 3 + sentence + filler * 3) is None


def test_a_long_list_of_indicators_is_read_to_its_end(tmp_path: Path) -> None:
    lines = "".join(f"203.0.{i // 250 % 250}.{i % 250}\n" for i in range(100_000))
    assert (
        marking(tmp_path, "a.txt", lines + "# shared as TLP:RED with these people only\n") == "red"
    )


def test_reading_the_marking_takes_time_in_proportion(tmp_path: Path) -> None:
    hostile = (
        '{"',
        '{"tlp"' + " " * 60,
        '{"tlp":"',
        "[" * 7,
        "\\u00",
        "TLP" + " " * 19,
        '{"Event":{',
    )
    for piece in hostile:
        start = time.monotonic()
        marking(tmp_path, "a.json", "{" + piece * (12_000_000 // len(piece)))
        assert time.monotonic() - start < 20, piece


@integration
@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("event.json", minified(misp(12_000)).encode()),
        ("bundle.json", minified(bundle(60_000)).encode()),
        ("event.misp", minified(misp(1)).encode()),
        ("event.misp", minified(misp(20, "tlp:green"))[:-60].encode()),
    ],
)
async def test_a_red_indicator_file_is_kept_from_a_provider_up_to_amber(
    ann: AsyncClient, _fakes: FakeProvider, db_session: AsyncSession, name: str, data: bytes
) -> None:
    await set_locality(db_session, "claude", "trusted")
    sid = await new_session(ann, "claude")
    await send_ok(ann, sid, "read", [await attach(ann, sid, b"plain", tlp="amber")])
    before = len(_fakes.requests)
    r = await upload(ann, sid, data, name, tlp="amber")
    assert r.status_code == 201, r.text
    found = r.json()
    assert (found["tlp"], found["tlp_marked"], found["tlp_raised"]) == ("red", "red", True)
    r = await send(ann, sid, "read", [found["id"]])
    assert (r.status_code, code(r)) == (409, "attachment_tlp_blocked")
    r = await patch_tlp(ann, sid, found["id"], "amber")
    assert (r.status_code, code(r)) == (422, "tlp_too_low")
    assert len(_fakes.requests) == before


# --- room ----------------------------------------------------------------------------


async def pretend_size(db: AsyncSession, aid: str, size: int) -> None:
    await db.execute(
        text("UPDATE attachments SET size = :n WHERE id = :i"), {"n": size, "i": uuid.UUID(aid)}
    )
    await db.commit()


@integration
async def test_unsent_files_have_a_limit_for_each_user(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "max_unsent_attachment_gb", 1)
    sid, other = await new_session(ann), await new_session(ann)
    big = await attach(ann, sid, b"big")
    await pretend_size(db_session, big, 1024**3 - 10)
    before = originals()
    # In any session, by the declared length and by what arrives.
    for size in (11, 200_000):
        r = await upload(ann, other, b"x" * size)
        assert (r.status_code, code(r)) == (413, "attachment_quota_exceeded")

    async def body() -> Any:
        yield HEAD + b"x" * 11 + b"\r\n--b--\r\n"

    r = await ann.post(f"{API}/sessions/{other}/attachments", content=body(), headers=FORM)
    assert (r.status_code, code(r)) == (413, "attachment_quota_exceeded")
    assert originals() == before
    # It is the user's own: another one is not held back.
    bob = await client_for(await make_user("bob", permissions=GUEST))
    assert (await upload(bob, await new_session(bob), b"x" * 11)).status_code == 201
    # Exactly the room left; sending frees it all.
    small = await attach(ann, other, b"x" * 10)
    assert code(await upload(ann, other, b"y")) == "attachment_quota_exceeded"
    await send_ok(ann, sid, "read", [big])
    await attach(ann, other, b"y")
    await pretend_size(db_session, small, 5 * 1024**3)
    assert code(await upload(ann, other, b"z")) == "attachment_quota_exceeded"
    # Expired, a file takes no more room; and 0 is no limit.
    monkeypatch.setattr(get_settings(), "max_unsent_attachment_gb", 0)
    await attach(ann, other, b"z")
    monkeypatch.setattr(get_settings(), "max_unsent_attachment_gb", 1)
    await db_session.execute(text("UPDATE attachments SET created_at = now() - interval '9 years'"))
    await db_session.commit()
    assert await attachments.expire_unsent() >= 3
    await attach(ann, other, b"after")


@integration
async def test_uploads_at_the_same_time_do_not_share_the_same_room(
    ann: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "max_unsent_attachment_gb", 1)
    sid = await new_session(ann)
    await pretend_size(db_session, await attach(ann, sid, b"big"), 1024**3 - 10)
    both_in = anyio.Event()
    inside = 0
    statuses: list[int] = []

    async def one(letter: bytes) -> None:
        async def body() -> Any:
            nonlocal inside
            yield HEAD
            inside += 1
            if inside == 2:
                both_in.set()
            await both_in.wait()
            yield letter * 8 + b"\r\n--b--\r\n"

        r = await ann.post(f"{API}/sessions/{sid}/attachments", content=body(), headers=FORM)
        statuses.append(r.status_code)

    with anyio.fail_after(20):
        async with anyio.create_task_group() as tg:
            tg.start_soon(one, b"a")
            tg.start_soon(one, b"b")
    assert sorted(statuses) == [201, 413]


# --- number and duration -------------------------------------------------------------


async def test_the_uploads_of_a_user_take_turns(
    clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "attachment_uploads_per_user", 2)
    monkeypatch.setattr(attachments, "_MAX_WAITING", 1)
    user, other = uuid.uuid4(), uuid.uuid4()
    release, running, most = anyio.Event(), 0, 0

    async def one(who: uuid.UUID) -> None:
        nonlocal running, most
        async with attachments.upload_slot(who):
            running += 1
            most = max(most, running)
            await release.wait()
            running -= 1

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            for _ in range(3):
                tg.start_soon(one, user)
            await _until(lambda: running == 2)
            await anyio.sleep(0.3)  # the third asked and waits
            assert running == 2
            with pytest.raises(Exception, match="429"):
                await one(user)
            tg.start_soon(one, other)
            await _until(lambda: running == 3)
            release.set()
    assert running == 0 and attachments._turnstiles == {}


async def _until(done: Callable[[], bool]) -> None:
    while not done():  # noqa: ASYNC110
        await anyio.sleep(0.02)


async def test_a_turn_that_does_not_come_is_refused(
    clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "attachment_uploads_per_user", 1)
    monkeypatch.setattr(attachments, "_MAX_WAIT_SECONDS", 0.5)
    user = uuid.uuid4()
    async with attachments.upload_slot(user):
        with pytest.raises(Exception, match="429"):
            async with attachments.upload_slot(user):
                raise AssertionError("two at a time")
    async with attachments.upload_slot(user):
        pass
    assert attachments._turnstiles == {}


@integration
async def test_a_file_that_never_ends_is_cut(
    ann: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "attachment_upload_timeout_seconds", 0.3)
    sid = await new_session(ann)
    before = originals()

    async def body() -> Any:
        yield HEAD + b"half"
        await anyio.sleep(30)

    with anyio.fail_after(10):
        r = await ann.post(f"{API}/sessions/{sid}/attachments", content=body(), headers=FORM)
    assert (r.status_code, code(r)) == (408, "upload_timeout")
    assert originals() == before and attachments._turnstiles == {}


async def test_attachments_and_imports_do_not_wait_for_each_other() -> None:
    limiter = extraction._get_limiter("attachment", 1)
    async with limiter:
        with anyio.fail_after(10):
            found = await extraction.extract_isolated("a.txt", b"an import", concurrency=1)
    assert found.text == "an import"


# --- files made to break the reader --------------------------------------------------


@integration
@pytest.mark.parametrize(
    ("width", "height"), [(2**31, 10), (10, 2**32 - 1), (2**32 - 1, 2**32 - 1), (0, 5)]
)
async def test_an_image_of_impossible_size_is_refused(
    ann: AsyncClient, width: int, height: int
) -> None:
    sid = await new_session(ann)
    before = originals()
    r = await upload(ann, sid, png(width, height))
    assert (r.status_code, code(r)) == (422, "image_invalid")
    assert originals() == before


@integration
async def test_the_largest_size_that_can_be_kept_is_kept(ann: AsyncClient) -> None:
    r = await upload(ann, await new_session(ann), png(2**31 - 1, 1))
    assert (r.status_code, r.json()["width"]) == (201, 2**31 - 1)


@integration
async def test_halves_of_characters_in_a_pdf_are_replaced(
    ann: AsyncClient, _fakes: FakeProvider, general_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = json.dumps({"text": "before \ud800 after \udfff \U0001f600"})
    monkeypatch.setattr(
        extraction, "worker_command", lambda *_, **__: [sys.executable, "-c", f"print({answer!r})"]
    )
    sid = await new_session(ann)
    r = await upload(ann, sid, make_pdf("x"), "a.pdf")
    assert (r.status_code, r.json()["text_status"]) == (201, "ready")
    await send_ok(ann, sid, "read", [r.json()["id"]])
    assert "before \ufffd after \ufffd \U0001f600" in _fakes.requests[-1].messages[-1].content
    # The import of a document reads PDFs the same way.
    r = await ann.post(
        f"{API}/documents/import",
        files={"file": ("a.pdf", make_pdf("x"), "application/pdf")},
        data={"collection_id": general_id},
    )
    assert r.status_code == 201, r.text


@pytest.mark.skipif(sys.platform == "win32", reason="no such limit on Windows")
def test_the_reader_is_held_to_its_memory() -> None:
    script = (
        "from magi.melchior.extract_worker import _limit_memory\n"
        "_limit_memory(512)\n"
        "try:\n    bytearray(700 * 1024 * 1024)\nexcept MemoryError:\n    print('held')\n"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "held"


@pytest.mark.skipif(shutil.which("tesseract") is not None, reason="OCR would run")
def test_the_reader_takes_the_limit_and_a_path(tmp_path: Any) -> None:
    path = tmp_path / "a.pdf"
    path.write_bytes(make_pdf("Beacon to srv-dc01"))
    command = extraction.worker_command(10, 1000, False, 0, 0.0, 0, 1024, path=path)
    out = subprocess.run(command, capture_output=True, check=True)  # noqa: S603
    assert json.loads(out.stdout)["text"] == "Beacon to srv-dc01"


# --- backup --------------------------------------------------------------------------


@integration
async def test_a_file_not_sent_is_in_no_backup_and_its_row_goes_with_a_restore(
    ann: AsyncClient, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    sent = await attach(ann, sid, b"SENT")
    await attach(ann, sid, b"UNSENT")
    await send_ok(ann, sid, "read", [sent])
    paths = await anyio.to_thread.run_sync(database.original_paths)
    assert {p.rsplit("/", 1)[1] for p in paths} == {digest(b"SENT")}
    async with db_session.bind.connect() as conn:  # type: ignore[union-attr]
        await database.forget_unsent_attachments(conn)
        await conn.commit()
    left = await db_session.execute(text("SELECT id::text FROM attachments"))
    assert list(left.scalars()) == [sent]
