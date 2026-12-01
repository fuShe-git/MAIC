"""生成任务的内存事件总线：后台任务发布进度，任意客户端可重复订阅。

背景：SSE（Server-Sent Events，服务端向浏览器单向推送进度）连接会随页面离开而断开，
但生成任务必须继续跑。把「事件源」从 SSE 连接挪到独立的事件总线后：
- 后台任务只管 publish，是否存在前端订阅都不影响执行；
- 页面重开时可重新订阅，并回放已产生的事件，避免进度丢失。

事件按「手机号 + taskId」隔离；仅保存在内存，服务重启由 task_db 的启动恢复兜底。
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Callable, Optional

logger = logging.getLogger(__name__)

Buffer = list[dict]
Subscriber = asyncio.Queue
_MAX_BUFFER = 500


class TaskEventBus:
    """按任务键缓存事件并广播给当前订阅者。"""

    def __init__(self) -> None:
        self._buffers: dict[str, Buffer] = defaultdict(list)
        self._subscribers: dict[str, set[Subscriber]] = defaultdict(set)

    def publish(self, key: str, event: Optional[dict]) -> None:
        """发布一条事件；None 作为结束标记，只通知订阅者不入缓冲。"""
        for queue in tuple(self._subscribers.get(key, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - 默认无容量上限
                logger.debug("任务事件订阅队列已满：%s", key)
        if event is None:
            return
        buffer = self._buffers[key]
        buffer.append(event)
        if len(buffer) > _MAX_BUFFER:
            del buffer[: len(buffer) - _MAX_BUFFER]

    def subscribe(self, key: str) -> Subscriber:
        """建立订阅并回放缓存事件；结束标记不回放。"""
        queue: Subscriber = asyncio.Queue()
        self._subscribers[key].add(queue)
        for event in tuple(self._buffers.get(key, ())):
            queue.put_nowait(event)
        return queue

    def unsubscribe(self, key: str, queue: Subscriber) -> None:
        subscribers = self._subscribers.get(key)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(key, None)

    def publisher(self, key: str) -> Callable[[dict], None]:
        """返回可直接传给 set_progress_emitter 的回调。"""

        def _emit_event(event: dict) -> None:
            self.publish(key, event)

        return _emit_event

    def clear(self, key: str) -> None:
        """任务重新开始时清空旧缓冲，避免回放上一轮结果。"""
        self._buffers.pop(key, None)
        for queue in tuple(self._subscribers.get(key, ())):
            self.unsubscribe(key, queue)


task_events = TaskEventBus()

__all__ = ["task_events", "TaskEventBus"]
