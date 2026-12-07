"""AFSIM IR 构建：common。"""

from __future__ import annotations

from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from dataclasses import dataclass
import hashlib
import json
import math
from afsim_lg.laydown.layout import EARTH_RADIUS_KM, destination, offset_route
from afsim_lg.laydown.platforms import PlatformModel, model_by_key
from afsim_lg.laydown.roles import role_by_key

DEFAULT_WEAPON_RANGE_KM = 12.0

DEFAULT_RADAR_RANGE_NM = 80.0

DEFAULT_RADAR_MAX_NM = 150.0


def radar_antenna_pattern_name(azimuth_deg: float, elevation_deg: float) -> str:
    """按波束宽度生成全局方向图名；同名在 globals 中只输出一份。"""

    def _fmt(value: float) -> str:
        return f"{value:g}".replace(".", "P")

    return f"SEARCH_ANTENNA_B{_fmt(azimuth_deg)}X{_fmt(elevation_deg)}"

DEFAULT_FIRE_GAP_SEC = 3.0

DEFAULT_RELOAD_SEC = 15.0

MISSILE_LAUNCH_ENVELOPE_KM = 40.0

FIRE_OFF_BORESIGHT_DEG = 45.0

EVENT_ENABLES = [
    "PLATFORM_ADDED",
    "SENSOR_TRACK_INITIATED",
    "SENSOR_DETECTION_ATTEMPT",
    "JAMMING_ATTEMPT",
    "MESSAGE_TRANSMITTED",
    "MESSAGE_RECEIVED",
    "WEAPON_FIRED",
    "WEAPON_HIT",
    "WEAPON_MISSED",
    "PLATFORM_BROKEN",
]

EQUIP_CODE = {
    "radar": "R",
    "eoir": "O",
    "esm": "E",
    "jammer": "J",
    "aam": "M",
    "sam": "S",
    "gun": "G",
    "artillery": "A",
    "rocket": "K",
    "mortar": "P",
    "spaa": "F",
    "atgm": "V",
    "arm": "H",
    "tbm": "T",
}

MISSILE_WEAPON = {
    "aam": "AAM",
    "sam": "SAM",
    "gun": "GUN",
    "spaa": "SPAA",
    "atgm": "ATGM",
    "arm": "ARM",
    "tbm": "TBM",
}

FIRE_ITEMS = ("aam", "sam", "gun", "spaa", "atgm", "arm", "tbm")

DEFAULT_GUN_RANGE_KM = 3.0

DEFAULT_SPAA_RANGE_KM = 6.0

DEFAULT_ATGM_RANGE_KM = 4.0

DEFAULT_MORTAR_RANGE_KM = 3.0

DEFAULT_ARM_RANGE_KM = 40.0

DEFAULT_TBM_RANGE_KM = 300.0

# 需求没写射程时的唯一默认表。aam/sam 取模板导弹真正能打到的包线，
# 不沿用 12 km 的通用兜底——那会让“导弹”比直瞄炮还近，语义不对。
# 间瞄三族不在这里：它们由射表按最近敌方距离选择（`_apply_indirect_range_spec`）。
WEAPON_DEFAULT_RANGE_KM = {
    "aam": MISSILE_LAUNCH_ENVELOPE_KM,
    "sam": MISSILE_LAUNCH_ENVELOPE_KM,
    "arm": DEFAULT_ARM_RANGE_KM,
    "tbm": DEFAULT_TBM_RANGE_KM,
    "atgm": DEFAULT_ATGM_RANGE_KM,
    "spaa": DEFAULT_SPAA_RANGE_KM,
    "gun": DEFAULT_GUN_RANGE_KM,
}

# 混装平台取哪一个弹种的默认射程：与验收 `_fire_range_km` 的优先顺序一致
_WEAPON_RANGE_PRIORITY = ("tbm", "arm", "atgm", "spaa", "sam", "aam", "gun")


def default_fire_range_km(equipment) -> float:
    """按已挂装备给默认交战射程（km）。

    Args:
        equipment: 平台装备列表/集合；只看弹种，不读需求原文。

    Returns:
        第一个命中弹种的默认射程；没有火力装备时回落到通用兜底 12 km。
    """
    items = set(equipment)
    for item in _WEAPON_RANGE_PRIORITY:
        if item in items:
            return WEAPON_DEFAULT_RANGE_KM[item]
    return DEFAULT_WEAPON_RANGE_KM

@dataclass(frozen=True)
class FireTable:
    """一张间瞄射表：名字、射程带与查表数据。

    数据来自 AFSIM 官方 `demos/fires` 的 152mm/155mm 射表（已在
    `workspace/experiments/fires_probe/` 实测命中）。表内嵌进 main.txt，
    不依赖外部 include——静态检查只认单文件文本。
    """

    key: str
    label: str
    min_km: float
    max_km: float
    # 表的自变量：152mm 给最大弹道高，155mm 给射角，火箭炮统一给射角
    abscissa_kind: str
    abscissa: tuple[float, ...]
    ranges_m: tuple[float, ...]
    tof_sec: tuple[float, ...]
    # 间瞄分两族：管式炮（tube）与火箭炮（rocket）。两族的射表语法、
    # 战斗部与发射间隔都不同，渲染时按族分支，选表也按族各管各的。
    family: str = "tube"
    table_syntax: str = "fires_table"
    salvo_interval_sec: float = 1.0

