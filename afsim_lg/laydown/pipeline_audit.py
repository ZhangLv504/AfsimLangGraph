"""归一化管线只读审计：依赖表导出、静态检查、动态写覆盖与幂等验证。

遵循《长期架构设计与分阶段实施手册》§6.3：保持现有 40 个 Pass 声明顺序与
业务行为不变，补充只读依赖视图、多写提示与动态变更核对。
"""

from __future__ import annotations

import copy
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from afsim_lg.domain.requirement import RequirementSpec, extract_requirement_spec
from afsim_lg.laydown.pipeline import (
    PASSES,
    SEED_FIELDS,
    Pass,
    _changed_paths,
    run_pass,
    run_pipeline,
    validate_pipeline,
)
from afsim_lg.laydown.schema import _DOMAIN_DEFAULTS, Laydown

_ROOT = Path(__file__).resolve().parents[2]
_PLATFORM_PATH_RE = re.compile(r"^(platforms\[(\d+)\])(?:\.(.+))?$")
_ATTR_PREFIX_RE = re.compile(r"^([^.\[]+)")
_ROUTE_SPEED_RE = re.compile(r"^route\[\d+\]\.speed_kts$")

MultiWriteStatus = Literal["matched", "unregistered", "drifted"]

PASS_NOTES: dict[str, str] = {
    "apply_models": "唯一前导 IDENTITY Pass：按机型/资产确定角色、域、必备装备与默认航路。",
    "apply_organization": "STRUCT：按编制把营/连/混成编制拆成多条平台声明并回写数量。",
    "apply_declared_counts": "以需求明确数量覆盖模型漏填或偏差数量，依赖编制拆分结果。",
    "apply_roles": "按角色补齐默认域、必备装备与单点默认航路（机型未定型时的二次收敛）。",
    "apply_orbits": "对轨道平台展开 TLE/轨道高度/变轨参数并同步生成航路点。",
    "apply_declared_positions": "需求绝对坐标优先于相对位置，必须在填补缺省位置和轨道之后执行。",
    "prune_equipment": "裁剪越界或非本域装备，必须在后续装备混编与火力规则之前完成。",
    "apply_waves": "STRUCT：按多波次拆分或复制平台实例并落入波次时间字段。",
    "apply_formation_spacing": "确定编队间距与方向，早于编队局部槽位展开。",
    "apply_formation_shape": "根据队形几何与航向展开局部编队槽位及动态编队保持标志。",
    "clean_routes": "清洗重复航路点与非法高度，是后续所有相对几何与航向修正的底座。",
    "apply_requirement_geometry": "按需求相对距离/方位摆位；定向打击优先按点名目标锚点。",
    "avoid_formation_overlap": "编队展开后最近一对不足需求/最小间距时按关系主体侧外推。",
    "apply_engagement_geometry": "按交战距离与武器射程调整对向几何与朝向。",
    "normalize_headings": "按相对运动与受控定向目标重建航向，固定地面/卫星、显式航向与巡逻/撤离平台豁免。",
    "shift_scenario_to_water": "海面/水下想定若整体落在陆地则平移至最近海域，早于显式航向修正。",
    "nudge_route_off_land": "把海面/水下航路逐点避让出陆地，必须在绕飞/巡逻展开之后收敛。",
    "apply_speed_events": "把阶段变速需求拆成航路段与航路点 speed_kts。",
    "project_v2_entities": "STRUCT：从已归一化平台派生 v2 groups / networks / areas 实体。",
    "apply_iads_chain": "STRUCT 末段 Pass：按 IADS 需求补充缺失雷达/发射架，按目标参数生成防空链路与任务。",
}

