"""部署态编排：解析、归一化、渲染、运行、验收与修复。"""

# 现有测试与脚本仍从 build 引用规则函数，拆分后必须保留这些导出。
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
import httpx
from afsim_lg import SCHEMA_VERSION
from afsim_lg.afsim.evt import find_evt
from afsim_lg.afsim.evt import parse_air_states
from afsim_lg.afsim.evt import parse_evt
from afsim_lg.afsim.evt import parse_orbit_states
from afsim_lg.afsim.runner import extract_link_warnings
from afsim_lg.afsim.runner import run_mission
from afsim_lg.afsim.statics import check_builtin_types
from afsim_lg.afsim_ir import validate_ir
from afsim_lg.afsim.statics import check_component_types
from afsim_lg.afsim.statics import check_instance_components
from afsim_lg.afsim.statics import check_platform_types
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract
from afsim_lg.acceptance.checks import evaluate
from afsim_lg.acceptance.checks import _formation_holding_check, evaluate_behaviors
from afsim_lg.acceptance.iads_checks import evaluate_iads_chain
from afsim_lg.adapters.models import get_gateway
from afsim_lg.domain.requirement import RequirementSpec, extract_requirement_spec
from afsim_lg.domain.requirement import write_requirement_spec
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.tactics import TACTIC_MACROS
from afsim_lg.domain.tactics import UnmappedBehavior
from afsim_lg.issues import Issue
from afsim_lg.issues import annotate_checks
from afsim_lg.issues import issue_prompt
from afsim_lg.issues import issues_from_attempt
from afsim_lg.issues import patch_context
from afsim_lg.issues import retry_policy
from afsim_lg.laydown.behavior import check_fragment
from afsim_lg.laydown.behavior import EDIT_PLATFORM_RE
from afsim_lg.laydown.behavior import describe as describe_behavior
from afsim_lg.laydown.behavior import generate_behavior
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.behavior_compiler import apply_behavior_payload
from afsim_lg.laydown.behavior_compiler import compile_behaviors
from afsim_lg.laydown.behavior_compiler import has_controlled_behavior
from afsim_lg.laydown.behavior_compiler import parse_atomic_behaviors
from afsim_lg.laydown.behavior_compiler import parse_behaviors
from afsim_lg.laydown.capability import CapabilityReport
from afsim_lg.laydown.capability import ClauseSpan
from afsim_lg.laydown.capability import ResidualAudit
from afsim_lg.laydown.capability import audit_residual
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.capability import split_clauses
from afsim_lg.laydown.geo import is_land
from afsim_lg.laydown.geo import nearest_water
from afsim_lg.laydown.platforms import MODELS
from afsim_lg.laydown.platforms import catalog_text as model_catalog_text
from afsim_lg.laydown.platforms import model_by_key
from afsim_lg.laydown.platforms import model_by_name
from afsim_lg.laydown.platforms import model_mentioned
from afsim_lg.laydown.render import DEFAULT_ARM_RANGE_KM
from afsim_lg.laydown.render import DEFAULT_ATGM_RANGE_KM
from afsim_lg.laydown.render import DEFAULT_GUN_RANGE_KM
from afsim_lg.laydown.render import DEFAULT_MORTAR_RANGE_KM
from afsim_lg.laydown.render import DEFAULT_SPAA_RANGE_KM
from afsim_lg.laydown.render import DEFAULT_TBM_RANGE_KM
from afsim_lg.laydown.render import DEFAULT_RADAR_RANGE_NM
from afsim_lg.laydown.render import DEFAULT_WEAPON_RANGE_KM
from afsim_lg.laydown.render import ARTILLERY_TABLES
from afsim_lg.laydown.render import MORTAR_TABLES
from afsim_lg.laydown.render import ROCKET_TABLES
from afsim_lg.laydown.render import artillery_table
from afsim_lg.laydown.render import command_chain_target
from afsim_lg.laydown.render import mortar_table
from afsim_lg.laydown.render import rocket_table
from afsim_lg.laydown.render import EARTH_RADIUS_KM
from afsim_lg.laydown.render import destination
from afsim_lg.laydown.render import geocentric_radius_km
from afsim_lg.laydown.render import instance_names
from afsim_lg.laydown.render import instances_per_wave
from afsim_lg.laydown.render import render
from afsim_lg.laydown.render import resolve_routes
from afsim_lg.laydown.render import total_instances
from afsim_lg.laydown.render import type_name
from afsim_lg.laydown.render import wave_gaps
from afsim_lg.laydown.organization import OrgPlan
from afsim_lg.laydown.organization import plan_organizations
from afsim_lg.laydown.roles import REQUIRED_ROLE_WORDS
from afsim_lg.laydown.roles import ROLES
from afsim_lg.laydown.roles import Role
from afsim_lg.laydown.roles import catalog_text
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.laydown.roles import role_by_name
from afsim_lg.laydown.roles import role_mentioned
from afsim_lg.laydown.schema import DEFAULT_ORBIT_ALT_KM
from afsim_lg.laydown.schema import DEFAULT_ORBIT_INCL_DEG
from afsim_lg.laydown.schema import MAX_PLATFORM_COUNT
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.schema import PlatformSpec
from afsim_lg.laydown.schema import RelativePlacement
from afsim_lg.laydown.schema import Waypoint
from afsim_lg.domain.rules.quantities import SIDE_WORDS
from afsim_lg.domain.rules.quantities import COUNT_RE
from afsim_lg.domain.rules.quantities import COUNT_EXCLUDES
from afsim_lg.domain.rules.quantities import CN_NUMBERS
from afsim_lg.domain.rules.quantities import PLATFORM_CLASSIFIERS
from afsim_lg.domain.rules.quantities import ROLE_COUNT_EXCLUDES
from afsim_lg.domain.rules.quantities import _ROLE_COUNT_PATTERNS
from afsim_lg.domain.rules.quantities import _side_before
from afsim_lg.domain.rules.quantities import _declared_role_counts
from afsim_lg.domain.rules.quantities import _allocate_declared
from afsim_lg.domain.rules.quantities import _apply_declared_counts
from afsim_lg.domain.rules.quantities import _apply_declared_sides
from afsim_lg.domain.rules.quantities import _apply_commander_hint
from afsim_lg.domain.rules.quantities import MISSILE_QTY_RE
from afsim_lg.domain.rules.quantities import WEAPON_RANGE_RE
from afsim_lg.domain.rules.quantities import _model_alias_pattern
from afsim_lg.domain.rules.quantities import _MODEL_COUNT_PATTERNS
from afsim_lg.domain.rules.quantities import _declared_units
from afsim_lg.domain.rules.quantities import _role_of_platform
from afsim_lg.domain.rules.quantities import _missile_quantity
from afsim_lg.domain.rules.quantities import _side_quantities
from afsim_lg.domain.rules.quantities import _weapon_range
from afsim_lg.domain.rules.geometry import DISTANCE_RE
from afsim_lg.domain.rules.geometry import SEPARATION_HINTS
from afsim_lg.domain.rules.geometry import RANGE_VERBS
from afsim_lg.domain.rules.geometry import RANGE_PHRASES
from afsim_lg.domain.rules.geometry import DIRECTIONS
from afsim_lg.domain.rules.geometry import HEADING_WORDS
from afsim_lg.domain.rules.geometry import HEADING_PHRASE_RE
from afsim_lg.domain.rules.geometry import HEADING_DEGREE_RE
from afsim_lg.domain.rules.geometry import _heading_target
from afsim_lg.domain.rules.geometry import FORMATION_RE
from afsim_lg.domain.rules.geometry import _separation_targets
from afsim_lg.domain.rules.geometry import DEFAULT_SEPARATION_KM
from afsim_lg.domain.rules.geometry import _separate_coincident
from afsim_lg.domain.rules.geometry import DECLARED_POINT_RE
from afsim_lg.domain.rules.geometry import _normalize_anchors
from afsim_lg.domain.rules.geometry import _order_by_anchors
from afsim_lg.domain.rules.geometry import _add_declared_platform
from afsim_lg.domain.rules.geometry import _complete_declared_units
from afsim_lg.domain.rules.geometry import _last_role_in
from afsim_lg.domain.rules.geometry import _apply_declared_positions
from afsim_lg.domain.rules.geometry import MIN_ENGAGEMENT_GAP_KM
from afsim_lg.domain.rules.geometry import _avoid_formation_overlap
from afsim_lg.domain.rules.geometry import _apply_requirement_geometry
from afsim_lg.domain.rules.geometry import PATROL_WORDS
from afsim_lg.domain.rules.geometry import PATROL_LEG_MIN_KM
from afsim_lg.domain.rules.geometry import PATROL_LEG_MAX_KM
from afsim_lg.domain.rules.geometry import TURN_ABS_RE
from afsim_lg.domain.rules.geometry import TURN_REL_RE
from afsim_lg.domain.rules.geometry import UTURN_WORDS
from afsim_lg.domain.rules.geometry import DETOUR_WORDS
from afsim_lg.domain.rules.geometry import DEFAULT_DETOUR_KM
from afsim_lg.domain.rules.geometry import COMPASS
from afsim_lg.domain.rules.geometry import _current_heading
from afsim_lg.domain.rules.geometry import _apply_turns
from afsim_lg.domain.rules.geometry import _apply_patrol
from afsim_lg.domain.rules.geometry import _apply_detour
from afsim_lg.domain.rules.geometry import NAVAL_ROLES
from afsim_lg.domain.rules.geometry import _smooth_route
from afsim_lg.domain.rules.geometry import _land_runs
from afsim_lg.domain.rules.geometry import _nudge_pass
from afsim_lg.domain.rules.geometry import _nudge_route_off_land
from afsim_lg.domain.rules.geometry import _shift_scenario_to_water
from afsim_lg.domain.rules.geometry import ENGAGEMENT_RANGE_RATIO
from afsim_lg.domain.rules.geometry import EXPLICIT_HEADING_RE
from afsim_lg.domain.rules.geometry import _apply_engagement_geometry
from afsim_lg.domain.rules.geometry import RELATIVE_WORDS
from afsim_lg.domain.rules.geometry import CLAUSE_SPLIT_RE
from afsim_lg.domain.rules.geometry import _clause_spans
from afsim_lg.domain.rules.geometry import _clause_authorizes_relative
from afsim_lg.domain.rules.geometry import _relative_grants
from afsim_lg.domain.rules.geometry import _relative_granted
from afsim_lg.domain.rules.geometry import _apply_formation_spacing
from afsim_lg.domain.rules.geometry import _point_distance
from afsim_lg.domain.rules.geometry import _point_bearing
from afsim_lg.domain.rules.geometry import _angle_diff
from afsim_lg.domain.rules.geometry import _instance_points
from afsim_lg.domain.rules.geometry import _cross_pairs
from afsim_lg.domain.rules.geometry import _formation_target
from afsim_lg.domain.rules.geometry import _prune_heading
from afsim_lg.domain.rules.geometry import _apply_explicit_heading
from afsim_lg.domain.rules.geometry import _normalize_headings
from afsim_lg.domain.rules.geometry import ORDINAL_WORDS
from afsim_lg.domain.rules.geometry import ORDINAL_BEARING
from afsim_lg.domain.rules.geometry import _ordered_entities
from afsim_lg.domain.rules.geometry import _apply_ordinal_relative
from afsim_lg.domain.rules.geometry import _platform_heading
from afsim_lg.domain.rules.geometry import _fill_missing_positions
from afsim_lg.domain.rules.geometry import _break_anchor_cycles
from afsim_lg.domain.rules.geometry import _enemy_bearing
from afsim_lg.domain.rules.geometry import _clean_routes
from afsim_lg.domain.rules.geometry import FIRE_WORDS
from afsim_lg.domain.rules.geometry import HEADING_RUN_KM
from afsim_lg.domain.rules.geometry import HEADING_RELATIONS
from afsim_lg.domain.rules.geometry import WEAPON_ITEMS
from afsim_lg.domain.rules.organization import _organization_plans
from afsim_lg.domain.rules.organization import _apply_organization
from afsim_lg.domain.rules.equipment import EQUIPMENT_WORDS
from afsim_lg.domain.rules.equipment import RADAR_RANGE_RE
from afsim_lg.domain.rules.equipment import DOMAIN_FORBIDDEN
from afsim_lg.domain.rules.equipment import EQUIPMENT_TERMS
from afsim_lg.domain.rules.equipment import FIRE_EQUIPMENT
from afsim_lg.domain.rules.equipment import _fire_range_km
from afsim_lg.domain.rules.equipment import GROUND_ATTACK_RE
from afsim_lg.domain.rules.equipment import _upgrade_declared_roles
from afsim_lg.domain.rules.equipment import _apply_models
from afsim_lg.domain.rules.equipment import _apply_roles
from afsim_lg.domain.rules.equipment import _prune_equipment
from afsim_lg.domain.rules.equipment import _resolve_indirect_mix
from afsim_lg.domain.rules.equipment import _resolve_arm_mix
from afsim_lg.domain.rules.equipment import _apply_fire_equipment
from afsim_lg.domain.rules.equipment import _apply_weapon_params
from afsim_lg.domain.rules.equipment import _apply_indirect_range
from afsim_lg.domain.rules.equipment import NEGATION_WORDS
from afsim_lg.domain.rules.equipment import ONLY_WORDS
from afsim_lg.domain.rules.equipment import NEGATABLE_TERMS
from afsim_lg.domain.rules.equipment import MISSILE_FAMILY
from afsim_lg.domain.rules.equipment import _negatable_in
from afsim_lg.domain.rules.equipment import _negation_rules
from afsim_lg.domain.rules.equipment import _negated_items
from afsim_lg.domain.rules.equipment import _apply_negations
from afsim_lg.domain.rules.equipment import _resolve_tbm_mix
from afsim_lg.domain.rules.orbit import SPACE_ALT_AFTER_RE
from afsim_lg.domain.rules.orbit import SPACE_ALT_BEFORE_RE
from afsim_lg.domain.rules.orbit import SPACE_INCL_RE
from afsim_lg.domain.rules.orbit import SPACE_POINT_RE
from afsim_lg.domain.rules.orbit import SPACE_POINT_CJK_RE
from afsim_lg.domain.rules.orbit import SPACE_GEO_RE
from afsim_lg.domain.rules.orbit import SPACE_GEO_ALT_KM
from afsim_lg.domain.rules.orbit import SPACE_GEO_LON_RE
from afsim_lg.domain.rules.orbit import SPACE_PERIGEE_RE
from afsim_lg.domain.rules.orbit import SPACE_APOGEE_RE
from afsim_lg.domain.rules.orbit import SPACE_ECC_RE
from afsim_lg.domain.rules.orbit import SPACE_ALT_RANGE_RE
from afsim_lg.domain.rules.orbit import SPACE_TLE_RE
from afsim_lg.domain.rules.orbit import SPACE_BURN_RE
from afsim_lg.domain.rules.orbit import SPACE_BURN_DV_RE
from afsim_lg.domain.rules.orbit import SPACE_SPACING_DEG
from afsim_lg.domain.rules.orbit import _apply_orbits
from afsim_lg.domain.rules.timing import TIME_UNITS
from afsim_lg.domain.rules.timing import TIME_TOKEN_RE
from afsim_lg.domain.rules.timing import TIME_VALUE
from afsim_lg.domain.rules.timing import WAVE_RE
from afsim_lg.domain.rules.timing import WAVE_INTERVAL_RE
from afsim_lg.domain.rules.timing import WAVE_INTERVALS_RE
from afsim_lg.domain.rules.timing import PER_WAVE_RE
from afsim_lg.domain.rules.timing import WAVE_TIME_RE
from afsim_lg.domain.rules.timing import DURATION_RE
from afsim_lg.domain.rules.timing import DEFAULT_WAVE_INTERVAL_SEC
from afsim_lg.domain.rules.timing import _to_seconds
from afsim_lg.domain.rules.timing import _duration_target
from afsim_lg.domain.rules.timing import WavePlan
from afsim_lg.domain.rules.timing import _wave_interval_list
from afsim_lg.domain.rules.timing import _per_wave
from afsim_lg.domain.rules.timing import _wave_absolute_times
from afsim_lg.domain.rules.timing import _wave_plan
from afsim_lg.domain.rules.timing import _pad_gaps
from afsim_lg.domain.rules.timing import _apply_waves
from afsim_lg.domain.rules.timing import _merge_wave_duplicates
from afsim_lg.domain.rules.timing import SPEED_KMH_RE
from afsim_lg.domain.rules.timing import _apply_speed
from afsim_lg.domain.rules.timing import SPEED_EVENT_RE
from afsim_lg.domain.rules.timing import MACH_TO_KTS
from afsim_lg.domain.rules.timing import _speed_events
from afsim_lg.domain.rules.timing import _apply_speed_events
from afsim_lg.laydown.pipeline import DecisionLog
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.llm import LLMError, chat
from afsim_lg.ports.model import ModelGateway
from afsim_lg.laydown.parse import LAYDOWN_SYSTEM
from afsim_lg.laydown.parse import _sanitize_payload
from afsim_lg.laydown.parse import _drop_unrequested_relative
from afsim_lg.laydown.parse import _merge_sibling_declarations
from afsim_lg.laydown.parse import _merge_duplicate_names
from afsim_lg.laydown.parse import parse_laydown
from afsim_lg.laydown.parse import _prepare_behaviors
from afsim_lg.laydown.parse import _semantic_problem
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.normalize import _decisions
from afsim_lg.laydown.normalize import _write_decisions
from afsim_lg.laydown.count_hint import _platform_count_hint
from afsim_lg.laydown.fallback_synth import degradations_from_laydown
from afsim_lg.acceptance.requirement_checks import _role_count_checks
from afsim_lg.acceptance.requirement_checks import _chain_depth
from afsim_lg.acceptance.requirement_checks import _organization_checks
from afsim_lg.acceptance.requirement_checks import _requirement_checks
from afsim_lg.acceptance.requirement_checks import _equipment_checks
from afsim_lg.acceptance.requirement_checks import _speed_event_checks
from afsim_lg.acceptance.geometry_checks import _geometry_checks
from afsim_lg.acceptance.geometry_checks import _physical_checks
from afsim_lg.acceptance.function_checks import _effect_checks
from afsim_lg.acceptance.function_checks import JAMMER_JS_THRESHOLD_DB
from afsim_lg.acceptance.function_checks import _indirect_checks
from afsim_lg.acceptance.function_checks import _tbm_checks
from afsim_lg.acceptance.function_checks import _ground_fire_checks
from afsim_lg.acceptance.function_checks import _space_checks
from afsim_lg.acceptance.function_checks import _function_checks
from afsim_lg.acceptance.function_checks import CHAIN_REPORT_WORDS
from afsim_lg.acceptance.function_checks import SENSOR_ITEMS
from afsim_lg.acceptance.function_checks import _c2_sides
from afsim_lg.acceptance.function_checks import _nearest_enemy_km
from afsim_lg.acceptance.function_checks import _chain_checks
from afsim_lg.acceptance.function_checks import _arm_only_without_emitter
from afsim_lg.acceptance.function_checks import _seeker_checks
from afsim_lg.acceptance.sequence_checks import _behavior_checks
from afsim_lg.acceptance.sequence_checks import SEQUENCE_ACTIONS
from afsim_lg.acceptance.sequence_checks import SEQUENCE_LABELS
from afsim_lg.acceptance.sequence_checks import _requirement_sequence
from afsim_lg.acceptance.sequence_checks import _first_event_time
from afsim_lg.acceptance.sequence_checks import _fire_within_envelope
from afsim_lg.acceptance.sequence_checks import _sequence_checks
from afsim_lg.acceptance_legacy import geometry_checks as legacy_geometry_checks
from afsim_lg.acceptance_legacy import requirement_checks as legacy_requirement_checks
from afsim_lg.acceptance_legacy import sequence_checks as legacy_sequence_checks
from afsim_lg.laydown.repair import BEHAVIOR_REPAIR_BUDGET
from afsim_lg.laydown.repair import REPAIR_LAYDOWN_SYSTEM
from afsim_lg.laydown.repair import REPAIR_PATCH_SYSTEM
from afsim_lg.laydown.repair import REPAIR_BUDGET
from afsim_lg.laydown.repair import _event_timeline
from afsim_lg.laydown.repair import _failure_brief
from afsim_lg.laydown.repair import _repair_worthy
from afsim_lg.laydown.repair import _apply_patch
from afsim_lg.laydown.repair import _repair_laydown
from afsim_lg.laydown.repair import repair_behavior
from afsim_lg.acceptance.checks import _check

