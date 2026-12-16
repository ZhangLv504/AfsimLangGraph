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
import os
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from afsim_lg.application.formats import run_prefix_for, supports_customer_override
from afsim_lg.application.generation import GenerationService, generate
from afsim_lg.application.manifest import ManifestPublishError
from afsim_lg.application.metrics import (
    _merge_terminal_memory_record,
    collect_baseline_metrics,
    current_baseline_group,
    diagnose_run,
    write_task_metrics,
)
from afsim_lg.application.recovery import (
    LivenessProbe,
    TaskRecoveryService,
    is_local_pid_alive,
    parse_worker_id,
)
from afsim_lg.application.requests import GenerationRequest, resolve_customer_path
from afsim_lg.application.runs import new_run_id, reserve_run_dir
from afsim_lg.config import get_settings
from afsim_lg.db.engine import configured_url, session_scope
from afsim_lg.db.models import utcnow
from afsim_lg.db.recovery import SqlTaskRecoveryStore
from afsim_lg.db.repository import payload_from_run, save_task, upsert_scenario
from afsim_lg.ports.events import (
    EventSink,
    GenerationEvent,
    NullEventSink,
    TaskEventGate,
)
from afsim_lg.ports.metrics import MetricsBaselineReport, RunDiagnostics, StartupKind
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryDiagnosis,
    RecoveryUnavailable,
    WorkerLiveness,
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
DEFAULT_HEARTBEAT_INTERVAL_SEC = 5.0
DEFAULT_HEARTBEAT_TIMEOUT_SEC = 30.0
# 单个任务事件列表的安全上限：正常任务只有十余个阶段事件，超限时仅保留最新事件
MAX_TASK_EVENTS = 200

logger = logging.getLogger(__name__)

_ACTIVE_WORKERS_LOCK = threading.Lock()
_ACTIVE_WORKERS: set[str] = set()
# 本进程内各 worker 标识仍在执行（含已入队未开始）的任务；`shutdown(wait=False)`
# 后线程仍会继续跑完，存活判定必须以实际执行中的任务为准，而非注册表。
_RUNNING_TASKS: dict[str, set[str]] = {}


def _mark_running(worker_id: str, task_id: str) -> None:
    with _ACTIVE_WORKERS_LOCK:
        _RUNNING_TASKS.setdefault(worker_id, set()).add(task_id)


def _unmark_running(worker_id: str, task_id: str) -> None:
    with _ACTIVE_WORKERS_LOCK:
        running = _RUNNING_TASKS.get(worker_id)
        if running is None:
            return
        running.discard(task_id)
        if not running:
            _RUNNING_TASKS.pop(worker_id, None)


def _local_worker_alive(worker_id: str) -> bool:
    with _ACTIVE_WORKERS_LOCK:
        return worker_id in _ACTIVE_WORKERS or bool(_RUNNING_TASKS.get(worker_id))


