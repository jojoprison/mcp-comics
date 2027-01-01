from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.errors import (
    AuthRequiredError,
    BotCheckError,
    MediaUnavailableError,
    ProviderError,
    TemporaryProviderError,
    TrackAuthRequiredError,
)
from core.settings import get_settings
from providers.soundcloud_ytdlp.adapter import SoundCloudYtDlpProvider
from providers.youtube.adapter import YouTubeProvider


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> None:
    get_settings.cache_clear()


def test_cookie_file_applied_only_when_regular_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cookies = tmp_path / "yt-cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("YOUTUBE_COOKIE_FILE", str(cookies))
    get_settings.cache_clear()

    opts = YouTubeProvider()._build_opts(None)
    assert opts["cookiefile"] == str(cookies)


def test_cookie_file_ignored_when_path_is_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Каталог вместо файла — частая ошибка монтирования тома,
    # yt-dlp на таком пути падает.
    monkeypatch.setenv("YOUTUBE_COOKIE_FILE", str(tmp_path))
    get_settings.cache_clear()

    assert "cookiefile" not in YouTubeProvider()._build_opts(None)


def test_cookie_file_absent_by_default() -> None:
    assert "cookiefile" not in YouTubeProvider()._build_opts(None)


def test_pot_provider_url_reaches_extractor_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("YOUTUBE_POT_BASE_URL", "http://127.0.0.1:4416")
    get_settings.cache_clear()

    args = YouTubeProvider()._build_opts(None)["extractor_args"]
    assert args["youtubepot-bgutilhttp"] == {
        "base_url": ["http://127.0.0.1:4416"]
    }


def test_no_pot_key_without_url() -> None:
    # Пусто — плагин сам идёт на свой дефолтный адрес, ключ навязывать нельзя.
    args = YouTubeProvider()._build_opts(None)["extractor_args"]
    assert "youtubepot-bgutilhttp" not in args


def test_tv_simply_client_goes_first() -> None:
    # Порядок несёт смысл: на видео, требующих входа, остальные клиенты
    # получают бот-челлендж, а android отдаёт форматы без URL (SABR-only).
    clients = YouTubeProvider()._build_opts(None)["extractor_args"]["youtube"][
        "player_client"
    ]
    assert clients[0] == "tv_simply"
    # 🛑 `default` обязателен, а не «на всякий случай»: tv_simply не умеет
    # cookies, и при заданном cookiefile yt-dlp пропускает его молча. Убрать
    # default — значит сломать ровно тот режим, ради которого cookies и есть
    # («Requested format is not available», замер 29.08).
    assert "default" in clients


def test_youtube_keeps_js_challenge_solver() -> None:
    opts = YouTubeProvider()._build_opts(None)
    assert opts["remote_components"] == ["ejs:github"]
    assert opts["force_ipv4"] is True


def test_soundcloud_does_not_inherit_youtube_opts() -> None:
    opts = SoundCloudYtDlpProvider()._build_opts(None)
    assert "remote_components" not in opts
    assert "extractor_args" not in opts


def test_outtmpl_sets_download_home(tmp_path: Path) -> None:
    outtmpl = str(tmp_path / "%(title)s.%(ext)s")
    opts = SoundCloudYtDlpProvider()._build_opts(outtmpl)
    assert opts["paths"] == {"home": str(tmp_path)}


def test_downloaded_path_prefers_ytdlp_own_filepath(tmp_path: Path) -> None:
    # yt-dlp санитайзит имя, поэтому его путь — арбитр, а не наш title.
    info = {
        "title": "Track / with : slashes",
        "ext": "m4a",
        "requested_downloads": [{"filepath": str(tmp_path / "sanitized.m4a")}],
    }
    provider = SoundCloudYtDlpProvider()
    assert provider._downloaded_path(info, str(tmp_path)) == str(
        tmp_path / "sanitized.m4a"
    )


def test_downloaded_path_falls_back_to_title(tmp_path: Path) -> None:
    info = {"title": "Track", "ext": "opus"}
    provider = YouTubeProvider()
    assert provider._downloaded_path(info, str(tmp_path)) == str(
        tmp_path / "Track.opus"
    )


def test_downloaded_path_uses_provider_fallback_ext(tmp_path: Path) -> None:
    info = {"title": "Track"}
    assert (
        YouTubeProvider()
        ._downloaded_path(info, str(tmp_path))
        .endswith("Track.webm")
    )
    assert (
        SoundCloudYtDlpProvider()
        ._downloaded_path(info, str(tmp_path))
        .endswith("Track.mp3")
    )


