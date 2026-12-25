"""应用配置：支持从环境变量或 .env 文件读取。"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# 固定读取 server/.env，避免从仓库根目录启动时读不到配置
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """全局配置项。字段名即环境变量名（不区分大小写）。"""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    app_name: str = "MAIC API"
    debug: bool = False

    # 监听地址与端口：默认 0.0.0.0 让容器/远程机器可被访问，本地开发也照常可用
    host: str = "0.0.0.0"
    port: int = 8001

    # 产物根目录（课件 HTML、音频等文件）；留空时默认 server/outputs
    maic_output_dir: str = ""

    # MySQL 连接信息（业务数据：课件、文件夹、大模型与向量化配置）
    # 兼容 MySQL 5.7 / 8.0；字符集固定 utf8mb4，才能存中文与 emoji
    db_host: str = "localhost"
    db_port: int = 3306
    db_name: str = "maic"
    db_user: str = "root"
    db_password: str = ""
    db_charset: str = "utf8mb4"
    # 建立 TCP 连接的超时秒数，避免数据库不可达时请求长时间挂起
    db_connect_timeout: int = 10

    # 所有业务接口统一前缀，便于前端统一代理
    api_prefix: str = "/api"

    # 允许跨域的来源，多个用英文逗号分隔
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # ---------- 用户登录与鉴权 ----------
    # JWT（JSON Web Token）签名密钥：只从环境变量/.env 读取，不要写进代码。
    # 留空时使用进程级临时密钥（重启后所有登录态失效），并打印警告。
    jwt_secret: str = ""
    # token 有效天数（与前端本地保存时长保持一致）
    jwt_expire_days: int = 7
    jwt_algorithm: str = "HS256"
    # 资源 Cookie 是否只走 HTTPS；生产环境建议设为 true，本地 http 开发保持 false
    asset_cookie_secure: bool = False

    # ---------- 短信验证码（阿里云短信服务） ----------
    sms_provider: str = "aliyun"
    aliyun_sms_access_key_id: str = ""
    aliyun_sms_access_key_secret: str = ""
    aliyun_sms_sign_name: str = ""
    aliyun_sms_template_code: str = ""
    aliyun_sms_region: str = "cn-hangzhou"
    # 验证码有效期（分钟）
    sms_code_ttl_minutes: int = 5
    # 同一手机号两次发送的最小间隔（秒），防短信轰炸
    sms_resend_interval_seconds: int = 60
    # 同一手机号 24 小时内的发送上限
    sms_daily_limit_per_phone: int = 10
    # 单个验证码允许输错的次数，超过即作废
    sms_max_verify_attempts: int = 5
    # 调试模式：短信服务未配置时接口直接回传验证码（仅本地开发，生产必须关闭）
    sms_debug_code: bool = False

    # 讨论：课件上下文字符预算（Token 是模型处理文本的基本单位，限制长度可控制费用与延迟）
    discussion_context_chars: int = 16000
    # 讨论：随请求携带的最近对话轮数
    discussion_history_turns: int = 8
    # 讨论：联网搜索返回条数
    discussion_web_results: int = 3
    # 联网搜索密钥（讨论在课件不足时使用）
    tavily_api_key: str = ""

    # ---------- 阿里云 OSS（课件旁白音频与封面） ----------
    # Bucket 为公共读：上传后直接以公网 URL 播放，无需签名 URL；
    # 四项（key id / secret / bucket / endpoint）齐全才启用，缺省时回退旧的 base64 内嵌。
    oss_access_key_id: str = ""
    oss_access_key_secret: str = ""
    oss_bucket: str = ""
    oss_endpoint: str = ""
    # 音频公网访问前缀，形如 https://<bucket>.<endpoint>；留空时按 bucket + endpoint 自动拼
    oss_public_base_url: str = ""
    # OSS 内音频目录前缀
    oss_audio_prefix: str = "audio"
    # OSS 内课件封面目录前缀
    oss_cover_prefix: str = "covers"

    # 课件封面/按需封面截图超时（秒）；无头浏览器冷启动较慢，默认 30 秒
    html_check_cover_timeout: float = 30.0

    @property
    def oss_enabled(self) -> bool:
        """OSS 配置是否齐全；缺任一必需项时不启用，由组装层回退 base64。"""
        return bool(
            self.oss_access_key_id
            and self.oss_access_key_secret
            and self.oss_bucket
            and self.oss_endpoint
        )

    @property
    def cors_origin_list(self) -> list[str]:
        """把逗号分隔的字符串拆成列表，并去掉空白项。"""
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def sms_debug_enabled(self) -> bool:
        """调试模式是否可用：显式开关或 DEBUG=true 时生效。"""
        return bool(self.sms_debug_code or self.debug)


@lru_cache
def get_settings() -> Settings:
    """缓存配置实例，避免每次请求都重新解析 .env。"""
    return Settings()