# 时长截断容差：请求 120 s 却只跑到 30 s，说明引擎提前退出或 end_time 没生效。
# 留 10% 余量吸收 AFSIM 自己的浮点收尾（实测 end_time 120 s 写成 120.001）。
TRUNCATION_TOLERANCE = 0.9


def _run_health_checks(laydown: Laydown, mission: dict, summary) -> list[dict]:
    """三条运行健康度兜底：空转、时长截断、环境错误。

    它们不判断需求是否满足，只排除「引擎说成功、实际什么都没发生」这一类
    假通过。每条都可能因缺少证据而跳过（没 evt、没 mission.log），**跳过
    不等于通过**：检查项只在有证据时才出现。

    Args:
        laydown: 部署结构，取请求时长。
        mission: 上一次 mission.exe 的结果摘要。
        summary: evt 聚合结果；没有 evt 时为 None。

    Returns:
        追加到验收列表的检查项。
    """
    checks: list[dict] = []
    if not mission.get("ok"):
        # 引擎本身失败时报错与修复已由其他检查覆盖，这里不重复判失败
        return checks

    # 1. 空转：evt 存在但一条事件都没有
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

    # 2. 时长截断：请求 120 s、实际只跑 30 s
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

    # 3. 环境错误：无 file:line 的报错不是想定缺陷，只留痕不判失败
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


