"""M4.3 指标数据采集（S5-2 从 metrics.py 拆出，纯内部结构重构）。

职责边界：
- 环境分组键（配置摘要/代码提交/模型/数据集版本）；
- 任务耗时旁路与模型调用留痕读取、运行清单读取；
- 数据库/内存任务记录合并、耗时回退、执行者存活探测与结论权威裁决；
- 从运行目录与持久化任务记录采集观测并组装基线报告（聚合计算委托 metrics_stats）。

对上层符号的兼容导出由 `afsim_lg.application.metrics` 负责。
"""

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
from afsim_lg.application.metrics_stats import (
    _aggregate_group,
    evaluate_legacy_compatibility,
)
from afsim_lg.application.recovery import (
    _is_safe_run_id,
    inspect_run_artifact,
    is_local_pid_alive,
    parse_worker_id,
)
from afsim_lg.config import get_settings
from afsim_lg.ports.metrics import (
    MEASUREMENT_NOTICE,
    METRICS_SCHEMA_VERSION,
    TASK_METRICS_FILE,
    UNKNOWN_BASELINE_GROUP,
    BaselineGroupKey,
    DuplicateRunConflictItem,
    MetricsBaselineReport,
    ModelCallItem,
    ModelCallsDiagnostics,
    ModelCallStageSummary,
    RunTimingDiagnostics,
    StartupKind,
    merge_save_attempts,
    read_save_attempts,
    read_task_metrics,
)
from afsim_lg.ports.recovery import (
    ACTIVE_TASK_STAGES,
    TERMINAL_TASK_STAGES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RecoveryUnavailable,
    RunArtifactReport,
    TaskRecoveryStore,
    WorkerLiveness,
)

logger = logging.getLogger(__name__)
MODEL_CALLS_FILE = "model_calls.json"


def _dep(defaults: dict[str, Any] | None, name: str, fallback: Any) -> Any:
    """依赖注入优先，否则回落到本模块默认实现（支持无 defaults 独立直调）。"""
    if defaults is not None:
        value = defaults.get(name)
        if value is not None:
            return value
    return fallback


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
def _dataset_version(project_root: str, *, schema_version: str | None = None) -> str:
    resolved_schema = SCHEMA_VERSION if schema_version is None else schema_version
    base = f"schema-v{resolved_schema}"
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
    defaults: dict[str, Any] | None = None,
) -> BaselineGroupKey:
    """生成当前运行环境的低基数指标分组键（不含凭据、连接串或运行标识）。"""
    settings_fn = _dep(defaults, "get_settings", get_settings)
    git_commit_fn = _dep(defaults, "_git_short_commit", _git_short_commit)
    dataset_version_fn = _dep(defaults, "_dataset_version", _dataset_version)
    json_mod = _dep(defaults, "json", json)
    group_cls = _dep(defaults, "BaselineGroupKey", BaselineGroupKey)
    settings = settings_fn()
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
        json_mod.dumps(cfg_summary, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]
    resolved_commit = (code_commit or "").strip() or git_commit_fn(
        str(settings.project_root)
    )
    resolved_model = (model_id or "").strip() or (
        f"{settings.model_backend}:{settings.llm_model}"
    )
    resolved_dataset = (dataset_version or "").strip() or dataset_version_fn(
        str(settings.project_root)
    )
    return group_cls(
        code_commit=resolved_commit,
        config_digest=config_digest,
        model_id=resolved_model,
        dataset_version=resolved_dataset,
    )


