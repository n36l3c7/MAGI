"""Turn an uploaded file into text: PDF, image, Markdown or plain text.

The file type is decided from the bytes and the extension together. The client's MIME
type is never used. ``extract_isolated`` is what the API calls: PDFs and images are read in
a separate process with a timeout. The synchronous helpers are CPU-bound.
"""

import asyncio
import codecs
import contextlib
import functools
import io
import json
import logging
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import anyio
import anyio.to_thread
from pypdf import PdfReader

from magi.balthasar.images import GIF, JPEG, PNG, WEBP
from magi.casper import image_header
from magi.melchior.file_marking import marking_in_file
from magi.melchior.formats import FormatError, StructuredImport, detect_and_parse
from magi.melchior.formats.base import (
    FORMAT_IOC_LIST,
    FORMAT_STIX,
    Markings,
    Notice,
    marked_tlp,
    notice,
    read_markings,
    read_markings_in_json,
)
from magi.melchior.formats.stix import without_unused_markings

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 2_000_000
MAX_PDF_PAGES = 2000

MIME_PDF = "application/pdf"
MIME_MARKDOWN = "text/markdown"
MIME_TEXT = "text/plain"
MIME_JSON = "application/json"
MIME_CSV = "text/csv"

_EXTENSIONS = {
    ".pdf": MIME_PDF,
    ".md": MIME_MARKDOWN,
    ".markdown": MIME_MARKDOWN,
    ".txt": MIME_TEXT,
    ".text": MIME_TEXT,
    ".json": MIME_JSON,
    ".csv": MIME_CSV,
    ".png": PNG,
    ".jpg": JPEG,
    ".jpeg": JPEG,
    ".gif": GIF,
    ".webp": WEBP,
}
FILE_EXTENSION_FOR_MIME = {
    MIME_PDF: ".pdf",
    MIME_MARKDOWN: ".md",
    MIME_TEXT: ".txt",
    MIME_JSON: ".json",
    MIME_CSV: ".csv",
    PNG: ".png",
    JPEG: ".jpg",
    GIF: ".gif",
    WEBP: ".webp",
}
# Read by OCR only: the text of an image is what tesseract finds on it.
IMAGE_MIMES = frozenset({PNG, JPEG, GIF, WEBP})
# JSON and CSV files are accepted only when they turn out to be an indicator format.
_STRUCTURED_ONLY = {MIME_JSON, MIME_CSV}

NO_TEXT_NOTE = "No extractable text was found (a scanned PDF?)."
# Pages with fewer non-space characters than this are read with OCR.
OCR_MIN_PAGE_CHARS = 20


@dataclass(frozen=True, slots=True)
class OcrOptions:
    """Limits of the OCR pass over pages without text (see ``magi.melchior.ocr``)."""

    enabled: bool = False
    max_pages: int = 50
    timeout: float = 120.0
    # Address space of each OCR program, in MB (POSIX only); 0: no limit.
    memory_mb: int = 0


@dataclass(frozen=True, slots=True)
class PdfText:
    """What the PDF worker returns."""

    text: str
    text_source: str = "extracted"
    ocr: dict[str, Any] | None = None
    # Why OCR was unavailable, partial or found nothing; None when nothing is worth saying.
    ocr_note: str | None = None
    # A limit stopped OCR before every page without text was read.
    ocr_partial: bool = False
    # Pages lost because an OCR program ran into its memory limit.
    ocr_memory_pages: int = 0
    # The text was cut at the limit (only where the caller asked for that).
    truncated: bool = False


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
    text_source: str = "extracted"
    ocr: dict[str, Any] | None = None
    structured: StructuredImport | None = None
    warnings: tuple[Notice, ...] = ()
    # The strictest ``TLP:...`` marking of the file's text (untrusted: see the import
    # route for what it may do), and the strictest one only mentioned in a sentence.
    text_tlp: str | None = None
    tlp_mention: str | None = None
    tlp_passage: str = ""


def clean_filename(raw: str | None) -> str:
    """The last path component of a client-supplied name, without control characters."""
    name = (raw or "").replace("\\", "/")
    name = PurePosixPath(name).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:255]


# Halves of a character, which a PDF can hold: neither UTF-8 nor the database takes them.
_SURROGATES = re.compile("[\ud800-\udfff]")


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return _SURROGATES.sub("\ufffd", text)


