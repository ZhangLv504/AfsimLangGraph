"""独立资产库到 AFSIM 部署态的桥接层（只服务独立 CLI 与离线抽样基线）。

自然语言主线在 Slice B0 保持完全隔离，不调用本模块。本模块通过内省
渲染器参数白名单和 `ComponentRef.slot` 能力，把 `PlatformProfile` 转成
可加载的 `Laydown` / `main.txt`，并如实产出降级报告与指纹基线。
"""

from __future__ import annotations

import hashlib
import inspect
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

from afsim_lg.afsim_ir import validate_ir
from afsim_lg.assets.catalog import PlatformCatalog
from afsim_lg.assets.models import PlatformProfile, SensorSpec
from afsim_lg.catalog import get as get_component
from afsim_lg.laydown.platforms import MODEL_BY_KEY
from afsim_lg.laydown.render import build_ir, render
from afsim_lg.laydown.roles import ROLE_BY_KEY
from afsim_lg.laydown.schema import (
    ComponentRef,
    Equipment,
    Laydown,
    PlatformSpec,
    Waypoint,
)

SLOT_SUPPORTED = "slot" in inspect.signature(ComponentRef.__new__).parameters
EQUIPMENT_FAMILIES = frozenset(get_args(Equipment))
DEFAULT_SUBPOINT = (30.0, 120.0)


@dataclass(slots=True)
class AdapterReport:
    """单个平台档案适配为 `PlatformSpec` 时的降级明细。"""

    tier: str
    corpus_id: str | None = None
    slot_supported: bool = SLOT_SUPPORTED
    skipped_reason: str | None = None
    renderer_unsupported: dict[str, list[str]] = field(default_factory=dict)
    data_missing: list[dict[str, str]] = field(default_factory=list)
    frequency_fallback: list[str] = field(default_factory=list)
    slots_skipped: dict[str, list[str]] = field(default_factory=dict)
    role_unmapped: str | None = None
    equipment_added: list[str] = field(default_factory=list)
    orbit: dict[str, Any] | None = None
    orbit_fallback: str | None = None
    space_domain_ignores_equipment: dict[str, int] = field(default_factory=dict)
    ecc_mismatch: bool = False
    subpoint_default: bool = False

    def as_dict(self) -> dict[str, Any]:
        """转为可序列化字典。"""
        return {
            "tier": self.tier,
            "corpus_id": self.corpus_id,
            "slot_supported": self.slot_supported,
            "skipped_reason": self.skipped_reason,
            "renderer_unsupported": {
                slot: list(values) for slot, values in self.renderer_unsupported.items()
            },
            "data_missing": list(self.data_missing),
            "frequency_fallback": list(self.frequency_fallback),
            "slots_skipped": {
                family: list(slots) for family, slots in self.slots_skipped.items()
            },
            "role_unmapped": self.role_unmapped,
            "equipment_added": list(self.equipment_added),
            "orbit": self.orbit,
            "orbit_fallback": self.orbit_fallback,
            "space_domain_ignores_equipment": dict(self.space_domain_ignores_equipment),
            "ecc_mismatch": self.ecc_mismatch,
            "subpoint_default": self.subpoint_default,
        }


@dataclass(frozen=True, slots=True)
class SelectionIssue:
    """无法唯一解析的资产查询项。"""

    query: str
    kind: str
    candidates: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """转成可打印字典。"""
        return {
            "query": self.query,
            "kind": self.kind,
            "candidates": list(self.candidates),
        }


@dataclass(frozen=True, slots=True)
class AssetScenarioBuild:
    """一次 `asset` CLI 构建产物。"""

    laydown: Laydown
    files: dict[str, str]
    report: dict[str, Any]

    def write(self, out_dir: str | Path) -> list[str]:
        """写出场景文件与 `asset_report.json`，并预建 `output/`。"""
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / "output").mkdir(exist_ok=True)
        written: list[str] = []
        for name, text in self.files.items():
            path = target / name
            path.write_text(text, encoding="utf-8")
            written.append(path.name)
        report_path = target / "asset_report.json"
        report_path.write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        written.append(report_path.name)
        return written


