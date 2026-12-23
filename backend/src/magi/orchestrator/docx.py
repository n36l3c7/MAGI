"""Word (DOCX) export of a session or of one answer, as its reader sees it.

It lays out the same reader-filtered data as the Markdown export
(``magi.orchestrator.export.collect``): nothing else is read here. The package is written
by hand with ``zipfile``: paragraphs, headings, lists, code, tables and the sources.

Titles, names, questions and answers are untrusted (rule 3). All of them reach the file as
the text of a run, XML-escaped and without the characters XML cannot hold. The document has
no hyperlink, field, macro, embedded object or external relationship, so nothing written in
a text can make the reader's program do or fetch anything: a link is shown with its address
as plain text.
"""

import io
import re
import zipfile
from collections.abc import Iterable, Sequence
from xml.sax.saxutils import escape

from magi.casper.models import MessageStatus
from magi.melchior.export import iso, tlp_label
from magi.orchestrator.export import (
    GROUNDING_LABELS,
    NO_TLP,
    WITHHELD_LINE,
    ExportSource,
    SessionExport,
    call_line,
)

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# More columns than this and a table is shown as the lines it was written as.
MAX_TABLE_COLUMNS = 30
# Levels of nested lists kept.
MAX_LIST_LEVEL = 8

_XML_INVALID = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*)$")
_BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+(.*)$")
_NUMBERED = re.compile(r"^([ \t]*)(\d{1,9})[.)][ \t]+(.*)$")
_QUOTE = re.compile(r"^ {0,3}>[ \t]?(.*)$")
_TABLE_RULE = frozenset(" \t:|-")
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
# Bounded repetitions, each up to a character that cannot open the next one: the time stays
# linear whatever the text holds. The patterns above have no two repetitions side by side
# that take the same characters and can then fail.
_INLINE = re.compile(
    r"(?P<code>`[^`\n]{1,2000}`)"
    r"|(?P<bold>\*\*[^*\n]{1,2000}\*\*)"
    r"|(?P<italic>(?<![\w*])\*[^*\s][^*\n]{0,2000}\*(?![\w*]))"
    r"|(?P<link>!?\[[^\[\]\n]{0,500}\]\([^()\s]{0,2000}\))"
)

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
_DOC_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml"

_CONTENT_TYPES = (
    f'{_HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    f'<Override PartName="/word/document.xml" ContentType="{_DOC_TYPE}.document.main+xml"/>'
    f'<Override PartName="/word/styles.xml" ContentType="{_DOC_TYPE}.styles+xml"/>'
    f'<Override PartName="/word/numbering.xml" ContentType="{_DOC_TYPE}.numbering+xml"/>'
    "</Types>"
)
_ROOT_RELS = (
    f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{_R}/officeDocument" Target="word/document.xml"/>'
    "</Relationships>"
)
_DOCUMENT_RELS = (
    f'{_HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{_R}/styles" Target="styles.xml"/>'
    f'<Relationship Id="rId2" Type="{_R}/numbering" Target="numbering.xml"/>'
    "</Relationships>"
)


def _style(style_id: str, name: str, *, paragraph: str = "", run: str = "") -> str:
    return (
        f'<w:style w:type="paragraph" w:styleId="{style_id}"><w:name w:val="{name}"/>'
        f'<w:basedOn w:val="Normal"/><w:pPr>{paragraph}</w:pPr><w:rPr>{run}</w:rPr></w:style>'
    )


def _heading_style(level: int, size: int) -> str:
    return _style(
        f"Heading{level}",
        f"heading {level}",
        paragraph=f'<w:keepNext/><w:spacing w:before="240" w:after="120"/>'
        f'<w:outlineLvl w:val="{level - 1}"/>',
        run=f'<w:b/><w:sz w:val="{size}"/>',
    )


