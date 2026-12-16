"""M4.3 本地指标基线统计与用户可见诊断应用服务（S5-2 拆分后的兼容入口）。

数据采集见 `metrics_collect`，统计计算见 `metrics_stats`，单运行诊断见 `metrics_diagnostics`；
本模块保留全部既有公开/私有导出符号与 monkeypatch 缝隙，外部调用与既有单测无需改动。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from afsim_lg import SCHEMA_VERSION
from afsim_lg.application import metrics_collect as _metrics_collect
from afsim_lg.application import metrics_diagnostics as _metrics_diagnostics
from afsim_lg.application import metrics_stats as _metrics_stats
from afsim_lg.application.export import ExportError, build_run_summary
from afsim_lg.application.formats import format_from_chain
from afsim_lg.application.recovery import (
    LivenessProbe,
    _is_safe_run_id,
    inspect_run_artifact,
    is_local_pid_alive,
    parse_worker_id,
)
from afsim_lg.config import get_settings
from afsim_lg.contract import manifest_schema_version
from afsim_lg.ports.metrics import (
    MEASUREMENT_NOTICE,
    METRICS_SCHEMA_VERSION,
    NO_DATA_LABEL,
    TASK_METRICS_FILE,
    UNKNOWN_BASELINE_GROUP,
    BaselineGroupKey,
    DuplicateRunConflictItem,
    LegacyCompatMetrics,
    MetricsBaselineReport,
    MetricsGroupSnapshot,
    ModelCallsDiagnostics,
    RunDiagnostics,
    compute_latency_stats,
    compute_ratio,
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
    RecoveryUnavailable,
    RecoveryValidationError,
    TaskRecoveryStore,
    WorkerLiveness,
    manifest_integrity_problems,
)

logger = logging.getLogger(__name__)
MODEL_CALLS_FILE = _metrics_collect.MODEL_CALLS_FILE
_BUILTIN_LEGACY_PROBES = _metrics_stats._BUILTIN_LEGACY_PROBES

# 直接透传的纯函数/带缓存函数：保持函数对象身份与 `.cache_clear()` 等属性。
_utc_now_iso = _metrics_collect._utc_now_iso
_git_short_commit = _metrics_collect._git_short_commit
_text_list = _metrics_collect._text_list
_fallback_timing_from_record = _metrics_collect._fallback_timing_from_record
_resolve_authoritative_conclusion = _metrics_collect._resolve_authoritative_conclusion
_pick_latest_record = _metrics_collect._pick_latest_record


def _dataset_version(project_root: str) -> str:
    """基于 schema 版本与资产语料指纹的数据集版本（兼容包装：透传当前 `SCHEMA_VERSION`）。"""
    return _metrics_collect._dataset_version(
        project_root, schema_version=SCHEMA_VERSION
    )


_dataset_version.cache_clear = _metrics_collect._dataset_version.cache_clear  # type: ignore[attr-defined]
_dataset_version.cache_info = _metrics_collect._dataset_version.cache_info  # type: ignore[attr-defined]


def current_baseline_group(
    *,
    max_workers: int | None = None,
    code_commit: str | None = None,
    model_id: str | None = None,
    dataset_version: str | None = None,
) -> BaselineGroupKey:
    """生成当前运行环境的低基数指标分组键（不含凭据、连接串或运行标识）。"""
    return _metrics_collect.current_baseline_group(
        max_workers=max_workers,
        code_commit=code_commit,
        model_id=model_id,
        dataset_version=dataset_version,
        defaults=_compat_defaults(),
    )


def write_task_metrics(run_dir: Path, payload: dict[str, Any]) -> None:
    """容错落盘运行耗时旁路文件；异常仅记告警，不影响任务终态或主结果。"""
    _metrics_collect.write_task_metrics(
        run_dir,
        payload,
        filename=TASK_METRICS_FILE,
        json_mod=json,
        logger_obj=logger,
    )


def read_model_calls_diagnostics(
    run_dir: Path, *, expected_run_id: str | None = None
) -> ModelCallsDiagnostics:
    """只读解析 `model_calls.json`，仅返回脱敏摘要，绝不透出提示词或响应原文。"""
    return _metrics_collect.read_model_calls_diagnostics(
        run_dir,
        expected_run_id=expected_run_id,
        filename=MODEL_CALLS_FILE,
        json_mod=json,
    )


def _read_manifest_dict(run_dir: Path) -> dict[str, Any]:
    """读取运行目录 `manifest.json`（兼容包装：透传当前 `json`）。"""
    return _metrics_collect._read_manifest_dict(run_dir, json_mod=json)


def _merge_terminal_memory_record(
    db_rec: PersistedTaskRecord, mem_rec: PersistedTaskRecord
) -> PersistedTaskRecord:
    """当 DB 任务投影滞留在活跃阶段而内存已达终态时，合并内存终态字段。"""
    return _metrics_collect._merge_terminal_memory_record(
        db_rec,
        mem_rec,
        active_stages=ACTIVE_TASK_STAGES,
        terminal_stages=TERMINAL_TASK_STAGES,
    )


def _default_worker_liveness(
    worker_id: str | None, last_heartbeat_at: datetime | None
) -> tuple[WorkerLiveness, bool]:
    """无注册表探针时按主机名与本机 PID 判断执行者是否仍存活。"""
    return _metrics_collect._default_worker_liveness(
        worker_id,
        last_heartbeat_at,
        parse_worker_fn=parse_worker_id,
        pid_alive_fn=is_local_pid_alive,
    )


def _format_summary_text(
    execution_stage: str,
    result_status: str | None,
    deliverable: bool | None,
    save_status: str | None,
    *,
    has_conflict: bool = False,
) -> str:
    """拼接诊断摘要文案（兼容包装：透传当前 `ACTIVE_TASK_STAGES`）。"""
    return _metrics_diagnostics._format_summary_text(
        execution_stage,
        result_status,
        deliverable,
        save_status,
        has_conflict=has_conflict,
        active_stages=ACTIVE_TASK_STAGES,
    )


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
) -> RunDiagnostics:
    """汇总单次运行的用户可见诊断（四态正交、检查/问题摘要、模型留痕、耗时与恢复建议）。"""
    return _metrics_diagnostics.diagnose_run(
        runs_dir,
        run_id,
        record=record,
        recovery=recovery,
        scenario_id=scenario_id,
        scenario=scenario,
        default_group=default_group,
        liveness_probe=liveness_probe,
        is_active_in_memory=is_active_in_memory,
        defaults=_compat_defaults(),
    )


def evaluate_legacy_compatibility(
    *,
    legacy_fixtures_dir: Path | None = None,
    include_builtin_probe: bool = True,
) -> LegacyCompatMetrics:
    """计算历史报告夹具兼容率；无样本时显式返回「无数据」。"""
    return _metrics_stats.evaluate_legacy_compatibility(
        legacy_fixtures_dir=legacy_fixtures_dir,
        include_builtin_probe=include_builtin_probe,
        defaults=_compat_defaults(),
    )


def _aggregate_group(
    group: BaselineGroupKey,
    observations: Sequence[dict[str, Any]],
    conflicts: Sequence[DuplicateRunConflictItem],
) -> MetricsGroupSnapshot:
    """按基线分组聚合观测（耗时分布、完整报告率、可交付率与入库失败率）。"""
    return _metrics_stats._aggregate_group(
        group,
        observations,
        conflicts,
        defaults=_compat_defaults(),
    )


def collect_baseline_metrics(
    runs_dir: Path,
    *,
    store: TaskRecoveryStore | None = None,
    task_records: Sequence[PersistedTaskRecord] | None = None,
    memory_records: Sequence[PersistedTaskRecord] | None = None,
    limit: int = 200,
    legacy_fixtures_dir: Path | None = None,
    include_builtin_legacy_probe: bool = True,
    db_error_message: str = "",
    liveness_probe: LivenessProbe | None = None,
) -> MetricsBaselineReport:
    """从本地运行目录与持久化任务记录汇总 M4.3 七项可重复指标基线。"""
    return _metrics_collect.collect_baseline_metrics(
        runs_dir,
        store=store,
        task_records=task_records,
        memory_records=memory_records,
        limit=limit,
        legacy_fixtures_dir=legacy_fixtures_dir,
        include_builtin_legacy_probe=include_builtin_legacy_probe,
        db_error_message=db_error_message,
        liveness_probe=liveness_probe,
        defaults=_compat_defaults(),
    )


def _compat_defaults() -> dict[str, Any]:
    """收集当前模块（可能已被 monkeypatch）的符号，注入子模块保留既有缝隙。"""
    return {
        "json": json,
        "logger": logger,
        "SCHEMA_VERSION": SCHEMA_VERSION,
        "MODEL_CALLS_FILE": MODEL_CALLS_FILE,
        "TASK_METRICS_FILE": TASK_METRICS_FILE,
        "get_settings": get_settings,
        "BaselineGroupKey": BaselineGroupKey,
        "_utc_now_iso": _utc_now_iso,
        "_git_short_commit": _git_short_commit,
        "_dataset_version": _dataset_version,
        "_read_manifest_dict": _read_manifest_dict,
        "_text_list": _text_list,
        "_merge_terminal_memory_record": _merge_terminal_memory_record,
        "_fallback_timing_from_record": _fallback_timing_from_record,
        "_default_worker_liveness": _default_worker_liveness,
        "_resolve_authoritative_conclusion": _resolve_authoritative_conclusion,
        "_format_summary_text": _format_summary_text,
        "_pick_latest_record": _pick_latest_record,
        "read_model_calls_diagnostics": read_model_calls_diagnostics,
        "read_task_metrics": read_task_metrics,
        "read_save_attempts": read_save_attempts,
        "merge_save_attempts": merge_save_attempts,
        "write_task_metrics": write_task_metrics,
        "compute_ratio": compute_ratio,
        "compute_latency_stats": compute_latency_stats,
        "inspect_run_artifact": inspect_run_artifact,
        "_is_safe_run_id": _is_safe_run_id,
        "is_local_pid_alive": is_local_pid_alive,
        "parse_worker_id": parse_worker_id,
        "UNKNOWN_BASELINE_GROUP": UNKNOWN_BASELINE_GROUP,
        "ACTIVE_TASK_STAGES": ACTIVE_TASK_STAGES,
        "TERMINAL_TASK_STAGES": TERMINAL_TASK_STAGES,
        "RecoveryUnavailable": RecoveryUnavailable,
        "RecoveryNotFound": RecoveryNotFound,
        "RecoveryValidationError": RecoveryValidationError,
        "RunDiagnostics": RunDiagnostics,
        "MetricsBaselineReport": MetricsBaselineReport,
        "METRICS_SCHEMA_VERSION": METRICS_SCHEMA_VERSION,
        "MEASUREMENT_NOTICE": MEASUREMENT_NOTICE,
        "_aggregate_group": _aggregate_group,
        "evaluate_legacy_compatibility": evaluate_legacy_compatibility,
        "_BUILTIN_LEGACY_PROBES": _BUILTIN_LEGACY_PROBES,
        "build_run_summary": build_run_summary,
        "ExportError": ExportError,
        "manifest_schema_version": manifest_schema_version,
        "manifest_integrity_problems": manifest_integrity_problems,
        "NO_DATA_LABEL": NO_DATA_LABEL,
        "format_from_chain": format_from_chain,
        "collect_baseline_metrics": collect_baseline_metrics,
        "diagnose_run": diagnose_run,
        "current_baseline_group": current_baseline_group,
    }


__all__ = [
    "collect_baseline_metrics",
    "current_baseline_group",
    "diagnose_run",
    "evaluate_legacy_compatibility",
    "read_model_calls_diagnostics",
    "read_task_metrics",
    "write_task_metrics",
]
