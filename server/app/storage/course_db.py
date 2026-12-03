"""课件资产库（MySQL）：记录课件元数据与产物快照。

约定：
- 本模块全部是同步函数，调用方必须用 asyncio.to_thread 包裹，避免阻塞事件循环；
- 所有异常只记日志并返回安全默认值，绝不阻断课件生成主流程；
- 连接、事务与建表统一由 app.storage.mysql_db 提供（PyMySQL + InnoDB）。
"""

import json
import logging
from typing import Optional

from app.core.paths import artifact_url
from app.storage.mysql_db import Row, open_connection

logger = logging.getLogger(__name__)


def _dumps(value) -> str:
    """JSON 序列化兜底：任何异常都退化为空串，不让写库失败影响生成。"""
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        logger.debug("快照序列化失败", exc_info=True)
        return ""


def _loads(text: str, default):
    try:
        return json.loads(text) if text else default
    except Exception:
        logger.debug("快照反序列化失败", exc_info=True)
        return default


def _row_text(row: Row, key: str) -> str:
    """兼容旧表结构：缺失列按空串处理，避免读接口因迁移未完成而报错。"""
    try:
        return str(row[key] or "")
    except (KeyError, IndexError, TypeError):
        return ""


def _row_to_course(row: Row) -> dict:
    """数据库行 → 对外字典，附带反序列化后的快照字段。"""
    return {
        "id": row["id"],
        "topic": row["topic"],
        "createdAt": row["created_at"],
        "status": row["status"],
        "pageCount": int(row["page_count"] or 0),
        "htmlPath": row["html_path"],
        # 浏览器可直接访问的同源地址；htmlPath 仍保留绝对路径供后端文件 IO
        "htmlUrl": artifact_url(row["html_path"], "html"),
        "coverUrl": _row_text(row, "cover_url"),
        "coverKey": _row_text(row, "cover_key"),
        "catalogList": _loads(row["catalog_json"], []),
        "pageList": _loads(row["page_json"], []),
        "audioList": _loads(row["audio_json"], []),
        "quizList": _loads(row["quiz_json"], []),
    }


def save_course(
    phone: str,
    course_id: str,
    topic: str,
    created_at: str,
    status: str,
    page_count: int,
    html_path: str,
    catalog_list: Optional[list] = None,
    page_list: Optional[list] = None,
    audio_list: Optional[list] = None,
    quiz_list: Optional[list] = None,
    cover_url: str = "",
    cover_key: str = "",
) -> bool:
    """写入/更新一条课件记录（含产物快照列），主键冲突时整体覆盖。"""
    try:
        with open_connection() as conn:
            conn.execute(
                """
                INSERT INTO courses
                    (phone, id, topic, created_at, status, page_count, html_path,
                     cover_url, cover_key, catalog_json, page_json, audio_json, quiz_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    topic=VALUES(topic),
                    status=VALUES(status),
                    page_count=VALUES(page_count),
                    html_path=VALUES(html_path),
                    cover_url=COALESCE(NULLIF(VALUES(cover_url), ''), cover_url),
                    cover_key=COALESCE(NULLIF(VALUES(cover_key), ''), cover_key),
                    catalog_json=VALUES(catalog_json),
                    page_json=VALUES(page_json),
                    audio_json=VALUES(audio_json),
                    quiz_json=VALUES(quiz_json)
                """,
                (
                    phone,
                    course_id,
                    topic,
                    created_at,
                    status,
                    page_count,
                    html_path,
                    cover_url,
                    cover_key,
                    _dumps(catalog_list),
                    _dumps(page_list),
                    _dumps(audio_list),
                    _dumps(quiz_list),
                ),
            )
        return True
    except Exception:
        logger.warning("课件写库失败：%s", course_id, exc_info=True)
        return False


