"""课件旁白音频与首屏封面上传阿里云 OSS。

音频部分替代把 mp3 转 base64 塞进课件 HTML；封面部分在生成课件时
把第一页 PNG 上传到独立目录，历史列表直接渲染公网 URL，不再按需截图。

设计约定：
- 音频 key 为 `{OSS_AUDIO_PREFIX}/{course_id}/{ind}.mp3`（整页旧格式）或
  `{OSS_AUDIO_PREFIX}/{course_id}/{ind}/{seg}.mp3`（分段新格式），封面 key 为
  `{OSS_COVER_PREFIX}/{course_id}/cover.png`。课件 id 是 32 位随机 hex、全局唯一，
  因此删除课件时按前缀清理不会误删别的课件，也不在 key 里暴露手机号；
- Bucket 为公共读：上传后直接拼公网 URL，浏览器无需签名即可播放/展示；
- 上传失败统一由生成层重试：音频由 attach_audio_urls 内部重试，封面由
  build_course_cover 对「截图 + 上传」整体重试 2 次（共 3 次）；仍失败不阻断课件生成；
- OSS 未配置（本地开发）时安全降级：音频回退 base64，封面回退首页占位图。

对外可用函数：
    oss_enabled()             OSS 是否已配置齐全
    attach_audio_urls()       逐项上传音频并写入 audio_url / audio_key
    upload_cover_bytes()      上传首屏 PNG，返回 (公网 URL, 对象 key)
    delete_course_audios()    删除某课件的全部音频（DB key 精确删 + 前缀兜底）
    delete_course_cover()     删除某课件的 OSS 封面
"""

import logging
import time
from pathlib import Path
from typing import Iterable, Optional

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# 首次 + 2 次重试
_UPLOAD_ATTEMPTS = 3
# 重试退避基数（秒）：第 1 次失败等 0.5s，第 2 次失败等 1s
_RETRY_DELAY_SECONDS = 0.5
_AUDIO_CONTENT_TYPE = "audio/mpeg"
_COVER_CONTENT_TYPE = "image/png"
# oss2 批量删除单次上限
_DELETE_BATCH = 1000

# 惰性构造的 Bucket 客户端：OSS 未配置时不导入 oss2、不建立连接
_bucket_cache = None


def oss_enabled() -> bool:
    """OSS 四项必需配置是否齐全。"""
    return get_settings().oss_enabled


def _prefix() -> str:
    """OSS 音频目录前缀，去掉首尾多余的斜杠。"""
    return (get_settings().oss_audio_prefix or "audio").strip().strip("/")


def _course_prefix(course_id: str) -> str:
    """某课件在 OSS 下的目录前缀：{prefix}/{course_id}/。"""
    return f"{_prefix()}/{str(course_id or '').strip()}/"


def _cover_prefix() -> str:
    """OSS 封面目录前缀，去掉首尾多余的斜杠。"""
    return (get_settings().oss_cover_prefix or "covers").strip().strip("/")


def cover_key(course_id: str) -> str:
    """课件封面对象 key：{prefix}/{course_id}/cover.png。"""
    return f"{_cover_prefix()}/{str(course_id or '').strip()}/cover.png"


def audio_key(course_id: str, ind: int | str, seg: Optional[int] = None) -> str:
    """音频对象 key：整页为 `{prefix}/{course_id}/{ind}.mp3`，分段为 `{ind}/{seg}.mp3`。"""
    try:
        page_no = int(ind)
    except (TypeError, ValueError):
        page_no = 0
    if seg is None:
        return f"{_course_prefix(course_id)}{page_no}.mp3"
    try:
        seg_no = int(seg)
    except (TypeError, ValueError):
        seg_no = 0
    return f"{_course_prefix(course_id)}{page_no}/{seg_no}.mp3"


