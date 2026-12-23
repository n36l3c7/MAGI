"""OCR for PDF pages without a text layer, and for images.

Runs inside the isolated extraction worker. After the normal text extraction, pages with
fewer than ``OCR_MIN_PAGE_CHARS`` non-space characters are rasterised one at a time with
``pdftoppm`` into a private temporary directory (removed afterwards) and read with
``tesseract``. Both programs are started without a shell, with timeouts, bounded output
and, on POSIX, a memory limit (address space). When they are missing, OCR is disabled or a
limit is reached, the result is the text layer alone plus a note saying why. An image has no
text layer: it goes to ``tesseract`` as it is (``read_image``), under the same limits.
"""

import functools
import io
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from magi.casper import image_header
from magi.melchior.extraction import (
    MAX_TEXT_CHARS,
    OCR_MIN_PAGE_CHARS,
    ExtractionError,
    OcrOptions,
    PdfText,
    extract_pdf_pages,
)

OCR_DPI = 200
OCR_LANGUAGES = "ita+eng"
MAX_PAGE_PIXELS = 80_000_000  # a page larger than this at OCR_DPI is not rasterised
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
# Any file a program may write (POSIX): above the image of the largest page accepted.
MAX_FILE_BYTES = 256 * 1024 * 1024
ERROR_TAIL_BYTES = 4096  # what is read of a failed program's messages
STEP_TIMEOUT = 60.0

Runner = Callable[[list[str], float], bytes]
Which = Callable[[str], str | None]


class OcrStepError(Exception):
    """One external program failed, timed out or produced too much output."""


class OcrMemoryError(OcrStepError):
    """The program ran into its memory limit."""


# How a program that cannot get memory ends: aborted (uncaught ``bad_alloc``), killed, or
# a bad access after a failed allocation.
_STARVED_SIGNALS = (-6, -9, -11)
_STARVED_WORDS = (
    b"bad_alloc",
    b"memoryerror",
    b"out of memory",
    b"cannot allocate",
    b"couldn't allocate",
)


def child_limiter(memory_mb: int) -> Callable[[], None] | None:
    """What the child runs before the program starts: a cap on the size of any file it
    writes (its output included) and, unless ``memory_mb`` is 0, on its memory. None where
    the system has no such limits (Windows)."""
    if sys.platform == "win32":
        return None
    import resource

    def cap(which: int, size: int) -> None:
        _, hard = resource.getrlimit(which)
        wanted = size if hard == resource.RLIM_INFINITY else min(size, hard)
        resource.setrlimit(which, (wanted, wanted))

    def limit() -> None:
        cap(resource.RLIMIT_FSIZE, MAX_FILE_BYTES)
        if memory_mb > 0:
            cap(resource.RLIMIT_AS, memory_mb * 1024 * 1024)
        else:
            # Not the limit of the process that starts it.
            _, hard = resource.getrlimit(resource.RLIMIT_AS)
            resource.setrlimit(resource.RLIMIT_AS, (hard, hard))

    return limit


def _run(args: list[str], timeout: float, memory_mb: int = 0) -> bytes:
    """Run a program without a shell; its standard output (bounded) is returned. What it
    writes goes to temporary files, so a chatty program never fills this process."""
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            done = subprocess.run(  # noqa: S603
                args,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                timeout=timeout,
                check=False,
                shell=False,
                env=env,
                # The worker has a single thread: safe between fork and exec.
                preexec_fn=child_limiter(memory_mb),  # noqa: PLW1509
            )
        except (subprocess.SubprocessError, OSError) as exc:  # a refused limit included
            raise OcrStepError(type(exc).__name__) from None
        if done.returncode != 0:
            err.seek(max(0, err.seek(0, os.SEEK_END) - ERROR_TAIL_BYTES))
            said = err.read(ERROR_TAIL_BYTES).lower()
            starved = done.returncode in _STARVED_SIGNALS or any(w in said for w in _STARVED_WORDS)
            if memory_mb > 0 and starved:
                raise OcrMemoryError("memory limit")
            raise OcrStepError(f"exit {done.returncode}")
        if out.seek(0, os.SEEK_END) > MAX_OUTPUT_BYTES:
            raise OcrStepError("output too large")
        out.seek(0)
        return out.read(MAX_OUTPUT_BYTES)


