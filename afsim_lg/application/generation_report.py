"""生成报告与检查辅助（S5-1 从 generation.py 拆出，纯内部结构重构）。

职责边界：
- 验收检查/能力边界披露/默认兜底/失败摘要等与“生成结果如何描述”相关的纯函数；
- 运行目录中 capabilities/laydown/decisions/manifest/model_calls 等落盘辅助。

不包含编排流程与单轮渲染/仿真执行；对上层符号的兼容导出由
`afsim_lg.application.generation` 负责。
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Callable

from afsim_lg.acceptance.checks import _check
from afsim_lg.acceptance.requirement_checks import _timed_overflows
from afsim_lg.application.manifest import publish_manifest
from afsim_lg.application.results import (
    GenerationResult,
    ReportContext,
    ReportOutcome,
    build_manifest,
)
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.extract_units import subset_count_conflicts
from afsim_lg.issues import issues_from_attempt
from afsim_lg.laydown.capability import CapabilityReport
from afsim_lg.laydown.disclosure import default_disclosures
from afsim_lg.laydown.normalize import _write_decisions
from afsim_lg.laydown.schema import Laydown

# 时长截断容差：请求 120 s 却只跑到 30 s，说明引擎提前退出或 end_time 没生效。
# 留 10% 余量吸收 AFSIM 自己的浮点收尾（实测 end_time 120 s 写成 120.001）。
TRUNCATION_TOLERANCE = 0.9

# 硬拦里属于“需求自相矛盾”的类别：报错文案与错误码要区分于能力缺口，
# 入口拿到的是“请确认以哪一项为准”，而不是“项目不支持该能力”。
_CONFLICT_CATEGORIES = frozenset({"emcon_conflict"})

MODEL_CALLS_FILE = "model_calls.json"

logger = logging.getLogger(__name__)


def _run_health_checks(
    laydown: Laydown,
    mission: dict,
    summary,
    *,
    truncation_tolerance: float | None = None,
) -> list[dict]:
    """三条运行健康度兜底：空转、时长截断、环境错误。"""
    checks: list[dict] = []
    if not mission.get("ok"):
        return checks

    if summary is not None:
        total = sum(summary.counts.values())
        checks.append(
            _check(
                "运行空转",
                total > 0,
                f"事件总数 {total}"
                if total
                else "evt 里没有任何事件，仿真没有产生可观测活动",
            )
        )

    sim_end = mission.get("sim_end_sec")
    requested = laydown.duration_sec
    if sim_end is not None and requested:
        tolerance = (
            TRUNCATION_TOLERANCE
            if truncation_tolerance is None
            else truncation_tolerance
        )
        ratio = sim_end / requested
        checks.append(
            _check(
                "运行时长",
                ratio >= tolerance,
                f"请求 {requested:g}s，实际 {sim_end:g}s（{ratio:.0%}）",
            )
        )

    environment = mission.get("environment_errors") or []
    if environment:
        checks.append(
            _check(
                "环境告警",
                True,
                "；".join(str(item)[:120] for item in environment[:4]),
            )
        )
    return checks


def _collect_default_fallbacks(laydown: Laydown, checks: list[dict]) -> list[str]:
    """汇总角色/型号默认兜底原因并去重保序。"""
    reasons: list[str] = []
    for reason in getattr(laydown, "default_fallbacks", []) or []:
        text = str(reason).strip()
        if text and text not in reasons:
            reasons.append(text)
    for item in checks:
        if item.get("fallback") and item.get("detail"):
            text = str(item["detail"]).strip()
            if text and text not in reasons:
                reasons.append(text)
    return reasons


def _fail_summary(
    status: str,
    checks: list[dict],
    fallbacks: list[str],
    fallback_error: str = "",
) -> tuple[int, str]:
    """生成三态 fail 标记与原因：0=正常通过，-1=使用默认角色兜底通过，1=真实失败/不支持。"""
    if status in {"failed", "unsupported"}:
        failed_details = [
            f"{item.get('name', '')}：{item.get('detail', '')}".strip("：")
            for item in checks
            if not item.get("ok") and item.get("severity", "error") != "warning"
        ]
        reason = fallback_error or "；".join(dict.fromkeys(failed_details)) or status
        return 1, reason
    if status in {"passed", "approximated", "degraded"} and fallbacks:
        return -1, "；".join(fallbacks)
    return 0, ""


def _capability_check(
    capability: CapabilityReport,
    items: tuple | None = None,
    name: str = "能力边界",
) -> dict | None:
    """能力边界检查：把命中的项拼成一条失败检查。"""
    chosen = capability.items if items is None else items
    if not chosen:
        return None
    return _check(name, False, capability.detail(chosen))


def _apply_capability_checks(
    attempt: dict,
    capability: CapabilityReport,
    soft_unsupported: tuple,
) -> None:
    """将能力近似与软拦检查项附加到本次 attempt。"""
    if capability.approximated:
        attempt["checks"].append(
            {
                "name": "能力边界",
                "ok": True,
                "severity": "warning",
                "detail": capability.detail(capability.approximated),
            }
        )
    if soft_unsupported:
        check = _capability_check(capability, soft_unsupported, "能力边界（软拦）")
        if check:
            attempt["checks"].append(check)
            attempt["passed"] = False


def _count_conflict_detail(conflict: dict) -> str:
    """数量矛盾的统一措辞：warning 与 degradation 必须一字不差。"""
    return (
        f"输入矛盾：{conflict['side_label']}总数 {conflict['total']}，"
        f"但「{conflict['quote']}」已超出总数；按总数生成，未自行修正数量"
    )


def _disclosure_checks(
    laydown: Laydown, spec: RequirementSpec, requirement: str
) -> list[dict]:
    """默认取值与数量矛盾的显式披露（F3）：只加 warning，不改变生成结果。

    默认位置/间距/航路/区域尺寸来自 `laydown.disclosure`；数量矛盾来自原文
    “其中 N 架”与同阵营同类总数比较。两类都必须出现在最终报告里
    （S1-VAG-01/VAG-04/CON-03），并且都不参与坐标或数量修正。
    """
    checks = [
        _check(item["name"], True, item["detail"], severity="warning", code=item["code"])
        for item in default_disclosures(laydown, spec)
    ]
    for conflict in subset_count_conflicts(spec, requirement):
        checks.append(
            _check(
                "数量矛盾",
                True,
                _count_conflict_detail(conflict),
                severity="warning",
                code="REQUIREMENT_COUNT_CONFLICT",
            )
        )
    return checks


def _infer_behavior_layer(attempt: dict) -> str:
    behavior = attempt.get("behavior") or {}
    if not isinstance(behavior, dict):
        return "none"
    explicit = str(behavior.get("layer") or "").strip()
    if explicit:
        return explicit
    bmode = str(behavior.get("mode") or "")
    if bmode == "controlled":
        return "L1_macro"
    if bmode == "atomic":
        return "L2_atomic"
    if bmode == "legacy":
        return "L3_free"
    return "none"


def _classify_failure_source(attempt: dict, behavior_active: bool) -> str:
    """将联合验收失败归因到 environment / base / behavior。"""
    mission = attempt.get("mission") or {}
    if mission.get("timed_out"):
        return "environment"
    if not mission.get("ok") and mission.get("environment_errors"):
        known = mission.get("errors") or []
        env = set(mission.get("environment_errors") or [])
        if known and all(item in env for item in known):
            return "environment"

    if not behavior_active:
        return "base"

    issues = issues_from_attempt(attempt)
    codes = {issue.code for issue in issues}
    base_codes = {
        "EQUIPMENT_MISMATCH",
        "ORGANIZATION_MISMATCH",
        "REQUIREMENT_COUNT",
        "REQUIREMENT_MISMATCH",
        "GEOMETRY_MISMATCH",
        "TIMING_MISMATCH",
        "ORBIT_MISMATCH",
    }
    behavior_codes = {
        "BEHAVIOR_COMPILER",
        "BEHAVIOR_CAUSALITY",
        "BEHAVIOR_FRAGMENT",
    }
    if codes & base_codes and not (codes & behavior_codes):
        return "base"
    if codes & behavior_codes:
        return "behavior"
    return "behavior"


def _spec_failure_report(
    context: ReportContext,
    error: str,
    *,
    publish_fn: Callable[[Path, dict], dict] | None = None,
) -> dict:
    """需求事实抽取失败时保留诊断，不继续部署。"""
    report = build_manifest(
        context,
        Laydown(scenario=context.requirement.strip()[:100]),
        {},
        ReportOutcome("failed", error, error_code="SPEC_EXTRACTION_FAILED"),
        check=_check("需求事实抽取", False, error),
        mission_error=f"需求事实抽取失败：{error}",
    )
    (context.run_dir / "requirement_spec.error.txt").write_text(error, encoding="utf-8")
    publisher = publish_manifest if publish_fn is None else publish_fn
    return publisher(context.run_dir, report)


def write_capabilities(
    run_dir: Path,
    capability: CapabilityReport,
    *,
    json_mod: Any = None,
) -> None:
    """写入 capabilities.json（统一缩进与 UTF-8 口径）。"""
    serializer = json if json_mod is None else json_mod
    (run_dir / "capabilities.json").write_text(
        serializer.dumps(capability.as_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def write_laydown_artifacts(run_dir: Path, laydown: Laydown) -> None:
    """写入 laydown.json 与 decisions 留痕。"""
    (run_dir / "laydown.json").write_text(
        laydown.model_dump_json(indent=1), encoding="utf-8"
    )
    _write_decisions(run_dir, laydown)


def finalize_generation(
    *,
    context: ReportContext,
    laydown: Laydown,
    capability: CapabilityReport,
    attempt: dict,
    repairs: list[dict],
    behavior_residual: Any,
    spec_summary_field: dict,
    resolved: Any,
    requirement_spec: RequirementSpec,
    parse_error: str,
    behavior_error: str,
    fallbacks: list[str],
    degradations: list[dict],
    soft_unsupported: tuple,
    failure_source: str,
    strict_behavior_failed: bool,
    fallback_triggered: bool,
) -> tuple[ReportContext, ReportOutcome, dict]:
    """汇总最终状态、降级记录、错误码与 manifest（保持既有判定与顺序）。"""
    if fallbacks and not any(item.get("fallback") for item in attempt["checks"]):
        attempt["checks"].append(
            {
                "name": "默认角色兜底",
                "ok": True,
                "severity": "warning",
                "fallback": True,
                "detail": "；".join(fallbacks),
            }
        )

    for item in capability.approximated:
        degradations.append(
            {
                "code": "CAPABILITY_APPROXIMATED",
                "stage": "capability",
                "detail": f"{item.text}（{item.reason}）",
                "source": "capability",
            }
        )
    for reason in fallbacks:
        degradations.append(
            {
                "code": "DEFAULT_FALLBACK",
                "stage": "normalize",
                "detail": reason,
                "source": "laydown",
            }
        )
    timing_overflows = _timed_overflows(requirement_spec, laydown)
    for item in timing_overflows:
        degradations.append(
            {
                "code": "TIMED_EVENT_BEYOND_DURATION",
                "stage": "timing_consistency",
                "detail": item["detail"],
                "source": item["source"],
            }
        )
    count_conflicts = subset_count_conflicts(requirement_spec, resolved.requirement)
    for item in count_conflicts:
        degradations.append(
            {
                "code": "REQUIREMENT_COUNT_CONFLICT",
                "stage": "requirement_consistency",
                "detail": _count_conflict_detail(item),
                "source": "requirement_spec",
            }
        )

    mission_ok = bool(attempt["mission"].get("ok"))
    passed = not parse_error and attempt["passed"]
    deliverable = bool(passed and not soft_unsupported and mission_ok)
    behavior_layer = (
        "degraded" if fallback_triggered else _infer_behavior_layer(attempt)
    )
    final_mode = (
        resolved.explicit_mode
        if resolved.explicit_mode is not None
        else ("tactic" if behavior_layer != "none" else "laydown")
    )
    if soft_unsupported:
        status = "unsupported"
    elif resolved.explicit_mode is not None:
        if deliverable and (degradations or capability.approximated):
            status = "degraded"
        elif deliverable:
            status = "passed"
        else:
            status = "failed"
    elif passed and (capability.approximated or timing_overflows):
        status = "approximated"
    else:
        status = "passed" if passed else "failed"
    # 输入自相矛盾（数量子集大于总数）已按总数生成，可交付但不算“干净通过”
    if status in {"passed", "approximated"} and count_conflicts:
        status = "degraded"
    fail_code, fail_reason = _fail_summary(
        status,
        attempt["checks"],
        fallbacks,
        parse_error or behavior_error,
    )
    error_code = None
    if not deliverable and failure_source == "environment":
        error_code = "ENVIRONMENT_ERROR"
    elif not deliverable and strict_behavior_failed:
        error_code = "BEHAVIOR_STRICT_FAILED"
    final_context = replace(context, mode=final_mode)
    outcome = ReportOutcome(
        status=status,
        fail_reason=fail_reason,
        error_code=error_code,
        fail=fail_code,
        deliverable=deliverable,
        parse_error=parse_error,
        behavior_layer=behavior_layer,
        degradations=degradations,
        default_fallbacks=fallbacks,
    )
    report = build_manifest(
        final_context,
        laydown,
        capability.as_dict(),
        outcome,
        attempt=attempt,
        repairs=repairs,
        behavior_residual=(
            behavior_residual.as_dict()
            if behavior_residual is not None
            else {"clauses": [], "unmapped": 0}
        ),
        spec_fields=spec_summary_field,
    )
    return final_context, outcome, report


def _write_model_calls(
    result: GenerationResult,
    *,
    filename: str | None = None,
    json_mod: Any = None,
) -> None:
    """把模型调用留痕写成运行目录旁路文件；不进 manifest，写失败不影响结果。"""
    try:
        run_dir = result.run_dir
        if not result.run_id or run_dir.name != result.run_id or not run_dir.is_dir():
            return
        payload = {
            "version": 1,
            "run_id": result.run_id,
            "calls": [asdict(rec) for rec in result.model_calls],
        }
        target_name = MODEL_CALLS_FILE if filename is None else filename
        serializer = json if json_mod is None else json_mod
        (run_dir / target_name).write_text(
            serializer.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - 旁路留痕异常不能影响生成结论或终态
        logger.warning("模型调用留痕写入失败（已忽略）：%s: %s", type(exc).__name__, exc)
        return


__all__ = [
    "MODEL_CALLS_FILE",
    "TRUNCATION_TOLERANCE",
    "_CONFLICT_CATEGORIES",
    "_apply_capability_checks",
    "_capability_check",
    "_classify_failure_source",
    "_collect_default_fallbacks",
    "_count_conflict_detail",
    "_disclosure_checks",
    "_fail_summary",
    "_infer_behavior_layer",
    "_run_health_checks",
    "_spec_failure_report",
    "_write_model_calls",
    "finalize_generation",
    "write_capabilities",
    "write_laydown_artifacts",
]
