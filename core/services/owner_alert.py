from __future__ import annotations

import hashlib
import logging
import time

from aiogram import Bot

from core.domain.job import Job
from core.errors import (
    AuthRequiredError,
    ProviderError,
    TemporaryProviderError,
    TrackAuthRequiredError,
)
from core.infra.db import session_scope
from core.settings import get_settings
from providers.youtube.adapter import YouTubeProvider

_log = logging.getLogger(__name__)

_QUIET_SECONDS = 24 * 3600
_SEND_TIMEOUT = 10


def _is_our_problem(exc: Exception) -> bool:
    """Удалённый или закрытый трек, ссылка не на трек — не поломка."""
    if isinstance(exc, TrackAuthRequiredError):
        return False
    if isinstance(exc, ProviderError):
        return isinstance(exc, AuthRequiredError | TemporaryProviderError)
    return not isinstance(exc, PermissionError)


async def alert_owner(job_id: str, exc: Exception) -> None:
    """Пишет владельцу, что площадка не отдаёт файлы.

    Об одной причине на одной площадке — не чаще раза в сутки. Сбой самой
    отправки джобу не роняет.
    """
    settings = get_settings()
    chat_id, token = settings.owner_chat_id, settings.telegram_bot_token
    if not chat_id or not token or not _is_our_problem(exc):
        return

    try:
        with session_scope() as s:
            job = s.get(Job, job_id)
            if job is None:
                return
            provider, url = job.provider, job.url

        # У чужих исключений текст меняется от раза к разу, поэтому по типу.
        known = isinstance(exc, ProviderError)
        reason = str(exc) if known else type(exc).__name__
        key = hashlib.sha256(f"{provider}:{reason}".encode()).hexdigest()
        mark = settings.storage_dir / "alerts" / key[:16]
        if mark.exists() and time.time() - mark.stat().st_mtime < (
            _QUIET_SECONDS
        ):
            return

        await _send(
            token,
            chat_id,
            f"⚠️ Не качается: {provider}\n{reason}\n{url}\n\n"
            "О той же причине напомню не раньше чем через сутки.",
        )
        # Только после отправки: иначе сбой сети заглушил бы сообщение.
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
    except Exception as err:  # noqa: BLE001
        _log.warning("owner alert failed: %s", type(err).__name__)


async def warn_youtube_login() -> None:
    """Раз в неделю проверяет запасной вход, пока он ещё не понадобился."""
    settings = get_settings()
    chat_id, token = settings.owner_chat_id, settings.telegram_bot_token
    if not chat_id or not token:
        return
    problem = await YouTubeProvider().login_problem()
    if problem is None:
        _log.info("youtube login is fine")
        return
    await _send(
        token,
        chat_id,
        "⚠️ Запасной вход на YouTube не сработал. Сейчас бот может качать и "
        "без него, но войти заново лучше заранее.\n\n"
        f"Ответ YouTube: {problem[:300]}",
    )


async def _send(token: str, chat_id: int, text: str) -> None:
    bot = Bot(token=token)
    try:
        await bot.send_message(
            chat_id,
            text,
            disable_web_page_preview=True,
            request_timeout=_SEND_TIMEOUT,
        )
    finally:
        await bot.session.close()
