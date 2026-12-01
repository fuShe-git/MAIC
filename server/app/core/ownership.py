"""数据归属约定：所有业务数据按登录手机号隔离。

专业名词：
- 归属键（owner key）：用来判断一条数据属于谁的字段；本项目统一使用登录手机号；
- 存量归属：升级前已经存在的数据没有归属信息，统一归到 DEFAULT_OWNER_PHONE。

安全约定：
- 手机号只从后端登录态获取，绝不接受前端请求体传入，避免伪造他人身份；
- 手机号用作目录名时必须先清洗，杜绝 `../` 之类的路径穿越。
"""

from __future__ import annotations

import re

# 升级前的存量数据统一归属这个手机号（用户明确指定）
DEFAULT_OWNER_PHONE = "17837339775"

# 手机号作为目录名时只保留安全字符；正常 11 位数字不受影响
_PHONE_SEGMENT_RE = re.compile(r"[^0-9A-Za-z_-]+")


def require_phone(phone: str) -> str:
    """要求手机号非空；空值说明登录态异常，直接抛错而不是回退到默认用户。"""
    value = str(phone or "").strip()
    if not value:
        raise ValueError("缺少登录手机号，无法确定数据归属")
    return value


def phone_segment(phone: str) -> str:
    """把手机号转换成可安全用作目录名的片段；异常值回退到 _unknown。"""
    value = _PHONE_SEGMENT_RE.sub("", str(phone or "").strip())
    return value or "_unknown"