@dataclass(frozen=True, slots=True)
class BaselineItem:
    """单条抽样基线条目。"""

    entry: dict[str, Any]
    main_text: str


@dataclass(frozen=True, slots=True)
class AssetBaseline:
    """批量抽样基线汇总。"""

    summary: dict[str, Any]
    items: tuple[BaselineItem, ...]

    def as_dict(self) -> dict[str, Any]:
        """转为可写入 `baseline.json` 的字典。"""
        return {
            "schema_version": 1,
            "renderer": {"slot_supported": SLOT_SUPPORTED},
            "summary": self.summary,
            "items": [item.entry for item in self.items],
        }


def pick_primary(family: str, sensors: list[SensorSpec]) -> SensorSpec:
    """单槽位渲染器降级时挑选主传感器。

    radar/esm/jammer 取同名主槽位；eoir 取最大探测距离，避免选到近程 MAWS。
    """
    if family in {"radar", "esm", "jammer"}:
        for sensor in sensors:
            if sensor.slot_id == family:
                return sensor
    return max(
        sensors,
        key=lambda item: (item.range_km or 0.0, item.slot_id),
    )


def _mapped_params(sensor: SensorSpec, allow_unverified: bool) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    if sensor.range_km is not None:
        mapped["range_km"] = sensor.range_km
    if sensor.frequency_mhz is not None:
        mapped["frequency_mhz"] = sensor.frequency_mhz
    if sensor.power_w is not None:
        mapped["power_w"] = sensor.power_w
    if sensor.azimuth_beamwidth_deg is not None:
        mapped["azimuth_beamwidth_deg"] = sensor.azimuth_beamwidth_deg
    if sensor.elevation_beamwidth_deg is not None:
        mapped["elevation_beamwidth_deg"] = sensor.elevation_beamwidth_deg
    if allow_unverified:
        if sensor.unverified.get("prf_hz") is not None:
            mapped["prf_hz"] = sensor.unverified["prf_hz"]
        if sensor.unverified.get("pulse_width_raw") is not None:
            mapped["pulse_width_us"] = sensor.unverified["pulse_width_raw"]
    return mapped


def _merge_role_equipment(
    profile: PlatformProfile, refs: list[ComponentRef | str]
) -> tuple[list[ComponentRef | str], list[str]]:
    """按角色必备装备、`curated` 默认装备与 `extra_equipment` 补齐，保留带参引用优先。"""
    families = {getattr(item, "family", str(item)) for item in refs}
    additions: list[str] = []

    role = ROLE_BY_KEY.get(profile.role_key or "")
    if role is not None:
        for item in role.equipment:
            if item not in families:
                additions.append(item)
                families.add(item)
    for item in profile.default_equipment:
        if item in EQUIPMENT_FAMILIES and item not in families:
            additions.append(item)
            families.add(item)
    for item in profile.extra_equipment:
        if item in EQUIPMENT_FAMILIES and item not in families:
            additions.append(item)
            families.add(item)
    return [*refs, *additions], additions


