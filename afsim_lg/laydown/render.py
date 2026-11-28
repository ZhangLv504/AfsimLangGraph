"""把部署态结构渲染成可运行的 AFSIM 工程文本。

渲染是确定性的：同一份 Laydown 永远产出同一份文本。所有组件都取自
已用 mission.exe 实测过的构件（雷达、EOIR、ESM、RF 干扰机、数据链、
航迹处理器），组合关系固定，不再依赖模型逐行写对块闭合与挂载。

坐标有两种来源：绝对经纬度，或“相对某个平台 + 方位 + 距离”。后者由
这里按大圆公式换算——需求里的“东北 100 公里”必须落成真实几何，而不是
让模型猜一个看着差不多的坐标。
"""

import math
from dataclasses import dataclass

from afsim_lg.laydown.platforms import PlatformModel, model_by_key
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

EARTH_RADIUS_KM = 6371.0
# 需求没写射程时的交战门限；与 typescript 里的默认值保持一致
DEFAULT_WEAPON_RANGE_KM = 12.0
# 需求没写探测距离时的雷达默认值（nm）；组件命名也用这两个数，避免两处各写一遍
DEFAULT_RADAR_RANGE_NM = 80.0
DEFAULT_RADAR_MAX_NM = 150.0
# 两次发射之间的间隔与打完一个挂架的装填时间：太快会一秒钟泼完所有弹，
# 太慢则在 180–300 秒的想定里打不完第二架目标
DEFAULT_FIRE_GAP_SEC = 3.0
DEFAULT_RELOAD_SEC = 15.0
# 导弹模板的可用发射包线（km）。需求写“射程 80 公里”时验收按 80 判，但
# 模板导弹迎头只能打到 45–50 km，在 60 km 外开火全是注定脱靶的弹——
# 脚本在包线内才发射，等目标自己进来（实测 45 km 命中、50 km 脱靶）
MISSILE_LAUNCH_ENVELOPE_KM = 40.0
# 发射离轴角上限（度）。这不只是“战术合不合理”的问题，而是能不能打中的问题：
# 导弹发射时继承载机速度方向，离轴越大越要先掉头。实测同一场景下 60° 发射时
# 导弹要掰 180°，能量全耗在转弯上，PCA 27.6 km；45° 及以内 PCA 降到 2.3 m。
# 门限用 `RelativeBearingTo`（目标方位相对机头）判定；静止的地面/水面阵地
# 可全向转动，不套这个门限（见 `_shooter_block`）。
FIRE_OFF_BORESIGHT_DEG = 45.0

# 与 nodes.OUTPUT_SPECS 的 event_output 项保持一致：验收读得到的事件
EVENT_ENABLES = [
    "PLATFORM_ADDED",
    "SENSOR_TRACK_INITIATED",
    "SENSOR_DETECTION_ATTEMPT",
    "JAMMING_ATTEMPT",
    "MESSAGE_TRANSMITTED",
    "MESSAGE_RECEIVED",
    "WEAPON_FIRED",
    "WEAPON_HIT",
    "PLATFORM_BROKEN",
]

# 装备缩写用于拼接 platform_type 名，保证同型平台复用同一个类型定义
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

# 火力装备名到武器名，武器名同时用作 platform_type 内的 weapon 实例名
MISSILE_WEAPON = {
    "aam": "AAM",
    "sam": "SAM",
    "gun": "GUN",
    "spaa": "SPAA",
    "atgm": "ATGM",
    "arm": "ARM",
    "tbm": "TBM",
}

# 会挂武器块的装备；弹量/射程/装填参数参与类型命名，共用一套后缀规则
FIRE_ITEMS = ("aam", "sam", "gun", "spaa", "atgm", "arm", "tbm")

# 直瞄火炮的默认交战距离（km）：坦克主炮的有效直瞄距离就是这个量级
DEFAULT_GUN_RANGE_KM = 3.0
# 自行高炮默认交战距离（km）：按斜距算。3 km 高度、4 km 水平的飞机斜距
# 已到 5 km，套坦克炮的 3 km 会在飞机飞到头顶前一直不开火，所以留到 6 km。
DEFAULT_SPAA_RANGE_KM = 6.0
# 反坦克导弹默认交战距离（km）：模板在 3 km 实测命中，4 km 留一点余量
DEFAULT_ATGM_RANGE_KM = 4.0
# 迫击炮默认交战距离（km）：落在 60mm 射表带中部
DEFAULT_MORTAR_RANGE_KM = 3.0
# 反辐射导弹的默认交战距离（km）：模板能量在 40 km 量级可稳定命中
DEFAULT_ARM_RANGE_KM = 40.0
# 弹道导弹默认射程（km）：模板按 300 km 级装订，更远交给需求门限
DEFAULT_TBM_RANGE_KM = 300.0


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

# 火箭炮射表：官方 demos/fires 的 elevation 三列表，覆盖 2–52 km。
# 只收四张能拼成连续射程带的表——60mm/122mm short/160mm/227mm/240mm
# 与这四张重叠，接进来只增加维护面，不增加覆盖。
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

# 迫击炮射表：官方 `demos/fires/types` 的 60mm/120mm 两表，射程带接成
# 1.6–5.15 km。与管式炮同用 maximum_ordinate 三列语法，但战斗部用分级杀伤，
# 所以单独成族，避免和榴弹炮互相抢表。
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

# 间瞄火炮的默认交战距离：落在 152mm 表中间，够不到时由需求或实际距离改写
DEFAULT_ARTILLERY_RANGE_KM = 20.0
# 间瞄的发射间隔：一发弹道要飞 30–85 s，3 s 一发会在命中前把弹打光
DEFAULT_ARTILLERY_FIRE_GAP_SEC = 30.0
# 火箭炮默认按 20 km 选表（122mm），一次齐射 4 发：单发命中率不够，
# 4 发面杀伤才能稳定摧毁一个点目标，又不会把 300 s 的想定打空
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


# 每种空间域对应的 mover 与是否必须显式声明 spatial_domain
DOMAIN_MOVER = {
    "air": "WSF_AIR_MOVER",
    "ground": "WSF_GROUND_MOVER",
    "surface": "WSF_SURFACE_MOVER",
    "subsurface": "WSF_SUBSURFACE_MOVER",
    "space": "WSF_SPACE_MOVER",
}

# 太空域的固定历元：轨道初态必须绑定一个时刻，否则卫星位置无法确定。
# 先写死一个常量，等需求真的点名历元再升成字段（v1 只做基础卫星）。
SPACE_START_DATE = "jun 07 2020"
SPACE_START_TIME = "00:00:00"
SPACE_EPOCH = f"{SPACE_START_DATE} {SPACE_START_TIME}.00"
# 圆轨道初速与地球自转补偿用到的常数
EARTH_MU = 3.986004418e14
EARTH_RADIUS_M = 6371000.0
EARTH_OMEGA = 7.2921159e-5
# WGS-84 椭球参数：`initial_state_lla` 按椭球定位，速度必须按同一半径算，
# 否则圆轨道会被算成微椭圆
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


def destination(
    lat: float, lon: float, bearing_deg: float, distance_km: float
) -> tuple[float, float]:
    """由起点、方位角、距离算出终点（球面正算）。

    Args:
        lat: 起点纬度（十进制度）。
        lon: 起点经度（十进制度）。
        bearing_deg: 方位角，0 为正北，顺时针。
        distance_km: 距离（公里）。

    Returns:
        (lat, lon) 十进制度；经度已回绕到 [-180, 180]。
    """
    phi1, lam1 = math.radians(lat), math.radians(lon)
    theta = math.radians(bearing_deg)
    delta = distance_km / EARTH_RADIUS_KM
    phi2 = math.asin(
        math.sin(phi1) * math.cos(delta)
        + math.cos(phi1) * math.sin(delta) * math.cos(theta)
    )
    lam2 = lam1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), (math.degrees(lam2) + 540) % 360 - 180


def offset_route(
    route: list[Waypoint], bearing_deg: float, distance_km: float
) -> list[Waypoint]:
    """把整条航路沿指定方位平移，用于编队展开。

    Args:
        route: 原始航路。
        bearing_deg: 平移方位角。
        distance_km: 平移距离；0 时原样返回。

    Returns:
        平移后的航路（逐点大圆正算，保持航路形状）。
    """
    if not route or not distance_km:
        return list(route)
    shifted = []
    for point in route:
        lat, lon = destination(point.lat, point.lon, bearing_deg, distance_km)
        shifted.append(point.model_copy(update={"lat": lat, "lon": lon}))
    return shifted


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
    name = f"{scope}_{_equipment_key(platform)}"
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
        )
        if enabled
    )
    return f"{name}_B{flags}" if flags else name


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


