"""Record the replay corpus: `uv run python templates/task/tests/durability/record_corpus.py`.

Not a test. For each case it runs the scenario once uninterrupted (the expected outcome),
then again in a real agent process that it `kill -9`s at the case's point, and keeps that
agent's data directory (`tasks.db`, `dbos.sqlite`: checkpointed into one file each and
vacuumed, so they stay small) in `corpus/task@<version>/<case>/` with a `manifest.json`:
- the template version and build the journal was recorded with;
- the scripted model replies a replay needs to finish (and the agent.yaml `task:` changes);
- the steps that had finished (model turns and tool calls, from the saved turns), which a
  replay must never run again;
- the expected outcome, and the sha256 of each file (test_replay_corpus checks them first).

The corpus is compacted before it is checked in: each database's WAL is checkpointed into
the main file (so no WAL or shm file is left, and no frame is waiting in one) and the file
is vacuumed. A replay therefore reads exactly the bytes the sha256 in the manifest names.

Record a new corpus directory for each new template major; never re-record an old one
(it stands for journals that real agents of that version left behind).
"""

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
from importlib.metadata import version as package_version
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scenarios as S

TEMPLATE = yaml.safe_load((S.H.TEMPLATES / "task" / "template.yaml").read_text())
CORPUS = HERE / "corpus" / f"task@{TEMPLATE['version']}"
FILES = ("tasks.db", "dbos.sqlite")
CASES = {
    # case: (scenario, hold) — no hold: kill once two batch items are done
    "research_midway": (S.RESEARCH, {"hold_tool": "R1"}),
    "batch_midway": (S.BATCH, {}),
    "research_finalise": (S.FINALISE, {"hold_model": "finalise"}),
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compact(src_dir: Path, dest_dir: Path) -> None:
    """Copy each database with its WAL, fold the WAL in, and vacuum: one small file each."""
    dest_dir.mkdir(parents=True)
    for name in FILES:
        for suffix in ("", "-wal", "-shm"):
            if (src_dir / f"{name}{suffix}").exists():
                shutil.copy2(src_dir / f"{name}{suffix}", dest_dir / f"{name}{suffix}")
        db = sqlite3.connect(dest_dir / name)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA page_size=1024")  # mostly near-empty tables: small pages
        db.execute("VACUUM")
        db.close()
        for suffix in ("-wal", "-shm"):
            (dest_dir / f"{name}{suffix}").unlink(missing_ok=True)


def finished_steps(tasks_db: Path, task_id: str) -> dict[str, list[str]]:
    """The model turns and tool calls whose step had saved its turn: done, never re-run."""
    db = sqlite3.connect(tasks_db)
    rows = db.execute(
        "SELECT step_key, messages FROM task_turns WHERE task_id = ?", (task_id,)
    ).fetchall()
    db.close()
    model, tools = set(), set()
    for step_key, raw in rows:
        record = json.loads(raw)
        if record.get("kind") == "model":
            base, _, turn = step_key.rpartition("turn")
            item = base.removesuffix(":")
            model.add(f"{S.ITEMS[int(item.removeprefix('item'))]}:{turn}" if item else turn)
        elif record.get("tool_use", {}).get("name") == "web_search":
            tools.add(record["tool_use"]["input"]["query"])
    return {"model": sorted(model), "tools": sorted(tools)}


def record(name: str, scenario: S.Scenario, hold: dict, work: Path) -> None:
    expected = S.run_uninterrupted(work / "uninterrupted", scenario)
    services = S.Services(scenario.script, **hold)
    with S.served(services) as url, S.agent_for(work / "pkg", url, scenario) as agent:
        agent.start()
        task_id = S.create(agent, scenario)
        if hold:
            services.wait_held()
        else:

            def two_done():
                done = [i for i in S.items(agent, task_id) if i["status"] == "succeeded"]
                return len(done) >= 2

            S.wait_until(two_done, what="two items to finish")
        agent.kill_9()
        services.release()
        build = agent.package / "agent.yaml"
        recorded_build = yaml.safe_load(build.read_text())["build"]
        staged = work / "staged"
        compact(agent.package / "data", staged)
    manifest = {
        "case": name,
        "template": f"task@{TEMPLATE['version']}",
        "build": recorded_build,
        "dbos": package_version("dbos"),
        "task_id": task_id,
        "spec_task": scenario.spec_task,
        "replies": scenario.script,
        "finished": finished_steps(staged / "tasks.db", task_id),
        "expected": expected,
        "files": {f: sha256(staged / f) for f in FILES},
    }
    out = CORPUS / name
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for f in FILES:
        shutil.copy2(staged / f, out / f)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    sizes = ", ".join(f"{f} {(out / f).stat().st_size // 1024} KB" for f in FILES)
    print(f"recorded {name}: {manifest['finished']} ({sizes})")


def main() -> None:
    only = set(sys.argv[1:])
    for name, (scenario, hold) in CASES.items():
        if only and name not in only:
            continue
        with tempfile.TemporaryDirectory(prefix=f"corpus_{name}_") as work:
            record(name, scenario, hold, Path(work))


if __name__ == "__main__":
    main()
