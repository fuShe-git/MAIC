"""业务数据库（MySQL）连接底座：连接、事务、建表。

专业名词解释：
- PyMySQL：纯 Python 实现的 MySQL 驱动（DB-API 2.0 规范），免编译，Windows 上装包省事；
- 游标（Cursor）：执行 SQL、取回结果集的对象；这里统一用 DictCursor，取回的行是 dict；
- 事务（Transaction）：一组「要么全成功、要么全回滚」的写操作，InnoDB 用 COMMIT / ROLLBACK 保证；
- 占位符（Placeholder）：SQL 里的参数占位符统一用 %s，由驱动负责转义，防 SQL 注入。

设计取舍：
- 对外保留 `conn.execute(sql, params)` / `fetchone()` / `fetchall()` / `rowcount` 的调用方式，
  四个存储模块只需专注 SQL 与类型，业务调用方（API 路由、Agent）完全不用动；
- 每次调用新建连接：当前服务单 worker、低并发，连接建立开销可接受；引入连接池要多一层
  生命周期管理，收益不明显，暂不引入；
- 建表集中在 init_db()，应用启动时执行一次，不在每次连接时重复执行 DDL。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator, Optional, Sequence

import pymysql
from pymysql.cursors import DictCursor

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# 字符集与排序规则：utf8mb4 才能存中文与 emoji；utf8mb4_unicode_ci 在 MySQL 5.7 / 8.0 都可用。
_TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"

# 业务表结构：
# - 主键用 VARCHAR：MySQL 的 TEXT 不能作主键，且索引需指定前缀长度；
# - 长 JSON 快照用 LONGTEXT（MySQL 的 TEXT 系不支持 DEFAULT，空值由应用层兜底）；
# - folder_courses 用 sort_order 自增列保证文件夹内的插入顺序；
# - 索引内联建表：MySQL 不支持 CREATE INDEX IF NOT EXISTS。
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    f"""
    CREATE TABLE IF NOT EXISTS courses (
        id           VARCHAR(64)  NOT NULL,
        topic        VARCHAR(512) NOT NULL DEFAULT '',
        created_at   VARCHAR(32)  NOT NULL DEFAULT '',
        status       VARCHAR(16)  NOT NULL DEFAULT 'done',
        page_count   INT          NOT NULL DEFAULT 0,
        html_path    VARCHAR(512) NOT NULL DEFAULT '',
        catalog_json LONGTEXT     NULL,
        page_json    LONGTEXT     NULL,
        audio_json   LONGTEXT     NULL,
        quiz_json    LONGTEXT     NULL,
        PRIMARY KEY (id),
        KEY idx_courses_created (created_at)
    ) {_TABLE_OPTIONS}
    """,
    # 课件备注名：按文件 id 存用户自定义名称，和课件记录解耦
    # （列表是按文件扫描出来的，历史文件可能没有 courses 记录）
    f"""
    CREATE TABLE IF NOT EXISTS course_remarks (
        id     VARCHAR(64)  NOT NULL,
        remark VARCHAR(512) NOT NULL DEFAULT '',
        PRIMARY KEY (id)
    ) {_TABLE_OPTIONS}
    """,
    f"""
    CREATE TABLE IF NOT EXISTS folders (
        id         VARCHAR(64)  NOT NULL,
        name       VARCHAR(255) NOT NULL DEFAULT '',
        created_at VARCHAR(32)  NOT NULL DEFAULT '',
        PRIMARY KEY (id),
        KEY idx_folders_created (created_at)
    ) {_TABLE_OPTIONS}
    """,
    # 一门课程最多归属一个文件夹（UNIQUE course_id 兜底）；
    # sort_order 自增，按插入顺序排列，移入即排到末尾。
    f"""
    CREATE TABLE IF NOT EXISTS folder_courses (
        folder_id  VARCHAR(64) NOT NULL,
        course_id  VARCHAR(64) NOT NULL,
        sort_order BIGINT      NOT NULL AUTO_INCREMENT,
        PRIMARY KEY (folder_id, course_id),
        UNIQUE KEY idx_folder_courses_course (course_id),
        UNIQUE KEY idx_folder_courses_sort (sort_order)
    ) {_TABLE_OPTIONS}
    """,
    f"""
    CREATE TABLE IF NOT EXISTS llm_configs (
        id         VARCHAR(64)  NOT NULL,
        name       VARCHAR(255) NOT NULL DEFAULT '',
        base_url   VARCHAR(512) NOT NULL DEFAULT '',
        api_key    VARCHAR(512) NOT NULL DEFAULT '',
        timeout    INT          NOT NULL DEFAULT 120,
        created_at VARCHAR(32)  NOT NULL DEFAULT '',
        updated_at VARCHAR(32)  NOT NULL DEFAULT '',
        PRIMARY KEY (id),
        KEY idx_llm_configs_created (created_at)
    ) {_TABLE_OPTIONS}
    """,
    f"""
    CREATE TABLE IF NOT EXISTS llm_models (
        config_id  VARCHAR(64)  NOT NULL,
        id         VARCHAR(64)  NOT NULL,
        name       VARCHAR(255) NOT NULL DEFAULT '',
        sort_order INT          NOT NULL DEFAULT 0,
        PRIMARY KEY (config_id, id),
        KEY idx_llm_models_config (config_id, sort_order)
    ) {_TABLE_OPTIONS}
    """,
    # 向量化服务只有一个全局配置，用 CHECK (id = 1) 在数据库层面约束（MySQL 8.0.16+ 生效）
    f"""
    CREATE TABLE IF NOT EXISTS embedding_config (
        id         INT           NOT NULL,
        base_url   VARCHAR(512)  NOT NULL DEFAULT '',
        model      VARCHAR(191)  NOT NULL DEFAULT '',
        dimensions INT           NOT NULL DEFAULT 1024,
        timeout    INT           NOT NULL DEFAULT 120,
        api_key    VARCHAR(1024) NOT NULL DEFAULT '',
        created_at VARCHAR(32)   NOT NULL DEFAULT '',
        updated_at VARCHAR(32)   NOT NULL DEFAULT '',
        PRIMARY KEY (id),
        CONSTRAINT chk_embedding_single CHECK (id = 1)
    ) {_TABLE_OPTIONS}
    """,
    # 用户表：手机号全局唯一作为登录账号；密码只存 bcrypt 哈希，绝不落明文
    f"""
    CREATE TABLE IF NOT EXISTS users (
        id            VARCHAR(64)  NOT NULL,
        phone         VARCHAR(20)  NOT NULL,
        password_hash VARCHAR(255) NOT NULL DEFAULT '',
        nickname      VARCHAR(64)  NOT NULL DEFAULT '',
        status        VARCHAR(16)  NOT NULL DEFAULT 'active',
        created_at    VARCHAR(32)  NOT NULL DEFAULT '',
        updated_at    VARCHAR(32)  NOT NULL DEFAULT '',
        last_login_at VARCHAR(32)  NOT NULL DEFAULT '',
        PRIMARY KEY (id),
        UNIQUE KEY uniq_users_phone (phone),
        KEY idx_users_created (created_at)
    ) {_TABLE_OPTIONS}
    """,
    # 短信验证码：按手机号 + 场景（register / login）记录；
    # consumed 标记已使用，attempts 记录输错次数，过期判断在应用层做（时间统一 ISO 字符串）。
    f"""
    CREATE TABLE IF NOT EXISTS sms_codes (
        id         BIGINT      NOT NULL AUTO_INCREMENT,
        phone      VARCHAR(20) NOT NULL,
        scene      VARCHAR(16) NOT NULL DEFAULT 'login',
        code       VARCHAR(8)  NOT NULL DEFAULT '',
        attempts   INT         NOT NULL DEFAULT 0,
        consumed   TINYINT     NOT NULL DEFAULT 0,
        created_at VARCHAR(32) NOT NULL DEFAULT '',
        expires_at VARCHAR(32) NOT NULL DEFAULT '',
        PRIMARY KEY (id),
        KEY idx_sms_codes_phone_scene (phone, scene, created_at),
        KEY idx_sms_codes_expires (expires_at)
    ) {_TABLE_OPTIONS}
    """,
)


class Row(dict):
    """数据库行：支持 row["col"] 与 row[0] 两种取值方式。"""

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


class Result:
    """执行结果：提供 rowcount / lastrowid / fetchone / fetchall。"""

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        """受影响行数；驱动异常时返回 0，调用方按「未命中」处理。"""
        try:
            return int(self._cursor.rowcount)
        except Exception:  # pragma: no cover - 驱动极少走到这里
            logger.debug("读取 rowcount 失败", exc_info=True)
            return 0

    @property
    def lastrowid(self) -> Optional[int]:
        return self._cursor.lastrowid

    def fetchone(self) -> Optional[Row]:
        row = self._cursor.fetchone()
        return Row(row) if row is not None else None

    def fetchall(self) -> list[Row]:
        rows = self._cursor.fetchall() or ()
        return [Row(row) for row in rows]

    def close(self) -> None:
        try:
            self._cursor.close()
        except Exception:  # pragma: no cover - 关闭失败不影响业务流程
            logger.debug("游标关闭失败", exc_info=True)


class Connection:
    """PyMySQL 连接的薄包装，对外提供 `conn.execute(...)` 调用方式。"""

    def __init__(self, raw: "pymysql.connections.Connection") -> None:
        self._raw = raw
        self._results: list[Result] = []

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Result:
        """执行一条 SQL；params 用 %s 占位，由驱动转义。"""
        cursor = self._raw.cursor()
        cursor.execute(sql, tuple(params) if params else None)
        result = Result(cursor)
        self._results.append(result)
        return result

    def close(self) -> None:
        for result in self._results:
            result.close()
        self._results.clear()
        try:
            self._raw.close()
        except Exception:  # pragma: no cover - 连接可能已被服务端断开
            logger.debug("数据库连接关闭失败", exc_info=True)


def _connect() -> "pymysql.connections.Connection":
    """按 Settings 里的 DB_* 配置建立一条 InnoDB 连接。"""
    settings = get_settings()
    return pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        database=settings.db_name,
        charset=settings.db_charset or "utf8mb4",
        connect_timeout=settings.db_connect_timeout or 10,
        cursorclass=DictCursor,
        autocommit=False,
    )


@contextmanager
def open_connection() -> Iterator[Connection]:
    """打开连接：正常退出提交事务，异常回滚并原样抛出，最终关闭连接与游标。"""
    raw = _connect()
    conn = Connection(raw)
    try:
        yield conn
    except Exception:
        try:
            raw.rollback()
        except Exception:  # pragma: no cover - 回滚失败时保留原始异常
            logger.debug("事务回滚失败", exc_info=True)
        raise
    else:
        raw.commit()
    finally:
        conn.close()


def init_db() -> bool:
    """创建业务表（应用启动时执行一次）；失败只记错误日志，不携带密码。"""
    settings = get_settings()
    try:
        with open_connection() as conn:
            for statement in _SCHEMA_STATEMENTS:
                conn.execute(statement)
    except Exception:
        logger.error(
            "业务数据库初始化失败（%s:%s/%s），请检查 DB_* 配置、库是否已创建、账号是否有建表权限",
            settings.db_host,
            settings.db_port,
            settings.db_name,
            exc_info=True,
        )
        return False
    logger.info(
        "业务数据库初始化完成：%s:%s/%s",
        settings.db_host,
        settings.db_port,
        settings.db_name,
    )
    return True