_MONO = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>'
_STYLES = (
    f'{_HEAD}<w:styles xmlns:w="{_W}">'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" '
    'w:cs="Calibri"/><w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="120"/></w:pPr></w:style>'
    + "".join(_heading_style(n, s) for n, s in enumerate((32, 28, 24, 22, 22, 22), start=1))
    + _style(
        "Code",
        "Code",
        paragraph='<w:spacing w:after="0"/><w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/>',
        run=_MONO + '<w:sz w:val="18"/>',
    )
    + _style("Quote", "Quote", paragraph='<w:ind w:left="567"/>', run='<w:color w:val="404040"/>')
    + _style("Note", "Note", run='<w:i/><w:color w:val="595959"/>')
    + "</w:styles>"
)


def _list_levels(number_format: str, text: str) -> str:
    return "".join(
        f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{number_format}"/>'
        f'<w:lvlText w:val="{text.format(level + 1)}"/><w:pPr>'
        f'<w:ind w:left="{720 * (level + 1)}" w:hanging="360"/></w:pPr></w:lvl>'
        for level in range(MAX_LIST_LEVEL + 1)
    )


def _numbering(numbered_lists: int) -> str:
    """Bullets are list 1; each numbered list of the text is one of its own, so each
    starts again from its first number."""
    nums = ['<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>']
    nums += [
        f'<w:num w:numId="{n + 2}"><w:abstractNumId w:val="1"/>'
        '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>'
        for n in range(numbered_lists)
    ]
    return (
        f'{_HEAD}<w:numbering xmlns:w="{_W}">'
        f'<w:abstractNum w:abstractNumId="0">{_list_levels("bullet", "•")}</w:abstractNum>'
        f'<w:abstractNum w:abstractNumId="1">{_list_levels("decimal", "%{0}.")}</w:abstractNum>'
        + "".join(nums)
        + "</w:numbering>"
    )


def _run(text: str, properties: str = "") -> str:
    parts: list[str] = []
    for index, piece in enumerate(_XML_INVALID.sub("", text).split("\t")):
        if index:
            parts.append("<w:tab/>")
        if piece:
            parts.append(f'<w:t xml:space="preserve">{escape(piece)}</w:t>')
    wrapped = f"<w:rPr>{properties}</w:rPr>" if properties else ""
    return f"<w:r>{wrapped}{''.join(parts)}</w:r>" if parts else ""


def _inline_runs(text: str, base: str = "") -> str:
    """Runs for a line of Markdown: code, bold, italic; links with their address."""
    out: list[str] = []
    at = 0
    for found in _INLINE.finditer(text):
        out.append(_run(text[at : found.start()], base))
        token, kind = found.group(), found.lastgroup
        if kind == "code":
            out.append(_run(token[1:-1], _MONO + base))
        elif kind == "bold":
            out.append(_run(token[2:-2], "<w:b/>" + base))
        elif kind == "italic":
            out.append(_run(token[1:-1], "<w:i/>" + base))
        else:
            label, _, address = token.lstrip("!")[1:-1].partition("](")
            out.append(_run(f"{label} ({address})" if label else address, base))
        at = found.end()
    out.append(_run(text[at:], base))
    return "".join(out)


