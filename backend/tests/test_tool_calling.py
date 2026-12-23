"""Tool calling in the four adapters, against canned HTTP responses. No network."""

import base64
import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from magi.balthasar.adapters import claude, gemini, openai_api, openai_compatible
from magi.balthasar.dispatch import dispatch
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    TOOLS_UNSUPPORTED,
    ChatMessage,
    ChatRequest,
    Done,
    Provider,
    ProviderError,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
)
from tests.fake_provider import FakeProvider
from tests.sdk_mock import (
    Handler,
    body_of,
    claude_blocks,
    claude_stream,
    gemini_chunk,
    gemini_parts,
    gemini_stream,
    json_response,
    mock_transport,
    openai_stream,
    openai_tool_stream,
)
from tests.test_adapter_gemini import FakeCredentials
from tests.test_adapter_gemini import config as gemini_config

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {"q": {"type": "string"}},
    "required": ["q"],
}
TOOL = ToolSpec("lookup", "Look something up.", SCHEMA)
REQUEST = ChatRequest("m1", None, [ChatMessage("user", "Hi")], 256, tools=(TOOL,))
RESULTS = (ToolResult("A", "lookup", "found"), ToolResult("B", "lookup", "no", is_error=True))


def config(kind: str) -> ResolvedProvider:
    return ResolvedProvider(
        id="p",
        kind=kind,
        display_name="P",
        enabled=True,
        settings={},
        updated_at=None,
        key_source="database",
        api_key=SecretStr("sk-test"),
        base_url=SecretStr("http://local.test:1") if kind == "openai_compatible" else None,
    )


def build(kind: str, handler: Handler) -> Provider:
    transport = mock_transport(handler)
    if kind == "claude":
        return claude.factory(transport)(config(kind))
    if kind == "openai":
        return openai_api.factory(transport)(config(kind))
    if kind == "gemini":
        return gemini.factory(transport, FakeCredentials())(gemini_config())
    return openai_compatible.factory(transport)(config(kind))


async def run(kind: str, handler: Handler, request: ChatRequest = REQUEST) -> list[StreamEvent]:
    return [e async for e in dispatch(build(kind, handler), "p", request)]


def recording(*responses: httpx2.Response) -> tuple[list[dict[str, Any]], Handler]:
    bodies: list[dict[str, Any]] = []
    queue = list(responses)

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(body_of(request))
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return bodies, handle


def done_of(events: list[StreamEvent]) -> Done:
    done = events[-1]
    assert isinstance(done, Done)
    return done


def calls_of(events: list[StreamEvent]) -> list[ToolCall]:
    return [e for e in events if isinstance(e, ToolCall)]


def answered(events: list[StreamEvent]) -> ChatRequest:
    """The next request of a loop: the assistant turn as received, then the results."""
    calls = calls_of(events)
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    results = tuple(
        ToolResult(c.id, c.name, r.content, r.is_error)
        for c, r in zip(calls, RESULTS, strict=False)
    )
    return ChatRequest(
        "m1",
        None,
        [
            *REQUEST.messages,
            ChatMessage(
                "assistant", text, tool_calls=tuple(calls), payload=done_of(events).payload
            ),
            ChatMessage("user", "", tool_results=results),
        ],
        256,
        tools=(TOOL,),
    )


@pytest.mark.parametrize("name", ["", "a b", "a.b", "x" * 65, "caf\u00e9"])
def test_tool_names_are_checked(name: str) -> None:
    with pytest.raises(ValueError, match="tool name"):
        ToolSpec(name, "d", SCHEMA)


# --- Claude --------------------------------------------------------------------------


