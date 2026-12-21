"""Turn an uploaded file into text: PDF, Markdown or plain text.

The file type is decided from the bytes and the extension together. The client's MIME
type is never used. ``extract_isolated`` is what the API calls: PDFs are parsed in a
separate process with a timeout. The synchronous helpers are CPU-bound.
"""

import asyncio
import contextlib
import io
import json
import re
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath

import anyio
import anyio.to_thread
from pypdf import PdfReader

MAX_TEXT_CHARS = 2_000_000
MAX_PDF_PAGES = 2000

MIME_PDF = "application/pdf"
MIME_MARKDOWN = "text/markdown"
MIME_TEXT = "text/plain"

_EXTENSIONS = {
    ".pdf": MIME_PDF,
    ".md": MIME_MARKDOWN,
    ".markdown": MIME_MARKDOWN,
    ".txt": MIME_TEXT,
    ".text": MIME_TEXT,
}
FILE_EXTENSION_FOR_MIME = {MIME_PDF: ".pdf", MIME_MARKDOWN: ".md", MIME_TEXT: ".txt"}

NO_TEXT_NOTE = "No extractable text was found (a scanned PDF?). OCR is not supported."


class ExtractionError(Exception):
    """The file cannot be accepted. ``message`` is safe to show to the client."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Extracted:
    mime: str
    text: str
    note: str | None = None


def clean_filename(raw: str | None) -> str:
    """The last path component of a client-supplied name, without control characters."""
    name = (raw or "").replace("\\", "/")
    name = PurePosixPath(name).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:255]


def normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def _extension(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def detect_mime(filename: str, data: bytes) -> str:
    """The MIME type of an accepted file; ``ExtractionError`` otherwise."""
    expected = _EXTENSIONS.get(_extension(filename))
    if expected is None:
        raise ExtractionError(
            "unsupported_file_type", "Only PDF, Markdown and text files are accepted"
        )
    is_pdf = data[:1024].lstrip().startswith(b"%PDF-")
    if expected == MIME_PDF and not is_pdf:
        raise ExtractionError("file_type_mismatch", "The file is not a PDF")
    if expected != MIME_PDF and is_pdf:
        raise ExtractionError("file_type_mismatch", "The file content does not match its extension")
    if expected != MIME_PDF and b"\x00" in data:
        raise ExtractionError("file_type_mismatch", "The file is not a text file")
    return expected


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExtractionError("invalid_encoding", "Text files must be UTF-8") from None


def extract_pdf_text(
    data: bytes, *, max_pages: int = MAX_PDF_PAGES, max_chars: int = MAX_TEXT_CHARS
) -> str:
    """Text of a PDF, page by page; stops as soon as the text exceeds ``max_chars``."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractionError("pdf_encrypted", "Encrypted PDFs are not supported")
        if len(reader.pages) > max_pages:
            raise ExtractionError("pdf_too_large", "The PDF has too many pages")
        pages: list[str] = []
        total = 0
        for page in reader.pages:
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(text)
                total += len(text) + 2
            if total > max_chars:
                raise ExtractionError("text_too_large", "The extracted text is too large")
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("pdf_invalid", "The PDF could not be read") from None
    return "\n\n".join(pages)


def worker_command(max_pages: int, max_chars: int) -> list[str]:
    """Command line of the isolated PDF extraction process (replaceable in tests)."""
    return [
        sys.executable,
        "-I",
        "-m",
        "magi.melchior.extract_worker",
        str(max_pages),
        str(max_chars),
    ]


_limiter: anyio.CapacityLimiter | None = None


def _get_limiter(size: int) -> anyio.CapacityLimiter:
    global _limiter
    if _limiter is None:
        _limiter = anyio.CapacityLimiter(size)
    elif _limiter.total_tokens != size:
        _limiter.total_tokens = size
    return _limiter


async def _extract_pdf_isolated(
    data: bytes, *, max_pages: int, max_chars: int, time_limit: float
) -> str:
    """Run ``extract_pdf_text`` in a separate process, killed after ``time_limit`` seconds:
    a malicious PDF can neither hang nor exhaust the API process."""
    proc = await asyncio.create_subprocess_exec(
        *worker_command(max_pages, max_chars),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), time_limit)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise ExtractionError(
            "extraction_timeout", "The PDF took too long to read and was rejected"
        ) from None
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    try:
        result = json.loads(out.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ExtractionError("pdf_invalid", "The PDF could not be read") from None
    if not isinstance(result, dict):
        raise ExtractionError("pdf_invalid", "The PDF could not be read")
    if "error" in result:
        code = str(result["error"])
        known = {"pdf_encrypted", "pdf_too_large", "pdf_invalid", "text_too_large"}
        if code not in known:
            code = "pdf_invalid"
        raise ExtractionError(code, str(result.get("message", "The PDF could not be read")))
    return str(result.get("text", ""))


def _finish(mime: str, text: str, max_chars: int) -> Extracted:
    text = normalize_text(text)
    if len(text) > max_chars:
        raise ExtractionError("text_too_large", "The extracted text is too large")
    note = NO_TEXT_NOTE if mime == MIME_PDF and not text.strip() else None
    return Extracted(mime=mime, text=text, note=note)


async def extract_isolated(
    filename: str,
    data: bytes,
    *,
    max_pages: int = MAX_PDF_PAGES,
    time_limit: float = 60.0,
    concurrency: int = 2,
) -> Extracted:
    """``extract`` for the API: PDFs are read in a subprocess with a wall-clock time limit,
    at most ``concurrency`` extractions at a time."""
    mime = detect_mime(filename, data)
    async with _get_limiter(concurrency):
        if mime == MIME_PDF:
            text = await _extract_pdf_isolated(
                data, max_pages=max_pages, max_chars=MAX_TEXT_CHARS, time_limit=time_limit
            )
        else:
            text = await anyio.to_thread.run_sync(_decode, data)
    return _finish(mime, text, MAX_TEXT_CHARS)


def extract(filename: str, data: bytes) -> Extracted:
    """In-process extraction (synchronous; tests and tools). The API uses
    ``extract_isolated``."""
    mime = detect_mime(filename, data)
    text = extract_pdf_text(data) if mime == MIME_PDF else _decode(data)
    return _finish(mime, text, MAX_TEXT_CHARS)
