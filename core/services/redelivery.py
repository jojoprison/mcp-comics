from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

from sqlmodel import and_, col, func, or_

from core.domain.delivery import MAX_ATTEMPTS, Delivery
from core.domain.job import Job, JobStatus
from core.infra.db import session_scope
from core.services.download_orchestrator import mark_failed, process_job
from core.services.telegram_delivery import send_audio_reply
from storage.local_fs import final_audio

_log = logging.getLogger(__name__)

# Столько готовый файл считается делом бота: он отправляет его сам.
_BOT_HEAD_START = timedelta(minutes=10)

_REDELIVERY_CAPTION = (
    "✅ Готово — файл, который не доехал в прошлый раз. Извини за задержку."
)


def register_delivery(
    job_id: str, chat_id: int, message_id: int | None = None
) -> str:
    """Запоминает, кому отдать результат джобы.

    🛑 Вызывается ПРЯМО, без HTTP. Первая редакция выставляла это эндпоинтом
    `POST /deliveries` — и получалась дыра: api слушал тогда `0.0.0.0:8033`
    без аутентификации, то есть кто угодно мог зарегистрировать доставку на
    чужой `chat_id` и заставить бота слать файлы чужим людям. Порт с тех пор
    закрыт (`API_HOST=127.0.0.1`), но эндпоинт всё равно не нужен: защита не
    должна держаться на том, что снаружи никто не достучится. Эндпоинт не нужен
    вовсе: бот поллится ВНУТРИ процесса api и ходил бы по HTTP сам к себе.

    Регистрируем в момент постановки, а не при выдаче: если процесс упадёт
    между ними — а это ровно тот случай, ради которого досыл и существует, —
    записывать будет уже некому.
    """
    with session_scope() as s:
        # Повтор той же ссылки тем же сообщением не должен плодить дубли:
        # файл пришёл бы человеку дважды.
        existing = (
            s.query(Delivery)
            .filter_by(job_id=job_id, chat_id=chat_id, message_id=message_id)
            .first()
        )
        if existing:
            return existing.id

        row = Delivery(job_id=job_id, chat_id=chat_id, message_id=message_id)
        s.add(row)
        s.flush()
        return row.id


def deliveries_last_day(chat_id: int) -> int:
    since = datetime.now() - timedelta(days=1)
    with session_scope() as s:
        return (
            s.query(Delivery)
            .filter(
                col(Delivery.chat_id) == chat_id,
                col(Delivery.created_at) > since,
            )
            .count()
        )


def pending_job_ids() -> list[str]:
    """Джобы, которых кто-то ждёт: упавшие и готовые, но не отданные.

    Готовый файл бот обычно отдаёт сам и ставит `delivered_at`. Не отдал —
    значит, api перезапустили, Telegram ответил ошибкой или очередь была
    длиннее, чем бот готов ждать. Первыми идут те, кого пробовали реже.
    """
    settled = datetime.now() - _BOT_HEAD_START
    with session_scope() as s:
        rows = (
            s.query(col(Delivery.job_id))
            .join(Job, col(Job.id) == Delivery.job_id)
            .filter(
                col(Delivery.delivered_at).is_(None),
                col(Delivery.attempts) < MAX_ATTEMPTS,
                or_(
                    col(Job.status) == JobStatus.failed.value,
                    and_(
                        col(Job.status) == JobStatus.succeeded.value,
                        col(Job.updated_at) < settled,
                        col(Delivery.created_at) < settled,
                    ),
                ),
            )
            .group_by(col(Delivery.job_id))
            .order_by(func.min(Delivery.attempts))
            .all()
        )
    return [r[0] for r in rows]


