"""兵力部署态 v2：域判别平台、组件引用与一等关系实体。"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Union, get_args

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_core import core_schema

from afsim_lg import SCHEMA_VERSION
from afsim_lg.domain.tactics import BehaviorRule, MemberSlot, UnmappedBehavior

Side = Literal["red", "blue", "green", "white"]
Domain = Literal["air", "ground", "surface", "subsurface", "space"]
Equipment = Literal[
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
]

MAX_PLATFORM_COUNT = 200
MAX_WAVE_INTERVAL_SEC = 86400.0
DEFAULT_ORBIT_ALT_KM = 550.0
DEFAULT_ORBIT_INCL_DEG = 90.0


class ComponentRef(str):
    """按 family 兼容旧装备字符串，同时承载注册表变体、参数与多槽位名称。"""

    def __new__(
        cls,
        family: str,
        variant: str | None = None,
        params: Mapping[str, Any] | None = None,
        slot: str | None = None,
    ):
        if family not in get_args(Equipment):
            raise ValueError(f"未知装备族：{family}")
        if variant is not None and (not isinstance(variant, str) or not variant):
            raise ValueError("variant 必须是非空字符串")
        if slot is not None and (not isinstance(slot, str) or not slot):
            raise ValueError("slot 必须是非空字符串")
        if params is not None and not isinstance(params, Mapping):
            raise ValueError("组件参数必须是对象")
        values = dict(params or {})
        if not all(isinstance(key, str) for key in values):
            raise ValueError("组件参数名必须是字符串")
        try:
            json.dumps(values, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("组件参数必须是有限 JSON 值") from exc
        obj = super().__new__(cls, family)
        obj.variant = variant
        obj.params = values
        obj.slot = slot
        return obj

    @property
    def family(self) -> str:
        return str(self)

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type, handler):
        def validate(value):
            if isinstance(value, cls):
                return value
            if isinstance(value, str):
                return cls(value)
            if isinstance(value, Mapping):
                return cls(
                    value.get("family"),
                    value.get("variant"),
                    value.get("params"),
                    value.get("slot"),
                )
            raise ValueError("装备必须是 family 字符串或 ComponentRef 对象")

        return core_schema.no_info_plain_validator_function(validate)

    @classmethod
    def __get_pydantic_json_schema__(cls, schema, handler):
        return {
            "anyOf": [
                {"type": "string", "enum": list(get_args(Equipment))},
                {
                    "type": "object",
                    "properties": {
                        "family": {"type": "string", "enum": list(get_args(Equipment))},
                        "variant": {"type": "string"},
                        "params": {"type": "object"},
                        "slot": {"type": "string"},
                    },
                    "required": ["family"],
                    "additionalProperties": False,
                },
            ]
        }


class SeekerParams(BaseModel):
    """弹载导引头参数：只保留渲染需要的已核验字段。"""

    model_key: str
    label: str = ""
    kind: Literal["active_radar", "sarh", "passive_radar", "ir", "laser", "torpedo", "salh"]
    range_km: float | None = Field(default=None, gt=0)
    frequency_mhz: float | None = Field(default=None, gt=0)
    band_mhz: tuple[float, float] | None = None
    power_w: float | None = Field(default=None, gt=0)
    scan_interval_sec: float | None = Field(default=None, gt=0)
    resolution_angle_deg: float | None = Field(default=None, gt=0)


class Waypoint(BaseModel):
    """航路点：十进制度坐标，高度米，速度节。"""

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    alt_m: float = Field(default=0.0, ge=-1000, le=40000)
    speed_kts: float | None = Field(default=None, ge=0, le=3000)


class RelativePlacement(BaseModel):
    """相对参照平台的部署位置。"""

    anchor: str
    bearing_deg: float = Field(ge=0, lt=360)
    distance_km: float = Field(gt=0, le=2000)


class WaveFields(BaseModel):
    """所有域共用的分批入场字段。"""

    wave_count: int = Field(default=1, ge=1, le=12)
    wave_interval_sec: float = Field(default=0.0, ge=0, le=MAX_WAVE_INTERVAL_SEC)
    wave_intervals: list[float] = Field(default_factory=list, max_length=11)
    wave_start_sec: float = Field(default=0.0, ge=0.0, le=86400.0)

    @field_validator("wave_intervals")
    @classmethod
    def clamp_wave_intervals(cls, value: list[float]) -> list[float]:
        return [item for item in value if 0.0 <= item <= MAX_WAVE_INTERVAL_SEC]


class WeaponLoadout(BaseModel):
    """火力平台的载弹、射程与装填字段。"""

    weapon_quantity: int = Field(default=2, ge=1, le=48)
    weapon_range_km: float | None = Field(default=None, gt=0, le=500)
    magazine_depth: int = Field(default=2, ge=1, le=24)
    reload_increment: int | None = Field(default=None, ge=1, le=24)
    # 需求点名武器型号时才有值；None 表示继续用 perfect tracker
    weapon_seeker: SeekerParams | None = None


class GroundOrgFields(BaseModel):
    """地面平台的内部编制字段。"""

    org_unit: str | None = None
    org_companies: int = Field(default=0, ge=0, le=64)
    org_battalions: int = Field(default=0, ge=0, le=64)
    org_per_unit: int = Field(default=0, ge=0, le=MAX_PLATFORM_COUNT)
    # 混编营（B-3）：本声明各连长车的上级营长车所属声明名；仅归一化写入
    org_parent_platform: str | None = None


class FormationSlot(BaseModel):
    """单个实例相对长机/参考点的局部航向系槽位（米）。

    只存参考航向无关的 ``(forward_m, right_m)``：渲染/取证时按最终参考
    航向旋转为地理坐标（见 `laydown/layout.py`），不在归一化阶段提前
    烘焙为经纬度，避免与后续航向归一化 Pass 的时序耦合。
    """

    forward_m: float
    right_m: float


class LayoutSpec(BaseModel):
    """同型多实例的布势输入参数；归一化后展开为 `formation_slots`。

    ``layout=None`` 且 ``formation_slots=[]`` 是默认值（旧直线展开）；一旦
    给出 `layout`，Pass 会把它展开成等长的局部槽位并写入 `Laydown`。
    """

    shape: Literal["line", "column", "wedge", "diamond", "echelon", "grid"] = "line"
    spacing_m: float | None = Field(default=None, gt=0)
    files: int | None = Field(default=None, ge=1, le=MAX_PLATFORM_COUNT)
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    # grid/集结以锚点为中心；战术队形与旧 line 以长机/首车为锚点
    center_on_anchor: bool = False
    jitter_m: float = Field(default=0.0, ge=0)


class SpaceFields(BaseModel):
    """卫星轨道与单次变轨字段。"""

    orbit_alt_km: float = Field(default=DEFAULT_ORBIT_ALT_KM, ge=150.0, le=40000.0)
    orbit_incl_deg: float = Field(default=DEFAULT_ORBIT_INCL_DEG, ge=0.0, le=180.0)
    orbit_ecc: float = Field(default=0.0, ge=0.0, le=0.9)
    orbit_apo_alt_km: float | None = Field(default=None, gt=0, le=40000)
    orbit_tle: list[str] = Field(default_factory=list, max_length=2)
    orbit_burn_sec: float | None = Field(default=None, ge=0, le=86400)
    orbit_burn_dv_mps: float | None = Field(default=None, gt=0, le=3000)


_DOMAIN_DEFAULTS: dict[str, Any] = {
    "org_unit": None,
    "org_companies": 0,
    "org_battalions": 0,
    "org_per_unit": 0,
    "org_parent_platform": None,
    "orbit_alt_km": DEFAULT_ORBIT_ALT_KM,
    "orbit_incl_deg": DEFAULT_ORBIT_INCL_DEG,
    "orbit_ecc": 0.0,
    "orbit_apo_alt_km": None,
    "orbit_tle": [],
    "orbit_burn_sec": None,
    "orbit_burn_dv_mps": None,
}


class PlatformSpec(BaseModel):
    """平台公共字段；直接构造时按 domain 分派到具体域模型。"""

    name: str
    side: Side
    role: str | None = None
    model: str | None = None
    # 原文点名的装备型号原词（可超出 19 个内置机型）；asset_key 由归一化链接后写入
    model_mention: str | None = None
    asset_key: str | None = None
    domain: Domain = "air"
    count: int = Field(default=1, ge=1, le=MAX_PLATFORM_COUNT)
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    route: list[Waypoint] = Field(default_factory=list)
    equipment: list[ComponentRef] = Field(default_factory=list)
    commander: bool = False
    relative: RelativePlacement | None = None
    spacing_km: float = Field(default=1.0, ge=0, le=1000)
    spacing_bearing_deg: float = Field(default=90.0, ge=0, lt=360)
    layout: LayoutSpec | None = None
    formation_slots: list[FormationSlot] = Field(default_factory=list)
    formation_leader_index: int = Field(default=0, ge=0)
    # 动态编队保持（Slice 3）：归一化 Pass 置位；渲染长机不变、僚机改跟随 mover
    formation_holding: bool = False
    member_roles: list[MemberSlot] = Field(default_factory=list)
    altitude_profile: Literal["low", "medium", "high"] | None = None
    _compat_values: dict[str, Any] = PrivateAttr(default_factory=dict)

    def __new__(cls, **kwargs):
        if cls is PlatformSpec:
            return object.__new__(_platform_class(kwargs.get("domain", "air")))
        return object.__new__(cls)

    def __getattr__(self, name: str):
        if name in _DOMAIN_DEFAULTS:
            values = getattr(self, "_compat_values", {})
            return copy.deepcopy(values.get(name, _DOMAIN_DEFAULTS[name]))
        return super().__getattr__(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _DOMAIN_DEFAULTS and name not in type(self).model_fields:
            getattr(self, "_compat_values")[name] = value
            return
        if name == "domain" and hasattr(self, "domain") and value != self.domain:
            data = self.model_dump()
            data.update(getattr(self, "_compat_values", {}))
            data["domain"] = value
            replacement = _platform_class(value).model_validate(data)
            self.__dict__ = replacement.__dict__
            self.__pydantic_fields_set__ = replacement.__pydantic_fields_set__
            self.__pydantic_extra__ = replacement.__pydantic_extra__
            self.__pydantic_private__ = replacement.__pydantic_private__
            self.__class__ = type(replacement)
            return
        super().__setattr__(name, value)

    @field_validator("equipment", mode="before")
    @classmethod
    def normalize_equipment(cls, value):
        if value is None:
            return []
        normalized = [
            item
            if isinstance(item, ComponentRef)
            else ComponentRef(
                item.get("family"),
                item.get("variant"),
                item.get("params"),
                item.get("slot"),
            )
            if isinstance(item, Mapping)
            else ComponentRef(item)
            for item in value
        ]
        # 同类多槽位：去重键要带 slot 与参数，避免第二路传感器被字符串相等折叠
        unique = []
        seen = set()
        for item in normalized:
            key = (
                str(item),
                getattr(item, "slot", None),
                getattr(item, "variant", None),
                json.dumps(getattr(item, "params", {}), ensure_ascii=False, sort_keys=True),
            )
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique

    @field_serializer("equipment")
    def serialize_equipment(self, value):
        result = []
        for item in value:
            if isinstance(item, ComponentRef) and (
                item.variant or item.params or item.slot
            ):
                payload = {
                    "family": item.family,
                    "variant": item.variant,
                    "params": item.params,
                }
                if item.slot:
                    payload["slot"] = item.slot
                result.append(payload)
            else:
                result.append(str(item))
        return result

    @model_validator(mode="after")
    def strip_duplicate_index(self) -> "PlatformSpec":
        if self.count > 1:
            match = re.fullmatch(r"(.+?)_\d+", self.name)
            if match:
                self.name = match.group(1)
        return self


class AirPlatformSpec(PlatformSpec, WaveFields, WeaponLoadout):
    domain: Literal["air"] = "air"


class GroundPlatformSpec(PlatformSpec, WaveFields, WeaponLoadout, GroundOrgFields):
    domain: Literal["ground"] = "ground"


class SurfacePlatformSpec(PlatformSpec, WaveFields, WeaponLoadout):
    domain: Literal["surface"] = "surface"


class SubsurfacePlatformSpec(PlatformSpec, WaveFields, WeaponLoadout):
    domain: Literal["subsurface"] = "subsurface"


class SpacePlatformSpec(PlatformSpec, WaveFields, WeaponLoadout, SpaceFields):
    domain: Literal["space"] = "space"


_PLATFORM_CLASSES: dict[str, type[PlatformSpec]] = {
    "air": AirPlatformSpec,
    "ground": GroundPlatformSpec,
    "surface": SurfacePlatformSpec,
    "subsurface": SubsurfacePlatformSpec,
    "space": SpacePlatformSpec,
}
PLATFORM_FIELDS = frozenset(
    field
    for platform_class in _PLATFORM_CLASSES.values()
    for field in platform_class.model_fields
)


def _platform_class(domain: str) -> type[PlatformSpec]:
    return _PLATFORM_CLASSES.get(domain, AirPlatformSpec)


PlatformUnion = Annotated[
    Union[
        AirPlatformSpec,
        GroundPlatformSpec,
        SurfacePlatformSpec,
        SubsurfacePlatformSpec,
        SpacePlatformSpec,
    ],
    Field(discriminator="domain"),
]


class GeoPoint(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class CircleArea(BaseModel):
    shape: Literal["circle"] = "circle"
    center: GeoPoint
    radius_km: float = Field(gt=0, le=2000)


class PolygonArea(BaseModel):
    shape: Literal["polygon"] = "polygon"
    points: list[GeoPoint] = Field(min_length=3)


AreaGeometry = Annotated[Union[CircleArea, PolygonArea], Field(discriminator="shape")]


class GroupSpec(BaseModel):
    """编组或编队；成员可引用平台声明或展开后的实例名。"""

    name: str
    members: list[str] = Field(min_length=1)
    leader: str | None = None
    formation: Literal["line", "column", "wedge", "diamond", "echelon", "grid", "free"] = "free"
    spacing_km: float = Field(default=1.0, ge=0, le=1000)
    spacing_bearing_deg: float = Field(default=90.0, ge=0, lt=360)
    source: Literal["explicit", "derived"] = "explicit"
    behavior_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_leader(self) -> "GroupSpec":
        if self.leader is not None and self.leader not in self.members:
            raise ValueError("group.leader 必须包含在 members 中")
        return self


class NetworkSpec(BaseModel):
    """通信网或指挥链。"""

    name: str
    members: list[str] = Field(min_length=1)
    kind: Literal["datalink", "command_chain"] = "datalink"
    commander: str | None = None
    source: Literal["explicit", "derived"] = "explicit"

    @model_validator(mode="after")
    def validate_commander(self) -> "NetworkSpec":
        if self.commander is not None and self.commander not in self.members:
            raise ValueError("network.commander 必须包含在 members 中")
        return self


class AreaSpec(BaseModel):
    """任务区、巡逻区或禁区。"""

    name: str
    kind: Literal["mission", "patrol", "no_fly"] = "mission"
    geometry: AreaGeometry
    source: Literal["explicit", "derived"] = "explicit"


class IadsBattalionSpec(BaseModel):
    """双防空营的第二营引用；第一营沿用 IadsChainSpec 顶层字段以兼容单链。"""

    battalion: str
    acquisition_radar: str
    tracking_radar: str
    launcher: str
    target: str
    target_bearing_deg: float | None = Field(default=None, ge=0.0, lt=360.0)
    target_distance_km: float | None = Field(default=None, gt=0.0)
    target_alt_m: float | None = Field(default=None, gt=0.0, le=40000.0)
    target_speed_kts: float | None = Field(default=None, gt=0.0, le=3000.0)


class IadsChainSpec(BaseModel):
    """一条显式 IADS 单链/双防空营的节点引用；只由归一化 Pass 生成。"""

    template: Literal["single_chain"] = "single_chain"
    commander: str
    battalion: str
    early_warning_radar: str
    acquisition_radar: str
    tracking_radar: str
    launcher: str
    target: str
    # IFF 只支持 hostiles-only + 显式中立目标负向验收；两者必须成对出现
    neutral_target: str | None = None
    iff: bool = False
    weapon_quantity: int = Field(default=4, ge=1, le=64)
    weapon_range_km: float | None = Field(default=None, gt=0)
    # 目标航路可选参数（None 表示需求未显式给出，渲染沿用默认 90°/400 km/10668 m/460 kts）
    target_bearing_deg: float | None = Field(default=None, ge=0.0, lt=360.0)
    target_distance_km: float | None = Field(default=None, gt=0.0)
    target_alt_m: float | None = Field(default=None, gt=0.0, le=40000.0)
    target_speed_kts: float | None = Field(default=None, gt=0.0, le=3000.0)
    # None 表示未写入，渲染按目标类型/高度/速度自动判定
    bm_target_kind: Literal["ucav", "any"] | None = None
    # P3-2 双防空营：第二个营（含其 TAR/TTR/发射器与专属目标）；单链为空
    battalions: list[IadsBattalionSpec] = Field(default_factory=list, max_length=1)

    @model_validator(mode="after")
    def validate_iff(self) -> "IadsChainSpec":
        if self.iff != (self.neutral_target is not None):
            raise ValueError("iads.iff 与 neutral_target 必须成对出现")
        return self

    def effective_battalions(self) -> list[IadsBattalionSpec]:
        """返回全部营（主营 + 可选第二营），单链长度为 1。"""
        primary = IadsBattalionSpec(
            battalion=self.battalion,
            acquisition_radar=self.acquisition_radar,
            tracking_radar=self.tracking_radar,
            launcher=self.launcher,
            target=self.target,
            target_bearing_deg=self.target_bearing_deg,
            target_distance_km=self.target_distance_km,
            target_alt_m=self.target_alt_m,
            target_speed_kts=self.target_speed_kts,
        )
        return [primary, *self.battalions]


class MissionSpec(BaseModel):
    """任务实体；执行者可引用平台或 group，目标可引用平台或 group。"""

    name: str
    executors: list[str] = Field(min_length=1)
    target: str | None = None
    area: str | None = None
    start_sec: float | None = Field(default=None, ge=0, le=86400)
    end_sec: float | None = Field(default=None, ge=0, le=86400)
    source: Literal["explicit", "derived"] = "explicit"
    behavior_ids: list[str] = Field(default_factory=list)
    iads: IadsChainSpec | None = None

    @model_validator(mode="after")
    def validate_window(self) -> "MissionSpec":
        if self.start_sec is not None and self.end_sec is not None and self.end_sec < self.start_sec:
            raise ValueError("mission.end_sec 不能早于 start_sec")
        if self.iads is not None and self.target is not None and self.iads.target != self.target:
            raise ValueError("mission.iads.target 必须与 mission.target 一致")
        return self


def _normalize_duplicate_index_names(data: dict) -> None:
    """平台名剥序号时同步改写实体引用，避免重新校验后引用失效。"""
    renames: dict[str, str] = {}
    for platform in data.get("platforms") or []:
        if not isinstance(platform, Mapping):
            continue
        name = platform.get("name")
        count = platform.get("count", 1)
        wave_count = platform.get("wave_count", 1)
        if (
            not isinstance(name, str)
            or isinstance(count, bool)
            or not isinstance(count, int)
            or count <= 1
            or isinstance(wave_count, bool)
            or not isinstance(wave_count, int)
            or wave_count < 1
        ):
            continue
        match = re.fullmatch(r"(.+?)_\d+", name)
        if match is None:
            continue
        base = match.group(1)
        total = (-(-count // wave_count) if wave_count > 1 else count) * wave_count
        renames[name] = base
        for index in range(1, total + 1):
            renames[f"{name}_{index}"] = f"{base}_{index}"
        platform["name"] = base
    if not renames:
        return

    def remap(value: Any) -> Any:
        return renames.get(value, value) if isinstance(value, str) else value

    for group in data.get("groups") or []:
        if not isinstance(group, Mapping):
            continue
        group["members"] = [remap(item) for item in group.get("members") or []]
        if group.get("leader") is not None:
            group["leader"] = remap(group["leader"])
    for network in data.get("networks") or []:
        if not isinstance(network, Mapping):
            continue
        network["members"] = [remap(item) for item in network.get("members") or []]
        if network.get("commander") is not None:
            network["commander"] = remap(network["commander"])
    for mission in data.get("missions") or []:
        if not isinstance(mission, Mapping):
            continue
        mission["executors"] = [remap(item) for item in mission.get("executors") or []]
        if mission.get("target") is not None:
            mission["target"] = remap(mission["target"])
        if isinstance(mission.get("iads"), Mapping):
            for key in (
                "commander", "battalion", "early_warning_radar",
                "acquisition_radar", "tracking_radar", "launcher", "target",
                "neutral_target",
            ):
                if mission["iads"].get(key) is not None:
                    mission["iads"][key] = remap(mission["iads"][key])
            for battalion in mission["iads"].get("battalions") or []:
                if not isinstance(battalion, Mapping):
                    continue
                for key in (
                    "battalion", "acquisition_radar", "tracking_radar",
                    "launcher", "target",
                ):
                    if battalion.get(key) is not None:
                        battalion[key] = remap(battalion[key])
    for behavior in data.get("behaviors") or []:
        if not isinstance(behavior, Mapping):
            continue
        selectors = [behavior.get("actor")]
        trigger = behavior.get("trigger")
        if isinstance(trigger, Mapping):
            selectors.extend((trigger.get("observer"), trigger.get("target")))
        for selector in selectors:
            if isinstance(selector, Mapping) and selector.get("platform_name") is not None:
                selector["platform_name"] = remap(selector["platform_name"])
    for platform in data.get("platforms") or []:
        if not isinstance(platform, Mapping):
            continue
        relative = platform.get("relative")
        if isinstance(relative, Mapping) and relative.get("anchor") is not None:
            relative["anchor"] = remap(relative["anchor"])


def migrate_v1_to_v2(value: Any) -> dict:
    """复制并升级 v1/v2 输入；不修改调用方对象。"""
    if isinstance(value, BaseModel):
        value = value.model_dump()
    if not isinstance(value, Mapping):
        raise ValueError("Laydown 必须是 JSON 对象")
    data = copy.deepcopy(dict(value))
    version = data.get("schema_version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version not in {1, 2}:
        raise ValueError(f"不支持的 Laydown schema_version：{version!r}")
    data["schema_version"] = SCHEMA_VERSION
    for platform in data.get("platforms") or []:
        if isinstance(platform, Mapping):
            platform.setdefault("domain", "air")
    _normalize_duplicate_index_names(data)
    return data


def platform_instance_names(platform: PlatformSpec) -> list[str]:
    per_wave = -(-platform.count // platform.wave_count) if platform.wave_count > 1 else platform.count
    total = per_wave * platform.wave_count
    if total == 1:
        return [platform.name]
    return [f"{platform.name}_{index}" for index in range(1, total + 1)]


class Laydown(BaseModel):
    """一次部署态想定的唯一事实源。"""

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1, le=SCHEMA_VERSION)
    scenario: str = ""
    duration_sec: float = Field(default=300.0, gt=0)
    radar_frequency_mhz: float = Field(default=9000.0, gt=0)
    radar_range_km: float | None = Field(default=None, gt=0, le=1000)
    platforms: list[PlatformUnion] = Field(default_factory=list)
    behaviors: list[BehaviorRule] = Field(default_factory=list)
    unmapped_behaviors: list[UnmappedBehavior] = Field(default_factory=list)
    groups: list[GroupSpec] = Field(default_factory=list)
    networks: list[NetworkSpec] = Field(default_factory=list)
    areas: list[AreaSpec] = Field(default_factory=list)
    missions: list[MissionSpec] = Field(default_factory=list)
    auto_notes: list[str] = Field(default_factory=list)
    default_fallbacks: list[str] = Field(default_factory=list)
    _decision_log: object | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def upgrade_input(cls, value):
        return migrate_v1_to_v2(value)

    @property
    def sides(self) -> list[str]:
        return list(dict.fromkeys(p.side for p in self.platforms))

    @model_validator(mode="after")
    def normalize_anchors_and_entities(self) -> "Laydown":
        names = {platform.name for platform in self.platforms}
        for platform in self.platforms:
            relative = platform.relative
            if relative and relative.anchor not in names:
                base = re.sub(r"_\d+$", "", relative.anchor)
                if base in names:
                    relative.anchor = base
        self.validate_entities()
        return self

    def link_behaviors_to_entities(self) -> None:
        """按行为执行者与编组成员、任务执行者的交集重建反向关联。"""

        def actor_names(rule: BehaviorRule) -> set[str]:
            selector = rule.actor
            if selector.platform_name is not None:
                platform = next(
                    (item for item in self.platforms if item.name == selector.platform_name),
                    None,
                )
                if platform is None:
                    return set()
                names = platform_instance_names(platform)
                if selector.kind == "slot" and selector.slot is not None:
                    return {
                        name
                        for name, role in zip(names, platform.member_roles)
                        if role == selector.slot
                    }
                return set(names)
            if selector.kind == "side" and selector.side is not None:
                return {
                    name
                    for platform in self.platforms
                    if platform.side == selector.side
                    for name in platform_instance_names(platform)
                }
            return set()

        actors = {rule.id: actor_names(rule) for rule in self.behaviors}
        for group in self.groups:
            members = set(group.members)
            for platform in self.platforms:
                if platform.name in members:
                    members.update(platform_instance_names(platform))
            group.behavior_ids = [
                rule.id for rule in self.behaviors if actors[rule.id] & members
            ]
        for mission in self.missions:
            selectable = set(mission.executors)
            for group in self.groups:
                if group.name in selectable:
                    selectable.update(group.members)
            for platform in self.platforms:
                if platform.name in selectable:
                    selectable.update(platform_instance_names(platform))
            mission.behavior_ids = [
                rule.id for rule in self.behaviors if actors[rule.id] & selectable
            ]
        self.validate_entities()

    def validate_entities(self) -> None:
        platform_sides = {
            name: platform.side
            for platform in self.platforms
            for name in (platform.name, *platform_instance_names(platform))
        }
        platform_names = set(platform_sides)
        for field in ("groups", "networks", "areas", "missions"):
            values = getattr(self, field)
            names = [item.name for item in values]
            if len(names) != len(set(names)):
                raise ValueError(f"{field} 存在重名实体")
        group_names = {item.name for item in self.groups}
        area_names = {item.name for item in self.areas}
        behavior_ids = {rule.id for rule in self.behaviors}
        for entity in (*self.groups, *self.missions):
            missing = set(entity.behavior_ids) - behavior_ids
            if missing:
                raise ValueError(f"{entity.name} 引用未知行为：{sorted(missing)}")
        for group in self.groups:
            missing = set(group.members) - platform_names
            if missing:
                raise ValueError(f"group.{group.name} 引用未知平台：{sorted(missing)}")
        for network in self.networks:
            missing = set(network.members) - platform_names
            if missing:
                raise ValueError(f"network.{network.name} 引用未知平台：{sorted(missing)}")
        for mission in self.missions:
            selectable = platform_names | group_names
            missing = set(mission.executors) - selectable
            if missing:
                raise ValueError(f"mission.{mission.name} 引用未知执行者：{sorted(missing)}")
            if mission.target is not None and mission.target not in selectable:
                raise ValueError(f"mission.{mission.name} 引用未知目标：{mission.target}")
            if mission.area is not None and mission.area not in area_names:
                raise ValueError(f"mission.{mission.name} 引用未知区域：{mission.area}")
            if mission.iads is not None:
                iads = mission.iads
                battalions = iads.effective_battalions()
                chain_refs = [iads.commander, iads.early_warning_radar]
                target_refs = []
                launcher_refs = []
                for item in battalions:
                    chain_refs.extend(
                        [
                            item.battalion,
                            item.acquisition_radar,
                            item.tracking_radar,
                            item.launcher,
                        ]
                    )
                    target_refs.append(item.target)
                    launcher_refs.append(item.launcher)
                refs = [*chain_refs, *target_refs, iads.neutral_target] if iads.neutral_target else [*chain_refs, *target_refs]
                missing = set(refs) - platform_names
                if missing:
                    raise ValueError(
                        f"mission.{mission.name} 的 IADS 链引用未知平台：{sorted(missing)}"
                    )
                chain_sides = {platform_sides[name] for name in chain_refs}
                if len(chain_sides) != 1:
                    raise ValueError(f"mission.{mission.name} 的 IADS 链节点必须同阵营")
                target_sides = {platform_sides[name] for name in target_refs}
                if target_sides & chain_sides:
                    raise ValueError(f"mission.{mission.name} 的 IADS 目标必须属于敌方")
                if iads.neutral_target is not None:
                    if iads.neutral_target not in platform_names:
                        raise ValueError(
                            f"mission.{mission.name} 的 IFF 中立目标引用未知平台：{iads.neutral_target}"
                        )
                    neutral_side = platform_sides[iads.neutral_target]
                    if neutral_side in chain_sides:
                        raise ValueError(
                            f"mission.{mission.name} 的 IFF 中立目标必须与链不同阵营"
                        )
                    if neutral_side in target_sides:
                        raise ValueError(
                            f"mission.{mission.name} 的 IFF 中立目标必须与敌方目标不同阵营"
                        )
                missing_launchers = set(launcher_refs) - set(mission.executors)
                if missing_launchers:
                    raise ValueError(
                        f"mission.{mission.name} 的发射器必须列入 executors：{sorted(missing_launchers)}"
                    )
                if mission.target != iads.target:
                    raise ValueError(f"mission.{mission.name} 的 target 必须等于 IADS 目标")

    def of_side(self, side: str) -> list[PlatformSpec]:
        return [p for p in self.platforms if p.side == side]

    def has_equipment(self, side: str, item: str) -> bool:
        return any(item in p.equipment for p in self.of_side(side))

    def record_default_fallback(self, reason: str) -> None:
        """记录角色或角色默认配置兜底原因，并同步写入 auto_notes。"""
        text = reason.strip()
        if not text:
            return
        if text not in self.default_fallbacks:
            self.default_fallbacks.append(text)
        if text not in self.auto_notes:
            self.auto_notes.append(text)

    def entity_summary(self) -> dict[str, int]:
        summary = {
            "groups": len(self.groups),
            "networks": len(self.networks),
            "areas": len(self.areas),
            "missions": len(self.missions),
        }
        iads = sum(1 for mission in self.missions if mission.iads is not None)
        if iads:
            summary["iads"] = iads
        return summary

    def export_v1_subset(self) -> dict:
        """导出旧字段集合；显式组件变体保留为兼容对象。"""
        data = self.model_dump()
        platforms = []
        for platform, dumped in zip(self.platforms, data["platforms"]):
            item = dict(dumped)
            # 布势字段是确定性归一化产物，不回流到 v1 子集导出
            for name in (
                "layout",
                "formation_slots",
                "formation_leader_index",
                "formation_holding",
                "org_parent_platform",
            ):
                item.pop(name, None)
            for name, default in _DOMAIN_DEFAULTS.items():
                item.setdefault(name, copy.deepcopy(default))
            platforms.append(item)
        return {
            "schema_version": 1,
            "scenario": data["scenario"],
            "duration_sec": data["duration_sec"],
            "radar_frequency_mhz": data["radar_frequency_mhz"],
            "radar_range_km": data["radar_range_km"],
            "platforms": platforms,
            "behaviors": data["behaviors"],
            "unmapped_behaviors": data["unmapped_behaviors"],
            "auto_notes": data["auto_notes"],
        }

    @classmethod
    def model_input_json_schema(cls, *, single_point: bool = False) -> dict:
        """模型仍看到 v1 平铺字段，不开放 v2 新实体。"""
        schema = copy.deepcopy(cls.model_json_schema())
        properties = schema["properties"]
        properties.pop("schema_version", None)
        for name in ("groups", "networks", "areas", "missions", "default_fallbacks"):
            properties.pop(name, None)
        items = properties["platforms"]["items"]
        refs = [item["$ref"] for item in items.get("oneOf", []) if "$ref" in item]
        merged: dict[str, Any] = {"type": "object", "properties": {}}
        for ref in refs:
            definition = schema.get("$defs", {}).get(ref.rsplit("/", 1)[-1], {})
            merged["properties"].update(definition.get("properties", {}))
        # asset_key 只能由归一化确定性链接写入，不开放给模型输出
        merged["properties"].pop("asset_key", None)
        # layout/formation_slots 由确定性归一化 Pass 写入，不开放给模型输出
        for name in (
            "layout",
            "formation_slots",
            "formation_leader_index",
            "formation_holding",
            "org_parent_platform",
        ):
            merged["properties"].pop(name, None)
        merged["properties"]["equipment"] = {
            "type": "array",
            "items": {"type": "string", "enum": list(get_args(Equipment))},
        }
        merged["properties"]["domain"] = {
            "type": "string", "enum": list(get_args(Domain)), "default": "air"
        }
        if single_point:
            # 单点提示词要求输出 position 对象且禁止 route 数组，原生 JSON Schema 需同步对齐
            merged["properties"].pop("route", None)
            merged["properties"]["position"] = {
                "anyOf": [{"$ref": "#/$defs/Waypoint"}, {"type": "null"}],
                "default": None,
            }
        merged["required"] = ["name", "side"]
        merged["additionalProperties"] = False
        properties["platforms"]["items"] = merged
        schema["additionalProperties"] = False

        definitions = schema.get("$defs", {})
        needed: set[str] = set()

        def collect_refs(node) -> None:
            if isinstance(node, dict):
                ref = node.get("$ref")
                if isinstance(ref, str) and ref.startswith("#/$defs/"):
                    needed.add(ref.rsplit("/", 1)[-1])
                for value in node.values():
                    collect_refs(value)
            elif isinstance(node, list):
                for value in node:
                    collect_refs(value)

        collect_refs({key: value for key, value in schema.items() if key != "$defs"})
        pending = list(needed)
        processed: set[str] = set()
        while pending:
            name = pending.pop()
            if name in processed:
                continue
            processed.add(name)
            before = set(needed)
            collect_refs(definitions.get(name, {}))
            pending.extend(needed - before)
        if definitions:
            schema["$defs"] = {key: value for key, value in definitions.items() if key in needed}
        return schema


class SinglePointLaydown(Laydown):
    """无多点途经航路时的原生输入 schema 入口。"""

    @classmethod
    def model_input_json_schema(cls) -> dict:
        """返回暴露 position、移除 route 的单点模式输入 schema。"""
        return Laydown.model_input_json_schema(single_point=True)


def export_v1_subset(laydown: Laydown) -> dict:
    return laydown.export_v1_subset()