def write_task_metrics(
    run_dir: Path,
    payload: dict[str, Any],
    *,
    filename: str | None = None,
    json_mod: Any = None,
    logger_obj: Any = None,
) -> None:
    """容错落盘运行耗时旁路文件；异常仅记告警，不影响任务终态或主结果。"""
    target_name = TASK_METRICS_FILE if filename is None else filename
    serializer = json if json_mod is None else json_mod
    log = logger if logger_obj is None else logger_obj
    try:
        if not run_dir.is_dir():
            return
        (run_dir / target_name).write_text(
            serializer.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - 指标旁路异常绝不影响主流程
        log.warning("任务指标旁路写入失败（已忽略）：%s: %s", type(exc).__name__, exc)


def read_model_calls_diagnostics(
    run_dir: Path,
    *,
    expected_run_id: str | None = None,
    filename: str | None = None,
    json_mod: Any = None,
) -> ModelCallsDiagnostics:
    """只读解析 `model_calls.json`，仅返回脱敏摘要，绝不透出提示词或响应原文。"""
    target_name = MODEL_CALLS_FILE if filename is None else filename
    serializer = json if json_mod is None else json_mod
    path = run_dir / target_name
    if not path.is_file():
        return ModelCallsDiagnostics(available=False)
    try:
        payload = serializer.loads(path.read_text(encoding="utf-8"))
    except (
        OSError,
        UnicodeDecodeError,
        getattr(serializer, "JSONDecodeError", ValueError),
        ValueError,
    ):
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


def _read_manifest_dict(run_dir: Path, *, json_mod: Any = None) -> dict[str, Any]:
    serializer = json if json_mod is None else json_mod
    path = run_dir / "manifest.json"
    if not path.is_file():
        return {}
    try:
        data = serializer.loads(path.read_text(encoding="utf-8"))
    except (
        OSError,
        UnicodeDecodeError,
        getattr(serializer, "JSONDecodeError", ValueError),
        ValueError,
    ):
        return {}
    return data if isinstance(data, dict) else {}


def _text_list(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw if item is not None and str(item).strip())


def _merge_terminal_memory_record(
    db_rec: PersistedTaskRecord,
    mem_rec: PersistedTaskRecord,
    *,
    active_stages: Collection[str] | None = None,
    terminal_stages: Collection[str] | None = None,
) -> PersistedTaskRecord:
    """当 DB 任务投影滞留在活跃阶段而内存已达终态时，合并内存终态字段。"""
    active = ACTIVE_TASK_STAGES if active_stages is None else active_stages
    terminal = TERMINAL_TASK_STAGES if terminal_stages is None else terminal_stages
    if db_rec.stage not in active or mem_rec.stage not in terminal:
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
    worker_id: str | None,
    last_heartbeat_at: datetime | None,
    *,
    parse_worker_fn: Any = None,
    pid_alive_fn: Any = None,
) -> tuple[WorkerLiveness, bool]:
    """无注册表探针时按主机名与本机 PID 判断执行者是否仍存活。"""
    del last_heartbeat_at
    parse_fn = parse_worker_id if parse_worker_fn is None else parse_worker_fn
    alive_fn = is_local_pid_alive if pid_alive_fn is None else pid_alive_fn
    parsed = parse_fn(worker_id)
    if parsed is None:
        return "unknown", False
    host, pid, _token = parsed
    local_host = socket.gethostname().replace(":", "_") or "localhost"
    if host != local_host:
        return "unknown", False
    alive = alive_fn(pid)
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


