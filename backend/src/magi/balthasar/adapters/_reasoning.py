"""Removal of a leading reasoning block (``<think>...</think>``) from streamed text.

Some models (Qwen3, DeepSeek-R1 and others served through Ollama or compatible servers)
write their reasoning inline before the answer. It must never be stored, shown or cited.

Two shapes are handled, both only at the start of the answer:

- A block that opens before the first visible (non-whitespace) character is removed.
- An unopened block: some servers drop the opening tag, so the answer starts with the
  reasoning and a bare ``</think>`` follows. When the first reasoning tag seen is such a
  closing tag, within the first ``STRAY_CLOSE_WINDOW`` characters, everything before it
  was reasoning. That text has already been streamed, so ``feed`` reports ``reset=True``
  and the consumer discards what it received so far; only the text after the tag is the
  answer. This happens at most once per answer.

Once visible text has started and no such stray close was found, everything passes
through untouched: a later ``<think>`` or ``</think>`` is the model's content (a
document may well talk about the tag), not reasoning. A leading block that is never
closed leaves nothing.

The stripper works on a stream of deltas: a tag may be split anywhere, matching ignores
case, and at most ``len("</think>") - 1`` characters are ever held back, so memory
stays bounded however long a block is.
"""

from dataclasses import dataclass

OPEN_TAG = "<think>"
CLOSE_TAG = "</think>"
MAX_HELD = len(CLOSE_TAG) - 1
# A stray closing tag is only looked for in this many leading characters of the answer.
STRAY_CLOSE_WINDOW = 8000

_BEFORE_ANSWER = "before"  # nothing visible yet: whitespace is dropped, a block may open
_IN_BLOCK = "block"
_ANSWER = "answer"  # visible text has started


@dataclass(frozen=True)
class Fed:
    """``text`` is what to emit; with ``reset`` the consumer first discards everything
    emitted before (it was reasoning)."""

    text: str = ""
    reset: bool = False


def _partial_suffix_length(low: str, *tags: str) -> int:
    """Length of the longest suffix of ``low`` that is a proper start of one of ``tags``."""
    best = 0
    for tag in tags:
        for size in range(min(len(tag) - 1, len(low)), best, -1):
            if tag.startswith(low[-size:]):
                best = size
                break
    return best


class ReasoningStripper:
    """Feed deltas with ``feed``; call ``finish`` once at the end of the stream."""

    def __init__(self) -> None:
        self._held = ""
        self._state = _BEFORE_ANSWER
        # Watching for a stray closing tag: only until the first tag or the window end.
        self._watch = True
        self._emitted = 0  # characters of answer text released so far

    def feed(self, delta: str) -> Fed:
        buffer = self._held + delta
        self._held = ""
        out = ""
        reset = False
        while buffer:
            if self._state == _IN_BLOCK:
                low = buffer.lower()
                end = low.find(CLOSE_TAG)
                if end < 0:
                    size = _partial_suffix_length(low, CLOSE_TAG)
                    self._held = buffer[len(buffer) - size :] if size else ""
                    break
                buffer = buffer[end + len(CLOSE_TAG) :]
                self._state = _BEFORE_ANSWER
                continue
            if self._state == _ANSWER:
                if not self._watch:
                    out += buffer
                    self._emitted += len(buffer)
                    break
                low = buffer.lower()
                close = low.find(CLOSE_TAG)
                opened = low.find(OPEN_TAG)
                if opened >= 0 and (close < 0 or opened < close):
                    self._watch = False  # an opening tag came first: plain content
                    continue
                if close >= 0:
                    self._watch = False
                    if self._emitted + close <= STRAY_CLOSE_WINDOW:
                        # Everything so far was reasoning: drop it, answer starts here.
                        out, reset = "", True
                        buffer = buffer[close + len(CLOSE_TAG) :]
                        self._emitted = 0
                        self._state = _BEFORE_ANSWER
                        continue
                    continue  # too far into the answer: content
                size = _partial_suffix_length(low, OPEN_TAG, CLOSE_TAG)
                room = STRAY_CLOSE_WINDOW - self._emitted
                if size and len(buffer) - size < room:
                    self._held = buffer[len(buffer) - size :]
                    buffer = buffer[: len(buffer) - size]
                out += buffer
                self._emitted += len(buffer)
                if self._emitted >= STRAY_CLOSE_WINDOW:
                    self._watch = False
                break
            buffer = buffer.lstrip()
            if not buffer:
                break
            low = buffer.lower()
            if low.startswith(OPEN_TAG):
                buffer = buffer[len(OPEN_TAG) :]
                self._state = _IN_BLOCK
                self._watch = False
                continue
            if low.startswith(CLOSE_TAG):
                # A stray close before any visible text: nothing to discard.
                buffer = buffer[len(CLOSE_TAG) :]
                self._watch = False
                continue
            if OPEN_TAG.startswith(low) or CLOSE_TAG.startswith(low):
                self._held = buffer  # maybe the start of a tag
                break
            self._state = _ANSWER
        return Fed(out, reset)

    def finish(self) -> str:
        """End of stream: held text that turned out not to be a tag is released; an
        unclosed leading block is dropped."""
        held, self._held = self._held, ""
        if self._state == _IN_BLOCK:
            return ""
        return held
