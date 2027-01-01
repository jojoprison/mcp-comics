"""Путь человека в боте: предел, отдача файла, отметка «доставлено»."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.exceptions import TelegramBadRequest

from bot import main as bot
from core.domain.delivery import Delivery
from core.domain.job import Job, JobStatus
from core.infra.db import create_db_and_tables, session_scope
from core.settings import get_settings

URL = "https://youtu.be/abc"


class _Message:
    def __init__(self, text: str, message_id: int = 1) -> None:
        self.text, self.caption = text, None
        self.message_id = message_id
        self.chat = SimpleNamespace(id=7)
        self.log: list[str] = []
        self.audio: list[dict[str, Any]] = []
        self.audio_error: Exception | None = None
        self.status_gone = False

    async def answer(self, text: str, **_: Any) -> _Message:
        self.log.append(text)
        return self

    async def edit_text(self, text: str) -> None:
        if self.status_gone:
            raise TelegramBadRequest(None, "message to edit not found")
        self.log.append(text)

    async def delete(self) -> None:
        if self.status_gone:
            raise TelegramBadRequest(None, "message to delete not found")

    async def answer_audio(self, _: Any, **kwargs: Any) -> None:
        if self.audio_error:
            raise self.audio_error
        self.audio.append(kwargs)


@pytest.fixture(autouse=True)
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings().storage_dir = tmp_path / "data"
    create_db_and_tables()
    with session_scope() as s:
        s.query(Delivery).delete()
        s.query(Job).delete()
    bot._active.clear()
    monkeypatch.setattr(bot, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(bot, "_POLLS", 5)


def _job(status: JobStatus, **fields: Any) -> None:
    with session_scope() as s:
        s.add(
            Job(
                id="j1",
                provider="youtube",
                url=URL,
                fingerprint="j1",
                status=status.value,
                **fields,
            )
        )
    final = get_settings().storage_dir / "jobs" / "j1" / "final"
    final.mkdir(parents=True)
    (final / "cover.jpg").write_bytes(b"x")
    (final / "song.mp3").write_bytes(b"x")


@pytest.fixture
def enqueued(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []

    async def fake(url: str) -> SimpleNamespace:
        urls.append(url)
        return SimpleNamespace(job_id="j1")

    monkeypatch.setattr(bot, "enqueue_download", fake)
    return urls


def _delivered() -> list[bool]:
    with session_scope() as s:
        return [d.delivered_at is not None for d in s.query(Delivery).all()]


async def test_file_is_sent_and_marked_delivered(enqueued: list[str]) -> None:
    # «<» в названии ломал отправку: подпись уходит как HTML.
    _job(JobStatus.succeeded, title="I <3 U")
    message = _Message(f"лови {URL} огонь")
    message.status_gone = True  # человек удалил служебное сообщение
    await bot.handle_message(message)
    assert enqueued == [URL]
    assert message.audio[0]["caption"] == "✅ Done! I &lt;3 U"
    assert _delivered() == [True]


async def test_failed_send_stays_open_for_redelivery(
    enqueued: list[str],
) -> None:
    _job(JobStatus.succeeded)
    message = _Message(URL)
    message.audio_error = TelegramBadRequest(None, "Too Many Requests")
    await bot.handle_message(message)
    assert _delivered() == [False]


async def test_long_queue_promises_the_file_later(enqueued: list[str]) -> None:
    _job(JobStatus.running)
    message = _Message(URL)
    await bot.handle_message(message)
    assert "Пришлю файл сам" in message.log[-1]
    assert _delivered() == [False]


async def test_sixth_link_at_once_is_refused(enqueued: list[str]) -> None:
    _job(JobStatus.running)
    messages = [_Message(URL, message_id=i) for i in range(6)]
    await asyncio.gather(*(bot.handle_message(m) for m in messages))
    assert len(enqueued) == 5
    assert "Уже качаю" in messages[-1].log[0]
    # Место освобождается, и следующая ссылка проходит.
    await bot.handle_message(_Message(URL, message_id=9))
    assert len(enqueued) == 6


async def test_daily_limit(
    enqueued: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _job(JobStatus.succeeded)
    monkeypatch.setattr(bot, "_DAILY_LIMIT", 1)
    await bot.handle_message(_Message(URL, message_id=1))
    second = _Message(URL, message_id=2)
    await bot.handle_message(second)
    assert len(enqueued) == 1
    assert "За сутки" in second.log[0]


async def test_polling_is_restarted_after_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import main as api

    starts: list[int] = []

    class _Dispatcher:
        async def start_polling(self, *_: Any, **__: Any) -> None:
            starts.append(1)
            if len(starts) == 1:
                raise RuntimeError("telegram is down")
            await asyncio.Event().wait()

    async def no_sleep(_: float) -> None:
        return None

    real_wait = asyncio.wait_for
    monkeypatch.setattr(api.asyncio, "sleep", no_sleep)
    with pytest.raises(TimeoutError):
        await real_wait(api._keep_polling(_Dispatcher(), None), 0.1)
    assert len(starts) == 2