def new_run_id(prefix: str = "laydown") -> str:
    """生成按时间排序且不重复的运行标识。

    Args:
        prefix: 运行目录前缀，默认 `laydown`；蓝图链路传 `blueprint`。
    """
    return f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}"


def _warnings_of(checks: list[dict]) -> list[dict]:
    """把检查项里的 `severity=warning` 抽成 manifest 级告警。

    Args:
        checks: 已汇总的检查项。

    Returns:
        形如 `{name, code, detail}` 的告警列表；没有告警时为空列表。
    """
    return [
        {
            "name": item.get("name", ""),
            "code": item.get("code", ""),
            "detail": item.get("detail", ""),
        }
        for item in checks
        if item.get("severity") == "warning"
    ]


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
    """能力边界检查：把命中的项拼成一条失败检查。

    Args:
        capability: 扫描结果。
        items: 只报这个子集；不传时用全部命中项。
        name: 检查项名称。软拦单独叫「能力边界（软拦）」，便于和硬拦区分。

    Returns:
        检查项；没有对应项时为 None。
    """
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
        # 软拦同样保留工程，但结论只能是 unsupported：编制被摊平成若干平台，
        # 态势能看，兵力关系不成立，不能算通过
        check = _capability_check(capability, soft_unsupported, "能力边界（软拦）")
        if check:
            attempt["checks"].append(check)
            attempt["passed"] = False


