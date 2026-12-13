"""应用层结构化生成事件契约、接收器端口与单调发射器。

纯标准库实现，不依赖 Web、数据库或应用编排具体实现。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

logger = logging.getLogger(__name__)

EVENT_VERSION = 1

STAGE_QUEUED = "queued"
STAGE_PARSING = "parsing"
STAGE_NORMALIZING = "normalizing"
STAGE_RENDERING = "rendering"
STAGE_SIMULATING = "simulating"
STAGE_EVALUATING = "evaluating"
STAGE_DONE = "done"
STAGE_ERROR = "error"

VALID_STAGES: tuple[str, ...] = (
    STAGE_QUEUED,
    STAGE_PARSING,
    STAGE_NORMALIZING,
    STAGE_RENDERING,
    STAGE_SIMULATING,
    STAGE_EVALUATING,
    STAGE_DONE,
    STAGE_ERROR,
)
TERMINAL_STAGES: frozenset[str] = frozenset({STAGE_DONE, STAGE_ERROR})

KIND_STAGE_STARTED = "stage_started"
KIND_STAGE_COMPLETED = "stage_completed"
KIND_RETRY_STARTED = "retry_started"
KIND_TASK_COMPLETED = "task_completed"
KIND_TASK_FAILED = "task_failed"

VALID_EVENT_KINDS: tuple[str, ...] = (
    KIND_STAGE_STARTED,
    KIND_STAGE_COMPLETED,
    KIND_RETRY_STARTED,
    KIND_TASK_COMPLETED,
    KIND_TASK_FAILED,
)

DEFAULT_STAGE_MESSAGES: dict[str, str] = {
    STAGE_QUEUED: "排队等待执行",
    STAGE_PARSING: "解析需求事实与能力边界",
    STAGE_NORMALIZING: "归一化部署态并做静态检查",
    STAGE_RENDERING: "渲染 AFSIM 工程文件",
    STAGE_SIMULATING: "mission.exe 仿真执行中",
    STAGE_EVALUATING: "汇总验收证据与仿真事件",
    STAGE_DONE: "任务完成",
    STAGE_ERROR: "任务失败",
}


def _utc_isoformat(now: datetime) -> str:
    """将时间格式化为带 UTC 时区标记的 ISO-8601 字符串。"""
    aware = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class GenerationEvent:
    """应用层发出的单条不可变生成进度事件。"""

    task_id: str
    run_id: str
    seq: int
    attempt: int
    stage: str
    kind: str
    occurred_at: str
    elapsed_ms: int
    message: str
    event_version: int = EVENT_VERSION

    def __post_init__(self) -> None:
        if self.event_version < 1:
            raise ValueError(f"event_version 必须 >= 1：{self.event_version}")
        if not str(self.task_id).strip():
            raise ValueError("task_id 不能为空")
        if self.seq < 1:
            raise ValueError(f"seq 必须从 1 开始单调递增：{self.seq}")
        if self.attempt < 1:
            raise ValueError(f"attempt 必须 >= 1：{self.attempt}")
        if self.elapsed_ms < 0:
            raise ValueError(f"elapsed_ms 不能为负数：{self.elapsed_ms}")
        if self.stage not in VALID_STAGES:
            raise ValueError(f"未知事件阶段：{self.stage}")
        if self.kind not in VALID_EVENT_KINDS:
            raise ValueError(f"未知事件种类：{self.kind}")
        try:
            parsed = datetime.fromisoformat(self.occurred_at)
        except ValueError as exc:
            raise ValueError(f"occurred_at 不是合法的 ISO-8601 时间：{self.occurred_at}") from exc
        if parsed.tzinfo is None:
            raise ValueError(f"occurred_at 必须带时区信息：{self.occurred_at}")

    @property
    def is_terminal(self) -> bool:
        return self.stage in TERMINAL_STAGES

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_version": self.event_version,
            "task_id": self.task_id,
            "run_id": self.run_id,
            "seq": self.seq,
            "attempt": self.attempt,
            "stage": self.stage,
            "kind": self.kind,
            "occurred_at": self.occurred_at,
            "elapsed_ms": self.elapsed_ms,
            "message": self.message,
        }


class EventSink(Protocol):
    """应用层事件接收器端口。"""

    def emit(self, event: GenerationEvent) -> None: ...


class NullEventSink:
    """默认空接收器：CLI 与离线直接调用无需感知事件输出。"""

    def emit(self, event: GenerationEvent) -> None:
        return None


class TaskEventGate:
    """消费侧守卫：按 `(task_id, seq)` 去重并拦截终态后迟到事件。"""

    def __init__(self, *, expected_task_id: str | None = None) -> None:
        self._expected_task_id = expected_task_id
        self._lock = threading.Lock()
        self._seen_seqs: dict[str, set[int]] = {}
        self._terminated_tasks: set[str] = set()

    def accept(self, event: GenerationEvent) -> bool:
        with self._lock:
            if (
                self._expected_task_id is not None
                and event.task_id != self._expected_task_id
            ):
                return False
            if event.task_id in self._terminated_tasks:
                return False
            seen = self._seen_seqs.setdefault(event.task_id, set())
            if event.seq in seen:
                return False
            seen.add(event.seq)
            if event.is_terminal:
                self._terminated_tasks.add(event.task_id)
            return True

    def is_terminated(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._terminated_tasks

    def seen_count(self, task_id: str) -> int:
        with self._lock:
            return len(self._seen_seqs.get(task_id, ()))


class InMemoryEventSink:
    """线程安全的内存事件接收器，内置去重与终态拦截。"""

    def __init__(self) -> None:
        self._gate = TaskEventGate()
        self._lock = threading.Lock()
        self._events: list[GenerationEvent] = []

    def emit(self, event: GenerationEvent) -> None:
        if not self._gate.accept(event):
            return
        with self._lock:
            self._events.append(event)

    def events(self, task_id: str | None = None) -> tuple[GenerationEvent, ...]:
        with self._lock:
            if task_id is None:
                return tuple(self._events)
            return tuple(item for item in self._events if item.task_id == task_id)

    def is_terminated(self, task_id: str) -> bool:
        return self._gate.is_terminated(task_id)


class TaskEventEmitter:
    """单任务事件发射器：保证 seq 严格递增、单终态与非关键接收器异常隔离。"""

    def __init__(
        self,
        sink: EventSink | None = None,
        *,
        task_id: str,
        run_id: str = "",
        clock: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        clean_task_id = str(task_id).strip()
        if not clean_task_id:
            raise ValueError("task_id 不能为空")
        self._sink: EventSink = sink if sink is not None else NullEventSink()
        self._task_id = clean_task_id
        self._run_id = str(run_id)
        self._clock = clock
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._started_mono = float(self._clock())
        self._state_lock = threading.Lock()
        self._deliver_lock = threading.RLock()
        self._seq = 0
        self._attempt = 1
        self._terminated = False
        self._sink_errors: list[str] = []

    @property
    def attempt(self) -> int:
        with self._state_lock:
            return self._attempt

    @property
    def seq(self) -> int:
        with self._state_lock:
            return self._seq

    @property
    def terminated(self) -> bool:
        with self._state_lock:
            return self._terminated

    @property
    def sink_errors(self) -> tuple[str, ...]:
        with self._state_lock:
            return tuple(self._sink_errors)

    def bind(
        self, *, task_id: str | None = None, run_id: str | None = None
    ) -> None:
        """在发出首条事件前绑定最终任务与运行标识。"""
        with self._state_lock:
            if self._seq > 0:
                return
            if task_id is not None and str(task_id).strip():
                self._task_id = str(task_id).strip()
            if run_id is not None:
                self._run_id = str(run_id)

    def emit(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        attempt: int | None = None,
    ) -> GenerationEvent | None:
        """生成并投递一条事件；若任务已终态则返回 None，接收器异常不向外传播。"""
        with self._deliver_lock:
            with self._state_lock:
                if self._terminated:
                    return None
                self._seq += 1
                seq = self._seq
                cur_attempt = self._attempt if attempt is None else int(attempt)
                elapsed_ms = max(
                    0, round((float(self._clock()) - self._started_mono) * 1000)
                )
                event = GenerationEvent(
                    event_version=EVENT_VERSION,
                    task_id=self._task_id,
                    run_id=self._run_id,
                    seq=seq,
                    attempt=cur_attempt,
                    stage=stage,
                    kind=kind,
                    occurred_at=_utc_isoformat(self._now_fn()),
                    elapsed_ms=elapsed_ms,
                    message=message,
                )
                if event.is_terminal:
                    self._terminated = True

            try:
                self._sink.emit(event)
            except Exception as exc:  # noqa: BLE001 - 非关键事件接收器失败不得影响主运行结论
                summary = f"seq={event.seq}: {type(exc).__name__}: {exc}"
                with self._state_lock:
                    self._sink_errors.append(summary)
                logger.warning("事件接收器异常已隔离（%s）", summary)
            return event

    def stage_started(
        self,
        stage: str,
        message: str | None = None,
        *,
        attempt: int | None = None,
    ) -> GenerationEvent | None:
        if stage in TERMINAL_STAGES:
            raise ValueError(f"终态阶段 {stage} 必须通过 complete()/fail() 发布")
        text = (
            message
            if message is not None
            else DEFAULT_STAGE_MESSAGES.get(stage, stage)
        )
        return self.emit(stage, KIND_STAGE_STARTED, text, attempt=attempt)

    def retry_started(
        self, stage: str, message: str | None = None
    ) -> GenerationEvent | None:
        """原子递增 attempt 并发布重试开始事件。"""
        if stage in TERMINAL_STAGES:
            raise ValueError(f"终态阶段 {stage} 不能作为重试起始阶段")
        with self._deliver_lock:
            with self._state_lock:
                if self._terminated:
                    return None
                self._attempt += 1
                next_attempt = self._attempt
            text = (
                message
                if message is not None
                else f"第 {next_attempt} 次尝试：{DEFAULT_STAGE_MESSAGES.get(stage, stage)}"
            )
            return self.emit(
                stage, KIND_RETRY_STARTED, text, attempt=next_attempt
            )

    def complete(
        self, message: str = DEFAULT_STAGE_MESSAGES[STAGE_DONE]
    ) -> GenerationEvent | None:
        return self.emit(STAGE_DONE, KIND_TASK_COMPLETED, message)

    def fail(
        self, message: str = DEFAULT_STAGE_MESSAGES[STAGE_ERROR]
    ) -> GenerationEvent | None:
        return self.emit(STAGE_ERROR, KIND_TASK_FAILED, message)


__all__ = [
    "DEFAULT_STAGE_MESSAGES",
    "EVENT_VERSION",
    "EventSink",
    "GenerationEvent",
    "InMemoryEventSink",
    "KIND_RETRY_STARTED",
    "KIND_STAGE_COMPLETED",
    "KIND_STAGE_STARTED",
    "KIND_TASK_COMPLETED",
    "KIND_TASK_FAILED",
    "NullEventSink",
    "STAGE_DONE",
    "STAGE_ERROR",
    "STAGE_EVALUATING",
    "STAGE_NORMALIZING",
    "STAGE_PARSING",
    "STAGE_QUEUED",
    "STAGE_RENDERING",
    "STAGE_SIMULATING",
    "TERMINAL_STAGES",
    "TaskEventEmitter",
    "TaskEventGate",
    "VALID_EVENT_KINDS",
    "VALID_STAGES",
]
