"""The spec test runner: a spec's own tests, on the engine, with mocks (#163)."""

from pathlib import Path

import pytest
import yaml

from agent_engine.spec_tests import run_spec_tests
from agent_spec import AgentSpec
from agent_spec.catalog import load_catalog

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "examples"
CATALOG = load_catalog(ROOT / "connectors" / "catalog", EXAMPLES / "catalog")
WITH_TESTS = sorted(p.stem for p in EXAMPLES.glob("*.yaml") if "\ntests:" in p.read_text())


def spec(name, **changes):
    data = yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())
    for key, value in changes.items():
        data[key] = value
    return AgentSpec.model_validate(data)


def own_tests(name):
    return yaml.safe_load((EXAMPLES / f"{name}.yaml").read_text())["tests"]


@pytest.mark.parametrize("name", WITH_TESTS)
def test_every_examples_own_tests_pass(name):
    report = run_spec_tests(spec(name), CATALOG)
    assert report.ok, report.as_dict()


def test_examples_cover_approvals_waits_and_paths():
    assert {"reply-approval", "order-status-follow-up", "support-triage"} <= set(WITH_TESTS)


def test_a_wrong_path_fails():
    [first, *_] = own_tests("support-triage")
    wrong = {**first, "expect": {"path": ["start", "classify", "route", "reply"]}}
    [result] = run_spec_tests(spec("support-triage", tests=[wrong]), CATALOG).results
    assert not result.passed and "path was" in result.failures[0]
    assert result.path == ("start", "classify", "route", "file_ticket", "reply_filed")


def test_a_side_effect_that_must_not_happen_is_caught():
    approved = next(
        t for t in own_tests("reply-approval") if t["mocks"]["approve"]["decision"] == "approved"
    )
    claim = {**approved, "id": "sends_nothing", "expect": {"not_called": ["send"]}}
    [result] = run_spec_tests(spec("reply-approval", tests=[claim]), CATALOG).results
    assert not result.passed and result.failures == ("send was called, and must not be",)


def test_a_wrong_output_fails():
    [first, *_] = own_tests("support-triage")
    wrong = {**first, "expect": {"output": {"category": "refund"}}}
    [result] = run_spec_tests(spec("support-triage", tests=[wrong]), CATALOG).results
    assert result.failures == ("output.category was 'billing', expected 'refund'",)


def test_an_approval_the_test_doesnt_answer_fails():
    approved = own_tests("reply-approval")[0]
    mocks = {k: v for k, v in approved["mocks"].items() if k != "approve"}
    [result] = run_spec_tests(
        spec("reply-approval", tests=[{**approved, "mocks": mocks}]), CATALOG
    ).results
    assert not result.passed and "waits at approve" in result.failures[0]


def test_a_mocked_failure_and_the_error_it_ends_with():
    [first, *_] = own_tests("support-triage")
    failing = {
        **first,
        "mocks": {**first["mocks"], "classify": {"error": "model_provider_error"}},
        "expect": {"status": "failed", "error": "model_provider_error"},
    }
    [result] = run_spec_tests(spec("support-triage", tests=[failing]), CATALOG).results
    assert result.passed, result.failures


def test_unknown_expectations_and_no_tests_fail():
    [first, *_] = own_tests("support-triage")
    odd = {**first, "expect": {"pathh": ["start"]}}
    [result] = run_spec_tests(spec("support-triage", tests=[odd]), CATALOG).results
    assert "unknown expectations" in result.failures[0]
    report = run_spec_tests(spec("notes-search"))  # an agent comes with its tests
    assert not report.ok and report.results[0].failures == ("the spec has no tests",)


def test_the_same_spec_gives_the_same_report():
    one = run_spec_tests(spec("order-status-follow-up"), CATALOG).as_dict()
    assert one == run_spec_tests(spec("order-status-follow-up"), CATALOG).as_dict()


