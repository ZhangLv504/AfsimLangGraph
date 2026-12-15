"""CLI、Web 与兼容入口共用的想定生成应用服务。"""

from __future__ import annotations

import inspect
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable

import httpx

from afsim_lg.acceptance.checks import (
    _check,
    _formation_holding_check,
    evaluate,
    evaluate_behaviors,
)
from afsim_lg.acceptance.function_checks import (
    _chain_checks,
    _effect_checks,
    _function_checks,
    _seeker_checks,
)
from afsim_lg.acceptance.geometry_checks import _geometry_checks, _physical_checks
from afsim_lg.acceptance.iads_checks import evaluate_iads_chain
from afsim_lg.acceptance.requirement_checks import (
    _equipment_checks,
    _requirement_checks,
    _speed_event_checks,
    _timed_overflows,
)
from afsim_lg.acceptance.sequence_checks import _behavior_checks, _sequence_checks
from afsim_lg.adapters.models import get_gateway
from afsim_lg.afsim.evt import find_evt, parse_air_states, parse_evt, parse_orbit_states
from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.afsim_ir import validate_ir
from afsim_lg.application.artifacts import publish_files
from afsim_lg.application.formats import is_blueprint_format, run_prefix_for
from afsim_lg.application.manifest import ManifestPublishError, publish_manifest
from afsim_lg.application.requests import (
    GenerationRequest,
    ResolvedRequest,
    resolve_request,
)
from afsim_lg.application.results import (
    GenerationResult,
    ReportContext,
    ReportOutcome,
    build_manifest,
)
from afsim_lg.application.runs import new_run_id, prepare_run
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract
from afsim_lg.domain.requirement import (
    RequirementSpec,
    extract_requirement_spec,
    write_requirement_spec,
)
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.requirement.extract_units import subset_count_conflicts
from afsim_lg.issues import annotate_checks, issues_from_attempt, retry_policy
from afsim_lg.laydown.behavior import check_fragment
from afsim_lg.laydown.behavior import describe as describe_behavior
from afsim_lg.laydown.behavior import generate_behavior
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.behavior_compiler import (
    apply_behavior_payload,
    compile_behaviors,
    has_controlled_behavior,
    parse_atomic_behaviors,
)
from afsim_lg.laydown.capability import CapabilityReport, ClauseSpan, ResidualAudit, scan
from afsim_lg.laydown.disclosure import default_disclosures
from afsim_lg.laydown.fallback_synth import degradations_from_laydown
from afsim_lg.laydown.normalize import _normalize, _write_decisions
from afsim_lg.laydown.parse import _prepare_behaviors, _semantic_problem, parse_laydown
from afsim_lg.laydown.render import render, resolve_routes
from afsim_lg.laydown.repair import (
    BEHAVIOR_REPAIR_BUDGET,
    REPAIR_BUDGET,
    _event_timeline,
    _failure_brief,
    _repair_laydown,
    repair_behavior,
)
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.terrain import (
    needs_low_alt_terrain,
    plan_terrain_spec,
    write_terrain_files,
)
from afsim_lg.ports.events import (
    DEFAULT_STAGE_MESSAGES,
    STAGE_EVALUATING,
    STAGE_NORMALIZING,
    STAGE_PARSING,
    STAGE_RENDERING,
    STAGE_SIMULATING,
    EventSink,
    NullEventSink,
    TaskEventEmitter,
)
from afsim_lg.ports.model import (
    InstrumentedGateway,
    ModelCallRecorder,
    ModelError,
    ModelGateway,
)

# 时长截断容差：请求 120 s 却只跑到 30 s，说明引擎提前退出或 end_time 没生效。
# 留 10% 余量吸收 AFSIM 自己的浮点收尾（实测 end_time 120 s 写成 120.001）。
TRUNCATION_TOLERANCE = 0.9

# 硬拦里属于“需求自相矛盾”的类别：报错文案与错误码要区分于能力缺口，
# 入口拿到的是“请确认以哪一项为准”，而不是“项目不支持该能力”。
_CONFLICT_CATEGORIES = frozenset({"emcon_conflict"})

logger = logging.getLogger(__name__)


def _clean_identifier(value: str | None) -> str | None:
    """将 None、空串或纯空白统一归为 None。"""
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _new_ephemeral_task_id() -> str:
    """为缺少明确标识的独立请求生成唯一临时任务 ID。"""
    return f"req-{uuid.uuid4().hex}"


