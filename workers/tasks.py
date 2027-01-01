from __future__ import annotations

import asyncio
import logging
from typing import Any

from arq import cron
from arq.connections import RedisSettings

from core.domain.job import Job, JobStatus
from core.infra.db import create_db_and_tables, session_scope
from core.services.download_orchestrator import mark_failed, process_job
from core.services.owner_alert import alert_owner, warn_youtube_login
from core.services.redelivery import redeliver_pending
from core.services.retention import sweep_old_jobs
from core.settings import get_settings

_log = logging.getLogger(__name__)


async def startup(_: Any) -> None:
    create_db_and_tables()
    # Воркер один, значит «в работе» на старте — след убитого процесса. Иначе
    # такая загрузка висит вечно: досыл берёт только упавшие.
    with session_scope() as s:
        s.query(Job).filter_by(status=JobStatus.running.value).update(
            {"status": JobStatus.failed.value, "error": "Загрузка прервалась."}
        )


# Свой лимит, а не arq: тот снимает задачу через CancelledError — так же, как
# при остановке воркера, и отличить одно от другого изнутри нельзя.
_DOWNLOAD_TIMEOUT = 300.0


async def process_download(ctx: Any, job_id: str) -> None:
    try:
        # CancelledError не ловим: воркер останавливают, и arq сам повторит
        # джобу после старта.
        async with asyncio.timeout(_DOWNLOAD_TIMEOUT):
            await process_job(job_id)
    except TimeoutError as e:
        mark_failed(
            job_id, "Загрузка не уложилась в отведённое время и остановлена."
        )
        await alert_owner(job_id, e)
    except Exception as e:  # noqa: BLE001
        # Текст чужой ошибки — для лога: в нём бывают пути сервера.
        _log.exception("job %s failed", job_id)
        mark_failed(
            job_id, "Не получилось обработать файл. Попробуй другую ссылку."
        )
        await alert_owner(job_id, e)
        # Do not re-raise to keep ARQ from trying to
        # serialize complex exceptions
        return None


async def redeliver(ctx: Any) -> None:
    """Досылает файлы тем, у кого джоба упала, когда площадка снова отдаёт.

    Повтор самой джобы и есть проба «ожило ли»: отдельная проверка здоровья
    была бы вторым источником правды, который может разойтись с настоящей
    загрузкой. Пока площадка лежит, попытка просто не удаётся и счётчик
    растёт до потолка.
    """
    sent = await redeliver_pending()
    if sent:
        _log.info("redelivered %s file(s)", sent)


async def cleanup_storage(ctx: Any) -> None:
    """Удаляет каталоги джоб старше срока хранения (INF-1).

    Ждущих досыла чистка не трогает, поэтому порядок с досылом не важен:
    пересечься они могут только на джобе, которую досыл уже закрыл.
    """
    removed, freed = sweep_old_jobs()
    if removed:
        _log.info(
            "cleaned %s job dir(s), freed %.1f MB", removed, freed / 1048576
        )


async def check_youtube_login(ctx: Any) -> None:
    await warn_youtube_login()


# Resolve Redis settings from env via our settings provider
_settings = get_settings()


class WorkerSettings:  # pragma: no cover - settings container used by arq CLI
    functions = [process_download]
    # Раз в час: чаще смысла нет (окно блокировки у площадки — часы), реже
    # человек ждёт дольше необходимого. Минута не нулевая, чтобы не сходиться
    # с любыми другими часовыми задачами.
    # Ночью и раз в сутки: чистка сканирует весь каталог, а её результат
    # не нужен никому срочно.
    cron_jobs = [
        cron(redeliver, minute=17),
        cron(cleanup_storage, hour=4, minute=41),
        cron(check_youtube_login, weekday="mon", hour=11, minute=5),
    ]
    on_startup = startup
    redis_settings = RedisSettings.from_dsn(_settings.redis_url)
    max_jobs = 1
    # С запасом, чтобы первым срабатывал лимит в process_download.
    job_timeout = _DOWNLOAD_TIMEOUT + 30
