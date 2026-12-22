"""Isolated PDF reader: PDF bytes on stdin, one JSON object on stdout.

Run by ``extraction.extract_isolated`` as ``python -I -m magi.melchior.extract_worker
<max_pages> <max_chars> <ocr_enabled> <ocr_max_pages> <ocr_timeout> <ocr_memory_mb>``;
the parent kills it on timeout. It reads the text layer and, for pages without text, runs OCR.
"""

import json
import sys
from typing import Any

from magi.melchior.extraction import ExtractionError, OcrOptions
from magi.melchior.ocr import read_pdf


def main() -> int:
    max_pages, max_chars = int(sys.argv[1]), int(sys.argv[2])
    options = OcrOptions(
        enabled=sys.argv[3] == "1" if len(sys.argv) > 3 else False,
        max_pages=int(sys.argv[4]) if len(sys.argv) > 4 else 0,
        timeout=float(sys.argv[5]) if len(sys.argv) > 5 else 0.0,
        memory_mb=int(sys.argv[6]) if len(sys.argv) > 6 else 0,
    )
    data = sys.stdin.buffer.read()
    result: dict[str, Any]
    try:
        pdf = read_pdf(data, max_pages=max_pages, max_chars=max_chars, options=options)
        result = {
            "text": pdf.text,
            "text_source": pdf.text_source,
            "ocr": pdf.ocr,
            "ocr_note": pdf.ocr_note,
            "ocr_partial": pdf.ocr_partial,
            "ocr_memory_pages": pdf.ocr_memory_pages,
        }
    except ExtractionError as exc:
        result = {"error": exc.code, "message": exc.message}
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