def _missile_globals(equipment: set[str]) -> list[str]:
    """导弹平台与武器定义：只有平台真的挂了火力才输出。

    阻力系数是这套模板能不能打中的第一决定因素。早期这里给的是 cd 1.35–2.0，
    比真实空空弹高一个量级：同场景下（巡逻射手 28 km 拦截）导弹末段被阻力
    拖到只剩 269 m/s，而目标 216 m/s，接近速度 53 m/s，制导再好也追不上。
    把整条 cd 曲线压到 0.25–0.5 后，同一场景 PCA 从 36 m 收到 0.6 m 并真的
    击落目标。数值按原曲线等比缩放 0.25，形状（跨声速抬升）保持不变。
    """
    items = sorted(equipment & {"aam", "sam"})
    if not items:
        return []
    lines = [
        "radar_signature MISSILE_RADAR_SIG",
        "   constant 1 m^2",
        "end_radar_signature",
        "",
        "aero MISSILE_AERO WSF_AERO",
        "   mach_and_cd    0.0 0.34",
        "   mach_and_cd    0.8 0.34",
        "   mach_and_cd    1.0 0.46",
        "   mach_and_cd    1.2 0.50",
        "   mach_and_cd    1.5 0.45",
        "   mach_and_cd    2.0 0.41",
        "   mach_and_cd    3.0 0.30",
        "   mach_and_cd    4.0 0.25",
        "   reference_area 0.13635 ft2",
        "   cl_max 10.0",
        "   aspect_ratio 17.7",
        "   oswalds_factor 0.9",
        "end_aero",
        "",
        "platform_type MISSILE WSF_PLATFORM",
        "   category missile",
        # 与 GUN_SHELL 共用“弹药”标记，交战脚本据此跳过在飞的弹丸
        "   category WEAPON",
        "   radar_signature MISSILE_RADAR_SIG",
        "   mover WSF_GUIDED_MOVER",
        "      total_mass       188.0 lbm",
        "      fuel_mass         61.0 lbm",
        "      specific_impulse 222.0 sec",
        "      thrust          2700.0 lbf",
        "      thrust_duration    5.1 sec",
        "      update_interval    0.10 s",
        "      aero MISSILE_AERO",
        "   end_mover",
        "   processor autopilot WSF_GUIDANCE_COMPUTER",
        "      proportional_navigation_gain 30.0",
        "      velocity_pursuit_gain        30.0",
        "      g_bias                        1.0",
        "      maximum_commanded_g          40.0 g",
        "      update_interval               0.1 s",
        "   end_processor",
        "   processor tracker WSF_PERFECT_TRACKER",
        "      update_interval 0.10 s",
        "   end_processor",
        "   processor fuse WSF_AIR_TARGET_FUSE",
        "      max_time_of_flight_to_detonate 120.0 sec",
        "   end_processor",
        "end_platform_type",
        "",
        # 制导已经能把脱靶量收到 1 m 内，10 m/0.5 会让“命中却不毁伤”占掉一半，
        # 验收读起来像打不中。20 m 是官方中距弹的破片半径量级，pk 取 0.8。
        "weapon_effects MISSILE_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 20.0 m 0.8",
        "end_weapon_effects",
        "",
    ]
    for item in items:
        lines += [
            f"weapon {MISSILE_WEAPON[item]} WSF_EXPLICIT_WEAPON",
            "   launched_platform_type MISSILE",
            "   launch_delta_v 10.0 0.0 0.0 m/s",
            "   weapon_effects MISSILE_EFFECT",
            "end_weapon",
            "",
        ]
    return lines


def _cooperative_globals() -> list[str]:
    return [
        "comm COOP_COMM WSF_COMM_TRANSCEIVER",
        "   network_name coop-msl-net",
        "end_comm",
        "",
        "platform_type COOP_MISSILE WSF_PLATFORM",
        "   category missile",
        "   category WEAPON",
        "   radar_signature MISSILE_RADAR_SIG",
        "   mover WSF_STRAIGHT_LINE_MOVER",
        "      average_speed 1000 kts",
        "      update_interval 0.05 sec",
        "      maximum_lateral_acceleration 15.0 g",
        "      guidance_mode lead_pursuit",
        "      guide_to_truth false",
        "   end_mover",
        "   processor fuse WSF_AIR_TARGET_FUSE",
        "      time_of_flight_to_arm 2.0 sec",
        "      max_time_of_flight_to_detonate 100.0 sec",
        "   end_processor",
        "   comm com-1 COOP_COMM",
        "      internal_link track_mgr",
        "      internal_link tester",
        "      internal_link weapon_manager",
        "   end_comm",
        "   processor track_mgr WSF_TRACK_PROCESSOR",
        "      master_track_processor",
        "   end_processor",
        "   processor weapon_manager WSF_WEAPON_TRACK_PROCESSOR",
        "      coast_time 100 sec",
        "      ignore_uplink_target_change",
        "      uplink_required true",
        "   end_processor",
        "   processor tester WSF_SCRIPT_PROCESSOR",
        "      on_message",
        "         type WSF_TRACK_MESSAGE",
        "            script",
        "               WsfTrackMessage msg = (WsfTrackMessage)MESSAGE;",
        "               WsfTrack trk = msg.Track();",
        '               writeln("COOP_MSL_UPLINK ", TIME_NOW, " target=", trk.TargetName(), " source=", trk.OriginatorName());',
        "            end_script",
        "      end_on_message",
        "   end_processor",
        "end_platform_type",
        "",
        "weapon_effects COOP_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 20.0 m 1.0",
        "end_weapon_effects",
        "",
        "weapon COOP_AAM WSF_EXPLICIT_WEAPON",
        "   launched_platform_type COOP_MISSILE",
        "   launch_delta_v 10.0 0.0 0.0 m/s",
        "   weapon_effects COOP_EFFECT",
        "end_weapon",
        "",
    ]


def _arm_globals() -> list[str]:
    """反辐射导弹：被动导引头 + 武器航迹处理器，只寻的雷达辐射。

    这套模板在 `workspace/experiments/arm_probe/` 实测：46 km 外发射，
    88.6 s 命中并摧毁雷达站；雷达关机时不发射（交战脚本按传感器开关过滤）。

    与 `MISSILE` 的差别：
    - 导引头是 `WSF_PASSIVE_SENSOR`（8–10 GHz，-180 dBw 灵敏度），不是真值跟踪；
    - 导引头航迹经 `WSF_TRACK_PROCESSOR` 形成本地航迹，脚本把它设为当前目标；
    - 引信用 `WSF_GROUND_TARGET_FUSE`（目标是地面雷达站）。

    Returns:
        全局定义行。
    """
    return [
        "radar_signature ARM_SIG",
        "   constant 0.1 m^2",
        "end_radar_signature",
        "",
        "aero ARM_AERO WSF_AERO",
        "   mach_and_cd    0.0 0.34",
        "   mach_and_cd    0.8 0.34",
        "   mach_and_cd    1.0 0.46",
        "   mach_and_cd    1.2 0.50",
        "   mach_and_cd    1.5 0.45",
        "   mach_and_cd    2.0 0.41",
        "   mach_and_cd    3.0 0.30",
        "   reference_area 0.13635 ft2",
        "   cl_max 10.0",
        "   aspect_ratio 17.7",
        "   oswalds_factor 0.9",
        "end_aero",
        "",
        "weapon_effects ARM_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 20.0 m 0.8",
        "end_weapon_effects",
        "",
        "platform_type ARM_MISSILE WSF_PLATFORM",
        "   category WEAPON",
        "   radar_signature ARM_SIG",
        "   mover WSF_GUIDED_MOVER",
        "      total_mass       188.0 lbm",
        "      fuel_mass         61.0 lbm",
        "      specific_impulse 222.0 sec",
        "      thrust          2700.0 lbf",
        "      thrust_duration    5.1 sec",
        "      update_interval    0.10 s",
        "      aero ARM_AERO",
        "   end_mover",
        "   sensor seeker WSF_PASSIVE_SENSOR",
        "      on",
        "      initial_mode SEARCH",
        "      mode_template",
        "         frame_time 0.5 sec",
        "         maximum_range 200 nm",
        "         reports_bearing",
        "         reports_range",
        "         reports_location",
        "         reports_frequency",
        "         ranging_time 1.0 sec",
        "         hits_to_establish_track 2 2",
        "         detection_sensitivity -180 dbw",
        "      end_mode_template",
        "      mode SEARCH",
        "         scan_mode azimuth_and_elevation",
        "         azimuth_field_of_view -180 deg 180 deg",
        "         elevation_field_of_view -90 deg 90 deg",
        "         frequency_band 8000 mhz 10000 mhz",
        "      end_mode",
        "      processor arm_tracks",
        "   end_sensor",
        "   processor arm_tracks WSF_TRACK_PROCESSOR",
        "      purge_interval 60 sec",
        "   end_processor",
        # 导引头航迹成为当前目标；没有新航迹时保持最后位置（惯性记忆的近似）
        "   processor cue WSF_SCRIPT_PROCESSOR",
        "      update_interval 0.5 sec",
        "      on_update",
        '         WsfLocalTrackList tracks = PLATFORM.TrackList("arm_tracks");',
        "         if (tracks.Count() > 0)",
        "         {",
        "            PLATFORM.SetCurrentTarget(tracks.Entry(0));",
        "         }",
        "      end_on_update",
        "   end_processor",
        "   processor autopilot WSF_GUIDANCE_COMPUTER",
        "      proportional_navigation_gain 30.0",
        "      velocity_pursuit_gain        30.0",
        "      g_bias                        1.0",
        "      maximum_commanded_g          40.0 g",
        "      update_interval               0.1 s",
        "   end_processor",
        "   processor fuse WSF_GROUND_TARGET_FUSE",
        "      max_time_of_flight_to_detonate 180.0 sec",
        "   end_processor",
        "end_platform_type",
        "",
        "weapon ARM WSF_EXPLICIT_WEAPON",
        "   launched_platform_type ARM_MISSILE",
        "   launch_delta_v 10.0 0.0 0.0 m/s",
        "   weapon_effects ARM_EFFECT",
        "end_weapon",
        "",
    ]


