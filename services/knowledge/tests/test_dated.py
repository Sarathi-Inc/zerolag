from datetime import date
from types import SimpleNamespace as NS

import pytest

from zerolag_knowledge.answer import REFUSAL, SYSTEM_PROMPT, answer, render_passages
from zerolag_knowledge.ingest.chunk import data_rows, row_pages
from zerolag_knowledge.ingest.dates import effective_date, find_dates
from zerolag_knowledge.llm import FakeLLM
from zerolag_knowledge.retrieve import AnswerContext, Candidate, Passage
from zerolag_knowledge.retrieve.dated import has_value_intent, order_newer_first


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("Effective from 1 October 2026 the fee is 2%.", date(2026, 10, 1)),
        ("Revised w.e.f. 1st Nov 2026.", date(2026, 11, 1)),
        ("With effect from November 3, 2026", date(2026, 11, 3)),
        ("Revised on 2026-08-15 by the board", date(2026, 8, 15)),
        ("Issued on 15 September 2026 by Corvane", date(2026, 9, 15)),
        ("Possession is due in March 2028.", None),  # month and year only, no cue
        ("RERA valid until 31 March 2029", None),  # a date with no effective cue
        ("Issued 1 April 2026 and effective 1 June 2026", date(2026, 6, 1)),
        ("Effective 31 February 2026", None),  # not a date
    ],
)
def test_effective_date(text, want):
    assert effective_date(text) == want


def test_a_column_cue_lets_every_date_count():
    t = "| Effective from |\n| 1 October 2026 |\n| 1 November 2026 |"
    assert find_dates(t) == [date(2026, 10, 1), date(2026, 11, 1)]


def cand(i, doc, text, d):
    return Candidate(i, doc, doc, "[h]", text, "page", "1", 1, 5, effective_date=d)


def test_older_and_newer_price_are_both_kept_newer_first():
    old = cand("a", "list", "Skyline Heights Pune 2 BHK base price 82.5 lakh", date(2026, 4, 1))
    other = cand("x", "other", "Parking rules apply to all visitors", date(2026, 1, 1))
    new = cand("b", "notice", "Skyline Heights Pune 2 BHK 82.5 86 lakh revised", date(2026, 11, 1))
    out = order_newer_first([old, other, new])
    assert [c.id for c in out] == ["b", "a", "x"]


def test_unrelated_or_undated_passages_keep_their_order():
    a = cand("a", "d1", "Leave policy sick days", date(2026, 1, 1))
    b = cand("b", "d2", "Price list for villas", date(2026, 6, 1))
    c = cand("c", "d3", "Price list for villas", None)
    assert [x.id for x in order_newer_first([a, b, c])] == ["a", "b", "c"]


def test_value_intent():
    assert has_value_intent("What is the current price of a 2 BHK?")
    assert has_value_intent("How much is the brokerage?")
    assert not has_value_intent("Who is the head of sales?")


TABLE = "| Item | Qty |\n|---|---|\n| nuts | 4 |\n| bolts | 9 |\n"


def test_data_rows_skip_header_and_separator():
    assert data_rows(TABLE) == ["| nuts | 4 |", "| bolts | 9 |"]
    assert data_rows("para\n" + TABLE + "\nmore\n" + TABLE) == [
        "| nuts | 4 |",
        "| bolts | 9 |",
        "| nuts | 4 |",
        "| bolts | 9 |",
    ]


def _bbox(t, b):
    return NS(t=t, b=b)


def test_row_pages_follow_the_box_each_row_sits_in():
    item = NS(
        prov=[NS(page_no=3, bbox=_bbox(100, 60)), NS(page_no=4, bbox=_bbox(50, 10))],
        data=NS(
            table_cells=[
                NS(start_row_offset_idx=0, bbox=_bbox(95, 90)),
                NS(start_row_offset_idx=1, bbox=_bbox(80, 70)),
                NS(start_row_offset_idx=2, bbox=_bbox(40, 30)),
            ]
        ),
    )
    assert row_pages(item, 2, default=3) == [3, 4]
    one = NS(prov=[NS(page_no=7, bbox=_bbox(1, 0))], data=None)
    assert row_pages(one, 3, default=1) == [7, 7, 7]