PASS_TEST_REFS: dict[str, tuple[str, ...]] = {
    "apply_models": ("tests/test_laydown.py", "tests/test_asset_linking.py", "tests/test_platform_models.py"),
    "apply_organization": ("tests/test_laydown.py", "tests/test_mixed_battalion.py"),
    "apply_declared_counts": ("tests/test_laydown.py", "tests/test_iads_nonucav.py"),
    "apply_roles": ("tests/test_laydown.py", "tests/test_default_fallback.py"),
    "apply_declared_sides": ("tests/test_laydown.py",),
    "apply_commander_hint": ("tests/test_laydown.py",),
    "fill_missing_positions": ("tests/test_laydown.py",),
    "apply_orbits": ("tests/test_laydown.py", "tests/test_satellite_b1.py", "tests/test_b3_curated_and_gaps.py"),
    "apply_declared_positions": ("tests/test_laydown.py", "tests/test_coords.py"),
    "prune_heading": ("tests/test_laydown.py",),
    "prune_equipment": ("tests/test_laydown.py", "tests/test_satellite_b1.py"),
    "resolve_indirect_mix": ("tests/test_laydown.py",),
    "resolve_arm_mix": ("tests/test_laydown.py",),
    "resolve_tbm_mix": ("tests/test_laydown.py",),
    "apply_fire_equipment": ("tests/test_laydown.py",),
    "apply_negations": ("tests/test_laydown.py",),
    "apply_waves": ("tests/test_laydown.py", "tests/test_batch2_fixes.py"),
    "apply_weapon_params": ("tests/test_laydown.py", "tests/test_weapon_range_policy.py"),
    "apply_weapon_models": ("tests/test_laydown.py", "tests/test_seeker.py"),
    "apply_formation_spacing": ("tests/test_laydown.py", "tests/test_formation.py"),
    "apply_formation_shape": ("tests/test_formation.py", "tests/test_formation_holding.py", "tests/test_layout.py"),
    "clean_routes": ("tests/test_laydown.py",),
    "separate_coincident": ("tests/test_laydown.py",),
    "apply_requirement_geometry": ("tests/test_laydown.py", "tests/test_rerun100_fixes.py", "tests/test_directed_attack_geometry.py"),
    "avoid_formation_overlap": ("tests/test_laydown.py", "tests/test_formation.py", "tests/test_directed_attack_geometry.py"),
    "apply_engagement_geometry": ("tests/test_laydown.py", "tests/test_aam_policy.py", "tests/test_directed_attack_geometry.py"),
    "apply_ordinal_relative": ("tests/test_laydown.py",),
    "apply_indirect_range": ("tests/test_laydown.py", "tests/test_weapon_range_policy.py"),
    "shift_scenario_to_water": ("tests/test_laydown.py",),
    "apply_explicit_heading": ("tests/test_laydown.py",),
    "normalize_headings": ("tests/test_laydown.py", "tests/test_directed_attack_geometry.py"),
    "apply_turns": ("tests/test_laydown.py",),
    "apply_patrol": ("tests/test_laydown.py",),
    "apply_detour": ("tests/test_laydown.py",),
    "nudge_route_off_land": ("tests/test_laydown.py",),
    "apply_speed": ("tests/test_laydown.py",),
    "apply_speed_events": ("tests/test_laydown.py",),
    "apply_tactics": ("tests/test_laydown.py",),
    "project_v2_entities": ("tests/test_laydown.py", "tests/test_laydown_v2.py"),
    "apply_iads_chain": (
        "tests/test_laydown.py", "tests/test_iads.py", "tests/test_iads_nonucav.py",
        "tests/test_iads_p3_param_multi.py",
    ),
}


@dataclass(frozen=True)
class KnownMultiWrite:
    """已登记的多写字段契约：显式锁定预期写入者有序序列与分层理由。"""

    writers: tuple[str, ...]
    rationale: str


