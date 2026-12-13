"""任务重启诊断与人工补偿应用服务（按 §8.2 只读核对，严禁自动覆盖或双执行）。"""

from __future__ import annotations

import ctypes
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from afsim_lg.contract import manifest_schema_version
from afsim_lg.ports.metrics import read_sidecar_execution_stage
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    CompensationResult,
    DELIVERABLE_STATUSES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryAction,
    RecoveryConflict,
    RecoveryDiagnosis,
    RecoveryListResult,
    RecoveryNotFound,
    RecoveryUnavailable,
    RecoveryValidationError,
    RunArtifactReport,
    TaskRecoveryStore,
    WorkerLiveness,
    manifest_integrity_problems,
)

LivenessProbe = Callable[
    [str | None, datetime | None], tuple[WorkerLiveness, bool]
]
# (原始请求参数, 父任务 ID, 预分配的新任务 ID) -> (新任务 ID, 新运行 ID)
RerunSubmitter = Callable[[dict[str, Any], str, str], tuple[str, str]]
TaskUpdateListener = Callable[[PersistedTaskRecord], None]

_VALID_ACTIONS: frozenset[str] = frozenset(
    {
        "backfill_db",
        "reconcile_projection",
        "mark_interrupted",
        "mark_import_failed",
        "rerun",
    }
)
_IMPORT_FAILURE_STATES: frozenset[str] = frozenset(
    {"unreadable", "incomplete", "unsupported_version", "run_id_mismatch", "invalid_path"}
)
_INFLIGHT_RERUNS_LOCK = threading.Lock()
_INFLIGHT_RERUNS: dict[tuple[str, str], threading.Event] = {}


def _register_inflight_rerun(task_id: str, child_task_id: str) -> threading.Event:
    done = threading.Event()
    with _INFLIGHT_RERUNS_LOCK:
        _INFLIGHT_RERUNS[(task_id, child_task_id)] = done
    return done


def _finish_inflight_rerun(
    task_id: str, child_task_id: str, done: threading.Event
) -> None:
    done.set()
    with _INFLIGHT_RERUNS_LOCK:
        if _INFLIGHT_RERUNS.get((task_id, child_task_id)) is done:
            _INFLIGHT_RERUNS.pop((task_id, child_task_id), None)


def _get_inflight_event(task_id: str, child_task_id: str) -> threading.Event | None:
    with _INFLIGHT_RERUNS_LOCK:
        return _INFLIGHT_RERUNS.get((task_id, child_task_id))
_SAFE_TEMP_NAMES: frozenset[str] = frozenset(
    {
        "capabilities.json",
        "laydown.json",
        "main.txt",
        "globals.txt",
        "behavior.txt",
        "decisions.json",
        "requirement_spec.json",
        "mission_stdout.log",
        "mission.log",
        "laydown_error.txt",
        "requirement_spec.error.txt",
        "model_calls.json",
        "task_metrics.json",
        "save_attempts.json",
    }
)


def _is_safe_run_id(run_id: str | None) -> bool:
    if not run_id or not isinstance(run_id, str):
        return False
    text = run_id.strip()
    if not text or text != run_id:
        return False
    if text in {".", ".."} or "/" in text or "\\" in text or ".." in text:
        return False
    return True


def _scan_temp_files(run_dir: Path) -> tuple[str, ...]:
    """收集运行目录中除 `manifest.json` 外的中间/临时文件相对名。"""
    if not run_dir.is_dir():
        return ()
    found: list[str] = []
    try:
        for entry in sorted(run_dir.iterdir(), key=lambda p: p.name):
            name = entry.name
            if name == "manifest.json":
                continue
            if entry.is_file() and (
                name in _SAFE_TEMP_NAMES
                or name.startswith(".manifest-")
                or name.endswith(".tmp")
                or ".attempt" in name
            ):
                found.append(name)
            elif entry.is_dir() and name == "output":
                for sub in sorted(entry.iterdir(), key=lambda p: p.name):
                    if sub.is_file():
                        found.append(f"output/{sub.name}")
    except OSError:
        return tuple(found)
    return tuple(found[:20])


