from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from core.domain.job import Job, JobStatus
from core.errors import (
    AuthRequiredError,
    BotCheckError,
    MediaUnavailableError,
    ProviderError,
    TrackAuthRequiredError,
)
from core.infra.db import create_db_and_tables, session_scope
from core.services import download_orchestrator, owner_alert
from core.settings import AppSettings, get_settings
from workers import tasks


@pytest.fixture
def sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> list[tuple[int, str]]:
    settings = get_settings()
    settings.storage_dir = tmp_path / "data"
    settings.owner_chat_id = 42
    settings.telegram_bot_token = "t"  # noqa: S105
    create_db_and_tables()
    with session_scope() as s:
        s.query(Job).delete()
        for provider in ("youtube", "soundcloud"):
            s.add(
                Job(
                    id=provider,
                    provider=provider,
                    url=f"https://{provider}.test/1",
                    fingerprint=provider,
                    status=JobStatus.queued.value,
                    options={},
                )
            )
    out: list[tuple[int, str]] = []

    async def fake_send(token: str, chat_id: int, text: str) -> None:
        out.append((chat_id, text))

    monkeypatch.setattr(owner_alert, "_send", fake_send)
    return out


async def test_same_reason_is_sent_once_a_day(
    sent: list[tuple[int, str]],
) -> None:
    for _ in range(2):
        await owner_alert.alert_owner("youtube", BotCheckError("бот"))
    assert len(sent) == 1
    chat_id, text = sent[0]
    assert chat_id == 42
    assert "youtube" in text and "бот" in text and "youtube.test/1" in text

    # Другая причина и другая площадка первой не глушатся.
    await owner_alert.alert_owner("youtube", AuthRequiredError("cookies"))
    await owner_alert.alert_owner("soundcloud", BotCheckError("бот"))
    assert len(sent) == 3

    day_ago = time.time() - 24 * 3600 - 1
    for mark in (get_settings().storage_dir / "alerts").iterdir():
        os.utime(mark, (day_ago, day_ago))
    await owner_alert.alert_owner("youtube", BotCheckError("бот"))
    assert len(sent) == 4


@pytest.mark.parametrize(
    "exc",
    [
        MediaUnavailableError("удалено"),
        TrackAuthRequiredError("возраст"),
        ProviderError("ссылка не на трек"),
        PermissionError("автор запретил"),
    ],
)
async def test_track_problem_is_not_reported(
    sent: list[tuple[int, str]], exc: Exception
) -> None:
    await owner_alert.alert_owner("youtube", exc)
    assert sent == []


async def test_failed_send_is_retried_next_time(
    sent: list[tuple[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    working = owner_alert._send

    async def broken(*_: object) -> None:
        raise OSError("нет сети")

    monkeypatch.setattr(owner_alert, "_send", broken)
    await owner_alert.alert_owner("youtube", BotCheckError("бот"))
    monkeypatch.setattr(owner_alert, "_send", working)
    await owner_alert.alert_owner("youtube", BotCheckError("бот"))
    assert len(sent) == 1


async def test_provider_failure_reaches_owner(
    sent: list[tuple[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Dead:
        async def download(self, *_: object, **__: object) -> None:
            raise AuthRequiredError("cookies умерли")

    monkeypatch.setattr(
        download_orchestrator.provider_registry,
        "detect_provider",
        lambda url: Dead(),
    )
    await tasks.process_download(None, "youtube")

    assert len(sent) == 1 and "cookies умерли" in sent[0][1]
    with session_scope() as s:
        job = s.get(Job, "youtube")
        assert job is not None and job.status == JobStatus.failed.value


@pytest.mark.parametrize("exc", [TimeoutError(), RuntimeError("ffmpeg")])
async def test_worker_crash_reaches_owner(
    sent: list[tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
) -> None:
    async def boom(job_id: str) -> None:
        raise exc

    monkeypatch.setattr(tasks, "process_job", boom)
    await tasks.process_download(None, "youtube")
    assert len(sent) == 1 and type(exc).__name__ in sent[0][1]


def test_empty_owner_means_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OWNER_CHAT_ID", "")
    assert AppSettings().owner_chat_id is None
    monkeypatch.setenv("OWNER_CHAT_ID", "42")
    assert AppSettings().owner_chat_id == 42