ARTILLERY_TABLES: tuple[FireTable, ...] = (
    FireTable(
        "ARTY_155",
        "155mm 榴弹炮",
        2.5,
        10.4,
        "elevation_angle",
        (100, 200, 300, 400, 500, 600, 700, 800),
        (2500, 4550, 6300, 7750, 8900, 9700, 10200, 10400),
        (7, 14, 21, 26.5, 33, 38.5, 44.3, 49.2),
    ),
    FireTable(
        "ARTY_152",
        "152mm 榴弹炮",
        16.9548,
        30.6869,
        "maximum_ordinate",
        (
            1262.84, 1424.94, 1747.79, 2025.67, 2351.48, 2693.45, 2988.04,
            3412.53, 3856.25, 4444.4, 4892.21, 5454.56, 6189.51, 6874.48,
            7586.17, 8302.16, 9153.56,
        ),
        (
            16954.8, 17772, 18657.5, 19507.1, 20368.3, 21218.2, 22028,
            22897.5, 23748.2, 24647.6, 25484.9, 26333.9, 27220.9, 28083.2,
            28915.5, 29815.9, 30686.9,
        ),
        (
            29.51, 31.91, 35.01, 37.86, 40.86, 43.96, 46.66, 49.91, 53.26,
            57.26, 60.36, 64.01, 68.56, 72.66, 76.86, 80.86, 85.46,
        ),
    ),
)

ROCKET_TABLES: tuple[FireTable, ...] = (
    FireTable(
        "ROCKET_107",
        "107mm 火箭炮",
        2,
        8.5,
        "elevation_angle",
        (
            8, 9.3, 10.7, 12.2, 13.7, 15.4,
            17.3, 19.3, 21.6, 24.1, 27, 30.5,
            35, 46,
        ),
        (
            2000, 2500, 3000, 3500, 4000, 4500,
            5000, 5500, 6000, 6500, 7000, 7500,
            8000, 8500,
        ),
        (
            6.6, 8.2, 9.9, 11.7, 13.6, 15.6,
            17.8, 20, 22.6, 25.3, 28.3, 31.8,
            36.2, 45.9,
        ),
        family="rocket",
        table_syntax="elevation_angle_table",
        salvo_interval_sec=0.5,
    ),
    FireTable(
        "ROCKET_122",
        "122mm 火箭炮",
        5,
        20.47,
        "elevation_angle",
        (
            3.5, 4.3, 5.2, 6.3, 7.5, 8.8,
            10.4, 12.2, 14.2, 16.5, 19, 21.9,
            25.1, 28.7, 33.3, 39.2, 47,
        ),
        (
            5000, 6000, 7000, 8000, 9000, 10000,
            11000, 12000, 13000, 14000, 15000, 16000,
            17000, 18000, 19000, 20000, 20470,
        ),
        (
            8.5, 10.5, 12.6, 15.2, 17.8, 20.6,
            23.8, 27.2, 30.8, 34.7, 38.8, 43.3,
            48.1, 53.4, 60.1, 68.3, 78.8,
        ),
        family="rocket",
        table_syntax="elevation_angle_table",
        salvo_interval_sec=0.5,
    ),
    FireTable(
        "ROCKET_220",
        "220mm 火箭炮",
        9,
        34,
        "elevation_angle",
        (
            5.1, 5.7, 6.3, 7, 7.8, 8.7,
            9.6, 10.6, 11.7, 12.9, 14.2, 15.6,
            17.1, 18.7, 20.4, 22.1, 24, 25.9,
            28, 30.1, 32.4, 34.9, 37.5, 40.5,
            44.3, 52.2,
        ),
        (
            9000, 10000, 11000, 12000, 13000, 14000,
            15000, 16000, 17000, 18000, 19000, 20000,
            21000, 22000, 23000, 24000, 25000, 26000,
            27000, 28000, 29000, 30000, 31000, 32000,
            33000, 34000,
        ),
        (
            13, 14.8, 16.5, 18.4, 20.6, 22.9,
            25.2, 27.7, 30.4, 33.2, 36.2, 39.3,
            42.6, 46, 49.5, 53, 56.8, 60.6,
            64.7, 68.8, 73.2, 77.9, 82.8, 88.3,
            95.1, 108.6,
        ),
        family="rocket",
        table_syntax="elevation_angle_table",
        salvo_interval_sec=2,
    ),
    FireTable(
        "ROCKET_300",
        "300mm 火箭炮",
        19,
        52,
        "elevation_angle",
        (
            7.4, 7.9, 8.3, 8.9, 9.4, 10,
            10.6, 11.2, 11.8, 12.4, 13.1, 13.8,
            14.5, 15.2, 16, 16.7, 17.5, 18.2,
            19, 19.8, 20.6, 21.4, 22.3, 23.1,
            23.9, 24.7, 25.5, 26.3, 27.1, 28,
            29.6, 30.4, 31.2,
        ),
        (
            19000, 20000, 21000, 22000, 23000, 24000,
            25000, 26000, 27000, 28000, 29000, 30000,
            31000, 32000, 33000, 34000, 35000, 36000,
            37000, 38000, 39000, 40000, 41000, 42000,
            43000, 44000, 45000, 46000, 47000, 48000,
            49000, 51000, 52000,
        ),
        (
            23.8, 25.3, 27, 28.7, 30.4, 32.2,
            34, 35.9, 37.8, 39.7, 41.7, 43.8,
            45.9, 47.9, 50.1, 52.2, 54.4, 56.5,
            58.7, 60.9, 63.3, 65.3, 67.6, 69.8,
            72, 74.2, 76.4, 78.6, 80.8, 83.1,
            87.4, 89.5, 91.6,
        ),
        family="rocket",
        table_syntax="elevation_angle_table",
        salvo_interval_sec=2,
    ),
)