def audio_url(key: str) -> str:
    """对象 key → 公网播放地址；未配置公网前缀时按 bucket + endpoint 拼。"""
    settings = get_settings()
    base = (settings.oss_public_base_url or "").strip().rstrip("/")
    if not base:
        endpoint = (settings.oss_endpoint or "").strip()
        endpoint = endpoint.removeprefix("https://").removeprefix("http://").strip("/")
        host = f"{settings.oss_bucket}.{endpoint}".strip(".")
        base = f"https://{host}" if host else ""
    elif not base.startswith(("http://", "https://")):
        base = "https://" + base
    if not base:
        return ""
    return f"{base}/{str(key or '').lstrip('/')}"


def _get_bucket():
    """惰性创建 Bucket 客户端（进程内复用）；未安装 oss2 时抛出明确异常。"""
    global _bucket_cache
    if _bucket_cache is not None:
        return _bucket_cache

    settings = get_settings()
    import oss2  # 延迟导入，OSS 未启用时不要求安装

    auth = oss2.Auth(settings.oss_access_key_id, settings.oss_access_key_secret)
    _bucket_cache = oss2.Bucket(auth, settings.oss_endpoint, settings.oss_bucket)
    return _bucket_cache


def upload_audio_file(
    local_path: str | Path, course_id: str, ind: int | str, seg: Optional[int] = None
) -> tuple[str, str]:
    """上传单页或单段音频，返回 (公网 URL, 对象 key)；失败返回 ("", "")。

    失败自动重试 2 次；文件不存在或 OSS 未启用时直接返回空。
    """
    if not oss_enabled():
        return "", ""

    source = Path(local_path)
    if not source.is_file():
        return "", ""

    key = audio_key(course_id, ind, seg)
    for attempt in range(1, _UPLOAD_ATTEMPTS + 1):
        try:
            bucket = _get_bucket()
            bucket.put_object_from_file(
                key, str(source), headers={"Content-Type": _AUDIO_CONTENT_TYPE}
            )
            logger.info("音频已上传 OSS：%s", key)
            return audio_url(key), key
        except Exception as exc:
            logger.warning(
                "音频上传 OSS 失败（第 %s/%s 次）：%s（%s）",
                attempt,
                _UPLOAD_ATTEMPTS,
                key,
                exc,
            )
            if attempt < _UPLOAD_ATTEMPTS:
                time.sleep(_RETRY_DELAY_SECONDS * attempt)
    return "", ""


def upload_cover_bytes(png: bytes, course_id: str) -> tuple[str, str]:
    """单次上传课件首屏 PNG，返回 (公网 URL, 对象 key)；失败返回 ("", "")。

    重试由生成层 build_course_cover 统一处理，避免「截图重试 × 上传重试」叠加。
    同步函数，由调用方用 asyncio.to_thread 包裹，避免阻塞事件循环。
    """
    if not oss_enabled() or not png or not str(course_id or "").strip():
        return "", ""

    key = cover_key(course_id)
    try:
        bucket = _get_bucket()
        bucket.put_object(key, png, headers={"Content-Type": _COVER_CONTENT_TYPE})
        logger.info("课件封面已上传 OSS：%s", key)
        return audio_url(key), key
    except Exception as exc:
        logger.warning("课件封面上传 OSS 失败：%s（%s）", key, exc)
        return "", ""


def attach_audio_urls(course_id: str, audios: Optional[Iterable[dict]]) -> list[dict]:
    """给 audioList 逐项上传音频，写入 audio_url / audio_key。

    - 有 segments 的项逐段上传到 `{ind}/{seg}.mp3` 并写段级直链，页级字段取首段兼容旧逻辑；
    - 已有 http(s) URL 的项/段（重试时非目标页）直接复用，不重复上传；
    - 没有本地文件或上传失败的项保持没有 audio_url，播放时按无旁白兜底；
    - OSS 未启用时原样返回，由组装层回退 base64。
    """
    items = [item for item in (audios or []) if isinstance(item, dict)]
    if not items or not oss_enabled():
        return items

    for item in items:
        segments = item.get("segments")
        if isinstance(segments, list) and segments:
            ind = item.get("ind") or 0
            for seg_index, seg in enumerate(segments):
                if not isinstance(seg, dict):
                    continue
                if str(seg.get("audio_url") or "").startswith(("http://", "https://")):
                    continue
                local = str(seg.get("audio_path") or "")
                if not local:
                    continue
                url, key = upload_audio_file(local, course_id, ind, seg_index)
                if url:
                    seg["audio_url"] = url
                    seg["audio_key"] = key
            # 页级兼容字段：取第一个已上传段
            first = next(
                (
                    seg for seg in segments
                    if isinstance(seg, dict)
                    and str(seg.get("audio_url") or "").startswith(("http://", "https://"))
                ),
                None,
            )
            if first:
                item["audio_url"] = first["audio_url"]
                item["audio_key"] = first.get("audio_key") or ""
            continue
        if str(item.get("audio_url") or "").startswith(("http://", "https://")):
            continue
        local = str(item.get("audio_path") or "")
        if not local:
            continue
        url, key = upload_audio_file(local, course_id, item.get("ind") or 0)
        if url:
            item["audio_url"] = url
            item["audio_key"] = key
    return items


