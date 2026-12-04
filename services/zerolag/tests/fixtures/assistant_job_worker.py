"""A Zerolag API process for the job runtime's kill/restart test (tests/test_assistant_jobs.py).

    python assistant_job_worker.py start <dir>   # starts a job, then runs until killed
    python assistant_job_worker.py resume <dir>  # DBOS resumes the job; prints how it ended

The databases and the secret key come from the environment (ZEROLAG_DATABASE_URL,
ZEROLAG_DBOS_DATABASE_URL, ZEROLAG_SECRET_KEY). The model is scripted: note, then hang (a
tool that blocks until the process is killed), then final_answer.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant_jobs_support import FakeTools, ScriptedModel, use

from zerolag.accounts.models import User
from zerolag.app import create_app
from zerolag.assistant import runtime as jobs
from zerolag.assistant.models import ACTIVE, AssistantJob, AssistantThread
from zerolag.config import Settings
from zerolag.runtime.target import FakeTarget

SCRIPT = [
    [use("note", {"text": "first"})],
    [use("hang")],
    [use("final_answer", {"text": "all done"})],
]


async def main(mode: str, work: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=os.environ["ZEROLAG_DATABASE_URL"],
        dbos_database_url=os.environ["ZEROLAG_DBOS_DATABASE_URL"],
        zerolag_secret_key=os.environ["ZEROLAG_SECRET_KEY"],
    )
    target = FakeTarget()
    app = create_app(settings, provider_keys={}, target=target, agent_http=target.client())
    tools = FakeTools(work / "runs.log")
    tools.register()
    app.state.assistant_model_caller = ScriptedModel(lambda turn, _: SCRIPT[turn]).caller
    await jobs.launch(app)
    sm = app.state.sessionmaker
    if mode == "start":
        async with sm() as db:
            user = User(email="worker@example.com", password_hash="x")
            db.add(user)
            await db.flush()
            thread = AssistantThread(owner_id=user.id, title="")
            db.add(thread)
            await db.commit()
        job_id = await jobs.start_job(
            app,
            owner_id=user.id,
            thread_id=thread.id,
            kind="test",
            messages=[{"role": "user", "content": "go"}],
        )
        (work / "job_id").write_text(job_id)
        await asyncio.sleep(3600)  # killed long before this
        return
    job_id = (work / "job_id").read_text()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 60
    while True:
        async with sm() as db:
            job = await db.get(AssistantJob, job_id)
        if job is not None and job.status not in ACTIVE:
            break
        if loop.time() > deadline:
            break
        await asyncio.sleep(0.1)
    print(json.dumps({"status": job.status if job else None, "error": job and job.error}))
    await jobs.shutdown()
    await app.state.agent_http.aclose()
    await app.state.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], Path(sys.argv[2])))
