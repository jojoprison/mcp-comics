from __future__ import annotations

import hashlib
import json
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit

from pydantic import BaseModel, Field

from core.domain.job import Job, JobStatus
from core.infra.db import session_scope
from core.services.download_orchestrator import mark_failed
from core.services.provider_registry import detect_provider
from core.services.queue import enqueue_download_job
from core.settings import get_settings
from mcp_music_forge.mcp_app import mcp
from storage.local_fs import final_audio


class EnqueueOptions(BaseModel):
    format: str = Field(default="mp3")
    quality: str = Field(default="v0")
    embed_cover: bool = Field(default=True)
    prefer_original: bool = Field(default=True)
    tags: dict[str, str] = Field(default_factory=dict)
    # If None, derive from settings.ALLOW_STREAM_DOWNLOADS
    # (False -> respect_tou=True)
    respect_tou: bool | None = Field(default=None)


class EnqueueResult(BaseModel):
    job_id: str
    status: JobStatus


def _canonical(url: str) -> str:
    """Без меток «кто поделился»: иначе у каждого человека своя джоба."""
    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k not in ("si", "feature") and not k.startswith("utm_")
    ]
    return parts._replace(query=urlencode(query), fragment="").geturl()


def _fingerprint(url: str, opts: EnqueueOptions) -> str:
    h = hashlib.sha256()
    key = json.dumps({"url": url, "opts": opts.model_dump()}, sort_keys=True)
    h.update(key.encode("utf-8"))
    return h.hexdigest()


@mcp.tool()
async def enqueue_download(
    url: str, options: EnqueueOptions | None = None
) -> EnqueueResult:
    """Create or dedupe a job and enqueue it for processing."""
    options = options or EnqueueOptions()
    # Resolve respect_tou default from settings if not provided
    if options.respect_tou is None:
        settings = get_settings()
        options.respect_tou = not settings.allow_stream_downloads
    provider = detect_provider(url)
    if not provider:
        raise ValueError("No provider can handle this URL")
    # 🛑 Качаем тот же адрес, по которому узнаём повтор. Иначе ссылка с
    # хитрым хвостом подложила бы чужой файл всем, кто пришлёт обычную.
    url = _canonical(url)

    fp = _fingerprint(url, options)

    with session_scope() as s:
        # Our primary key is id; fingerprint is indexed unique.
        # Query by fingerprint.
        existing = s.query(Job).filter_by(fingerprint=fp).first()
        if existing:
            job_id = existing.id
            # Иначе человек сразу увидел бы ошибку прошлой попытки, а новый
            # файл ему никто бы не отдал.
            if existing.status == JobStatus.failed.value or (
                existing.status == JobStatus.succeeded.value
                and final_audio(job_id) is None
            ):
                existing.status = JobStatus.queued.value
                existing.error = None
            status = JobStatus(existing.status)
        else:
            job_id = uuid.uuid4().hex
            job = Job(
                id=job_id,
                provider=provider.name,
                url=url,
                fingerprint=fp,
                status=JobStatus.queued.value,
                options=options.model_dump(),
            )
            s.add(job)
            status = JobStatus.queued
    # enqueue outside session
    try:
        await enqueue_download_job(job_id)
    except Exception:
        # Из «в очереди» досыл её не заберёт, и ждущие остались бы без файла.
        mark_failed(job_id, "Очередь недоступна. Попробуй чуть позже.")
        raise
    return EnqueueResult(job_id=job_id, status=status)