def text_block(*parts: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return {"type": "text", "text": ""}, [{"type": "text_delta", "text": p} for p in parts]


def use_block(call_id: str, *fragments: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    block = {"type": "tool_use", "id": call_id, "name": "lookup", "input": {}}
    return block, [{"type": "input_json_delta", "partial_json": f} for f in fragments]


THINKING: tuple[dict[str, Any], list[dict[str, Any]]] = (
    {"type": "thinking", "thinking": "", "signature": ""},
    [
        {"type": "thinking_delta", "thinking": "hmm"},
        {"type": "signature_delta", "signature": "SIG"},
    ],
)


async def test_claude_streams_calls_and_takes_the_results_back() -> None:
    redacted: tuple[dict[str, Any], list[dict[str, Any]]] = (
        {"type": "redacted_thinking", "data": "HIDDEN"},
        [],
    )
    bodies, handle = recording(
        claude_blocks(
            THINKING,
            redacted,
            text_block("Let me ", "look."),
            use_block("A", '{"q": ', '"one"}'),
            text_block("And:"),
            use_block("B", '{"q":"two"}'),
        ),
        claude_stream(["ok"]),
    )
    events = await run("claude", handle)
    assert events[:-1] == [
        TextDelta("Let me "),
        TextDelta("look."),
        ToolCall("A", "lookup", {"q": "one"}),
        TextDelta("And:"),
        ToolCall("B", "lookup", {"q": "two"}),
        Usage(12, 30, 9),
    ]
    assert done_of(events).stop_reason == "tool_use"
    assert "SIG" not in repr(events) and "HIDDEN" not in repr(events)
    assert bodies[0]["tools"] == [
        {"name": "lookup", "description": "Look something up.", "input_schema": SCHEMA}
    ]
    assert bodies[0]["tool_choice"] == {"type": "auto"}

    await run("claude", handle, answered(events))
    assert bodies[1]["messages"] == [
        {"role": "user", "content": "Hi"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "hmm", "signature": "SIG"},
                {"type": "redacted_thinking", "data": "HIDDEN"},
                {"type": "text", "text": "Let me look."},
                {"type": "tool_use", "id": "A", "name": "lookup", "input": {"q": "one"}},
                {"type": "text", "text": "And:"},
                {"type": "tool_use", "id": "B", "name": "lookup", "input": {"q": "two"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "A", "content": "found"},
                {"type": "tool_result", "tool_use_id": "B", "content": "no", "is_error": True},
            ],
        },
    ]


async def test_claude_builds_a_turn_without_a_payload() -> None:
    bodies, handle = recording(claude_stream(["ok"]))
    turn = ChatMessage("assistant", "t", tool_calls=(ToolCall("A", "lookup", {"q": "x"}),))
    await run(
        "claude",
        handle,
        ChatRequest("m1", None, [ChatMessage("user", "Hi"), turn], 9, tools=(TOOL,)),
    )
    assert bodies[0]["messages"][1]["content"] == [
        {"type": "text", "text": "t"},
        {"type": "tool_use", "id": "A", "name": "lookup", "input": {"q": "x"}},
    ]


@pytest.mark.parametrize(
    ("stop", "expected"), [("tool_use", "tool_use"), ("max_tokens", "max_tokens")]
)
async def test_claude_reports_arguments_that_are_not_json(stop: str, expected: str) -> None:
    _, handle = recording(claude_blocks(use_block("A", '{"q": '), stop_reason=stop))
    events = await run("claude", handle)
    assert calls_of(events) == [ToolCall("A", "lookup", {}, '{"q": ')]
    assert done_of(events).stop_reason == expected


# --- OpenAI and compatible servers ---------------------------------------------------


def fragment(
    index: int, arguments: str, call_id: str | None = None, name: str | None = None
) -> dict[str, Any]:
    function = {"arguments": arguments} | ({"name": name} if name else {})
    call: dict[str, Any] = {"index": index, "function": function}
    if call_id:
        call |= {"id": call_id, "type": "function"}
    return {"tool_calls": [call]}


@pytest.mark.parametrize("kind", ["openai", "openai_compatible"])
async def test_chat_completions_calls_and_results(kind: str) -> None:
    bodies, handle = recording(
        openai_tool_stream(
            {"content": "Let me look."},
            fragment(0, '{"q": ', "A", "lookup"),
            fragment(0, '"one"}'),
            {"content": " And:"},
            fragment(1, "not json", "B", "lookup"),
            finish="stop",  # some servers say so although they made calls
        ),
        openai_stream(["ok"]),
    )
    events = await run(kind, handle)
    assert events[:-1] == [
        TextDelta("Let me look."),
        TextDelta(" And:"),
        ToolCall("A", "lookup", {"q": "one"}),
        ToolCall("B", "lookup", {}, "not json"),
        Usage(12, 30, 9),
    ]
    assert done_of(events).stop_reason == "tool_use"
    function = {"name": "lookup", "description": "Look something up.", "parameters": SCHEMA}
    assert bodies[0]["tools"] == [{"type": "function", "function": function}]
    assert bodies[0]["tool_choice"] == "auto"

    await run(kind, handle, answered(events))

    def call(call_id: str, arguments: str) -> dict[str, Any]:
        made = {"name": "lookup", "arguments": arguments}
        return {"id": call_id, "type": "function", "function": made}

    assert bodies[1]["messages"] == [
        {"role": "user", "content": "Hi"},
        {
            "role": "assistant",
            "content": "Let me look. And:",
            "tool_calls": [call("A", '{"q": "one"}'), call("B", "{}")],
        },
        {"role": "tool", "tool_call_id": "A", "content": "found"},
        {"role": "tool", "tool_call_id": "B", "content": "Error: no"},
    ]


async def test_a_server_that_reuses_the_index_or_omits_ids_gives_distinct_calls() -> None:
    _, handle = recording(
        openai_tool_stream(
            fragment(0, '{"q":"1"}', "A", "lookup"),
            fragment(0, '{"q":"2"}', "B", "lookup"),
            fragment(1, "", name="lookup"),
        )
    )
    calls = calls_of(await run("openai_compatible", handle))
    assert [c.arguments for c in calls] == [{"q": "1"}, {"q": "2"}, {}]
    assert [c.id for c in calls[:2]] == ["A", "B"]
    assert calls[2].id.startswith("magi_call_")


async def test_a_local_server_gets_no_tools_when_they_are_not_to_be_called() -> None:
    bodies, handle = recording(openai_stream(["x"]))
    request = ChatRequest("m1", None, REQUEST.messages, 9, tools=(TOOL,), tool_choice="none")
    await run("openai_compatible", handle, request)
    assert "tools" not in bodies[0] and "tool_choice" not in bodies[0]


async def test_openai_switches_reasoning_off_when_tools_require_it() -> None:
    refusal = json_response(
        {"error": {"message": "Function tools with reasoning_effort are not supported"}}, 400
    )
    bodies, handle = recording(refusal, openai_tool_stream(fragment(0, "{}", "A", "lookup")))
    events = await run("openai", handle)
    assert [b.get("reasoning_effort") for b in bodies] == [None, "none"]
    assert bodies[1]["tools"] == bodies[0]["tools"]
    assert calls_of(events) == [ToolCall("A", "lookup", {})]


# --- Gemini --------------------------------------------------------------------------


async def test_gemini_calls_and_results() -> None:
    signature = base64.b64encode(b"SIGNATURE").decode()
    first = {
        "functionCall": {"name": "lookup", "args": {"q": "one"}},
        "thoughtSignature": signature,
    }
    second = {"functionCall": {"id": "B", "name": "lookup", "args": {"q": "two"}}}
    bodies: list[dict[str, Any]] = []
    answers = [
        gemini_stream(
            gemini_parts({"text": "Let me look."}, first),
            gemini_parts(
                second,
                finish="STOP",
                usage={
                    "promptTokenCount": 12,
                    "candidatesTokenCount": 21,
                    "thoughtsTokenCount": 9,
                },
            ),
        ),
        gemini_stream(gemini_chunk("ok", finish="STOP")),
    ]

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return answers.pop(0)

    events = await run("gemini", handle)
    calls = calls_of(events)
    assert events[0] == TextDelta("Let me look.")
    assert [c.arguments for c in calls] == [{"q": "one"}, {"q": "two"}]
    assert calls[0].id.startswith("magi_call_") and calls[1].id == "B"
    assert events[-2] == Usage(12, 30, 9)
    assert done_of(events).stop_reason == "tool_use"
    declared = {k: v for k, v in SCHEMA.items() if k != "$schema"}
    assert bodies[0]["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "lookup",
                    "description": "Look something up.",
                    "parameters_json_schema": declared,  # the SDK sends the proto field name
                }
            ]
        }
    ]
    assert bodies[0]["toolConfig"] == {"functionCallingConfig": {"mode": "AUTO"}}
    # The payload is JSON-serializable, so a paused turn can be kept.
    payload = done_of(events).payload
    assert payload is not None and json.dumps(payload.data)

    await run("gemini", handle, answered(events))
    assert bodies[1]["contents"] == [
        {"role": "user", "parts": [{"text": "Hi"}]},
        {"role": "model", "parts": [{"text": "Let me look."}, first, second]},
        {
            "role": "user",
            "parts": [
                {"functionResponse": {"name": "lookup", "response": {"output": "found"}}},
                {"functionResponse": {"id": "B", "name": "lookup", "response": {"error": "no"}}},
            ],
        },
    ]


