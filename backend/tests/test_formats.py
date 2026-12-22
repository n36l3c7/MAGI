"""Structured indicator formats: detection, parsing, rendering and limits (pure code)."""

import json
from pathlib import Path
from typing import Any

import pytest

from magi.melchior import extraction
from magi.melchior.formats import FormatError, base, detect_and_parse, ioc_list, misp, stix

FIXTURES = Path(__file__).parent / "fixtures" / "formats"


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def entity_set(result: base.StructuredImport) -> set[tuple[str, str]]:
    return set(result.entities)


SHA = "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae"


# --- detection -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "fmt"),
    [
        ("stix_bundle.json", "stix"),
        ("misp_event.json", "misp"),
        ("indicators.csv", "ioc_list"),
        ("indicators.txt", "ioc_list"),
    ],
)
def test_detects_each_format_from_the_content(name: str, fmt: str) -> None:
    result = detect_and_parse(name, read(name))
    assert result is not None and result.format == fmt


def test_detection_does_not_trust_the_extension() -> None:
    # STIX and MISP content is recognised in a .txt too; list content in a .json is not JSON.
    assert detect_and_parse("bundle.txt", read("stix_bundle.json")).format == "stix"  # type: ignore[union-attr]
    assert detect_and_parse("event.txt", read("misp_event.json")).format == "misp"  # type: ignore[union-attr]
    assert detect_and_parse("list.json", read("indicators.txt")) is None
    # A STIX file named .csv is not read as a list.
    assert detect_and_parse("bundle.csv", read("stix_bundle.json")) is None


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("ordinary.json", "ordinary.json"),
        ("prose.csv", "prose.csv"),
        ("one_ip.md", "one_ip.md"),
        ("prose.txt", "prose.txt"),
    ],
)
def test_ordinary_files_keep_the_normal_path(name: str, text: str) -> None:
    assert detect_and_parse(name, read(text)) is None


def test_markdown_is_never_structured() -> None:
    assert detect_and_parse("list.md", read("indicators.txt")) is None


def test_a_list_needs_a_clear_majority_and_two_indicators() -> None:
    assert detect_and_parse("a.txt", "203.0.113.5\n") is None
    mostly_prose = "203.0.113.5\n198.51.100.1\nthis line is prose\nanother prose line\n"
    assert detect_and_parse("a.txt", mostly_prose) is None
    assert detect_and_parse("a.txt", "203.0.113.5\n198.51.100.1\n") is not None


def test_unrelated_json_shapes_are_left_alone() -> None:
    for doc in ('{"type": "bundle"}', '{"Event": 3}', "[1, 2, 3]", '{"objects": []}', "{broken"):
        assert detect_and_parse("x.json", doc) is None


# --- STIX ---------------------------------------------------------------------------


def test_stix_entities_tlp_and_relations() -> None:
    result = detect_and_parse("b.json", read("stix_bundle.json"))
    assert result is not None
    assert entity_set(result) == {
        ("ip", "198.51.100.23"),
        ("domain", "lantern.example.net"),
        ("hash", SHA),
        ("filename", "lantern.exe"),
        ("url", "http://lantern.example.net/stage2.bin"),
        ("email", "phisher@lantern.example.net"),
        ("mitre", "T1059"),
        ("cve", "CVE-2099-1234"),
    }
    assert result.tlp == "red"
    assert result.title == "Operation Example Lantern"
    md = result.markdown
    assert "Example Group 7 → uses → LanternRAT" in md
    assert "Lantern C2 address → indicates → LanternRAT" in md
    assert "LanternRAT" in md
    # The complex pattern is shown as text and its values are not turned into entities.
    assert "203.0.113.99" in md and ("ip", "203.0.113.99") not in entity_set(result)
    (warning,) = result.warnings
    assert warning.code == "patterns_not_converted" and "too complex" in warning.message
    assert list(warning.params) == ["count"] and str(warning.params["count"]) in warning.message
    assert "`198.51.100.23`" in md