class _Body:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.numbered_lists = 0

    def paragraph(
        self, runs: str, style: str = "", numbering: tuple[int, int] | None = None
    ) -> None:
        properties = f'<w:pStyle w:val="{style}"/>' if style else ""
        if numbering is not None:
            level, list_id = numbering
            properties += (
                f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{list_id}"/></w:numPr>'
            )
        wrapped = f"<w:pPr>{properties}</w:pPr>" if properties else ""
        self.parts.append(f"<w:p>{wrapped}{runs}</w:p>")

    def text(self, value: str, style: str = "") -> None:
        """One paragraph of text that is not Markdown (a title, a name)."""
        self.paragraph(_run(" ".join(value.split())), style)

    def heading(self, value: str, level: int) -> None:
        self.text(value, f"Heading{level}")

    def note(self, value: str) -> None:
        self.text(value, "Note")

    def bullet(self, value: str) -> None:
        self.paragraph(_run(" ".join(value.split())), numbering=(0, 1))

    def table(self, rows: Sequence[Sequence[str]]) -> None:
        """A table whose first row is its header. Cells are Markdown lines."""
        columns = max(len(row) for row in rows)
        border = 'w:val="single" w:sz="4" w:space="0" w:color="A6A6A6"'
        borders = "".join(
            f"<w:{side} {border}/>"
            for side in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        out = [
            '<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
            f"<w:tblBorders>{borders}</w:tblBorders></w:tblPr><w:tblGrid>"
            + "<w:gridCol/>" * columns
            + "</w:tblGrid>"
        ]
        for index, row in enumerate(rows):
            out.append("<w:tr>")
            for cell in [*row, *[""] * (columns - len(row))]:
                runs = _inline_runs(cell, "<w:b/>" if index == 0 else "")
                out.append(f"<w:tc><w:p>{runs}</w:p></w:tc>")
            out.append("</w:tr>")
        out.append("</w:tbl>")
        self.parts.append("".join(out))
        # Two tables must not touch, or they are shown as one.
        self.paragraph("")

    def markdown(self, text: str, style: str = "") -> None:
        """Untrusted Markdown, as paragraphs, headings (from level 4, below those of the
        export), lists, quotes, code and tables."""
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        pending: list[str] = []
        list_id: int | None = None

        def flush() -> None:
            if pending:
                self.paragraph(_inline_runs(" ".join(pending)), style)
                pending.clear()

        at = 0
        while at < len(lines):
            line = lines[at]
            at += 1
            if fence := _FENCE.match(line):
                flush()
                mark = fence.group(1)
                while at < len(lines):
                    code = lines[at]
                    at += 1
                    closing = code.strip()
                    if closing.startswith(mark) and not closing.strip(mark[0]):
                        break
                    self.paragraph(_run(code), "Code")
                list_id = None
                continue
            if not line.strip():
                flush()
                continue
            if line.lstrip().startswith("|") and at < len(lines) and _is_table_rule(lines[at]):
                flush()
                rows = [_cells(line)]
                at += 1
                while at < len(lines) and lines[at].lstrip().startswith("|"):
                    rows.append(_cells(lines[at]))
                    at += 1
                if max(len(row) for row in rows) <= MAX_TABLE_COLUMNS:
                    self.table(rows)
                else:
                    for row in rows:
                        self.paragraph(_inline_runs(" | ".join(row)), style)
                list_id = None
                continue
            if heading := _HEADING.match(line):
                flush()
                level = min(6, len(heading.group(1)) + 3)
                self.paragraph(_inline_runs(heading.group(2)), f"Heading{level}")
                list_id = None
                continue
            if quoted := _QUOTE.match(line):
                flush()
                self.paragraph(_inline_runs(quoted.group(1)), "Quote")
                continue
            if numbered := _NUMBERED.match(line):
                flush()
                if list_id is None:
                    self.numbered_lists += 1
                    list_id = self.numbered_lists + 1
                self.paragraph(
                    _inline_runs(numbered.group(3)),
                    style,
                    (_level(numbered.group(1)), list_id),
                )
                continue
            if bullet := _BULLET.match(line):
                flush()
                self.paragraph(_inline_runs(bullet.group(2)), style, (_level(bullet.group(1)), 1))
                continue
            list_id = None
            pending.append(line.strip())
        flush()


def _is_table_rule(line: str) -> bool:
    """The line under a table's header. No pattern: with several repetitions of the same
    characters one could take forever on a hostile line."""
    return "-" in line and _TABLE_RULE.issuperset(line)


def _level(indent: str) -> int:
    return min(MAX_LIST_LEVEL, len(indent.expandtabs(4)) // 2)


def _cells(line: str) -> list[str]:
    inner = line.strip().removeprefix("|")
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return [cell.strip().replace("\\|", "|") for cell in _CELL_SPLIT.split(inner)]


def _sources_table(sources: Iterable[ExportSource]) -> list[list[str]]:
    rows = [["Label", "Title", "Version", "Collection", "TLP", "Match"]]
    rows.extend(
        [
            s.label,
            _plain(s.title),
            f"v{s.version}",
            _plain(s.collection),
            tlp_label(s.tlp),
            ", ".join(s.reasons),
        ]
        for s in sources
    )
    return rows


def _plain(value: str) -> str:
    """A name in a cell: one line, and nothing of it read as Markdown."""
    return " ".join(value.split()).translate({ord("*"): "∗", ord("`"): "ˋ", ord("["): "［"})


def render(export: SessionExport, *, with_sources: bool) -> bytes:
    chat = export.chat
    body = _Body()
    body.heading(chat.title, 1)
    tlp = tlp_label(export.tlp).split(":", 1)[1] if export.tlp else NO_TLP
    for line in (
        f"Owner: {export.owner}",
        f"Model: {chat.model} ({chat.provider})",
        f"Created: {iso(chat.created_at)}",
        f"Updated: {iso(chat.updated_at)}",
        f"Exported: {iso(export.exported_at)} by {export.exported_by}",
        f"TLP: {tlp}",
    ):
        body.bullet(line)
    turn = 0
    for item in export.messages:
        m = item.message
        if m.role == "user":
            turn += 1
            body.heading(f"Domanda {turn}", 2)
            body.note(f"{item.author or '?'} · {iso(m.created_at)}")
            body.markdown(m.content, "Quote")
            if item.attachments:
                body.text("Allegati:")
                for name in item.attachments:
                    body.bullet(name)
            continue
        body.heading(f"Risposta {turn}", 2)
        if item.withheld:
            body.note(WITHHELD_LINE.strip("_"))
            continue
        meta = [iso(m.created_at)]
        if m.model:
            meta.append(f"{m.model} ({m.provider or ''})")
        if m.input_tokens is not None or m.output_tokens is not None:
            meta.append(f"tokens {m.input_tokens or 0} in / {m.output_tokens or 0} out")
        body.note(" · ".join(meta))
        if m.status == MessageStatus.ERROR.value:
            body.note("Answer failed" + (f" ({m.error_kind})" if m.error_kind else "") + ".")
        elif m.status == MessageStatus.CANCELLED.value:
            body.note("Answer stopped before completion.")
        elif m.status == MessageStatus.STREAMING.value:
            body.note("Answer still in progress when exported.")
        if m.content:
            body.markdown(m.content)
        if label := GROUNDING_LABELS.get(m.grounding or ""):
            body.note(label)
        if item.steps:
            body.heading("Passi", 3)
            for step in item.steps:
                for call in step.calls:
                    body.bullet(f"Passo {step.step} · {call_line(call)}")
        if with_sources and item.sources:
            body.heading("Fonti", 3)
            body.table(_sources_table(item.sources))
    if with_sources and export.usage:
        body.heading("Documenti usati", 2)
        for u in export.usage:
            deleted = " (deleted)" if u.deleted else ""
            body.bullet(
                f"{u.title} — retrieved {u.times_retrieved}, cited {u.times_cited}{deleted}"
            )
    return _package(body)


def _package(body: _Body) -> bytes:
    document = (
        f'{_HEAD}<w:document xmlns:w="{_W}"><w:body>'
        + "".join(body.parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
        'w:bottom="1134" w:left="1134"/></w:sectPr></w:body></w:document>'
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, part in (
            ("[Content_Types].xml", _CONTENT_TYPES),
            ("_rels/.rels", _ROOT_RELS),
            ("word/document.xml", document),
            ("word/styles.xml", _STYLES),
            ("word/numbering.xml", _numbering(body.numbered_lists)),
            ("word/_rels/document.xml.rels", _DOCUMENT_RELS),
        ):
            archive.writestr(name, part.encode("utf-8"))
    return out.getvalue()
