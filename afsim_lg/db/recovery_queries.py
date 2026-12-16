"""任务恢复仓储的兼容查询与行投影（S5-5 从 db/recovery.py 拆出，纯内部结构重构）。

职责边界：
- `_to_persisted_record`：ORM 行到持久化任务快照的投影；
- `_row_mapping_to_persisted_record`：旧表缺列兼容查询的行映射投影；
- `_query_tasks_compat`：旧库尚未补列时的只读兼容查询（仅选实际存在的列，不改写表结构）；
- `to_linked_summary`：方案行到最小只读摘要的投影。

不包含事务写入、乐观锁或审计落库；对外兼容导出由 `afsim_lg.db.recovery` 负责。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Callable

from sqlalchemy import inspect, select

from afsim_lg.db.engine import get_engine, session_scope
from afsim_lg.db.models import Scenario, ScenarioTask, utcnow
from afsim_lg.ports.recovery import (
    DELIVERABLE_STATUSES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
)


def _to_persisted_record(row: ScenarioTask) -> PersistedTaskRecord:
    req = row.request_json if isinstance(row.request_json, dict) else None
    summary = (
        row.result_summary_json if isinstance(row.result_summary_json, dict) else None
    )
    return PersistedTaskRecord(
        task_id=row.task_id,
        run_id=row.run_id,
        parent_task_id=row.parent_task_id,
        scenario_id=int(row.scenario_id) if row.scenario_id is not None else None,
        stage=row.stage,
        progress=int(row.progress),
        message=row.message or "",
        error_message=row.error_message,
        worker_id=row.worker_id,
        last_heartbeat_at=row.last_heartbeat_at,
        request_payload=dict(req) if req is not None else None,
        result_status=row.result_status,
        deliverable=row.deliverable,
        save_status=row.save_status,
        result_summary=dict(summary) if summary is not None else None,
        recovery_status=row.recovery_status,
        state_version=int(row.state_version or 1),
        started_at=row.started_at,
        finished_at=row.finished_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        rerun_task_id=row.rerun_task_id,
        rerun_claimer_id=row.rerun_claimer_id,
        exec_finished_at=row.exec_finished_at,
    )


def _row_mapping_to_persisted_record(
    mapping: Any,
    *,
    utcnow_fn: Callable[[], Any] | None = None,
) -> PersistedTaskRecord:
    now_fn = utcnow_fn if utcnow_fn is not None else utcnow
    req = mapping.get("request_json")
    summary = mapping.get("result_summary_json")
    raw_sid = mapping.get("scenario_id")
    raw_prog = mapping.get("progress")
    raw_ver = mapping.get("state_version")
    return PersistedTaskRecord(
        task_id=str(mapping.get("task_id") or ""),
        run_id=mapping.get("run_id"),
        parent_task_id=mapping.get("parent_task_id"),
        scenario_id=int(raw_sid) if raw_sid is not None else None,
        stage=str(mapping.get("stage") or "unknown"),
        progress=int(raw_prog) if raw_prog is not None else 0,
        message=str(mapping.get("message") or ""),
        error_message=mapping.get("error_message"),
        worker_id=mapping.get("worker_id"),
        last_heartbeat_at=mapping.get("last_heartbeat_at"),
        request_payload=dict(req) if isinstance(req, dict) else None,
        result_status=mapping.get("result_status"),
        deliverable=mapping.get("deliverable"),
        save_status=mapping.get("save_status"),
        result_summary=dict(summary) if isinstance(summary, dict) else None,
        recovery_status=mapping.get("recovery_status"),
        state_version=int(raw_ver) if raw_ver is not None else 1,
        started_at=mapping.get("started_at"),
        finished_at=mapping.get("finished_at"),
        created_at=mapping.get("created_at") or now_fn(),
        updated_at=mapping.get("updated_at"),
        rerun_task_id=mapping.get("rerun_task_id"),
        rerun_claimer_id=mapping.get("rerun_claimer_id"),
        exec_finished_at=mapping.get("exec_finished_at"),
    )


def _query_tasks_compat(
    url: str,
    *,
    task_id: str | None = None,
    run_id: str | None = None,
    run_ids: Sequence[str] | None = None,
    scenario_id: int | None = None,
    scenario_ids: Sequence[int] | None = None,
    limit: int | None = None,
    get_engine_fn: Callable[[str], Any] | None = None,
    session_scope_fn: Callable[..., Any] | None = None,
    inspect_fn: Callable[[Any], Any] | None = None,
    row_mapper_fn: Callable[[Any], PersistedTaskRecord] | None = None,
) -> list[PersistedTaskRecord] | None:
    """旧库尚未补列时的只读兼容查询：仅选实际存在的列，不改写数据库结构。"""
    engine_fn = get_engine_fn if get_engine_fn is not None else get_engine
    scope = session_scope_fn if session_scope_fn is not None else session_scope
    inspector_fn = inspect_fn if inspect_fn is not None else inspect
    mapper = (
        row_mapper_fn
        if row_mapper_fn is not None
        else _row_mapping_to_persisted_record
    )
    engine = engine_fn(url)
    if engine is None:
        return None
    try:
        inspector = inspector_fn(engine)
        if not inspector.has_table("scenario_tasks"):
            return None
        existing_cols = {
            col["name"] for col in inspector.get_columns("scenario_tasks")
        }
        table = ScenarioTask.__table__
        model_cols = {col.name for col in table.columns}
        if model_cols <= existing_cols:
            return None
        select_cols = [col for col in table.columns if col.name in existing_cols]
        if not select_cols or "task_id" not in existing_cols:
            return None

        order_cols = []
        if "created_at" in existing_cols:
            order_cols.append(table.c.created_at.desc())
        if "id" in existing_cols:
            order_cols.append(table.c.id.desc())

        with scope(url) as session:
            if task_id is not None:
                stmt = select(*select_cols).where(table.c.task_id == task_id)
                if order_cols:
                    stmt = stmt.order_by(*order_cols)
                rows = session.execute(stmt).mappings().all()
                return [mapper(m) for m in rows]

            if run_id is not None:
                if not run_id or "run_id" not in existing_cols:
                    return []
                stmt = select(*select_cols).where(table.c.run_id == run_id)
                if order_cols:
                    stmt = stmt.order_by(*order_cols)
                rows = session.execute(stmt).mappings().all()
                return [mapper(m) for m in rows]

            if scenario_id is not None:
                if "scenario_id" not in existing_cols:
                    return []
                stmt = select(*select_cols).where(table.c.scenario_id == scenario_id)
                if order_cols:
                    stmt = stmt.order_by(*order_cols)
                rows = session.execute(stmt).mappings().all()
                return [mapper(m) for m in rows]

            if run_ids is not None:
                if "run_id" not in existing_cols:
                    return []
                unique_ids = list(
                    dict.fromkeys(
                        rid for rid in run_ids if isinstance(rid, str) and rid
                    )
                )
                if not unique_ids:
                    return []
                all_rows = []
                for idx in range(0, len(unique_ids), 500):
                    chunk = unique_ids[idx : idx + 500]
                    stmt = select(*select_cols).where(table.c.run_id.in_(chunk))
                    if order_cols:
                        stmt = stmt.order_by(*order_cols)
                    all_rows.extend(session.execute(stmt).mappings().all())
                return [mapper(m) for m in all_rows]

            if scenario_ids is not None:
                if "scenario_id" not in existing_cols:
                    return []
                unique_sids = list(
                    dict.fromkeys(
                        int(sid)
                        for sid in scenario_ids
                        if not isinstance(sid, bool) and isinstance(sid, int)
                    )
                )
                if not unique_sids:
                    return []
                all_rows = []
                for idx in range(0, len(unique_sids), 500):
                    chunk = unique_sids[idx : idx + 500]
                    stmt = select(*select_cols).where(table.c.scenario_id.in_(chunk))
                    if order_cols:
                        stmt = stmt.order_by(*order_cols)
                    all_rows.extend(session.execute(stmt).mappings().all())
                return [mapper(m) for m in all_rows]

            capped = max(1, min(1000, int(limit or 50)))
            stmt = select(*select_cols)
            if order_cols:
                stmt = stmt.order_by(*order_cols)
            stmt = stmt.limit(capped)
            rows = session.execute(stmt).mappings().all()
            return [mapper(m) for m in rows]
    except Exception:  # noqa: BLE001 - 兼容探测失败交由调用方按断库处理
        return None


def to_linked_summary(
    row: Scenario,
    *,
    deliverable_statuses: Any | None = None,
) -> LinkedScenarioSummary:
    statuses = (
        deliverable_statuses
        if deliverable_statuses is not None
        else DELIVERABLE_STATUSES
    )
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else None
    if manifest is not None and "deliverable" in manifest:
        raw_deliv = manifest["deliverable"]
        deliverable: bool | None = raw_deliv if isinstance(raw_deliv, bool) else None
    else:
        deliverable = bool(
            row.mission_ok is True and row.status in statuses
        )
    return LinkedScenarioSummary(
        scenario_id=int(row.id),
        run_id=row.run_id,
        status=row.status,
        deliverable=deliverable,
        run_dir=row.run_dir,
    )


__all__ = [
    "_query_tasks_compat",
    "_row_mapping_to_persisted_record",
    "_to_persisted_record",
    "to_linked_summary",
]
