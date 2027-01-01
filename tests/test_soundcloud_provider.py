from __future__ import annotations

from typing import Any

import pytest

from core.errors import MediaUnavailableError
from providers.soundcloud_ytdlp.adapter import SoundCloudYtDlpProvider


@pytest.mark.asyncio
async def test_probe_downloadable(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = SoundCloudYtDlpProvider()

    async def fake_extract(
        url: str, download: bool, outtmpl: str | None = None
    ) -> dict[str, Any]:
        return {
            "id": 123,
            "title": "Test Track",
            "uploader": "Artist",
            "duration": 42,
            "thumbnail": "http://example.com/cover.jpg",
            "downloadable": True,
        }

    monkeypatch.setattr(provider, "_extract_info", fake_extract)

    res = await provider.probe("https://soundcloud.com/artist/test-track")
    assert res.can_download is True
    assert res.provider == "soundcloud"
    assert res.title == "Test Track"
    assert res.artist == "Artist"


@pytest.mark.asyncio
async def test_probe_not_downloadable(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = SoundCloudYtDlpProvider()

    async def fake_extract(
        url: str, download: bool, outtmpl: str | None = None
    ) -> dict[str, Any]:
        return {
            "id": 321,
            "title": "ND Track",
            "downloadable": False,
        }

    monkeypatch.setattr(provider, "_extract_info", fake_extract)

    res = await provider.probe("https://soundcloud.com/x/y")
    assert res.can_download is False
    assert res.reason_if_denied


@pytest.mark.asyncio
async def test_thirty_second_preview_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = SoundCloudYtDlpProvider()
    downloads: list[bool] = []

    async def fake_extract(
        url: str, download: bool, outtmpl: str | None = None
    ) -> dict[str, Any]:
        downloads.append(download)
        return {"id": 1, "duration": 30, "format_id": "http_mp3_0_1_preview"}

    monkeypatch.setattr(provider, "_extract_info", fake_extract)

    with pytest.raises(MediaUnavailableError):
        await provider.download("https://soundcloud.com/x/y", "x")
    assert downloads == [False]


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        # Плеер несёт внутри чужой адрес, общий экстрактор открыл бы его.
        (
            "https://w.soundcloud.com/player/?url=http://127.0.0.1/x",
            ["soundcloud.*"],
        ),
        # Короткую ссылку раскрывает только общий экстрактор.
        ("https://on.soundcloud.com/x", None),
    ],
)
async def test_generic_extractor_only_for_short_links(
    monkeypatch: pytest.MonkeyPatch, url: str, allowed: list[str] | None
) -> None:
    seen: list[dict] = []

    async def fake_run(self, url: str, download: bool, opts: dict) -> dict:
        seen.append(opts)
        return {}

    monkeypatch.setattr(SoundCloudYtDlpProvider, "_run_ytdlp", fake_run)
    await SoundCloudYtDlpProvider()._extract_info(url, False)
    assert seen[0].get("allowed_extractors") == allowed
