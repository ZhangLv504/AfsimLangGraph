"""任务路由：状态快照与 SSE 进度流。"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from afsim_lg.db.engine import configured_url, recovering_schema_error
from afsim_lg.ports.recovery import (
    RecoveryConflict,
    RecoveryDiagnosis,
    RecoveryNotFound,
    RecoveryUnavailable,
    RecoveryValidationError,
)
from afsim_lg.web.schemas import (
    TaskRecoveryActionOut,
    TaskRecoveryActionRequest,
    TaskRecoveryListOut,
    TaskRecoveryOut,
    TaskSnapshot,
)

router = APIRouter(tags=["tasks"])

# SSE 轮询间隔：任务表是内存结构，20 Hz 的读取代价可以忽略
POLL_INTERVAL_SEC = 0.25
# 心跳间隔：反向代理常按 30~60 s 断空闲连接，15 s 一次足够稳
HEARTBEAT_INTERVAL_SEC = 15.0


def _registry(request: Request):
    registry = getattr(request.app.state, "registry", None)
    if registry is None:
        raise HTTPException(status_code=503, detail="任务调度器未初始化")
    return registry


def _recovery_service(request: Request):
    registry = _registry(request)
    url = configured_url(getattr(request.app.state, "db_url", registry.db_url))
    db_error = getattr(request.app.state, "db_error", "")
    if db_error and url:
        db_error = recovering_schema_error(url, db_error)
        request.app.state.db_error = db_error
    return registry.build_recovery_service(
        db_error_message=(
            db_error
            if db_error
            else ("" if url else "未配置数据库：请设置 AFSIM_DB_URL 或创建 code/db-config.json")
        )
    )


def _diagnosis_out(item: RecoveryDiagnosis) -> TaskRecoveryOut:
    return TaskRecoveryOut(
        task_id=item.task_id,
        run_id=item.run_id,
        parent_task_id=item.parent_task_id,
        stage=item.stage,
        progress=item.progress,
        message=item.message,
        error_message=item.error_message,
        worker_id=item.worker_id,
        worker_liveness=item.worker_liveness,
        last_heartbeat_at=(
            item.last_heartbeat_at.isoformat(timespec="seconds")
            if item.last_heartbeat_at is not None
            else None
        ),
        state_version=item.state_version,
        scenario_id=item.scenario_id,
        result_status=item.result_status,
        deliverable=item.deliverable,
        save_status=item.save_status,  # type: ignore[arg-type]
        recovery_status=item.recovery_status,
        classification=item.classification,
        manifest_state=item.manifest_state,
        manifest_version=item.manifest_version,
        has_temp_files=item.has_temp_files,
        temp_files=list(item.temp_files),
        diagnostic=item.diagnostic,
        available_actions=list(item.available_actions),
        can_rerun=item.can_rerun,
        created_at=item.created_at.isoformat(timespec="seconds"),
        finished_at=(
            item.finished_at.isoformat(timespec="seconds")
            if item.finished_at is not None
            else None
        ),
        rerun_task_id=item.rerun_task_id,
    )


@router.get("/api/tasks", response_model=list[TaskSnapshot])
def list_tasks(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[TaskSnapshot]:
    """最近的生成任务（含内存任务与数据库持久化历史任务）。"""
    return [TaskSnapshot(**item) for item in _registry(request).list_tasks(limit)]


@router.get("/api/tasks/recovery", response_model=TaskRecoveryListOut)
def list_recovery_tasks(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    only_actionable: bool = Query(default=False),
) -> TaskRecoveryListOut:
    """只读查询重启后的历史任务诊断与待人工补偿清单；断库时明确上报。"""
    listing = _recovery_service(request).list_diagnoses(
        limit=limit, only_actionable=only_actionable
    )
    return TaskRecoveryListOut(
        db_available=listing.db_available,
        db_message=listing.db_message,
        total=listing.total,
        items=[_diagnosis_out(item) for item in listing.items],
    )


@router.get("/api/tasks/{task_id}", response_model=TaskSnapshot)
def task_snapshot(task_id: str, request: Request) -> TaskSnapshot:
    """任务当前状态（内存优先，重启后回查数据库历史）；前端轮询与重连兜底。"""
    snap = _registry(request).get_task_snapshot(task_id)
    if snap is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return TaskSnapshot(**snap)


@router.get("/api/tasks/{task_id}/recovery", response_model=TaskRecoveryOut)
def task_recovery_detail(task_id: str, request: Request) -> TaskRecoveryOut:
    """只读查看单个任务的重启恢复诊断。"""
    try:
        diagnosis = _recovery_service(request).diagnose_task(task_id)
    except RecoveryUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RecoveryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _diagnosis_out(diagnosis)


@router.post("/api/tasks/{task_id}/recover", response_model=TaskRecoveryActionOut)
def recover_task(
    task_id: str,
    payload: TaskRecoveryActionRequest,
    request: Request,
) -> TaskRecoveryActionOut:
    """对历史/中断任务执行受控人工补偿（幂等补录、修复投影、标记中断/导入失败或新建重跑）。"""
    try:
        result = _recovery_service(request).compensate(task_id, payload.action)
    except RecoveryUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RecoveryNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RecoveryConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return TaskRecoveryActionOut(
        action=result.action,
        changed=result.changed,
        message=result.message,
        diagnosis=_diagnosis_out(result.diagnosis),
        scenario_id=result.scenario_id,
        rerun_task_id=result.rerun_task_id,
        rerun_run_id=result.rerun_run_id,
    )


@router.get("/api/tasks/{task_id}/stream")
async def task_stream(
    task_id: str,
    request: Request,
    since: int = Query(default=0, ge=0, description="已收到的事件条数，用于断线续传"),
) -> StreamingResponse:
    """SSE 进度流：阶段变化即时推送，任务结束后发送终态并关闭连接。"""
    registry = _registry(request)
    state = registry.get(task_id)
    hist_snap = None if state is not None else registry.get_task_snapshot(task_id)
    if state is None and hist_snap is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    async def event_source():
        index = since
        idle = 0.0
        # 首帧补一条注释，让浏览器立刻进入 open 状态
        yield ": connected\n\n"
        if state is None:
            assert hist_snap is not None
            if since == 0:
                event_payload = {
                    "task_id": hist_snap["task_id"],
                    "stage": hist_snap["stage"],
                    "progress": hist_snap["progress"],
                    "message": hist_snap["message"],
                    "run_id": hist_snap["run_id"],
                    "scenario_id": hist_snap["scenario_id"],
                    "error": hist_snap["error"],
                    "db_saved": hist_snap["db_saved"],
                    "save_status": hist_snap["save_status"],
                    "result_status": hist_snap["result_status"],
                    "deliverable": hist_snap["deliverable"],
                    "timestamp": hist_snap["created_at"],
                }
                yield f"data: {json.dumps(event_payload, ensure_ascii=False)}\n\n"
            return
        while True:
            if await request.is_disconnected():
                return
            events, finished, next_index = state.snapshot_with_cursor(index)
            if events:
                index = next_index
                idle = 0.0
                for event in events:
                    payload = json.dumps(event, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
            else:
                idle += POLL_INTERVAL_SEC
            if finished and not events:
                return
            if idle >= HEARTBEAT_INTERVAL_SEC:
                idle = 0.0
                yield ": ping\n\n"
            await asyncio.sleep(POLL_INTERVAL_SEC)

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
