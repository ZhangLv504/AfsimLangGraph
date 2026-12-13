"""M4.3 本地指标基线统计与用户可见诊断应用服务（只读统计，不依赖 Web/DB/Viz）。"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

from afsim_lg import SCHEMA_VERSION
from afsim_lg.application.export import ExportError, build_run_summary
from afsim_lg.application.formats import format_from_chain
from afsim_lg.application.recovery import _is_safe_run_id, inspect_run_artifact
from afsim_lg.config import get_settings
from afsim_lg.contract import manifest_schema_version
from afsim_lg.ports.metrics import (
    MEASUREMENT_NOTICE,
    METRICS_SCHEMA_VERSION,
    NO_DATA_LABEL,
    TASK_METRICS_FILE,
    BaselineGroupKey,
    DbSaveMetrics,
    DeliverableBreakdown,
    DuplicateRunConflictItem,
    DuplicateRunMetrics,
    LatencySlice,
    LegacyCompatMetrics,
    LegacyFixtureFailure,
    MetricsBaselineReport,
    MetricsGroupSnapshot,
    ModelCallItem,
    ModelCallsDiagnostics,
    ModelCallStageSummary,
    RunDiagnostics,
    RunTimingDiagnostics,
    StartupKind,
    compute_latency_stats,
    compute_ratio,
)
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    PersistedTaskRecord,
    RecoveryDiagnosis,
    RecoveryNotFound,
    RecoveryUnavailable,
    RecoveryValidationError,
    RunArtifactReport,
    TaskRecoveryStore,
    manifest_integrity_problems,
)

logger = logging.getLogger(__name__)
MODEL_CALLS_FILE = "model_calls.json"


def _utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


@lru_cache(maxsize=4)
def _git_short_commit(project_root: str) -> str:
    env_commit = os.getenv("AFSIM_CODE_COMMIT", "").strip()
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=project_root,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0:
            rev = proc.stdout.strip()
            if rev:
                return rev
    except (OSError, subprocess.SubprocessError):
        pass
    return env_commit or "unknown"


@lru_cache(maxsize=4)
def _dataset_version(project_root: str) -> str:
    base = f"schema-v{SCHEMA_VERSION}"
    specs_path = Path(project_root) / "equip_data" / "equipment_specs.jsonl"
    if not specs_path.is_file():
        return base
    try:
        digest = hashlib.sha256(specs_path.read_bytes()).hexdigest()[:8]
        return f"{base}:{digest}"
    except OSError:
        return base


def current_baseline_group(
    *,
    max_workers: int | None = None,
    code_commit: str | None = None,
    model_id: str | None = None,
    dataset_version: str | None = None,
) -> BaselineGroupKey:
    """生成当前运行环境的低基数指标分组键（不含凭据、连接串或运行标识）。"""
    settings = get_settings()
    workers = max_workers if max_workers is not None else settings.web_max_workers
    cfg_summary = {
        "model_backend": settings.model_backend,
        "llm_model": settings.llm_model,
        "behavior_llm_model": settings.behavior_llm_model,
        "rag_backend": settings.rag_backend,
        "native_json_schema": bool(settings.native_json_schema),
        "requirement_spec_mode": settings.requirement_spec_mode,
        "web_max_workers": int(workers),
        "model_budget_sec": settings.model_budget_sec,
    }
    config_digest = hashlib.sha256(
        json.dumps(cfg_summary, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]
    resolved_commit = (code_commit or "").strip() or _git_short_commit(
        str(settings.project_root)
    )
    resolved_model = (model_id or "").strip() or (
        f"{settings.model_backend}:{settings.llm_model}"
    )
    resolved_dataset = (dataset_version or "").strip() or _dataset_version(
        str(settings.project_root)
    )
    return BaselineGroupKey(
        code_commit=resolved_commit,
        config_digest=config_digest,
        model_id=resolved_model,
        dataset_version=resolved_dataset,
    )


def _finite_nonneg(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    if not math.isfinite(num) or num < 0:
        return None
    return round(num, 2)


def _safe_group_from_dict(raw: Any) -> BaselineGroupKey | None:
    if not isinstance(raw, dict):
        return None
    fields = ("code_commit", "config_digest", "model_id", "dataset_version")
    parsed: dict[str, str] = {}
    for name in fields:
        val = raw.get(name)
        if not isinstance(val, str) or not val.strip():
            return None
        parsed[name] = val.strip()
    return BaselineGroupKey(**parsed)


def write_task_metrics(run_dir: Path, payload: dict[str, Any]) -> None:
    """容错落盘运行耗时旁路文件；异常仅记告警，不影响任务终态或主结果。"""
    try:
        if not run_dir.is_dir():
            return
        (run_dir / TASK_METRICS_FILE).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - 指标旁路异常绝不影响主流程
        logger.warning("任务指标旁路写入失败（已忽略）：%s: %s", type(exc).__name__, exc)


def read_task_metrics(run_dir: Path) -> dict[str, Any] | None:
    """只读读取运行目录下的 `task_metrics.json`。"""
    path = run_dir / TASK_METRICS_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_startup = data.get("startup_kind")
    startup: StartupKind = (
        raw_startup if raw_startup in {"cold", "warm", "unknown"} else "unknown"
    )
    raw_conc = data.get("concurrency")
    concurrency = (
        int(raw_conc)
        if isinstance(raw_conc, int) and not isinstance(raw_conc, bool) and raw_conc > 0
        else None
    )
    raw_retries = data.get("save_retries")
    save_retries = (
        int(raw_retries)
        if isinstance(raw_retries, int)
        and not isinstance(raw_retries, bool)
        and raw_retries >= 0
        else 0
    )
    save_status = data.get("save_status")
    exec_stage = data.get("execution_stage")
    return {
        "queue_ms": _finite_nonneg(data.get("queue_ms")),
        "exec_ms": _finite_nonneg(data.get("exec_ms")),
        "save_ms": _finite_nonneg(data.get("save_ms")),
        "startup_kind": startup,
        "concurrency": concurrency,
        "save_retries": save_retries,
        "save_status": save_status if isinstance(save_status, str) else None,
        "execution_stage": exec_stage if isinstance(exec_stage, str) else None,
        "group": _safe_group_from_dict(data.get("group")),
    }


def read_model_calls_diagnostics(run_dir: Path) -> ModelCallsDiagnostics:
    """只读解析 `model_calls.json`，仅返回脱敏摘要，绝不透出提示词或响应原文。"""
    path = run_dir / MODEL_CALLS_FILE
    if not path.is_file():
        return ModelCallsDiagnostics(available=False)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return ModelCallsDiagnostics(available=False)
    if not isinstance(payload, dict) or not isinstance(payload.get("calls"), list):
        return ModelCallsDiagnostics(available=False)

    items: list[ModelCallItem] = []
    models: list[str] = []
    stage_stats: dict[str, list[Any]] = {}
    failed_calls = 0
    total_elapsed = 0.0

    for raw in payload["calls"]:
        if not isinstance(raw, dict):
            continue
        stage = str(raw.get("stage") or "unknown").strip() or "unknown"
        model = str(raw.get("model") or "").strip()
        ok = raw.get("ok") is True
        raw_elapsed = raw.get("elapsed_sec")
        elapsed: float | None = None
        if (
            not isinstance(raw_elapsed, bool)
            and isinstance(raw_elapsed, (int, float))
            and math.isfinite(float(raw_elapsed))
            and float(raw_elapsed) >= 0
        ):
            elapsed = round(float(raw_elapsed), 4)
            total_elapsed += elapsed
        err_cat = str(raw.get("error_category") or "").strip()
        truncated = raw.get("truncated") is True

        if not ok:
            failed_calls += 1
        if model and model not in models:
            models.append(model)
        bucket = stage_stats.setdefault(stage, [0, 0, 0.0])
        bucket[0] += 1
        if not ok:
            bucket[1] += 1
        if elapsed is not None:
            bucket[2] += elapsed

        items.append(
            ModelCallItem(
                stage=stage,
                model=model,
                ok=ok,
                elapsed_sec=elapsed,
                error_category=err_cat,
                truncated=truncated,
            )
        )

    by_stage = tuple(
        ModelCallStageSummary(
            stage=stage,
            calls=vals[0],
            failed=vals[1],
            elapsed_sec=round(vals[2], 4),
        )
        for stage, vals in stage_stats.items()
    )
    return ModelCallsDiagnostics(
        available=True,
        total_calls=len(items),
        failed_calls=failed_calls,
        total_elapsed_sec=round(total_elapsed, 4),
        models=tuple(models),
        by_stage=by_stage,
        calls=tuple(items),
    )


def _read_manifest_dict(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "manifest.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _text_list(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw if item is not None and str(item).strip())


def _fallback_timing_from_record(
    record: PersistedTaskRecord | None, sidecar: dict[str, Any] | None
) -> RunTimingDiagnostics:
    queue_ms = sidecar["queue_ms"] if sidecar else None
    exec_ms = sidecar["exec_ms"] if sidecar else None
    save_ms = sidecar["save_ms"] if sidecar else None
    startup: StartupKind = sidecar["startup_kind"] if sidecar else "unknown"
    concurrency = sidecar["concurrency"] if sidecar else None

    if record is not None:
        if queue_ms is None and record.started_at is not None:
            delta = (record.started_at - record.created_at).total_seconds() * 1000.0
            if math.isfinite(delta) and delta >= 0:
                queue_ms = round(delta, 2)
        if exec_ms is None and record.finished_at is not None and record.started_at is not None:
            delta = (record.finished_at - record.started_at).total_seconds() * 1000.0
            if math.isfinite(delta) and delta >= 0:
                exec_ms = round(delta, 2)

    return RunTimingDiagnostics(
        queue_ms=queue_ms,
        exec_ms=exec_ms,
        save_ms=save_ms,
        startup_kind=startup,
        concurrency=concurrency,
    )


def _format_summary_text(
    execution_stage: str,
    result_status: str | None,
    deliverable: bool | None,
    save_status: str | None,
) -> str:
    if execution_stage in ACTIVE_TASK_STAGES:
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
) -> RunDiagnostics:
    """汇总单次运行的用户可见诊断（四态正交、检查/问题摘要、模型留痕、耗时与恢复建议）。"""
    if not _is_safe_run_id(run_id):
        raise RecoveryValidationError("运行标识非法，无法读取诊断信息")
    root = Path(runs_dir).resolve()
    target = (root / run_id).resolve()
    if root not in target.parents:
        raise RecoveryValidationError("运行目录越出受管根目录")
    if not target.is_dir() and record is None:
        raise RecoveryNotFound(f"运行目录与任务记录均不存在：{run_id}")

    artifact = inspect_run_artifact(root, run_id)
    manifest = _read_manifest_dict(target)
    sidecar = read_task_metrics(target)
    model_calls = read_model_calls_diagnostics(target)
    timing = _fallback_timing_from_record(record, sidecar)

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

    if record is not None:
        execution_stage = record.stage
    elif sidecar and sidecar.get("execution_stage"):
        execution_stage = str(sidecar["execution_stage"])
    elif artifact.manifest_state == "valid":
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

    result_status = artifact.result_status or (record.result_status if record else None)
    deliverable = (
        artifact.deliverable
        if artifact.deliverable is not None
        else (record.deliverable if record else None)
    )
    effective_scenario_id = (
        scenario_id
        if scenario_id is not None
        else (record.scenario_id if record else None)
    )
    save_status = (
        (record.save_status if record else None)
        or (sidecar.get("save_status") if sidecar else None)
        or ("saved" if effective_scenario_id is not None else None)
    )

    mode = manifest.get("mode") if isinstance(manifest.get("mode"), str) else None
    if not mode and record and isinstance(record.request_payload, dict):
        raw_mode = record.request_payload.get("mode")
        mode = str(raw_mode) if raw_mode else None

    fmt = manifest.get("format") if isinstance(manifest.get("format"), str) else None
    if not fmt and isinstance(manifest.get("chain"), str):
        fmt = format_from_chain(manifest.get("chain"))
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

    group = (sidecar.get("group") if sidecar else None) or current_baseline_group()
    return RunDiagnostics(
        run_id=run_id,
        task_id=record.task_id if record else None,
        scenario_id=effective_scenario_id,
        execution_stage=execution_stage,
        result_status=result_status,
        deliverable=deliverable,
        save_status=save_status,
        summary_text=_format_summary_text(
            execution_stage, result_status, deliverable, save_status
        ),
        manifest_state=artifact.manifest_state,
        manifest_version=artifact.manifest_version,
        error_code=error_code,
        fail_reason=fail_reason,
        parse_error=parse_error,
        mode=mode,
        format=fmt,
        behavior_layer=behavior_layer,
        degradations=_text_list(manifest.get("degradations")),
        default_fallbacks=_text_list(manifest.get("default_fallbacks")),
        checks_total=checks_total,
        checks_passed=checks_passed,
        checks_failed=checks_failed,
        checks_warnings=checks_warnings,
        issues=tuple(issues),
        model_calls=model_calls,
        timing=timing,
        has_temp_files=artifact.has_temp_files,
        temp_files=artifact.temp_files,
        recovery_classification=recovery.classification if recovery else None,
        recovery_diagnostic=recovery.diagnostic if recovery else "",
        available_actions=recovery.available_actions if recovery else (),
        group=group,
    )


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
) -> LegacyCompatMetrics:
    """计算历史报告夹具兼容率；无样本时显式返回「无数据」。"""
    if legacy_fixtures_dir is not None:
        root = Path(legacy_fixtures_dir)
        if not root.is_dir():
            return LegacyCompatMetrics(
                supported_total=0,
                readable_count=0,
                failed_count=0,
                missing_count=1,
                rate=None,
                display=NO_DATA_LABEL,
                failures=(LegacyFixtureFailure(str(root), "历史夹具目录不存在"),),
            )
        dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
        readable = 0
        failures: list[LegacyFixtureFailure] = []
        for entry in dirs:
            artifact = inspect_run_artifact(root, entry.name)
            if artifact.manifest_state != "valid":
                failures.append(
                    LegacyFixtureFailure(
                        entry.name,
                        artifact.manifest_error or f"manifest_state={artifact.manifest_state}",
                    )
                )
                continue
            try:
                summary = build_run_summary(entry)
            except ExportError as exc:
                failures.append(LegacyFixtureFailure(entry.name, str(exc)))
                continue
            if summary.get("schema_version") is None:
                failures.append(LegacyFixtureFailure(entry.name, "报告 schema_version 不可识别"))
                continue
            readable += 1
        ratio = compute_ratio(readable, len(dirs), failed=len(failures))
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
            display=NO_DATA_LABEL,
        )

    readable = 0
    failures = []
    for name, payload in _BUILTIN_LEGACY_PROBES:
        try:
            ver = manifest_schema_version(payload)
            problems = manifest_integrity_problems(payload, ver)
        except ValueError as exc:
            failures.append(LegacyFixtureFailure(name, str(exc)))
            continue
        if problems:
            failures.append(LegacyFixtureFailure(name, "；".join(problems)))
            continue
        readable += 1
    total = len(_BUILTIN_LEGACY_PROBES)
    ratio = compute_ratio(readable, total, failed=len(failures))
    return LegacyCompatMetrics(
        supported_total=total,
        readable_count=readable,
        failed_count=len(failures),
        missing_count=0,
        rate=ratio.rate,
        display=ratio.display,
        failures=tuple(failures),
    )


def _pick_latest_record(records: Sequence[PersistedTaskRecord]) -> PersistedTaskRecord:
    return max(records, key=lambda rec: (rec.created_at, rec.state_version))


def _aggregate_group(
    group: BaselineGroupKey,
    observations: Sequence[dict[str, Any]],
    conflicts: Sequence[DuplicateRunConflictItem],
) -> MetricsGroupSnapshot:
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
                if artifact.deliverable is True:
                    deliverable_true += 1
                elif artifact.deliverable is False:
                    deliverable_false += 1
                else:
                    deliverable_unknown += 1
                r_status = artifact.result_status or "unknown"
                if r_status in {"passed", "degraded", "approximated", "failed", "unsupported"}:
                    status_counts[r_status] += 1
                else:
                    status_counts["unknown"] += 1
            else:
                incomplete_or_missing_reports += 1

        if finished_expected or q_ms is not None or e_ms is not None or s_ms is not None:
            queue_vals.append(q_ms)
            exec_vals.append(e_ms)
            expect_save = save_status in {"saved", "failed"} or s_ms is not None
            if expect_save:
                save_vals.append(s_ms)
            bucket = slice_buckets.setdefault(
                (startup_kind, concurrency), ([], [], [])
            )
            bucket[0].append(q_ms)
            bucket[1].append(e_ms)
            if expect_save:
                bucket[2].append(s_ms)

        if save_status == "disabled":
            disabled += 1
        elif save_status == "saved":
            saved += 1
            attempted += 1
        elif save_status == "failed":
            failed += 1
            attempted += 1
        else:
            save_unknown += 1

        if obs["retried"]:
            retried += 1

    slices = tuple(
        LatencySlice(
            startup_kind=kind,
            concurrency=conc,
            queue_ms=compute_latency_stats(q_list),
            exec_ms=compute_latency_stats(e_list),
            save_ms=compute_latency_stats(s_list),
        )
        for (kind, conc), (q_list, e_list, s_list) in sorted(
            slice_buckets.items(),
            key=lambda kv: (kv[0][0], kv[0][1] if kv[0][1] is not None else 0),
        )
    )

    complete_ratio = compute_ratio(
        complete_reports,
        finished_expected_runs,
        failed=incomplete_or_missing_reports,
    )
    deliv_ratio = compute_ratio(
        deliverable_true,
        complete_reports,
        failed=deliverable_false,
        missing=deliverable_unknown,
    )
    db_fail_ratio = compute_ratio(failed, attempted, failed=failed, missing=save_unknown)

    return MetricsGroupSnapshot(
        group=group,
        total_runs=len(observations),
        finished_expected_runs=finished_expected_runs,
        missing_timing_runs=missing_timing_runs,
        queue_ms=compute_latency_stats(queue_vals),
        exec_ms=compute_latency_stats(exec_vals),
        save_ms=compute_latency_stats(save_vals),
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


def collect_baseline_metrics(
    runs_dir: Path,
    *,
    store: TaskRecoveryStore | None = None,
    task_records: Sequence[PersistedTaskRecord] | None = None,
    limit: int = 200,
    legacy_fixtures_dir: Path | None = None,
    include_builtin_legacy_probe: bool = True,
    db_error_message: str = "",
) -> MetricsBaselineReport:
    """从本地运行目录与持久化任务记录汇总 M4.3 七项可重复指标基线。"""
    db_available = store is not None and not db_error_message
    db_message = db_error_message or ("ok" if store is not None else "未配置数据库，仅统计本地运行目录")
    records: list[PersistedTaskRecord] = []

    if task_records is not None:
        records = list(task_records)
        db_available = True
        db_message = "ok"
    elif store is not None and not db_error_message:
        try:
            records = store.list_tasks(limit=max(1, min(1000, int(limit))))
        except RecoveryUnavailable as exc:
            db_available = False
            db_message = str(exc)

    records_by_run_id: dict[str, list[PersistedTaskRecord]] = defaultdict(list)
    orphan_records: list[PersistedTaskRecord] = []
    for rec in records:
        if rec.run_id and _is_safe_run_id(rec.run_id):
            records_by_run_id[rec.run_id].append(rec)
        else:
            orphan_records.append(rec)

    root = Path(runs_dir).resolve()
    disk_run_ids: set[str] = set()
    if root.is_dir():
        try:
            for entry in sorted(root.iterdir(), key=lambda p: p.name):
                if entry.is_dir() and _is_safe_run_id(entry.name):
                    disk_run_ids.add(entry.name)
        except OSError:
            pass

    all_run_ids = sorted(disk_run_ids | set(records_by_run_id))
    default_group = current_baseline_group()

    observations: list[dict[str, Any]] = []
    conflict_by_group: dict[BaselineGroupKey, list[DuplicateRunConflictItem]] = defaultdict(list)
    all_conflicts: list[DuplicateRunConflictItem] = []

    for run_id in all_run_ids:
        recs = records_by_run_id.get(run_id, [])
        latest = _pick_latest_record(recs) if recs else None
        run_dir = root / run_id
        artifact = inspect_run_artifact(root, run_id)
        sidecar = read_task_metrics(run_dir) if run_dir.is_dir() else None
        timing = _fallback_timing_from_record(latest, sidecar)
        group = (sidecar.get("group") if sidecar else None) or default_group

        if latest is not None:
            finished_expected = (
                latest.stage not in ACTIVE_TASK_STAGES
                or latest.recovery_status in {"interrupted", "import_failed"}
                or artifact.manifest_state != "missing"
            )
            save_status = latest.save_status or (
                sidecar.get("save_status") if sidecar else None
            )
        else:
            finished_expected = (
                artifact.manifest_state != "missing" or artifact.has_temp_files
            )
            save_status = sidecar.get("save_status") if sidecar else None

        retried = bool(
            (latest is not None and latest.recovery_status == "backfilled")
            or (sidecar is not None and sidecar.get("save_retries", 0) > 0)
        )

        distinct_task_ids = tuple(sorted({r.task_id for r in recs}))
        if len(distinct_task_ids) >= 2:
            conflict = DuplicateRunConflictItem(
                run_id=run_id,
                task_ids=distinct_task_ids,
                count=len(distinct_task_ids),
            )
            all_conflicts.append(conflict)
            conflict_by_group[group].append(conflict)

        observations.append(
            {
                "group": group,
                "finished_expected": finished_expected,
                "artifact": artifact,
                "save_status": save_status,
                "queue_ms": timing.queue_ms,
                "exec_ms": timing.exec_ms,
                "save_ms": timing.save_ms,
                "startup_kind": timing.startup_kind,
                "concurrency": timing.concurrency,
                "retried": retried,
            }
        )

    for rec in orphan_records:
        artifact = RunArtifactReport(
            run_id=rec.run_id,
            run_dir=None,
            manifest_state="invalid_path" if rec.run_id else "missing",
        )
        timing = _fallback_timing_from_record(rec, None)
        finished_expected = rec.stage not in ACTIVE_TASK_STAGES or rec.recovery_status in {
            "interrupted",
            "import_failed",
        }
        observations.append(
            {
                "group": default_group,
                "finished_expected": finished_expected,
                "artifact": artifact,
                "save_status": rec.save_status,
                "queue_ms": timing.queue_ms,
                "exec_ms": timing.exec_ms,
                "save_ms": timing.save_ms,
                "startup_kind": timing.startup_kind,
                "concurrency": timing.concurrency,
                "retried": rec.recovery_status == "backfilled",
            }
        )

    grouped_obs: dict[BaselineGroupKey, list[dict[str, Any]]] = defaultdict(list)
    for obs in observations:
        grouped_obs[obs["group"]].append(obs)

    overall_group = default_group if len(grouped_obs) <= 1 else BaselineGroupKey(
        code_commit="all",
        config_digest="all",
        model_id="all",
        dataset_version="all",
    )
    if len(grouped_obs) == 1:
        overall_group = next(iter(grouped_obs))

    overall = _aggregate_group(overall_group, observations, all_conflicts)
    groups = tuple(
        _aggregate_group(grp, grp_obs, conflict_by_group.get(grp, ()))
        for grp, grp_obs in sorted(
            grouped_obs.items(),
            key=lambda kv: (
                kv[0].code_commit,
                kv[0].config_digest,
                kv[0].model_id,
                kv[0].dataset_version,
            ),
        )
    )
    legacy_compat = evaluate_legacy_compatibility(
        legacy_fixtures_dir=legacy_fixtures_dir,
        include_builtin_probe=include_builtin_legacy_probe,
    )

    return MetricsBaselineReport(
        schema_version=METRICS_SCHEMA_VERSION,
        generated_at=_utc_now_iso(),
        measurement_notice=MEASUREMENT_NOTICE,
        db_available=db_available,
        db_message=db_message,
        overall=overall,
        groups=groups,
        legacy_compat=legacy_compat,
    )


__all__ = [
    "collect_baseline_metrics",
    "current_baseline_group",
    "diagnose_run",
    "evaluate_legacy_compatibility",
    "read_model_calls_diagnostics",
    "read_task_metrics",
    "write_task_metrics",
]