async def test_gemini_marks_calls_it_did_not_sign() -> None:
    bodies, handle = recording(gemini_stream(gemini_chunk("ok", finish="STOP")))
    turn = ChatMessage("assistant", "", tool_calls=(ToolCall("A", "lookup", {"q": "x"}),))
    await run(
        "gemini",
        handle,
        ChatRequest("m1", None, [ChatMessage("user", "Hi"), turn], 9, tools=(TOOL,)),
    )
    part = bodies[0]["contents"][1]["parts"][0]
    assert part["functionCall"] == {"id": "A", "name": "lookup", "args": {"q": "x"}}
    assert base64.urlsafe_b64decode(part["thoughtSignature"]) == gemini.SKIP_SIGNATURE


async def test_gemini_malformed_call_is_not_a_tool_stop() -> None:
    _, handle = recording(gemini_stream(gemini_chunk(finish="MALFORMED_FUNCTION_CALL")))
    events = await run("gemini", handle)
    assert not calls_of(events)
    assert done_of(events).stop_reason == "other"


# --- refusals and regressions --------------------------------------------------------

KINDS = ["claude", "openai", "openai_compatible", "gemini"]


@pytest.mark.parametrize("kind", KINDS)
async def test_a_model_that_refuses_tools_says_so(kind: str) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        message = "registry.test/secret-host does not support tools"
        error = {"type": "invalid_request_error", "message": message, "code": 400}
        return json_response({"type": "error", "error": error}, 400)

    with pytest.raises(ProviderError) as caught:
        await run(kind, handle)
    assert caught.value.code == TOOLS_UNSUPPORTED and caught.value.kind == "bad_request"
    assert "secret-host" not in caught.value.message

    # Without tools the same refusal is an ordinary bad request.
    with pytest.raises(ProviderError) as caught:
        await run(kind, handle, ChatRequest("m1", None, REQUEST.messages, 9))
    assert caught.value.code is None


