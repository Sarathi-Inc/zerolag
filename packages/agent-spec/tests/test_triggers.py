"""Triggers in the spec (ADR 0018): their shape, and their input mappings checked
against the agent's contract."""

import copy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from agent_spec import parse_spec
from agent_spec.catalog import load_catalog
from agent_spec.triggers import Schedule, check_cron
from agent_spec.validation import validate_data

ROOT = Path(__file__).resolve().parents[3]
CATALOG = load_catalog(ROOT / "connectors" / "catalog", ROOT / "examples" / "catalog")
TRIAGE = yaml.safe_load((ROOT / "examples" / "support-triage.yaml").read_text())


def with_triggers(triggers, spec=TRIAGE):
    return {**copy.deepcopy(spec), "triggers": triggers}


def codes(data):
    report = validate_data(data, CATALOG)
    return {i.code for i in [*report.errors, *report.warnings]}


NIGHTLY = {
    "schedule": {"cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"},
    "input": {
        "message": {"const": "The nightly check"},
        "customer_email": {"const": "ops@example.com"},
    },
}


def test_a_schedule_trigger_is_valid_and_defaults_to_skip():
    data = with_triggers({"nightly": NIGHTLY})
    assert codes(data) == set()
    trigger = parse_spec(data).triggers["nightly"]
    assert trigger.kind == "schedule" and trigger.overlap == "skip"
    assert trigger.catchup_minutes == 10 and trigger.schedule.timezone == "Asia/Kolkata"


@pytest.mark.parametrize(
    "cron",
    ["* * * *", "60 * * * *", "0 24 * * *", "0 0 32 * *", "0 0 * 13 *", "x * * * *", "@daily"],
)
def test_a_bad_cron_is_refused(cron):
    with pytest.raises(ValueError):
        check_cron(cron)


@pytest.mark.parametrize(
    "cron", ["* * * * *", "*/15 9-17 * * MON-FRI", "0 0 1,15 * *", "5 4 * JAN 0"]
)
def test_good_crons(cron):
    assert check_cron(cron) == cron


def test_a_time_zone_is_an_iana_name():
    assert Schedule(cron="0 9 * * *").timezone == "UTC"
    with pytest.raises(ValidationError):  # not even the shape of one
        Schedule(cron="0 9 * * *", timezone="09:00 +5:30")
    unknown = {**NIGHTLY, "schedule": {"cron": "0 9 * * *", "timezone": "Mars/Olympus"}}
    assert "unknown_timezone" in codes(with_triggers({"t": unknown}))  # checked at publish
    # Parsing never reads the time zone database: specs are parsed inside workflows.
    assert parse_spec(with_triggers({"t": unknown})).triggers["t"].schedule.timezone


def test_a_trigger_is_exactly_one_kind():
    both = {**NIGHTLY, "gmail": {"connector": "mail"}}
    for bad in ({"input": NIGHTLY["input"]}, both):
        with pytest.raises(ValidationError, match="exactly one of"):
            parse_spec(with_triggers({"t": bad}))


def test_what_a_firing_provides_depends_on_its_kind():
    schedule = {**NIGHTLY, "input": {**NIGHTLY["input"], "message": {"ref": "trigger.message"}}}
    with pytest.raises(ValidationError, match="schedule trigger provides"):
        parse_spec(with_triggers({"t": schedule}))
    for ref in ("input.message", "trigger.when", "trigger.message.body", "nodes.x.output"):
        bad = {**NIGHTLY, "input": {**NIGHTLY["input"], "message": {"ref": ref}}}
        with pytest.raises(ValidationError):
            parse_spec(with_triggers({"t": bad}))


def test_the_mapping_must_make_a_valid_input():
    incomplete = {**NIGHTLY, "input": {"message": {"const": "hi"}}}
    assert "trigger_input_incomplete" in codes(with_triggers({"t": incomplete}))
    unknown = {**NIGHTLY, "input": {**NIGHTLY["input"], "region": {"const": "south"}}}
    assert "unknown_trigger_input" in codes(with_triggers({"t": unknown}))
    wrong = {**NIGHTLY, "input": {**NIGHTLY["input"], "message": {"const": 42}}}
    assert "invalid_trigger_input" in codes(with_triggers({"t": wrong}))
    typed = {**NIGHTLY, "input": {**NIGHTLY["input"], "message": {"ref": "trigger.scheduled_at"}}}
    assert codes(with_triggers({"t": typed})) == set()  # a string for a string


def test_a_gmail_trigger_names_one_of_the_agents_gmail_connectors():
    mail = {
        "gmail": {"connector": "tickets", "labels": ["INBOX", "UNREAD"],
                  "subject_contains": "refund"},
        "input": {"message": {"ref": "trigger.message.snippet"},
                  "customer_email": {"ref": "trigger.message.from"}},
    }  # fmt: skip
    assert "invalid_trigger_connector" in codes(with_triggers({"inbox": mail}))
    trigger = parse_spec(with_triggers({"inbox": mail})).triggers["inbox"]
    assert trigger.gmail.every_minutes == 5 and trigger.gmail.max_messages == 20
    assert trigger.gmail.labels == ("INBOX", "UNREAD")
    assert parse_spec(
        with_triggers({"inbox": {**mail, "gmail": {"connector": "tickets"}}})
    ).triggers["inbox"].gmail.labels == ("INBOX",)  # by default
    with pytest.raises(ValidationError):  # Gmail's search syntax isn't what it takes
        parse_spec(
            with_triggers(
                {"inbox": {**mail, "gmail": {"connector": "tickets", "query": "is:unread"}}}
            )
        )
    with pytest.raises(ValidationError):
        parse_spec(
            with_triggers(
                {"inbox": {**mail, "gmail": {"connector": "tickets", "labels": ["in:inbox()"]}}}
            )
        )


def test_a_contracts_files_are_references_of_types_the_platform_takes():
    """ADR 0019 §2 (here beside the other contract checks)."""
    spec = copy.deepcopy(TRIAGE)
    spec["contract"]["input"]["properties"]["invoice"] = {
        "type": "object", "format": "file", "x-media-types": ["application/pdf"],
        "x-max-bytes": 1048576}  # fmt: skip
    spec["contract"]["input"]["properties"]["photos"] = {
        "type": "array", "items": {"type": "object", "format": "file",
                                   "contentMediaType": "image/png"}}  # fmt: skip
    assert codes(spec) == set()
    bad = copy.deepcopy(spec)
    bad["contract"]["input"]["properties"]["invoice"]["x-media-types"] = ["application/x-sh"]
    assert "invalid_file" in codes(bad)
    bad = copy.deepcopy(spec)
    bad["contract"]["input"]["properties"]["invoice"]["type"] = "string"
    assert "invalid_file" in codes(bad)
    bad = copy.deepcopy(spec)
    bad["contract"]["input"]["properties"]["invoice"]["x-max-bytes"] = -1
    assert "invalid_file" in codes(bad)
