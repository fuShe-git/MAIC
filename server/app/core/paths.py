"""产物路径与对外 URL 的统一入口。

开发/生产共用一套地址：物理文件放在 MAIC_OUTPUT_DIR（默认 server/outputs），
对外只暴露 /api 开头的同源 URL，前端不再依赖 Vite 的 /@fs 开发期机制。
业务数据（课件、文件夹、配置）存放在 MySQL，连接信息见 app.core.config.Settings 的 db_* 字段。
"""

from pathlib import Path
from urllib.parse import quote

from app.core.config import get_settings
from app.core.ownership import phone_segment, require_phone

_DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[2] / "outputs"


def resolve_output_dir() -> Path:
    """产物根目录：优先环境变量 MAIC_OUTPUT_DIR，缺省为 server/outputs。"""
    configured = (get_settings().maic_output_dir or "").strip()
    path = Path(configured).expanduser() if configured else _DEFAULT_OUTPUT_DIR
    return path.resolve()


OUTPUT_DIR = resolve_output_dir()
VIDEOS_DIR = OUTPUT_DIR / "videos"
AUDIO_DIR = OUTPUT_DIR / "audio"


def user_videos_dir(phone: str) -> Path:
    """某个用户的课件 HTML 目录：outputs/videos/<手机号>。"""
    return VIDEOS_DIR / phone_segment(require_phone(phone))


def user_audio_dir(phone: str) -> Path:
    """某个用户的中间音频目录：outputs/audio/<手机号>。"""
    return AUDIO_DIR / phone_segment(require_phone(phone))


def user_covers_dir(phone: str) -> Path:
    """课件封面缓存目录：放在该用户 videos 的隐藏子目录里。"""
    return user_videos_dir(phone) / ".covers"


def user_pptx_dir(phone: str) -> Path:
    """PPTX 历史缓存目录；已停用缓存，仅用于清理旧版本残留。"""
    return user_videos_dir(phone) / ".pptx"


def api_prefix() -> str:
    """当前 API 前缀，去掉尾部斜杠，便于拼接 URL。"""
    return (get_settings().api_prefix or "").rstrip("/")


def artifact_url(path: str | Path, kind: str = "html") -> str:
    """把产物绝对路径转成浏览器可访问的同源 URL。

    - 空值返回空串，保持原有「未生成」语义；
    - 完整 URL / data / blob、本站 API 地址与 Vite 的 /@fs 地址原样透传；
    - 其余一律按「服务器本地文件路径」处理：只取文件名拼到
      /generated/files/{name}/html|media。注意 POSIX 绝对路径（如
      /app/outputs/videos/xxx.html）同样以 / 开头，不能当成站内 URL 透传，
      否则浏览器会去请求域名下的 /app/...，线上网关没有该路由。
    - 历史数据里的 /generated/files/{name}/{segment} 也按文件名重新拼当前前缀。
      HTML 与 mp4/mp3 都走后端接口，开发（Vite 代理 /api）与生产（Nginx 反代 /api）均可用。
    """
    text = str(path or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://", "data:", "blob:")):
        return text
    prefix = api_prefix()
    if text.startswith("/@fs/") or (prefix and text.startswith(f"{prefix}/")):
        return text
    # POSIX / Windows / 历史无前缀路径统一取文件名；/generated/files/... 取倒数第二段
    parts = text.replace("\\", "/").split("/")
    name = parts[-1]
    if len(parts) >= 2 and parts[-1] in ("html", "media"):
        name = parts[-2]
    if not name or "/" in name:
        return ""
    segment = "html" if kind == "html" else "media"
    return f"{prefix}/generated/files/{quote(name, safe='')}/{segment}"
