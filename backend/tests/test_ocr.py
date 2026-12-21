"""OCR of PDF pages without text: page selection, merge, confidence, limits, degradation.

The subprocess layer is faked except in the last test, which runs the real programs and
is skipped when ``tesseract`` or ``pdftoppm`` is missing.
"""

import io
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from magi.melchior import extraction, ocr
from magi.melchior.extraction import OcrOptions
from tests.pdf_factory import make_pdf

TSV_HEAD = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
)
LONG = "Beacon traffic observed to 203.0.113.7 on port 443 overnight"
ON = OcrOptions(enabled=True, max_pages=50, timeout=120.0)


def build_pdf(*texts: str | None) -> bytes:
    """A PDF with one page per entry: text, or ``None`` for a page without any."""
    writer = PdfWriter()
    for text in texts:
        writer.add_page(PdfReader(io.BytesIO(make_pdf(text))).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def tsv(*words: tuple[str, float]) -> bytes:
    head = TSV_HEAD
    rows = ["1\t1\t0\t0\t0\t0\t0\t0\t10\t10\t-1\t"]
    for i, (word, conf) in enumerate(words, start=1):
        rows.append(f"5\t1\t1\t1\t1\t{i}\t0\t0\t10\t10\t{conf}\t{word}")
    return ("\n".join([head, *rows]) + "\n").encode()


class FakeTools:
    """Stands in for pdftoppm and tesseract; records every call."""

    def __init__(self, pages: dict[int, bytes], fail: set[int] | None = None) -> None:
        self.pages = pages
        self.fail = fail or set()
        self.calls: list[list[str]] = []
        self.current = 0
        self.dirs: list[Path] = []

    def __call__(self, args: list[str], timeout: float) -> bytes:
        self.calls.append(args)
        assert timeout > 0
        if args[0] == "pdftoppm":
            self.current = int(args[args.index("-f") + 1])
            assert args[args.index("-l") + 1] == str(self.current)
            assert "-r" in args and args[args.index("-r") + 1] == "200"
            assert "-gray" in args and "-png" in args
            prefix = Path(args[-1])
            self.dirs.append(prefix.parent)
            prefix.with_suffix(".png").write_bytes(b"png")
            return b""
        assert args[0] == "tesseract"
        assert args[2:] == ["stdout", "-l", "ita+eng", "--psm", "3", "tsv"]
        assert Path(args[1]).exists()
        if self.current in self.fail:
            raise ocr.OcrStepError("exit 1")
        return self.pages[self.current]


def which_all(name: str) -> str | None:
    return name


def read(
    data: bytes, tools: FakeTools, options: OcrOptions = ON, **kw: object
) -> extraction.PdfText:
    return ocr.read_pdf(
        data,
        max_pages=100,
        max_chars=1_000_000,
        options=options,
        run=tools,
        which=kw.get("which", which_all),  # type: ignore[arg-type]
        clock=kw.get("clock", time.monotonic),  # type: ignore[arg-type]
    )


# --- TSV ----------------------------------------------------------------------------


def test_parse_tsv_text_and_mean_confidence() -> None:
    text, conf = ocr.parse_tsv(tsv(("Hello", 90), ("world", 80)).decode())
    assert text == "Hello world" and conf == pytest.approx(85.0)
    assert ocr.parse_tsv(tsv().decode()) == ("", None)
    # Rows without a word, or with the "no confidence" mark, do not count.
    text, conf = ocr.parse_tsv(tsv(("a", -1), ("b", 60)).decode())
    assert text == "b" and conf == 60


def test_parse_tsv_keeps_lines_and_paragraphs() -> None:
    head = TSV_HEAD
    rows = [
        "5\t1\t1\t1\t1\t1\t0\t0\t1\t1\t90\tone",
        "5\t1\t1\t1\t2\t1\t0\t0\t1\t1\t90\ttwo",
        "5\t1\t2\t1\t1\t1\t0\t0\t1\t1\t90\tthree",
    ]
    text, _ = ocr.parse_tsv("\n".join([head, *rows]))
    assert text == "one\ntwo\n\nthree"


# --- selection and merge ------------------------------------------------------------


def test_only_pages_without_text_are_rasterised_and_merged_in_order() -> None:
    data = build_pdf(LONG, None, "x", LONG)
    tools = FakeTools({2: tsv(("Scanned", 90), ("page", 70)), 3: tsv(("exfil", 50), ("data", 52))})
    result = read(data, tools)
    pages = [int(c[c.index("-f") + 1]) for c in tools.calls if c[0] == "pdftoppm"]
    assert pages == [2, 3]  # page 1 and 4 have text; page 3 has one character
    assert result.text == f"{LONG}\n\nScanned page\n\nexfil data\n\n{LONG}"
    assert result.text_source == "mixed"
    assert result.ocr == {
        "pages": 4,
        "ocr_pages": 2,
        "mean_confidence": 65.5,
        "page_confidence": {"2": 80.0, "3": 51.0},
    }
    assert result.ocr_note is None and not result.ocr_partial


def test_a_document_with_only_scanned_pages_is_ocr() -> None:
    tools = FakeTools({1: tsv(("alpha", 91.5)), 2: tsv(("beta", 88.5))})
    result = read(build_pdf(None, None), tools)
    assert result.text == "alpha\n\nbeta" and result.text_source == "ocr"
    assert result.ocr is not None and result.ocr["mean_confidence"] == 90.0


def test_a_document_with_a_text_layer_is_untouched() -> None:
    tools = FakeTools({})
    result = read(build_pdf(LONG, LONG), tools)
    assert tools.calls == []
    assert result.text_source == "extracted" and result.ocr is None and result.ocr_note is None


def test_the_text_layer_wins_when_ocr_reads_less() -> None:
    tools = FakeTools({1: tsv(("a", 90))})
    result = read(build_pdf("short text"), tools)
    assert result.text == "short text"
    assert result.text_source == "extracted" and result.ocr is None


def test_blank_scan_without_any_text_yields_no_ocr_record() -> None:
    tools = FakeTools({1: tsv()})
    result = read(build_pdf(None), tools)
    assert result.text == "" and result.ocr is None and result.text_source == "extracted"


# --- limits and degradation -----------------------------------------------------------


def test_page_limit_is_reported() -> None:
    tools = FakeTools({n: tsv((f"p{n}", 80)) for n in (1, 2, 3)})
    result = read(build_pdf(None, None, None), tools, OcrOptions(True, 2, 120.0))
    assert result.text == "p1\n\np2"
    assert result.ocr is not None and result.ocr["ocr_pages"] == 2
    assert result.ocr_partial and result.ocr_note is not None
    assert "2 of 3" in result.ocr_note and "page limit" in result.ocr_note


def test_time_limit_stops_between_pages() -> None:
    ticks = iter([0.0, 1.0, 500.0, 500.0, 500.0])
    tools = FakeTools({n: tsv((f"p{n}", 80)) for n in (1, 2, 3)})
    result = read(
        build_pdf(None, None, None), tools, OcrOptions(True, 50, 10.0), clock=lambda: next(ticks)
    )
    assert result.text == "p1"
    assert result.ocr_partial and result.ocr_note is not None and "time limit" in result.ocr_note


def test_failed_pages_are_reported_and_the_rest_still_read() -> None:
    tools = FakeTools({1: tsv(("one", 80)), 3: tsv(("three", 80))}, fail={2})
    result = read(build_pdf(None, None, None), tools)
    assert result.text == "one\n\nthree"
    assert result.ocr_partial and result.ocr_note is not None
    assert "could not be read" in result.ocr_note


def test_missing_binaries_keep_the_text_layer_and_say_so() -> None:
    tools = FakeTools({})
    for missing in ("tesseract", "pdftoppm"):
        result = read(
            build_pdf(LONG, None),
            tools,
            which=lambda name, missing=missing: None if name == missing else name,
        )
        assert result.text == LONG and result.text_source == "extracted"
        assert result.ocr is None and result.ocr_note and "not available" in result.ocr_note
    assert tools.calls == []


def test_disabled_ocr_keeps_the_text_layer() -> None:
    tools = FakeTools({})
    result = read(build_pdf(None), tools, OcrOptions(False, 50, 120.0))
    assert result.text == "" and result.ocr_note == "OCR is disabled." and tools.calls == []


def test_the_temporary_directory_is_removed() -> None:
    tools = FakeTools({1: tsv(("x" * 30, 80))})
    read(build_pdf(None), tools)
    assert tools.dirs and not any(d.exists() for d in tools.dirs)
    failing = FakeTools({}, fail={1})
    read(build_pdf(None), failing)
    assert not any(d.exists() for d in failing.dirs)


def test_oversized_pages_are_not_rasterised() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=14400, height=14400)
    out = io.BytesIO()
    writer.write(out)
    tools = FakeTools({})
    result = read(out.getvalue(), tools)
    assert tools.calls == [] and result.ocr_partial