KNOWN_MULTI_WRITES: dict[str, KnownMultiWrite] = {
    "count": KnownMultiWrite(
        writers=("apply_organization", "apply_declared_counts", "apply_waves"),
        rationale="编制拆分、需求数量校准与波次拆分依次落定每条平台实例数。",
    ),
    "domain": KnownMultiWrite(
        writers=("apply_models", "apply_roles"),
        rationale="机型与角色两级依次校正平台所属域（仅在前导阶段变化）。",
    ),
    "equipment": KnownMultiWrite(
        writers=(
            "apply_models",
            "apply_roles",
            "prune_equipment",
            "resolve_indirect_mix",
            "resolve_arm_mix",
            "resolve_tbm_mix",
            "apply_fire_equipment",
            "apply_negations",
            "apply_iads_chain",
        ),
        rationale="机型/角色先给基线装备，再按裁剪、混编解析、火力补全与否定剔除逐级收敛，末段 IADS 为新增节点补配。",
    ),
    "groups": KnownMultiWrite(
        writers=("project_v2_entities", "apply_iads_chain"),
        rationale="v2 实体投影先派生编组，IADS 末段追加防空联动编组。",
    ),
    "heading": KnownMultiWrite(
        writers=(
            "prune_heading",
            "apply_engagement_geometry",
            "apply_explicit_heading",
            "normalize_headings",
        ),
        rationale="先清除冲突朝向，再由交战几何、显式方向与相对方位归一定向。",
    ),
    "model": KnownMultiWrite(
        writers=("apply_models", "apply_iads_chain"),
        rationale="前导按资产/机型定型，IADS 末段仅对新建节点填补型号。",
    ),
    "networks": KnownMultiWrite(
        writers=("project_v2_entities", "apply_iads_chain"),
        rationale="v2 实体投影先派生通信/指挥网，IADS 末段追加防空雷达-发射链。",
    ),
    "platforms": KnownMultiWrite(
        writers=("apply_organization", "apply_waves", "apply_iads_chain"),
        rationale="依次由编制拆分、波次拆分与末段 IADS 缺项补建增删平台列表。",
    ),
    "relative": KnownMultiWrite(
        writers=(
            "apply_declared_positions",
            "apply_requirement_geometry",
            "apply_ordinal_relative",
        ),
        rationale="绝对坐标优先清除多余相对位置，随后需求几何与序数相对依次精化锚点偏移。",
    ),
    "role": KnownMultiWrite(
        writers=("apply_models", "apply_roles", "apply_iads_chain"),
        rationale="机型先定角色，未命中机型再由角色词兜底，IADS 末段按需补建新节点角色。",
    ),
    "route": KnownMultiWrite(
        writers=(
            "apply_models",
            "apply_roles",
            "fill_missing_positions",
            "apply_orbits",
            "apply_declared_positions",
            "prune_heading",
            "clean_routes",
            "separate_coincident",
            "apply_requirement_geometry",
            "avoid_formation_overlap",
            "apply_engagement_geometry",
            "apply_ordinal_relative",
            "shift_scenario_to_water",
            "apply_explicit_heading",
            "apply_turns",
            "apply_patrol",
            "apply_detour",
            "nudge_route_off_land",
            "apply_speed_events",
            "apply_iads_chain",
        ),
        rationale="位置、轨道、绝对坐标、编队避让、交战几何、海陆修正、航向/转弯/巡逻/绕飞与变速按序接力构造整条航路。",
    ),
    "speed": KnownMultiWrite(
        writers=("apply_speed", "apply_speed_events"),
        rationale="先落全段巡航速度，再由变速事件拆出各航路点 speed_kts。",
    ),
    "weapon": KnownMultiWrite(
        writers=("apply_weapon_params", "apply_indirect_range", "apply_iads_chain"),
        rationale="先落显式武器射程/备弹，再由间接火力映射补射程，末段 IADS 设置防空武器参数。",
    ),
}

# 34 份 golden 样例首次实测收敛的已知历史 Pass.writes 漏标提示基线；
# 仅作只读提示分类（允许随后续补标减少，发现新增项时提示）。
KNOWN_GOLDEN_UNDECLARED_WRITES: frozenset[tuple[str, tuple[str, ...]]] = frozenset(
    {
        ("apply_formation_shape", ("formation",)),
        ("apply_iads_chain", ("formation",)),
        ("avoid_formation_overlap", ("relative",)),
        ("normalize_headings", ("route",)),
        ("normalize_headings", ("speed", "route")),
        ("project_v2_entities", ("missions",)),
    }
)

_PLATFORM_ATTR_TO_FIELDS: dict[str, tuple[str, ...]] = {
    "heading_deg": ("heading",),
    "spacing_km": ("formation",),
    "spacing_bearing_deg": ("formation",),
    "org_unit": ("organization",),
    "org_companies": ("organization",),
    "org_battalions": ("organization",),
    "org_per_unit": ("organization",),
    "org_parent_platform": ("organization",),
    "orbit_alt_km": ("orbit",),
    "orbit_incl_deg": ("orbit",),
    "orbit_ecc": ("orbit",),
    "orbit_apo_alt_km": ("orbit",),
    "orbit_tle": ("orbit",),
    "orbit_burn_sec": ("orbit",),
    "orbit_burn_dv_mps": ("orbit",),
    "wave_count": ("waves",),
    "wave_interval_sec": ("waves",),
    "wave_intervals": ("waves",),
    "wave_start_sec": ("waves",),
    "weapon_quantity": ("weapon",),
    "weapon_range_km": ("weapon",),
    "magazine_depth": ("weapon",),
    "reload_increment": ("weapon",),
    "weapon_seeker": ("weapon_seeker", "weapon"),
}


