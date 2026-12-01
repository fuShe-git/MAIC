"""当前登录手机号的请求上下文。

专业名词：
- ContextVar（上下文变量）：asyncio 下的「请求级全局槽位」；
  每个请求 / 任务各有一份副本，asyncio.create_task 创建子任务时会复制当前上下文，
  因此后台生成任务、线程池调用都能读到正确的手机号，且并发请求之间互不串号。

使用方式：
- HTTP 路由通过 security.get_current_phone() 依赖写入；
- 生成 / 向量化等深层调用通过 get_current_phone_required() 读取；
- 没有登录上下文的离线脚本可以显式传 phone，不要回退到默认用户。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Optional

_CURRENT_PHONE: ContextVar[str] = ContextVar("maic_current_phone", default="")


def set_current_phone(phone: str) -> Token:
    """写入当前手机号，返回用于复原的 Token。"""
    return _CURRENT_PHONE.set(str(phone or "").strip())


def reset_current_phone(token: Optional[Token]) -> None:
    """复原上下文；跨任务 reset 会抛 ValueError，这里直接忽略。"""
    if token is None:
        return
    try:
        _CURRENT_PHONE.reset(token)
    except ValueError:
        return


def get_current_phone_optional() -> Optional[str]:
    """当前请求的手机号；不在登录请求上下文时返回 None。"""
    value = _CURRENT_PHONE.get()
    return value or None


def get_current_phone_required() -> str:
    """当前请求的手机号；缺失说明调用链没有经过登录鉴权，直接报错避免串数据。"""
    value = get_current_phone_optional()
    if not value:
        raise RuntimeError("缺少当前登录手机号上下文，无法确定数据归属")
    return value
