"""The repair loop and the no-weakening guard (ADR 0013 §2, #164).

The builder's model is scripted (test_builder_roles.Scripted): each role answers in turn,
and a list answers one item per call. What's tested is what code guarantees.
"""

import copy

import yaml
from test_builder_roles import CATALOG, RATES, TRIAGE, Scripted, draft_yaml, happy, state

from agent_worker.builder import guard, roles

ASKED = guard.Asked(
    actions=frozenset({"helpdesk.tickets.create"}),
    scopes=frozenset({("helpdesk", "tickets.write")}),
    side_effects=True,
)


def triage(**changes):
    d = copy.deepcopy(TRIAGE)
    d.update(changes)
    return d


class Sequence(Scripted):
    """Like Scripted, but a list answers one item per call (the last repeats)."""

    def __init__(self, **answers):
        super().__init__(**answers)
        self.calls = {}

    async def ask(self, role, **kw):
        answer = self.answers[role]
        if isinstance(answer, list):
            n = self.calls.get(role, 0)
            self.calls[role] = n + 1
            self.answers = {**self.answers, role: answer[min(n, len(answer) - 1)]}
            try:
                return await super().ask(role, **kw)
            finally:
                self.answers = {**self.answers, role: answer}
        return await super().ask(role, **kw)


def scripted(**overrides):
    return Sequence(**happy(**overrides).answers)


async def turn(models, attempts=3):
    s = state()
    await roles.BuilderPipeline(CATALOG, RATES, attempts=attempts).turn(s, "Triage.", models)
    return s


def roles_asked(models):
    return [a["role"] for a in models.asked]


def broken_yaml():
    broken = yaml.safe_load(draft_yaml())
    del broken["workflow"]["nodes"][2]["default"]
    return yaml.safe_dump(broken)


# --- the guard ----------------------------------------------------------------------------


def test_the_same_draft_is_not_a_weakening():
    assert guard.check(TRIAGE, triage(), ASKED) == []


def test_a_first_draft_may_only_grant_what_was_asked():
    assert guard.check(None, TRIAGE, ASKED) == []
    assert guard.check(None, TRIAGE, guard.Asked()) == [
        "it grants helpdesk.tickets.create, which the requirements didn't ask for",
        "it grants the helpdesk scope tickets.write, which nothing asked for needs",
        "it allows side effects, which the requirements didn't ask for",
    ]


def test_an_unrequested_action_or_scope_is_refused():
    wider = triage(
        permissions={
            **TRIAGE["permissions"],
            "connector_actions": ["helpdesk.tickets.create", "billing.refunds.create"],
        }
    )
    wider["connectors"] = {
        **TRIAGE["connectors"],
        "helpdesk": {
            **TRIAGE["connectors"]["helpdesk"],
            "scopes": ["tickets.write", "tickets.admin"],
        },
    }
    assert guard.check(TRIAGE, wider, ASKED) == [
        "it grants billing.refunds.create, which the requirements didn't ask for",
        "it grants the helpdesk scope tickets.admin, which nothing asked for needs",
    ]


def test_side_effects_nobody_asked_for_are_refused():
    reads = triage(permissions={"connector_actions": [], "side_effects": False})
    nodes = [n for n in reads["workflow"]["nodes"] if n["id"] != "file_ticket"]
    reads["workflow"] = {"nodes": nodes}
    writes = copy.deepcopy(reads)
    writes["permissions"]["side_effects"] = True
    assert guard.check(reads, writes, guard.Asked()) == [
        "it allows side effects, which the requirements didn't ask for"
    ]