def non_space_chars(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def parse_tsv(tsv: str) -> tuple[str, float | None]:
    """Page text and mean word confidence (0-100) from tesseract's TSV output."""
    out: list[str] = []
    confidences: list[float] = []
    line_key: tuple[str, ...] | None = None
    par_key: tuple[str, ...] | None = None
    for row in tsv.splitlines()[1:]:
        cols = row.split("\t", 11)
        if len(cols) < 12 or cols[0] != "5":
            continue
        word = cols[11].strip()
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        if conf < 0 or not word:
            continue
        confidences.append(min(100.0, conf))
        key, par = tuple(cols[2:5]), tuple(cols[2:4])
        if key != line_key:
            if out:
                out.append("\n\n" if par != par_key else "\n")
            line_key, par_key = key, par
        elif out:
            out.append(" ")
        out.append(word)
    mean = statistics.fmean(confidences) if confidences else None
    return "".join(out), mean


def _too_big(reader: PdfReader | None, index: int) -> bool:
    if reader is None:
        return False
    try:
        box = reader.pages[index].mediabox
        points = abs(float(box.width)) * abs(float(box.height))
    except Exception:
        return False
    return points * (OCR_DPI / 72) ** 2 > MAX_PAGE_PIXELS


def _ocr_page(
    run: Runner,
    pdftoppm: str,
    tesseract: str,
    pdf_path: Path,
    work: Path,
    number: int,
    timeout: float,
) -> tuple[str, float | None]:
    prefix = work / "page"
    image = work / "page.png"
    image.unlink(missing_ok=True)
    run(
        [
            pdftoppm,
            "-r",
            str(OCR_DPI),
            "-gray",
            "-png",
            "-singlefile",
            "-f",
            str(number),
            "-l",
            str(number),
            str(pdf_path),
            str(prefix),
        ],
        timeout,
    )
    try:
        out = run(
            [tesseract, str(image), "stdout", "-l", OCR_LANGUAGES, "--psm", "3", "tsv"],
            timeout,
        )
    finally:
        image.unlink(missing_ok=True)
    return parse_tsv(out.decode("utf-8", errors="replace"))


def read_pdf(
    data: bytes | Path,
    *,
    max_pages: int,
    max_chars: int,
    options: OcrOptions,
    truncate: bool = False,
    run: Runner | None = None,
    which: Which = shutil.which,
    clock: Callable[[], float] = time.monotonic,
) -> PdfText:
    """The text of a PDF (its bytes, or its path: then it is not read into memory): its
    text layer, completed by OCR for pages without text. ``truncate``: a text over
    ``max_chars`` is cut instead of refused."""
    if run is None:
        run = functools.partial(_run, memory_mb=options.memory_mb)
    pages = extract_pdf_pages(data, max_pages=max_pages, max_chars=max_chars, truncate=truncate)
    layer = "\n\n".join(p for p in pages if p)
    if truncate and len(layer) > max_chars:
        # There is no room left for what OCR could add.
        return PdfText(text=layer[:max_chars], truncated=True)
    candidates = [i for i, t in enumerate(pages) if non_space_chars(t) < OCR_MIN_PAGE_CHARS]
    if not candidates:
        return PdfText(text=layer)
    if not options.enabled:
        return PdfText(text=layer, ocr_note="OCR is disabled.")
    pdftoppm, tesseract = which("pdftoppm"), which("tesseract")
    if pdftoppm is None or tesseract is None:
        return PdfText(
            text=layer,
            ocr_note="OCR is not available: tesseract and poppler-utils are not installed.",
        )

    results: dict[int, tuple[str, float | None]] = {}
    limit_hit: str | None = None
    failed = 0
    starved = 0
    attempted = 0
    deadline = clock() + options.timeout
    try:
        reader: PdfReader | None = PdfReader(io.BytesIO(data) if isinstance(data, bytes) else data)
    except Exception:
        reader = None
    with tempfile.TemporaryDirectory(prefix="magi-ocr-") as tmp:
        work = Path(tmp)
        pdf_path = work / "input.pdf"
        if isinstance(data, bytes):
            pdf_path.write_bytes(data)
        else:
            pdf_path = data
        for index in candidates:
            if attempted >= options.max_pages:
                limit_hit = "page limit reached"
                break
            remaining = deadline - clock()
            if remaining <= 0:
                limit_hit = "time limit reached"
                break
            if _too_big(reader, index):
                failed += 1
                continue
            attempted += 1
            try:
                results[index] = _ocr_page(
                    run,
                    pdftoppm,
                    tesseract,
                    pdf_path,
                    work,
                    index + 1,
                    min(remaining, STEP_TIMEOUT),
                )
            except OcrStepError as exc:
                failed += 1
                starved += isinstance(exc, OcrMemoryError)
                if clock() >= deadline:
                    limit_hit = "time limit reached"
                    break

    merged = list(pages)
    used: dict[int, float | None] = {}
    for index, (text, conf) in results.items():
        text = text.replace("\x00", "").strip()
        if non_space_chars(text) > non_space_chars(pages[index]):
            merged[index] = text
            used[index] = conf
    text_all = "\n\n".join(p for p in merged if p)
    cut = truncate and len(text_all) > max_chars
    if cut:
        text_all = text_all[:max_chars]
    if len(text_all) > max_chars or len(text_all) > MAX_TEXT_CHARS * 2:
        raise ExtractionError("text_too_large", "The extracted text is too large")

    ocr: dict[str, Any] | None = None
    source = "extracted"
    if used:
        with_text = [i for i, t in enumerate(merged) if t]
        source = "ocr" if all(i in used for i in with_text) else "mixed"
        confs = {i: round(c if c is not None else 0.0, 1) for i, c in used.items()}
        ocr = {
            "pages": len(pages),
            "ocr_pages": len(used),
            "mean_confidence": round(statistics.fmean(confs.values()), 1),
            "page_confidence": {str(i + 1): c for i, c in sorted(confs.items())},
        }

    note: str | None = None
    partial = False
    if limit_hit or failed:
        partial = True
        reason = limit_hit or "some pages could not be read"
        note = f"OCR read {len(results)} of {len(candidates)} pages without text ({reason})."
    return PdfText(
        text=text_all,
        text_source=source,
        ocr=ocr,
        ocr_note=note,
        ocr_partial=partial,
        ocr_memory_pages=starved,
        truncated=cut,
    )


def read_image(
    data: bytes | Path,
    *,
    max_chars: int,
    options: OcrOptions,
    run: Runner | None = None,
    which: Which = shutil.which,
) -> PdfText:
    """The text OCR finds in an image (its type already checked); empty, with a note saying
    why, when OCR cannot be used or finds nothing."""
    if run is None:
        run = functools.partial(_run, memory_mb=options.memory_mb)
    if not options.enabled:
        return PdfText(text="", ocr_note="OCR is disabled.")
    tesseract = which("tesseract")
    if tesseract is None:
        return PdfText(text="", ocr_note="OCR is not available: tesseract is not installed.")
    raw = data if isinstance(data, bytes) else data.read_bytes()
    kind = image_header.media_type(raw[:16])
    if kind is None:
        raise ExtractionError("image_invalid", "The image cannot be read")
    try:
        width, height = image_header.dimensions(io.BytesIO(raw), kind)
    except image_header.ImageInvalid:
        raise ExtractionError("image_invalid", "The image cannot be read") from None
    if width * height > MAX_PAGE_PIXELS:
        return PdfText(text="", ocr_note="The image is too large for OCR.")
    with tempfile.TemporaryDirectory(prefix="magi-ocr-") as tmp:
        # A name of our own: nothing of the client's reaches a command line.
        image = Path(tmp) / "image"
        image.write_bytes(raw)
        try:
            out = run(
                [tesseract, str(image), "stdout", "-l", OCR_LANGUAGES, "--psm", "3", "tsv"],
                min(options.timeout, STEP_TIMEOUT),
            )
        except OcrStepError as exc:
            return PdfText(
                text="",
                ocr_note="OCR could not read the image.",
                ocr_memory_pages=int(isinstance(exc, OcrMemoryError)),
            )
    text, conf = parse_tsv(out.decode("utf-8", errors="replace"))
    text = text.replace("\x00", "").strip()
    if not text:
        return PdfText(text="", ocr_note="OCR found no text in the image.")
    if len(text) > max_chars:
        raise ExtractionError("text_too_large", "The extracted text is too large")
    confidence = round(conf if conf is not None else 0.0, 1)
    return PdfText(
        text=text,
        text_source="ocr",
        ocr={
            "pages": 1,
            "ocr_pages": 1,
            "mean_confidence": confidence,
            "page_confidence": {"1": confidence},
        },
    )