def list_courses(phone: str, page: int = 1, page_size: int = 10) -> dict:
    """分页倒序列出当前用户的课件（含大字段快照，供列表页直接展示）。"""
    try:
        page = max(1, int(page))
        page_size = min(50, max(1, int(page_size)))
        offset = (page - 1) * page_size
        with open_connection() as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS total FROM courses WHERE phone = %s", (phone,)
            ).fetchone()
            total = int(total_row["total"]) if total_row else 0
            rows = conn.execute(
                """
                SELECT * FROM courses
                 WHERE phone = %s
                 ORDER BY created_at DESC, id DESC
                 LIMIT %s OFFSET %s
                """,
                (phone, page_size, offset),
            ).fetchall()
        return {
            "total": total,
            "page": page,
            "pageSize": page_size,
            "items": [_row_to_course(row) for row in rows],
        }
    except Exception:
        logger.warning("课件列表查询失败", exc_info=True)
        return {"total": 0, "page": 1, "pageSize": page_size, "items": []}


def get_course(phone: str, course_id: str) -> Optional[dict]:
    """取当前用户的一条课件记录（含全部产物快照）；不存在或异常返回 None。"""
    try:
        with open_connection() as conn:
            row = conn.execute(
                "SELECT * FROM courses WHERE phone = %s AND id = %s",
                (phone, course_id),
            ).fetchone()
        return _row_to_course(row) if row else None
    except Exception:
        logger.warning("课件查询失败：%s", course_id, exc_info=True)
        return None


def delete_course(phone: str, course_id: str) -> bool:
    """删除当前用户的一条课件记录（连同备注名）；返回是否真的删掉了。"""
    try:
        with open_connection() as conn:
            cursor = conn.execute(
                "DELETE FROM courses WHERE phone = %s AND id = %s",
                (phone, course_id),
            )
            removed = cursor.rowcount > 0
            # 备注名与课件同生共死，避免残留脏数据
            conn.execute(
                "DELETE FROM course_remarks WHERE phone = %s AND id = %s",
                (phone, course_id),
            )
        return removed
    except Exception:
        logger.warning("课件删除失败：%s", course_id, exc_info=True)
        return False


def set_remark(phone: str, course_id: str, remark: str) -> bool:
    """写入课件备注名；空串表示清除备注（列表回退课件自带标题）。"""
    try:
        with open_connection() as conn:
            if remark:
                conn.execute(
                    """
                    INSERT INTO course_remarks (phone, id, remark) VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE remark=VALUES(remark)
                    """,
                    (phone, course_id, remark),
                )
            else:
                conn.execute(
                    "DELETE FROM course_remarks WHERE phone = %s AND id = %s",
                    (phone, course_id),
                )
        return True
    except Exception:
        logger.warning("课件备注写入失败：%s", course_id, exc_info=True)
        return False


def get_remarks(phone: str) -> dict:
    """当前用户的全部备注名（课件 id → 备注），供列表接口一次性合并。"""
    try:
        with open_connection() as conn:
            rows = conn.execute(
                "SELECT id, remark FROM course_remarks WHERE phone = %s", (phone,)
            ).fetchall()
        return {row["id"]: row["remark"] for row in rows if row["remark"]}
    except Exception:
        logger.warning("课件备注读取失败", exc_info=True)
        return {}


def get_covers(phone: str) -> dict:
    """当前用户的封面地址（课件 id → {coverUrl, coverKey}），供列表接口一次性合并。"""
    try:
        with open_connection() as conn:
            rows = conn.execute(
                "SELECT id, cover_url, cover_key FROM courses WHERE phone = %s",
                (phone,),
            ).fetchall()
        return {
            str(row["id"]): {
                "coverUrl": str(row["cover_url"] or ""),
                "coverKey": str(row["cover_key"] or ""),
            }
            for row in rows
            if str(row["cover_url"] or "")
        }
    except Exception:
        logger.warning("课件封面读取失败", exc_info=True)
        return {}


def update_status(phone: str, course_id: str, status: str) -> bool:
    """更新当前用户课件状态（done / partial）。"""
    try:
        with open_connection() as conn:
            cursor = conn.execute(
                "UPDATE courses SET status = %s WHERE phone = %s AND id = %s",
                (status, phone, course_id),
            )
            updated = cursor.rowcount > 0
        return updated
    except Exception:
        logger.warning("课件状态更新失败：%s", course_id, exc_info=True)
        return False


__all__ = [
    "save_course",
    "list_courses",
    "get_course",
    "delete_course",
    "set_remark",
    "get_remarks",
    "get_covers",
    "update_status",
]
