"""The regex entity extractor: values, normalization, defanging, false positives."""

import pytest

from magi.melchior.entities import Entity, extract, normalize, unique


def values(text: str, kind: str | None = None) -> list[str]:
    return [e.value for e in extract(text) if kind is None or e.type == kind]


def test_ipv4_valid_and_invalid() -> None:
    assert values("Connessione da 192.168.1.10 verso 8.8.8.8.", "ip") == ["192.168.1.10", "8.8.8.8"]
    assert values("octet 10.0.0.256 and 300.1.1.1") == []
    assert values("version 1.2.3.4.5 and v1.2.3.4 and build 2.0.1.7a") == []
    assert values("leading zeros 01.02.03.04") == []
    assert values("(10.1.2.3) 10.1.2.0/24", "ip") == ["10.1.2.3", "10.1.2.0"]


def test_ipv6_canonical_form() -> None:
    assert values("addr 2001:0DB8:0000:0000:0000:0000:0000:0001 ok", "ip") == ["2001:db8::1"]
    assert values("see 2001:db8::1: next", "ip") == ["2001:db8::1"]
    assert values("mapped ::ffff:1.2.3.4 here", "ip") == ["::ffff:1.2.3.4"]
    assert values("time 12:30:45 and mac aa:bb:cc:dd:ee:ff and std::vector") == []


def test_hashes_are_lowercased_by_length() -> None:
    md5 = "D41D8CD98F00B204E9800998ECF8427E"
    sha1 = "a94a8fe5ccb19ba61c4c0873d391e987982fbbd3"
    sha256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    sha512 = "a" * 64 + "1" * 64
    found = extract(f"{md5} {sha1} {sha256} {sha512}")
    assert [(e.type, e.value) for e in found] == [
        ("hash", md5.lower()),
        ("hash", sha1),
        ("hash", sha256),
        ("hash", sha512),
    ]
    # Not hashes: wrong length, glued to other characters, digits only.
    assert values("a" * 30 + "1") == []
    assert values("x" + md5) == []
    assert values("1" * 32) == []
    assert values("id 123e4567-e89b-12d3-a456-426614174000") == []


def test_cve_and_mitre_and_asn() -> None:
    text = "Vedi cve-2024-12345, CVE-2021-44228 e T1059.001 con T1566; AS15169 e ASN64496."
    assert values(text, "cve") == ["CVE-2024-12345", "CVE-2021-44228"]
    assert values(text, "mitre") == ["T1059.001", "T1566"]
    assert values(text, "asn") == ["AS15169", "AS64496"]
    assert values("T12345 and XT1059 and T1059.0011 and CVE-2024-12") == []
    assert values("AS and ASX1 and AS99999999999") == []


def test_domains_and_normalization() -> None:
    text = "Il C2 è Mail.Example.COM, vedi http://evil.example.org/x e user@Corp.example.it."
    assert values(text, "domain") == [
        "mail.example.com",
        "evil.example.org",
        "corp.example.it",
    ]


def test_domains_skip_file_names() -> None:
    assert values("open report.pdf, data.json, archive.tar.gz, setup.exe, notes.docx") == []
    assert values("run main.py and setup.sh then README.md") == []
    assert values("file.exe.example.com", "domain") == ["file.exe.example.com"]
    # Two-letter ccTLDs that look like extensions count with a scheme or three labels.
    assert values("https://example.sh/a", "domain") == ["example.sh"]
    assert values("x.example.py", "domain") == ["x.example.py"]
    assert values("bit.ly and example.it and a.io", "domain") == ["bit.ly", "example.it", "a.io"]


def test_defanged_indicators_keep_original_offsets() -> None:
    text = "C2: hxxps://evil[.]example(.)com/path e 192[.]168[.]0[.]1 su host[:]80"
    found = extract(text)
    assert [(e.type, e.value) for e in found] == [
        ("domain", "evil.example.com"),
        ("ip", "192.168.0.1"),
    ]
    assert text[found[0].start : found[0].end] == "evil[.]example(.)com"
    assert text[found[1].start : found[1].end] == "192[.]168[.]0[.]1"


def test_positions_and_order() -> None:
    text = "AA 10.0.0.1 BB CVE-2024-0001 CC"
    found = extract(text)
    assert found == [
        Entity("ip", "10.0.0.1", 3, 11),
        Entity("cve", "CVE-2024-0001", 15, 28),
    ]
    assert text[3:11] == "10.0.0.1"


def test_no_double_reporting_of_overlaps() -> None:
    # An IPv4 tail inside an IPv6 literal, and a CVE id that looks like a domain suffix.
    assert [e.type for e in extract("::ffff:10.0.0.1")] == ["ip"]
    assert values("1.2.3.4 and 1.2.3.4") == ["1.2.3.4", "1.2.3.4"]
    assert unique(extract("1.2.3.4 x 1.2.3.4 y T1059")) == [("ip", "1.2.3.4"), ("mitre", "T1059")]


def test_italian_and_english_samples() -> None:
    it = (
        "Alle 03:12 l'host srv-web01.corp.example.it (10.20.30.40) ha contattato "
        "update-check[.]xyz. Tecnica T1071.001, vulnerabilità CVE-2023-23397."
    )
    en = (
        "The implant beacons to 203.0.113.7 every 60s and drops "
        "5d41402abc4b2a76b9719d911017c592; tracked as AS64500."
    )
    assert values(it) == [
        "srv-web01.corp.example.it",
        "10.20.30.40",
        "update-check.xyz",
        "T1071.001",
        "CVE-2023-23397",
    ]
    assert values(en) == ["203.0.113.7", "5d41402abc4b2a76b9719d911017c592", "AS64500"]


@pytest.mark.parametrize(
    ("kind", "raw", "expected"),
    [
        ("ip", " 192[.]168[.]0[.]1 ", "192.168.0.1"),
        ("hash", "D41D8CD98F00B204E9800998ECF8427E", "d41d8cd98f00b204e9800998ecf8427e"),
        ("cve", "cve-2024-0001", "CVE-2024-0001"),
        ("domain", "Example.COM", "example.com"),
        ("asn", "AS15169", "AS15169"),
        ("mitre", "T1059.001", "T1059.001"),
        ("ip", "not an ip", None),
        ("domain", "report.pdf", None),
        ("ip", "1.2.3.4 5.6.7.8", None),
        ("cve", "T1059", None),
        ("bogus", "1.2.3.4", None),
    ],
)
def test_normalize(kind: str, raw: str, expected: str | None) -> None:
    assert normalize(kind, raw) == expected


@pytest.mark.parametrize(
    "host",
    [
        "srv-dc01.corp.local",
        "nas.lan",
        "db01.internal",
        "fs.corp",
        "router.home",
        "wiki.intranet",
    ],
)
def test_internal_hostnames_are_domains(host: str) -> None:
    assert values(f"Lateral movement to {host} observed", "domain") == [host]


def test_internal_suffixes_alone_or_as_file_names_are_not_domains() -> None:
    assert values("the local lan is internal", "domain") == []
    assert values("see notes.txt and report.pdf", "domain") == []
