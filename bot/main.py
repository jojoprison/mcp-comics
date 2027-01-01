from __future__ import annotations

import asyncio
import html
import logging
import re
from collections import Counter
from contextlib import suppress

from aiogram import Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, Message

from core.domain.job import Job, JobStatus
from core.infra.db import session_scope
from core.services.provider_registry import detect_provider
from core.services.redelivery import (
    deliveries_last_day,
    mark_delivered,
    register_delivery,
)
from mcp_music_forge.tools.enqueue_download import enqueue_download
from storage.local_fs import final_audio

logger = logging.getLogger(__name__)

dp = Dispatcher()

_POLL_SECONDS = 3
_POLLS = 1200  # час ожидания
_MAX_ACTIVE = 5
_DAILY_LIMIT = 50
_active: Counter[int] = Counter()


def is_valid_url(text: str) -> bool:
    if not text:
        return False
    text = text.strip()
    if not (text.startswith("http://") or text.startswith("https://")):
        return False
    # 🛑 Список хостов здесь не держим: он был копией того, что уже объявлено
    # в провайдерах, и копия разъезжалась молча. Яндекс приехал с четырьмя
    # доменами (.ru/.com/.kz/.by), в боте оказался один — ссылку на
    # music.yandex.com провайдер умеет скачать, а бот отвечал «пришли
    # валидную ссылку». Спрашиваем тех, кто реально качает.
    return detect_provider(text) is not None


async def _edit(status_msg: Message, text: str) -> None:
    """Статус могли удалить, и отдаче файла это мешать не должно."""
    with suppress(TelegramAPIError):
        await status_msg.edit_text(text)


async def monitor_job(message: Message, job_id: str, delivery_id: str) -> None:
    """Ждёт джобу и отдаёт файл. Чего не отдал сам, дошлёт воркер."""
    status_msg = await message.answer(
        f"⏳ Job <code>{job_id}</code> queued. Waiting for result...",
        disable_notification=True,
    )

    for _ in range(_POLLS):
        with session_scope() as s:
            job = s.get(Job, job_id)
        if job and job.status == JobStatus.failed.value:
            error = html.escape(job.error or "Unknown error")
            await _edit(status_msg, f"❌ Job failed: {error}")
            return
        if job and job.status == JobStatus.succeeded.value:
            await _send_file(message, status_msg, job, delivery_id)
            return
        await asyncio.sleep(_POLL_SECONDS)

    await _edit(
        status_msg, "⏳ Очередь длинная. Пришлю файл сам, когда он будет готов."
    )


async def _send_file(
    message: Message, status_msg: Message, job: Job, delivery_id: str
) -> None:
    path = final_audio(job.id)
    if path is None:
        await _edit(status_msg, "❌ Файл не найден. Пришли ссылку ещё раз.")
        return

    await _edit(status_msg, "⬇️ Downloading finished! Uploading to Telegram...")
    try:
        await message.answer_audio(
            FSInputFile(path=path),
            title=job.title,
            performer=job.artist,
            duration=job.duration,
            caption=f"✅ Done! {html.escape(job.title or '')}",
        )
    except TelegramAPIError as exc:
        logger.error("Error sending file: %s", exc)
        await _edit(
            status_msg,
            "❌ Telegram не принял файл. Попробую ещё раз в течение часа.",
        )
        return

    mark_delivered(delivery_id)
    with suppress(TelegramAPIError):
        await status_msg.delete()


@dp.message(CommandStart())
async def command_start_handler(message: Message) -> None:
    user = message.from_user
    name = html.escape(user.full_name) if user else "there"
    await message.answer(
        f"Hello, {name}! Send me a YouTube, "
        "SoundCloud, Yandex Music, Spotify or Apple Music link to download."
    )


@dp.message()
async def handle_message(message: Message) -> None:
    found = re.search(r"https?://\S+", message.text or message.caption or "")
    # Ссылка в конце фразы или в скобках приходит вместе со знаком.
    url = found.group().rstrip(".,;:!?)]}>»\"'") if found else ""
    if not is_valid_url(url):
        await message.answer(
            "Please send a valid YouTube, SoundCloud, Yandex Music, "
            "Spotify or Apple Music link."
        )
        return

    # Очередь одна на всех, а площадки блокируют адрес за частые запросы.
    chat_id = message.chat.id
    if _active[chat_id] >= _MAX_ACTIVE:
        await message.answer(
            f"Уже качаю {_MAX_ACTIVE} твоих ссылок. Пришли эту ещё раз, когда "
            "они закончатся."
        )
        return
    if deliveries_last_day(chat_id) >= _DAILY_LIMIT:
        await message.answer(
            f"За сутки можно скачать {_DAILY_LIMIT} треков. Приходи завтра."
        )
        return

    # aiogram ведёт каждое сообщение отдельной задачей, поэтому ждать можно
    # прямо здесь: остальных это не держит.
    _active[chat_id] += 1
    try:
        job_id = (await enqueue_download(url)).job_id
        # До ожидания: если процесс ляжет посреди загрузки, воркер по этой
        # записи узнает, кому дослать файл.
        delivery_id = register_delivery(
            job_id=job_id, chat_id=chat_id, message_id=message.message_id
        )
        await monitor_job(message, job_id, delivery_id)
    except Exception:
        logger.exception("Failed to handle a link")
        with suppress(TelegramAPIError):
            await message.answer("❌ Что-то сломалось. Попробуй чуть позже.")
    finally:
        _active[chat_id] -= 1