def _extension(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def detect_mime(filename: str, data: bytes) -> str:
    """The MIME type of an accepted file; ``ExtractionError`` otherwise."""
    expected = _EXTENSIONS.get(_extension(filename))
    if expected is None:
        raise ExtractionError(
            "unsupported_file_type",
            "Only PDF, image (PNG, JPEG, GIF, WebP), Markdown, text, STIX, MISP and "
            "indicator list files are accepted",
        )
    if expected in IMAGE_MIMES:
        _check_image(expected, data)
        return expected
    is_pdf = data[:1024].lstrip().startswith(b"%PDF-")
    if expected == MIME_PDF and not is_pdf:
        raise ExtractionError("file_type_mismatch", "The file is not a PDF")
    if expected != MIME_PDF and is_pdf:
        raise ExtractionError("file_type_mismatch", "The file content does not match its extension")
    if expected != MIME_PDF and b"\x00" in data:
        raise ExtractionError("file_type_mismatch", "The file is not a text file")
    return expected


def _check_image(expected: str, data: bytes) -> None:
    if image_header.media_type(data[:16]) != expected:
        raise ExtractionError("file_type_mismatch", "The file content does not match its extension")
    try:
        image_header.dimensions(io.BytesIO(data), expected)
    except image_header.ImageInvalid:
        raise ExtractionError("image_invalid", "The image cannot be read") from None


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExtractionError("invalid_encoding", "Text files must be UTF-8") from None


def extract_pdf_pages(
    data: bytes | Path,
    *,
    max_pages: int = MAX_PDF_PAGES,
    max_chars: int = MAX_TEXT_CHARS,
    truncate: bool = False,
) -> list[str]:
    """The text of every page of a PDF (empty strings for pages without text); stops as
    soon as the text exceeds ``max_chars``: refused, or with ``truncate`` the pages so far."""
    try:
        reader = PdfReader(io.BytesIO(data) if isinstance(data, bytes) else data)
        if reader.is_encrypted:
            raise ExtractionError("pdf_encrypted", "Encrypted PDFs are not supported")
        if len(reader.pages) > max_pages:
            raise ExtractionError("pdf_too_large", "The PDF has too many pages")
        pages: list[str] = []
        total = 0
        for page in reader.pages:
            text = (page.extract_text() or "").strip()
            pages.append(text)
            if text:
                total += len(text) + 2
            if total > max_chars:
                if truncate:
                    break
                raise ExtractionError("text_too_large", "The extracted text is too large")
    except ExtractionError:
        raise
    except Exception:
        raise ExtractionError("pdf_invalid", "The PDF could not be read") from None
    return pages


def extract_pdf_text(
    data: bytes, *, max_pages: int = MAX_PDF_PAGES, max_chars: int = MAX_TEXT_CHARS
) -> str:
    """Text of a PDF, page by page; stops as soon as the text exceeds ``max_chars``."""
    pages = extract_pdf_pages(data, max_pages=max_pages, max_chars=max_chars)
    return "\n\n".join(p for p in pages if p)


def worker_command(
    max_pages: int,
    max_chars: int,
    ocr_enabled: bool = False,
    ocr_max_pages: int = 0,
    ocr_timeout: float = 0.0,
    ocr_memory_mb: int = 0,
    memory_mb: int = 0,
    path: Path | None = None,
) -> list[str]:
    """Command line of the isolated PDF extraction process (replaceable in tests)."""
    return [
        sys.executable,
        "-I",
        "-m",
        "magi.melchior.extract_worker",
        str(max_pages),
        str(max_chars),
        "1" if ocr_enabled else "0",
        str(ocr_max_pages),
        str(ocr_timeout),
        str(ocr_memory_mb),
        str(memory_mb),
        *([] if path is None else [str(path)]),
    ]


_memory_limit_noted = False


def _note_missing_memory_limit(options: OcrOptions) -> None:
    """Say once that ``MAGI_OCR_MEMORY_MB`` does nothing on this system."""
    global _memory_limit_noted
    if sys.platform == "win32" and options.memory_mb and not _memory_limit_noted:
        _memory_limit_noted = True
        log.info("The OCR memory limit is not supported on this system and is not applied")


# One for the imports, one for the attachments: neither waits for the other.
_limiters: dict[str, anyio.CapacityLimiter] = {}


def _get_limiter(what: str, size: int) -> anyio.CapacityLimiter:
    limiter = _limiters.get(what)
    if limiter is None:
        limiter = _limiters[what] = anyio.CapacityLimiter(size)
    elif limiter.total_tokens != size:
        limiter.total_tokens = size
    return limiter


async def _extract_pdf_isolated(
    data: bytes | Path,
    *,
    max_pages: int,
    max_chars: int,
    time_limit: float,
    ocr: OcrOptions,
    memory_mb: int = 0,
    image: bool = False,
) -> PdfText:
    """Run the PDF reader (text layer, then OCR), or for an image the OCR alone, in a
    separate process, killed after
    ``time_limit`` seconds (plus the OCR budget) and held to ``memory_mb``: a malicious PDF
    can neither hang nor exhaust the API process, nor the system."""
    # What a failure is called: the worker tells an image from a PDF by its content.
    invalid = "image_invalid" if image else "pdf_invalid"
    unreadable = f"The {'image' if image else 'PDF'} could not be read"
    tools = ("tesseract",) if image else ("tesseract", "pdftoppm")
    if ocr.enabled and all(shutil.which(tool) for tool in tools):
        time_limit += ocr.timeout + 10
        _note_missing_memory_limit(ocr)
    proc = await asyncio.create_subprocess_exec(
        *worker_command(
            max_pages,
            max_chars,
            ocr.enabled,
            ocr.max_pages,
            ocr.timeout,
            ocr.memory_mb,
            memory_mb,
            # The process reads a file by itself: nothing of it passes through here.
            **({} if isinstance(data, bytes) else {"path": data}),
        ),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(data if isinstance(data, bytes) else b""), time_limit
        )
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise ExtractionError(
            "extraction_timeout",
            f"The {'image' if image else 'PDF'} took too long to read and was rejected",
        ) from None
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    try:
        result = json.loads(out.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ExtractionError(invalid, unreadable) from None
    if not isinstance(result, dict):
        raise ExtractionError(invalid, unreadable)
    if "error" in result:
        code = str(result["error"])
        known = {"pdf_encrypted", "pdf_too_large", "pdf_invalid", "text_too_large"}
        if code not in known:
            code = invalid
        raise ExtractionError(code, str(result.get("message", unreadable)))
    source = str(result.get("text_source", "extracted"))
    if source not in ("extracted", "ocr", "mixed"):
        source = "extracted"
    ocr_info = result.get("ocr")
    note = result.get("ocr_note")
    starved = result.get("ocr_memory_pages")
    return PdfText(
        text=str(result.get("text", "")),
        text_source=source,
        ocr=ocr_info if isinstance(ocr_info, dict) else None,
        ocr_note=str(note) if isinstance(note, str) else None,
        ocr_partial=result.get("ocr_partial") is True,
        ocr_memory_pages=starved if isinstance(starved, int) else 0,
        truncated=result.get("truncated") is True,
    )


def _finish(
    mime: str, text: str, max_chars: int, pdf: PdfText | None = None, *, memory_mb: int = 0
) -> Extracted:
    text = normalize_text(text)
    if len(text) > max_chars:
        raise ExtractionError("text_too_large", "The extracted text is too large")
    note: str | None = None
    warnings: list[Notice] = []
    if mime in IMAGE_MIMES:
        reason = (pdf.ocr_note if pdf is not None else "OCR was not used.") or (
            "OCR found no text in the image."
        )
        if not text.strip():
            warnings.append(notice("image_no_text", reason=reason))
            note = warnings[0].message
    if pdf is not None and pdf.ocr_memory_pages:
        warnings.append(notice("ocr_memory_limit", pages=pdf.ocr_memory_pages, limit_mb=memory_mb))
    if mime == MIME_PDF:
        ocr_note = pdf.ocr_note if pdf is not None else "OCR was not used."
        if not text.strip():
            note = f"{NO_TEXT_NOTE} {ocr_note or 'OCR found no text on the pages.'}"
        elif pdf is not None and pdf.ocr_partial and pdf.ocr_note:
            note = pdf.ocr_note
    markings = read_markings(text)
    return Extracted(
        mime=mime,
        text=text,
        note=note,
        text_source=pdf.text_source if pdf is not None else "extracted",
        ocr=pdf.ocr if pdf is not None else None,
        warnings=tuple(warnings),
        text_tlp=markings.level,
        tlp_mention=markings.mention,
        tlp_passage=markings.passage,
    )


def _structured(filename: str, mime: str, data: bytes) -> Extracted:
    """Text files: an indicator format when the content says so, plain text otherwise."""
    text = _decode(data)
    if mime != MIME_MARKDOWN:
        try:
            parsed = detect_and_parse(filename, text)
        except FormatError as exc:
            raise ExtractionError(exc.code, exc.message) from None
        if parsed is not None:
            # The original text, not the rendering: that leaves things out.
            if parsed.format == FORMAT_IOC_LIST:
                # A list of indicators has no sentences: any marking counts.
                markings = Markings(level=marked_tlp(text))
            else:
                decoded = json.loads(text)
                if parsed.format == FORMAT_STIX:
                    decoded = without_unused_markings(decoded)
                markings = read_markings_in_json(decoded)
            return Extracted(
                mime=mime,
                text=normalize_text(parsed.markdown),
                text_source="structured",
                structured=parsed,
                warnings=tuple(parsed.warnings),
                text_tlp=markings.level,
                tlp_mention=markings.mention,
                tlp_passage=markings.passage,
            )
    if mime in _STRUCTURED_ONLY:
        raise ExtractionError(
            "unsupported_file_type",
            "The file is not a STIX bundle, a MISP event or an indicator list",
        )
    return _finish(mime, text, MAX_TEXT_CHARS)


async def extract_isolated(
    filename: str,
    data: bytes,
    *,
    max_pages: int = MAX_PDF_PAGES,
    time_limit: float = 60.0,
    concurrency: int = 2,
    ocr: OcrOptions | None = None,
    memory_mb: int = 0,
) -> Extracted:
    """``extract`` for the API: PDFs and images are read in a subprocess with a wall-clock time
    limit, at most ``concurrency`` extractions at a time."""
    mime = detect_mime(filename, data)
    options = ocr or OcrOptions()
    async with _get_limiter("import", concurrency):
        if mime == MIME_PDF or mime in IMAGE_MIMES:
            pdf = await _extract_pdf_isolated(
                data,
                max_pages=max_pages,
                max_chars=MAX_TEXT_CHARS,
                time_limit=time_limit,
                ocr=options,
                memory_mb=memory_mb,
                image=mime in IMAGE_MIMES,
            )
            return await anyio.to_thread.run_sync(
                functools.partial(
                    _finish, mime, pdf.text, MAX_TEXT_CHARS, pdf, memory_mb=options.memory_mb
                )
            )
        return await anyio.to_thread.run_sync(_structured, filename, mime, data)


def extract(filename: str, data: bytes) -> Extracted:
    """In-process extraction (synchronous; tests and tools, no OCR). The API uses
    ``extract_isolated``."""
    mime = detect_mime(filename, data)
    if mime == MIME_PDF:
        return _finish(mime, extract_pdf_text(data), MAX_TEXT_CHARS)
    if mime in IMAGE_MIMES:
        return _finish(mime, "", MAX_TEXT_CHARS)
    return _structured(filename, mime, data)


# --- attachments ---------------------------------------------------------------------

_READ_BYTES = 1024 * 1024


def check_text_file(path: Path) -> None:
    """Refuse a file that is not UTF-8 text. Reads all of it, a piece at a time."""
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        with path.open("rb") as handle:
            while piece := handle.read(_READ_BYTES):
                if b"\x00" in piece:
                    raise ExtractionError(
                        "unsupported_file_type",
                        "Only PNG, JPEG, GIF and WebP images, PDF and text files are accepted",
                    )
                decoder.decode(piece)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise ExtractionError("invalid_encoding", "Text files must be UTF-8") from None


def _text_head(path: Path, max_chars: int) -> tuple[str, bool]:
    # A character takes at most four bytes; the mark at the start, three.
    with path.open("rb") as handle:
        head = handle.read(max_chars * 4 + 3)
        more = bool(handle.read(1))
    text = normalize_text(codecs.getincrementaldecoder("utf-8-sig")().decode(head))
    return text[:max_chars], more or len(text) > max_chars


async def text_of_file(
    path: Path,
    mime: str,
    *,
    max_chars: int,
    max_pages: int,
    time_limit: float,
    concurrency: int,
    ocr: OcrOptions,
    memory_mb: int = 0,
) -> tuple[str, bool]:
    """The text of a PDF or of a text file already checked, at most ``max_chars``, and
    whether there was more. The file is never held in memory."""
    async with _get_limiter("attachment", concurrency):
        if mime != MIME_PDF:
            return await anyio.to_thread.run_sync(_text_head, path, max_chars)
        pdf = await _extract_pdf_isolated(
            path,
            max_pages=max_pages,
            max_chars=max_chars,
            time_limit=time_limit,
            ocr=ocr,
            memory_mb=memory_mb,
        )
    return normalize_text(pdf.text), pdf.truncated or pdf.ocr_partial


async def marking_of_file(
    path: Path, filename: str, mime: str, text: str | None, *, concurrency: int
) -> str | None:
    """The strictest TLP marking of a file ``text_of_file`` returned ``text`` of. A text file
    is read to its end, also past what was kept of it; of a PDF there is only ``text``."""
    async with _get_limiter("attachment", concurrency):
        if mime != MIME_PDF:
            return await anyio.to_thread.run_sync(marking_in_file, path, filename)
        return (await anyio.to_thread.run_sync(read_markings, text or "")).level