MORTAR_TABLES: tuple[FireTable, ...] = (
    FireTable(
        "MORTAR_60",
        "60mm 迫击炮",
        1.596,
        3.68,
        "maximum_ordinate",
        (
            2581.65, 2581.3, 2548.23, 2510.96, 2468.58, 2419.26,
            2364.94, 2300.47, 2226.98, 2129.38, 2038.33,
        ),
        (
            1596.07, 1868.87, 2063.09, 2272.4, 2458.37, 2675.11,
            2850.41, 3075.58, 3277.17, 3359.59, 3680.16,
        ),
        (
            46.21, 46.21, 45.56, 45.56, 44.66, 44.66,
            43.51, 43.51, 42.76, 40.81, 40.81,
        ),
        family="mortar",
    ),
    FireTable(
        "MORTAR_120",
        "120mm 迫击炮",
        2.915,
        5.154,
        "maximum_ordinate",
        (
            164.536, 190.664, 237.88, 281.871, 323.634, 389.047,
            445.595, 521.39, 605.958, 711.545,
        ),
        (
            2915.58, 2938.3, 3411, 3658.46, 3679.66, 4153.6,
            4402.54, 4652.57, 4900.83, 5153.65,
        ),
        (
            11.71, 11.71, 14.06, 15.31, 15.31, 18.01,
            19.21, 20.71, 22.36, 24.16,
        ),
        family="mortar",
    ),
)

DEFAULT_ARTILLERY_RANGE_KM = 20.0

DEFAULT_ARTILLERY_FIRE_GAP_SEC = 30.0

DEFAULT_ROCKET_RANGE_KM = 20.0

ROCKET_SALVO = 4

def artillery_table(range_km: float | None) -> FireTable:
    """按交战距离挑射表。

    射程带是硬约束：落在哪张表里就用哪张；落在带外时夹到最近的一张，
    “能不能打”由 `capability` 的 `artillery_range` 规则在解析前判掉。

    Args:
        range_km: 需求或实际交战距离（公里）；None 用默认距离。

    Returns:
        选中的射表。
    """
    if range_km is None:
        range_km = DEFAULT_ARTILLERY_RANGE_KM
    for table in ARTILLERY_TABLES:
        if table.min_km <= range_km <= table.max_km:
            return table
    return min(
        ARTILLERY_TABLES,
        key=lambda item: min(
            abs(range_km - item.min_km), abs(range_km - item.max_km)
        ),
    )

def rocket_table(range_km: float | None) -> FireTable:
    """按交战距离挑火箭炮射表：覆盖该距离的表里取上限最小的一张。

    四张表的射程带互相重叠（122mm 到 20.47 km、220mm 从 9 km 起），
    取“上限最小”等于优先用能打到的最短飞行时间那张，既不浪费弹道，
    也保证同一距离每次选表结果一致。带外由 `capability` 的
    `rocket_range` 规则在解析前判掉。

    Args:
        range_km: 需求或实际交战距离（公里）；None 用默认距离。

    Returns:
        选中的射表。
    """
    if range_km is None:
        range_km = DEFAULT_ROCKET_RANGE_KM
    for table in ROCKET_TABLES:
        if table.min_km <= range_km <= table.max_km:
            return table
    return min(
        ROCKET_TABLES,
        key=lambda item: min(
            abs(range_km - item.min_km), abs(range_km - item.max_km)
        ),
    )

def mortar_table(range_km: float | None) -> FireTable:
    """按交战距离挑迫击炮射表：覆盖该距离的表里取上限最小的一张。

    60mm 与 120mm 表在 2.9–3.68 km 重叠；取上限最小等于优先用弹道更短的
    60mm。带外由 `capability` 的 `mortar_range` 规则在解析前判掉。

    Args:
        range_km: 需求或实际交战距离（公里）；None 用默认距离。

    Returns:
        选中的射表。
    """
    if range_km is None:
        range_km = DEFAULT_MORTAR_RANGE_KM
    for table in MORTAR_TABLES:
        if table.min_km <= range_km <= table.max_km:
            return table
    return min(
        MORTAR_TABLES,
        key=lambda item: min(
            abs(range_km - item.min_km), abs(range_km - item.max_km)
        ),
    )

DOMAIN_MOVER = {
    "air": "WSF_AIR_MOVER",
    "ground": "WSF_GROUND_MOVER",
    "surface": "WSF_SURFACE_MOVER",
    "subsurface": "WSF_SUBSURFACE_MOVER",
    "space": "WSF_SPACE_MOVER",
}

SPACE_START_DATE = "jun 07 2020"

SPACE_START_TIME = "00:00:00"

SPACE_EPOCH = f"{SPACE_START_DATE} {SPACE_START_TIME}.00"

EARTH_MU = 3.986004418e14

EARTH_RADIUS_M = 6371000.0

EARTH_OMEGA = 7.2921159e-5

WGS84_A_KM = 6378.137

WGS84_E2 = 0.00669437999014

