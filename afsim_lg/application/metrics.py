"""M4.3 本地指标基线统计与用户可见诊断应用服务（只读统计，不依赖 Web/DB/Viz）。"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import socket
import subprocess
from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Collection, Sequence

from afsim_lg import SCHEMA_VERSION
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
    merge_save_attempts,
    read_save_attempts,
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
    RunArtifactReport,
    TaskRecoveryStore,
    WorkerLiveness,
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
    try:
        num = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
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


def read_task_metrics(
    run_dir: Path,
    *,
    expected_run_id: str | None = None,
    expected_task_ids: Collection[str] | None = None,
) -> dict[str, Any] | None:
    """只读读取运行目录下的 `task_metrics.json`，校验版本与归属，非法类型安全降级。"""
    path = run_dir / TASK_METRICS_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if "schema_version" in data:
        raw_ver = data["schema_version"]
        if (
            isinstance(raw_ver, bool)
            or not isinstance(raw_ver, int)
            or raw_ver != METRICS_SCHEMA_VERSION
        ):
            return None
    target_run_id = expected_run_id if expected_run_id is not None else run_dir.name
    raw_run_id = data.get("run_id")
    if not isinstance(raw_run_id, str) or raw_run_id != target_run_id:
        return None
    if expected_task_ids is not None and "task_id" in data:
        raw_task_id = data["task_id"]
        if not isinstance(raw_task_id, str) or raw_task_id not in expected_task_ids:
            return None

    raw_startup = data.get("startup_kind")
    startup: StartupKind = (
        raw_startup
        if isinstance(raw_startup, str) and raw_startup in {"cold", "warm", "unknown"}
        else "unknown"
    )
    raw_conc = data.get("concurrency")
    concurrency = (
        int(raw_conc)
        if isinstance(raw_conc, int)
        and not isinstance(raw_conc, bool)
        and 0 < raw_conc <= 10_000
        else None
    )
    raw_retries = data.get("save_retries")
    save_retries = (
        int(raw_retries)
        if isinstance(raw_retries, int)
        and not isinstance(raw_retries, bool)
        and 0 <= raw_retries <= 100_000
        else 0
    )
    raw_save_status = data.get("save_status")
    save_status = (
        raw_save_status
        if isinstance(raw_save_status, str)
        and raw_save_status in {"saved", "failed", "disabled"}
        else None
    )
    raw_exec_stage = data.get("execution_stage")
    exec_stage = (
        raw_exec_stage
        if isinstance(raw_exec_stage, str)
        and raw_exec_stage in (ACTIVE_TASK_STAGES | TERMINAL_TASK_STAGES)
        else None
    )
    raw_worker_id = data.get("worker_id")
    worker_id = (
        raw_worker_id.strip()
        if isinstance(raw_worker_id, str) and raw_worker_id.strip()
        else None
    )
    return {
        "queue_ms": _finite_nonneg(data.get("queue_ms")),
        "exec_ms": _finite_nonneg(data.get("exec_ms")),
        "save_ms": _finite_nonneg(data.get("save_ms")),
        "startup_kind": startup,
        "concurrency": concurrency,
        "save_retries": save_retries,
        "save_status": save_status,
        "execution_stage": exec_stage,
        "worker_id": worker_id,
        "group": _safe_group_from_dict(data.get("group")),
    }


def read_model_calls_diagnostics(
    run_dir: Path, *, expected_run_id: str | None = None
) -> ModelCallsDiagnostics:
    """只读解析 `model_calls.json`，仅返回脱敏摘要，绝不透出提示词或响应原文。"""
    path = run_dir / MODEL_CALLS_FILE
    if not path.is_file():
        return ModelCallsDiagnostics(available=False)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return ModelCallsDiagnostics(available=False)
    if not isinstance(payload, dict) or not isinstance(payload.get("calls"), list):
        return ModelCallsDiagnostics(available=False)
    target_run_id = expected_run_id if expected_run_id is not None else run_dir.name
    if "run_id" in payload:
        raw_run_id = payload.get("run_id")
        if not isinstance(raw_run_id, str) or raw_run_id != target_run_id:
            return ModelCallsDiagnostics(available=False)

    items: list[ModelCallItem] = []
    models: list[str] = []
    stage_stats: dict[str, list[Any]] = {}
    failed_calls = 0
    total_elapsed = 0.0

    for raw in payload["calls"]:
        if not isinstance(raw, dict):
            continue
        raw_stage = raw.get("stage")
        stage = (
            raw_stage.strip()
            if isinstance(raw_stage, str) and raw_stage.strip()
            else "unknown"
        )
        raw_model = raw.get("model")
        model = raw_model.strip() if isinstance(raw_model, str) else ""
        ok = raw.get("ok") is True
        raw_elapsed = raw.get("elapsed_sec")
        elapsed: float | None = None
        if not isinstance(raw_elapsed, bool) and isinstance(raw_elapsed, (int, float)):
            try:
                val = float(raw_elapsed)
            except (OverflowError, ValueError, TypeError):
                val = math.nan
            if math.isfinite(val) and val >= 0:
                elapsed = round(val, 4)
                if math.isfinite(total_elapsed + elapsed):
                    total_elapsed += elapsed
        raw_err_cat = raw.get("error_category")
        err_cat = raw_err_cat.strip() if isinstance(raw_err_cat, str) else ""
        truncated = raw.get("truncated") is True

        if not ok:
            failed_calls += 1
        if model and model not in models:
            models.append(model)
        bucket = stage_stats.setdefault(stage, [0, 0, 0.0])
        bucket[0] += 1
        if not ok:
            bucket[1] += 1
        if elapsed is not None and math.isfinite(bucket[2] + elapsed):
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
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text_list(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw if item is not None and str(item).strip())


def _merge_terminal_memory_record(
    db_rec: PersistedTaskRecord, mem_rec: PersistedTaskRecord
) -> PersistedTaskRecord:
    """当 DB 任务投影滞留在活跃阶段而内存已达终态时，合并内存终态字段。"""
    if (
        db_rec.stage not in ACTIVE_TASK_STAGES
        or mem_rec.stage not in TERMINAL_TASK_STAGES
    ):
        return db_rec
    return replace(
        db_rec,
        stage=mem_rec.stage,
        progress=mem_rec.progress,
        message=mem_rec.message or db_rec.message,
        error_message=(
            mem_rec.error_message
            if mem_rec.error_message is not None
            else db_rec.error_message
        ),
        scenario_id=(
            mem_rec.scenario_id
            if mem_rec.scenario_id is not None
            else db_rec.scenario_id
        ),
        result_status=(
            mem_rec.result_status
            if mem_rec.result_status is not None
            else db_rec.result_status
        ),
        deliverable=(
            mem_rec.deliverable
            if mem_rec.deliverable is not None
            else db_rec.deliverable
        ),
        save_status=(
            mem_rec.save_status
            if mem_rec.save_status is not None
            else db_rec.save_status
        ),
        exec_finished_at=mem_rec.exec_finished_at or db_rec.exec_finished_at,
        finished_at=mem_rec.finished_at or db_rec.finished_at,
        updated_at=mem_rec.updated_at or db_rec.updated_at,
    )


def _fallback_timing_from_record(
    record: PersistedTaskRecord | None, sidecar: dict[str, Any] | None
) -> RunTimingDiagnostics:
    queue_ms = sidecar["queue_ms"] if sidecar else None
    exec_ms = sidecar["exec_ms"] if sidecar else None
    save_ms = sidecar["save_ms"] if sidecar else None
    startup: StartupKind = sidecar["startup_kind"] if sidecar else "unknown"
    concurrency = sidecar["concurrency"] if sidecar else None

    if record is not None:
        # 旧版在 done/error 首次落库时会将 started_at 置为与 finished_at 相同的 now，
        # 形成伪造的 0ms；缺少 sidecar 与 exec_finished_at 时应归为缺失而非 0ms。
        fabricated_zero = (
            record.exec_finished_at is None
            and record.started_at is not None
            and record.finished_at is not None
            and record.started_at == record.finished_at
        )
        if not fabricated_zero:
            if queue_ms is None and record.started_at is not None:
                delta = (record.started_at - record.created_at).total_seconds() * 1000.0
                if math.isfinite(delta) and delta >= 0:
                    queue_ms = round(delta, 2)
            if exec_ms is None and record.started_at is not None:
                if record.exec_finished_at is not None:
                    delta = (
                        record.exec_finished_at - record.started_at
                    ).total_seconds() * 1000.0
                    if math.isfinite(delta) and delta >= 0:
                        exec_ms = round(delta, 2)
                elif record.finished_at is not None and (
                    record.save_status == "disabled" or record.stage == "error"
                ):
                    delta = (
                        record.finished_at - record.started_at
                    ).total_seconds() * 1000.0
                    if math.isfinite(delta) and delta >= 0:
                        exec_ms = round(delta, 2)
            if (
                save_ms is None
                and record.save_status in {"saved", "failed"}
                and record.exec_finished_at is not None
                and record.finished_at is not None
            ):
                delta = (
                    record.finished_at - record.exec_finished_at
                ).total_seconds() * 1000.0
                if math.isfinite(delta) and delta >= 0:
                    save_ms = round(delta, 2)

    return RunTimingDiagnostics(
        queue_ms=queue_ms,
        exec_ms=exec_ms,
        save_ms=save_ms,
        startup_kind=startup,
        concurrency=concurrency,
    )


def _default_worker_liveness(
    worker_id: str | None, last_heartbeat_at: datetime | None
) -> tuple[WorkerLiveness, bool]:
    """无注册表探针时按主机名与本机 PID 判断执行者是否仍存活。"""
    del last_heartbeat_at
    parsed = parse_worker_id(worker_id)
    if parsed is None:
        return "unknown", False
    host, pid, _token = parsed
    local_host = socket.gethostname().replace(":", "_") or "localhost"
    if host != local_host:
        return "unknown", False
    alive = is_local_pid_alive(pid)
    if alive is True:
        return "alive", False
    if alive is False:
        return "dead", False
    return "unknown", False


def _resolve_authoritative_conclusion(
    artifact: RunArtifactReport,
    record: PersistedTaskRecord | None,
    scenario: LinkedScenarioSummary | None,
    *,
    sidecar_stage: str | None = None,
) -> tuple[str | None, bool | None, list[str]]:
    """以数据库既有结论为权威裁决，并检出数据库与磁盘报告之间的冲突。"""
    conflicts: list[str] = []

    def _add_conflict(msg: str) -> None:
        if msg not in conflicts:
            conflicts.append(msg)

    if artifact.manifest_state == "valid":
        if record is not None:
            if record.stage == "error" or sidecar_stage == "error":
                _add_conflict("任务终态已记录为 error")
            if (
                record.result_status is not None
                and record.result_status != artifact.result_status
            ):
                _add_conflict(
                    f"任务记录结果状态 {record.result_status!r} ≠ 报告 {artifact.result_status!r}"
                )
            if (
                record.deliverable is not None
                and record.deliverable != artifact.deliverable
            ):
                _add_conflict(
                    f"任务记录可交付 {record.deliverable!r} ≠ 报告 {artifact.deliverable!r}"
                )
        elif sidecar_stage == "error":
            _add_conflict("任务终态已记录为 error")
        if scenario is not None:
            if scenario.status != artifact.result_status:
                _add_conflict(
                    f"方案表状态 {scenario.status!r} ≠ 报告 {artifact.result_status!r}"
                )
            if (
                scenario.deliverable is not None
                and scenario.deliverable != artifact.deliverable
            ):
                _add_conflict(
                    f"方案表可交付 {scenario.deliverable!r} ≠ 报告 {artifact.deliverable!r}"
                )
            if (
                record is not None
                and record.scenario_id is not None
                and record.scenario_id != scenario.scenario_id
            ):
                _add_conflict(
                    f"任务关联方案 #{record.scenario_id} ≠ 按运行标识找到的方案 #{scenario.scenario_id}"
                )

    db_status_conflict = False
    db_deliv_conflict = False
    db_error_conflict = False
    db_id_conflict = False
    if record is not None and scenario is not None:
        if record.stage == "error" or sidecar_stage == "error":
            db_error_conflict = True
            _add_conflict("任务终态已记录为 error")
        if (
            record.result_status is not None
            and record.result_status != scenario.status
        ):
            db_status_conflict = True
            _add_conflict(
                f"任务记录结果状态 {record.result_status!r} ≠ 方案表状态 {scenario.status!r}"
            )
        if (
            record.deliverable is not None
            and scenario.deliverable is not None
            and record.deliverable != scenario.deliverable
        ):
            db_deliv_conflict = True
            _add_conflict(
                f"任务记录可交付 {record.deliverable!r} ≠ 方案表可交付 {scenario.deliverable!r}"
            )
        if (
            record.scenario_id is not None
            and record.scenario_id != scenario.scenario_id
        ):
            db_id_conflict = True
            _add_conflict(
                f"任务关联方案 #{record.scenario_id} ≠ 按运行标识找到的方案 #{scenario.scenario_id}"
            )

    elif scenario is not None and sidecar_stage == "error":
        _add_conflict("任务终态已记录为 error")

    sidecar_error_conflict = sidecar_stage == "error"

    if scenario is not None:
        has_db_conflict = (
            db_status_conflict
            or db_deliv_conflict
            or db_error_conflict
            or db_id_conflict
            or sidecar_error_conflict
        )
        if not has_db_conflict:
            res_status: str | None = scenario.status
            if scenario.deliverable is not None:
                deliv: bool | None = scenario.deliverable
            elif record is not None and record.deliverable is not None:
                deliv = record.deliverable
            elif artifact.manifest_state == "valid" and not conflicts:
                deliv = artifact.deliverable
            else:
                deliv = None
            return res_status, deliv, conflicts

        res_status = (
            None
            if (db_status_conflict or db_error_conflict or db_id_conflict or sidecar_error_conflict)
            else scenario.status
        )
        rec_deliv = record.deliverable if record is not None else None
        if db_deliv_conflict or db_error_conflict or sidecar_error_conflict:
            deliv = (
                False
                if (scenario.deliverable is False or rec_deliv is False)
                else None
            )
        elif db_id_conflict:
            deliv = False if scenario.deliverable is False else None
        else:
            deliv = (
                scenario.deliverable
                if scenario.deliverable is not None
                else rec_deliv
            )
        return res_status, deliv, conflicts

    if record is not None:
        if record.stage == "error" or sidecar_stage == "error":
            return record.result_status, record.deliverable, conflicts
        if record.result_status is not None or record.deliverable is not None:
            res_status = record.result_status
            if res_status is None and artifact.manifest_state == "valid" and not conflicts:
                res_status = artifact.result_status
            deliv = record.deliverable
            if deliv is None and artifact.manifest_state == "valid" and not conflicts:
                deliv = artifact.deliverable
            return res_status, deliv, conflicts

    if sidecar_stage == "error":
        return None, None, conflicts

    if artifact.manifest_state == "valid":
        return artifact.result_status, artifact.deliverable, conflicts
    return None, None, conflicts


def _format_summary_text(
    execution_stage: str,
    result_status: str | None,
    deliverable: bool | None,
    save_status: str | None,
    *,
    has_conflict: bool = False,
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
) -> RunDiagnostics:
    """汇总单次运行的用户可见诊断（四态正交、检查/问题摘要、模型留痕、耗时与恢复建议）。"""
    if not _is_safe_run_id(run_id):
        raise RecoveryValidationError("运行标识非法，无法读取诊断信息")
    root = Path(runs_dir).resolve()
    target = (root / run_id).resolve()
    if root not in target.parents:
        raise RecoveryValidationError("运行目录越出受管根目录")
    if not target.is_dir() and record is None and scenario is None:
        raise RecoveryNotFound(f"运行目录与任务记录均不存在：{run_id}")

    artifact = inspect_run_artifact(root, run_id)
    manifest = _read_manifest_dict(target)
    expected_task_ids = {record.task_id} if record is not None else None
    sidecar = read_task_metrics(
        target, expected_run_id=run_id, expected_task_ids=expected_task_ids
    )
    model_calls = read_model_calls_diagnostics(target, expected_run_id=run_id)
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

    sidecar_stage = (
        str(sidecar["execution_stage"])
        if sidecar and isinstance(sidecar.get("execution_stage"), str)
        else None
    )
    if record is not None:
        if record.stage in ACTIVE_TASK_STAGES:
            probe = liveness_probe or _default_worker_liveness
            liveness, _owned = probe(record.worker_id, record.last_heartbeat_at)
            projection_stale = (
                not is_active_in_memory
                and liveness == "dead"
                and scenario is not None
                and artifact.manifest_state == "valid"
                and sidecar_stage != "error"
            )
            if sidecar_stage in TERMINAL_TASK_STAGES:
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

    if execution_stage in ACTIVE_TASK_STAGES:
        result_status, deliverable, conflicts = None, None, []
    else:
        result_status, deliverable, conflicts = _resolve_authoritative_conclusion(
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
        read_save_attempts(
            target, expected_run_id=run_id, expected_task_ids=expected_task_ids
        )
        if target.is_dir()
        else []
    )
    merged_attempts = merge_save_attempts(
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

    group = (
        (sidecar.get("group") if sidecar else None)
        or default_group
        or UNKNOWN_BASELINE_GROUP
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
    return RunDiagnostics(
        run_id=run_id,
        task_id=record.task_id if record else None,
        scenario_id=effective_scenario_id,
        execution_stage=execution_stage,
        result_status=result_status,
        deliverable=deliverable,
        save_status=save_status,
        summary_text=_format_summary_text(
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
        recovery_classification=rec_class,
        recovery_diagnostic=rec_diag,
        available_actions=rec_actions,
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
    memory_records: Sequence[PersistedTaskRecord] | None = None,
    limit: int = 200,
    legacy_fixtures_dir: Path | None = None,
    include_builtin_legacy_probe: bool = True,
    db_error_message: str = "",
    liveness_probe: LivenessProbe | None = None,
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

    active_memory_task_ids: set[str] = set()
    if memory_records:
        active_memory_task_ids = {
            mem_rec.task_id
            for mem_rec in memory_records
            if mem_rec.stage in ACTIVE_TASK_STAGES
        }
        by_task_id = {rec.task_id: idx for idx, rec in enumerate(records)}
        for mem_rec in memory_records:
            idx = by_task_id.get(mem_rec.task_id)
            if idx is None:
                by_task_id[mem_rec.task_id] = len(records)
                records.append(mem_rec)
            else:
                records[idx] = _merge_terminal_memory_record(records[idx], mem_rec)

    scenarios_by_run_id: dict[str, LinkedScenarioSummary] = {}
    scenarios_by_id: dict[int, LinkedScenarioSummary] = {}
    looked_up_scenario_ids: set[int] = set()
    records_by_run_id: dict[str, list[PersistedTaskRecord]] = defaultdict(list)
    orphan_records: list[PersistedTaskRecord] = []
    unverified_run_ids: set[str] = set()
    partial_db_error = ""

    for rec in records:
        if rec.run_id and _is_safe_run_id(rec.run_id):
            records_by_run_id[rec.run_id].append(rec)
            continue
        if (
            not rec.run_id
            and rec.scenario_id is not None
            and store is not None
            and db_available
        ):
            scen = scenarios_by_id.get(rec.scenario_id)
            if scen is None and rec.scenario_id not in looked_up_scenario_ids:
                looked_up_scenario_ids.add(rec.scenario_id)
                try:
                    scen = store.find_scenario_by_id(rec.scenario_id)
                except RecoveryUnavailable as exc:
                    if not partial_db_error:
                        partial_db_error = str(exc)
                    scen = None
                if scen is not None:
                    scenarios_by_id[rec.scenario_id] = scen
                    if _is_safe_run_id(scen.run_id):
                        scenarios_by_run_id[scen.run_id] = scen
            if scen is not None and _is_safe_run_id(scen.run_id):
                records_by_run_id[scen.run_id].append(rec)
                continue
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
    if store is not None and db_available and all_run_ids:
        missing_run_ids = [rid for rid in all_run_ids if rid not in scenarios_by_run_id]
        if missing_run_ids:
            batch_fn = getattr(store, "find_scenarios_by_run_ids", None)
            if callable(batch_fn):
                try:
                    scenarios_by_run_id.update(batch_fn(missing_run_ids))
                except RecoveryUnavailable as exc:
                    if not partial_db_error:
                        partial_db_error = str(exc)
                    unverified_run_ids.update(missing_run_ids)
            else:
                for idx_rid, rid in enumerate(missing_run_ids):
                    try:
                        found = store.find_scenario_by_run_id(rid)
                    except RecoveryUnavailable as exc:
                        if not partial_db_error:
                            partial_db_error = str(exc)
                        unverified_run_ids.update(missing_run_ids[idx_rid:])
                        break
                    if found is not None:
                        scenarios_by_run_id[rid] = found

        # 统一数据库与磁盘的统计范围：超出 limit 窗口的磁盘运行目录仍须补查其任务权威记录
        seen_task_ids_all = {r.task_id for r in records}
        tasks_by_run_fn = getattr(store, "find_tasks_by_run_ids", None)
        extra_tasks: list[PersistedTaskRecord] = []
        if callable(tasks_by_run_fn):
            try:
                extra_tasks = list(tasks_by_run_fn(all_run_ids))
            except RecoveryUnavailable as exc:
                if not partial_db_error:
                    partial_db_error = str(exc)
                unverified_run_ids.update(
                    rid for rid in all_run_ids if rid not in records_by_run_id
                )
                extra_tasks = []
        else:
            single_task_fn = getattr(store, "find_tasks_by_run_id", None)
            if callable(single_task_fn):
                unqueried = [rid for rid in all_run_ids if rid not in records_by_run_id]
                for idx_rid, rid in enumerate(unqueried):
                    try:
                        extra_tasks.extend(single_task_fn(rid))
                    except RecoveryUnavailable as exc:
                        if not partial_db_error:
                            partial_db_error = str(exc)
                        unverified_run_ids.update(unqueried[idx_rid:])
                        break
        for rec in extra_tasks:
            if rec.task_id not in seen_task_ids_all:
                seen_task_ids_all.add(rec.task_id)
                if rec.run_id and _is_safe_run_id(rec.run_id):
                    records_by_run_id[rec.run_id].append(rec)

        missing_scen_ids = [
            scenarios_by_run_id[rid].scenario_id
            for rid in all_run_ids
            if rid not in records_by_run_id and rid in scenarios_by_run_id
        ]
        if missing_scen_ids:
            scen_id_to_run = {
                scenarios_by_run_id[rid].scenario_id: rid
                for rid in all_run_ids
                if rid in scenarios_by_run_id
            }
            tasks_by_scen_fn = getattr(store, "find_tasks_by_scenario_ids", None)
            extra_scen_tasks: list[PersistedTaskRecord] = []
            if callable(tasks_by_scen_fn):
                try:
                    extra_scen_tasks = list(tasks_by_scen_fn(missing_scen_ids))
                except RecoveryUnavailable as exc:
                    if not partial_db_error:
                        partial_db_error = str(exc)
                    unverified_run_ids.update(
                        rid
                        for rid in all_run_ids
                        if rid not in records_by_run_id and rid in scenarios_by_run_id
                    )
                    extra_scen_tasks = []
            else:
                single_scen_fn = getattr(store, "find_tasks_by_scenario_id", None)
                if callable(single_scen_fn):
                    for idx_sid, sid in enumerate(missing_scen_ids):
                        try:
                            extra_scen_tasks.extend(single_scen_fn(sid))
                        except RecoveryUnavailable as exc:
                            if not partial_db_error:
                                partial_db_error = str(exc)
                            for rem_sid in missing_scen_ids[idx_sid:]:
                                rem_rid = scen_id_to_run.get(rem_sid)
                                if rem_rid:
                                    unverified_run_ids.add(rem_rid)
                            break
            for rec in extra_scen_tasks:
                if rec.task_id in seen_task_ids_all:
                    continue
                target_rid = (
                    rec.run_id
                    if rec.run_id and _is_safe_run_id(rec.run_id)
                    else (
                        scen_id_to_run.get(rec.scenario_id)
                        if rec.scenario_id is not None
                        else None
                    )
                )
                if target_rid and _is_safe_run_id(target_rid):
                    seen_task_ids_all.add(rec.task_id)
                    records_by_run_id[target_rid].append(rec)

    observations: list[dict[str, Any]] = []
    conflict_by_group: dict[BaselineGroupKey, list[DuplicateRunConflictItem]] = defaultdict(list)
    all_conflicts: list[DuplicateRunConflictItem] = []

    for run_id in all_run_ids:
        recs = records_by_run_id.get(run_id, [])
        latest = _pick_latest_record(recs) if recs else None
        run_dir = root / run_id
        artifact = inspect_run_artifact(root, run_id)
        expected_task_ids = {r.task_id for r in recs} if recs else None
        sidecar = (
            read_task_metrics(
                run_dir,
                expected_run_id=run_id,
                expected_task_ids=expected_task_ids,
            )
            if run_dir.is_dir()
            else None
        )
        timing = _fallback_timing_from_record(latest, sidecar)
        group = (sidecar.get("group") if sidecar else None) or UNKNOWN_BASELINE_GROUP

        scenario = scenarios_by_run_id.get(run_id)
        if (
            scenario is None
            and latest is not None
            and latest.scenario_id is not None
            and store is not None
            and db_available
        ):
            cand = scenarios_by_id.get(latest.scenario_id)
            if cand is None and latest.scenario_id not in looked_up_scenario_ids:
                looked_up_scenario_ids.add(latest.scenario_id)
                try:
                    cand = store.find_scenario_by_id(latest.scenario_id)
                except RecoveryUnavailable as exc:
                    if not partial_db_error:
                        partial_db_error = str(exc)
                    unverified_run_ids.add(run_id)
                    cand = None
                if cand is not None:
                    scenarios_by_id[latest.scenario_id] = cand
            if cand is not None and (not latest.run_id or cand.run_id == latest.run_id):
                scenario = cand

        sidecar_stage = (
            str(sidecar["execution_stage"])
            if sidecar and isinstance(sidecar.get("execution_stage"), str)
            else None
        )
        if latest is not None:
            if latest.task_id in active_memory_task_ids and sidecar_stage != "error":
                finished_expected = False
            else:
                sidecar_terminal = sidecar_stage in TERMINAL_TASK_STAGES
                probe = liveness_probe or _default_worker_liveness
                liveness, _owned = (
                    probe(latest.worker_id, latest.last_heartbeat_at)
                    if latest.stage in ACTIVE_TASK_STAGES
                    else ("unknown", False)
                )
                projection_stale = (
                    latest.stage in ACTIVE_TASK_STAGES
                    and liveness == "dead"
                    and scenario is not None
                    and artifact.manifest_state == "valid"
                    and sidecar_stage != "error"
                )
                finished_expected = (
                    latest.stage not in ACTIVE_TASK_STAGES
                    or latest.recovery_status in {"interrupted", "import_failed"}
                    or sidecar_terminal
                    or projection_stale
                )
            save_status = latest.save_status or (
                sidecar.get("save_status") if sidecar else None
            )
        else:
            if (
                sidecar is not None
                and sidecar.get("execution_stage") in ACTIVE_TASK_STAGES
            ):
                parsed = parse_worker_id(sidecar.get("worker_id"))
                pid_alive = (
                    is_local_pid_alive(parsed[1]) if parsed is not None else None
                )
                finished_expected = pid_alive is False
            else:
                finished_expected = (
                    artifact.manifest_state != "missing" or artifact.has_temp_files
                )
            save_status = sidecar.get("save_status") if sidecar else None
        if scenario is not None and save_status is None:
            save_status = "saved"

        if not finished_expected and latest is not None and latest.stage in ACTIVE_TASK_STAGES:
            auth_status, auth_deliverable = None, None
        else:
            auth_status, auth_deliverable, _conflicts = _resolve_authoritative_conclusion(
                artifact, latest, scenario, sidecar_stage=sidecar_stage
            )
        if run_id in unverified_run_ids and auth_deliverable is not False:
            auth_status = None
            auth_deliverable = None

        summary_dict = (
            latest.result_summary
            if (latest is not None and isinstance(latest.result_summary, dict))
            else {}
        )
        disk_attempts = (
            read_save_attempts(
                run_dir,
                expected_run_id=run_id,
                expected_task_ids=expected_task_ids,
            )
            if run_dir.is_dir()
            else []
        )
        merged_attempts = merge_save_attempts(
            summary_dict.get("save_attempts"), disk_attempts
        )
        backfill_failed = sum(
            1 for a in merged_attempts if a["kind"] == "backfill" and not a["ok"]
        )
        backfill_total = sum(
            1 for a in merged_attempts if a["kind"] == "backfill"
        )
        has_successful_backfill = any(
            a["kind"] == "backfill" and a["ok"] for a in merged_attempts
        )
        initial_failed = bool(
            summary_dict.get("initial_save_status") == "failed"
            or (sidecar is not None and sidecar.get("save_status") == "failed")
            or any(a["kind"] == "initial" and not a["ok"] for a in merged_attempts)
            or save_status == "failed"
        )
        if (
            (latest is None or latest.save_status is None)
            and save_status != "saved"
            and has_successful_backfill
        ):
            save_status = "saved"
        raw_fail_count = summary_dict.get("save_failed_count")
        summary_fail_count = (
            raw_fail_count
            if isinstance(raw_fail_count, int)
            and not isinstance(raw_fail_count, bool)
            and raw_fail_count >= 0
            else 0
        )
        prior_save_failures = max(
            summary_fail_count,
            (1 if initial_failed else 0) + backfill_failed,
        )

        raw_retry_count = summary_dict.get("save_retry_count")
        summary_retry_count = (
            raw_retry_count
            if isinstance(raw_retry_count, int)
            and not isinstance(raw_retry_count, bool)
            and raw_retry_count >= 0
            else 0
        )
        sidecar_retries = (
            int(sidecar.get("save_retries") or 0) if sidecar is not None else 0
        )
        retry_count = max(
            summary_retry_count,
            sidecar_retries,
            backfill_total,
            1
            if (
                (latest is not None and latest.recovery_status == "backfilled")
                or (prior_save_failures > 0 and save_status == "saved")
            )
            else 0,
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
                "result_status": auth_status,
                "deliverable": auth_deliverable,
                "save_status": save_status,
                "queue_ms": timing.queue_ms,
                "exec_ms": timing.exec_ms,
                "save_ms": timing.save_ms,
                "startup_kind": timing.startup_kind,
                "concurrency": timing.concurrency,
                "prior_save_failures": prior_save_failures,
                "retry_count": retry_count,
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
        summary_dict = (
            rec.result_summary if isinstance(rec.result_summary, dict) else {}
        )
        raw_fail_count = summary_dict.get("save_failed_count")
        prior_save_failures = (
            raw_fail_count
            if isinstance(raw_fail_count, int)
            and not isinstance(raw_fail_count, bool)
            and raw_fail_count >= 0
            else 0
        )
        if summary_dict.get("initial_save_status") == "failed" and prior_save_failures == 0:
            prior_save_failures = 1
        raw_retry_count = summary_dict.get("save_retry_count")
        retry_count = (
            raw_retry_count
            if isinstance(raw_retry_count, int)
            and not isinstance(raw_retry_count, bool)
            and raw_retry_count >= 0
            else 0
        )
        if rec.recovery_status == "backfilled" or (
            prior_save_failures > 0 and rec.save_status == "saved"
        ):
            retry_count = max(retry_count, 1)

        observations.append(
            {
                "group": UNKNOWN_BASELINE_GROUP,
                "finished_expected": finished_expected,
                "artifact": artifact,
                "result_status": rec.result_status,
                "deliverable": rec.deliverable,
                "save_status": rec.save_status,
                "queue_ms": timing.queue_ms,
                "exec_ms": timing.exec_ms,
                "save_ms": timing.save_ms,
                "startup_kind": timing.startup_kind,
                "concurrency": timing.concurrency,
                "prior_save_failures": prior_save_failures,
                "retry_count": retry_count,
            }
        )

    grouped_obs: dict[BaselineGroupKey, list[dict[str, Any]]] = defaultdict(list)
    for obs in observations:
        grouped_obs[obs["group"]].append(obs)

    if len(grouped_obs) == 0:
        overall_group = UNKNOWN_BASELINE_GROUP
    elif len(grouped_obs) == 1:
        overall_group = next(iter(grouped_obs))
    else:
        overall_group = BaselineGroupKey(
            code_commit="all",
            config_digest="all",
            model_id="all",
            dataset_version="all",
        )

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

    if partial_db_error:
        db_available = False
        db_message = partial_db_error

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
