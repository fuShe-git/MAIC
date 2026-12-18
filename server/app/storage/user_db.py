"""用户与短信验证码存储层（MySQL）。

约定：
- 本模块全部是同步函数，路由层用 asyncio.to_thread 包裹，避免阻塞事件循环；
- 时间统一用 ISO 字符串（与 llm_config_db / folder_db 保持一致），字典序即时间序；
- 这里不吞异常：登录/注册链路上「查不到用户」与「数据库故障」必须能区分，
  由路由层捕获后转成 500/503，避免把故障误报成「密码错误」。

专业名词：
- bcrypt 哈希：带盐的慢哈希算法，数据库泄露时也难以反推出明文密码；
- 短信验证码：一次一用（consumed），有有效期（expires_at）与错误次数上限（attempts）。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

import pymysql

from app.storage.mysql_db import Row, open_connection

logger = logging.getLogger(__name__)


def _now() -> str:
    """当前本地时间的 ISO 字符串（秒级，足够登录场景使用）。"""
    return datetime.now().isoformat(timespec="seconds")


def _row_to_user(row: Row) -> dict[str, Any]:
    """数据库行 → 内部用户字典（含 password_hash，对外返回前必须剥离）。"""
    return {
        "id": row["id"],
        "phone": row["phone"],
        "passwordHash": row["password_hash"],
        "nickname": row["nickname"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "lastLoginAt": row["last_login_at"],
    }


# ---------------------------------------------------------------- 用户


def get_user_by_phone(phone: str) -> Optional[dict[str, Any]]:
    """按手机号查用户；不存在返回 None。"""
    with open_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE phone = %s LIMIT 1", (phone,)
        ).fetchone()
    return _row_to_user(row) if row else None


def get_user_by_id(user_id: str) -> Optional[dict[str, Any]]:
    """按主键查用户；不存在返回 None。"""
    with open_connection() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE id = %s LIMIT 1", (user_id,)
        ).fetchone()
    return _row_to_user(row) if row else None


def create_user(phone: str, password_hash: str, nickname: str = "") -> Optional[dict[str, Any]]:
    """创建用户；手机号唯一键冲突时返回 None（并发注册由数据库兜底）。"""
    user_id = uuid.uuid4().hex
    now = _now()
    try:
        with open_connection() as conn:
            conn.execute(
                """
                INSERT INTO users
                    (id, phone, password_hash, nickname, status, created_at, updated_at, last_login_at)
                VALUES (%s, %s, %s, %s, 'active', %s, %s, '')
                """,
                (user_id, phone, password_hash, nickname, now, now),
            )
    except pymysql.err.IntegrityError:
        # 唯一键冲突：说明手机号已被注册
        return None
    return get_user_by_id(user_id)


def update_last_login(user_id: str) -> None:
    """记录最近一次登录时间；失败只记日志，不影响登录结果。"""
    now = _now()
    try:
        with open_connection() as conn:
            conn.execute(
                "UPDATE users SET last_login_at = %s, updated_at = %s WHERE id = %s",
                (now, now, user_id),
            )
    except Exception:
        logger.warning("更新最近登录时间失败：%s", user_id, exc_info=True)


# ---------------------------------------------------------------- 短信验证码


def save_sms_code(phone: str, scene: str, code: str, ttl_minutes: int) -> None:
    """写入一条验证码，并把同手机号同场景的旧验证码作废（一次只有最新一条有效）。"""
    now = datetime.now()
    expires_at = now + timedelta(minutes=max(1, ttl_minutes))
    with open_connection() as conn:
        conn.execute(
            "UPDATE sms_codes SET consumed = 1 WHERE phone = %s AND scene = %s AND consumed = 0",
            (phone, scene),
        )
        conn.execute(
            """
            INSERT INTO sms_codes (phone, scene, code, attempts, consumed, created_at, expires_at)
            VALUES (%s, %s, %s, 0, 0, %s, %s)
            """,
            (
                phone,
                scene,
                code,
                now.isoformat(timespec="seconds"),
                expires_at.isoformat(timespec="seconds"),
            ),
        )


def get_active_sms_code(phone: str, scene: str) -> Optional[dict[str, Any]]:
    """取最新一条未消费且未过期的验证码；无可用验证码返回 None。"""
    now = datetime.now().isoformat(timespec="seconds")
    with open_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM sms_codes
            WHERE phone = %s AND scene = %s AND consumed = 0 AND expires_at >= %s
            ORDER BY id DESC LIMIT 1
            """,
            (phone, scene, now),
        ).fetchone()
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "phone": row["phone"],
        "scene": row["scene"],
        "code": row["code"],
        "attempts": int(row["attempts"] or 0),
        "expiresAt": row["expires_at"],
    }


def consume_sms_code(code_id: int) -> None:
    """把验证码标记为已使用（成功核销或错误次数超限作废）。"""
    with open_connection() as conn:
        conn.execute("UPDATE sms_codes SET consumed = 1 WHERE id = %s", (code_id,))


def increment_sms_attempts(code_id: int) -> int:
    """输错一次计数 +1，返回累计次数。"""
    with open_connection() as conn:
        conn.execute(
            "UPDATE sms_codes SET attempts = attempts + 1 WHERE id = %s", (code_id,)
        )
        row = conn.execute(
            "SELECT attempts FROM sms_codes WHERE id = %s LIMIT 1", (code_id,)
        ).fetchone()
    return int(row["attempts"] or 0) if row else 0


def get_last_sms_created_at(phone: str) -> Optional[str]:
    """该手机号最近一次发送验证码的时间（跨场景），用于 60 秒重发间隔。"""
    with open_connection() as conn:
        row = conn.execute(
            "SELECT created_at FROM sms_codes WHERE phone = %s ORDER BY id DESC LIMIT 1",
            (phone,),
        ).fetchone()
    return str(row["created_at"]) if row else None


def count_sms_since(phone: str, since_iso: str) -> int:
    """统计该手机号从 since_iso 起发送的验证码条数，用于每日上限。"""
    with open_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM sms_codes WHERE phone = %s AND created_at >= %s",
            (phone, since_iso),
        ).fetchone()
    return int(row["cnt"] or 0) if row else 0
