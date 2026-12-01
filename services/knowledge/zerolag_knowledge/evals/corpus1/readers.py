"""Read a rendered document back into labelled units (page, heading section, sheet row).

These readers are independent of the renderers: they only parse the files on disk. They
are used both to locate answer sources and, in the tests, to check them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from .world import SEP, TRUTH_SUBDIR


@dataclass(frozen=True)
class Unit:
    label: str
    text: str


def norm(s: str) -> str:
    """Case-fold and drop whitespace and table pipes, so cell layout does not matter."""
    return re.sub(r"[\s|]+", "", s).casefold()


def _push_heading(stack: list[tuple[int, str]], level: int, title: str) -> str:
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))
    return SEP.join(t for _, t in stack)


def read_pdf(path: Path) -> list[Unit]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    return [Unit(str(i + 1), page.extract_text() or "") for i, page in enumerate(reader.pages)]


def read_docx(path: Path) -> list[Unit]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(str(path))
    units: list[tuple[str, list[str]]] = []
    stack: list[tuple[int, str]] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            style = para.style.name if para.style is not None else ""
            m = re.fullmatch(r"Heading (\d)", style)
            if m:
                units.append((_push_heading(stack, int(m.group(1)), para.text.strip()), []))
            elif para.text.strip() and units:
                units[-1][1].append(para.text.strip())
        elif tag == "tbl" and units:
            table = Table(child, doc)
            for row in table.rows:
                units[-1][1].append(" | ".join(c.text.strip() for c in row.cells))
    return [Unit(label, "\n".join([label.split(SEP)[-1], *body])) for label, body in units]


def read_markdown(path: Path) -> list[Unit]:
    units: list[tuple[str, list[str]]] = []
    stack: list[tuple[int, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"(#{1,6})\s+(.*)", line)
        if m:
            units.append((_push_heading(stack, len(m.group(1)), m.group(2).strip()), []))
        elif line.strip() and units and not re.fullmatch(r"\|[-| :]+\|", line.strip()):
            units[-1][1].append(line.strip())
    return [Unit(label, "\n".join([label.split(SEP)[-1], *body])) for label, body in units]


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.units: list[tuple[str, list[str]]] = []
        self.stack: list[tuple[int, str]] = []
        self._heading: tuple[int, list[str]] | None = None
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style", "title"):
            self._skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self._heading = (int(tag[1]), [])

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "title"):
            self._skip -= 1
        elif re.fullmatch(r"h[1-6]", tag) and self._heading:
            level, parts = self._heading
            self._heading = None
            self.units.append((_push_heading(self.stack, level, " ".join(parts).strip()), []))
        elif tag in ("td", "th") and self.units:
            self.units[-1][1].append("|")

    def handle_data(self, data: str) -> None:
        if self._skip or not data.strip():
            return
        if self._heading:
            self._heading[1].append(data.strip())
        elif self.units:
            self.units[-1][1].append(data.strip())


def read_html(path: Path) -> list[Unit]:
    parser = _Html()
    parser.feed(path.read_text(encoding="utf-8"))
    return [Unit(label, "\n".join([label.split(SEP)[-1], *body])) for label, body in parser.units]


def read_xlsx(path: Path) -> list[Unit]:
    from openpyxl import load_workbook

    wb = load_workbook(str(path), data_only=True)
    units = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            cells = [c.value for c in row]
            if all(v is None for v in cells):
                continue
            text = " | ".join("" if v is None else str(v) for v in cells)
            units.append(Unit(f"{ws.title}!r{row[0].row}", text))
    return units


def read_png(path: Path) -> list[Unit]:
    """The scan cannot be read without OCR; the renderer's sidecar holds the drawn text."""
    sidecar = path.parent.parent / TRUTH_SUBDIR / f"{path.name}.txt"
    return [Unit("1", sidecar.read_text(encoding="utf-8"))]


_READERS = {
    ".pdf": read_pdf,
    ".docx": read_docx,
    ".md": read_markdown,
    ".html": read_html,
    ".xlsx": read_xlsx,
    ".png": read_png,
}


def read_units(path: Path) -> list[Unit]:
    return _READERS[path.suffix](path)


def find_units(units: list[Unit], tokens: tuple[str, ...]) -> list[Unit]:
    """Units whose text contains the tokens next to each other, ignoring layout."""
    needle = norm("".join(tokens))
    return [u for u in units if needle in norm(u.text)]