@dataclass(frozen=True)
class PassAuditEntry:
    """单个 Pass 的只读依赖与覆盖视图。"""

    index: int
    name: str
    kind: str
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    after: tuple[str, ...]
    upstream_writers: dict[str, tuple[str, ...]]
    downstream_readers: dict[str, tuple[str, ...]]
    note: str = ""
    test_refs: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "kind": self.kind,
            "reads": list(self.reads),
            "writes": list(self.writes),
            "after": list(self.after),
            "upstream_writers": {
                key: list(value) for key, value in self.upstream_writers.items()
            },
            "downstream_readers": {
                key: list(value) for key, value in self.downstream_readers.items()
            },
            "note": self.note,
            "test_refs": list(self.test_refs),
        }


@dataclass(frozen=True)
class MultiWriteFinding:
    """被多个 Pass 写入同一字段的统计项。"""

    field: str
    writers: tuple[str, ...]
    known: bool
    rationale: str = ""
    expected_writers: tuple[str, ...] = ()
    status: MultiWriteStatus = "matched"

    def as_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "writers": list(self.writers),
            "known": self.known,
            "rationale": self.rationale,
            "expected_writers": list(self.expected_writers),
            "status": self.status,
        }


@dataclass(frozen=True)
class StaticAuditReport:
    """静态依赖与声明审计结果；errors 为硬违约，advisories 为只读提示。"""

    errors: tuple[str, ...]
    multi_writers: tuple[MultiWriteFinding, ...]
    unclassified_multi_writers: tuple[MultiWriteFinding, ...]
    write_only_fields: tuple[str, ...]
    advisories: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": list(self.errors),
            "multi_writers": [item.as_dict() for item in self.multi_writers],
            "unclassified_multi_writers": [
                item.as_dict() for item in self.unclassified_multi_writers
            ],
            "write_only_fields": list(self.write_only_fields),
            "advisories": list(self.advisories),
        }


@dataclass(frozen=True)
class UndeclaredWrite:
    """动态执行中观测到的未在 Pass.writes 中声明的字段改动。"""

    case_name: str
    pass_name: str
    path: str
    mapped_fields: tuple[str, ...]
    declared_writes: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_name": self.case_name,
            "pass_name": self.pass_name,
            "path": self.path,
            "mapped_fields": list(self.mapped_fields),
            "declared_writes": list(self.declared_writes),
        }


@dataclass(frozen=True)
class DynamicAuditReport:
    """基于固定样例实跑的动态变更审计结果。"""

    case_count: int
    triggered_passes: tuple[str, ...]
    undeclared_writes: tuple[UndeclaredWrite, ...]
    observed_writes: dict[str, tuple[str, ...]]
    unobserved_writes: dict[str, tuple[str, ...]]
    advisories: tuple[str, ...]
    known_undeclared_writes: tuple[UndeclaredWrite, ...] = ()
    new_undeclared_writes: tuple[UndeclaredWrite, ...] = ()
    resolved_known_undeclared: tuple[tuple[str, tuple[str, ...]], ...] = ()
    unverified_known_undeclared: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_count": self.case_count,
            "triggered_passes": list(self.triggered_passes),
            "undeclared_writes": [item.as_dict() for item in self.undeclared_writes],
            "known_undeclared_writes": [
                item.as_dict() for item in self.known_undeclared_writes
            ],
            "new_undeclared_writes": [
                item.as_dict() for item in self.new_undeclared_writes
            ],
            "resolved_known_undeclared": [
                {"pass_name": pass_name, "mapped_fields": list(fields)}
                for pass_name, fields in self.resolved_known_undeclared
            ],
            "unverified_known_undeclared": [
                {"pass_name": pass_name, "mapped_fields": list(fields)}
                for pass_name, fields in self.unverified_known_undeclared
            ],
            "observed_writes": {
                key: list(value) for key, value in self.observed_writes.items()
            },
            "unobserved_writes": {
                key: list(value) for key, value in self.unobserved_writes.items()
            },
            "advisories": list(self.advisories),
        }


def field_writers_map(passes: Mapping[str, Pass] = PASSES) -> dict[str, tuple[str, ...]]:
    """按管线声明顺序统计每个逻辑字段的写入者列表。"""
    writers: dict[str, list[str]] = {}
    for name, pass_ in passes.items():
        for field_name in sorted(pass_.writes):
            writers.setdefault(field_name, []).append(name)
    return {field_name: tuple(names) for field_name, names in sorted(writers.items())}