def geocentric_radius_km(lat_deg: float, alt_km: float) -> float:
    """WGS-84 大地坐标 → 地心半径（公里）。

    引子：卫星的“高度 550 公里”是椭球高度，而圆轨道速度要用**地心半径**
    算。用球半径（6371 km）代替，速度会偏小千分之一量级，轨道变成 e≈0.002
    的微椭圆——600 秒内看不出来，飞满一小时高度就能漂 ±20 km。

    Args:
        lat_deg: 大地纬度（度）。
        alt_km: 椭球高度（公里）。

    Returns:
        地心半径（公里）。
    """
    phi = math.radians(lat_deg)
    sin_phi = math.sin(phi)
    prime_vertical = WGS84_A_KM / math.sqrt(1.0 - WGS84_E2 * sin_phi**2)
    x = (prime_vertical + alt_km) * math.cos(phi)
    z = ((1.0 - WGS84_E2) * prime_vertical + alt_km) * sin_phi
    return math.hypot(x, z)

def orbit_velocity(
    lat_deg: float,
    alt_km: float,
    incl_deg: float,
    ecc: float = 0.0,
    apo_alt_km: float | None = None,
) -> tuple[float, float, float]:
    """轨道初速（地固 NED，m/s）：北、东、下三分量。

    AFSIM 的 `initial_state_lla` 速度在地固系里，必须减掉地球自转的东向
    分量 `ωR·cosφ`；不减的话轨道能量偏高，实测 i=85°/561 km 时远地点被拉到
    776 km，补偿后回到 552–604 km（剩余起伏是椭球高度，不是误差）。
    探针 `workspace/experiments/s33_probe/` 复核了这条约定：按惯性速度直接填
    “近地点 500 / 远地点 2000”会把远地点顶到 4700 km，扣掉自转分量后才回到
    2020 km。

    方位角由倾角与纬度决定：`sin A = cos i / cos φ`。倾角小于纬度时轨道到
    不了该纬度，退化成等纬度圆轨道（速度正东），这也是物理上的极值点。

    Args:
        lat_deg: 星下点纬度（度）。
        alt_km: 高度（公里）。圆轨道是轨道高度；椭圆轨道是**近地点**高度。
        incl_deg: 轨道倾角（度，0–180，>90 为逆行）。
        ecc: 偏心率，0 为圆轨道。
        apo_alt_km: 远地点高度（公里），给了它时反算偏心率。

    Returns:
        (velN, velE, velD)，单位 m/s。
    """
    radius = geocentric_radius_km(lat_deg, alt_km) * 1000.0
    # 近地点速度由活力公式给出：v² = μ(2/r - 1/a)，圆轨道退化成 sqrt(μ/r)
    if apo_alt_km:
        apo_radius = EARTH_RADIUS_M + apo_alt_km * 1000.0
        semi_major = 0.5 * (radius + apo_radius)
        speed = math.sqrt(EARTH_MU * (2.0 / radius - 1.0 / semi_major))
    elif ecc > 0.0:
        speed = math.sqrt(EARTH_MU * (1.0 + ecc) / radius)
    else:
        speed = math.sqrt(EARTH_MU / radius)
    phi = math.radians(lat_deg)
    cos_phi = math.cos(phi)
    if abs(cos_phi) < 1e-6:
        # 正上方是极点：任何倾角都过顶，取正北
        return speed, 0.0, 0.0
    sin_a = math.cos(math.radians(incl_deg)) / cos_phi
    sin_a = max(-1.0, min(1.0, sin_a))
    azimuth = math.asin(sin_a)
    vel_n = speed * math.cos(azimuth)
    # 地固系：减去随地球一起转的东向速度（用卫星所在半径，不是地面半径），
    # 剩下的才是相对地面的速度
    vel_e = speed * math.sin(azimuth) - EARTH_OMEGA * radius * cos_phi
    return vel_n, vel_e, 0.0

def mover_of(platform: PlatformSpec) -> str:
    """平台 mover：角色显式指定优先，其次按域默认。

    直升机的 `WSF_ROTORCRAFT_MOVER` 与固定站点的 `WSF_GROUND_MOVER` 是
    角色属性而不是域属性——同为 air 域，固定翼和旋翼的 mover 不一样。

    Args:
        platform: 平台声明。

    Returns:
        AFSIM mover 类型名。
    """
    role = role_by_key(platform.role)
    if role and role.mover:
        return role.mover
    # 角色比声明更权威：模型常常不填 domain，归一化才会按角色补齐
    domain = role.domain if role else platform.domain
    return DOMAIN_MOVER[domain]

def to_dms(value: float, is_lat: bool) -> str:
    """把十进制度转成 AFSIM 的 DMS 写法。

    Args:
        value: 十进制度，南纬/西经为负。
        is_lat: True 表示纬度，决定半球后缀。

    Returns:
        形如 `30:00:00.00n` 的坐标文本。
    """
    hemi = ("n" if value >= 0 else "s") if is_lat else ("e" if value >= 0 else "w")
    # 用整数百分秒分解，避免 0.95 度被算成 56 分 60 秒这种非法值
    total = round(abs(value) * 360000)
    degree, rest = divmod(total, 360000)
    minute, rest = divmod(rest, 6000)
    second = rest / 100
    return f"{degree:02d}:{minute:02d}:{second:05.2f}{hemi}"

