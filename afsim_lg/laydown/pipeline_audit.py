"""归一化管线只读审计：依赖表导出、静态检查、动态写覆盖与幂等验证。

遵循《长期架构设计与分阶段实施手册》§6.3：保持现有 40 个 Pass 声明顺序与
业务行为不变，补充只读依赖视图、多写提示与动态变更核对。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from afsim_lg.domain.requirement import RequirementSpec, extract_requirement_spec
from afsim_lg.laydown.pipeline import (
    PASSES,
    SEED_FIELDS,
    DecisionEntry,
    DecisionLog,
    Pass,
    run_pass,
    run_pipeline,
    validate_pipeline,
)
from afsim_lg.laydown.schema import _DOMAIN_DEFAULTS, Laydown

_ROOT = Path(__file__).resolve().parents[2]
_PLATFORM_PATH_RE = re.compile(r"^(platforms\[(\d+)\])(?:\.(.+))?$")
_ATTR_PREFIX_RE = re.compile(r"^([^.\[]+)")
_ROUTE_SPEED_RE = re.compile(r"^route\[\d+\]\.speed_kts$")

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
    "apply_engagement_geometry": "按交战距离与武器射程调整对向几何与朝向。",
    "shift_scenario_to_water": "海面/水下想定若整体落在陆地则平移至最近海域，早于显式航向修正。",
    "nudge_route_off_land": "把海面/水下航路逐点避让出陆地，必须在绕飞/巡逻展开之后收敛。",
    "apply_speed_events": "把阶段变速需求拆成航路段与航路点 speed_kts。",
    "project_v2_entities": "STRUCT：从已归一化平台派生 v2 groups / networks / areas 实体。",
    "apply_iads_chain": "STRUCT 末段 Pass：按 IADS 需求补充缺失雷达/发射架并生成防空链路与任务。",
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
    "apply_requirement_geometry": ("tests/test_laydown.py", "tests/test_rerun100_fixes.py"),
    "avoid_formation_overlap": ("tests/test_laydown.py", "tests/test_formation.py"),
    "apply_engagement_geometry": ("tests/test_laydown.py", "tests/test_aam_policy.py"),
    "apply_ordinal_relative": ("tests/test_laydown.py",),
    "apply_indirect_range": ("tests/test_laydown.py", "tests/test_weapon_range_policy.py"),
    "shift_scenario_to_water": ("tests/test_laydown.py",),
    "apply_explicit_heading": ("tests/test_laydown.py",),
    "normalize_headings": ("tests/test_laydown.py",),
    "apply_turns": ("tests/test_laydown.py",),
    "apply_patrol": ("tests/test_laydown.py",),
    "apply_detour": ("tests/test_laydown.py",),
    "nudge_route_off_land": ("tests/test_laydown.py",),
    "apply_speed": ("tests/test_laydown.py",),
    "apply_speed_events": ("tests/test_laydown.py",),
    "apply_tactics": ("tests/test_laydown.py",),
    "project_v2_entities": ("tests/test_laydown.py", "tests/test_laydown_v2.py"),
    "apply_iads_chain": ("tests/test_laydown.py", "tests/test_iads.py", "tests/test_iads_nonucav.py"),
}

KNOWN_MULTI_WRITES: dict[str, str] = {
    "role": "机型先定角色，未命中机型再由角色词兜底，IADS 末段按需补建新节点角色。",
    "model": "前导按资产/机型定型，IADS 末段仅对新建节点填补型号。",
    "domain": "机型与角色两级依次校正平台所属域（仅在前导阶段变化）。",
    "equipment": "机型/角色先给基线装备，再按裁剪、混编解析、火力补全与否定剔除逐级收敛，末段 IADS 为新增节点补配。",
    "route": "位置、轨道、绝对坐标、编队避让、交战几何、海陆修正、航向/转弯/巡逻/绕飞与变速按序接力构造整条航路。",
    "platforms": "依次由编制拆分、波次拆分与末段 IADS 缺项补建增删平台列表。",
    "count": "编制拆分、需求数量校准与波次拆分依次落定每条平台实例数。",
    "relative": "绝对坐标优先清除多余相对位置，随后需求几何与序数相对依次精化锚点偏移。",
    "heading": "先清除冲突朝向，再由交战几何、显式方向与相对方位归一定向。",
    "weapon": "先落显式武器射程/备弹，再由间接火力映射补射程，末段 IADS 设置防空武器参数。",
    "speed": "先落全段巡航速度，再由变速事件拆出各航路点 speed_kts。",
    "groups": "v2 实体投影先派生编组，IADS 末段追加防空联动编组。",
    "networks": "v2 实体投影先派生通信/指挥网，IADS 末段追加防空雷达-发射链。",
}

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

    def as_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "writers": list(self.writers),
            "known": self.known,
            "rationale": self.rationale,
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

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_count": self.case_count,
            "triggered_passes": list(self.triggered_passes),
            "undeclared_writes": [item.as_dict() for item in self.undeclared_writes],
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
    known_multi_writes: Mapping[str, str] = KNOWN_MULTI_WRITES,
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
        known = field_name in known_multi_writes
        finding = MultiWriteFinding(
            field=field_name,
            writers=writers,
            known=known,
            rationale=known_multi_writes.get(field_name, ""),
        )
        multi_writers.append(finding)
        if not known:
            unclassified.append(finding)
            advisories.append(
                f"未登记的多写字段 {field_name}：{' -> '.join(writers)}"
            )

    all_reads = {field_name for pass_ in passes.values() for field_name in pass_.reads}
    write_only = tuple(
        sorted(field_name for field_name in writers_by_field if field_name not in all_reads)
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
    known_multi_writes: Mapping[str, str] = KNOWN_MULTI_WRITES,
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


def _path_covered(
    path: str,
    entry: DecisionEntry,
    pass_: Pass,
    domain_changed_prefixes: set[str],
) -> bool:
    mapped = map_changed_path_to_fields(path)
    if set(mapped) & pass_.writes:
        return True
    match = _PLATFORM_PATH_RE.match(path)
    if match is not None:
        prefix, _, rest = match.groups()
        if "platforms" in pass_.writes:
            return True
        if prefix in domain_changed_prefixes and "domain" in pass_.writes and rest:
            attr_match = _ATTR_PREFIX_RE.match(rest)
            if attr_match and attr_match.group(1) in _DOMAIN_DEFAULTS:
                return True
    del entry
    return False


def audit_pipeline_dynamic(
    cases: Sequence[tuple[str, Laydown, RequirementSpec]],
    *,
    passes: Mapping[str, Pass] = PASSES,
) -> DynamicAuditReport:
    """在样例集合上逐 Pass 运行管线，对比实测变更路径与声明 writes。"""
    triggered: set[str] = set()
    observed: dict[str, set[str]] = {name: set() for name in passes}
    undeclared: list[UndeclaredWrite] = []

    for case_name, source_laydown, spec in cases:
        work = source_laydown.model_copy(deep=True)
        for name, pass_ in passes.items():
            entry = run_pass(work, spec, pass_)
            if entry.changed_paths:
                triggered.add(name)
            domain_changed_prefixes = {
                match.group(1)
                for path in entry.changed_paths
                if (match := _PLATFORM_PATH_RE.match(path)) is not None
                and match.group(3) == "domain"
            }
            for path in entry.changed_paths:
                mapped = map_changed_path_to_fields(path)
                for field_name in mapped:
                    if field_name in pass_.writes:
                        observed[name].add(field_name)
                if path.startswith("platforms[") and "platforms" in pass_.writes:
                    observed[name].add("platforms")
                if not _path_covered(path, entry, pass_, domain_changed_prefixes):
                    undeclared.append(
                        UndeclaredWrite(
                            case_name=case_name,
                            pass_name=name,
                            path=path,
                            mapped_fields=mapped,
                            declared_writes=tuple(sorted(pass_.writes)),
                        )
                    )

    observed_map = {
        name: tuple(sorted(observed[name]))
        for name in passes
    }
    unobserved_map = {
        name: tuple(sorted(pass_.writes - observed[name]))
        for name, pass_ in passes.items()
        if pass_.writes - observed[name]
    }
    advisories: list[str] = []
    if undeclared:
        pairs = sorted(
            {(item.pass_name, item.mapped_fields) for item in undeclared}
        )
        advisories.extend(
            f"Pass {pass_name} 改写了未声明字段 {'/'.join(fields)}"
            for pass_name, fields in pairs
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
    log_a = run_pipeline(first, spec)
    log_b = run_pipeline(second, spec)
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
    run_pipeline(first, spec)
    second = first.model_copy(deep=True)
    run_pipeline(second, spec)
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
