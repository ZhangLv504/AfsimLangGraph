"""部署态兼容入口与历史符号导出。

实际编排与发布已迁入 `afsim_lg.application.generation`，本模块仅保留 `deploy()`
的旧签名和返回契约，以及既有测试/脚本直接引用的规则、验收与辅助符号。
"""

# 现有测试与脚本仍从 build 引用规则函数，拆分后必须保留这些导出。
import json
import math
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import httpx

from afsim_lg.acceptance.checks import _check
from afsim_lg.acceptance.checks import _formation_holding_check, evaluate, evaluate_behaviors
from afsim_lg.acceptance.function_checks import (
    _chain_checks,
    _effect_checks,
    _function_checks,
    _ground_fire_checks,
    _indirect_checks,
    _seeker_checks,
    _tbm_checks,
)
from afsim_lg.acceptance.geometry_checks import _geometry_checks, _physical_checks
from afsim_lg.acceptance.iads_checks import evaluate_iads_chain
from afsim_lg.acceptance.requirement_checks import (
    _equipment_checks,
    _requirement_checks,
    _speed_event_checks,
)
from afsim_lg.acceptance.sequence_checks import (
    _behavior_checks,
    _requirement_sequence,
    _sequence_checks,
)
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
from afsim_lg.application.generation import (
    TRUNCATION_TOLERANCE,
    GenerationDeps,
    GenerationService,
    _apply_capability_checks,
    _capability_check,
    _classify_failure_source,
    _clear_behavior_artifacts,
    _collect_default_fallbacks,
    _contract_of,
    _fail_summary,
    _files_text,
    _infer_behavior_layer,
    _prepare_stage_b,
    _run_health_checks,
    _spec_failure_report,
    _static_precheck_base,
    run_attempt,
)
from afsim_lg.application.manifest import publish_manifest
from afsim_lg.application.requests import GenerationRequest
from afsim_lg.application.results import (
    ReportContext,
    ReportOutcome,
    _laydown_summary,
    _warnings_of,
    build_manifest,
)
from afsim_lg.application.runs import new_run_id, reserve_run_dir
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract
from afsim_lg.domain.requirement import (
    RequirementSpec,
    extract_requirement_spec,
    write_requirement_spec,
)
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.rules.equipment import (
    _apply_fire_equipment,
    _apply_indirect_range,
    _apply_models,
    _apply_negations,
    _apply_roles,
    _apply_weapon_params,
    _fire_range_km,
    _prune_equipment,
    _resolve_arm_mix,
    _resolve_indirect_mix,
    _resolve_tbm_mix,
    _upgrade_declared_roles,
)
from afsim_lg.domain.rules.geometry import (
    NAVAL_ROLES,
    _apply_declared_positions,
    _apply_detour,
    _apply_engagement_geometry,
    _apply_explicit_heading,
    _apply_formation_spacing,
    _apply_ordinal_relative,
    _apply_patrol,
    _apply_requirement_geometry,
    _apply_turns,
    _avoid_formation_overlap,
    _break_anchor_cycles,
    _complete_declared_units,
    _instance_points,
    _normalize_anchors,
    _normalize_headings,
    _nudge_route_off_land,
    _order_by_anchors,
    _point_bearing,
    _point_distance,
    _prune_heading,
    _separate_coincident,
    _separation_targets,
    _shift_scenario_to_water,
)
from afsim_lg.domain.rules.orbit import _apply_orbits
from afsim_lg.domain.rules.organization import _apply_organization, _organization_plans
from afsim_lg.domain.rules.quantities import (
    _apply_commander_hint,
    _apply_declared_counts,
    _apply_declared_sides,
    _declared_role_counts,
    _declared_units,
    _side_before,
    _side_quantities,
)
from afsim_lg.domain.rules.timing import (
    MACH_TO_KTS,
    _apply_speed,
    _apply_speed_events,
    _apply_waves,
    _speed_events,
    _wave_plan,
)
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
from afsim_lg.laydown.capability import (
    CapabilityReport,
    ClauseSpan,
    ResidualAudit,
    audit_residual,
    scan,
)
from afsim_lg.laydown.count_hint import _platform_count_hint
from afsim_lg.laydown.fallback_synth import degradations_from_laydown
from afsim_lg.laydown.normalize import _normalize, _write_decisions
from afsim_lg.laydown.parse import (
    LAYDOWN_SYSTEM,
    _drop_unrequested_relative,
    _merge_duplicate_names,
    _merge_sibling_declarations,
    _prepare_behaviors,
    _sanitize_payload,
    _semantic_problem,
    parse_laydown,
)
from afsim_lg.laydown.render import render, resolve_routes
from afsim_lg.laydown.repair import (
    BEHAVIOR_REPAIR_BUDGET,
    REPAIR_BUDGET,
    REPAIR_LAYDOWN_SYSTEM,
    REPAIR_PATCH_SYSTEM,
    _apply_patch,
    _event_timeline,
    _failure_brief,
    _repair_laydown,
    _repair_worthy,
    repair_behavior,
)
from afsim_lg.laydown.schema import Laydown
from afsim_lg.llm import LLMError, chat

