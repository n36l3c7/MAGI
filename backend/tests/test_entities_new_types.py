"""URL, email address and file name entities: extraction, defanged forms, normalization
and false positives; the core types keep their behaviour."""

from typing import Any

import pytest
from httpx import AsyncClient

from magi.melchior.entities import extract, extract_all, normalize
from tests.conftest import ClientFor, MakeUser
from tests.test_search import make_doc


def found(text: str, kind: str | None = None) -> list[tuple[str, str]]:
    return [(e.type, e.value) for e in extract_all(text) if kind is None or e.type == kind]


# --- URLs ----------------------------------------------------------------------------


def test_urls_with_their_domain_or_ip() -> None:
    text = "Payload from https://Evil.Example.COM/dl/Stage2?id=7 and http://203.0.113.9:8080/x."
    assert found(text) == [
        ("url", "https://evil.example.com/dl/Stage2?id=7"),
        ("domain", "evil.example.com"),
        ("url", "http://203.0.113.9:8080/x"),
        ("ip", "203.0.113.9"),
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("hxxp://evil[.]example[.]com/a", "http://evil.example.com/a"),
        ("hxxps://evil(.)example(.)com/b", "https://evil.example.com/b"),
        ("hxxps[://]bad[.]example[.]org/c", "https://bad.example.org/c"),
        ("hXXps[:]//bad[.]example[.]org", "https://bad.example.org"),
        ("http://[2001:DB8::1]:443/p", "http://[2001:db8::1]:443/p"),
        ("ftp://files.example.net/pub/", "ftp://files.example.net/pub/"),
    ],
)
def test_defanged_and_special_urls(raw: str, expected: str) -> None:
    assert found(f"see {raw} now", "url") == [("url", expected)]


def test_url_offsets_point_at_the_original_text() -> None:
    text = "C2: hxxps://evil[.]example(.)com/path, then stop"
    (url,) = [e for e in extract_all(text) if e.type == "url"]
    assert text[url.start : url.end] == "hxxps://evil[.]example(.)com/path"


def test_url_trailing_punctuation_and_brackets() -> None:
    assert found("(see http://x.example.com/a)", "url") == [("url", "http://x.example.com/a")]
    assert found("wiki http://x.example.com/A_(b) ok", "url") == [
        ("url", "http://x.example.com/A_(b)")
    ]
    assert found("end http://x.example.com/a/b.", "url") == [("url", "http://x.example.com/a/b")]


@pytest.mark.parametrize(
    "text",
    [
        "http://localhost/x",  # no TLD
        "http://300.1.1.1/x",  # not an address
        "http://example.com:99999/x",  # port out of range
        "http://example.com:/x",
        "mailto:someone",
        "file:///etc/passwd",
        "the http:// scheme alone",
    ],
)
def test_not_urls(text: str) -> None:
    assert found(text, "url") == []


# --- email addresses -----------------------------------------------------------------


def test_emails_with_their_domain() -> None:
    assert found("Phish from Billing.Dept@Evil-Example.com today") == [
        ("email", "billing.dept@evil-example.com"),
        ("domain", "evil-example.com"),
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("j.doe[at]corp[.]example[.]com", "j.doe@corp.example.com"),
        ("j.doe[@]corp[.]example[.]com", "j.doe@corp.example.com"),
        ("ops+alerts@example.it.", "ops+alerts@example.it"),
    ],
)
def test_defanged_emails(raw: str, expected: str) -> None:
    assert found(f"contact {raw}", "email") == [("email", expected)]


@pytest.mark.parametrize(
    "text",
    [
        "@mention only",
        "user@localhost",
        "a..b@example.com",
        "user@203.0.113.5",
        "user@example",
        "http://user@example.com/x",  # credentials in a URL, not an address
        "pkg@1.2.3",
    ],
)
def test_not_emails(text: str) -> None:
    assert found(text, "email") == []


# --- file names ----------------------------------------------------------------------