def resolve_routes(laydown: Laydown) -> dict[str, list[Waypoint]]:
    """把相对部署换算成绝对航路。

    参照平台必须在本条之前声明，否则拿不到锚点，只能退回模型给的绝对
    坐标——这种情况由 `build` 的语义校验负责报出来。

    Args:
        laydown: 部署态。

    Returns:
        平台声明名 → 绝对航路。
    """
    placed: dict[str, list[Waypoint]] = {}
    for platform in laydown.platforms:
        route = list(platform.route)
        relative = platform.relative
        anchor_route = placed.get(relative.anchor) if relative else None
        if relative and anchor_route:
            lat, lon = destination(
                anchor_route[0].lat,
                anchor_route[0].lon,
                relative.bearing_deg,
                relative.distance_km,
            )
            if route:
                # 整条航路跟着平移，首点落在算出来的位置上
                dlat, dlon = lat - route[0].lat, lon - route[0].lon
                route = [
                    point.model_copy(update={"lat": point.lat + dlat, "lon": point.lon + dlon})
                    for point in route
                ]
            else:
                route = [Waypoint(lat=lat, lon=lon)]
        placed[platform.name] = route
    return placed

def instances_per_wave(platform: PlatformSpec) -> int:
    """每批架数：`count` 是总数，按波次均分（不足一批的补进最后一批）。"""
    if platform.wave_count <= 1:
        return platform.count
    return -(-platform.count // platform.wave_count)

def total_instances(platform: PlatformSpec) -> int:
    """展开波次后的实例总数，验收与语义校验都按这个口径数平台。"""
    return instances_per_wave(platform) * platform.wave_count

def wave_gaps(platform: PlatformSpec, waves: int | None = None) -> list[float]:
    """相邻批次之间实际生效的间隔序列（共批数减一项）。

    需求可能只给一个固定间隔（`wave_interval_sec`），也可能逐批给不同值
    （`wave_intervals`）；后者优先，缺项用最后一项补齐，保证长度够用。

    Args:
        platform: 平台声明。
        waves: 只看前 N 批的间隔；默认用平台自己的批数。

    Returns:
        长度为「批数-1」的间隔列表；单批时为空。
    """
    count = platform.wave_count if waves is None else waves
    if count <= 1:
        return []
    gaps = platform.wave_intervals[: count - 1]
    fallback = gaps[-1] if gaps else platform.wave_interval_sec
    return gaps + [fallback] * (count - 1 - len(gaps))

def instance_names(platform: PlatformSpec) -> list[str]:
    """平台实例名：单实例用原名，多实例加序号（含波次展开后的总量）。"""
    total = total_instances(platform)
    if total == 1:
        return [platform.name]
    return [f"{platform.name}_{i}" for i in range(1, total + 1)]

def instance_creation_sec(platform: PlatformSpec, index: int) -> float:
    """第 index 个实例的入场时刻：首批偏移 + 前序批次间隔累加。"""
    if platform.wave_count <= 1:
        return platform.wave_start_sec
    wave = index // instances_per_wave(platform)
    return platform.wave_start_sec + sum(wave_gaps(platform)[:wave])

def component_refs(platform: PlatformSpec, family: str) -> list:
    """取平台上的同类全部组件引用；旧字符串装备自动视为默认变体。"""
    from afsim_lg.laydown.schema import ComponentRef

    refs = []
    for item in platform.equipment:
        ref = item if isinstance(item, ComponentRef) else ComponentRef(item)
        if ref.family == family:
            refs.append(ref)
    return refs


def component_ref(platform: PlatformSpec, family: str):
    """取平台上的首个同类组件引用；旧字符串装备自动视为默认变体。"""
    refs = component_refs(platform, family)
    return refs[0] if refs else None


def asset_sensor_defaults(platform: PlatformSpec, family: str) -> dict:
    """读取 `corpus` 资产的安全传感器默认参数，不覆盖审校机型且不透传高风险字段。

    依据 B2 雷达探针结论：主线默认只读取 radar 的 `range_km` / `frequency_mhz`
    与 esm/jammer 的 `frequency_mhz`，不透传未校核 `power_w` 与固定窄波束，
    也不透传单位未核验的 `prf_hz` / `pulse_width_us`。
    """
    asset_key = getattr(platform, "asset_key", None)
    if not asset_key or family not in {"radar", "esm", "jammer", "eoir"}:
        return {}
    from afsim_lg.assets import default_catalog

    catalog = default_catalog()
    if asset_key not in catalog:
        return {}
    profile = catalog.get(asset_key)
    if profile.tier == "curated":
        return {}
    sensors = [sensor for sensor in profile.sensors if sensor.family == family]
    if not sensors:
        return {}
    if family in {"radar", "esm", "jammer"}:
        chosen = next(
            (sensor for sensor in sensors if sensor.slot_id == family),
            sensors[0],
        )
    else:
        chosen = max(sensors, key=lambda item: (item.range_km or 0.0, item.slot_id))
    defaults: dict = {}
    if family == "radar":
        if chosen.range_km is not None:
            defaults["range_km"] = chosen.range_km
        if chosen.frequency_mhz is not None:
            defaults["frequency_mhz"] = chosen.frequency_mhz
    elif family in {"esm", "jammer"} and chosen.frequency_mhz is not None:
        defaults["frequency_mhz"] = chosen.frequency_mhz
    return defaults


def sensor_spec_params(
    platform: PlatformSpec,
    family: str,
    frequency_mhz: float,
    range_km: float | None,
    controls=None,
) -> tuple[dict, dict, tuple[str, ...]]:
    """计算传感器的 `(defaults, overrides, protected)` 三层规格。

    优先级固定为：行为保护字段 > 需求显式参数（overrides）> 显式 ComponentRef.params
    > 资产库安全默认值 / 审校机型指标 > 组件注册表默认。
    """
    asset_defaults = asset_sensor_defaults(platform, family)
    model = model_by_key(platform.model)
    mast_height = 30.0 if platform.domain == "surface" else 0.0
    if family == "radar":
        default_range = asset_defaults.get("range_km")
        if default_range is None and model is not None:
            default_range = model.radar_range_km
        defaults = {
            "range_km": default_range,
            "frequency_mhz": asset_defaults.get("frequency_mhz", 9000.0),
            "mast_height_m": mast_height,
            "reports_side": platform.name in getattr(controls, "reports_side", frozenset()),
            "terrain_masking": (
                platform.domain == "ground"
                and bool(getattr(controls, "terrain_masking", False))
            ),
            "initially_on": platform.name not in getattr(controls, "radar_off", frozenset()),
        }
        overrides: dict = {}
        if range_km is not None:
            overrides["range_km"] = range_km
        if frequency_mhz != 9000.0:
            overrides["frequency_mhz"] = frequency_mhz
        protected = (
            ("reports_side", "terrain_masking", "initially_on")
            if controls is not None
            else ()
        )
        return defaults, overrides, protected
    if family == "esm":
        defaults = {
            "frequency_mhz": asset_defaults.get("frequency_mhz", 9000.0),
            "mast_height_m": mast_height,
            "reports_side": platform.name in getattr(controls, "reports_side", frozenset()),
        }
        overrides = {"frequency_mhz": frequency_mhz} if frequency_mhz != 9000.0 else {}
        protected = ("reports_side",) if controls is not None else ()
        return defaults, overrides, protected
    if family == "eoir":
        return {"mast_height_m": mast_height}, {}, ()
    if family == "jammer":
        defaults = {
            "frequency_mhz": asset_defaults.get("frequency_mhz", 9000.0),
            "auto_start": platform.name
            not in getattr(controls, "skip_static_jammer", frozenset()),
        }
        overrides = {"frequency_mhz": frequency_mhz} if frequency_mhz != 9000.0 else {}
        protected = ("auto_start",) if controls is not None else ()
        return defaults, overrides, protected
    return {}, {}, ()


def build_component_from_ref(
    platform: PlatformSpec,
    family: str,
    ref,
    params: dict,
    *,
    overrides: dict | None = None,
    protected: tuple[str, ...] = (),
):
    """按指定 ComponentRef 构建组件：需求显式参数优先于组件自带参数。"""
    from afsim_lg.catalog import build as build_component
    from afsim_lg.catalog import default_for, get as get_component

    definition = (
        get_component(ref.variant)
        if ref is not None and ref.variant
        else default_for(family, platform.domain)
    )
    if definition.family != family:
        raise ValueError(f"组件 {definition.key} 不属于装备族 {family}")
    if platform.domain not in definition.domains:
        raise ValueError(f"组件 {definition.key} 不支持域 {platform.domain}")
    values = dict(params)
    if ref is not None:
        values.update(ref.params)
    if overrides:
        values.update(overrides)
    for name in protected:
        if name in params:
            values[name] = params[name]
    return build_component(definition.key, values)


def build_platform_component(
    platform: PlatformSpec,
    family: str,
    params: dict,
    *,
    overrides: dict | None = None,
    protected: tuple[str, ...] = (),
):
    """按 ComponentRef 选择注册表变体；需求显式与行为控制字段优先于显式参数。"""
    ref = component_ref(platform, family)
    if ref is None and not (family == "comm" and platform.commander):
        raise KeyError(f"平台 {platform.name} 未装备 {family}")
    return build_component_from_ref(
        platform, family, ref, params, overrides=overrides, protected=protected
    )


def rename_sensor_build(build, name: str):
    """把传感器块与蓝图挂载的实例名改成指定槽位名，复用同一组件定义。"""
    from dataclasses import replace

    def rename_head(line: str) -> str:
        stripped = line.lstrip()
        if not stripped.startswith("sensor "):
            return line
        indent = line[: len(line) - len(stripped)]
        newline = "\n" if line.endswith("\n") else ""
        parts = stripped.rstrip("\n").split()
        if len(parts) < 2:
            return line
        parts[1] = name
        return indent + " ".join(parts) + newline

    lines = tuple(rename_head(line) for line in build.lines)
    mounts = []
    for mount in build.mounts:
        parts = mount.split()
        if len(parts) >= 2 and parts[0] == "sensor":
            parts[1] = name
            mounts.append(" ".join(parts))
        else:
            mounts.append(mount)
    mounts_tuple = tuple(mounts)
    component = (
        replace(build.component, mounts=mounts_tuple)
        if build.component is not None
        else None
    )
    return replace(build, component=component, lines=lines, mounts=mounts_tuple)


def build_sensor_builds(
    platform: PlatformSpec,
    family: str,
    frequency_mhz: float,
    range_km: float | None,
    controls=None,
) -> list:
    """按统一规格优先级与多槽位规则构建同族全部传感器组件。"""
    defaults, overrides, protected = sensor_spec_params(
        platform, family, frequency_mhz, range_km, controls
    )
    refs = component_refs(platform, family)
    if not refs:
        return []
    if family == "jammer":
        refs = refs[:1]
    builds = []
    used_names: set[str] = set()
    for index, ref in enumerate(refs):
        build = build_component_from_ref(
            platform, family, ref, defaults, overrides=overrides, protected=protected
        )
        slot_name = getattr(ref, "slot", None)
        if slot_name or len(refs) > 1:
            if slot_name and slot_name not in used_names:
                target = slot_name
            elif index == 0 and family not in used_names:
                target = family
            else:
                target = f"{family}_{index + 1}"
            used_names.add(target)
            build = rename_sensor_build(build, target)
        builds.append(build)
    return builds


def _explicit_component_suffix(platform: PlatformSpec) -> str:
    """显式变体、参数或槽位名必须进入类型名，避免不同组件体共用类型。"""
    explicit = [
        {
            "family": str(item),
            "variant": getattr(item, "variant", None),
            "params": getattr(item, "params", {}),
            "slot": getattr(item, "slot", None),
        }
        for item in platform.equipment
        if getattr(item, "variant", None)
        or getattr(item, "params", None)
        or getattr(item, "slot", None)
    ]
    if not explicit:
        return ""
    payload = json.dumps(explicit, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "_C" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:10].upper()


def _equipment_key(platform: PlatformSpec) -> str:
    """生成 platform_type 后缀：按装备排序拼缩写，带通信再加 C。"""
    # comm 单独折叠成 C，所以不参与 EQUIP_CODE 查表
    codes = sorted(
        EQUIP_CODE[item] for item in platform.equipment if item in EQUIP_CODE
    )
    key = "".join(codes)
    if "comm" in platform.equipment or platform.commander:
        key += "C"
    return key or "B"

def type_name(platform: PlatformSpec) -> str:
    """platform_type 名：阵营 + 域 + 机型 + 装备组合，同组合共用一个类型。

    机型必须进名字，否则同一方两型战斗机（都是 radar+comm）会被合并成一个
    `platform_type`，隐身机的雷达特征会连累非隐身机。火力参数（弹量/射程）
    同样参与命名：同名类型只能有一份武器块，否则两架弹量不同的飞机会被合并
    成同一型号。
    """
    scope = f"{platform.side.upper()}_{platform.domain.upper()}"
    model = model_by_key(platform.model)
    if model:
        scope += f"_{model.key.upper()}"
    elif getattr(platform, "asset_key", None):
        # 不同语料资产带着不同的传感器规格，类型名必须隔离以免误合并
        digest = hashlib.sha256(str(platform.asset_key).encode("utf-8")).hexdigest()[:8].upper()
        scope += f"_A{digest}"
    name = f"{scope}_{_equipment_key(platform)}"
    name += _explicit_component_suffix(platform)
    if platform.domain == "space":
        # 卫星不挂装备，装备码恒为 B，光看名字分不清角色，用角色名补足可读性；
        # 轨道参数（高度/倾角/椭圆/变轨）决定类型体内容，也必须进名字，
        # 否则两颗同角色不同轨道的卫星会共用一份 mover 与变轨脚本
        suffix = "TLE" + _tle_number(platform.orbit_tle) if platform.orbit_tle else (
            f"{platform.orbit_alt_km:g}K{platform.orbit_incl_deg:g}I"
        )
        if platform.orbit_apo_alt_km:
            suffix += f"A{platform.orbit_apo_alt_km:g}"
        elif platform.orbit_ecc:
            suffix += f"E{platform.orbit_ecc:g}"
        if platform.orbit_burn_sec is not None and platform.orbit_burn_dv_mps:
            suffix += f"B{platform.orbit_burn_sec:g}_{platform.orbit_burn_dv_mps:g}"
        if "comm" in platform.equipment:
            suffix += "_C"
        return (
            f"{scope}_{(platform.role or 'satellite').upper()}_"
            f"{suffix}".replace(".", "p")
        )
    if "mortar" in platform.equipment:
        # 迫击炮与榴弹炮/火箭炮各有一套射表，射表 key 与距离都进类型名
        table = mortar_table(platform.weapon_range_km)
        name += f"_{table.key}"
        if platform.weapon_range_km:
            name += f"_r{platform.weapon_range_km:g}".replace(".", "p")
        return name
    if "rocket" in platform.equipment:
        # 火箭炮的射表与交战距离都进类型名：同名类型只能有一份火力块与脚本
        table = rocket_table(platform.weapon_range_km)
        name += f"_{table.key}"
        if platform.weapon_range_km:
            name += f"_r{platform.weapon_range_km:g}".replace(".", "p")
        return name
    if "artillery" in platform.equipment:
        # 射表与交战距离都进类型名：同名类型只能有一份火力块与脚本
        table = artillery_table(platform.weapon_range_km)
        name += f"_{table.key}"
        if platform.weapon_range_km:
            name += f"_r{platform.weapon_range_km:g}".replace(".", "p")
        return name
    if set(FIRE_ITEMS) & set(platform.equipment):
        if platform.weapon_quantity != 2:
            name += f"_q{platform.weapon_quantity}"
        if platform.weapon_range_km:
            name += f"_r{platform.weapon_range_km:g}".replace(".", "p")
        # 挂架深度与装填量也决定武器块内容，同名类型只能留一份
        if platform.magazine_depth != 2:
            name += f"_d{platform.magazine_depth}"
        if platform.reload_increment:
            name += f"_i{platform.reload_increment}"
    return name

def render_type_name(platform: PlatformSpec, controls=None) -> str:
    """把行为控制纳入类型指纹，避免同型平台共享错误的静态组件。"""
    name = type_name(platform)
    if controls is None:
        return name
    flags = "".join(
        code
        for code, enabled in (
            ("S", platform.name in getattr(controls, "skip_shooter", frozenset())),
            ("R", platform.name in getattr(controls, "reports_side", frozenset())),
            ("O", platform.name in getattr(controls, "radar_off", frozenset())),
            ("J", platform.name in getattr(controls, "skip_static_jammer", frozenset())),
            ("C", platform.name in getattr(controls, "coop_shooters", frozenset())),
            ("T", platform.name in getattr(controls, "coop_trackers", frozenset())),
            (
                "M",
                platform.domain == "ground"
                and "radar" in platform.equipment
                and bool(getattr(controls, "terrain_masking", False)),
            ),
        )
        if enabled
    )
    return f"{name}_B{flags}" if flags else name


def follower_type_label(
    platform: PlatformSpec, controls, lead_name: str, forward_m: float, right_m: float
) -> str:
    """动态保持僚机类型名：同型不同站位/不同长机的僚机不得共享 platform_type。

    指纹由 WSF_FORMATION_FLYER + 长机实例名 + 本站位偏移决定（AFSIM 站位保持
    偏移写进 mover 块）；无偏移摘要会让楔形左右僚机错误合并为同一类型。
    """
    base = render_type_name(platform, controls)
    digest = hashlib.sha256(
        f"FF|{lead_name}|{forward_m:.1f}|{right_m:.1f}".encode("utf-8")
    ).hexdigest()[:6].upper()
    return f"{base}_FF{digest}"


def holding_leader_global_index(platform: PlatformSpec, index: int) -> int:
    """实例 index 所在波次的长机全局下标。"""
    per_wave = instances_per_wave(platform)
    wave = index // per_wave if per_wave else 0
    return wave * per_wave + platform.formation_leader_index


def holding_instance_order(platform: PlatformSpec, total: int) -> list[int]:
    """实例渲染顺序：每波长机在先，其余按槽位顺序（长机须先于僚机初始化）。"""
    per_wave = instances_per_wave(platform)
    if per_wave <= 0:
        return list(range(total))
    order: list[int] = []
    for start in range(0, total, per_wave):
        wave = list(range(start, min(start + per_wave, total)))
        leader = start + platform.formation_leader_index
        if leader in wave:
            wave.remove(leader)
            wave.insert(0, leader)
        order.extend(wave)
    return order


def holding_cruise_kts(platform: PlatformSpec, route) -> float:
    """长机巡航速度（节）：航路给速取最大值，缺失回落角色航速上限，再缺按 450。"""
    speeds = [point.speed_kts for point in route or [] if point.speed_kts]
    if speeds:
        return float(max(speeds))
    role = role_by_key(platform.role)
    if role is not None and role.speed_kts:
        return float(max(role.speed_kts))
    return 450.0


def holding_max_speed_kts(cruise_kts: float) -> float:
    """僚机最大速度（节）：按长机巡航比例放宽，保底 650（P0-A 变体 E 口径）。"""
    return max(cruise_kts * 1.5, 650.0)


def _route_block(route: list[Waypoint], indent: str) -> list[str]:
    """渲染 route 块；首点必须以 speed 结尾，否则飞机会从静止起步。"""
    lines = [f"{indent}route"]
    for index, point in enumerate(route):
        parts = [
            f"{indent}   position {to_dms(point.lat, True)} {to_dms(point.lon, False)}",
            f"altitude {point.alt_m:g} m msl",
        ]
        # 首点必须给速度；其余点给了速度就写，没给表示沿用上一段。
        # 地面静止平台会给 0，此时不写 speed（`speed 0 kts` 不合法）
        if point.speed_kts:
            parts.append(f"speed {point.speed_kts:g} kts")
        lines.append(" ".join(parts))
    lines.append(f"{indent}end_route")
    return lines

def _route_with_profile(platform: PlatformSpec, route: list[Waypoint]) -> list[Waypoint]:
    """低空突防只改高度剖面；无 DTED 时不声称地形遮蔽。"""
    if getattr(platform, "altitude_profile", None) != "low":
        return route
    return [
        Waypoint(lat=point.lat, lon=point.lon, alt_m=400.0, speed_kts=point.speed_kts)
        for point in route
    ]

def _tle_number(lines: list[str]) -> str:
    """从两行根数第一行里取卫星编号（第 3–7 列），用作类型名后缀。

    Args:
        lines: 两行根数原文。

    Returns:
        卫星编号；取不到时返回 `TLE`。
    """
    if lines:
        parts = lines[0].split()
        if len(parts) >= 2:
            return parts[1]
    return "TLE"

def _lat_text(lat: float) -> str:
    """纬度写成 AFSIM 认的 `34n` / `34s`。"""
    return f"{abs(lat):g}{'n' if lat >= 0 else 's'}"

def _lon_text(lon: float) -> str:
    """经度写成 AFSIM 认的 `119e` / `119w`。"""
    return f"{abs(lon):g}{'e' if lon >= 0 else 'w'}"
