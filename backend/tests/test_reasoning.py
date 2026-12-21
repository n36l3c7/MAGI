"""Reasoning blocks never reach the answer: the stripper and the OpenAI-compatible adapter."""

import itertools
import json
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from magi.balthasar.adapters import openai_compatible
from magi.balthasar.adapters._reasoning import MAX_HELD, STRAY_CLOSE_WINDOW, Fed, ReasoningStripper
from magi.balthasar.dispatch import dispatch
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import ChatMessage, ChatRequest, Done, TextDelta, TextReset
from tests.sdk_mock import _chunk, mock_transport, sse

REQUEST = ChatRequest("m1", None, [ChatMessage("user", "q")], 100)


def strip(chunks: list[str]) -> str:
    """The final text, as a consumer sees it: a reset discards what came before."""
    stripper = ReasoningStripper()
    parts: list[str] = []
    for chunk in chunks:
        fed = stripper.feed(chunk)
        if fed.reset:
            parts.clear()
        parts.append(fed.text)
    return "".join(parts) + stripper.finish()


def split_everywhere(text: str) -> list[list[str]]:
    """Every way of cutting ``text`` into two or three deltas, plus one char at a time."""
    cuts: list[list[str]] = [list(text)]
    for i in range(len(text) + 1):
        cuts.append([text[:i], text[i:]])
    for i, j in itertools.combinations(range(len(text) + 1), 2):
        cuts.append([text[:i], text[i:j], text[j:]])
    return cuts


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<think>why</think>Answer", "Answer"),
        ("<think>why</think>\n\nAnswer", "Answer"),
        ("  \n<think>a\nb</think>\nAnswer here", "Answer here"),
        ("Before<think>x</think> after", "Before<think>x</think> after"),
        ("<think>a</think>  <think>b</think>Answer", "Answer"),
        ("<THINK>x</Think>Answer", "Answer"),
        ("<think>a</think>One<think>b</think> Two", "One<think>b</think> Two"),
        ("No reasoning at all", "No reasoning at all"),
        ("a < b and c > d", "a < b and c > d"),
        ("<thin", "<thin"),
        ("tail <", "tail <"),
        ("<think>never closed", ""),
        ("Done.<think>unclosed reasoning", "Done.<think>unclosed reasoning"),
        ("stray</think>text", "text"),
        ("</think>text", "text"),
        ("plan the reply</think>\n\nHello [S1]", "Hello [S1]"),
        ("plan</think>\n\nSee </think> and <think>", "See </think> and <think>"),
        ("<think>a</think>tail </think> <think>", "tail </think> <think>"),
        ("x <think>quoted</think> </think>", "x <think>quoted</think> </think>"),
        ("<think>never closed</think", ""),
        ("<think>a</think>tail </think>", "tail </think>"),
    ],
)
def test_strips_blocks_whatever_the_delta_boundaries(raw: str, expected: str) -> None:
    for chunks in split_everywhere(raw):
        assert strip(chunks) == expected, chunks


def test_a_stray_close_is_reported_once_as_a_reset() -> None:
    stripper = ReasoningStripper()
    first = stripper.feed("plan the reply")
    assert first.text == "plan the reply" and not first.reset
    fed = stripper.feed("</think>\n\nAnswer")
    assert fed.reset and fed.text == "Answer"
    later = stripper.feed(" more </think> text")
    assert not later.reset and later.text == " more </think> text"


def test_a_stray_close_past_the_window_passes_through() -> None:
    raw = "x" * (STRAY_CLOSE_WINDOW + 50) + "</think>tail"
    cuts = [STRAY_CLOSE_WINDOW + k for k in range(-12, 62)] + [100, 4000]
    for cut in cuts:
        assert strip([raw[:cut], raw[cut:]]) == raw, cut
    inside = "x" * (STRAY_CLOSE_WINDOW - 10) + "</think>tail"
    for cut in [STRAY_CLOSE_WINDOW - 14 + k for k in range(0, 12)]:
        assert strip([inside[:cut], inside[cut:]]) == "tail", cut


def test_a_long_block_is_never_buffered() -> None:
    stripper = ReasoningStripper()
    assert stripper.feed("<think>").text == ""
    for _ in range(2000):
        assert stripper.feed("x" * 500).text == ""
        assert len(stripper._held) <= MAX_HELD
    assert stripper.feed("</think>done").text == "done"


def test_text_after_the_first_visible_character_is_untouched() -> None:
    stripper = ReasoningStripper()
    assert stripper.feed("hello ") == Fed("hello ")
    assert stripper.feed("<think>kept</think>") == Fed("<think>kept</think>")
    assert stripper.finish() == ""


# --- through the adapter -----------------------------------------------------------------


