from __future__ import annotations

import asyncio

import pytest

from core.domain.job import Job, JobStatus
from core.infra.db import create_db_and_tables, session_scope
from workers import tasks


@pytest.mark.asyncio
async def test_timed_out_job_becomes_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_db_and_tables()
    with session_scope() as s:
        s.add(
            Job(
                id="slow",
                provider="youtube",
                url="u",
                fingerprint="slow",
                status=JobStatus.running.value,
                options={},
            )
        )

    async def hang(job_id: str) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(tasks, "process_job", hang)
    # arq снимает задачу именно так: wait_for отменяет её изнутри.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(tasks.process_download(None, "slow"), 0.05)

    with session_scope() as s:
        job = s.get(Job, "slow")
        assert job is not None
        assert job.status == JobStatus.failed.value
        assert job.error and "время" in job.error
