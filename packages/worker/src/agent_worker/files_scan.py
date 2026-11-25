"""Scanning uploaded files before any run can use them (ADR 0019 §3, #244).

The gateway stores an upload encrypted, `scanning`, and starts `FileScan` on the
ingestion workers, where ClamAV is. Clean: usable. Not: `refused`, with what was found,
and its bytes deleted. A scanner that can't be reached is retried, never taken as clean.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

SCAN_WORKFLOW = "FileScan"


@dataclass
class ScanRequest:
    tenant_id: str
    file_id: str


def scan_id(tenant_id: str, file_id: str) -> str:
    from .ids import scoped_id

    return scoped_id("scan", tenant_id, file_id)


@workflow.defn(name=SCAN_WORKFLOW)
class FileScanWorkflow:
    @workflow.run
    async def run(self, req: ScanRequest) -> str:
        return await workflow.execute_activity(
            "files.scan",
            req,
            start_to_close_timeout=timedelta(minutes=5),
            # ClamAV away (restarting, loading signatures): keep trying, never guess.
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=5),
                maximum_interval=timedelta(minutes=2),
                maximum_attempts=50,
            ),
        )


class FileScanActivities:
    def __init__(self, files: Any, vault: Any, scanner: Any) -> None:
        self.files, self.vault, self.scanner = files, vault, scanner  # FileIndex, FileVault

    def all(self) -> list[Any]:
        return [self.scan]

    @activity.defn(name="files.scan")
    async def scan(self, req: ScanRequest) -> str:
        row = await self.files.get(req.tenant_id, req.file_id)
        if row is None or row.state != "scanning":
            return row.state if row else "gone"
        data = await self.vault.get(req.tenant_id, req.file_id)
        result = await self.scanner.scan(data)  # ScannerUnavailable: retried
        if result.clean:
            await self.files.scanned(req.tenant_id, req.file_id, True, None)
            return "clean"
        await self.vault.delete(req.tenant_id, req.file_id)
        why = f"the virus scanner found {result.signature or 'something'}"
        await self.files.scanned(req.tenant_id, req.file_id, False, why)
        activity.logger.warning("file %s refused: %s", req.file_id, why)
        return "refused"
