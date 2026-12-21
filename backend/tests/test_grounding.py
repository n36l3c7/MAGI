"""Grounding of an answer, computed from its text (pure)."""

import pytest

from magi.orchestrator import prompt
from magi.orchestrator.grounding import SUBSTANTIVE_CHARS, grounding_of, plain

LONG_EN = (
    "Kerberoasting requests service tickets encrypted with RC4 for accounts that have a "
    "service principal name, then cracks them offline to recover the password."
)
LONG_EN_2 = (
    "Investigate the host that issued the burst of requests, check which accounts it "
    "asked for and whether any of them changed their password in the last days."
)
LONG_IT = (
    "Il kerberoasting richiede ticket di servizio cifrati con RC4 per gli account che "
    "hanno un service principal name e li decifra offline per recuperare la password."
)
LONG_IT_2 = (
    "Bisogna analizzare l'host che ha generato la raffica di richieste, controllare quali "
    "account sono stati interrogati e se qualcuno ha cambiato password di recente."
)
CODE = (
    "```powershell\n"
    "Get-WinEvent -FilterHashtable @{LogName='Security'; Id=4769} | Where-Object "
    "{ $_.Properties[5].Value -eq '0x17' } | Select-Object TimeCreated, Message\n"
    "```"
)


def test_fixtures_are_substantive() -> None:
    for text in (LONG_EN, LONG_EN_2, LONG_IT, LONG_IT_2):
        assert len(plain(text)) >= SUBSTANTIVE_CHARS


@pytest.mark.parametrize(
    ("answer", "valid", "expected"),
    [
        # Every substantive paragraph cites.
        (f"{LONG_EN} [S1]\n\n{LONG_EN_2} [S2]", ["S1", "S2"], "sourced"),
        (f"{LONG_IT} [S1]\n\n{LONG_IT_2} [S1, S2].", ["S1", "S2"], "sourced"),
        # A short uncited paragraph does not count.
        (f"{LONG_EN} [S1]\n\nIn short: watch 4769.", ["S1"], "sourced"),
        # One substantive paragraph without a citation.
        (f"{LONG_EN} [S1]\n\n{LONG_EN_2}", ["S1"], "partial"),
        (f"{LONG_IT}\n\n{LONG_IT_2} [S2]", ["S2"], "partial"),
        # No valid citation at all.
        (f"{LONG_EN}\n\n{LONG_EN_2}", [], "none"),
        ("Short answer without sources.", [], "none"),
        (f"{LONG_EN} [S1]", [], "none"),  # S1 was not in the context sent
        # A code block counts as one paragraph.
        (f"{LONG_EN} [S1]\n\n{CODE}", ["S1"], "partial"),
        # ... unless the paragraph introducing it cites.
        (f"Run this query on the domain controllers [S1]:\n\n{CODE}", ["S1"], "sourced"),
        (f"Run this query on the domain controllers [S1]:\n{CODE}", ["S1"], "sourced"),
        # A table is one paragraph.
        (
            f"{LONG_EN} [S1]\n\n| Event | Meaning |\n|---|---|\n"
            "| 4769 | A Kerberos service ticket was requested by an account on the domain "
            "controller for a service principal name |",
            ["S1"],
            "partial",
        ),
        # A list with one citation, introduced by a paragraph: the group is covered.
        (
            f"The runbook lists these steps:\n\n- {LONG_EN} [S1]\n- {LONG_EN_2}",
            ["S1"],
            "sourced",
        ),
        # The same list without an introduction: each item stands alone.
        (f"- {LONG_EN} [S1]\n- {LONG_EN_2}", ["S1"], "partial"),
        (f"1. {LONG_IT} [S1]\n2. {LONG_IT_2} [S1]", ["S1"], "sourced"),
        # A refusal / missing-information statement is not counted against the answer.
        (
            f"{LONG_EN} [S1]\n\nThe reference material does not mention which accounts were "
            "targeted in the incident of last week, nor the time window of the attack seen.",
            ["S1"],
            "sourced",
        ),
        (
            f"{LONG_IT} [S1]\n\nIl materiale di riferimento non riporta quali account siano "
            "stati presi di mira durante l'incidente della settimana scorsa né la finestra.",
            ["S1"],
            "sourced",
        ),
        (
            f"{LONG_IT} [S1]\n\nNessuna informazione è disponibile nelle fonti sul periodo "
            "esatto dell'attacco o sugli host coinvolti oltre al controller di dominio.",
            ["S1"],
            "sourced",
        ),
        # A list of sources and a courtesy line do not count either.
        (
            f"{LONG_EN} [S1]\n\nSources: Kerberoasting runbook, Active Directory hardening "
            "guide, Incident report 2026-114, Detection engineering notes, Event IDs list.",
            ["S1"],
            "sourced",
        ),
        (
            f"{LONG_IT} [S1]\n\nSpero che sia utile: fammi sapere se vuoi approfondire uno "
            "dei passaggi o se ti servono le query per un altro sistema di raccolta log.",
            ["S1"],
            "sourced",
        ),
        # Markdown and labels do not make a short paragraph substantive.
        (f"{LONG_EN} [S1]\n\n**Note:** [S9] `4769` _only_.", ["S1"], "sourced"),
        # Headings are short paragraphs.
        (f"## Detection\n\n{LONG_EN} [S1]", ["S1"], "sourced"),
    ],
)
def test_grounding_of(answer: str, valid: list[str], expected: str) -> None:
    assert grounding_of(answer, valid) == expected


def test_grounding_uses_the_parser_labels() -> None:
    answer = f"{LONG_EN} [S1]\n\n{LONG_EN_2} [S7]"
    # S7 was not in the context: its paragraph is uncited.
    valid = prompt.parse_citations(answer, ["S1", "S2"])
    assert valid == ["S1"]
    assert grounding_of(answer, valid) == "partial"
    assert grounding_of(answer, prompt.parse_citations(answer, ["S1", "S7"])) == "sourced"


def test_unterminated_code_fence_is_one_paragraph() -> None:
    answer = f"{LONG_EN} [S1]\n\n```\n{LONG_EN_2}\n\n{LONG_IT}"
    assert grounding_of(answer, ["S1"]) == "partial"
    assert grounding_of(f"See [S1]:\n```\n{LONG_EN_2}", ["S1"]) == "sourced"
