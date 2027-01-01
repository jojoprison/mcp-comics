from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlsplit

import httpx

from core.errors import (
    AuthRequiredError,
    MediaUnavailableError,
    ProviderError,
    TemporaryProviderError,
)
from core.ports.provider_port import ProbeResult, ProviderPort
from providers.soundcloud_ytdlp.adapter import SoundCloudYtDlpProvider
from providers.yandex_music.adapter import YandexMusicProvider

_T = TypeVar("_T")

_SPOTIFY_HOST = "open.spotify.com"
_APPLE_HOST = "music.apple.com"

# Spotify добавляет локаль в путь: /intl-de/track/<id>.
_SPOTIFY_TRACK_RE = re.compile(r"^(?:/intl-[\w-]+)?/track/([A-Za-z0-9]+)")
_APPLE_PATH_RE = re.compile(r"^/([a-z]{2})/(album|song)/(?:[^/]+/)?(\d+)")
_NEXT_DATA_RE = re.compile(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

# Хвосты, которых в каталоге другой площадки может не быть.
_TITLE_NOISE_RE = re.compile(
    r"[(\[].*?[)\]]|\s-\s.*remaster.*|\s(?:feat|ft)\.?\s.*", re.I
)
_ARTIST_SPLIT_RE = re.compile(r",|&|\s(?:feat|ft)\.?\s|\sx\s", re.I)


def _words(text: str) -> set[str]:
    plain = "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )
    return set(re.findall(r"\w+", plain))


# Списки прогоняем через _words: он разбирает «й» на «и» и значок, и слово,
# записанное как есть, не совпало бы никогда.
# Другая запись под тем же названием. Длительность её не всегда выдаёт:
# караоке и инструменталы обычно той же длины, что оригинал.
_VARIANT_WORDS = _words(
    "karaoke cover remix instrumental slowed reverb sped nightcore live "
    "acoustic tribute mashup 8d version demo "
    "караоке кавер ремикс минус минусовка версия демо"
)
# Слова, которые в названии чужой загрузки ничего не меняют.
_FILLER_WORDS = _words(
    "official audio video music lyrics lyric hd hq prod by free download "
    "explicit клип официальный"
)
# До разделителя, а не до конца: дальше может стоять второй трек попурри.
_FEAT_RE = re.compile(
    r"[(\[]?\b(?:feat|ft)\b\.?(?:(?!\s[-–—/|+]\s)[^)\]])*[)\]]?", re.I
)
_MAX_DURATION_DIFF = 3.0


@dataclass(frozen=True)
class TrackMeta:
    title: str
    artists: tuple[str, ...]
    duration: float

    @property
    def query(self) -> str:
        return f"{self.artists[0]} {self.title}"


@dataclass(frozen=True)
class Candidate:
    url: str
    title: str
    artist: str
    duration: float


def is_same_track(meta: TrackMeta, cand: Candidate) -> bool:
    """Строго: лучше честный отказ, чем чужой трек под видом нужного."""
    if abs(meta.duration - cand.duration) > _MAX_DURATION_DIFF:
        return False
    have = _words(f"{cand.title} {cand.artist}")
    title = _words(_TITLE_NOISE_RE.sub(" ", meta.title)) or _words(meta.title)
    if not title or not title <= have:
        return False
    if not any(w and w <= have for w in map(_words, meta.artists)):
        return False
    wanted = _words(f"{meta.title} {' '.join(meta.artists)}")
    if wanted & _VARIANT_WORDS != have & _VARIANT_WORDS:
        return False
    # Лишние слова в названии — другая запись. Замер 01.01.2027: без этого
    # вместо «Shape of You» приехало попурри «Shape of You / The Greatest /
    # Cheap Thrills» той же длины.
    extra = _words(_FEAT_RE.sub(" ", cand.title)) - wanted - _FILLER_WORDS
    return not extra


def _not_a_track(url: str) -> ProviderError:
    return ProviderError(
        "Нужна ссылка на один трек, а не на альбом, плейлист или исполнителя.",
        technical=url,
    )


def _parse_spotify(page: str) -> TrackMeta:
    match = _NEXT_DATA_RE.search(page)
    if not match:
        raise ValueError("no __NEXT_DATA__ in embed page")
    props = json.loads(match.group(1))["props"]["pageProps"]
    entity = props["state"]["data"]["entity"]
    return TrackMeta(
        title=entity["name"],
        artists=tuple(a["name"] for a in entity["artists"]),
        duration=entity["duration"] / 1000,
    )


def _parse_apple(payload: dict[str, Any], url: str) -> TrackMeta:
    if not payload["results"]:
        raise MediaUnavailableError(
            "Трек не найден в каталоге Apple Music.", technical=url
        )
    item = payload["results"][0]
    if item.get("wrapperType") != "track":
        raise _not_a_track(url)
    names = _ARTIST_SPLIT_RE.split(item["artistName"])
    return TrackMeta(
        title=item["trackName"],
        artists=tuple(n.strip() for n in names if n.strip()),
        duration=item["trackTimeMillis"] / 1000,
    )


async def _get(
    url: str, params: dict[str, str] | None = None
) -> httpx.Response:
    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0"},
    ) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        return resp


