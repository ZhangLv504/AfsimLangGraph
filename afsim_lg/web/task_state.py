"""Web 任务状态模型（S5-3 从 task_runner.py 拆出，纯内部结构重构）。

职责边界：阶段进度/提示语与保留上限常量、`SaveOutcome` 终态保存结果、
`TaskState` 任务可观测状态（事件游标、快照与终态发布）。

不包含线程池调度、进度源适配或数据库持久化；对外兼容导出由
`afsim_lg.web.task_runner` 负责。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from afsim_lg.db.models import utcnow
from afsim_lg.ports.metrics import StartupKind
from afsim_lg.ports.recovery import PersistedTaskRecord
from afsim_lg.web.schemas import SaveStatus

# 阶段顺序即进度单调的来源；done/error 是终态
STAGE_PROGRESS: dict[str, int] = {
    "queued": 0,
    "parsing": 6,
    "normalizing": 22,
    "rendering": 42,
    "simulating": 62,
    "evaluating": 86,
    "done": 100,
    "error": 100,
}
STAGE_MESSAGES: dict[str, str] = {
    "queued": "排队等待执行",
    "parsing": "解析需求事实与能力边界",
    "normalizing": "归一化部署态并做静态检查",
    "rendering": "渲染 AFSIM 工程文件",
    "simulating": "mission.exe 仿真执行中",
    "evaluating": "汇总验收证据与仿真事件",
    "done": "任务完成",
    "error": "任务失败",
}
DEFAULT_HEARTBEAT_INTERVAL_SEC = 5.0
DEFAULT_HEARTBEAT_TIMEOUT_SEC = 30.0
# 单个任务事件列表的安全上限：正常任务只有十余个阶段事件，超限时仅保留最新事件
MAX_TASK_EVENTS = 200


def _now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class SaveOutcome:
    """方案事务的最终结果。只有可读取的报告才可提示补同步。"""

    status: SaveStatus
    scenario_id: int | None = None
    can_sync: bool = False

    def __post_init__(self) -> None:
        if self.status == "saved":
            if self.scenario_id is None or self.scenario_id <= 0:
                raise ValueError("入库成功需要有效的方案 ID")
        elif self.scenario_id is not None:
            raise ValueError("未入库不能关联方案 ID")

    def message(self) -> str:
        """返回可供用户操作的保存提示，不暴露连接参数。"""
        if self.status == "saved":
            return "报告已入库"
        if self.status == "disabled":
            return "未启用数据库，报告未入库"
        if self.can_sync:
            return "报告未入库，数据库恢复后可点击「同步本地库」"
        return "报告未入库，请检查运行目录"


def _result_message(status: str | None, deliverable: bool | None) -> str:
    if deliverable is True:
        return "已降级交付" if status == "degraded" else "已交付"
    if status == "unsupported":
        return "请求超出支持范围，未交付"
    return "未交付" if deliverable is False else "任务完成，交付结果未知"


@dataclass
class TaskState:
    """一个生成任务的全部可观测状态。"""

    task_id: str
    requirement: str
    chain: str
    mode: str
    run_id: str
    format: str = "single"
    fallback_to_laydown: bool = True
    stage: str = "queued"
    progress: int = 0
    message: str = STAGE_MESSAGES["queued"]
    error: str | None = None
    scenario_id: int | None = None
    db_saved: bool = False
    result_status: str | None = None
    deliverable: bool | None = None
    save_status: SaveStatus | None = None
    finished: bool = False
    created_at: str = field(default_factory=_now_text)
    events: list[dict] = field(default_factory=list)
    # 已裁剪掉的事件条数：SSE 游标是绝对事件序号，裁剪后需用偏移量换算本地下标
    _event_offset: int = field(default=0, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    parent_task_id: str | None = field(default=None, repr=False)
    customer_override: str | None = field(default=None, repr=False)
    submitted_mono: float = field(default_factory=time.monotonic, repr=False)
    started_mono: float | None = field(default=None, repr=False)
    queue_ms: float | None = field(default=None, repr=False)
    exec_ms: float | None = field(default=None, repr=False)
    save_ms: float | None = field(default=None, repr=False)
    startup_kind: StartupKind = field(default="unknown", repr=False)
    concurrency: int | None = field(default=None, repr=False)
    created_at_utc: datetime = field(default_factory=utcnow, repr=False)
    started_at_utc: datetime | None = field(default=None, repr=False)
    exec_finished_at_utc: datetime | None = field(default=None, repr=False)
    finished_at_utc: datetime | None = field(default=None, repr=False)

    def push(
        self,
        stage: str,
        message: str | None = None,
        *,
        error: str | None = None,
        force: bool = False,
    ) -> dict:
        """推进阶段并记录一条事件；进度只增不减（除非 force）。"""
        with self.lock:
            if self.finished:
                return {}
            target = STAGE_PROGRESS.get(stage, self.progress)
            if not force:
                # 观察线程可能比主线程晚一拍，回退阶段只会让用户困惑
                if target < self.progress and stage not in {"error", "done"}:
                    return {}
            self.stage = stage
            self.progress = target if not force else max(target, self.progress)
            if message is not None:
                self.message = message
            if error is not None:
                self.error = error
                self.finished = True
            if stage in {"done", "error"}:
                self.finished = True
                if self.finished_at_utc is None:
                    self.finished_at_utc = utcnow()
            # 观察线程每 0.4 秒都会重推同一阶段：状态未变时不重复入队
            if (
                self.events
                and self.events[-1]["stage"] == self.stage
                and self.events[-1]["message"] == self.message
            ):
                return {}
            return self._publish_locked()

    def _fields_locked(self) -> dict:
        return {
            "task_id": self.task_id,
            "stage": self.stage,
            "progress": self.progress,
            "message": self.message,
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "error": self.error,
            "db_saved": self.db_saved,
            "save_status": self.save_status,
            "result_status": self.result_status,
            "deliverable": self.deliverable,
        }

    def _trim_events_locked(self) -> None:
        overflow = len(self.events) - MAX_TASK_EVENTS
        if overflow > 0:
            del self.events[:overflow]
            self._event_offset += overflow

    def _publish_locked(self) -> dict:
        event = {**self._fields_locked(), "timestamp": _now_text()}
        self.events.append(event)
        self._trim_events_locked()
        return event

    def finish(self, scenario_id: int | None, db_saved: bool) -> None:
        """兼容只有入库标志的旧调用，交付结论保留为未知。"""
        saved = db_saved and scenario_id is not None and scenario_id > 0
        self.complete({}, SaveOutcome("saved", scenario_id) if saved else SaveOutcome("failed"))

    def complete(self, report: dict, outcome: SaveOutcome) -> None:
        """一次性发布报告、保存状态与终态事件，避免快照和 SSE 读到不同结果。"""
        with self.lock:
            if self.finished:
                return
            self.result_status = report.get("status")
            value = report.get("deliverable")
            self.deliverable = value if isinstance(value, bool) else None
            self.scenario_id = outcome.scenario_id
            self.save_status = outcome.status
            self.db_saved = outcome.status == "saved"
            self.message = f"{_result_message(self.result_status, self.deliverable)}，{outcome.message()}"
            self.stage = "done"
            self.progress = STAGE_PROGRESS["done"]
            self.finished = True
            if self.finished_at_utc is None:
                self.finished_at_utc = utcnow()
            self._publish_locked()

    def snapshot(self, since: int = 0) -> tuple[list[dict], bool]:
        """取 `since` 之后的事件与是否已结束（`since` 为绝对事件序号）。"""
        with self.lock:
            local_start = max(0, since - self._event_offset)
            return list(self.events[local_start:]), self.finished

    def snapshot_with_cursor(self, since: int = 0) -> tuple[list[dict], bool, int]:
        """取 `since` 之后的未读事件并返回下一游标，裁剪后仍保持绝对序号连续。"""
        with self.lock:
            local_start = max(0, since - self._event_offset)
            events = list(self.events[local_start:])
            return events, self.finished, self._event_offset + len(self.events)

    def apply_persisted(self, record: PersistedTaskRecord) -> None:
        """人工补偿提交后把数据库投影同步到内存任务表、快照与 SSE 终态事件。

        终态只发布一次：若最后一条已是终态事件则原位替换，避免重放时读到两个终态。
        """
        with self.lock:
            target_stage = record.stage
            target_progress = max(0, min(100, int(record.progress)))
            target_message = record.message
            target_error = record.error_message
            target_scenario_id = record.scenario_id
            target_result_status = record.result_status
            target_deliverable = record.deliverable
            target_save_status = (
                record.save_status  # type: ignore[assignment]
                if record.save_status in {"saved", "disabled", "failed"}
                else None
            )
            target_db_saved = target_save_status == "saved" and record.scenario_id is not None
            terminal = target_stage in {"done", "error"}
            target_finished = self.finished or terminal
            if (
                self.stage == target_stage
                and self.progress == target_progress
                and self.message == target_message
                and self.error == target_error
                and self.scenario_id == target_scenario_id
                and self.result_status == target_result_status
                and self.deliverable == target_deliverable
                and self.save_status == target_save_status
                and self.db_saved == target_db_saved
                and self.finished == target_finished
            ):
                return
            self.stage = target_stage
            self.progress = target_progress
            self.message = target_message
            self.error = target_error
            self.scenario_id = target_scenario_id
            self.result_status = target_result_status
            self.deliverable = target_deliverable
            self.save_status = target_save_status
            self.db_saved = target_db_saved
            self.finished = target_finished
            if terminal:
                self.finished_at_utc = (
                    record.finished_at or self.finished_at_utc or utcnow()
                )
            event = {**self._fields_locked(), "timestamp": _now_text()}
            if terminal and self.events and self.events[-1]["stage"] in {"done", "error"}:
                self.events[-1] = event
            else:
                self.events.append(event)
            self._trim_events_locked()

    def as_dict(self) -> dict:
        with self.lock:
            return {
                **self._fields_locked(),
                "requirement": self.requirement,
                "chain": self.chain,
                "mode": self.mode,
                "format": self.format,
                "fallback_to_laydown": self.fallback_to_laydown,
                "finished": self.finished,
                "created_at": self.created_at,
            }


__all__ = [
    "DEFAULT_HEARTBEAT_INTERVAL_SEC",
    "DEFAULT_HEARTBEAT_TIMEOUT_SEC",
    "MAX_TASK_EVENTS",
    "STAGE_MESSAGES",
    "STAGE_PROGRESS",
    "SaveOutcome",
    "TaskState",
    "_now_text",
    "_result_message",
]
