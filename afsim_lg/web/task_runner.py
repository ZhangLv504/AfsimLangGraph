"""生成任务调度：有界线程池 + 应用事件进度 + 完成后入库。

正常任务通过应用层事件适配器（`TaskEventAdapter`）消费 `GenerationService` 主动
发布的结构化阶段事件，驱动 `queued → parsing → normalizing → rendering →
simulating → evaluating → done/error`；旧式 `_deploy` 替身或显式回退时保留
`_RunWatcher` 作为兼容机制，同一任务只启用一个进度源，避免重复推送。

并发口径：本地 Ollama 与 `mission.exe` 都吃 CPU/显存，默认 `max_workers=1`
串行排队，可用 `AFSIM_WEB_MAX_WORKERS` 调整。
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from afsim_lg.application.formats import run_prefix_for, supports_customer_override
from afsim_lg.application.generation import GenerationService, generate
from afsim_lg.application.manifest import ManifestPublishError
from afsim_lg.application.requests import GenerationRequest, resolve_customer_path
from afsim_lg.application.runs import new_run_id, reserve_run_dir
from afsim_lg.config import get_settings
from afsim_lg.db.engine import configured_url, session_scope
from afsim_lg.db.repository import payload_from_run, save_task, upsert_scenario
from afsim_lg.ports.events import (
    EventSink,
    GenerationEvent,
    NullEventSink,
    TaskEventGate,
)
from afsim_lg.web.schemas import GenerateRequest, SaveStatus

# 阶段顺序即进度单调的来源；done/error 是终态
STAGE_PROGRESS: dict[str, int] = {
    "queued": 0,
    "parsing": 6,
    "normalizing": 22,
    "rendering": 42,
    "simulating": 62,
    "evaluating": 86,
    "done": 100,
    "error": 100,
}
STAGE_MESSAGES: dict[str, str] = {
    "queued": "排队等待执行",
    "parsing": "解析需求事实与能力边界",
    "normalizing": "归一化部署态并做静态检查",
    "rendering": "渲染 AFSIM 工程文件",
    "simulating": "mission.exe 仿真执行中",
    "evaluating": "汇总验收证据与仿真事件",
    "done": "任务完成",
    "error": "任务失败",
}
# 轮询间隔：太密会拖慢仿真的磁盘 IO，太疏则进度迟滞
WATCH_INTERVAL_SEC = 0.4

logger = logging.getLogger(__name__)


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class SaveOutcome:
    """方案事务的最终结果。只有可读取的报告才可提示补同步。"""

    status: SaveStatus
    scenario_id: int | None = None
    can_sync: bool = False

    def __post_init__(self) -> None:
        if self.status == "saved":
            if self.scenario_id is None or self.scenario_id <= 0:
                raise ValueError("入库成功需要有效的方案 ID")
        elif self.scenario_id is not None:
            raise ValueError("未入库不能关联方案 ID")

    def message(self) -> str:
        """返回可供用户操作的保存提示，不暴露连接参数。"""
        if self.status == "saved":
            return "报告已入库"
        if self.status == "disabled":
            return "未启用数据库，报告未入库"
        if self.can_sync:
            return "报告未入库，数据库恢复后可点击「同步本地库」"
        return "报告未入库，请检查运行目录"


def _result_message(status: str | None, deliverable: bool | None) -> str:
    if deliverable is True:
        return "已降级交付" if status == "degraded" else "已交付"
    if status == "unsupported":
        return "请求超出支持范围，未交付"
    return "未交付" if deliverable is False else "任务完成，交付结果未知"


@dataclass
class TaskState:
    """一个生成任务的全部可观测状态。"""

    task_id: str
    requirement: str
    chain: str
    mode: str
    run_id: str
    format: str = "single"
    fallback_to_laydown: bool = True
    stage: str = "queued"
    progress: int = 0
    message: str = STAGE_MESSAGES["queued"]
    error: str | None = None
    scenario_id: int | None = None
    db_saved: bool = False
    result_status: str | None = None
    deliverable: bool | None = None
    save_status: SaveStatus | None = None
    finished: bool = False
    created_at: str = field(default_factory=_now_text)
    events: list[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def push(
        self,
        stage: str,
        message: str | None = None,
        *,
        error: str | None = None,
        force: bool = False,
    ) -> dict:
        """推进阶段并记录一条事件；进度只增不减（除非 force）。"""
        with self.lock:
            if self.finished:
                return {}
            target = STAGE_PROGRESS.get(stage, self.progress)
            if not force:
                # 观察线程可能比主线程晚一拍，回退阶段只会让用户困惑
                if target < self.progress and stage not in {"error", "done"}:
                    return {}
            self.stage = stage
            self.progress = target if not force else max(target, self.progress)
            if message is not None:
                self.message = message
            if error is not None:
                self.error = error
                self.finished = True
            if stage in {"done", "error"}:
                self.finished = True
            # 观察线程每 0.4 秒都会重推同一阶段：状态未变时不重复入队
            if (
                self.events
                and self.events[-1]["stage"] == self.stage
                and self.events[-1]["message"] == self.message
            ):
                return {}
            return self._publish_locked()

    def _fields_locked(self) -> dict:
        return {
            "task_id": self.task_id,
            "stage": self.stage,
            "progress": self.progress,
            "message": self.message,
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "error": self.error,
            "db_saved": self.db_saved,
            "save_status": self.save_status,
            "result_status": self.result_status,
            "deliverable": self.deliverable,
        }

    def _publish_locked(self) -> dict:
        event = {**self._fields_locked(), "timestamp": _now_text()}
        self.events.append(event)
        return event

    def finish(self, scenario_id: int | None, db_saved: bool) -> None:
        """兼容只有入库标志的旧调用，交付结论保留为未知。"""
        saved = db_saved and scenario_id is not None and scenario_id > 0
        self.complete({}, SaveOutcome("saved", scenario_id) if saved else SaveOutcome("failed"))

    def complete(self, report: dict, outcome: SaveOutcome) -> None:
        """一次性发布报告、保存状态与终态事件，避免快照和 SSE 读到不同结果。"""
        with self.lock:
            if self.finished:
                return
            self.result_status = report.get("status")
            value = report.get("deliverable")
            self.deliverable = value if isinstance(value, bool) else None
            self.scenario_id = outcome.scenario_id
            self.save_status = outcome.status
            self.db_saved = outcome.status == "saved"
            self.message = f"{_result_message(self.result_status, self.deliverable)}，{outcome.message()}"
            self.stage = "done"
            self.progress = STAGE_PROGRESS["done"]
            self.finished = True
            self._publish_locked()

    def snapshot(self, since: int = 0) -> tuple[list[dict], bool]:
        """取 `since` 之后的事件与是否已结束。"""
        with self.lock:
            return list(self.events[since:]), self.finished

    def as_dict(self) -> dict:
        with self.lock:
            return {
                **self._fields_locked(),
                "requirement": self.requirement,
                "chain": self.chain,
                "mode": self.mode,
                "format": self.format,
                "fallback_to_laydown": self.fallback_to_laydown,
                "finished": self.finished,
                "created_at": self.created_at,
            }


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


def _stop_watcher_safely(watcher: _RunWatcher | None) -> None:
    """安全停止兼容文件观察器，避免清理异常掩盖原始异常或阻断终态发布。"""
    if watcher is None:
        return
    try:
        watcher.stop()
    except Exception as exc:  # noqa: BLE001 - 清理异常不得掩盖主异常或阻断终态
        logger.warning("停止兼容观察器失败（已忽略）：%s: %s", type(exc).__name__, exc)


class TaskSubmissionError(RuntimeError):
    """运行目录分配或任务入队失败，错误摘要可直接提供给客户端。"""


class TaskRegistry:
    """进程内任务表：提交、观测与优雅关闭。"""

    def __init__(
        self,
        *,
        max_workers: int = 1,
        db_url: str | None = None,
        runs_dir: Path | None = None,
        generation_service: GenerationService | None = None,
        progress_source: Literal["events", "watcher"] = "events",
    ) -> None:
        if progress_source not in {"events", "watcher"}:
            raise ValueError(f"未知 progress_source：{progress_source}")
        self.max_workers = max(1, int(max_workers))
        self.db_url = configured_url(db_url)
        self.runs_dir = Path(runs_dir) if runs_dir else get_settings().runs_dir
        self._generation_service = generation_service
        self._progress_source: Literal["events", "watcher"] = progress_source
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="afsim-web"
        )
        self._tasks: dict[str, TaskState] = {}
        self._lock = threading.Lock()

    # -- 查询 ------------------------------------------------------------- #
    def get(self, task_id: str) -> TaskState | None:
        with self._lock:
            return self._tasks.get(task_id)

    def list_tasks(self, limit: int = 20) -> list[dict]:
        with self._lock:
            states = list(self._tasks.values())
        states.sort(key=lambda item: item.created_at, reverse=True)
        return [item.as_dict() for item in states[:limit]]

    # -- 提交 ------------------------------------------------------------- #
    def submit(self, request: GenerateRequest) -> TaskState:
        """登记任务并交给线程池；`run_id` 在此确定，便于前端提前展示目录名。"""
        task_id = uuid.uuid4().hex[:12]
        prefix = run_prefix_for(request.format, request.mode)
        try:
            run_dir = reserve_run_dir(self.runs_dir, new_run_id(prefix))
        except OSError as exc:
            raise TaskSubmissionError("无法分配运行目录，请检查工作区或稍后重试") from exc
        state = TaskState(
            task_id=task_id,
            requirement=request.requirement,
            chain=request.format,
            mode=request.mode,
            run_id=run_dir.name,
            format=request.format,
            fallback_to_laydown=request.fallback_to_laydown,
        )
        with self._lock:
            self._tasks[task_id] = state
        self._persist_task(state)
        state.push("queued", STAGE_MESSAGES["queued"])
        try:
            self._executor.submit(self._execute, state, request)
        except RuntimeError as exc:
            message = "任务未能入队，请稍后重试"
            state.push("error", message, error=message, force=True)
            self._persist_task(state)
            try:
                # 只撤销这次的空目录占用，已有诊断文件时保留现场。
                run_dir.rmdir()
            except OSError:
                pass
            raise TaskSubmissionError(message) from exc
        return state

    # -- 执行 ------------------------------------------------------------- #
    def _use_application_events(self) -> bool:
        if self._progress_source != "events":
            return False
        if not _supports_event_sink(self._deploy):
            return False
        if self._generation_service is not None and not _supports_event_sink(
            self._generation_service.generate
        ):
            return False
        return True

    def _execute(self, state: TaskState, request: GenerateRequest) -> None:
        watcher: _RunWatcher | None = None
        try:
            run_dir = self.runs_dir / state.run_id
            use_events = self._use_application_events()
            if use_events:
                adapter = TaskEventAdapter(state, defer_terminal=True)
                report = self._deploy(
                    request,
                    state.run_id,
                    task_id=state.task_id,
                    event_sink=adapter,
                )
            else:
                watcher = _RunWatcher(state, run_dir)
                state.push("parsing", STAGE_MESSAGES["parsing"])
                watcher.start()
                report = self._deploy(request, state.run_id)
            if not isinstance(report, dict) or not isinstance(report.get("status"), str):
                raise ValueError("未返回有效的生成报告")
        except Exception as exc:  # noqa: BLE001 - 任意异常都要转成任务错误事件
            _stop_watcher_safely(watcher)
            message = f"执行中断，交付结果未知（{type(exc).__name__}）"
            if isinstance(exc, ManifestPublishError):
                message = "报告发布失败，交付结果未确认，请检查运行目录"
            state.push("error", message, error=message, force=True)
            self._persist_task(state)
            return
        if watcher is not None:
            _stop_watcher_safely(watcher)
            state.push("evaluating", STAGE_MESSAGES["evaluating"])
        try:
            outcome = self._persist_scenario(state)
            state.complete(report, outcome)
        except Exception as exc:  # noqa: BLE001 - 收尾异常必须显式收敛为 error 终态
            message = f"执行中断，交付结果未知（{type(exc).__name__}）"
            state.push("error", message, error=message, force=True)
        self._persist_task(state)

    def _deploy(
        self,
        request: GenerateRequest,
        run_id: str,
        *,
        task_id: str | None = None,
        event_sink: EventSink | None = None,
    ) -> dict:
        """按正交 mode × format 分派生成；与 CLI 保持同一应用服务口径。"""
        settings = get_settings()
        customer_path: Path | None = None
        if supports_customer_override(request.format) and request.customer_override:
            customer_path = resolve_customer_path(
                request.customer_override, settings.project_root
            )
        app_request = GenerationRequest(
            requirement=request.requirement,
            run_id=run_id,
            mode=request.mode,
            output_format=request.format,
            customer_path=customer_path,
            root=settings.project_root,
            runs_dir=self.runs_dir,
            fallback_to_laydown=request.fallback_to_laydown,
            task_id=task_id,
        )
        sink: EventSink = event_sink if event_sink is not None else NullEventSink()
        if self._generation_service is not None:
            if _supports_event_sink(self._generation_service.generate):
                return self._generation_service.generate(
                    app_request, event_sink=sink
                ).to_report_dict()
            return self._generation_service.generate(app_request).to_report_dict()
        return generate(app_request, event_sink=sink).to_report_dict()

    # -- 入库 ------------------------------------------------------------- #
    def _persist_scenario(self, state: TaskState) -> SaveOutcome:
        """只有事务已提交且获得有效 ID 时，方案才可被前端打开。"""
        if not self.db_url:
            return SaveOutcome("disabled")
        payload = None
        try:
            run_dir = self.runs_dir / state.run_id
            payload = payload_from_run(run_dir, mode=state.mode, output_format=state.format)
            if payload is None:
                return SaveOutcome("failed")
            with session_scope(self.db_url) as session:
                scenario = upsert_scenario(session, payload)
                outcome = SaveOutcome("saved", int(scenario.id))
            return outcome
        except Exception:  # noqa: BLE001 - 保存失败不改变生成报告的交付结论
            return SaveOutcome("failed", can_sync=payload is not None)

    def _persist_task(self, state: TaskState) -> None:
        """任务行落库；失败静默，内存任务表始终可用。"""
        if not self.db_url:
            return
        try:
            with session_scope(self.db_url) as session:
                save_task(
                    session,
                    state.task_id,
                    stage=state.stage,
                    progress=state.progress,
                    message=state.message,
                    scenario_id=state.scenario_id,
                    error_message=state.error,
                )
        except Exception:  # noqa: BLE001 - 任务表只是审计副本
            return

    # -- 生命周期 --------------------------------------------------------- #
    def shutdown(self, wait: bool = False) -> None:
        """关闭线程池；默认不等待正在跑的仿真，交给进程退出处理。"""
        self._executor.shutdown(wait=wait, cancel_futures=False)


def wait_for(state: TaskState, timeout: float = 0.0) -> bool:
    """测试辅助：等待任务结束（timeout<=0 表示一直等到结束）。"""
    deadline = time.monotonic() + timeout if timeout > 0 else None
    while not state.finished:
        if deadline is not None and time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True
