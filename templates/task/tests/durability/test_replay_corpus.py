"""The replay corpus (spec §6.13, release gate): every recorded journal of a `task@1` task,
killed mid-way, must be finished by the current template.

Each case in `corpus/task@1.0/` (recorded by record_corpus.py, SQLite only: ruling R5) is
copied into a fresh render of the current template, which starts with `build: replay`, so
recover() takes the fork path. The fake model serves the manifest's replies. The task must
end as the uninterrupted run did, and no step the journal had finished may run again. The
files' sha256s are checked first: a corrupted corpus fails loudly instead of replaying.
"""

import hashlib
import importlib.util
import json
import shutil
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CORPUS = HERE / "corpus" / "task@1.0"
CASES = sorted(p for p in CORPUS.iterdir() if p.is_dir())


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


S = _load("task_durability_scenarios_replay", HERE / "scenarios.py")

pytestmark = pytest.mark.durability


class CorruptCorpus(AssertionError):
    pass


def verified(case: Path) -> dict:
    """The case's manifest, once every file it lists matches its sha256."""
    manifest = json.loads((case / "manifest.json").read_text())
    if not manifest.get("files"):
        raise CorruptCorpus(f"{case.name}: the manifest lists no files.")
    for name, digest in manifest["files"].items():
        path = case / name
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "missing"
        if actual != digest:
            raise CorruptCorpus(
                f"The replay corpus is corrupted: {case.name}/{name} has sha256 {actual}, "
                f"the manifest says {digest}. Restore it from git; never re-record an old case."
            )
    return manifest


def moved_to_now(db: Path, task_id: str) -> None:
    """Move every time in the copied task store forward, so the task was created a minute
    ago and the gaps between its times stay the same. The corpus is a fixed recording: left
    as recorded, the task passes the 24-hour expiry a day after recording, and recover()
    ends it `interrupted` instead of forking it. The recording itself is never changed."""
    con = sqlite3.connect(db)
    try:
        (created,) = con.execute("SELECT created_at FROM tasks WHERE id = ?", (task_id,)).fetchone()
        shift = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1) - _time(created)
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table in tables:
            cols = [
                c[1] for c in con.execute(f'PRAGMA table_info("{table}")') if c[2] == "DATETIME"
            ]
            for col in cols:
                rows = con.execute(
                    f'SELECT rowid, "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL'
                )
                con.executemany(
                    f'UPDATE "{table}" SET "{col}" = ? WHERE rowid = ?',
                    [(str(_time(v) + shift), rowid) for rowid, v in rows.fetchall()],
                )
        con.commit()
    finally:
        con.close()


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=None)


def test_the_corpus_has_the_three_cases():
    assert [c.name for c in CASES] == ["batch_midway", "research_finalise", "research_midway"]
    for case in CASES:
        m = verified(case)
        assert m["template"] == "task@1.0" and m["build"] == "local"
        assert m["finished"]["model"], case.name  # recorded mid-way, not at the start


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_replay_corpus(tmp_path, case):
    m = verified(case)
    scenario = S.Scenario(m["case"], {}, m["replies"], spec_task=m["spec_task"])
    services = S.Services(m["replies"])
    with S.served(services) as url, S.agent_for(tmp_path / "pkg", url, scenario) as agent:
        agent.edit_spec(lambda s: s.update(build="replay"))  # another build: the fork path
        data = agent.package / "data"
        shutil.rmtree(data, ignore_errors=True)
        data.mkdir()
        for name in m["files"]:
            shutil.copy2(case / name, data / name)
        moved_to_now(data / "tasks.db", m["task_id"])
        agent.start()
        got = S.outcome(agent, m["task_id"], scenario)
        task = agent.request("GET", f"/_test/tasks/{m['task_id']}").json()
    assert task["app_version"] == "task@1.0+replay"
    assert task["workflow_id"] == f"{m['task_id']}@task@1.0+replay"  # forked
    assert got == m["expected"]
    model, tools = Counter(services.model_log), Counter(services.tool_log)
    assert not set(model) & set(m["finished"]["model"]), (model, m["finished"])
    assert not set(tools) & set(m["finished"]["tools"]), (tools, m["finished"])
    assert all(n == 1 for n in (model + tools).values()), (model, tools)


def test_a_corrupted_corpus_fails_loudly(tmp_path):
    copy = tmp_path / CASES[0].name
    shutil.copytree(CASES[0], copy)
    db = copy / "tasks.db"
    raw = bytearray(db.read_bytes())
    raw[-1] ^= 0xFF
    db.write_bytes(bytes(raw))
    with pytest.raises(CorruptCorpus, match="tasks.db"):
        verified(copy)
    (copy / "dbos.sqlite").unlink()
    db.write_bytes(bytes(raw[:-1]) + bytes([raw[-1] ^ 0xFF]))  # tasks.db back as it was
    with pytest.raises(CorruptCorpus, match="dbos.sqlite has sha256 missing"):
        verified(copy)