def build_dependency_table(
    passes: Mapping[str, Pass] = PASSES,
    *,
    notes: Mapping[str, str] = PASS_NOTES,
    test_refs: Mapping[str, tuple[str, ...]] = PASS_TEST_REFS,
) -> tuple[PassAuditEntry, ...]:
    """生成与声明顺序一致的只读 Pass 依赖表。"""
    ordered = list(passes.items())
    entries: list[PassAuditEntry] = []
    for idx, (name, pass_) in enumerate(ordered):
        earlier = ordered[:idx]
        later = ordered[idx + 1 :]
        upstream = {
            field_name: tuple(
                prev_name
                for prev_name, prev_pass in earlier
                if field_name in prev_pass.writes
            )
            for field_name in sorted(pass_.reads)
        }
        downstream_readers = {
            field_name: tuple(
                next_name
                for next_name, next_pass in later
                if field_name in next_pass.reads
            )
            for field_name in sorted(pass_.writes)
        }
        entries.append(
            PassAuditEntry(
                index=idx + 1,
                name=name,
                kind=pass_.kind,
                reads=tuple(sorted(pass_.reads)),
                writes=tuple(sorted(pass_.writes)),
                after=tuple(pass_.after),
                upstream_writers=upstream,
                downstream_readers=downstream_readers,
                note=notes.get(name, ""),
                test_refs=tuple(test_refs.get(name, ())),
            )
        )
    return tuple(entries)


def audit_pipeline_static(
    passes: Mapping[str, Pass] = PASSES,
    seed_fields: set[str] | frozenset[str] = SEED_FIELDS,
    *,
    known_multi_writes: Mapping[str, KnownMultiWrite] = KNOWN_MULTI_WRITES,
) -> StaticAuditReport:
    """对 Pass 声明做只读静态审计，区分硬违约与多写/只写提示。"""
    errors: list[str] = []
    seen_order: list[str] = []
    all_names = set(passes)

    for key, pass_ in passes.items():
        if key != pass_.name:
            errors.append(f"{key}: 映射键与 Pass.name ({pass_.name}) 不一致")
        if not pass_.writes:
            errors.append(f"{key}: writes 不能为空")
        for dep in pass_.after:
            if dep not in all_names:
                errors.append(f"{key}: after 依赖 {dep} 不存在")
            elif dep not in seen_order:
                errors.append(f"{key}: after 依赖 {dep} 不在更早位置")
        seen_order.append(key)

    for issue in validate_pipeline(dict(passes), seed_fields):
        # after 顺序已由上方更细致的“不存在 vs 靠后”覆盖，避免重复报错
        if ": after 依赖 " in issue and "不在更早位置" in issue:
            continue
        errors.append(issue)

    writers_by_field = field_writers_map(passes)
    multi_writers: list[MultiWriteFinding] = []
    unclassified: list[MultiWriteFinding] = []
    advisories: list[str] = []

    for field_name, writers in writers_by_field.items():
        if len(writers) < 2:
            continue
        expected = known_multi_writes.get(field_name)
        if expected is None:
            finding = MultiWriteFinding(
                field=field_name,
                writers=writers,
                known=False,
                status="unregistered",
            )
            multi_writers.append(finding)
            unclassified.append(finding)
            advisories.append(
                f"未登记的多写字段 {field_name}：{' -> '.join(writers)}"
            )
        elif writers != expected.writers:
            finding = MultiWriteFinding(
                field=field_name,
                writers=writers,
                known=False,
                rationale=expected.rationale,
                expected_writers=expected.writers,
                status="drifted",
            )
            multi_writers.append(finding)
            unclassified.append(finding)
            advisories.append(
                f"多写字段 {field_name} 写入者序列漂移："
                f"实际({' -> '.join(writers)}) != 预期({' -> '.join(expected.writers)})"
            )
        else:
            multi_writers.append(
                MultiWriteFinding(
                    field=field_name,
                    writers=writers,
                    known=True,
                    rationale=expected.rationale,
                    expected_writers=expected.writers,
                    status="matched",
                )
            )

    # 已登记的多写字段若删减到不足 2 个写入者，同样属于序列漂移
    for field_name, expected in sorted(known_multi_writes.items()):
        actual = writers_by_field.get(field_name, ())
        if len(actual) < 2:
            finding = MultiWriteFinding(
                field=field_name,
                writers=actual,
                known=False,
                rationale=expected.rationale,
                expected_writers=expected.writers,
                status="drifted",
            )
            unclassified.append(finding)
            actual_text = " -> ".join(actual) if actual else "<无>"
            advisories.append(
                f"多写字段 {field_name} 写入者序列漂移："
                f"实际({actual_text}) != 预期({' -> '.join(expected.writers)})"
            )

    entries = build_dependency_table(passes)
    consumed_by_subsequent_reader = {
        field_name
        for entry in entries
        for field_name, readers in entry.downstream_readers.items()
        if readers
    }
    write_only = tuple(
        sorted(
            field_name
            for field_name in writers_by_field
            if field_name not in consumed_by_subsequent_reader
        )
    )
    if write_only:
        advisories.append(f"只写未被后续 Pass 读取的字段：{'、'.join(write_only)}")

    return StaticAuditReport(
        errors=tuple(errors),
        multi_writers=tuple(multi_writers),
        unclassified_multi_writers=tuple(unclassified),
        write_only_fields=write_only,
        advisories=tuple(advisories),
    )


