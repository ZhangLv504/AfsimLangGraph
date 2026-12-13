"""B/S 工作台的 MySQL 持久层 ORM 模型（SQLAlchemy 2.0）。

运行索引的五张表见《BS架构与Cesium三维可视化规划》第 5 节，文档表见长期手册 §7。
方案主表持有 `laydown_json` / `manifest_json` 两份轻量快照，明细表按平台、
检查项与关键事件拆开，便于按阵营、域、状态与时间检索。

**类型与方言**
- 运行索引的主键与相关外键在 MySQL 上建 `BIGINT UNSIGNED`，在 SQLite（单测替身）上降级为
  `INTEGER`，否则 SQLite 不会把 `BIGINT PRIMARY KEY` 当成 rowid 自增。
- 文档和修订使用 UUID，独立于已有运行编号。
- 时间戳统一存**朴素 UTC**：MySQL 用 `DATETIME(3)`，SQLite 用 `DATETIME`；
  由 ORM 侧写入，避免 `CURRENT_TIMESTAMP(3)` 在两种方言上语法不一致。
- `JSON` 在 MySQL 8 为原生 JSON 列，SQLite 走 JSON1，结构一致。
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# MySQL: BIGINT UNSIGNED；SQLite: INTEGER（rowid 自增要求）
ID_TYPE = mysql.BIGINT(unsigned=True).with_variant(Integer, "sqlite")
# MySQL: DATETIME(3)；SQLite: DATETIME
TS_TYPE = DateTime().with_variant(mysql.DATETIME(fsp=3), "mysql")

MYSQL_TABLE_ARGS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


def utcnow() -> datetime:
    """朴素 UTC 时间戳；数据库里不带时区，读出来按 UTC 解释。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    """所有 ORM 模型的公共基类。"""

    metadata = MetaData(
        naming_convention={
            "ix": "idx_%(column_0_N_label)s",
            "uq": "uk_%(column_0_N_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Project(Base):
    """M3.1 只使用本地默认项目，第一次创建文档时才写入。"""

    __tablename__ = "projects"
    __table_args__ = MYSQL_TABLE_ARGS
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(TS_TYPE, default=utcnow)


class Document(Base):
    """仅头指针和锁版本可变。首个修订写入前，事务内短暂允许空指针。"""

    __tablename__ = "documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["id", "head_revision_id"],
            ["document_revisions.document_id", "document_revisions.id"],
            name="fk_documents_head", use_alter=True,
        ),
        MYSQL_TABLE_ARGS,
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    head_revision_id: Mapped[UUID | None] = mapped_column(Uuid)
    lock_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS_TYPE, default=utcnow)


class DocumentRevision(Base):
    """不可变全文快照。父版本和恢复来源均必须属于本文档。"""

    __tablename__ = "document_revisions"
    __table_args__ = (
        UniqueConstraint("document_id", "id"),
        UniqueConstraint("document_id", "revision_no"),
        UniqueConstraint("operation_id"),
        ForeignKeyConstraint(
            ["document_id", "parent_revision_id"],
            ["document_revisions.document_id", "document_revisions.id"],
            name="fk_revisions_parent",
        ),
        ForeignKeyConstraint(
            ["document_id", "restored_from_id"],
            ["document_revisions.document_id", "document_revisions.id"],
            name="fk_revisions_restore",
        ),
        MYSQL_TABLE_ARGS,
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id"))
    revision_no: Mapped[int] = mapped_column(Integer)
    parent_revision_id: Mapped[UUID | None] = mapped_column(Uuid)
    restored_from_id: Mapped[UUID | None] = mapped_column(Uuid)
    operation_id: Mapped[UUID] = mapped_column(Uuid)
    request_hash: Mapped[str] = mapped_column(String(64))
    schema_version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(TS_TYPE, default=utcnow)


@event.listens_for(DocumentRevision, "before_update")
@event.listens_for(DocumentRevision, "before_delete")
def _reject_revision_change(_mapper, _connection, _target) -> None:
    raise ValueError("文档修订不可原地修改或删除")


class RevisionRun(Base):
    """显式关联的运行。删除运行索引后仍保留运行号和关联时的交付结论。"""

    __tablename__ = "revision_runs"
    __table_args__ = (
        UniqueConstraint("scenario_id"),
        Index("idx_revision_runs_revision", "revision_id", "created_at"),
        MYSQL_TABLE_ARGS,
    )
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scenario_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("scenarios.id", ondelete="SET NULL")
    )
    revision_id: Mapped[UUID] = mapped_column(ForeignKey("document_revisions.id"))
    status: Mapped[str] = mapped_column(String(32))
    deliverable: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(TS_TYPE, default=utcnow)