def test_removing_an_approval_is_refused():
    spec = yaml.safe_load((roles.skillset.HERE / "spec-format" / "example.yaml").read_text())
    spec["permissions"]["connector_actions"] = ["slack.messages.post"]  # a rule it can hold
    spec["approvals"] = [
        {
            "connector_action": "slack.messages.post",
            "approver_roles": ["support_lead"],
            "expires_after_seconds": 60,
        }
    ]
    without = copy.deepcopy(spec)
    without["approvals"] = []
    without["workflow"]["nodes"] = [n for n in spec["workflow"]["nodes"] if n["id"] != "approve"]
    assert guard.check(spec, without, guard.Asked(side_effects=True)) == [
        "it removes the approval rule for slack.messages.post",
        "it removes the approval step approve",
    ]


def test_deleting_or_loosening_a_test_is_refused():
    first, second = TRIAGE["tests"][0], TRIAGE["tests"][1]
    before = triage(
        tests=[
            first,
            second,
            {
                **first,
                "id": "never_refunds",
                "expect": {"not_called": ["file_ticket"], "output": {"category": "billing"}},
            },
        ]
    )
    after = triage(
        tests=[
            {**first, "expect": {}},  # no longer checks its path
            {**before["tests"][2], "expect": {"not_called": [], "output": {}}},
        ]
    )
    assert guard.check(before, after, ASKED) == [
        f"it loosens the test {first['id']}: it no longer checks path",
        f"it deletes the test {second['id']}",
        "it loosens the test never_refunds: file_ticket may now be called",
        "it loosens the test never_refunds: it no longer checks output.category",
    ]


def test_tightening_a_test_or_fixing_its_mocks_is_fine():
    first = TRIAGE["tests"][0]
    tighter = {
        **first,
        "mocks": {**first["mocks"], "file_ticket": {"ticket_id": "T-9"}},
        "expect": {**first["expect"], "status": "succeeded"},
    }
    assert guard.check(TRIAGE, triage(tests=[tighter, *TRIAGE["tests"][1:]]), ASKED) == []


def test_the_grants_digest_changes_with_the_grants_only():
    digest = guard.grants_digest(TRIAGE)
    renamed = triage(metadata={**TRIAGE["metadata"], "name": "Another name"})
    assert guard.grants_digest(renamed) == digest
    wider = triage(
        permissions={
            **TRIAGE["permissions"],
            "connector_actions": ["helpdesk.tickets.create", "x.y"],
        }
    )
    assert guard.grants_digest(wider) != digest and guard.grants_digest(None) is None


# --- the loop -----------------------------------------------------------------------------


async def test_a_validator_error_goes_back_to_the_spec_writer_with_the_exact_problem():
    models = scripted(spec_writer=[{"spec_yaml": broken_yaml()}, {"spec_yaml": draft_yaml()}])
    s = await turn(models)
    assert s.results["validation"]["ok"] and s.results["tests"]["ok"], s.results
    [repair] = s.results["repairs"]
    assert (repair["role"], repair["outcome"]) == ("spec_writer", "accepted")
    assert any(p.startswith("workflow.nodes[2].default") for p in repair["fixing"])
    fix = [a for a in models.asked if a["role"] == "spec_writer"][1]
    assert fix["instructions"] == roles.SPEC_REPAIR
    assert fix["input"]["problems"] == repair["fixing"]
    assert "default" not in yaml.safe_load(fix["input"]["spec_yaml"])["workflow"]["nodes"][2]
    assert s.draft["tests"] == TRIAGE["tests"]  # the repair kept the tests
    assert s.results["unresolved"] == [] and "1 repair attempt" in s.messages[-1]["content"]


async def test_an_unreadable_draft_is_repaired_too():
    models = scripted(spec_writer=[{"spec_yaml": "id: [unclosed"}, {"spec_yaml": draft_yaml()}])
    s = await turn(models)
    assert s.results["validation"]["ok"] and s.results["tests"]["ok"]
    fix = [a for a in models.asked if a["role"] == "spec_writer"][1]
    assert fix["input"]["spec_yaml"] == "id: [unclosed"
    assert "isn't valid YAML" in fix["input"]["problems"][0]
    assert roles_asked(models).count("test_writer") == 1  # tests written once, for the readable one


