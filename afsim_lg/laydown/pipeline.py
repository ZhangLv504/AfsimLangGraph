"""显式归一化管线：顺序契约、执行留痕与幂等审计。"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Literal

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.rules.equipment import (
    _apply_fire_equipment,
    _apply_indirect_range,
    _apply_models,
    _apply_negations,
    _apply_roles,
    _apply_weapon_params,
    _prune_equipment,
    _resolve_arm_mix,
    _resolve_indirect_mix,
    _resolve_tbm_mix,
)
from afsim_lg.domain.rules.geometry import (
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
    _clean_routes,
    _fill_missing_positions,
    _normalize_headings,
    _nudge_route_off_land,
    _prune_heading,
    _separate_coincident,
    _shift_scenario_to_water,
)
from afsim_lg.domain.rules.organization import _apply_organization
from afsim_lg.domain.rules.orbit import _apply_orbits
from afsim_lg.domain.rules.quantities import (
    _apply_commander_hint_spec,
    _apply_declared_counts_spec,
    _apply_declared_sides_spec,
    _weapon_range_from_spec,
)
from afsim_lg.domain.rules.timing import _apply_speed, _apply_speed_events, _apply_waves
from afsim_lg.laydown.schema import Laydown

PassKind = Literal["IDENTITY", "FIELD", "STRUCT"]
DecisionKind = Literal["IDENTITY", "FIELD", "STRUCT", "ANALYSIS"]


@dataclass(frozen=True)
class Pass:
    name: str
    kind: PassKind
    reads: frozenset[str]
    writes: frozenset[str]
    run: Callable[[Laydown, RequirementSpec], None]
    after: tuple[str, ...] = ()


@dataclass(frozen=True)
class DecisionEntry:
    name: str
    kind: DecisionKind
    changed_paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "changed_paths": list(self.changed_paths),
            "notes": list(self.notes),
        }


@dataclass
class DecisionLog:
    entries: list[DecisionEntry] = field(default_factory=list)

    def record(self, before: dict, after: dict, pass_: Pass) -> None:
        before_notes = Counter(before.get("auto_notes") or [])
        after_notes = Counter(after.get("auto_notes") or [])
        added_notes = tuple((after_notes - before_notes).elements())
        self.entries.append(
            DecisionEntry(
                name=pass_.name,
                kind=pass_.kind,
                changed_paths=tuple(_changed_paths(before, after)),
                notes=added_notes,
            )
        )

    def record_note(self, name: str, note: str) -> None:
        self.entries.append(DecisionEntry(name=name, kind="ANALYSIS", notes=(note,)))

    def as_dict(self) -> dict:
        return {"version": 1, "passes": [entry.as_dict() for entry in self.entries]}


def _changed_paths(before, after, path: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        changed: list[str] = []
        for key in sorted(set(before) | set(after)):
            if key == "auto_notes":
                continue
            child = f"{path}.{key}" if path else key
            if key not in before or key not in after:
                changed.append(child)
            else:
                changed.extend(_changed_paths(before[key], after[key], child))
        return changed
    if isinstance(before, list) and isinstance(after, list):
        changed = []
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before) or index >= len(after):
                changed.append(child)
            else:
                changed.extend(_changed_paths(before[index], after[index], child))
        return changed
    if isinstance(before, float) and isinstance(after, float):
        if not math.isclose(before, after, rel_tol=0.0, abs_tol=1e-6):
            return [path]
        return []
    return [] if before == after else [path]


def _stabilize_notes(laydown: Laydown, before_notes: list[str]) -> None:
    """第二次执行时不重复追加旧 note；同轮新增的重复 note 仍原样保留。"""
    existing = Counter(before_notes)
    remaining = existing.copy()
    kept: list[str] = []
    for note in laydown.auto_notes:
        if existing[note] == 0:
            kept.append(note)
        elif remaining[note] > 0:
            remaining[note] -= 1
            kept.append(note)
    laydown.auto_notes[:] = kept


def _run_speed(laydown: Laydown, spec: RequirementSpec) -> None:
    # 临时适配器：timing 的原文函数仍采用 (requirement, laydown) 顺序。
    _apply_speed(spec.raw, laydown)


def _run_indirect_range(laydown: Laydown, spec: RequirementSpec) -> None:
    # 射程已迁移；装备落地函数仍是原文签名，由本适配器隔离。
    _apply_indirect_range(laydown, _weapon_range_from_spec(spec))


def _tactic_side(requirement: str, index: int) -> str | None:
    """取战术短语之前最近声明的阵营；没有明确阵营时不猜。"""
    prefix = requirement[:index]
    matches = list(re.finditer(r"(红方|蓝方|绿方|白方)", prefix))
    if not matches:
        return None
    return {
        "红方": "red",
        "蓝方": "blue",
        "绿方": "green",
        "白方": "white",
    }[matches[-1].group(1)]


def _apply_tactics(laydown: Laydown, requirement: str) -> None:
    """Stage 1 的确定性战术归一化：只补槽位与高度剖面，不生成行为规则。"""
    for platform in laydown.platforms:
        if platform.domain != "air" or platform.count != 2 or platform.member_roles:
            continue
        role_match = re.search(r"(长机|僚机)", requirement)
        if role_match and _tactic_side(requirement, role_match.start()) == platform.side:
            platform.member_roles = ["leader", "wingman"]
            note = f"{platform.name} 双机槽位归一化为 leader/wingman"
            if note not in laydown.auto_notes:
                laydown.auto_notes.append(note)

    low = re.search(r"(低空突防|超低空突防|低空渗透)", requirement)
    explicit_altitude = re.search(
        r"(?:高度|altitude)\s*(?:为|是)?\s*\d+(?:\.\d+)?\s*(?:米|m)\b",
        requirement,
        re.IGNORECASE,
    )
    if not low or explicit_altitude:
        return
    side = _tactic_side(requirement, low.start())
    if side is None:
        return
    for platform in laydown.platforms:
        if platform.domain != "air" or platform.side != side:
            continue
        platform.altitude_profile = "low"
        note = f"{platform.name} 低空突防按低空剖面近似（无 DTED）"
        if note not in laydown.auto_notes:
            laydown.auto_notes.append(note)


def _raw_adapter(
    run: Callable[[Laydown, str], None],
) -> Callable[[Laydown, RequirementSpec], None]:
    """临时桥接尚未迁移的原文规则；R3.7 删除，业务函数本身不改。"""
    def wrapped(laydown: Laydown, spec: RequirementSpec) -> None:
        run(laydown, spec.raw)

    return wrapped


def _run_tactics(laydown: Laydown, spec: RequirementSpec) -> None:
    _raw_adapter(_apply_tactics)(laydown, spec)


def _layout_only(run: Callable[[Laydown], None]) -> Callable[[Laydown, RequirementSpec], None]:
    def wrapped(laydown: Laydown, spec: RequirementSpec) -> None:
        run(laydown)

    return wrapped


def _pass(
    name: str,
    kind: PassKind,
    run: Callable[[Laydown, RequirementSpec], None],
    *,
    reads: tuple[str, ...] = ("spec.raw",),
    writes: tuple[str, ...] = (),
    after: tuple[str, ...] = (),
) -> Pass:
    return Pass(name, kind, frozenset(reads), frozenset(writes), run, after)


PASSES: dict[str, Pass] = {
    "apply_models": _pass(
        "apply_models", "IDENTITY", _raw_adapter(_apply_models),
        reads=("spec.raw", "platforms"),
        writes=("role", "model", "domain", "equipment", "route"),
    ),
    "apply_organization": _pass(
        "apply_organization", "STRUCT", _raw_adapter(_apply_organization),
        writes=("platforms", "count", "organization"),
        after=("apply_models",),
    ),
    "apply_declared_counts": _pass(
        "apply_declared_counts", "FIELD", _apply_declared_counts_spec,
        reads=("spec.units", "spec.organization"),
        writes=("count",), after=("apply_organization",),
    ),
    "apply_roles": _pass(
        "apply_roles", "FIELD", _layout_only(_apply_roles),
        reads=("spec.raw", "role", "model", "route"),
        writes=("role", "domain", "equipment", "route"),
        after=("apply_models", "apply_organization"),
    ),
    "apply_declared_sides": _pass(
        "apply_declared_sides", "FIELD", _apply_declared_sides_spec,
        reads=("spec.units", "spec.sides"), writes=("side",), after=("apply_roles",),
    ),
    "apply_commander_hint": _pass(
        "apply_commander_hint", "FIELD", _apply_commander_hint_spec,
        reads=("spec.units",),
        writes=("commander",), after=("apply_declared_sides",),
    ),
    "fill_missing_positions": _pass(
        "fill_missing_positions", "FIELD", _raw_adapter(_fill_missing_positions),
        writes=("route",), after=("apply_roles",),
    ),
    "apply_orbits": _pass(
        "apply_orbits", "FIELD", _raw_adapter(_apply_orbits),
        writes=("route", "orbit"), after=("fill_missing_positions",),
    ),
    "apply_declared_positions": _pass(
        "apply_declared_positions", "FIELD", _raw_adapter(_apply_declared_positions),
        writes=("route", "relative"), after=("apply_orbits",),
    ),
    "prune_heading": _pass(
        "prune_heading", "FIELD", _raw_adapter(_prune_heading),
        writes=("heading", "route"), after=("apply_declared_positions",),
    ),
    "prune_equipment": _pass(
        "prune_equipment", "FIELD", _raw_adapter(_prune_equipment),
        reads=("role", "equipment"), writes=("equipment",),
        after=("apply_roles",),
    ),
    "resolve_indirect_mix": _pass(
        "resolve_indirect_mix", "FIELD", _layout_only(_resolve_indirect_mix),
        reads=("equipment",), writes=("equipment",), after=("prune_equipment",),
    ),
    "resolve_arm_mix": _pass(
        "resolve_arm_mix", "FIELD", _layout_only(_resolve_arm_mix),
        reads=("equipment",), writes=("equipment",), after=("prune_equipment",),
    ),
    "resolve_tbm_mix": _pass(
        "resolve_tbm_mix", "FIELD", _layout_only(_resolve_tbm_mix),
        reads=("equipment",), writes=("equipment",), after=("prune_equipment",),
    ),
    "apply_fire_equipment": _pass(
        "apply_fire_equipment", "FIELD", _raw_adapter(_apply_fire_equipment),
        reads=("equipment", "role", "domain"), writes=("equipment",),
        after=("resolve_indirect_mix", "resolve_arm_mix", "resolve_tbm_mix"),
    ),
    "apply_negations": _pass(
        "apply_negations", "FIELD", _raw_adapter(_apply_negations),
        reads=("equipment",), writes=("equipment",), after=("apply_fire_equipment",),
    ),
    "apply_waves": _pass(
        "apply_waves", "STRUCT", _raw_adapter(_apply_waves),
        writes=("platforms", "count", "waves"),
        after=("apply_declared_counts", "apply_negations"),
    ),
    "apply_weapon_params": _pass(
        "apply_weapon_params", "FIELD", _raw_adapter(_apply_weapon_params),
        reads=("equipment",), writes=("weapon",), after=("apply_fire_equipment",),
    ),
    "apply_formation_spacing": _pass(
        "apply_formation_spacing", "FIELD", _raw_adapter(_apply_formation_spacing),
        writes=("formation",), after=("apply_waves",),
    ),
    "clean_routes": _pass(
        "clean_routes", "FIELD", _layout_only(_clean_routes),
        reads=("route",), writes=("route",), after=("apply_formation_spacing",),
    ),
    "separate_coincident": _pass(
        "separate_coincident", "FIELD", _raw_adapter(_separate_coincident),
        reads=("route",), writes=("route",), after=("clean_routes",),
    ),
    "apply_requirement_geometry": _pass(
        "apply_requirement_geometry", "FIELD", _raw_adapter(_apply_requirement_geometry),
        reads=("route", "relative"), writes=("route", "relative"),
        after=("separate_coincident",),
    ),
    "avoid_formation_overlap": _pass(
        "avoid_formation_overlap", "FIELD", _raw_adapter(_avoid_formation_overlap),
        reads=("route", "formation"), writes=("route",),
        after=("apply_requirement_geometry",),
    ),
    "apply_engagement_geometry": _pass(
        "apply_engagement_geometry", "FIELD", _raw_adapter(_apply_engagement_geometry),
        reads=("route", "relative", "weapon"), writes=("route", "heading"),
        after=("avoid_formation_overlap",),
    ),
    "apply_ordinal_relative": _pass(
        "apply_ordinal_relative", "FIELD", _raw_adapter(_apply_ordinal_relative),
        reads=("route", "relative"), writes=("route", "relative"),
        after=("apply_engagement_geometry",),
    ),
    "apply_indirect_range": _pass(
        "apply_indirect_range", "FIELD", _run_indirect_range,
        reads=("spec.weapon_params", "route", "equipment"), writes=("weapon",),
        after=("apply_ordinal_relative",),
    ),
    "shift_scenario_to_water": _pass(
        "shift_scenario_to_water", "FIELD", _layout_only(_shift_scenario_to_water),
        reads=("route", "role"), writes=("route",), after=("apply_indirect_range",),
    ),
    "apply_explicit_heading": _pass(
        "apply_explicit_heading", "FIELD", _layout_only(_apply_explicit_heading),
        reads=("route", "heading"), writes=("heading",),
        after=("shift_scenario_to_water",),
    ),
    "normalize_headings": _pass(
        "normalize_headings", "FIELD", _raw_adapter(_normalize_headings),
        reads=("route", "heading"), writes=("heading",),
        after=("apply_explicit_heading",),
    ),
    "apply_turns": _pass(
        "apply_turns", "FIELD", _raw_adapter(_apply_turns),
        reads=("route", "heading"), writes=("route",),
        after=("normalize_headings",),
    ),
    "apply_patrol": _pass(
        "apply_patrol", "FIELD", _raw_adapter(_apply_patrol),
        reads=("route", "heading", "speed"), writes=("route",),
        after=("apply_turns",),
    ),
    "apply_detour": _pass(
        "apply_detour", "FIELD", _raw_adapter(_apply_detour),
        reads=("route", "heading"), writes=("route",), after=("apply_patrol",),
    ),
    "nudge_route_off_land": _pass(
        "nudge_route_off_land", "FIELD", _layout_only(_nudge_route_off_land),
        reads=("route", "role"), writes=("route",), after=("apply_detour",),
    ),
    "apply_speed": _pass(
        "apply_speed", "FIELD", _run_speed,
        reads=("spec.raw", "route", "speed"), writes=("speed",), after=("nudge_route_off_land",),
    ),
    "apply_speed_events": _pass(
        "apply_speed_events", "FIELD", _raw_adapter(_apply_speed_events),
        reads=("route", "speed"), writes=("route", "speed"),
        after=("apply_speed",),
    ),
    "apply_tactics": _pass(
        "apply_tactics", "FIELD", _run_tactics,
        reads=("spec.raw", "platforms"),
        writes=("member_roles", "altitude_profile"),
        after=("apply_speed_events",),
    ),
}

PIPELINE: tuple[str, ...] = tuple(PASSES)
SEED_FIELDS = frozenset(
    {
        "spec.raw", "spec.units", "spec.sides", "spec.organization",
        "spec.weapon_params", "platforms", "role", "model", "domain", "equipment",
        "count", "organization", "side", "commander", "route", "orbit",
        "heading", "relative", "formation", "weapon", "waves", "speed",
        "member_roles", "altitude_profile", "behaviors", "unmapped_behaviors",
    }
)


def validate_pipeline(passes: dict[str, Pass], seed_fields: set[str] | frozenset[str]) -> list[str]:
    issues: list[str] = []
    available = set(seed_fields)
    seen: list[str] = []
    non_identity_started = False
    for name, pass_ in passes.items():
        if pass_.kind != "IDENTITY":
            non_identity_started = True
        elif non_identity_started:
            issues.append(f"{name}: IDENTITY 必须全部前导")
        for dependency in pass_.after:
            if dependency not in seen:
                issues.append(f"{name}: after 依赖 {dependency} 不在更早位置")
        missing = sorted(pass_.reads - available)
        if missing:
            issues.append(f"{name}: reads 缺少更早 writer 或 seed：{'、'.join(missing)}")
        available.update(pass_.writes)
        seen.append(name)
    return issues


PIPELINE_ISSUES = validate_pipeline(PASSES, SEED_FIELDS)
if PIPELINE_ISSUES:
    raise RuntimeError("归一化管线契约无效：" + "；".join(PIPELINE_ISSUES))


def run_pass(laydown: Laydown, spec: RequirementSpec, pass_: Pass) -> DecisionEntry:
    before = laydown.model_dump()
    pass_.run(laydown, spec)
    _stabilize_notes(laydown, before.get("auto_notes") or [])
    after = laydown.model_dump()
    log = DecisionLog()
    log.record(before, after, pass_)
    return log.entries[0]


def run_pipeline(laydown: Laydown, spec: RequirementSpec) -> DecisionLog:
    log = DecisionLog()
    for name in PIPELINE:
        entry = run_pass(laydown, spec, PASSES[name])
        log.entries.append(entry)
    laydown._decision_log = log
    return log
