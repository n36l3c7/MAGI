"""Headers of images for tests: enough to be recognised, no picture."""

import struct


def png(width: int = 100, height: int = 50, extra: bytes = b"") -> bytes:
    ihdr = b"\x00\x00\x00\rIHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + ihdr + b"\x00\x00\x00\x00" + extra


def gif(width: int = 100, height: int = 50) -> bytes:
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00\x00\x00;"


def jpeg(width: int = 100, height: int = 50) -> bytes:
    # A thumbnail inside the metadata has a size of its own, which is not the image's.
    inner = b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 1, 1) + b"\x03" * 10
    exif = b"\xff\xe1" + struct.pack(">H", len(inner) + 2) + inner
    frame = b"\xff\xc2\x00\x11\x08" + struct.pack(">HH", height, width) + b"\x03" * 10
    return b"\xff\xd8" + exif + b"\xff\xff" + frame[1:] + b"\xff\xd9"


def webp(kind: bytes = b"VP8X", width: int = 100, height: int = 50) -> bytes:
    if kind == b"VP8X":
        body = b"\x00" * 4 + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    elif kind == b"VP8L":
        body = b"\x2f" + struct.pack("<I", (width - 1) | ((height - 1) << 14)) + b"\x00" * 5
    else:
        body = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", width, height)
    chunk = kind + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", len(chunk) + 4) + b"WEBP" + chunk