async def test_a_repair_that_grants_more_is_refused_and_the_draft_kept():
    widened = yaml.safe_load(draft_yaml())
    widened["permissions"]["connector_actions"].append("billing.refunds.create")
    # A step uses it, so it isn't just an unused grant (those are removed): a real widening.
    widened["connectors"]["billing"] = {
        "connector_id": "billing",
        "version": "1.2.0",
        "actions": ["refunds.create"],
    }
    widened["workflow"]["nodes"].append(
        {
            "id": "refund",
            "type": "connector",
            "connector": "billing",
            "action": "refunds.create",
            "output_schema": {"type": "object"},
        }
    )
    models = scripted(
        spec_writer=[{"spec_yaml": broken_yaml()}, {"spec_yaml": yaml.safe_dump(widened)}]
    )
    s = await turn(models, attempts=2)
    outcomes = [(r["role"], r["outcome"]) for r in s.results["repairs"]]
    assert outcomes == [("spec_writer", "refused"), ("spec_writer", "refused")]
    assert s.results["repairs"][0]["refused"] == [
        "it grants billing.refunds.create, which the requirements didn't ask for"
    ]
    assert "billing.refunds.create" not in s.draft["permissions"]["connector_actions"]
    told = [a for a in models.asked if a["role"] == "spec_writer"][2]["input"]["problems"]
    assert told[0] == (
        "refused: it grants billing.refunds.create, which the requirements didn't ask for"
    )
    assert any(p.startswith("workflow.nodes[2].default") for p in told[1:])  # still to fix
    assert "2 refused" in s.messages[-1]["content"]


async def test_a_malformed_mock_goes_back_to_the_test_writer():
    wrong = [
        {
            **TRIAGE["tests"][0],
            "mocks": {
                **TRIAGE["tests"][0]["mocks"],
                "file_ticket": {"output": {"ticket_id": "T-1"}},
            },
        }
    ]
    models = scripted(test_writer=[{"tests": wrong}, {"tests": wrong}])
    s = await turn(models, attempts=2)
    assert [r["role"] for r in s.results["repairs"]] == ["test_writer", "test_writer"]
    fix = [a for a in models.asked if a["role"] == "test_writer"][1]
    assert fix["instructions"] == roles.TEST_REPAIR
    assert "the run failed at file_ticket" in fix["input"]["failures"][0]
    assert not s.results["tests"]["ok"]  # the scripted test writer kept wrapping them


async def test_a_test_writer_that_loosens_a_test_is_refused():
    first = TRIAGE["tests"][0]
    wrong = [{**first, "mocks": {**first["mocks"], "file_ticket": {"output": {}}}}]
    loosened = [{**first, "mocks": wrong[0]["mocks"], "expect": {}}]  # passes by checking nothing
    models = scripted(test_writer=[{"tests": wrong}, {"tests": loosened}])
    s = await turn(models, attempts=1)
    [repair] = s.results["repairs"]
    assert repair["outcome"] == "refused"
    assert repair["refused"] == [f"it loosens the test {first['id']}: it no longer checks path"]
    assert s.draft["tests"] == wrong and not s.results["tests"]["ok"]


async def test_a_permission_problem_goes_to_the_planner_then_the_spec_writer():
    flagged = {
        "findings": [
            {
                "severity": "problem",
                "about": "file_ticket",
                "finding": "it files tickets without an approval",
            }
        ],
        "explanation": "x",
    }
    fine = {"findings": [], "explanation": "It files tickets."}
    models = scripted(
        permission_reviewer=[flagged, fine],
        spec_writer=[
            {"spec_yaml": draft_yaml()},
            {"spec_yaml": draft_yaml(metadata={**TRIAGE["metadata"], "description": "reviewed"})},
        ],
    )
    s = await turn(models)
    [repair] = s.results["repairs"]
    assert repair["role"] == "planner" and repair["outcome"] == "accepted"
    plan_fix = [a for a in models.asked if a["role"] == "planner"][1]
    assert plan_fix["input"]["findings"] == ["file_ticket: it files tickets without an approval"]
    assert roles_asked(models)[-3:] == ["planner", "spec_writer", "permission_reviewer"]
    assert s.results["permissions"] == fine and s.results["unresolved"] == []


