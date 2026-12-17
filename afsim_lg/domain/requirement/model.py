"""需求事实 v2：所有事实都绑定原文 span，不参与部署决策。"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Side = Literal["red", "blue", "green", "white"]


class SourceRef(BaseModel):
    """由代码在原文中定位的片段，不采信模型自报的字符位置。"""

    quote: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def _check_span(self) -> "SourceRef":
        if self.end < self.start:
            raise ValueError("SourceRef.end 不能小于 start")
        return self


class SourcedFact(BaseModel):
    """带原文来源与可选阵营来源的事实基类。"""

    ref: SourceRef
    side_ref: SourceRef | None = None


class UnitFactPayload(BaseModel):
    """模型只负责切出原文片段并标角色，数量由代码解析。"""

    quote: str
    role_key: str


class UnitFact(SourcedFact):
    """带上代码定位来源的单位事实。"""

    side: Side | None
    role_key: str
    role_word: str
    count: int | None = Field(default=None, gt=0)
    model_word: str | None = None
    model_key: str | None = None
    asset_key: str | None = None
    per_unit: int | None = Field(default=None, gt=0)
    commander: bool | None = None


class RequirementSpecPayload(BaseModel):
    """可选的模型单位抽取 schema；默认关闭。"""

    units: list[UnitFactPayload] = Field(default_factory=list)


class SideFact(SourcedFact):
    """小句及其阵营归属。"""

    side: Side
    clause: str


class PositionFact(SourcedFact):
    """需求明确给出的绝对坐标。"""

    side: Side | None = None
    role_key: str | None = None
    model_key: str | None = None
    lat: float
    lon: float
    alt_m: float | None = None
    kind: Literal["point", "region"] = "point"
    value: dict = Field(default_factory=dict)


class RelationFact(SourcedFact):
    """平台之间的相对部署关系。"""

    relation: Literal["separation", "approach", "ordinal", "formation_spacing"]
    subject_side: Side | None = None
    subject_role: str | None = None
    anchor_side: Side | None = None
    anchor_role: str | None = None
    bearing_deg: float | None = None
    distance_km: float | None = Field(default=None, gt=0)
    motion: Literal["head_on", "pursuit", "diverge"] | None = None
    value: dict = Field(default_factory=dict)


class FormationFact(SourcedFact):
    """同型多实例的静态队形/布势事实（Slice 1 F1）。

    只描述需求原文写明的形状与布势参数；实际落位由归一化 Pass 消费。
    动态队形保持不在此列，仍由能力边界的 `formation_holding` 报告近似。
    """

    side: Side | None = None
    role_key: str | None = None
    shape: Literal["line", "column", "wedge", "diamond", "echelon", "grid"]
    spacing_m: float | None = Field(default=None, ge=0)
    files: int | None = Field(default=None, gt=0)
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    center_on_anchor: bool | None = None
    holding: bool = False
    word: str = ""


class EquipmentFact(SourcedFact):
    """装备肯定、否定或唯一限定。"""

    side: Side | None = None
    role_key: str | None = None
    item: str
    polarity: Literal["positive", "negative", "only"]
    value: dict = Field(default_factory=dict)


class WeaponParamFact(SourcedFact):
    """弹量、射程、弹匣与装填参数。"""

    side: Side | None = None
    role_key: str | None = None
    kind: Literal["quantity", "range_km", "magazine_depth", "reload_increment"]
    value: float
    unit: str


class WeaponModelFact(SourcedFact):
    """需求原文点名的武器型号，用于查表绑定弹载导引头参数。"""

    side: Side | None = None
    role_key: str | None = None
    weapon_key: str
    weapon_family: str
    label: str = ""


class MotionFact(SourcedFact):
    """航向、速度、巡逻、绕飞、转向与中途变速。"""

    side: Side | None = None
    role_key: str | None = None
    kind: Literal["heading", "speed", "patrol", "detour", "turn", "speed_event"]
    value: dict


class TimingFact(SourcedFact):
    """时长、波次与事件顺序。"""

    side: Side | None = None
    kind: Literal["duration", "wave", "sequence"]
    value: dict


class CompanyGroupFact(BaseModel):
    """混编营内一个兵种的连数组成（显式分连时才有）。"""

    branch: str
    role_key: str
    companies: int = Field(gt=0)


class OrganizationFact(SourcedFact):
    """旅/营/连编成与混编标记。"""

    side: Side
    role_key: str
    branch: str
    brigades: int = Field(ge=0)
    battalions: int = Field(ge=0)
    companies: int = Field(gt=0)
    per_company: int = Field(gt=0)
    mixed: bool = False
    company_groups: list[CompanyGroupFact] = Field(default_factory=list)


class OrbitFact(SourcedFact):
    """卫星轨道参数。"""

    kind: Literal[
        "subpoint", "altitude", "inclination", "perigee", "apogee",
        "eccentricity", "tle", "burn", "geo_longitude",
    ]
    value: dict


class SensingFact(SourcedFact):
    """探测距离或雷达频率。"""

    kind: Literal["radar_range_km", "radar_frequency_mhz"]
    value: float = Field(gt=0)
    unit: str


class TacticFact(SourcedFact):
    """命中受控战术词表的短语。"""

    key: str
    alias: str
    tier: int
    grounding_level: Literal["exact", "approximated", "unsupported"]
    side: Side | None = None
    role_key: str | None = None
    value: dict = Field(default_factory=dict)


class IadsFact(SourcedFact):
    """显式 IADS 单链的节点计数；缺项由能力边界报告。"""

    side: Side | None = None
    commander: int = Field(default=0, ge=0)
    battalions: int = Field(default=0, ge=0)
    early_warning_radars: int = Field(default=0, ge=0)
    acquisition_radars: int = Field(default=0, ge=0)
    tracking_radars: int = Field(default=0, ge=0)
    launchers: int = Field(default=0, ge=0)
    target_side: Side | None = None
    target_role: str | None = None
    # 敌方目标总数（由单位事实聚合）；双防空营要求恰好 2 架（每营 1 个）
    targets: int = Field(default=0, ge=0)
    # IFF 写法和显式中立目标同时出现时才填充；中立目标只做负向验证
    neutral_side: Side | None = None
    neutral_role: str | None = None
    # 目标航路可选参数：未写时为 None，由归一化沿用默认 90°/400 km/10668 m/460 kts
    target_bearing_deg: float | None = Field(default=None, ge=0.0, lt=360.0)
    target_distance_km: float | None = Field(default=None, gt=0.0)
    target_alt_m: float | None = Field(default=None, gt=0.0, le=40000.0)
    target_speed_kts: float | None = Field(default=None, gt=0.0, le=3000.0)
    # 显式参数命中的原文区间，供 residual 认领，不参与业务判断
    param_refs: list[SourceRef] = Field(default_factory=list)

    @property
    def single_chain(self) -> bool:
        """P1 单营单链的精确节点计数。"""
        return (
            self.commander == 1
            and self.battalions == 1
            and self.early_warning_radars == 1
            and self.acquisition_radars == 1
            and self.tracking_radars == 1
            and self.launchers == 1
        )

    @property
    def dual_battalion(self) -> bool:
        """P3-2 双防空营（3b 委派）的精确节点计数与 2 个 UCAV 目标。"""
        return (
            self.commander == 1
            and self.battalions == 2
            and self.early_warning_radars == 1
            and self.acquisition_radars == 2
            and self.tracking_radars == 2
            and self.launchers == 2
            and self.targets == 2
            and self.target_role == "uav"
        )

    @property
    def complete(self) -> bool:
        """单链或双防空营精确拓扑且敌方目标齐全时可编译。"""
        topology = self.single_chain or self.dual_battalion
        return (
            topology
            and self.side is not None
            and self.target_side is not None
            and self.target_side != self.side
            and self.target_role is not None
        )

    @property
    def multiple(self) -> bool:
        """任一节点超过 1 个（含双营/多目标/多指挥所等）。"""
        return any(
            count > 1
            for count in (
                self.commander,
                self.battalions,
                self.early_warning_radars,
                self.acquisition_radars,
                self.tracking_radars,
                self.launchers,
            )
        )


class CapabilityFlagFact(SourcedFact):
    """能力边界扫描命中项。"""

    status: Literal["unsupported", "approximated"]
    category: str
    text: str | None = None
    blocking: Literal["hard", "soft", "none"]
    reason: str
    afsim_side: str | None = None


class ResidualFact(SourcedFact):
    """未被其他事实类别认领的原文子句。"""

    text: str
    kind: Literal["behavior", "deployment", "other"]


_FACT_FIELDS = (
    "units", "sides", "positions", "relations", "formation", "equipment",
    "weapon_params", "weapon_models", "motion", "timing", "organization",
    "orbit", "sensing", "tactics", "iads", "capability_flags", "residual",
)


class RequirementSpec(BaseModel):
    """L1 需求事实；影子模式只抽取和落盘，不参与部署决策。"""

    raw: str
    units: list[UnitFact] = Field(default_factory=list)
    sides: list[SideFact] = Field(default_factory=list)
    positions: list[PositionFact] = Field(default_factory=list)
    relations: list[RelationFact] = Field(default_factory=list)
    formation: list[FormationFact] = Field(default_factory=list)
    equipment: list[EquipmentFact] = Field(default_factory=list)
    weapon_params: list[WeaponParamFact] = Field(default_factory=list)
    weapon_models: list[WeaponModelFact] = Field(default_factory=list)
    motion: list[MotionFact] = Field(default_factory=list)
    timing: list[TimingFact] = Field(default_factory=list)
    organization: list[OrganizationFact] = Field(default_factory=list)
    orbit: list[OrbitFact] = Field(default_factory=list)
    sensing: list[SensingFact] = Field(default_factory=list)
    tactics: list[TacticFact] = Field(default_factory=list)
    iads: list[IadsFact] = Field(default_factory=list)
    capability_flags: list[CapabilityFlagFact] = Field(default_factory=list)
    residual: list[ResidualFact] = Field(default_factory=list)
    platform_count_hint: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate_sources(self) -> "RequirementSpec":
        for field in _FACT_FIELDS:
            for fact in getattr(self, field):
                refs = [fact.ref]
                if fact.side_ref is not None:
                    refs.append(fact.side_ref)
                refs.extend(getattr(fact, "param_refs", ()) or ())
                for ref in refs:
                    if self.raw[ref.start : ref.end] != ref.quote:
                        raise ValueError(
                            f"{field} 来源不匹配：[{ref.start}:{ref.end}] "
                            f"应为 {ref.quote!r}，实际为 {self.raw[ref.start:ref.end]!r}"
                        )
        return self

    def summary(self) -> dict[str, int]:
        """返回 manifest 使用的各类事实条数。"""
        return {field: len(getattr(self, field)) for field in _FACT_FIELDS}

    @property
    def controlled_tactics(self) -> list[TacticFact]:
        """返回会触发行为编译的战术事实，排除纯编队槽位。"""
        return [fact for fact in self.tactics if fact.key != "leader_wingman_slots"]
