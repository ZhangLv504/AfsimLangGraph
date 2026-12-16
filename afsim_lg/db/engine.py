"""数据库引擎与连接管理：URL 解析、建库建表与会话上下文。

对外只暴露三件事：
- `configured_url()`：从配置层取 DSN，未配置时返回空串；
- `init_schema()`：MySQL 上先 `CREATE DATABASE`，再补齐缺少的表（幂等）；
- `session_scope()`：一次事务的会话上下文，异常自动回滚。

未配置数据库时所有函数都退化成「返回 None / 空串」，绝不抛异常——CLI、GUI
与离线单测不装数据库也能照常跑。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from afsim_lg.config import db_url, get_settings
from afsim_lg.db.models import Base, ScenarioTask

_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}
_FACTORIES: dict[str, sessionmaker] = {}
# 启动初始化失败的最近一次自愈重试时刻（monotonic）：数据库宕机期间每个请求
# 都重跑 init_schema 会放大连接风暴，5 秒内最多重试一次。
_LAST_INIT_FAIL: dict[str, float] = {}
INIT_RETRY_INTERVAL_SEC = 5.0


def configured_url(url: str | None = None) -> str:
    """当前生效的 DSN；空串表示未配置数据库。

    语义刻意区分「未指定」与「显式关闭」：`None` 才回落到配置层，显式传入
    的字符串（包括空串）原样生效。否则应用启动时判定为「无数据库」，路由层
    再按同一句柄解析时又会从配置读到 MySQL，两处口径不一致。
    """
    if url is not None:
        return url.strip()
    return db_url().strip()


def _engine_options(target: str) -> dict:
    """按方言给连接参数：SQLite 内存库必须共享单连接，MySQL 要探活。"""
    parsed = make_url(target)
    if parsed.get_backend_name() == "sqlite":
        options: dict = {"future": True}
        if not parsed.database or parsed.database == ":memory:":
            options["poolclass"] = StaticPool
            options["connect_args"] = {"check_same_thread": False}
        return options
    return {"future": True, "pool_pre_ping": True, "pool_recycle": 3600}


def _enable_sqlite_foreign_keys(engine: Engine) -> None:
    """SQLite 默认关闭外键约束；级联删除必须在每条连接上显式打开。"""

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_connection, _record):  # pragma: no cover - 驱动回调
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def get_engine(url: str | None = None) -> Engine | None:
    """按 URL 复用引擎；未配置返回 None。

    锁只保护字典读写：`create_engine` 本身不建连接，不会在锁内阻塞。
    """
    target = configured_url(url)
    if not target:
        return None
    with _LOCK:
        engine = _ENGINES.get(target)
        if engine is None:
            engine = create_engine(target, **_engine_options(target))
            if make_url(target).get_backend_name() == "sqlite":
                _enable_sqlite_foreign_keys(engine)
            _ENGINES[target] = engine
        return engine


def get_session_factory(url: str | None = None) -> sessionmaker | None:
    """按 URL 复用会话工厂。"""
    target = configured_url(url)
    if not target:
        return None
    # 先取引擎（内部自己加锁），再在锁内登记工厂，避免同锁重入
    engine = get_engine(target)
    if engine is None:
        return None
    with _LOCK:
        factory = _FACTORIES.get(target)
        if factory is None:
            factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
            _FACTORIES[target] = factory
        return factory


@contextmanager
def session_scope(url: str | None = None) -> Iterator[Session]:
    """一次事务的会话上下文；异常回滚，正常提交。

    Raises:
        RuntimeError: 未配置数据库。
    """
    factory = get_session_factory(url)
    if factory is None:
        raise RuntimeError("未配置数据库：请设置 AFSIM_DB_URL 或 code/db-config.json")
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def ensure_database(url: str | None = None) -> bool:
    """确保目标数据库存在（只有 MySQL 需要，其它方言直接返回）。

    MySQL 的 `CREATE DATABASE` 不能带库名连接，这里先连到服务级 URL 再建库。
    库已存在时不产生任何变更。

    Returns:
        True 表示数据库可用；False 表示未配置。

    Raises:
        sqlalchemy.exc.SQLAlchemyError: 连接或建库失败。
    """
    target = configured_url(url)
    if not target:
        return False
    parsed = make_url(target)
    if parsed.get_backend_name() != "mysql":
        return True
    database = parsed.database
    if not database:
        return True
    server_engine = create_engine(
        parsed.set(database=None),
        future=True,
        pool_pre_ping=True,
        isolation_level="AUTOCOMMIT",
    )
    try:
        with server_engine.connect() as connection:
            connection.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{database}` "
                    "DEFAULT CHARACTER SET utf8mb4 "
                    "DEFAULT COLLATE utf8mb4_0900_ai_ci"
                )
            )
    finally:
        server_engine.dispose()
    return True


def _ensure_scenario_task_columns(engine: Engine) -> None:
    """对既有旧库的 `scenario_tasks` 做幂等增量补列与索引，不丢弃存量数据。"""
    inspector = inspect(engine)
    if not inspector.has_table("scenario_tasks"):
        return
    existing_cols = {col["name"] for col in inspector.get_columns("scenario_tasks")}
    table = ScenarioTask.__table__
    ordered_upgrades = (
        ("run_id", False),
        ("parent_task_id", False),
        ("worker_id", False),
        ("last_heartbeat_at", False),
        ("request_json", False),
        ("result_status", False),
        ("deliverable", False),
        ("save_status", False),
        ("result_summary_json", False),
        ("recovery_status", False),
        ("rerun_task_id", False),
        ("rerun_claimer_id", False),
        ("state_version", True),
        ("exec_finished_at", False),
        ("updated_at", False),
    )
    missing = [(name, not_null) for name, not_null in ordered_upgrades if name not in existing_cols]
    existing_idx = {idx["name"] for idx in inspector.get_indexes("scenario_tasks")}
    need_run_idx = "idx_task_run_id" not in existing_idx
    if not missing and not need_run_idx:
        return
    with engine.begin() as conn:
        for name, not_null in missing:
            col_type = table.c[name].type.compile(dialect=engine.dialect)
            constraint = "NOT NULL DEFAULT 1" if not_null else "NULL"
            conn.execute(
                text(f"ALTER TABLE scenario_tasks ADD COLUMN {name} {col_type} {constraint}")
            )
        if need_run_idx:
            conn.execute(text("CREATE INDEX idx_task_run_id ON scenario_tasks (run_id)"))


def init_schema(url: str | None = None, *, create_database: bool = True) -> bool:
    """建库并建表（幂等）。

    Args:
        url: 覆盖 DSN；None 用配置层。
        create_database: 是否先执行 `CREATE DATABASE`（只有 MySQL 有效）。

    Returns:
        True 表示建表完成；False 表示未配置数据库。
    """
    target = configured_url(url)
    if not target:
        return False
    if create_database:
        ensure_database(target)
    engine = get_engine(target)
    if engine is None:
        return False
    Base.metadata.create_all(engine)
    _ensure_scenario_task_columns(engine)
    return True


def recovering_schema_error(url: str | None, cached_error: str) -> str:
    """启动期初始化失败的自愈：缓存错误存在时限流重试 init_schema。

    服务启动时数据库未就绪（MySQL 尚未启动）会把失败写进 app.state.db_error；
    若接口层永久信任这份缓存，数据库恢复后方案检索仍永远 503。故每个请求
    入口都先经这里尝试恢复：成功返回空串（调用方清掉缓存），失败返回新错误。
    无缓存错误时直接返回空串，不重复初始化（startup 已保证建表完成）。
    """
    if not cached_error:
        return ""
    target = configured_url(url)
    if not target:
        return "未配置数据库：请设置 AFSIM_DB_URL 或创建 code/db-config.json"
    now = time.monotonic()
    with _LOCK:
        if now - _LAST_INIT_FAIL.get(target, 0.0) < INIT_RETRY_INTERVAL_SEC:
            return cached_error
        _LAST_INIT_FAIL[target] = now
    try:
        init_schema(target)
    except Exception as exc:  # noqa: BLE001 - 自愈失败仍转成错误文本供接口层 503
        return f"数据库初始化失败：{type(exc).__name__}: {exc}"
    with _LOCK:
        _LAST_INIT_FAIL.pop(target, None)
    return ""


def probe(url: str | None = None) -> tuple[bool, str]:
    """连通性探测：执行 `SELECT 1`。

    Returns:
        (是否可用, 说明)。不可用时说明里带原因，供 `/api/health` 原样返回。
    """
    target = configured_url(url)
    if not target:
        return False, "未配置数据库（AFSIM_DB_URL 或 code/db-config.json）"
    engine = get_engine(target)
    if engine is None:
        return False, "无法创建数据库引擎"
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - 健康检查要把任意驱动异常转成说明
        return False, f"{type(exc).__name__}: {exc}"
    return True, "connected"


def redact_dsn_text(text: str) -> str:
    """抹掉文本中可能出现的 DSN 凭据段（`://user:password@` → `://***@`）。

    复用应用层的纯标准库 `redact_url_credentials`，统一处理密码含 `@` 的场景。
    """
    from afsim_lg.application.env_check import redact_url_credentials

    return redact_url_credentials(text)


def diagnose_database(url: str | None = None, schema_error: str = "") -> dict:
    """S2-1 环境诊断用的数据库检查项（兼容未配置与不可用，永不抛异常）。

    Args:
        url: 已解析的 DSN；空串或 None 表示未配置（warn）。
        schema_error: 服务启动期建表失败缓存（有值时直接报 fail，附原因）。

    Returns:
        与 `application.env_check.EnvCheckItem` 对齐的字典；detail 已做凭据脱敏。
    """
    target = configured_url(url)
    if not target:
        return {
            "key": "database",
            "label": "数据库",
            "status": "warn",
            "summary": "未配置数据库（可选能力）",
            "detail": "方案历史、文档与三维回放依赖数据库；CLI 生成与本地诊断不受影响",
            "advice": (
                "需要工作台历史/文档时，设置 AFSIM_DB_URL 或创建 code/db-config.json"
                "（见运行程序方法步骤 §3.1）"
            ),
            "data": {"configured": False, "reachable": False},
        }
    if schema_error:
        return {
            "key": "database",
            "label": "数据库",
            "status": "fail",
            "summary": "数据库初始化失败（建库/建表未完成）",
            "detail": redact_dsn_text(schema_error),
            "advice": (
                "检查 MySQL 是否启动、账号密码与建库权限；服务无需重启，"
                "恢复后会自动重试初始化（约每 5 秒一次）"
            ),
            "data": {"configured": True, "reachable": False},
        }
    try:
        ok, detail = probe(target)
    except Exception as exc:  # noqa: BLE001 - 诊断入口不能因数据库驱动异常崩溃
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    safe_detail = redact_dsn_text(detail)
    if ok:
        return {
            "key": "database",
            "label": "数据库",
            "status": "ok",
            "summary": "已连接",
            "detail": safe_detail,
            "data": {"configured": True, "reachable": True},
        }
    return {
        "key": "database",
        "label": "数据库",
        "status": "fail",
        "summary": "数据库连接失败",
        "detail": safe_detail,
        "advice": (
            "确认 MySQL 服务已启动且账号密码/库名正确（AFSIM_DB_URL 或 code/db-config.json）；"
            "数据库是可选能力，未修复时仍可使用 CLI 生成与离线诊断，工作台历史/文档接口会返回 503"
        ),
        "data": {"configured": True, "reachable": False},
    }


def dispose_all() -> None:
    """释放所有引擎缓存（测试与进程退出用），限流时间戳一并清掉防残留干扰下轮重试。"""
    with _LOCK:
        for engine in _ENGINES.values():
            engine.dispose()
        _ENGINES.clear()
        _FACTORIES.clear()
        _LAST_INIT_FAIL.clear()
