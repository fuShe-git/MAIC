"""登录鉴权核心：密码哈希、JWT 签发/校验、当前用户依赖。

专业名词：
- JWT（JSON Web Token）：服务端签名的自包含令牌，payload 里带 sub（用户 id）与 exp（过期时间）；
  服务端无需保存会话即可校验，适合本项目「单 worker、进程内会话不可靠」的场景；
- Bearer 令牌：HTTP 头 `Authorization: Bearer <token>` 的约定写法；
- bcrypt：带盐的慢哈希，专门用于存密码，计算慢可以显著提高暴力破解成本。

安全约定：
- JWT_SECRET 只从环境变量 / .env 读取；未配置时使用进程级临时密钥并打印警告，
  宁可重启后登录态全部失效，也不要在代码里写死默认密钥；
- token 过期或签名不合法一律返回 401，前端据此清除本地登录态并回到登录页。
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import bcrypt
import jwt
from fastapi import Cookie, Depends, HTTPException, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import get_settings
from app.core.ownership import require_phone
from app.core.user_context import reset_current_phone, set_current_phone
from app.storage import user_db

logger = logging.getLogger(__name__)

# auto_error=False：缺少 Authorization 头时自己抛 401，方便统一错误文案
_bearer_scheme = HTTPBearer(auto_error=False)

# iframe / <video> / <img> 无法携带 Authorization 头，用同源 HttpOnly Cookie 给资源请求鉴权
ASSET_COOKIE_NAME = "maic_asset_token"
_ASSET_SCOPE = "asset"

# 未配置 JWT_SECRET 时的进程级临时密钥：重启即失效，但不留后门
_FALLBACK_SECRET = secrets.token_urlsafe(48)

if not (get_settings().jwt_secret or "").strip():
    logger.warning(
        "未配置 JWT_SECRET，已使用进程级临时密钥：服务重启后所有登录态都会失效；"
        "请在 server/.env 中设置足够长的随机串"
    )

# bcrypt 只处理前 72 字节，超长部分会被截断；统一在编码后截断，保证哈希与校验一致
_BCRYPT_MAX_BYTES = 72


def _secret() -> str:
    """JWT 签名密钥：优先读配置，缺省回落到进程级临时密钥。"""
    configured = (get_settings().jwt_secret or "").strip()
    return configured or _FALLBACK_SECRET


def _password_bytes(password: str) -> bytes:
    """把密码转成 bcrypt 可处理的最多 72 字节。"""
    return (password or "").encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    """生成 bcrypt 哈希（自带随机盐，同一密码每次结果都不同）。"""
    return bcrypt.hashpw(_password_bytes(password), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """校验密码；哈希为空或格式异常时按「不匹配」处理，不抛异常。"""
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(_password_bytes(password), password_hash.encode("utf-8"))
    except ValueError:
        logger.warning("密码哈希格式异常，按校验失败处理")
        return False


def create_access_token(user_id: str) -> tuple[str, int]:
    """签发 7 天有效的 token，返回 (token, 过期时间戳秒)。"""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire_days = max(1, int(settings.jwt_expire_days or 7))
    expires_at = now + timedelta(days=expire_days)
    payload = {
        "sub": user_id,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, _secret(), algorithm=settings.jwt_algorithm or "HS256")
    return token, int(expires_at.timestamp())


def decode_access_token(token: str) -> Optional[str]:
    """解析 token 返回用户 id；过期、签名错误、结构不合法统一返回 None。"""
    if not token:
        return None
    try:
        payload = jwt.decode(
            token,
            _secret(),
            algorithms=[get_settings().jwt_algorithm or "HS256"],
        )
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None
    subject = payload.get("sub")
    return str(subject) if subject else None


def _asset_cookie_path() -> str:
    """资源 Cookie 只送到 API 前缀下，避免影响站点其它路径。"""
    return (get_settings().api_prefix or "").rstrip("/") or "/"


def create_asset_token(user_id: str, phone: str) -> tuple[str, int]:
    """签发资源访问令牌（只用于 iframe/img/video），返回 (token, 过期时间戳秒)。"""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire_days = max(1, int(settings.jwt_expire_days or 7))
    expires_at = now + timedelta(days=expire_days)
    payload = {
        "sub": user_id,
        "phone": str(phone or "").strip(),
        "scope": _ASSET_SCOPE,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, _secret(), algorithm=settings.jwt_algorithm or "HS256")
    return token, int(expires_at.timestamp())


def decode_asset_token(token: str) -> Optional[str]:
    """校验资源令牌并返回手机号；签名、过期或 scope 不合法统一返回 None。"""
    if not token:
        return None
    try:
        payload = jwt.decode(
            token,
            _secret(),
            algorithms=[get_settings().jwt_algorithm or "HS256"],
        )
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None
    if payload.get("scope") != _ASSET_SCOPE:
        return None
    phone = str(payload.get("phone") or "").strip()
    return phone or None


def set_asset_cookie(response: Response, user: dict[str, Any]) -> None:
    """登录 / 注册 / 校验登录态时写入资源 Cookie；浏览器会自动随 iframe 请求携带。"""
    phone = str(user.get("phone") or "").strip()
    user_id = str(user.get("id") or "").strip()
    if not phone or not user_id:
        return
    token, expires_at = create_asset_token(user_id, phone)
    max_age = max(0, expires_at - int(datetime.now(timezone.utc).timestamp()))
    response.set_cookie(
        key=ASSET_COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=bool(get_settings().asset_cookie_secure),
        path=_asset_cookie_path(),
    )


def clear_asset_cookie(response: Response) -> None:
    """退出登录时清除资源 Cookie。"""
    response.delete_cookie(
        key=ASSET_COOKIE_NAME,
        path=_asset_cookie_path(),
        httponly=True,
        samesite="lax",
        secure=bool(get_settings().asset_cookie_secure),
    )


def get_asset_phone(
    asset_token: Optional[str] = Cookie(default=None, alias=ASSET_COOKIE_NAME),
) -> str:
    """资源路由依赖：从 HttpOnly Cookie 取当前手机号，失败抛 401。"""
    phone = decode_asset_token(asset_token or "")
    if not phone:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="资源访问未授权，请重新登录",
        )
    return phone


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> dict[str, Any]:
    """FastAPI 依赖：校验 Bearer token 并返回当前用户；失败抛 401。

    除签名与过期外，还会确认用户仍然存在且状态为 active，
    这样账号被禁用后旧 token 也会立刻失效。
    """
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="登录已过期，请重新登录",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or not credentials.credentials:
        raise unauthorized

    user_id = decode_access_token(credentials.credentials)
    if not user_id:
        raise unauthorized

    user = user_db.get_user_by_id(user_id)
    if not user or user.get("status") != "active":
        raise unauthorized
    return user


def get_current_phone(
    user: dict[str, Any] = Depends(get_current_user),
) -> Iterator[str]:
    """业务路由依赖：从登录态取手机号并写入 ContextVar，请求结束后复原。"""
    try:
        phone = require_phone(str(user.get("phone") or ""))
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录状态异常，请重新登录",
        )
    token = set_current_phone(phone)
    try:
        yield phone
    finally:
        reset_current_phone(token)


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    """对外暴露的用户信息：绝不包含 passwordHash。"""
    return {
        "id": user.get("id", ""),
        "phone": user.get("phone", ""),
        "nickname": user.get("nickname", ""),
        "createdAt": user.get("createdAt", ""),
        "lastLoginAt": user.get("lastLoginAt", ""),
    }