class Scenario(Base):
    """想定方案主表：一次运行的检索入口与轻量快照。"""

    __tablename__ = "scenarios"
    __table_args__ = (
        UniqueConstraint("run_id", name="uk_run_id"),
        Index("idx_status_created", "status", "created_at"),
        Index("idx_favorite", "is_favorite", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    # 运行目录唯一标识，如 laydown-20261206-160000
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # 方案标题，默认取需求摘要
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    requirement_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # single/blueprint（兼容历史 auto/laydown/asset）
    chain: Mapped[str] = mapped_column(String(32), nullable=False, default="single")
    # laydown/tactic（兼容历史 standard/pure/legacy）
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="laydown")
    # running/passed/degraded/unsupported/failed（兼容历史 approximated）
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    duration_sec: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mission_ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    platform_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_dir: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    laydown_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    manifest_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_favorite: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 逗号分隔标签
    tags: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(TS_TYPE, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        TS_TYPE, nullable=False, default=utcnow, onupdate=utcnow
    )

    platforms: Mapped[list["ScenarioPlatform"]] = relationship(
        back_populates="scenario", cascade="all, delete-orphan", passive_deletes=True
    )
    checks: Mapped[list["ScenarioCheck"]] = relationship(
        back_populates="scenario", cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list["ScenarioEvent"]] = relationship(
        back_populates="scenario", cascade="all, delete-orphan", passive_deletes=True
    )


class ScenarioPlatform(Base):
    """平台实体明细：一行是一个声明平台（`count` 为实例数），坐标已按参照解算。"""

    __tablename__ = "scenario_platforms"
    __table_args__ = (
        Index("idx_side_domain", "scenario_id", "side", "domain"),
        Index("idx_role", "role"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    scenario_id: Mapped[int] = mapped_column(
        ID_TYPE,
        ForeignKey("scenarios.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    domain: Mapped[str] = mapped_column(String(24), nullable=False)
    role: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    asset_key: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    icon_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    lat: Mapped[float | None] = mapped_column(Double, nullable=True)
    lon: Mapped[float | None] = mapped_column(Double, nullable=True)
    alt_m: Mapped[float | None] = mapped_column(Double, nullable=True)
    heading_deg: Mapped[float | None] = mapped_column(Double, nullable=True)
    equipment_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 航路点与波次/间距字段：{"waypoints": [...], "wave_start_sec": ..., ...}
    route_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    orbit_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    scenario: Mapped[Scenario] = relationship(back_populates="platforms")


class ScenarioCheck(Base):
    """验收检查项：与 manifest 的 `checks` 一一对应。"""

    __tablename__ = "scenario_checks"
    __table_args__ = (
        Index("idx_check_ok", "scenario_id", "ok"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    scenario_id: Mapped[int] = mapped_column(
        ID_TYPE,
        ForeignKey("scenarios.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # error/warning/info
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="error")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    scenario: Mapped[Scenario] = relationship(back_populates="checks")


class ScenarioEvent(Base):
    """仿真关键事件：供 Cesium 时间轴与态势回放。"""

    __tablename__ = "scenario_events"
    __table_args__ = (
        Index("idx_sim_time", "scenario_id", "sim_time_sec"),
        Index("idx_event_type", "scenario_id", "event_type"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    scenario_id: Mapped[int] = mapped_column(
        ID_TYPE,
        ForeignKey("scenarios.id", ondelete="CASCADE"),
        nullable=False,
    )
    sim_time_sec: Mapped[float] = mapped_column(Double, nullable=False)
    # DETECTION/FIRE/HIT/KILL/JAMMING/MESSAGE/BM_ASSIGNMENT
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    target: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    side: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    lat: Mapped[float | None] = mapped_column(Double, nullable=True)
    lon: Mapped[float | None] = mapped_column(Double, nullable=True)
    alt_m: Mapped[float | None] = mapped_column(Double, nullable=True)
    payload_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    scenario: Mapped[Scenario] = relationship(back_populates="events")


class ScenarioTask(Base):
    """异步生成/仿真任务：与内存任务表同构，服务重启后仍可查历史。"""

    __tablename__ = "scenario_tasks"
    __table_args__ = (
        UniqueConstraint("task_id", name="uk_task_id"),
        Index("idx_task_stage", "stage", "created_at"),
        Index("idx_task_run_id", "run_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parent_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scenario_id: Mapped[int | None] = mapped_column(
        ID_TYPE,
        ForeignKey("scenarios.id", ondelete="SET NULL"),
        nullable=True,
    )
    # queued/parsing/normalizing/rendering/simulating/evaluating/done/error
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    message: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(TS_TYPE, nullable=True)
    request_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    deliverable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    save_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_summary_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    recovery_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rerun_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rerun_claimer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    started_at: Mapped[datetime | None] = mapped_column(TS_TYPE, nullable=True)
    exec_finished_at: Mapped[datetime | None] = mapped_column(TS_TYPE, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(TS_TYPE, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TS_TYPE, nullable=False, default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(
        TS_TYPE, nullable=True, default=utcnow, onupdate=utcnow
    )
