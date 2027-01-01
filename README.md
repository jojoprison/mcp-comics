# MCP Music Forge

English | **[Русский](docs/README_RU.md)**

Send a link to a track, get an mp3 with tags and cover art. Works as a Telegram bot, an HTTP API and an MCP server.

| Link | How it is downloaded |
|---|---|
| YouTube, YouTube Music | directly |
| SoundCloud | directly, except subscription-only tracks |
| Yandex Music | directly, needs the token of an account with a Plus subscription |
| Spotify, Apple Music | the same recording is looked up on Yandex Music, then on SoundCloud |

One link is one track, up to 20 minutes long. Playlists, channels and live streams are rejected.

## Quickstart

### Docker Compose

```bash
cp .env.example .env
make dupb                 # build and start: redis, api (with the bot), worker
docker compose logs -f
make ddown                # stop, remove containers and volumes
```

`make up`, `make upb`, `make logs` and `make down` drive the production stack, see
[Build / Run / Deploy](docs/BUILD_RUN_DEPLOY.md).

- API: http://localhost:8033
- Admin: http://localhost:8033/admin
- MCP over HTTP: http://localhost:8033/mcp

### Local (uv)

Needs Python 3.12, `ffmpeg` and a running Redis; set `REDIS_URL`, `STORAGE_DIR` and `DATABASE_URL` in `.env`
to local values.

```bash
make install              # .venv, dependencies, .env
source .venv/bin/activate

uvicorn api.main:app --reload --port 8033
arq workers.tasks.WorkerSettings
python -m mcp_music_forge.mcp_app    # MCP over stdio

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

- `probe_url`: which provider handles the link and whether it can be downloaded.
- `enqueue_download`: create a job or reuse the existing one, put it in the queue.
- `get_job_status`: status, artifacts and links to the files.
- Resources: `music-forge://jobs/<job_id>/{original|final}/<filename>` (file bytes).

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Build / Run / Deploy](docs/BUILD_RUN_DEPLOY.md)
- [CI/CD](docs/CI_CD.md)

## Legal notes

Download only what you are allowed to. With `ALLOW_STREAM_DOWNLOADS=false` SoundCloud tracks are downloaded only
when the author enabled downloads; the default is `true`.