def test_file_names_from_the_allow_list() -> None:
    text = (
        r"Dropped C:\Users\Public\Invoice.PDF.exe, ran stage.ps1 and loader.dll; "
        "archive Docs_2024.7z, macro report.docm, shortcut Open-Me.lnk, image disk.iso."
    )
    assert found(text, "filename") == [
        ("filename", "invoice.pdf.exe"),
        ("filename", "stage.ps1"),
        ("filename", "loader.dll"),
        ("filename", "docs_2024.7z"),
        ("filename", "report.docm"),
        ("filename", "open-me.lnk"),
        ("filename", "disk.iso"),
    ]


def test_file_names_inside_urls() -> None:
    assert found("get http://evil.example.com/dl/a.zip", "filename") == [("filename", "a.zip")]


@pytest.mark.parametrize(
    "text",
    [
        "see report.pdf, data.json, notes.docx and README.md",  # not on the list
        "built with Node.js and Vue.js",  # library names
        "visit example.com and mail.example.org",  # domains
        "the .exe format and a .zip file",  # extension alone
        "file.exe.example.com",  # a domain with an extension-like label
        "run setup.exe2 or setup.exe-old",  # glued
        "v1.2.3 and T1059.001",
    ],
)
def test_not_file_names(text: str) -> None:
    assert found(text, "filename") == []


# --- normalization and the core types --------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "raw", "expected"),
    [
        ("url", "hxxp://Evil[.]COM/A", "http://evil.com/A"),
        ("url", " https://x.example.com ", "https://x.example.com"),
        ("url", "x.example.com", None),
        ("url", "see http://x.example.com", None),
        ("email", "A.B@Example.COM", "a.b@example.com"),
        ("email", "a@b", None),
        ("filename", "Evil.EXE", "evil.exe"),
        ("filename", r"C:\x\evil.exe", None),
        ("filename", "report.pdf", None),
        # The core types are unchanged, even inside larger new entities.
        ("domain", "jquery.min.js", "jquery.min.js"),
        ("domain", "http://x.example.com", None),
        ("ip", "1.2.3.4", "1.2.3.4"),
    ],
)
def test_normalize_new_types(kind: str, raw: str, expected: str | None) -> None:
    assert normalize(kind, raw) == expected


def test_core_extraction_is_unchanged() -> None:
    text = "C2 hxxps://evil[.]example(.)com/x, mail a[at]b.example.com, drop x.exe"
    core = [(e.type, e.value) for e in extract(text)]
    assert core == [("domain", "evil.example.com"), ("domain", "b.example.com")]
    # ``extract_all`` holds the same core entities, plus the new ones.
    everything = found(text)
    assert [p for p in everything if p[0] not in ("url", "email", "filename")] == core
    assert {p[0] for p in everything} == {"domain", "url", "email", "filename"}


# --- through the API -----------------------------------------------------------------

API = "/api/v1"


@pytest.mark.integration
async def test_new_types_are_indexed_and_correctable(
    make_user: MakeUser, client_for: ClientFor, general_id: str, fake_embedder: Any
) -> None:
    c: AsyncClient = await client_for(await make_user(role="editor"))
    did = await make_doc(
        c,
        general_id,
        "Lure from hr[at]evil-example[.]com linking hxxps://evil-example[.]com/cv.zip "
        "which drops cv.exe.",
    )
    out = (await c.get(f"{API}/documents/{did}/entities")).json()
    pairs = {(i["type"], i["value"]) for i in out["items"]}
    assert {
        ("email", "hr@evil-example.com"),
        ("url", "https://evil-example.com/cv.zip"),
        ("domain", "evil-example.com"),
        ("filename", "cv.zip"),
        ("filename", "cv.exe"),
    } <= pairs
    r = await c.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": "url", "value": "hxxp://other[.]example[.]com/x", "action": "add"},
    )
    assert r.status_code == 201 and r.json()["value"] == "http://other.example.com/x"
    r = await c.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": "filename", "value": "report.pdf", "action": "add"},
    )
    assert r.status_code == 422
    r = await c.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": "email", "value": "x" * 3000, "action": "add"},
    )
    assert r.status_code == 422