def test_note_for_an_empty_result_mentions_ocr() -> None:
    pdf = extraction.PdfText(text="", ocr_note="OCR is not available: x")
    extracted = extraction._finish("application/pdf", "", 100, pdf)
    assert extracted.note and "OCR is not available" in extracted.note
    clean = extraction._finish("application/pdf", "", 100, extraction.PdfText(text=""))
    assert clean.note and "OCR" in clean.note
    partial = extraction.PdfText(text="abc", ocr_note="OCR read 1 of 3", ocr_partial=True)
    assert extraction._finish("application/pdf", "abc", 100, partial).note == "OCR read 1 of 3"
    quiet = extraction.PdfText(text="abc", ocr_note="OCR is disabled.")
    assert extraction._finish("application/pdf", "abc", 100, quiet).note is None


def test_run_bounds_output_and_reports_failures() -> None:
    assert ocr._run([sys.executable, "-c", "print('ok')"], 20).strip() == b"ok"
    with pytest.raises(ocr.OcrStepError):
        ocr._run([sys.executable, "-c", "raise SystemExit(3)"], 20)
    with pytest.raises(ocr.OcrStepError):
        ocr._run([sys.executable, "-c", "import time; time.sleep(30)"], 0.5)
    with pytest.raises(ocr.OcrStepError):
        ocr._run(["/definitely/not/a/program"], 5)


