"""用户认证接口：短信验证码、注册、密码登录、验证码登录、当前用户、登出。

接口约定：
- 成功直接返回 dict（与项目其它路由一致），失败用 HTTPException + detail；
- 登录失败统一 400「手机号或密码不正确」，避免暴露「账号是否存在」；
- 401 只用于「token 无效/过期」，前端据此自动清除登录态并回到登录页。

专业名词：
- 验证码场景（scene）：register 注册、login 登录，两类验证码互不通用；
- 频率限制：同手机号 60 秒内只能发一次、24 小时内有总量上限，防止短信轰炸；
- 幂等兜底：旧验证码在发新码时统一作废，保证同一时刻只有最新一条有效。
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.security import (
    clear_asset_cookie,
    create_access_token,
    get_current_user,
    hash_password,
    public_user,
    set_asset_cookie,
    verify_password,
)
from app.services.sms import build_sms_provider, mask_phone
from app.storage import user_db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

# 中国大陆手机号：1 开头，第二位 3-9，共 11 位
_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
# 密码：8-64 位，至少一个字母 + 一个数字
_PASSWORD_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d).{8,64}$")
_SCENES = {"register", "login"}
_CODE_LENGTH = 6


class SendSmsPayload(BaseModel):
    """发送验证码：scene 决定校验「已注册」还是「未注册」。"""

    phone: str = ""
    scene: str = "login"


class RegisterPayload(BaseModel):
    """注册：手机号 + 短信验证码 + 密码。"""

    phone: str = ""
    code: str = ""
    password: str = ""
    nickname: str = ""


class PasswordLoginPayload(BaseModel):
    """手机号 + 密码登录。"""

    phone: str = ""
    password: str = ""


class SmsLoginPayload(BaseModel):
    """手机号 + 短信验证码登录。"""

    phone: str = ""
    code: str = ""


def _storage(call: Callable[..., Any], *args: Any) -> Any:
    """执行数据库操作：异常转 503，避免把「库挂了」误报成「密码错误」。"""
    try:
        return call(*args)
    except HTTPException:
        raise
    except Exception:
        logger.error("用户数据读写失败", exc_info=True)
        raise HTTPException(status_code=503, detail="服务暂时不可用，请稍后重试")


def _clean_phone(raw: str) -> str:
    """去除空格与连字符后校验手机号格式。"""
    phone = (raw or "").strip().replace(" ", "").replace("-", "")
    if not _PHONE_RE.match(phone):
        raise HTTPException(status_code=400, detail="请输入正确的 11 位手机号")
    return phone


def _clean_scene(raw: str) -> str:
    scene = (raw or "login").strip().lower()
    if scene not in _SCENES:
        raise HTTPException(status_code=400, detail="不支持的验证码场景")
    return scene


def _clean_password(raw: str) -> str:
    password = raw or ""
    if not _PASSWORD_RE.match(password):
        raise HTTPException(status_code=400, detail="密码需 8-64 位，且同时包含字母和数字")
    return password


def _clean_code(raw: str) -> str:
    code = (raw or "").strip()
    if not code.isdigit() or len(code) != _CODE_LENGTH:
        raise HTTPException(status_code=400, detail="请输入 6 位数字验证码")
    return code


def _parse_iso(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _verify_sms_code(phone: str, scene: str, code: str) -> None:
    """校验并核销验证码；失败抛 400。同步函数，路由用 to_thread 调用。"""
    settings = get_settings()
    max_attempts = max(1, int(settings.sms_max_verify_attempts or 5))

    record = _storage(user_db.get_active_sms_code, phone, scene)
    if not record:
        raise HTTPException(status_code=400, detail="验证码已失效，请重新获取")

    if int(record["attempts"]) >= max_attempts:
        _storage(user_db.consume_sms_code, record["id"])
        raise HTTPException(status_code=400, detail="验证码错误次数过多，请重新获取")

    if not hmac.compare_digest(str(record["code"]), code):
        attempts = _storage(user_db.increment_sms_attempts, record["id"])
        if attempts >= max_attempts:
            _storage(user_db.consume_sms_code, record["id"])
            raise HTTPException(status_code=400, detail="验证码错误次数过多，请重新获取")
        raise HTTPException(status_code=400, detail="验证码错误，请重新输入")

    # 核销：一次一用，防止重放
    _storage(user_db.consume_sms_code, record["id"])


def _auth_response(user: dict[str, Any]) -> dict[str, Any]:
    """签发 token 并组装统一的登录响应。"""
    token, expires_at = create_access_token(str(user["id"]))
    return {
        "token": token,
        "expiresAt": expires_at,
        "user": public_user(user),
    }


def _mark_login(user: dict[str, Any]) -> None:
    """更新最近登录时间（失败只记日志，不阻断登录）。"""
    user_db.update_last_login(str(user["id"]))
    user["lastLoginAt"] = datetime.now().isoformat(timespec="seconds")


@router.post("/sms/send", summary="发送短信验证码")
async def send_sms_code(payload: SendSmsPayload):
    """发送 6 位数字验证码；注册场景要求手机号未注册，登录场景要求已注册。"""
    settings = get_settings()
    phone = _clean_phone(payload.phone)
    scene = _clean_scene(payload.scene)

    user = await asyncio.to_thread(_storage, user_db.get_user_by_phone, phone)
    if scene == "register" and user:
        raise HTTPException(status_code=409, detail="该手机号已注册，请直接登录")
    if scene == "login" and not user:
        raise HTTPException(status_code=404, detail="该手机号尚未注册，请先注册")

    # 60 秒重发间隔：返回剩余秒数，方便前端直接续上倒计时
    last_created = await asyncio.to_thread(_storage, user_db.get_last_sms_created_at, phone)
    if last_created:
        last_time = _parse_iso(last_created)
        if last_time:
            elapsed = (datetime.now() - last_time).total_seconds()
            wait = int(settings.sms_resend_interval_seconds - elapsed)
            if wait > 0:
                raise HTTPException(
                    status_code=429,
                    detail=f"请 {wait} 秒后再获取验证码",
                    headers={"Retry-After": str(wait)},
                )

    # 24 小时发送总量上限：防止被刷
    since = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    sent_count = await asyncio.to_thread(_storage, user_db.count_sms_since, phone, since)
    if sent_count >= max(1, int(settings.sms_daily_limit_per_phone or 10)):
        raise HTTPException(status_code=429, detail="该手机号今日验证码发送次数已达上限，请明天再试")

    provider = build_sms_provider(settings)
    if provider is None and not settings.sms_debug_enabled:
        raise HTTPException(status_code=503, detail="短信服务未配置，请联系管理员")

    code = f"{secrets.randbelow(10 ** _CODE_LENGTH):0{_CODE_LENGTH}d}"
    ttl_minutes = max(1, int(settings.sms_code_ttl_minutes or 5))
    await asyncio.to_thread(_storage, user_db.save_sms_code, phone, scene, code, ttl_minutes)

    if provider is None:
        # 调试模式：不发真实短信，把验证码写日志并回传，方便本地联调
        logger.warning("短信服务未配置（调试模式），%s 的验证码：%s", mask_phone(phone), code)
        return {
            "sent": True,
            "expiresIn": ttl_minutes * 60,
            "debugCode": code,
        }

    sent = await asyncio.to_thread(provider.send_code, phone, code)
    if not sent:
        raise HTTPException(status_code=502, detail="验证码发送失败，请稍后重试")
    return {"sent": True, "expiresIn": ttl_minutes * 60}


@router.post("/register", summary="手机号验证码注册")
async def register(payload: RegisterPayload, response: Response):
    """注册成功后直接返回 token，前端无需再登录一次。"""
    phone = _clean_phone(payload.phone)
    password = _clean_password(payload.password)
    code = _clean_code(payload.code)
    nickname = (payload.nickname or "").strip()[:32] or f"用户{phone[-4:]}"

    await asyncio.to_thread(_verify_sms_code, phone, "register", code)
    password_hash = await asyncio.to_thread(hash_password, password)
    user = await asyncio.to_thread(_storage, user_db.create_user, phone, password_hash, nickname)
    if not user:
        raise HTTPException(status_code=409, detail="该手机号已注册，请直接登录")

    await asyncio.to_thread(_mark_login, user)
    set_asset_cookie(response, user)
    logger.info("新用户注册成功：%s", mask_phone(phone))
    return _auth_response(user)


@router.post("/login/password", summary="手机号密码登录")
async def login_with_password(payload: PasswordLoginPayload, response: Response):
    """密码登录；手机号不存在与密码错误使用同一提示，避免账号枚举。"""
    phone = _clean_phone(payload.phone)
    password = payload.password or ""
    if not password:
        raise HTTPException(status_code=400, detail="请输入密码")

    user = await asyncio.to_thread(_storage, user_db.get_user_by_phone, phone)
    if not user:
        raise HTTPException(status_code=400, detail="手机号或密码不正确")
    if user.get("status") != "active":
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")

    ok = await asyncio.to_thread(verify_password, password, str(user.get("passwordHash") or ""))
    if not ok:
        raise HTTPException(status_code=400, detail="手机号或密码不正确")

    await asyncio.to_thread(_mark_login, user)
    set_asset_cookie(response, user)
    return _auth_response(user)


@router.post("/login/sms", summary="手机号验证码登录")
async def login_with_sms(payload: SmsLoginPayload, response: Response):
    """验证码登录：手机号必须已注册，验证码一次一用。"""
    phone = _clean_phone(payload.phone)
    code = _clean_code(payload.code)

    user = await asyncio.to_thread(_storage, user_db.get_user_by_phone, phone)
    if not user:
        raise HTTPException(status_code=404, detail="该手机号尚未注册，请先注册")
    if user.get("status") != "active":
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员")

    await asyncio.to_thread(_verify_sms_code, phone, "login", code)
    await asyncio.to_thread(_mark_login, user)
    set_asset_cookie(response, user)
    return _auth_response(user)


@router.get("/me", summary="获取当前登录用户")
async def me(response: Response, user: dict[str, Any] = Depends(get_current_user)):
    """供前端启动时校验本地 token 是否仍然有效，并顺带补齐资源 Cookie。"""
    set_asset_cookie(response, user)
    return public_user(user)


@router.post("/logout", summary="退出登录")
async def logout(
    response: Response,
    user: dict[str, Any] = Depends(get_current_user),
):
    """JWT 无状态，服务端无需销毁；这里只做一次登录态有效性确认。

    前端负责清除本地 token；若以后需要「立即吊销」，可引入黑名单表。
    """
    clear_asset_cookie(response)
    logger.info("用户退出登录：%s", mask_phone(str(user.get("phone") or "")))
    return {"ok": True}
