"""基于 SQLAlchemy 的任务恢复仓储实现（支持乐观锁校验与幂等补录）。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import func, inspect, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from afsim_lg.contract import manifest_schema_version
from afsim_lg.db.engine import configured_url, get_engine, session_scope
from afsim_lg.db.models import Scenario, ScenarioTask, utcnow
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
    RecoveryConflict,
    RecoveryNotFound,
    RecoveryUnavailable,
    manifest_integrity_problems,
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


def _row_mapping_to_persisted_record(mapping: Any) -> PersistedTaskRecord:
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
        created_at=mapping.get("created_at") or utcnow(),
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
) -> list[PersistedTaskRecord] | None:
    """旧库尚未补列时的只读兼容查询：仅选实际存在的列，不改写数据库结构。"""
    engine = get_engine(url)
    if engine is None:
        return None
    try:
        inspector = inspect(engine)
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

        with session_scope(url) as session:
            if task_id is not None:
                stmt = select(*select_cols).where(table.c.task_id == task_id)
                if order_cols:
                    stmt = stmt.order_by(*order_cols)
                rows = session.execute(stmt).mappings().all()
                return [_row_mapping_to_persisted_record(m) for m in rows]

            if run_id is not None:
                if not run_id or "run_id" not in existing_cols:
                    return []
                stmt = select(*select_cols).where(table.c.run_id == run_id)
                if order_cols:
                    stmt = stmt.order_by(*order_cols)
                rows = session.execute(stmt).mappings().all()
                return [_row_mapping_to_persisted_record(m) for m in rows]

            if scenario_id is not None:
                if "scenario_id" not in existing_cols:
                    return []
                stmt = select(*select_cols).where(table.c.scenario_id == scenario_id)
                if order_cols:
                    stmt = stmt.order_by(*order_cols)
                rows = session.execute(stmt).mappings().all()
                return [_row_mapping_to_persisted_record(m) for m in rows]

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
                return [_row_mapping_to_persisted_record(m) for m in all_rows]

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
                return [_row_mapping_to_persisted_record(m) for m in all_rows]

            capped = max(1, min(1000, int(limit or 50)))
            stmt = select(*select_cols)
            if order_cols:
                stmt = stmt.order_by(*order_cols)
            stmt = stmt.limit(capped)
            rows = session.execute(stmt).mappings().all()
            return [_row_mapping_to_persisted_record(m) for m in rows]
    except Exception:  # noqa: BLE001 - 兼容探测失败交由调用方按断库处理
        return None


def to_linked_summary(row: Scenario) -> LinkedScenarioSummary:
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else None
    if manifest is not None and "deliverable" in manifest:
        raw_deliv = manifest["deliverable"]
        deliverable: bool | None = raw_deliv if isinstance(raw_deliv, bool) else None
    else:
        deliverable = bool(
            row.mission_ok is True and row.status in DELIVERABLE_STATUSES
        )
    return LinkedScenarioSummary(
        scenario_id=int(row.id),
        run_id=row.run_id,
        status=row.status,
        deliverable=deliverable,
        run_dir=row.run_dir,
    )


_to_linked_summary = to_linked_summary


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _merge_save_audit_summary(
    current_save_status: str | None,
    current_summary: dict[str, Any] | None,
    new_summary: dict[str, Any] | None,
    *,
    new_save_status: str | None,
    count_retry: bool,
) -> dict[str, Any] | None:
    """在补录或投影修复时保留既有入库失败次数与重试次数，防止指标失真。"""
    curr_dict = current_summary if isinstance(current_summary, dict) else {}
    prev_failures = _nonneg_int(curr_dict.get("save_failed_count"))
    prev_retries = _nonneg_int(curr_dict.get("save_retry_count"))
    prev_initial = curr_dict.get("initial_save_status")
    if count_retry and current_save_status == "failed":
        if prev_failures == 0:
            prev_failures = 1
        if prev_initial is None:
            prev_initial = "failed"
    if (
        prev_failures == 0
        and prev_retries == 0
        and not count_retry
        and prev_initial is None
    ):
        return new_summary

    merged = (
        dict(new_summary)
        if isinstance(new_summary, dict)
        else (dict(curr_dict) if curr_dict else {})
    )
    if prev_initial == "failed":
        merged["initial_save_status"] = "failed"
    if prev_failures > 0:
        merged["save_failed_count"] = prev_failures
    next_retries = prev_retries + (1 if count_retry else 0)
    if next_retries > 0:
        merged["save_retry_count"] = next_retries
    return merged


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
        try:
            with session_scope(url) as session:
                current = get_task(session, task_id)
                if current is None:
                    return
                curr_summary = (
                    dict(current.result_summary_json)
                    if isinstance(current.result_summary_json, dict)
                    else {}
                )
                eff_initial_failed = (
                    initial_failed
                    or current.save_status == "failed"
                    or curr_summary.get("initial_save_status") == "failed"
                )
                initial_attempts = (
                    [
                        {
                            "attempt_id": f"initial:{task_id}",
                            "kind": "initial",
                            "ok": False,
                            "task_id": task_id,
                        }
                    ]
                    if eff_initial_failed
                    else []
                )
                attempts = merge_save_attempts(
                    curr_summary.get("save_attempts"),
                    initial_attempts,
                    [
                        {
                            "attempt_id": attempt_id,
                            "kind": "backfill",
                            "ok": False,
                            "task_id": task_id,
                        }
                    ],
                )
                backfill_failed = sum(
                    1 for a in attempts if a["kind"] == "backfill" and not a["ok"]
                )
                backfill_total = sum(
                    1 for a in attempts if a["kind"] == "backfill"
                )
                if eff_initial_failed:
                    curr_summary["initial_save_status"] = "failed"
                curr_summary["save_attempts"] = attempts
                curr_summary["save_failed_count"] = max(
                    _nonneg_int(curr_summary.get("save_failed_count")),
                    (1 if eff_initial_failed else 0) + backfill_failed,
                )
                curr_summary["save_retry_count"] = max(
                    _nonneg_int(curr_summary.get("save_retry_count")),
                    backfill_total,
                )
                session.execute(
                    update(ScenarioTask)
                    .where(ScenarioTask.task_id == task_id)
                    .values(result_summary_json=curr_summary)
                )
        except Exception:  # noqa: BLE001 - 审计短事务失败不得覆盖主异常
            return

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
        try:
            payload = payload_from_run(
                run_dir, mode=mode, output_format=output_format
            )
        except (ValueError, TypeError) as exc:
            raise RecoveryConflict(f"报告校验失败，无法补录入库：{exc}") from exc
        if payload is None:
            raise RecoveryConflict("运行目录缺少有效 manifest.json，无法补录入库")
        manifest_json = (
            payload.get("manifest_json")
            if isinstance(payload.get("manifest_json"), dict)
            else {}
        )
        try:
            version = manifest_schema_version(manifest_json)
        except ValueError as exc:
            raise RecoveryConflict(f"报告版本不受支持，禁止补录入库：{exc}") from exc
        problems = manifest_integrity_problems(manifest_json, version)
        if problems:
            raise RecoveryConflict(
                "报告不完整或包含非法字段，禁止补录入库：" + "；".join(problems)
            )
        payload_status = str(payload.get("status") or "")
        if (
            payload_status not in KNOWN_RESULT_STATUSES
            or not result_status
            or payload_status != result_status
        ):
            raise RecoveryConflict(
                f"报告状态（{payload_status!r}）与诊断结论（{result_status!r}）不一致，禁止补录"
            )
        if isinstance(manifest_json.get("deliverable"), bool):
            report_deliverable = manifest_json["deliverable"]
        else:
            report_deliverable = bool(
                payload.get("mission_ok") is True and payload_status in DELIVERABLE_STATUSES
            )
        if deliverable is not None and report_deliverable != deliverable:
            raise RecoveryConflict("报告可交付结论与诊断结论不一致，禁止补录")
        payload_run_id = str(payload.get("run_id") or "")
        attempt_id = uuid.uuid4().hex[:12]
        save_attempted = False
        in_insert_scenario = False
        initial_failed = False

        try:
            with session_scope(url) as session:
                current = get_task(session, task_id)
                if current is None:
                    raise RecoveryNotFound(f"任务不存在：{task_id}")
                if int(current.state_version or 1) != expected_version:
                    raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                # 事务内复核：任务已记录的交付结论不得被磁盘报告覆盖
                sidecar_stage = read_sidecar_execution_stage(
                    run_dir,
                    expected_run_id=payload_run_id or run_dir.name,
                    expected_task_ids={task_id},
                )
                if current.stage == "error" or sidecar_stage == "error":
                    raise RecoveryConflict("任务终态已记录为 error，禁止补录改写交付结论")
                if current.result_status is not None and current.result_status != result_status:
                    raise RecoveryConflict("任务已记录的结果状态与报告不一致，禁止补录改写交付结论")
                if current.deliverable is not None and current.deliverable != deliverable:
                    raise RecoveryConflict("任务已记录的可交付结论与报告不一致，禁止补录改写交付结论")
                if current.run_id and current.run_id != payload_run_id:
                    raise RecoveryConflict("任务关联运行标识与报告不一致，禁止补录")
                if current.scenario_id is not None:
                    existing_by_id = get_scenario(session, current.scenario_id)
                    if existing_by_id is not None:
                        linked_existing = _to_linked_summary(existing_by_id)
                        if linked_existing.run_id != payload_run_id:
                            raise RecoveryConflict("任务已关联其他运行方案，禁止补录覆盖")
                        if linked_existing.status != result_status or (
                            linked_existing.deliverable is not None
                            and linked_existing.deliverable != report_deliverable
                        ):
                            raise RecoveryConflict("已关联方案结论与报告不一致，禁止补录覆盖原结论")

                curr_summary = (
                    current.result_summary_json
                    if isinstance(current.result_summary_json, dict)
                    else {}
                )
                initial_failed = (
                    current.save_status == "failed"
                    or curr_summary.get("initial_save_status") == "failed"
                )

                existing_by_run = get_scenario(session, run_id=payload_run_id)
                if existing_by_run is not None:
                    linked = _to_linked_summary(existing_by_run)
                    if (
                        current.scenario_id is not None
                        and current.scenario_id != linked.scenario_id
                    ):
                        raise RecoveryConflict("任务关联方案与按 run_id 查得的方案不一致，禁止补录")
                    if linked.status != result_status or (
                        linked.deliverable is not None
                        and linked.deliverable != report_deliverable
                    ):
                        raise RecoveryConflict("方案表已存在不同结论的记录，禁止补录覆盖原结论")
                    save_attempted = True
                else:
                    save_attempted = True
                    in_insert_scenario = True
                    scenario = insert_scenario(session, payload)
                    in_insert_scenario = False
                    linked = _to_linked_summary(scenario)

                disk_attempts = read_save_attempts(
                    run_dir,
                    expected_run_id=payload_run_id,
                    expected_task_ids={task_id},
                )
                initial_attempts = (
                    [
                        {
                            "attempt_id": f"initial:{task_id}",
                            "kind": "initial",
                            "ok": False,
                            "task_id": task_id,
                        }
                    ]
                    if initial_failed
                    else []
                )
                merged_attempts = merge_save_attempts(
                    curr_summary.get("save_attempts"),
                    disk_attempts,
                    initial_attempts,
                    [
                        {
                            "attempt_id": attempt_id,
                            "kind": "backfill",
                            "ok": True,
                            "task_id": task_id,
                        }
                    ],
                )
                backfill_failed = sum(
                    1
                    for a in merged_attempts
                    if a["kind"] == "backfill" and not a["ok"]
                )
                backfill_total = sum(
                    1 for a in merged_attempts if a["kind"] == "backfill"
                )
                merged_summary = (
                    dict(result_summary)
                    if isinstance(result_summary, dict)
                    else {}
                )
                if initial_failed:
                    merged_summary["initial_save_status"] = "failed"
                merged_summary["save_attempts"] = merged_attempts
                total_failures = (1 if initial_failed else 0) + backfill_failed
                if total_failures > 0:
                    merged_summary["save_failed_count"] = max(
                        _nonneg_int(curr_summary.get("save_failed_count")),
                        total_failures,
                    )
                merged_summary["save_retry_count"] = max(
                    _nonneg_int(curr_summary.get("save_retry_count")),
                    backfill_total,
                )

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
                        result_summary_json=merged_summary,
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
                record_out = _to_persisted_record(updated)
            if initial_failed:
                append_save_attempt(
                    run_dir,
                    run_id=payload_run_id,
                    task_id=task_id,
                    attempt_id=f"initial:{task_id}",
                    kind="initial",
                    ok=False,
                )
            append_save_attempt(
                run_dir,
                run_id=payload_run_id,
                task_id=task_id,
                attempt_id=attempt_id,
                kind="backfill",
                ok=True,
            )
            return record_out, linked
        except (RecoveryConflict, RecoveryNotFound):
            raise
        except (SQLAlchemyError, RuntimeError) as exc:
            if in_insert_scenario and isinstance(exc, IntegrityError):
                existing_race = None
                try:
                    with session_scope(url) as probe_session:
                        existing_race = get_scenario(
                            probe_session, run_id=payload_run_id
                        )
                except Exception:  # noqa: BLE001 - 复核探测异常按保存失败处理
                    existing_race = None
                if existing_race is not None:
                    raise RecoveryConflict(
                        "方案记录已被并发写入，禁止覆盖，请刷新后重试"
                    ) from exc
            if save_attempted:
                if initial_failed:
                    append_save_attempt(
                        run_dir,
                        run_id=payload_run_id,
                        task_id=task_id,
                        attempt_id=f"initial:{task_id}",
                        kind="initial",
                        ok=False,
                    )
                append_save_attempt(
                    run_dir,
                    run_id=payload_run_id,
                    task_id=task_id,
                    attempt_id=attempt_id,
                    kind="backfill",
                    ok=False,
                )
                self._record_failed_backfill_attempt(
                    url,
                    task_id,
                    attempt_id=attempt_id,
                    initial_failed=initial_failed,
                )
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
                current = get_task(session, task_id)
                if current is None:
                    raise RecoveryNotFound(f"任务不存在：{task_id}")
                if int(current.state_version or 1) != expected_version:
                    raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
                if current.scenario_id is not None and scenario_id != current.scenario_id:
                    raise RecoveryConflict("任务已关联方案记录，禁止清除或替换原方案关联")
                if (
                    current.result_status is not None
                    and result_status != current.result_status
                ):
                    raise RecoveryConflict(
                        "任务已记录的结果状态与投影不一致，禁止清空或改写交付结论"
                    )
                if (
                    current.deliverable is not None
                    and deliverable != current.deliverable
                ):
                    raise RecoveryConflict(
                        "任务已记录的可交付结论与投影不一致，禁止清空或改写交付结论"
                    )
                if current.result_summary_json is not None and result_summary is None:
                    raise RecoveryConflict("任务已记录结果摘要，禁止清空原摘要")

                linked_by_run: Scenario | None = (
                    get_scenario(session, run_id=current.run_id)
                    if current.run_id
                    else None
                )
                if (
                    recovery_status in {"interrupted", "import_failed"}
                    and linked_by_run is not None
                ):
                    raise RecoveryConflict(
                        "数据库已存在对应运行方案，禁止标记为中断或导入失败"
                    )
                if recovery_status == "interrupted" and (
                    current.scenario_id is not None
                    or current.result_status is not None
                    or current.deliverable is not None
                    or current.result_summary_json is not None
                ):
                    raise RecoveryConflict("任务已存在方案关联或交付结论，禁止标记为中断")

                if stage == "done":
                    if current.stage == "error":
                        raise RecoveryConflict(
                            "任务终态已记录为 error，禁止修复投影改写交付结论"
                        )
                    target_scen = (
                        get_scenario(session, scenario_id)
                        if scenario_id is not None
                        else linked_by_run
                    )
                    if target_scen is not None:
                        if scenario_id is not None and int(target_scen.id) != scenario_id:
                            raise RecoveryConflict("目标方案标识与方案记录不一致")
                        linked = _to_linked_summary(target_scen)
                        if linked.status != result_status or (
                            linked.deliverable is not None
                            and linked.deliverable != deliverable
                        ):
                            raise RecoveryConflict(
                                "方案表结论与任务投影不一致，禁止改写交付结论"
                            )
                now = utcnow()
                merged_summary = _merge_save_audit_summary(
                    current.save_status,
                    current.result_summary_json,
                    result_summary,
                    new_save_status=save_status,
                    count_retry=(current.save_status == "failed" and save_status == "saved"),
                )
                values: dict[str, Any] = {
                    "stage": stage,
                    "progress": max(0, min(100, int(progress))),
                    "message": message[:512],
                    "error_message": error_message[:4000] if error_message is not None else None,
                    "scenario_id": scenario_id,
                    "result_status": result_status[:32] if result_status else None,
                    "deliverable": deliverable,
                    "save_status": save_status[:32] if save_status else None,
                    "result_summary_json": merged_summary,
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
        self,
        task_id: str,
        expected_version: int,
        child_task_id: str,
        *,
        expected_stale_rerun_id: str | None = None,
        claimer_worker_id: str | None = None,
    ) -> PersistedTaskRecord:
        url = self._require_url()
        try:
            with session_scope(url) as session:
                if expected_stale_rerun_id is not None:
                    existing_child = get_task(session, expected_stale_rerun_id)
                    if existing_child is not None:
                        current = get_task(session, task_id)
                        if current is None:
                            raise RecoveryNotFound(f"任务不存在：{task_id}")
                        return _to_persisted_record(current)
                    where_clause = (
                        ScenarioTask.task_id == task_id,
                        ScenarioTask.state_version == expected_version,
                        ScenarioTask.rerun_task_id == expected_stale_rerun_id,
                    )
                else:
                    where_clause = (
                        ScenarioTask.task_id == task_id,
                        ScenarioTask.state_version == expected_version,
                        ScenarioTask.rerun_task_id.is_(None),
                    )
                stmt = (
                    update(ScenarioTask)
                    .where(*where_clause)
                    .values(
                        rerun_task_id=child_task_id[:64],
                        rerun_claimer_id=(
                            claimer_worker_id[:128] if claimer_worker_id else None
                        ),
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
                        rerun_claimer_id=None,
                        updated_at=utcnow(),
                        state_version=ScenarioTask.state_version + 1,
                    )
                )
        except (SQLAlchemyError, RuntimeError) as exc:
            raise RecoveryUnavailable(f"撤销重跑登记失败：{type(exc).__name__}") from exc


__all__ = ["SqlTaskRecoveryStore", "to_linked_summary"]
