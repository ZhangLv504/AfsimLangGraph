"""离线资产库编译器：校验并合并 `curated_overlay.json` 与 `equip_data/`。

把数据治理（语料完整性校验、武器域隔离、curated 与 corpus 的域/角色一致性
检查、轨道边界回退、未核验字段隔离）全部消化在编译期，让运行时 `PlatformCatalog`
只面对一份干净、强约束的资产快照。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from afsim_lg.assets.models import (
    SCHEMA_VERSION,
    OrbitSpec,
    PlatformProfile,
    SeekerSpec,
    SensorSpec,
    WeaponProfile,
)
from afsim_lg.config import PROJECT_ROOT

DEFAULT_OVERLAY_PATH = Path(__file__).resolve().parent / "curated_overlay.json"
DEFAULT_CORPUS_DIR = PROJECT_ROOT / "equip_data"
DEFAULT_COMPILED_PATH = PROJECT_ROOT / "data" / "catalog" / "platforms.compiled.json"
DEFAULT_COMPILED_WEAPONS_PATH = (
    PROJECT_ROOT / "data" / "catalog" / "weapons.compiled.json"
)

VALID_DOMAINS = frozenset({"air", "ground", "surface", "subsurface", "space"})
RENDER_FAMILIES = frozenset({"radar", "esm", "eoir", "jammer"})
COMPONENT_TYPES = frozenset(
    {"sensor", "comm", "processor", "router", "mover", "fuel", "weapon"}
)
SINGLETON_TYPES = frozenset({"mover", "fuel"})
ORBIT_SOURCES = frozenset({"profile", "boundary_default"})
EQUIPMENT_FAMILIES = frozenset(
    {
        "radar",
        "eoir",
        "esm",
        "jammer",
        "comm",
        "aam",
        "sam",
        "gun",
        "artillery",
        "rocket",
        "mortar",
        "spaa",
        "atgm",
        "arm",
        "tbm",
    }
)
DEFAULT_ORBIT = (550.0, 90.0, 0.0)
_ALIAS_SEP = re.compile(r"[\s_\-/\\·]+")

# 语料的导引头按 component_model_id 前缀分类；只认确定含义的前缀，
# 其余（鱼雷、激光照射、杂项）不进武器档案，避免语义错配。
SEEKER_PREFIXES: tuple[tuple[str, str], ...] = (
    ("sensor_active_radar_seeker", "active_radar"),
    ("sensor_sarh_seeker", "sarh"),
    ("sensor_tsarh_seeker", "sarh"),
    ("sensor_salh_seeker", "salh"),
    ("sensor_passive_radar_seeker", "passive_radar"),
    ("sensor_prk_15_passive_radar_seeker", "passive_radar"),
    ("sensor_ir_seeker", "ir"),
    ("sensor_iir_seeker", "ir"),
    ("sensor_eo_seeker", "ir"),
    ("sensor_ccd_seeker", "ir"),
    ("sensor_laser_spot_tracker", "laser"),
    ("sensor_torpedo_seeker", "torpedo"),
)


class CatalogCompileError(RuntimeError):
    """资产编译校验失败（语料损坏、overlay 绑定错配或别名冲突）。"""


def _norm_alias(text: str) -> str:
    return _ALIAS_SEP.sub("", unicodedata.normalize("NFKC", text).casefold())


def _read_json(path: Path) -> Any:
    if not path.is_file():
        raise CatalogCompileError(f"文件不存在：{path}")
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except json.JSONDecodeError as exc:
        raise CatalogCompileError(f"{path.name} 不是合法 JSON：{exc}") from exc


def _read_jsonl(path: Path) -> tuple[dict[str, Any], ...]:
    if not path.is_file():
        raise CatalogCompileError(f"语料文件不存在：{path}")
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise CatalogCompileError(
                    f"{path.name} 第 {line_no} 行不是合法 JSON：{exc}"
                ) from exc
    return tuple(rows)


def load_curated_overlay(path: Path | None = None) -> list[dict[str, Any]]:
    """读取并校验人工审校机型覆盖表。"""
    target = Path(path) if path is not None else DEFAULT_OVERLAY_PATH
    payload = _read_json(target)
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise CatalogCompileError(
            f"{target.name} 缺少合法 schema_version={SCHEMA_VERSION}"
        )
    models = payload.get("models")
    if not isinstance(models, list) or not models:
        raise CatalogCompileError(f"{target.name} models 必须是非空列表")

    seen_keys: set[str] = set()
    seen_corpus_ids: set[str] = set()
    alias_owners: dict[str, str] = {}
    for item in models:
        key = (item.get("key") or "").strip().lower()
        if not key:
            raise CatalogCompileError("curated_overlay 存在空 key")
        if key in seen_keys:
            raise CatalogCompileError(f"curated_overlay key 重复：{key}")
        seen_keys.add(key)

        domain = item.get("domain")
        if domain not in VALID_DOMAINS:
            raise CatalogCompileError(f"{key} 非法 domain：{domain}")
        if not item.get("role_key"):
            raise CatalogCompileError(f"{key} 缺少 role_key")
        if not item.get("label"):
            raise CatalogCompileError(f"{key} 缺少 label")
        in_prompt = item.get("in_prompt")
        if in_prompt is not None and not isinstance(in_prompt, bool):
            raise CatalogCompileError(f"{key} 非法 in_prompt：{in_prompt!r}")

        corpus_id = item.get("corpus_id")
        if corpus_id is not None:
            if not isinstance(corpus_id, str) or not corpus_id.strip():
                raise CatalogCompileError(f"{key} 非法 corpus_id：{corpus_id!r}")
            if corpus_id in seen_corpus_ids:
                raise CatalogCompileError(f"多个 curated 条目绑定同一 corpus_id：{corpus_id}")
            seen_corpus_ids.add(corpus_id)

        for alias in item.get("aliases") or ():
            norm = _norm_alias(alias)
            if not norm:
                raise CatalogCompileError(f"{key} 存在空别名：{alias!r}")
            owner = alias_owners.get(norm)
            if owner is not None and owner != key:
                raise CatalogCompileError(
                    f"curated 别名冲突：{alias!r} 同时属于 {owner} 与 {key}"
                )
            alias_owners[norm] = key
    return models


def _validate_corpus(
    specs: tuple[dict[str, Any], ...],
    models: dict[str, dict[str, Any]],
    roles: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """校验语料快照自身完整性，并返回按 equipment_id 建索引的字典。"""
    issues: list[str] = []
    index: dict[str, dict[str, Any]] = {}
    for spec in specs:
        eid = spec.get("equipment_id", "")
        if not eid:
            issues.append("存在缺少 equipment_id 的记录")
            continue
        if eid in index:
            issues.append(f"{eid}：equipment_id 重复")
            continue
        index[eid] = spec
        if spec.get("schema_version") != 1:
            issues.append(f"{eid}：schema_version={spec.get('schema_version')}")
        if spec.get("role_id") not in roles:
            issues.append(f"{eid}：role_id 不在 platform_roles.json 中：{spec.get('role_id')}")

        orbit = spec.get("orbit")
        if spec.get("domain") != "space":
            if orbit is not None:
                issues.append(f"{eid}：非 space 记录带 orbit")
        else:
            if orbit is None:
                issues.append(f"{eid}：space 记录缺少 orbit")
            else:
                if orbit.get("source") not in ORBIT_SOURCES:
                    issues.append(f"{eid}：orbit.source 非法 {orbit.get('source')}")
                alt = orbit.get("alt_km")
                perigee = orbit.get("perigee_alt_km")
                apo = orbit.get("apo_alt_km")
                if alt is None or perigee is None:
                    issues.append(f"{eid}：orbit 缺少 alt_km 或 perigee_alt_km")
                elif apo is not None and abs(perigee - (2 * alt - apo)) > 1e-6:
                    issues.append(f"{eid}：perigee_alt_km 不等于 2×alt−apo")
                if orbit.get("ecc_mismatch") and orbit.get("ecc_derived") is None:
                    issues.append(f"{eid}：ecc_mismatch=true 但缺少 ecc_derived")

        slots: set[str] = set()
        singleton: Counter[str] = Counter()
        for component in spec.get("components", []):
            slot = component.get("slot_id", "")
            if not slot:
                issues.append(f"{eid}：存在缺少 slot_id 的组件")
                continue
            if slot in slots:
                issues.append(f"{eid}：slot_id 重复 {slot}")
            slots.add(slot)
            if component.get("component_model_id") not in models:
                issues.append(f"{eid}：未知 component_model_id {component.get('component_model_id')}")
            kind = component.get("component_type")
            if kind not in COMPONENT_TYPES:
                issues.append(f"{eid}：未知 component_type {kind}")
            if kind in SINGLETON_TYPES:
                singleton[kind] += 1
            family = component.get("render_family")
            if family is not None and family not in RENDER_FAMILIES:
                issues.append(f"{eid}：未知 render_family {family}")
            if component.get("quantity", 0) < 1:
                issues.append(f"{eid}/{slot}：quantity 小于 1")
        for kind, count in singleton.items():
            if count > 1:
                issues.append(f"{eid}：{kind} 出现 {count} 次，最多 1 个")
    if issues:
        preview = "；".join(issues[:10])
        raise CatalogCompileError(f"equip_data 语料校验失败（共 {len(issues)} 项）：{preview}")
    return index


def _seeker_kind(model_id: str) -> str | None:
    """按型号前缀判定导引头类型；未知前缀返回 None，不猜测。"""
    for prefix, kind in SEEKER_PREFIXES:
        if model_id.startswith(prefix):
            return kind
    return None


def _clean_seekers(spec: dict[str, Any]) -> tuple[SeekerSpec, ...]:
    """从武器装备的 seeker 槽位提取可用导引头规格。

    只保留截获距离与频段这类已核验字段；`frequency_mhz` 与
    `frequency_band_mhz` 都缺的型号（如部分红外弹）仍保留类型，
    由渲染层决定能否使用。
    """
    seekers: list[SeekerSpec] = []
    for component in spec.get("components", []):
        slot = str(component.get("slot_id") or "")
        if not slot.startswith("seeker"):
            continue
        model_id = str(component.get("component_model_id") or "")
        kind = _seeker_kind(model_id)
        if kind is None:
            continue
        normalized = component.get("parameters_normalized") or {}
        range_km = normalized.get("range_km_afsim")
        if range_km is None:
            range_km = normalized.get("range_km")
        band = normalized.get("frequency_band_mhz")
        seekers.append(
            SeekerSpec(
                slot_id=slot,
                kind=kind,
                model_id=model_id,
                range_km=float(range_km) if range_km is not None else None,
                frequency_mhz=normalized.get("frequency_mhz"),
                band_mhz=(float(band[0]), float(band[1])) if band else None,
                power_w=normalized.get("power_w"),
                scan_interval_sec=normalized.get("scan_interval_sec"),
                resolution_angle_deg=normalized.get("resolution_angle_deg"),
            )
        )
    return tuple(seekers)


_WEAPON_BRACKET = re.compile(r"[\[【(（]([^\]】)）]*)[]】)）]")
# 泛称不允许作为别名，否则“空空导弹”这类需求会被解析成某台具体型号
_WEAPON_GENERIC = frozenset(
    {
        "aam", "sam", "asm", "ssm", "agm", "ir", "rf", "missile",
        "bvraam", "wvr", "导弹", "空空导弹", "地空导弹", "反舰导弹", "巡航导弹",
    }
)


def _weapon_aliases(name_en: str, name_zh: str) -> tuple[str, ...]:
    """从武器名称派生可被需求原文命中的型号别名。

    语料名称常写成 `AIM-120C-5 AMRAAM P3I.2` 或
    `AA-10 Alamo A [R-27R, MR TSARH]`，而用户原文通常只写
    `AIM-120C-5` / `R-27R`，因此把括号内分段与首个型号词都收进来。
    """
    parts: list[str] = []
    for text in (name_en, name_zh):
        if not text:
            continue
        for match in _WEAPON_BRACKET.finditer(text):
            for piece in re.split(r"[,，/]", match.group(1)):
                if piece.strip():
                    parts.append(piece.strip())
        plain = _WEAPON_BRACKET.sub(" ", text).strip()
        tokens = plain.split()
        if tokens:
            parts.append(tokens[0])
        if plain:
            parts.append(plain)
    seen: set[str] = set()
    aliases: list[str] = []
    for part in parts:
        cleaned = re.sub(r"\s+", " ", part).strip(" ,，.。")
        key = cleaned.casefold()
        if len(cleaned) < 3 or key in _WEAPON_GENERIC or key in seen:
            continue
        seen.add(key)
        aliases.append(cleaned)
    return tuple(aliases)


def _weapon_profiles(corpus_index: dict[str, dict[str, Any]]) -> list[WeaponProfile]:
    """从武器域语料生成武器档案；没有可识别导引头的记录不进入档案。"""
    weapons: list[WeaponProfile] = []
    for eid, spec in corpus_index.items():
        if spec.get("domain") != "weapon":
            continue
        seekers = _clean_seekers(spec)
        if not seekers:
            continue
        name_en = str(spec.get("name_en") or "")
        name_zh = str(spec.get("name_zh") or "")
        weapons.append(
            WeaponProfile(
                key=eid,
                label=str(name_zh or name_en or eid),
                name_en=name_en,
                name_zh=name_zh,
                role_key=spec.get("role_key"),
                role_id=str(spec.get("role_id") or ""),
                aliases=_weapon_aliases(name_en, name_zh),
                seekers=seekers,
            )
        )
    return weapons


def _clean_sensors(spec: dict[str, Any]) -> tuple[SensorSpec, ...]:
    sensors: list[SensorSpec] = []
    for component in spec.get("components", []):
        family = component.get("render_family")
        if family not in RENDER_FAMILIES:
            continue
        normalized = component.get("parameters_normalized") or {}
        range_km = normalized.get("range_km_afsim")
        if range_km is None:
            range_km = normalized.get("range_km")
        unverified = {
            key: normalized[key]
            for key in ("prf_hz", "pulse_width_raw", "pulse_width_unit")
            if normalized.get(key) is not None
        }
        sensors.append(
            SensorSpec(
                slot_id=str(component["slot_id"]),
                family=str(family),
                model_id=str(component.get("component_model_id") or ""),
                range_km=float(range_km) if range_km is not None else None,
                range_clamped=bool(normalized.get("range_clamped", False)),
                frequency_mhz=(
                    float(normalized["frequency_mhz"])
                    if normalized.get("frequency_mhz") is not None
                    else None
                ),
                power_w=(
                    float(normalized["power_w"])
                    if normalized.get("power_w") is not None
                    else None
                ),
                azimuth_beamwidth_deg=(
                    float(normalized["azimuth_beamwidth_deg"])
                    if normalized.get("azimuth_beamwidth_deg") is not None
                    else None
                ),
                elevation_beamwidth_deg=(
                    float(normalized["elevation_beamwidth_deg"])
                    if normalized.get("elevation_beamwidth_deg") is not None
                    else None
                ),
                unverified=unverified,
            )
        )
    return tuple(sensors)


def _clean_extra_equipment(spec: dict[str, Any]) -> tuple[str, ...]:
    """提取非传感器的显式装备槽位（comm 或 infantry/utility 兜底装备）。"""
    extras: list[str] = []
    seen: set[str] = set()
    for component in spec.get("components", []):
        if component.get("component_type") == "comm" and "comm" not in seen:
            extras.append("comm")
            seen.add("comm")
        slot = str(component.get("slot_id") or "")
        if slot in EQUIPMENT_FAMILIES and slot not in RENDER_FAMILIES and slot not in seen:
            extras.append(slot)
            seen.add(slot)
    return tuple(extras)


def _clean_orbit(spec: dict[str, Any]) -> OrbitSpec | None:
    if spec.get("domain") != "space":
        return None
    orbit = spec.get("orbit")
    if not orbit:
        return OrbitSpec(
            alt_km=DEFAULT_ORBIT[0],
            incl_deg=DEFAULT_ORBIT[1],
            ecc=DEFAULT_ORBIT[2],
            fallback="missing",
        )
    sub_lat = orbit.get("subpoint_lat_deg")
    sub_lon = orbit.get("subpoint_lon_deg")
    if orbit.get("source") == "boundary_default":
        return OrbitSpec(
            alt_km=DEFAULT_ORBIT[0],
            incl_deg=DEFAULT_ORBIT[1],
            ecc=DEFAULT_ORBIT[2],
            fallback="boundary_default",
            ecc_mismatch=bool(orbit.get("ecc_mismatch", False)),
            subpoint_lat_deg=float(sub_lat) if sub_lat is not None else None,
            subpoint_lon_deg=float(sub_lon) if sub_lon is not None else None,
        )
    apo = orbit.get("apo_alt_km")
    ecc = orbit.get("ecc_derived") if apo is not None else orbit.get("ecc")
    return OrbitSpec(
        alt_km=float(orbit["perigee_alt_km"]),
        incl_deg=float(orbit["incl_deg"]),
        ecc=float(ecc or 0.0),
        apo_alt_km=float(apo) if apo is not None else None,
        fallback=None,
        ecc_mismatch=bool(orbit.get("ecc_mismatch", False)),
        subpoint_lat_deg=float(sub_lat) if sub_lat is not None else None,
        subpoint_lon_deg=float(sub_lon) if sub_lon is not None else None,
    )


def _data_notes(spec: dict[str, Any], sensors: tuple[SensorSpec, ...], orbit: OrbitSpec | None) -> tuple[str, ...]:
    notes: list[str] = []
    if spec.get("role_key_source") == "approximate":
        notes.append(f"role_approximate:{spec.get('role_key_note') or spec.get('role_id')}")
    elif spec.get("role_key_source") == "unmapped":
        notes.append(f"role_unmapped:{spec.get('role_id')}")
    if any(sensor.range_clamped for sensor in sensors):
        notes.append("range_clamped_1000km")
    if any(sensor.unverified for sensor in sensors):
        notes.append("has_unverified_prf_or_pw")
    if orbit is not None:
        if orbit.fallback:
            notes.append(f"orbit_fallback:{orbit.fallback}")
        if orbit.ecc_mismatch:
            notes.append("orbit_ecc_mismatch_used_derived")
    return tuple(notes)


def compile_catalog(
    *,
    overlay_path: Path | None = None,
    corpus_dir: Path | None = None,
    require_corpus: bool = True,
) -> dict[str, Any]:
    """编译人工审校表与 CMO 语料，产出干净的运行时资产包。

    Args:
        overlay_path: `curated_overlay.json` 路径。
        corpus_dir: `equip_data/` 目录路径。
        require_corpus: 为 False 且语料不存在时，降级仅编译 `curated` 19 型。

    Returns:
        包含 `schema_version`、`summary`、`profiles` 的字典。

    Raises:
        CatalogCompileError: 语料校验失败、绑定错配或必需语料缺失。
    """
    overlay = load_curated_overlay(overlay_path)
    base_corpus = Path(corpus_dir) if corpus_dir is not None else DEFAULT_CORPUS_DIR
    specs_file = base_corpus / "equipment_specs.jsonl"

    corpus_index: dict[str, dict[str, Any]] = {}
    corpus_present = specs_file.is_file()
    if require_corpus and not corpus_present:
        raise CatalogCompileError(f"缺少装备语料：{specs_file}")
    if corpus_present:
        specs = _read_jsonl(specs_file)
        models = {
            row["component_model_id"]: row
            for row in _read_jsonl(base_corpus / "data" / "composition" / "component_models.jsonl")
        }
        roles_raw = _read_json(base_corpus / "data" / "composition" / "platform_roles.json")
        roles = {row["role_id"]: row for row in roles_raw}
        corpus_index = _validate_corpus(specs, models, roles)

    profiles: list[PlatformProfile] = []
    claimed_corpus_ids: set[str] = set()

    for entry in overlay:
        key = entry["key"].strip().lower()
        corpus_id = entry.get("corpus_id")
        sensors: tuple[SensorSpec, ...] = ()
        extra_equipment: tuple[str, ...] = ()
        orbit: OrbitSpec | None = None
        name_en = ""
        name_zh = ""
        role_id = ""
        notes: list[str] = []

        if corpus_id is not None and corpus_present:
            spec = corpus_index.get(corpus_id)
            if spec is None:
                raise CatalogCompileError(f"{key} 绑定的 corpus_id 不存在：{corpus_id}")
            # 硬校验域与角色一致，防止像 z10（直升机）错绑到阿曼 z_10 导弹艇
            if spec["domain"] == "weapon":
                raise CatalogCompileError(f"{key} 不能绑定武器域语料：{corpus_id}")
            if spec["domain"] != entry["domain"]:
                raise CatalogCompileError(
                    f"{key} 域不匹配：curated={entry['domain']}，corpus({corpus_id})={spec['domain']}"
                )
            if spec.get("role_key") != entry["role_key"]:
                raise CatalogCompileError(
                    f"{key} 角色不匹配：curated={entry['role_key']}，corpus({corpus_id})={spec.get('role_key')}"
                )
            claimed_corpus_ids.add(corpus_id)
            sensors = _clean_sensors(spec)
            extra_equipment = _clean_extra_equipment(spec)
            orbit = _clean_orbit(spec)
            name_en = str(spec.get("name_en") or "")
            name_zh = str(spec.get("name_zh") or "")
            role_id = str(spec.get("role_id") or "")
            notes = list(_data_notes(spec, sensors, orbit))

        profiles.append(
            PlatformProfile(
                key=key,
                label=str(entry["label"]),
                tier="curated",
                domain=str(entry["domain"]),
                role_key=str(entry["role_key"]),
                role_key_source="curated",
                role_id=role_id,
                corpus_id=corpus_id,
                name_en=name_en,
                name_zh=name_zh,
                aliases=tuple(entry.get("aliases") or ()),
                radar_rcs_m2=entry.get("radar_rcs_m2"),
                radar_range_km=entry.get("radar_range_km"),
                alt_m=tuple(entry["alt_m"]) if entry.get("alt_m") else None,
                speed_kts=tuple(entry["speed_kts"]) if entry.get("speed_kts") else None,
                default_equipment=tuple(entry.get("default_equipment") or ()),
                extra_equipment=extra_equipment,
                sensors=sensors,
                orbit=orbit,
                data_notes=tuple(notes),
            )
        )

    weapons_excluded = 0
    for eid, spec in corpus_index.items():
        if spec["domain"] == "weapon":
            weapons_excluded += 1
            continue
        if eid in claimed_corpus_ids:
            continue
        sensors = _clean_sensors(spec)
        extra_equipment = _clean_extra_equipment(spec)
        orbit = _clean_orbit(spec)
        profiles.append(
            PlatformProfile(
                key=eid,
                label=str(spec.get("name_zh") or spec.get("name_en") or eid),
                tier="corpus",
                domain=str(spec["domain"]),
                role_key=spec.get("role_key"),
                role_key_source=str(spec.get("role_key_source") or "unmapped"),
                role_id=str(spec.get("role_id") or ""),
                corpus_id=eid,
                name_en=str(spec.get("name_en") or ""),
                name_zh=str(spec.get("name_zh") or ""),
                extra_equipment=extra_equipment,
                sensors=sensors,
                orbit=orbit,
                data_notes=_data_notes(spec, sensors, orbit),
            )
        )

    weapons = _weapon_profiles(corpus_index)
    by_tier = Counter(profile.tier for profile in profiles)
    by_domain = Counter(profile.domain for profile in profiles)
    seeker_kinds = Counter(
        seeker.kind for weapon in weapons for seeker in weapon.seekers
    )
    summary = {
        "total_profiles": len(profiles),
        "by_tier": dict(by_tier),
        "by_domain": dict(by_domain),
        "weapons_excluded": weapons_excluded,
        "corpus_loaded": corpus_present,
        "curated_bound_to_corpus": sum(
            1 for profile in profiles if profile.tier == "curated" and profile.corpus_id
        ),
        "weapons_with_seeker": len(weapons),
        "seeker_kinds": dict(seeker_kinds),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "summary": summary,
        "profiles": [profile.to_dict() for profile in profiles],
        "weapons": [weapon.to_dict() for weapon in weapons],
    }


def write_compiled_catalog(
    compiled: dict[str, Any], out_path: Path | None = None
) -> Path:
    """把平台资产包写盘；武器档案单独成文件，不混进平台目录。"""
    target = Path(out_path) if out_path is not None else DEFAULT_COMPILED_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in compiled.items() if key != "weapons"}
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return target


def write_compiled_weapons(
    compiled: dict[str, Any], out_path: Path | None = None
) -> Path:
    """把武器与导引头档案写盘。"""
    target = (
        Path(out_path) if out_path is not None else DEFAULT_COMPILED_WEAPONS_PATH
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    weapons = compiled.get("weapons") or []
    payload = {
        "schema_version": compiled["schema_version"],
        "summary": {
            "total_weapons": len(weapons),
            "by_seeker_kind": dict(
                Counter(
                    seeker["kind"]
                    for weapon in weapons
                    for seeker in weapon.get("seekers", [])
                )
            ),
        },
        "weapons": weapons,
    }
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return target


__all__ = [
    "CatalogCompileError",
    "DEFAULT_COMPILED_PATH",
    "DEFAULT_COMPILED_WEAPONS_PATH",
    "DEFAULT_CORPUS_DIR",
    "DEFAULT_OVERLAY_PATH",
    "compile_catalog",
    "load_curated_overlay",
    "write_compiled_catalog",
    "write_compiled_weapons",
]