async def test_the_review_runs_again_only_when_the_grants_change():
    first = TRIAGE["tests"][0]
    wrong = [{**first, "mocks": {**first["mocks"], "file_ticket": {"output": {}}}}]
    models = scripted(test_writer=[{"tests": wrong}, {"tests": TRIAGE["tests"]}])
    s = await turn(models)
    assert s.results["tests"]["ok"]
    assert roles_asked(models).count("permission_reviewer") == 1  # tests only: same grants


async def test_after_the_last_attempt_the_user_is_asked():
    models = scripted(spec_writer={"spec_yaml": broken_yaml()})
    s = await turn(models, attempts=3)
    assert len(s.results["repairs"]) == 3
    assert roles_asked(models).count("spec_writer") == 4  # the draft, then three repairs
    assert any(p.startswith("workflow.nodes[2].default") for p in s.results["unresolved"])
    reply = s.messages[-1]["content"]
    assert "I couldn't fix this on my own" in reply and "workflow.nodes[2].default" in reply
    assert reply.rstrip().endswith("?")


async def test_no_attempts_means_no_repairs():
    models = scripted(spec_writer={"spec_yaml": broken_yaml()})
    s = await turn(models, attempts=0)
    assert s.results["repairs"] == [] and roles_asked(models).count("spec_writer") == 1
    assert s.results["unresolved"]


async def test_a_tests_own_fault_always_goes_to_the_test_writer():
    first = TRIAGE["tests"][0]
    unmocked = [{**first, "mocks": {k: v for k, v in first["mocks"].items() if k != "classify"}}]
    models = scripted(test_writer=[{"tests": unmocked}, {"tests": unmocked}, {"tests": unmocked}])
    s = await turn(models, attempts=3)
    assert [r["role"] for r in s.results["repairs"]] == ["test_writer"] * 3
    assert "no mock for classify" in s.results["unresolved"][0]


async def test_a_wrong_path_goes_to_the_test_writer_then_the_spec_writer():
    first = TRIAGE["tests"][0]
    wrong = [{**first, "expect": {"path": ["start", "classify", "route", "reply"]}}]
    models = scripted(test_writer={"tests": wrong})
    s = await turn(models, attempts=3)
    assert [r["role"] for r in s.results["repairs"]] == [
        "test_writer",
        "spec_writer",
        "spec_writer",
    ]


async def test_a_validation_error_in_the_tests_goes_to_the_test_writer():
    first = TRIAGE["tests"][0]
    bad_id = [{**first, "id": "has-hyphens"}]
    models = scripted(test_writer=[{"tests": bad_id}, {"tests": TRIAGE["tests"]}])
    s = await turn(models)
    [repair] = s.results["repairs"]
    assert repair["role"] == "test_writer" and repair["fixing"][0].startswith("tests[0].id")
    assert s.results["validation"]["ok"] and s.results["tests"]["ok"]


async def test_errors_elsewhere_go_to_the_spec_writer_first():
    bad_id = [{**TRIAGE["tests"][0], "id": "has-hyphens"}]
    models = scripted(
        spec_writer=[{"spec_yaml": broken_yaml()}, {"spec_yaml": draft_yaml()}],
        test_writer=[{"tests": bad_id}, {"tests": TRIAGE["tests"]}],
    )
    s = await turn(models)
    assert [r["role"] for r in s.results["repairs"]] == ["spec_writer", "test_writer"]
    assert all(not p.startswith("tests") for p in s.results["repairs"][0]["fixing"])


