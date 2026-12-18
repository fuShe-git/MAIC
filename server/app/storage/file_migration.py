"""存量产物迁移：把升级前共享目录里的文件归到默认手机号目录。

目录约定：
- 新：outputs/videos/<手机号>/*.html、outputs/audio/<手机号>/*.mp3；
- 旧：outputs/videos/*.html、outputs/audio/*.mp3。

迁移可重复执行：
- 目标文件已存在时跳过，不覆盖；
- 只处理目录第一层文件，不递归扫描用户目录，避免把新数据又搬一遍；
- 失败只记日志，不阻断应用启动。
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from app.core.ownership import DEFAULT_OWNER_PHONE
from app.core.paths import (
    AUDIO_DIR,
    VIDEOS_DIR,
    user_audio_dir,
    user_videos_dir,
)
from app.storage.mysql_db import open_connection

logger = logging.getLogger(__name__)


def _move_file(source: Path, target_dir: Path) -> bool:
    """移动单个文件；目标已存在时跳过，返回是否真的移动了。"""
    if not source.is_file():
        return False
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    if target.exists():
        logger.warning("产物迁移跳过（目标已存在）：%s", target)
        return False
    try:
        shutil.move(str(source), str(target))
        return True
    except OSError:
        logger.warning("产物迁移失败：%s → %s", source, target, exc_info=True)
        return False


def _move_flat_files(source_dir: Path, target_dir: Path, pattern: str) -> int:
    """搬运目录第一层匹配的文件，返回移动数量。"""
    if not source_dir.is_dir():
        return 0
    moved = 0
    for source in source_dir.glob(pattern):
        if source.is_file() and _move_file(source, target_dir):
            moved += 1
    return moved


def _move_cache_dir(source_dir: Path, target_dir: Path) -> int:
    """搬运旧封面 / PPTX 缓存目录里的文件。"""
    if not source_dir.is_dir():
        return 0
    moved = 0
    for source in source_dir.iterdir():
        if source.is_file() and _move_file(source, target_dir):
            moved += 1
    return moved


def _update_course_paths(phone: str) -> int:
    """把该用户存量课件的 html_path 指向新的用户目录。"""
    target_dir = user_videos_dir(phone)
    updated = 0
    try:
        with open_connection() as conn:
            rows = conn.execute(
                "SELECT id, html_path FROM courses WHERE phone = %s",
                (phone,),
            ).fetchall()
            old_shared_dir = VIDEOS_DIR.as_posix().rstrip("/") + "/"
            for row in rows:
                old_path = str(row["html_path"] or "").strip()
                if not old_path:
                    continue
                old_norm = old_path.replace("\\", "/")
                # 只改旧共享目录里的路径；自定义外部路径保持原样（Windows 盘符大小写不敏感）
                if not old_norm.casefold().startswith(old_shared_dir.casefold()):
                    continue
                file_name = old_norm.rsplit("/", 1)[-1]
                target = target_dir / file_name
                if not file_name or not target.is_file():
                    continue
                if target.as_posix() == old_norm:
                    continue
                conn.execute(
                    "UPDATE courses SET html_path = %s WHERE phone = %s AND id = %s",
                    (str(target), phone, row["id"]),
                )
                updated += 1
        if updated:
            logger.info("产物迁移：已更新 %d 条课件 html_path", updated)
    except Exception:
        logger.warning("产物迁移：更新课件路径失败", exc_info=True)
    return updated


def migrate_output_files(phone: str = DEFAULT_OWNER_PHONE) -> None:
    """把旧共享目录里的课件、音频、封面、PPTX 缓存归到指定手机号目录。"""
    target_videos = user_videos_dir(phone)
    target_audio = user_audio_dir(phone)
    target_videos.mkdir(parents=True, exist_ok=True)
    target_audio.mkdir(parents=True, exist_ok=True)

    video_count = _move_flat_files(VIDEOS_DIR, target_videos, "*.html")
    audio_count = _move_flat_files(AUDIO_DIR, target_audio, "*")
    cover_count = _move_cache_dir(VIDEOS_DIR / ".covers", target_videos / ".covers")
    pptx_count = _move_cache_dir(VIDEOS_DIR / ".pptx", target_videos / ".pptx")

    if any((video_count, audio_count, cover_count, pptx_count)):
        logger.info(
            "产物迁移完成：视频 %d、音频 %d、封面 %d、PPTX %d → ****%s",
            video_count,
            audio_count,
            cover_count,
            pptx_count,
            phone[-4:],
        )

    _update_course_paths(phone)
