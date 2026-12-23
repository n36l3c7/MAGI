"""An image as an imported document: the original intact, its text read by OCR, under the
rules of any import. OCR itself is faked: the real programs are not needed."""

import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import extraction, ocr
from magi.melchior.extraction import OcrOptions, PdfText
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.image_factory import gif, jpeg, png, webp
from tests.test_attachments import attach, code
from tests.test_ocr import tsv
from tests.test_orchestrator_api import new_session
from tests.test_participant_asking import invite

pytestmark = pytest.mark.integration

API = "/api/v1"
ON = OcrOptions(enabled=True, max_pages=50, timeout=120.0)


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    return fake_provider


@pytest.fixture
async def c(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("ann", role="editor"))


def fake_ocr(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    async def read(data: bytes, **kwargs: Any) -> PdfText:
        assert kwargs["image"] is True
        return PdfText(text=text, text_source="ocr" if text else "extracted")

    monkeypatch.setattr(extraction, "_extract_pdf_isolated", read)


async def save(c: AsyncClient, sid: str, aid: str, **body: Any) -> Any:
    return await c.post(f"{API}/sessions/{sid}/attachments/{aid}/save-as-document", json=body)


async def test_an_attached_image_becomes_a_document(
    c: AsyncClient, general_id: str, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ocr(monkeypatch, "Beacon to 203.0.113.7")
    data = png(extra=b"PIXELS")
    sid = await new_session(c)
    aid = await attach(c, sid, data, "screen.dat", tlp="red")
    r = await save(c, sid, aid, collection_id=general_id, tlp="amber")
    assert (r.status_code, code(r)) == (422, "tlp_too_low")
    folder = await c.post(f"{API}/collections/{general_id}/folders", json={"name": "Shots"})
    assert folder.status_code == 201, folder.text
    r = await save(c, sid, aid, collection_id=general_id, folder_id=str(uuid.uuid4()))
    assert (r.status_code, code(r)) == (422, "folder_not_found")
    r = await save(c, sid, aid, collection_id=general_id, folder_id=folder.json()["id"])
    assert r.status_code == 201, r.text
    doc = r.json()
    assert (doc["kind"], doc["tlp"], doc["visibility"], doc["title"]) == (
        "imported",
        "red",
        "personal",
        "screen.dat",
    )
    assert (doc["original_mime"], doc["text_source"], doc["folder_id"], doc["warnings"]) == (
        "image/png",
        "ocr",
        folder.json()["id"],
        [],
    )
    original = await c.get(f"{API}/documents/{doc['id']}/original")
    assert original.content == data
    assert original.headers["content-disposition"].startswith("attachment")
    assert original.headers["x-content-type-options"] == "nosniff"
    detail = await c.get(f"{API}/documents/{doc['id']}")
    assert detail.json()["content"] == "Beacon to 203.0.113.7"
    for action in ("document.imported", "attachment.saved_as_document"):
        assert len(await audit_events(db_session, action)) == 1


@pytest.mark.parametrize(
    ("name", "data", "mime"),
    [
        ("a.png", png(), "image/png"),
        ("a.jpeg", jpeg(), "image/jpeg"),
        ("a.gif", gif(), "image/gif"),
        ("a.webp", webp(), "image/webp"),
    ],
)
async def test_an_image_with_no_text_is_still_imported(
    c: AsyncClient, general_id: str, name: str, data: bytes, mime: str
) -> None:
    """Through the real worker: without tesseract, or with a picture it cannot read."""
    r = await c.post(
        f"{API}/documents/import",
        files={"file": (name, data, "application/x-whatever")},
        data={"collection_id": general_id},
    )
    assert r.status_code == 201, r.text
    assert (r.json()["original_mime"], r.json()["original_size"]) == (mime, len(data))
    assert [w["code"] for w in r.json()["warnings"]] == ["image_no_text"]
    detail = (await c.get(f"{API}/documents/{r.json()['id']}")).json()
    assert detail["content"] == ""
    versions = (await c.get(f"{API}/documents/{r.json()['id']}/versions")).json()
    assert versions["items"][0]["note"].startswith("No text was read from the image")
    original = await c.get(f"{API}/documents/{r.json()['id']}/original")
    assert hashlib.sha256(original.content).digest() == hashlib.sha256(data).digest()


async def test_a_marking_read_in_the_image_raises_the_level(
    c: AsyncClient, general_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ocr(monkeypatch, "TLP:RED\n\nhost srv-dc01")
    sid = await new_session(c)
    aid = await attach(c, sid, png(), "a.png", tlp="green")
    r = await save(c, sid, aid, collection_id=general_id)
    assert (r.status_code, r.json()["tlp"]) == (201, "red")


async def test_a_broken_or_disguised_image_is_refused(c: AsyncClient, general_id: str) -> None:
    async def refusal(name: str, data: bytes) -> tuple[int, str]:
        r = await c.post(
            f"{API}/documents/import",
            files={"file": (name, data, "image/png")},
            data={"collection_id": general_id},
        )
        return r.status_code, code(r)

    assert await refusal("a.png", b"not a picture") == (422, "file_type_mismatch")
    assert await refusal("a.png", jpeg()) == (422, "file_type_mismatch")
    assert await refusal("a.png", b"\x89PNG\r\n\x1a\n") == (422, "image_invalid")


async def test_nobody_saves_an_image_they_may_not_see(
    c: AsyncClient, general_id: str, make_user: MakeUser, client_for: ClientFor
) -> None:
    sid = await new_session(c)
    aid = await attach(c, sid, png(), "a.png")
    bob_user = await make_user("bob", role="editor")
    bob = await client_for(bob_user)
    r = await save(bob, sid, aid, collection_id=general_id)
    assert (r.status_code, code(r)) == (404, "session_not_found")
    # Nor a participant, while it is not sent.
    await invite(c, sid, bob_user)
    r = await save(bob, sid, aid, collection_id=general_id)
    assert (r.status_code, code(r)) == (404, "attachment_not_found")
    assert (await bob.get(f"{API}/documents")).json()["total"] == 0


def test_read_image(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(args: list[str], timeout: float) -> bytes:
        calls.append(args)
        assert Path(args[1]).read_bytes() == png()
        return tsv(("Hello", 90), ("world", 80))

    target = tmp_path / "x"
    target.write_bytes(png())
    for data in (png(), target):
        found = ocr.read_image(data, max_chars=100, options=ON, run=run, which=lambda n: n)
        assert (found.text, found.text_source) == ("Hello world", "ocr")
        assert found.ocr is not None and found.ocr["mean_confidence"] == 85.0
    assert calls[0][0] == "tesseract"
    with pytest.raises(extraction.ExtractionError):
        ocr.read_image(png(), max_chars=3, options=ON, run=run, which=lambda n: n)


def test_read_image_without_text() -> None:
    def fails(args: list[str], timeout: float) -> bytes:
        raise ocr.OcrMemoryError("memory limit")

    def never(args: list[str], timeout: float) -> bytes:
        raise AssertionError("not to be run")

    def note(data: bytes = png(), **kw: Any) -> str:
        kw = {"options": ON, "run": never, "which": lambda n: n, **kw}
        found = ocr.read_image(data, max_chars=100, **kw)
        assert found.text == "" and found.ocr is None
        return str(found.ocr_note)

    assert "disabled" in note(options=OcrOptions())
    assert "not available" in note(which=lambda n: None)
    assert "too large" in note(png(100_000, 100_000))
    assert "could not read" in note(run=fails)
    assert "found no text" in note(run=lambda args, timeout: tsv())