def export_dependency_table(
    passes: Mapping[str, Pass] = PASSES,
    seed_fields: set[str] | frozenset[str] = SEED_FIELDS,
    *,
    notes: Mapping[str, str] = PASS_NOTES,
    test_refs: Mapping[str, tuple[str, ...]] = PASS_TEST_REFS,
    known_multi_writes: Mapping[str, KnownMultiWrite] = KNOWN_MULTI_WRITES,
) -> dict[str, Any]:
    """导出纯 JSON 可序列化的只读管线依赖表（不含非确定性字段）。"""
    entries = build_dependency_table(passes, notes=notes, test_refs=test_refs)
    writers = field_writers_map(passes)
    static = audit_pipeline_static(
        passes, seed_fields, known_multi_writes=known_multi_writes
    )
    return {
        "version": 1,
        "pass_count": len(entries),
        "pipeline": list(passes.keys()),
        "passes": [entry.as_dict() for entry in entries],
        "field_writers": {key: list(value) for key, value in writers.items()},
        "multi_writers": [item.as_dict() for item in static.multi_writers],
        "write_only_fields": list(static.write_only_fields),
        "static_audit": static.as_dict(),
    }


def map_changed_path_to_fields(path: str) -> tuple[str, ...]:
    """把 DecisionEntry.changed_paths 单条路径映射到对应的逻辑字段集合。"""
    match = _PLATFORM_PATH_RE.match(path)
    if match is None:
        head = _ATTR_PREFIX_RE.match(path)
        return (head.group(1),) if head else (path,)
    rest = match.group(3)
    if not rest:
        return ("platforms",)
    if _ROUTE_SPEED_RE.match(rest):
        return ("speed", "route")
    attr_match = _ATTR_PREFIX_RE.match(rest)
    attr = attr_match.group(1) if attr_match else rest
    return _PLATFORM_ATTR_TO_FIELDS.get(attr, (attr,))


def _attr_path_covered(
    path: str,
    pass_: Pass,
    domain_changed_prefixes: set[str],
) -> bool:
    """判定单条非结构豁免路径是否被 Pass.writes 覆盖。"""
    mapped = map_changed_path_to_fields(path)
    if set(mapped) & pass_.writes:
        return True
    match = _PLATFORM_PATH_RE.match(path)
    if match is not None:
        prefix, _, rest = match.groups()
        if prefix in domain_changed_prefixes and "domain" in pass_.writes and rest:
            attr_match = _ATTR_PREFIX_RE.match(rest)
            if attr_match and attr_match.group(1) in _DOMAIN_DEFAULTS:
                return True
    return False


def _record_attr_paths(
    paths: Sequence[str],
    *,
    case_name: str,
    pass_name: str,
    pass_: Pass,
    observed: dict[str, set[str]],
    declared_pairs: set[tuple[str, tuple[str, ...]]],
    undeclared: list[UndeclaredWrite],
) -> None:
    domain_changed_prefixes = {
        match.group(1)
        for path in paths
        if (match := _PLATFORM_PATH_RE.match(path)) is not None
        and match.group(3) == "domain"
    }
    for path in paths:
        mapped = map_changed_path_to_fields(path)
        declared = pass_.writes.intersection(mapped)
        if declared:
            declared_pairs.add((pass_name, mapped))
            observed[pass_name].update(declared)
        if not _attr_path_covered(path, pass_, domain_changed_prefixes):
            undeclared.append(
                UndeclaredWrite(
                    case_name=case_name,
                    pass_name=pass_name,
                    path=path,
                    mapped_fields=mapped,
                    declared_writes=tuple(sorted(pass_.writes)),
                )
            )


