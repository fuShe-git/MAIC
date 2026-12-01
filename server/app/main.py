"""FastAPI 应用入口：创建应用、挂载中间件与路由。"""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.router import api_router
from app.core.config import get_settings
from app.storage import init_db, llm_config_db, task_db
from app.storage.file_migration import migrate_output_files

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    # 启动时确保业务表存在并完成手机号隔离迁移（幂等）；失败只记日志，不阻断启动
    init_db()
    # 服务重启后内存中的后台任务已丢失，把 preparing/generating 标为失败，避免记录永久 loading
    task_db.recover_stale_tasks()
    # 启动时合并各用户历史遗留的重复供应商配置（同名 + 同 Base URL）
    llm_config_db.merge_duplicate_configs()
    # 启动时把旧共享产物目录归到默认手机号；失败只记日志
    try:
        migrate_output_files()
    except Exception:
        logger.warning("存量产物目录迁移失败，应用继续启动", exc_info=True)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        debug=settings.debug,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    # 允许前端开发服务器跨域访问
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router, prefix=settings.api_prefix)

    @app.get("/", tags=["meta"], summary="服务信息")
    async def root() -> dict[str, str]:
        return {
            "name": settings.app_name,
            "version": __version__,
            "docs": "/docs",
            "health": f"{settings.api_prefix}/health",
        }

    return app


app = create_app()
