"""任务恢复仓储的失败补录审计留痕（S5-5 从 db/recovery.py 拆出，纯内部结构重构）。

职责边界：
- `_nonneg_int`：非负整数容错归一；
- `_merge_save_audit_summary`：补录/投影修复时保留既有入库失败与重试计数；
- `record_failed_backfill_attempt`：业务事务回滚后用独立短事务补记失败审计，
  不改动业务状态字段。

不包含查询兼容、行投影或补录/投影/重跑事务；对外兼容导出由
`afsim_lg.db.recovery` 负责。
"""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import update

from afsim_lg.db.engine import session_scope
from afsim_lg.db.models import ScenarioTask
from afsim_lg.db.repository import get_task
from afsim_lg.ports.metrics import merge_save_attempts


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _merge_save_audit_summary(
    current_save_status: str | None,
    current_summary: dict[str, Any] | None,
    new_summary: dict[str, Any] | None,
    *,
    new_save_status: str | None,
    count_retry: bool,
    nonneg_int_fn: Callable[[Any], int] | None = None,
) -> dict[str, Any] | None:
    """在补录或投影修复时保留既有入库失败次数与重试次数，防止指标失真。"""
    nonneg = nonneg_int_fn if nonneg_int_fn is not None else _nonneg_int
    curr_dict = current_summary if isinstance(current_summary, dict) else {}
    prev_failures = nonneg(curr_dict.get("save_failed_count"))
    prev_retries = nonneg(curr_dict.get("save_retry_count"))
    prev_initial = curr_dict.get("initial_save_status")
    if count_retry and current_save_status == "failed":
        if prev_failures == 0:
            prev_failures = 1
        if prev_initial is None:
            prev_initial = "failed"
    if (
        prev_failures == 0
        and prev_retries == 0
        and not count_retry
        and prev_initial is None
    ):
        return new_summary

    merged = (
        dict(new_summary)
        if isinstance(new_summary, dict)
        else (dict(curr_dict) if curr_dict else {})
    )
    if prev_initial == "failed":
        merged["initial_save_status"] = "failed"
    if prev_failures > 0:
        merged["save_failed_count"] = prev_failures
    next_retries = prev_retries + (1 if count_retry else 0)
    if next_retries > 0:
        merged["save_retry_count"] = next_retries
    return merged


def record_failed_backfill_attempt(
    url: str,
    task_id: str,
    *,
    attempt_id: str,
    initial_failed: bool,
    session_scope_fn: Callable[..., Any] | None = None,
    get_task_fn: Callable[..., Any] | None = None,
    merge_save_attempts_fn: Callable[..., Any] | None = None,
    nonneg_int_fn: Callable[[Any], int] | None = None,
) -> None:
    """业务事务失败回滚后，用独立短事务补记本次补录失败审计，不改动业务状态字段。"""
    scope = session_scope_fn if session_scope_fn is not None else session_scope
    find_task = get_task_fn if get_task_fn is not None else get_task
    merge_attempts = (
        merge_save_attempts_fn
        if merge_save_attempts_fn is not None
        else merge_save_attempts
    )
    nonneg = nonneg_int_fn if nonneg_int_fn is not None else _nonneg_int
    try:
        with scope(url) as session:
            current = find_task(session, task_id)
            if current is None:
                return
            curr_summary = (
                dict(current.result_summary_json)
                if isinstance(current.result_summary_json, dict)
                else {}
            )
            eff_initial_failed = (
                initial_failed
                or current.save_status == "failed"
                or curr_summary.get("initial_save_status") == "failed"
            )
            initial_attempts = (
                [
                    {
                        "attempt_id": f"initial:{task_id}",
                        "kind": "initial",
                        "ok": False,
                        "task_id": task_id,
                    }
                ]
                if eff_initial_failed
                else []
            )
            attempts = merge_attempts(
                curr_summary.get("save_attempts"),
                initial_attempts,
                [
                    {
                        "attempt_id": attempt_id,
                        "kind": "backfill",
                        "ok": False,
                        "task_id": task_id,
                    }
                ],
            )
            backfill_failed = sum(
                1 for a in attempts if a["kind"] == "backfill" and not a["ok"]
            )
            backfill_total = sum(
                1 for a in attempts if a["kind"] == "backfill"
            )
            if eff_initial_failed:
                curr_summary["initial_save_status"] = "failed"
            curr_summary["save_attempts"] = attempts
            curr_summary["save_failed_count"] = max(
                nonneg(curr_summary.get("save_failed_count")),
                (1 if eff_initial_failed else 0) + backfill_failed,
            )
            curr_summary["save_retry_count"] = max(
                nonneg(curr_summary.get("save_retry_count")),
                backfill_total,
            )
            session.execute(
                update(ScenarioTask)
                .where(ScenarioTask.task_id == task_id)
                .values(result_summary_json=curr_summary)
            )
    except Exception:  # noqa: BLE001 - 审计短事务失败不得覆盖主异常
        return


__all__ = [
    "_merge_save_audit_summary",
    "_nonneg_int",
    "record_failed_backfill_attempt",
]
