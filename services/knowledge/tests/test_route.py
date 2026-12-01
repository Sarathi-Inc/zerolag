import pytest

from zerolag_knowledge.retrieve.route import LOOKUP, MULTIHOP, route, route_reason


@pytest.mark.parametrize(
    "question",
    [
        "Which project that has a clubhouse is managed by Neha?",
        "Who heads the team that sells the Goa villas?",
        "Who is the director of the company that is developing the Hyderabad villas?",
        "When is handover for the tower led by Rahul Mehta?",
        "Compare the base prices of the two Pune towers.",
        "How many projects have a swimming pool?",
        "Which is the cheapest 2 BHK across all projects?",
        "What is the total brokerage on both sales?",
    ],
)
def test_multihop_rules(question):
    assert route(question) == MULTIHOP


def test_time_words_no_longer_decide():
    q = "What is the current price of a 1 BHK at Lakeview?"
    assert route(q, ["Lakeview · 1 BHK"]) == LOOKUP  # one entity group, no structure
    assert route(q) == MULTIHOP  # nothing linked: the fact retrieval decides
    assert route_reason(q) == "no_entity"


@pytest.mark.parametrize(
    ("question", "linked"),
    [
        ("When is possession of Lakeview due?", ["Lakeview"]),
        ("What is the RERA number of Lakeview?", ["Lakeview", "Lakeview · Tower A"]),
        ("What is the reimbursement limit for client dinners?", ["Expense Policy"]),
    ],
)
def test_single_entity_lookups_stay_text(question, linked):
    assert route(question, linked) == LOOKUP


def test_two_separate_linked_entities_route_to_multihop():
    q = "What does a channel partner earn on a 3 BHK at Lakeview Pune?"
    assert route(q, ["Lakeview Pune · 3 BHK", "Lakeview Pune"]) == LOOKUP  # one is inside the other
    assert route(q, ["Lakeview Pune · 3 BHK", "Channel Partner"]) == MULTIHOP
    assert route_reason(q, ["Lakeview Pune · 3 BHK", "Channel Partner"]) == "linked_entities"