def provider(
    frames: list[dict[str, Any]], *, strip_reasoning: bool | None = None
) -> openai_compatible.OpenAICompatibleProvider:
    settings = {} if strip_reasoning is None else {"strip_reasoning": strip_reasoning}
    cfg = ResolvedProvider(
        id="local",
        kind="openai_compatible",
        display_name="L",
        enabled=True,
        settings=settings,
        updated_at=None,
        key_source=None,
        base_url=SecretStr("http://ollama.test:11434"),
    )

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = [(None, f) for f in frames] + [(None, "[DONE]")]
        return sse(*body)

    built = openai_compatible.factory(mock_transport(handle))(cfg)
    assert isinstance(built, openai_compatible.OpenAICompatibleProvider)
    return built


async def answer(p: openai_compatible.OpenAICompatibleProvider) -> str:
    events = [e async for e in dispatch(p, "local", REQUEST)]
    assert isinstance(events[-1], Done)
    parts: list[str] = []
    for e in events:
        if isinstance(e, TextReset):
            parts.clear()
        elif isinstance(e, TextDelta):
            parts.append(e.text)
    return "".join(parts)


def delta_frames(*deltas: dict[str, Any]) -> list[dict[str, Any]]:
    frames = [_chunk(d) for d in deltas]
    frames.append(_chunk({}, "stop"))
    return frames


async def test_adapter_drops_think_blocks_split_across_deltas() -> None:
    frames = delta_frames(
        {"content": "<th"}, {"content": "ink>plan the "}, {"content": "reply</thi"},
        {"content": "nk>\n\nHel"}, {"content": "lo"},
    )  # fmt: skip
    assert await answer(provider(frames)) == "Hello"


async def test_adapter_resets_on_an_unopened_reasoning_block() -> None:
    sample = "Plan: isolate the host [S1]</think>\n\nIsolate the host [S1]."
    for i in range(len(sample) + 1):
        frames = delta_frames({"content": sample[:i]}, {"content": sample[i:]})
        p = provider(frames)
        events = [e async for e in dispatch(p, "local", REQUEST)]
        assert sum(isinstance(e, TextReset) for e in events) == 1, i
        assert await answer(provider(frames)) == "Isolate the host [S1].", i


async def test_adapter_never_resets_without_the_setting() -> None:
    frames = delta_frames({"content": "plan</think>Answer"})
    p = provider(frames, strip_reasoning=False)
    events = [e async for e in dispatch(p, "local", REQUEST)]
    assert not any(isinstance(e, TextReset) for e in events)
    assert await answer(provider(frames, strip_reasoning=False)) == "plan</think>Answer"


async def test_adapter_asks_for_no_reasoning_and_retries_when_the_server_rejects_it() -> None:
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx2.Response(400, json={"error": {"message": "unknown field"}})
        return sse((None, _chunk({"content": "ok"})), (None, _chunk({}, "stop")), (None, "[DONE]"))

    cfg = ResolvedProvider(
        id="local",
        kind="openai_compatible",
        display_name="L",
        enabled=True,
        settings={},
        updated_at=None,
        key_source=None,
        base_url=SecretStr("http://ollama.test:11434"),
    )
    built = openai_compatible.factory(mock_transport(handle))(cfg)
    events = [e async for e in dispatch(built, "local", REQUEST)]
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["ok"]
    assert [("reasoning_effort" in b) for b in bodies] == [True, False]


async def test_adapter_ignores_separate_reasoning_fields() -> None:
    frames = delta_frames(
        {"reasoning_content": "secret thoughts"},
        {"reasoning": "more secret thoughts"},
        {"content": "Visible", "reasoning_content": "again"},
    )
    result = await answer(provider(frames))
    assert result == "Visible"
    assert "secret" not in result


async def test_adapter_with_only_reasoning_yields_no_text_but_still_finishes() -> None:
    frames = delta_frames({"content": "<think>only thoughts"})
    p = provider(frames)
    events = [e async for e in dispatch(p, "local", REQUEST)]
    assert events == [Done("end_turn")]


async def test_strip_reasoning_can_be_switched_off_but_fields_stay_ignored() -> None:
    frames = delta_frames({"reasoning_content": "hidden"}, {"content": "<think>x</think>Hi"})
    assert await answer(provider(frames, strip_reasoning=False)) == "<think>x</think>Hi"


async def test_nothing_is_lost_when_the_stream_looks_like_a_tag_but_is_not() -> None:
    frames = delta_frames({"content": "if a <"}, {"content": " b"})
    assert await answer(provider(frames)) == "if a < b"


def test_the_setting_defaults_to_on() -> None:
    from magi.balthasar import provider_settings

    assert provider_settings.strip_reasoning_enabled({}) is True
    assert provider_settings.strip_reasoning_enabled({"strip_reasoning": False}) is False
    assert json.dumps(provider_settings.validate_settings("openai_compatible", {})) == "{}"
