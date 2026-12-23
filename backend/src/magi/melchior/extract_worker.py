"""Isolated PDF and image reader: the file's bytes on stdin, one JSON object on stdout.

Run by ``extraction.extract_isolated`` as ``python -I -m magi.melchior.extract_worker
<max_pages> <max_chars> <ocr_enabled> <ocr_max_pages> <ocr_timeout> <ocr_memory_mb> <memory_mb>
[<path>]``; with a path the PDF is read from there, and a text that is too long is cut; the parent
kills it on timeout. It limits its own memory to ``memory_mb`` (0: no limit; POSIX
only). It reads the text layer of a PDF and, for pages without text, runs OCR; an image
(told by its content) goes to OCR as it is."""

import json
import sys
from pathlib import Path
from typing import Any

from magi.casper import image_header
from magi.melchior.extraction import ExtractionError, OcrOptions
from magi.melchior.ocr import read_image, read_pdf


def _limit_memory(memory_mb: int) -> None:
    """Only the soft limit: the OCR programs it starts set their own."""
    if sys.platform == "win32" or memory_mb <= 0:
        return
    import resource

    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    size = memory_mb * 1024 * 1024
    wanted = size if hard == resource.RLIM_INFINITY else min(size, hard)
    resource.setrlimit(resource.RLIMIT_AS, (wanted, hard))


def _is_image(data: bytes | Path) -> bool:
    if isinstance(data, Path):
        with data.open("rb") as handle:
            return image_header.media_type(handle.read(16)) is not None
    return image_header.media_type(data[:16]) is not None


def main() -> int:
    max_pages, max_chars = int(sys.argv[1]), int(sys.argv[2])
    options = OcrOptions(
        enabled=sys.argv[3] == "1" if len(sys.argv) > 3 else False,
        max_pages=int(sys.argv[4]) if len(sys.argv) > 4 else 0,
        timeout=float(sys.argv[5]) if len(sys.argv) > 5 else 0.0,
        memory_mb=int(sys.argv[6]) if len(sys.argv) > 6 else 0,
    )
    _limit_memory(int(sys.argv[7]) if len(sys.argv) > 7 else 0)
    path = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    data = path if path is not None else sys.stdin.buffer.read()
    result: dict[str, Any]
    try:
        if _is_image(data):
            pdf = read_image(data, max_chars=max_chars, options=options)
        else:
            pdf = read_pdf(
                data,
                max_pages=max_pages,
                max_chars=max_chars,
                options=options,
                truncate=path is not None,
            )
        result = {
            "text": pdf.text,
            "text_source": pdf.text_source,
            "ocr": pdf.ocr,
            "ocr_note": pdf.ocr_note,
            "ocr_partial": pdf.ocr_partial,
            "ocr_memory_pages": pdf.ocr_memory_pages,
            "truncated": pdf.truncated,
        }
    except ExtractionError as exc:
        result = {"error": exc.code, "message": exc.message}
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
