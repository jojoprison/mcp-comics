from __future__ import annotations

import json
from typing import Any

import pytest

from core.errors import (
    AuthRequiredError,
    MediaUnavailableError,
    ProviderError,
    TemporaryProviderError,
)
from core.services.provider_registry import detect_provider
from providers.catalog_link import adapter as cl
from providers.catalog_link.adapter import (
    Candidate,
    CatalogLinkProvider,
    TrackMeta,
    is_same_track,
)

_META = TrackMeta("Blinding Lights", ("The Weeknd",), 200.04)


def _cand(title: str, artist: str = "The Weeknd", dur: float = 200) -> Any:
    return {
        "url": f"https://x/{title}",
        "title": title,
        "artist": artist,
        "duration": dur,
    }


def _same(meta: TrackMeta, *args: Any) -> bool:
    return is_same_track(meta, Candidate(**_cand(*args)))


@pytest.mark.parametrize(
    "args",
    [
        ("Blinding Lights",),
        # На SoundCloud исполнитель часто стоит в названии.
        ("The Weeknd - Blinding Lights", "reuploads"),
        ("Blinding Lights", "The Weeknd", 203),
        ("Blinding Lights (Official Audio)", "The Weeknd"),
        ("Blinding Lights (feat. Somebody Else)", "The Weeknd"),
        ("Blinding Lights (официальный клип)", "The Weeknd"),
    ],
)
def test_match_accepts_same_recording(args: tuple[Any, ...]) -> None:
    assert _same(_META, *args)


@pytest.mark.parametrize(
    "args",
    [
        ("Blinding Lights", "Hit The Button Karaoke"),
        ("Blinding Lights Karaoke", "The Weeknd"),
        ("Blinding Lights Remix", "The Weeknd"),
        ("Save Your Tears", "The Weeknd"),
        # Попурри той же длины — настоящая ошибка с прода.
        ("The Weeknd & Sia - Blinding Lights / Cheap Thrills", "someone"),
        ("The Weeknd ft. Sia - Blinding Lights / Cheap Thrills", "someone"),
        # 30 секунд — отрывок, который SoundCloud отдаёт без подписки.
        ("Blinding Lights", "The Weeknd", 30),
        ("Blinding Lights", "The Weeknd", 204),
    ],
)
def test_match_rejects_other_recording(args: tuple[Any, ...]) -> None:
    assert not _same(_META, *args)


def test_match_ignores_title_tail_but_not_version() -> None:
    feat = TrackMeta("Marmalade (feat. Mav-d)", ("Miyagi", "Andy Panda"), 200)
    assert _same(feat, "Marmalade", "Miyagi, Andy Panda")
    old = TrackMeta("Help! - Remastered 2009", ("The Beatles",), 200)
    assert _same(old, "Help!", "The Beatles")
    live = TrackMeta("Stand By Me (Live at The Shop)", ("Ashe",), 200)
    assert _same(live, "Stand By Me Live at The Shop", "Ashe")
    assert not _same(live, "Stand By Me", "Ashe")
    # Перезапись той же длины, что и оригинал.
    taylor = TrackMeta("Love Story (Taylor's Version)", ("Taylor Swift",), 200)
    assert _same(taylor, "Love Story (Taylor’s Version)", "Taylor Swift")
    assert not _same(taylor, "Love Story", "Taylor Swift")


def test_registry_routes_only_real_hosts() -> None:
    for url in (
        "https://open.spotify.com/track/abc?si=1",
        "https://music.apple.com/us/album/x/1?i=2",
    ):
        provider = detect_provider(url)
        assert provider is not None and provider.name == "catalog_link"
    assert detect_provider("https://evil.example/open.spotify.com/track/a") is (
        None
    )
    # Не адрес: бот должен ответить «пришли ссылку», а не упасть молча.
    assert detect_provider("https://[foo") is None


class _Resp:
    def __init__(self, text: str) -> None:
        self.text = text

    def json(self) -> Any:
        return json.loads(self.text)


def _fake_get(
    monkeypatch: pytest.MonkeyPatch, body: str
) -> list[tuple[str, Any]]:
    calls: list[tuple[str, Any]] = []

    async def get(url: str, params: Any = None) -> _Resp:
        calls.append((url, params))
        return _Resp(body)

    monkeypatch.setattr(cl, "_get", get)
    return calls


