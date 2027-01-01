from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    redis_url: str = Field(
        default="redis://localhost:6379/0", alias="REDIS_URL"
    )

    storage_dir: Path = Field(default=Path("data"), alias="STORAGE_DIR")

    # Сколько дней держать каталог джобы. 0 и меньше — не чистить вовсе.
    # Это кэш: вычищенную ссылку бот скачает заново. Диск на сервере общий с
    # другими проектами, поэтому срок короткий.
    jobs_retention_days: int = Field(default=7, alias="JOBS_RETENTION_DAYS")

    database_url: str = Field(
        default="sqlite:///data/db.sqlite3", alias="DATABASE_URL"
    )

    soundcloud_cookie_file: Path | None = Field(
        default=None, alias="SOUNDCLOUD_COOKIE_FILE"
    )

    youtube_cookie_file: Path | None = Field(
        default=None, alias="YOUTUBE_COOKIE_FILE"
    )

    # HTTP-сервер proof-of-origin токенов (bgutil). Без токена YouTube отдаёт
    # 403 на медиапоток. Пусто — плагин берёт свой дефолт 127.0.0.1:4416.
    youtube_pot_base_url: str | None = Field(
        default=None, alias="YOUTUBE_POT_BASE_URL"
    )

    # Токен аккаунта Яндекс.Музыки. Без него API отдаёт download-info с
    # пометкой preview и 30-секундный файл вместо трека — то есть джоба
    # завершится успехом, а человек получит огрызок.
    yandex_music_token: str | None = Field(
        default=None, alias="YANDEX_MUSIC_TOKEN"
    )

    # Необязательный прокси ДЛЯ API Яндекса (http:// или socks5h://).
    # 451 зарубежным адресам приходит только без токена, с токеном Плюса прод
    # ходит в API напрямую. Сам файл качается мимо прокси в любом случае.
    # 🛑 Именно socks5h, а не socks5: у api.music.yandex.net локальный резолв
    # даёт IPv6, которого в ssh-туннеле нет, и соединение рвётся на установке.
    # socks5h отдаёт имя на ту сторону, где оно резолвится в рабочий адрес.
    yandex_music_api_proxy: str | None = Field(
        default=None, alias="YANDEX_MUSIC_API_PROXY"
    )

    # If true, allow stream downloads even when provider marks not downloadable
    allow_stream_downloads: bool = Field(
        default=True, alias="ALLOW_STREAM_DOWNLOADS"
    )

    ffmpeg_bin: str = Field(default="ffmpeg", alias="FFMPEG_BIN")

    # Telegram Bot
    telegram_bot_token: str | None = Field(
        default=None, alias="TELEGRAM_BOT_TOKEN"
    )

    # Кому писать, что площадка перестала отдавать файлы. Пусто — никому.
    owner_chat_id: int | None = Field(default=None, alias="OWNER_CHAT_ID")

    @field_validator("owner_chat_id", mode="before")
    @classmethod
    def _empty_owner_is_none(cls, value: object) -> object:
        # Пустая строка в .env иначе роняет разбор настроек, а с ним api и
        # воркер.
        return None if value == "" else value


@lru_cache
def get_settings() -> AppSettings:
    s = AppSettings()
    # Ensure storage dir exists
    s.storage_dir.mkdir(parents=True, exist_ok=True)
    # Ensure db dir exists for sqlite
    if s.database_url.startswith("sqlite"):
        Path("data").mkdir(parents=True, exist_ok=True)
    return s
