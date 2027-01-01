from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, cast

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from markupsafe import Markup
from sqladmin import Admin, ModelView

from core.domain.job import Job
from core.infra.db import create_db_and_tables, get_engine
from core.logging import configure_logging
from core.settings import get_settings
from mcp_music_forge.mcp_app import mcp
from mcp_music_forge.tools.enqueue_download import (
    EnqueueOptions,
    EnqueueResult,
    enqueue_download,
)
from mcp_music_forge.tools.get_job_status import (
    GetJobStatusResult,
    get_job_status,
)
from storage.local_fs import final_audio


async def _keep_polling(dispatcher: Any, tg_bot: Any) -> None:
    """Упавший опрос Telegram поднимаем сами.

    Без этого api остаётся живым и здоровым на вид, а бот молчит, пока
    кто-нибудь не перезапустит контейнер.
    """
    while True:
        try:
            await dispatcher.start_polling(tg_bot, handle_signals=False)
        except Exception:
            logging.getLogger(__name__).exception("Telegram polling stopped")
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(logging.INFO)
    create_db_and_tables()
    # Start Telegram bot inline if token is configured
    bot_task = None
    if settings.telegram_bot_token:
        try:
            from aiogram import Bot
            from aiogram.client.default import DefaultBotProperties
            from aiogram.enums import ParseMode

            from bot.main import dp as bot_dp

            tg_bot = Bot(
                token=settings.telegram_bot_token,
                default=DefaultBotProperties(parse_mode=ParseMode.HTML),
            )
            bot_task = asyncio.create_task(_keep_polling(bot_dp, tg_bot))
            logging.getLogger(__name__).info(
                "Telegram bot started inline with API"
            )
        except Exception as e:
            logging.getLogger(__name__).warning("Bot startup skipped: %s", e)

    # Ensure MCP StreamableHTTP SessionManager is running for mounted /mcp app
    async with mcp.session_manager.run():
        yield

    # Graceful bot shutdown
    if bot_task and not bot_task.done():
        bot_task.cancel()
        try:
            await bot_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="MCP Music Forge", version="0.1.0", lifespan=lifespan)


# Mount MCP Streamable HTTP under /mcp
# Транспортные параметры задаются здесь, а не в конструкторе MCPServer
# (mcp 2.x). `streamable_http_path="/"` — иначе путь удвоится в `/mcp/mcp`,
# потому что префикс уже даёт mount.
app.mount(
    "/mcp",
    mcp.streamable_http_app(streamable_http_path="/", stateless_http=True),
)


class JobAdmin(ModelView, model=Job):
    name = "Задание"
    name_plural = "Задания"
    icon = "fa-solid fa-music"

    column_list = [
        "id",
        "provider",
        "status",
        "audio_link",
        "title",
        "artist",
        "created_at",
    ]
    column_details_list = [
        "id",
        "provider",
        "status",
        "audio_link",
        "title",
        "artist",
        "url",
        "error",
        "created_at",
        "updated_at",
        "fingerprint",
        "duration",
        "artwork_url",
        "options",
    ]
    column_labels = {
        "id": "ID",
        "provider": "Провайдер",
        "status": "Статус",
        "title": "Название",
        "artist": "Исполнитель",
        "created_at": "Создано",
        "url": "Ссылка",
        "error": "Ошибка",
        "updated_at": "Обновлено",
        "fingerprint": "Отпечаток",
        "duration": "Длительность",
        "artwork_url": "Обложка",
        "options": "Опции",
        "audio_link": "Аудио",
    }
    column_formatters = {
        "audio_link": lambda m, a: JobAdmin.format_audio(cast(Job, m), str(a)),
    }

    @staticmethod
    def format_audio(model: Job, attr: str) -> Markup:
        if model.status != "succeeded":
            return Markup("-")
        url = f"/jobs/{model.id}/download"

        # JavaScript for exclusive playback (pause others when one starts)
        # We use a flag on window to ensure we only attach the listener once.
        script = """
        <script>
            if (!window._audioExclusiveInit) {
                window._audioExclusiveInit = true;
                document.addEventListener('play', function(e){
                    var audios = document.getElementsByTagName('audio');
                    for(var i = 0, len = audios.length; i < len;i++){
                        if(audios[i] != e.target){
                            audios[i].pause();
                        }
                    }
                }, true);
            }
        </script>
        """

        html = (
            f"{script}"
            f'<audio controls src="{url}" preload="none" style="height: 30px; width: 200px; vertical-align: middle;"></audio> '
            f'<a href="{url}" download style="margin-left: 10px; text-decoration: none;">📥</a>'
        )
        # id джобы генерируем сами, чужого текста в разметке нет.
        return Markup(html)  # noqa: S704


_admin = Admin(app=app, engine=get_engine(), title="Музыкальная Кузница")
_admin.add_view(JobAdmin)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/download", response_model=EnqueueResult)
async def api_enqueue(
    url: str, options: EnqueueOptions | None = None
) -> EnqueueResult:
    try:
        return await enqueue_download(url, options)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.get("/jobs/{job_id}", response_model=GetJobStatusResult)
async def api_job(job_id: str) -> GetJobStatusResult:
    try:
        return await get_job_status(job_id)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=404, detail=str(e)) from e


@app.get("/jobs/{job_id}/download")
async def download_job_artifact(job_id: str):
    """
    Download the final artifact for a job.
    """
    audio = final_audio(job_id)
    if audio is None:
        raise HTTPException(status_code=404, detail="No artifacts found")
    return FileResponse(audio, filename=audio.name)