@pytest.mark.asyncio
async def test_resolve_spotify(monkeypatch: pytest.MonkeyPatch) -> None:
    entity = {
        "name": "Blinding Lights",
        "artists": [{"name": "The Weeknd"}],
        "duration": 200040,
    }
    data = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    calls = _fake_get(
        monkeypatch,
        '<script id="__NEXT_DATA__" type="application/json">'
        f"{json.dumps(data)}</script>",
    )
    meta = await cl.resolve("https://open.spotify.com/intl-de/track/0Vj?si=x")
    assert meta == _META
    assert calls[0][0] == "https://open.spotify.com/embed/track/0Vj"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://music.apple.com/ru/album/name/111?i=222",
        "https://music.apple.com/ru/song/name/222",
        "https://music.apple.com/ru/song/222",
    ],
)
async def test_resolve_apple(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    item = {
        "wrapperType": "track",
        "trackName": "Мосты",
        "artistName": "Miyagi & Andy Panda",
        "trackTimeMillis": 197000,
    }
    calls = _fake_get(monkeypatch, json.dumps({"results": [item]}))
    meta = await cl.resolve(url)
    assert meta == TrackMeta("Мосты", ("Miyagi", "Andy Panda"), 197)
    assert calls[0][1] == {"id": "222", "country": "ru"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://open.spotify.com/album/abc",
        "https://open.spotify.com/playlist/abc",
        "https://music.apple.com/us/album/name/111",
        "https://music.apple.com/us/artist/name/111",
    ],
)
async def test_resolve_rejects_non_tracks(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    calls = _fake_get(monkeypatch, "")
    with pytest.raises(ProviderError, match="один трек"):
        await cl.resolve(url)
    assert calls == []


@pytest.mark.asyncio
async def test_resolve_changed_page_is_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_get(monkeypatch, "<html>новая вёрстка</html>")
    with pytest.raises(TemporaryProviderError):
        await cl.resolve("https://open.spotify.com/track/abc")


def _provider(
    monkeypatch: pytest.MonkeyPatch, yandex: Any, soundcloud: Any
) -> tuple[CatalogLinkProvider, list[tuple[str, str]]]:
    provider = CatalogLinkProvider()
    downloads: list[tuple[str, str]] = []

    async def resolve(url: str) -> TrackMeta:
        return _META

    monkeypatch.setattr(cl, "resolve", resolve)
    for source, result in (
        (provider._yandex, yandex),
        (provider._soundcloud, soundcloud),
    ):

        async def search(query: str, result: Any = result) -> Any:
            assert query == "The Weeknd Blinding Lights"
            if isinstance(result, Exception):
                raise result
            return result

        async def download(
            url: str, dest: str, *, respect_tou: bool, name: str = source.name
        ) -> Any:
            assert respect_tou is False
            downloads.append((name, url))
            return "file", None

        monkeypatch.setattr(source, "search", search)
        monkeypatch.setattr(source, "download", download)
    return provider, downloads


_GOOD = _cand("Blinding Lights")
_BAD = _cand("Blinding Lights Karaoke")
_DOWN = TemporaryProviderError("площадка лежит")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("yandex", "soundcloud", "expected"),
    [
        ([_BAD, _GOOD], [_GOOD], "yandex_music"),
        ([_BAD], [_GOOD], "soundcloud"),
        (_DOWN, [_GOOD], "soundcloud"),
    ],
)
async def test_download_picks_matching_source(
    monkeypatch: pytest.MonkeyPatch, yandex: Any, soundcloud: Any, expected: str
) -> None:
    provider, downloads = _provider(monkeypatch, yandex, soundcloud)
    await provider.download("u", "d", respect_tou=False)
    assert downloads == [(expected, "https://x/Blinding Lights")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("yandex", "error"),
    [([_BAD], MediaUnavailableError), (_DOWN, TemporaryProviderError)],
)
async def test_no_match_never_downloads_wrong_track(
    monkeypatch: pytest.MonkeyPatch, yandex: Any, error: type[Exception]
) -> None:
    provider, downloads = _provider(monkeypatch, yandex, [_BAD])
    with pytest.raises(error):
        await provider.download("u", "d", respect_tou=False)
    assert downloads == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("soundcloud", "error"),
    [
        ([_GOOD], None),
        ([_BAD], AuthRequiredError),
        # Отказ SoundCloud не прячет поломку: о ней ждёт сообщения владелец.
        (MediaUnavailableError("отрывок"), AuthRequiredError),
        (PermissionError("автор запретил"), AuthRequiredError),
        (_DOWN, TemporaryProviderError),
    ],
)
async def test_failed_download_falls_through_to_next_source(
    monkeypatch: pytest.MonkeyPatch, soundcloud: Any, error: Any
) -> None:
    # Поиск в Яндексе работает и без Плюса, отказ приходит на скачивании.
    provider, downloads = _provider(monkeypatch, [_GOOD], soundcloud)

    async def no_plus(*args: Any, **kwargs: Any) -> Any:
        raise AuthRequiredError("нужен Плюс")

    monkeypatch.setattr(provider._yandex, "download", no_plus)
    if error:
        with pytest.raises(error):
            await provider.download("u", "d", respect_tou=False)
        assert downloads == []
    else:
        await provider.download("u", "d", respect_tou=False)
        assert downloads == [("soundcloud", "https://x/Blinding Lights")]
