# MCP Music Forge

**[English](../README.md)** | Русский

Присылаешь ссылку на трек — получаешь mp3 с тегами и обложкой. Работает как Telegram-бот, HTTP API и MCP-сервер.

| Ссылка | Как качается |
|---|---|
| YouTube, YouTube Music | напрямую |
| SoundCloud | напрямую, кроме треков только по подписке |
| Яндекс.Музыка | напрямую, нужен токен аккаунта с Плюсом |
| Spotify, Apple Music | та же запись ищется в Яндекс.Музыке, затем в SoundCloud |

Одна ссылка — один трек длиной до 20 минут. Плейлисты, каналы и эфиры бот не берёт.

## Быстрый старт

### Docker Compose

```bash
cp .env.example .env
make dupb                 # сборка и запуск: redis, api (внутри него бот), worker
docker compose logs -f
make ddown                # остановить, удалить контейнеры и тома
```

`make up`, `make upb`, `make logs` и `make down` управляют боевым стеком, см. [Сборка / Запуск / Деплой](BUILD_RUN_DEPLOY.md).

- API: http://localhost:8033
- Админка: http://localhost:8033/admin
- MCP по HTTP: http://localhost:8033/mcp

### Локально (uv)

Нужны Python 3.12, `ffmpeg` и запущенный Redis; `REDIS_URL`, `STORAGE_DIR` и `DATABASE_URL` в `.env` поменять на
локальные.

```bash
make install              # .venv, зависимости, .env
source .venv/bin/activate

uvicorn api.main:app --reload --port 8033
arq workers.tasks.WorkerSettings
python -m mcp_music_forge.mcp_app    # MCP через stdio

make lint                 # ruff + black + mypy
make test                 # pytest
```

## API

```bash
curl -s http://localhost:8033/health
# {"status": "ok"}

curl -s -X POST 'http://localhost:8033/download?url=https://soundcloud.com/artist/track'
# {"job_id": "abc123", "status": "queued"}

curl -s http://localhost:8033/jobs/<job_id>
```

## MCP

- `probe_url`: какая площадка и можно ли скачать.
- `enqueue_download`: создать задание или взять уже готовое, поставить в очередь.
- `get_job_status`: статус, артефакты и ссылки на файлы.
- Ресурсы: `music-forge://jobs/<job_id>/{original|final}/<filename>` (байты файла).

## Документация

- [Архитектура](ARCHITECTURE.md)
- [Сборка / Запуск / Деплой](BUILD_RUN_DEPLOY.md)
- [CI/CD](CI_CD.md)

## Правовые ограничения

Качать только то, на что есть право. При `ALLOW_STREAM_DOWNLOADS=false` треки SoundCloud качаются, только если автор
разрешил скачивание; по умолчанию стоит `true`.
