from pathlib import Path

import pytest
from openpyxl import Workbook

from zerolag_knowledge.ingest.chunk import chunk, count_tokens
from zerolag_knowledge.ingest.parse import parse

DOCS = Path(__file__).resolve().parent.parent / "evals" / "corpus1" / "documents"


@pytest.mark.slow
def test_split_page_table_is_cited_per_page():
    chunks = chunk(parse(DOCS / "brochure_skyline_heights_pune.pdf"), "Pune brochure")
    table = [c for c in chunks if "Unit types and prices" in c.header]
    assert [(c.unit_label, c.page) for c in table] == [("2", 2), ("3", 3)]
    assert all(c.unit_kind == "page" for c in chunks)
    assert "| 1 BHK | 520 | 54.5 | 19 |" in table[0].text
    assert "| 2.5 BHK | 1040 |" in table[1].text and "2.5 BHK" not in table[0].text


@pytest.mark.slow
def test_headers_carry_the_heading_path_and_break_on_heading_change():
    chunks = chunk(parse(DOCS / "leave_policy.docx"), "Leave policy")
    assert [c.unit_label for c in chunks] == [
        "Leave and Attendance Policy › Annual leave",
        "Leave and Attendance Policy › Sick leave",
        "Leave and Attendance Policy › Probation and notice",
    ]
    assert chunks[0].header == "[Leave policy › Leave and Attendance Policy › Annual leave]"
    assert [c.ordinal for c in chunks] == [0, 1, 2]
    assert all(c.unit_kind == "section" and c.page is None for c in chunks)


@pytest.mark.slow
def test_large_markdown_table_is_never_split_mid_row(tmp_path):
    rows = [f"| r{i:03d} | item {i} | " + "word " * 20 + "|" for i in range(150)]
    md = "# Big\n\n## Stock\n\n| id | name | note |\n|---|---|---|\n" + "\n".join(rows) + "\n"
    f = tmp_path / "big.md"
    f.write_text(md)
    chunks = chunk(parse(f), "Big", max_tokens=600)
    assert len(chunks) > 1
    assert all(c.tokens <= 600 + 50 for c in chunks)
    for i in range(150):
        row = f"| r{i:03d} | item {i} | " + "word " * 20 + "|"
        assert sum(row in c.text for c in chunks) == 1, f"row r{i:03d} is split or missing"
    assert all(c.text.startswith("| id | name | note |") for c in chunks)  # header repeated


def test_spreadsheet_rows_group_under_budget_and_keep_first_row_label():
    parsed = parse(DOCS / "price_list_2026.xlsx")
    chunks = chunk(parsed, "Price list")
    pune = next(c for c in chunks if c.unit_label == "Skyline Heights Pune!r2")
    assert pune.unit_kind == "sheet_row" and pune.page is None
    assert pune.header == "[Price list › Skyline Heights Pune › rows 2-11]"
    rows = [b.text for b in parsed.blocks if b.unit_label.startswith("Skyline Heights Pune!")]
    assert all(r in pune.text for r in rows)
    assert all(c.tokens <= 600 for c in chunks)


def test_spreadsheet_rows_are_never_split(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Stock"
    ws.append(["id", "note"])
    for i in range(2, 301):
        ws.append([f"id{i}", "lorem ipsum " * 15])
    ws.append(["huge", "x " * 1500])  # one row over the budget on its own
    f = tmp_path / "stock.xlsx"
    wb.save(f)
    parsed = parse(f)
    chunks = chunk(parsed, "Stock", max_tokens=600)
    assert len(chunks) > 5
    for b in parsed.blocks:
        assert sum(b.text in c.text for c in chunks) == 1
    assert chunks[0].unit_label == "Stock!r2"
    # the first row of each chunk is the label of the chunk
    starts = [int(c.unit_label.split("!r")[1]) for c in chunks]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    assert count_tokens("abcd") == 1