def _tbm_globals() -> list[str]:
    """弹道导弹：WSF_TBM_MOVER 解算弹道，目标按坐标装订。

    参数取自官方 `demos/tbm_demos/weapons/ssm/tbm1.txt`；`trajectory_type`
    固定 `depressed`：300 km 级飞行约 213 s，落在 300 s 仿真窗口内。
    `lofted` 同距离要 681 s，只有更远射程才值得用（v1 不接）。

    Returns:
        全局定义行。
    """
    return [
        "platform_type TBM_MISSILE WSF_PLATFORM",
        "   category WEAPON",
        "   icon Scud_Missile",
        "   mover WSF_TBM_MOVER",
        "      total_mass             6481 kg",
        "      fuel_mass_fraction     0.751",
        "      specific_impulse       253 sec",
        "      ballistic_coefficient  98000.0 nt/m^2",
        "      thrust_duration        79.2 sec",
        "      trajectory_type        depressed",
        "   end_mover",
        "   processor fuse WSF_GROUND_TARGET_FUSE",
        "   end_processor",
        "end_platform_type",
        "",
        "weapon_effects TBM_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 150.0 m 1.0",
        "end_weapon_effects",
        "",
        "weapon TBM WSF_EXPLICIT_WEAPON",
        "   launched_platform_type TBM_MISSILE",
        "   weapon_effects TBM_EFFECT",
        "end_weapon",
        "",
    ]


def _gun_globals() -> list[str]:
    """直瞄火炮的弹丸与武器定义：只有平台真的挂了 `gun` 才输出。

    弹丸用 `WSF_STRAIGHT_LINE_MOVER` 直飞目标航迹，不再建气动/质量/初速表——
    直瞄的交战距离只有几公里，直线近似的误差远小于战术意义，而少一套气动
    表就少一个每次都要调参的变量（`WSF_UNGUIDED_MOVER` 是后续保真度选项）。

    引信必须用通用 `WSF_WEAPON_FUSE`：`WSF_GROUND_TARGET_FUSE` 打地面目标时
    会在开火瞬间判 MISS（实测 3.005 s 自毁），空中目标引信则依赖目标域。

    Returns:
        全局定义行：弹丸平台类型、战斗部、武器。
    """
    return [
        "platform_type GUN_SHELL WSF_PLATFORM",
        "   icon projectile",
        # 交战脚本按“最近的敌方平台”选目标，弹丸本身也是敌方平台：不打标记
        # 就会拿炮弹打炮弹（实测一半发射是朝对方在飞的弹丸开火）
        "   category WEAPON",
        "   mover WSF_STRAIGHT_LINE_MOVER",
        "      average_speed 1200 m/s",
        "      update_interval 0.01 sec",
        "   end_mover",
        # 近炸引信：靠与目标平台的最近点起爆，才能产生 WEAPON_HIT
        "   processor fuse WSF_WEAPON_FUSE",
        "      update_interval 0.01 sec",
        "      fine_update_interval 0.005 sec",
        "      gross_proximity_range 100 m",
        "      hit_proximity_range 5 m",
        "      use_current_target",
        "   end_processor",
        "end_platform_type",
        "",
        "weapon_effects GUN_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 10.0 m 0.9",
        "end_weapon_effects",
        "",
        "weapon GUN WSF_EXPLICIT_WEAPON",
        "   launched_platform_type GUN_SHELL",
        "   weapon_effects GUN_EFFECT",
        # 弹丸不继承车体速度：车辆在跑动时开炮，继承速度会让弹道歪掉
        "   ignore_launch_platform_velocity true",
        "end_weapon",
        "",
    ]


def _spaa_globals() -> list[str]:
    """自行高炮的武器定义：弹丸与战斗部复用 `GUN_SHELL`。

    探针 `workspace/experiments/s31_probe/probe_spaa.txt` 实测：同一条直线弹道
    对迎面接近的飞机 3 km 命中（飞行 3.47 s）。高炮与坦克炮的差别只在交战
    节奏——发射间隔由 `_shooter_block` 的 `fire_gap_sec` 压到 1 s，这里不重复
    定义一份完全相同的弹丸类型，避免同名类型出现两份全局块。

    Returns:
        全局定义行；调用方需同时输出 `_gun_globals()`。
    """
    return [
        "weapon SPAA WSF_EXPLICIT_WEAPON",
        "   launched_platform_type GUN_SHELL",
        "   weapon_effects GUN_EFFECT",
        "   ignore_launch_platform_velocity true",
        "end_weapon",
        "",
    ]


def _atgm_globals() -> list[str]:
    """反坦克导弹：制导 + 真值跟踪 + 近炸引信，专打机动地面目标。

    探针 `workspace/experiments/s31_probe/probe_atgm.txt` 的两条硬结论写在这里：
    `WSF_GROUND_TARGET_FUSE` 从地面车辆发射时 1 s 就判 MISS，必须换
    `WSF_WEAPON_FUSE`；推力×时长不能超过 `fuel_mass × Isp`，否则武器初始化
    直接失败。600 lbf / 18 s 的慢推在 3 km 实测飞行 15.63 s 命中行进坦克。

    Returns:
        全局定义行。
    """
    return [
        "radar_signature ATGM_SIG",
        "   constant 0.1 m^2",
        "end_radar_signature",
        "",
        "aero ATGM_AERO WSF_AERO",
        "   mach_and_cd    0.0 0.40",
        "   mach_and_cd    0.5 0.40",
        "   mach_and_cd    1.0 0.50",
        "   reference_area 0.13635 ft2",
        "   cl_max 10.0",
        "   aspect_ratio 17.7",
        "   oswalds_factor 0.9",
        "end_aero",
        "",
        "weapon_effects ATGM_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 20.0 m 0.8",
        "end_weapon_effects",
        "",
        "platform_type ATGM_MISSILE WSF_PLATFORM",
        "   category WEAPON",
        "   radar_signature ATGM_SIG",
        "   mover WSF_GUIDED_MOVER",
        "      total_mass       188.0 lbm",
        "      fuel_mass         61.0 lbm",
        "      specific_impulse 222.0 sec",
        "      thrust           600.0 lbf",
        "      thrust_duration   18.0 sec",
        "      update_interval    0.10 s",
        "      aero ATGM_AERO",
        "   end_mover",
        "   processor autopilot WSF_GUIDANCE_COMPUTER",
        "      proportional_navigation_gain 30.0",
        "      velocity_pursuit_gain        30.0",
        "      g_bias                        1.0",
        "      maximum_commanded_g          40.0 g",
        "      update_interval               0.1 s",
        "   end_processor",
        "   processor tracker WSF_PERFECT_TRACKER",
        "      update_interval 0.10 s",
        "   end_processor",
        "   processor fuse WSF_WEAPON_FUSE",
        "      update_interval 0.01 sec",
        "      fine_update_interval 0.005 sec",
        "      gross_proximity_range 100 m",
        "      hit_proximity_range 5 m",
        "      use_current_target",
        "   end_processor",
        "end_platform_type",
        "",
        "weapon ATGM WSF_EXPLICIT_WEAPON",
        "   launched_platform_type ATGM_MISSILE",
        "   launch_delta_v 10.0 0.0 0.0 m/s",
        "   weapon_effects ATGM_EFFECT",
        "end_weapon",
        "",
    ]


