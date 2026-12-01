from zerolag_knowledge.answer import REFUSAL
from zerolag_knowledge.evals import metrics as m


def test_answer_correct_any_accept_and_case():
    assert m.answer_correct("Possession is due in march 2028 [1].", ["March 2028"])
    assert not m.answer_correct("Due in April 2028.", ["March 2028"])


def test_numbers_are_normalised():
    assert m.answer_correct("The price is ₹86 lakhs [1].", ["86 lakh"])
    assert m.answer_correct("INR 86lakh", ["86 lakh"])
    assert m.answer_correct("Carpet area is 1,380 sq ft", ["1380"])
    assert m.answer_correct("Carpet area is 1380 sq ft", ["1,380"])
    assert m.answer_correct("Rs. 86,00,000", ["86,00,000"])


def test_number_match_respects_boundaries():
    assert not m.answer_correct("There are 12 towers.", ["2"])
    assert not m.answer_correct("Area is 13800 sq ft", ["1380"])
    assert m.answer_correct("There are 2 towers.", ["2"])
    assert m.answer_correct("The count is 2.", ["2"])


def test_contradiction_needs_all_values():
    both = "The documents disagree: December 2027 versus June 2028."
    assert m.answer_correct(both, ["December 2027", "June 2028"], "contradiction")
    assert not m.answer_correct(
        "It is December 2027.", ["December 2027", "June 2028"], "contradiction"
    )
    assert m.answer_correct("It is December 2027.", ["December 2027", "June 2028"], "lookup")


def test_unanswerable_is_correct_only_for_the_exact_refusal():
    assert m.answer_correct(REFUSAL, [REFUSAL], "unanswerable")
    assert not m.answer_correct("I think it is 3 m. " + REFUSAL, [REFUSAL], "unanswerable")
    assert not m.answer_correct("The pool is 3 m deep [1].", [REFUSAL], "unanswerable")


def test_hit_at_k():
    src = [("a.pdf", "1"), ("b.xlsx", "S!r4")]
    got = [("a.pdf", "1"), ("c.md", None), ("b.xlsx", "S!r4")]
    assert m.hit_at_k(got, src, 3) is True
    assert m.hit_at_k(got, src, 2) is False
    assert m.hit_at_k(got, [], 3) is None


def test_citation_precision():
    src = [("a.pdf", "1")]
    assert m.citation_precision([("a.pdf", "1"), ("b.pdf", "2")], src) == 0.5
    assert m.citation_precision([("a.pdf", "1")], src) == 1.0
    assert m.citation_precision([], src) == 0.0  # answered but uncited
    assert m.citation_precision([], src, answered=False) is None


def test_wrong_document():
    src = [("a.pdf", "1")]
    assert m.wrong_document([("b.pdf", "1")], src) is True
    assert m.wrong_document([("b.pdf", "1"), ("a.pdf", "9")], src) is False
    assert m.wrong_document([], src) is True  # uncited answers are not in the sources
    assert m.wrong_document([], src, answered=False) is None


def test_refusal_correct():
    assert m.refusal_correct(REFUSAL, "unanswerable")
    assert not m.refusal_correct("A made-up answer [1].", "unanswerable")
    assert m.refusal_correct("86 lakh [1]", "lookup")
    assert not m.refusal_correct(REFUSAL, "lookup")


def test_summarise_by_type_and_latency():
    rows = [
        {
            "type": "lookup",
            "correct": 1.0,
            "citation_precision": 1.0,
            "refusal_correct": 1.0,
            "hit_at_5": 1.0,
            "hit_at_ctx": 1.0,
            "wrong_document": 0.0,
            "cost_usd": 0.001,
            "retrieval_ms": 100.0,
        },
        {
            "type": "lookup",
            "correct": 0.0,
            "citation_precision": 0.5,
            "refusal_correct": 1.0,
            "hit_at_5": 0.0,
            "hit_at_ctx": 0.0,
            "wrong_document": 1.0,
            "cost_usd": 0.002,
            "retrieval_ms": 300.0,
        },
        {
            "type": "unanswerable",
            "correct": 1.0,
            "citation_precision": None,
            "refusal_correct": 1.0,
            "hit_at_5": None,
            "hit_at_ctx": None,
            "wrong_document": None,
            "cost_usd": 0.0,
            "retrieval_ms": 200.0,
        },
    ]
    s = m.summarise(rows)
    assert s["lookup"]["n"] == 2 and s["lookup"]["accuracy"] == 0.5
    assert s["lookup"]["citation_precision"] == 0.75 and s["lookup"]["wrong_doc_rate"] == 0.5
    assert s["unanswerable"]["refusal_correct"] == 1.0 and s["unanswerable"]["hit_at_5"] is None
    assert s["all"]["n"] == 3 and abs(s["all"]["cost_usd"] - 0.003) < 1e-9
    assert s["latency_ms"]["p50"] == 200.0


