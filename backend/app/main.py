"""FastAPI 入口。

职责只有三件事：生命周期、跨域、异常出口。
业务逻辑一律下沉到 `app/services/`（AGENTS.md §4.1）。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import assets as assets_api
from app.api import books as books_api
from app.api import characters as characters_api
from app.api import chat as chat_api
from app.api import cost as cost_api
from app.api import images as images_api
from app.api import indexing as indexing_api
from app.api import jobs as jobs_api
from app.api import progress as progress_api
from app.api import prompts as prompts_api
from app.api import providers as providers_api
from app.api import search as search_api
from app.api import settings as settings_api
from app.api import speech as speech_api
from app.api import system as system_api
from app.api import usage as usage_api
from app.api import voices as voices_api
from app.config import settings
from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.seed import seed_providers
from app.db.session import SessionLocal, dispose_engine, init_db
from app.providers.base import close_client
from app.services import deletion, maintenance
from app.services import prompts as prompt_service
from app.services.images import scenes as scene_service
from app.services.images import service as images_service
from app.services.indexing import indexer
from app.services.tts import prefetch as tts_prefetch
from app.services.tts import retention as tts_retention
from app.workers.cpu import init_pool, shutdown_pool
from app.workers.queue import JobQueue

logger = logging.getLogger("novel")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动即保证 data/ 结构存在；关闭时留给后续的进程池/任务队列收尾。"""
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    paths.ensure_dirs()
    logger.info("data dir ready: %s", paths.data_dir())
    logger.info("env=%s single-process=yes", settings.app_env)
    await init_db()
    async with SessionLocal() as session:
        await seed_providers(session)
        # M5：内置提示词种进表里（已存在的用户版本不覆盖）
        await prompt_service.ensure_seeded(session)
        # M4：把 M3 攒下的 scenes_json 回填成 scenes 行（幂等，只有第一次真的写）
        await scene_service.sync_all(session)
    init_pool()

    # 任务队列：单进程内几个 asyncio worker，靠带条件的 UPDATE 抢任务
    indexer.install()  # 先注册任务类型，再启动 worker
    maintenance.install()
    deletion.install()
    images_service.install()
    tts_prefetch.install()
    tts_retention.install()
    queue = JobQueue(SessionLocal, concurrency=settings.app_job_concurrency)
    await queue.start()
    app.state.jobs = queue
    # 音频清理：距上次超过 24 小时才排，重启不会天天扫磁盘
    async with SessionLocal() as session:
        await tts_prefetch.schedule_cleanup(session, queue)
    yield
    await queue.stop()
    shutdown_pool()
    await close_client()
    await dispose_engine()
    logger.info("shutdown")


app = FastAPI(
    title="Immersive Novel API",
    version="0.1.0",
    description="沉浸式小说：阅读 / 朗读 / 插图 / 基于原著的问答",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(books_api.router)
app.include_router(assets_api.router)
app.include_router(speech_api.router)
app.include_router(voices_api.router)
app.include_router(progress_api.router)
app.include_router(providers_api.router)
app.include_router(jobs_api.router)
app.include_router(prompts_api.router)
app.include_router(indexing_api.router)
app.include_router(search_api.router)
app.include_router(settings_api.router)
app.include_router(chat_api.router)
app.include_router(cost_api.router)
app.include_router(usage_api.router)
app.include_router(characters_api.router)
app.include_router(images_api.router)
app.include_router(system_api.router)


@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    if exc.status_code >= 500:
        logger.error("AppError %s: %s", exc.code, exc.message)
    else:
        logger.warning("AppError %s: %s", exc.code, exc.message)
    return JSONResponse(status_code=exc.status_code, content=exc.to_payload())


@app.exception_handler(Exception)
async def unhandled_handler(_: Request, exc: Exception) -> JSONResponse:
    """兜底：只回错误码，绝不把堆栈返回给前端（AGENTS.md §4.4）。"""
    logger.exception("unhandled error: %s", exc)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": ErrorCode.INTERNAL,
                "message": "服务内部错误，请查看服务端日志",
                "detail": None,
            }
        },
    )


@app.get("/", tags=["meta"])
async def root() -> dict[str, str]:
    return {"name": "immersive-novel", "version": app.version, "docs": "/api/docs"}


@app.get("/api/health", tags=["meta"])
async def health() -> dict[str, object]:
    """健康检查。

    `providers` 只回是否已配置的布尔值，不回任何密钥片段。
    五类能力的完整降级判定由 services/capability.py 统一负责（M1 后续接入）。
    """

    def configured(base_url: str, model: str) -> bool:
        return bool(base_url and model)

    return {
        "status": "ok",
        "version": app.version,
        "env": settings.app_env,
        "auth": bool(settings.app_access_password_hash),
        "providers": {
            "llm": configured(settings.seed_llm_base_url, settings.seed_llm_model),
            "embed": configured(settings.seed_embed_base_url, settings.seed_embed_model),
            "rerank": configured(settings.seed_rerank_base_url, settings.seed_rerank_model),
            "tts": configured(settings.seed_tts_base_url, settings.seed_tts_model),
            "image": configured(settings.seed_image_base_url, settings.seed_image_model),
        },
    }
