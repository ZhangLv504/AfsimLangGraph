"""M4.3 本地指标基线与用户可见诊断端口契约（纯标准库，不依赖存储或 Web 实现）。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal, Sequence

METRICS_SCHEMA_VERSION = 1
TASK_METRICS_FILE = "task_metrics.json"
NO_DATA_LABEL = "无数据"
MEASUREMENT_NOTICE = "仅反映当前本机样本的可重复基线统计，不构成跨环境服务承诺"

StartupKind = Literal["cold", "warm", "unknown"]


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


@dataclass(frozen=True)
class LatencyStats:
    """单类耗时的确定性样本分布（毫秒）。"""

    samples: int
    missing: int
    min_ms: float | None
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None
    max_ms: float | None
    display: str


def compute_latency_stats(
    values: Sequence[float | int | None], *, missing: int = 0
) -> LatencyStats:
    """计算非负有限样本的 min/p50/p95/p99/max；无样本时显式返回「无数据」。"""
    clean: list[float] = []
    missing_count = max(0, int(missing))
    for raw in values:
        if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)):
            missing_count += 1
            continue
        val = float(raw)
        if not math.isfinite(val) or val < 0:
            missing_count += 1
            continue
        clean.append(val)

    if not clean:
        return LatencyStats(
            samples=0,
            missing=missing_count,
            min_ms=None,
            p50_ms=None,
            p95_ms=None,
            p99_ms=None,
            max_ms=None,
            display=NO_DATA_LABEL,
        )

    clean.sort()
    p50 = round(_percentile(clean, 50.0), 2)
    p95 = round(_percentile(clean, 95.0), 2)
    p99 = round(_percentile(clean, 99.0), 2)
    return LatencyStats(
        samples=len(clean),
        missing=missing_count,
        min_ms=round(clean[0], 2),
        p50_ms=p50,
        p95_ms=p95,
        p99_ms=p99,
        max_ms=round(clean[-1], 2),
        display=f"p50 {p50:.1f}ms / p95 {p95:.1f}ms (n={len(clean)})",
    )


@dataclass(frozen=True)
class LatencySlice:
    """按冷/热启动与并发度切片的耗时统计。"""

    startup_kind: StartupKind
    concurrency: int | None
    queue_ms: LatencyStats
    exec_ms: LatencyStats
    save_ms: LatencyStats


@dataclass(frozen=True)
class RatioMetric:
    """带分子、分母、失败数与缺失数的比率指标。"""

    numerator: int
    denominator: int
    failed: int
    missing: int
    rate: float | None
    display: str


def compute_ratio(
    numerator: int,
    denominator: int,
    *,
    failed: int = 0,
    missing: int = 0,
) -> RatioMetric:
    """计算比率；分母 <= 0 时返回 rate=None 与「无数据」。"""
    if denominator <= 0:
        return RatioMetric(
            numerator=max(0, numerator),
            denominator=0,
            failed=max(0, failed),
            missing=max(0, missing),
            rate=None,
            display=NO_DATA_LABEL,
        )
    rate = round(numerator / denominator, 4)
    pct = round(rate * 100.0, 1)
    return RatioMetric(
        numerator=numerator,
        denominator=denominator,
        failed=max(0, failed),
        missing=max(0, missing),
        rate=rate,
        display=f"{pct}% ({numerator}/{denominator})",
    )


@dataclass(frozen=True)
class DeliverableBreakdown:
    """完整报告中的可交付比例与结果状态分布。"""

    complete_reports: int
    deliverable_true: int
    deliverable_false: int
    deliverable_unknown: int
    passed: int
    degraded: int
    approximated: int
    failed: int
    unsupported: int
    unknown: int
    rate: float | None
    display: str


@dataclass(frozen=True)
class DbSaveMetrics:
    """数据库入库失败率（未启用数据库不计入分母，重试/补录单列）。"""

    attempted: int
    saved: int
    failed: int
    disabled: int
    unknown: int
    retried: int
    failure_rate: float | None
    display: str


@dataclass(frozen=True)
class DuplicateRunConflictItem:
    """单条重复运行冲突排障样本（仅下钻排障用，不作指标标签）。"""

    run_id: str
    task_ids: tuple[str, ...]
    count: int


@dataclass(frozen=True)
class DuplicateRunMetrics:
    """重复运行冲突数统计（目标为 0）。"""

    conflict_count: int
    checked_runs: int
    samples: tuple[DuplicateRunConflictItem, ...] = ()


@dataclass(frozen=True)
class LegacyFixtureFailure:
    """历史夹具解读失败明细。"""

    fixture_name: str
    reason: str


@dataclass(frozen=True)
class LegacyCompatMetrics:
    """历史夹具兼容率统计。"""

    supported_total: int
    readable_count: int
    failed_count: int
    missing_count: int
    rate: float | None
    display: str
    failures: tuple[LegacyFixtureFailure, ...] = ()


@dataclass(frozen=True)
class BaselineGroupKey:
    """低基数指标分组键（严禁包含 run_id 或 task_id）。"""

    code_commit: str
    config_digest: str
    model_id: str
    dataset_version: str


UNKNOWN_BASELINE_GROUP = BaselineGroupKey(
    code_commit="unknown",
    config_digest="unknown",
    model_id="unknown",
    dataset_version="unknown",
)


@dataclass(frozen=True)
class MetricsGroupSnapshot:
    """单分组（或全局汇总）的基线指标快照。"""

    group: BaselineGroupKey
    total_runs: int
    finished_expected_runs: int
    missing_timing_runs: int
    queue_ms: LatencyStats
    exec_ms: LatencyStats
    save_ms: LatencyStats
    latency_slices: tuple[LatencySlice, ...]
    complete_report_rate: RatioMetric
    deliverable: DeliverableBreakdown
    db_save: DbSaveMetrics
    duplicate_conflicts: DuplicateRunMetrics


@dataclass(frozen=True)
class MetricsBaselineReport:
    """M4.3 指标基线汇总报告。"""

    schema_version: int
    generated_at: str
    measurement_notice: str
    db_available: bool
    db_message: str
    overall: MetricsGroupSnapshot
    groups: tuple[MetricsGroupSnapshot, ...]
    legacy_compat: LegacyCompatMetrics


@dataclass(frozen=True)
class ModelCallItem:
    """单次模型调用的用户可见脱敏摘要（不含提示词或响应原文）。"""

    stage: str
    model: str
    ok: bool
    elapsed_sec: float | None = None
    error_category: str = ""
    truncated: bool = False


@dataclass(frozen=True)
class ModelCallStageSummary:
    """按阶段汇总的模型调用统计。"""

    stage: str
    calls: int
    failed: int
    elapsed_sec: float


@dataclass(frozen=True)
class ModelCallsDiagnostics:
    """单次运行的模型调用留痕诊断。"""

    available: bool
    total_calls: int = 0
    failed_calls: int = 0
    total_elapsed_sec: float = 0.0
    models: tuple[str, ...] = ()
    by_stage: tuple[ModelCallStageSummary, ...] = ()
    calls: tuple[ModelCallItem, ...] = ()


@dataclass(frozen=True)
class RunTimingDiagnostics:
    """单次运行耗时诊断。"""

    queue_ms: float | None = None
    exec_ms: float | None = None
    save_ms: float | None = None
    startup_kind: StartupKind = "unknown"
    concurrency: int | None = None


@dataclass(frozen=True)
class RunDiagnostics:
    """单次运行面向用户的完整可观测诊断视图（四态正交 + 验收/模型/恢复/分组）。"""

    run_id: str
    task_id: str | None
    scenario_id: int | None
    execution_stage: str
    result_status: str | None
    deliverable: bool | None
    save_status: str | None
    summary_text: str
    manifest_state: str
    manifest_version: int | None
    error_code: str | None = None
    fail_reason: str = ""
    parse_error: str = ""
    mode: str | None = None
    format: str | None = None
    behavior_layer: str | None = None
    degradations: tuple[str, ...] = ()
    default_fallbacks: tuple[str, ...] = ()
    checks_total: int = 0
    checks_passed: int = 0
    checks_failed: int = 0
    checks_warnings: int = 0
    issues: tuple[dict[str, Any], ...] = ()
    model_calls: ModelCallsDiagnostics = ModelCallsDiagnostics(available=False)
    timing: RunTimingDiagnostics = RunTimingDiagnostics()
    has_temp_files: bool = False
    temp_files: tuple[str, ...] = ()
    recovery_classification: str | None = None
    recovery_diagnostic: str = ""
    available_actions: tuple[str, ...] = ()
    group: BaselineGroupKey | None = None


__all__ = [
    "BaselineGroupKey",
    "DbSaveMetrics",
    "DeliverableBreakdown",
    "DuplicateRunConflictItem",
    "DuplicateRunMetrics",
    "LatencySlice",
    "LatencyStats",
    "LegacyCompatMetrics",
    "LegacyFixtureFailure",
    "MEASUREMENT_NOTICE",
    "METRICS_SCHEMA_VERSION",
    "MetricsBaselineReport",
    "MetricsGroupSnapshot",
    "ModelCallItem",
    "ModelCallStageSummary",
    "ModelCallsDiagnostics",
    "NO_DATA_LABEL",
    "RatioMetric",
    "RunDiagnostics",
    "RunTimingDiagnostics",
    "StartupKind",
    "TASK_METRICS_FILE",
    "UNKNOWN_BASELINE_GROUP",
    "compute_latency_stats",
    "compute_ratio",
]
