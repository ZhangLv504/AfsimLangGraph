"""恢复诊断的产物与执行者探测原语（S5-4 从 recovery.py 拆出，纯内部结构重构）。

职责边界：
- 运行标识安全校验与临时文件扫描；
- `inspect_run_artifact`：运行目录产物与 manifest 版本/完整性/交付结论的只读检查；
- `parse_worker_id` / `is_local_pid_alive`：执行者标识解析与本机存活探测；
- `_conclusion_conflicts`：任务行、方案表与磁盘报告之间的结论冲突核对。

不包含恢复分类规则或人工补偿编排；对外兼容导出由
`afsim_lg.application.recovery` 负责。
"""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
from typing import Any, Callable

from afsim_lg.contract import manifest_schema_version
from afsim_lg.ports.recovery import (
    DELIVERABLE_STATUSES,
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RunArtifactReport,
    manifest_integrity_problems,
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
        "task_metrics.json",
        "save_attempts.json",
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


def inspect_run_artifact(
    runs_dir: Path,
    run_id: str | None,
    *,
    json_mod: Any | None = None,
    schema_version_fn: Callable[[Any], int] | None = None,
    integrity_problems_fn: Callable[[Any, int], list[str]] | None = None,
    is_safe_run_id_fn: Callable[[str | None], bool] | None = None,
    scan_temp_files_fn: Callable[[Path], tuple[str, ...]] | None = None,
    deliverable_statuses: Any | None = None,
    artifact_cls: Callable[..., RunArtifactReport] | None = None,
) -> RunArtifactReport:
    """只读检查运行目录产物与 `manifest.json` 的可读性、完整性及版本归属。"""
    serializer = json_mod if json_mod is not None else json
    schema_version = (
        schema_version_fn if schema_version_fn is not None else manifest_schema_version
    )
    integrity_problems = (
        integrity_problems_fn
        if integrity_problems_fn is not None
        else manifest_integrity_problems
    )
    safe_run_id = (
        is_safe_run_id_fn if is_safe_run_id_fn is not None else _is_safe_run_id
    )
    scan_temp = (
        scan_temp_files_fn if scan_temp_files_fn is not None else _scan_temp_files
    )
    deliverable_set = (
        deliverable_statuses
        if deliverable_statuses is not None
        else DELIVERABLE_STATUSES
    )
    make_report = artifact_cls if artifact_cls is not None else RunArtifactReport

    if run_id is None or run_id == "":
        return make_report(
            run_id=run_id,
            run_dir=None,
            manifest_state="missing",
            manifest_error="任务缺少 run_id，无法定位运行目录",
        )
    if not safe_run_id(run_id):
        return make_report(
            run_id=run_id,
            run_dir=None,
            manifest_state="invalid_path",
            manifest_error="运行标识包含非法路径字符",
        )
    root = Path(runs_dir).resolve()
    target = (root / run_id).resolve()
    if root not in target.parents:
        return make_report(
            run_id=run_id,
            run_dir=target,
            manifest_state="invalid_path",
            manifest_error="运行目录越出受管根目录",
        )
    temp_files = scan_temp(target)
    has_temp = bool(temp_files)
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        return make_report(
            run_id=run_id,
            run_dir=target,
            manifest_state="missing",
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    decode_error = getattr(serializer, "JSONDecodeError", ValueError)
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        data = serializer.loads(raw_text)
    except (OSError, UnicodeDecodeError, decode_error, ValueError) as exc:
        return make_report(
            run_id=run_id,
            run_dir=target,
            manifest_state="unreadable",
            manifest_error=f"无法读取或解析 manifest.json（{type(exc).__name__}）",
            has_temp_files=has_temp,
            temp_files=temp_files,
        )
    if not isinstance(data, dict):
        return make_report(
            run_id=run_id,
            run_dir=target,
            manifest_state="unreadable",
            manifest_error="manifest.json 顶层结构不是 JSON 对象",
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    try:
        version = schema_version(data)
    except ValueError as exc:
        return make_report(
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
            return make_report(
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

    problems = integrity_problems(data, version)
    if problems:
        return make_report(
            run_id=run_id,
            run_dir=target,
            manifest_state="incomplete",
            manifest_version=version,
            manifest_error="manifest.json 不完整：" + "；".join(problems),
            has_temp_files=has_temp,
            temp_files=temp_files,
        )

    status = str(data["status"]).strip()
    if isinstance(data.get("deliverable"), bool):
        deliverable: bool = data["deliverable"]
    else:
        mission = data.get("mission") if isinstance(data.get("mission"), dict) else {}
        deliverable = bool(mission.get("ok") is True and status in deliverable_set)

    return make_report(
        run_id=run_id,
        run_dir=target,
        manifest_state="valid",
        manifest_version=version,
        result_status=status,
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


def _conclusion_conflicts(
    record: PersistedTaskRecord,
    artifact: RunArtifactReport,
    scenario: LinkedScenarioSummary | None,
    *,
    sidecar_stage: str | None = None,
) -> list[str]:
    """列出已记录的交付结论（任务行、方案表）与磁盘报告之间的冲突。"""
    conflicts: list[str] = []
    if record.stage == "error" or sidecar_stage == "error":
        conflicts.append("任务终态已记录为 error")
    if record.result_status is not None and record.result_status != artifact.result_status:
        conflicts.append(
            f"任务记录结果状态 {record.result_status!r} ≠ 报告 {artifact.result_status!r}"
        )
    if record.deliverable is not None and record.deliverable != artifact.deliverable:
        conflicts.append(
            f"任务记录可交付 {record.deliverable!r} ≠ 报告 {artifact.deliverable!r}"
        )
    if scenario is not None:
        if scenario.status != artifact.result_status:
            conflicts.append(
                f"方案表状态 {scenario.status!r} ≠ 报告 {artifact.result_status!r}"
            )
        if scenario.deliverable is not None and scenario.deliverable != artifact.deliverable:
            conflicts.append(
                f"方案表可交付 {scenario.deliverable!r} ≠ 报告 {artifact.deliverable!r}"
            )
        if record.scenario_id is not None and record.scenario_id != scenario.scenario_id:
            conflicts.append(
                f"任务关联方案 #{record.scenario_id} ≠ 按运行标识找到的方案 #{scenario.scenario_id}"
            )
    return conflicts


__all__ = [
    "_SAFE_TEMP_NAMES",
    "_conclusion_conflicts",
    "_is_safe_run_id",
    "_scan_temp_files",
    "inspect_run_artifact",
    "is_local_pid_alive",
    "parse_worker_id",
]