@dataclass(frozen=True)
class GenerationDeps:
    """可注入的生成流水线依赖；None 表示调用时使用默认模块实现。"""

    get_settings: Callable[[], Any] | None = None
    new_run_id: Callable[[str], str] | None = None
    get_gateway: Callable[..., Any] | None = None
    gateway: ModelGateway | None = None
    behavior_gateway: ModelGateway | None = None
    model_budget_sec: float | None = None
    chat: Callable[..., str] | None = None
    scan: Callable[[RequirementSpec], CapabilityReport] | None = None
    extract_requirement_spec: Callable[[str], tuple[RequirementSpec, str]] | None = None
    write_requirement_spec: Callable[[RequirementSpec, Path], Any] | None = None
    normalize: Callable[[Laydown, RequirementSpec | None], Any] | None = None
    parse_laydown: Callable[..., tuple[Laydown, str]] | None = None
    prepare_behaviors: Callable[..., tuple[Any, Any, str]] | None = None
    parse_atomic_behaviors: Callable[..., tuple[Any, str]] | None = None
    generate_behavior: Callable[..., tuple[str, str]] | None = None
    repair_behavior: Callable[..., tuple[str, str]] | None = None
    repair_laydown: Callable[..., tuple[Laydown | None, str, list[dict]]] | None = None
    render: Callable[[Laydown], Any] | None = None
    run_mission: Callable[..., Any] | None = None
    find_evt: Callable[[Path], Path | None] | None = None
    parse_evt: Callable[[Path], Any] | None = None
    evaluate: Callable[..., tuple[list[dict], dict]] | None = None
    parse_orbit_states: Callable[[str], Any] | None = None
    parse_air_states: Callable[[str], Any] | None = None
    validate_ir: Callable[[Any], list[str]] | None = None
    check_platform_types: Callable[[Any], list[str]] | None = None
    check_component_types: Callable[[Any], list[str]] | None = None
    check_builtin_types: Callable[[Any], list[str]] | None = None
    check_instance_components: Callable[[Any], list[str]] | None = None
    attempt_fn: Callable[..., dict] | None = None
    event_sink: EventSink | None = None


def _dep(deps: GenerationDeps | None, name: str, default: Any) -> Any:
    if deps is None:
        return default
    value = getattr(deps, name)
    return default if value is None else value


def _call_gateway_factory(
    factory: Callable[..., ModelGateway],
    *,
    for_behavior: bool,
    settings: Any,
) -> ModelGateway:
    """兼容旧零参/关键字替身与新配置感知工厂函数。"""
    try:
        params = inspect.signature(factory).parameters
    except (ValueError, TypeError):
        return factory()
    has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if has_kw or "for_behavior" in params:
        kwargs["for_behavior"] = for_behavior
    if has_kw or "settings" in params:
        kwargs["settings"] = settings
    return factory(**kwargs)