def profile_to_component_refs(
    profile: PlatformProfile, *, allow_unverified: bool = False
) -> tuple[list[ComponentRef | str], AdapterReport]:
    """把 `PlatformProfile` 转成 `ComponentRef` 列表并产出降级报告。"""
    if profile.domain == "space":
        ignored = Counter(sensor.family for sensor in profile.sensors)
        orbit = profile.orbit
        return [], AdapterReport(
            tier=profile.tier,
            corpus_id=profile.corpus_id,
            skipped_reason="space_uses_geometric_sensor",
            orbit=orbit.to_dict() if orbit else None,
            orbit_fallback=orbit.fallback if orbit else "missing",
            space_domain_ignores_equipment=dict(ignored),
            ecc_mismatch=bool(orbit.ecc_mismatch) if orbit else False,
            subpoint_default=(
                orbit is None
                or orbit.subpoint_lat_deg is None
                or orbit.subpoint_lon_deg is None
            ),
        )

    grouped: dict[str, list[SensorSpec]] = {}
    for sensor in profile.sensors:
        grouped.setdefault(sensor.family, []).append(sensor)

    report = AdapterReport(
        tier=profile.tier,
        corpus_id=profile.corpus_id,
        role_unmapped=(
            profile.role_id
            if profile.role_key is None and profile.role_key_source == "unmapped"
            else None
        ),
    )
    refs: list[ComponentRef | str] = []
    for family, sensors in grouped.items():
        chosen = sensors
        if not SLOT_SUPPORTED and len(sensors) > 1:
            primary = pick_primary(family, sensors)
            chosen = [primary]
            report.slots_skipped[family] = [
                item.slot_id for item in sensors if item is not primary
            ]
        allowed = {parameter.name for parameter in get_component(family).parameters}
        for sensor in chosen:
            mapped = _mapped_params(sensor, allow_unverified)
            params = {key: value for key, value in mapped.items() if key in allowed}
            dropped = sorted(set(mapped) - set(params))
            if dropped:
                report.renderer_unsupported[sensor.slot_id] = dropped
            if sensor.frequency_mhz is None and family in {"radar", "esm", "jammer"}:
                report.data_missing.append(
                    {"slot_id": sensor.slot_id, "field": "frequency_mhz"}
                )
                report.frequency_fallback.append(sensor.slot_id)
            if sensor.range_km is None and family in {"radar", "eoir"}:
                report.data_missing.append(
                    {"slot_id": sensor.slot_id, "field": "range_km"}
                )
            kwargs: dict[str, Any] = {"params": params}
            if SLOT_SUPPORTED:
                kwargs["slot"] = sensor.slot_id
            refs.append(ComponentRef(family, **kwargs))

    merged, added = _merge_role_equipment(profile, refs)
    report.equipment_added = added
    return merged, report


def profile_to_platform_spec(
    profile: PlatformProfile,
    *,
    side: str = "blue",
    name: str | None = None,
    route: list[Waypoint] | None = None,
) -> tuple[PlatformSpec, AdapterReport]:
    """把 `PlatformProfile` 转成可用于渲染的 `PlatformSpec`。"""
    refs, report = profile_to_component_refs(profile)
    role = (
        profile.role_key
        if profile.role_key_source in {"curated", "direct", "approximate"}
        else None
    )
    kwargs: dict[str, Any] = {
        "name": name or profile.corpus_id or profile.key,
        "side": side,
        "domain": profile.domain,
        "role": role,
        "equipment": refs,
    }
    if profile.tier == "curated" and profile.key in MODEL_BY_KEY:
        kwargs["model"] = profile.key
    if profile.domain == "space":
        orbit = profile.orbit
        alt_km = orbit.alt_km if orbit else 550.0
        incl_deg = orbit.incl_deg if orbit else 90.0
        ecc = orbit.ecc if orbit else 0.0
        kwargs.update(
            {
                "orbit_alt_km": alt_km,
                "orbit_incl_deg": incl_deg,
                "orbit_ecc": ecc,
            }
        )
        if orbit and orbit.apo_alt_km is not None:
            kwargs["orbit_apo_alt_km"] = orbit.apo_alt_km
        if orbit and orbit.subpoint_lat_deg is not None and orbit.subpoint_lon_deg is not None:
            subpoint = (orbit.subpoint_lat_deg, orbit.subpoint_lon_deg)
            report.subpoint_default = False
        else:
            subpoint = DEFAULT_SUBPOINT
            report.subpoint_default = True
        kwargs["route"] = route or [
            Waypoint(lat=subpoint[0], lon=subpoint[1], alt_m=0.0, speed_kts=0.0)
        ]
    elif route:
        kwargs["route"] = route
    return PlatformSpec(**kwargs), report


