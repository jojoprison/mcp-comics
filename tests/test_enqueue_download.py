from __future__ import annotations

from pathlib import Path

import pytest

from core.domain.delivery import Delivery
from core.domain.job import Job, JobStatus
from core.infra.db import create_db_and_tables, session_scope
from core.settings import get_settings
from mcp_music_forge.tools import enqueue_download as tool

URL = "https://youtu.be/abc"


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings().storage_dir = tmp_path / "data"
    create_db_and_tables()
    with session_scope() as s:
        s.query(Delivery).delete()
        s.query(Job).delete()

    async def fake(job_id: str) -> None:
        return None

    monkeypatch.setattr(tool, "enqueue_download_job", fake)


def _set(job_id: str, status: JobStatus, error: str | None = None) -> None:
    with session_scope() as s:
        job = s.get(Job, job_id)
        job.status, job.error = status.value, error


def _get(job_id: str) -> Job:
    with session_scope() as s:
        return s.get(Job, job_id)


async def test_failed_link_sent_again_forgets_the_old_error() -> None:
    job_id = (await tool.enqueue_download(URL)).job_id
    _set(job_id, JobStatus.failed, "старый отказ")
    assert (await tool.enqueue_download(URL)).job_id == job_id
    assert (_get(job_id).status, _get(job_id).error) == ("queued", None)


async def test_ready_link_is_redone_only_without_a_file() -> None:
    job_id = (await tool.enqueue_download(URL)).job_id
    final = get_settings().storage_dir / "jobs" / job_id / "final"
    final.mkdir(parents=True)
    (final / "a.mp3").write_bytes(b"x")
    _set(job_id, JobStatus.succeeded)
    await tool.enqueue_download(URL)
    assert _get(job_id).status == "succeeded"

    (final / "a.mp3").unlink()
    await tool.enqueue_download(URL)
    assert _get(job_id).status == "queued"


async def test_share_marks_do_not_make_a_new_job() -> None:
    async def job_of(url: str) -> str:
        return (await tool.enqueue_download(url)).job_id

    base = await job_of("https://www.youtube.com/watch?v=abc")
    assert base == await job_of(
        "https://www.youtube.com/watch?v=abc&si=XyZ&utm_source=tg#t=5"
    )
    # А ролик и трек альбома различаются именно параметром.
    assert base != await job_of("https://www.youtube.com/watch?v=abd")
    album = "https://music.apple.com/us/album/x/1?i="
    assert await job_of(album + "2") != await job_of(album + "3")


async def test_downloaded_address_is_the_one_used_to_find_repeats() -> None:
    plain = "https://www.youtube.com/watch?v=abc"
    job_id = (await tool.enqueue_download(plain + "&si=x;v=other#v=o")).job_id
    assert _get(job_id).url == plain


async def test_dead_queue_leaves_the_job_for_redelivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = (await tool.enqueue_download(URL)).job_id
    _set(job_id, JobStatus.failed, "старый отказ")

    async def no_redis(_: str) -> None:
        raise ConnectionError("redis")

    monkeypatch.setattr(tool, "enqueue_download_job", no_redis)
    with pytest.raises(ConnectionError):
        await tool.enqueue_download(URL)
    assert _get(job_id).status == "failed"
