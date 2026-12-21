"""Isolated PDF text extraction: PDF bytes on stdin, one JSON object on stdout.

Run by ``extraction.extract_isolated`` as ``python -I -m magi.melchior.extract_worker
<max_pages> <max_chars>``; the parent kills it on timeout.
"""

import json
import sys

from magi.melchior.extraction import ExtractionError, extract_pdf_text


def main() -> int:
    max_pages, max_chars = int(sys.argv[1]), int(sys.argv[2])
    data = sys.stdin.buffer.read()
    try:
        result: dict[str, str] = {
            "text": extract_pdf_text(data, max_pages=max_pages, max_chars=max_chars)
        }
    except ExtractionError as exc:
        result = {"error": exc.code, "message": exc.message}
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
