"""M4.3 单运行用户可见诊断（S5-2 从 metrics.py 拆出，纯内部结构重构）。

职责边界：
- 单次运行的四态正交诊断、检查/问题摘要、模型留痕与耗时汇总；
- 数据库/磁盘/内存结论冲突时的权威裁决展示与摘要文案。

数据采集原语位于 metrics_collect；对上层符号的兼容导出由
`afsim_lg.application.metrics` 负责。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Collection

from afsim_lg.application.formats import format_from_chain
from afsim_lg.application.metrics_collect import (
    _default_worker_liveness,
    _fallback_timing_from_record,
    _read_manifest_dict,
    _resolve_authoritative_conclusion,
    _text_list,
    read_model_calls_diagnostics,
)
from afsim_lg.application.recovery import (
    LivenessProbe,
    _is_safe_run_id,
    inspect_run_artifact,
)
from afsim_lg.ports.metrics import (
    UNKNOWN_BASELINE_GROUP,
    BaselineGroupKey,
    RunDiagnostics,
    merge_save_attempts,
    read_save_attempts,
    read_task_metrics,
)
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    TERMINAL_TASK_STAGES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryDiagnosis,
    RecoveryNotFound,
    RecoveryValidationError,
)


def _dep(defaults: dict[str, Any] | None, name: str, fallback: Any) -> Any:
    """依赖注入优先，否则回落到本模块默认实现（支持无 defaults 独立直调）。"""
    if defaults is not None:
        value = defaults.get(name)
        if value is not None:
            return value
    return fallback


def _format_summary_text(
    execution_stage: str,
    result_status: str | None,
    deliverable: bool | None,
    save_status: str | None,
    *,
    has_conflict: bool = False,
    active_stages: Collection[str] | None = None,
) -> str:
    active = ACTIVE_TASK_STAGES if active_stages is None else active_stages
    if execution_stage in active:
        exec_part = "执行进行中"
    elif execution_stage == "error":
        exec_part = "执行异常中断"
    elif execution_stage == "done":
        exec_part = "执行完成"
    else:
        exec_part = "执行状态未知"

    if deliverable is True:
        deliv_part = "已降级交付" if result_status == "degraded" else "已交付"
    elif result_status == "unsupported":
        deliv_part = "请求超出支持范围，未交付"
    elif deliverable is False:
        deliv_part = "未交付"
    else:
        deliv_part = "交付结论未知"

    if has_conflict:
        deliv_part = f"{deliv_part}（与本地报告冲突）"

    save_part = {
        "saved": "已入库",
        "failed": "入库失败",
        "disabled": "未启用数据库",
    }.get(save_status or "", "保存状态未知")
    return f"{exec_part} · {deliv_part} · {save_part}"


def diagnose_run(
    runs_dir: Path,
    run_id: str,
    *,
    record: PersistedTaskRecord | None = None,
    recovery: RecoveryDiagnosis | None = None,
    scenario_id: int | None = None,
    scenario: LinkedScenarioSummary | None = None,
    default_group: BaselineGroupKey | None = None,
    liveness_probe: LivenessProbe | None = None,
    is_active_in_memory: bool = False,
    defaults: dict[str, Any] | None = None,
) -> RunDiagnostics:
    """汇总单次运行的用户可见诊断（四态正交、检查/问题摘要、模型留痕、耗时与恢复建议）。"""
    safe_run_id_fn = _dep(defaults, "_is_safe_run_id", _is_safe_run_id)
    validation_error_cls = _dep(
        defaults, "RecoveryValidationError", RecoveryValidationError
    )
    not_found_cls = _dep(defaults, "RecoveryNotFound", RecoveryNotFound)
    inspect_fn = _dep(defaults, "inspect_run_artifact", inspect_run_artifact)
    read_manifest_fn = _dep(defaults, "_read_manifest_dict", _read_manifest_dict)
    read_task_metrics_fn = _dep(defaults, "read_task_metrics", read_task_metrics)
    read_model_calls_fn = _dep(
        defaults, "read_model_calls_diagnostics", read_model_calls_diagnostics
    )
    fallback_timing_fn = _dep(
        defaults, "_fallback_timing_from_record", _fallback_timing_from_record
    )
    active_stages = _dep(defaults, "ACTIVE_TASK_STAGES", ACTIVE_TASK_STAGES)
    terminal_stages = _dep(defaults, "TERMINAL_TASK_STAGES", TERMINAL_TASK_STAGES)
    default_liveness_fn = _dep(
        defaults, "_default_worker_liveness", _default_worker_liveness
    )
    resolve_conclusion_fn = _dep(
        defaults,
        "_resolve_authoritative_conclusion",
        _resolve_authoritative_conclusion,
    )
    format_from_chain_fn = _dep(defaults, "format_from_chain", format_from_chain)
    read_save_attempts_fn = _dep(
        defaults, "read_save_attempts", read_save_attempts
    )
    merge_save_attempts_fn = _dep(
        defaults, "merge_save_attempts", merge_save_attempts
    )
    unknown_group = _dep(defaults, "UNKNOWN_BASELINE_GROUP", UNKNOWN_BASELINE_GROUP)
    text_list_fn = _dep(defaults, "_text_list", _text_list)
    format_summary_fn = _dep(
        defaults, "_format_summary_text", _format_summary_text
    )
    run_diag_cls = _dep(defaults, "RunDiagnostics", RunDiagnostics)
    if not safe_run_id_fn(run_id):
        raise validation_error_cls("运行标识非法，无法读取诊断信息")
    root = Path(runs_dir).resolve()
    target = (root / run_id).resolve()
    if root not in target.parents:
        raise validation_error_cls("运行目录越出受管根目录")
    if not target.is_dir() and record is None and scenario is None:
        raise not_found_cls(f"运行目录与任务记录均不存在：{run_id}")

    artifact = inspect_fn(root, run_id)
    manifest = read_manifest_fn(target)
    expected_task_ids = {record.task_id} if record is not None else None
    sidecar = read_task_metrics_fn(
        target, expected_run_id=run_id, expected_task_ids=expected_task_ids
    )
    model_calls = read_model_calls_fn(target, expected_run_id=run_id)
    timing = fallback_timing_fn(record, sidecar)

    raw_checks = manifest.get("checks")
    checks_total = 0
    checks_passed = 0
    checks_failed = 0
    checks_warnings = 0
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict):
                continue
            checks_total += 1
            if item.get("ok") is True:
                checks_passed += 1
            else:
                checks_failed += 1
            if item.get("severity") == "warning":
                checks_warnings += 1

    raw_issues = manifest.get("issues")
    issues: list[dict[str, Any]] = []
    if isinstance(raw_issues, list):
        for item in raw_issues:
            if not isinstance(item, dict):
                continue
            issues.append(
                {
                    "code": str(item.get("code") or ""),
                    "path": str(item.get("path") or ""),
                    "severity": (
                        str(item["severity"])
                        if isinstance(item.get("severity"), str)
                        else ""
                    ),
                    "message": str(item.get("message") or ""),
                }
            )

    sidecar_stage = (
        str(sidecar["execution_stage"])
        if sidecar and isinstance(sidecar.get("execution_stage"), str)
        else None
    )
    if record is not None:
        if record.stage in active_stages:
            probe = liveness_probe or default_liveness_fn
            liveness, _owned = probe(record.worker_id, record.last_heartbeat_at)
            projection_stale = (
                not is_active_in_memory
                and liveness == "dead"
                and scenario is not None
                and artifact.manifest_state == "valid"
                and sidecar_stage != "error"
            )
            if sidecar_stage in terminal_stages:
                execution_stage = sidecar_stage
            elif projection_stale:
                execution_stage = "done"
            else:
                execution_stage = record.stage
        else:
            execution_stage = record.stage
    elif sidecar_stage:
        execution_stage = sidecar_stage
    elif artifact.manifest_state == "valid" or scenario is not None:
        execution_stage = "done"
    elif artifact.manifest_state in {
        "unreadable",
        "incomplete",
        "unsupported_version",
        "run_id_mismatch",
    }:
        execution_stage = "error"
    else:
        execution_stage = "unknown"

    if execution_stage in active_stages:
        result_status, deliverable, conflicts = None, None, []
    else:
        result_status, deliverable, conflicts = resolve_conclusion_fn(
            artifact, record, scenario, sidecar_stage=sidecar_stage
        )
    effective_scenario_id = (
        scenario_id
        if scenario_id is not None
        else (
            record.scenario_id
            if record is not None and record.scenario_id is not None
            else (scenario.scenario_id if scenario is not None else None)
        )
    )
    save_status = (
        (record.save_status if record else None)
        or (sidecar.get("save_status") if sidecar else None)
        or ("saved" if effective_scenario_id is not None else None)
    )
    summary_dict = (
        record.result_summary
        if (record is not None and isinstance(record.result_summary, dict))
        else {}
    )
    disk_attempts = (
        read_save_attempts_fn(
            target, expected_run_id=run_id, expected_task_ids=expected_task_ids
        )
        if target.is_dir()
        else []
    )
    merged_attempts = merge_save_attempts_fn(
        summary_dict.get("save_attempts"), disk_attempts
    )
    has_successful_backfill = any(
        a["kind"] == "backfill" and a["ok"] for a in merged_attempts
    )
    if (
        (record is None or record.save_status is None)
        and save_status != "saved"
        and has_successful_backfill
    ):
        save_status = "saved"

    mode = manifest.get("mode") if isinstance(manifest.get("mode"), str) else None
    if not mode and record and isinstance(record.request_payload, dict):
        raw_mode = record.request_payload.get("mode")
        mode = str(raw_mode) if raw_mode else None

    fmt = manifest.get("format") if isinstance(manifest.get("format"), str) else None
    if not fmt and isinstance(manifest.get("chain"), str):
        fmt = format_from_chain_fn(manifest.get("chain"))
    if not fmt and record and isinstance(record.request_payload, dict):
        raw_fmt = record.request_payload.get("format")
        fmt = str(raw_fmt) if raw_fmt else None

    behavior_layer = artifact.behavior_layer or (
        str(manifest["behavior_layer"])
        if isinstance(manifest.get("behavior_layer"), str)
        else None
    )
    fail_reason = artifact.fail_reason or (
        str(manifest.get("fail_reason") or "")
        if isinstance(manifest.get("fail_reason"), str)
        else ""
    )
    if not fail_reason and artifact.manifest_error:
        fail_reason = artifact.manifest_error
    error_code = artifact.error_code or (
        str(manifest["error_code"])
        if isinstance(manifest.get("error_code"), str)
        else None
    )
    parse_error = (
        str(manifest.get("parse_error") or "")
        if isinstance(manifest.get("parse_error"), str)
        else ""
    )

    group = (
        (sidecar.get("group") if sidecar else None)
        or default_group
        or unknown_group
    )
    rec_class = recovery.classification if recovery else None
    rec_diag = recovery.diagnostic if recovery else ""
    rec_actions = recovery.available_actions if recovery else ()
    if conflicts:
        rec_class = "inconsistent"
        rec_diag = (
            "运行报告与数据库已记录结论不一致（"
            + "；".join(conflicts)
            + "），以数据库记录为准，需人工核对"
        )
        rec_actions = ()
    return run_diag_cls(
        run_id=run_id,
        task_id=record.task_id if record else None,
        scenario_id=effective_scenario_id,
        execution_stage=execution_stage,
        result_status=result_status,
        deliverable=deliverable,
        save_status=save_status,
        summary_text=format_summary_fn(
            execution_stage,
            result_status,
            deliverable,
            save_status,
            has_conflict=bool(conflicts),
        ),
        manifest_state=artifact.manifest_state,
        manifest_version=artifact.manifest_version,
        error_code=error_code,
        fail_reason=fail_reason,
        parse_error=parse_error,
        mode=mode,
        format=fmt,
        behavior_layer=behavior_layer,
        degradations=text_list_fn(manifest.get("degradations")),
        default_fallbacks=text_list_fn(manifest.get("default_fallbacks")),
        checks_total=checks_total,
        checks_passed=checks_passed,
        checks_failed=checks_failed,
        checks_warnings=checks_warnings,
        issues=tuple(issues),
        model_calls=model_calls,
        timing=timing,
        has_temp_files=artifact.has_temp_files,
        temp_files=artifact.temp_files,
        recovery_classification=rec_class,
        recovery_diagnostic=rec_diag,
        available_actions=rec_actions,
        group=group,
    )

__all__ = [
    "_format_summary_text",
    "diagnose_run",
]