def _files_text(files: dict[str, str]) -> str:
    """把工程全部文件按写入顺序拼起来，供契约检查读取声明。

    `evaluate` 检查的是“工程里有没有 end_time / 阵营 / 平台实例”，单文件链路
    只有 main.txt，蓝图链路还要把 globals 与组件文件一起给它——否则拆分之后
    的声明就“看不见”了。按 dict 插入顺序拼接，结果确定。

    Args:
        files: 文件名到内容的映射。

    Returns:
        合并后的工程文本。
    """
    return "\n".join(files.values())


def _static_precheck_base(laydown: Laydown, render_fn=None) -> list[str]:
    """底座毫秒级静态预检（IR + 内置类型 + 构件），不运行 mission.exe。"""
    files = (render_fn or render)(laydown)
    ir_errors = validate_ir(files.ir) if hasattr(files, "ir") else []
    return (
        ir_errors
        + check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_instance_components(files)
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
) -> tuple[ResidualAudit | None, str, str, str]:
    """Stage B 三级行为漏斗：L1 受控宏 → L2 9×16 原子积木 → L3 RAG 自由脚本。

    Returns:
        `(behavior_residual, behavior_error, l3_fragment, attempted_layer)`
    """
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

    # 外部直接传入预填 behaviors 时，按是否含 macro_key 区分 L1 / L2
    if laydown.behaviors:
        is_l1 = any(rule.macro_key is not None for rule in laydown.behaviors)
        return None, "", "", ("L1_macro" if is_l1 else "L2_atomic")

    # L1：受控战术宏
    if requirement_spec.controlled_tactics or has_controlled_behavior(requirement):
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
                frag, l3_err = generate_behavior(requirement, laydown)
                if frag:
                    laydown.behaviors = []
                    laydown.unmapped_behaviors = []
                    return behavior_residual, "", frag, "L3_free"
                return behavior_residual, l1_err or l3_err, "", "L1_macro"
            return behavior_residual, l1_err, "", "L1_macro"
        if not with_behavior:
            return behavior_residual, behavior_error, "", "L1_macro"

    # L2：原子积木组合（仅在明确请求行为模式且存在未映射行为需求时触发）
    if with_behavior and legacy_residual:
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

        # L3：RAG 范例 + 槽位约束自由脚本
        frag, l3_err = generate_behavior(requirement, laydown)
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
    # 合入 behavior.txt 后 mission.exe 报错或行为检查失败，优先走行为修复与懒回退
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
    """跑一次“渲染 → 静态检查 → mission → 验收”，产物写进 `run_dir`。

    Args:
        laydown: 本次尝试的部署结构。
        requirement: 用户原始需求。
        run_dir: 运行目录。
        with_behavior: 是否追加行为片段。
        render_fn: 渲染函数，默认 `render`；蓝图链路传它的三层渲染器。签名
            与 `render` 一致，返回文件名到内容的映射。
        check_patch: 检查项后处理钩子，接收 checks 列表并返回新列表；蓝图链路
            用它把“客户组件接管后不再成立的数值检查”降级为说明项。

    Returns:
        含 `files` / `behavior` / `mission` / `checks` / `evidence` /
        `contract` / `passed` 的结果字典。
    """
    compiled = (
        compile_behaviors(laydown)
        if override_fragment is None
        and (laydown.behaviors or any(p.altitude_profile for p in laydown.platforms))
        else None
    )
    compiler_errors = ([behavior_error] if behavior_error else []) + (
        compiled.errors if compiled is not None else []
    )
    files = (render_fn or render)(laydown)
    # 验收与火力判定都要用换算后的绝对坐标，算一次复用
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
    if override_fragment is not None:
        fragment = override_fragment
        layer_tag = behavior_layer_hint or "L3_free"
        mode_tag = "controlled" if layer_tag == "L1_macro" else ("atomic" if layer_tag == "L2_atomic" else "legacy")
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
        behavior = {"mode": "controlled", "layer": "L1_macro", "error": "；".join(compiler_errors) or "未生成行为"}
    elif legacy_channel:
        if not behavior_error:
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
    for name, text in files.items():
        path = run_dir / name
        # 蓝图链路会把组件放到 components/ 下，父目录必须先建出来
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    from afsim_lg.laydown.terrain import (
        needs_low_alt_terrain,
        plan_terrain_spec,
        write_terrain_files,
    )

    if needs_low_alt_terrain(laydown):
        write_terrain_files(plan_terrain_spec(laydown, routes), run_dir)

    ir_errors = validate_ir(files.ir) if hasattr(files, "ir") else []
    static_errors = (
        ir_errors
        + check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_instance_components(files)
    )
    mission: dict = {"ok": False, "errors": static_errors + compiler_errors}
    mission_output = ""
    if not static_errors and not compiler_errors:
        result = run_mission(run_dir, timeout_sec=300)
        mission_output = result.output
        mission = {
            "ok": result.ok,
            "exit_code": result.exit_code,
            "elapsed_sec": round(result.elapsed_sec, 3),
            "errors": result.errors,
            # 环境错误不参与修复提示词，否则模型会去改本来正确的想定
            "environment_errors": result.environment_errors,
            "link_warnings": extract_link_warnings(result.output),
            "timed_out": result.timed_out,
            "sim_end_sec": result.sim_end_sec,
        }
        (run_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")

    evt_path = find_evt(run_dir)
    summary = parse_evt(evt_path) if evt_path else None
    contract = _contract_of(laydown)
    checks, evidence = evaluate(contract, _files_text(files), summary)
    # 卫星与空中机动都依赖周期性遥测；evt 本身没有连续轨迹事件
    evidence["orbit_samples"] = parse_orbit_states(mission_output)
    evidence["air_samples"] = parse_air_states(mission_output)
    if compiled is not None and not compiled.errors and not compiler_errors:
        checks += evaluate_behaviors(
            laydown,
            summary,
            _files_text(files),
            evidence.get("air_samples"),
            mission_output,
        )
    checks += evaluate_iads_chain(laydown, summary)
    # 动态保持 AER 验收独立于行为编译：纯部署态（compiled=None）同样必须裁决
    holding_check = _formation_holding_check(laydown, evidence.get("air_samples"))
    if holding_check is not None:
        checks.append(holding_check)
    checks += _function_checks(laydown, evidence, routes, requirement)
    checks += _seeker_checks(laydown, summary)
    # 逐段检查都通过、链路却可能是断的：这里按同一阵营把四段串起来验收
    checks += _chain_checks(laydown, evidence, routes, requirement)
    checks += _physical_checks(laydown, routes)
    checks += _effect_checks(requirement, laydown, evidence)
    if get_settings().checks_mode == "legacy":
        checks += legacy_requirement_checks._requirement_checks(requirement, laydown)
        checks += legacy_requirement_checks._equipment_checks(requirement, laydown)
        checks += legacy_geometry_checks._geometry_checks(requirement, laydown, routes)
        if compiled is None and not omit_behavior:
            checks += legacy_sequence_checks._sequence_checks(requirement, summary, laydown)
        checks += legacy_requirement_checks._speed_event_checks(requirement, laydown)
    else:
        if requirement_spec is None:
            raise ValueError("Spec 验收必须由 deploy 传入唯一 RequirementSpec")
        checks += _requirement_checks(requirement_spec, laydown)
        checks += _equipment_checks(requirement_spec, laydown)
        checks += _geometry_checks(requirement_spec, laydown, routes)
        if compiled is None and not omit_behavior:
            checks += _sequence_checks(requirement_spec, summary, laydown)
        checks += _speed_event_checks(requirement_spec, laydown)
    # 链接告警不阻塞引擎，但会让传感/通信静默失效，必须当成验收项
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
        if compiled is None:
            if get_settings().checks_mode == "legacy":
                checks += legacy_sequence_checks._behavior_checks(
                    fragment, files["main.txt"], evidence, requirement
                )
            else:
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


def _contract_of(laydown: Laydown) -> ScenarioContract:
    """从部署态事实源派生验收契约。"""
    return ScenarioContract.from_laydown(laydown)


def _laydown_summary(laydown: Laydown) -> dict:
    return {"schema_version": laydown.schema_version, **laydown.entity_summary()}


def _spec_failure_report(
    requirement: str,
    run_id: str,
    run_dir,
    error: str,
    *,
    chain: str,
    meta: dict | None,
    mode: str = "laydown",
    output_format: str = "single",
    fallback_to_laydown: bool = True,
) -> dict:
    """需求事实抽取失败时显式终止，不拿空 Spec 或原文继续部署。"""
    check = _check("需求事实抽取", False, error)
    report = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "requirement": requirement,
        "chain": chain,
        "mode": mode,
        "format": output_format,
        "fallback_to_laydown": bool(fallback_to_laydown),
        "deliverable": False,
        "behavior_layer": "none",
        "degradations": [],
        "error_code": "SPEC_EXTRACTION_FAILED",
        "status": "failed",
        "fail": 1,
        "fail_reason": error,
        "default_fallbacks": [],
        "parse_error": "",
        "laydown": Laydown(scenario=requirement.strip()[:100]).model_dump(),
        "laydown_summary": {
            "schema_version": SCHEMA_VERSION, "groups": 0, "networks": 0,
            "areas": 0, "missions": 0,
        },
        "decisions": {"version": 1, "passes": []},
        "behavior": {},
        "contract": {},
        "mission": {"ok": False, "errors": [f"需求事实抽取失败：{error}"]},
        "checks": annotate_checks([check]),
        "issues": [
            issue.as_dict()
            for issue in issues_from_attempt({"checks": [check], "mission": {"ok": False, "errors": []}})
        ],
        "evidence": {},
        "repairs": [],
        "attempts": 0,
        "capabilities": {},
        "run_dir": str(run_dir),
        **(meta if meta is not None else {}),
    }
    (run_dir / "requirement_spec.error.txt").write_text(error, encoding="utf-8")
    (run_dir / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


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
        fallback_to_laydown: `tactic` 模式下行为失败时是否允许保底回退纯态势。

    Returns:
        含状态、部署结构、检查项与证据的摘要字典。
    """
    settings = get_settings()
    if settings.requirement_spec_mode not in {"off", "shadow"}:
        raise ValueError(f"未知 AFSIM_REQUIREMENT_SPEC：{settings.requirement_spec_mode}")
    if settings.checks_mode not in {"spec", "legacy"}:
        raise ValueError(f"未知 AFSIM_CHECKS：{settings.checks_mode}")
    if mode is not None and mode not in {"laydown", "tactic"}:
        raise ValueError(f"未知 mode：{mode}")
    if output_format is not None and output_format not in {"single", "blueprint"}:
        raise ValueError(f"未知 output_format：{output_format}")
    effective_format = output_format or ("blueprint" if chain == "blueprint" else "single")
    customer_text = str(customer_path).strip() if customer_path is not None else ""
    if customer_text and effective_format != "blueprint":
        raise ValueError("customer_path 仅在 output_format='blueprint' 时有效")

    extra = meta if meta is not None else {}
    if effective_format == "blueprint" and render_fn is None:
        from afsim_lg.blueprint import BlueprintRenderer, _patch_checks
        from afsim_lg.blueprint.customer import load as load_customer
        from afsim_lg.blueprint.customer import preflight as preflight_customer

        root_path = Path(root) if root is not None else settings.project_root
        if customer_text:
            resolved_customer = Path(customer_text)
            if not resolved_customer.is_absolute():
                resolved_customer = root_path / resolved_customer
            overrides = load_customer(resolved_customer)
        else:
            overrides = {}
        problems = preflight_customer(overrides, root_path)
        if problems:
            raise ValueError("；".join(problems))
        render_fn = BlueprintRenderer(overrides, extra, root_path)
        if check_patch is None:
            check_patch = lambda checks: _patch_checks(checks, overrides)
        if chain == "laydown":
            chain = "blueprint"

    run_id = run_id or new_run_id("blueprint" if effective_format == "blueprint" else chain)
    run_dir = settings.runs_dir / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    omit_behavior = mode == "laydown"
    if omit_behavior:
        with_behavior = False
    elif mode == "tactic":
        with_behavior = True
    effective_mode = mode if mode is not None else ("tactic" if with_behavior else "laydown")
    spec_summary_field: dict = {}
    behavior: dict = {}

    if mode is not None and not requirement.strip():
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
        empty_check = _check("输入校验", False, "输入想定文本为空")
        report = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "mode": effective_mode,
            "format": effective_format,
            "fallback_to_laydown": bool(fallback_to_laydown),
            "deliverable": False,
            "behavior_layer": "none",
            "degradations": [],
            "error_code": "EMPTY_INPUT",
            "status": "failed",
            "fail": 1,
            "fail_reason": "输入想定文本为空，无法提取部署实体",
            "default_fallbacks": [],
            "parse_error": "",
            "laydown": empty_laydown.model_dump(),
            "laydown_summary": _laydown_summary(empty_laydown),
            "decisions": _decisions(empty_laydown),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": ["输入想定文本为空"]},
            "checks": annotate_checks([empty_check]),
            "issues": [
                issue.as_dict()
                for issue in issues_from_attempt(
                    {"checks": [empty_check], "mission": {"ok": False, "errors": []}}
                )
            ],
            "evidence": {},
            "repairs": [],
            "attempts": 0,
            "capabilities": empty_cap.as_dict(),
            "run_dir": str(run_dir),
            **extra,
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report

    capability_spec = RequirementSpec(
        raw=requirement,
        capability_flags=extract_capability_flags(requirement),
    )
    capability = scan(capability_spec)
    (run_dir / "capabilities.json").write_text(
        json.dumps(capability.as_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    hard_unsupported = capability.hard
    soft_unsupported = capability.soft

    if hard_unsupported:
        # 能力硬拦先于 Spec 抽取：空间站等边界外需求可能没有可抽取单位，
        # 但报告必须保留 unsupported 理由，不能被“需求事实抽取失败”覆盖。
        detail = capability.detail(hard_unsupported)
        laydown = Laydown(scenario=requirement.strip()[:100])
        (run_dir / "laydown.json").write_text(
            laydown.model_dump_json(indent=1), encoding="utf-8"
        )
        _write_decisions(run_dir, laydown)
        report = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "mode": effective_mode,
            "format": effective_format,
            "fallback_to_laydown": bool(fallback_to_laydown),
            "deliverable": False,
            "behavior_layer": "none",
            "degradations": [],
            "error_code": "CAPABILITY_HARD_UNSUPPORTED",
            "status": "unsupported" if mode is not None else "failed",
            "fail": 1,
            "fail_reason": f"能力边界不支持：{detail}",
            "default_fallbacks": [],
            "parse_error": "",
            "laydown": laydown.model_dump(),
            "laydown_summary": _laydown_summary(laydown),
            "decisions": _decisions(laydown),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [f"能力边界不支持：{detail}"]},
            "checks": annotate_checks([_check("能力边界", False, detail)]),
            "issues": [
                issue.as_dict()
                for issue in issues_from_attempt(
                    {
                        "checks": [_check("能力边界", False, detail)],
                        "mission": {"ok": False, "errors": []},
                    }
                )
            ],
            "evidence": {},
            "repairs": [],
            "attempts": 0,
            "capabilities": capability.as_dict(),
            "run_dir": str(run_dir),
            **extra,
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report

    # 非硬拦需求每次 deploy 只抽取一次 Spec，并让全链路复用。
    try:
        requirement_spec, spec_error = extract_requirement_spec(requirement)
    except Exception as exc:  # noqa: BLE001 - 抽取异常转成显式失败报告
        return _spec_failure_report(
            requirement,
            run_id,
            run_dir,
            f"{type(exc).__name__}: {exc}",
            chain=chain,
            meta=extra,
            mode=effective_mode,
            output_format=effective_format,
            fallback_to_laydown=fallback_to_laydown,
        )
    if spec_error:
        return _spec_failure_report(
            requirement,
            run_id,
            run_dir,
            spec_error,
            chain=chain,
            meta=extra,
            mode=effective_mode,
            output_format=effective_format,
            fallback_to_laydown=fallback_to_laydown,
        )

    capability = scan(requirement_spec)
    legacy_residual = [
        fact for fact in requirement_spec.residual if fact.kind == "behavior"
    ]
    legacy_fallback = (
        with_behavior and not requirement_spec.controlled_tactics and bool(legacy_residual)
    )
    (run_dir / "capabilities.json").write_text(
        json.dumps(capability.as_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    soft_unsupported = capability.soft
    if settings.requirement_spec_mode == "shadow":
        try:
            spec_summary_field = {"requirement_spec_summary": requirement_spec.summary()}
            write_requirement_spec(requirement_spec, run_dir / "requirement_spec.json")
        except Exception as exc:  # noqa: BLE001 - 影子写盘失败不能阻断主线
            try:
                (run_dir / "requirement_spec.error.txt").write_text(
                    f"{type(exc).__name__}: {exc}", encoding="utf-8"
                )
            except OSError:
                pass

    laydown, parse_error = parse_laydown(requirement, spec=requirement_spec)
    if (
        mode in {"laydown", "tactic"}
        and parse_error
        and not laydown.platforms
        and not soft_unsupported
    ):
        from afsim_lg.domain.rules.geometry import _complete_declared_units_spec
        from afsim_lg.domain.rules.quantities import _apply_declared_counts_spec
        from afsim_lg.laydown.fallback_synth import synthesize_laydown

        synth, _ = synthesize_laydown(requirement, requirement_spec)
        if synth is not None:
            _complete_declared_units_spec(synth, requirement_spec)
            _apply_declared_counts_spec(synth, requirement_spec)
            if not _semantic_problem(synth, requirement, spec=requirement_spec):
                _normalize(synth, requirement_spec)
                laydown, parse_error = synth, ""
    (run_dir / "laydown.json").write_text(
        laydown.model_dump_json(indent=1), encoding="utf-8"
    )
    _write_decisions(run_dir, laydown)
    if parse_error:
        (run_dir / "laydown_error.txt").write_text(parse_error, encoding="utf-8")

    if parse_error and not laydown.platforms and not soft_unsupported:
        # 解析彻底失败时不要拿空工程去跑，直接如实报错。
        # 软拦例外：需求本身就是不支持的编制，空工程正是“降级产物”，
        # 该继续走到渲染，让报告带 status=unsupported 而不是 failed。
        report = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "mode": effective_mode,
            "format": effective_format,
            "fallback_to_laydown": bool(fallback_to_laydown),
            "deliverable": False,
            "behavior_layer": "none",
            "degradations": [],
            "error_code": "PARSE_FAILED",
            "status": "failed",
            "fail": 1,
            "fail_reason": parse_error,
            "default_fallbacks": [],
            "parse_error": parse_error,
            "laydown": laydown.model_dump(),
            "laydown_summary": _laydown_summary(laydown),
            "decisions": _decisions(laydown),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [parse_error]},
            "checks": [],
            "issues": [],
            "evidence": {},
            "repairs": [],
            "attempts": 0,
            "capabilities": capability.as_dict(),
            "run_dir": str(run_dir),
            **spec_summary_field,
            **extra,
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report

    degradations: list[dict] = degradations_from_laydown(laydown)
    base_laydown = laydown.model_copy(deep=True)
    if omit_behavior:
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
    if not parse_error and not omit_behavior and with_behavior and not soft_unsupported:
        base_static_errors = _static_precheck_base(base_laydown, render_fn)

    behavior_residual, behavior_error, l3_fragment, attempted_layer = (
        _prepare_stage_b(
            requirement,
            laydown,
            requirement_spec,
            with_behavior=with_behavior,
            omit_behavior=omit_behavior,
            base_static_errors=base_static_errors,
        )
        if not parse_error and not omit_behavior
        else (None, "", "", "none")
    )
    (run_dir / "laydown.json").write_text(
        laydown.model_dump_json(indent=1), encoding="utf-8"
    )
    _write_decisions(run_dir, laydown)

    attempt_kwargs: dict = {"omit_behavior": True} if omit_behavior else {}
    if l3_fragment:
        attempt_kwargs["override_fragment"] = l3_fragment
        attempt_kwargs["behavior_layer_hint"] = attempted_layer
    elif attempted_layer != "none":
        attempt_kwargs["behavior_layer_hint"] = attempted_layer
    attempt = _attempt(
        laydown,
        requirement,
        run_dir,
        with_behavior,
        render_fn,
        check_patch,
        behavior_error,
        requirement_spec,
        spec_error,
        **attempt_kwargs,
    )
    if legacy_fallback and not omit_behavior and behavior_residual is not None and not laydown.behaviors:
        attempt["behavior"]["resolution"] = "approximated"
        attempt["behavior"]["unmapped"] = [
            clause.as_dict() for clause in behavior_residual.unmapped
        ]
    _apply_capability_checks(attempt, capability, soft_unsupported)
    behavior_active = (
        not omit_behavior
        and (attempted_layer != "none" or bool(attempt.get("behavior")) or bool(laydown.behaviors))
    )
    repairs: list[dict] = []
    failure_source = ""
    fallback_triggered = False
    strict_behavior_failed = False

    if not soft_unsupported and not spec_error and not parse_error and not attempt["passed"]:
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
            repair_base.behaviors = []
            repair_base.unmapped_behaviors = []
            for round_no in range(1, BEHAVIOR_REPAIR_BUDGET + 1):
                if attempt["passed"]:
                    break
                brief = _failure_brief(attempt)
                fixed_frag, beh_rep_err = repair_behavior(
                    requirement, repair_base, current_fragment, brief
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
                (run_dir / f"behavior.attempt{round_no}.txt").write_text(
                    current_fragment, encoding="utf-8"
                )
                current_fragment = fixed_frag
                # 专属修复不动底座，基于 repair_base（保留前置槽位且无旧 IR）重新渲染干净 main.txt 并合入修复片段
                laydown = repair_base.model_copy(deep=True)
                attempt = _attempt(
                    laydown,
                    requirement,
                    run_dir,
                    with_behavior,
                    render_fn,
                    check_patch,
                    "",
                    requirement_spec,
                    spec_error,
                    override_fragment=fixed_frag,
                    behavior_layer_hint=attempted_layer if attempted_layer != "none" else "L3_free",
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
                if fallback_to_laydown and mode == "tactic":
                    fallback_triggered = True
                    _clear_behavior_artifacts(run_dir)
                    laydown = base_laydown.model_copy(deep=True)
                    (run_dir / "laydown.json").write_text(
                        laydown.model_dump_json(indent=1), encoding="utf-8"
                    )
                    _write_decisions(run_dir, laydown)
                    attempt = _attempt(
                        laydown,
                        requirement,
                        run_dir,
                        False,
                        render_fn,
                        check_patch,
                        "",
                        requirement_spec,
                        spec_error,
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
            # 底座错误：走原有 Laydown 结构修复循环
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
                    fixed, repair_error, patch = _repair_laydown(
                        requirement, laydown, brief, issues=issues, spec=requirement_spec
                    )
                except (LLMError, httpx.HTTPError, TimeoutError, ConnectionError, OSError) as exc:
                    fixed, repair_error, patch = (
                        None,
                        f"修复模型不可用：{type(exc).__name__}: {exc}",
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
                behavior_residual, behavior_error, l3_fragment, attempted_layer = (
                    _prepare_stage_b(
                        requirement,
                        laydown,
                        requirement_spec,
                        with_behavior=with_behavior,
                        omit_behavior=omit_behavior,
                    )
                    if not omit_behavior
                    else (None, "", "", "none")
                )
                (run_dir / "laydown.json").write_text(
                    laydown.model_dump_json(indent=1), encoding="utf-8"
                )
                _write_decisions(run_dir, laydown)
                round_kwargs = {"omit_behavior": True} if omit_behavior else {}
                if l3_fragment:
                    round_kwargs["override_fragment"] = l3_fragment
                    round_kwargs["behavior_layer_hint"] = attempted_layer
                elif attempted_layer != "none":
                    round_kwargs["behavior_layer_hint"] = attempted_layer
                attempt = _attempt(
                    laydown,
                    requirement,
                    run_dir,
                    with_behavior,
                    render_fn,
                    check_patch,
                    behavior_error,
                    requirement_spec,
                    spec_error,
                    **round_kwargs,
                )
                if legacy_fallback and not omit_behavior and behavior_residual is not None and not laydown.behaviors:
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

    mission_ok = bool(attempt["mission"].get("ok"))
    passed = not parse_error and attempt["passed"]
    deliverable = bool(passed and not soft_unsupported and mission_ok)
    behavior_layer = (
        "degraded"
        if fallback_triggered
        else _infer_behavior_layer(attempt)
    )
    final_mode = (
        mode if mode is not None else ("tactic" if behavior_layer != "none" else "laydown")
    )
    if soft_unsupported:
        # 软拦的工程照常产出，但结论必须如实记 unsupported；这是唯一一个
        # status 与 mission 可以不一致的状态：mission 跑通只说明语法成立
        status = "unsupported"
    elif mode is not None:
        if deliverable and (degradations or capability.approximated):
            status = "degraded"
        elif deliverable:
            status = "passed"
        else:
            status = "failed"
    elif passed and capability.approximated:
        # 兼容未传 mode 时的历史调用口径：存在能力近似时记为 approximated
        status = "approximated"
    else:
        status = "passed" if passed else "failed"
    fail_code, fail_reason = _fail_summary(
        status,
        attempt["checks"],
        fallbacks,
        parse_error or behavior_error,
    )
    report = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "requirement": requirement,
        "chain": chain,
        "mode": final_mode,
        "format": effective_format,
        "fallback_to_laydown": bool(fallback_to_laydown),
        "deliverable": deliverable,
        "behavior_layer": behavior_layer,
        "degradations": degradations,
        **(
            {"error_code": "ENVIRONMENT_ERROR"}
            if not deliverable and failure_source == "environment"
            else (
                {"error_code": "BEHAVIOR_STRICT_FAILED"}
                if not deliverable and strict_behavior_failed
                else {}
            )
        ),
        "status": status,
        "fail": fail_code,
        "fail_reason": fail_reason,
        "default_fallbacks": fallbacks,
        "parse_error": parse_error,
        "laydown": laydown.model_dump(),
        "laydown_summary": _laydown_summary(laydown),
        "decisions": _decisions(laydown),
        "behavior": attempt["behavior"],
        "behavior_residual": (
            behavior_residual.as_dict()
            if behavior_residual is not None
            else {"clauses": [], "unmapped": 0}
        ),
        "contract": attempt["contract"].model_dump(),
        "mission": attempt["mission"],
        "checks": attempt["checks"],
        # 显式告警不阻断通过，但必须进 manifest 供 GUI/CLI/回归统计读取
        "warnings": _warnings_of(attempt["checks"]),
        "issues": [issue.as_dict() for issue in issues_from_attempt(attempt)],
        "evidence": attempt["evidence"],
        "repairs": repairs,
        "attempts": 1 + sum(1 for item in repairs if item["status"] == "retried"),
        "capabilities": capability.as_dict(),
        "run_dir": str(run_dir),
        **spec_summary_field,
        **extra,
    }
    _write_decisions(run_dir, laydown)
    (run_dir / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report
