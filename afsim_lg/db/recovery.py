"""基于 SQLAlchemy 的任务恢复仓储实现（支持乐观锁校验与幂等补录；S5-5 拆分后的兼容入口）。

职责边界：
- `SqlTaskRecoveryStore`：对外仓储实现（七类查询方法、补录/投影修复/重跑登记薄包装、
  失败补录审计薄包装）与 `to_linked_summary` 导出；
- 兼容包装：通过显式关键字参数把当前模块符号（`insert_scenario`、`session_scope`、
  `payload_from_run`、`configured_url`、`get_engine`、`get_task`、`get_scenario`、
  `append_save_attempt`、`read_save_attempts`、`merge_save_attempts`、
  `read_sidecar_execution_stage`、`manifest_schema_version`、`manifest_integrity_problems`、
  `utcnow` 等）透传给子模块，保持既有 monkeypatch 缝隙。

兼容查询与行投影见 `recovery_queries`，审计留痕见 `recovery_audit`，事务处理见
`recovery_tx`；既有调用方可继续从本模块导入全部既有符号。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from afsim_lg.contract import manifest_schema_version
from afsim_lg.db import recovery_audit as _recovery_audit
from afsim_lg.db import recovery_queries as _recovery_queries
from afsim_lg.db import recovery_tx as _recovery_tx
from afsim_lg.db.engine import configured_url, get_engine, session_scope
from afsim_lg.db.models import Scenario, utcnow
from afsim_lg.db.recovery_audit import (
    _merge_save_audit_summary,
    _nonneg_int,
)
from afsim_lg.db.recovery_queries import (
    _row_mapping_to_persisted_record as _row_mapping_impl,
    _to_persisted_record,
    to_linked_summary as _to_linked_summary_impl,
)
from afsim_lg.db.repository import (
    find_tasks_by_run_id,
    find_tasks_by_run_ids,
    find_tasks_by_scenario_id,
    find_tasks_by_scenario_ids,
    get_scenario,
    get_task,
    insert_scenario,
    list_scenarios_by_run_ids,
    list_tasks,
    payload_from_run,
)
from afsim_lg.ports.metrics import (
    append_save_attempt,
    merge_save_attempts,
    read_save_attempts,
    read_sidecar_execution_stage,
)
from afsim_lg.ports.recovery import (
    DELIVERABLE_STATUSES,
    KNOWN_RESULT_STATUSES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryUnavailable,
    manifest_integrity_problems,
)


def _row_mapping_to_persisted_record(mapping: Any) -> PersistedTaskRecord:
    return _row_mapping_impl(mapping, utcnow_fn=utcnow)


def _query_tasks_compat(
    url: str,
    *,
    task_id: str | None = None,
    run_id: str | None = None,
    run_ids: Sequence[str] | None = None,
    scenario_id: int | None = None,
    scenario_ids: Sequence[int] | None = None,
    limit: int | None = None,
) -> list[PersistedTaskRecord] | None:
    """旧库尚未补列时的只读兼容查询：仅选实际存在的列，不改写数据库结构。"""
    return _recovery_queries._query_tasks_compat(
        url,
        task_id=task_id,
        run_id=run_id,
        run_ids=run_ids,
        scenario_id=scenario_id,
        scenario_ids=scenario_ids,
        limit=limit,
        get_engine_fn=get_engine,
        session_scope_fn=session_scope,
        inspect_fn=inspect,
        row_mapper_fn=_row_mapping_to_persisted_record,
    )


def to_linked_summary(row: Scenario) -> LinkedScenarioSummary:
    return _to_linked_summary_impl(row, deliverable_statuses=DELIVERABLE_STATUSES)


_to_linked_summary = to_linked_summary


def _merge_save_audit_summary(
    current_save_status: str | None,
    current_summary: dict[str, Any] | None,
    new_summary: dict[str, Any] | None,
    *,
    new_save_status: str | None,
    count_retry: bool,
) -> dict[str, Any] | None:
    """在补录或投影修复时保留既有入库失败次数与重试次数，防止指标失真。"""
    return _recovery_audit._merge_save_audit_summary(
        current_save_status,
        current_summary,
        new_summary,
        new_save_status=new_save_status,
        count_retry=count_retry,
        nonneg_int_fn=_nonneg_int,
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
            compat = _query_tasks_compat(url, task_id=task_id)
            if compat is not None:
                return compat[0] if compat else None
            raise RecoveryUnavailable(f"数据库查询任务失败：{type(exc).__name__}") from exc

    def list_tasks(self, limit: int = 50) -> list[PersistedTaskRecord]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                return [_to_persisted_record(row) for row in list_tasks(session, limit=limit)]
        except (SQLAlchemyError, RuntimeError) as exc:
            compat = _query_tasks_compat(url, limit=limit)
            if compat is not None:
                return compat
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

    def find_tasks_by_run_id(self, run_id: str) -> list[PersistedTaskRecord]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                return [
                    _to_persisted_record(row)
                    for row in find_tasks_by_run_id(session, run_id)
                ]
        except (SQLAlchemyError, RuntimeError) as exc:
            compat = _query_tasks_compat(url, run_id=run_id)
            if compat is not None:
                return compat
            raise RecoveryUnavailable(f"数据库按运行号查询任务失败：{type(exc).__name__}") from exc

    def find_tasks_by_scenario_id(
        self, scenario_id: int
    ) -> list[PersistedTaskRecord]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                return [
                    _to_persisted_record(row)
                    for row in find_tasks_by_scenario_id(session, scenario_id)
                ]
        except (SQLAlchemyError, RuntimeError) as exc:
            compat = _query_tasks_compat(url, scenario_id=scenario_id)
            if compat is not None:
                return compat
            raise RecoveryUnavailable(f"数据库按方案号查询任务失败：{type(exc).__name__}") from exc

    def find_tasks_by_run_ids(
        self, run_ids: Sequence[str]
    ) -> list[PersistedTaskRecord]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                return [
                    _to_persisted_record(row)
                    for row in find_tasks_by_run_ids(session, run_ids)
                ]
        except (SQLAlchemyError, RuntimeError) as exc:
            compat = _query_tasks_compat(url, run_ids=run_ids)
            if compat is not None:
                return compat
            raise RecoveryUnavailable(f"数据库批量按运行号查询任务失败：{type(exc).__name__}") from exc

    def find_tasks_by_scenario_ids(
        self, scenario_ids: Sequence[int]
    ) -> list[PersistedTaskRecord]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                return [
                    _to_persisted_record(row)
                    for row in find_tasks_by_scenario_ids(session, scenario_ids)
                ]
        except (SQLAlchemyError, RuntimeError) as exc:
            compat = _query_tasks_compat(url, scenario_ids=scenario_ids)
            if compat is not None:
                return compat
            raise RecoveryUnavailable(f"数据库批量按方案号查询任务失败：{type(exc).__name__}") from exc

    def _record_failed_backfill_attempt(
        self,
        url: str,
        task_id: str,
        *,
        attempt_id: str,
        initial_failed: bool,
    ) -> None:
        """业务事务失败回滚后，用独立短事务补记本次补录失败审计，不改动业务状态字段。"""
        _recovery_audit.record_failed_backfill_attempt(
            url,
            task_id,
            attempt_id=attempt_id,
            initial_failed=initial_failed,
            session_scope_fn=session_scope,
            get_task_fn=get_task,
            merge_save_attempts_fn=merge_save_attempts,
            nonneg_int_fn=_nonneg_int,
        )

    def find_scenarios_by_run_ids(
        self, run_ids: Sequence[str]
    ) -> dict[str, LinkedScenarioSummary]:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                rows = list_scenarios_by_run_ids(session, run_ids)
                return {row.run_id: _to_linked_summary(row) for row in rows}
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"数据库批量查询方案失败：{type(exc).__name__}") from exc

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
        return _recovery_tx.import_run_and_update_task(
            url,
            task_id,
            expected_version,
            run_dir,
            mode=mode,
            output_format=output_format,
            result_status=result_status,
            deliverable=deliverable,
            result_summary=result_summary,
            message=message,
            payload_from_run_fn=payload_from_run,
            manifest_schema_version_fn=manifest_schema_version,
            manifest_integrity_problems_fn=manifest_integrity_problems,
            session_scope_fn=session_scope,
            get_task_fn=get_task,
            get_scenario_fn=get_scenario,
            insert_scenario_fn=insert_scenario,
            to_persisted_record_fn=_to_persisted_record,
            to_linked_summary_fn=_to_linked_summary,
            read_sidecar_execution_stage_fn=read_sidecar_execution_stage,
            read_save_attempts_fn=read_save_attempts,
            merge_save_attempts_fn=merge_save_attempts,
            append_save_attempt_fn=append_save_attempt,
            nonneg_int_fn=_nonneg_int,
            utcnow_fn=utcnow,
            record_failed_backfill_attempt_fn=self._record_failed_backfill_attempt,
            known_result_statuses=KNOWN_RESULT_STATUSES,
            deliverable_statuses=DELIVERABLE_STATUSES,
        )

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
        return _recovery_tx.update_task_projection(
            url,
            task_id,
            expected_version,
            stage=stage,
            progress=progress,
            message=message,
            error_message=error_message,
            scenario_id=scenario_id,
            result_status=result_status,
            deliverable=deliverable,
            save_status=save_status,
            result_summary=result_summary,
            recovery_status=recovery_status,
            mark_finished=mark_finished,
            session_scope_fn=session_scope,
            get_task_fn=get_task,
            get_scenario_fn=get_scenario,
            to_persisted_record_fn=_to_persisted_record,
            to_linked_summary_fn=_to_linked_summary,
            merge_audit_fn=_merge_save_audit_summary,
            utcnow_fn=utcnow,
        )

    def claim_rerun(
        self,
        task_id: str,
        expected_version: int,
        child_task_id: str,
        *,
        expected_stale_rerun_id: str | None = None,
        claimer_worker_id: str | None = None,
    ) -> PersistedTaskRecord:
        url = self._require_url()
        return _recovery_tx.claim_rerun(
            url,
            task_id,
            expected_version,
            child_task_id,
            expected_stale_rerun_id=expected_stale_rerun_id,
            claimer_worker_id=claimer_worker_id,
            session_scope_fn=session_scope,
            get_task_fn=get_task,
            to_persisted_record_fn=_to_persisted_record,
            utcnow_fn=utcnow,
        )

    def release_rerun(self, task_id: str, child_task_id: str) -> None:
        url = self._require_url()
        _recovery_tx.release_rerun(
            url,
            task_id,
            child_task_id,
            session_scope_fn=session_scope,
            utcnow_fn=utcnow,
        )


__all__ = ["SqlTaskRecoveryStore", "to_linked_summary"]