def _delete_keys(keys: Iterable[str]) -> int:
    """批量删除指定对象 key，返回成功提交的条数；异常只记日志。"""
    unique = list(dict.fromkeys(str(key) for key in keys if str(key or "").strip()))
    if not unique:
        return 0
    try:
        bucket = _get_bucket()
        for start in range(0, len(unique), _DELETE_BATCH):
            bucket.batch_delete_objects(unique[start:start + _DELETE_BATCH])
        logger.info("已删除 OSS 对象 %s 个", len(unique))
        return len(unique)
    except Exception as exc:
        logger.warning("OSS 音频删除失败（%s 个）：%s", len(unique), exc)
        return 0


def _delete_prefix(course_id: str) -> int:
    """按课件前缀列举并删除，兜底 DB 记录缺失或写库失败留下的音频。"""
    prefix = _course_prefix(course_id)
    try:
        import oss2

        bucket = _get_bucket()
        keys = [obj.key for obj in oss2.ObjectIterator(bucket, prefix=prefix)]
        return _delete_keys(keys)
    except Exception as exc:
        logger.warning("按前缀清理 OSS 音频失败：%s（%s）", prefix, exc)
        return 0


def delete_course_audios(
    course_id: str, audio_list: Optional[Iterable[dict]] = None
) -> int:
    """删除某课件的全部 OSS 音频。

    先按 DB 记录的 audio_key 精确删除，再按 {prefix}/{course_id}/ 前缀兜底，
    保证历史残留也能清干净；任何失败只记日志，不影响课件删除。
    """
    if not oss_enabled() or not str(course_id or "").strip():
        return 0

    keys = []
    for item in (audio_list or []):
        if not isinstance(item, dict):
            continue
        if item.get("audio_key"):
            keys.append(str(item["audio_key"]))
        for seg in (item.get("segments") or []):
            if isinstance(seg, dict) and seg.get("audio_key"):
                keys.append(str(seg["audio_key"]))
    deleted = _delete_keys(keys)
    deleted += _delete_prefix(course_id)
    return deleted


def _delete_cover_prefix(course_id: str) -> list[str]:
    """列举封面前缀下的对象 key，异常只记日志。"""
    prefix = f"{_cover_prefix()}/{str(course_id or '').strip()}/"
    try:
        import oss2

        bucket = _get_bucket()
        return [obj.key for obj in oss2.ObjectIterator(bucket, prefix=prefix)]
    except Exception as exc:
        logger.warning("按前缀查询 OSS 封面失败：%s（%s）", prefix, exc)
        return []


def delete_course_cover(course_id: str, stored_key: str = "") -> int:
    """删除某课件的 OSS 封面，DB key 与前缀列举去重后一次批量删除。"""
    if not oss_enabled() or not str(course_id or "").strip():
        return 0
    keys = [stored_key] if stored_key else []
    keys.extend(_delete_cover_prefix(course_id))
    return _delete_keys(dict.fromkeys(str(key) for key in keys if str(key or "").strip()))


__all__ = [
    "oss_enabled",
    "audio_key",
    "audio_url",
    "cover_key",
    "upload_audio_file",
    "upload_cover_bytes",
    "attach_audio_urls",
    "delete_course_audios",
    "delete_course_cover",
]
