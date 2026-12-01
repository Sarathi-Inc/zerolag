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


@pytest.mark.parametrize(
    "question",
    [
        "What is the current price of a 1 BHK at Lakeview?",
        "What is the latest possession date for Lakeview?",
        "What are the revised prices for Lakeview?",
        "What does a studio cost now?",
        "What does a studio cost after the revision?",
    ],
)
def test_time_sensitive_questions_get_graph_facts(question):
    assert route_reason(question) == "temporal"
    assert route(question) == MULTIHOP


@pytest.mark.parametrize(
    "question",
    [
        "When is possession of Lakeview due?",
        "What is the RERA number of Lakeview?",
        "What is the reimbursement limit for client dinners?",
        "Who signs the handover circular?",
    ],
)
def test_lookups_stay_text(question):
    assert route(question) == LOOKUP


def test_two_separate_linked_entities_route_to_multihop():
    q = "What does a channel partner earn on a 3 BHK at Lakeview Pune?"
    assert route(q, ["Lakeview Pune · 3 BHK", "Lakeview Pune"]) == LOOKUP  # one is inside the other
    assert route(q, ["Lakeview Pune · 3 BHK", "Channel Partner"]) == MULTIHOP
    assert route_reason(q, ["Lakeview Pune · 3 BHK", "Channel Partner"]) == "linked_entities"