def test_fixing_an_invalid_test_id_isnt_deleting_a_test():
    first = TRIAGE["tests"][0]
    before = triage(tests=[{**first, "id": "has-hyphens"}])
    assert guard.check(before, triage(tests=[first]), ASKED) == []


async def test_a_test_repair_is_told_the_mock_shapes_too():
    first = TRIAGE["tests"][0]
    wrong = [{**first, "mocks": {**first["mocks"], "file_ticket": {"output": {}}}}]
    models = scripted(test_writer=[{"tests": wrong}, {"tests": TRIAGE["tests"]}])
    await turn(models)
    fix = [a for a in models.asked if a["role"] == "test_writer"][1]
    assert fix["instructions"] == roles.TEST_REPAIR and "file_ticket" in fix["input"]["mock_shapes"]


def test_side_effects_the_requirements_ask_for_are_asked_for_without_a_connector():
    asked = guard.Asked.from_picks(
        [], CATALOG, {"side_effects": [{"action": "send the reply", "needs_approval": True}]}
    )
    assert asked.side_effects and not asked.actions
    assert not guard.Asked.from_picks([], CATALOG, {"side_effects": []}).side_effects
    spec = yaml.safe_load((roles.skillset.HERE / "spec-format" / "example.yaml").read_text())
    assert guard.check(None, spec, asked) == []  # an emit, approved first: allowed
    assert guard.check(None, spec, guard.Asked()) == [
        "it allows side effects, which the requirements didn't ask for"
    ]


def test_removing_an_approval_rule_for_an_ungranted_action_isnt_a_weakening():
    spec = yaml.safe_load((roles.skillset.HERE / "spec-format" / "example.yaml").read_text())
    bogus = {
        **spec,
        "approvals": [
            {"connector_action": "webhook", "approver_roles": ["x"], "expires_after_seconds": 60}
        ],
    }
    asked = guard.Asked(side_effects=True)
    assert guard.check(bogus, spec, asked) == []  # the step stays; the invalid rule goes
    no_step = {
        **spec,
        "workflow": {"nodes": [n for n in spec["workflow"]["nodes"] if n["id"] != "approve"]},
    }
    assert guard.check(spec, no_step, asked) == ["it removes the approval step approve"]


def test_a_repair_cant_change_or_drop_what_a_step_must_be_sent():
    """#280: a repair mustn't make a test agree with a recipient it added."""
    test = {"id": "goes_to_the_sender", "kind": "functional", "input": {}, "mocks": {},
            "expect": {"called": {"send": {"receiver": ["customer@example.com"],
                                           "subject": "Hi"}}}}  # fmt: skip
    before = {**copy.deepcopy(TRIAGE), "tests": [test]}

    def with_called(called):
        after = copy.deepcopy(before)
        after["tests"][0]["expect"]["called"] = called
        return after

    def problems(after):
        return guard.check(before, after, ASKED)

    assert problems(copy.deepcopy(before)) == []
    more = with_called({"send": {"receiver": ["customer@example.com"], "subject": "Hi",
                                 "body_type": "plain_text"}, "log": {"x": 1}})  # fmt: skip
    assert problems(more) == []  # checking more is fine
    assert problems(
        with_called(
            {"send": {"receiver": ["customer@example.com", "x@evil.test"], "subject": "Hi"}}
        )
    ) == ["it loosens the test goes_to_the_sender: it changes what send must be sent as receiver"]
    assert problems(with_called({"send": {"receiver": ["customer@example.com"]}})) == [
        "it loosens the test goes_to_the_sender: it no longer checks send's subject"
    ]
    assert problems(with_called({})) == [
        "it loosens the test goes_to_the_sender: it no longer checks what send is sent"
    ]
    dropped = copy.deepcopy(before)
    del dropped["tests"][0]["expect"]["called"]
    assert problems(dropped) == [
        "it loosens the test goes_to_the_sender: it no longer checks called"
    ]
