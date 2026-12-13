"""任务重启恢复与人工补偿端口契约（纯标准库，不依赖存储或 Web 实现）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

WorkerLiveness = Literal["alive", "dead", "unknown"]
ManifestState = Literal[
    "valid",
    "missing",
    "unreadable",
    "incomplete",
    "unsupported_version",
    "run_id_mismatch",
    "invalid_path",
]
RecoveryClassification = Literal[
    "healthy",
    "missing_db_record",
    "projection_stale",
    "interrupted",
    "pending_verification",
    "import_failed",
    "inconsistent",
]
RecoveryAction = Literal[
    "backfill_db",
    "reconcile_projection",
    "mark_interrupted",
    "mark_import_failed",
    "rerun",
]

ACTIVE_TASK_STAGES: frozenset[str] = frozenset(
    {"queued", "parsing", "normalizing", "rendering", "simulating", "evaluating"}
)
TERMINAL_TASK_STAGES: frozenset[str] = frozenset({"done", "error"})
KNOWN_RESULT_STATUSES: frozenset[str] = frozenset(
    {"passed", "degraded", "approximated", "failed", "unsupported"}
)
DELIVERABLE_STATUSES: frozenset[str] = frozenset({"passed", "degraded", "approximated"})


def manifest_integrity_problems(data: dict[str, Any], version: int) -> list[str]:
    """校验最终报告的最小完整性：结果状态、交付结论、检查列表与结构字段必须自洽。"""
    problems: list[str] = []
    raw_status = data.get("status")
    status = raw_status.strip() if isinstance(raw_status, str) else ""
    if status not in KNOWN_RESULT_STATUSES:
        problems.append(f"status 缺失或不是已知结果状态（{raw_status!r}）")

    mission = data.get("mission")
    if mission is not None:
        if not isinstance(mission, dict):
            problems.append("mission 不是 JSON 对象")
        elif "ok" in mission and not isinstance(mission["ok"], bool):
            problems.append("mission.ok 不是布尔值")

    checks = data.get("checks")
    if checks is not None:
        if not isinstance(checks, list) or any(not isinstance(item, dict) for item in checks):
            problems.append("checks 必须是 JSON 对象列表")
        elif any("ok" in item and not isinstance(item["ok"], bool) for item in checks):
            problems.append("checks[].ok 必须是布尔值")

    for obj_field in ("contract", "laydown"):
        val = data.get(obj_field)
        if val is not None and not isinstance(val, dict):
            problems.append(f"{obj_field} 不是 JSON 对象")

    if version >= 2:
        if "run_id" not in data:
            problems.append("缺少 run_id")
        if not isinstance(data.get("deliverable"), bool):
            problems.append("deliverable 缺失或不是布尔值")
    else:
        if "deliverable" in data and not isinstance(data["deliverable"], bool):
            problems.append("deliverable 不是布尔值")
        if (
            status in DELIVERABLE_STATUSES
            and "deliverable" not in data
            and not (isinstance(mission, dict) and isinstance(mission.get("ok"), bool))
        ):
            problems.append("v1 报告缺少 deliverable 且缺少有效 mission.ok 布尔校验")

    if (
        not problems
        and data.get("deliverable") is True
        and status not in DELIVERABLE_STATUSES
    ):
        problems.append(f"deliverable=true 与结果状态 {status!r} 自相矛盾")
    return problems


@dataclass(frozen=True)
class PersistedTaskRecord:
    """持久化任务行在应用层的只读快照。"""

    task_id: str
    run_id: str | None
    parent_task_id: str | None
    scenario_id: int | None
    stage: str
    progress: int
    message: str
    error_message: str | None
    worker_id: str | None
    last_heartbeat_at: datetime | None
    request_payload: dict[str, Any] | None
    result_status: str | None
    deliverable: bool | None
    save_status: str | None
    result_summary: dict[str, Any] | None
    recovery_status: str | None
    state_version: int
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime | None
    rerun_task_id: str | None = None
    rerun_claimer_id: str | None = None
    exec_finished_at: datetime | None = None


@dataclass(frozen=True)
class LinkedScenarioSummary:
    """方案主表与任务核对所需的最小只读摘要。"""

    scenario_id: int
    run_id: str
    status: str
    deliverable: bool | None
    run_dir: str


@dataclass(frozen=True)
class RunArtifactReport:
    """运行目录产物与报告校验结果。"""

    run_id: str | None
    run_dir: Path | None
    manifest_state: ManifestState
    manifest_version: int | None = None
    manifest_error: str = ""
    result_status: str | None = None
    deliverable: bool | None = None
    fail_reason: str = ""
    error_code: str | None = None
    behavior_layer: str | None = None
    has_temp_files: bool = False
    temp_files: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecoveryDiagnosis:
    """单条任务重启恢复诊断结论与可执行人工补偿清单。"""

    task_id: str
    run_id: str | None
    parent_task_id: str | None
    stage: str
    progress: int
    message: str
    error_message: str | None
    worker_id: str | None
    worker_liveness: WorkerLiveness
    last_heartbeat_at: datetime | None
    state_version: int
    scenario_id: int | None
    result_status: str | None
    deliverable: bool | None
    save_status: str | None
    recovery_status: str | None
    classification: RecoveryClassification
    manifest_state: ManifestState
    manifest_version: int | None
    has_temp_files: bool
    temp_files: tuple[str, ...]
    diagnostic: str
    available_actions: tuple[RecoveryAction, ...]
    can_rerun: bool
    created_at: datetime
    finished_at: datetime | None
    rerun_task_id: str | None = None


@dataclass(frozen=True)
class RecoveryListResult:
    """重启恢复列表查询结果（数据库不可用时显式上报而非伪造）。"""

    db_available: bool
    db_message: str
    total: int
    items: tuple[RecoveryDiagnosis, ...] = ()


@dataclass(frozen=True)
class CompensationResult:
    """人工补偿操作结果。"""

    action: RecoveryAction
    changed: bool
    message: str
    diagnosis: RecoveryDiagnosis
    scenario_id: int | None = None
    rerun_task_id: str | None = None
    rerun_run_id: str | None = None


class RecoveryNotFound(Exception):
    """请求恢复的任务记录不存在。"""


class RecoveryConflict(Exception):
    """任务当前状态不允许该补偿操作，或并发状态版本号冲突。"""


class RecoveryUnavailable(Exception):
    """数据库未配置或不可用，无法执行恢复查询或补偿。"""


class RecoveryValidationError(ValueError):
    """非法的补偿参数或无法解析的请求引用。"""


class TaskRecoveryStore(Protocol):
    """任务恢复仓储端口：所有写操作均须按 `expected_version` 做乐观锁校验。"""

    def get_task(self, task_id: str) -> PersistedTaskRecord | None: ...

    def list_tasks(self, limit: int = 50) -> list[PersistedTaskRecord]: ...

    def find_scenario_by_run_id(self, run_id: str) -> LinkedScenarioSummary | None: ...

    def find_scenario_by_id(self, scenario_id: int) -> LinkedScenarioSummary | None: ...

    def import_run_and_update_task(
        self,
        task_id: str,
        expected_version: int,
        run_dir: Path,
        *,
        mode: str | None,
        output_format: str | None,
        result_status: str | None,
        deliverable: bool | None,
        result_summary: dict[str, Any],
        message: str,
    ) -> tuple[PersistedTaskRecord, LinkedScenarioSummary]: ...

    def update_task_projection(
        self,
        task_id: str,
        expected_version: int,
        *,
        stage: str,
        progress: int,
        message: str,
        error_message: str | None,
        scenario_id: int | None,
        result_status: str | None,
        deliverable: bool | None,
        save_status: str | None,
        result_summary: dict[str, Any] | None,
        recovery_status: str,
        mark_finished: bool,
    ) -> PersistedTaskRecord: ...

    def claim_rerun(
        self,
        task_id: str,
        expected_version: int,
        child_task_id: str,
        *,
        expected_stale_rerun_id: str | None = None,
        claimer_worker_id: str | None = None,
    ) -> PersistedTaskRecord:
        """原子登记重跑子任务（支持接管未完成入队的陈旧登记），防止重复重跑。"""
        ...

    def release_rerun(self, task_id: str, child_task_id: str) -> None:
        """重跑提交失败时撤销本次登记（只撤销与 `child_task_id` 一致的登记）。"""
        ...


__all__ = [
    "ACTIVE_TASK_STAGES",
    "CompensationResult",
    "DELIVERABLE_STATUSES",
    "KNOWN_RESULT_STATUSES",
    "LinkedScenarioSummary",
    "ManifestState",
    "PersistedTaskRecord",
    "RecoveryAction",
    "RecoveryClassification",
    "RecoveryConflict",
    "RecoveryDiagnosis",
    "RecoveryListResult",
    "RecoveryNotFound",
    "RecoveryUnavailable",
    "RecoveryValidationError",
    "RunArtifactReport",
    "TERMINAL_TASK_STAGES",
    "TaskRecoveryStore",
    "WorkerLiveness",
    "manifest_integrity_problems",
]