def test_superseded_stale_value_stated_as_current_fails():
    acc, stale = ["86 lakh"], ["82.5 lakh"]
    assert m.answer_correct(
        "The price is 86 lakh; it was 82.5 lakh earlier.", acc, "superseded", stale
    )
    assert m.answer_correct("It is 86 lakh.", acc, "superseded", stale)
    assert not m.answer_correct("It is 86 lakh and 82.5 lakh.", acc, "superseded", stale)
    assert not m.answer_correct("It is 82.5 lakh.", acc, "superseded", stale)


def test_summarise_counts_uncited_and_errors():
    rows = [
        {
            "type": "lookup",
            "correct": 0.0,
            "citation_precision": 0.0,
            "uncited": 1.0,
            "refusal_correct": 1.0,
            "wrong_document": 1.0,
            "retrieval_ms": 1.0,
        },
        {
            "type": "lookup",
            "correct": 0.0,
            "citation_precision": 0.0,
            "uncited": 1.0,
            "error_flag": 1.0,
            "refusal_correct": 0.0,
            "wrong_document": 1.0,
            "retrieval_ms": 1.0,
        },
    ]
    g = m.summarise(rows)["lookup"]
    assert g["uncited"] == 2 and g["errors"] == 1 and g["citation_precision"] == 0.0
    assert g["wrong_doc_rate"] == 1.0


def test_stale_marker_must_be_tied_to_the_stale_value():
    acc, stale = ["86 lakh"], ["82.5 lakh"]

    def c(a):
        return m.answer_correct(a, acc, "superseded", stale)

    assert not c("86 lakh and 82.5 lakh, effective from 1 Oct")
    assert c("now 86 lakh (earlier 82.5 lakh)")
    assert c(
        "The current price is INR 86 lakh, effective 1 October 2026. The earlier price was INR 82.5 lakh."
    )
    assert c(
        "Quote INR 86 lakh. This price took effect on 1 October 2026 and replaced the earlier price of INR 82.5 lakh."
    )
    assert not c(
        "86 lakh. The old policy applies to all bookings made through any channel. Also 82.5 lakh is quoted."
    )
    assert c("It is 86 lakh; 82.5 lakh was the price before.")


def test_error_rows_only_count_in_errors_and_accuracy():
    rows = [
        {"type": "lookup", "correct": 0.0, "error_flag": 1.0, "retrieval_ms": 1.0},
        {
            "type": "lookup",
            "correct": 1.0,
            "citation_precision": 1.0,
            "uncited": 0.0,
            "refusal_correct": 1.0,
            "wrong_document": 0.0,
            "retrieval_ms": 1.0,
        },
    ]
    g = m.summarise(rows)["lookup"]
    assert g["errors"] == 1 and g["accuracy"] == 0.5 and g["uncited"] == 0
    assert (
        g["citation_precision"] == 1.0
        and g["wrong_doc_rate"] == 0.0
        and g["refusal_correct"] == 1.0
    )


def test_stale_value_after_a_change_verb_counts_as_replaced():
    def c(a):
        return m.answer_correct(a, ["86 lakh"], "superseded", ["82.5 lakh"])

    assert c("The price is INR 86 lakh, up from INR 82.5 lakh.")
    assert c("It was revised from 82.5 lakh to 86 lakh.")
    assert c("Moved from 82.5 lakh to 86 lakh on 1 October.")
    assert not c("It costs 86 lakh. Another list shows 82.5 lakh.")
    assert not c("The price is 86 lakh; the list says from the brochure 82.5 lakh")
