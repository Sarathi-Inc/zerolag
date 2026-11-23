"""Which CI jobs a change runs (scripts/ci_changes.py)."""

import json

from ci_changes import decide


def jobs(outputs):
    return {k for k, v in outputs.items() if v == "true"}


def test_a_docs_only_pull_request_runs_nothing_heavy():
    out = decide("pull_request", ["docs/walkthrough.md", "packages/gateway/README.md"])
    assert jobs(out) == set()


def test_a_gateway_change_runs_the_suite_on_one_python():
    out = decide("pull_request", ["packages/gateway/src/agent_gateway/runs.py"])
    assert jobs(out) == {"code"} and json.loads(out["pythons"]) == ["3.13"]


def test_each_heavy_job_runs_for_the_code_it_covers():
    assert jobs(decide("pull_request", ["packages/sandbox/src/x.py"])) == {
        "code", "piece_runtime", "gvisor"}  # fmt: skip
    assert jobs(decide("pull_request", ["runtime/piece-runtime/src/run.ts"])) == {
        "code", "piece_runtime"}  # fmt: skip
    assert jobs(decide("pull_request", ["packages/model-proxy/src/p.py"])) == {"code", "model"}
    assert jobs(decide("pull_request", ["deploy/compose/docker-compose.yaml"])) == {
        "code", "compose"}  # fmt: skip


def test_a_change_to_ci_runs_everything_on_both_pythons():
    for path in (".github/workflows/ci.yml", "scripts/ci_changes.py"):
        out = decide("pull_request", [path])
        assert jobs(out) == {"code", "piece_runtime", "gvisor", "model", "compose", "ui"}
        assert json.loads(out["pythons"]) == ["3.12", "3.13"]


def test_nightly_runs_everything_if_main_changed_and_nothing_if_not():
    assert len(jobs(decide("schedule", ["packages/engine/x.py"]))) == 6
    quiet = decide("schedule", [])
    assert jobs(quiet) == set() and json.loads(quiet["pythons"])  # skipped, never empty


def test_a_manual_run_runs_everything():
    assert len(jobs(decide("workflow_dispatch", []))) == 6


def test_a_ui_change_runs_the_ui_job_and_not_the_python_suite():
    out = decide("pull_request", ["apps/builder-ui/app/page.tsx"])
    assert out["ui"] == "true" and out["code"] == "false"


def test_a_python_change_doesnt_run_the_ui_job():
    out = decide("pull_request", ["packages/gateway/src/agent_gateway/app.py"])
    assert out["ui"] == "false" and out["code"] == "true"


def test_the_licence_policy_runs_the_ui_check_too():
    assert decide("pull_request", ["licenses.toml"])["ui"] == "true"
