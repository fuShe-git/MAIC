"""生成任务持久化（MySQL）：记录准备与课件生成的全生命周期状态。

约定与 course_db 一致：全部为同步函数，调用方需用 asyncio.to_thread 包裹；
异常只记日志并返回安全默认值，绝不让写库失败阻断生成主流程。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from app.storage.mysql_db import Row, open_connection

logger = logging.getLogger(__name__)

# 非终态：服务重启后这些任务已经失去内存中的 asyncio.Task，需要标记为失败。
_ACTIVE_STATUSES = ("preparing", "generating")
# 对外暴露给接口层判断「是否还在生成」；保留下划线变量兼容现有内部引用。
ACTIVE_STATUSES = _ACTIVE_STATUSES
# await 审核不依赖后台任务，重启后仍可继续，不算陈旧任务。
_STALE_STATUSES = ("preparing", "generating")

_JSON_FIELDS = {"message", "outline_json", "themes_json", "result_json"}
_UPDATABLE_FIELDS = {
    "status",
    "stage",
    "topic",
    "message",
    "session_id",
    "model_id",
    "run_id",
    "outline_json",
    "themes_json",
    "thread_id",
    "course_id",
    "result_json",
    "error",
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _dumps(value: Any) -> str:
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        logger.debug("生成任务字段序列化失败", exc_info=True)
        return ""


def _loads(text: Any, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(str(text))
    except Exception:
        logger.debug("生成任务字段反序列化失败", exc_info=True)
        return default


def _row_to_task(row: Row) -> dict:
    """数据库行 → 前端/路由使用的字典，JSON 列统一反序列化。"""
    return {
        "taskId": row["id"],
        "topic": row["topic"],
        "message": _loads(row["message"], ""),
        "status": row["status"],
        "stage": row["stage"],
        "sessionId": row["session_id"],
        "modelId": row["model_id"],
        "runId": row["run_id"],
        "outline": _loads(row["outline_json"], None),
        "themes": _loads(row["themes_json"], None),
        "threadId": row["thread_id"],
        "courseId": row["course_id"],
        "result": _loads(row["result_json"], None),
        "error": row["error"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def create_task(
    phone: str,
    task_id: str,
    topic: str,
    message: str,
    *,
    session_id: str = "",
    model_id: str = "",
    run_id: str = "",
    created_at: Optional[str] = None,
) -> bool:
    """新建一条生成任务；重复 task_id 时覆盖，保证重入不会写脏。"""
    stamp = created_at or _now()
    try:
        with open_connection() as conn:
            conn.execute(
                """
                INSERT INTO generation_tasks
                    (id, phone, topic, message, status, stage, session_id, model_id,
                     run_id, outline_json, themes_json, thread_id, course_id,
                     result_json, error, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    topic=VALUES(topic),
                    message=VALUES(message),
                    status=VALUES(status),
                    stage=VALUES(stage),
                    session_id=VALUES(session_id),
                    model_id=VALUES(model_id),
                    run_id=VALUES(run_id),
                    outline_json=NULL,
                    themes_json=NULL,
                    thread_id='',
                    course_id='',
                    result_json=NULL,
                    error='',
                    created_at=VALUES(created_at),
                    updated_at=VALUES(updated_at)
                """,
                (
                    task_id,
                    phone,
                    str(topic or "")[:512],
                    _dumps(message),
                    "preparing",
                    "outline_theme",
                    str(session_id or ""),
                    str(model_id or ""),
                    str(run_id or ""),
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    stamp,
                    stamp,
                ),
            )
        return True
    except Exception:
        logger.warning("生成任务写库失败：%s", task_id, exc_info=True)
        return False


def get_task(phone: str, task_id: str) -> Optional[dict]:
    """取当前用户的一条生成任务；不存在或异常返回 None。"""
    try:
        with open_connection() as conn:
            row = conn.execute(
                "SELECT * FROM generation_tasks WHERE phone = %s AND id = %s",
                (phone, task_id),
            ).fetchone()
        return _row_to_task(row) if row else None
    except Exception:
        logger.warning("生成任务读取失败：%s", task_id, exc_info=True)
        return None


def list_tasks(phone: str, limit: int = 100) -> list[dict]:
    """按创建时间倒序列出当前用户的生成任务。"""
    try:
        limit = min(200, max(1, int(limit)))
        with open_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM generation_tasks
                 WHERE phone = %s
                 ORDER BY created_at DESC, id DESC
                 LIMIT %s
                """,
                (phone, limit),
            ).fetchall()
        return [_row_to_task(row) for row in rows]
    except Exception:
        logger.warning("生成任务列表读取失败", exc_info=True)
        return []


def list_tasks_by_status(phone: str, statuses: tuple[str, ...]) -> list[dict]:
    """按状态列出任务，供首页只拉取进行中的记录。"""
    if not statuses:
        return []
    try:
        placeholders = ", ".join("%s" for _ in statuses)
        with open_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM generation_tasks
                 WHERE phone = %s AND status IN ({placeholders})
                 ORDER BY created_at DESC, id DESC
                """,
                (phone, *statuses),
            ).fetchall()
        return [_row_to_task(row) for row in rows]
    except Exception:
        logger.warning("生成任务状态列表读取失败", exc_info=True)
        return []


def update_task(phone: str, task_id: str, **fields: Any) -> bool:
    """局部更新任务字段；未知字段忽略，JSON 字段自动序列化。"""
    updates = {key: value for key, value in fields.items() if key in _UPDATABLE_FIELDS}
    if not updates:
        return False
    updates["updated_at"] = _now()
    assignments = ", ".join(f"{key}=%s" for key in updates)
    params = [
        _dumps(value) if key in _JSON_FIELDS else value
        for key, value in updates.items()
    ]
    try:
        with open_connection() as conn:
            cursor = conn.execute(
                f"UPDATE generation_tasks SET {assignments} WHERE phone = %s AND id = %s",
                (*params, phone, task_id),
            )
            return cursor.rowcount > 0
    except Exception:
        logger.warning("生成任务更新失败：%s", task_id, exc_info=True)
        return False


def delete_task(phone: str, task_id: str) -> bool:
    """删除当前用户的一条生成任务；不存在或异常时返回 False。"""
    try:
        with open_connection() as conn:
            cursor = conn.execute(
                "DELETE FROM generation_tasks WHERE phone = %s AND id = %s",
                (phone, task_id),
            )
            return cursor.rowcount > 0
    except Exception:
        logger.warning("生成任务删除失败：%s", task_id, exc_info=True)
        return False


def recover_stale_tasks() -> int:
    """服务启动时把 preparing/generating 任务标为失败，避免首页永久 loading。"""
    try:
        with open_connection() as conn:
            placeholders = ", ".join("%s" for _ in _STALE_STATUSES)
            cursor = conn.execute(
                f"""
                UPDATE generation_tasks
                   SET status = 'failed',
                       error = %s,
                       updated_at = %s
                 WHERE status IN ({placeholders})
                """,
                ("服务重启，任务已中断，请重新生成", _now(), *_STALE_STATUSES),
            )
            count = int(cursor.rowcount)
        if count:
            logger.info("启动恢复：已将 %s 条中断的生成任务标记为失败", count)
        return count
    except Exception:
        logger.warning("生成任务启动恢复失败", exc_info=True)
        return 0


__all__ = [
    "ACTIVE_STATUSES",
    "create_task",
    "get_task",
    "list_tasks",
    "list_tasks_by_status",
    "update_task",
    "delete_task",
    "recover_stale_tasks",
]
