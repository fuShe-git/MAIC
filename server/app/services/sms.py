"""短信验证码发送服务：Provider 抽象 + 阿里云实现。

设计取舍：
- 用 Protocol 抽象发送能力，路由只依赖 `send_code(phone, code)`；
  以后换腾讯云/华为云只需要新增一个 Provider，路由与业务逻辑不用改；
- 阿里云侧走「号码认证服务 → 短信认证」的 SendSmsVerifyCode 接口：个人账号
  免资质使用系统赠送签名/模板，普通短信服务（dysmsapi）不认这些模板；
- SDK 延迟导入：未安装 SDK 时接口仍能启动，发送失败会返回明确错误，
  避免「一个可选能力把整个服务拖崩」；
- 密钥只从 Settings（环境变量 / .env）读取，日志里的手机号做脱敏处理。
"""

from __future__ import annotations

import json
import logging
from typing import Optional, Protocol

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class SmsProvider(Protocol):
    """短信服务商接口：成功返回 True，失败返回 False（不抛异常给路由）。"""

    def send_code(self, phone: str, code: str) -> bool: ...


def mask_phone(phone: str) -> str:
    """手机号脱敏：138****8000，日志里不出现完整号码。"""
    text = (phone or "").strip()
    if len(text) < 7:
        return "***"
    return f"{text[:3]}****{text[-4:]}"


class AliyunSmsProvider:
    """阿里云号码认证服务（短信认证）：走 SendSmsVerifyCode 接口。

    不能用普通短信服务（dysmsapi）的 SendSms：个人免资质的「赠送签名 + 赠送模板」
    只在短信认证产品下有效，用 dysmsapi 调用会报 isv.SMS_TEMPLATE_ILLEGAL。
    """

    def __init__(
        self,
        access_key_id: str,
        access_key_secret: str,
        sign_name: str,
        template_code: str,
        region: str = "cn-hangzhou",
    ) -> None:
        self._access_key_id = access_key_id
        self._access_key_secret = access_key_secret
        self._sign_name = sign_name
        self._template_code = template_code
        # 短信认证接口用统一域名，region 仅为兼容旧配置保留
        self._region = region or "cn-hangzhou"

    def send_code(self, phone: str, code: str) -> bool:
        try:
            from alibabacloud_dypnsapi20170525.client import Client as DypnsapiClient
            from alibabacloud_dypnsapi20170525 import models as dypns_models
            from alibabacloud_tea_openapi import models as open_api_models
            from alibabacloud_tea_util import models as util_models
        except ImportError:
            logger.error(
                "未安装短信认证 SDK，请执行：pip install alibabacloud-dypnsapi20170525"
            )
            return False

        try:
            config = open_api_models.Config(
                access_key_id=self._access_key_id,
                access_key_secret=self._access_key_secret,
            )
            config.endpoint = "dypnsapi.aliyuncs.com"
            client = DypnsapiClient(config)
            # 赠送模板通常同时含 ${code} 和 ${min} 两个变量，必须都赋值，
            # 否则阿里云报 isv.INVALID_PARAMETERS「模板变量内容无法发送」。
            # 验证码由本项目生成并落库校验，不依赖阿里云校验。
            ttl_minutes = max(1, int(get_settings().sms_code_ttl_minutes or 5))
            request = dypns_models.SendSmsVerifyCodeRequest(
                phone_number=phone,
                sign_name=self._sign_name,
                template_code=self._template_code,
                template_param=json.dumps(
                    {"code": code, "min": str(ttl_minutes)}, ensure_ascii=False
                ),
            )
            response = client.send_sms_verify_code_with_options(
                request, util_models.RuntimeOptions()
            )
            body = response.body
            if getattr(body, "code", "") == "OK":
                logger.info("验证码短信已发送：%s", mask_phone(phone))
                return True
            logger.warning(
                "验证码短信发送失败：%s code=%s message=%s",
                mask_phone(phone),
                getattr(body, "code", ""),
                getattr(body, "message", ""),
            )
            return False
        except Exception as exc:
            # Tea SDK 异常对象带 code / message，记下来便于定位签名、模板或额度问题
            logger.warning(
                "验证码短信发送异常：%s code=%s message=%s",
                mask_phone(phone),
                getattr(exc, "code", ""),
                getattr(exc, "message", str(exc)),
                exc_info=True,
            )
            return False


def build_sms_provider(settings: Optional[Settings] = None) -> Optional[SmsProvider]:
    """按配置构建 Provider；`aliyun` 指号码认证服务的短信认证。

    关键配置缺失时返回 None（由路由决定如何提示）。
    """
    config = settings or get_settings()
    provider = (config.sms_provider or "aliyun").strip().lower()

    if provider != "aliyun":
        logger.warning("不支持的短信服务商：%s（当前仅实现 aliyun）", provider)
        return None

    if not all(
        [
            (config.aliyun_sms_access_key_id or "").strip(),
            (config.aliyun_sms_access_key_secret or "").strip(),
            (config.aliyun_sms_sign_name or "").strip(),
            (config.aliyun_sms_template_code or "").strip(),
        ]
    ):
        logger.warning(
            "短信服务未配置完整：需要 ALIYUN_SMS_ACCESS_KEY_ID / ACCESS_KEY_SECRET / SIGN_NAME / TEMPLATE_CODE"
        )
        return None

    return AliyunSmsProvider(
        access_key_id=config.aliyun_sms_access_key_id.strip(),
        access_key_secret=config.aliyun_sms_access_key_secret.strip(),
        sign_name=config.aliyun_sms_sign_name.strip(),
        template_code=config.aliyun_sms_template_code.strip(),
        region=(config.aliyun_sms_region or "cn-hangzhou").strip(),
    )
