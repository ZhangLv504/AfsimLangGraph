"""兵力部署态：结构与确定性渲染。

部署态想定的结构高度模式化——每方若干平台，每个平台落在某个空间域，
带一条航路和一组装备。让模型直接写 AFSIM 代码时，7B 会在块闭合、组件
挂载、类型引用上反复出错；这里把“写代码”换成“填槽位”，代码由模板按
已验证的构件拼出来，模型只负责给出平台、位置、装备这些语义信息。
"""

import re
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from afsim_lg import SCHEMA_VERSION
from afsim_lg.domain.tactics import BehaviorRule, MemberSlot, UnmappedBehavior

Side = Literal["red", "blue", "green", "white"]
# space 是第 5 个域：卫星没有航路，初态由 `orbit_*` 与星下点决定
Domain = Literal["air", "ground", "surface", "subsurface", "space"]
# 探测/侦察/干扰/通信是态势层构件，aam/sam 是导弹火力构件，
# gun 是直瞄火炮（坦克/步战车），artillery 是管式间瞄火炮（自行火炮/榴弹炮），
# rocket 是多管火箭炮，mortar 是迫击炮（maximum_ordinate 射表），
# spaa 是自行高炮（直线弹丸 + 1 s 连射），atgm 是反坦克导弹（近炸引信），
# arm 是反辐射导弹（被动导引头）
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

# 单个平台声明的实例上限。早期取 24，会把“30 架战斗机”截成 24；
# 抬到 200 后仍能挡住模型把“营/连”误读成架次后生成上万条实例。
MAX_PLATFORM_COUNT = 200
# 波次间隔上限：24 小时。需求里的分钟/小时先换算成秒再校验。
MAX_WAVE_INTERVAL_SEC = 86400.0
# 卫星圆轨道的默认参数：需求没点名时用这两个值，不让模型自己编
DEFAULT_ORBIT_ALT_KM = 550.0
DEFAULT_ORBIT_INCL_DEG = 90.0


class Waypoint(BaseModel):
    """航路点：十进制度坐标，高度米，速度节。"""

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    # 下限放到 -1000 m：潜艇的“水下 120 米”是正常需求，原来的 -100 会把
    # 整份结构判非法（解析 0 次尝试就失败），而不是当成一个深度值
    alt_m: float = Field(default=0.0, ge=-1000, le=40000)
    # 只有首点必须给速度，后续点留空表示沿用上一段
    speed_kts: float | None = Field(default=None, ge=0, le=3000)


class RelativePlacement(BaseModel):
    """相对参照平台的部署位置。

    需求里的“东北方向 100 公里”“相距 50 公里”“从 100 公里外接近”都是
    相对关系。模型自己编绝对坐标会把这类语义丢掉，所以这里只让它填
    方位角与距离，坐标由渲染层按大圆公式算出来。
    """

    anchor: str
    # 0 度为正北，顺时针；90 度为正东
    bearing_deg: float = Field(ge=0, lt=360)
    distance_km: float = Field(gt=0, le=2000)


