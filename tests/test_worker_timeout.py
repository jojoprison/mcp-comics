from __future__ import annotations

import asyncio

import pytest

from core.domain.job import Job, JobStatus
from core.infra.db import create_db_and_tables, session_scope
from workers import tasks


def _running_job(job_id: str) -> None:
    create_db_and_tables()
    with session_scope() as s:
        s.add(
            Job(
                id=job_id,
                provider="youtube",
                url="u",
                fingerprint=job_id,
                status=JobStatus.running.value,
                options={},
            )
        )


async def _hang(job_id: str) -> None:
    await asyncio.sleep(60)


@pytest.mark.asyncio
async def test_timed_out_job_becomes_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _running_job("slow")
    monkeypatch.setattr(tasks, "process_job", _hang)
    monkeypatch.setattr(tasks, "_DOWNLOAD_TIMEOUT", 0.05)
    await tasks.process_download(None, "slow")

    with session_scope() as s:
        job = s.get(Job, "slow")
        assert job is not None
        assert job.status == JobStatus.failed.value
        assert job.error and "время" in job.error


@pytest.mark.asyncio
async def test_worker_shutdown_leaves_job_for_arq_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _running_job("redeploy")
    monkeypatch.setattr(tasks, "process_job", _hang)
    task = asyncio.create_task(tasks.process_download(None, "redeploy"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with session_scope() as s:
        job = s.get(Job, "redeploy")
        assert job is not None
        assert job.status == JobStatus.running.value


def test_own_timeout_fires_before_arq() -> None:
    assert tasks.WorkerSettings.job_timeout > tasks._DOWNLOAD_TIMEOUT