def _indirect_globals(keys: set[str]) -> list[str]:
    """间瞄火力（管式炮与火箭炮）的全局构件：射表、战斗部、隐式武器与弹丸。

    只输出真正用到的表：一个想定里既有 155 又有 152、或既有榴弹炮又有火箭炮
    时才都写。两族的射表语法与战斗部不同，这里按 `family` / `table_syntax`
    分支；弹丸平台类型与武器/射表同名是 AFSIM 的硬约束，换名会初始化失败。

    Args:
        keys: 用到的射表 key 集合。

    Returns:
        全局定义行。
    """
    lines: list[str] = []
    for table in ARTILLERY_TABLES + ROCKET_TABLES + MORTAR_TABLES:
        if table.key not in keys:
            continue
        if table.table_syntax == "elevation_angle_table":
            # 火箭炮：单表三列，每行是“射程 射角 飞行时间”
            table_lines = [
                f"   fires_elevation_angle_table {table.key}",
                *[
                    f"      {range_m:g} {angle:g} {tof:g}"
                    for range_m, angle, tof in zip(
                        table.ranges_m, table.abscissa, table.tof_sec
                    )
                ],
                "   end_fires_elevation_angle_table",
            ]
        else:
            abscissa_name = (
                "elevation_angle_values"
                if table.abscissa_kind == "elevation_angle"
                else "maximum_ordinate_values"
            )
            table_lines = [
                f"   fires_table {table.key}",
                f"      {abscissa_name} "
                + " ".join(f"{value:g}" for value in table.abscissa)
                + f" end_{abscissa_name}",
                "      range_values "
                + " ".join(f"{value:g}" for value in table.ranges_m)
                + " end_range_values",
                "      time_of_flight_values "
                + " ".join(f"{value:g}" for value in table.tof_sec)
                + " end_time_of_flight_values",
                "   end_fires_table",
            ]
        if table.family in ("rocket", "mortar"):
            # 火箭弹与迫击炮弹都用官方分级杀伤：单发在 250 m 内只有 0.5 概率
            effects_lines = [
                "   radius_and_pk 250.0 m 0.50",
                "   radius_and_pk 65.0 m 0.90",
                "   radius_and_pk 40.0 m 0.99",
                # 2.9 已弃用 allow_incidental_damage，新块用新写法避免 WARNING
                "   incidental_damage_allowed true",
            ]
        else:
            effects_lines = [
                "   radius_and_pk 250.0 m 0.00",
                "   radius_and_pk 249.9 m 1.0",
                "   allow_incidental_damage",
            ]
        lines += [
            f"launch_computer {table.key}_LC WSF_FIRES_LAUNCH_COMPUTER",
            *table_lines,
            "end_launch_computer",
            "",
            f"weapon_effects {table.key}_EFFECTS WSF_GRADUATED_LETHALITY",
            *effects_lines,
            "end_weapon_effects",
            "",
            f"weapon {table.key} WSF_IMPLICIT_WEAPON",
            # 弹量放在武器类型里：炮兵不建模弹药消耗，平台层不再写 quantity
            "   quantity 1000",
            f"   salvo_interval {table.salvo_interval_sec:g} seconds",
            "   launch_computer",
            f"      {table.key}_LC",
            "   end_launch_computer",
            f"   weapon_effects {table.key}_EFFECTS",
            f"   launched_platform_type {table.key}",
            "end_weapon",
            "",
            f"platform_type {table.key} WSF_PLATFORM",
            "   icon SA-10_Missile",
            # 弹丸也是敌方平台：不打标记，交战脚本会拿炮弹打炮弹
            "   category WEAPON",
            "   mover WSF_FIRES_MOVER",
            "   end_mover",
            "end_platform_type",
            "",
        ]
    return lines


def _artillery_weapon_block(table: FireTable) -> list[str]:
    """炮位上的间瞄武器：弹量在武器类型里，这里只挂一个实例。"""
    return [f"   weapon arty {table.key}", "   end_weapon"]


def _artillery_block(
    table: FireTable, range_km: float, salvo: int = 1
) -> list[str]:
    """间瞄射击脚本：找射程带内最近的敌方平台，按坐标解算并齐射。

    与直瞄脚本的三点差别：
    - 只给**坐标**（`SetLocation`），不给目标航迹。间瞄由火力计算机解算弹道，
      不需要弹上导引；官方 `WARLOCK_FireAtLocation` 就是这个写法。
    - 有**最小射程**：射表的下界之外打不到（152mm 仰角打不到 10 km 内）。
    - 发射失败要等更久：解算不出来时 30 s 后再试，避免每帧刷请求。

    Args:
        table: 选中的射表。
        range_km: 需求给的交战距离；超过表上限时按表上限。
        salvo: 一次齐射几发；管式炮 1 发，火箭炮 4 发（单发杀伤概率只有 0.5）。

    Returns:
        渲染出的 processor 块行。
    """
    max_range_m = min(range_km, table.max_km) * 1000.0
    min_range_m = table.min_km * 1000.0
    return [
        "   processor fire_ctrl WSF_SCRIPT_PROCESSOR",
        "      script_variables",
        f"         double MIN_RANGE = {min_range_m:.1f};",
        f"         double MAX_RANGE = {max_range_m:.1f};",
        f"         double FIRE_GAP = {DEFAULT_ARTILLERY_FIRE_GAP_SEC:g};",
        f"         double next_shot = {DEFAULT_ARTILLERY_FIRE_GAP_SEC:g};",
        "      end_script_variables",
        "      update_interval 2 sec",
        "      on_update",
        "         if (TIME_NOW >= next_shot)",
        "         {",
        "            int best = -1;",
        "            double best_range = MAX_RANGE;",
        "            for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
        "            {",
        "               WsfPlatform tgt = WsfSimulation.PlatformEntry(i);",
        # 弹丸同样带 category WEAPON，不跳过会朝在飞的炮弹开火
        "               if (tgt.IsValid() && tgt.Side() != PLATFORM.Side()"
        ' && !tgt.CategoryMemberOf("WEAPON"))',
        "               {",
        "                  double r = PLATFORM.SlantRangeTo(tgt);",
        "                  if (r >= MIN_RANGE && r <= best_range)",
        "                  {",
        "                     best_range = r;",
        "                     best = i;",
        "                  }",
        "               }",
        "            }",
        "            if (best >= 0)",
        "            {",
        "               WsfPlatform tgt = WsfSimulation.PlatformEntry(best);",
        # 间瞄只需要一个目标点：SetLocationLLA 直接把经纬度写进航迹，
        # 不用先构造 WsfGeoPoint（2.9 的 WsfGeoPoint 没有 SetLatLonAlt）
        "               WsfTrack trk = WsfTrack();",
        "               trk.SetLocationLLA(tgt.Latitude(), tgt.Longitude(), 0.0);",
        "               trk.Initialize();",
        f"               if (PLATFORM.WeaponEntry(0).FireSalvo(trk, {salvo}))",
        "               {",
        "                  next_shot = TIME_NOW + FIRE_GAP;",
        "               }",
        "               else",
        "               {",
        "                  next_shot = TIME_NOW + 30.0;",
        "               }",
        "            }",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]


def _weapon_block(
    item: str,
    quantity: int,
    depth: int,
    increment: int | None = None,
    *,
    cooperative: bool = False,
) -> list[str]:
    """挂载火力武器，并把总弹量分成“挂架 + 多轮装填”。

    需求里的“N 枚”是**总弹量**：一次挂 `depth` 枚，剩下的进备弹库。
    打空后引擎按 `reload_time` 补 `increment` 枚，库里有就继续补——于是
    弹量大于挂架深度时会出现多轮交战。`increment` 比 `depth` 大就是
    “打 2 装 3”：挂架打空后一次补 3 枚，下一轮能连打 3 发。

    Args:
        item: `aam` / `sam` / `gun`。
        quantity: 总弹量，来自需求里的“N 枚”。
        depth: 挂架深度（首轮挂几枚）。
        increment: 每次装填枚数；None 表示与挂架深度相同。

    Returns:
        渲染出的 weapon 块行。
    """
    loaded = min(quantity, depth)
    reserve = quantity - loaded
    lines = [
        f"   weapon {item} {'COOP_AAM' if cooperative else MISSILE_WEAPON[item]}",
        f"      quantity {loaded}",
    ]
    if reserve > 0:
        lines += [
            f"      reload_inventory {reserve}",
            f"      reload_increment {increment or depth}",
            # 阈值 0：打空才装填；装填期间不再接受发射请求，避免空转刷事件
            "      reload_threshold 0",
            f"      reload_time {DEFAULT_RELOAD_SEC:g} sec",
            "      inhibit_while_reloading true",
        ]
    lines.append("   end_weapon")
    return lines


