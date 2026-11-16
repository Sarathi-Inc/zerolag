import pytest_asyncio
from temporalio.testing import WorkflowEnvironment

from agent_worker.client import register_search_attributes


@pytest_asyncio.fixture(scope="session")
async def env():
    """One time-skipping Temporal test server for the whole session (no Docker needed)."""
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        await register_search_attributes(environment.client)
        await register_search_attributes(environment.client)  # registering twice is fine
        yield environment