def _default_worker_id() -> str:
    host = socket.gethostname().replace(":", "_") or "localhost"
    return f"{host}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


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
    # 已裁剪掉的事件条数：SSE 游标是绝对事件序号，裁剪后需用偏移量换算本地下标
    _event_offset: int = field(default=0, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    parent_task_id: str | None = field(default=None, repr=False)
    customer_override: str | None = field(default=None, repr=False)
    submitted_mono: float = field(default_factory=time.monotonic, repr=False)
    started_mono: float | None = field(default=None, repr=False)
    queue_ms: float | None = field(default=None, repr=False)
    exec_ms: float | None = field(default=None, repr=False)
    save_ms: float | None = field(default=None, repr=False)
    startup_kind: StartupKind = field(default="unknown", repr=False)
    concurrency: int | None = field(default=None, repr=False)
    created_at_utc: datetime = field(default_factory=utcnow, repr=False)
    started_at_utc: datetime | None = field(default=None, repr=False)
    exec_finished_at_utc: datetime | None = field(default=None, repr=False)
    finished_at_utc: datetime | None = field(default=None, repr=False)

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
                if self.finished_at_utc is None:
                    self.finished_at_utc = utcnow()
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

    def _trim_events_locked(self) -> None:
        overflow = len(self.events) - MAX_TASK_EVENTS
        if overflow > 0:
            del self.events[:overflow]
            self._event_offset += overflow

    def _publish_locked(self) -> dict:
        event = {**self._fields_locked(), "timestamp": _now_text()}
        self.events.append(event)
        self._trim_events_locked()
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
            if self.finished_at_utc is None:
                self.finished_at_utc = utcnow()
            self._publish_locked()

    def snapshot(self, since: int = 0) -> tuple[list[dict], bool]:
        """取 `since` 之后的事件与是否已结束（`since` 为绝对事件序号）。"""
        with self.lock:
            local_start = max(0, since - self._event_offset)
            return list(self.events[local_start:]), self.finished

    def snapshot_with_cursor(self, since: int = 0) -> tuple[list[dict], bool, int]:
        """取 `since` 之后的未读事件并返回下一游标，裁剪后仍保持绝对序号连续。"""
        with self.lock:
            local_start = max(0, since - self._event_offset)
            events = list(self.events[local_start:])
            return events, self.finished, self._event_offset + len(self.events)

    def apply_persisted(self, record: PersistedTaskRecord) -> None:
        """人工补偿提交后把数据库投影同步到内存任务表、快照与 SSE 终态事件。

        终态只发布一次：若最后一条已是终态事件则原位替换，避免重放时读到两个终态。
        """
        with self.lock:
            target_stage = record.stage
            target_progress = max(0, min(100, int(record.progress)))
            target_message = record.message
            target_error = record.error_message
            target_scenario_id = record.scenario_id
            target_result_status = record.result_status
            target_deliverable = record.deliverable
            target_save_status = (
                record.save_status  # type: ignore[assignment]
                if record.save_status in {"saved", "disabled", "failed"}
                else None
            )
            target_db_saved = target_save_status == "saved" and record.scenario_id is not None
            terminal = target_stage in {"done", "error"}
            target_finished = self.finished or terminal
            if (
                self.stage == target_stage
                and self.progress == target_progress
                and self.message == target_message
                and self.error == target_error
                and self.scenario_id == target_scenario_id
                and self.result_status == target_result_status
                and self.deliverable == target_deliverable
                and self.save_status == target_save_status
                and self.db_saved == target_db_saved
                and self.finished == target_finished
            ):
                return
            self.stage = target_stage
            self.progress = target_progress
            self.message = target_message
            self.error = target_error
            self.scenario_id = target_scenario_id
            self.result_status = target_result_status
            self.deliverable = target_deliverable
            self.save_status = target_save_status
            self.db_saved = target_db_saved
            self.finished = target_finished
            if terminal:
                self.finished_at_utc = (
                    record.finished_at or self.finished_at_utc or utcnow()
                )
            event = {**self._fields_locked(), "timestamp": _now_text()}
            if terminal and self.events and self.events[-1]["stage"] in {"done", "error"}:
                self.events[-1] = event
            else:
                self.events.append(event)
            self._trim_events_locked()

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


def _stop_heartbeat_safely(
    stop_event: threading.Event, thread: threading.Thread | None
) -> None:
    stop_event.set()
    if thread is not None and thread.is_alive():
        try:
            thread.join(timeout=1.5)
        except Exception:  # noqa: BLE001 - 清理心跳线程失败不得掩盖主流程
            return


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
        worker_id: str | None = None,
        heartbeat_interval_sec: float = DEFAULT_HEARTBEAT_INTERVAL_SEC,
        heartbeat_timeout_sec: float = DEFAULT_HEARTBEAT_TIMEOUT_SEC,
        worker_liveness: LivenessProbe | None = None,
        max_retained_tasks: int | None = None,
    ) -> None:
        if progress_source not in {"events", "watcher"}:
            raise ValueError(f"未知 progress_source：{progress_source}")
        self.max_workers = max(1, int(max_workers))
        self.max_retained_tasks = max(
            1,
            int(
                max_retained_tasks
                if max_retained_tasks is not None
                else get_settings().web_max_retained_tasks
            ),
        )
        self.db_url = configured_url(db_url)
        self.runs_dir = Path(runs_dir) if runs_dir else get_settings().runs_dir
        self._generation_service = generation_service
        self._progress_source: Literal["events", "watcher"] = progress_source
        self.worker_id = (worker_id or "").strip() or _default_worker_id()
        self._heartbeat_interval_sec = max(0.0, float(heartbeat_interval_sec))
        self._heartbeat_timeout_sec = max(0.0, float(heartbeat_timeout_sec))
        self._worker_liveness = worker_liveness
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="afsim-web"
        )
        self._tasks: dict[str, TaskState] = {}
        self._lock = threading.Lock()
        self._executed_count = 0
        self._active_exec_count = 0
        self._baseline_group = current_baseline_group(max_workers=self.max_workers)
        with _ACTIVE_WORKERS_LOCK:
            _ACTIVE_WORKERS.add(self.worker_id)

    # -- 查询与恢复 ------------------------------------------------------- #
    def _probe_worker_liveness(
        self, worker_id: str | None, last_heartbeat_at: datetime | None
    ) -> tuple[WorkerLiveness, bool]:
        if self._worker_liveness is not None:
            return self._worker_liveness(worker_id, last_heartbeat_at)
        if worker_id == self.worker_id:
            return ("alive", True) if _local_worker_alive(worker_id) else ("dead", False)
        parsed = parse_worker_id(worker_id)
        if parsed is None:
            return "unknown", False
        host, pid, _token = parsed
        local_host = socket.gethostname().replace(":", "_") or "localhost"
        if host != local_host:
            return "unknown", False
        if pid == os.getpid():
            return ("alive" if _local_worker_alive(worker_id) else "dead"), False
        alive = is_local_pid_alive(pid)
        if alive is False:
            return "dead", False
        if alive is None:
            return "unknown", False
        if last_heartbeat_at is not None and self._heartbeat_timeout_sec > 0:
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            if (now_utc - last_heartbeat_at).total_seconds() > self._heartbeat_timeout_sec:
                return "unknown", False
        return "alive", False

    def _submit_rerun(
        self, req_payload: dict, parent_task_id: str, new_task_id: str
    ) -> tuple[str, str]:
        gen_req = GenerateRequest.model_validate(req_payload)
        state = self.submit(
            gen_req,
            parent_task_id=parent_task_id,
            task_id=new_task_id,
            require_persist=bool(self.db_url),
        )
        return state.task_id, state.run_id

    def _apply_recovered_record(self, record: PersistedTaskRecord) -> None:
        state = self.get(record.task_id)
        if state is not None:
            state.apply_persisted(record)
            if state.finished:
                self._prune_finished_tasks()

    def build_recovery_service(
        self, *, db_error_message: str = ""
    ) -> TaskRecoveryService:
        store = (
            SqlTaskRecoveryStore(self.db_url)
            if self.db_url and not db_error_message
            else None
        )
        return TaskRecoveryService(
            store=store,
            runs_dir=self.runs_dir,
            liveness_probe=self._probe_worker_liveness,
            rerun_submitter=self._submit_rerun,
            db_error_message=db_error_message,
            on_task_updated=self._apply_recovered_record,
            worker_id=self.worker_id,
        )

    def _memory_task_records(self) -> list[PersistedTaskRecord]:
        with self._lock:
            states = list(self._tasks.values())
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
                        worker_id=self.worker_id,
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

    def build_metrics_baseline(
        self,
        *,
        limit: int = 200,
        legacy_fixtures_dir: Path | None = None,
        include_builtin_legacy_probe: bool = True,
        db_error_message: str = "",
    ) -> MetricsBaselineReport:
        store = (
            SqlTaskRecoveryStore(self.db_url)
            if self.db_url and not db_error_message
            else None
        )
        return collect_baseline_metrics(
            self.runs_dir,
            store=store,
            memory_records=self._memory_task_records(),
            limit=limit,
            legacy_fixtures_dir=legacy_fixtures_dir,
            include_builtin_legacy_probe=include_builtin_legacy_probe,
            db_error_message=db_error_message,
            liveness_probe=self._probe_worker_liveness,
        )

    def diagnose_run(
        self,
        run_id: str,
        *,
        scenario_id: int | None = None,
        scenario: LinkedScenarioSummary | None = None,
    ) -> RunDiagnostics:
        record: PersistedTaskRecord | None = None
        recovery: RecoveryDiagnosis | None = None
        resolved_scenario = scenario
        if self.db_url:
            try:
                store = SqlTaskRecoveryStore(self.db_url)
                if resolved_scenario is None:
                    resolved_scenario = store.find_scenario_by_run_id(run_id)
                if resolved_scenario is None and scenario_id is not None:
                    cand = store.find_scenario_by_id(scenario_id)
                    if cand is not None and cand.run_id == run_id:
                        resolved_scenario = cand
                matching = store.find_tasks_by_run_id(run_id)
                eff_sid = (
                    scenario_id
                    if scenario_id is not None
                    else (
                        resolved_scenario.scenario_id
                        if resolved_scenario is not None
                        else None
                    )
                )
                if not matching and eff_sid is not None:
                    matching = store.find_tasks_by_scenario_id(eff_sid)
                if matching:
                    record = max(
                        matching, key=lambda r: (r.created_at, r.state_version)
                    )
                    recovery = self.build_recovery_service().diagnose_task(
                        record.task_id
                    )
            except Exception:  # noqa: BLE001 - 断库时仍可只读诊断本地运行目录
                pass

        mem_records = self._memory_task_records()
        is_active_in_memory = False
        if record is not None and record.stage in ACTIVE_TASK_STAGES:
            for mem_rec in mem_records:
                if mem_rec.task_id == record.task_id:
                    if mem_rec.stage in ACTIVE_TASK_STAGES:
                        is_active_in_memory = True
                        record = replace(
                            record, stage=mem_rec.stage, progress=mem_rec.progress
                        )
                    else:
                        record = _merge_terminal_memory_record(record, mem_rec)
                    break
        if record is None:
            mem_matches = [
                rec for rec in mem_records if rec.run_id == run_id
            ]
            if mem_matches:
                record = max(
                    mem_matches, key=lambda r: (r.created_at, r.state_version)
                )
                is_active_in_memory = record.stage in ACTIVE_TASK_STAGES

        return diagnose_run(
            self.runs_dir,
            run_id,
            record=record,
            recovery=recovery,
            scenario_id=scenario_id,
            scenario=resolved_scenario,
            liveness_probe=self._probe_worker_liveness,
            is_active_in_memory=is_active_in_memory,
        )

    def get(self, task_id: str) -> TaskState | None:
        with self._lock:
            return self._tasks.get(task_id)

    def memory_task_count(self) -> int:
        """当前进程内保留的任务状态数量（含未结束任务）。"""
        with self._lock:
            return len(self._tasks)

    def _prune_finished_tasks(self) -> int:
        """超过保留上限时只淘汰最旧的终态任务（done/error）。

        排队中/执行中任务永不淘汰；被淘汰任务的持久化数据库记录与运行目录不受影响。
        只从注册表移除引用而不清空其事件列表，避免打断仍持有该状态对象的在途 SSE
        流（终态事件与后续事件仍可由该对象读出）。

        Returns:
            本次淘汰的任务数量。
        """
        with self._lock:
            with _ACTIVE_WORKERS_LOCK:
                running_ids = {
                    tid for tids in _RUNNING_TASKS.values() for tid in tids
                }
            terminal: list[tuple[tuple, str, TaskState]] = []
            for task_id, state in self._tasks.items():
                if task_id in running_ids:
                    continue
                with state.lock:
                    if not state.finished or state.stage not in {"done", "error"}:
                        continue
                    order_key = (
                        state.finished_at_utc or state.created_at_utc,
                        state.created_at_utc,
                        task_id,
                    )
                terminal.append((order_key, task_id, state))
            excess = len(terminal) - self.max_retained_tasks
            if excess <= 0:
                return 0
            terminal.sort(key=lambda item: item[0])
            evicted = 0
            for _, task_id, _state in terminal[:excess]:
                if self._tasks.pop(task_id, None) is not None:
                    evicted += 1
            return evicted

    def get_task_snapshot(self, task_id: str) -> dict | None:
        state = self.get(task_id)
        if state is not None:
            return state.as_dict()
        if not self.db_url:
            return None
        try:
            store = SqlTaskRecoveryStore(self.db_url)
            record = store.get_task(task_id)
            if record is None:
                return None
            diag = self.build_recovery_service().diagnose_task(task_id)
            return _diagnosis_to_snapshot(diag, record)
        except Exception:  # noqa: BLE001 - 历史投影查询异常不破坏快照接口降级
            return None

    def list_tasks(self, limit: int = 20) -> list[dict]:
        with self._lock:
            states = list(self._tasks.values())
        merged: dict[str, dict] = {item.task_id: item.as_dict() for item in states}
        if self.db_url:
            try:
                store = SqlTaskRecoveryStore(self.db_url)
                service = self.build_recovery_service()
                records = {rec.task_id: rec for rec in store.list_tasks(limit=limit)}
                listing = service.list_diagnoses(limit=limit)
                if listing.db_available:
                    for diag in listing.items:
                        if diag.task_id not in merged:
                            merged[diag.task_id] = _diagnosis_to_snapshot(
                                diag, records.get(diag.task_id)
                            )
            except (RecoveryUnavailable, Exception):  # noqa: BLE001
                pass
        rows = list(merged.values())
        rows.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return rows[:limit]

    # -- 提交 ------------------------------------------------------------- #
    def submit(
        self,
        request: GenerateRequest,
        *,
        parent_task_id: str | None = None,
        task_id: str | None = None,
        require_persist: bool = False,
    ) -> TaskState:
        """登记任务并交给线程池；`run_id` 在此确定，便于前端提前展示目录名。"""
        task_id = (task_id or "").strip() or uuid.uuid4().hex[:12]
        with self._lock:
            if task_id in self._tasks:
                raise TaskSubmissionError("任务标识冲突，请稍后重试")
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
            parent_task_id=parent_task_id,
            customer_override=request.customer_override,
        )
        with self._lock:
            self._tasks[task_id] = state
        _mark_running(self.worker_id, task_id)
        if require_persist:
            try:
                state.push("queued", STAGE_MESSAGES["queued"])
                self._persist_task(
                    state,
                    request_json=request.model_dump(mode="json"),
                    touch_heartbeat=True,
                    raise_on_error=True,
                )
            except Exception as exc:
                _unmark_running(self.worker_id, task_id)
                with self._lock:
                    self._tasks.pop(task_id, None)
                try:
                    run_dir.rmdir()
                except OSError:
                    pass
                raise TaskSubmissionError(
                    f"重跑任务持久化失败，未启动执行：{type(exc).__name__}"
                ) from exc
        else:
            self._persist_task(
                state,
                request_json=request.model_dump(mode="json"),
                touch_heartbeat=True,
            )
            state.push("queued", STAGE_MESSAGES["queued"])
        try:
            self._executor.submit(self._execute, state, request)
        except RuntimeError as exc:
            _unmark_running(self.worker_id, task_id)
            message = "任务未能入队，请稍后重试"
            state.push("error", message, error=message, force=True)
            self._persist_task(state, touch_heartbeat=True)
            try:
                # 只撤销这次的空目录占用，已有诊断文件时保留现场。
                run_dir.rmdir()
            except OSError:
                pass
            raise TaskSubmissionError(message) from exc
        return state

    # -- 执行 ------------------------------------------------------------- #
    def _heartbeat_loop(
        self, state: TaskState, stop_event: threading.Event
    ) -> None:
        while not stop_event.wait(self._heartbeat_interval_sec):
            if state.finished:
                return
            self._persist_task(state, touch_heartbeat=True)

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
        with self._lock:
            self._executed_count += 1
            self._active_exec_count += 1
            state.startup_kind = "cold" if self._executed_count == 1 else "warm"
            state.concurrency = max(self._active_exec_count, 1)
        started_mono = time.monotonic()
        state.started_mono = started_mono
        state.started_at_utc = utcnow()
        state.queue_ms = max(
            0.0, round((started_mono - state.submitted_mono) * 1000.0, 2)
        )
        run_dir = self.runs_dir / state.run_id
        if run_dir.is_dir():
            write_task_metrics(
                run_dir,
                {
                    "schema_version": 1,
                    "task_id": state.task_id,
                    "run_id": state.run_id,
                    "worker_id": self.worker_id,
                    "execution_stage": "parsing",
                    "save_status": state.save_status,
                    "queue_ms": state.queue_ms,
                    "exec_ms": None,
                    "save_ms": None,
                    "startup_kind": state.startup_kind,
                    "concurrency": state.concurrency,
                    "group": asdict(self._baseline_group),
                },
            )
        try:
            self._execute_inner(state, request)
        finally:
            if state.exec_ms is None:
                state.exec_ms = max(
                    0.0, round((time.monotonic() - started_mono) * 1000.0, 2)
                )
            with self._lock:
                self._active_exec_count = max(0, self._active_exec_count - 1)
            _unmark_running(self.worker_id, state.task_id)
            self._prune_finished_tasks()
            if run_dir.is_dir():
                write_task_metrics(
                    run_dir,
                    {
                        "schema_version": 1,
                        "task_id": state.task_id,
                        "run_id": state.run_id,
                        "worker_id": self.worker_id,
                        "execution_stage": state.stage,
                        "save_status": state.save_status,
                        "queue_ms": state.queue_ms,
                        "exec_ms": state.exec_ms,
                        "save_ms": state.save_ms,
                        "startup_kind": state.startup_kind,
                        "concurrency": state.concurrency,
                        "group": asdict(self._baseline_group),
                    },
                )

    def _execute_inner(self, state: TaskState, request: GenerateRequest) -> None:
        watcher: _RunWatcher | None = None
        stop_hb = threading.Event()
        hb_thread: threading.Thread | None = None
        try:
            run_dir = self.runs_dir / state.run_id
            use_events = self._use_application_events()
            if self.db_url and self._heartbeat_interval_sec > 0:
                hb_thread = threading.Thread(
                    target=self._heartbeat_loop,
                    args=(state, stop_hb),
                    name=f"hb-{state.task_id}",
                    daemon=True,
                )
                hb_thread.start()
            if use_events:
                adapter = TaskEventAdapter(state, defer_terminal=True)
                self._persist_task(state, touch_heartbeat=True)
                report = self._deploy(
                    request,
                    state.run_id,
                    task_id=state.task_id,
                    event_sink=adapter,
                )
            else:
                watcher = _RunWatcher(state, run_dir)
                state.push("parsing", STAGE_MESSAGES["parsing"])
                self._persist_task(state, touch_heartbeat=True)
                watcher.start()
                report = self._deploy(request, state.run_id)
            if not isinstance(report, dict) or not isinstance(report.get("status"), str):
                raise ValueError("未返回有效的生成报告")
            state.exec_ms = max(
                0.0,
                round(
                    (time.monotonic() - (state.started_mono or time.monotonic()))
                    * 1000.0,
                    2,
                ),
            )
            state.exec_finished_at_utc = utcnow()
        except Exception as exc:  # noqa: BLE001 - 任意异常都要转成任务错误事件
            _stop_heartbeat_safely(stop_hb, hb_thread)
            _stop_watcher_safely(watcher)
            state.exec_finished_at_utc = utcnow()
            message = f"执行中断，交付结果未知（{type(exc).__name__}）"
            if isinstance(exc, ManifestPublishError):
                message = "报告发布失败，交付结果未确认，请检查运行目录"
            state.push("error", message, error=message, force=True)
            self._persist_task(state, touch_heartbeat=True)
            return
        _stop_heartbeat_safely(stop_hb, hb_thread)
        if watcher is not None:
            _stop_watcher_safely(watcher)
            state.push("evaluating", STAGE_MESSAGES["evaluating"])
        summary_payload = None
        try:
            save_t0 = time.monotonic()
            outcome = self._persist_scenario(state)
            if outcome.status != "disabled":
                state.save_ms = max(
                    0.0, round((time.monotonic() - save_t0) * 1000.0, 2)
                )
            state.complete(report, outcome)
            summary_payload = {
                "status": report.get("status"),
                "deliverable": state.deliverable,
                "fail_reason": report.get("fail_reason"),
                "error_code": report.get("error_code"),
                "behavior_layer": report.get("behavior_layer"),
            }
        except Exception as exc:  # noqa: BLE001 - 收尾异常必须显式收敛为 error 终态
            message = f"执行中断，交付结果未知（{type(exc).__name__}）"
            state.push("error", message, error=message, force=True)
        self._persist_task(
            state, result_summary_json=summary_payload, touch_heartbeat=True
        )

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

    def _persist_task(
        self,
        state: TaskState,
        *,
        request_json: dict | None = None,
        result_summary_json: dict | None = None,
        touch_heartbeat: bool = False,
        raise_on_error: bool = False,
    ) -> None:
        """任务行落库；默认失败静默，重跑预落库模式下可显式抛错阻断启动。"""
        if not self.db_url:
            if raise_on_error:
                raise RecoveryUnavailable("未配置数据库，无法持久化重跑子任务")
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
                    run_id=state.run_id,
                    parent_task_id=state.parent_task_id,
                    worker_id=self.worker_id,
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

    # -- 生命周期 --------------------------------------------------------- #
    def shutdown(self, wait: bool = False) -> None:
        """关闭线程池并注销本实例 worker 标识；默认不等待正在跑的仿真。

        仍在执行的任务在其线程结束前始终被判定为存活，禁止被接管或标记中断。
        """
        with _ACTIVE_WORKERS_LOCK:
            _ACTIVE_WORKERS.discard(self.worker_id)
        self._executor.shutdown(wait=wait, cancel_futures=False)


def wait_for(state: TaskState, timeout: float = 0.0) -> bool:
    """测试辅助：等待任务结束（timeout<=0 表示一直等到结束）。"""
    deadline = time.monotonic() + timeout if timeout > 0 else None
    while not state.finished:
        if deadline is not None and time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True
