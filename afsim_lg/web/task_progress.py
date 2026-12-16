"""Web 任务进度适配与兼容观察器（S5-3 从 task_runner.py 拆出，纯内部结构重构）。

职责边界：
- `TaskEventAdapter`：把应用层 `GenerationService` 结构化事件推进到 `TaskState`；
- `_RunWatcher`：旧式 `_deploy` 替身或显式回退时按产物落地轮询推进阶段；
- 事件源探测与清理辅助（`_supports_event_sink`、`_stop_watcher_safely`、
  `_stop_heartbeat_safely`）。

不包含线程池调度或数据库持久化；对外兼容导出由 `afsim_lg.web.task_runner` 负责。
"""

from __future__ import annotations

import inspect
import logging
import threading
from pathlib import Path

from afsim_lg.ports.events import GenerationEvent, TaskEventGate
from afsim_lg.web.task_state import STAGE_MESSAGES, TaskState

# 轮询间隔：太密会拖慢仿真的磁盘 IO，太疏则进度迟滞
WATCH_INTERVAL_SEC = 0.4

logger = logging.getLogger(__name__)


class _RunWatcher:
    """按产物落地顺序推进阶段的后台观察者。"""

    def __init__(self, state: TaskState, run_dir: Path) -> None:
        self.state = state
        self.run_dir = run_dir
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"watch-{state.task_id}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.wait(WATCH_INTERVAL_SEC):
            if self.state.finished:
                return
            try:
                self._tick()
            except OSError:
                continue

    def _tick(self) -> None:
        root = self.run_dir
        if (root / "laydown.json").is_file():
            self.state.push("rendering", STAGE_MESSAGES["rendering"])
        if (root / "main.txt").is_file():
            self.state.push("simulating", STAGE_MESSAGES["simulating"])
        output = root / "output"
        if output.is_dir() and any(
            path.is_file() and path.stat().st_size > 0 for path in output.glob("*.evt")
        ):
            self.state.push("evaluating", STAGE_MESSAGES["evaluating"])


class TaskEventAdapter:
    """将应用层结构化事件转换为 Web `TaskState` 阶段推进。"""

    def __init__(self, state: TaskState, *, defer_terminal: bool = False) -> None:
        self.state = state
        self.defer_terminal = defer_terminal
        self._gate = TaskEventGate(expected_task_id=state.task_id)
        self._lock = threading.Lock()
        self._received: list[GenerationEvent] = []

    @property
    def received_events(self) -> tuple[GenerationEvent, ...]:
        with self._lock:
            return tuple(self._received)

    def emit(self, event: GenerationEvent) -> None:
        with self._lock:
            if not self._gate.accept(event):
                return
            self._received.append(event)

        if event.stage == "done":
            if not self.defer_terminal:
                self.state.push("done", event.message, force=True)
            return
        if event.stage == "error":
            if not self.defer_terminal:
                self.state.push(
                    "error",
                    event.message,
                    error=event.message,
                    force=True,
                )
            return
        text = event.message or STAGE_MESSAGES.get(event.stage, "")
        self.state.push(event.stage, text, force=event.attempt > 1)


def _supports_event_sink(fn: object) -> bool:
    """检查目标生成入口是否接受 `event_sink` 关键字参数。"""
    try:
        params = inspect.signature(fn).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return "event_sink" in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


def _stop_watcher_safely(
    watcher: _RunWatcher | None,
    *,
    logger_obj: logging.Logger | None = None,
) -> None:
    """安全停止兼容文件观察器，避免清理异常掩盖原始异常或阻断终态发布。"""
    if watcher is None:
        return
    try:
        watcher.stop()
    except Exception as exc:  # noqa: BLE001 - 清理异常不得掩盖主异常或阻断终态
        (logger_obj or logger).warning(
            "停止兼容观察器失败（已忽略）：%s: %s", type(exc).__name__, exc
        )


def _stop_heartbeat_safely(
    stop_event: threading.Event, thread: threading.Thread | None
) -> None:
    stop_event.set()
    if thread is not None and thread.is_alive():
        try:
            thread.join(timeout=1.5)
        except Exception:  # noqa: BLE001 - 清理心跳线程失败不得掩盖主流程
            return


__all__ = [
    "TaskEventAdapter",
    "WATCH_INTERVAL_SEC",
    "_RunWatcher",
    "_stop_heartbeat_safely",
    "_stop_watcher_safely",
    "_supports_event_sink",
]