class PlatformSpec(BaseModel):
    """一个平台（或一组同型平台）的部署信息。"""

    name: str
    side: Side
    # 角色决定域、必备装备与飞行包线；解析后按 roles.py 补齐与纠偏
    role: str | None = None
    # 具体机型（歼-20 / F-35A），决定雷达特征与更精确的包线；
    # 机型比角色更具体，解析后由 platforms.py 反推 role 并覆盖包线
    model: str | None = None
    domain: Domain = "air"
    count: int = Field(default=1, ge=1, le=MAX_PLATFORM_COUNT)
    # 绝对朝向（0=正北，顺时针）。只在水面/地面静止平台或需求明确写“朝北”时
    # 使用；有航路的平台由首段方向决定朝向，这里留空即可。
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    # 波次：count 是总数，wave_count 是批数；每批 = ceil(count / 批数)
    wave_count: int = Field(default=1, ge=1, le=12)
    wave_interval_sec: float = Field(default=0.0, ge=0, le=MAX_WAVE_INTERVAL_SEC)
    # 逐批间隔（相邻两批各一项，共 wave_count-1 项）；为空时用固定的 wave_interval_sec
    wave_intervals: list[float] = Field(default_factory=list, max_length=11)
    # 首批入场时刻（“第 1 批 30 秒入场”）；0 表示仿真开始即入场
    wave_start_sec: float = Field(default=0.0, ge=0.0, le=86400.0)
    # 航路为空时按单点部署；heading_deg 有值时会渲染 heading 命令
    route: list[Waypoint] = Field(default_factory=list)
    # 轨道参数（只对 space 域生效）：圆轨道高度与倾角。星下点取 route[0] 的经纬度；
    # 这两个标量刻意不做嵌套对象——7B 填两个数比填一层结构稳。
    orbit_alt_km: float = Field(default=DEFAULT_ORBIT_ALT_KM, ge=150.0, le=40000.0)
    orbit_incl_deg: float = Field(
        default=DEFAULT_ORBIT_INCL_DEG, ge=0.0, le=180.0
    )
    # 偏心率：0 是圆轨道；需求写“偏心率 0.1”或给了远地点高度时才有值。
    # 圆轨道场景下它恒为 0，渲染层据此走圆轨道初速（不动 90% 的既有场景）。
    orbit_ecc: float = Field(default=0.0, ge=0.0, le=0.9)
    # 远地点高度：与 orbit_alt_km（此时按近地点解释）一起决定半长轴与偏心率
    orbit_apo_alt_km: float | None = Field(default=None, gt=0, le=40000)
    # 两行根数原文（两行，各 69 字符）。有值时改用 NORAD mover，
    # 星下点由 TLE 历元与根数决定，不再接受需求里的“某地上空”
    orbit_tle: list[str] = Field(default_factory=list, max_length=2)
    # 单次切向变轨：时刻与速度增量。空表示不机动
    orbit_burn_sec: float | None = Field(default=None, ge=0, le=86400)
    orbit_burn_dv_mps: float | None = Field(default=None, gt=0, le=3000)
    equipment: list[Equipment] = Field(default_factory=list)
    # 是否作为指挥节点加入通信网络；有 comm 需求的阵营至少开一个
    commander: bool = False
    # 火力参数：需求写“N 枚”“射程 N 公里”时填；默认 2 枚、12 km 交战门限
    weapon_quantity: int = Field(default=2, ge=1, le=48)
    weapon_range_km: float | None = Field(default=None, gt=0, le=500)
    # 挂架深度：一次挂多少枚。总弹量大于它时会分成多轮“打空 → 装填”
    magazine_depth: int = Field(default=2, ge=1, le=24)
    # 每次装填补几枚；不填时与挂架深度一致。填得比挂架深就是“打 2 装 3”
    reload_increment: int | None = Field(default=None, ge=1, le=24)
    # 相对参照平台部署；给了它就用算出来的首点覆盖 route[0] 的位置
    relative: RelativePlacement | None = None
    # 编制：需求写“N 个营下辖 M 个连、每连 K 辆”时由解析层填。本字段只描述
    # 内部结构，不改变总数（总数在 count），渲染层据此生成 command_chain
    org_unit: str | None = None
    # 每个营下辖的连数；无营级编制时为 0
    org_companies: int = Field(default=0, ge=0, le=64)
    # 每个旅/团下辖的营数；无旅级编制时为 0（营—连两级链）
    org_battalions: int = Field(default=0, ge=0, le=64)
    # 每个连的实例数；>0 时生成指挥链（0 表示不分连）
    org_per_unit: int = Field(default=0, ge=0, le=MAX_PLATFORM_COUNT)
    # 同型多平台的展开间隔，0 表示完全重合（会被验收判为编队缺失）
    spacing_km: float = Field(default=1.0, ge=0, le=200)
    spacing_bearing_deg: float = Field(default=90.0, ge=0, lt=360)
    # 实例级编队槽位；空表示未声明，Stage 1 可按长机/僚机确定性补全
    member_roles: list[MemberSlot] = Field(default_factory=list)
    # 定性高度剖面；low 只表示低空近似，不代表地形遮蔽
    altitude_profile: Literal["low", "medium", "high"] | None = None

    @field_validator("equipment")
    @classmethod
    def dedupe_equipment(cls, value: list[str]) -> list[str]:
        """去掉重复装备，保持声明顺序，避免生成重复组件。"""
        return list(dict.fromkeys(value))

    @field_validator("wave_intervals")
    @classmethod
    def clamp_wave_intervals(cls, value: list[float]) -> list[float]:
        """逐批间隔限定在 0–24 小时；越界项不可用，直接丢掉退回固定间隔。"""
        return [item for item in value if 0.0 <= item <= MAX_WAVE_INTERVAL_SEC]

    @model_validator(mode="after")
    def strip_duplicate_index(self) -> "PlatformSpec":
        """把 `red_fighter_1` + count=2 这类写法还原成 `red_fighter`。

        模型常把“第一架”的名字连同数量一起给，直接编号会得到
        `red_fighter_1_1`。多平台时统一剥掉尾部序号，实例名由渲染层生成。
        """
        if self.count > 1:
            match = re.fullmatch(r"(.+?)_\d+", self.name)
            if match:
                self.name = match.group(1)
        return self


class Laydown(BaseModel):
    """一次部署态想定的完整描述。"""

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1, le=SCHEMA_VERSION)
    scenario: str = ""
    duration_sec: float = Field(default=300.0, gt=0)
    # 所有雷达的工作频率，干扰机按这个频率对准，保证干扰真能生效
    radar_frequency_mhz: float = Field(default=9000.0, gt=0)
    # 需求写明探测距离时用它替换模板默认的 80 nm
    radar_range_km: float | None = Field(default=None, gt=0, le=1000)
    platforms: list[PlatformSpec] = Field(default_factory=list)
    # 受控战术行为与未映射残差；默认空保证既有部署态快照不变
    behaviors: list[BehaviorRule] = Field(default_factory=list)
    unmapped_behaviors: list[UnmappedBehavior] = Field(default_factory=list)
    # 结构归一化的痕迹（例如把重叠的敌对平台按默认间隔摆开），供报告追溯
    auto_notes: list[str] = Field(default_factory=list)
    _decision_log: object | None = PrivateAttr(default=None)

    @property
    def sides(self) -> list[str]:
        """想定里出现的阵营，按首次声明顺序。"""
        return list(dict.fromkeys(p.side for p in self.platforms))

    @model_validator(mode="after")
    def normalize_anchors(self) -> "Laydown":
        """把 `relative.anchor` 里带序号的名字还原成声明名。

        模型常把参照写成 `red_fighter_1`（它以为那是第一架），而声明名在
        多平台时会被剥成 `red_fighter`，不还原就会找不到锚点。
        """
        names = {platform.name for platform in self.platforms}
        for platform in self.platforms:
            relative = platform.relative
            if relative and relative.anchor not in names:
                base = re.sub(r"_\d+$", "", relative.anchor)
                if base in names:
                    relative.anchor = base
        return self

    def of_side(self, side: str) -> list[PlatformSpec]:
        """取某一方的全部平台。"""
        return [p for p in self.platforms if p.side == side]

    def has_equipment(self, side: str, item: str) -> bool:
        """某一方是否装备了某类装备。"""
        return any(item in p.equipment for p in self.of_side(side))
