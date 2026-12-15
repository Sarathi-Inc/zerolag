"""Builder evals: re-run only failures, and skip a case whose inputs haven't changed since it passed."""

import json
import shutil

import pytest

from zerolag.evals import cache
from zerolag.evals.cases import EvalCase
from zerolag.evals.run import parse_args, split_cached


def _case(case_id: str = "refund-policy", prompt: str = "Build a refund helper.") -> EvalCase:
    return EvalCase.model_validate(
        {"id": case_id, "prompt": prompt, "expect": {"outcome": "plan", "template": "chat"}}
    )


def test_key_changes_with_case_model_build_and_fingerprint():
    base = cache.case_key(_case(), "m1", False, "f1")
    assert cache.case_key(_case(), "m1", False, "f1") == base
    assert cache.case_key(_case(prompt="Other."), "m1", False, "f1") != base
    assert cache.case_key(_case(), "m2", False, "f1") != base
    assert cache.case_key(_case(), "m1", True, "f1") != base
    assert cache.case_key(_case(), "m1", False, "f2") != base


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    """A copy of the fingerprint's inputs, so a test can edit one."""
    svc = tmp_path / "services" / "zerolag"
    for rel in (
        "zerolag/builder",
        "zerolag/evals",
        "zerolag/tools",
        "zerolag/models_catalog",
        "zerolag/employees",
        "zerolag/generate",
        "zerolag/proxy",
    ):
        shutil.copytree(cache.SERVICE_ROOT / rel, svc / rel)
    (tmp_path / "config").mkdir()
    shutil.copy(cache.REPO_ROOT / "config" / "models.yaml", tmp_path / "config" / "models.yaml")
    monkeypatch.setattr(cache, "SERVICE_ROOT", svc)
    monkeypatch.setattr(cache, "REPO_ROOT", tmp_path)
    return tmp_path


def test_fingerprint_changes_when_a_builder_file_changes(fake_root):
    before = cache.source_fingerprint(build=False)
    prompt = fake_root / "services/zerolag/zerolag/builder/prompt.py"
    prompt.write_text(prompt.read_text() + "\n# changed\n")
    assert cache.source_fingerprint(build=False) != before


def test_fingerprint_changes_when_the_models_config_changes(fake_root):
    before = cache.source_fingerprint(build=False)
    models = fake_root / "config/models.yaml"
    models.write_text(models.read_text() + "\n# changed\n")
    assert cache.source_fingerprint(build=False) != before


def test_fingerprint_ignores_files_outside_its_inputs(fake_root):
    before = cache.source_fingerprint(build=False)
    (fake_root / "README.md").write_text("unrelated")
    (fake_root / "services/zerolag/zerolag/builder/notes.txt").write_text("not python")
    assert cache.source_fingerprint(build=False) == before


def test_passes_round_trip(tmp_path):
    path = tmp_path / "pass-cache.json"
    assert cache.load_passes(path) == set()
    cache.save_passes(path, {"a", "b"})
    assert cache.load_passes(path) == {"a", "b"}


def _results(path, model: str, failures: dict[str, list[str]]) -> None:
    path.write_text(
        json.dumps(
            {
                "model": model,
                "cases": [{"case": {"id": i}, "failures": f} for i, f in failures.items()],
            }
        )
    )


def test_failed_ids_reads_the_newest_file_for_the_model(tmp_path):
    model = "anthropic/claude-sonnet-5-5"
    slug = cache.slug(model)
    _results(tmp_path / f"20261201T000000Z-{slug}.json", model, {"a": ["x"], "b": []})
    _results(tmp_path / f"20261202T000000Z-{slug}.json", model, {"a": [], "c": ["y"]})
    _results(tmp_path / "20261203T000000Z-other-model.json", "other/model", {"d": ["z"]})
    assert cache.failed_ids(tmp_path, model) == ["c"]


def test_failed_ids_without_results_is_a_plain_error(tmp_path):
    with pytest.raises(ValueError, match="No earlier results for m to re-run."):
        cache.failed_ids(tmp_path, "m")


def test_a_cached_pass_is_not_run():
    a, b = _case("a"), _case("b")
    passes = {cache.case_key(a, "m", False, "f")}
    to_run, cached = split_cached([a, b], "m", False, "f", passes)
    assert [c.id for c in to_run] == ["b"]
    assert [c.id for c in cached] == ["a"]


def test_no_cache_runs_everything():
    a = _case("a")
    passes = {cache.case_key(a, "m", False, "f")}
    to_run, cached = split_cached([a], "m", False, "f", passes, use_cache=False)
    assert [c.id for c in to_run] == ["a"] and cached == []


def test_the_new_options_parse():
    args = parse_args(["--rerun-failed", "--no-cache"])
    assert args.rerun_failed is True and args.no_cache is True
    assert parse_args([]).rerun_failed is False


def test_fingerprint_covers_limits_rendered_into_the_prompt(fake_root):
    svc = fake_root / "services/zerolag"
    before = cache.source_fingerprint(build=False)
    plan = svc / "zerolag/employees/plan.py"
    plan.write_text(plan.read_text() + "\n# MAX_GOALS changed\n")
    assert cache.source_fingerprint(build=False) != before


def test_a_failed_run_removes_the_old_pass():
    from zerolag.evals.run import updated_passes

    a, b = _case("a"), _case("b")
    key_a = cache.case_key(a, "m", False, "f")
    passes = updated_passes({key_a}, [a, b], {"a": ["wrong template"], "b": []}, "m", False, "f")
    assert key_a not in passes
    assert cache.case_key(b, "m", False, "f") in passes