def select_profiles(
    catalog: PlatformCatalog,
    *,
    ids: tuple[str, ...] = (),
    names: tuple[str, ...] = (),
) -> tuple[list[PlatformProfile], list[SelectionIssue], dict[str, dict[str, str]]]:
    """按精确 key 与名称选择平台档案，多义或未命中不猜。"""
    if not ids and not names:
        raise ValueError("至少要给一个 --ids 或 --names")

    chosen: list[PlatformProfile] = []
    seen: set[str] = set()
    issues: list[SelectionIssue] = []
    matches: dict[str, dict[str, str]] = {}

    def take(profile: PlatformProfile, query: str, kind: str) -> None:
        if profile.key not in seen:
            seen.add(profile.key)
            chosen.append(profile)
            matches[profile.key] = {"query": query, "kind": kind}

    for item in ids:
        text = item.strip()
        if not text:
            continue
        if text in catalog:
            take(catalog.get(text), text, "exact_key")
        else:
            issues.append(SelectionIssue(text, "miss"))

    for item in names:
        text = item.strip()
        if not text:
            continue
        resolution = catalog.resolve(text)
        if resolution.profile is not None:
            take(resolution.profile, text, resolution.kind)
        else:
            issues.append(
                SelectionIssue(text, resolution.kind, resolution.candidates)
            )
    return chosen, issues, matches


def build_asset_scenario(
    profiles: list[PlatformProfile],
    *,
    side: str = "blue",
    scenario: str = "asset",
    duration_sec: float = 300.0,
    queries: dict[str, dict[str, str]] | None = None,
) -> AssetScenarioBuild:
    """把选中的平台档案组装成部署态并渲染 `main.txt`。"""
    built: list[PlatformSpec] = []
    reports: list[AdapterReport] = []
    for profile in profiles:
        platform, report = profile_to_platform_spec(profile, side=side)
        built.append(platform)
        reports.append(report)

    laydown = Laydown(scenario=scenario, duration_sec=duration_sec, platforms=built)
    files = render(laydown)
    platform_rows = []
    for profile, platform, report in zip(profiles, built, reports):
        equipment = []
        for item in platform.equipment:
            if isinstance(item, ComponentRef):
                equipment.append({"family": item.family, "params": item.params})
            else:
                equipment.append({"family": str(item)})
        platform_rows.append(
            {
                "key": profile.key,
                "label": profile.label,
                "tier": profile.tier,
                "corpus_id": profile.corpus_id,
                "domain": profile.domain,
                "role_key": profile.role_key,
                "match": (queries or {}).get(profile.key),
                "equipment": equipment,
                "landed_params": sum(len(item.get("params", {})) for item in equipment),
                "skipped_reason": report.skipped_reason,
                "renderer_unsupported": report.renderer_unsupported,
                "data_missing": report.data_missing,
                "frequency_fallback": report.frequency_fallback,
                "slots_skipped": report.slots_skipped,
                "equipment_added": report.equipment_added,
                "role_unmapped": report.role_unmapped,
                "orbit_fallback": report.orbit_fallback,
                "subpoint_default": report.subpoint_default,
                "ecc_mismatch": report.ecc_mismatch,
            }
        )
    summary = {
        "platforms": len(platform_rows),
        "landed_params": sum(row["landed_params"] for row in platform_rows),
        "renderer_unsupported": sum(
            len(values) for row in platform_rows for values in row["renderer_unsupported"].values()
        ),
        "data_missing": sum(len(row["data_missing"]) for row in platform_rows),
        "slots_skipped": sum(
            len(values) for row in platform_rows for values in row["slots_skipped"].values()
        ),
        "equipment_added": sum(len(row["equipment_added"]) for row in platform_rows),
        "role_unmapped": sum(1 for row in platform_rows if row["role_unmapped"]),
        "orbit_fallback": sum(1 for row in platform_rows if row["orbit_fallback"]),
    }
    report = {
        "schema_version": 1,
        "scenario": scenario,
        "side": side,
        "duration_sec": duration_sec,
        "summary": summary,
        "platforms": platform_rows,
    }
    return AssetScenarioBuild(laydown=laydown, files=files, report=report)


def _score(profile: PlatformProfile) -> int:
    value = 2 if profile.tier == "curated" else 0
    for sensor in profile.sensors:
        if sensor.family == "radar":
            value += 3 if sensor.range_km is not None else 0
            value += 2 if sensor.frequency_mhz is not None else 0
        elif sensor.family in {"esm", "jammer"}:
            value += 2 if sensor.frequency_mhz is not None else 0
            value += 1 if sensor.range_km is not None else 0
        elif sensor.family == "eoir":
            value += 1 if sensor.range_km is not None else 0
    if "comm" in profile.extra_equipment or "comm" in profile.default_equipment:
        value += 1
    if profile.role_key_source in {"curated", "direct"}:
        value += 1
    return value