@pytest.mark.asyncio
async def test_ytdlp_gets_a_copy_and_never_the_original_cookie_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 🛑 yt-dlp пишет cookie jar ОБРАТНО в переданный путь. Джобы идут
    # конкурентно, поэтому оригинал должен оставаться неприкосновенным —
    # иначе файл усыхает и авторизация деградирует сама собой.
    original = tmp_path / "youtube_cookies.txt"
    original.write_text("# Netscape HTTP Cookie File\noriginal\n", "utf-8")
    monkeypatch.setenv("YOUTUBE_COOKIE_FILE", str(original))
    get_settings.cache_clear()

    seen: dict[str, str] = {}

    async def fake_run(self, url, download, opts):
        if opts["cookiefile"] is None:
            raise BotCheckError("бот")
        seen["cookiefile"] = opts["cookiefile"]
        # Имитируем ровно то, что делает yt-dlp: переписывает файл.
        Path(opts["cookiefile"]).write_text("обглодано\n", "utf-8")
        return {"id": "x"}

    monkeypatch.setattr(YouTubeProvider, "_run_ytdlp", fake_run)

    await YouTubeProvider()._extract_info("https://youtu.be/x", download=False)

    assert seen["cookiefile"] != str(original)
    assert original.read_text("utf-8").endswith("original\n")


@pytest.mark.asyncio
async def test_soundcloud_search_keeps_the_original_cookie_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original = tmp_path / "soundcloud_cookies.txt"
    original.write_text("original\n", "utf-8")
    monkeypatch.setenv("SOUNDCLOUD_COOKIE_FILE", str(original))
    get_settings.cache_clear()
    seen: dict[str, Any] = {}

    async def fake_run(self, url, download, opts):
        seen.update(opts, url=url)
        Path(opts["cookiefile"]).write_text("обглодано\n", "utf-8")
        return {"entries": [{"url": "https://sc/x", "title": "T"}]}

    monkeypatch.setattr(SoundCloudYtDlpProvider, "_run_ytdlp", fake_run)

    found = await SoundCloudYtDlpProvider().search("artist track")

    assert [f["url"] for f in found] == ["https://sc/x"]
    assert seen["url"] == "scsearch10:artist track"
    assert seen["extract_flat"] is True
    assert original.read_text("utf-8") == "original\n"


def test_can_handle_matches_own_hosts_only() -> None:
    yt, sc = YouTubeProvider(), SoundCloudYtDlpProvider()
    assert yt.can_handle("https://youtu.be/abc") is True
    assert yt.can_handle("https://soundcloud.com/a/b") is False
    assert sc.can_handle("https://soundcloud.com/a/b") is True
    assert sc.can_handle("https://www.youtube.com/watch?v=abc") is False


def test_playlist_tail_never_expands() -> None:
    # Ссылка из YouTube-микса занимала единственный слот очереди на 5 минут.
    for provider in (YouTubeProvider(), SoundCloudYtDlpProvider()):
        assert provider._build_opts(None)["noplaylist"] is True


@pytest.mark.parametrize(
    ("first_error", "has_cookies", "expected_cookies"),
    [
        (None, True, [False]),
        (BotCheckError("бот"), True, [False, True]),
        (AuthRequiredError("возраст"), True, [False, True]),
        # Сбой сети лечит повтор всей загрузки, вход тут ни при чём.
        (TemporaryProviderError("timed out"), True, [False]),
        # Помеченному адресу YouTube отвечает и так: ролик открыт, файл нет.
        (TemporaryProviderError("HTTP Error 403"), True, [False, True]),
        (MediaUnavailableError("удалено"), True, [False]),
        (BotCheckError("бот"), False, [False]),
    ],
)
@pytest.mark.asyncio
async def test_youtube_uses_cookies_only_when_login_can_help(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    first_error: Exception | None,
    has_cookies: bool,
    expected_cookies: list[bool],
) -> None:
    cookies = tmp_path / "youtube_cookies.txt"
    if has_cookies:
        cookies.write_text("x\n", "utf-8")
    monkeypatch.setenv("YOUTUBE_COOKIE_FILE", str(cookies))
    get_settings.cache_clear()
    calls: list[dict[str, Any]] = []

    async def fake_run(self, url, download, opts):
        calls.append(opts)
        if len(calls) == 1 and first_error:
            raise first_error
        return {"id": "x"}

    monkeypatch.setattr(YouTubeProvider, "_run_ytdlp", fake_run)
    run = YouTubeProvider()._extract_info("https://youtu.be/x", download=False)

    if first_error and len(expected_cookies) == 1:
        with pytest.raises(type(first_error)):
            await run
    else:
        assert await run == {"id": "x"}

    assert [bool(c.get("cookiefile")) for c in calls] == expected_cookies
    # Токен bgutil ломал файл ошибкой 403: без входа его не запрашиваем.
    assert calls[0]["extractor_args"]["youtube"]["fetch_pot"] == ["never"]


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://music.youtube.com/watch?v=x", True),
        ("https://m.youtube.com/watch?v=x", True),
        ("http://127.0.0.1:8033/admin?youtube.com", False),
        ("https://youtube.com.evil.test/x", False),
        ("https://evil.test/youtu.be/x.mp3", False),
        ("http://127.0.0.1\\@youtube.com/x", False),
        ("https://[youtube.com", False),
    ],
)
def test_only_real_youtube_hosts_are_accepted(url: str, ok: bool) -> None:
    assert YouTubeProvider().can_handle(url) is ok


