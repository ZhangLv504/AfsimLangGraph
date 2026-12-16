"""生成修复循环与纯态势回退（S5-1 从 generation.py 拆出，纯内部结构重构）。

职责边界：当单轮 attempt 未通过时，按归因执行环境跳过、行为修复/懒回退或
底座修复循环；不改变验收口径、修复预算、事件序列或错误码。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from afsim_lg.application.generation_attempt import (
    clear_behavior_artifacts,
    prepare_stage_b,
)
from afsim_lg.application.generation_report import (
    _apply_capability_checks,
    _classify_failure_source,
    write_laydown_artifacts,
)
from afsim_lg.issues import issues_from_attempt, retry_policy
from afsim_lg.laydown.repair import (
    BEHAVIOR_REPAIR_BUDGET,
    REPAIR_BUDGET,
    _failure_brief,
    _repair_laydown,
    repair_behavior,
)
from afsim_lg.laydown.schema import Laydown
from afsim_lg.ports.events import STAGE_NORMALIZING
from afsim_lg.ports.model import ModelError


@dataclass
class RepairPhaseResult:
    """一次失败后的修复阶段结果（仅内部编排使用）。"""

    attempt: dict
    laydown: Laydown
    base_laydown: Laydown
    repairs: list[dict]
    degradations: list[dict]
    failure_source: str
    fallback_triggered: bool
    strict_behavior_failed: bool
    behavior_residual: Any
    behavior_error: str
    l3_fragment: str
    attempted_layer: str


def _hook_fallback(
    name: str, defaults: dict[str, Any] | None, default: Any
) -> Any:
    """优先使用入口注入的兼容钩子（保留 monkeypatch 缝隙），否则用默认实现。"""
    if defaults is not None:
        value = defaults.get(name)
        if value is not None:
            return value
    return default


def run_repair_phase(
    *,
    attempt: dict,
    laydown: Laydown,
    base_laydown: Laydown,
    repairs: list[dict],
    degradations: list[dict],
    behavior_active: bool,
    resolved: Any,
    requirement_spec: Any,
    spec_error: str,
    render_fn: Any,
    check_patch: Any,
    attempted_layer: str,
    capability: Any,
    soft_unsupported: tuple,
    legacy_fallback: bool,
    behavior_residual: Any,
    behavior_error: str,
    l3_fragment: str,
    deps: Any,
    emitter: Any,
    run_dir: Path,
    call_attempt: Callable[..., dict],
    stage_gateway: Callable[[str, bool], Any],
    normalize_fn: Any,
    defaults: dict[str, Any] | None = None,
) -> RepairPhaseResult:
    """在 attempt 未通过时执行对应修复/回退，保持既有事件与留痕顺序。"""
    classify_failure_source_fn = _hook_fallback(
        "_classify_failure_source", defaults, _classify_failure_source
    )
    apply_capability_checks_fn = _hook_fallback(
        "_apply_capability_checks", defaults, _apply_capability_checks
    )
    clear_behavior_artifacts_fn = _hook_fallback(
        "_clear_behavior_artifacts", defaults, clear_behavior_artifacts
    )
    prepare_stage_b_fn = _hook_fallback("_prepare_stage_b", defaults, prepare_stage_b)
    write_laydown_artifacts_fn = _hook_fallback(
        "write_laydown_artifacts", defaults, write_laydown_artifacts
    )

    failure_source = classify_failure_source_fn(attempt, behavior_active)
    fallback_triggered = False
    strict_behavior_failed = False

    if failure_source == "environment":
        repairs.append(
            {
                "attempt": 1,
                "scope": "environment",
                "reason": _failure_brief(attempt),
                "status": "skipped",
                "error": "检测到环境或引擎超时错误，不触发修复或纯态势回退",
            }
        )
    elif failure_source == "behavior":
        current_fragment = attempt["files"].get("behavior.txt", "")
        repair_base = laydown.model_copy(deep=True)
        repair_base.unmapped_behaviors = []
        custom_repair_behavior = deps.repair_behavior if deps is not None else None
        for round_no in range(1, BEHAVIOR_REPAIR_BUDGET + 1):
            if attempt["passed"]:
                break
            brief = _failure_brief(attempt)
            if custom_repair_behavior is not None:
                fixed_frag, beh_rep_err = custom_repair_behavior(
                    resolved.requirement, repair_base, current_fragment, brief
                )
            else:
                fixed_frag, beh_rep_err = repair_behavior(
                    resolved.requirement,
                    repair_base,
                    current_fragment,
                    brief,
                    gateway=stage_gateway("repair_behavior", True),
                )
            if not fixed_frag:
                repairs.append(
                    {
                        "attempt": round_no,
                        "scope": "behavior",
                        "reason": brief,
                        "status": "skipped",
                        "error": beh_rep_err,
                    }
                )
                break
            if fixed_frag.strip() == current_fragment.strip():
                repairs.append(
                    {
                        "attempt": round_no,
                        "scope": "behavior",
                        "reason": brief,
                        "status": "skipped",
                        "error": "修复模型返回与上一轮完全相同的行为片段，不再重复运行",
                    }
                )
                break
            (run_dir / f"behavior.attempt{round_no}.txt").write_text(
                current_fragment, encoding="utf-8"
            )
            current_fragment = fixed_frag
            laydown = repair_base.model_copy(deep=True)
            emitter.retry_started(
                STAGE_NORMALIZING,
                f"第 {emitter.attempt + 1} 次尝试：修复行为并重新验证",
            )
            attempt = call_attempt(
                laydown,
                resolved.requirement,
                run_dir,
                resolved.with_behavior,
                render_fn,
                check_patch,
                "",
                requirement_spec,
                spec_error,
                attempt_no=emitter.attempt,
                override_fragment=fixed_frag,
                behavior_layer_hint=(
                    attempted_layer if attempted_layer != "none" else "L3_free"
                ),
            )
            apply_capability_checks_fn(attempt, capability, soft_unsupported)
            repairs.append(
                {
                    "attempt": round_no,
                    "scope": "behavior",
                    "reason": brief,
                    "status": "retried",
                    "passed": attempt["passed"],
                    "mission_errors": attempt["mission"]["errors"][:5],
                }
            )
        if not attempt["passed"]:
            if resolved.fallback_to_laydown and resolved.explicit_mode == "tactic":
                fallback_triggered = True
                clear_behavior_artifacts_fn(run_dir)
                laydown = base_laydown.model_copy(deep=True)
                write_laydown_artifacts_fn(run_dir, laydown)
                emitter.retry_started(
                    STAGE_NORMALIZING,
                    f"第 {emitter.attempt + 1} 次尝试：回退纯态势底座重新验证",
                )
                attempt = call_attempt(
                    laydown,
                    resolved.requirement,
                    run_dir,
                    False,
                    render_fn,
                    check_patch,
                    "",
                    requirement_spec,
                    spec_error,
                    attempt_no=emitter.attempt,
                    omit_behavior=True,
                )
                apply_capability_checks_fn(attempt, capability, soft_unsupported)
                degradations.append(
                    {
                        "code": "BEHAVIOR_FALLBACK_TO_LAYDOWN",
                        "stage": "behavior_fallback",
                        "detail": (
                            f"行为层（{attempted_layer}）未通过验收，已从原始纯态势底座重新装配同格式工程并验证交付"
                        ),
                        "source": attempted_layer,
                    }
                )
            else:
                strict_behavior_failed = True
    else:
        legacy_chat = deps.chat if deps is not None else None
        custom_repair = deps.repair_laydown if deps is not None else None
        for round_no in range(1, REPAIR_BUDGET + 1):
            if attempt["passed"]:
                break
            issues = issues_from_attempt(attempt)
            policy = retry_policy(issues, bool(attempt["mission"].get("ok")))
            if policy.action != "repair":
                repairs.append(
                    {
                        "attempt": round_no,
                        "scope": "base",
                        "reason": _failure_brief(attempt),
                        "status": "skipped",
                        "error": policy.reason,
                    }
                )
                break
            brief = _failure_brief(attempt)
            try:
                if custom_repair is not None:
                    fixed, repair_error, patch = custom_repair(
                        resolved.requirement,
                        laydown,
                        brief,
                        issues=issues,
                        spec=requirement_spec,
                    )
                elif legacy_chat is not None:
                    fixed, repair_error, patch = _repair_laydown(
                        resolved.requirement,
                        laydown,
                        brief,
                        issues=issues,
                        spec=requirement_spec,
                        chat_fn=legacy_chat,
                        normalize_fn=normalize_fn,
                    )
                else:
                    fixed, repair_error, patch = _repair_laydown(
                        resolved.requirement,
                        laydown,
                        brief,
                        issues=issues,
                        spec=requirement_spec,
                        gateway=stage_gateway("repair_laydown", False),
                        normalize_fn=normalize_fn,
                    )
            except (
                ModelError,
                httpx.HTTPError,
                TimeoutError,
                ConnectionError,
                OSError,
            ) as exc:
                detail = (
                    exc.safe_summary()
                    if isinstance(exc, ModelError)
                    else f"{type(exc).__name__}: {exc}"
                )
                fixed, repair_error, patch = (
                    None,
                    f"修复模型不可用：{detail}",
                    [],
                )
            if fixed is None:
                repairs.append(
                    {
                        "attempt": round_no,
                        "scope": "base",
                        "reason": brief,
                        "status": "skipped",
                        "error": repair_error,
                    }
                )
                break
            (run_dir / f"laydown.attempt{round_no}.json").write_text(
                laydown.model_dump_json(indent=1), encoding="utf-8"
            )
            (run_dir / f"main.attempt{round_no}.txt").write_text(
                attempt["files"]["main.txt"], encoding="utf-8"
            )
            laydown = fixed
            base_laydown = laydown.model_copy(deep=True)
            emitter.retry_started(
                STAGE_NORMALIZING,
                f"第 {emitter.attempt + 1} 次尝试：修复部署态并重新归一化",
            )
            behavior_residual, behavior_error, l3_fragment, attempted_layer = (
                prepare_stage_b_fn(
                    resolved.requirement,
                    laydown,
                    requirement_spec,
                    with_behavior=resolved.with_behavior,
                    omit_behavior=resolved.omit_behavior,
                    deps=deps,
                    gateway_for=stage_gateway,
                )
                if not resolved.omit_behavior
                else (None, "", "", "none")
            )
            write_laydown_artifacts_fn(run_dir, laydown)
            round_kwargs: dict = (
                {"omit_behavior": True} if resolved.omit_behavior else {}
            )
            if l3_fragment:
                round_kwargs["override_fragment"] = l3_fragment
                round_kwargs["behavior_layer_hint"] = attempted_layer
            elif attempted_layer != "none":
                round_kwargs["behavior_layer_hint"] = attempted_layer
            attempt = call_attempt(
                laydown,
                resolved.requirement,
                run_dir,
                resolved.with_behavior,
                render_fn,
                check_patch,
                behavior_error,
                requirement_spec,
                spec_error,
                attempt_no=emitter.attempt,
                **round_kwargs,
            )
            if (
                legacy_fallback
                and not resolved.omit_behavior
                and behavior_residual is not None
                and not laydown.behaviors
            ):
                attempt["behavior"]["resolution"] = "approximated"
                attempt["behavior"]["unmapped"] = [
                    clause.as_dict() for clause in behavior_residual.unmapped
                ]
            apply_capability_checks_fn(attempt, capability, soft_unsupported)
            repairs.append(
                {
                    "attempt": round_no,
                    "scope": "base",
                    "reason": brief,
                    "status": "retried",
                    "passed": attempt["passed"],
                    "patch": patch,
                    "mission_errors": attempt["mission"]["errors"][:5],
                }
            )

    return RepairPhaseResult(
        attempt=attempt,
        laydown=laydown,
        base_laydown=base_laydown,
        repairs=repairs,
        degradations=degradations,
        failure_source=failure_source,
        fallback_triggered=fallback_triggered,
        strict_behavior_failed=strict_behavior_failed,
        behavior_residual=behavior_residual,
        behavior_error=behavior_error,
        l3_fragment=l3_fragment,
        attempted_layer=attempted_layer,
    )


__all__ = ["RepairPhaseResult", "run_repair_phase"]
