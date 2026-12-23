"""Type and size in pixels of an image, read from the header of the file. Nothing is
decoded: the bytes are untrusted, and no image library is involved."""

import struct
from typing import BinaryIO

from magi.balthasar.images import GIF, JPEG, PNG, WEBP

# Segments of a JPEG file looked at before its size (metadata may fill many).
_MAX_SEGMENTS = 1000
# Start of frame markers; C4, C8 and CC mean something else.
_FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class ImageInvalid(Exception):
    """The file starts like an image but has no readable header."""


def media_type(head: bytes) -> str | None:
    """The image type of a file that starts with ``head`` (16 bytes are enough)."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith((b"GIF87a", b"GIF89a")):
        return GIF
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return WEBP
    return None


# The largest side a PNG may declare (the other formats stop earlier), and the largest the
# database keeps.
MAX_SIDE = 2**31 - 1


def dimensions(handle: BinaryIO, kind: str) -> tuple[int, int]:
    handle.seek(0)
    readers = {PNG: _png, JPEG: _jpeg, GIF: _gif, WEBP: _webp}
    try:
        width, height = readers[kind](handle)
    except (struct.error, IndexError):
        raise ImageInvalid from None
    if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE):
        raise ImageInvalid
    return width, height


# Blocks of a GIF file looked at before it is taken for a still picture.
_MAX_GIF_BLOCKS = 100_000


def _skip_color_table(handle: BinaryIO, flags: int) -> None:
    if flags & 0x80:
        handle.seek(3 * 2 ** ((flags & 0x07) + 1), 1)


def _skip_sub_blocks(handle: BinaryIO) -> None:
    while size := handle.read(1):
        if size == b"\x00":
            return
        handle.seek(size[0], 1)


def animated_gif(handle: BinaryIO) -> bool:
    """Whether the GIF file holds more than one picture. Only the blocks are walked;
    a file cut short or malformed counts what was found before."""
    handle.seek(0)
    head = handle.read(13)
    if len(head) < 13:
        return False
    _skip_color_table(handle, head[10])
    pictures = 0
    for _ in range(_MAX_GIF_BLOCKS):
        block = handle.read(1)
        if block == b"\x21":  # extension: a label, then sub-blocks
            handle.seek(1, 1)
        elif block == b"\x2c":  # a picture
            pictures += 1
            if pictures > 1:
                return True
            descriptor = handle.read(9)
            if len(descriptor) < 9:
                return False
            _skip_color_table(handle, descriptor[8])
            handle.seek(1, 1)  # minimum code size
        else:  # the trailer, the end of the file, or nothing a GIF holds
            return False
        _skip_sub_blocks(handle)
    return False


def _png(handle: BinaryIO) -> tuple[int, int]:
    head = handle.read(24)
    if head[12:16] != b"IHDR":
        raise ImageInvalid
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def _gif(handle: BinaryIO) -> tuple[int, int]:
    width, height = struct.unpack("<HH", handle.read(10)[6:10])
    return width, height


def _jpeg(handle: BinaryIO) -> tuple[int, int]:
    handle.seek(2)
    for _ in range(_MAX_SEGMENTS):
        if handle.read(1) != b"\xff":
            raise ImageInvalid
        marker = handle.read(1)[0]
        while marker == 0xFF:  # padding
            marker = handle.read(1)[0]
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # no payload
            continue
        (length,) = struct.unpack(">H", handle.read(2))
        if length < 2 or marker in (0xD9, 0xDA):
            raise ImageInvalid
        if marker in _FRAMES:
            height, width = struct.unpack(">HH", handle.read(5)[1:5])
            return width, height
        handle.seek(length - 2, 1)
    raise ImageInvalid


def _webp(handle: BinaryIO) -> tuple[int, int]:
    head = handle.read(30)
    chunk = head[12:16]
    if chunk == b"VP8X":
        if len(head) < 30:
            raise ImageInvalid
        width = int.from_bytes(head[24:27], "little") + 1
        return width, int.from_bytes(head[27:30], "little") + 1
    if chunk == b"VP8L":
        if head[20] != 0x2F:
            raise ImageInvalid
        (bits,) = struct.unpack("<I", head[21:25])
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8 ":
        if head[23:26] != b"\x9d\x01\x2a":
            raise ImageInvalid
        width, height = struct.unpack("<HH", head[26:30])
        return width & 0x3FFF, height & 0x3FFF
    raise ImageInvalid