def test_soundcloud_short_links_are_accepted() -> None:
    assert SoundCloudYtDlpProvider().can_handle("https://on.soundcloud.com/x")


def test_youtube_never_uses_the_generic_extractor() -> None:
    from yt_dlp import YoutubeDL

    opts = YouTubeProvider()._build_opts(None)
    loaded = YoutubeDL({**opts, "remote_components": []})._ies
    assert "Youtube" in loaded and "YoutubeTab" in loaded
    assert "Generic" not in loaded


UNFIT = pytest.mark.parametrize(
    ("info", "text"),
    [
        ({"_type": "playlist", "entries": []}, "один трек"),
        ({"is_live": True}, "эфир"),
        ({"live_status": "post_live"}, "эфир"),
        ({"duration": 1201}, "20 минут"),
    ],
)


@UNFIT
async def test_unfit_soundcloud_links_are_refused_before_download(
    info: dict[str, Any],
    text: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads: list[bool] = []

    async def fake_run(
        self: object, url: str, download: bool, opts: dict[str, Any]
    ) -> dict[str, Any]:
        downloads.append(download)
        return info

    monkeypatch.setattr(SoundCloudYtDlpProvider, "_run_ytdlp", fake_run)
    with pytest.raises(ProviderError, match=text) as caught:
        await SoundCloudYtDlpProvider().download(
            "u", str(tmp_path), respect_tou=False
        )
    assert downloads == [False]
    assert caught.value.retryable is False


def _offline_youtube(
    monkeypatch: pytest.MonkeyPatch, info: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """Настоящий yt-dlp, у которого подменены только сеть и запись файла."""
    from yt_dlp import YoutubeDL

    asked: list[str] = []
    written: list[str] = []
    video = {"id": "x", "title": "Песня", "ext": "webm", "url": "http://x/a"}

    def fake_extract(
        self: Any, url: str, download: bool = True
    ) -> dict[str, Any]:
        asked.append(url)
        base = {"extractor": "youtube", "extractor_key": "Youtube"}
        source = info if "entries" in info else {**video, **info}
        return self.process_ie_result({**base, **source}, download=download)

    def fake_dl(
        self: Any, name: str, info: Any, *a: Any, **kw: Any
    ) -> tuple[bool, bool]:
        written.append(name)
        Path(name).write_bytes(b"audio")
        return True, True

    monkeypatch.setattr(YoutubeDL, "extract_info", fake_extract)
    monkeypatch.setattr(YoutubeDL, "dl", fake_dl)
    return asked, written


@UNFIT
async def test_unfit_youtube_links_are_refused_before_download(
    info: dict[str, Any],
    text: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, written = _offline_youtube(monkeypatch, info)
    with pytest.raises(ProviderError, match=text) as caught:
        await YouTubeProvider().download("u", str(tmp_path))
    assert (len(asked), written) == (1, [])
    assert caught.value.retryable is False


async def test_channel_with_a_long_first_video_is_called_a_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {
        "_type": "url",
        "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "ie_key": "Youtube",
        "title": "Долгий ролик",
        "duration": 9999,
    }
    _offline_youtube(
        monkeypatch, {"_type": "playlist", "id": "p", "entries": [entry]}
    )
    with pytest.raises(ProviderError, match="один трек"):
        await YouTubeProvider().download("u", str(tmp_path))


async def test_youtube_track_costs_one_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked, written = _offline_youtube(
        monkeypatch, {"duration": 200, "uploader": "Автор"}
    )
    path, probe = await YouTubeProvider().download("u", str(tmp_path))
    assert (len(asked), written) == (1, [path])
    assert Path(path).read_bytes() == b"audio"
    assert (probe.title, probe.artist, probe.duration) == (
        "Песня",
        "Автор",
        200,
    )


async def test_youtube_login_is_rationed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.errors import BotCheckError
    from providers.youtube import adapter

    cookies = tmp_path / "c.txt"
    cookies.write_text("x")
    monkeypatch.setenv("YOUTUBE_COOKIE_FILE", str(cookies))
    adapter._logins.clear()
    with_login: list[bool] = []

    async def fake_run(
        self: object, url: str, download: bool, opts: dict[str, Any]
    ) -> dict[str, Any]:
        with_login.append(bool(opts.get("cookiefile")))
        raise BotCheckError("x")

    monkeypatch.setattr(YouTubeProvider, "_run_ytdlp", fake_run)
    for _ in range(adapter._LOGINS_PER_HOUR + 3):
        with pytest.raises(BotCheckError):
            await YouTubeProvider()._extract_info("u", False)
    assert sum(with_login) == adapter._LOGINS_PER_HOUR
    adapter._logins.clear()


@pytest.mark.parametrize(
    ("technical", "helps"),
    [("Sign in to confirm your age", True), ("Private video", False)],
)
def test_login_is_spent_only_where_it_helps(
    technical: str, helps: bool
) -> None:
    from providers.youtube.adapter import _login_can_help

    exc = TrackAuthRequiredError("x", technical=technical)
    assert _login_can_help(exc) is helps