def _shooter_block(
    item: str,
    range_m: float,
    envelope_km: float = MISSILE_LAUNCH_ENVELOPE_KM,
    omni: bool = False,
    emitter_only: bool = False,
    fire_gap_sec: float = DEFAULT_FIRE_GAP_SEC,
) -> list[str]:
    """自动交战脚本：每隔几秒找发射包线内最近的敌方平台开一炮。

    两个圈不是一回事：`MAX_RANGE` 是需求给的**验收口径**（“射程 80 公里”），
    `FIRE_RANGE` 是模板导弹真正能打到的距离（约 40 km）。在 60 km 外开火
    只会得到一串注定脱靶的弹，所以实际发射门限取两者的小值，等目标进入
    包线再打。

    遍历平台而不写死目标名，因为部署态里目标名由模型决定。射程外不发射，
    避免部署距离很远时打一堆注定脱靶的弹。每次只打最近的一架，打空后
    等装填，所以弹量大于 1 时能看到连续多波次交战而不是只开一枪。

    离轴角用 `RelativeBearingTo`（目标方位相对本机航向），不是
    `HeadingDifferenceOf`（两机航向之差）：迎头交战时后者恒为 180°，45° 门限
    会把迎头构型全部挡掉。静止平台（地面/水面阵地）速度约 0，发射架可全向
    转动，门限放宽到 180°。

    Args:
        item: 武器实例名。
        range_m: 需求给的交战门限（米）。
        envelope_km: 模板武器真正能打到的距离；与 `range_m` 取小值作为发射门限。
        omni: 是否忽略离轴门限。坦克炮塔可全向转动，车辆即使 30 kt 行进中
            也应该允许侧向开火，不能套飞机的机头朝向约束。
        emitter_only: 只对开着传感器的平台开火（反辐射导弹用）。传感器全关的
            目标不发射，避免把“打辐射源”退化成“打任何目标”。
        fire_gap_sec: 相邻两次发射的间隔；高炮 1 s、反坦克导弹 5 s，
            其余弹种沿用 3 s。

    Returns:
        渲染出的 processor 块行。
    """
    fire_range_m = min(range_m, envelope_km * 1000.0)
    return [
        "   processor shooter WSF_SCRIPT_PROCESSOR",
        "      script_variables",
        f"         double MAX_RANGE = {range_m:g};",
        f"         double FIRE_RANGE = {fire_range_m:g};",
        # 离轴角太大时导弹要先掉头，末段能量不够；实战也是大致对准才发射
        f"         double OFF_BORESIGHT = {FIRE_OFF_BORESIGHT_DEG:g};",
        f"         bool OMNI = {'true' if omni else 'false'};",
        f"         bool EMITTER_ONLY = {'true' if emitter_only else 'false'};",
        f"         double FIRE_GAP = {fire_gap_sec:g};",
        f"         double RELOAD_WAIT = {DEFAULT_RELOAD_SEC:g};",
        f"         double next_shot = {fire_gap_sec:g};",
        "      end_script_variables",
        "      update_interval 1 sec",
        "      on_update",
        "         if (TIME_NOW >= next_shot)",
        "         {",
        f'            WsfWeapon wpn = PLATFORM.Weapon("{item}");',
        "            if (wpn.IsValid())",
        "            {",
        "               int best = -1;",
        "               double best_range = FIRE_RANGE;",
        "               for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
        "               {",
        "                  WsfPlatform tgt = WsfSimulation.PlatformEntry(i);",
        # 弹丸也是敌方平台且往往更近：不排除就会看到“拿炮弹打炮弹”，
        # 命中数虚低（实测 4v2 场景 12 发里 9 发朝对方弹丸开火）
        "                  if (tgt.IsValid() && tgt.Side() != PLATFORM.Side()"
        ' && !tgt.CategoryMemberOf("WEAPON"))',
        "                  {",
        "                     bool usable = true;",
        "                     if (EMITTER_ONLY)",
        "                     {",
        "                        bool emits = false;",
        "                        for (int s = 0; s < tgt.SensorCount(); s = s + 1)",
        "                        {",
        "                           if (tgt.SensorEntry(s).IsTurnedOn()) emits = true;",
        "                        }",
        "                        usable = emits;",
        "                     }",
        "                     double r = PLATFORM.SlantRangeTo(tgt);",
        # 离轴角 = 目标方位相对本机航向的夹角。不能用 HeadingDifferenceOf：
        # 它是“两机航向之差”（官方示例把它打在 Header/Target 之间），迎头交战
        # 恒为 180°，45° 门限会把所有迎头构型全部挡掉——实测同一场景把门限
        # 放宽到 90° 才出现发射，正是这个语义错位的表现。
        "                     double off = PLATFORM.RelativeBearingTo(tgt);",
        "                     if (off > 180.0) off = off - 360.0;",
        "                     if (off < -180.0) off = off + 360.0;",
        # 地面/水面阵地是静止的，发射架可全向转动；炮塔平台（omni）行进中
        # 也能侧向开火，两者都不受机头朝向约束
        "                     double limit = OFF_BORESIGHT;",
        "                     if (OMNI || PLATFORM.Speed() < 1.0) limit = 180.0;",
        "                     if (usable && r <= best_range && off <= limit && off >= -limit)",
        "                     {",
        "                        best_range = r;",
        "                        best = i;",
        "                     }",
        "                  }",
        "               }",
        "               if (best >= 0)",
        "               {",
        "                  WsfPlatform tgt = WsfSimulation.PlatformEntry(best);",
        "                  WsfTrack trk = tgt.MakeTrack();",
        "                  wpn.CueToTarget(trk);",
        "                  if (wpn.Fire(trk))",
        "                  {",
        "                     next_shot = TIME_NOW + FIRE_GAP;",
        "                  }",
        "                  else",
        "                  {",
        "                     next_shot = TIME_NOW + RELOAD_WAIT;",
        "                  }",
        "               }",
        "            }",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]

def _radar_block(
    frequency_mhz: float,
    range_km: float | None,
    *,
    reports_side: bool = False,
    initially_on: bool = True,
) -> list[str]:
    """搜索雷达：与 blocks 里验证过的参数一致，频率与探测距离按想定替换。

    Args:
        frequency_mhz: 工作频率。
        range_km: 需求给出的探测距离（公里）；None 时用模板默认 80 nm。
        reports_side: 是否让航迹携带敌我阵营，受控行为编译器按需开启。
        initially_on: 传感器初始状态；EMCON 初始静默时写 off。

    Returns:
        渲染出的 sensor 块行。
    """
    # AFSIM 的距离单位习惯用 nm，需求侧统一按公里描述，这里换算一次。
    # maximum_range 给 1.3 倍余量，否则目标正好在探测边缘时检测尝试会中断。
    detect = (
        f"{range_km / 1.852:.1f} nm" if range_km else f"{DEFAULT_RADAR_RANGE_NM:g} nm"
    )
    maximum = (
        f"{range_km * 1.3 / 1.852:.1f} nm" if range_km else f"{DEFAULT_RADAR_MAX_NM:g} nm"
    )
    return [
        "   sensor radar WSF_RADAR_SENSOR",
        "      frame_time 4 sec",
        f"      one_m2_detect_range {detect}",
        f"      maximum_range {maximum}",
        "      ignore_same_side",
        "      reports_location",
        "      reports_velocity",
        "      reports_bearing",
        *(["      reports_side"] if reports_side else []),
        "      internal_link track_proc",
        "      on" if initially_on else "      off",
        "      transmitter",
        "         antenna_pattern SEARCH_ANTENNA",
        "         power 200 kw",
        f"         frequency {frequency_mhz:g} mhz",
        "         pulse_width 1.0 usec",
        "         pulse_repetition_interval 350 usec",
        "      end_transmitter",
        "      receiver",
        "         antenna_pattern SEARCH_ANTENNA",
        "         bandwidth 1.0 mhz",
        "      end_receiver",
        "   end_sensor",
    ]


def _eoir_block() -> list[str]:
    """光电/红外侦察传感器。

    angular_resolution 是 EOIR 的必填项，缺了引擎在初始化阶段就报
    `Either 'angular_resolution' or 'pixel_count' must be specified`。
    """
    return [
        "   sensor eoir WSF_EOIR_SENSOR",
        "      frame_time 2 sec",
        "      maximum_range 40 nm",
        "      ignore_same_side",
        "      reports_location",
        "      angular_resolution 0.1 degrees",
        "      internal_link track_proc",
        "      on",
        "   end_sensor",
    ]


def _esm_block(frequency_mhz: float, reports_side: bool = False) -> list[str]:
    """被动电子侦察：只收不发，必须声明频段，否则初始化阶段直接失败。"""
    return [
        "   sensor esm WSF_ESM_SENSOR",
        "      frame_time 2 sec",
        "      maximum_range 200 nm",
        "      ignore_same_side",
        "      reports_bearing",
        "      reports_frequency",
        *(["      reports_side"] if reports_side else []),
        f"      frequency_band {max(frequency_mhz - 1000.0, 1.0):g} mhz "
        f"{frequency_mhz + 1000.0:g} mhz",
        "      internal_link track_proc",
        "      on",
        "   end_sensor",
    ]


def _jammer_block(frequency_mhz: float, auto_start: bool = True) -> list[str]:
    """RF 噪声干扰机；行为接管时只渲染武器本体。"""
    low = max(frequency_mhz - 500.0, 1.0)
    high = frequency_mhz + 500.0
    lines = [
        "   weapon jammer WSF_RF_JAMMER",
        "      transmitter",
        "         power 2000 w",
        f"         frequency_band {low:g} mhz {high:g} mhz",
        "         antenna_pattern JAMMER_ANTENNA",
        "         electronic_attack",
        "            technique noise_jamming",
        "               effect power_effect WSF_JAMMER_POWER_EFFECT",
        "               end_effect",
        "            end_technique",
        "         end_electronic_attack",
        "      end_transmitter",
        "   end_weapon",
    ]
    if not auto_start:
        return lines
    return lines + [
        "   processor ecm WSF_SCRIPT_PROCESSOR",
        "      script_variables",
        "         bool started = false;",
        "      end_script_variables",
        "      update_interval 2 sec",
        "      on_update",
        "         if (started == false)",
        "         {",
        '            WsfWeapon jam = PLATFORM.Weapon("jammer");',
        "            if (jam.IsValid())",
        "            {",
        f"               jam.StartJamming({frequency_mhz * 1e6:.1f}, 10000000.0, "
        '"noise_jamming");',
        "               started = true;",
        "            }",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]