def inspect_run_artifact(runs_dir: Path, run_id: str | None) -> RunArtifactReport:
    """只读检查运行目录产物与 `manifest.json` 的可读性、完整性及版本归属。"""
    if run_id is None or run_id == "":
        return RunArtifactReport(
            run_id=run_id,
            run_dir=None,
            manifest_state="missing",
            manifest_error="任务缺少 run_id，无法定位运行目录",
        )
    if not _is_safe_run_id(run_id):
        return RunArtifactReport(
            run_id=run_id,
            run_dir=None,
            manifest_state="invalid_path",
            manifest_error="运行标识包含非法路径字符",
        )
    root = Path(runs_dir).resolve()
    target = (root / run_id).resolve()
    if root not in target.parents:
        return RunArtifactReport(
            run_id=run_id,
            run_dir=target,
            manifest_state="invalid_path",
            manifest_error="运行目录越出受管根目录",
        )
    temp_files = _scan_temp_files(target)
    has_temp = bool(temp_files)
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        return RunArtifactReport(
            run_id=run_id,
            run_dir=target,
            manifest_state="missing",
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return RunArtifactReport(
            run_id=run_id,
            run_dir=target,
            manifest_state="unreadable",
            manifest_error=f"无法读取或解析 manifest.json（{type(exc).__name__}）",
            has_temp_files=has_temp,
            temp_files=temp_files,
        )
    if not isinstance(data, dict):
        return RunArtifactReport(
            run_id=run_id,
            run_dir=target,
            manifest_state="unreadable",
            manifest_error="manifest.json 顶层结构不是 JSON 对象",
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    try:
        version = manifest_schema_version(data)
    except ValueError as exc:
        return RunArtifactReport(
            run_id=run_id,
            run_dir=target,
            manifest_state="unsupported_version",
            manifest_error=str(exc),
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    if "run_id" in data:
        manifest_run_id = data["run_id"]
        if not isinstance(manifest_run_id, str) or manifest_run_id != run_id:
            return RunArtifactReport(
                run_id=run_id,
                run_dir=target,
                manifest_state="run_id_mismatch",
                manifest_version=version,
                manifest_error=(
                    f"manifest.run_id（{manifest_run_id!r}）与目录名（{run_id!r}）不一致"
                ),
                has_temp_files=has_temp,
                temp_files=temp_files,
            )

    problems = manifest_integrity_problems(data, version)
    if problems:
        return RunArtifactReport(
            run_id=run_id,
            run_dir=target,
            manifest_state="incomplete",
            manifest_version=version,
            manifest_error="manifest.json 不完整：" + "；".join(problems),
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    status = str(data["status"]).strip()
    if isinstance(data.get("deliverable"), bool):
        deliverable: bool = data["deliverable"]
    else:
        mission = data.get("mission") if isinstance(data.get("mission"), dict) else {}
        deliverable = bool(mission.get("ok") is True and status in DELIVERABLE_STATUSES)

    return RunArtifactReport(
        run_id=run_id,
        run_dir=target,
        manifest_state="valid",
        manifest_version=version,
        result_status=status,
        deliverable=deliverable,
        fail_reason=str(data.get("fail_reason") or ""),
        error_code=(str(data["error_code"]) if data.get("error_code") is not None else None),
        behavior_layer=(
            str(data["behavior_layer"]) if data.get("behavior_layer") is not None else None
        ),
        has_temp_files=has_temp,
        temp_files=temp_files,
    )


def parse_worker_id(worker_id: str | None) -> tuple[str, int, str] | None:
    """解析 `host:pid:token` 形式的执行者标识。"""
    if not worker_id or not isinstance(worker_id, str):
        return None
    parts = worker_id.strip().rsplit(":", 2)
    if len(parts) != 3:
        return None
    host, pid_text, token = parts
    if not host or not token:
        return None
    try:
        pid = int(pid_text)
    except ValueError:
        return None
    if pid <= 0:
        return None
    return host, pid, token


def is_local_pid_alive(pid: int) -> bool | None:
    """保守判断本机 PID 是否仍存活；无法确认时返回 None。"""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            query_limited = 0x1000
            still_active = 259
            handle = kernel32.OpenProcess(query_limited, False, int(pid))
            if not handle:
                err = kernel32.GetLastError()
                if err == 87:
                    return False
                return None
            try:
                exit_code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return None
                return exit_code.value == still_active
            finally:
                kernel32.CloseHandle(handle)
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return None
        return True
    except Exception:  # noqa: BLE001 - 保守降级为无法确认
        return None


def _conclusion_conflicts(
    record: PersistedTaskRecord,
    artifact: RunArtifactReport,
    scenario: LinkedScenarioSummary | None,
    *,
    sidecar_stage: str | None = None,
) -> list[str]:
    """列出已记录的交付结论（任务行、方案表）与磁盘报告之间的冲突。"""
    conflicts: list[str] = []
    if record.stage == "error" or sidecar_stage == "error":
        conflicts.append("任务终态已记录为 error")
    if record.result_status is not None and record.result_status != artifact.result_status:
        conflicts.append(
            f"任务记录结果状态 {record.result_status!r} ≠ 报告 {artifact.result_status!r}"
        )
    if record.deliverable is not None and record.deliverable != artifact.deliverable:
        conflicts.append(
            f"任务记录可交付 {record.deliverable!r} ≠ 报告 {artifact.deliverable!r}"
        )
    if scenario is not None:
        if scenario.status != artifact.result_status:
            conflicts.append(
                f"方案表状态 {scenario.status!r} ≠ 报告 {artifact.result_status!r}"
            )
        if scenario.deliverable is not None and scenario.deliverable != artifact.deliverable:
            conflicts.append(
                f"方案表可交付 {scenario.deliverable!r} ≠ 报告 {artifact.deliverable!r}"
            )
        if record.scenario_id is not None and record.scenario_id != scenario.scenario_id:
            conflicts.append(
                f"任务关联方案 #{record.scenario_id} ≠ 按运行标识找到的方案 #{scenario.scenario_id}"
            )
    return conflicts


def classify_task_recovery(
    record: PersistedTaskRecord,
    artifact: RunArtifactReport,
    scenario: LinkedScenarioSummary | None,
    liveness: WorkerLiveness,
    *,
    owned_by_current: bool = False,
    rerun_confirmed: bool | None = None,
    rerun_in_progress: bool = False,
    rerun_stale: bool = False,
    sidecar_stage: str | None = None,
) -> RecoveryDiagnosis:
    """按 §8.2 规则表将任务、产物与数据库状态归类为恢复诊断结论。

    原则：已记录的交付结论只能被一致的报告确认，不能被改写；重跑只在明确列出
    `rerun` 动作时允许，且每个原任务只允许登记一次重跑。
    """
    has_request = bool(
        isinstance(record.request_payload, dict)
        and str(record.request_payload.get("requirement") or "").strip()
    )
    active = record.stage in ACTIVE_TASK_STAGES
    if rerun_confirmed is not None:
        rerun_done = bool(record.rerun_task_id) and rerun_confirmed
    else:
        rerun_done = bool(record.rerun_task_id) and not rerun_stale
    reported_rerun_id = record.rerun_task_id if rerun_done else None
    rerun_allowed = has_request and not rerun_done and not rerun_in_progress

    def _rerun(*base: RecoveryAction) -> tuple[RecoveryAction, ...]:
        return base + (("rerun",) if rerun_allowed else ())

    def _build(
        classification: str,
        diagnostic: str,
        actions: tuple[RecoveryAction, ...],
    ) -> RecoveryDiagnosis:
        if rerun_done:
            diagnostic = f"{diagnostic}；已登记重跑任务 {reported_rerun_id}"
        elif rerun_stale:
            diagnostic = f"{diagnostic}（上次重跑登记未完成入队，可重新发起重跑）"
        return RecoveryDiagnosis(
            task_id=record.task_id,
            run_id=record.run_id,
            parent_task_id=record.parent_task_id,
            stage=record.stage,
            progress=record.progress,
            message=record.message,
            error_message=record.error_message,
            worker_id=record.worker_id,
            worker_liveness=liveness,
            last_heartbeat_at=record.last_heartbeat_at,
            state_version=record.state_version,
            scenario_id=record.scenario_id,
            result_status=record.result_status,
            deliverable=record.deliverable,
            save_status=record.save_status,
            recovery_status=record.recovery_status,
            classification=classification,  # type: ignore[arg-type]
            manifest_state=artifact.manifest_state,
            manifest_version=artifact.manifest_version,
            has_temp_files=artifact.has_temp_files,
            temp_files=artifact.temp_files,
            diagnostic=diagnostic,
            available_actions=actions,
            can_rerun="rerun" in actions,
            created_at=record.created_at,
            finished_at=record.finished_at,
            rerun_task_id=reported_rerun_id,
        )

    if active and liveness in {"alive", "unknown"}:
        if artifact.manifest_state == "valid":
            conflicts = _conclusion_conflicts(
                record, artifact, scenario, sidecar_stage=sidecar_stage
            )
            if conflicts:
                return _build(
                    "inconsistent",
                    "运行报告与已记录的交付结论不一致（" + "；".join(conflicts) + "），"
                    "禁止补录或修复投影改写原结论，需人工核对",
                    (),
                )
        if liveness == "alive":
            if owned_by_current:
                return _build("healthy", "任务正在当前服务实例执行中", ())
            return _build(
                "pending_verification",
                "原执行者仍存活，禁止第二个执行者同时接管或发布结果",
                (),
            )
        return _build(
            "pending_verification",
            "无法判断旧执行者是否存活，暂缓接管或补偿",
            (),
        )

    if rerun_in_progress:
        return _build(
            "pending_verification",
            "重跑任务正在入队提交中，禁止重复发起或执行其他补偿",
            (),
        )

    if artifact.manifest_state in _IMPORT_FAILURE_STATES:
        detail = artifact.manifest_error or f"报告不可导入（{artifact.manifest_state}）"
        if scenario is not None or record.scenario_id is not None:
            linked_id = scenario.scenario_id if scenario is not None else record.scenario_id
            return _build(
                "inconsistent",
                f"{detail}；但数据库已有方案 #{linked_id}，"
                "禁止标记导入失败或清除方案关联，需人工核对",
                (),
            )
        if record.recovery_status == "import_failed" and not active:
            return _build(
                "import_failed",
                f"{detail}；已保留原文件并标记导入失败",
                _rerun(),
            )
        return _build(
            "import_failed",
            f"{detail}；已保留原文件等待兼容读取器，禁止按空成功写入数据库",
            _rerun("mark_import_failed"),
        )

    if artifact.manifest_state == "valid":
        conflicts = _conclusion_conflicts(
            record, artifact, scenario, sidecar_stage=sidecar_stage
        )
        if conflicts:
            return _build(
                "inconsistent",
                "运行报告与已记录的交付结论不一致（" + "；".join(conflicts) + "），"
                "禁止补录或修复投影改写原结论，需人工核对",
                (),
            )
        if scenario is None:
            if rerun_done:
                return _build(
                    "inconsistent",
                    "原任务已登记重跑，旧运行报告需人工核对后再决定是否补录（避免重复交付）",
                    (),
                )
            return _build(
                "missing_db_record",
                "运行目录已有完整报告但数据库缺少方案记录，可按原 run_id 幂等补录",
                ("backfill_db",),
            )
        # 旧库任务（无 run_id、未写投影字段）以已关联方案为准，不视为投影失配
        legacy_linked = (
            record.run_id is None and record.scenario_id == scenario.scenario_id
        )
        projection_mismatch = (
            active
            or record.scenario_id != scenario.scenario_id
            or record.stage != "done"
            or (
                record.save_status != "saved"
                and not (legacy_linked and record.save_status is None)
            )
            or (record.result_status is None and not legacy_linked)
            or (record.deliverable is None and not legacy_linked)
        )
        if projection_mismatch and rerun_done:
            return _build(
                "inconsistent",
                "原任务已登记重跑，旧任务投影需人工核对后再决定是否修复（避免重复交付）",
                (),
            )
        if projection_mismatch:
            return _build(
                "projection_stale",
                "运行报告与方案索引均已存在但任务投影未对齐，可只修复任务投影（不改原交付结论）",
                ("reconcile_projection",),
            )
        return _build("healthy", "任务投影、运行报告与数据库方案记录一致", ())

    # artifact.manifest_state == "missing"
    if active:
        if (
            scenario is not None
            or record.scenario_id is not None
            or record.result_status is not None
            or record.deliverable is not None
            or record.result_summary is not None
        ):
            return _build(
                "inconsistent",
                "运行目录缺少报告但任务已记录方案关联或交付结论，禁止标记中断清除既有结果，需人工核对",
                (),
            )
        temp_hint = "（保留目录内中间产物与诊断文件）" if artifact.has_temp_files else ""
        return _build(
            "interrupted",
            f"旧执行者已终止且缺少最终报告，任务已中断{temp_hint}",
            _rerun("mark_interrupted"),
        )

    if (
        scenario is not None
        and record.scenario_id == scenario.scenario_id
        and record.stage == "done"
    ):
        return _build(
            "healthy",
            "任务已关联数据库方案记录，运行目录报告不可用（以数据库方案记录为准）",
            (),
        )

    if record.recovery_status == "interrupted":
        return _build(
            "interrupted",
            "任务已标记为中断并保留原运行目录现场，可人工发起重跑（分配新任务与新运行）",
            _rerun(),
        )

    if record.stage == "error":
        return _build("healthy", "任务已按执行中断收敛为 error 终态", _rerun())

    # record.stage == "done" 但缺少 manifest.json
    return _build(
        "inconsistent",
        "任务记录显示已完成但运行目录缺少 manifest.json，无法补录数据库",
        (),
    )


def _deliver_message(artifact: RunArtifactReport) -> str:
    if artifact.deliverable is True:
        return "已降级交付" if artifact.result_status == "degraded" else "已交付"
    if artifact.result_status == "unsupported":
        return "请求超出支持范围，未交付"
    return "未交付" if artifact.deliverable is False else "任务完成，交付结果未知"


def _artifact_summary(artifact: RunArtifactReport) -> dict[str, Any]:
    return {
        "status": artifact.result_status,
        "deliverable": artifact.deliverable,
        "fail_reason": artifact.fail_reason,
        "error_code": artifact.error_code,
        "behavior_layer": artifact.behavior_layer,
    }


class TaskRecoveryService:
    """服务重启后的历史任务诊断与人工补偿编排器。"""

    def __init__(
        self,
        *,
        store: TaskRecoveryStore | None,
        runs_dir: Path,
        liveness_probe: LivenessProbe | None = None,
        rerun_submitter: RerunSubmitter | None = None,
        db_error_message: str = "",
        on_task_updated: TaskUpdateListener | None = None,
        worker_id: str | None = None,
    ) -> None:
        self._store = store
        self._runs_dir = Path(runs_dir)
        self._liveness_probe = liveness_probe or (lambda _wid, _hb: ("unknown", False))
        self._rerun_submitter = rerun_submitter
        self._db_error_message = db_error_message
        self._on_task_updated = on_task_updated
        self._worker_id = (worker_id or "").strip() or None

    def _require_store(self) -> TaskRecoveryStore:
        if self._store is None:
            detail = self._db_error_message or "未配置或无法连接数据库，无法查询持久化的历史任务"
            raise RecoveryUnavailable(detail)
        return self._store

    def _notify(self, record: PersistedTaskRecord) -> None:
        if self._on_task_updated is None:
            return
        try:
            self._on_task_updated(record)
        except Exception:  # noqa: BLE001 - 内存投影同步失败不回滚已提交的补偿
            return

    def _resolve_links(
        self, store: TaskRecoveryStore, record: PersistedTaskRecord
    ) -> tuple[LinkedScenarioSummary | None, str | None]:
        """解析任务关联方案与实际应检查的运行标识（旧任务缺 run_id 时取自已关联方案）。"""
        scenario: LinkedScenarioSummary | None = None
        if record.run_id and _is_safe_run_id(record.run_id):
            scenario = store.find_scenario_by_run_id(record.run_id)
        if scenario is None and record.scenario_id is not None:
            candidate = store.find_scenario_by_id(record.scenario_id)
            if candidate is not None and (
                not record.run_id or candidate.run_id == record.run_id
            ):
                scenario = candidate
        effective_run_id = record.run_id
        if not effective_run_id and scenario is not None:
            effective_run_id = scenario.run_id
        return scenario, effective_run_id

    def _inspect_rerun_state(
        self, store: TaskRecoveryStore, record: PersistedTaskRecord
    ) -> tuple[PersistedTaskRecord | None, bool, bool]:
        """检查已登记重跑子任务的真实状态：(已落库子任务, 是否提交中/不可接管, 是否确认失活可接管)。"""
        child_id = record.rerun_task_id
        if not child_id:
            return None, False, False
        child = store.get_task(child_id)
        if child is not None:
            return child, False, False
        if _get_inflight_event(record.task_id, child_id) is not None:
            return None, True, False
        if not record.rerun_claimer_id:
            return None, True, False
        claimer_liveness, _ = self._liveness_probe(
            record.rerun_claimer_id, record.updated_at
        )
        if claimer_liveness == "dead":
            return None, False, True
        return None, True, False

    def _build_diagnosis(
        self, store: TaskRecoveryStore, record: PersistedTaskRecord
    ) -> RecoveryDiagnosis:
        scenario, run_id = self._resolve_links(store, record)
        artifact = inspect_run_artifact(self._runs_dir, run_id)
        sidecar_stage = (
            read_sidecar_execution_stage(
                self._runs_dir / run_id,
                expected_run_id=run_id,
                expected_task_ids={record.task_id},
            )
            if run_id
            else None
        )
        liveness, owned = self._liveness_probe(record.worker_id, record.last_heartbeat_at)
        child, rerun_in_progress, rerun_stale = self._inspect_rerun_state(store, record)
        return classify_task_recovery(
            record,
            artifact,
            scenario,
            liveness,
            owned_by_current=owned,
            rerun_confirmed=(child is not None) if record.rerun_task_id else False,
            rerun_in_progress=rerun_in_progress,
            rerun_stale=rerun_stale,
            sidecar_stage=sidecar_stage,
        )

    def list_diagnoses(
        self,
        *,
        limit: int = 50,
        only_actionable: bool = False,
    ) -> RecoveryListResult:
        if self._store is None:
            return RecoveryListResult(
                db_available=False,
                db_message=self._db_error_message or "未配置或无法连接数据库，无法恢复历史任务列表",
                total=0,
                items=(),
            )
        try:
            records = self._store.list_tasks(limit=max(1, min(200, int(limit))))
            diagnoses = [self._build_diagnosis(self._store, rec) for rec in records]
        except RecoveryUnavailable as exc:
            return RecoveryListResult(
                db_available=False,
                db_message=str(exc),
                total=0,
                items=(),
            )
        if only_actionable:
            diagnoses = [item for item in diagnoses if item.classification != "healthy"]
        return RecoveryListResult(
            db_available=True,
            db_message="ok",
            total=len(diagnoses),
            items=tuple(diagnoses),
        )

    def diagnose_task(self, task_id: str) -> RecoveryDiagnosis:
        store = self._require_store()
        record = store.get_task(task_id)
        if record is None:
            raise RecoveryNotFound(f"历史任务不存在：{task_id}")
        return self._build_diagnosis(store, record)

    @staticmethod
    def _require_action(diagnosis: RecoveryDiagnosis, action: RecoveryAction, label: str) -> None:
        if action not in diagnosis.available_actions:
            raise RecoveryConflict(
                f"当前恢复分类（{diagnosis.classification}）不允许{label}"
            )

    def compensate(self, task_id: str, action: RecoveryAction) -> CompensationResult:
        if action not in _VALID_ACTIONS:
            raise RecoveryValidationError(f"不支持的补偿动作：{action}")
        store = self._require_store()
        record = store.get_task(task_id)
        if record is None:
            raise RecoveryNotFound(f"历史任务不存在：{task_id}")
        if action == "rerun" and record.rerun_task_id:
            ev = _get_inflight_event(record.task_id, record.rerun_task_id)
            if ev is not None:
                ev.wait(timeout=10.0)
                refreshed = store.get_task(task_id)
                if refreshed is None:
                    raise RecoveryNotFound(f"历史任务不存在：{task_id}")
                record = refreshed
        diagnosis = self._build_diagnosis(store, record)

        if diagnosis.classification == "pending_verification":
            raise RecoveryConflict(diagnosis.diagnostic)
        if record.stage in ACTIVE_TASK_STAGES and diagnosis.worker_liveness in {
            "alive",
            "unknown",
        }:
            raise RecoveryConflict("任务处于活跃阶段且原执行者存活或状态未知，禁止覆盖或人工补偿")

        if action == "backfill_db":
            return self._backfill(store, record, diagnosis)
        if action == "reconcile_projection":
            return self._reconcile(store, record, diagnosis)
        if action == "mark_interrupted":
            return self._mark_interrupted(store, record, diagnosis)
        if action == "mark_import_failed":
            return self._mark_import_failed(store, record, diagnosis)
        return self._rerun(store, record, diagnosis)

    # -- 各补偿动作 ------------------------------------------------------- #
    def _backfill(
        self,
        store: TaskRecoveryStore,
        record: PersistedTaskRecord,
        diagnosis: RecoveryDiagnosis,
    ) -> CompensationResult:
        if (
            diagnosis.classification == "healthy"
            and diagnosis.scenario_id
            and diagnosis.save_status == "saved"
        ):
            self._notify(record)
            return CompensationResult(
                action="backfill_db",
                changed=False,
                message="任务报告与数据库记录已完整一致（幂等跳过）",
                diagnosis=diagnosis,
                scenario_id=diagnosis.scenario_id,
            )
        self._require_action(diagnosis, "backfill_db", "执行数据库补录")
        artifact = inspect_run_artifact(self._runs_dir, record.run_id)
        if artifact.manifest_state != "valid" or artifact.run_dir is None:
            raise RecoveryConflict(artifact.manifest_error or "运行报告不可读取，禁止补录")
        req_payload = record.request_payload or {}
        mode = str(req_payload.get("mode") or "").strip() or None
        fmt = str(req_payload.get("format") or "").strip() or None
        updated, linked = store.import_run_and_update_task(
            record.task_id,
            record.state_version,
            artifact.run_dir,
            mode=mode,
            output_format=fmt,
            result_status=artifact.result_status,
            deliverable=artifact.deliverable,
            result_summary=_artifact_summary(artifact),
            message=f"{_deliver_message(artifact)}，报告已补录入库",
        )
        self._notify(updated)
        return CompensationResult(
            action="backfill_db",
            changed=True,
            message=f"已按原 run_id={linked.run_id} 幂等补录方案 #{linked.scenario_id}",
            diagnosis=self._build_diagnosis(store, updated),
            scenario_id=linked.scenario_id,
        )

    def _reconcile(
        self,
        store: TaskRecoveryStore,
        record: PersistedTaskRecord,
        diagnosis: RecoveryDiagnosis,
    ) -> CompensationResult:
        if diagnosis.classification == "healthy":
            self._notify(record)
            return CompensationResult(
                action="reconcile_projection",
                changed=False,
                message="任务投影已与运行报告一致（幂等跳过）",
                diagnosis=diagnosis,
                scenario_id=diagnosis.scenario_id,
            )
        self._require_action(diagnosis, "reconcile_projection", "执行投影核对")
        scenario, run_id = self._resolve_links(store, record)
        artifact = inspect_run_artifact(self._runs_dir, run_id)
        if scenario is None or artifact.manifest_state != "valid":
            raise RecoveryConflict("缺少有效的方案记录或报告，无法修复任务投影")
        updated = store.update_task_projection(
            record.task_id,
            record.state_version,
            stage="done",
            progress=100,
            message=f"{_deliver_message(artifact)}，报告已入库（已核对任务投影）",
            error_message=None,
            scenario_id=scenario.scenario_id,
            result_status=artifact.result_status,
            deliverable=artifact.deliverable,
            save_status="saved",
            result_summary=_artifact_summary(artifact),
            recovery_status="reconciled",
            mark_finished=True,
        )
        self._notify(updated)
        return CompensationResult(
            action="reconcile_projection",
            changed=True,
            message=f"已按既定报告核对并修复任务投影，关联方案 #{scenario.scenario_id} 原结论未改动",
            diagnosis=self._build_diagnosis(store, updated),
            scenario_id=scenario.scenario_id,
        )

    def _mark_interrupted(
        self,
        store: TaskRecoveryStore,
        record: PersistedTaskRecord,
        diagnosis: RecoveryDiagnosis,
    ) -> CompensationResult:
        if (
            diagnosis.classification == "interrupted"
            and record.stage == "error"
            and record.recovery_status == "interrupted"
        ):
            self._notify(record)
            return CompensationResult(
                action="mark_interrupted",
                changed=False,
                message="任务已标记为中断（幂等跳过）",
                diagnosis=diagnosis,
            )
        self._require_action(diagnosis, "mark_interrupted", "标记为中断")
        scenario, _ = self._resolve_links(store, record)
        if (
            scenario is not None
            or record.scenario_id is not None
            or record.result_status is not None
            or record.deliverable is not None
            or record.result_summary is not None
        ):
            raise RecoveryConflict("任务已存在方案关联或交付结论，禁止标记为中断清除既有结果")
        msg = "服务重启后旧执行者已终止且缺少最终报告，任务已中断（保留原目录现场）"
        updated = store.update_task_projection(
            record.task_id,
            record.state_version,
            stage="error",
            progress=100,
            message=msg,
            error_message=msg,
            scenario_id=None,
            result_status=None,
            deliverable=None,
            save_status=None,
            result_summary=None,
            recovery_status="interrupted",
            mark_finished=True,
        )
        self._notify(updated)
        return CompensationResult(
            action="mark_interrupted",
            changed=True,
            message="已将中断任务收敛为兼容 error 终态并保留运行目录现场",
            diagnosis=self._build_diagnosis(store, updated),
        )

    def _mark_import_failed(
        self,
        store: TaskRecoveryStore,
        record: PersistedTaskRecord,
        diagnosis: RecoveryDiagnosis,
    ) -> CompensationResult:
        if (
            diagnosis.classification == "import_failed"
            and record.stage not in ACTIVE_TASK_STAGES
            and record.recovery_status == "import_failed"
        ):
            self._notify(record)
            return CompensationResult(
                action="mark_import_failed",
                changed=False,
                message="任务已标记为报告导入失败（幂等跳过）",
                diagnosis=diagnosis,
            )
        self._require_action(diagnosis, "mark_import_failed", "标记为导入失败")
        scenario, run_id = self._resolve_links(store, record)
        if scenario is not None or record.scenario_id is not None:
            raise RecoveryConflict("数据库已有关联方案记录，禁止标记导入失败或清除方案关联")
        artifact = inspect_run_artifact(self._runs_dir, run_id)
        err_detail = artifact.manifest_error or "报告不可读取或版本不受支持"
        msg = f"报告导入失败，已保留原文件等待兼容读取器：{err_detail}"
        has_existing_conclusion = (
            record.result_status is not None
            or record.deliverable is not None
            or record.result_summary is not None
        )
        target_stage = (
            "done" if (record.stage == "done" and has_existing_conclusion) else "error"
        )
        updated = store.update_task_projection(
            record.task_id,
            record.state_version,
            stage=target_stage,
            progress=100,
            message=msg[:512],
            error_message=err_detail[:4000],
            scenario_id=None,
            result_status=record.result_status,
            deliverable=record.deliverable,
            save_status="failed",
            result_summary=record.result_summary,
            recovery_status="import_failed",
            mark_finished=True,
        )
        self._notify(updated)
        return CompensationResult(
            action="mark_import_failed",
            changed=True,
            message="已标记导入失败并保留原报告文件（未向方案表写入空成功记录）",
            diagnosis=self._build_diagnosis(store, updated),
        )

    def _existing_rerun_result(
        self,
        store: TaskRecoveryStore,
        record: PersistedTaskRecord,
        child: PersistedTaskRecord,
    ) -> CompensationResult:
        return CompensationResult(
            action="rerun",
            changed=False,
            message=f"原任务已登记重跑任务 {child.task_id}（幂等跳过，不重复创建）",
            diagnosis=self._build_diagnosis(store, record),
            rerun_task_id=child.task_id,
            rerun_run_id=child.run_id,
        )

    def _rerun(
        self,
        store: TaskRecoveryStore,
        record: PersistedTaskRecord,
        diagnosis: RecoveryDiagnosis,
    ) -> CompensationResult:
        child, inflight, stale = self._inspect_rerun_state(store, record)
        if child is not None:
            return self._existing_rerun_result(store, record, child)
        if inflight:
            assert record.rerun_task_id
            ev = _get_inflight_event(record.task_id, record.rerun_task_id)
            if ev is not None:
                ev.wait(timeout=10.0)
            refreshed = store.get_task(record.task_id)
            if refreshed is not None and refreshed.rerun_task_id:
                refreshed_child = store.get_task(refreshed.rerun_task_id)
                if refreshed_child is not None:
                    return self._existing_rerun_result(store, refreshed, refreshed_child)
            raise RecoveryConflict("重跑任务正在提交或未完成入队，请稍后刷新重试")

        self._require_action(diagnosis, "rerun", "人工重跑")
        if not record.request_payload:
            raise RecoveryConflict("当前任务缺少原始请求参数，无法安全重跑")
        if self._rerun_submitter is None:
            raise RecoveryUnavailable("当前服务未配置人工重跑提交器")

        child_task_id = uuid.uuid4().hex[:12]
        done_event = _register_inflight_rerun(record.task_id, child_task_id)
        try:
            claimed = store.claim_rerun(
                record.task_id,
                record.state_version,
                child_task_id,
                expected_stale_rerun_id=record.rerun_task_id if stale else None,
                claimer_worker_id=self._worker_id,
            )
            if claimed.rerun_task_id != child_task_id:
                _finish_inflight_rerun(record.task_id, child_task_id, done_event)
                winner_id = claimed.rerun_task_id
                if winner_id:
                    winner_ev = _get_inflight_event(record.task_id, winner_id)
                    if winner_ev is not None:
                        winner_ev.wait(timeout=10.0)
                    winner_child = store.get_task(winner_id)
                    if winner_child is not None:
                        return self._existing_rerun_result(store, claimed, winner_child)
                raise RecoveryConflict("并发重跑状态已变化，请刷新后重试")
            try:
                new_task_id, new_run_id = self._rerun_submitter(
                    dict(record.request_payload), record.task_id, child_task_id
                )
            except BaseException as exc:
                try:
                    store.release_rerun(record.task_id, child_task_id)
                except Exception:  # noqa: BLE001 - 尽力释放登记，不覆盖原始异常
                    pass
                if not isinstance(exc, Exception):
                    raise
                if isinstance(exc, (RecoveryConflict, RecoveryUnavailable)):
                    raise
                raise RecoveryUnavailable(f"重跑任务提交失败：{exc}") from exc
        finally:
            _finish_inflight_rerun(record.task_id, child_task_id, done_event)
        return CompensationResult(
            action="rerun",
            changed=True,
            message=f"已分配新任务 {new_task_id}（{new_run_id}）执行重跑，原目录与原记录未改动",
            diagnosis=self._build_diagnosis(store, claimed),
            rerun_task_id=new_task_id,
            rerun_run_id=new_run_id,
        )


__all__ = [
    "LivenessProbe",
    "RerunSubmitter",
    "TaskRecoveryService",
    "TaskUpdateListener",
    "classify_task_recovery",
    "inspect_run_artifact",
    "is_local_pid_alive",
    "parse_worker_id",
]
