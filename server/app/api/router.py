"""聚合所有子路由，供 main.py 统一挂载。

鉴权策略：
- 开放路由：健康检查、登录/注册（auth）、课件 HTML 与音视频资源（asset_router）；
  资源接口必须匿名可访问，因为 <iframe> / <video> / <img> 不会携带 Authorization 头；
- 受保护路由：其余业务接口统一挂 `Depends(get_current_user)`，
  新增业务路由只需加进 protected_router，避免逐个文件改造。
"""

from fastapi import APIRouter, Depends

from app.api.routes import (
    auth,
    chat,
    courses,
    discussion,
    embedding_config,
    folders,
    generated,
    health,
    llm_configs,
)
from app.core.security import get_current_user

api_router = APIRouter()

# 开放路由
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(generated.asset_router)

# 受保护路由：必须携带有效 Bearer token
protected_router = APIRouter(dependencies=[Depends(get_current_user)])
protected_router.include_router(embedding_config.router)
protected_router.include_router(chat.router)
protected_router.include_router(courses.router)
protected_router.include_router(discussion.router)
protected_router.include_router(folders.router)
protected_router.include_router(generated.router)
protected_router.include_router(llm_configs.router)

api_router.include_router(protected_router)