def _track_processor(platform: PlatformSpec) -> list[str]:
    """航迹处理器：有雷达才有来源，有通信才会对外上报。"""
    lines = [
        "   processor track_proc WSF_TRACK_PROCESSOR",
        "      report_interval 4 sec",
        "      update_interval 4 sec",
        "      circular_report_rejection on",
        "      purge_interval 60 sec",
    ]
    if "comm" in platform.equipment or platform.commander:
        lines.append(f"      report_to_group {platform.side.upper()}_NET via datalink")
    lines += [
        "      script bool is_track_reportable(WsfTrack aTrack)",
        "         return true;",
        "      end_script",
        "   end_processor",
    ]
    return lines


def _comm_block(platform: PlatformSpec) -> list[str]:
    """数据链终端：加入本阵营网络，与航迹处理器互连。"""
    return [
        "   comm datalink BASIC_COMM",
        f"      group_join {platform.side.upper()}_NET",
        "      internal_link track_proc",
        "   end_comm",
    ]


def _model_signature_name(model: PlatformModel) -> str:
    """机型雷达特征块名：一型一个，避免把不同机型的 RCS 混成一个。"""
    return f"{model.key.upper()}_SIG"


def _model_signatures(laydown: Laydown) -> list[str]:
    """为“用到了且填了雷达特征”的机型输出签名块。

    签名块必须先于 `platform_type` 定义，否则引擎报 Undefined radar_signature；
    没填 RCS 的机型不输出任何块，平台沿用引擎默认签名，行为与加机型前一致。
    同一机型被多架平台引用时只输出一次。

    Args:
        laydown: 部署态描述。

    Returns:
        渲染出的 radar_signature 块行。
    """
    lines: list[str] = []
    seen: set[str] = set()
    for platform in laydown.platforms:
        model = model_by_key(platform.model)
        if not model or model.radar_rcs_m2 is None or model.key in seen:
            continue
        seen.add(model.key)
        lines += [
            f"radar_signature {_model_signature_name(model)}",
            f"   constant {model.radar_rcs_m2:g} m^2",
            "end_radar_signature",
            "",
        ]
    return lines


def _space_sensor_block(alt_km: float) -> list[str]:
    """卫星对地几何传感器。

    用 `WSF_GEOMETRIC_SENSOR` 而不是雷达：它只做几何可见性判定（视场 + 距离 +
    遮挡），正好对应“卫星能不能看到这块地面”。`on` 必须显式写——关着的话
    一条探测事件都不会产生（实测）。

    最大距离随轨道高度放大：固定 2000 km 时 35786 km 的同步卫星永远看不见
    地面，星下点就在正下方也不会产生一次探测。

    Args:
        alt_km: 轨道高度（公里），用于推算到地面的斜距上限。

    Returns:
        渲染出的 sensor 块行。
    """
    # 星下点斜距就是高度本身，再加 2500 km 覆盖视场边缘的地面点
    reach_km = max(alt_km + 2500.0, 2000.0)
    return [
        "   sensor geo WSF_GEOMETRIC_SENSOR",
        "      tilt -90 deg",
        "      frame_time 10 s",
        f"      maximum_range {reach_km:g} km",
        "      field_of_view circular",
        "         half_angle 60 deg",
        "      end_field_of_view",
        "      ignore_same_side",
        "      reports_location",
        "      on",
        "   end_sensor",
    ]


def _space_telemetry_block() -> list[str]:
    """卫星遥测：每 60 s 打印一行星下点与高度。

    验收要判“星下点 / 轨道高度 / 倾角”，而 evt 里只有探测事件的接收机位置
    ——卫星飞越无目标海域时一个样本都取不到。这行遥测是唯一稳定的取样通道，
    解析在 `afsim/evt.py:parse_orbit_states`。

    `WsfGeoPoint.Latitude()/Longitude()` 返回的就是度，再乘 `RAD_PER_DEG`
    会把它变成弧度（实测 110E 打成 1.92），这里直接原样输出。

    Returns:
        渲染出的 processor 块行。
    """
    return [
        "   processor orbit_telemetry WSF_SCRIPT_PROCESSOR",
        "      update_interval 60 s",
        "      on_update",
        "         WsfGeoPoint point = PLATFORM.Location();",
        '         writeln("ORBIT_STATE ", PLATFORM.Name(), " ", TIME_NOW,',
        '            " ", point.Latitude(), " ", point.Longitude(),',
        '            " ", point.Altitude()/1000.0);',
        "      end_on_update",
        "   end_processor",
    ]