def test_stix_description_is_escaped_and_cannot_form_links_or_cells() -> None:
    result = detect_and_parse("b.json", read("stix_bundle.json"))
    assert result is not None
    md = result.markdown
    assert "[the full write-up](" not in md
    assert "\\[the full write-up\\]" in md
    assert "\\|" in md  # the pipe of the description
    # Hostile text stays text: no raw angle bracket or heading from a field.
    assert "<" not in md.replace("\\<", "")


def test_stix_pattern_grammar() -> None:
    assert stix.parse_pattern("[ipv4-addr:value = '198.51.100.1']") == [("ip", "198.51.100.1")]
    assert stix.parse_pattern(
        "[file:hashes.MD5 = 'd41d8cd98f00b204e9800998ecf8427e'] AND [file:name = 'a.exe']"
    ) == [("hash", "d41d8cd98f00b204e9800998ecf8427e"), ("filename", "a.exe")]
    # Unsupported operators, negation and text around the grammar yield nothing.
    assert stix.parse_pattern("[ipv4-addr:value LIKE '198.51.100.%']") == []
    assert stix.parse_pattern("[ipv4-addr:value != '198.51.100.1']") == []
    assert stix.parse_pattern("[ipv4-addr:value = '198.51.100.1'] REPEATS 5 TIMES") == []
    assert stix.parse_pattern("rm -rf / [ipv4-addr:value = '198.51.100.1']") == []
    assert stix.parse_pattern("[ipv4-addr:value = 'not an ip']") == []
    assert stix.parse_pattern(None) == []


def test_stix_observables() -> None:
    bundle: dict[str, Any] = {
        "type": "bundle",
        "objects": [
            {"type": "ipv4-addr", "id": "ipv4-addr--1", "value": "192.0.2.9"},
            {"type": "domain-name", "id": "domain-name--1", "value": "obs.example.com"},
            {"type": "autonomous-system", "id": "autonomous-system--1", "number": 64501},
            {
                "type": "file",
                "id": "file--1",
                "name": "x.dll",
                "hashes": {"MD5": "d41d8cd98f00b204e9800998ecf8427e"},
            },
        ],
    }
    result = detect_and_parse("b.json", json.dumps(bundle))
    assert result is not None
    assert entity_set(result) == {
        ("ip", "192.0.2.9"),
        ("domain", "obs.example.com"),
        ("asn", "AS64501"),
        ("filename", "x.dll"),
        ("hash", "d41d8cd98f00b204e9800998ecf8427e"),
    }


def test_stix_marking_by_well_known_id_keeps_the_strictest() -> None:
    bundle = {
        "type": "bundle",
        "objects": [
            {
                "type": "indicator",
                "pattern": "[ipv4-addr:value = '192.0.2.1']",
                "object_marking_refs": ["marking-definition--34098fce-860f-48ae-8e50-ebd3cc5e41da"],
            },
            {
                "type": "indicator",
                "pattern": "[ipv4-addr:value = '192.0.2.2']",
                "object_marking_refs": ["marking-definition--f88d31f6-486f-44da-b317-01333bde0b82"],
            },
        ],
    }
    result = detect_and_parse("b.json", json.dumps(bundle))
    assert result is not None and result.tlp == "amber"


# --- MISP ---------------------------------------------------------------------------


def test_misp_entities_tlp_and_context() -> None:
    result = detect_and_parse("e.json", read("misp_event.json"))
    assert result is not None
    assert entity_set(result) == {
        ("ip", "192.0.2.44"),
        ("domain", "phish.example.com"),
        ("url", "http://phish.example.com/login"),
        ("hash", "fcde2b2edba56bf408601fb721fe9b5c338d10ee429ea04fae5511b68fbf8fb9"),
        ("email", "billing@phish.example.com"),
        ("cve", "CVE-2099-5555"),
        ("asn", "AS64500"),
        ("filename", "invoice.exe"),
        ("hash", SHA),
        ("filename", "stage2.dll"),
        ("hash", "d41d8cd98f00b204e9800998ecf8427e"),
        ("mitre", "T1566"),
    }
    assert result.tlp == "amber"
    assert result.title == "Example phishing wave"
    md = result.markdown
    assert "2024-04-02" in md and "threat level medium" in md
    plain = md.replace("\\", "")
    assert "mail relay; to_ids: yes" in plain
    assert "to_ids: no" in plain
    assert "object file" in md
    assert "free text is not an indicator" not in md
    assert "type:OSINT" in md.replace("\\", "")


