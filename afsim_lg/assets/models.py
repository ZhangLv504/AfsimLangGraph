"""统一资产库的数据模型：冻结、可序列化、无外部业务层依赖。

把经过审校的 `curated` 机型与来自 `equip_data` 的 `corpus` 平台统一表达为
`PlatformProfile`，并用 `SensorSpec` / `OrbitSpec` 显式隔离未核验字段与
降级默认值，防止原始语料里的脏字段直接污染主线。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class SensorSpec:
    """平台挂载的一路传感器或电子战设备规格。"""

    slot_id: str
    family: str
    model_id: str = ""
    range_km: float | None = None
    range_clamped: bool = False
    frequency_mhz: float | None = None
    power_w: float | None = None
    azimuth_beamwidth_deg: float | None = None
    elevation_beamwidth_deg: float | None = None
    unverified: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """转为可写进编译产物的纯字典。"""
        return {
            "slot_id": self.slot_id,
            "family": self.family,
            "model_id": self.model_id,
            "range_km": self.range_km,
            "range_clamped": self.range_clamped,
            "frequency_mhz": self.frequency_mhz,
            "power_w": self.power_w,
            "azimuth_beamwidth_deg": self.azimuth_beamwidth_deg,
            "elevation_beamwidth_deg": self.elevation_beamwidth_deg,
            "unverified": dict(self.unverified),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SensorSpec:
        """从编译产物恢复 SensorSpec。"""
        return cls(
            slot_id=str(data["slot_id"]),
            family=str(data["family"]),
            model_id=str(data.get("model_id") or ""),
            range_km=data.get("range_km"),
            range_clamped=bool(data.get("range_clamped", False)),
            frequency_mhz=data.get("frequency_mhz"),
            power_w=data.get("power_w"),
            azimuth_beamwidth_deg=data.get("azimuth_beamwidth_deg"),
            elevation_beamwidth_deg=data.get("elevation_beamwidth_deg"),
            unverified=dict(data.get("unverified") or {}),
        )


@dataclass(frozen=True, slots=True)
class OrbitSpec:
    """已清洗的卫星轨道规格，已处理边界默认值与偏心率自洽。"""

    alt_km: float
    incl_deg: float
    ecc: float = 0.0
    apo_alt_km: float | None = None
    fallback: str | None = None
    ecc_mismatch: bool = False
    subpoint_lat_deg: float | None = None
    subpoint_lon_deg: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """转为可写进编译产物的纯字典。"""
        return {
            "alt_km": self.alt_km,
            "incl_deg": self.incl_deg,
            "ecc": self.ecc,
            "apo_alt_km": self.apo_alt_km,
            "fallback": self.fallback,
            "ecc_mismatch": self.ecc_mismatch,
            "subpoint_lat_deg": self.subpoint_lat_deg,
            "subpoint_lon_deg": self.subpoint_lon_deg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OrbitSpec:
        """从编译产物恢复 OrbitSpec。"""
        return cls(
            alt_km=float(data["alt_km"]),
            incl_deg=float(data["incl_deg"]),
            ecc=float(data.get("ecc", 0.0)),
            apo_alt_km=data.get("apo_alt_km"),
            fallback=data.get("fallback"),
            ecc_mismatch=bool(data.get("ecc_mismatch", False)),
            subpoint_lat_deg=data.get("subpoint_lat_deg"),
            subpoint_lon_deg=data.get("subpoint_lon_deg"),
        )


@dataclass(frozen=True, slots=True)
class PlatformProfile:
    """统一平台资产档案，合并人工审校指标与语料传感器参数。"""

    key: str
    label: str
    tier: Literal["curated", "corpus"]
    domain: str
    role_key: str | None
    role_key_source: str
    role_id: str = ""
    corpus_id: str | None = None
    name_en: str = ""
    name_zh: str = ""
    aliases: tuple[str, ...] = ()
    radar_rcs_m2: float | None = None
    radar_range_km: float | None = None
    alt_m: tuple[float, float] | None = None
    speed_kts: tuple[float, float] | None = None
    default_equipment: tuple[str, ...] = ()
    extra_equipment: tuple[str, ...] = ()
    sensors: tuple[SensorSpec, ...] = ()
    orbit: OrbitSpec | None = None
    data_notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """转为可写进编译产物的纯字典。"""
        return {
            "key": self.key,
            "label": self.label,
            "tier": self.tier,
            "domain": self.domain,
            "role_key": self.role_key,
            "role_key_source": self.role_key_source,
            "role_id": self.role_id,
            "corpus_id": self.corpus_id,
            "name_en": self.name_en,
            "name_zh": self.name_zh,
            "aliases": list(self.aliases),
            "radar_rcs_m2": self.radar_rcs_m2,
            "radar_range_km": self.radar_range_km,
            "alt_m": list(self.alt_m) if self.alt_m is not None else None,
            "speed_kts": list(self.speed_kts) if self.speed_kts is not None else None,
            "default_equipment": list(self.default_equipment),
            "extra_equipment": list(self.extra_equipment),
            "sensors": [sensor.to_dict() for sensor in self.sensors],
            "orbit": self.orbit.to_dict() if self.orbit is not None else None,
            "data_notes": list(self.data_notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlatformProfile:
        """从编译产物恢复 PlatformProfile。"""
        alt_m = data.get("alt_m")
        speed_kts = data.get("speed_kts")
        orbit = data.get("orbit")
        return cls(
            key=str(data["key"]),
            label=str(data["label"]),
            tier=data["tier"],
            domain=str(data["domain"]),
            role_key=data.get("role_key"),
            role_key_source=str(data.get("role_key_source") or "unmapped"),
            role_id=str(data.get("role_id") or ""),
            corpus_id=data.get("corpus_id"),
            name_en=str(data.get("name_en") or ""),
            name_zh=str(data.get("name_zh") or ""),
            aliases=tuple(data.get("aliases") or ()),
            radar_rcs_m2=data.get("radar_rcs_m2"),
            radar_range_km=data.get("radar_range_km"),
            alt_m=(float(alt_m[0]), float(alt_m[1])) if alt_m else None,
            speed_kts=(float(speed_kts[0]), float(speed_kts[1])) if speed_kts else None,
            default_equipment=tuple(data.get("default_equipment") or ()),
            extra_equipment=tuple(data.get("extra_equipment") or ()),
            sensors=tuple(SensorSpec.from_dict(item) for item in data.get("sensors") or ()),
            orbit=OrbitSpec.from_dict(orbit) if orbit else None,
            data_notes=tuple(data.get("data_notes") or ()),
        )


@dataclass(frozen=True, slots=True)
class SeekerSpec:
    """武器导引头规格。

    只承载已核验的截获距离与频段参数；CMO 的 PRF、脉宽等单位未核验字段
    不进这个结构，避免渲染层误用。
    """

    slot_id: str
    kind: str
    model_id: str = ""
    range_km: float | None = None
    frequency_mhz: float | None = None
    band_mhz: tuple[float, float] | None = None
    power_w: float | None = None
    scan_interval_sec: float | None = None
    resolution_angle_deg: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """转为可写进编译产物的纯字典。"""
        return {
            "slot_id": self.slot_id,
            "kind": self.kind,
            "model_id": self.model_id,
            "range_km": self.range_km,
            "frequency_mhz": self.frequency_mhz,
            "band_mhz": list(self.band_mhz) if self.band_mhz else None,
            "power_w": self.power_w,
            "scan_interval_sec": self.scan_interval_sec,
            "resolution_angle_deg": self.resolution_angle_deg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SeekerSpec:
        """从编译产物恢复 SeekerSpec。"""
        band = data.get("band_mhz")
        return cls(
            slot_id=str(data["slot_id"]),
            kind=str(data["kind"]),
            model_id=str(data.get("model_id") or ""),
            range_km=data.get("range_km"),
            frequency_mhz=data.get("frequency_mhz"),
            band_mhz=(float(band[0]), float(band[1])) if band else None,
            power_w=data.get("power_w"),
            scan_interval_sec=data.get("scan_interval_sec"),
            resolution_angle_deg=data.get("resolution_angle_deg"),
        )


@dataclass(frozen=True, slots=True)
class WeaponProfile:
    """统一武器档案：只保留可由需求原文点名的型号与其导引头。"""

    key: str
    label: str
    name_en: str = ""
    name_zh: str = ""
    role_key: str | None = None
    role_id: str = ""
    aliases: tuple[str, ...] = ()
    seekers: tuple[SeekerSpec, ...] = ()
    data_notes: tuple[str, ...] = ()

    @property
    def active_radar_seeker(self) -> SeekerSpec | None:
        """返回首个主动雷达导引头；没有时返回 None。"""
        return next(
            (seeker for seeker in self.seekers if seeker.kind == "active_radar"),
            None,
        )

    @property
    def search_terms(self) -> tuple[str, ...]:
        """原文匹配词：别名 + 中英文名 + 标签，去重并保持顺序。"""
        terms: list[str] = []
        for term in (*self.aliases, self.name_en, self.name_zh, self.label):
            if term and term not in terms:
                terms.append(term)
        return tuple(terms)

    def to_dict(self) -> dict[str, Any]:
        """转为可写进编译产物的纯字典。"""
        return {
            "key": self.key,
            "label": self.label,
            "name_en": self.name_en,
            "name_zh": self.name_zh,
            "role_key": self.role_key,
            "role_id": self.role_id,
            "aliases": list(self.aliases),
            "seekers": [seeker.to_dict() for seeker in self.seekers],
            "data_notes": list(self.data_notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WeaponProfile:
        """从编译产物恢复 WeaponProfile。"""
        return cls(
            key=str(data["key"]),
            label=str(data["label"]),
            name_en=str(data.get("name_en") or ""),
            name_zh=str(data.get("name_zh") or ""),
            role_key=data.get("role_key"),
            role_id=str(data.get("role_id") or ""),
            aliases=tuple(data.get("aliases") or ()),
            seekers=tuple(SeekerSpec.from_dict(item) for item in data.get("seekers") or ()),
            data_notes=tuple(data.get("data_notes") or ()),
        )


@dataclass(frozen=True, slots=True)
class Resolution:
    """一次平台名称解析的结果。

    Attributes:
        profile: 命中的平台档案；多义或未命中时为 None。
        kind: 命中类型或失败状态（exact_key / curated_alias / exact_name /
            normalized / alias / token / ambiguous / miss）。
        candidates: 多义时的候选主键列表。
    """

    profile: PlatformProfile | None
    kind: str
    candidates: tuple[str, ...] = ()


__all__ = [
    "OrbitSpec",
    "PlatformProfile",
    "Resolution",
    "SCHEMA_VERSION",
    "SeekerSpec",
    "SensorSpec",
    "WeaponProfile",
]
