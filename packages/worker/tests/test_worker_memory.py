"""A long-running worker's heap doesn't grow with the number of runs.

Every run gets a fresh workflow sandbox. A library imported inside it, rather than
passed through, is re-imported for each run, and its copies can outlive the sandbox:
the heap then grows thousands of objects a run, and full GC pauses eventually trip
Temporal's 2-second deadlock check (and, in production, exhaust memory).
"""

import gc
import uuid

from worker_support import spec_of

from agent_engine import FakeConnectors, FakeModels
from agent_worker import TemporalEngine, build_worker

INPUT = {"message": "I was charged twice", "customer_email": "a@example.com"}
RUNS = 20
# Before the fix: ~4,800 objects a run with the default cache, ~14,500 with none.
# After: under 30. Fakes record each call, so a little growth is expected.
ALLOWED_PER_RUN = 500


async def test_the_heap_doesnt_grow_with_each_run(env):
    for cache in (0, 1000):  # every activation in a fresh sandbox; and as in production
        queue = f"q-{uuid.uuid4().hex[:8]}"
        executors = {
            "models": FakeModels({"classify": {"category": "billing", "urgent": True}}),
            "connectors": FakeConnectors({"file_ticket": {"ticket_id": "T-1"}}),
        }
        engine = TemporalEngine(env.client, spec_of("support-triage"), task_queue=queue)
        async with build_worker(
            env.client, task_queue=queue, max_cached_workflows=cache, **executors
        ):
            for _ in range(5):  # warm up: first imports, caches
                await engine.start(INPUT)
            gc.collect()
            before = len(gc.get_objects())
            for _ in range(RUNS):
                await engine.start(INPUT)
            gc.collect()
            per_run = (len(gc.get_objects()) - before) / RUNS
        assert per_run < ALLOWED_PER_RUN, f"cache={cache}: {per_run:.0f} objects retained a run"