_ORIG_PARSE_LAYDOWN = parse_laydown
_ORIG_REPAIR_LAYDOWN = _repair_laydown
_ORIG_PREPARE_BEHAVIORS = _prepare_behaviors
_ORIG_PARSE_ATOMIC_BEHAVIORS = parse_atomic_behaviors
_ORIG_GENERATE_BEHAVIOR = generate_behavior
_ORIG_REPAIR_BEHAVIOR = repair_behavior
_ORIG_GET_GATEWAY = get_gateway
_ORIG_CHAT = chat


def _compat_deps() -> GenerationDeps:
    """收集当前 build 模块上的符号，兼容历史 monkeypatch。"""
    return GenerationDeps(
        get_settings=get_settings,
        new_run_id=new_run_id,
        get_gateway=None if get_gateway is _ORIG_GET_GATEWAY else get_gateway,
        chat=None if chat is _ORIG_CHAT else chat,
        scan=scan,
        extract_requirement_spec=extract_requirement_spec,
        write_requirement_spec=write_requirement_spec,
        normalize=_normalize,
        parse_laydown=None if parse_laydown is _ORIG_PARSE_LAYDOWN else parse_laydown,
        prepare_behaviors=(
            None if _prepare_behaviors is _ORIG_PREPARE_BEHAVIORS else _prepare_behaviors
        ),
        parse_atomic_behaviors=(
            None
            if parse_atomic_behaviors is _ORIG_PARSE_ATOMIC_BEHAVIORS
            else parse_atomic_behaviors
        ),
        generate_behavior=(
            None if generate_behavior is _ORIG_GENERATE_BEHAVIOR else generate_behavior
        ),
        repair_behavior=(
            None if repair_behavior is _ORIG_REPAIR_BEHAVIOR else repair_behavior
        ),
        repair_laydown=None if _repair_laydown is _ORIG_REPAIR_LAYDOWN else _repair_laydown,
        render=render,
        run_mission=run_mission,
        find_evt=find_evt,
        parse_evt=parse_evt,
        evaluate=evaluate,
        parse_orbit_states=parse_orbit_states,
        parse_air_states=parse_air_states,
        validate_ir=validate_ir,
        check_platform_types=check_platform_types,
        check_component_types=check_component_types,
        check_builtin_types=check_builtin_types,
        check_instance_components=check_instance_components,
        attempt_fn=None if _attempt is _ORIG_ATTEMPT else _attempt,
    )


def _attempt(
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
) -> dict:
    """兼容旧 `_attempt` 调用与 monkeypatch，内部委托 `application.generation.run_attempt`。"""
    return run_attempt(
        laydown,
        requirement,
        run_dir,
        with_behavior,
        render_fn,
        check_patch,
        behavior_error,
        requirement_spec,
        spec_error,
        omit_behavior=omit_behavior,
        override_fragment=override_fragment,
        behavior_layer_hint=behavior_layer_hint,
        deps=_compat_deps(),
    )


_ORIG_ATTEMPT = _attempt


def deploy(
    requirement: str,
    run_id: str | None = None,
    with_behavior: bool = False,
    render_fn=None,
    chain: str = "laydown",
    meta: dict | None = None,
    check_patch=None,
    *,
    mode: str | None = None,
    output_format: str | None = None,
    customer_path: str | Path | None = None,
    root: str | Path | None = None,
    runs_dir: Path | None = None,
    fallback_to_laydown: bool = True,
) -> dict:
    """执行一次部署态生成与验收。

    解析、归一化、静态检查、mission 与三层验收全部复用，只有“结构怎么变成
    工程文件”这一步由 `render_fn` 决定：默认是单文件的 `render`，蓝图链路传
    三层渲染器。这样两条链路共用同一套验收口径，A/B 对比才有意义。

    Args:
        requirement: 用户自然语言需求。
        run_id: 指定运行标识；不传时按时间生成。
        with_behavior: 是否在态势之上追加行为层片段。
        render_fn: 渲染函数，签名 `(Laydown) -> dict[文件名, 内容]`。
        chain: 链路名，写进报告便于区分 `laydown` / `blueprint`。
        meta: 额外写进报告的字段（组件清单、客户覆盖等）。**不拷贝**：渲染器
            会把组件清单写进同一个字典，拷贝会让这些信息停在旧副本里。
        check_patch: 检查项后处理钩子，透传给 `_attempt`。
        mode: 正交生成模式（`laydown` / `tactic`）；默认 None 兼容旧直接调用。
        output_format: 正交输出格式（`single` / `blueprint`）；默认按 `chain` 推导。
        customer_path: 客户组件覆盖表（JSON），仅 `output_format="blueprint"` 有效。
        root: 客户组件相对路径解析基准，默认工程根。
        runs_dir: 调用方管理的运行根目录，默认读取配置。与客户组件基准无关。
        fallback_to_laydown: `tactic` 模式下行为失败时是否允许保底回退纯态势。

    Returns:
        含状态、部署结构、检查项与证据的摘要字典。
    """
    request = GenerationRequest(
        requirement=requirement,
        run_id=run_id,
        with_behavior=with_behavior,
        render_fn=render_fn,
        chain=chain,
        meta=meta,
        check_patch=check_patch,
        mode=mode,
        output_format=output_format,
        customer_path=customer_path,
        root=root,
        runs_dir=runs_dir,
        fallback_to_laydown=fallback_to_laydown,
    )
    return GenerationService(deps=_compat_deps()).generate(request).to_report_dict()
