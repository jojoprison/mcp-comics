from __future__ import annotations

import abc
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from core.errors import MediaUnavailableError


@dataclass
class ProbeResult:
    provider: str
    can_download: bool
    normalized_id: str | None
    title: str | None
    artist: str | None
    duration: int | None
    artwork_url: str | None
    reason_if_denied: str | None


class ProviderPort(abc.ABC):
    name: str

    @abc.abstractmethod
    def can_handle(self, url: str) -> bool:  # pragma: no cover - trivial
        ...

    @abc.abstractmethod
    async def probe(self, url: str) -> ProbeResult: ...

    @abc.abstractmethod
    async def download(
        self, url: str, dest_dir: str, *, respect_tou: bool = True
    ) -> tuple[str, ProbeResult]:
        """
        Download media into dest_dir and return (filepath, metadata).
        The filepath should point to an audio file (original) suitable for
        further processing.

        Args:
            url: media url
            dest_dir: target directory for download
            respect_tou: if True, download only when provider marks
                            downloadable;
                         if False, allow stream downloads (e.g., m3u8)
                            where possible
        """
        ...


# Telegram принимает от бота файлы до 50 МБ. Mp3 в лучшем качестве
# (320 кбит/с) занимает столько примерно за 20 минут.
MAX_DURATION_SECONDS = 20 * 60


def host_matches(url: str, hosts: Iterable[str]) -> bool:
    """Ссылка ведёт на одну из площадок или её поддомен.

    🛑 Сравнивать именно хост. Поиск подстроки пропускал
    `http://127.0.0.1:8033/?youtube.com`, и сервер шёл по чужому адресу.
    """
    # Обратную косую черту библиотеки разбирают по-разному: одна видит хост
    # до неё, другая после.
    if "\\" in url:
        return False
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:  # «https://[текст» — не адрес
        return False
    return any(host == h or host.endswith("." + h) for h in hosts)


def reject_too_long(duration: float | None) -> None:
    if (duration or 0) > MAX_DURATION_SECONDS:
        raise MediaUnavailableError(
            f"Запись длиннее {MAX_DURATION_SECONDS // 60} минут: Telegram не "
            "примет такой большой файл."
        )