def _match_platforms(
    before_objects: Sequence[object],
    after_objects: Sequence[object],
    before_names: list[str],
    after_names: list[str],
) -> dict[int, int]:
    """返回新下标到旧下标的映射。先认同一对象，再按剩余的唯一名称匹配重建对象。"""
    matches: dict[int, int] = {}
    remaining = set(range(len(before_objects)))
    for old_keys, new_keys in (
        (list(map(id, before_objects)), list(map(id, after_objects))),
        (before_names, after_names),
    ):
        old_counts = Counter(old_keys[i] for i in remaining)
        new_counts = Counter(key for i, key in enumerate(new_keys) if i not in matches)
        unique = {old_keys[i]: i for i in remaining if old_counts[old_keys[i]] == 1}
        for idx, key in enumerate(new_keys):
            if idx not in matches and new_counts[key] == 1 and key in unique:
                matches[idx] = unique[key]
                remaining.remove(unique[key])
    return matches


def _clone_spec(spec: RequirementSpec) -> RequirementSpec:
    """对 RequirementSpec 做独立深拷贝，防止审计函数污染调用方入参。"""
    return (
        spec.model_copy(deep=True)
        if hasattr(spec, "model_copy")
        else copy.deepcopy(spec)
    )


def audit_pipeline_dynamic(
    cases: Sequence[tuple[str, Laydown, RequirementSpec]],
    *,
    passes: Mapping[str, Pass] = PASSES,
    known_undeclared: Sequence[tuple[str, tuple[str, ...]]]
    | set[tuple[str, tuple[str, ...]]]
    | frozenset[tuple[str, tuple[str, ...]]] = (),
) -> DynamicAuditReport:
    """在样例集合上逐 Pass 运行管线，对比实测变更路径与声明 writes。"""
    triggered: set[str] = set()
    observed: dict[str, set[str]] = {name: set() for name in passes}
    declared_pairs: set[tuple[str, tuple[str, ...]]] = set()
    undeclared: list[UndeclaredWrite] = []
    advisories: list[str] = []

    for case_name, source_laydown, spec in cases:
        work = source_laydown.model_copy(deep=True)
        work_spec = _clone_spec(spec)
        for name, pass_ in passes.items():
            # 保存强引用，避免执行期间被删除的对象释放后 id 被新对象复用。
            before_objects = tuple(work.platforms)
            before_dump = work.model_dump()
            entry = run_pass(work, work_spec, pass_)
            after_dump = work.model_dump()

            before_platforms = before_dump.get("platforms", [])
            after_platforms = after_dump.get("platforms", [])
            before_names = [item["name"] for item in before_platforms]
            after_names = [item["name"] for item in after_platforms]
            paths = list(entry.changed_paths)
            if before_names != after_names or any(
                a is not b for a, b in zip(before_objects, work.platforms)
            ):
                matches = _match_platforms(before_objects, work.platforms, before_names, after_names)
                if len(matches) < min(len(before_objects), len(work.platforms)):
                    advisories.append(
                        f"[匹配不确定] {case_name} / {name} 部分对象无法匹配，未核对其属性变更"
                    )
                paths = [path for path in paths if not path.startswith("platforms[")]
                if before_names != after_names or any(i != j for i, j in matches.items()):
                    paths.append("platforms")
                for after_idx, before_idx in sorted(matches.items()):
                    prefix = f"platforms[{after_idx}]"
                    changes = _changed_paths(
                        before_platforms[before_idx], after_platforms[after_idx], prefix
                    )
                    # 改名已计作列表结构变化，其他属性仍须核对。
                    paths.extend(path for path in changes if path != f"{prefix}.name")

            if entry.changed_paths or paths:
                triggered.add(name)

            _record_attr_paths(
                paths,
                case_name=case_name,
                pass_name=name,
                pass_=pass_,
                observed=observed,
                declared_pairs=declared_pairs,
                undeclared=undeclared,
            )

    observed_map = {name: tuple(sorted(observed[name])) for name in passes}
    unobserved_map = {
        name: tuple(sorted(pass_.writes - observed[name]))
        for name, pass_ in passes.items()
        if pass_.writes - observed[name]
    }

    known_set = set(known_undeclared)
    known_findings = tuple(
        item for item in undeclared if (item.pass_name, item.mapped_fields) in known_set
    )
    new_findings = tuple(
        item for item in undeclared if (item.pass_name, item.mapped_fields) not in known_set
    )
    observed_pairs = {(item.pass_name, item.mapped_fields) for item in undeclared}
    # 必须实测到完整映射组合，不能用同一 Pass 的其他路径代替。
    absent = known_set - observed_pairs
    resolved_known = tuple(sorted(absent & declared_pairs))
    unverified_known = tuple(sorted(absent - declared_pairs))

    if new_findings:
        pairs = sorted({(item.pass_name, item.mapped_fields) for item in new_findings})
        advisories.extend(
            f"[新增提示] Pass {pass_name} 改写了未声明字段 {'/'.join(fields)}"
            for pass_name, fields in pairs
        )
    if known_findings:
        pairs = sorted({(item.pass_name, item.mapped_fields) for item in known_findings})
        advisories.extend(
            f"[历史漏标提示] Pass {pass_name} 改写了未声明字段 {'/'.join(fields)}"
            for pass_name, fields in pairs
        )
    if resolved_known:
        advisories.extend(
            f"[已收敛] Pass {pass_name}({'/'.join(fields)}) 实测写入已由声明覆盖"
            for pass_name, fields in resolved_known
        )
    advisories.extend(
        f"[未验证] Pass {pass_name}({'/'.join(fields)}) 缺少对应写入的覆盖证据"
        for pass_name, fields in unverified_known
    )
    if unobserved_map:
        advisories.append(
            f"当前样例集有 {len(unobserved_map)} 个 Pass 存在未触发的声明写字段"
        )

    return DynamicAuditReport(
        case_count=len(cases),
        triggered_passes=tuple(name for name in passes if name in triggered),
        undeclared_writes=tuple(undeclared),
        observed_writes=observed_map,
        unobserved_writes=unobserved_map,
        advisories=tuple(advisories),
        known_undeclared_writes=known_findings,
        new_undeclared_writes=new_findings,
        resolved_known_undeclared=resolved_known,
        unverified_known_undeclared=unverified_known,
    )