Stream = Callable[[], httpx2.Response]
PLAIN: dict[str, Stream] = {
    "claude": lambda: claude_stream(["x"]),
    "openai": lambda: openai_stream(["x"]),
    "openai_compatible": lambda: openai_stream(["x"]),
    "gemini": lambda: gemini_stream(gemini_chunk("x", finish="STOP")),
}


@pytest.mark.parametrize("kind", KINDS)
async def test_requests_without_tools_carry_nothing_about_them(kind: str) -> None:
    bodies, handle = recording(PLAIN[kind]())
    events = await run(kind, handle, ChatRequest("m1", None, REQUEST.messages, 9))
    assert done_of(events) == Done("end_turn", None)
    assert not {"tools", "tool_choice", "toolConfig"} & bodies[0].keys()


async def test_models_are_listed_with_tool_support() -> None:
    def listing(request: httpx2.Request) -> httpx2.Response:
        ids = ["gpt-x", "chatgpt-x"]
        data = [{"id": i, "object": "model", "created": 1, "owned_by": "t"} for i in ids]
        return json_response({"object": "list", "data": data})

    async def tools(kind: str) -> list[bool | None]:
        return [m.tools for m in await build(kind, listing).list_models()]

    assert await tools("openai") == [True, False]
    assert await tools("openai_compatible") == [None, None]


# --- the scripted provider -----------------------------------------------------------


async def test_the_fake_provider_scripts_a_tool_loop() -> None:
    call = ToolCall("c1", "lookup", {"q": "x"})
    fake = FakeProvider(turns=[["Looking. ", call], "Done"])
    first = [e async for e in fake.stream(REQUEST)]
    second = [e async for e in fake.stream(answered(first))]
    assert calls_of(first) == [call] and done_of(first).stop_reason == "tool_use"
    assert second[0] == TextDelta("Done") and done_of(second).stop_reason == "end_turn"
    sent_back = fake.requests[1].messages[1].payload
    assert sent_back is not None and sent_back.data == 0