def test_misp_response_wrapper_and_several_events() -> None:
    event = json.loads(read("misp_event.json"))
    doc = {"response": [event, {"Event": {"info": "Second", "Attribute": []}}]}
    result = detect_and_parse("e.json", json.dumps(doc))
    assert result is not None and result.format == "misp"
    assert "## Events" in result.markdown and "Second" in result.markdown
    assert detect_and_parse("e.json", json.dumps([event])) is not None


# --- IOC lists ----------------------------------------------------------------------


def test_csv_list_with_header_types_and_comments() -> None:
    result = detect_and_parse("i.csv", read("indicators.csv"))
    assert result is not None
    assert entity_set(result) == {
        ("ip", "192.0.2.10"),
        ("domain", "evil.example.org"),
        ("url", "http://evil.example.org/payload.bin"),
        ("hash", SHA),
        ("email", "bad.actor@evil.example.org"),
    }
    assert "scanner seen in March" in result.markdown
    assert "sender, spoofed" in result.markdown


def test_txt_list_with_comments_and_defanged_values() -> None:
    result = detect_and_parse("i.txt", read("indicators.txt"))
    assert result is not None
    assert entity_set(result) == {
        ("ip", "198.51.100.7"),
        ("ip", "203.0.113.77"),
        ("domain", "evil.example.net"),
        ("cve", "CVE-2099-4242"),
        ("hash", "d41d8cd98f00b204e9800998ecf8427e"),
    }
    # The visible text keeps the real values, so exact search works.
    assert "`evil.example.net`" in result.markdown
    assert "Fictional blocklist" in result.markdown


def test_list_without_header_and_with_type_column() -> None:
    text = "ip,192.0.2.1,first\ndomain,a.example.com\n192.0.2.2,note two\n"
    result = ioc_list.parse(text)
    assert result is not None
    assert entity_set(result) == {
        ("ip", "192.0.2.1"),
        ("domain", "a.example.com"),
        ("ip", "192.0.2.2"),
    }


# --- rendering and hygiene -----------------------------------------------------------


def test_clean_strips_controls_and_caps_length() -> None:
    assert base.clean("a\x00b\x1bc\u202ed\u200be") == "abcde"
    assert base.clean("x" * 1000, 50) == "x" * 50
    assert base.clean({"a": 1}) == "" and base.clean(None) == ""


def test_escape_neutralises_markdown() -> None:
    out = base.escape("# head [a](b) | `c` *d* <b>e</b>")
    for raw in ("[a](", "| ", "`c`", "<b>"):
        assert raw not in out.replace("\\|", "")
    assert base.escape("- item").startswith("\\-")
    assert base.escape("1. item").startswith("1\\.")


def test_values_in_code_spans_survive_pipes_and_backticks() -> None:
    cell = base.code("a|b`c")
    assert cell == "`a\\|b'c`"


# --- limits -------------------------------------------------------------------------


def test_nesting_depth_is_rejected() -> None:
    doc: Any = "x"
    for _ in range(base.MAX_DEPTH + 5):
        doc = {"k": doc}
    bundle = {"type": "bundle", "objects": [{"type": "note", "deep": doc}]}
    with pytest.raises(FormatError) as exc:
        detect_and_parse("b.json", json.dumps(bundle))
    assert exc.value.code == "structured_too_deep"