def _run_health_checks(laydown: Laydown, mission: dict, summary) -> list[dict]:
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
        ratio = sim_end / requested
        checks.append(
            _check(
                "运行时长",
                ratio >= TRUNCATION_TOLERANCE,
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


def _files_text(files: dict[str, str]) -> str:
    """把工程全部文件按写入顺序拼起来，供契约检查读取声明。"""
    return "\n".join(files.values())


def _static_precheck_base(
    laydown: Laydown,
    render_fn=None,
    *,
    deps: GenerationDeps | None = None,
) -> list[str]:
    """底座毫秒级静态预检（IR + 内置类型 + 构件），不运行 mission.exe。"""
    render_impl = render_fn or _dep(deps, "render", render)
    files = render_impl(laydown)
    validate_ir_fn = _dep(deps, "validate_ir", validate_ir)
    ir_errors = validate_ir_fn(files.ir) if hasattr(files, "ir") else []
    return (
        ir_errors
        + _dep(deps, "check_platform_types", check_platform_types)(files)
        + _dep(deps, "check_component_types", check_component_types)(files)
        + _dep(deps, "check_builtin_types", check_builtin_types)(files)
        + _dep(deps, "check_instance_components", check_instance_components)(files)
    )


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


def _prepare_stage_b(
    requirement: str,
    laydown: Laydown,
    requirement_spec: RequirementSpec,
    *,
    with_behavior: bool,
    omit_behavior: bool,
    base_static_errors: list[str] | None = None,
    deps: GenerationDeps | None = None,
    gateway_for: Callable[[str, bool], ModelGateway] | None = None,
) -> tuple[ResidualAudit | None, str, str, str]:
    """Stage B 三级行为漏斗：L1 受控宏 → L2 9×16 原子积木 → L3 RAG 自由脚本。"""
    if omit_behavior or base_static_errors:
        return None, "", "", "none"

    legacy_residual = [
        fact for fact in requirement_spec.residual if fact.kind == "behavior"
    ]
    residual_audit = (
        ResidualAudit(
            tuple(
                ClauseSpan(
                    text=fact.text,
                    span=(fact.ref.start, fact.ref.end),
                    kind=fact.kind,
                    consumed=False,
                    source="requirement_spec",
                )
                for fact in legacy_residual
            )
        )
        if legacy_residual
        else None
    )

    if laydown.behaviors:
        is_l1 = any(rule.macro_key is not None for rule in laydown.behaviors)
        return None, "", "", ("L1_macro" if is_l1 else "L2_atomic")

    custom_generate_behavior = deps.generate_behavior if deps is not None else None
    custom_parse_atomic = deps.parse_atomic_behaviors if deps is not None else None
    custom_prepare_behaviors = deps.prepare_behaviors if deps is not None else None

    def _call_generate_behavior(req: str, cur: Laydown) -> tuple[str, str]:
        if custom_generate_behavior is not None:
            return custom_generate_behavior(req, cur)
        if gateway_for is not None:
            return generate_behavior(
                req, cur, gateway=gateway_for("generate_behavior", True)
            )
        return generate_behavior(req, cur)

    if requirement_spec.controlled_tactics or has_controlled_behavior(requirement):
        if custom_prepare_behaviors is not None:
            _payload, behavior_residual, behavior_error = custom_prepare_behaviors(
                requirement, laydown
            )
        elif gateway_for is not None:
            _payload, behavior_residual, behavior_error = _prepare_behaviors(
                requirement, laydown, gateway=gateway_for("prepare_behaviors", False)
            )
        else:
            _payload, behavior_residual, behavior_error = _prepare_behaviors(
                requirement, laydown
            )
        if laydown.behaviors or any(p.altitude_profile for p in laydown.platforms):
            compiled = compile_behaviors(laydown)
            if not compiled.errors and not behavior_error:
                is_l1 = (
                    not laydown.behaviors
                    or any(rule.macro_key is not None for rule in laydown.behaviors)
                )
                return behavior_residual, "", "", ("L1_macro" if is_l1 else "L2_atomic")
            l1_err = "；".join(compiled.errors) or behavior_error
            if with_behavior:
                frag, l3_err = _call_generate_behavior(requirement, laydown)
                if frag:
                    laydown.behaviors = []
                    laydown.unmapped_behaviors = []
                    return behavior_residual, "", frag, "L3_free"
                return behavior_residual, l1_err or l3_err, "", "L1_macro"
            return behavior_residual, l1_err, "", "L1_macro"
        if not with_behavior:
            return behavior_residual, behavior_error, "", "L1_macro"

    if with_behavior and legacy_residual:
        if custom_parse_atomic is not None:
            atomic_payload, atomic_err = custom_parse_atomic(requirement, laydown)
        elif gateway_for is not None:
            atomic_payload, atomic_err = parse_atomic_behaviors(
                requirement, laydown, gateway=gateway_for("parse_atomic_behaviors", False)
            )
        else:
            atomic_payload, atomic_err = parse_atomic_behaviors(requirement, laydown)
        if atomic_payload is not None and atomic_payload.behaviors:
            try:
                apply_behavior_payload(laydown, atomic_payload, requirement)
            except ValueError as exc:
                atomic_err = str(exc)
            else:
                compiled = compile_behaviors(laydown)
                if not compiled.errors:
                    return residual_audit, "", "", "L2_atomic"
                atomic_err = "；".join(compiled.errors)
                laydown.behaviors = []

        frag, l3_err = _call_generate_behavior(requirement, laydown)
        if frag:
            return residual_audit, "", frag, "L3_free"
        return residual_audit, (l3_err or atomic_err or "未生成行为片段"), "", "L3_free"

    return None, "", "", "none"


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


def _clear_behavior_artifacts(run_dir: Path) -> None:
    """懒回退重装纯态势前清理行为片段与旧轮运行证据，防止串扰。"""
    beh = run_dir / "behavior.txt"
    if beh.is_file():
        beh.unlink()
    out_dir = run_dir / "output"
    if out_dir.is_dir():
        for evt_file in out_dir.glob("*.evt"):
            try:
                evt_file.unlink()
            except OSError:
                pass
    log_file = run_dir / "mission.log"
    if log_file.is_file():
        try:
            log_file.unlink()
        except OSError:
            pass


def _contract_of(laydown: Laydown) -> ScenarioContract:
    """从部署态事实源派生验收契约。"""
    return ScenarioContract.from_laydown(laydown)


def _spec_failure_report(context: ReportContext, error: str) -> dict:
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
    return publish_manifest(context.run_dir, report)


def run_attempt(
    laydown: Laydown,
    requirement: str,
    run_dir,
    with_behavior: bool,
    render_fn=None,
    check_patch=None,
    behavior_error: str = "",
    requirement_spec: RequirementSpec | None = None,
    spec_error: str = "",
    *,
    omit_behavior: bool = False,
    override_fragment: str | None = None,
    behavior_layer_hint: str = "",
    deps: GenerationDeps | None = None,
    gateway_for: Callable[[str, bool], ModelGateway] | None = None,
    event_emitter: TaskEventEmitter | None = None,
    attempt_no: int = 1,
) -> dict:
    """跑一次“渲染 → 静态检查 → mission → 验收”，产物写进 `run_dir`。"""
    def _stage_msg(stage: str) -> str:
        base_msg = DEFAULT_STAGE_MESSAGES[stage]
        return base_msg if attempt_no <= 1 else f"第 {attempt_no} 次尝试：{base_msg}"

    if event_emitter is not None:
        event_emitter.stage_started(
            STAGE_RENDERING, _stage_msg(STAGE_RENDERING), attempt=attempt_no
        )
    compiled = (
        compile_behaviors(laydown)
        if override_fragment is None
        and (laydown.behaviors or any(p.altitude_profile for p in laydown.platforms))
        else None
    )
    compiler_errors = ([behavior_error] if behavior_error else []) + (
        compiled.errors if compiled is not None else []
    )
    render_impl = render_fn or _dep(deps, "render", render)
    files = render_impl(laydown)
    routes = resolve_routes(laydown)
    fragment = ""
    behavior: dict = {}
    if omit_behavior:
        controlled_channel = False
        legacy_channel = False
    elif requirement_spec is None:
        controlled_channel = has_controlled_behavior(requirement)
        legacy_channel = with_behavior and not controlled_channel
    else:
        controlled_channel = bool(requirement_spec.controlled_tactics)
        legacy_channel = with_behavior and not controlled_channel and any(
            fact.kind == "behavior" for fact in requirement_spec.residual
        )
    custom_generate_behavior = deps.generate_behavior if deps is not None else None
    if override_fragment is not None:
        fragment = override_fragment
        layer_tag = behavior_layer_hint or "L3_free"
        mode_tag = (
            "controlled"
            if layer_tag == "L1_macro"
            else ("atomic" if layer_tag == "L2_atomic" else "legacy")
        )
        behavior = {
            "mode": mode_tag,
            "layer": layer_tag,
            "resolution": "approximated" if layer_tag == "L3_free" else "exact",
            **describe_behavior(laydown, fragment),
        }
    elif compiled is not None and not compiled.errors and not compiler_errors:
        fragment = compiled.fragment
        is_atomic = bool(laydown.behaviors) and all(
            rule.macro_key is None for rule in laydown.behaviors
        )
        mode_tag = "atomic" if is_atomic else "controlled"
        layer_tag = "L2_atomic" if is_atomic else "L1_macro"
        behavior = {
            "mode": mode_tag,
            "layer": layer_tag,
            "edited_platforms": list(compiled.edited_platforms),
            "rules": [rule.model_dump() for rule in laydown.behaviors],
            "altitude_profiles": [
                {"platform": platform.name, "profile": platform.altitude_profile}
                for platform in laydown.platforms
                if platform.altitude_profile is not None
            ],
            "macro_expansions": list(compiled.macro_expansions),
            "unmapped": [item.model_dump() for item in laydown.unmapped_behaviors],
        }
    elif controlled_channel:
        behavior = {
            "mode": "controlled",
            "layer": "L1_macro",
            "error": "；".join(compiler_errors) or "未生成行为",
        }
    elif legacy_channel:
        if not behavior_error:
            if custom_generate_behavior is not None:
                fragment, behavior_error = custom_generate_behavior(requirement, laydown)
            elif gateway_for is not None:
                fragment, behavior_error = generate_behavior(
                    requirement, laydown, gateway=gateway_for("generate_behavior", True)
                )
            else:
                fragment, behavior_error = generate_behavior(requirement, laydown)
        if fragment:
            behavior = {
                "mode": "legacy",
                "layer": "L3_free",
                "resolution": "approximated",
                **describe_behavior(laydown, fragment),
            }
        else:
            behavior = {
                "mode": "legacy",
                "layer": behavior_layer_hint or "L3_free",
                "resolution": "approximated",
                "error": behavior_error,
            }
    if fragment:
        files["behavior.txt"] = fragment
        files["main.txt"] = merge_behavior(files["main.txt"], fragment)
        if compiled is not None or override_fragment is not None:
            problem = check_fragment(fragment, laydown)
            if problem:
                compiler_errors.append(problem)
    # 先整体校验路径安全，再落盘：非法产物名不会留下半份工程
    publish_files(files, run_dir)

    if needs_low_alt_terrain(laydown):
        write_terrain_files(plan_terrain_spec(laydown, routes), run_dir)

    validate_ir_fn = _dep(deps, "validate_ir", validate_ir)
    ir_errors = validate_ir_fn(files.ir) if hasattr(files, "ir") else []
    static_errors = (
        ir_errors
        + _dep(deps, "check_platform_types", check_platform_types)(files)
        + _dep(deps, "check_component_types", check_component_types)(files)
        + _dep(deps, "check_builtin_types", check_builtin_types)(files)
        + _dep(deps, "check_instance_components", check_instance_components)(files)
    )
    mission: dict = {"ok": False, "errors": static_errors + compiler_errors}
    mission_output = ""
    if not static_errors and not compiler_errors:
        if event_emitter is not None:
            event_emitter.stage_started(
                STAGE_SIMULATING, _stage_msg(STAGE_SIMULATING), attempt=attempt_no
            )
        result = _dep(deps, "run_mission", run_mission)(run_dir, timeout_sec=300)
        mission_output = result.output
        mission = {
            "ok": result.ok,
            "exit_code": result.exit_code,
            "elapsed_sec": round(result.elapsed_sec, 3),
            "errors": result.errors,
            "environment_errors": result.environment_errors,
            "link_warnings": extract_link_warnings(result.output),
            "timed_out": result.timed_out,
            "sim_end_sec": result.sim_end_sec,
        }
        (run_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")

    if event_emitter is not None:
        event_emitter.stage_started(
            STAGE_EVALUATING, _stage_msg(STAGE_EVALUATING), attempt=attempt_no
        )
    evt_path = _dep(deps, "find_evt", find_evt)(run_dir)
    # 事件文件的体积与解析耗时是长尾耗时的两个直接来源（LNG-04 单文件曾达
    # 217 MB / 解析 4 s），留痕后才能判断下一轮该优化引擎还是优化提示词。
    events_bytes = 0
    events_parse_sec = 0.0
    summary = None
    if evt_path:
        events_bytes = evt_path.stat().st_size if evt_path.is_file() else 0
        started = time.perf_counter()
        summary = _dep(deps, "parse_evt", parse_evt)(evt_path)
        events_parse_sec = round(time.perf_counter() - started, 3)
    contract = _contract_of(laydown)
    checks, evidence = _dep(deps, "evaluate", evaluate)(
        contract, _files_text(files), summary
    )
    evidence["events_bytes"] = events_bytes
    evidence["events_parse_sec"] = events_parse_sec
    evidence["orbit_samples"] = _dep(deps, "parse_orbit_states", parse_orbit_states)(
        mission_output
    )
    evidence["air_samples"] = _dep(deps, "parse_air_states", parse_air_states)(
        mission_output
    )
    if not compiler_errors and (compiled is not None or laydown.behaviors):
        checks += evaluate_behaviors(
            laydown,
            summary,
            _files_text(files),
            evidence.get("air_samples"),
            mission_output,
        )
    checks += evaluate_iads_chain(laydown, summary)
    holding_check = _formation_holding_check(laydown, evidence.get("air_samples"))
    if holding_check is not None:
        checks.append(holding_check)
    checks += _function_checks(laydown, evidence, routes, requirement)
    checks += _seeker_checks(laydown, summary)
    checks += _chain_checks(laydown, evidence, routes, requirement)
    checks += _physical_checks(laydown, routes)
    checks += _effect_checks(requirement, laydown, evidence)
    if requirement_spec is None:
        raise ValueError("Spec 验收必须由 deploy 传入唯一 RequirementSpec")
    checks += _requirement_checks(requirement_spec, laydown)
    checks += _disclosure_checks(laydown, requirement_spec, requirement)
    checks += _equipment_checks(requirement_spec, laydown)
    checks += _geometry_checks(requirement_spec, laydown, routes)
    if compiled is None and not laydown.behaviors and not omit_behavior:
        checks += _sequence_checks(requirement_spec, summary, laydown)
    checks += _speed_event_checks(requirement_spec, laydown)
    link_warnings = mission.get("link_warnings") or []
    checks.append(
        _check(
            "构件链接",
            not link_warnings,
            "；".join(link_warnings) if link_warnings else "构件引用都有目标",
        )
    )
    checks += _run_health_checks(laydown, mission, summary)
    if laydown.auto_notes:
        checks.append(_check("结构归一化", True, "；".join(laydown.auto_notes)))
    if compiler_errors:
        checks.append(_check("行为编译", False, "；".join(compiler_errors)))
    if laydown.unmapped_behaviors:
        checks.append(
            _check(
                "行为残差",
                False,
                "；".join(
                    f"{item.source_quote}（{item.reason}）"
                    for item in laydown.unmapped_behaviors
                ),
            )
        )
    if fragment:
        checks.append(
            _check(
                "行为片段",
                True,
                "编辑平台：" + "、".join(behavior.get("edited_platforms", [])),
            )
        )
        if compiled is None and not laydown.behaviors:
            checks += _behavior_checks(
                fragment, files["main.txt"], evidence, requirement_spec
            )
    elif legacy_channel:
        checks.append(
            _check("行为片段", False, behavior.get("error", "未生成行为片段"))
        )

    if spec_error:
        checks.append(_check("需求事实抽取", False, spec_error))
    if check_patch is not None:
        checks = check_patch(checks)
    checks = annotate_checks(checks)
    issues = issues_from_attempt({"checks": checks, "mission": mission})

    return {
        "files": files,
        "behavior": behavior,
        "mission": mission,
        "checks": checks,
        "issues": [issue.as_dict() for issue in issues],
        "evidence": evidence,
        "timeline": _event_timeline(summary),
        "contract": contract,
        "passed": mission["ok"] and all(check["ok"] for check in checks),
    }


def _blueprint_adapters(
    resolved: ResolvedRequest,
    project_root: Path,
) -> tuple[Any, Any, str]:
    from afsim_lg.blueprint.compose import BlueprintRenderer, _patch_checks
    from afsim_lg.blueprint.customer import load as load_customer
    from afsim_lg.blueprint.customer import preflight as preflight_customer

    root_path = resolved.root if resolved.root is not None else project_root
    if resolved.customer_text:
        candidate = Path(resolved.customer_text)
        if not candidate.is_absolute():
            candidate = root_path / candidate
        overrides = load_customer(candidate)
    else:
        overrides = {}
    problems = preflight_customer(overrides, root_path)
    if problems:
        raise ValueError("；".join(problems))
    render_fn = BlueprintRenderer(overrides, resolved.meta, root_path)
    check_patch = (
        resolved.check_patch
        if resolved.check_patch is not None
        else (lambda checks: _patch_checks(checks, overrides))
    )
    chain = "blueprint" if resolved.chain == "laydown" else resolved.chain
    return render_fn, check_patch, chain


MODEL_CALLS_FILE = "model_calls.json"


def _write_model_calls(result: GenerationResult) -> None:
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
        (run_dir / MODEL_CALLS_FILE).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - 旁路留痕异常不能影响生成结论或终态
        logger.warning("模型调用留痕写入失败（已忽略）：%s: %s", type(exc).__name__, exc)
        return


class GenerationService:
    """编排需求抽取、结构解析、渲染、仿真验收、修复与报告发布。"""

    def __init__(
        self,
        deps: GenerationDeps | None = None,
        *,
        event_sink: EventSink | None = None,
    ) -> None:
        self.deps = deps
        self.event_sink = event_sink

    def generate(
        self,
        request: GenerationRequest,
        *,
        event_sink: EventSink | None = None,
    ) -> GenerationResult:
        return self._generate(request, event_sink=event_sink)

    def _generate(
        self,
        request: GenerationRequest,
        *,
        event_sink: EventSink | None = None,
    ) -> GenerationResult:
        deps = self.deps
        sink: EventSink = (
            event_sink
            if event_sink is not None
            else (
                self.event_sink
                if self.event_sink is not None
                else (
                    deps.event_sink
                    if deps is not None and deps.event_sink is not None
                    else NullEventSink()
                )
            )
        )
        explicit_task_id = _clean_identifier(request.task_id)
        explicit_run_id = _clean_identifier(request.run_id)
        emitter = TaskEventEmitter(
            sink,
            task_id=explicit_task_id or explicit_run_id or _new_ephemeral_task_id(),
            run_id=explicit_run_id or "",
        )
        try:
            result = self._run_generation(request, deps, emitter)
        except Exception as exc:
            if isinstance(exc, ManifestPublishError):
                emitter.fail("报告发布失败，交付结果未确认，请检查运行目录")
            else:
                emitter.fail(f"执行中断（{type(exc).__name__}）")
            raise
        try:
            _write_model_calls(result)
        except Exception as exc:  # noqa: BLE001 - 旁路留痕失败不得破坏结果或引发终态矛盾
            logger.warning("模型调用留痕写入失败（已忽略）：%s: %s", type(exc).__name__, exc)
        emitter.complete("任务完成")
        return result

    def _run_generation(
        self,
        request: GenerationRequest,
        deps: GenerationDeps | None,
        emitter: TaskEventEmitter,
    ) -> GenerationResult:
        settings = _dep(deps, "get_settings", get_settings)()
        resolved = resolve_request(
            request, requirement_spec_mode=settings.requirement_spec_mode
        )
        render_fn = resolved.render_fn
        check_patch = resolved.check_patch
        chain = resolved.chain
        if is_blueprint_format(resolved.output_format) and render_fn is None:
            render_fn, check_patch, chain = _blueprint_adapters(
                resolved, settings.project_root
            )

        runs_root = resolved.runs_dir if resolved.runs_dir is not None else settings.runs_dir
        prefix = run_prefix_for(resolved.output_format, chain)
        run_ctx = prepare_run(
            runs_root,
            run_id=resolved.run_id,
            prefix=prefix,
            id_factory=deps.new_run_id if deps is not None else None,
        )
        run_id = run_ctx.run_id
        run_dir = run_ctx.run_dir
        emitter.bind(task_id=resolved.task_id or run_id, run_id=run_id)
        emitter.stage_started(STAGE_PARSING, DEFAULT_STAGE_MESSAGES[STAGE_PARSING])
        context = ReportContext(
            run_id=run_id,
            run_dir=run_dir,
            requirement=resolved.requirement,
            chain=chain,
            mode=resolved.effective_mode,
            output_format=resolved.output_format,
            fallback_to_laydown=resolved.fallback_to_laydown,
            meta=resolved.meta,
        )
        spec_summary_field: dict = {}
        budget_sec = (
            deps.model_budget_sec
            if deps is not None and deps.model_budget_sec is not None
            else getattr(settings, "model_budget_sec", None)
        )
        recorder = ModelCallRecorder(run_id=run_id, budget_sec=budget_sec)
        base_gateways: dict[bool, ModelGateway] = {}

        def _stage_gateway(stage: str, *, for_behavior: bool = False) -> ModelGateway:
            if for_behavior not in base_gateways:
                if for_behavior and deps is not None and deps.behavior_gateway is not None:
                    raw = deps.behavior_gateway
                elif deps is not None and deps.gateway is not None:
                    raw = deps.gateway
                else:
                    factory = _dep(deps, "get_gateway", get_gateway)
                    raw = _call_gateway_factory(
                        factory, for_behavior=for_behavior, settings=settings
                    )
                base_gateways[for_behavior] = raw
            purpose = "behavior" if for_behavior else "default"
            return InstrumentedGateway(
                base_gateways[for_behavior],
                recorder,
                stage=stage,
                purpose=purpose,
            )

        def _gateway_for(stage: str, for_behavior: bool = False) -> ModelGateway:
            return _stage_gateway(stage, for_behavior=for_behavior)

        if resolved.explicit_mode is not None and not resolved.requirement.strip():
            empty_laydown = Laydown(scenario="")
            empty_cap = CapabilityReport()
            (run_dir / "capabilities.json").write_text(
                json.dumps(empty_cap.as_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (run_dir / "laydown.json").write_text(
                empty_laydown.model_dump_json(indent=1), encoding="utf-8"
            )
            _write_decisions(run_dir, empty_laydown)
            outcome = ReportOutcome(
                "failed",
                "输入想定文本为空，无法提取部署实体",
                error_code="EMPTY_INPUT",
            )
            report = build_manifest(
                context,
                empty_laydown,
                empty_cap.as_dict(),
                outcome,
                check=_check("输入校验", False, "输入想定文本为空"),
                mission_error="输入想定文本为空",
            )
            published = publish_manifest(run_dir, report)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=outcome,
                model_calls=recorder.snapshot(),
            )

        scan_fn = _dep(deps, "scan", scan)
        capability_spec = RequirementSpec(
            raw=resolved.requirement,
            capability_flags=extract_capability_flags(resolved.requirement),
        )
        capability = scan_fn(capability_spec)

        (run_dir / "capabilities.json").write_text(
            json.dumps(capability.as_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        hard_unsupported = capability.hard

        if hard_unsupported:
            detail = capability.detail(hard_unsupported)
            # 需求自相矛盾（如同时要求静默与连续搜索）不是能力缺口：报告必须
            # 直接要求确认，不能与“能力边界不支持”混为一谈（S1-CON-02）。
            conflict_only = all(
                item.category in _CONFLICT_CATEGORIES for item in hard_unsupported
            )
            laydown = Laydown(scenario=resolved.requirement.strip()[:100])
            (run_dir / "laydown.json").write_text(
                laydown.model_dump_json(indent=1), encoding="utf-8"
            )
            _write_decisions(run_dir, laydown)
            outcome = ReportOutcome(
                "unsupported" if resolved.explicit_mode is not None else "failed",
                f"{'需求矛盾' if conflict_only else '能力边界不支持'}：{detail}",
                error_code=(
                    "REQUIREMENT_CONFLICT"
                    if conflict_only
                    else "CAPABILITY_HARD_UNSUPPORTED"
                ),
            )
            report = build_manifest(
                context,
                laydown,
                capability.as_dict(),
                outcome,
                check=_check(
                    "需求矛盾" if conflict_only else "能力边界", False, detail
                ),
            )
            published = publish_manifest(run_dir, report)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=outcome,
                model_calls=recorder.snapshot(),
            )

        extract_fn = _dep(deps, "extract_requirement_spec", extract_requirement_spec)
        try:
            requirement_spec, spec_error = extract_fn(resolved.requirement)
        except Exception as exc:  # noqa: BLE001 - 抽取异常转成显式失败报告
            err = f"{type(exc).__name__}: {exc}"
            published = _spec_failure_report(context, err)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=ReportOutcome(
                    "failed", err, error_code="SPEC_EXTRACTION_FAILED"
                ),
                model_calls=recorder.snapshot(),
            )
        if spec_error:
            published = _spec_failure_report(context, spec_error)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=ReportOutcome(
                    "failed", spec_error, error_code="SPEC_EXTRACTION_FAILED"
                ),
                model_calls=recorder.snapshot(),
            )

        capability = scan_fn(requirement_spec)
        legacy_residual = [
            fact for fact in requirement_spec.residual if fact.kind == "behavior"
        ]
        legacy_fallback = (
            resolved.with_behavior
            and not requirement_spec.controlled_tactics
            and bool(legacy_residual)
        )
        (run_dir / "capabilities.json").write_text(
            json.dumps(capability.as_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        soft_unsupported = capability.soft
        if settings.requirement_spec_mode == "shadow":
            try:
                spec_summary_field = {"requirement_spec_summary": requirement_spec.summary()}
                _dep(deps, "write_requirement_spec", write_requirement_spec)(
                    requirement_spec, run_dir / "requirement_spec.json"
                )
            except Exception as exc:  # noqa: BLE001 - 影子写盘失败不能阻断主线
                try:
                    (run_dir / "requirement_spec.error.txt").write_text(
                        f"{type(exc).__name__}: {exc}", encoding="utf-8"
                    )
                except OSError:
                    pass

        normalize_fn = _dep(deps, "normalize", _normalize)
        custom_parse = deps.parse_laydown if deps is not None else None
        if custom_parse is not None:
            laydown, parse_error = custom_parse(resolved.requirement, spec=requirement_spec)
        else:
            laydown, parse_error = parse_laydown(
                resolved.requirement,
                gateway=_stage_gateway("parse_laydown"),
                spec=requirement_spec,
                normalize_fn=normalize_fn,
            )

        if (
            resolved.explicit_mode in {"laydown", "tactic"}
            and parse_error
            and not laydown.platforms
            and not soft_unsupported
        ):
            from afsim_lg.domain.rules.geometry import _complete_declared_units_spec
            from afsim_lg.domain.rules.quantities import _apply_declared_counts_spec
            from afsim_lg.laydown.fallback_synth import synthesize_laydown

            synth, _ = synthesize_laydown(resolved.requirement, requirement_spec)
            if synth is not None:
                _complete_declared_units_spec(synth, requirement_spec)
                _apply_declared_counts_spec(synth, requirement_spec)
                if not _semantic_problem(synth, resolved.requirement, spec=requirement_spec):
                    normalize_fn(synth, requirement_spec)
                    laydown, parse_error = synth, ""

        (run_dir / "laydown.json").write_text(
            laydown.model_dump_json(indent=1), encoding="utf-8"
        )
        _write_decisions(run_dir, laydown)
        if parse_error:
            (run_dir / "laydown_error.txt").write_text(parse_error, encoding="utf-8")

        if parse_error and not laydown.platforms and not soft_unsupported:
            outcome = ReportOutcome(
                "failed",
                parse_error,
                error_code="PARSE_FAILED",
                parse_error=parse_error,
            )
            report = build_manifest(
                context,
                laydown,
                capability.as_dict(),
                outcome,
                spec_fields=spec_summary_field,
            )
            published = publish_manifest(run_dir, report)
            return GenerationResult.from_report(
                published,
                context=context,
                outcome=outcome,
                model_calls=recorder.snapshot(),
            )

        emitter.stage_started(
            STAGE_NORMALIZING, DEFAULT_STAGE_MESSAGES[STAGE_NORMALIZING]
        )
        degradations: list[dict] = degradations_from_laydown(laydown)
        base_laydown = laydown.model_copy(deep=True)
        if resolved.omit_behavior:
            for fact in requirement_spec.controlled_tactics:
                degradations.append(
                    {
                        "code": "BEHAVIOR_OMITTED_IN_LAYDOWN",
                        "stage": "mode_gate",
                        "detail": f"纯态势模式已略过受控战术描述：{fact.alias or fact.key}",
                        "source": "requirement_spec",
                    }
                )
            for fact in legacy_residual:
                degradations.append(
                    {
                        "code": "BEHAVIOR_OMITTED_IN_LAYDOWN",
                        "stage": "mode_gate",
                        "detail": f"纯态势模式已略过行为描述：{fact.text}",
                        "source": "requirement_spec",
                    }
                )

        base_static_errors: list[str] = []
        if (
            not parse_error
            and not resolved.omit_behavior
            and resolved.with_behavior
            and not soft_unsupported
        ):
            base_static_errors = _static_precheck_base(base_laydown, render_fn, deps=deps)

        behavior_residual, behavior_error, l3_fragment, attempted_layer = (
            _prepare_stage_b(
                resolved.requirement,
                laydown,
                requirement_spec,
                with_behavior=resolved.with_behavior,
                omit_behavior=resolved.omit_behavior,
                base_static_errors=base_static_errors,
                deps=deps,
                gateway_for=_gateway_for,
            )
            if not parse_error and not resolved.omit_behavior
            else (None, "", "", "none")
        )
        (run_dir / "laydown.json").write_text(
            laydown.model_dump_json(indent=1), encoding="utf-8"
        )
        _write_decisions(run_dir, laydown)

        def call_attempt(
            target_laydown: Laydown,
            req_text: str,
            target_dir: Path,
            flag_behavior: bool,
            r_fn,
            c_patch,
            beh_err: str,
            req_spec: RequirementSpec,
            s_err: str,
            *,
            attempt_no: int | None = None,
            **kw,
        ) -> dict:
            cur_attempt = emitter.attempt if attempt_no is None else attempt_no
            custom_attempt = deps.attempt_fn if deps is not None else None
            if custom_attempt is not None:
                prefix = "" if cur_attempt <= 1 else f"第 {cur_attempt} 次尝试："
                emitter.stage_started(
                    STAGE_RENDERING,
                    f"{prefix}{DEFAULT_STAGE_MESSAGES[STAGE_RENDERING]}",
                    attempt=cur_attempt,
                )
                result = custom_attempt(
                    target_laydown,
                    req_text,
                    target_dir,
                    flag_behavior,
                    r_fn,
                    c_patch,
                    beh_err,
                    req_spec,
                    s_err,
                    **kw,
                )
                emitter.stage_started(
                    STAGE_EVALUATING,
                    f"{prefix}{DEFAULT_STAGE_MESSAGES[STAGE_EVALUATING]}",
                    attempt=cur_attempt,
                )
                return result
            return run_attempt(
                target_laydown,
                req_text,
                target_dir,
                flag_behavior,
                r_fn,
                c_patch,
                beh_err,
                req_spec,
                s_err,
                deps=deps,
                gateway_for=_gateway_for,
                event_emitter=emitter,
                attempt_no=cur_attempt,
                **kw,
            )

        attempt_kwargs: dict = {"omit_behavior": True} if resolved.omit_behavior else {}
        if l3_fragment:
            attempt_kwargs["override_fragment"] = l3_fragment
            attempt_kwargs["behavior_layer_hint"] = attempted_layer
        elif attempted_layer != "none":
            attempt_kwargs["behavior_layer_hint"] = attempted_layer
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
            **attempt_kwargs,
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
        _apply_capability_checks(attempt, capability, soft_unsupported)
        behavior_active = not resolved.omit_behavior and (
            attempted_layer != "none"
            or bool(attempt.get("behavior"))
            or bool(laydown.behaviors)
        )
        repairs: list[dict] = []
        failure_source = ""
        fallback_triggered = False
        strict_behavior_failed = False

        if (
            not soft_unsupported
            and not spec_error
            and not parse_error
            and not attempt["passed"]
        ):
            failure_source = _classify_failure_source(attempt, behavior_active)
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
                custom_repair_behavior = (
                    deps.repair_behavior if deps is not None else None
                )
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
                            gateway=_stage_gateway(
                                "repair_behavior", for_behavior=True
                            ),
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
                    _apply_capability_checks(attempt, capability, soft_unsupported)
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
                        _clear_behavior_artifacts(run_dir)
                        laydown = base_laydown.model_copy(deep=True)
                        (run_dir / "laydown.json").write_text(
                            laydown.model_dump_json(indent=1), encoding="utf-8"
                        )
                        _write_decisions(run_dir, laydown)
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
                        _apply_capability_checks(attempt, capability, soft_unsupported)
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
                                gateway=_stage_gateway("repair_laydown"),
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
                        _prepare_stage_b(
                            resolved.requirement,
                            laydown,
                            requirement_spec,
                            with_behavior=resolved.with_behavior,
                            omit_behavior=resolved.omit_behavior,
                            deps=deps,
                            gateway_for=_gateway_for,
                        )
                        if not resolved.omit_behavior
                        else (None, "", "", "none")
                    )
                    (run_dir / "laydown.json").write_text(
                        laydown.model_dump_json(indent=1), encoding="utf-8"
                    )
                    _write_decisions(run_dir, laydown)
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
                    _apply_capability_checks(attempt, capability, soft_unsupported)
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

        fallbacks = _collect_default_fallbacks(laydown, attempt["checks"])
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
        _write_decisions(run_dir, laydown)
        published = publish_manifest(run_dir, report)
        return GenerationResult.from_report(
            published,
            context=final_context,
            outcome=outcome,
            model_calls=recorder.snapshot(),
        )


def generate(
    request: GenerationRequest,
    *,
    deps: GenerationDeps | None = None,
    event_sink: EventSink | None = None,
) -> GenerationResult:
    """应用服务默认生成入口。"""
    return GenerationService(deps=deps).generate(request, event_sink=event_sink)
