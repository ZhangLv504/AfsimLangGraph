"""恢复诊断分类规则（S5-4 从 recovery.py 拆出，纯内部结构重构）。

职责边界：
- `_IMPORT_FAILURE_STATES`：报告不可导入状态集合；
- `classify_task_recovery`：按 §8.2 规则表把任务行、产物、方案与存活结论归类；
- `_deliver_message` / `_artifact_summary`：交付提示语与报告摘要投影。

仅依赖 `recovery_inspect` 与 `ports` 契约，不包含人工补偿编排或存储访问；
对外兼容导出由 `afsim_lg.application.recovery` 负责。
"""

from __future__ import annotations

from typing import Any, Callable

from afsim_lg.application.recovery_inspect import _conclusion_conflicts
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryAction,
    RecoveryDiagnosis,
    RunArtifactReport,
    WorkerLiveness,
)

_IMPORT_FAILURE_STATES: frozenset[str] = frozenset(
    {"unreadable", "incomplete", "unsupported_version", "run_id_mismatch", "invalid_path"}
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
    conflicts_fn: Callable[..., list[str]] | None = None,
    import_failure_states: Any | None = None,
    active_stages: Any | None = None,
    diagnosis_cls: Callable[..., RecoveryDiagnosis] | None = None,
) -> RecoveryDiagnosis:
    """按 §8.2 规则表将任务、产物与数据库状态归类为恢复诊断结论。

    原则：已记录的交付结论只能被一致的报告确认，不能被改写；重跑只在明确列出
    `rerun` 动作时允许，且每个原任务只允许登记一次重跑。
    """
    check_conflicts = (
        conflicts_fn if conflicts_fn is not None else _conclusion_conflicts
    )
    import_failure = (
        import_failure_states
        if import_failure_states is not None
        else _IMPORT_FAILURE_STATES
    )
    active_set = active_stages if active_stages is not None else ACTIVE_TASK_STAGES
    diagnosis_factory = (
        diagnosis_cls if diagnosis_cls is not None else RecoveryDiagnosis
    )

    has_request = bool(
        isinstance(record.request_payload, dict)
        and str(record.request_payload.get("requirement") or "").strip()
    )
    active = record.stage in active_set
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
        return diagnosis_factory(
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
            conflicts = check_conflicts(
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

    if artifact.manifest_state in import_failure:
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
        conflicts = check_conflicts(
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


__all__ = [
    "_IMPORT_FAILURE_STATES",
    "_artifact_summary",
    "_deliver_message",
    "classify_task_recovery",
]
