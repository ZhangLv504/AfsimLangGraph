"""Web 任务持久化协调（S5-3 从 task_runner.py 拆出，纯内部结构重构）。

职责边界：
- 方案入库事务（`persist_scenario`）与任务行审计落库（`persist_task`）；
- 内存任务表到持久化记录投影（`memory_task_records`）；
- 恢复仓储构造与诊断结果到任务快照的投影（`recovery_store`、
  `_diagnosis_to_snapshot`）。

不包含线程池调度、阶段推进或内存保留策略；兼容入口 `afsim_lg.web.task_runner`
的薄包装会把当前模块符号传入，保留既有 monkeypatch 缝隙。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable

from afsim_lg.db.engine import session_scope
from afsim_lg.db.recovery import SqlTaskRecoveryStore
from afsim_lg.db.repository import payload_from_run, save_task, upsert_scenario
from afsim_lg.ports.recovery import (
    PersistedTaskRecord,
    RecoveryDiagnosis,
    RecoveryUnavailable,
)
from afsim_lg.web.task_state import SaveOutcome, TaskState

PayloadLoader = Callable[..., dict | None]
SessionScopeFactory = Callable[..., Any]


def recovery_store(
    db_url: str | None,
    db_error_message: str = "",
    *,
    store_cls: Callable[[str], Any] | None = None,
) -> Any | None:
    """按数据库可用性构造恢复仓储；未配置或启动期报错时返回 None。"""
    if not db_url or db_error_message:
        return None
    return (store_cls or SqlTaskRecoveryStore)(db_url)


def persist_scenario(
    *,
    db_url: str | None,
    runs_dir: Path,
    state: TaskState,
    payload_from_run_fn: PayloadLoader | None = None,
    session_scope_fn: SessionScopeFactory | None = None,
    upsert_scenario_fn: Callable[..., Any] | None = None,
) -> SaveOutcome:
    """只有事务已提交且获得有效 ID 时，方案才可被前端打开。"""
    if not db_url:
        return SaveOutcome("disabled")
    load_payload = payload_from_run_fn or payload_from_run
    scope = session_scope_fn or session_scope
    upsert = upsert_scenario_fn or upsert_scenario
    payload = None
    try:
        run_dir = runs_dir / state.run_id
        payload = load_payload(run_dir, mode=state.mode, output_format=state.format)
        if payload is None:
            return SaveOutcome("failed")
        with scope(db_url) as session:
            scenario = upsert(session, payload)
            outcome = SaveOutcome("saved", int(scenario.id))
        return outcome
    except Exception:  # noqa: BLE001 - 保存失败不改变生成报告的交付结论
        return SaveOutcome("failed", can_sync=payload is not None)


def persist_task(
    *,
    db_url: str | None,
    state: TaskState,
    worker_id: str,
    request_json: dict | None = None,
    result_summary_json: dict | None = None,
    touch_heartbeat: bool = False,
    raise_on_error: bool = False,
    session_scope_fn: SessionScopeFactory | None = None,
    save_task_fn: Callable[..., Any] | None = None,
) -> None:
    """任务行落库；默认失败静默，重跑预落库模式下可显式抛错阻断启动。"""
    if not db_url:
        if raise_on_error:
            raise RecoveryUnavailable("未配置数据库，无法持久化重跑子任务")
        return
    scope = session_scope_fn or session_scope
    save = save_task_fn or save_task
    try:
        with scope(db_url) as session:
            save(
                session,
                state.task_id,
                stage=state.stage,
                progress=state.progress,
                message=state.message,
                scenario_id=state.scenario_id,
                error_message=state.error,
                run_id=state.run_id,
                parent_task_id=state.parent_task_id,
                worker_id=worker_id,
                request_json=request_json,
                result_status=state.result_status,
                deliverable=state.deliverable,
                save_status=state.save_status,
                result_summary_json=result_summary_json,
                touch_heartbeat=touch_heartbeat,
                started_at=state.started_at_utc,
                exec_finished_at=state.exec_finished_at_utc,
            )
    except Exception:  # noqa: BLE001 - 任务表默认只是审计副本
        if raise_on_error:
            raise
        return


def memory_task_records(
    states: Iterable[TaskState], *, worker_id: str
) -> list[PersistedTaskRecord]:
    """把内存任务状态投影为持久化任务记录（供恢复诊断与指标基线读取）。"""
    records: list[PersistedTaskRecord] = []
    for st in states:
        with st.lock:
            records.append(
                PersistedTaskRecord(
                    task_id=st.task_id,
                    run_id=st.run_id,
                    parent_task_id=st.parent_task_id,
                    scenario_id=st.scenario_id,
                    stage=st.stage,
                    progress=st.progress,
                    message=st.message,
                    error_message=st.error,
                    worker_id=worker_id,
                    last_heartbeat_at=None,
                    request_payload=None,
                    result_status=st.result_status,
                    deliverable=st.deliverable,
                    save_status=st.save_status,
                    result_summary=None,
                    recovery_status=None,
                    state_version=1,
                    started_at=st.started_at_utc,
                    finished_at=st.finished_at_utc,
                    created_at=st.created_at_utc,
                    updated_at=(
                        st.finished_at_utc
                        or st.started_at_utc
                        or st.created_at_utc
                    ),
                    exec_finished_at=st.exec_finished_at_utc,
                )
            )
    return records


def _diagnosis_to_snapshot(
    diag: RecoveryDiagnosis, record: PersistedTaskRecord | None = None
) -> dict:
    req = record.request_payload if record and record.request_payload else {}
    fmt = str(req.get("format") or "single")
    mode = str(req.get("mode") or "laydown")
    requirement = str(req.get("requirement") or "")
    fallback = bool(req.get("fallback_to_laydown", True))
    finished = diag.stage in {"done", "error"}
    message = diag.message
    if diag.classification == "interrupted" and not finished:
        message = diag.diagnostic
    return {
        "task_id": diag.task_id,
        "requirement": requirement,
        "chain": fmt,
        "mode": mode,
        "run_id": diag.run_id or "",
        "format": fmt,
        "fallback_to_laydown": fallback,
        "stage": diag.stage,
        "progress": diag.progress,
        "message": message,
        "error": diag.error_message,
        "scenario_id": diag.scenario_id,
        "db_saved": diag.save_status == "saved"
        or (diag.save_status is None and diag.scenario_id is not None),
        "save_status": diag.save_status,
        "result_status": diag.result_status,
        "deliverable": diag.deliverable,
        "finished": finished,
        "created_at": diag.created_at.isoformat(timespec="seconds"),
    }


__all__ = [
    "_diagnosis_to_snapshot",
    "memory_task_records",
    "persist_scenario",
    "persist_task",
    "recovery_store",
]