def test_a_failure_says_where_and_why_the_run_stopped():
    [first, *_] = own_tests("support-triage")
    wrapped = {
        **first,
        "mocks": {**first["mocks"], "file_ticket": {"output": {"ticket_id": "T-1"}}},
    }
    [result] = run_spec_tests(spec("support-triage", tests=[wrapped]), CATALOG).results
    assert not result.passed
    assert result.failures[-1].startswith("the run failed at file_ticket: output does not match")


def test_a_missing_mock_says_which_step_needs_one():
    [first, *_] = own_tests("support-triage")
    unmocked = {**first, "mocks": {k: v for k, v in first["mocks"].items() if k != "classify"}}
    [result] = run_spec_tests(spec("support-triage", tests=[unmocked]), CATALOG).results
    assert result.failures[-1] == (
        "the run failed at classify: the test has no mock for classify: every step the run "
        "reaches needs one"
    )


def test_a_mock_with_an_unknown_error_code_fails_the_test_not_the_run():
    [first, *_] = own_tests("support-triage")
    bad = {
        **first,
        "id": "bad_mock",
        "mocks": {**first["mocks"], "classify": {"error": "model_error"}},
    }
    report = run_spec_tests(spec("support-triage", tests=[bad, first]), CATALOG)
    assert [r.passed for r in report.results] == [False, True]  # the other test still runs
    assert "'model_error', which isn't an error code" in report.results[0].failures[0]


# --- called: what a step was sent (#280) -----------------------------------------------------


def approved_reply(expect):
    test = next(
        t for t in own_tests("reply-approval") if t["mocks"]["approve"]["decision"] == "approved"
    )
    return {**test, "id": "what_was_sent", "expect": expect}


def test_what_a_step_was_sent_is_checked():
    sent = approved_reply({"called": {"send": {"reply": "Sorry for the wait: it ships today."}}})
    [result] = run_spec_tests(spec("reply-approval", tests=[sent]), CATALOG).results
    assert result.passed, result.failures  # an emit's payload, field by field


def test_something_else_sent_fails():
    wrong = approved_reply({"called": {"send": {"reply": "Something else."}}})
    [result] = run_spec_tests(spec("reply-approval", tests=[wrong]), CATALOG).results
    assert result.failures == (
        "send was sent reply 'Sorry for the wait: it ships today.', expected 'Something else.'",
    )
    missing = approved_reply({"called": {"send": {"cc": ["a@example.com"]}}})
    [result] = run_spec_tests(spec("reply-approval", tests=[missing]), CATALOG).results
    assert result.failures == ("send was sent cc missing, expected ['a@example.com']",)


def test_a_step_that_never_ran_fails_called():
    rejected = next(
        t for t in own_tests("reply-approval") if t["mocks"]["approve"]["decision"] == "rejected"
    )
    claim = {**rejected, "expect": {"called": {"send": {"reply": "No."}}}}
    [result] = run_spec_tests(spec("reply-approval", tests=[claim]), CATALOG).results
    assert result.failures == ("send wasn't called, and must be",)


def test_a_model_steps_input_is_checked_and_called_must_name_fields():
    sent = approved_reply({"called": {"draft": {"message": "Where is my order?"}}})
    [result] = run_spec_tests(spec("reply-approval", tests=[sent]), CATALOG).results
    assert result.passed, result.failures
    bad = approved_reply({"called": {"send": ["reply"]}})
    [result] = run_spec_tests(spec("reply-approval", tests=[bad]), CATALOG).results
    assert result.failures == ("called.send must map its fields to their values",)


def test_an_extra_recipient_is_caught():
    """The gap #248's mutation check found: a reply that also goes somewhere else."""
    data = yaml.safe_load((EXAMPLES / "inbox-pdf-reply.yaml").read_text())
    [send] = [n for n in data["workflow"]["nodes"] if n["id"] == "send"]
    send["input"]["receiver"]["list"].append({"const": "someone@example.net"})
    results = run_spec_tests(AgentSpec.model_validate(data), CATALOG).results
    [failed] = [r for r in results if not r.passed]
    assert failed.test_id == "an_approved_reply_goes_to_the_sender"
    assert "send was sent receiver" in failed.failures[0]
