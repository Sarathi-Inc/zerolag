import pytest_asyncio
from temporalio.testing import WorkflowEnvironment


@pytest_asyncio.fixture(scope="session")
async def env():
    """One time-skipping Temporal test server for the whole session (no Docker needed)."""
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        yield environment
