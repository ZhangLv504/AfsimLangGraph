"""生成任务调度：有界线程池 + 应用事件进度 + 完成后入库（S5-3 拆分后的执行管理与兼容入口）。

正常任务通过应用层事件适配器（`TaskEventAdapter`）消费 `GenerationService` 主动
发布的结构化阶段事件，驱动 `queued → parsing → normalizing → rendering →
simulating → evaluating → done/error`；旧式 `_deploy` 替身或显式回退时保留
`_RunWatcher` 作为兼容机制，同一任务只启用一个进度源，避免重复推送。

职责拆分：任务状态模型见 `task_state`，进度适配与观察器见 `task_progress`，
持久化协调见 `task_persistence`；本模块保留 `TaskRegistry` 执行管理及全部既有
公开/私有导出与 monkeypatch 缝隙，外部调用与既有单测无需改动。

并发口径：本地 Ollama 与 `mission.exe` 都吃 CPU/显存，默认 `max_workers=1`
串行排队，可用 `AFSIM_WEB_MAX_WORKERS` 调整。
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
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
from afsim_lg.web import task_persistence as _task_persistence
from afsim_lg.web import task_progress as _task_progress
from afsim_lg.web.schemas import GenerateRequest, SaveStatus
from afsim_lg.web.task_progress import (
    WATCH_INTERVAL_SEC,
    TaskEventAdapter,
    _RunWatcher,
    _stop_heartbeat_safely,
    _supports_event_sink,
)
from afsim_lg.web.task_state import (
    DEFAULT_HEARTBEAT_INTERVAL_SEC,
    DEFAULT_HEARTBEAT_TIMEOUT_SEC,
    MAX_TASK_EVENTS,
    STAGE_MESSAGES,
    STAGE_PROGRESS,
    SaveOutcome,
    TaskState,
    _now_text,
    _result_message,
)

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


def _stop_watcher_safely(watcher: _RunWatcher | None) -> None:
    """安全停止兼容文件观察器，避免清理异常掩盖原始异常或阻断终态发布。"""
    _task_progress._stop_watcher_safely(watcher, logger_obj=logger)


def _diagnosis_to_snapshot(
    diag: RecoveryDiagnosis, record: PersistedTaskRecord | None = None
) -> dict:
    return _task_persistence._diagnosis_to_snapshot(diag, record)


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
        store = _task_persistence.recovery_store(
            self.db_url, db_error_message, store_cls=SqlTaskRecoveryStore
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
        return _task_persistence.memory_task_records(
            states, worker_id=self.worker_id
        )

    def build_metrics_baseline(
        self,
        *,
        limit: int = 200,
        legacy_fixtures_dir: Path | None = None,
        include_builtin_legacy_probe: bool = True,
        db_error_message: str = "",
    ) -> MetricsBaselineReport:
        store = _task_persistence.recovery_store(
            self.db_url, db_error_message, store_cls=SqlTaskRecoveryStore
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
        return _task_persistence.persist_scenario(
            db_url=self.db_url,
            runs_dir=self.runs_dir,
            state=state,
            payload_from_run_fn=payload_from_run,
            session_scope_fn=session_scope,
            upsert_scenario_fn=upsert_scenario,
        )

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
        _task_persistence.persist_task(
            db_url=self.db_url,
            state=state,
            worker_id=self.worker_id,
            request_json=request_json,
            result_summary_json=result_summary_json,
            touch_heartbeat=touch_heartbeat,
            raise_on_error=raise_on_error,
            session_scope_fn=session_scope,
            save_task_fn=save_task,
        )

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
