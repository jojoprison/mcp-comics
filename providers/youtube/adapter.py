from __future__ import annotations

import time
from collections import deque
from pathlib import Path
from typing import Any

from core.errors import (
    AuthRequiredError,
    BotCheckError,
    ProviderError,
    TrackAuthRequiredError,
)
from core.ports.provider_port import ProbeResult
from core.settings import get_settings
from providers.ytdlp_base import YtDlpProvider

_YOUTUBE_HOSTS = (
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
)


# 🛑 Без PO-токена намеренно. Замер 2027-01-01 с сервера, одни и те же ролики:
# с токеном bgutil 2.0.2 — 403 на файле в 4 случаях из 4, без него — 0 из 8.
# Часть его токенов негодная: Brainicism/bgutil-ytdlp-pot-provider#285.
_ANONYMOUS_OPTS: dict[str, Any] = {
    "cookiefile": None,
    "extractor_args": {
        "youtube": {
            "player_client": ["visionos", "tv_simply"],
            "fetch_pot": ["never"],
        }
    },
}

_OWNER_ONLY_URL = "https://www.youtube.com/playlist?list=WL"

# Аккаунт один, и частые запросы его погубят. Трек — это один запрос.
_LOGINS_PER_HOUR = 20
_logins: deque[float] = deque(maxlen=_LOGINS_PER_HOUR)


def _take_login() -> bool:
    now = time.monotonic()
    if len(_logins) == _LOGINS_PER_HOUR and now - _logins[0] < 3600:
        return False
    _logins.append(now)
    return True


def _login_can_help(exc: ProviderError) -> bool:
    """Чужой приватный ролик не откроется и со входом, а возраст — да."""
    text = exc.technical.lower()
    if isinstance(exc, TrackAuthRequiredError):
        return "confirm your age" in text
    # 403 на файле: так YouTube тоже закрывает помеченный адрес. Замер
    # 2027-01-01: повтор без входа получил 403 снова, со входом файл отдан.
    return (
        isinstance(exc, AuthRequiredError | BotCheckError)
        or "http error 403" in text
    )


