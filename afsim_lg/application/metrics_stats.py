"""M4.3 指标统计计算（S5-2 从 metrics.py 拆出，纯内部结构重构）。

职责边界：
- 历史报告夹具兼容率（内置探针与夹具目录）；
- 基线分组观测聚合（耗时分布、完整报告率、可交付率、入库失败率与重复运行冲突）。

不包含磁盘/数据库采集与单运行诊断；对上层符号的兼容导出由
`afsim_lg.application.metrics` 负责。
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

from afsim_lg import SCHEMA_VERSION
from afsim_lg.application.export import ExportError, build_run_summary
from afsim_lg.application.recovery import inspect_run_artifact
from afsim_lg.contract import manifest_schema_version
from afsim_lg.ports.metrics import (
    NO_DATA_LABEL,
    BaselineGroupKey,
    DbSaveMetrics,
    DeliverableBreakdown,
    DuplicateRunConflictItem,
    DuplicateRunMetrics,
    LatencySlice,
    LegacyCompatMetrics,
    LegacyFixtureFailure,
    MetricsGroupSnapshot,
    StartupKind,
    compute_latency_stats,
    compute_ratio,
)
from afsim_lg.ports.recovery import (
    RunArtifactReport,
    manifest_integrity_problems,
)


def _dep(defaults: dict[str, Any] | None, name: str, fallback: Any) -> Any:
    """依赖注入优先，否则回落到本模块默认实现（支持无 defaults 独立直调）。"""
    if defaults is not None:
        value = defaults.get(name)
        if value is not None:
            return value
    return fallback


_BUILTIN_LEGACY_PROBES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("v1_minimal_failed", {"status": "failed"}),
    (
        "v1_passed_with_mission_and_attempts_list",
        {
            "status": "passed",
            "mission": {"ok": True},
            "attempts": [{"status": "passed"}],
            "checks": [],
        },
    ),
    (
        "v2_standard_passed",
        {
            "schema_version": SCHEMA_VERSION,
            "run_id": "probe-v2-passed",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    ),
)


def evaluate_legacy_compatibility(
    *,
    legacy_fixtures_dir: Path | None = None,
    include_builtin_probe: bool = True,
    defaults: dict[str, Any] | None = None,
) -> LegacyCompatMetrics:
    """计算历史报告夹具兼容率；无样本时显式返回「无数据」。"""
    inspect_fn = _dep(defaults, "inspect_run_artifact", inspect_run_artifact)
    build_summary_fn = _dep(defaults, "build_run_summary", build_run_summary)
    export_error_cls = _dep(defaults, "ExportError", ExportError)
    ratio_fn = _dep(defaults, "compute_ratio", compute_ratio)
    no_data_label = _dep(defaults, "NO_DATA_LABEL", NO_DATA_LABEL)
    probes = _dep(defaults, "_BUILTIN_LEGACY_PROBES", _BUILTIN_LEGACY_PROBES)
    schema_version_fn = _dep(
        defaults, "manifest_schema_version", manifest_schema_version
    )
    integrity_fn = _dep(
        defaults, "manifest_integrity_problems", manifest_integrity_problems
    )
    if legacy_fixtures_dir is not None:
        root = Path(legacy_fixtures_dir)
        if not root.is_dir():
            return LegacyCompatMetrics(
                supported_total=0,
                readable_count=0,
                failed_count=0,
                missing_count=1,
                rate=None,
                display=no_data_label,
                failures=(LegacyFixtureFailure(str(root), "历史夹具目录不存在"),),
            )
        dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
        readable = 0
        failures: list[LegacyFixtureFailure] = []
        for entry in dirs:
            artifact = inspect_fn(root, entry.name)
            if artifact.manifest_state != "valid":
                failures.append(
                    LegacyFixtureFailure(
                        entry.name,
                        artifact.manifest_error or f"manifest_state={artifact.manifest_state}",
                    )
                )
                continue
            try:
                summary = build_summary_fn(entry)
            except export_error_cls as exc:
                failures.append(LegacyFixtureFailure(entry.name, str(exc)))
                continue
            if summary.get("schema_version") is None:
                failures.append(LegacyFixtureFailure(entry.name, "报告 schema_version 不可识别"))
                continue
            readable += 1
        ratio = ratio_fn(readable, len(dirs), failed=len(failures))
        return LegacyCompatMetrics(
            supported_total=len(dirs),
            readable_count=readable,
            failed_count=len(failures),
            missing_count=0,
            rate=ratio.rate,
            display=ratio.display,
            failures=tuple(failures),
        )

    if not include_builtin_probe:
        return LegacyCompatMetrics(
            supported_total=0,
            readable_count=0,
            failed_count=0,
            missing_count=0,
            rate=None,
            display=no_data_label,
        )

    readable = 0
    failures = []
    for name, payload in probes:
        try:
            ver = schema_version_fn(payload)
            problems = integrity_fn(payload, ver)
        except ValueError as exc:
            failures.append(LegacyFixtureFailure(name, str(exc)))
            continue
        if problems:
            failures.append(LegacyFixtureFailure(name, "；".join(problems)))
            continue
        readable += 1
    total = len(probes)
    ratio = ratio_fn(readable, total, failed=len(failures))
    return LegacyCompatMetrics(
        supported_total=total,
        readable_count=readable,
        failed_count=len(failures),
        missing_count=0,
        rate=ratio.rate,
        display=ratio.display,
        failures=tuple(failures),
    )


def _aggregate_group(
    group: BaselineGroupKey,
    observations: Sequence[dict[str, Any]],
    conflicts: Sequence[DuplicateRunConflictItem],
    *,
    defaults: dict[str, Any] | None = None,
) -> MetricsGroupSnapshot:
    """按基线分组聚合观测（耗时分布、完整报告率、可交付率与入库失败率）。"""
    latency_fn = _dep(defaults, "compute_latency_stats", compute_latency_stats)
    ratio_fn = _dep(defaults, "compute_ratio", compute_ratio)
    queue_vals: list[float | None] = []
    exec_vals: list[float | None] = []
    save_vals: list[float | None] = []
    slice_buckets: dict[
        tuple[StartupKind, int | None],
        tuple[list[float | None], list[float | None], list[float | None]],
    ] = {}

    finished_expected_runs = 0
    missing_timing_runs = 0
    complete_reports = 0
    incomplete_or_missing_reports = 0

    deliverable_true = 0
    deliverable_false = 0
    deliverable_unknown = 0
    status_counts: dict[str, int] = defaultdict(int)

    attempted = 0
    saved = 0
    failed = 0
    disabled = 0
    save_unknown = 0
    retried = 0

    for obs in observations:
        finished_expected: bool = obs["finished_expected"]
        artifact: RunArtifactReport = obs["artifact"]
        save_status: str | None = obs["save_status"]
        q_ms: float | None = obs["queue_ms"]
        e_ms: float | None = obs["exec_ms"]
        s_ms: float | None = obs["save_ms"]
        startup_kind: StartupKind = obs["startup_kind"]
        concurrency: int | None = obs["concurrency"]

        if finished_expected:
            finished_expected_runs += 1
            if q_ms is None or e_ms is None:
                missing_timing_runs += 1
            if artifact.manifest_state == "valid":
                complete_reports += 1
                obs_deliverable = obs["deliverable"]
                if obs_deliverable is True:
                    deliverable_true += 1
                elif obs_deliverable is False:
                    deliverable_false += 1
                else:
                    deliverable_unknown += 1
                r_status = obs["result_status"] or "unknown"
                if r_status in {"passed", "degraded", "approximated", "failed", "unsupported"}:
                    status_counts[r_status] += 1
                else:
                    status_counts["unknown"] += 1
            else:
                incomplete_or_missing_reports += 1

        if finished_expected or q_ms is not None or e_ms is not None or s_ms is not None:
            expect_save = save_status in {"saved", "failed"} or s_ms is not None
            bucket = slice_buckets.setdefault(
                (startup_kind, concurrency), ([], [], [])
            )
            if finished_expected or q_ms is not None:
                queue_vals.append(q_ms)
                bucket[0].append(q_ms)
            if finished_expected or e_ms is not None:
                exec_vals.append(e_ms)
                bucket[1].append(e_ms)
            if expect_save:
                save_vals.append(s_ms)
                bucket[2].append(s_ms)

        prior_save_failures = int(obs.get("prior_save_failures") or 0)
        retry_count = int(obs.get("retry_count") or 0)
        if save_status == "disabled" and prior_save_failures == 0:
            disabled += 1
        elif save_status == "failed":
            n_fail = max(1, prior_save_failures)
            failed += n_fail
            attempted += n_fail
        elif save_status == "saved":
            if prior_save_failures > 0:
                failed += prior_save_failures
                saved += 1
                attempted += prior_save_failures + 1
            else:
                saved += 1
                attempted += 1
        else:
            if prior_save_failures > 0:
                failed += prior_save_failures
                attempted += prior_save_failures
            else:
                save_unknown += 1

        if retry_count > 0:
            retried += retry_count

    slices = tuple(
        LatencySlice(
            startup_kind=kind,
            concurrency=conc,
            queue_ms=latency_fn(q_list),
            exec_ms=latency_fn(e_list),
            save_ms=latency_fn(s_list),
        )
        for (kind, conc), (q_list, e_list, s_list) in sorted(
            slice_buckets.items(),
            key=lambda kv: (kv[0][0], kv[0][1] if kv[0][1] is not None else 0),
        )
    )

    complete_ratio = ratio_fn(
        complete_reports,
        finished_expected_runs,
        failed=incomplete_or_missing_reports,
    )
    deliv_ratio = ratio_fn(
        deliverable_true,
        complete_reports,
        failed=deliverable_false,
        missing=deliverable_unknown,
    )
    db_fail_ratio = ratio_fn(failed, attempted, failed=failed, missing=save_unknown)

    return MetricsGroupSnapshot(
        group=group,
        total_runs=len(observations),
        finished_expected_runs=finished_expected_runs,
        missing_timing_runs=missing_timing_runs,
        queue_ms=latency_fn(queue_vals),
        exec_ms=latency_fn(exec_vals),
        save_ms=latency_fn(save_vals),
        latency_slices=slices,
        complete_report_rate=complete_ratio,
        deliverable=DeliverableBreakdown(
            complete_reports=complete_reports,
            deliverable_true=deliverable_true,
            deliverable_false=deliverable_false,
            deliverable_unknown=deliverable_unknown,
            passed=status_counts["passed"],
            degraded=status_counts["degraded"],
            approximated=status_counts["approximated"],
            failed=status_counts["failed"],
            unsupported=status_counts["unsupported"],
            unknown=status_counts["unknown"],
            rate=deliv_ratio.rate,
            display=deliv_ratio.display,
        ),
        db_save=DbSaveMetrics(
            attempted=attempted,
            saved=saved,
            failed=failed,
            disabled=disabled,
            unknown=save_unknown,
            retried=retried,
            failure_rate=db_fail_ratio.rate,
            display=db_fail_ratio.display,
        ),
        duplicate_conflicts=DuplicateRunMetrics(
            conflict_count=len(conflicts),
            checked_runs=len(observations),
            samples=tuple(conflicts[:20]),
        ),
    )

__all__ = [
    "_BUILTIN_LEGACY_PROBES",
    "_aggregate_group",
    "evaluate_legacy_compatibility",
]
