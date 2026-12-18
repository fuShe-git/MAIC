"""课件资产存储层：导出 course_db 的公共函数，并暴露各持久化子模块。

连接、事务与建表统一由 app.storage.mysql_db 提供（MySQL + PyMySQL）。
"""

from app.storage import embedding_db  # noqa: F401  （向量化配置持久化，按需 from app.storage import embedding_db）
from app.storage import folder_db  # noqa: F401  （文件夹持久化模块，按需 from app.storage import folder_db）
from app.storage import llm_config_db  # noqa: F401  （大模型配置持久化，按需 from app.storage import llm_config_db）
from app.storage import task_db  # noqa: F401  （生成任务状态持久化，按需 from app.storage import task_db）
from app.storage import user_db  # noqa: F401  （用户与短信验证码持久化，按需 from app.storage import user_db）
from app.storage.course_db import (
    delete_course,
    get_course,
    get_remarks,
    list_courses,
    save_course,
    set_remark,
    update_status,
)
from app.storage.mysql_db import init_db

__all__ = [
    "init_db",
    "save_course",
    "list_courses",
    "get_course",
    "delete_course",
    "set_remark",
    "get_remarks",
    "update_status",
    "folder_db",
    "llm_config_db",
    "embedding_db",
    "user_db",
    "task_db",
]