# --- worker -------------------------------------------------------------------------


def test_worker_reports_the_ocr_fields_without_the_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which("tesseract") and shutil.which("pdftoppm"):
        pytest.skip("the tools are installed: covered by the end-to-end test")
    proc = subprocess.run(  # noqa: S603
        [*extraction.worker_command(10, 100_000, True, 5, 20.0)],
        input=build_pdf(LONG, None),
        capture_output=True,
        timeout=60,
        check=True,
    )
    result = json.loads(proc.stdout)
    assert result["text"] == LONG and result["text_source"] == "extracted"
    assert result["ocr"] is None and "not available" in result["ocr_note"]


# --- end to end ---------------------------------------------------------------------

needs_tools = pytest.mark.skipif(
    shutil.which("tesseract") is None or shutil.which("pdftoppm") is None,
    reason="tesseract and pdftoppm are not installed",
)


@needs_tools
def test_real_ocr_reads_a_scanned_page(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(make_pdf("Beacon traffic observed overnight from the finance subnet"))
    subprocess.run(  # noqa: S603
        [
            shutil.which("pdftoppm") or "pdftoppm",
            "-r",
            "200",
            "-gray",
            "-singlefile",
            str(source),
            str(tmp_path / "page"),
        ],
        check=True,
        timeout=60,
    )
    pgm = (tmp_path / "page.pgm").read_bytes()
    _magic, size, _maxval, pixels = pgm.split(b"\n", 3)
    w, h = (int(v) for v in size.split())
    assert len(pixels) >= w * h

    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents 4 0 R "
        b"/Resources << /XObject << /Im0 5 0 R >> >> >>" % (w * 72 // 200, h * 72 // 200),
        b"",
        b"",
    ]
    content = b"q %d 0 0 %d 0 0 cm /Im0 Do Q" % (w * 72 // 200, h * 72 // 200)
    objs[3] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    objs[4] = (
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Length %d >>\nstream\n"
        % (w, h, w * h)
        + pixels[: w * h]
        + b"\nendstream"
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    scan = bytes(out)

    assert extraction.extract_pdf_text(scan) == ""  # really no text layer
    result = ocr.read_pdf(scan, max_pages=10, max_chars=100_000, options=OcrOptions(True, 5, 90.0))
    assert "Beacon" in result.text and "finance" in result.text
    assert result.text_source == "ocr"
    assert result.ocr is not None and result.ocr["ocr_pages"] == 1
    assert 0 < result.ocr["mean_confidence"] <= 100
