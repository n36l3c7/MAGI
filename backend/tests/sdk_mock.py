"""Canned provider responses served through ``httpx2.MockTransport``.

Both SDKs accept an ``http_client``; handing them one backed by these handlers
exercises the real adapter and SDK code without any network.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx2

Handler = Callable[[httpx2.Request], httpx2.Response]

SSE_HEADERS = {"content-type": "text/event-stream"}
# Keeps the SDK's retry back-off negligible in tests.
FAST_RETRY = {"retry-after-ms": "1"}


def mock_transport(handler: Handler) -> httpx2.MockTransport:
    return httpx2.MockTransport(handler)


def sse(*frames: tuple[str | None, Any]) -> httpx2.Response:
    body = ""
    for name, data in frames:
        if name:
            body += f"event: {name}\n"
        body += f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n"
    return httpx2.Response(200, headers=SSE_HEADERS, content=body.encode())


def json_response(
    payload: Any, status: int = 200, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return httpx2.Response(status, json=payload, headers=headers)


def body_of(request: httpx2.Request) -> dict[str, Any]:
    return json.loads(request.content)  # type: ignore[no-any-return]


# --- Anthropic -----------------------------------------------------------------------


def claude_stream(
    deltas: list[str], *, stop_reason: str = "end_turn", input_tokens: int = 12, output: int = 7
) -> httpx2.Response:
    frames: list[tuple[str | None, Any]] = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-test",
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": input_tokens, "output_tokens": 1},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
    ]
    frames += [
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": text},
            },
        )
        for text in deltas
    ]
    frames += [
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": output},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return sse(*frames)


def claude_blocks(
    *blocks: tuple[dict[str, Any], list[dict[str, Any]]], stop_reason: str = "tool_use"
) -> httpx2.Response:
    """A stream of content blocks, each the block as it starts and its deltas."""
    message: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 1},
    }
    events: list[dict[str, Any]] = [{"type": "message_start", "message": message}]
    for index, (block, deltas) in enumerate(blocks):
        events.append({"type": "content_block_start", "index": index, "content_block": block})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 30, "output_tokens_details": {"thinking_tokens": 9}},
        }
    )
    events.append({"type": "message_stop"})
    return sse(*((e["type"], e) for e in events))


def claude_model(model_id: str, name: str, context: int | None = 200000) -> dict[str, Any]:
    return {
        "type": "model",
        "id": model_id,
        "display_name": name,
        "created_at": "2025-01-01T00:00:00Z",
        "max_input_tokens": context,
        "max_tokens": 64000,
    }


def claude_models_page(models: list[dict[str, Any]], *, has_more: bool = False) -> dict[str, Any]:
    return {
        "data": models,
        "has_more": has_more,
        "first_id": models[0]["id"] if models else None,
        "last_id": models[-1]["id"] if models else None,
    }


# --- OpenAI-compatible ---------------------------------------------------------------


def _chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "llama3",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def openai_stream(
    deltas: list[str], *, finish: str = "stop", usage: tuple[int, int] | None = (12, 7)
) -> httpx2.Response:
    frames: list[tuple[str | None, Any]] = [(None, _chunk({"role": "assistant", "content": ""}))]
    frames += [(None, _chunk({"content": text})) for text in deltas]
    frames.append((None, _chunk({}, finish)))
    if usage is not None:
        frames.append(
            (
                None,
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "llama3",
                    "choices": [],
                    "usage": {
                        "prompt_tokens": usage[0],
                        "completion_tokens": usage[1],
                        "total_tokens": sum(usage),
                    },
                },
            )
        )
    frames.append((None, "[DONE]"))
    return sse(*frames)


def openai_tool_stream(*deltas: dict[str, Any], finish: str = "tool_calls") -> httpx2.Response:
    """A stream of raw choice deltas (text, ``tool_calls`` fragments), with usage."""
    usage = _chunk({}) | {
        "choices": [],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 30,
            "total_tokens": 42,
            "completion_tokens_details": {"reasoning_tokens": 9},
        },
    }
    chunks = [_chunk(d) for d in deltas] + [_chunk({}, finish), usage]
    return sse(*((None, c) for c in chunks), (None, "[DONE]"))


def openai_models(*ids: str) -> dict[str, Any]:
    return {
        "object": "list",
        "data": [{"id": i, "object": "model", "created": 1, "owned_by": "test"} for i in ids],
    }


# --- Gemini (Vertex AI) --------------------------------------------------------------


def gemini_chunk(
    text: str | None = None,
    *,
    finish: str | None = None,
    usage: dict[str, int] | None = None,
    thought: str | None = None,
    block_reason: str | None = None,
) -> dict[str, Any]:
    chunk: dict[str, Any] = {}
    if block_reason is not None:
        chunk["promptFeedback"] = {"blockReason": block_reason}
    else:
        parts: list[dict[str, Any]] = []
        if thought is not None:
            parts.append({"text": thought, "thought": True})
        if text is not None:
            parts.append({"text": text})
        candidate: dict[str, Any] = {"content": {"role": "model", "parts": parts}}
        if finish is not None:
            candidate["finishReason"] = finish
        chunk["candidates"] = [candidate]
    if usage is not None:
        chunk["usageMetadata"] = usage
    return chunk


def gemini_stream(*chunks: dict[str, Any]) -> httpx2.Response:
    body = "".join(f"data: {json.dumps(c)}\r\n\r\n" for c in chunks)
    return httpx2.Response(200, headers=SSE_HEADERS, content=body.encode())


def gemini_parts(
    *parts: dict[str, Any], finish: str | None = None, usage: dict[str, int] | None = None
) -> dict[str, Any]:
    """A chunk of raw parts (text, ``functionCall``, signatures)."""
    chunk = gemini_chunk(finish=finish, usage=usage)
    chunk["candidates"][0]["content"]["parts"] = list(parts)
    return chunk


def gemini_models(*models: tuple[str, str, list[str] | None]) -> dict[str, Any]:
    """``(id, display name, supported actions)``; actions may be None (not reported)."""
    items: list[dict[str, Any]] = []
    for model_id, display, actions in models:
        item: dict[str, Any] = {
            "name": f"publishers/google/models/{model_id}",
            "displayName": display,
        }
        if actions is not None:
            item["supportedActions"] = actions
        items.append(item)
    return {"publisherModels": items}
