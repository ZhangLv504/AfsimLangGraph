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

_KNOWN_RESULT_STATUSES: frozenset[str] = frozenset(
    {"passed", "degraded", "approximated", "failed", "unsupported"}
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
        manifest_json = (
            payload.get("manifest_json")
            if isinstance(payload.get("manifest_json"), dict)
            else {}
        )
        manifest_status = manifest_json.get("status")
        payload_status = str(payload.get("status") or "")
        if (
            payload_status not in _KNOWN_RESULT_STATUSES
            or not isinstance(manifest_status, str)
            or manifest_status.strip() != payload_status
        ):
            raise RecoveryConflict(
                f"报告状态（{manifest_status!r}）不完整或不受支持，禁止补录入库"
            )
        if not result_status or payload_status != result_status:
            raise RecoveryConflict(
                f"报告状态（{payload_status!r}）与诊断结论（{result_status!r}）不一致，禁止补录"
            )

        try:
            with session_scope(url) as session:
                current = get_task(session, task_id)
                if current is None:
                    raise RecoveryNotFound(f"任务不存在：{task_id}")
                if int(current.state_version or 1) != expected_version:
                    raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                # 事务内复核：任务已记录的交付结论不得被磁盘报告覆盖
                if current.stage == "error":
                    raise RecoveryConflict("任务终态已记录为 error，禁止补录改写交付结论")
                if current.result_status is not None and current.result_status != result_status:
                    raise RecoveryConflict("任务已记录的结果状态与报告不一致，禁止补录改写交付结论")
                if current.deliverable is not None and current.deliverable != deliverable:
                    raise RecoveryConflict("任务已记录的可交付结论与报告不一致，禁止补录改写交付结论")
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
                if stage == "done":
                    current = get_task(session, task_id)
                    if current is None:
                        raise RecoveryNotFound(f"任务不存在：{task_id}")
                    if int(current.state_version or 1) != expected_version:
                        raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                    if current.stage == "error":
                        raise RecoveryConflict(
                            "任务终态已记录为 error，禁止修复投影改写交付结论"
                        )
                    if (
                        current.result_status is not None
                        and current.result_status != result_status
                    ):
                        raise RecoveryConflict(
                            "任务已记录的结果状态与投影不一致，禁止改写交付结论"
                        )
                    if (
                        current.deliverable is not None
                        and current.deliverable != deliverable
                    ):
                        raise RecoveryConflict(
                            "任务已记录的可交付结论与投影不一致，禁止改写交付结论"
                        )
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

    def claim_rerun(
        self, task_id: str, expected_version: int, child_task_id: str
    ) -> PersistedTaskRecord:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                stmt = (
                    update(ScenarioTask)
                    .where(
                        ScenarioTask.task_id == task_id,
                        ScenarioTask.state_version == expected_version,
                        ScenarioTask.rerun_task_id.is_(None),
                    )
                    .values(
                        rerun_task_id=child_task_id[:64],
                        updated_at=utcnow(),
                        state_version=expected_version + 1,
                    )
                )
                result = session.execute(stmt)
                if result.rowcount != 1:
                    existing = get_task(session, task_id)
                    if existing is None:
                        raise RecoveryNotFound(f"任务不存在：{task_id}")
                    if existing.rerun_task_id:
                        return _to_persisted_record(existing)
                    raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                updated = get_task(session, task_id)
                assert updated is not None
                return _to_persisted_record(updated)
        except (RecoveryConflict, RecoveryNotFound):
            raise
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"登记重跑失败：{type(exc).__name__}") from exc

    def release_rerun(self, task_id: str, child_task_id: str) -> None:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                session.execute(
                    update(ScenarioTask)
                    .where(
                        ScenarioTask.task_id == task_id,
                        ScenarioTask.rerun_task_id == child_task_id,
                    )
                    .values(
                        rerun_task_id=None,
                        updated_at=utcnow(),
                        state_version=ScenarioTask.state_version + 1,
                    )
                )
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"撤销重跑登记失败：{type(exc).__name__}") from exc


__all__ = ["SqlTaskRecoveryStore"]
