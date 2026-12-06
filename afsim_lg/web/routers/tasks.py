"""任务路由：状态快照与 SSE 进度流。"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from afsim_lg.web.schemas import TaskSnapshot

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


@router.get("/api/tasks", response_model=list[TaskSnapshot])
def list_tasks(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[TaskSnapshot]:
    """最近的生成任务（服务重启后只保留内存中的新任务）。"""
    return [TaskSnapshot(**item) for item in _registry(request).list_tasks(limit)]


@router.get("/api/tasks/{task_id}", response_model=TaskSnapshot)
def task_snapshot(task_id: str, request: Request) -> TaskSnapshot:
    """任务当前状态；前端轮询与 SSE 断线重连都用它兜底。"""
    state = _registry(request).get(task_id)
    if state is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return TaskSnapshot(**state.as_dict())


@router.get("/api/tasks/{task_id}/stream")
async def task_stream(
    task_id: str,
    request: Request,
    since: int = Query(default=0, ge=0, description="已收到的事件条数，用于断线续传"),
) -> StreamingResponse:
    """SSE 进度流：阶段变化即时推送，任务结束后发送终态并关闭连接。"""
    registry = _registry(request)
    state = registry.get(task_id)
    if state is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    async def event_source():
        index = since
        idle = 0.0
        # 首帧补一条注释，让浏览器立刻进入 open 状态
        yield ": connected\n\n"
        while True:
            if await request.is_disconnected():
                return
            events, finished = state.snapshot(index)
            if events:
                index += len(events)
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
