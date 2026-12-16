"""单轮执行内核（S5-1 从 generation.py 拆出，纯内部结构重构）。

职责边界：`execute_attempt` 负责一次「渲染 → 静态检查 → mission 执行 → 验收」，
以及阶段准备、静态预检、行为产物清理与契约派生等单轮辅助。

兼容性：`afsim_lg.application.generation` 保留 `run_attempt` 等公开/既有符号的
包装入口，并把当前模块的默认实现注入 `defaults`，保持既有 monkeypatch 缝隙。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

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
)
from afsim_lg.acceptance.sequence_checks import _behavior_checks, _sequence_checks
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
from afsim_lg.application.generation_report import (
    _disclosure_checks,
    _run_health_checks,
)
from afsim_lg.contract import ScenarioContract
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.issues import annotate_checks, issues_from_attempt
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
from afsim_lg.laydown.capability import ClauseSpan, ResidualAudit
from afsim_lg.laydown.parse import _prepare_behaviors
from afsim_lg.laydown.render import render, resolve_routes
from afsim_lg.laydown.repair import _event_timeline
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.terrain import (
    needs_low_alt_terrain,
    plan_terrain_spec,
    write_terrain_files,
)
from afsim_lg.ports.events import (
    DEFAULT_STAGE_MESSAGES,
    STAGE_EVALUATING,
    STAGE_RENDERING,
    STAGE_SIMULATING,
    TaskEventEmitter,
)


_DEFAULT_IMPLS: dict[str, Any] = {
    "render": render,
    "validate_ir": validate_ir,
    "check_platform_types": check_platform_types,
    "check_component_types": check_component_types,
    "check_builtin_types": check_builtin_types,
    "check_instance_components": check_instance_components,
    "run_mission": run_mission,
    "find_evt": find_evt,
    "parse_evt": parse_evt,
    "evaluate": evaluate,
    "parse_orbit_states": parse_orbit_states,
    "parse_air_states": parse_air_states,
}


def _dep_fallback(
    deps: Any, name: str, defaults: dict[str, Any] | None = None
) -> Any:
    """依赖注入优先，其次入口注入默认映射，最后回落到本模块默认实现。"""
    if deps is not None:
        value = getattr(deps, name)
        if value is not None:
            return value
    if defaults is not None:
        value = defaults.get(name)
        if value is not None:
            return value
    return _DEFAULT_IMPLS[name]


def _hook_fallback(
    name: str, defaults: dict[str, Any] | None, default: Any
) -> Any:
    """优先使用入口注入的兼容钩子（保留 monkeypatch 缝隙），否则用默认实现。"""
    if defaults is not None:
        value = defaults.get(name)
        if value is not None:
            return value
    return default


def _files_text(files: dict[str, str]) -> str:
    """把工程全部文件按写入顺序拼起来，供契约检查读取声明。"""
    return "\n".join(files.values())


def static_precheck_base(
    laydown: Laydown,
    render_fn=None,
    *,
    deps: Any = None,
    defaults: dict[str, Any] | None = None,
) -> list[str]:
    """底座毫秒级静态预检（IR + 内置类型 + 构件），不运行 mission.exe。"""
    render_impl = render_fn or _dep_fallback(deps, "render", defaults)
    files = render_impl(laydown)
    validate_ir_fn = _dep_fallback(deps, "validate_ir", defaults)
    ir_errors = validate_ir_fn(files.ir) if hasattr(files, "ir") else []
    return (
        ir_errors
        + _dep_fallback(deps, "check_platform_types", defaults)(files)
        + _dep_fallback(deps, "check_component_types", defaults)(files)
        + _dep_fallback(deps, "check_builtin_types", defaults)(files)
        + _dep_fallback(deps, "check_instance_components", defaults)(files)
    )


def prepare_stage_b(
    requirement: str,
    laydown: Laydown,
    requirement_spec: RequirementSpec,
    *,
    with_behavior: bool,
    omit_behavior: bool,
    base_static_errors: list[str] | None = None,
    deps: Any = None,
    gateway_for: Callable[[str, bool], Any] | None = None,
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


def clear_behavior_artifacts(run_dir: Path) -> None:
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


def contract_of(laydown: Laydown) -> ScenarioContract:
    """从部署态事实源派生验收契约。"""
    return ScenarioContract.from_laydown(laydown)


def execute_attempt(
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
    deps: Any = None,
    gateway_for: Callable[[str, bool], Any] | None = None,
    event_emitter: TaskEventEmitter | None = None,
    attempt_no: int = 1,
    defaults: dict[str, Any] | None = None,
) -> dict:
    """跑一次“渲染 → 静态检查 → mission → 验收”，产物写进 `run_dir`。"""
    files_text_fn = _hook_fallback("_files_text", defaults, _files_text)
    contract_fn = _hook_fallback("_contract_of", defaults, contract_of)
    disclosure_checks_fn = _hook_fallback(
        "_disclosure_checks", defaults, _disclosure_checks
    )
    run_health_checks_fn = _hook_fallback(
        "_run_health_checks", defaults, _run_health_checks
    )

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
    render_impl = render_fn or _dep_fallback(deps, "render", defaults)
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

    validate_ir_fn = _dep_fallback(deps, "validate_ir", defaults)
    ir_errors = validate_ir_fn(files.ir) if hasattr(files, "ir") else []
    static_errors = (
        ir_errors
        + _dep_fallback(deps, "check_platform_types", defaults)(files)
        + _dep_fallback(deps, "check_component_types", defaults)(files)
        + _dep_fallback(deps, "check_builtin_types", defaults)(files)
        + _dep_fallback(deps, "check_instance_components", defaults)(files)
    )
    mission: dict = {"ok": False, "errors": static_errors + compiler_errors}
    mission_output = ""
    if not static_errors and not compiler_errors:
        if event_emitter is not None:
            event_emitter.stage_started(
                STAGE_SIMULATING, _stage_msg(STAGE_SIMULATING), attempt=attempt_no
            )
        result = _dep_fallback(deps, "run_mission", defaults)(
            run_dir, timeout_sec=300
        )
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
    evt_path = _dep_fallback(deps, "find_evt", defaults)(run_dir)
    # 事件文件的体积与解析耗时是长尾耗时的两个直接来源（LNG-04 单文件曾达
    # 217 MB / 解析 4 s），留痕后才能判断下一轮该优化引擎还是优化提示词。
    events_bytes = 0
    events_parse_sec = 0.0
    summary = None
    if evt_path:
        events_bytes = evt_path.stat().st_size if evt_path.is_file() else 0
        started = time.perf_counter()
        summary = _dep_fallback(deps, "parse_evt", defaults)(evt_path)
        events_parse_sec = round(time.perf_counter() - started, 3)
    contract = contract_fn(laydown)
    checks, evidence = _dep_fallback(deps, "evaluate", defaults)(
        contract, files_text_fn(files), summary
    )
    evidence["events_bytes"] = events_bytes
    evidence["events_parse_sec"] = events_parse_sec
    evidence["orbit_samples"] = _dep_fallback(deps, "parse_orbit_states", defaults)(
        mission_output
    )
    evidence["air_samples"] = _dep_fallback(deps, "parse_air_states", defaults)(
        mission_output
    )
    if not compiler_errors and (compiled is not None or laydown.behaviors):
        checks += evaluate_behaviors(
            laydown,
            summary,
            files_text_fn(files),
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
    checks += disclosure_checks_fn(laydown, requirement_spec, requirement)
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
    checks += run_health_checks_fn(laydown, mission, summary)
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


__all__ = [
    "clear_behavior_artifacts",
    "contract_of",
    "execute_attempt",
    "prepare_stage_b",
    "static_precheck_base",
    "_files_text",
]
