"""任务重启诊断与人工补偿应用服务（按 §8.2 只读核对，严禁自动覆盖或双执行）。"""

from __future__ import annotations

import ctypes
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from afsim_lg.contract import manifest_schema_version
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    CompensationResult,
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
)

LivenessProbe = Callable[
    [str | None, datetime | None], tuple[WorkerLiveness, bool]
]
RerunSubmitter = Callable[[dict[str, Any], str], tuple[str, str]]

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
    {"unreadable", "unsupported_version", "run_id_mismatch", "invalid_path"}
)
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
    """只读检查运行目录产物与 `manifest.json` 的可读性及版本归属。"""
    if not _is_safe_run_id(run_id):
        return RunArtifactReport(
            run_id=run_id,
            run_dir=None,
            manifest_state="invalid_path",
            manifest_error="运行标识为空或包含非法路径字符",
        )
    assert run_id is not None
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
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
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

    raw_status = str(data.get("status") or "").strip() or None
    if "deliverable" in data and isinstance(data["deliverable"], bool):
        deliverable: bool | None = data["deliverable"]
    elif raw_status is not None:
        mission = data.get("mission") if isinstance(data.get("mission"), dict) else {}
        deliverable = bool(
            mission.get("ok") and raw_status in {"passed", "degraded", "approximated"}
        )
    else:
        deliverable = None

    return RunArtifactReport(
        run_id=run_id,
        run_dir=target,
        manifest_state="valid",
        manifest_version=version,
        result_status=raw_status,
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


def classify_task_recovery(
    record: PersistedTaskRecord,
    artifact: RunArtifactReport,
    scenario: LinkedScenarioSummary | None,
    liveness: WorkerLiveness,
    *,
    owned_by_current: bool = False,
) -> RecoveryDiagnosis:
    """按 §8.2 规则表将任务、产物与数据库状态归类为恢复诊断结论。"""
    has_request = bool(
        isinstance(record.request_payload, dict)
        and str(record.request_payload.get("requirement") or "").strip()
    )
    active = record.stage in ACTIVE_TASK_STAGES

    def _build(
        classification: str,
        diagnostic: str,
        actions: tuple[RecoveryAction, ...],
        *,
        can_rerun: bool,
    ) -> RecoveryDiagnosis:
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
            can_rerun=can_rerun,
            created_at=record.created_at,
            finished_at=record.finished_at,
        )

    if active and liveness == "alive":
        if owned_by_current:
            return _build(
                "healthy",
                "任务正在当前服务实例执行中",
                (),
                can_rerun=False,
            )
        return _build(
            "pending_verification",
            "原执行者仍存活，禁止第二个执行者同时接管或发布结果",
            (),
            can_rerun=False,
        )

    if active and liveness == "unknown":
        return _build(
            "pending_verification",
            "无法判断旧执行者是否存活，暂缓接管或补偿",
            (),
            can_rerun=False,
        )

    if artifact.manifest_state in _IMPORT_FAILURE_STATES:
        detail = artifact.manifest_error or f"报告不可导入（{artifact.manifest_state}）"
        if record.recovery_status == "import_failed" and not active:
            actions: tuple[RecoveryAction, ...] = ("rerun",) if has_request else ()
            return _build(
                "import_failed",
                f"{detail}；已保留原文件并标记导入失败",
                actions,
                can_rerun=has_request,
            )
        actions = ("mark_import_failed", "rerun") if has_request else ("mark_import_failed",)
        return _build(
            "import_failed",
            f"{detail}；已保留原文件等待兼容读取器，禁止按空成功写入数据库",
            actions,
            can_rerun=has_request,
        )

    if artifact.manifest_state == "valid":
        if scenario is None:
            return _build(
                "missing_db_record",
                "运行目录已有完整报告但数据库缺少方案记录，可按原 run_id 幂等补录",
                ("backfill_db",),
                can_rerun=has_request,
            )
        projection_mismatch = (
            active
            or record.scenario_id != scenario.scenario_id
            or record.save_status != "saved"
            or (
                artifact.result_status is not None
                and record.result_status != artifact.result_status
            )
            or (
                artifact.deliverable is not None
                and record.deliverable != artifact.deliverable
            )
        )
        if projection_mismatch:
            return _build(
                "projection_stale",
                "运行报告与方案索引均已存在但任务投影未对齐，可只修复任务投影（不改原交付结论）",
                ("reconcile_projection",),
                can_rerun=has_request,
            )
        return _build(
            "healthy",
            "任务投影、运行报告与数据库方案记录一致",
            (),
            can_rerun=has_request,
        )

    # artifact.manifest_state == "missing"
    if active:
        temp_hint = "（保留目录内中间产物与诊断文件）" if artifact.has_temp_files else ""
        actions = ("mark_interrupted", "rerun") if has_request else ("mark_interrupted",)
        return _build(
            "interrupted",
            f"旧执行者已终止且缺少最终报告，任务已中断{temp_hint}",
            actions,
            can_rerun=has_request,
        )

    if record.recovery_status == "interrupted":
        actions = ("rerun",) if has_request else ()
        return _build(
            "interrupted",
            "任务已标记为中断并保留原运行目录现场，可人工发起重跑（分配新任务与新运行）",
            actions,
            can_rerun=has_request,
        )

    if record.stage == "error":
        return _build(
            "healthy",
            "任务已按执行中断收敛为 error 终态",
            (),
            can_rerun=has_request,
        )

    # record.stage == "done" 但缺少 manifest.json
    return _build(
        "inconsistent",
        "任务记录显示已完成但运行目录缺少 manifest.json，无法补录数据库",
        (),
        can_rerun=has_request,
    )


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
    ) -> None:
        self._store = store
        self._runs_dir = Path(runs_dir)
        self._liveness_probe = liveness_probe or (lambda _wid, _hb: ("unknown", False))
        self._rerun_submitter = rerun_submitter
        self._db_error_message = db_error_message

    def _require_store(self) -> TaskRecoveryStore:
        if self._store is None:
            detail = self._db_error_message or "未配置或无法连接数据库，无法查询持久化的历史任务"
            raise RecoveryUnavailable(detail)
        return self._store

    def _build_diagnosis(
        self, store: TaskRecoveryStore, record: PersistedTaskRecord
    ) -> RecoveryDiagnosis:
        artifact = inspect_run_artifact(self._runs_dir, record.run_id)
        scenario: LinkedScenarioSummary | None = None
        if record.run_id and _is_safe_run_id(record.run_id):
            scenario = store.find_scenario_by_run_id(record.run_id)
        if scenario is None and record.scenario_id is not None:
            candidate = store.find_scenario_by_id(record.scenario_id)
            if candidate is not None and (
                not record.run_id or candidate.run_id == record.run_id
            ):
                scenario = candidate
        liveness, owned = self._liveness_probe(record.worker_id, record.last_heartbeat_at)
        return classify_task_recovery(
            record,
            artifact,
            scenario,
            liveness,
            owned_by_current=owned,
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

    def compensate(self, task_id: str, action: RecoveryAction) -> CompensationResult:
        if action not in _VALID_ACTIONS:
            raise RecoveryValidationError(f"不支持的补偿动作：{action}")
        store = self._require_store()
        record = store.get_task(task_id)
        if record is None:
            raise RecoveryNotFound(f"历史任务不存在：{task_id}")
        diagnosis = self._build_diagnosis(store, record)

        if diagnosis.classification == "pending_verification":
            raise RecoveryConflict(diagnosis.diagnostic)
        if record.stage in ACTIVE_TASK_STAGES and diagnosis.worker_liveness == "alive":
            raise RecoveryConflict("任务正在活跃执行中，禁止覆盖或人工补偿")

        if action == "backfill_db":
            if diagnosis.classification == "healthy" and diagnosis.scenario_id and diagnosis.save_status == "saved":
                return CompensationResult(
                    action=action,
                    changed=False,
                    message="任务报告与数据库记录已完整一致（幂等跳过）",
                    diagnosis=diagnosis,
                    scenario_id=diagnosis.scenario_id,
                )
            if diagnosis.classification != "missing_db_record":
                raise RecoveryConflict(
                    f"当前恢复分类（{diagnosis.classification}）不允许执行数据库补录"
                )
            artifact = inspect_run_artifact(self._runs_dir, record.run_id)
            if artifact.manifest_state != "valid" or artifact.run_dir is None:
                raise RecoveryConflict(artifact.manifest_error or "运行报告不可读取，禁止补录")
            req_payload = record.request_payload or {}
            mode = str(req_payload.get("mode") or "").strip() or None
            fmt = str(req_payload.get("format") or "").strip() or None
            summary = {
                "status": artifact.result_status,
                "deliverable": artifact.deliverable,
                "fail_reason": artifact.fail_reason,
                "error_code": artifact.error_code,
                "behavior_layer": artifact.behavior_layer,
            }
            deliver_msg = (
                "已降级交付"
                if artifact.result_status == "degraded"
                else (
                    "已交付"
                    if artifact.deliverable is True
                    else (
                        "请求超出支持范围，未交付"
                        if artifact.result_status == "unsupported"
                        else "未交付"
                    )
                )
            )
            updated, linked = store.import_run_and_update_task(
                record.task_id,
                record.state_version,
                artifact.run_dir,
                mode=mode,
                output_format=fmt,
                result_status=artifact.result_status,
                deliverable=artifact.deliverable,
                result_summary=summary,
                message=f"{deliver_msg}，报告已补录入库",
            )
            new_diag = self._build_diagnosis(store, updated)
            return CompensationResult(
                action=action,
                changed=True,
                message=f"已按原 run_id={linked.run_id} 幂等补录方案 #{linked.scenario_id}",
                diagnosis=new_diag,
                scenario_id=linked.scenario_id,
            )

        if action == "reconcile_projection":
            if diagnosis.classification == "healthy":
                return CompensationResult(
                    action=action,
                    changed=False,
                    message="任务投影已与运行报告一致（幂等跳过）",
                    diagnosis=diagnosis,
                    scenario_id=diagnosis.scenario_id,
                )
            if diagnosis.classification != "projection_stale":
                raise RecoveryConflict(
                    f"当前恢复分类（{diagnosis.classification}）不允许执行投影核对"
                )
            artifact = inspect_run_artifact(self._runs_dir, record.run_id)
            scenario = (
                store.find_scenario_by_run_id(record.run_id)
                if record.run_id and _is_safe_run_id(record.run_id)
                else None
            )
            if scenario is None and record.scenario_id is not None:
                candidate = store.find_scenario_by_id(record.scenario_id)
                if candidate is not None and (
                    not record.run_id or candidate.run_id == record.run_id
                ):
                    scenario = candidate
            if scenario is None or artifact.manifest_state != "valid":
                raise RecoveryConflict("缺少有效的方案记录或报告，无法修复任务投影")
            summary = {
                "status": artifact.result_status,
                "deliverable": artifact.deliverable,
                "fail_reason": artifact.fail_reason,
                "error_code": artifact.error_code,
                "behavior_layer": artifact.behavior_layer,
            }
            deliver_msg = (
                "已降级交付"
                if artifact.result_status == "degraded"
                else (
                    "已交付"
                    if artifact.deliverable is True
                    else (
                        "请求超出支持范围，未交付"
                        if artifact.result_status == "unsupported"
                        else "未交付"
                    )
                )
            )
            updated = store.update_task_projection(
                record.task_id,
                record.state_version,
                stage="done",
                progress=100,
                message=f"{deliver_msg}，报告已入库（已核对任务投影）",
                error_message=None,
                scenario_id=scenario.scenario_id,
                result_status=artifact.result_status,
                deliverable=artifact.deliverable,
                save_status="saved",
                result_summary=summary,
                recovery_status="reconciled",
                mark_finished=True,
            )
            new_diag = self._build_diagnosis(store, updated)
            return CompensationResult(
                action=action,
                changed=True,
                message=f"已按既定报告核对并修复任务投影，关联方案 #{scenario.scenario_id} 原结论未改动",
                diagnosis=new_diag,
                scenario_id=scenario.scenario_id,
            )

        if action == "mark_interrupted":
            if diagnosis.classification != "interrupted":
                raise RecoveryConflict(
                    f"当前恢复分类（{diagnosis.classification}）不允许标记为中断"
                )
            if record.stage == "error" and record.recovery_status == "interrupted":
                return CompensationResult(
                    action=action,
                    changed=False,
                    message="任务已标记为中断（幂等跳过）",
                    diagnosis=diagnosis,
                )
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
            new_diag = self._build_diagnosis(store, updated)
            return CompensationResult(
                action=action,
                changed=True,
                message="已将中断任务收敛为兼容 error 终态并保留运行目录现场",
                diagnosis=new_diag,
            )

        if action == "mark_import_failed":
            if diagnosis.classification != "import_failed":
                raise RecoveryConflict(
                    f"当前恢复分类（{diagnosis.classification}）不允许标记为导入失败"
                )
            if record.stage == "error" and record.recovery_status == "import_failed":
                return CompensationResult(
                    action=action,
                    changed=False,
                    message="任务已标记为报告导入失败（幂等跳过）",
                    diagnosis=diagnosis,
                )
            artifact = inspect_run_artifact(self._runs_dir, record.run_id)
            err_detail = artifact.manifest_error or "报告不可读取或版本不受支持"
            msg = f"报告导入失败，已保留原文件等待兼容读取器：{err_detail}"
            updated = store.update_task_projection(
                record.task_id,
                record.state_version,
                stage="error",
                progress=100,
                message=msg[:512],
                error_message=err_detail[:4000],
                scenario_id=None,
                result_status=None,
                deliverable=None,
                save_status="failed",
                result_summary=None,
                recovery_status="import_failed",
                mark_finished=True,
            )
            new_diag = self._build_diagnosis(store, updated)
            return CompensationResult(
                action=action,
                changed=True,
                message="已标记导入失败并保留原报告文件（未向方案表写入空成功记录）",
                diagnosis=new_diag,
            )

        # action == "rerun"
        if not diagnosis.can_rerun or not record.request_payload:
            raise RecoveryConflict("当前任务不具备安全重跑条件或缺少原始请求参数")
        if self._rerun_submitter is None:
            raise RecoveryUnavailable("当前服务未配置人工重跑提交器")
        new_task_id, new_run_id = self._rerun_submitter(
            dict(record.request_payload), record.task_id
        )
        return CompensationResult(
            action=action,
            changed=True,
            message=f"已分配新任务 {new_task_id}（{new_run_id}）执行重跑，原目录与原记录未改动",
            diagnosis=diagnosis,
            rerun_task_id=new_task_id,
            rerun_run_id=new_run_id,
        )


__all__ = [
    "LivenessProbe",
    "RerunSubmitter",
    "TaskRecoveryService",
    "classify_task_recovery",
    "inspect_run_artifact",
    "is_local_pid_alive",
    "parse_worker_id",
]
