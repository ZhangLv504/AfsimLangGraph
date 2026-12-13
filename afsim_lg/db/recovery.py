"""基于 SQLAlchemy 的任务恢复仓储实现（支持乐观锁校验与幂等补录）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import func, update
from sqlalchemy.exc import SQLAlchemyError

from afsim_lg.db.engine import configured_url, session_scope
from afsim_lg.db.models import Scenario, ScenarioTask, utcnow
from afsim_lg.db.repository import (
    get_scenario,
    get_task,
    list_tasks,
    payload_from_run,
    upsert_scenario,
)
from afsim_lg.ports.recovery import (
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryConflict,
    RecoveryNotFound,
    RecoveryUnavailable,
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
    )


def _to_linked_summary(row: Scenario) -> LinkedScenarioSummary:
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else None
    if manifest is not None and "deliverable" in manifest:
        deliverable: bool | None = bool(manifest.get("deliverable"))
    else:
        deliverable = bool(
            row.mission_ok and row.status in {"passed", "degraded", "approximated"}
        )
    return LinkedScenarioSummary(
        scenario_id=int(row.id),
        run_id=row.run_id,
        status=row.status,
        deliverable=deliverable,
        run_dir=row.run_dir,
    )


class SqlTaskRecoveryStore:
    """实现 `TaskRecoveryStore` 端口的 SQL 仓储。"""

    def __init__(self, db_url: str) -> None:
        self._db_url = configured_url(db_url)

    def _require_url(self) -> str:
        if not self._db_url:
            raise RecoveryUnavailable("未配置数据库，无法查询历史任务或执行恢复")
        return self._db_url

    def get_task(self, task_id: str) -> PersistedTaskRecord | None:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                row = get_task(session, task_id)
                return _to_persisted_record(row) if row is not None else None
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"数据库查询任务失败：{type(exc).__name__}") from exc

    def list_tasks(self, limit: int = 50) -> list[PersistedTaskRecord]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                return [_to_persisted_record(row) for row in list_tasks(session, limit=limit)]
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"数据库读取任务列表失败：{type(exc).__name__}") from exc

    def find_scenario_by_run_id(self, run_id: str) -> LinkedScenarioSummary | None:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                row = get_scenario(session, run_id=run_id)
                return _to_linked_summary(row) if row is not None else None
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"数据库查询方案失败：{type(exc).__name__}") from exc

    def find_scenario_by_id(self, scenario_id: int) -> LinkedScenarioSummary | None:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                row = get_scenario(session, scenario_id)
                return _to_linked_summary(row) if row is not None else None
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"数据库查询方案失败：{type(exc).__name__}") from exc

    def import_run_and_update_task(
        self,
        task_id: str,
        expected_version: int,
        run_dir: Path,
        *,
        mode: str | None,
        output_format: str | None,
        result_status: str | None,
        deliverable: bool | None,
        result_summary: dict[str, Any],
        message: str,
    ) -> tuple[PersistedTaskRecord, LinkedScenarioSummary]:
        url = self._require_url()
        try:
            payload = payload_from_run(
                run_dir, mode=mode, output_format=output_format
            )
        except ValueError as exc:
            raise RecoveryConflict(f"报告校验失败，无法补录入库：{exc}") from exc
        if payload is None:
            raise RecoveryConflict("运行目录缺少有效 manifest.json，无法补录入库")

        try:
            with session_scope(url) as session:
                scenario = upsert_scenario(session, payload, touch_updated_at=False)
                linked = _to_linked_summary(scenario)
                now = utcnow()
                stmt = (
                    update(ScenarioTask)
                    .where(
                        ScenarioTask.task_id == task_id,
                        ScenarioTask.state_version == expected_version,
                    )
                    .values(
                        scenario_id=linked.scenario_id,
                        stage="done",
                        progress=100,
                        message=message[:512],
                        error_message=None,
                        result_status=result_status[:32] if result_status else None,
                        deliverable=deliverable,
                        save_status="saved",
                        result_summary_json=result_summary,
                        recovery_status="backfilled",
                        finished_at=func.coalesce(ScenarioTask.finished_at, now),
                        updated_at=now,
                        state_version=expected_version + 1,
                    )
                )
                result = session.execute(stmt)
                if result.rowcount != 1:
                    existing = get_task(session, task_id)
                    if existing is None:
                        raise RecoveryNotFound(f"任务不存在：{task_id}")
                    raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                updated = get_task(session, task_id)
                assert updated is not None
                return _to_persisted_record(updated), linked
        except (RecoveryConflict, RecoveryNotFound):
            raise
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"数据库补录入库失败：{type(exc).__name__}") from exc

    def update_task_projection(
        self,
        task_id: str,
        expected_version: int,
        *,
        stage: str,
        progress: int,
        message: str,
        error_message: str | None,
        scenario_id: int | None,
        result_status: str | None,
        deliverable: bool | None,
        save_status: str | None,
        result_summary: dict[str, Any] | None,
        recovery_status: str,
        mark_finished: bool,
    ) -> PersistedTaskRecord:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                now = utcnow()
                values: dict[str, Any] = {
                    "stage": stage,
                    "progress": max(0, min(100, int(progress))),
                    "message": message[:512],
                    "error_message": error_message[:4000] if error_message is not None else None,
                    "scenario_id": scenario_id,
                    "result_status": result_status[:32] if result_status else None,
                    "deliverable": deliverable,
                    "save_status": save_status[:32] if save_status else None,
                    "result_summary_json": result_summary,
                    "recovery_status": recovery_status[:32],
                    "updated_at": now,
                    "state_version": expected_version + 1,
                }
                if mark_finished:
                    values["finished_at"] = func.coalesce(ScenarioTask.finished_at, now)
                stmt = (
                    update(ScenarioTask)
                    .where(
                        ScenarioTask.task_id == task_id,
                        ScenarioTask.state_version == expected_version,
                    )
                    .values(**values)
                )
                result = session.execute(stmt)
                if result.rowcount != 1:
                    existing = get_task(session, task_id)
                    if existing is None:
                        raise RecoveryNotFound(f"任务不存在：{task_id}")
                    raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                updated = get_task(session, task_id)
                assert updated is not None
                return _to_persisted_record(updated)
        except (RecoveryConflict, RecoveryNotFound):
            raise
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"更新任务投影失败：{type(exc).__name__}") from exc


__all__ = ["SqlTaskRecoveryStore"]