async def redeliver_pending() -> int:
    """Повторяет упавшие джобы и досылает результат всем, кто его ждёт.

    Повтор самой джобы и есть проба «площадка ожила»: отдельная проверка
    здоровья была бы вторым источником правды, который может разойтись с
    настоящей загрузкой.

    Возвращает число фактически отправленных файлов.
    """
    delivered = 0
    # Площадка лежит — остальные её ссылки в этот час не трогаем: они заняли
    # бы единственный воркер и лишний раз постучались бы с нашего адреса.
    down: set[str] = set()

    for job_id in pending_job_ids():
        with session_scope() as s:
            job = s.get(Job, job_id)
            if job is None or (
                job.status == JobStatus.failed.value and job.provider in down
            ):
                continue
            provider = job.provider

        try:
            await process_job(job_id)
        except asyncio.CancelledError:
            # Cron снят по таймауту. Без этого джоба осталась бы «выполняется»
            # и в следующую выборку ждущих уже не попала бы.
            mark_failed(job_id, "Досыл прерван: загрузка шла долго.")
            _bump_attempts(job_id, "redelivery cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - повтор не должен ронять цикл
            _log.warning("redelivery: job %s still failing: %s", job_id, exc)
            mark_failed(job_id, "Не получилось обработать файл.")

        with session_scope() as s:
            job = s.get(Job, job_id)
            status = job.status if job else None
            title, artist, duration = (
                (job.title, job.artist, job.duration) if job else (None,) * 3
            )

        if status != JobStatus.succeeded.value:
            _bump_attempts(job_id, "job still failing")
            if job_id in pending_job_ids():
                down.add(provider)
            continue

        path = final_audio(job_id)
        if path is None:
            # 🛑 Не помечать доставленным: статус успешный, а файла нет
            # (каталог могли почистить). Отметка здесь потеряла бы человека
            # навсегда — в следующую выборку он уже не попадёт.
            _bump_attempts(job_id, "audio file missing on disk")
            continue

        delivered += await _send_to_waiters(
            job_id, path, title, artist, duration
        )

    return delivered


async def _send_to_waiters(
    job_id: str,
    path: Path,
    title: str | None,
    artist: str | None,
    duration: int | None,
) -> int:
    sent = 0
    served: set[int] = set()
    for delivery_id, chat_id, message_id in _waiters_of(job_id):
        if chat_id in served:
            continue
        try:
            await send_audio_reply(
                chat_id=chat_id,
                message_id=message_id,
                path=path,
                title=title,
                artist=artist,
                duration=duration,
                caption=_REDELIVERY_CAPTION,
            )
        except Exception as exc:  # noqa: BLE001
            # Один заблокировал бота — остальные всё равно получат файл.
            _log.warning("redelivery: send to chat %s failed: %s", chat_id, exc)
            _mark_error(delivery_id, str(exc))
            continue

        mark_delivered(delivery_id)
        served.add(chat_id)
        sent += 1

    return sent


def _waiters_of(job_id: str) -> list[tuple[str, int, int | None]]:
    with session_scope() as s:
        rows = (
            s.query(Delivery)
            .filter(
                col(Delivery.job_id) == job_id,
                col(Delivery.delivered_at).is_(None),
                col(Delivery.attempts) < MAX_ATTEMPTS,
            )
            .all()
        )
        return [(r.id, r.chat_id, r.message_id) for r in rows]


def _bump_attempts(job_id: str, reason: str) -> None:
    with session_scope() as s:
        rows = (
            s.query(Delivery)
            .filter(
                col(Delivery.job_id) == job_id,
                col(Delivery.delivered_at).is_(None),
            )
            .all()
        )
        for row in rows:
            row.attempts += 1
            row.last_error = reason
            s.add(row)


def mark_delivered(delivery_id: str) -> None:
    """Закрывает и прежние запросы этого чата: файл у человека уже есть."""
    with session_scope() as s:
        row = s.get(Delivery, delivery_id)
        if row:
            s.query(Delivery).filter(
                col(Delivery.job_id) == row.job_id,
                col(Delivery.chat_id) == row.chat_id,
                col(Delivery.delivered_at).is_(None),
            ).update({"delivered_at": datetime.now(), "last_error": None})


def _mark_error(delivery_id: str, error: str) -> None:
    with session_scope() as s:
        row = s.get(Delivery, delivery_id)
        if row:
            row.attempts += 1
            row.last_error = error
            s.add(row)
