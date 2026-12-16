"""任务恢复仓储的事务处理（S5-5 从 db/recovery.py 拆出，纯内部结构重构）。

职责边界：
- `import_run_and_update_task`：幂等补录入库（事务内复核结论、乐观锁、
  `IntegrityError` 并发补录复核回退与失败审计留痕）；
- `update_task_projection`：只修复任务投影（乐观锁校验且不改写原交付结论）；
- `claim_rerun` / `release_rerun`：重跑登记占用与撤销（乐观锁与并发幂等）。

不包含旧表兼容查询或行投影；对外兼容导出由 `afsim_lg.db.recovery` 负责。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
import uuid

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from afsim_lg.contract import manifest_schema_version
from afsim_lg.db.engine import session_scope
from afsim_lg.db.models import Scenario, ScenarioTask, utcnow
from afsim_lg.db.recovery_audit import (
    _merge_save_audit_summary,
    _nonneg_int,
    record_failed_backfill_attempt,
)
from afsim_lg.db.recovery_queries import _to_persisted_record, to_linked_summary
from afsim_lg.db.repository import (
    get_scenario,
    get_task,
    insert_scenario,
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


def import_run_and_update_task(
    url: str,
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
    payload_from_run_fn: Callable[..., Any] | None = None,
    manifest_schema_version_fn: Callable[[Any], int] | None = None,
    manifest_integrity_problems_fn: Callable[[Any, int], list[str]] | None = None,
    session_scope_fn: Callable[..., Any] | None = None,
    get_task_fn: Callable[..., Any] | None = None,
    get_scenario_fn: Callable[..., Any] | None = None,
    insert_scenario_fn: Callable[..., Any] | None = None,
    to_persisted_record_fn: Callable[..., PersistedTaskRecord] | None = None,
    to_linked_summary_fn: Callable[..., LinkedScenarioSummary] | None = None,
    read_sidecar_execution_stage_fn: Callable[..., Any] | None = None,
    read_save_attempts_fn: Callable[..., Any] | None = None,
    merge_save_attempts_fn: Callable[..., Any] | None = None,
    append_save_attempt_fn: Callable[..., Any] | None = None,
    nonneg_int_fn: Callable[[Any], int] | None = None,
    utcnow_fn: Callable[[], Any] | None = None,
    record_failed_backfill_attempt_fn: Callable[..., Any] | None = None,
    known_result_statuses: Any | None = None,
    deliverable_statuses: Any | None = None,
) -> tuple[PersistedTaskRecord, LinkedScenarioSummary]:
    load_payload = (
        payload_from_run_fn if payload_from_run_fn is not None else payload_from_run
    )
    schema_version = (
        manifest_schema_version_fn
        if manifest_schema_version_fn is not None
        else manifest_schema_version
    )
    integrity_problems = (
        manifest_integrity_problems_fn
        if manifest_integrity_problems_fn is not None
        else manifest_integrity_problems
    )
    scope = session_scope_fn if session_scope_fn is not None else session_scope
    find_task = get_task_fn if get_task_fn is not None else get_task
    find_scenario = get_scenario_fn if get_scenario_fn is not None else get_scenario
    insert = insert_scenario_fn if insert_scenario_fn is not None else insert_scenario
    make_record = (
        to_persisted_record_fn
        if to_persisted_record_fn is not None
        else _to_persisted_record
    )
    make_linked = (
        to_linked_summary_fn if to_linked_summary_fn is not None else to_linked_summary
    )
    read_sidecar = (
        read_sidecar_execution_stage_fn
        if read_sidecar_execution_stage_fn is not None
        else read_sidecar_execution_stage
    )
    read_attempts = (
        read_save_attempts_fn
        if read_save_attempts_fn is not None
        else read_save_attempts
    )
    merge_attempts = (
        merge_save_attempts_fn
        if merge_save_attempts_fn is not None
        else merge_save_attempts
    )
    append_attempt = (
        append_save_attempt_fn
        if append_save_attempt_fn is not None
        else append_save_attempt
    )
    nonneg = nonneg_int_fn if nonneg_int_fn is not None else _nonneg_int
    now_fn = utcnow_fn if utcnow_fn is not None else utcnow
    record_audit = (
        record_failed_backfill_attempt_fn
        if record_failed_backfill_attempt_fn is not None
        else record_failed_backfill_attempt
    )
    known_statuses = (
        known_result_statuses
        if known_result_statuses is not None
        else KNOWN_RESULT_STATUSES
    )
    deliverable_set = (
        deliverable_statuses
        if deliverable_statuses is not None
        else DELIVERABLE_STATUSES
    )

    try:
        payload = load_payload(run_dir, mode=mode, output_format=output_format)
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
        version = schema_version(manifest_json)
    except ValueError as exc:
        raise RecoveryConflict(f"报告版本不受支持，禁止补录入库：{exc}") from exc
    problems = integrity_problems(manifest_json, version)
    if problems:
        raise RecoveryConflict(
            "报告不完整或包含非法字段，禁止补录入库：" + "；".join(problems)
        )
    payload_status = str(payload.get("status") or "")
    if (
        payload_status not in known_statuses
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
            payload.get("mission_ok") is True and payload_status in deliverable_set
        )
    if deliverable is not None and report_deliverable != deliverable:
        raise RecoveryConflict("报告可交付结论与诊断结论不一致，禁止补录")
    payload_run_id = str(payload.get("run_id") or "")
    attempt_id = uuid.uuid4().hex[:12]
    save_attempted = False
    in_insert_scenario = False
    initial_failed = False

    try:
        with scope(url) as session:
            current = find_task(session, task_id)
            if current is None:
                raise RecoveryNotFound(f"任务不存在：{task_id}")
            if int(current.state_version or 1) != expected_version:
                raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
            # 事务内复核：任务已记录的交付结论不得被磁盘报告覆盖
            sidecar_stage = read_sidecar(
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
                existing_by_id = find_scenario(session, current.scenario_id)
                if existing_by_id is not None:
                    linked_existing = make_linked(existing_by_id)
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

            existing_by_run = find_scenario(session, run_id=payload_run_id)
            if existing_by_run is not None:
                linked = make_linked(existing_by_run)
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
                scenario = insert(session, payload)
                in_insert_scenario = False
                linked = make_linked(scenario)

            disk_attempts = read_attempts(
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
            merged_attempts = merge_attempts(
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
                    nonneg(curr_summary.get("save_failed_count")),
                    total_failures,
                )
            merged_summary["save_retry_count"] = max(
                nonneg(curr_summary.get("save_retry_count")),
                backfill_total,
            )

            now = now_fn()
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
                existing = find_task(session, task_id)
                if existing is None:
                    raise RecoveryNotFound(f"任务不存在：{task_id}")
                raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
            updated = find_task(session, task_id)
            assert updated is not None
            record_out = make_record(updated)
        if initial_failed:
            append_attempt(
                run_dir,
                run_id=payload_run_id,
                task_id=task_id,
                attempt_id=f"initial:{task_id}",
                kind="initial",
                ok=False,
            )
        append_attempt(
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
                with scope(url) as probe_session:
                    existing_race = find_scenario(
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
                append_attempt(
                    run_dir,
                    run_id=payload_run_id,
                    task_id=task_id,
                    attempt_id=f"initial:{task_id}",
                    kind="initial",
                    ok=False,
                )
            append_attempt(
                run_dir,
                run_id=payload_run_id,
                task_id=task_id,
                attempt_id=attempt_id,
                kind="backfill",
                ok=False,
            )
            record_audit(
                url,
                task_id,
                attempt_id=attempt_id,
                initial_failed=initial_failed,
            )
        raise RecoveryUnavailable(f"数据库补录入库失败：{type(exc).__name__}") from exc


def update_task_projection(
    url: str,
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
    session_scope_fn: Callable[..., Any] | None = None,
    get_task_fn: Callable[..., Any] | None = None,
    get_scenario_fn: Callable[..., Any] | None = None,
    to_persisted_record_fn: Callable[..., PersistedTaskRecord] | None = None,
    to_linked_summary_fn: Callable[..., LinkedScenarioSummary] | None = None,
    merge_audit_fn: Callable[..., Any] | None = None,
    utcnow_fn: Callable[[], Any] | None = None,
) -> PersistedTaskRecord:
    scope = session_scope_fn if session_scope_fn is not None else session_scope
    find_task = get_task_fn if get_task_fn is not None else get_task
    find_scenario = get_scenario_fn if get_scenario_fn is not None else get_scenario
    make_record = (
        to_persisted_record_fn
        if to_persisted_record_fn is not None
        else _to_persisted_record
    )
    make_linked = (
        to_linked_summary_fn if to_linked_summary_fn is not None else to_linked_summary
    )
    merge_audit = (
        merge_audit_fn if merge_audit_fn is not None else _merge_save_audit_summary
    )
    now_fn = utcnow_fn if utcnow_fn is not None else utcnow
    try:
        with scope(url) as session:
            current = find_task(session, task_id)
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
                find_scenario(session, run_id=current.run_id)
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
                    find_scenario(session, scenario_id)
                    if scenario_id is not None
                    else linked_by_run
                )
                if target_scen is not None:
                    if scenario_id is not None and int(target_scen.id) != scenario_id:
                        raise RecoveryConflict("目标方案标识与方案记录不一致")
                    linked = make_linked(target_scen)
                    if linked.status != result_status or (
                        linked.deliverable is not None
                        and linked.deliverable != deliverable
                    ):
                        raise RecoveryConflict(
                            "方案表结论与任务投影不一致，禁止改写交付结论"
                        )
            now = now_fn()
            merged_summary = merge_audit(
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
                existing = find_task(session, task_id)
                if existing is None:
                    raise RecoveryNotFound(f"任务不存在：{task_id}")
                raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
            updated = find_task(session, task_id)
            assert updated is not None
            return make_record(updated)
    except (RecoveryConflict, RecoveryNotFound):
        raise
    except (SQLAlchemyError, RuntimeError) as exc:
        raise RecoveryUnavailable(f"更新任务投影失败：{type(exc).__name__}") from exc


def claim_rerun(
    url: str,
    task_id: str,
    expected_version: int,
    child_task_id: str,
    *,
    expected_stale_rerun_id: str | None = None,
    claimer_worker_id: str | None = None,
    session_scope_fn: Callable[..., Any] | None = None,
    get_task_fn: Callable[..., Any] | None = None,
    to_persisted_record_fn: Callable[..., PersistedTaskRecord] | None = None,
    utcnow_fn: Callable[[], Any] | None = None,
) -> PersistedTaskRecord:
    scope = session_scope_fn if session_scope_fn is not None else session_scope
    find_task = get_task_fn if get_task_fn is not None else get_task
    make_record = (
        to_persisted_record_fn
        if to_persisted_record_fn is not None
        else _to_persisted_record
    )
    now_fn = utcnow_fn if utcnow_fn is not None else utcnow
    try:
        with scope(url) as session:
            if expected_stale_rerun_id is not None:
                existing_child = find_task(session, expected_stale_rerun_id)
                if existing_child is not None:
                    current = find_task(session, task_id)
                    if current is None:
                        raise RecoveryNotFound(f"任务不存在：{task_id}")
                    return make_record(current)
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
                    updated_at=now_fn(),
                    state_version=expected_version + 1,
                )
            )
            result = session.execute(stmt)
            if result.rowcount != 1:
                existing = find_task(session, task_id)
                if existing is None:
                    raise RecoveryNotFound(f"任务不存在：{task_id}")
                if existing.rerun_task_id:
                    return make_record(existing)
                raise RecoveryConflict("任务状态已被并发修改，请刷新后重试")
            updated = find_task(session, task_id)
            assert updated is not None
            return make_record(updated)
    except (RecoveryConflict, RecoveryNotFound):
        raise
    except (SQLAlchemyError, RuntimeError) as exc:
        raise RecoveryUnavailable(f"登记重跑失败：{type(exc).__name__}") from exc


def release_rerun(
    url: str,
    task_id: str,
    child_task_id: str,
    *,
    session_scope_fn: Callable[..., Any] | None = None,
    utcnow_fn: Callable[[], Any] | None = None,
) -> None:
    scope = session_scope_fn if session_scope_fn is not None else session_scope
    now_fn = utcnow_fn if utcnow_fn is not None else utcnow
    try:
        with scope(url) as session:
            session.execute(
                update(ScenarioTask)
                .where(
                    ScenarioTask.task_id == task_id,
                    ScenarioTask.rerun_task_id == child_task_id,
                )
                .values(
                    rerun_task_id=None,
                    rerun_claimer_id=None,
                    updated_at=now_fn(),
                    state_version=ScenarioTask.state_version + 1,
                )
            )
    except (SQLAlchemyError, RuntimeError) as exc:
        raise RecoveryUnavailable(f"撤销重跑登记失败：{type(exc).__name__}") from exc


__all__ = [
    "claim_rerun",
    "import_run_and_update_task",
    "release_rerun",
    "update_task_projection",
]