class YouTubeProvider(YtDlpProvider):
    name = "youtube"
    hosts = _YOUTUBE_HOSTS
    fallback_ext = "webm"

    def _cookie_file(self) -> Path | None:
        return get_settings().youtube_cookie_file

    async def _extract_info(
        self,
        url: str,
        download: bool,
        outtmpl: str | None = None,
        **extra_opts: Any,
    ) -> dict[str, Any]:
        # Cookies — запасной шаг: они умирают примерно раз в месяц и рискуют
        # аккаунтом, а без входа YouTube чаще всего отдаёт и так.
        try:
            return await super()._extract_info(
                url, download, outtmpl, **{**_ANONYMOUS_OPTS, **extra_opts}
            )
        except ProviderError as exc:
            cookies = self._cookie_file()
            if (
                cookies is None
                or not cookies.is_file()
                or not _login_can_help(exc)
                or not _take_login()
            ):
                raise
        return await super()._extract_info(url, download, outtmpl, **extra_opts)

    async def login_problem(self) -> str | None:
        """Чем плох запасной вход. None — жив или не настроен.

        «Посмотреть позже» видит только владелец аккаунта, а обычный ролик
        открывается и без входа, поэтому ничего не доказывает.
        """
        cookies = self._cookie_file()
        if cookies is None:
            return None
        if not cookies.is_file():
            return "файла cookies нет на сервере"
        try:
            await super()._extract_info(_OWNER_ONLY_URL, False)
        except ProviderError as exc:
            return exc.technical
        return None

    def _extra_ydl_opts(self) -> dict[str, Any]:
        # Это опции запасного шага, с cookies. Без них — `_ANONYMOUS_OPTS`.
        #
        # tv_simply первым, и это не косметика: на видео, требующих входа,
        # клиенты web/mweb/ios/tv получают «подтвердите, что вы не бот», а
        # android отдаёт форматы без URL (SABR-only). Замер 28.08 на трёх
        # ссылках владельца: проходит только tv_simply.
        #
        # 🛑 `default` здесь НЕ запасной вариант и удалять его нельзя:
        # tv_simply не поддерживает cookies, и при заданном cookiefile
        # yt-dlp его молча пропускает («Skipping client "tv_simply" since
        # it does not support cookies»). Останется он один — падает
        # «Requested format is not available». То есть список покрывает два
        # непересекающихся режима: без cookies работает tv_simply, с
        # cookies — default. Замер 29.08: 18 загрузок подряд, 0 отказов.
        extractor_args: dict[str, dict[str, list[str]]] = {
            "youtube": {"player_client": ["tv_simply", "default"]}
        }

        # Proof-of-origin токен: YouTube требует его для выдачи медиапотока
        # и отдаёт 403 без него — особенно датацентровым адресам. Сам yt-dlp
        # токены не генерирует, их выдаёт плагин-провайдер (bgutil).
        # Пусто — плагин берёт свой дефолт 127.0.0.1:4416.
        pot_base_url = get_settings().youtube_pot_base_url
        if pot_base_url:
            extractor_args["youtubepot-bgutilhttp"] = {
                "base_url": [pot_base_url]
            }

        return {
            "force_ipv4": True,
            # Без этого незнакомый адрес на youtube.com уходит общему
            # экстрактору, а тот идёт по перенаправлениям куда угодно.
            "allowed_extractors": ["youtube.*"],
            # Решатель JS-челленджей: без него YouTube отдаёт «подтвердите,
            # что вы не бот» ещё на стадии метаданных.
            "remote_components": ["ejs:github"],
            "extractor_args": extractor_args,
        }

    async def probe(self, url: str) -> ProbeResult:
        # Ошибку не глушим: база уже перевела её в доменную с человеческим
        # текстом и признаком «имеет ли смысл повторять». Прежняя версия
        # ловила всё подряд и отдавала «Could not extract info from YouTube» —
        # под этим текстом три месяца пряталось требование авторизации.
        info = await self._extract_info(url, download=False)
        self._require_single_track(info)
        return self._describe(info)

    def _describe(self, info: dict[str, Any]) -> ProbeResult:
        normalized_id = (
            str(info.get("id")) if info.get("id") is not None else None
        )
        _dur = info.get("duration")
        duration = int(_dur) if isinstance(_dur, int | float | str) else None

        artwork_url = None
        if info.get("thumbnails"):
            # Последний в списке — самый крупный.
            artwork_url = info["thumbnails"][-1].get("url")
        elif info.get("thumbnail"):
            artwork_url = info.get("thumbnail")

        return ProbeResult(
            provider=self.name,
            can_download=True,
            normalized_id=normalized_id,
            title=info.get("title"),
            artist=info.get("uploader") or info.get("channel"),
            duration=duration,
            artwork_url=artwork_url,
            reason_if_denied=None,
        )

    async def download(
        self, url: str, dest_dir: str, *, respect_tou: bool = True
    ) -> tuple[str, ProbeResult]:
        # respect_tou для YouTube не применяется: пометки «автор разрешил
        # скачивание», как у SoundCloud, здесь не существует.
        Path(dest_dir).mkdir(parents=True, exist_ok=True)

        # Один запрос на трек, а не два: чем реже ходим, тем позже YouTube
        # закрывает адрес, и тем дольше живёт запасной аккаунт.
        def refuse_unfit(info: dict[str, Any], *, incomplete: Any) -> None:
            # yt-dlp зовёт это до загрузки. Записи плейлиста пропускаем:
            # такую ссылку целиком отклонит проверка ниже.
            if info.get("_type", "video") == "video":
                self._require_single_track(info)

        outtmpl = str(Path(dest_dir) / "%(title).180B.%(ext)s")
        info = await self._extract_info(
            url, download=True, outtmpl=outtmpl, match_filter=refuse_unfit
        )
        self._require_single_track(info)

        return self._downloaded_path(info, dest_dir), self._describe(info)