def table_ctx():
    p = Passage(
        1, "d", "Doc", "3", 3, TABLE, effective_date=date(2026, 5, 1), row_units={"1": 3, "2": 4}
    )
    return AnswerContext([p, Passage(2, "e", "Other", "1", 1, "plain text", row_units=None)], 10)


async def test_row_citation_maps_to_that_rows_page():
    a = await answer("q", table_ctx(), llm=FakeLLM(reply="Bolts are 9 [1:2]."), model="m")
    assert a.citations == [1] and a.cited == ((1, 2),) and a.grounded
    assert "[1:2]" in a.text


async def test_invalid_row_is_stripped_but_the_passage_stays_cited():
    llm = FakeLLM(reply="Nuts 4 [1:9], plain [2:1].")
    a = await answer("q", table_ctx(), llm=llm, model="m")
    assert a.cited == ((1, None), (2, None))
    assert "[1:9]" not in a.text and "[2:1]" not in a.text


def test_prompt_teaches_rows_and_dates_and_passages_stay_untrusted():
    assert "[n:r]" in SYSTEM_PROMPT and "dated" in SYSTEM_PROMPT and REFUSAL in SYSTEM_PROMPT
    out = render_passages(table_ctx())
    assert "(dated 2026-05-01)" in out and "(r1) | nuts | 4 |" in out and "(r2) | bolts" in out
    assert out.startswith("<untrusted_passages>") and "(r" not in out.split("[2]")[1]


def test_a_document_date_needs_few_dated_chunks():
    from zerolag_knowledge.ingest.dates import document_date

    assert document_date([None, date(2026, 4, 1), None]) == date(2026, 4, 1)
    assert document_date([date(2026, 4, 1), date(2026, 11, 1)]) == date(2026, 11, 1)
    assert document_date([date(2026, 1, i) for i in range(1, 8)]) is None
    assert document_date([None]) is None


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            "Effective for fiscal years beginning after December 15, 2026, the standard applies",
            None,
        ),
        ("Effective for annual periods ending 31 March 2027", None),
        ("Revised w.e.f. 01-11-2026", date(2026, 11, 1)),
        ("Effective from 15.03.2026 the fee is 2%", date(2026, 3, 15)),
        ("Revised w.e.f. 31/02/2026", None),
    ],
)
def test_period_boundaries_are_not_dates_and_day_first_is_read(text, want):
    assert effective_date(text) == want


def test_a_document_with_many_dated_chunks_gets_none():
    from zerolag_knowledge.ingest.dates import cap_dated

    few = [date(2026, 1, 1), None, date(2026, 2, 1)]
    assert cap_dated(few) == few
    many = [date(2026, 1, 1)] * 3 + [None]
    assert cap_dated(many) == [None] * 4


async def test_added_dated_chunks_merge_by_score(monkeypatch):
    from dataclasses import replace

    from zerolag_knowledge.retrieve import dated

    def c(i, score, doc, d=None):
        return replace(cand(i, doc, f"unrelated {i}", d), score=score)

    ranked = [c("a", 9.0, "d1"), c("b", 8.0, "d2"), c("c", 1.0, "d3")]
    extra = [c("n", 5.0, "d4", date(2026, 11, 1))]

    async def fake(*a, **k):
        return extra

    class R:
        async def rerank(self, q, cands, top=12):
            return cands[:top]

    monkeypatch.setattr(dated, "dated_candidates", fake)
    out = await dated.apply_dates(
        None, None, "What is the current price?", ranked, reranker=R(), floor=0.0
    )
    assert [x.id for x in out] == ["a", "b", "n", "c"]
    low = [replace(extra[0], score=-9.0)]
    extra[:] = low
    out = await dated.apply_dates(
        None, None, "What is the current price?", ranked, reranker=R(), floor=0.0
    )
    assert [x.id for x in out] == ["a", "b", "c"]