def _space_burn_block(burn_sec: float, dv_mps: float) -> list[str]:
    """单次切向变轨：到点后沿速度方向加一次 Δv。

    用 `WSF_SCRIPT_PROCESSOR` 的 1 s 轮询而不是 `mission_sequence`：后者要
    先配 `<type> <name>` 的机动模型，需求只给“某秒某增量”时那层配置全是
    常量噪声。切向机动不改轨道面，变轨后近地点不动、远地点抬高。

    探针 `workspace/experiments/s33_probe/` 实测：500 km 圆轨道 +200 m/s
    后 3000 s 高度从 501 km 升到 1289 km，与远地点 7643 km 的解析解一致。

    Args:
        burn_sec: 点火时刻（秒）。
        dv_mps: 速度增量（米/秒）。

    Returns:
        渲染出的 processor 块行。
    """
    return [
        "   processor orbit_burn WSF_SCRIPT_PROCESSOR",
        "      update_interval 1 s",
        "      script_variables",
        "         bool mBurned = false;",
        "      end_script_variables",
        "      on_update",
        f"         if (!mBurned && TIME_NOW >= {burn_sec:g})",
        "         {",
        "            mBurned = true;",
        "            WsfSpaceMover mover = (WsfSpaceMover)PLATFORM.Mover();",
        "            WsfTangentManeuver burn =",
        "               WsfTangentManeuver.Construct(",
        "                  WsfOrbitalEventCondition.NONE(), "
        f"{dv_mps:g});",
        "            mover.ExecuteManeuver(burn);",
        '            writeln("ORBIT_BURN ", PLATFORM.Name(), " ", TIME_NOW,',
        f'               " dv={dv_mps:g}");',
        "         }",
        "      end_on_update",
        "   end_processor",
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


def _space_type_block(platform: PlatformSpec) -> list[str]:
    """卫星平台类型：space 域 + 轨道 mover + 对地传感器 + 遥测。

    两种轨道来源：

    - 需求给星下点：`WSF_SPACE_MOVER` + 实例上的 `initial_state_lla`，历元固定；
    - 需求给两行根数：`WSF_NORAD_SPACE_MOVER` + `orbit` 块，星下点由根数决定。

    变轨脚本挂在类型里，因为同名类型的轨道参数已经完全一致（`type_name()`
    把高度/倾角/偏心率都编进了名字）。

    Args:
        platform: 平台声明（取轨道参数与变轨参数）。

    Returns:
        平台类型体内除 `platform_type` 首行以外的所有行。
    """
    lines = ["   spatial_domain space"]
    if platform.orbit_tle:
        lines += ["   mover WSF_NORAD_SPACE_MOVER", "      orbit"]
        lines += [f"      {line.strip()}" for line in platform.orbit_tle[:2]]
        lines += ["      end_orbit", "   end_mover", ""]
    else:
        lines += [
            "   mover WSF_SPACE_MOVER",
            f"      epoch_date_time {SPACE_EPOCH}",
            "   end_mover",
            "",
        ]
    lines += _space_sensor_block(platform.orbit_alt_km)
    lines += _space_telemetry_block()
    if platform.orbit_burn_sec is not None and platform.orbit_burn_dv_mps:
        lines += _space_burn_block(
            platform.orbit_burn_sec, platform.orbit_burn_dv_mps
        )
    return lines


def _space_instance_block(
    platform: PlatformSpec,
    name: str,
    point: Waypoint,
    creation_sec: float,
) -> list[str]:
    """卫星实例：星下点 + 轨道初速，用 `initial_state_lla` 一次写完。

    轨道根数写法的星下点由历元与升交点经度共同决定（升交点经度 = 格林尼治
    恒星时），锁不住“在 34N/119E 上空”这种需求；`initial_state_lla` 可以。
    TLE 卫星是例外：它本来就由根数决定星下点，实例只声明阵营。

    Args:
        platform: 平台声明（取轨道高度/倾角/偏心率）。
        name: 实例名。
        point: 星下点（取 lat/lon，高度由 `orbit_alt_km` 决定）。
        creation_sec: 入场时刻；卫星一般从 0 开始。

    Returns:
        渲染出的 platform 块行。
    """
    lines = [f"platform {name} {type_name(platform)}", f"   side {platform.side}"]
    if creation_sec > 0:
        lines.append(f"   creation_time {creation_sec:g} sec")
    if not platform.orbit_tle:
        vel_n, vel_e, vel_d = orbit_velocity(
            point.lat,
            platform.orbit_alt_km,
            platform.orbit_incl_deg,
            platform.orbit_ecc,
            platform.orbit_apo_alt_km,
        )
        lines += [
            "   mover",
            f"      initial_state_lla {_lat_text(point.lat)} {_lon_text(point.lon)} "
            f"{platform.orbit_alt_km:g} km "
            f"{vel_n:.1f} m/s {vel_e:.1f} m/s {vel_d:.1f} m/s",
            "   end_mover",
        ]
    lines.append("end_platform")
    return lines


def _lat_text(lat: float) -> str:
    """纬度写成 AFSIM 认的 `34n` / `34s`。"""
    return f"{abs(lat):g}{'n' if lat >= 0 else 's'}"


def _lon_text(lon: float) -> str:
    """经度写成 AFSIM 认的 `119e` / `119w`。"""
    return f"{abs(lon):g}{'e' if lon >= 0 else 'w'}"


def _platform_type_block(
    platform: PlatformSpec,
    frequency_mhz: float,
    range_km: float | None,
    controls=None,
    type_label: str | None = None,
) -> list[str]:
    """渲染一个 platform_type：mover + 装备组件。"""
    model = model_by_key(platform.model)
    lines = [f"platform_type {type_label or type_name(platform)} WSF_PLATFORM"]
    # 机型自带雷达特征时才挂签名；需求给了全局探测距离时仍以需求为准
    if model and model.radar_rcs_m2 is not None:
        lines.append(f"   radar_signature {_model_signature_name(model)}")
    if platform.domain == "space":
        # 卫星既没有航路也不挂雷达/干扰，传感器固定在类型里
        lines += _space_type_block(platform)
        lines.append("end_platform_type")
        return lines
    if platform.domain == "air":
        lines.append("   spatial_domain air")
    lines.append(f"   mover {mover_of(platform)}")
    lines.append("   end_mover")
    lines.append("")

    if "radar" in platform.equipment:
        # 探测距离优先级：需求全局 > 机型指标 > 模板默认 80 nm
        lines += _radar_block(
            frequency_mhz,
            range_km or (model.radar_range_km if model else None),
            reports_side=platform.name in getattr(controls, "reports_side", frozenset()),
            initially_on=platform.name not in getattr(controls, "radar_off", frozenset()),
        )
    if "eoir" in platform.equipment:
        lines += _eoir_block()
    if "esm" in platform.equipment:
        lines += _esm_block(
            frequency_mhz,
            reports_side=platform.name in getattr(controls, "reports_side", frozenset()),
        )
    if "jammer" in platform.equipment:
        lines += _jammer_block(
            frequency_mhz,
            auto_start=platform.name
            not in getattr(controls, "skip_static_jammer", frozenset()),
        )
    # arm 优先：同一平台挂了反辐射弹时，shooter 必须先按 arm 组脚本
    fire_items = sorted(
        (item for item in FIRE_ITEMS if item in platform.equipment),
        key=lambda item: item not in ("arm", "tbm"),
    )
    if "mortar" in platform.equipment:
        # 迫击炮走隐式武器 + 按坐标射击，与榴弹炮同链路但射表族不同
        table = mortar_table(platform.weapon_range_km)
        lines += _artillery_weapon_block(table)
        lines += _artillery_block(table, platform.weapon_range_km or table.max_km)
    if "rocket" in platform.equipment:
        # 火箭炮与管式炮共用隐式武器链路，但表是 elevation 三列、且要齐射
        table = rocket_table(platform.weapon_range_km)
        lines += _artillery_weapon_block(table)
        lines += _artillery_block(
            table, platform.weapon_range_km or table.max_km, ROCKET_SALVO
        )
    if "artillery" in platform.equipment:
        # 间瞄与直瞄/导弹是两套武器模型：射表 + 隐式武器 + 按坐标齐射
        table = artillery_table(platform.weapon_range_km)
        lines += _artillery_weapon_block(table)
        lines += _artillery_block(table, platform.weapon_range_km or table.max_km)
    # 直瞄火炮的交战距离由炮口决定，不能沿用导弹的 12 km 默认值
    default_range_km = (
        DEFAULT_TBM_RANGE_KM
        if "tbm" in fire_items
        else DEFAULT_WEAPON_RANGE_KM
        if set(fire_items) & {"aam", "sam"}
        else DEFAULT_ARM_RANGE_KM
        if "arm" in fire_items
        else DEFAULT_SPAA_RANGE_KM
        if "spaa" in fire_items
        else DEFAULT_ATGM_RANGE_KM
        if "atgm" in fire_items
        else DEFAULT_GUN_RANGE_KM
    )
    weapon_range_m = (platform.weapon_range_km or default_range_km) * 1000.0
    for item in fire_items:
        lines += _weapon_block(
            item,
            platform.weapon_quantity,
            platform.magazine_depth,
            platform.reload_increment,
            cooperative=platform.name in getattr(controls, "coop_shooters", frozenset()),
        )
    # 一门自动交战脚本即可覆盖该平台所有火力，避免多弹种重复开火
    if fire_items and platform.name not in getattr(controls, "skip_shooter", frozenset()):
        primary = fire_items[0]
        direct = primary in ("gun", "spaa")
        anti_radiation = primary == "arm"
        ballistic = primary == "tbm"
        envelope_km = (
            DEFAULT_SPAA_RANGE_KM
            if primary == "spaa"
            else DEFAULT_ATGM_RANGE_KM
            if primary == "atgm"
            else DEFAULT_GUN_RANGE_KM
            if primary == "gun"
            else DEFAULT_ARM_RANGE_KM
            if anti_radiation
            else DEFAULT_TBM_RANGE_KM
            if ballistic
            else MISSILE_LAUNCH_ENVELOPE_KM
        )
        fire_gap_sec = (
            1.0
            if primary == "spaa"
            else 5.0
            if primary == "atgm"
            else DEFAULT_FIRE_GAP_SEC
        )
        lines += _shooter_block(
            primary,
            weapon_range_m,
            envelope_km,
            omni=direct or primary == "atgm",
            emitter_only=anti_radiation,
            fire_gap_sec=fire_gap_sec,
        )
    # 所有会产生航迹的传感器都要挂处理器：esm/eoir 的 internal_link 直接指向
    # track_proc，只按 radar/comm 判断会让“只挂电子侦察的对抗站”报
    # `Platform part unable to link`，检测结果进不了航迹。
    # commander 也要算：指挥节点即使没挂 comm 也会输出 datalink 块
    # （见下面的 `_comm_block` 条件），没有 track_proc 同样断链。
    if platform.commander or {"radar", "comm", "esm", "eoir"} & set(
        platform.equipment
    ):
        lines += _track_processor(platform)
    if "comm" in platform.equipment or platform.commander:
        lines += _comm_block(platform)

    lines.append("end_platform_type")
    return lines


def command_chain_target(platform: PlatformSpec, index: int) -> str:
    """第 index 个实例的上级平台名；空串表示它是链根（报自己）。

    编成最多三级（旅/团—营—连，每连固定数量），上级完全由下标算出：

    - 每个旅/团、营、连的第一个实例是各自层级的根；
    - 旅的第一个实例是链根，`command_chain ARMY SELF`；
    - 营长车报本旅旅长车（没有旅级时它就是链根）；
    - 连长车报本营营长车；
    - 其余车辆报本连连长车。

    “营长车同时是 1 连连长车”是刻意的近似：装甲营的营长本来就随 1 连行动，
    为它单独造一台车会凭空多出一个平台，直接违反需求里的数量。

    Args:
        platform: 平台声明（取编成参数）。
        index: 实例下标（0 起）。

    Returns:
        上级平台名；链根返回空串。
    """
    per = platform.org_per_unit
    if per <= 0:
        return ""
    total = total_instances(platform)
    if total <= 1:
        return ""
    if platform.org_companies <= 0:
        # 只有连级编制（没有营）：每个连自治，连长车报自己，其余报本连连长车
        if index % per == 0:
            return ""
        return f"{platform.name}_{index - index % per + 1}"
    companies = platform.org_companies
    group = max(1, per * companies)
    root = (index // group) * group
    if platform.org_battalions <= 0:
        if index == root:
            return ""
        if index % per == 0:
            # 连长车：上级是本营营长车
            return "" if root == index else f"{platform.name}_{root + 1}"
        # 其余车辆：上级是本连连长车
        return f"{platform.name}_{index - index % per + 1}"
    # 旅/团级：每 org_battalions 个营归一个旅长车
    brigade_group = group * platform.org_battalions
    brigade_root = (index // brigade_group) * brigade_group
    if index == brigade_root:
        return ""
    if index % group == 0:
        # 营长车：报本旅旅长车
        return f"{platform.name}_{brigade_root + 1}"
    if index % per == 0:
        # 连长车：上级是本营营长车
        return f"{platform.name}_{root + 1}"
    # 其余车辆：上级是本连连长车
    return f"{platform.name}_{index - index % per + 1}"


def _platform_instance(
    platform: PlatformSpec,
    name: str,
    route: list[Waypoint],
    creation_sec: float = 0.0,
    index: int = 0,
    type_label: str | None = None,
) -> list[str]:
    """渲染一个平台实例：阵营 + 入场时刻 + 航路或定点。

    航路由调用方先算好（相对部署换算、编队平移），这里只负责输出。

    Args:
        platform: 平台声明。
        name: 实例名。
        route: 该实例的航路。
        creation_sec: 入场时刻（秒），0 表示仿真开始即存在。
        index: 实例下标（0 起），编成指挥链按它算上级。

    Returns:
        渲染出的 platform 块行。
    """
    if platform.domain == "space":
        # 卫星用轨道初态代替航路，位置/朝向都从 mover 出
        point = route[0] if route else Waypoint(lat=30.0, lon=120.0)
        return _space_instance_block(platform, name, point, creation_sec)
    route = _route_with_profile(platform, route)
    lines = [f"platform {name} {type_label or type_name(platform)}", f"   side {platform.side}"]
    # 编成：链根报自己（`SELF`），其余报上级；没有编成时整行不输出
    if platform.org_per_unit > 0 and total_instances(platform) > 1:
        target = command_chain_target(platform, index)
        lines.append(f"   command_chain ARMY {target or 'SELF'}")
    elif platform.member_roles and index < len(platform.member_roles):
        role = platform.member_roles[index]
        if role == "leader":
            target = "SELF"
        elif "leader" in platform.member_roles:
            leader_index = platform.member_roles.index("leader")
            target = instance_names(platform)[leader_index]
        else:
            target = f"{platform.name}_1"
        lines.append(f"   commander {target}")
        lines.append(f"   command_chain ARMY {target}")
    # 静止平台没有航路，朝向只能靠 heading 命令表达；有航路时首段方向
    # 已经决定了朝向，这里再写一次也不会冲突（引擎按最后一条命令生效）。
    if platform.heading_deg is not None:
        lines.append(f"   heading {platform.heading_deg:g} deg")
    if creation_sec > 0:
        lines.append(f"   creation_time {creation_sec:g} sec")
    if len(route) >= 2:
        lines += _route_block(route, "   ")
    elif route:
        point = route[0]
        lines.append(
            f"   position {to_dms(point.lat, True)} {to_dms(point.lon, False)} "
            f"altitude {point.alt_m:g} m msl"
        )
    lines.append("end_platform")
    return lines


def _header(laydown: Laydown) -> list[str]:
    """文件头：只写想定摘要，不写会干扰解析的字符。"""
    return [
        f"# 想定：{laydown.scenario}",
        f"# 生成方式：部署态模板渲染（确定性），时长 {laydown.duration_sec:g} 秒",
        "",
    ]


def _globals(laydown: Laydown) -> list[str]:
    """全局共享定义：信号特征、天线、数据链、通信组。"""
    # 平台没有通用签名：未引用 radar_signature 时引擎按默认（实测等效 1000 m^2）
    # 处理，`TARGET_SIG` 这块定义了也没人引用，属于会误导人的死输出，已删除。
    lines: list[str] = []
    # 有卫星时把历元也写进场景层：AFSIM 文档要求 start_date/start_time 与
    # mover 的 epoch_date_time 一致，否则星历推算会缺参照
    if any(platform.domain == "space" for platform in laydown.platforms):
        lines += [
            f"start_date {SPACE_START_DATE}",
            f"start_time {SPACE_START_TIME}",
            "",
        ]
    lines += _model_signatures(laydown)
    lines += [
        "antenna_pattern SEARCH_ANTENNA",
        "   constant 0 db",
        "end_antenna_pattern",
        "",
        "antenna_pattern JAMMER_ANTENNA",
        "   circular_pattern",
        "      peak_gain 10 dB",
        "      beamwidth 10 deg",
        "   end_circular_pattern",
        "end_antenna_pattern",
        "",
        "comm BASIC_COMM WSF_COMM_TRANSCEIVER",
        "end_comm",
        "",
    ]
    # 火力构件只在真的挂载时输出，避免空工程里塞一堆没用的导弹定义
    equipment = {item for platform in laydown.platforms for item in platform.equipment}
    lines += _missile_globals(equipment)
    if any(
        rule.macro_key == "cooperative_engagement"
        for rule in getattr(laydown, "behaviors", [])
    ):
        lines += _cooperative_globals()
    # 反辐射导弹有独立导引头与引信，不能复用 MISSILE 模板
    if "arm" in equipment:
        lines += _arm_globals()
    if "tbm" in equipment:
        lines += _tbm_globals()
    # 直瞄弹药与导弹是两套独立构件，互不依赖；高炮复用坦克炮弹丸，
    # 所以只多输出一条 SPAA 武器定义
    if "gun" in equipment or "spaa" in equipment:
        lines += _gun_globals()
    if "spaa" in equipment:
        lines += _spaa_globals()
    if "atgm" in equipment:
        lines += _atgm_globals()
    # 间瞄只输出真正用到的射表（榴弹炮/火箭炮/迫击炮可能同时出现）
    indirect_keys = {
        artillery_table(platform.weapon_range_km).key
        for platform in laydown.platforms
        if "artillery" in platform.equipment
    } | {
        rocket_table(platform.weapon_range_km).key
        for platform in laydown.platforms
        if "rocket" in platform.equipment
    } | {
        mortar_table(platform.weapon_range_km).key
        for platform in laydown.platforms
        if "mortar" in platform.equipment
    }
    if indirect_keys:
        lines += _indirect_globals(indirect_keys)

    # 任一方有通信需求才建网络，否则 group 会成为空壳
    if any(platform.commander or "comm" in platform.equipment for platform in laydown.platforms):
        # 组模板与组实例必须不同名，CreateGroup 的第二个参数是模板
        lines.append("group NET_TPL WSF_GROUP end_group")
        lines.append("")
        lines.append("script void CreateGroups()")
        for side in laydown.sides:
            if any(
                p.commander or "comm" in p.equipment for p in laydown.of_side(side)
            ):
                lines.append(
                    f'   WsfSimulation.CreateGroup("{side.upper()}_NET", "NET_TPL");'
                )
        lines.append("end_script")
        lines.append("")
        lines.append("observer")
        lines.append("   enable SIMULATION_INITIALIZING CreateGroups")
        lines.append("end_observer")
        lines.append("")
    return lines


def render(laydown: Laydown) -> dict[str, str]:
    """把部署态渲染成工程文件。

    Args:
        laydown: 部署态描述。

    Returns:
        文件名到内容的映射，当前只产出 main.txt。
    """
    lines = _header(laydown) + _globals(laydown)

    # 相对部署先换算成绝对航路，后面的类型与实例都基于它
    routes = resolve_routes(laydown)

    controls = None
    if getattr(laydown, "behaviors", None):
        from afsim_lg.laydown.behavior_compiler import behavior_controls

        controls = behavior_controls(laydown)
    # 同型且行为控制一致的平台共用 platform_type；控制不同必须拆分类型。
    seen: dict[str, PlatformSpec] = {}
    for platform in laydown.platforms:
        seen.setdefault(render_type_name(platform, controls), platform)
    for platform in seen.values():
        lines += _platform_type_block(
            platform,
            laydown.radar_frequency_mhz,
            laydown.radar_range_km,
            controls,
            type_label=render_type_name(platform, controls),
        )
        lines.append("")

    for platform in laydown.platforms:
        route = routes[platform.name]
        for index, name in enumerate(instance_names(platform)):
            # 同型多平台按间隔展开，否则几架飞机会严格叠在一个点上；
            # 波次只影响入场时刻，同波次内部仍然按间隔展开
            placed = offset_route(
                route,
                platform.spacing_bearing_deg,
                (index % instances_per_wave(platform)) * platform.spacing_km,
            )
            lines += _platform_instance(
                platform,
                name,
                placed,
                instance_creation_sec(platform, index),
                index=index,
                type_label=render_type_name(platform, controls),
            )
            lines.append("")

    event_names = list(EVENT_ENABLES)
    if getattr(laydown, "behaviors", None):
        event_names += ["SENSOR_TURNED_OFF", "SENSOR_TURNED_ON"]
    if any(
        rule.macro_key == "cooperative_engagement"
        for rule in getattr(laydown, "behaviors", [])
    ):
        event_names += [
            "SENSOR_TRACK_UPDATED",
            "LOCAL_TRACK_INITIATED",
            "LOCAL_TRACK_UPDATED",
            "LOCAL_TRACK_DROPPED",
        ]
    lines.append("event_output")
    lines.append("   file output/events.evt")
    lines += [f"   enable {name}" for name in event_names]
    lines.append("end_event_output")
    lines.append("")
    lines.append(f"end_time {laydown.duration_sec:g} sec")
    lines.append("")

    return {"main.txt": "\n".join(lines)}
