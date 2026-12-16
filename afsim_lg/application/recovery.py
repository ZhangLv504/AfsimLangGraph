"""任务重启诊断与人工补偿应用服务（按 §8.2 只读核对，严禁自动覆盖或双执行；S5-4 拆分后的兼容入口与人工补偿协调）。

职责边界：
- `TaskRecoveryService`：诊断列表/单任务诊断与五类人工补偿动作；
- 进程内重跑去重原语（`_INFLIGHT_RERUNS_LOCK` / `_INFLIGHT_RERUNS` 等）；
- 兼容包装与全部既有公开/私有导出，透传本模块 monkeypatch 缝隙。

产物与执行者探测原语见 `recovery_inspect`，恢复分类规则见 `recovery_classify`；
既有调用方可继续从本模块导入全部既有符号。
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from afsim_lg.application import recovery_classify as _recovery_classify
from afsim_lg.application import recovery_inspect as _recovery_inspect
from afsim_lg.application.recovery_classify import (
    _IMPORT_FAILURE_STATES,
    _artifact_summary,
    _deliver_message,
)
from afsim_lg.application.recovery_inspect import (
    _conclusion_conflicts,
    _is_safe_run_id,
    _scan_temp_files,
    is_local_pid_alive,
    parse_worker_id,
)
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
_INFLIGHT_RERUNS_LOCK = threading.Lock()
_INFLIGHT_RERUNS: dict[tuple[str, str], threading.Event] = {}
# 兼容导出：原模块私有常量，外部按旧路径仍可读取。
_SAFE_TEMP_NAMES = _recovery_inspect._SAFE_TEMP_NAMES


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


def inspect_run_artifact(runs_dir: Path, run_id: str | None) -> RunArtifactReport:
    """只读检查运行目录产物与 `manifest.json`（兼容包装：透传当前模块符号）。"""
    return _recovery_inspect.inspect_run_artifact(
        runs_dir,
        run_id,
        json_mod=json,
        schema_version_fn=manifest_schema_version,
        integrity_problems_fn=manifest_integrity_problems,
        is_safe_run_id_fn=_is_safe_run_id,
        scan_temp_files_fn=_scan_temp_files,
        deliverable_statuses=DELIVERABLE_STATUSES,
        artifact_cls=RunArtifactReport,
    )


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
    return _recovery_classify.classify_task_recovery(
        record,
        artifact,
        scenario,
        liveness,
        owned_by_current=owned_by_current,
        rerun_confirmed=rerun_confirmed,
        rerun_in_progress=rerun_in_progress,
        rerun_stale=rerun_stale,
        sidecar_stage=sidecar_stage,
        conflicts_fn=_conclusion_conflicts,
        import_failure_states=_IMPORT_FAILURE_STATES,
        active_stages=ACTIVE_TASK_STAGES,
        diagnosis_cls=RecoveryDiagnosis,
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