def test_absurd_nesting_is_rejected_without_crashing() -> None:
    text = "[" * 200_000 + "]" * 200_000
    with pytest.raises(FormatError) as exc:
        detect_and_parse("b.json", text)
    assert exc.value.code == "structured_too_deep"


def test_object_count_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "MAX_OBJECTS", 5)
    bundle = {"type": "bundle", "objects": [{"type": "note"}] * 6}
    with pytest.raises(FormatError) as exc:
        detect_and_parse("b.json", json.dumps(bundle))
    assert exc.value.code == "structured_too_large"


def test_node_count_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "MAX_NODES", 20)
    bundle = {"type": "bundle", "objects": [{"type": "note", "a": [1] * 30}]}
    with pytest.raises(FormatError) as exc:
        detect_and_parse("b.json", json.dumps(bundle))
    assert exc.value.code == "structured_too_large"


def test_oversized_json_file_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "MAX_INPUT_BYTES", 100)
    with pytest.raises(FormatError):
        detect_and_parse("b.json", read("stix_bundle.json"))
    # The same size as .txt prose is just text.
    assert detect_and_parse("b.txt", read("stix_bundle.json")) is None


def test_list_line_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "MAX_LINES", 3)
    text = "\n".join(f"192.0.2.{i}" for i in range(1, 6))
    with pytest.raises(FormatError):
        ioc_list.parse(text)


def test_extraction_reports_format_errors_with_the_extraction_style() -> None:
    bundle = {"type": "bundle", "objects": [{"type": "note", "deep": {"a": {"b": 1}}}]}
    assert extraction.extract("b.json", json.dumps(bundle).encode()).structured is not None
    deep: Any = "x"
    for _ in range(40):
        deep = [deep]
    with pytest.raises(extraction.ExtractionError) as exc:
        extraction.extract("b.json", json.dumps({"type": "bundle", "objects": [deep]}).encode())
    assert exc.value.code == "structured_too_deep"


def test_json_and_csv_that_are_not_indicator_files_are_still_refused() -> None:
    for name, text in (("ordinary.json", "ordinary.json"), ("prose.csv", "prose.csv")):
        with pytest.raises(extraction.ExtractionError) as exc:
            extraction.extract(name, read(text).encode())
        assert exc.value.code == "unsupported_file_type"


def test_misp_and_stix_helpers_reject_non_matching_data() -> None:
    assert not stix.looks_like({"type": "bundle"})
    assert not misp.looks_like({"Event": "x"})
    assert not misp.looks_like([])


# --- TLP markings in free text ---------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "level"),
    [
        ("TLP:RED", "red"),
        ("tlp : green", "green"),
        ("TLP:\u00a0RED", "red"),
        ("TLP\n:\n RED", "red"),
        ("**TLP:** RED", "red"),
        ("**TLP**: _RED_", "red"),
        ("__TLP:RED__", "red"),
        ("[TLP:`RED`]", "red"),
        ("TLP:\u200bRED", "red"),
        ("TLP\uff1aRED", "red"),
        ("TLP:WHITE", "clear"),
        ("TLP:AMBER", "amber"),
        ("TLP:AMBER, strict handling", "amber"),
        ("TLP:AMBER strictly for us", "amber"),
        *((f"TLP:AMBER{s}STRICT", "amber_strict") for s in ("+", "-", "_", " ", " + ", "\u00a0")),
        ("**TLP:** **AMBER**+**STRICT**", "amber_strict"),
        ("TLP:CLEAR then TLP:GREEN", "green"),
        ("TLP:REDACTED", None),
        ("XTLP:RED", None),
        ("TLP RED", None),
        ("TLP:" + " " * 50_000 + "x", None),
    ],
)
def test_marked_tlp(text: str, level: str | None) -> None:
    assert base.marked_tlp(text) == level


def test_markings_in_json_do_not_join_strings() -> None:
    assert base.read_markings_in_json(["TLP:", "RED"]).level is None
    assert base.read_markings_in_json({"a": [{"TLP:RED": 1}]}).level == "red"