def _canonical_value(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {key: _canonical_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical_value(item) for item in value]
    return value


def canonical_laydown_state(
    laydown: Laydown, *, include_notes: bool = True
) -> dict[str, Any]:
    """规范化部署状态快照：浮点 1e-6、平台按名排序；可选是否包含诊断留痕字段。"""
    payload = _canonical_value(laydown.model_dump())
    payload["platforms"] = sorted(
        payload.get("platforms", []), key=lambda item: item.get("name", "")
    )
    if include_notes:
        payload["auto_notes"] = sorted(Counter(payload.get("auto_notes", [])).items())
    else:
        payload.pop("auto_notes", None)
        payload.pop("default_fallbacks", None)
    return payload


def check_determinism(laydown: Laydown, spec: RequirementSpec) -> list[str]:
    """独立深拷贝两份分别执行 run_pipeline，返回存在差异的顶层键或日志标志。"""
    first = laydown.model_copy(deep=True)
    second = laydown.model_copy(deep=True)
    log_a = run_pipeline(first, _clone_spec(spec))
    log_b = run_pipeline(second, _clone_spec(spec))
    state_a = canonical_laydown_state(first)
    state_b = canonical_laydown_state(second)
    diffs = sorted(
        key for key in set(state_a) | set(state_b) if state_a.get(key) != state_b.get(key)
    )
    if log_a.as_dict() != log_b.as_dict():
        diffs.append("decision_log")
    return diffs


def check_idempotency(
    laydown: Laydown, spec: RequirementSpec, *, include_notes: bool = True
) -> list[str]:
    """先跑一次 run_pipeline，再以输出为输入连跑第二次，返回发生变化的键列表。"""
    first = laydown.model_copy(deep=True)
    run_pipeline(first, _clone_spec(spec))
    second = first.model_copy(deep=True)
    run_pipeline(second, _clone_spec(spec))
    state_a = canonical_laydown_state(first, include_notes=include_notes)
    state_b = canonical_laydown_state(second, include_notes=include_notes)
    return sorted(
        key for key in set(state_a) | set(state_b) if state_a.get(key) != state_b.get(key)
    )


def load_golden_cases(
    golden_dir: Path | None = None,
) -> list[tuple[str, Laydown, RequirementSpec]]:
    """只读加载 tests/golden/cases.json 与对应 fixtures，供审计与测试复用。"""
    root = golden_dir or (_ROOT / "tests" / "golden")
    raw_cases = json.loads((root / "cases.json").read_text(encoding="utf-8"))
    loaded: list[tuple[str, Laydown, RequirementSpec]] = []
    for item in raw_cases:
        name = item["name"]
        spec, spec_error = extract_requirement_spec(item["requirement"])
        if spec_error:
            raise ValueError(f"{name} 需求事实抽取失败：{spec_error}")
        source = root / "fixtures" / f"{name}.json"
        laydown = Laydown.model_validate_json(source.read_text(encoding="utf-8"))
        loaded.append((name, laydown, spec))
    return loaded