async def resolve(url: str) -> TrackMeta:
    """Название, исполнитель и длительность по ссылке — без ключей API."""
    parts = urlsplit(url)
    try:
        if parts.hostname == _SPOTIFY_HOST:
            match = _SPOTIFY_TRACK_RE.match(parts.path)
            if not match:
                raise _not_a_track(url)
            # Страница встраиваемого плеера: публичное API Spotify требует
            # ключей, а oEmbed не отдаёт ни исполнителя, ни длительность.
            page = await _get(
                f"https://{_SPOTIFY_HOST}/embed/track/{match.group(1)}"
            )
            return _parse_spotify(page.text)

        match = _APPLE_PATH_RE.match(parts.path)
        if not match:
            raise _not_a_track(url)
        country, kind, item_id = match.groups()
        # /album/<альбом>?i=<трек> — это ссылка на трек, без «i» на альбом.
        track_id = parse_qs(parts.query).get("i", [None])[0]
        if kind == "album" and not track_id:
            raise _not_a_track(url)
        resp = await _get(
            "https://itunes.apple.com/lookup",
            {"id": track_id or item_id, "country": country},
        )
        return _parse_apple(resp.json(), url)
    except ProviderError:
        raise
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise MediaUnavailableError(
                "Трек по этой ссылке не найден.", technical=str(exc)
            ) from exc
        raise _resolve_failed(exc) from exc
    except Exception as exc:
        raise _resolve_failed(exc) from exc


def _resolve_failed(exc: Exception) -> TemporaryProviderError:
    return TemporaryProviderError(
        "Не удалось прочитать данные трека по ссылке. Попробуй ещё раз через "
        "несколько минут.",
        technical=f"{type(exc).__name__}: {exc}",
    )


class CatalogLinkProvider(ProviderPort):
    """Spotify и Apple Music: звук там под DRM, поэтому сам файл не берём.

    По ссылке узнаём, что это за трек, и качаем ту же запись с площадки,
    которую уже умеем. Порядок по замеру 01.01.2027 на 20 треках из чартов
    Apple: в Яндексе нашлось 16, в SoundCloud 8.
    """

    name = "catalog_link"

    def __init__(self) -> None:
        self._yandex = YandexMusicProvider()
        self._soundcloud = SoundCloudYtDlpProvider()

    def can_handle(self, url: str) -> bool:
        try:
            return urlsplit(url).hostname in (_SPOTIFY_HOST, _APPLE_HOST)
        except ValueError:  # «https://[текст» — не адрес
            return False

    async def _from_first_source(
        self, url: str, action: Callable[[ProviderPort, str], Awaitable[_T]]
    ) -> _T:
        """Отказ площадки на любом шаге — повод спросить следующую."""
        meta = await resolve(url)
        failure: ProviderError | PermissionError | None = None
        for source in (self._yandex, self._soundcloud):
            try:
                for found in await source.search(meta.query):
                    cand = Candidate(**found)
                    if is_same_track(meta, cand):
                        return await action(source, cand.url)
            except (ProviderError, PermissionError) as exc:
                # Поправимый отказ важнее: по нему джобу повторят. Следом отказ
                # входа: это поломка у нас, о ней пишут владельцу.
                if getattr(failure, "retryable", False):
                    continue
                if isinstance(failure, AuthRequiredError) and not getattr(
                    exc, "retryable", False
                ):
                    continue
                failure = exc
        # Площадка лежала — «не нашёл» было бы неправдой: повтор поможет.
        if failure is not None:
            raise failure
        raise MediaUnavailableError(
            f"Не нашёл «{meta.artists[0]} — {meta.title}» на площадках, "
            "откуда умею качать. Пришли ссылку на этот трек с YouTube, "
            "SoundCloud или Яндекс.Музыки.",
            technical=f"no match for {meta}",
        )

    async def probe(self, url: str) -> ProbeResult:
        return await self._from_first_source(
            url, lambda source, found: source.probe(found)
        )

    async def download(
        self, url: str, dest_dir: str, *, respect_tou: bool = True
    ) -> tuple[str, ProbeResult]:
        return await self._from_first_source(
            url,
            lambda source, found: source.download(
                found, dest_dir, respect_tou=respect_tou
            ),
        )