def sample_profiles(catalog: PlatformCatalog, *, per_role: int = 3) -> list[PlatformProfile]:
    """按 `role_id`（缺省用 `role_key`）每类取参数最完整的 N 条，确定性排序。"""
    if per_role < 1:
        raise ValueError("per_role 必须大于 0")
    grouped: dict[str, list[PlatformProfile]] = {}
    for profile in catalog:
        group_key = profile.role_id or profile.role_key or "unknown"
        grouped.setdefault(group_key, []).append(profile)
    chosen: list[PlatformProfile] = []
    for group_key in sorted(grouped):
        ranked = sorted(
            grouped[group_key],
            key=lambda item: (-_score(item), item.key),
        )
        chosen.extend(ranked[:per_role])
    return chosen


def run_asset_baseline(
    catalog: PlatformCatalog,
    *,
    per_role: int = 3,
    side: str = "blue",
    duration_sec: float = 300.0,
) -> AssetBaseline:
    """抽样并逐条生成 IR + `main.txt`，汇总参数落地与 IR 校验指纹。"""
    profiles = sample_profiles(catalog, per_role=per_role)
    items: list[BaselineItem] = []
    totals: Counter[str] = Counter()
    for profile in profiles:
        platform, report = profile_to_platform_spec(profile, side=side)
        laydown = Laydown(
            scenario=profile.key,
            duration_sec=duration_sec,
            platforms=[platform],
        )
        ir = build_ir(laydown)
        errors = validate_ir(ir)
        text = render(laydown)["main.txt"]
        landed = sum(len(getattr(item, "params", {})) for item in platform.equipment)
        unsupported = sum(len(values) for values in report.renderer_unsupported.values())
        skipped = sum(len(values) for values in report.slots_skipped.values())
        entry = {
            "key": profile.key,
            "tier": profile.tier,
            "corpus_id": profile.corpus_id,
            "role_id": profile.role_id,
            "role_key": profile.role_key,
            "domain": profile.domain,
            "score": _score(profile),
            "landed_params": landed,
            "renderer_unsupported": unsupported,
            "data_missing": len(report.data_missing),
            "slots_skipped": skipped,
            "equipment_added": len(report.equipment_added),
            "orbit_fallback": report.orbit_fallback,
            "ir_errors": errors,
            "main_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
        }
        totals.update(
            {
                "landed_params": landed,
                "renderer_unsupported": unsupported,
                "data_missing": len(report.data_missing),
                "slots_skipped": skipped,
                "equipment_added": len(report.equipment_added),
                "orbit_fallback": int(bool(report.orbit_fallback)),
                "ir_errors": len(errors),
            }
        )
        items.append(BaselineItem(entry=entry, main_text=text))

    summary = {
        "renderer": {"slot_supported": SLOT_SUPPORTED},
        "sampling": {
            "per_role": per_role,
            "groups": len({item.entry["role_id"] or item.entry["role_key"] for item in items}),
            "profiles": len(items),
        },
        "totals": dict(totals),
    }
    return AssetBaseline(summary=summary, items=tuple(items))


def write_asset_baseline(baseline: AssetBaseline, out_dir: str | Path) -> list[str]:
    """把抽样生成的 `main.txt` 与 `baseline.json` 写出到目录。"""
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    for item in baseline.items:
        directory = target / item.entry["key"]
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "output").mkdir(exist_ok=True)
        (directory / "main.txt").write_text(item.main_text, encoding="utf-8")
    (target / "baseline.json").write_text(
        json.dumps(baseline.as_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return [f"{len(baseline.items)} scenarios", "baseline.json"]


__all__ = [
    "AdapterReport",
    "AssetBaseline",
    "AssetScenarioBuild",
    "BaselineItem",
    "DEFAULT_SUBPOINT",
    "SLOT_SUPPORTED",
    "SelectionIssue",
    "build_asset_scenario",
    "pick_primary",
    "profile_to_component_refs",
    "profile_to_platform_spec",
    "run_asset_baseline",
    "sample_profiles",
    "select_profiles",
    "write_asset_baseline",
]
