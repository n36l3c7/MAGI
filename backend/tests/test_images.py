"""Images without a library: type and size from the header, what each provider accepts and
what an image costs, and the form each adapter sends it in."""

import base64
import io
from typing import Any

import pytest

from magi.balthasar import images
from magi.balthasar.adapters import claude, gemini, openai_compatible
from magi.balthasar.images import ImageFacts
from magi.balthasar.types import ChatMessage, ImagePart
from magi.casper import image_header
from magi.casper.image_header import ImageInvalid
from tests import image_factory as make


@pytest.mark.parametrize(
    ("data", "media_type"),
    [
        (make.png(640, 480), "image/png"),
        (make.gif(640, 480), "image/gif"),
        (make.jpeg(640, 480), "image/jpeg"),
        (make.webp(b"VP8X", 640, 480), "image/webp"),
        (make.webp(b"VP8L", 640, 480), "image/webp"),
        (make.webp(b"VP8 ", 640, 480), "image/webp"),
    ],
)
def test_type_and_size_come_from_the_header(data: bytes, media_type: str) -> None:
    assert image_header.media_type(data[:16]) == media_type
    assert image_header.dimensions(io.BytesIO(data), media_type) == (640, 480)
    # Cut anywhere, the header is refused or still says the same: never an odd error.
    for end in range(12, len(data)):
        try:
            found = image_header.dimensions(io.BytesIO(data[:end]), media_type)
        except ImageInvalid:
            continue
        assert found == (640, 480)


@pytest.mark.parametrize(
    "data", [b"", b"%PDF-1.7", b"RIFF\x00\x00\x00\x00WAVE", b"plain text", b"\x89PNG", b"BM1234"]
)
def test_anything_else_is_no_image(data: bytes) -> None:
    assert image_header.media_type(data) is None


@pytest.mark.parametrize(
    "data",
    [
        make.png(0, 10),
        make.png(10, 10).replace(b"IHDR", b"IDAT"),
        b"\xff\xd8\xff\xda\x00\x02",  # picture data before any size
        b"\xff\xd8\xff\xe0\x00\x00",  # a segment that would never end
    ],
)
def test_a_broken_header_is_refused(data: bytes) -> None:
    kind = image_header.media_type(data[:16])
    assert kind is not None
    with pytest.raises(ImageInvalid):
        image_header.dimensions(io.BytesIO(data), kind)


def facts(width: int, height: int, media_type: str = "image/png", size: int = 1000) -> ImageFacts:
    return ImageFacts(media_type, size, width, height)


def test_what_providers_accept() -> None:
    assert images.problem("claude", facts(8000, 10)) is None
    assert images.problem("claude", facts(8001, 10)) == images.DIMENSIONS_TOO_LARGE
    # More than 20 images: smaller ones only.
    assert images.problem("claude", facts(3001, 10), 20) is None
    assert images.problem("claude", facts(3001, 10), 21) == images.DIMENSIONS_TOO_LARGE
    assert images.problem("claude", facts(10, 10, size=7_500_001)) == images.FILE_TOO_LARGE
    assert images.problem("gemini", facts(10, 10, "image/gif")) == images.TYPE_UNSUPPORTED
    assert images.problem("claude", facts(10, 10, "image/gif")) is None
    assert images.problem("openai", facts(32 * 200, 32 * 151)) == images.DIMENSIONS_TOO_LARGE
    # An unknown kind has limits too.
    assert images.problem("other", facts(10, 10, size=20_000_001)) == images.FILE_TOO_LARGE


def test_a_large_image_keeps_the_request_small() -> None:
    assert images.most_images("claude", [facts(5000, 10)]) == 20
    assert images.most_images("claude", [facts(500, 10)]) == 100
    assert images.most_images("claude", [facts(500, 10)] * 30) == 100
    assert images.fits_request("claude", [facts(1, 1)] * 100)
    assert not images.fits_request("claude", [facts(1, 1)] * 101)
    assert not images.fits_request("openai", [facts(1, 1, size=21_000_000)] * 2)


@pytest.mark.parametrize(
    ("kind", "model", "size", "tokens"),
    [
        ("claude", "any", (1000, 1000), 36 * 36),
        ("claude", "any", (8000, 8000), 4784),
        ("gemini", "any", (10, 10), 1120),
        ("openai", "gpt-4o", (1024, 1024), 85 + 170 * 4),
        ("openai", "gpt-4o-mini", (512, 512), 2833 + 5667),
        ("openai", "gpt-5.4-mini", (1024, 1024), 1229),  # 1024 squares at 1.2
        ("openai", "gpt-4.1-mini", (1024, 1024), 1659),  # not taken for gpt-4.1
        ("openai_compatible", "llava", (320, 320), 172),
    ],
)
def test_tokens(kind: str, model: str, size: tuple[int, int], tokens: int) -> None:
    assert images.tokens(kind, model, facts(*size)) == tokens


PLAIN = ChatMessage("user", "Hi")
SEEN = ChatMessage("user", "Look", (ImagePart("image/png", b"PNGDATA"),))
DATA = base64.b64encode(b"PNGDATA").decode()


def test_adapters_send_the_images_before_the_text() -> None:
    assert claude.to_content(PLAIN) == openai_compatible.to_content(PLAIN) == "Hi"
    assert claude.to_content(SEEN) == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": DATA}},
        {"type": "text", "text": "Look"},
    ]
    assert openai_compatible.to_content(SEEN) == [
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{DATA}", "detail": "high"},
        },
        {"type": "text", "text": "Look"},
    ]
    (content,) = gemini.to_contents([PLAIN, SEEN])
    parts: Any = content.parts
    assert parts[0].inline_data.data == b"PNGDATA"
    assert parts[0].inline_data.mime_type == "image/png"
    assert parts[1].text == "Hi\n\nLook"


def test_image_bytes_are_never_printed() -> None:
    assert "PNGDATA" not in repr(SEEN)
