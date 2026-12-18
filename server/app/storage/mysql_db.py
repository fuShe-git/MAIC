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
from app.core.ownership import DEFAULT_OWNER_PHONE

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
        phone        VARCHAR(20)  NOT NULL DEFAULT '',
        topic        VARCHAR(512) NOT NULL DEFAULT '',
        created_at   VARCHAR(32)  NOT NULL DEFAULT '',
        status       VARCHAR(16)  NOT NULL DEFAULT 'done',
        page_count   INT          NOT NULL DEFAULT 0,
        html_path    VARCHAR(512) NOT NULL DEFAULT '',
        cover_url    VARCHAR(512) NOT NULL DEFAULT '',
        cover_key    VARCHAR(512) NOT NULL DEFAULT '',
        catalog_json LONGTEXT     NULL,
        page_json    LONGTEXT     NULL,
        audio_json   LONGTEXT     NULL,
        quiz_json    LONGTEXT     NULL,
        PRIMARY KEY (phone, id),
        KEY idx_courses_phone_created (phone, created_at)
    ) {_TABLE_OPTIONS}
    """,
    # 课件备注名：按「手机号 + 文件 id」存用户自定义名称，和课件记录解耦
    # （列表是按文件扫描出来的，历史文件可能没有 courses 记录）
    f"""
    CREATE TABLE IF NOT EXISTS course_remarks (
        id     VARCHAR(64)  NOT NULL,
        phone  VARCHAR(20)  NOT NULL DEFAULT '',
        remark VARCHAR(512) NOT NULL DEFAULT '',
        PRIMARY KEY (phone, id)
    ) {_TABLE_OPTIONS}
    """,
    # 生成任务记录：大纲/主题准备与课件生成由服务端托管，页面离开不中断。
    # 一条任务贯穿「准备 → 待审核 → 生成 → 完成」；完成后用 course_id 关联落盘课件。
    f"""
    CREATE TABLE IF NOT EXISTS generation_tasks (
        id           VARCHAR(64)  NOT NULL,
        phone        VARCHAR(20)  NOT NULL DEFAULT '',
        topic        VARCHAR(512) NOT NULL DEFAULT '',
        message      LONGTEXT     NULL,
        status       VARCHAR(24)  NOT NULL DEFAULT 'preparing',
        stage        VARCHAR(24)  NOT NULL DEFAULT 'outline_theme',
        session_id   VARCHAR(64)  NOT NULL DEFAULT '',
        model_id     VARCHAR(128) NOT NULL DEFAULT '',
        run_id       VARCHAR(64)  NOT NULL DEFAULT '',
        outline_json LONGTEXT     NULL,
        themes_json  LONGTEXT     NULL,
        thread_id    VARCHAR(64)  NOT NULL DEFAULT '',
        course_id    VARCHAR(64)  NOT NULL DEFAULT '',
        result_json  LONGTEXT     NULL,
        error        VARCHAR(512) NOT NULL DEFAULT '',
        created_at   VARCHAR(32)  NOT NULL DEFAULT '',
        updated_at   VARCHAR(32)  NOT NULL DEFAULT '',
        PRIMARY KEY (phone, id),
        KEY idx_generation_tasks_phone_created (phone, created_at),
        KEY idx_generation_tasks_phone_status (phone, status)
    ) {_TABLE_OPTIONS}
    """,
    f"""
    CREATE TABLE IF NOT EXISTS folders (
        id         VARCHAR(64)  NOT NULL,
        phone      VARCHAR(20)  NOT NULL DEFAULT '',
        name       VARCHAR(255) NOT NULL DEFAULT '',
        created_at VARCHAR(32)  NOT NULL DEFAULT '',
        PRIMARY KEY (phone, id),
        KEY idx_folders_phone_created (phone, created_at)
    ) {_TABLE_OPTIONS}
    """,
    # 一门课程最多归属一个文件夹（UNIQUE phone + course_id 兜底）；
    # sort_order 自增，按插入顺序排列，移入即排到末尾。
    f"""
    CREATE TABLE IF NOT EXISTS folder_courses (
        folder_id  VARCHAR(64) NOT NULL,
        course_id  VARCHAR(64) NOT NULL,
        phone      VARCHAR(20) NOT NULL DEFAULT '',
        sort_order BIGINT      NOT NULL AUTO_INCREMENT,
        PRIMARY KEY (phone, folder_id, course_id),
        UNIQUE KEY idx_folder_courses_course (phone, course_id),
        UNIQUE KEY idx_folder_courses_sort (sort_order),
        KEY idx_folder_courses_phone_folder (phone, folder_id, sort_order)
    ) {_TABLE_OPTIONS}
    """,
    f"""
    CREATE TABLE IF NOT EXISTS llm_configs (
        id         VARCHAR(64)  NOT NULL,
        phone      VARCHAR(20)  NOT NULL DEFAULT '',
        name       VARCHAR(255) NOT NULL DEFAULT '',
        base_url   VARCHAR(512) NOT NULL DEFAULT '',
        api_key    VARCHAR(512) NOT NULL DEFAULT '',
        timeout    INT          NOT NULL DEFAULT 120,
        created_at VARCHAR(32)  NOT NULL DEFAULT '',
        updated_at VARCHAR(32)  NOT NULL DEFAULT '',
        PRIMARY KEY (phone, id),
        KEY idx_llm_configs_phone_created (phone, created_at)
    ) {_TABLE_OPTIONS}
    """,
    f"""
    CREATE TABLE IF NOT EXISTS llm_models (
        config_id  VARCHAR(64)  NOT NULL,
        id         VARCHAR(64)  NOT NULL,
        phone      VARCHAR(20)  NOT NULL DEFAULT '',
        name       VARCHAR(255) NOT NULL DEFAULT '',
        sort_order INT          NOT NULL DEFAULT 0,
        PRIMARY KEY (phone, config_id, id),
        KEY idx_llm_models_phone_config (phone, config_id, sort_order)
    ) {_TABLE_OPTIONS}
    """,
    # 向量化配置按手机号各自一份：phone 唯一，未保存时回退 .env 平台默认值
    f"""
    CREATE TABLE IF NOT EXISTS embedding_config (
        id         INT           NOT NULL AUTO_INCREMENT,
        phone      VARCHAR(20)   NOT NULL DEFAULT '',
        base_url   VARCHAR(512)  NOT NULL DEFAULT '',
        model      VARCHAR(191)  NOT NULL DEFAULT '',
        dimensions INT           NOT NULL DEFAULT 1024,
        timeout    INT           NOT NULL DEFAULT 120,
        api_key    VARCHAR(1024) NOT NULL DEFAULT '',
        created_at VARCHAR(32)   NOT NULL DEFAULT '',
        updated_at VARCHAR(32)   NOT NULL DEFAULT '',
        PRIMARY KEY (id),
        UNIQUE KEY uniq_embedding_phone (phone)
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


# 需要按手机号隔离的业务表；迁移时统一补 phone 字段并回填存量归属
_PHONE_TABLES: tuple[str, ...] = (
    "courses",
    "course_remarks",
    "folders",
    "folder_courses",
    "llm_configs",
    "llm_models",
    "embedding_config",
)


def _column_exists(conn: Connection, table: str, column: str) -> bool:
    row = conn.execute(
        """
        SELECT 1 AS hit
          FROM information_schema.columns
         WHERE table_schema = DATABASE()
           AND table_name = %s
           AND column_name = %s
         LIMIT 1
        """,
        (table, column),
    ).fetchone()
    return row is not None


def _column_extra(conn: Connection, table: str, column: str) -> str:
    row = conn.execute(
        """
        SELECT EXTRA AS extra
          FROM information_schema.columns
         WHERE table_schema = DATABASE()
           AND table_name = %s
           AND column_name = %s
         LIMIT 1
        """,
        (table, column),
    ).fetchone()
    return str(row["extra"] or "").lower() if row else ""


def _index_columns(conn: Connection, table: str, index_name: str) -> list[str]:
    rows = conn.execute(
        """
        SELECT column_name
          FROM information_schema.statistics
         WHERE table_schema = DATABASE()
           AND table_name = %s
           AND index_name = %s
         ORDER BY seq_in_index
        """,
        (table, index_name),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _ensure_primary(conn: Connection, table: str, columns: tuple[str, ...]) -> None:
    """把主键调整为「手机号 + 原主键」，避免不同用户同 id 时互相覆盖。"""
    if _index_columns(conn, table, "PRIMARY") == list(columns):
        return
    target = ", ".join(f"`{column}`" for column in columns)
    conn.execute(
        f"ALTER TABLE `{table}` DROP PRIMARY KEY, ADD PRIMARY KEY ({target})"
    )
    logger.info("数据隔离迁移：%s 主键已调整为 (%s)", table, ", ".join(columns))


def _ensure_index(
    conn: Connection,
    table: str,
    index_name: str,
    columns: tuple[str, ...],
    *,
    unique: bool = False,
) -> None:
    """按目标列创建索引；同名索引列不一致时先删除再重建。"""
    current = _index_columns(conn, table, index_name)
    if current == list(columns):
        return
    if current:
        conn.execute(f"ALTER TABLE `{table}` DROP INDEX `{index_name}`")
    target = ", ".join(f"`{column}`" for column in columns)
    kind = "UNIQUE KEY" if unique else "KEY"
    conn.execute(f"ALTER TABLE `{table}` ADD {kind} `{index_name}` ({target})")
    logger.info("数据隔离迁移：%s 已建立索引 %s", table, index_name)


def _drop_check_constraints(conn: Connection, table: str) -> None:
    """删除历史 CHECK 约束（MySQL 5.7 没有真正的 CHECK，查不到就跳过）。"""
    try:
        rows = conn.execute(
            """
            SELECT constraint_name
              FROM information_schema.table_constraints
             WHERE table_schema = DATABASE()
               AND table_name = %s
               AND constraint_type = 'CHECK'
            """,
            (table,),
        ).fetchall()
    except Exception:
        logger.debug("读取 CHECK 约束失败，跳过：%s", table, exc_info=True)
        return

    for row in rows:
        name = str(row[0])
        try:
            conn.execute(f"ALTER TABLE `{table}` DROP CHECK `{name}`")
            logger.info("数据隔离迁移：%s 已删除 CHECK 约束 %s", table, name)
        except Exception:
            # MySQL 5.7 等版本不支持 DROP CHECK；约束本身也不生效，不影响后续迁移
            logger.debug("删除 CHECK 约束失败，忽略：%s.%s", table, name, exc_info=True)


def _migrate_phone_columns(conn: Connection) -> None:
    """给存量业务表补 phone 字段，并把已有数据统一归到默认手机号。"""
    for table in _PHONE_TABLES:
        if not _column_exists(conn, table, "phone"):
            conn.execute(
                f"ALTER TABLE `{table}` ADD COLUMN phone VARCHAR(20) NOT NULL DEFAULT ''"
            )
            logger.info("数据隔离迁移：%s 已增加 phone 字段", table)
        conn.execute(
            f"UPDATE `{table}` SET phone = %s WHERE phone IS NULL OR phone = ''",
            (DEFAULT_OWNER_PHONE,),
        )


def _migrate_cover_columns(conn: Connection) -> None:
    """给存量 courses 表补封面 URL 与对象 key 字段。"""
    for column in ("cover_url", "cover_key"):
        if not _column_exists(conn, "courses", column):
            conn.execute(
                f"ALTER TABLE `courses` ADD COLUMN `{column}` VARCHAR(512) NOT NULL DEFAULT ''"
            )
            logger.info("课件表已增加封面字段：%s", column)


def _migrate_embedding_config(conn: Connection) -> None:
    """把全局唯一向量配置改为按手机号唯一，并保留存量配置给默认用户。"""
    _drop_check_constraints(conn, "embedding_config")

    if "auto_increment" not in _column_extra(conn, "embedding_config", "id"):
        conn.execute(
            "ALTER TABLE embedding_config MODIFY COLUMN id INT NOT NULL AUTO_INCREMENT"
        )
        logger.info("数据隔离迁移：embedding_config.id 已改为自增")

    _ensure_index(
        conn,
        "embedding_config",
        "uniq_embedding_phone",
        ("phone",),
        unique=True,
    )


def _migrate_primary_keys(conn: Connection) -> None:
    """主键加入 phone；并修正依赖课程唯一性的历史索引。"""
    _ensure_primary(conn, "courses", ("phone", "id"))
    _ensure_primary(conn, "course_remarks", ("phone", "id"))
    _ensure_primary(conn, "folders", ("phone", "id"))
    _ensure_primary(conn, "folder_courses", ("phone", "folder_id", "course_id"))
    _ensure_primary(conn, "llm_configs", ("phone", "id"))
    _ensure_primary(conn, "llm_models", ("phone", "config_id", "id"))


def _migrate_indexes(conn: Connection) -> None:
    """补齐按手机号查询 / 排序需要的索引。"""
    _ensure_index(conn, "courses", "idx_courses_phone_created", ("phone", "created_at"))
    _ensure_index(
        conn,
        "generation_tasks",
        "idx_generation_tasks_phone_created",
        ("phone", "created_at"),
    )
    _ensure_index(
        conn,
        "generation_tasks",
        "idx_generation_tasks_phone_status",
        ("phone", "status"),
    )
    _ensure_index(conn, "folders", "idx_folders_phone_created", ("phone", "created_at"))
    _ensure_index(
        conn,
        "folder_courses",
        "idx_folder_courses_course",
        ("phone", "course_id"),
        unique=True,
    )
    _ensure_index(
        conn,
        "folder_courses",
        "idx_folder_courses_phone_folder",
        ("phone", "folder_id", "sort_order"),
    )
    _ensure_index(
        conn,
        "llm_configs",
        "idx_llm_configs_phone_created",
        ("phone", "created_at"),
    )
    _ensure_index(
        conn,
        "llm_models",
        "idx_llm_models_phone_config",
        ("phone", "config_id", "sort_order"),
    )


def _migrate_schema(conn: Connection) -> None:
    """把旧版本全局表迁移为按手机号隔离；每一步失败只记日志，便于逐项排查。"""
    steps = (
        ("phone 字段与存量归属", _migrate_phone_columns),
        ("封面字段", _migrate_cover_columns),
        ("向量化配置", _migrate_embedding_config),
        ("主键", _migrate_primary_keys),
        ("索引", _migrate_indexes),
    )
    for label, step in steps:
        try:
            step(conn)
        except Exception:
            logger.error("数据隔离迁移失败（%s），请手工检查数据库", label, exc_info=True)


def init_db() -> bool:
    """创建业务表并执行可重复运行的数据隔离迁移；失败只记错误日志，不携带密码。"""
    settings = get_settings()
    try:
        with open_connection() as conn:
            for statement in _SCHEMA_STATEMENTS:
                conn.execute(statement)
            _migrate_schema(conn)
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
