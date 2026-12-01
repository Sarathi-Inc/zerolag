from pathlib import Path

import pytest
from openpyxl import Workbook

from zerolag_knowledge.ingest.parse import ParseError, parse

DOCS = Path(__file__).resolve().parent.parent / "evals" / "corpus1" / "documents"
TRUTH = Path(__file__).resolve().parent.parent / "evals" / "corpus1" / "_truth"


@pytest.mark.slow
def test_split_table_gives_one_table_block_per_page():
    parsed = parse(DOCS / "brochure_skyline_heights_pune.pdf")
    tables = [b for b in parsed.blocks if b.kind == "table"]
    assert [b.page for b in tables if b.page in (2, 3)] == [2, 3]
    assert {b.unit_label for b in tables} <= {"1", "2", "3"}
    assert all(b.unit_kind == "page" for b in tables)
    assert parsed.pages == 3 and parsed.quality == "ok"


@pytest.mark.slow
def test_scanned_png_is_read_by_ocr():
    parsed = parse(DOCS / "scanned_handover_circular.png")
    text = " ".join(b.text for b in parsed.blocks)
    truth = (TRUTH / "scanned_handover_circular.png.txt").read_text()
    assert "Handover begins on 15 January 2027" in truth
    assert "15 January 2027" in text
    assert "Palm Grove" in text
    assert {b.unit_label for b in parsed.blocks} == {"1"}


@pytest.mark.slow
@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("leave_policy.docx", "Leave and Attendance Policy › Annual leave"),
        ("site_visit_policy.md", "Site Visit Policy › Visiting hours"),
        (
            "press_release_palm_kochi_topout.html",
            "Palm Grove in Kochi reaches a construction milestone › Milestone",
        ),
    ],
)
def test_heading_path_is_the_unit_label(name, label):
    parsed = parse(DOCS / name)
    assert label in {b.unit_label for b in parsed.blocks if b.kind == "text"}
    assert all(b.unit_kind == "section" for b in parsed.blocks)


def test_xlsx_rows_become_sheet_row_units():
    parsed = parse(DOCS / "price_list_2026.xlsx")
    by_label = {b.unit_label: b for b in parsed.blocks}
    assert all(b.unit_kind == "sheet_row" and b.kind == "table_row" for b in parsed.blocks)
    row = by_label["Skyline Heights Pune!r4"]
    assert row.text.startswith("Unit type: 2 BHK | Carpet area (sq ft): 785")
    assert "Skyline Heights Pune!r1" not in by_label  # r1 is the header


def test_csv_rows(tmp_path):
    f = tmp_path / "a.csv"
    f.write_text("Name,Qty\nbolt,3\nnut,\n")
    parsed = parse(f)
    assert [(b.unit_label, b.text) for b in parsed.blocks] == [
        ("Sheet1!r2", "Name: bolt | Qty: 3"),
        ("Sheet1!r3", "Name: nut"),
    ]


def test_unreadable_files_raise(tmp_path):
    f = tmp_path / "broken.xlsx"
    f.write_bytes(b"not a workbook")
    with pytest.raises(ParseError):
        parse(f)
    empty = tmp_path / "empty.xlsx"
    Workbook().save(empty)
    with pytest.raises(ParseError):
        parse(empty)


def test_unsupported_type(tmp_path):
    f = tmp_path / "x.exe"
    f.write_bytes(b"MZ")
    with pytest.raises(ParseError):
        parse(f)


@pytest.mark.slow
def test_pdf_falls_back_to_pypdf_when_docling_fails(monkeypatch):
    import zerolag_knowledge.ingest.parse as mod

    def boom(path):
        raise RuntimeError("docling down")

    monkeypatch.setattr(mod, "_parse_docling", boom)
    parsed = parse(DOCS / "brochure_skyline_heights_pune.pdf")
    assert parsed.engine == "pypdf"
    assert {b.unit_label for b in parsed.blocks} == {"1", "2", "3"}
