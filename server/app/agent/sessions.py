"""会话记忆：多轮对话历史 + 最近一次产物快照 + 前置校验凭证。

- 会话历史：按「手机号 + sessionId」存 [{role, content}]，超 20 条裁掉最旧的；
- 产物快照：最近一次生成的 topic / catalogList / pageList / audioList / courseId，
  是 /chat/retry（手动重试失败页）与 revise_page（定向改页）的数据源；
- 前置校验凭证：记录最近一次预检通过的输入与规范化主题，供 /chat/stream 跳过重复校验。
纯内存实现：服务重启即清空，属会话级缓存，不承担持久化职责（持久化在 storage/course_db）。
"""

import logging
from typing import Optional
from uuid import uuid4

logger = logging.getLogger(__name__)

# 每个会话最多保留的历史条数
MAX_HISTORY = 20

# sessionId → [{role: "user"|"assistant", content: str}]
_HISTORY: dict[str, list[dict]] = {}
# sessionId → 最近一次产物快照
_SNAPSHOT: dict[str, dict] = {}


def _key(phone: str, session_id: Optional[str]) -> str:
    """把「手机号 + sessionId」规整成字典键，空 id 归并到该用户的默认会话。"""
    owner = str(phone or "").strip()
    return f"{owner}::{(session_id or '').strip() or '_default'}"


def get_history(phone: str, session_id: Optional[str]) -> list[dict]:
    """取当前用户的会话历史（副本），供意图识别与续写使用。"""
    return [dict(item) for item in _HISTORY.get(_key(phone, session_id), [])]


def append_message(phone: str, session_id: Optional[str], role: str, content: str) -> None:
    """追加一条会话消息，超过 MAX_HISTORY 条裁掉最旧的。"""
    try:
        key = _key(phone, session_id)
        history = _HISTORY.setdefault(key, [])
        history.append({"role": role, "content": str(content or "")})
        if len(history) > MAX_HISTORY:
            del history[: len(history) - MAX_HISTORY]
    except Exception:
        logger.debug("会话历史写入失败", exc_info=True)


def clear_history(phone: str, session_id: Optional[str]) -> None:
    """清空当前用户的指定会话历史。"""
    _HISTORY.pop(_key(phone, session_id), None)


def save_snapshot(phone: str, session_id: Optional[str], snapshot: dict) -> None:
    """保存当前用户最近一次产物快照（覆盖写）。异常只记日志。"""
    try:
        _SNAPSHOT[_key(phone, session_id)] = dict(snapshot or {})
    except Exception:
        logger.debug("快照写入失败", exc_info=True)


def get_snapshot(phone: str, session_id: Optional[str]) -> Optional[dict]:
    """取当前用户最近一次产物快照（副本）；没有则返回 None。"""
    snapshot = _SNAPSHOT.get(_key(phone, session_id))
    return dict(snapshot) if snapshot else None


def update_snapshot(phone: str, session_id: Optional[str], **fields) -> None:
    """增量更新当前用户的快照字段（例如重试后刷新 pageList）。"""
    try:
        snapshot = _SNAPSHOT.setdefault(_key(phone, session_id), {})
        snapshot.update(fields)
    except Exception:
        logger.debug("快照更新失败", exc_info=True)


# 「手机号 + sessionId」→ 最近一次预检结果（token / 原始输入 / 规范化主题）
# 纯内存：服务重启即清空；token 用于阻止直接调用 /chat/stream 绕过前置校验。
_PRECHECK: dict[str, dict] = {}


def save_precheck(phone: str, session_id: Optional[str], message: str, topic: str) -> str:
    """保存当前用户的预检结果并返回一次性凭证；同一会话只保留最近一次预检。"""
    token = uuid4().hex
    _PRECHECK[_key(phone, session_id)] = {
        "token": token,
        "message": str(message or "").strip(),
        "topic": str(topic or "").strip(),
    }
    return token


def get_precheck_topic(
    phone: str,
    session_id: Optional[str],
    token: Optional[str],
    message: str,
) -> str:
    """校验凭证与输入是否匹配；匹配则返回预检主题，否则返回空串。"""
    if not token:
        return ""
    item = _PRECHECK.get(_key(phone, session_id)) or {}
    if item.get("token") != token or item.get("message") != str(message or "").strip():
        return ""
    return str(item.get("topic") or "").strip()
