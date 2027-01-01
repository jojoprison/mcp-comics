from __future__ import annotations

from pathlib import Path
from typing import Any

from core.errors import MediaUnavailableError
from core.ports.provider_port import ProbeResult, host_matches
from core.settings import get_settings
from providers.ytdlp_base import YtDlpProvider

_SOUNDCLOUD_HOSTS = (
    "soundcloud.com",
    "m.soundcloud.com",
    "on.soundcloud.com",
)


class SoundCloudYtDlpProvider(YtDlpProvider):
    name = "soundcloud"
    hosts = _SOUNDCLOUD_HOSTS
    fallback_ext = "mp3"

    def _cookie_file(self) -> Path | None:
        return get_settings().soundcloud_cookie_file

    async def _extract_info(
        self,
        url: str,
        download: bool,
        outtmpl: str | None = None,
        **extra_opts: Any,
    ) -> dict[str, Any]:
        # 🛑 Общий экстрактор идёт по любому адресу, а ссылка на плеер
        # (w.soundcloud.com/player/?url=…) несёт чужой адрес внутри. Он нужен
        # только коротким ссылкам: их перенаправляет сам SoundCloud.
        if not host_matches(url, ("on.soundcloud.com",)):
            extra_opts["allowed_extractors"] = ["soundcloud.*"]
        return await super()._extract_info(url, download, outtmpl, **extra_opts)

    async def search(self, query: str) -> list[dict[str, Any]]:
        # extract_flat: длительность есть уже в выдаче, а полный разбор
        # каждого трека падал бы целиком на одном закрытом.
        info = await self._extract_info(
            f"scsearch10:{query}",
            download=False,
            extract_flat=True,
            playlist_items=None,
        )
        return [
            {
                "url": e.get("webpage_url") or e["url"],
                "title": e.get("title") or "",
                "artist": e.get("uploader") or "",
                "duration": e.get("duration") or 0,
            }
            for e in info.get("entries") or []
        ]

    async def probe(self, url: str) -> ProbeResult:
        info = await self._extract_info(url, download=False)
        self._require_single_track(info)
        # Трек по подписке SoundCloud отдаёт 30-секундным отрывком и выдаёт
        # его за обычный формат: без проверки пользователь получил бы огрызок.
        if "preview" in str(info.get("format_id")):
            raise MediaUnavailableError(
                "SoundCloud отдаёт этот трек без подписки только отрывком на "
                "30 секунд. Пришли ссылку на него из Spotify, Apple Music или "
                "Яндекс.Музыки."
            )
        # Качаем только то, что автор сам пометил доступным — этого требует ToU.
        downloadable = bool(
            info.get("downloadable") or info.get("download_url")
        )
        normalized_id = (
            str(info.get("id")) if info.get("id") is not None else None
        )
        _dur = info.get("duration")
        duration = int(_dur) if isinstance(_dur, int | float | str) else None
        artwork_url = (
            info.get("thumbnail") or info.get("thumbnails", [{}])[-1].get("url")
            if info.get("thumbnails")
            else None
        )
        reason = (
            None
            if downloadable
            else "Track is not marked as downloadable by uploader per ToU"
        )
        return ProbeResult(
            provider=self.name,
            can_download=downloadable,
            normalized_id=normalized_id,
            title=info.get("title"),
            artist=info.get("uploader") or info.get("artist"),
            duration=duration,
            artwork_url=artwork_url,
            reason_if_denied=reason,
        )

    async def download(
        self, url: str, dest_dir: str, *, respect_tou: bool = True
    ) -> tuple[str, ProbeResult]:
        Path(dest_dir).mkdir(parents=True, exist_ok=True)

        probe = await self.probe(url)
        if respect_tou and not probe.can_download:
            raise PermissionError(
                probe.reason_if_denied or "Track not allowed for download"
            )

        outtmpl = str(Path(dest_dir) / "%(title).180B.%(ext)s")
        info = await self._extract_info(url, download=True, outtmpl=outtmpl)

        return self._downloaded_path(info, dest_dir), probe