def _pick_latest_record(records: Sequence[PersistedTaskRecord]) -> PersistedTaskRecord:
    return max(records, key=lambda rec: (rec.created_at, rec.state_version))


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
    defaults: dict[str, Any] | None = None,
) -> MetricsBaselineReport:
    """从本地运行目录与持久化任务记录汇总 M4.3 七项可重复指标基线。"""
    merge_memory_fn = _dep(
        defaults, "_merge_terminal_memory_record", _merge_terminal_memory_record
    )
    safe_run_id_fn = _dep(defaults, "_is_safe_run_id", _is_safe_run_id)
    inspect_fn = _dep(defaults, "inspect_run_artifact", inspect_run_artifact)
    read_task_metrics_fn = _dep(defaults, "read_task_metrics", read_task_metrics)
    fallback_timing_fn = _dep(
        defaults, "_fallback_timing_from_record", _fallback_timing_from_record
    )
    unknown_group = _dep(defaults, "UNKNOWN_BASELINE_GROUP", UNKNOWN_BASELINE_GROUP)
    active_stages = _dep(defaults, "ACTIVE_TASK_STAGES", ACTIVE_TASK_STAGES)
    terminal_stages = _dep(defaults, "TERMINAL_TASK_STAGES", TERMINAL_TASK_STAGES)
    default_liveness_fn = _dep(
        defaults, "_default_worker_liveness", _default_worker_liveness
    )
    parse_worker_fn = _dep(defaults, "parse_worker_id", parse_worker_id)
    pid_alive_fn = _dep(defaults, "is_local_pid_alive", is_local_pid_alive)
    resolve_conclusion_fn = _dep(
        defaults,
        "_resolve_authoritative_conclusion",
        _resolve_authoritative_conclusion,
    )
    read_save_attempts_fn = _dep(
        defaults, "read_save_attempts", read_save_attempts
    )
    merge_save_attempts_fn = _dep(
        defaults, "merge_save_attempts", merge_save_attempts
    )
    recovery_unavailable_cls = _dep(
        defaults, "RecoveryUnavailable", RecoveryUnavailable
    )
    pick_latest_fn = _dep(defaults, "_pick_latest_record", _pick_latest_record)
    aggregate_group_fn = _dep(defaults, "_aggregate_group", _aggregate_group)
    evaluate_legacy_fn = _dep(
        defaults, "evaluate_legacy_compatibility", evaluate_legacy_compatibility
    )
    utc_now_fn = _dep(defaults, "_utc_now_iso", _utc_now_iso)
    metrics_schema_version = _dep(
        defaults, "METRICS_SCHEMA_VERSION", METRICS_SCHEMA_VERSION
    )
    measurement_notice = _dep(defaults, "MEASUREMENT_NOTICE", MEASUREMENT_NOTICE)
    group_cls = _dep(defaults, "BaselineGroupKey", BaselineGroupKey)
    report_cls = _dep(defaults, "MetricsBaselineReport", MetricsBaselineReport)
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
        except recovery_unavailable_cls as exc:
            db_available = False
            db_message = str(exc)

    active_memory_task_ids: set[str] = set()
    if memory_records:
        active_memory_task_ids = {
            mem_rec.task_id
            for mem_rec in memory_records
            if mem_rec.stage in active_stages
        }
        by_task_id = {rec.task_id: idx for idx, rec in enumerate(records)}
        for mem_rec in memory_records:
            idx = by_task_id.get(mem_rec.task_id)
            if idx is None:
                by_task_id[mem_rec.task_id] = len(records)
                records.append(mem_rec)
            else:
                records[idx] = merge_memory_fn(records[idx], mem_rec)

    scenarios_by_run_id: dict[str, LinkedScenarioSummary] = {}
    scenarios_by_id: dict[int, LinkedScenarioSummary] = {}
    looked_up_scenario_ids: set[int] = set()
    records_by_run_id: dict[str, list[PersistedTaskRecord]] = defaultdict(list)
    orphan_records: list[PersistedTaskRecord] = []
    unverified_run_ids: set[str] = set()
    partial_db_error = ""

    for rec in records:
        if rec.run_id and safe_run_id_fn(rec.run_id):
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
                except recovery_unavailable_cls as exc:
                    if not partial_db_error:
                        partial_db_error = str(exc)
                    scen = None
                if scen is not None:
                    scenarios_by_id[rec.scenario_id] = scen
                    if safe_run_id_fn(scen.run_id):
                        scenarios_by_run_id[scen.run_id] = scen
            if scen is not None and safe_run_id_fn(scen.run_id):
                records_by_run_id[scen.run_id].append(rec)
                continue
        orphan_records.append(rec)

    root = Path(runs_dir).resolve()
    disk_run_ids: set[str] = set()
    if root.is_dir():
        try:
            for entry in sorted(root.iterdir(), key=lambda p: p.name):
                if entry.is_dir() and safe_run_id_fn(entry.name):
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
                except recovery_unavailable_cls as exc:
                    if not partial_db_error:
                        partial_db_error = str(exc)
                    unverified_run_ids.update(missing_run_ids)
            else:
                for idx_rid, rid in enumerate(missing_run_ids):
                    try:
                        found = store.find_scenario_by_run_id(rid)
                    except recovery_unavailable_cls as exc:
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
            except recovery_unavailable_cls as exc:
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
                    except recovery_unavailable_cls as exc:
                        if not partial_db_error:
                            partial_db_error = str(exc)
                        unverified_run_ids.update(unqueried[idx_rid:])
                        break
        for rec in extra_tasks:
            if rec.task_id not in seen_task_ids_all:
                seen_task_ids_all.add(rec.task_id)
                if rec.run_id and safe_run_id_fn(rec.run_id):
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
                except recovery_unavailable_cls as exc:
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
                        except recovery_unavailable_cls as exc:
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
                    if rec.run_id and safe_run_id_fn(rec.run_id)
                    else (
                        scen_id_to_run.get(rec.scenario_id)
                        if rec.scenario_id is not None
                        else None
                    )
                )
                if target_rid and safe_run_id_fn(target_rid):
                    seen_task_ids_all.add(rec.task_id)
                    records_by_run_id[target_rid].append(rec)

    observations: list[dict[str, Any]] = []
    conflict_by_group: dict[BaselineGroupKey, list[DuplicateRunConflictItem]] = defaultdict(list)
    all_conflicts: list[DuplicateRunConflictItem] = []

    for run_id in all_run_ids:
        recs = records_by_run_id.get(run_id, [])
        latest = pick_latest_fn(recs) if recs else None
        run_dir = root / run_id
        artifact = inspect_fn(root, run_id)
        expected_task_ids = {latest.task_id} if latest is not None else None
        sidecar = (
            read_task_metrics_fn(
                run_dir,
                expected_run_id=run_id,
                expected_task_ids=expected_task_ids,
            )
            if run_dir.is_dir()
            else None
        )
        timing = fallback_timing_fn(latest, sidecar)
        group = (sidecar.get("group") if sidecar else None) or unknown_group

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
                except recovery_unavailable_cls as exc:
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
                sidecar_terminal = sidecar_stage in terminal_stages
                probe = liveness_probe or default_liveness_fn
                liveness, _owned = (
                    probe(latest.worker_id, latest.last_heartbeat_at)
                    if latest.stage in active_stages
                    else ("unknown", False)
                )
                projection_stale = (
                    latest.stage in active_stages
                    and liveness == "dead"
                    and scenario is not None
                    and artifact.manifest_state == "valid"
                    and sidecar_stage != "error"
                )
                finished_expected = (
                    latest.stage not in active_stages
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
                and sidecar.get("execution_stage") in active_stages
            ):
                parsed = parse_worker_fn(sidecar.get("worker_id"))
                pid_alive = (
                    pid_alive_fn(parsed[1]) if parsed is not None else None
                )
                finished_expected = pid_alive is False
            else:
                finished_expected = (
                    artifact.manifest_state != "missing" or artifact.has_temp_files
                )
            save_status = sidecar.get("save_status") if sidecar else None
        if scenario is not None and save_status is None:
            save_status = "saved"

        if not finished_expected and latest is not None and latest.stage in active_stages:
            auth_status, auth_deliverable = None, None
        else:
            auth_status, auth_deliverable, _conflicts = resolve_conclusion_fn(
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
            read_save_attempts_fn(
                run_dir,
                expected_run_id=run_id,
                expected_task_ids=expected_task_ids,
            )
            if run_dir.is_dir()
            else []
        )
        merged_attempts = merge_save_attempts_fn(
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
        timing = fallback_timing_fn(rec, None)
        finished_expected = rec.stage not in active_stages or rec.recovery_status in {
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
                "group": unknown_group,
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
        overall_group = unknown_group
    elif len(grouped_obs) == 1:
        overall_group = next(iter(grouped_obs))
    else:
        overall_group = group_cls(
            code_commit="all",
            config_digest="all",
            model_id="all",
            dataset_version="all",
        )

    overall = aggregate_group_fn(overall_group, observations, all_conflicts)
    groups = tuple(
        aggregate_group_fn(grp, grp_obs, conflict_by_group.get(grp, ()))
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
    legacy_compat = evaluate_legacy_fn(
        legacy_fixtures_dir=legacy_fixtures_dir,
        include_builtin_probe=include_builtin_legacy_probe,
    )

    if partial_db_error:
        db_available = False
        db_message = partial_db_error

    return report_cls(
        schema_version=metrics_schema_version,
        generated_at=utc_now_fn(),
        measurement_notice=measurement_notice,
        db_available=db_available,
        db_message=db_message,
        overall=overall,
        groups=groups,
        legacy_compat=legacy_compat,
    )

__all__ = [
    "MODEL_CALLS_FILE",
    "logger",
    "_default_worker_liveness",
    "_dataset_version",
    "_fallback_timing_from_record",
    "_git_short_commit",
    "_merge_terminal_memory_record",
    "_pick_latest_record",
    "_read_manifest_dict",
    "_resolve_authoritative_conclusion",
    "_text_list",
    "_utc_now_iso",
    "collect_baseline_metrics",
    "current_baseline_group",
    "read_model_calls_diagnostics",
    "write_task_metrics",
]
