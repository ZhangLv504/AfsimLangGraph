"""部署态想定：自然语言 → 结构化部署 → 渲染 → 运行 → 验收。

与 `graph` 那条链路的分工：`graph` 让模型直接写 AFSIM 代码，适合交战类
小场景；这里让模型只输出部署结构，代码由模板渲染，适合"多平台多装备的
初始态势"——结构固定，出错面小，并且验收能逐项对应到部署声明。
"""

import json
import math
import re
from datetime import datetime
from typing import NamedTuple

from afsim_lg.afsim.evt import find_evt, parse_evt, parse_orbit_states
from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.config import get_settings
from afsim_lg.contract import Expectation, PlatformSpec as ContractPlatform, ScenarioContract
from afsim_lg.acceptance.checks import evaluate
from afsim_lg.laydown.behavior import EDIT_PLATFORM_RE
from afsim_lg.laydown.behavior import describe as describe_behavior
from afsim_lg.laydown.behavior import generate_behavior
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.capability import CapabilityReport, scan
from afsim_lg.laydown.geo import is_land, nearest_water
from afsim_lg.laydown.platforms import (
    MODELS,
    catalog_text as model_catalog_text,
    model_by_key,
    model_by_name,
    model_mentioned,
)
from afsim_lg.laydown.render import (
    DEFAULT_ARM_RANGE_KM,
    DEFAULT_ATGM_RANGE_KM,
    DEFAULT_GUN_RANGE_KM,
    DEFAULT_MORTAR_RANGE_KM,
    DEFAULT_SPAA_RANGE_KM,
    DEFAULT_TBM_RANGE_KM,
    DEFAULT_RADAR_RANGE_NM,
    DEFAULT_WEAPON_RANGE_KM,
    ARTILLERY_TABLES,
    MORTAR_TABLES,
    ROCKET_TABLES,
    artillery_table,
    command_chain_target,
    mortar_table,
    rocket_table,
    EARTH_RADIUS_KM,
    destination,
    geocentric_radius_km,
    instance_names,
    instances_per_wave,
    render,
    resolve_routes,
    total_instances,
    type_name,
    wave_gaps,
)
from afsim_lg.laydown.organization import OrgPlan, plan_organizations
from afsim_lg.laydown.roles import (
    REQUIRED_ROLE_WORDS,
    ROLES,
    Role,
    catalog_text,
    role_by_key,
    role_by_name,
    role_mentioned,
)
from afsim_lg.laydown.schema import (
    DEFAULT_ORBIT_ALT_KM,
    DEFAULT_ORBIT_INCL_DEG,
    MAX_PLATFORM_COUNT,
    Laydown,
    PlatformSpec,
    RelativePlacement,
    Waypoint,
)
from afsim_lg.llm import chat

LAYDOWN_SYSTEM = """你是 AFSIM 想定的部署分析器。把用户需求解析成"初始部署态" JSON，只输出 JSON，不要解释。

结构：
{
  "scenario": "一句话概括",
  "duration_sec": 300,
  "radar_frequency_mhz": 9000,
  "radar_range_km": 120,
  "platforms": [
    {"name": "red_fighter", "side": "red", "domain": "air", "count": 2, "spacing_km": 5,
     "role": "fighter", "model": "j20",
     "equipment": ["radar", "comm"], "commander": false,
     "wave_count": 1, "wave_interval_sec": 0, "wave_intervals": [],
     "weapon_quantity": 4, "weapon_range_km": 80,
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
               {"lat": 30.3, "lon": 120.2, "alt_m": 8000}]},
    {"name": "blue_awacs", "side": "blue", "domain": "air",
     "relative": {"anchor": "red_fighter", "bearing_deg": 45, "distance_km": 100},
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 10000, "speed_kts": 350}]}
  ]
}

规则：
- name 用英文小写加下划线，同一方内不重名；count 表示同型平台数量。
- 需求里每提到一个阵营，就必须为该阵营单独输出至少一个平台对象。写“蓝方 1 架战斗机在对面空域”时，要输出一个 side 为 blue 的独立平台，不能并入红方。
- 需求用“和/以及/、”并列多个平台时（如“2 架战斗机和 1 艘驱逐舰”），每个平台单独输出一个对象；水面舰艇、潜艇、地面雷达站同样是平台，不能因为它在句子里像背景描述就省略，也不要把两个不同角色合并成一个对象。
- domain 只能是 air / ground / surface / subsurface（卫星用 space）。
- equipment 只能取 radar（搜索雷达）、eoir（光电红外侦察）、esm（电子侦察）、jammer（噪声干扰）、comm（数据链通信）、aam（空空导弹）、sam（地空导弹）、gun（直瞄火炮）、artillery（管式间瞄火炮）、rocket（多管火箭炮）、mortar（迫击炮）、spaa（自行高炮）、atgm（反坦克导弹）、arm（反辐射导弹）、tbm（弹道导弹）。
- 需求写“携带/挂载/装备 X 枚导弹”“具备打击能力”时，给对应平台加 aam（空中平台）或 sam（地面/水面平台）；只是“侦察”“干扰”“通信”就不要加火力。
- 火箭炮挂 rocket，自行火炮/榴弹炮挂 artillery，坦克/步战车挂 gun，迫击炮挂 mortar，自行高炮挂 spaa，反坦克导弹发射车挂 atgm；这些由角色自动补齐，不用手写。迫击炮/火箭炮/管式炮的射程填 weapon_range_km。
- 弹道导弹挂 tbm（只挂地面发射车），需求写“弹道导弹/战术弹道导弹”时才挂，射程 50–300 公里。
- 反辐射导弹挂 arm（只挂空中平台），需求写“反辐射/压制防空/SEAD”时才挂；挂 arm 后不要再加 aam/sam。它只打雷达/传感器开机的目标，雷达关机的目标不会发射。
- 需求写“分 N 批次/波次”“分批进入”时，给对应平台写 wave_count N、wave_interval_sec 间隔秒数（没写默认 30）；间隔可以写秒、分钟或小时（如“间隔 1 分钟”“每批 2 小时”），系统会换算成秒。count 表示总数，分批由 wave_count 拆分（2 架分 2 批 = 每批 1 架）；需求写“每批 N 架”时 count 填 N×批数（2 架一批、共 2 批 = count 4）；逐批间隔不同时（“间隔分别是 30 秒和 60 秒”），给 wave_intervals 按顺序写各段间隔，共「批数-1」项；同一方同型平台只写一个对象，不要为每批各写一个平台。
- 需求点名了具体机型（“歼-20”“F-35”“空警-500”这类）时填 model，取值见下面的机型清单；只写“战斗机”“预警机”这类类别时不要填 model。model 与 role 冲突时以型号为准，系统会按机型反推 role。
- 需求写了弹量就填 weapon_quantity（如“4 枚”→ 4）；写了射程就填 weapon_range_km（如“射程 80 公里”→ 80）；写“每轮发射 N 枚”就在 magazine_depth 填 N，写“每次装填 M 枚”就在 reload_increment 填 M。没写就不要填，默认 2 枚 / 12 km。
- 需求提到"路径 / 航线 / 巡逻 / 突防"就给 route 至少两个点，首点必须带 speed_kts；只是"部署 / 驻守 / 阵地"就给一个点。
- 需求写明“朝北/朝南/朝向 45 度/航向 090”这类绝对朝向时，给对应平台填 heading_deg（正北 0，顺时针 0-360）；只写“向东飞行/巡逻”时用 route 表达，不要填 heading_deg。
- 需求写编制（“1 个装甲营下辖 3 个坦克连，每连 3 辆坦克”“2 个机步连，每连 4 辆步战车”）时，按**兵种**各输出一个平台对象即可（坦克→tank、机步/装步→ifv、炮兵→spg、火箭炮→mlrs），count 写需求里最后一个数字也行、写 1 也行——营/连/每连数量由系统按编制展开，不要自己乘出总数，也不要为每个连各写一个对象。
- 高度：飞机 6000-12000 米，地面与水面 0 米，潜艇 -100 米左右。
- 卫星（role 为 satellite / recon_satellite）：domain 填 space，route 只写**一个**星下点（lat/lon，不写 speed_kts、不写多点航路）。orbit_alt_km 是**轨道高度公里数**（如 550），不是纬度，别把“34 度北”填进来；orbit_incl_deg 是倾角度数。需求没写就不要填，系统会用默认值。
- 卫星的椭圆轨道把**远地点**高度填进 orbit_apo_alt_km（orbit_alt_km 此时是近地点），偏心率填 orbit_ecc（0-0.9）；需求粘了两行根数就原样抄进 orbit_tle（两行各 69 字符，不要加序号和引号）。同步/静止卫星不用填高度与倾角，系统按 35786 km、倾角 0 处理。需求写了“某秒变轨 + 速度增量”就填 orbit_burn_sec 与 orbit_burn_dv_mps。
- 卫星不做相对部署：写“在 34 度北 119 度东上空”就用绝对坐标，不要用 relative。
- 每一方至少有一个平台 commander 为 true，作为指挥节点。
- 没有相对关系时，红蓝双方坐标拉开 30-80 公里，保证雷达能互相探测到；需求没给经纬度就用任务区附近的合理坐标（如 30N/120E），绝不能写 0,0。
- 相对关系优先：需求出现“东北/东南/西北/西南/正东/正西/正南/正北 + N 公里”“相距 N 公里”“N 公里外/处”时，被描述的平台必须写 relative，anchor 指向作为参照的平台名（必须已在前文声明），bearing_deg 取 0/45/90/135/180/225/270/315，distance_km 写需求里的数字。此时 route 只保留一个点，经纬度由系统覆盖，写参照平台的坐标即可，同样不要写 0,0。
- 同型多平台要写 spacing_km：需求给了“间距/间隔 N 公里”就写 N，否则写 1-3；spacing_bearing_deg 默认 90，不要留 0，否则几架飞机会叠在一个点上。
- 需求写了“探测/发现/作用距离 N 公里”时填 radar_range_km；没写就不要填。
- 预警机 / 侦察机 / 反潜机这类平台要带 radar（必要时加 esm 或 eoir）。
- 火力与电子战装备（aam / sam / gun / artillery / rocket / mortar / spaa / atgm / jammer）只在需求明确提到时挂载；radar 与 comm 可以按机型常识默认带上。水面舰艇与潜艇不要挂 jammer，除非需求写的是“干扰/压制”。坦克与步战车的 gun、自行火炮的 artillery、火箭炮的 rocket、迫击炮的 mortar、自行高炮的 spaa、反坦克导弹发射车的 atgm 由角色自动补齐，不用手写。
- 不要虚构需求里没有的平台；潜艇不挂 radar、aam 与任何火炮，地面/水面平台不挂 aam，空中平台不挂 sam、gun、artillery 与 rocket。
- 航母用 role carrier（surface 域，必备 radar/comm）；需求点名舰载机时按普通战斗机平台输出，甲板起降不建模，系统会把“舰载机/起降”标为近似。
"""

# 角色目录直接拼进 prompt：7B 对结构化参数的检索并不可靠，写死在提示里更稳
LAYDOWN_SYSTEM += (
    "\n每个平台必须填 role，取自下面的机型清单；role 决定 domain 与必备装备，"
    "写错会被系统纠正并记入报告。\n" + catalog_text() + "\n"
)

# 机型目录同理：需求点名的型号必须能对上 key，否则渲染层只能退回通用平台
LAYDOWN_SYSTEM += (
    "\n选项（需求点名具体型号时填 model，只写类别时留空）：\n"
    + model_catalog_text() + "\n"
)


def new_run_id(prefix: str = "laydown") -> str:
    """生成按时间排序且不重复的运行标识。

    Args:
        prefix: 运行目录前缀，默认 `laydown`；蓝图链路传 `blueprint`。
    """
    return f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}"


SIDE_WORDS = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}

# 需求词 → 必须具备的装备组合（命中任一即可）。验收要对着需求原文判，
# 不能只看由部署态反推的契约：那样渲染器写什么就验什么，恒真。
EQUIPMENT_WORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("雷达",), ("radar",)),
    (("光电", "红外"), ("eoir",)),
    (("侦察",), ("esm", "eoir")),
    (("干扰", "压制"), ("jammer",)),
    (("数据链", "通信", "组网", "共享"), ("comm",)),
    (("导弹", "火力", "打击", "交战", "发射"), ("aam", "sam", "atgm", "arm", "tbm")),
    (("反辐射", "反辐射导弹", "压制防空", "SEAD"), ("arm",)),
    (("弹道导弹", "战术弹道导弹", "TBM"), ("tbm",)),
    (("迫击炮",), ("mortar",)),
    (("自行高炮", "高射炮", "高炮", "防空炮"), ("spaa",)),
    (("反坦克导弹", "反坦克炮"), ("atgm",)),
)

# 量词只收“平台个数”用的那几种；枚是弹药数，混进来会把平台数算错
COUNT_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:架|个|部|艘|辆|台|门|颗)")
# 这些量词后面跟的是目标/批次/次数，不是平台，数进来会把数量判错
COUNT_EXCLUDES = ("目标", "批", "波次", "枚", "次", "条", "发", "架次")
CN_NUMBERS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

# 干扰是否真的形成压制：J/S 达到 10 dB 才算压制量级，与回归集阈值一致
JAMMER_JS_THRESHOLD_DB = 10.0

# 需求里“相隔多远”的写法。只看数字前面的短语判断是不是部署间距：
# “探测 80 公里内”是传感器指标，“从 100 公里外接近”才是几何关系。
DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")
SEPARATION_HINTS = (
    "相距", "距离", "间隔", "方向", "方位",
)
# 紧贴数字的动词才算“传感器指标”；“探测，蓝方战斗机从 100 公里外”不算
RANGE_VERBS = ("探测", "发现", "搜索", "作用")
RANGE_PHRASES = ("射程", "半径", "范围", "作用距离", "探测距离", "最大距离")
DIRECTIONS = {
    "正北": 0.0, "北侧": 0.0, "以北": 0.0,
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "正东": 90.0, "东侧": 90.0, "以东": 90.0,
    "正南": 180.0, "南侧": 180.0, "以南": 180.0,
    "正西": 270.0, "西侧": 270.0, "以西": 270.0,
}
# 绝对朝向只认“朝北/朝向 45 度/航向 090”，不把“向东飞行”当朝向——
# 后者由 route 表达，强制要求 heading_deg 会把正常航路判失败。
HEADING_WORDS = {
    "正北": 0.0, "北侧": 0.0, "北": 0.0,
    "东北": 45.0, "正东": 90.0, "东侧": 90.0, "东": 90.0,
    "东南": 135.0, "正南": 180.0, "南侧": 180.0, "南": 180.0,
    "西南": 225.0, "正西": 270.0, "西侧": 270.0, "西": 270.0,
    "西北": 315.0,
}
HEADING_PHRASE_RE = re.compile(
    r"(?:朝|朝向|航向|机头)\s*"
    r"(正北|北侧|北|东北|正东|东侧|东|东南|正南|南侧|南|西南|正西|西侧|西|西北)"
    r"(?:\s*方向)?"
)
HEADING_DEGREE_RE = re.compile(r"(?:朝向|航向)\s*(\d+(?:\.\d+)?)\s*度")


def _heading_target(requirement: str) -> tuple[float, int] | None:
    """抽出需求里的绝对朝向，返回 (角度, 匹配位置)；没有时返回 None。"""
    degree = HEADING_DEGREE_RE.search(requirement)
    if degree:
        return float(degree.group(1)) % 360.0, degree.start()
    phrase = HEADING_PHRASE_RE.search(requirement)
    if phrase:
        return HEADING_WORDS[phrase.group(1)], phrase.start()
    return None


# 编队间隔的显式写法；“间距 5 公里”
FORMATION_RE = re.compile(r"(?:间距|间隔)\s*(?:约|为|是)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")
# 雷达作用距离：“探测 80 公里”“作用距离 120 公里”
RADAR_RANGE_RE = re.compile(
    r"(?:探测|发现|作用|搜索)[^，。；;]{0,8}?(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)
# 载弹量：“携带 4 枚”“挂载两枚”
MISSILE_QTY_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*枚")
# 武器射程：既认“射程 100 公里”，也认“100 公里内实施打击”
WEAPON_RANGE_RE = re.compile(
    r"(?:射程|打击距离|攻击距离|交战距离|拦截距离)\s*(?:约|为|是)?\s*"
    r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
    r"|(\d+(?:\.\d+)?)\s*(?:公里|千米|km)\s*内[^，。；;]{0,6}?(?:打击|攻击|拦截|发射)"
)

# 域与装备的物理约束：违反即视为模型臆造，不靠引擎兜底
DOMAIN_FORBIDDEN = {
    "subsurface": {
        "radar": "潜艇不挂雷达",
        "aam": "潜艇不挂空空导弹",
        "gun": "潜艇不挂直瞄火炮",
        "artillery": "潜艇不挂间瞄火炮",
        "rocket": "潜艇不挂火箭炮",
        "mortar": "潜艇不挂迫击炮",
        "spaa": "潜艇不挂高炮",
        "atgm": "潜艇不挂反坦克导弹",
        "arm": "潜艇不挂反辐射导弹",
        "tbm": "潜艇不挂弹道导弹",
    },
    "ground": {"aam": "地面平台不挂空空导弹", "arm": "地面平台不挂反辐射导弹"},
    "surface": {
        "aam": "水面平台不挂空空导弹",
        "arm": "水面平台不挂反辐射导弹",
        "tbm": "水面平台不挂弹道导弹",
        "mortar": "水面平台不挂迫击炮",
        "atgm": "水面平台不挂反坦克导弹",
    },
    "air": {
        "sam": "空中平台不挂地空导弹",
        "gun": "空中平台不挂直瞄火炮",
        "artillery": "空中平台不挂间瞄火炮",
        "rocket": "空中平台不挂火箭炮",
        "mortar": "空中平台不挂迫击炮",
        "spaa": "空中平台不挂高炮",
        # atgm 不在这里：武装直升机对地攻击挂的就是反坦克导弹，
        # 由 `_apply_fire_equipment` 只在“对地攻击”语义下补，其余情况会被需求裁剪
        "tbm": "空中平台不挂弹道导弹",
    },
}
# 只对“会改变场景性质”的装备做“需求未提及”约束。传感器（radar/eoir/esm）
# 属于机型常识，加严会误杀“战斗机默认带雷达”这类合理默认。
EQUIPMENT_TERMS = {
    "jammer": ("干扰", "压制", "电子战", "电子对抗"),
    "aam": ("导弹", "空空", "火力", "打击", "交战", "发射", "击落"),
    "sam": ("导弹", "地空", "防空", "火力", "打击", "交战", "发射"),
    "rocket": ("火箭炮", "火箭弹", "齐射"),
    "arm": ("反辐射", "反辐射导弹", "压制防空", "雷达压制", "SEAD"),
    "tbm": ("弹道导弹", "战术弹道导弹", "TBM"),
    "mortar": ("迫击炮",),
    "spaa": ("自行高炮", "高炮", "高射炮", "防空炮"),
    "atgm": ("反坦克导弹", "反坦克炮", "反坦克", "对地攻击", "对地打击", "反装甲", "打坦克"),
}

# 会真的开火的装备。直瞄火炮与导弹共用交战判定，但默认射程不同——
# 坦克主炮 3 km，导弹 12 km，混用会让“超出射程只验挂载”判错。
FIRE_EQUIPMENT = (
    "aam", "sam", "gun", "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm"
)


def _fire_range_km(platform: PlatformSpec) -> float:
    """平台的火力射程（km）：需求给了就用需求的，否则按弹种取默认值。"""
    if "tbm" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_TBM_RANGE_KM, DEFAULT_TBM_RANGE_KM
        )
    if "arm" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_ARM_RANGE_KM, DEFAULT_ARM_RANGE_KM
        )
    if "mortar" in platform.equipment:
        table = mortar_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or DEFAULT_MORTAR_RANGE_KM, table.max_km)
    if "spaa" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_SPAA_RANGE_KM, DEFAULT_SPAA_RANGE_KM
        )
    if "atgm" in platform.equipment:
        return min(
            platform.weapon_range_km or DEFAULT_ATGM_RANGE_KM, DEFAULT_ATGM_RANGE_KM
        )
    if "rocket" in platform.equipment:
        table = rocket_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or table.max_km, table.max_km)
    if "artillery" in platform.equipment:
        table = artillery_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or table.max_km, table.max_km)
    if platform.weapon_range_km:
        return platform.weapon_range_km
    if "gun" in platform.equipment and not ({"aam", "sam"} & set(platform.equipment)):
        return DEFAULT_GUN_RANGE_KM
    return DEFAULT_WEAPON_RANGE_KM


def _check(name: str, ok: bool, detail: str) -> dict:
    """构造统一结构的检查项，与 `acceptance.checks` 保持同样的三键格式。"""
    return {"name": name, "ok": ok, "detail": detail}


def _capability_check(
    capability: CapabilityReport,
    items: tuple | None = None,
    name: str = "能力边界",
) -> dict | None:
    """能力边界检查：把命中的项拼成一条失败检查。

    Args:
        capability: 扫描结果。
        items: 只报这个子集；不传时用全部命中项。
        name: 检查项名称。软拦单独叫「能力边界（软拦）」，便于和硬拦区分。

    Returns:
        检查项；没有对应项时为 None。
    """
    chosen = capability.items if items is None else items
    if not chosen:
        return None
    return _check(name, False, capability.detail(chosen))


def _platform_count_hint(requirement: str) -> int:
    """从需求里数出平台个数。

    只认“数字/中文数字 + 平台量词”这一种写法。需求本身含糊（“各两架”“分别部署”）
    时返回 0，由调用方跳过这项检查，避免把含糊表述判成失败。

    Args:
        requirement: 用户原始需求。

    Returns:
        平台个数；无法确定时为 0。
    """
    # “各 2 架”“分别 3 艘”无法折算成单一总量，跳过核对；
    # 但“间隔分别是 20 秒和 40 秒”里的“分别”与兵力无关，不能据此放弃数量检查。
    if re.search(
        r"(?:各|分别)\s*(?:为|是|有)?\s*(?:\d+|[一二两三四五六七八九十])\s*"
        r"(?:架|艘|辆|台|部|门|枚)",
        requirement,
    ):
        return 0
    # 编制/车辆级数量不是平台数：31 辆坦克 + 30 辆步战车不能当成 61 个平台。
    # 这类需求由 capability 扫描判 unsupported，数量提示直接放弃。
    if scan(requirement).has_org_or_vehicle:
        return 0
    # 可解析的编成同样放弃：营/连数字是单元数，不是平台数
    if _organization_plans(requirement):
        return 0
    total = 0
    for match in COUNT_RE.finditer(requirement):
        # “3 个目标”“两批次”不是在数平台
        tail = requirement[match.end() : match.end() + 2]
        if any(word in tail for word in COUNT_EXCLUDES):
            continue
        # “每批 2 架”“每次 2 架”是单批兵力，总数已经由“6 架”给过一遍，
        # 再数一次会把需求平台数算多（实测 6+2+2 被算成 10，判定“少给”而失败）
        # “其中一架”“其中 2 架”是已有平台的真子集，不是新增平台
        lead = requirement[max(0, match.start() - 3) : match.start()]
        if any(word in lead for word in ("每批", "每波", "每次", "其中", "前者", "后者")):
            continue
        raw = match.group(1)
        total += int(raw) if raw.isdigit() else CN_NUMBERS[raw]
    return total


# 平台量词：只认这几种，避免把“2 个目标”“3 批”当成平台数
PLATFORM_CLASSIFIERS = r"(?:架|艘|辆|台|部|门|颗)"
# 这些词后面的数量不是“该方总数”：“每批 2 架”“各 2 架”“其中 2 架”
ROLE_COUNT_EXCLUDES = ("每", "各", "分别", "其中", "另")

# “2 架战斗机”这类“数量 + 量词 + 角色别名”的写法。只收中文别名：
# 英文别名在需求里少见，而且容易和平台名里的英文片段互相误伤。
_ROLE_COUNT_PATTERNS = tuple(
    (
        role.key,
        re.compile(
            rf"(\d+|[一二两三四五六七八九十])\s*{PLATFORM_CLASSIFIERS}\s*"
            + re.escape(alias)
        ),
    )
    for role in ROLES
    for alias in role.aliases
    if not alias.isascii()
)


def _declared_role_counts(requirement: str) -> dict[tuple[str, str], int]:
    """抽取需求里明确写出的“阵营 + 角色 + 数量”。

    只认“N 架/艘/辆/台/部/门 + 角色别名”这一种语序（“红方 2 架战斗机”）。
    带“每/各/分别/其中/另”的数量不是该方总数，直接跳过；“战斗机 2 架”
    这种倒装也跳过——宁可漏检，也不要把含糊写法判成错误。

    Args:
        requirement: 用户原始需求。

    Returns:
        (阵营, 角色 key) → 数量；没有可确定项时为空字典。
    """
    matches: list[tuple[str, str, int, int, str, int]] = []
    for role_key, pattern in _ROLE_COUNT_PATTERNS:
        for match in pattern.finditer(requirement):
            lead = requirement[max(0, match.start() - 3) : match.start()]
            if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                continue
            side = _side_before(requirement, match.start())
            if not side:
                continue
            raw = match.group(1)
            value = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)
            if not value:
                continue
            matches.append((side, role_key, match.start(), match.end(), raw, value))

    counts: dict[tuple[str, str], int] = {}
    # “反坦克导弹发射车”里的“反坦克导弹”会被同一角色的两条别名各命中一次，
    # 不去重就会把“1 辆”读成 2 辆。短别名完全落在长别名里时只保留长的。
    for side, role_key, start, end, raw, value in matches:
        covered = any(
            other_side == side
            and other_role == role_key
            and other_start <= start
            and other_end >= end
            and (other_start < start or other_end > end)
            for other_side, other_role, other_start, other_end, _, _ in matches
        )
        if covered:
            continue
        key = (side, role_key)
        counts[key] = counts.get(key, 0) + value
    # 编制写法里“3 个坦克连”不是 3 辆坦克：编成计划给出的是营×连×每连数量，
    # 必须以它为准，否则 9 辆会被按 3 辆核对直接判失败
    for plan in _organization_plans(requirement):
        counts[(plan.side, plan.role_key)] = plan.total
    return counts


def _role_count_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """按（阵营, 角色）核对数量：少给与多给都算不一致。

    「需求数量」只比总量、且只查少给；模型把“2 架战斗机”写成 4 架时
    总量检查抓不到。这里只在需求明确写出“N 架 + 角色”时逐项比对，
    比对不上就直接判失败。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。

    Returns:
        一条检查项；没有可确定的数量声明时返回空列表。
    """
    declared = _declared_role_counts(requirement)
    if not declared:
        return []
    problems: list[str] = []
    for (side, role_key), want in sorted(declared.items()):
        role = role_by_key(role_key)
        if role is None:
            continue
        actual = sum(
            platform.count
            for platform in laydown.platforms
            if platform.side == side
            and (role_by_key(platform.role) or role_by_name(platform.name)) == role
        )
        if actual != want:
            problems.append(
                f"{SIDE_WORDS.get(side, side)}{role.label} 需求 {want}，部署 {actual}"
            )
    if problems:
        return [_check("需求数量（分方）", False, "；".join(problems))]
    return [_check("需求数量（分方）", True, f"比对 {len(declared)} 项，一致")]


def _chain_depth(platform: PlatformSpec, total: int) -> int:
    """沿指挥链走到根，返回最长路径的层数（实例数超过 1 时至少为 2）。

    Args:
        platform: 平台声明（取编成参数）。
        total: 实例总数。

    Returns:
        层级数；链上有环时返回 0（调用方据此判失败，而不是死循环）。
    """
    depth = 1
    for index in range(total):
        current = index
        steps = 0
        while True:
            target = command_chain_target(platform, current)
            if not target:
                break
            steps += 1
            if steps > total:
                return 0
            try:
                current = int(target.rsplit("_", 1)[1]) - 1
            except (IndexError, ValueError):
                return 0
        depth = max(depth, steps + 1)
    return depth


def _organization_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """编制检查：编成数量、指挥链完整性与层级深度。

    编制是聚合语义里唯一能用结构证伪的部分：数量由“营×连×每连”唯一确定，
    指挥链必须是一棵以营长车为根的树。这里同时核两件事——部署数量与编成
    是否一致、链上每个上级是否真的存在。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。

    Returns:
        一条检查项；需求里没有可识别编成时返回空列表。
    """
    plans = _organization_plans(requirement)
    if not plans:
        return []
    problems: list[str] = []
    details: list[str] = []
    for plan in plans:
        role = role_by_key(plan.role_key)
        if role is None:
            continue
        matches = [
            platform
            for platform in laydown.platforms
            if platform.side == plan.side
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if not matches:
            problems.append(f"{SIDE_WORDS.get(plan.side, plan.side)}{plan.branch} 编制没有平台")
            continue
        platform = matches[0]
        total = total_instances(platform)
        if total != plan.total:
            problems.append(
                f"{SIDE_WORDS.get(plan.side, plan.side)}{plan.branch} 编制 "
                f"{plan.total} 辆，部署 {total} 辆"
            )
            continue
        names = set(instance_names(platform))
        roots = 0
        for index in range(total):
            target = command_chain_target(platform, index)
            if not target:
                roots += 1
            elif target not in names:
                problems.append(f"上级 {target} 不存在")
        depth = _chain_depth(platform, total)
        if depth == 0:
            problems.append("指挥链有环")
        # 营级编制每营一个根（营长车）；有旅级时每旅一个根；只有连级时每连各是一个根
        if platform.org_companies > 0:
            per_battalion = platform.org_per_unit * platform.org_companies
            per_brigade = per_battalion * max(1, platform.org_battalions)
            wanted_roots = max(1, total // per_brigade)
        else:
            wanted_roots = max(1, total // max(1, platform.org_per_unit))
        if roots != wanted_roots:
            problems.append(f"指挥链应有 {wanted_roots} 个根，实际 {roots} 个")
        if platform.org_per_unit <= 0:
            problems.append("编成缺少每连数量")
        details.append(f"{plan.detail()}，{roots} 个根、{depth} 层")
    if problems:
        return [_check("编制", False, "；".join(problems))]
    return [_check("编制", True, "；".join(details))]


def _requirement_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """按需求原文检查部署结果，作为契约自证之外的第二个信源。

    部署态的契约是由 `Laydown` 反推出来的，渲染又是确定性的，所以
    「阵营覆盖/平台数量/装备」这类检查等于在验渲染器。这里改从需求原文
    抽阵营词、装备词与平台个数，直接和部署结果比对。

    Args:
        requirement: 用户原始需求。
        laydown: 解析并校验后的部署态。

    Returns:
        检查项列表；需求没有提到的维度不产生检查项。
    """
    checks: list[dict] = []

    named = [word for word in SIDE_WORDS.values() if word in requirement]
    if named:
        missing = [
            word
            for side, word in SIDE_WORDS.items()
            if word in requirement and not laydown.of_side(side)
        ]
        detail = (
            f"缺少 {'、'.join(missing)} 平台"
            if missing
            else f"需求点名的 {'、'.join(named)} 都有平台"
        )
        checks.append(_check("需求阵营", not missing, detail))

    missing_equipment: list[str] = []
    asked = False
    # 用户明确说“不携带 X”时，需求里出现 X 不等于要求挂 X
    negated = _negated_items(requirement)
    for words, items in EQUIPMENT_WORDS:
        if not any(word in requirement for word in words):
            continue
        if set(items) <= negated:
            continue
        asked = True
        # 卫星的“侦察”由固定几何传感器承担，不需要 esm/eoir 组件
        space_sensor = bool(set(items) & {"esm", "eoir"}) and any(
            platform.domain == "space" for platform in laydown.platforms
        )
        if not space_sensor and not any(
            laydown.has_equipment(side, item)
            for side in laydown.sides
            for item in items
        ):
            missing_equipment.append("/".join(items))
    if asked:
        checks.append(
            _check(
                "需求装备",
                not missing_equipment,
                f"缺少 {'、'.join(missing_equipment)}"
                if missing_equipment
                else "需求提到的装备都已挂载",
            )
        )

    declared_models = {platform.model for platform in laydown.platforms if platform.model}
    asked_models = [
        model for model in MODELS if model_mentioned(requirement, model)
    ]
    if asked_models:
        missing_models = [
            model.label for model in asked_models if model.key not in declared_models
        ]
        checks.append(
            _check(
                "需求机型",
                not missing_models,
                f"缺少 {'、'.join(missing_models)}"
                if missing_models
                else "点名机型已落地：" + "、".join(m.label for m in asked_models),
            )
        )

    hint = _platform_count_hint(requirement)
    if hint:
        actual = sum(total_instances(platform) for platform in laydown.platforms)
        # 只查“少给”：需求没逐个点名敌方平台时，多出来的通常是隐含部署
        checks.append(
            _check(
                "需求数量",
                actual >= hint,
                f"需求数到 {hint} 个平台，部署 {actual} 个",
            )
        )

    # 总量检查只查少给；逐（阵营, 角色）比对才能抓住“2 架写成 4 架”
    checks += _role_count_checks(requirement, laydown)
    checks += _organization_checks(requirement, laydown)

    range_match = RADAR_RANGE_RE.search(requirement)
    if range_match:
        want = float(range_match.group(1))
        actual_range = laydown.radar_range_km
        checks.append(
            _check(
                "探测距离",
                actual_range is not None and abs(actual_range - want) <= 0.2 * want,
                f"需求 {want:g} km，部署 {actual_range:g} km"
                if actual_range
                else f"需求 {want:g} km，但没设置 radar_range_km",
            )
        )

    # 这里核“按枚计”的弹种：坦克/高炮的“N 发”不是同一口径，把它们算进来
    # 会让导弹场景因默认弹量判失败；反坦克导弹按枚计，所以要包含 atgm。
    fire = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam", "atgm", "arm", "tbm"} & set(platform.equipment)
    ]
    quantity = _missile_quantity(requirement)
    demands = _side_quantities(requirement)
    if demands and fire:
        # 按方口径：每一方都要对上自己的那个数，不能拿全局第一个数糊过去
        wrong = [
            f"{platform.name} 载 {platform.weapon_quantity} 枚"
            for platform in fire
            if platform.side in demands
            and platform.weapon_quantity != demands[platform.side]
        ]
        checks.append(
            _check(
                "需求弹量",
                not wrong,
                "；".join(wrong)
                if wrong
                else "按方载弹量一致："
                + "、".join(
                    f"{SIDE_WORDS[side]} {value} 枚" for side, value in demands.items()
                ),
            )
        )
    elif quantity and fire:
        actual_quantity = sorted({platform.weapon_quantity for platform in fire})
        checks.append(
            _check(
                "需求弹量",
                quantity in actual_quantity,
                f"需求 {quantity} 枚，部署 {actual_quantity}",
            )
        )
    weapon_range = _weapon_range(requirement)
    if weapon_range and fire:
        actual_ranges = [
            platform.weapon_range_km
            for platform in fire
            if platform.weapon_range_km
        ]
        covers = bool(actual_ranges) and all(
            abs(value - weapon_range) <= 0.2 * weapon_range for value in actual_ranges
        )
        checks.append(
            _check(
                "需求射程",
                covers,
                f"需求 {weapon_range:g} km，部署 "
                + (
                    "、".join(f"{value:g}" for value in actual_ranges)
                    if actual_ranges
                    else f"默认 {DEFAULT_WEAPON_RANGE_KM:g}"
                )
                + " km",
            )
        )

    plan = _wave_plan(requirement)
    if plan.count:
        deployed = sorted({platform.wave_count for platform in laydown.platforms})
        ok = plan.count in deployed
        detail = f"需求 {plan.count} 批，部署 {deployed}"
        targets = [
            platform
            for platform in laydown.platforms
            if platform.wave_count == plan.count
        ]
        if ok and plan.intervals:
            # 与落地时同一套归一化：多写的间隔截断，少写的重复最后一项
            wanted = _pad_gaps(plan.intervals, plan.count)
            actual = [wave_gaps(platform) for platform in targets]
            ok = any(
                len(gaps) == len(wanted)
                and all(abs(got - want) <= 1.0 for got, want in zip(gaps, wanted))
                for gaps in actual
            )
            detail += f"，逐批间隔 {wanted} / 部署 {actual}"
        elif ok and plan.interval is not None:
            actual_intervals = [platform.wave_interval_sec for platform in targets]
            ok = any(
                abs(value - plan.interval) <= 1.0 for value in actual_intervals
            )
            detail += f"，批间隔 {plan.interval:g}s / 部署 {actual_intervals}"
        if plan.per_wave:
            per_wave_actual = [instances_per_wave(platform) for platform in targets]
            ok = ok and plan.per_wave in per_wave_actual
            detail += f"，每批 {plan.per_wave} 架 / 部署 {per_wave_actual}"
        checks.append(_check("需求批次", ok, detail))

    duration = _duration_target(requirement)
    if duration is not None:
        checks.append(
            _check(
                "需求时长",
                abs(laydown.duration_sec - duration) <= 1.0,
                f"需求 {duration:g} 秒，部署 {laydown.duration_sec:g} 秒",
            )
        )

    heading = _heading_target(requirement)
    if heading is not None:
        target, pos = heading
        side = _side_before(requirement, pos)
        candidates = laydown.of_side(side) if side else laydown.platforms
        routes = resolve_routes(laydown)
        actual: list[float] = []
        for platform in candidates:
            route = routes.get(platform.name) or []
            # 有航路时以实际首段为准：heading 命令只决定初始朝向，航路会立刻
            # 把它覆盖掉，拿 heading_deg 判会放过“写着朝北、实际朝东”的航路。
            if len(route) >= 2:
                actual.append(
                    _point_bearing(
                        route[0].lat, route[0].lon, route[1].lat, route[1].lon
                    )
                )
            elif platform.heading_deg is not None:
                actual.append(platform.heading_deg)
        ok = any(abs(_angle_diff(value, target)) <= 15.0 for value in actual)
        checks.append(
            _check(
                "需求朝向",
                ok,
                f"需求 {target:g}°，部署 "
                + (
                    "、".join(f"{value:.0f}°" for value in actual)
                    if actual
                    else "未表达"
                ),
            )
        )
    return checks


def _separation_targets(requirement: str) -> list[tuple[float, float | None]]:
    """抽出需求里的部署间距与方位。

    只认“相距/距离/间隔/**外**/**处**/方向”附近的数字；“探测 80 公里内”
    这类传感器指标会被 RANGE_HINTS 排除，否则会把雷达作用距离当成平台间距。

    Args:
        requirement: 用户原始需求。

    Returns:
        (距离公里, 方位角或 None) 列表，按出现顺序。
    """
    targets: list[tuple[float, float | None]] = []
    for match in DISTANCE_RE.finditer(requirement):
        # 紧贴数字的动词（“探测 80 公里”）看 4 个字，成对的说法
        # （“作用距离 120 公里”）看 8 个字；再远就会把上一句算进来
        near = requirement[max(0, match.start() - 4) : match.start()]
        wide = requirement[max(0, match.start() - 8) : match.start()]
        after = requirement[match.end() : match.end() + 4]
        tail = requirement[match.end() : match.end() + 8]
        # “绕过 30 公里处的禁飞区”讲的是航路让开距离，不是敌我部署间距。
        # 这类句子里没有“相距/间隔”这类词，全靠“处”字命中，必须按上下文排掉。
        head = requirement[max(0, match.start() - 12) : match.start()]
        if any(word in head for word in DETOUR_WORDS) or "禁飞" in tail:
            continue
        if (
            "内" in after
            or any(word in near for word in RANGE_VERBS)
            or any(word in wide for word in RANGE_PHRASES)
        ):
            continue
        if not (
            any(word in wide for word in SEPARATION_HINTS)
            or "外" in after
            or "处" in after
        ):
            continue
        bearing = next(
            (deg for word, deg in DIRECTIONS.items() if word in wide), None
        )
        targets.append((float(match.group(1)), bearing))
    return targets


def _missile_quantity(requirement: str) -> int | None:
    """需求写明的单机载弹量（“携带 4 枚”），没写时为 None。"""
    match = MISSILE_QTY_RE.search(requirement)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)


def _side_quantities(requirement: str) -> dict[str, int]:
    """按阵营取弹量（“红方携带 4 枚，蓝方各 2 枚”）。

    只认同一句里“N 枚”前面最近的阵营词；同一阵营出现多次时以第一次为准，
    免得“红方 4 枚…红方主力”这种重复描述把数值改来改去。

    Args:
        requirement: 用户原始需求。

    Returns:
        阵营 → 弹量；没有按方写法时为空字典。
    """
    result: dict[str, int] = {}
    for match in MISSILE_QTY_RE.finditer(requirement):
        side = _side_before(requirement, match.start())
        if not side or side in result:
            continue
        raw = match.group(1)
        value = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)
        if value:
            result[side] = value
    return result


def _weapon_range(requirement: str) -> float | None:
    """需求写明的武器射程（“射程 100 公里”“100 公里内实施打击”）。"""
    match = WEAPON_RANGE_RE.search(requirement)
    if not match:
        return None
    return float(match.group(1) or match.group(2))


FIRE_WORDS = ("导弹", "火力", "打击", "攻击", "交战", "发射", "开火")
# 对地攻击语义：武直/攻击机要挂反坦克导弹，而不是空空导弹
GROUND_ATTACK_RE = re.compile(r"对地|地面目标|反装甲|装甲目标|打坦克|攻击装甲|压制地面")


# 时间单位统一换算成秒：需求里的“2 分钟”“1 小时”与“120 秒”等价。
TIME_UNITS = {"秒": 1.0, "分钟": 60.0, "分": 60.0, "小时": 3600.0, "时": 3600.0}
TIME_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时)")
# 复用的子模式：值 + 单位，供波次与仿真时长共用
TIME_VALUE = r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时)"

# 波次：“分两批次”“两个波次”，间隔写“每批间隔 30 秒”
WAVE_RE = re.compile(
    r"(\d+|[两二三四五六七八九十])\s*个?\s*(?:波次|批次)"
    r"|分\s*(?:为)?\s*(\d+|[两二三四五六七八九十])\s*批"
)
WAVE_INTERVAL_RE = re.compile(r"间隔\s*" + TIME_VALUE)
# 逐批间隔：“间隔分别为 30 秒和 60 秒”“间隔 1 分钟、90 秒”
WAVE_INTERVALS_RE = re.compile(
    r"间隔[^。；;]{0,8}?" + TIME_VALUE
    + r"(?:\s*[、,，/和与及]\s*(?:第[一二三四五六七八九十\d]+批\s*)?(?:间隔\s*)?"
    + TIME_VALUE + r")+"
)
# 每批架数：“每批 2 架”“每个波次两架”
PER_WAVE_RE = re.compile(
    r"每\s*个?\s*(?:批|波次)\s*(?:次|各|有|为|是)?\s*(\d+|[一二两三四五六七八九十])\s*"
    r"(?:架|个|艘|辆|台|部|门)"
)
# 逐批绝对时刻：“第 3 批 90 秒入场”“第 2 批 2 分钟进场”
WAVE_TIME_RE = re.compile(
    r"第\s*(\d+|[一二三四五六七八九十])\s*批[^。；;]{0,8}?" + TIME_VALUE
)
# 仿真时长：“仿真 240 秒”“仿真时长 3 分钟”“持续 2 小时”
DURATION_RE = re.compile(
    r"(?:仿真|运行|想定|持续)\s*(?:时长|时间)?\s*(?:为|是)?\s*" + TIME_VALUE
)
DEFAULT_WAVE_INTERVAL_SEC = 30.0


def _to_seconds(value: float, unit: str) -> float:
    """把需求里的时间单位统一成秒。"""
    return value * TIME_UNITS[unit]


def _duration_target(requirement: str) -> float | None:
    """需求写明仿真时长时返回秒数；没写返回 None。"""
    match = DURATION_RE.search(requirement)
    if not match:
        return None
    return _to_seconds(float(match.group(1)), match.group(2))


class WavePlan(NamedTuple):
    """需求里的波次要求；没有分批表述时 `count` 为 None。"""

    count: int | None = None
    interval: float | None = None
    intervals: tuple[float, ...] = ()
    per_wave: int | None = None
    # 首批入场时刻：需求写“第 1 批 30 秒入场”时不为 0
    start: float = 0.0


def _wave_interval_list(requirement: str) -> list[float]:
    """需求写了“分别 30 秒和 60 秒”这类逐批间隔时返回序列，否则空列表。"""
    match = WAVE_INTERVALS_RE.search(requirement)
    if not match:
        return []
    return [
        _to_seconds(float(value), unit)
        for value, unit in TIME_TOKEN_RE.findall(match.group(0))
    ]


def _per_wave(requirement: str) -> int | None:
    """需求写“每批 N 架”时返回每批数量，没写时为 None。"""
    match = PER_WAVE_RE.search(requirement)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)


def _wave_absolute_times(requirement: str) -> tuple[float, list[float]]:
    """需求写“第 N 批 X 秒入场”时，把绝对时刻换成「首批偏移 + 相邻间隔」。

    绝对时刻比“间隔 N 秒”更直观（“第 1 批 30 秒、第 2 批 90 秒、第 3 批
    150 秒”），但引擎只认每批的 `creation_time`。首批可以晚于仿真开始，
    所以首批时刻要单独保留——早先把它当 0 处理，30/90 会被读成 90/150。

    Args:
        requirement: 用户原始需求。

    Returns:
        (首批偏移秒, 相邻批间隔列表)；少于两批或时刻不递增时退回 (0, [])。
    """
    pairs: list[tuple[int, float]] = []
    for match in WAVE_TIME_RE.finditer(requirement):
        raw = match.group(1)
        index = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw, 0)
        if index:
            pairs.append(
                (index, _to_seconds(float(match.group(2)), match.group(3)))
            )
    if not pairs:
        return 0.0, []
    pairs.sort()
    if len(pairs) == 1:
        index, time = pairs[0]
        if index == 1:
            return time, []
        # 只写了“第二批 90 秒入场”：第一批按 0 秒算，间隔就是 90
        return (0.0, [time]) if index == 2 else (0.0, [])
    start = pairs[0][1] if pairs[0][0] == 1 else 0.0
    times = [time for _, time in pairs]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    if any(gap < 0 for gap in gaps):
        return 0.0, []
    return start, gaps


def _wave_plan(requirement: str) -> WavePlan:
    """从需求里取出批数、首批时刻、批间隔（固定/逐批/绝对时刻）与每批架数。"""
    start, absolute = _wave_absolute_times(requirement)
    match = WAVE_RE.search(requirement)
    if match:
        raw = next((group for group in match.groups() if group), None)
        count = int(raw) if raw and raw.isdigit() else CN_NUMBERS.get(raw or "", 0)
    else:
        count = 0
    if count < 2 and absolute:
        # 只写了“第 3 批 90 秒入场”这类时刻时，批数由时刻表推出
        count = len(absolute) + 1
    if count < 2:
        return WavePlan()
    if absolute:
        return WavePlan(
            count, absolute[0], tuple(absolute), _per_wave(requirement), start
        )
    intervals = _wave_interval_list(requirement)
    if intervals:
        return WavePlan(
            count, intervals[0], tuple(intervals), _per_wave(requirement), start
        )
    interval_match = WAVE_INTERVAL_RE.search(requirement)
    interval = (
        _to_seconds(float(interval_match.group(1)), interval_match.group(2))
        if interval_match
        else None
    )
    return WavePlan(count, interval, (), _per_wave(requirement), start)


def _pad_gaps(intervals: tuple[float, ...], waves: int) -> list[float]:
    """把逐批间隔裁补到「批数-1」项：多则截断，少则重复最后一项。"""
    if not intervals or waves <= 1:
        return []
    gaps = list(intervals[: waves - 1])
    return gaps + [gaps[-1]] * (waves - 1 - len(gaps))


def _apply_waves(laydown: Laydown, requirement: str) -> None:
    """把“分 N 批次”落到结构：wave_count 是批数，count 是总数。

    渲染时第 k 批实例带 `creation_time`（前序间隔累加），用 AFSIM 的平台入场
    时刻表达波次，比按位置错开更贴近“分批进入”的语义。需求写“每批 N 架”
    时总数改为 N×批数，写“间隔 30 秒和 60 秒”时逐批间隔落到 `wave_intervals`。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    plan = _wave_plan(requirement)
    if not plan.count:
        return
    match = WAVE_RE.search(requirement)
    _merge_wave_duplicates(laydown)
    side = _side_before(requirement, match.start()) if match else None
    delay = plan.interval if plan.interval is not None else DEFAULT_WAVE_INTERVAL_SEC
    gaps = _pad_gaps(plan.intervals, plan.count)
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        platform.wave_count = plan.count
        # 首批入场时刻：需求写“第 1 批 30 秒入场”时，整批都要后移
        platform.wave_start_sec = plan.start
        if plan.per_wave:
            wanted = plan.per_wave * plan.count
            platform.count = min(wanted, MAX_PLATFORM_COUNT)
            if wanted > MAX_PLATFORM_COUNT:
                laydown.auto_notes.append(
                    f"{platform.name} 每批 {plan.per_wave} 架 × {plan.count} 批 = "
                    f"{wanted}，超过单平台上限 {MAX_PLATFORM_COUNT}，已截断"
                )
        if gaps:
            platform.wave_intervals = gaps
            platform.wave_interval_sec = gaps[0]
            delay_note = "、".join(f"{gap:g}" for gap in gaps)
        else:
            platform.wave_intervals = []
            platform.wave_interval_sec = delay
            delay_note = f"{delay:g}"
        laydown.auto_notes.append(
            f"{platform.name} 按需求分 {plan.count} 批，批间隔 {delay_note} 秒"
        )


def _merge_wave_duplicates(laydown: Laydown) -> None:
    """把模型按批次拆开的同型声明合并回一个。

    模型常把“2 架分两批”写成两个平台、每个都带 wave_count=2，结果是
    4 架而不是 2 架。同方同型又都分批的声明合并计数，只保留一个。
    """
    groups: dict[tuple[str, str], object] = {}
    duplicates = []
    for platform in laydown.platforms:
        if platform.wave_count <= 1:
            continue
        key = (platform.side, type_name(platform))
        keeper = groups.get(key)
        if keeper is None:
            groups[key] = platform
            continue
        keeper.count += platform.count
        duplicates.append(platform)
        laydown.auto_notes.append(
            f"{platform.name} 与 {keeper.name} 同型同批，合并为 {keeper.count} 架"
        )
    for platform in duplicates:
        laydown.platforms.remove(platform)
    for platform in groups.values():
        # 合并后名字尾部的序号会引起双层序号，剥掉
        platform.name = re.sub(r"_\d+$", "", platform.name) or platform.name


def _resolve_arm_mix(laydown: Laydown) -> None:
    """同平台同时挂反辐射导弹与常规导弹时只保留 arm。

    反辐射弹的导引头与引信自成一套，和 AAM/SAM 共用 `shooter` 脚本会按
    `FIRE_ITEMS` 顺序选中 AAM，结果是“拿空空弹打雷达站”。需求写反辐射时
    arm 才是主武器，其余弹种移除并留痕。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        if "arm" not in platform.equipment:
            continue
        dropped = [item for item in ("aam", "sam") if item in platform.equipment]
        for item in dropped:
            platform.equipment.remove(item)
        if dropped:
            laydown.auto_notes.append(
                f"{platform.name} 挂反辐射导弹，移除常规弹种 {'、'.join(dropped)}"
            )


def _resolve_indirect_mix(laydown: Laydown) -> None:
    """同一平台同时挂管式炮与火箭炮时，只保留角色对应的那一种。

    两族共用 `weapon arty` 实例名，且各有一套射表脚本；同时渲染会让同名
    类型出现两份火力块，`platform_type` 合并时互相覆盖。角色是需求侧的
    事实，按角色留一种并留痕，比让两份脚本抢目标诚实。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        if not {"artillery", "rocket"} <= set(platform.equipment):
            continue
        keep, drop = (
            ("rocket", "artillery")
            if platform.role == "mlrs"
            else ("artillery", "rocket")
        )
        platform.equipment.remove(drop)
        laydown.auto_notes.append(
            f"{platform.name} 同时挂了 artillery 与 rocket，"
            f"按角色保留 {keep}，移除 {drop}"
        )


def _apply_fire_equipment(laydown: Laydown, requirement: str) -> None:
    """需求要求火力却没挂武器时，按角色优先、域兜底补齐。

    模型经常只写“发射导弹”的文字、忘了给平台挂武器，反复重试也不改。
    “要打击就得有武器”是确定事实，按角色补齐比拒绝更可靠；角色缺省时再
    按域给 aam/sam（空中/地面水面）。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if not any(word in requirement for word in FIRE_WORDS):
        return
    positions = [requirement.find(word) for word in FIRE_WORDS if word in requirement]
    side = _side_before(requirement, min(positions))
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        # 已经挂火力的平台不再补：按平台判断而不是看全场景，
        # 否则对面坦克挂了一门炮就会让本方的直升机一架武器都补不上
        if set(FIRE_EQUIPMENT) & set(platform.equipment):
            continue
        # 直升机的对地攻击挂反坦克导弹：按域兜底会给成 aam（空空），打不到地面目标
        role = role_by_key(platform.role) or role_by_name(platform.name)
        if (
            role is not None
            and role.key == "helicopter"
            and GROUND_ATTACK_RE.search(requirement)
        ):
            if "atgm" not in platform.equipment:
                platform.equipment.append("atgm")
                laydown.auto_notes.append(
                    f"{platform.name} 是直升机且需求要求对地攻击，补齐 atgm"
                )
            continue
        # 角色已经说明该挂什么炮时优先按角色补：火箭炮补成 sam 会打错弹种
        item = (
            "arm"
            if "反辐射" in requirement and platform.domain == "air"
            else "tbm"
            if platform.role == "tbm_launcher"
            else "rocket"
            if platform.role == "mlrs"
            else "artillery"
            if platform.role == "spg"
            else "mortar"
            if platform.role == "mortar"
            else "spaa"
            if platform.role == "spaa"
            else "atgm"
            if platform.role == "atgm"
            else "gun"
            if platform.role in ("tank", "ifv")
            else "aam"
            if platform.domain == "air"
            else "sam"
            if platform.domain in ("ground", "surface")
            else None
        )
        if not item:
            continue
        platform.equipment.append(item)
        laydown.auto_notes.append(
            f"{platform.name} 需求要求火力，按角色/域补齐 {item}"
        )


def _apply_weapon_params(laydown: Laydown, requirement: str) -> None:
    """把需求里的“N 枚”“射程 N 公里”落到火力平台上。

    模型经常只挂火力、不管弹量与射程；这两项直接决定仿真行为，
    所以按需求确定性赋值并留痕，而不是等验收判失败。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    # 弹药参数只落导弹/反坦克导弹：直瞄的弹量与射程由角色默认值决定，
    # 拿“射程 80 公里”去改坦克主炮只会造出一个不真实的高射程炮
    fire = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam", "atgm", "arm", "tbm"} & set(platform.equipment)
    ]
    if not fire:
        return
    quantity = _missile_quantity(requirement)
    demands = _side_quantities(requirement)
    if demands:
        # 按方写法优先：“红方 4 枚、蓝方 2 枚”不能互相覆盖；
        # 没写弹量的一方保持模型给的值，不拿别人的数字套
        for platform in fire:
            want = demands.get(platform.side)
            if want and platform.weapon_quantity != want:
                platform.weapon_quantity = want
                laydown.auto_notes.append(
                    f"{platform.name} 载弹量按需求设为 {want} 枚"
                )
    elif quantity:
        for platform in fire:
            if platform.weapon_quantity != quantity:
                platform.weapon_quantity = quantity
                laydown.auto_notes.append(
                    f"{platform.name} 载弹量按需求设为 {quantity} 枚"
                )
    range_km = _weapon_range(requirement)
    if range_km:
        for platform in fire:
            if platform.weapon_range_km != range_km:
                platform.weapon_range_km = range_km
                laydown.auto_notes.append(
                    f"{platform.name} 交战射程按需求设为 {range_km:g} km"
                )


def _apply_indirect_range(laydown: Laydown, range_km: float | None) -> None:
    """给间瞄火力定射程：需求写了用需求的，没写就按实际交战距离选表。

    管式炮与火箭炮是两套射表，射程带也不同（管式 2.5–30.7 km、火箭 2–52 km）。
    需求落在带外时由 `capability` 在解析前判掉；这里只处理“没写射程”的情况——
    用最近的敌方距离落进本族的某张表，并留痕，避免炮兵对着够不到的目标空等。

    Args:
        laydown: 部署结构，就地修改。
        range_km: 需求写明的射程；None 表示按距离推断。
    """
    families = (
        ("rocket", rocket_table, "火箭炮"),
        ("artillery", artillery_table, "间瞄"),
        ("mortar", mortar_table, "迫击炮"),
    )
    platforms = [
        (platform, picker, label)
        for item, picker, label in families
        for platform in laydown.platforms
        if item in platform.equipment
    ]
    if not platforms:
        return
    if range_km:
        for platform, _, label in platforms:
            if platform.weapon_range_km != range_km:
                platform.weapon_range_km = range_km
                laydown.auto_notes.append(
                    f"{platform.name} {label}射程按需求设为 {range_km:g} km"
                )
        return
    points = _instance_points(laydown, resolve_routes(laydown))
    for platform, picker, _ in platforms:
        if platform.weapon_range_km:
            continue
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] == platform.side or second[0] == platform.side)
            ),
            default=None,
        )
        if nearest is None:
            continue
        table = picker(nearest)
        platform.weapon_range_km = table.max_km
        laydown.auto_notes.append(
            f"{platform.name} 未写射程，按最近敌方 {nearest:.0f} km 选 {table.label}"
            f"（{table.min_km:g}–{table.max_km:g} km）"
        )


def _formation_target(requirement: str) -> tuple[float | None, str | None]:
    """取出需求写明的编队间距，以及它属于哪一方。

    “红方 4 架…间距 5 公里，蓝方 2 架…”里 5 公里只约束红方，直接套到
    蓝方会误判，所以顺带把间距前面最近提到的阵营带出来。

    Args:
        requirement: 用户原始需求。

    Returns:
        (间距公里或 None, 阵营或 None)。
    """
    match = FORMATION_RE.search(requirement)
    if not match:
        return None, None
    prefix = requirement[max(0, match.start() - 20) : match.start()]
    side = next(
        (name for name, word in SIDE_WORDS.items() if word in prefix), None
    )
    return float(match.group(1)), side


def _point_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """两点大圆距离（公里）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS_KM * 2 * math.asin(math.sqrt(h))


def _point_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """起点到终点的初始方位角，0 为正北，顺时针。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _angle_diff(a: float, b: float) -> float:
    """两个方位角的最小夹角（0-180）。"""
    diff = abs(a - b) % 360
    return min(diff, 360 - diff)


def _instance_points(
    laydown: Laydown, routes: dict[str, list]
) -> list[tuple[str, str, float, float]]:
    """列出每个平台实例的初始位置，编队偏移已计入。

    卫星只登记星下点，不登记“平台位置”：它的真实位置在 500 km 以上，
    把星下点当成平台位置会让“跨阵营最近距离”算出 0 km 的假重叠。
    """
    points: list[tuple[str, str, float, float]] = []
    for platform in laydown.platforms:
        if platform.domain == "space":
            continue
        route = routes.get(platform.name) or platform.route
        if not route:
            continue
        for index, name in enumerate(instance_names(platform)):
            lat, lon = route[0].lat, route[0].lon
            if index and platform.spacing_km:
                lat, lon = destination(
                    lat, lon, platform.spacing_bearing_deg, index * platform.spacing_km
                )
            points.append((platform.side, name, lat, lon))
    return points


def _cross_pairs(
    points: list[tuple[str, str, float, float]]
) -> list[tuple[float, float]]:
    """跨阵营平台两两之间的 (距离, 方位)。"""
    pairs: list[tuple[float, float]] = []
    for index, first in enumerate(points):
        for second in points[index + 1 :]:
            if first[0] == second[0]:
                continue
            pairs.append(
                (
                    _point_distance(first[2], first[3], second[2], second[3]),
                    _point_bearing(first[2], first[3], second[2], second[3]),
                )
            )
    return pairs


def _geometry_checks(requirement: str, laydown: Laydown, routes: dict) -> list[dict]:
    """对照需求里的相对关系，检查部署出来的几何是否成立。

    这段是“像不像”的分水岭：需求写“东北 100 公里”，部署却把两个平台放在
    同一个点上，事件再多也不算符合要求。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。
        routes: 已换算成绝对坐标的航路表。

    Returns:
        检查项列表；需求没写几何关系时不产生检查项。
    """
    checks: list[dict] = []
    pairs = _cross_pairs(_instance_points(laydown, routes))
    nearest_pair = min(pairs, key=lambda item: item[0]) if pairs else None
    # 敌对平台重叠在一个点在任何想定里都不是本意，与需求怎么写无关
    if nearest_pair:
        checks.append(
            _check(
                "初始间距",
                nearest_pair[0] >= 0.5,
                f"跨阵营最近 {nearest_pair[0]:.1f} km"
                + ("，已重叠" if nearest_pair[0] < 0.5 else ""),
            )
        )

    targets = _separation_targets(requirement)
    if targets:
        if not pairs:
            checks.append(_check("需求间距", False, "需求给了相对距离，但没有跨阵营平台对"))
        else:
            missing = [
                f"{distance:g} km"
                for distance, _ in targets
                if not any(abs(actual - distance) <= 0.25 * distance for actual, _ in pairs)
            ]
            checks.append(
                _check(
                    "需求间距",
                    not missing,
                    f"需求 {'、'.join(missing)}，实际最近 {nearest_pair[0]:.0f} km"
                    if missing
                    else f"最近一对 {nearest_pair[0]:.0f} km，与需求一致",
                )
            )
        directional = [item for item in targets if item[1] is not None]
        if directional and pairs:
            wrong = [
                f"{int(bearing)}°/{distance:g} km"
                for distance, bearing in directional
                if not any(
                    abs(actual - distance) <= 0.3 * distance
                    and _angle_diff(actual_bearing, bearing) <= 30
                    for actual, actual_bearing in pairs
                )
            ]
            checks.append(
                _check(
                    "需求方位",
                    not wrong,
                    f"方位不符：{'、'.join(wrong)}"
                    if wrong
                    else "方位与距离都落在需求范围内",
                )
            )

    grouped = [platform for platform in laydown.platforms if platform.count > 1]
    if grouped:
        want, want_side = _formation_target(requirement)
        problems: list[str] = []
        for platform in grouped:
            if platform.spacing_km <= 0:
                problems.append(f"{platform.name} 未展开（间距 0）")
            elif (
                want
                and (want_side is None or platform.side == want_side)
                and abs(platform.spacing_km - want) > 0.4 * want
            ):
                problems.append(
                    f"{platform.name} 间距 {platform.spacing_km:g} km ≠ 需求 {want:g} km"
                )
        checks.append(
            _check(
                "编队间距",
                not problems,
                "；".join(problems)
                if problems
                else f"同型平台已按 {', '.join(f'{p.spacing_km:g} km' for p in grouped)} 展开",
            )
        )
    return checks


def _equipment_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """检查装备是否与平台域相容、是否超出需求。

    域约束是物理常识（潜艇不挂雷达），伪造成本低但一眼假；"需求未提及"
    只覆盖会改变场景性质的武器与电子战装备，radar/comm 按机型常识放行。
    """
    checks: list[dict] = []

    violations = [
        f"{platform.name}（{platform.domain}）{reason}"
        for platform in laydown.platforms
        for item, reason in DOMAIN_FORBIDDEN.get(platform.domain, {}).items()
        if item in platform.equipment
    ]
    checks.append(
        _check(
            "装备适配",
            not violations,
            "；".join(violations) if violations else "装备与平台域相容",
        )
    )

    invented = [
        f"{platform.name} 挂了 {item}"
        for platform in laydown.platforms
        for item in platform.equipment
        if item in EQUIPMENT_TERMS
        and not any(word in requirement for word in EQUIPMENT_TERMS[item])
    ]
    if invented:
        checks.append(_check("装备超出需求", False, "；".join(invented)))

    # 否定语义的验收：用户说“不携带 X”时，工程里就不能出现 X。
    # 角色补齐与火力补齐都会把装备加回来，只有这里能证明裁剪真的生效了。
    # 口径与 `_apply_negations` 一致：否定按阵营生效，别把对方的装备也判掉
    rules = _negation_rules(requirement)
    if rules:
        all_negated = set().union(*(rule[1] for rule in rules))
        leftovers = [
            f"{platform.name} 仍带 {item}"
            for platform in laydown.platforms
            for item in platform.equipment
            if item
            in set().union(
                *(
                    rule[1]
                    for rule in rules
                    if rule[0] is None or rule[0] == platform.side
                )
            )
        ]
        checks.append(
            _check(
                "否定装备",
                not leftovers,
                "；".join(leftovers)
                if leftovers
                else f"需求否定的 {'、'.join(sorted(all_negated))} 均已移除",
            )
        )
    return checks


def _effect_checks(requirement: str, laydown: Laydown, evidence: dict) -> list[dict]:
    """检查需求要求的“效果”而不只是“有没有事件”。

    有干扰机、需求也要求压制时，只数 JAMMING_ATTEMPT 会放过功率不足的空转：
    干扰事件刷满屏但 J/S 很低，雷达照样探测。这里用 J/S 阈值卡一道。
    """
    has_jammer = any(
        laydown.has_equipment(side, "jammer") for side in laydown.sides
    )
    # 只对“压制”提阈值要求：需求只说“有干扰机”时，干扰是否奏效不是验收目标；
    # 单阵营场景没有对端，更不该要求压出 J/S
    if not has_jammer or "压制" not in requirement or len(laydown.sides) < 2:
        return []
    js = evidence.get("max_jammer_js_db") or 0.0
    return [
        _check(
            "干扰压制",
            js >= JAMMER_JS_THRESHOLD_DB,
            f"最大 J/S {js:g} dB（阈值 {JAMMER_JS_THRESHOLD_DB:g} dB）",
        )
    ]


def _behavior_checks(
    fragment: str, main_text: str, evidence: dict, requirement: str
) -> list[dict]:
    """检查行为片段是否落到了真实平台、并且真的产生了需求要求的事件。

    片段语法合法不等于生效：模型的 `edit platform` 可能指向不存在的实例，
    也可能写了 `Fire` 但条件永远不满足。只有需求明确要求开火/干扰时才判
    对应事件，否则模型多写一个不触发的 `Fire(` 不该让整轮失败。
    """
    checks: list[dict] = []
    instances = set(
        re.findall(r"(?mi)^\s*platform\s+([A-Za-z_][A-Za-z0-9_]*)\s", main_text)
    )
    edited = sorted({match.group(1) for match in EDIT_PLATFORM_RE.finditer(fragment)})
    if edited:
        missing = [name for name in edited if name not in instances]
        checks.append(
            _check(
                "行为目标",
                not missing,
                f"工程里没有 {'、'.join(missing)}" if missing else f"编辑了 {'、'.join(edited)}",
            )
        )
    if "Fire(" in fragment and any(
        word in requirement for word in ("发射", "开火", "攻击", "打击", "交战")
    ):
        fires = evidence.get("fires") or 0
        checks.append(
            _check("行为开火", fires > 0, f"片段要求开火，实际发射 {fires} 次")
        )
    if "StartJamming(" in fragment and any(
        word in requirement for word in ("干扰", "压制")
    ):
        jammings = evidence.get("jammings") or 0
        checks.append(
            _check("行为干扰", jammings > 0, f"片段要求干扰，实际 {jammings} 次")
        )
    return checks


def _break_anchor_cycles(laydown: Laydown, requirement: str) -> None:
    """打破“双方互相当锚点”的循环引用。

    需求写“红方 X 在 34 度北 119 度东，蓝方 Y 在正东 280 公里外”时，模型
    常把两台平台都写成 relative、anchor 互相指向，结果谁都解析不出坐标，
    重试也未必改对。需求里的绝对坐标已经指定了主体方，直接让该方落地、
    保留另一方的 relative，几何关系就闭合了。

    只在需求给了绝对坐标、且坐标所属阵营确实是环中一方时才动手；其余
    情况留给重试，避免猜错谁该绝对定位。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    match = SPACE_POINT_RE.search(requirement) or SPACE_POINT_CJK_RE.search(requirement)
    if not match:
        return
    side = _side_before(requirement, match.start())
    if not side:
        return
    lat, lon = float(match.group(1)), float(match.group(2))
    by_name = {platform.name: platform for platform in laydown.platforms}
    for platform in laydown.platforms:
        relative = platform.relative
        if not relative or platform.side != side:
            continue
        other = by_name.get(relative.anchor)
        if not other or other.side == side:
            continue
        if not other.relative or other.relative.anchor != platform.name:
            continue
        # 主体方用需求坐标落地；它原来的 route 若是模型抄的锚点坐标，一并覆盖
        platform.relative = None
        platform.route = [Waypoint(lat=lat, lon=lon)]
        laydown.auto_notes.append(
            f"{platform.name} 与 {other.name} 互为相对锚点，"
            f"{platform.name} 按需求坐标 {lat:g}N/{lon:g}E 定位"
        )


# 机型级数量：“2 架歼-20”“1 艘 054A”。角色级写法由 `_ROLE_COUNT_PATTERNS` 负责
def _model_alias_pattern(alias: str) -> str:
    """机型别名的匹配式：中文直接匹配，英文按词边界（F-35 不能命中 F-35A 之外的名字）。

    Args:
        alias: 机型别名。

    Returns:
        正则片段。
    """
    escaped = re.escape(alias)
    if alias.isascii():
        return rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    return escaped


# 机型级数量：“2 架歼-20”“2 架 F-35A”。英文别名必须带词边界，否则
# “F-35”会把“F-35A”也命中一次，两架被数成四架
_MODEL_COUNT_PATTERNS = tuple(
    (
        model,
        re.compile(
            rf"(\d+|[一二两三四五六七八九十])\s*{PLATFORM_CLASSIFIERS}\s*"
            + _model_alias_pattern(alias),
            # 别名表是小写，需求里常写 “F-35A”；中文别名不受大小写影响
            re.IGNORECASE,
        ),
    )
    for model in MODELS
    for alias in model.aliases
)


def _declared_units(requirement: str) -> list[tuple[str, str, str | None, int]]:
    """需求点名的平台单元：(阵营, 角色, 机型或 None, 数量)。

    两级粒度：先认“N 架<型号>”，再用角色级计数扣掉已被型号覆盖的部分，
    剩下的才是“N 架<角色>”。这样“2 架歼-20 和 2 架歼-16”不会被再读成
    “4 架战斗机”，也不会漏掉型号。

    Args:
        requirement: 用户原始需求。

    Returns:
        按出现顺序排列的平台单元；没有可确定项时为空。
    """
    hits: list[tuple[int, int, str, str, str | None, int]] = []
    for model, pattern in _MODEL_COUNT_PATTERNS:
        for match in pattern.finditer(requirement):
            lead = requirement[max(0, match.start() - 3) : match.start()]
            if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                continue
            side = _side_before(requirement, match.start())
            if not side:
                continue
            raw = match.group(1)
            value = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)
            if not value:
                continue
            hits.append(
                (match.start(), match.end(), side, model.role, model.key, value)
            )
    # 同一型号的多个别名（“歼-10C”与“歼-10”）会命中同一段文字，长的留下
    kept: list[tuple[int, int, str, str, str | None, int]] = []
    for item in hits:
        covered = any(
            other[2] == item[2]
            and other[4] == item[4]
            and other[0] <= item[0]
            and other[1] >= item[1]
            and (other[0] < item[0] or other[1] > item[1])
            for other in hits
        )
        if not covered:
            kept.append(item)
    kept.sort()
    units: list[tuple[str, str, str | None, int]] = [
        (side, role, model, count) for _, _, side, role, model, count in kept
    ]
    # 角色级：扣掉型号覆盖掉的数量，剩下的才是没点名型号的那部分
    covered_counts: dict[tuple[str, str], int] = {}
    for side, role, _, count in units:
        covered_counts[(side, role)] = covered_counts.get((side, role), 0) + count
    for (side, role), total in _declared_role_counts(requirement).items():
        remainder = total - covered_counts.get((side, role), 0)
        if remainder > 0:
            units.append((side, role, None, remainder))
    return units


def _role_of_platform(platform: PlatformSpec) -> Role | None:
    """平台角色：显式字段优先，其次按平台名猜。"""
    return role_by_key(platform.role) or role_by_name(platform.name)


def _add_declared_platform(
    laydown: Laydown,
    side: str,
    role: Role,
    model_key: str | None,
    count: int,
    reference: PlatformSpec | None,
    requirement: str = "",
) -> PlatformSpec:
    """按需求补一台模型漏掉的平台，位置对齐同方参考平台。

    每补一台沿正东错开 2 km：两台声明用同一个坐标会完全重叠，而
    `_separate_coincident` 只分离敌对平台，同方的重叠不会被发现。

    Args:
        laydown: 部署结构，就地修改。
        side: 阵营。
        role: 角色。
        model_key: 机型 key；None 表示只到角色。
        count: 实例数。
        reference: 位置参考平台；None 时用需求里的绝对坐标。
        requirement: 用户原始需求，用于取绝对坐标。

    Returns:
        新建的平台声明。
    """
    base = f"{side}_{model_key or role.key}"
    name = base
    index = 2
    existing = {platform.name for platform in laydown.platforms}
    # 名字不能以“_数字”结尾：`strip_duplicate_index` 会把 count>1 的
    # `red_fighter_2` 再剥成 `red_fighter`，等于自己造出一个重名
    while name in existing:
        name = f"{base}_unit{index}"
        index += 1
    route: list[Waypoint] = []
    if reference is not None and reference.route:
        route = [point.model_copy() for point in reference.route]
    else:
        match = DECLARED_POINT_RE.search(requirement or laydown.scenario)
        if match:
            lat = float(match.group(1)) * (1.0 if match.group(2) == "北" else -1.0)
            lon = float(match.group(3)) * (1.0 if match.group(4) == "东" else -1.0)
            route = [Waypoint(lat=lat, lon=lon)]
    # 同角色已有几台就错开几档，至少错开一档：同方重叠不会被自动分离
    offset = 2.0 * max(
        1,
        sum(
            1
            for platform in laydown.platforms
            if platform.side == side and _role_of_platform(platform) is role
        ),
    )
    if route and offset:
        lat, lon = destination(route[0].lat, route[0].lon, 90.0, offset)
        delta_lat = lat - route[0].lat
        delta_lon = lon - route[0].lon
        for point in route:
            point.lat += delta_lat
            point.lon += delta_lon
    platform = PlatformSpec(
        name=name,
        side=side,
        role=role.key,
        domain=role.domain,
        model=model_key,
        count=count,
        route=route,
    )
    laydown.platforms.append(platform)
    laydown.auto_notes.append(
        f"需求点名 {count} 个{model_key or role.label}，模型未输出，已按需求补一台 {name}"
    )
    return platform


def _complete_declared_units(laydown: Laydown, requirement: str) -> None:
    """把需求点名、但模型漏掉或并掉的平台确定性补出来。

    7B 有两种稳定失败：把“2 架歼-20 + 2 架歼-16”并成一条 count=4 的声明、
    把“雷达站和电子战飞机”并成一台。两种情况数量都对不上，语义检查只会
    报“需求列出 6 个平台，只解析出 4 个”然后重试——而它每一轮都并，重试
    永远改不动。

    这里按需求原文补：有型号的先占已有声明（必要时拆一条出来），没有可用
    声明就新建。只有需求写明“N 架 + 型号/角色”且该单元确实缺失时才动，
    编制展开的车辆不参与（数量由营×连×每连定死）。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    units = _declared_units(requirement)
    if not units:
        return
    for side, role_key, model_key, count in units:
        role = role_by_key(role_key)
        if role is None or count <= 0:
            continue
        members = [
            platform
            for platform in laydown.platforms
            if platform.side == side and _role_of_platform(platform) is role
        ]
        # 编制展开的平台数量由编成决定，补一台就会把营×连×每连算错
        if any(platform.org_per_unit for platform in members):
            continue
        # 同一（阵营, 角色）有几个型号单元：只有一个单元时“多出来的实例”
        # 只是模型给多了，按需求夹掉即可，不能拆出一台没人认领的平台
        same_role_units = sum(
            1 for item in units if item[0] == side and item[1] == role_key
        )
        if model_key:
            # 模型自己给合并的声明贴了一个型号、数量却是总数时，先按需求拆开：
            # “4 架都算歼-20”会让另一个型号凭空消失，数量也对不上
            over = next(
                (
                    platform
                    for platform in members
                    if platform.model == model_key and platform.count > count
                ),
                None,
            )
            if over is not None and same_role_units <= 1:
                over.count = count
                laydown.auto_notes.append(
                    f"{over.name} 需求 {count} 个{model_key}，多出的实例按需求夹掉"
                )
                continue
            if over is not None:
                spare = over.count - count
                over.count = count
                _add_declared_platform(
                    laydown, side, role, None, spare, over, requirement
                )
                laydown.auto_notes.append(
                    f"{over.name} 声明了 {count + spare} 个{model_key}，"
                    f"按需求拆出 {spare} 个未指定型号"
                )
                continue
            if any(platform.model == model_key for platform in members):
                continue
            # 拆一条：把多出来的实例留给下一个型号
            split = next(
                (
                    platform
                    for platform in members
                    if not platform.model and platform.count > count
                ),
                None,
            )
            if split is not None and same_role_units <= 1:
                split.count = count
                split.model = model_key
                laydown.auto_notes.append(
                    f"{split.name} 需求 {count} 个{model_key}，多出的实例按需求夹掉"
                )
                continue
            if split is not None:
                spare = split.count - count
                split.count = count
                split.model = model_key
                _add_declared_platform(
                    laydown, side, role, None, spare, split, requirement
                )
                laydown.auto_notes.append(
                    f"{split.name} 一条声明合并了多个型号，按需求拆为 "
                    f"{count} 个{model_key} + {spare} 个未指定型号"
                )
                continue
            plain = next(
                (
                    platform
                    for platform in members
                    if not platform.model and platform.count == count
                ),
                None,
            )
            if plain is not None:
                plain.model = model_key
                laydown.auto_notes.append(
                    f"{plain.name} 按需求标注型号 {model_key}"
                )
                continue
            _add_declared_platform(
                laydown,
                side,
                role,
                model_key,
                count,
                members[0] if members else None,
                requirement,
            )
            continue
        # 只到角色：已经有这个角色的声明时，数量由 `_apply_declared_counts` 负责
        if members:
            continue
        peers = laydown.of_side(side)
        _add_declared_platform(
            laydown, side, role, None, count, peers[0] if peers else None, requirement
        )


def _upgrade_declared_roles(laydown: Laydown, requirement: str) -> None:
    """需求点名具体角色时，把只写了上位角色的平台升级过去。

    “侦察卫星”是“卫星”的具体化（`satellite.covers` 里就有 `recon_satellite`）。
    模型常只写 `role: satellite`，随后被语义检查判“需求提到侦察卫星但没有
    对应 role”——它每轮都这么写，重试三轮也过不去。需求既然点名了具体角色，
    就按需求升级，前提是该角色还没有平台认领、且上位角色只有一台候选。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    declared = {
        role.key
        for platform in laydown.platforms
        if (role := role_by_key(platform.role) or role_by_name(platform.name))
    }
    for role in ROLES:
        if role.key in declared or not role_mentioned(requirement, role):
            continue
        # 上位角色：它的 covers 里含这个具体角色（“卫星”被“侦察卫星”覆盖）
        parents = [
            other for other in ROLES if other.key in declared and role.key in other.covers
        ]
        if len(parents) != 1:
            continue
        candidates = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name))
            is parents[0]
        ]
        if len(candidates) != 1:
            continue
        candidates[0].role = role.key
        declared.discard(parents[0].key)
        declared.add(role.key)
        laydown.auto_notes.append(
            f"{candidates[0].name} 需求点名{role.label}，角色由 {parents[0].label} 升级"
        )


def _normalize_anchors(laydown: Laydown) -> None:
    """锚点名对不上任何平台时，按角色在唯一候选里重绑。

    `Laydown` 的模型校验器只处理“锚点带实例序号”（`red_destroyer_1` →
    `red_destroyer`）。但模型也会凭空造锚点名：`red_destroyer_1` 而声明的
    平台叫 `red_ship_a`，去序号后依然对不上，语义检查判“锚点不存在”，重试
    三轮都从同一个错名字开始，永远改不对。

    这里只做一件保守的事：锚点名能认出兵种/角色、而该角色在全场景只有一台
    平台时，认定它就是锚点。多于一台就不猜，留给重试。

    Args:
        laydown: 部署结构，就地修改。
    """
    names = {platform.name for platform in laydown.platforms}
    for platform in laydown.platforms:
        relative = platform.relative
        if not relative or relative.anchor in names:
            continue
        role = role_by_name(relative.anchor)
        if role is None:
            continue
        candidates = [
            other
            for other in laydown.platforms
            if other is not platform
            and (role_by_key(other.role) or role_by_name(other.name)) is role
        ]
        if len(candidates) != 1:
            continue
        relative.anchor = candidates[0].name
        laydown.auto_notes.append(
            f"{platform.name} 的 relative.anchor「{role.label}」重绑到唯一候选 "
            f"{candidates[0].name}"
        )


def _order_by_anchors(laydown: Laydown) -> str:
    """按 `relative.anchor` 依赖重排平台，让锚点先于引用者出现。

    模型经常把红方发射车写在前、被参照的蓝方目标写在后，而相对部署要靠
    前文的锚点取坐标。书写顺序不是需求语义，为此判失败会让同一条需求
    时好时坏；这里做稳定拓扑重排，只有锚点确实不存在或存在循环引用时
    才报错。

    Args:
        laydown: 部署结构，就地重排。

    Returns:
        错误描述；重排成功（含无需重排）时为空字符串。
    """
    if not any(platform.relative for platform in laydown.platforms):
        return ""
    placed: set[str] = set()
    ordered: list[PlatformSpec] = []
    remaining = list(laydown.platforms)
    while remaining:
        ready = [
            platform
            for platform in remaining
            if not platform.relative or platform.relative.anchor in placed
        ]
        if not ready:
            # 剩下的都卡在未满足的锚点上：要么锚点名字不存在，要么成环
            stuck = remaining[0]
            anchor = stuck.relative.anchor if stuck.relative else ""
            return (
                f"{stuck.name} 的 relative.anchor「{anchor}」"
                "不在它之前声明的平台里"
            )
        for platform in ready:
            placed.add(platform.name)
            ordered.append(platform)
        remaining = [item for item in remaining if item.name not in placed]
    if [item.name for item in ordered] != [item.name for item in laydown.platforms]:
        laydown.platforms = ordered
        laydown.auto_notes.append("按 relative.anchor 依赖重排平台顺序")
    return ""


def _semantic_problem(laydown: Laydown, requirement: str) -> str:
    """检查解析结果是否漏了需求里点名的阵营或平台。

    7B 常把“蓝方在同一空域接近”这类描述整段丢掉，只输出红方平台。
    结构本身合法，但兵力残缺，必须在重试阶段就发现。

    Args:
        laydown: 解析出的部署态。
        requirement: 用户原始需求。

    Returns:
        问题描述；没有问题时为空字符串。
    """
    for side, word in SIDE_WORDS.items():
        if word in requirement and not laydown.of_side(side):
            return f"需求提到{word}，但 platforms 里没有任何 {side} 平台"
    if not laydown.platforms:
        return "platforms 为空，至少要为需求里提到的每一方输出一个平台"
    names = [platform.name for platform in laydown.platforms]
    duplicated = {name for name in names if names.count(name) > 1}
    if duplicated:
        return (
            f"平台名重复：{'、'.join(sorted(duplicated))}；"
            "同型多平台请用一个对象配 count，不要重复声明"
        )
    # 相对部署的锚点必须在前文声明过，否则渲染时拿不到坐标
    declared: set[str] = set()
    for platform in laydown.platforms:
        relative = platform.relative
        if relative and relative.anchor not in declared:
            return (
                f"{platform.name} 的 relative.anchor「{relative.anchor}」"
                "不在它之前声明的平台里"
            )
        declared.add(platform.name)
    # 0,0 是几内亚湾，不是任何需求会指定的位置，出现即是占位符没替换
    for platform in laydown.platforms:
        route = platform.route
        if platform.relative or not route:
            continue
        if abs(route[0].lat) < 1e-9 and abs(route[0].lon) < 1e-9:
            return (
                f"{platform.name} 没有 relative 却把坐标写成 0,0；"
                "请填需求给出的经纬度，或任务区附近的合理坐标"
            )
    # 需求并列列出的平台被合并时（雷达站 + 干扰机写成一台），重试要求拆开
    hint = _platform_count_hint(requirement)
    actual = sum(total_instances(platform) for platform in laydown.platforms)
    if hint and actual < hint:
        return (
            f"需求列出 {hint} 个平台，只解析出 {actual} 个；"
            "并列的平台（如雷达站与干扰机）要各自输出，不要合并"
        )
    # 火力不在这里拦：需求要求导弹时由 _apply_fire_equipment 确定性补齐
    # 需求点名的机型至少要有一个平台认领，否则“反潜机”会被静默丢掉
    effective = {
        role.key
        for platform in laydown.platforms
        if (role := role_by_key(platform.role) or role_by_name(platform.name))
    }
    # 具体角色可以顶替上位角色：写了“侦察卫星”就不必再有一条“卫星”
    for role in ROLES:
        if any(key in effective for key in role.covers):
            effective.add(role.key)
    missing_roles = [
        role
        for role in REQUIRED_ROLE_WORDS
        if role_mentioned(requirement, role) and role.key not in effective
    ]
    if missing_roles:
        keys = "、".join(role.key for role in missing_roles)
        labels = "、".join(role.label for role in missing_roles)
        return f"需求提到{labels}，但没有平台声明对应 role（应写 {keys}）"
    # 机型同理：需求写“歼-20”却没有任何平台填 model=j20，渲染出来只是通用战斗机，
    # 雷达特征与包线全丢——这种“看起来生成了、实则没对上型号”的情况要早退
    declared_models = {platform.model for platform in laydown.platforms if platform.model}
    missing_models = [
        model for model in MODELS
        if model_mentioned(requirement, model) and model.key not in declared_models
    ]
    if missing_models:
        labels = "、".join(model.label for model in missing_models)
        keys = "、".join(model.key for model in missing_models)
        return (
            f"需求点名{labels}，但没有平台的 model 是 {keys}；"
            "点名的机型要填到对应平台的 model 字段"
        )
    return ""


DEFAULT_SEPARATION_KM = 40.0


def _separate_coincident(laydown: Laydown, requirement: str) -> None:
    """需求没写几何关系时，把叠在一起的敌对平台按默认间隔摆开。

    模型遇到“双方在同一空域”这类描述经常给两边同一个坐标，结果镜头里
    只有一个点，探测与通信也全部失真。需求既然没规定距离，就按固定默认
    值沿正东分开，并记进 `auto_notes`，报告里可以看到这次归一化。

    Args:
        laydown: 部署结构，就地修改航路。
        requirement: 用户原始需求，给了几何关系时不做归一化。
    """
    if _separation_targets(requirement):
        return
    placed = resolve_routes(laydown)
    for index, platform in enumerate(laydown.platforms):
        if platform.relative or platform.domain == "space":
            continue
        for other in laydown.platforms[:index]:
            if platform.side == other.side or other.domain == "space":
                continue
            route = placed.get(platform.name) or []
            anchor_route = placed.get(other.name) or []
            if not route or not anchor_route:
                continue
            if (
                _point_distance(
                    route[0].lat,
                    route[0].lon,
                    anchor_route[0].lat,
                    anchor_route[0].lon,
                )
                >= 0.5
            ):
                continue
            for point in route:
                point.lat, point.lon = destination(
                    point.lat, point.lon, 90.0, DEFAULT_SEPARATION_KM
                )
            placed[platform.name] = route
            laydown.auto_notes.append(
                f"{platform.name} 与 {other.name} 初始重合，"
                f"已按 {DEFAULT_SEPARATION_KM:g} km 默认间隔分开"
            )


# 重建航路时的航段长度：只要方向对，长度够 AFSIM 算出速度矢量即可
HEADING_RUN_KM = 50.0
# 需求里的相对运动描述 → 双方航向关系（迎面=对飞、追击=同向、撤离=背离）
HEADING_RELATIONS = (
    ("迎面", "opposite"),
    ("对飞", "opposite"),
    ("相向", "opposite"),
    # “从 N 公里外接近/逼近/来袭”也是迎面：漏了这三个词，目标会按模型给的
    # 航路一路飞远，导弹发射了也只能追尾
    ("接近", "opposite"),
    ("逼近", "opposite"),
    ("来袭", "opposite"),
    ("追击", "same"),
    ("尾追", "same"),
    ("同向", "same"),
    ("背向", "diverge"),
    ("撤离", "diverge"),
)


def _apply_models(laydown: Laydown, requirement: str) -> None:
    """按机型补角色、域、固有传感器与飞行包线。

    机型是比角色更具体的一层：需求写“歼-20”时，角色“战斗机”只能给出
    5000–13000 m 的通用包线，而歼-20 的升限是 18000 m；雷达特征与对 1 m²
    目标的探测距离更是角色完全给不出的。这一层必须在 `_apply_roles` **之前**
    跑，让角色从机型反推，而不是反过来覆盖机型。

    **需求没点名型号就一律不认**：7B 看到“无人机”会顺手填 `wl2`，等于给一条
    普通需求悄悄套上翼龙-2 的雷达特征与包线，实测能把一个通过的想定改成不通
    过。型号是需求侧的事实，只能由需求给出。

    key 不认识时按平台名兜底（`red_j20_1` → 歼-20）；都认不出就把未知 key
    丢掉并留痕，避免渲染层拿一个查不到的型号去拼类型名。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求，用于确认型号确实是用户点名的。
    """
    for platform in laydown.platforms:
        model = model_by_key(platform.model) or model_by_name(platform.name)
        if model is None:
            if platform.model:
                laydown.auto_notes.append(
                    f"{platform.name} 的机型「{platform.model}」不在机型目录里，已忽略"
                )
                platform.model = None
            continue
        if not model_mentioned(requirement, model):
            laydown.auto_notes.append(
                f"{platform.name} 指向{model.label}，但需求未点名型号，按类别处理"
            )
            platform.model = None
            continue
        platform.model = model.key
        if platform.role != model.role:
            laydown.auto_notes.append(
                f"{platform.name} 机型为{model.label}，role 由 "
                f"{platform.role or '空'} 纠正为 {model.role}"
            )
            platform.role = model.role
        role = role_by_key(model.role)
        if role and platform.domain != role.domain:
            laydown.auto_notes.append(
                f"{platform.name} 机型为{model.label}，域由 "
                f"{platform.domain} 纠正为 {role.domain}"
            )
            platform.domain = role.domain
        for item in model.equipment:
            if item not in platform.equipment:
                platform.equipment.append(item)
                laydown.auto_notes.append(
                    f"{platform.name} 机型为{model.label}，补齐 {item}"
                )
        if not platform.route:
            continue
        point = platform.route[0]
        if model.alt_m:
            low_alt, high_alt = model.alt_m
            clamped_alt = min(max(point.alt_m, low_alt), high_alt)
            if clamped_alt != point.alt_m:
                laydown.auto_notes.append(
                    f"{platform.name} 高度 {point.alt_m:g} m 超出{model.label}包线，"
                    f"夹到 {clamped_alt:g} m"
                )
                point.alt_m = clamped_alt
        if model.speed_kts and point.speed_kts is not None:
            low_speed, high_speed = model.speed_kts
            clamped_speed = min(max(point.speed_kts, low_speed), high_speed)
            if clamped_speed != point.speed_kts:
                laydown.auto_notes.append(
                    f"{platform.name} 速度 {point.speed_kts:g} kt 超出{model.label}包线，"
                    f"夹到 {clamped_speed:g} kt"
                )
                point.speed_kts = clamped_speed


def _organization_plans(requirement: str) -> list[OrgPlan]:
    """需求里的编成计划（阵营 + 兵种 + 营/连/每连数量）。

    独立成函数是为了让数量核对、能力边界与归一化三处用同一份口径——三处
    各写一套正则，迟早出现“边界放行但数量按错的基数核对”的分裂。

    Args:
        requirement: 用户原始需求。

    Returns:
        编成计划列表；没有可识别编成时为空。
    """
    return plan_organizations(requirement, _side_before)


def _apply_organization(laydown: Laydown, requirement: str) -> None:
    """按需求里的编成覆写平台数量，并记下“每连几辆”。

    “1 个装甲营下辖 3 个坦克连，每连 3 辆”一共 9 辆，而模型通常只写
    `count: 3`（把连数当车数）。这里用确定性解析的结果覆盖总数，同时记下
    连级结构，供渲染层生成 `command_chain`。

    同一（阵营, 兵种）出现多个平台声明时逐个吸收到第一个：编成已经把总数
    定死，多出来的声明只会让数量对不上。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    plans = _organization_plans(requirement)
    if not plans:
        return
    for plan in plans:
        role = role_by_key(plan.role_key)
        if role is None:
            continue
        matches = [
            platform
            for platform in laydown.platforms
            if platform.side == plan.side
            and platform.domain != "space"
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if matches:
            target = matches[0]
            for extra in matches[1:]:
                laydown.auto_notes.append(
                    f"{extra.name} 与 {target.name} 同属{plan.branch}编制，合并计入 {plan.total} 辆"
                )
                laydown.platforms.remove(extra)
        else:
            # 需求明确写了几营几连，模型一个平台都没给时按编成补一个
            target = PlatformSpec(
                name=f"{plan.side}_{plan.role_key}",
                side=plan.side,
                role=plan.role_key,
                domain=role.domain,
                count=plan.total,
            )
            laydown.platforms.append(target)
            laydown.auto_notes.append(
                f"模型未声明{plan.branch}编制，按需求补出 {plan.total} 辆"
            )
        if target.count != plan.total:
            laydown.auto_notes.append(
                f"{target.name} 按编制取 {plan.total} 辆（{plan.detail()}，模型给 {target.count}）"
            )
            target.count = plan.total
        if target.role != plan.role_key:
            laydown.auto_notes.append(
                f"{target.name} 角色按编制取 {plan.role_key}（模型给 {target.role or '空'}）"
            )
            target.role = plan.role_key
        target.org_unit = plan.branch
        target.org_companies = plan.companies if plan.battalions else 0
        target.org_battalions = plan.battalions_per_brigade
        target.org_per_unit = plan.per_company


def _allocate_declared(total: int, weights: list[int]) -> list[int]:
    """把总数按现有声明比例分到多条同型声明上，保证相加正好等于总数。

    按比例取整后会有零头，用最大余数法补齐/回收；每项至少 1，否则会出现
    `count=0` 的非法平台。

    Args:
        total: 需求给的总数。
        weights: 各条声明当前的 count。

    Returns:
        与 `weights` 等长的分配结果。
    """
    if not weights:
        return []
    base = sum(weights) or len(weights)
    raw = [total * weight / base for weight in weights]
    shares = [max(1, int(value)) for value in raw]
    while sum(shares) < total:
        index = max(range(len(raw)), key=lambda k: raw[k] - shares[k])
        shares[index] += 1
    while sum(shares) > total:
        candidates = [k for k in range(len(shares)) if shares[k] > 1]
        if not candidates:
            break
        index = max(candidates, key=lambda k: shares[k])
        shares[index] -= 1
    return shares


def _apply_declared_counts(laydown: Laydown, requirement: str) -> None:
    """需求明确写出“N 架/艘/辆 + 角色”时，按需求覆写该（阵营, 角色）的数量。

    模型对数量的偏差有两个方向：把“2 架”写成 4 架（凭空多给），把“4 架”写成
    2 架（漏给）。两种都不该靠“校验失败→重试三轮”解决——需求里的数字是事实，
    直接覆写并留痕，比让 7B 再猜一次可靠。重试只留给“平台根本没解析出来”。

    编成平台（`org_per_unit > 0`）不参与：营×连×每连已经由 `_apply_organization`
    定死，再按“N 架”覆写会把 9 辆改成 3 辆。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    declared = _declared_role_counts(requirement)
    if not declared:
        return
    for (side, role_key), want in sorted(declared.items()):
        role = role_by_key(role_key)
        if role is None or want <= 0:
            continue
        items = [
            platform
            for platform in laydown.platforms
            if platform.side == side
            and platform.domain != "space"
            and platform.org_per_unit == 0
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if not items:
            continue
        actual = sum(platform.count for platform in items)
        if actual == want:
            continue
        label = f"{SIDE_WORDS.get(side, side)}{role.label}"
        if len(items) == 1:
            capped = min(want, MAX_PLATFORM_COUNT)
            laydown.auto_notes.append(
                f"{items[0].name} 数量按需求从 {items[0].count} 改为 {capped}"
                f"（{label} {want} 个）"
            )
            items[0].count = capped
            continue
        if want < len(items):
            # 声明条数已经超过需求总数：只留第一条，其余并入并留痕，避免凭空多出平台
            keeper = items[0]
            for extra in items[1:]:
                laydown.platforms.remove(extra)
                laydown.auto_notes.append(
                    f"{extra.name} 与 {keeper.name} 重复声明，按{label} {want} 个合并"
                )
            keeper.count = want
            continue
        shares = _allocate_declared(want, [platform.count for platform in items])
        for platform, share in zip(items, shares):
            if platform.count != share:
                laydown.auto_notes.append(
                    f"{platform.name} 数量按{label} {want} 个从 {platform.count} 改为 {share}"
                )
                platform.count = share


def _apply_roles(laydown: Laydown) -> None:
    """按角色补齐域、必备装备与高度速度，并把纠偏写进 `auto_notes`。

    模型经常把反潜机写成潜艇、给预警机不挂雷达。角色是需求侧已知的事实，
    这里按 roles.py 的目录确定性纠正，比要求 7B 每次自己判断可靠。

    Args:
        laydown: 部署结构，就地修改。
    """
    for platform in laydown.platforms:
        role = role_by_key(platform.role) or role_by_name(platform.name)
        if not role:
            continue
        platform.role = role.key
        if platform.domain != role.domain:
            laydown.auto_notes.append(
                f"{platform.name} 角色为{role.label}，域由 {platform.domain} 纠正为 {role.domain}"
            )
            platform.domain = role.domain
        for item in role.equipment:
            if item not in platform.equipment:
                platform.equipment.append(item)
                laydown.auto_notes.append(
                    f"{platform.name} 角色为{role.label}，补齐 {item}"
                )
        if not platform.route:
            continue
        point = platform.route[0]
        # 卫星没有飞行包线：高度由 orbit_alt_km 决定，route 的 alt_m/speed 只是
        # 星下点的地面属性，按飞机/舰船包线夹会把 561 km 夹成 0 m
        if platform.domain == "space":
            continue
        # 机型包线比角色包线具体（歼-20 升限 18000 m，fighter 角色只到 13000 m），
        # `_apply_models` 已经按机型夹过一次，这里不能再按角色往回夹
        model = model_by_key(platform.model)
        low_alt, high_alt = role.alt_m
        if not (model and model.alt_m):
            clamped_alt = min(max(point.alt_m, low_alt), high_alt)
            if clamped_alt != point.alt_m:
                laydown.auto_notes.append(
                    f"{platform.name} 高度 {point.alt_m:g} m 超出{role.label}包线，"
                    f"夹到 {clamped_alt:g} m"
                )
                point.alt_m = clamped_alt
        if point.speed_kts is not None and not (model and model.speed_kts):
            low_speed, high_speed = role.speed_kts
            clamped_speed = min(max(point.speed_kts, low_speed), high_speed)
            if clamped_speed != point.speed_kts:
                laydown.auto_notes.append(
                    f"{platform.name} 速度 {point.speed_kts:g} kt 超出{role.label}包线，"
                    f"夹到 {clamped_speed:g} kt"
                )
                point.speed_kts = clamped_speed


# 需求里的“高度 N 公里”与“倾角 N 度”：卫星轨道参数，两种语序都认
SPACE_ALT_AFTER_RE = re.compile(r"(?:轨道)?高度\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")
SPACE_ALT_BEFORE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)\s*(?:轨道)?高度")
SPACE_INCL_RE = re.compile(r"倾角\s*(\d+(?:\.\d+)?)\s*(?:度|°)")
# 星下点：只认“34 度北 119 度东”与“北纬 34 度 东经 119 度”两种写法
SPACE_POINT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*北\s*[，,、\s]*(\d+(?:\.\d+)?)\s*度\s*东"
)
# 绝对坐标子句：含南北/东西四个方向，供按子句给普通平台落位
DECLARED_POINT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*([南北])\s*[，,、\s]*(\d+(?:\.\d+)?)\s*度\s*([东西])"
)
SPACE_POINT_CJK_RE = re.compile(
    r"北纬\s*(\d+(?:\.\d+)?)\s*度\s*[，,、\s]*东经\s*(\d+(?:\.\d+)?)\s*度"
)
# 同步/静止轨道：高度与倾角由轨道力学定死（35786 km、i≈0），需求只能改定点经度
SPACE_GEO_RE = re.compile(r"(地球同步|地球静止|同步轨道|静止轨道|GEO)", re.IGNORECASE)
SPACE_GEO_ALT_KM = 35786.0
# 定点经度：“定点在 110 度东”“定点于 110 度东经上空”。必须带“定点/位于”
# 前缀，否则会把普通星下点的“119 度东”也当成定点经度
SPACE_GEO_LON_RE = re.compile(
    r"(?:定点|固定|定位|位于|在)\s*(?:于)?\s*(\d+(?:\.\d+)?)\s*(?:度|°)\s*"
    r"(东经|西经|东|西)(?:上空|附近|定点)?"
)
# 椭圆轨道：近地点/远地点高度、偏心率，以及“高度 A 到 B 公里”的区间写法
SPACE_PERIGEE_RE = re.compile(r"近地点(?:高度)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")
SPACE_APOGEE_RE = re.compile(r"远地点(?:高度)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")
SPACE_ECC_RE = re.compile(r"偏心率\s*([01](?:\.\d+)?)")
SPACE_ALT_RANGE_RE = re.compile(
    r"高度\s*(\d+(?:\.\d+)?)\s*(?:到|至|~|-|—)\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)
# 两行根数：需求里直接粘两行（第 1 行以 “1 NNNNN” 开头，第 2 行以 “2 NNNNN”）
SPACE_TLE_RE = re.compile(
    r"^\s*(1 [0-9]{5}[A-Z].{20,}|2 [0-9]{5}\s.{20,})\s*$", re.MULTILINE
)
# 单次变轨：时刻与速度增量，两句可以挨着也可以分开写
SPACE_BURN_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:时|时刻)?\s*"
    r"(?:执行|进行|实施|开始|点火)?\s*(?:一次)?变轨"
)
SPACE_BURN_DV_RE = re.compile(
    r"(?:速度增量|Δv|delta[-_ ]?v)\s*(?:为|是|=)?\s*(\d+(?:\.\d+)?)\s*"
    r"(?:米每秒|米/秒|m/s)",
    re.IGNORECASE,
)
# 多颗卫星按经度均布：5 度一条，避免同型多星叠在同一个星下点
SPACE_SPACING_DEG = 5.0


def _fill_missing_positions(laydown: Laydown, requirement: str) -> None:
    """需求只给了一个区域坐标时，把没写位置的非卫星平台落到该坐标。

    模型经常把“红方 1 颗卫星在 34 度北 119 度东上空，蓝方 1 个雷达站在同处”
    写成只给卫星坐标，雷达站直接没有 route——渲染后它没有位置，卫星也就
    没有目标可看，整条想定白跑。需求里只有一个绝对坐标时，缺位置的平台按
    它落位并留痕；有相对关系的平台不动（相对部署由 `relative` 决定）。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    match = SPACE_POINT_RE.search(requirement) or SPACE_POINT_CJK_RE.search(requirement)
    if not match:
        return
    lat, lon = float(match.group(1)), float(match.group(2))
    for platform in laydown.platforms:
        if platform.domain == "space" or platform.route or platform.relative:
            continue
        platform.route = [Waypoint(lat=lat, lon=lon)]
        laydown.auto_notes.append(
            f"{platform.name} 未给位置，按需求区域 {lat:g}N/{lon:g}E 落位"
        )


def _apply_orbits(laydown: Laydown, requirement: str) -> None:
    """把卫星的星下点、轨道参数与变轨落到结构上。

    卫星与飞机/舰船的根本差别是“位置”有两层：星下点在地面，平台本体在
    500 km 以上。这里只负责星下点（route 只留一个点）与几个轨道标量，初速
    由渲染层按活力公式与倾角换算。

    三种轨道来源，优先级从高到低：

    1. **两行根数**：需求里粘了两行 TLE 原文，星下点由根数与历元决定，
       不再接受“某地上空”的坐标（两者只能取一个）；
    2. **同步/静止轨道**：高度 35786 km、倾角 0 由轨道力学定死，需求只能
       改定点经度；
    3. **星下点 + 高度/倾角**：默认圆轨道；给了近地点/远地点或偏心率时
       转成椭圆，近地点速度仍由渲染层用活力公式算。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    tle_pair: list[str] = []
    tle_lines = [line.strip() for line in SPACE_TLE_RE.findall(requirement)]
    for index in range(len(tle_lines) - 1):
        first, second = tle_lines[index], tle_lines[index + 1]
        if first.startswith("1 ") and second.startswith("2 ") and 65 <= len(first) <= 72:
            tle_pair = [first, second]
            break
    geo = bool(SPACE_GEO_RE.search(requirement))
    geo_lon = SPACE_GEO_LON_RE.search(requirement) if geo else None
    alt_match = SPACE_ALT_AFTER_RE.search(requirement) or SPACE_ALT_BEFORE_RE.search(
        requirement
    )
    incl_match = SPACE_INCL_RE.search(requirement)
    point_match = SPACE_POINT_RE.search(requirement) or SPACE_POINT_CJK_RE.search(
        requirement
    )
    # 椭圆的两种写法：近/远地点高度，或“高度 A 到 B 公里”的区间；也可以只给偏心率
    perigee_match = SPACE_PERIGEE_RE.search(requirement)
    apogee_match = SPACE_APOGEE_RE.search(requirement)
    alt_range = SPACE_ALT_RANGE_RE.search(requirement)
    ecc_match = SPACE_ECC_RE.search(requirement)
    want_peri: float | None = None
    want_apo: float | None = None
    if alt_range:
        want_peri, want_apo = sorted(
            (float(alt_range.group(1)), float(alt_range.group(2)))
        )
    elif perigee_match and apogee_match:
        want_peri = float(perigee_match.group(1))
        want_apo = float(apogee_match.group(1))
    want_ecc = float(ecc_match.group(1)) if ecc_match else 0.0
    burn_match = SPACE_BURN_RE.search(requirement)
    burn_dv_match = SPACE_BURN_DV_RE.search(requirement)
    for platform in laydown.platforms:
        if platform.domain != "space":
            continue
        if tle_pair:
            platform.orbit_tle = list(tle_pair)
            # 根数已经定义整条轨道，模型另填的椭圆/变轨参数必须清掉，
            # 否则验收会拿模型编的“远地点 12000 km”去卡一颗 540 km 的星
            platform.orbit_ecc = 0.0
            platform.orbit_apo_alt_km = None
            platform.orbit_burn_sec = None
            platform.orbit_burn_dv_mps = None
            # 倾角直接从第二行第 9–16 列读：不读的话倾角检查会拿默认 90 度
            # 去卡一颗 28 度的哈勃轨道，把正确的根数判成错误
            try:
                platform.orbit_incl_deg = float(tle_pair[1][8:16])
            except ValueError:
                pass
            laydown.auto_notes.append(
                f"{platform.name} 按两行根数部署（{tle_pair[0][2:7].strip()}），"
                f"星下点由根数与历元决定，倾角 {platform.orbit_incl_deg:g} 度"
            )
            continue
        if geo:
            # 同步轨道必须落在赤道面上；定点经度取需求，缺省沿用模型给的点
            lon = (
                float(geo_lon.group(1))
                * (-1 if geo_lon.group(2).startswith("西") else 1)
                if geo_lon
                else (platform.route[0].lon if platform.route else 120.0)
            )
            platform.route = [Waypoint(lat=0.0, lon=lon)]
            laydown.auto_notes.append(
                f"{platform.name} 按地球同步轨道部署，定点 {lon:g}E"
            )
        elif point_match:
            lat, lon = float(point_match.group(1)), float(point_match.group(2))
            point = Waypoint(lat=lat, lon=lon)
            if platform.route:
                old = platform.route[0]
                if abs(old.lat - lat) > 0.01 or abs(old.lon - lon) > 0.01:
                    laydown.auto_notes.append(
                        f"{platform.name} 星下点按需求取 {lat:g}N/{lon:g}E"
                        f"（模型给 {old.lat:g}/{old.lon:g}）"
                    )
            platform.route = [point]
        elif not platform.route:
            # 需求没给坐标时用任务区默认点，并留痕，避免卫星没有初始状态
            platform.route = [Waypoint(lat=30.0, lon=120.0)]
            laydown.auto_notes.append(
                f"{platform.name} 未给星下点坐标，按默认任务区 30N/120E 生成"
            )
        elif len(platform.route) > 1:
            platform.route = platform.route[:1]
            laydown.auto_notes.append(
                f"{platform.name} 是卫星，只保留首个星下点，其余航路点忽略"
            )
        # 轨道参数同样不让模型自己编：需求点名就按需求，没点名就回到默认值
        if geo:
            want_alt, want_incl = SPACE_GEO_ALT_KM, 0.0
        else:
            want_alt = (
                want_peri
                if want_peri is not None
                else float(alt_match.group(1))
                if alt_match
                else DEFAULT_ORBIT_ALT_KM
            )
            want_incl = (
                float(incl_match.group(1)) if incl_match else DEFAULT_ORBIT_INCL_DEG
            )
        if platform.orbit_alt_km != want_alt:
            laydown.auto_notes.append(
                f"{platform.name} 轨道高度取 {want_alt:g} km"
                f"（{'同步轨道' if geo else '需求给定' if alt_match or want_peri else '默认值'}，"
                f"模型给 {platform.orbit_alt_km:g}）"
            )
            platform.orbit_alt_km = want_alt
        if platform.orbit_incl_deg != want_incl:
            laydown.auto_notes.append(
                f"{platform.name} 轨道倾角取 {want_incl:g} 度"
                f"（{'需求给定' if incl_match or geo else '默认值'}，模型给 {platform.orbit_incl_deg:g}）"
            )
            platform.orbit_incl_deg = want_incl
        # 椭圆：偏心率由近/远地点反算（r 用地球半径加高度），
        # 只给偏心率时按近地点高度与该偏心率生成
        if want_apo is not None and want_apo > want_alt:
            platform.orbit_apo_alt_km = want_apo
            platform.orbit_ecc = round(
                (want_apo - want_alt) / (2.0 * EARTH_RADIUS_KM + want_apo + want_alt), 4
            )
            laydown.auto_notes.append(
                f"{platform.name} 椭圆轨道：近地点 {want_alt:g} km、远地点 {want_apo:g} km"
                f"（偏心率 {platform.orbit_ecc:g}）"
            )
        elif want_ecc > 0.0:
            platform.orbit_ecc = want_ecc
            laydown.auto_notes.append(
                f"{platform.name} 椭圆轨道：偏心率 {want_ecc:g}、近地点 {want_alt:g} km"
            )
        # 变轨：只支持一次切向点火，时刻与速度增量都必须写到
        if burn_match and burn_dv_match:
            platform.orbit_burn_sec = float(burn_match.group(1))
            platform.orbit_burn_dv_mps = float(burn_dv_match.group(1))
            laydown.auto_notes.append(
                f"{platform.name} 在 {platform.orbit_burn_sec:g} s 沿速度方向变轨，"
                f"Δv {platform.orbit_burn_dv_mps:g} m/s"
            )
        if platform.count > 1:
            # 同型多星沿经度展开；真实星座是相位差，这里只是一份“不重叠”的近似
            step_km = 111.32 * math.cos(math.radians(platform.route[0].lat)) * SPACE_SPACING_DEG
            platform.spacing_bearing_deg = 90.0
            platform.spacing_km = round(step_km, 3)
            laydown.auto_notes.append(
                f"{platform.name} 共 {platform.count} 颗，按经度 {SPACE_SPACING_DEG:g} 度均布（近似星座）"
            )


def _prune_equipment(laydown: Laydown, requirement: str) -> None:
    """去掉与平台域矛盾、或需求没要求的武器/电子战装备。

    这类装备一旦留下就会改变场景性质（潜艇挂雷达、巡逻舰挂干扰机），
    与其让验收判失败，不如在解析层按事实纠正并留痕。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    for platform in laydown.platforms:
        # v1 的卫星只有固定的对地几何传感器：模型按“侦察机要带雷达”的习惯
        # 补上的 radar/eoir/comm 在这里清掉，否则契约会要求工程里出现雷达块，
        # 而 space 类型根本不渲染这些组件，验收会永远差一项
        if platform.domain == "space":
            if platform.equipment or platform.commander:
                dropped = "、".join(platform.equipment) or "（无）"
                platform.equipment = []
                platform.commander = False
                laydown.auto_notes.append(
                    f"{platform.name} 是卫星，传感器固定为对地几何传感器，已移除 {dropped}"
                )
            continue
        for item, reason in DOMAIN_FORBIDDEN.get(platform.domain, {}).items():
            if item in platform.equipment:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name}（{platform.domain}）{reason}，已移除 {item}"
                )
        for item, terms in EQUIPMENT_TERMS.items():
            if item in platform.equipment and not any(
                word in requirement for word in terms
            ):
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 挂了需求未提及的 {item}，已移除"
                )


# 否定与限定：装备词之前出现这些说法时，语义是“不要”或“只要”
NEGATION_WORDS = ("不携带", "不带", "不挂", "不装", "不配", "不具备", "没有", "不含")
ONLY_WORDS = ("只携带", "只挂", "只装", "仅有", "只有")
# 否定/限定判定用的装备说法。比 EQUIPMENT_TERMS 细：传感器也要能被否定，
# 否则“不携带雷达”会被角色补齐逻辑原样加回来。
NEGATABLE_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("radar", ("雷达",)),
    ("eoir", ("光电", "红外")),
    ("esm", ("电子侦察", "侦察设备", "ESM")),
    ("comm", ("数据链", "通信", "电台")),
    ("jammer", ("干扰机", "干扰吊舱", "干扰设备", "电子战吊舱")),
    ("aam", ("空空导弹",)),
    ("sam", ("地空导弹", "防空导弹")),
    ("atgm", ("反坦克导弹",)),
    ("arm", ("反辐射导弹", "反辐射")),
    ("tbm", ("弹道导弹", "战术弹道导弹")),
    ("rocket", ("火箭炮", "火箭弹")),
    ("mortar", ("迫击炮",)),
    ("spaa", ("高炮", "高射炮")),
    ("gun", ("主炮", "航炮", "机关炮")),
    # 泛指“导弹”：同句没点名具体弹种时按整个导弹族处理
    ("missile", ("导弹",)),
)
MISSILE_FAMILY = frozenset({"aam", "sam", "atgm", "arm", "tbm"})


def _negatable_in(window: str) -> set[str]:
    """一段文字里提到的装备 key；泛指“导弹”时展开成整个导弹族。"""
    found: set[str] = set()
    generic = False
    for item, terms in NEGATABLE_TERMS:
        if not any(term in window for term in terms):
            continue
        if item == "missile":
            generic = True
        else:
            found.add(item)
    # “空空导弹”同时命中“导弹”：具体弹种更精确，不再展开整个导弹族
    if generic and not (found & MISSILE_FAMILY):
        found |= MISSILE_FAMILY
    return found


def _negation_rules(
    requirement: str,
) -> list[tuple[str | None, frozenset[str], frozenset[str]]]:
    """抽出需求里的否定与限定规则，按小句归因到阵营。

    只认“否定词 + 14 字内出现装备词”这一种写法，宁可漏检也不要误伤：
    “不具备反舰能力”没有装备词，不会被当成“不要反舰导弹”。

    Args:
        requirement: 用户原始需求。

    Returns:
        (阵营或 None, 被否定的装备集合, 只保留的装备集合) 列表。
    """
    rules: list[tuple[str | None, frozenset[str], frozenset[str]]] = []
    for start, end in _clause_spans(requirement):
        clause = requirement[start:end]
        negated: set[str] = set()
        only: set[str] = set()
        for markers, bucket in ((NEGATION_WORDS, negated), (ONLY_WORDS, only)):
            for marker in markers:
                pos = clause.find(marker)
                while pos >= 0:
                    window_start = pos + len(marker)
                    bucket |= _negatable_in(clause[window_start : window_start + 14])
                    pos = clause.find(marker, pos + 1)
        if not negated and not only:
            continue
        rules.append((_side_before(requirement, end), frozenset(negated), frozenset(only)))
    return rules


def _negated_items(requirement: str) -> set[str]:
    """整份需求里被明确否定的装备（不区分阵营），供需求侧检查跳过它们。"""
    result: set[str] = set()
    for _, negated, _ in _negation_rules(requirement):
        result |= set(negated)
    return result


def _apply_negations(laydown: Laydown, requirement: str) -> None:
    """按需求里的“不携带 X”“只携带 X”裁剪装备。

    角色补齐是“按角色给满”，否定语义是“用户明确不要”，两者冲突时以用户为准。
    这一步必须放在所有补装备的逻辑之后，否则补回来的装备会把用户的话覆盖掉。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    rules = _negation_rules(requirement)
    if not rules:
        return
    for platform in laydown.platforms:
        applicable = [rule for rule in rules if rule[0] is None or rule[0] == platform.side]
        if not applicable:
            continue
        negated = set().union(*(rule[1] for rule in applicable))
        only = set().union(*(rule[2] for rule in applicable))
        for item in list(platform.equipment):
            if item in negated:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 需求写明不携带 {item}，已从装备中移除"
                )
        if not only:
            continue
        # “只携带 X”只约束火力：传感器与通信是平台能飞能看的基础，不在携带范畴
        for item in list(platform.equipment):
            if item in FIRE_EQUIPMENT and item not in only:
                platform.equipment.remove(item)
                laydown.auto_notes.append(
                    f"{platform.name} 需求限定只携带 {'、'.join(sorted(only))}，"
                    f"已移除 {item}"
                )


def _enemy_bearing(
    laydown: Laydown, platform, start: Waypoint, resolved: dict
) -> float:
    """平台到首个敌方平台初始位置的方位；没有敌方时按正东。"""
    for other in laydown.platforms:
        if other.side == platform.side:
            continue
        other_route = resolved.get(other.name) or []
        if other_route:
            return _point_bearing(
                start.lat, start.lon, other_route[0].lat, other_route[0].lon
            )
    return 90.0


def _clean_routes(laydown: Laydown) -> None:
    """合并重合航路点，并给只有单点的空中平台补一段航路。

    `mission.exe` 遇到连续重合的航路点会直接报
    `Coincident waypoints!` 并拒绝装载；模型给 `route` 时经常第二点照抄第一点。
    空中平台只有单点还会停在原地，这里按朝向敌方的方向补一段。

    Args:
        laydown: 部署结构，就地修改。
    """
    resolved = resolve_routes(laydown)
    for platform in laydown.platforms:
        route = platform.route
        if not route:
            continue
        start = (resolved.get(platform.name) or route)[0]
        unique = [start.model_copy()]
        removed = 0
        for point in route[1:]:
            if (
                _point_distance(
                    unique[-1].lat, unique[-1].lon, point.lat, point.lon
                )
                < 0.1
            ):
                removed += 1
                continue
            unique.append(point.model_copy())
        platform.route = unique
        if removed:
            laydown.auto_notes.append(f"{platform.name} 合并 {removed} 个重合航路点")
        if len(unique) == 1 and platform.domain == "air":
            heading = _enemy_bearing(laydown, platform, unique[0], resolved)
            lat, lon = destination(unique[0].lat, unique[0].lon, heading, HEADING_RUN_KM)
            unique.append(
                unique[0].model_copy(
                    update={"lat": lat, "lon": lon, "speed_kts": None}
                )
            )
            laydown.auto_notes.append(
                f"{platform.name} 单点航路，沿 {heading:.0f}° 补 {HEADING_RUN_KM:g} km"
            )


def _prune_heading(laydown: Laydown, requirement: str) -> None:
    """需求只给一方写了绝对朝向时，清掉其它方的 `heading_deg`。

    7B 看到“朝北”会给所有平台都填 0；朝向是需求侧事实，不能扩散到未点名的
    一方。多方向描述（“红方朝北、蓝方朝南”）不在这里处理，保留模型值，避免
    把另一方真正需要的朝向误删。
    """
    phrases = [
        *HEADING_PHRASE_RE.finditer(requirement),
        *HEADING_DEGREE_RE.finditer(requirement),
    ]
    if len(phrases) != 1:
        return
    side = _side_before(requirement, phrases[0].start())
    if not side:
        return
    for platform in laydown.platforms:
        if platform.side != side and platform.heading_deg is not None:
            platform.heading_deg = None
            laydown.auto_notes.append(
                f"{platform.name} 不是需求点名朝向的一方，已清空 heading_deg"
            )


def _apply_explicit_heading(laydown: Laydown) -> None:
    """把需求写明的绝对朝向落到航路首段。

    `heading` 命令只决定初始朝向，平台一进入 `route` 就会被首段方向覆盖；
    需求写“朝北”时实际航路也必须朝北，否则验收看到的是东向航路。单点静止
    平台没有航路，保留 `heading` 命令即可。
    """
    for platform in laydown.platforms:
        if platform.heading_deg is None or len(platform.route) < 2:
            continue
        start, second = platform.route[0], platform.route[1]
        length = max(
            _point_distance(start.lat, start.lon, second.lat, second.lon), 1.0
        )
        lat, lon = destination(start.lat, start.lon, platform.heading_deg, length)
        platform.route[1] = second.model_copy(update={"lat": lat, "lon": lon})
        laydown.auto_notes.append(
            f"{platform.name} 按需求朝向 {platform.heading_deg:g}° 重设航路首段"
        )


def _normalize_headings(laydown: Laydown, requirement: str) -> None:
    """把“迎面/追击/撤离”落成航向：按双方相对位置重建航路方向。

    模型给的坐标只决定“在哪”，航向取决于航路点顺序，常常两边同向飞行。
    需求既然写明了相对运动，就按几何关系重建两点的航路，保证矢量朝对。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    relation = next(
        ((word, kind) for word, kind in HEADING_RELATIONS if word in requirement),
        None,
    )
    if not relation or len(laydown.sides) < 2:
        return
    word, kind = relation
    routes = resolve_routes(laydown)
    starts: dict[str, Waypoint] = {}
    for platform in laydown.platforms:
        route = routes.get(platform.name) or []
        if route:
            starts.setdefault(platform.side, route[0])
    sides = [side for side in laydown.sides if side in starts]
    if len(sides) < 2:
        return
    first, second = starts[sides[0]], starts[sides[1]]
    toward = _point_bearing(first.lat, first.lon, second.lat, second.lon)
    away = (toward + 180) % 360
    if kind == "opposite":
        headings = {sides[0]: toward, sides[1]: away}
    elif kind == "diverge":
        headings = {sides[0]: away, sides[1]: toward}
    else:
        headings = {sides[0]: toward, sides[1]: toward}

    for platform in laydown.platforms:
        route = routes.get(platform.name) or []
        heading = headings.get(platform.side)
        if not route or heading is None:
            continue
        start = route[0]
        lat, lon = destination(start.lat, start.lon, heading, HEADING_RUN_KM)
        end = start.model_copy(update={"lat": lat, "lon": lon, "speed_kts": None})
        platform.route = [start.model_copy(), end]
        laydown.auto_notes.append(
            f"{platform.name} 按“{word}”设定航向 {heading:.0f}°"
        )


# “前者/后者”是顺序指代：指代对象由前一小句的并列顺序决定，不由模型猜
ORDINAL_WORDS = ("前者", "后者")
# 前后方位换算：相对锚点（另一平台）的航向
ORDINAL_BEARING = {"前方": 0.0, "前出": 0.0, "后方": 180.0, "背后": 180.0, "侧翼": 90.0}


def _ordered_entities(clause: str) -> list[str]:
    """按出现顺序列出一个小句里点名的角色 key，重复相邻项只留一个。

    “1 架预警机和 1 架战斗机” → ["awacs", "fighter"]，供“前者/后者”按位置取用。

    Args:
        clause: 小句原文。

    Returns:
        角色 key 列表；没有可识别角色时为空。
    """
    hits: list[tuple[int, str]] = []
    for role in ROLES:
        for alias in role.aliases:
            if alias.isascii():
                continue
            pos = clause.find(alias)
            while pos >= 0:
                hits.append((pos, role.key))
                pos = clause.find(alias, pos + 1)
    hits.sort()
    ordered: list[str] = []
    for _, key in hits:
        if not ordered or ordered[-1] != key:
            ordered.append(key)
    return ordered


def _apply_ordinal_relative(laydown: Laydown, requirement: str) -> None:
    """把“前者/后者”绑到前一小句并列的平台，并按“前后 N 公里”设相对位置。

    模型拿到“前者在后方 100 公里警戒”只能猜：要么随便挑一个平台当参照，
    要么干脆忽略。指代对象是确定事实——就是前一句里先说的那个——所以由代码
    解出来，再换算成 `relative`，比让 7B 猜可靠。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if not any(word in requirement for word in ORDINAL_WORDS):
        return
    spans = _clause_spans(requirement)
    for index, (start, end) in enumerate(spans):
        clause = requirement[start:end]
        word = next((item for item in ORDINAL_WORDS if item in clause), None)
        if not word or index == 0:
            continue
        entities = _ordered_entities(requirement[spans[index - 1][0] : spans[index - 1][1]])
        position = 0 if word == "前者" else 1
        if position >= len(entities):
            continue
        target_role = role_by_key(entities[position])
        other_role = role_by_key(entities[1 - position]) if len(entities) > 1 else None
        if target_role is None:
            continue
        target = next(
            (
                platform
                for platform in laydown.platforms
                if (role_by_key(platform.role) or role_by_name(platform.name)) is target_role
            ),
            None,
        )
        anchor = (
            next(
                (
                    platform
                    for platform in laydown.platforms
                    if (role_by_key(platform.role) or role_by_name(platform.name)) is other_role
                ),
                None,
            )
            if other_role
            else None
        )
        distance = DISTANCE_RE.search(clause)
        direction = next((item for item in ORDINAL_BEARING if item in clause), None)
        if not target or not anchor or not distance or direction is None:
            continue
        heading = _platform_heading(anchor)
        bearing = (heading + ORDINAL_BEARING[direction]) % 360.0
        target.relative = RelativePlacement(
            anchor=anchor.name,
            bearing_deg=bearing,
            distance_km=float(distance.group(1)),
        )
        laydown.auto_notes.append(
            f"{target.name} 按“{word}”绑定到 {anchor.name} 的 "
            f"{bearing:.0f}° / {distance.group(1)} km"
        )


def _platform_heading(platform: PlatformSpec) -> float:
    """平台初始航向：航路首段优先，其次 `heading_deg`，都没有时按正东。"""
    if len(platform.route) >= 2:
        first, second = platform.route[0], platform.route[1]
        return _point_bearing(first.lat, first.lon, second.lat, second.lon)
    if platform.heading_deg is not None:
        return platform.heading_deg
    return 90.0


def _apply_commander_hint(laydown: Laydown, requirement: str) -> None:
    """需求点名“负责指挥”时把该平台标成指挥节点。

    指挥节点决定是否输出数据链块，靠模型自己填 `commander` 时经常整方缺失，
    这一项又不会让验收失败，于是静默地少一条链。需求写了就确定性落位。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if "指挥" not in requirement:
        return
    for match in re.finditer(r"指挥", requirement):
        side = _side_before(requirement, match.start())
        window = requirement[max(0, match.start() - 12) : match.start()]
        role = next(
            (
                item
                for item in ROLES
                for alias in item.aliases
                if not alias.isascii() and alias in window
            ),
            None,
        )
        candidates = [
            platform
            for platform in laydown.platforms
            if side is None or platform.side == side
        ]
        if role is not None:
            candidates = [
                platform
                for platform in candidates
                if (role_by_key(platform.role) or role_by_name(platform.name)) is role
            ]
        if not candidates:
            continue
        target = candidates[0]
        if target.commander:
            continue
        target.commander = True
        laydown.auto_notes.append(f"{target.name} 需求写明负责指挥，标为指挥节点")


def _apply_declared_sides(laydown: Laydown, requirement: str) -> None:
    """角色在需求里只出现一次时，按那一处的阵营词重判平台归属。

    7B 判断阵营靠“离我最近的阵营词”，而不是句子主语：实测“红方 4 架战斗机
    分 2 批进入，每批间隔 40 秒，另派 1 艘护卫舰在 30 度北 122 度东海域”会把
    护卫舰挂到后面才出现的蓝方名下——数量、位置都对，只有阵营错，验收表现
    为“红方护卫舰未找到”。角色只出现一次时阵营没有歧义，按需求改比重试稳。

    角色在两方都存在时跳过：那种写法下“只出现一次”不代表单方所有。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    for role in ROLES:
        positions = {
            match.start()
            for alias in role.aliases
            if not alias.isascii()
            for match in re.finditer(re.escape(alias), requirement)
        }
        if len(positions) != 1:
            continue
        anchor = next(iter(positions))
        side = _side_before(requirement, anchor)
        if not side:
            continue
        members = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        owner_sides = {platform.side for platform in members}
        if len(owner_sides) != 1 or side in owner_sides:
            continue
        wrong = next(iter(owner_sides))
        for platform in members:
            old = platform.name
            platform.side = side
            # 平台名带阵营前缀时跟着改，`relative.anchor` 也一起重指，
            # 否则改名会把相对部署的锚点指向一个不存在的平台
            if old.startswith(f"{wrong}_"):
                new = side + old[len(wrong) :]
                platform.name = new
                for other in laydown.platforms:
                    if other.relative and other.relative.anchor == old:
                        other.relative.anchor = new
            laydown.auto_notes.append(
                f"{platform.name} 需求只在一处提到该角色（{role.label}），"
                f"按该处阵营词从 {wrong} 改判为 {side}"
            )


def _apply_declared_positions(laydown: Laydown, requirement: str) -> None:
    """需求写了绝对坐标时，按子句把对应平台落到需求坐标。

    需求里有多个“X 度北 Y 度东”时，模型经常把第一处坐标复制给所有平台
    （实测“卫星 34N/119E、雷达站 34N/119E、蓝方驱逐舰 30N/123E”被写成三处
    同坐标），随后的海陆纠偏再整体平移一次，全场景的位置都错。坐标子句前面
    点名了角色的，就按子句落位——与“相距 N 公里”同一条原则：需求是事实。

    卫星不在这里动：星下点由 `_apply_orbits` 负责，两者混着改会互相覆盖。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    for match in DECLARED_POINT_RE.finditer(requirement):
        lat = float(match.group(1)) * (1.0 if match.group(2) == "北" else -1.0)
        lon = float(match.group(3)) * (1.0 if match.group(4) == "东" else -1.0)
        # 只看坐标前面 30 字：角色的修饰语（“1 个地面雷达站在”）都在这里
        window = requirement[max(0, match.start() - 30) : match.start()]
        role = _last_role_in(window)
        if role is None or role.domain == "space":
            continue
        side = _side_before(requirement, match.start())
        targets = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name)) is role
            and (side is None or platform.side == side)
        ]
        for platform in targets:
            # 相对部署由 relative 决定，绝对坐标在这类平台上只是模型自造
            if platform.relative:
                continue
            if not platform.route:
                platform.route = [Waypoint(lat=lat, lon=lon)]
                laydown.auto_notes.append(
                    f"{platform.name} 未给位置，按需求坐标 {lat:g}N/{lon:g}E 落位"
                )
                continue
            shift_lat = lat - platform.route[0].lat
            shift_lon = lon - platform.route[0].lon
            if abs(shift_lat) < 1e-6 and abs(shift_lon) < 1e-6:
                continue
            for point in platform.route:
                point.lat += shift_lat
                point.lon += shift_lon
            laydown.auto_notes.append(
                f"{platform.name} 按需求坐标 {lat:g}N/{lon:g}E 落位"
            )


def _last_role_in(window: str) -> Role | None:
    """窗口里离末尾最近的角色；用于把坐标子句绑到紧邻的角色上。"""
    best: tuple[int, Role] | None = None
    for role in ROLES:
        for alias in role.aliases:
            if alias.isascii():
                continue
            end = window.rfind(alias)
            if end < 0:
                continue
            if best is None or end > best[0]:
                best = (end, role)
    return best[1] if best else None


# 编队展开后最近的一对实例不得低于这个距离（需求没写间距时用）
MIN_ENGAGEMENT_GAP_KM = 1.0


def _avoid_formation_overlap(laydown: Laydown, requirement: str) -> None:
    """编队展开后队尾压到敌方目标上时，把后来声明的一方整体外推。

    `N 辆`按间距展开会向两侧各伸出 (N-1)/2 档，而需求写的“相距 R 公里”
    只约束参照点：实测“8 辆坦克、敌方在正东 3 公里”时队尾正好落在对方
    身上，「初始间距」判 0 km 重叠——这不是需求不合理，是展开没考虑队形
    宽度。这里按实例位置算最近的一对，沿连线把后来的一方外推到需求距离。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    targets = _separation_targets(requirement)
    required = targets[0][0] if targets else MIN_ENGAGEMENT_GAP_KM
    # 需求给了方位就沿该方位外推：「需求方位」检查按方位角核对，
    # 沿“到最近实例的连线”外推会把 90° 推成 30°（踩过）
    bearing_hint = targets[0][1] if targets else None
    logged: set[str] = set()
    for _ in range(4):
        routes = resolve_routes(laydown)
        points = _instance_points(laydown, routes)
        closest = None
        for index, first in enumerate(points):
            for second in points[index + 1 :]:
                if first[0] == second[0]:
                    continue
                distance = _point_distance(
                    first[2], first[3], second[2], second[3]
                )
                if closest is None or distance < closest[0]:
                    closest = (distance, first, second)
        # 留 10 m 余量：外推后浮点距离常差几厘米，不然会白跑剩下的轮次
        if closest is None or closest[0] >= required - 0.01:
            return
        distance, first, second = closest
        # 外推后声明的那一方：先声明的是参照，动它会让需求基线漂走
        moving = next(
            (
                platform
                for platform in laydown.platforms
                if second[1] in instance_names(platform)
                and platform.domain != "space"
            ),
            None,
        )
        if moving is None or not moving.route:
            return
        bearing = (
            bearing_hint
            if bearing_hint is not None
            else _point_bearing(first[2], first[3], second[2], second[3])
        )
        lat, lon = destination(second[2], second[3], bearing, required - distance)
        shift_lat = lat - moving.route[0].lat
        shift_lon = lon - moving.route[0].lon
        for point in moving.route:
            point.lat += shift_lat
            point.lon += shift_lon
        if moving.name not in logged:
            logged.add(moving.name)
            laydown.auto_notes.append(
                f"{moving.name} 队形展开后最近一对只有 {distance:.2f} km，"
                f"整体外推到 {required:g} km"
            )


def _apply_requirement_geometry(laydown: Laydown, requirement: str) -> None:
    """需求写明“相距/某方向 N 公里”时，把敌对平台按该距离摆到位。

    模型经常忽略相对关系，或干脆不用 `relative` 直接给绝对坐标。既然需求
    已经规定了距离（有时还有方位），就按需求的距离与方位重算位置——比要求
    7B 自己算大圆距离可靠。需求只给距离时沿用模型给的方位。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    targets = _separation_targets(requirement)
    if not targets:
        return
    distance_target, bearing_target = targets[0]
    sides = laydown.sides
    if len(sides) < 2:
        return
    moving = [platform for platform in laydown.platforms if platform.side == sides[1]]
    anchors = [platform for platform in laydown.platforms if platform.side == sides[0]]
    if not moving or not anchors:
        return
    placed = resolve_routes(laydown)
    anchor_route = placed.get(anchors[0].name) or anchors[0].route
    moving_route = placed.get(moving[0].name) or moving[0].route
    if not anchor_route or not moving_route:
        return
    bearing = (
        bearing_target
        if bearing_target is not None
        else _point_bearing(
            anchor_route[0].lat,
            anchor_route[0].lon,
            moving_route[0].lat,
            moving_route[0].lon,
        )
    )
    lat, lon = destination(
        anchor_route[0].lat, anchor_route[0].lon, bearing, distance_target
    )
    shift_lat = lat - moving_route[0].lat
    shift_lon = lon - moving_route[0].lon
    for platform in moving:
        # 卫星星下点按需求原文落位，不参与相对距离重算（v1 不支持卫星的相对部署）
        if platform.domain == "space":
            laydown.auto_notes.append(
                f"{platform.name} 是卫星，忽略相对距离重算，星下点保持需求坐标"
            )
            continue
        if platform.relative:
            # 相对平台的位置由 bearing/distance 决定，平移临时 route 不会写回声明；
            # 直接把相对关系改成需求给定的值，否则方位写反时纠正不生效
            platform.relative = RelativePlacement(
                anchor=platform.relative.anchor,
                bearing_deg=bearing,
                distance_km=distance_target,
            )
        else:
            route = placed.get(platform.name) or platform.route
            for point in route:
                point.lat += shift_lat
                point.lon += shift_lon
            platform.route = route
        laydown.auto_notes.append(
            f"{platform.name} 按需求摆到 {anchors[0].name} 的 {bearing:.0f}° / "
            f"{distance_target:g} km"
        )


# 巡逻/盘旋：按速度与时长生成闭环跑道航路，避免飞出任务区
PATROL_WORDS = ("巡逻", "盘旋", "警戒", "巡航", "待机")
PATROL_LEG_MIN_KM = 8.0
PATROL_LEG_MAX_KM = 60.0
# 转向：绝对（转向正东）与相对（右转 30 度、掉头）
TURN_ABS_RE = re.compile(
    r"转向\s*(东北|东南|西北|西南|正东|正西|正南|正北|东|南|西|北)方?"
)
TURN_REL_RE = re.compile(r"(左转|右转|向左|向右)\s*(\d+(?:\.\d+)?)\s*度")
UTURN_WORDS = ("掉头",)
# 绕飞：绕过某点，横向让开一段距离
DETOUR_WORDS = ("绕过", "绕开", "绕飞", "避开")
DEFAULT_DETOUR_KM = 30.0

COMPASS = {
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "正东": 90.0, "正西": 270.0, "正南": 180.0, "正北": 0.0,
    "东": 90.0, "南": 180.0, "西": 270.0, "北": 0.0,
}


def _current_heading(route: list[Waypoint]) -> float | None:
    """航路首段的方位角；不足两点时为 None。"""
    if len(route) < 2:
        return None
    return _point_bearing(route[0].lat, route[0].lon, route[1].lat, route[1].lon)


def _side_before(requirement: str, pos: int) -> str | None:
    """同一句里、关键词之前最近提到的阵营。

    按句号/分号切句而不是按逗号：像“红方战斗机巡逻，120 秒后掉头”这种
    逗号分句里没有阵营，但整句的主语仍是红方；靠逗号切会把动作套给双方。
    """
    sentence = re.split(r"[；;。]", requirement[:pos])[-1]
    hits = [
        (sentence.rfind(word), side)
        for side, word in SIDE_WORDS.items()
        if word in sentence
    ]
    return max(hits)[1] if hits else None


def _apply_turns(laydown: Laydown, requirement: str) -> None:
    """把“转向正东 / 右转 30 度 / 掉头”落到航路。

    需求里的转向是相对态势的动作，模型给不出正确航向，这里按当前航向
    旋转或直接改成绝对方位。带“N 秒后”的写法会先生成一段保持航向的
    航路，再拐弯——用几何距离表达时间，比写 AFSIM 定时命令更直接。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    abs_match = TURN_ABS_RE.search(requirement)
    rel_match = TURN_REL_RE.search(requirement)
    uturn = next((word for word in UTURN_WORDS if word in requirement), None)
    if not (abs_match or rel_match or uturn):
        return
    if abs_match:
        anchor = abs_match.start()
    elif rel_match:
        anchor = rel_match.start()
    else:
        anchor = requirement.find(uturn)
    side = _side_before(requirement, anchor)
    # “120 秒后转向” → 先沿当前航向飞 120 秒对应的距离
    hold = re.search(r"(\d+(?:\.\d+)?)\s*秒", requirement[max(0, anchor - 14) : anchor])
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        route = platform.route
        heading = _current_heading(route)
        # 多于三点说明已经是闭环巡逻航路，改末段会把闭环掰歪
        if heading is None or len(route) > 3:
            continue
        if abs_match:
            new_heading = COMPASS[abs_match.group(1)]
            action = f"转向{abs_match.group(1)}"
        elif rel_match:
            delta = float(rel_match.group(2))
            new_heading = (heading + (-delta if rel_match.group(1) in ("左转", "向左") else delta)) % 360
            action = f"{rel_match.group(1)} {delta:g} 度"
        else:
            new_heading = (heading + 180) % 360
            action = "掉头"
        speed = route[0].speed_kts or 0.0
        if hold and speed > 0 and len(route) == 2:
            seconds = float(hold.group(1))
            hold_km = speed * 0.514444 * seconds / 1000.0
            if hold_km >= 1.0:
                start = route[0]
                lat, lon = destination(start.lat, start.lon, heading, hold_km)
                corner = start.model_copy(
                    update={"lat": lat, "lon": lon, "speed_kts": None}
                )
                lat2, lon2 = destination(lat, lon, new_heading, HEADING_RUN_KM)
                end = start.model_copy(
                    update={"lat": lat2, "lon": lon2, "speed_kts": None}
                )
                platform.route = [start, corner, end]
                laydown.auto_notes.append(
                    f"{platform.name} 先沿 {heading:.0f}° 飞 {seconds:g} 秒"
                    f"（{hold_km:.0f} km），再{action}"
                )
                continue
        previous = route[-2]
        last = route[-1]
        length = max(
            _point_distance(previous.lat, previous.lon, last.lat, last.lon), 10.0
        )
        lat, lon = destination(previous.lat, previous.lon, new_heading, length)
        route[-1] = last.model_copy(update={"lat": lat, "lon": lon})
        laydown.auto_notes.append(
            f"{platform.name} 按“{action}”把航向改为 {new_heading:.0f}°"
        )


def _apply_patrol(laydown: Laydown, requirement: str) -> None:
    """需求写“巡逻/盘旋/警戒”时，生成闭环跑道航路。

    两点直线航路在几百秒的仿真里会飞出任务区；闭环航路能让平台始终
    留在需求描述的空域内，也符合“巡逻”的战术含义。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    hit = next(
        ((word, requirement.find(word)) for word in PATROL_WORDS if word in requirement),
        None,
    )
    if not hit:
        return
    # “巡逻，120 秒后转向”已经由分段航路表达时序，再套闭环会把转向抹掉
    if re.search(r"\d+(?:\.\d+)?\s*秒", requirement) and (
        TURN_ABS_RE.search(requirement)
        or TURN_REL_RE.search(requirement)
        or any(word in requirement for word in UTURN_WORDS)
    ):
        return
    side = _side_before(requirement, hit[1])
    duration = laydown.duration_sec
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        if platform.domain not in ("air", "surface"):
            continue
        route = platform.route
        speed = route[0].speed_kts if route else None
        if not route or not speed:
            continue
        # 已经是闭环航路就不再重生成（修复轮会把归一化后的结构再送进来）
        if len(route) >= 3 and (
            _point_distance(
                route[0].lat, route[0].lon, route[-1].lat, route[-1].lon
            )
            < 0.1
        ):
            continue
        heading = (
            platform.heading_deg
            if platform.heading_deg is not None
            else (_current_heading(route) or 90.0)
        )
        # 一圈大致等于仿真时长：两条长边 + 两条短边
        distance_km = speed * 0.514444 * duration / 1000.0
        leg = min(max(distance_km / 3.0, PATROL_LEG_MIN_KM), PATROL_LEG_MAX_KM)
        width = min(max(leg * 0.3, 3.0), 20.0)
        start = route[0]
        far = destination(start.lat, start.lon, heading, leg)
        side_point = destination(far[0], far[1], (heading + 90) % 360, width)
        back = destination(side_point[0], side_point[1], (heading + 180) % 360, leg)

        def point(lat: float, lon: float) -> Waypoint:
            return start.model_copy(
                update={"lat": lat, "lon": lon, "speed_kts": None}
            )

        platform.route = [
            start,
            point(*far),
            point(*side_point),
            point(*back),
            point(start.lat, start.lon),
        ]
        laydown.auto_notes.append(
            f"{platform.name} 按巡逻生成 {leg:g}×{width:g} km 闭环航路"
        )


def _apply_detour(laydown: Laydown, requirement: str) -> None:
    """需求写“绕过/绕开”时，给航路加一个横向让开的折线。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    hit = next(((word, requirement.find(word)) for word in DETOUR_WORDS if word in requirement), None)
    if not hit or any(word in requirement for word in PATROL_WORDS):
        return
    word, pos = hit
    clearance_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)", requirement[pos:pos + 24])
    clearance = float(clearance_match.group(1)) if clearance_match else DEFAULT_DETOUR_KM
    side = _side_before(requirement, pos)
    obstacle = next(
        (
            platform
            for platform in laydown.platforms
            if platform.side != side and platform.route
        ),
        None,
    )
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        route = platform.route
        # 只处理原始的直线航段；已是绕飞或闭环的形状不重复插点
        if len(route) != 2:
            continue
        start, end = route[0], route[1]
        bearing = _point_bearing(start.lat, start.lon, end.lat, end.lon)
        legs = []
        for ratio in (1.0 / 3.0, 2.0 / 3.0):
            seg_lat = start.lat + (end.lat - start.lat) * ratio
            seg_lon = start.lon + (end.lon - start.lon) * ratio
            best = None
            for sign in (1.0, -1.0):
                lat, lon = destination(
                    seg_lat, seg_lon, (bearing + 90.0 * sign) % 360, clearance
                )
                gap = (
                    _point_distance(lat, lon, obstacle.route[0].lat, obstacle.route[0].lon)
                    if obstacle
                    else 0.0
                )
                if best is None or gap > best[0]:
                    best = (gap, lat, lon)
            legs.append(
                start.model_copy(
                    update={"lat": best[1], "lon": best[2], "speed_kts": None}
                )
            )
        platform.route = [start, legs[0], legs[1], *route[1:]]
        laydown.auto_notes.append(
            f"{platform.name} 按“{word}”横向让开 {clearance:g} km"
        )


# 需要待在海上（或水下）的角色；雷达站虽然也是 surface，但就该在陆地
NAVAL_ROLES = frozenset(
    {
        "destroyer",
        "frigate",
        "amphibious",
        "missile_boat",
        "submarine",
        "carrier",
        "recon_ship",
    }
)


def _smooth_route(points: list[Waypoint], rounds: int = 1) -> None:
    """把折线拉顺：内点取前后邻点的加权平均，端点保持不动。

    单点纠偏会把一个航路点横向甩出几十公里，航向在那里出现一个尖角。
    用一次 1-2-1 加权平均把拐点摊到相邻点上，航向变化就回到可飞的量级。

    Args:
        points: 航路点列表，就地修改。
        rounds: 平滑轮数。
    """
    if len(points) < 3:
        return
    for _ in range(rounds):
        source = [(point.lat, point.lon) for point in points]
        for index in range(1, len(points) - 1):
            lat_prev, lon_prev = source[index - 1]
            lat_now, lon_now = source[index]
            lat_next, lon_next = source[index + 1]
            points[index].lat = 0.25 * lat_prev + 0.5 * lat_now + 0.25 * lat_next
            points[index].lon = 0.25 * lon_prev + 0.5 * lon_now + 0.25 * lon_next


def _land_runs(route: list[Waypoint]) -> list[tuple[int, int]]:
    """航路上连续的“在陆地”区间，返回 [start, end) 列表（首点已单独处理）。

    Args:
        route: 航路点列表。

    Returns:
        连续陆地段的半开区间，按出现顺序。
    """
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, point in enumerate(route):
        on_land = index > 0 and is_land(point.lat, point.lon)
        if on_land and start is None:
            start = index
        elif not on_land and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(route)))
    return runs


def _nudge_pass(laydown: Laydown) -> int:
    """把落在陆地的**连续航路段**整体挪到最近海面，返回挪动点数。

    逐点各找最近海面会出事：航路穿过半岛时，半岛两侧的点会被分别吸到
    左右两片水，路线变成沿海岸来回折的锯齿。这里改用**整段统一位移**——
    取段内离海最远的那个点的纠偏量，整段一起平移：航路形状不变，只多出
    进出口两个拐角。

    Args:
        laydown: 部署结构，就地修改。

    Returns:
        被挪动的航路点个数。
    """
    placed = resolve_routes(laydown)
    moved = 0
    for platform in laydown.platforms:
        if platform.role not in NAVAL_ROLES:
            continue
        route = placed.get(platform.name) or []
        for start, end in _land_runs(route):
            deepest: tuple[float, float] | None = None
            worst = -1.0
            for index in range(start, end):
                point = route[index]
                water = nearest_water(point.lat, point.lon)
                if not water:
                    continue
                distance = _point_distance(point.lat, point.lon, water[0], water[1])
                if distance > worst:
                    deepest, worst = water, distance
            if deepest is None:
                continue
            delta_lat = deepest[0] - route[start].lat
            delta_lon = deepest[1] - route[start].lon
            for index in range(start, end):
                if index >= len(platform.route):
                    break
                target = platform.route[index]
                target.lat += delta_lat
                target.lon += delta_lon
            moved += end - start
            span = (
                f"航路点 {start + 1}"
                if end - start == 1
                else f"航路点 {start + 1}–{end}"
            )
            laydown.auto_notes.append(
                f"{platform.name} {span} 在陆地，整段挪到最近海面 {worst:.0f} km"
            )
    return moved


def _nudge_route_off_land(laydown: Laydown) -> None:
    """把舰船航路上落在陆地的中途点挪到最近海面，并把折线拉顺。

    整场景平移只保证首点在海上，长航路仍可能横穿半岛或岛屿。这里只动
    **该平台自己的**航路点，其他平台的位置与相互距离不变，因此不会破坏
    需求里的相对几何。纠偏 → 平滑 → 再纠偏，直到整条航路都在水上；
    平滑可能把点推回陆地，所以最后一轮只纠偏，硬约束优先。

    Args:
        laydown: 部署结构，就地修改。
    """
    start_index = len(laydown.auto_notes)
    for _ in range(3):
        if not _nudge_pass(laydown):
            break
        for platform in laydown.platforms:
            if platform.role in NAVAL_ROLES:
                _smooth_route(platform.route, rounds=2)
    _nudge_pass(laydown)
    # 同一个点会在“纠偏 ↔ 平滑”之间来回几次，报告里只留一条说明
    seen: list[str] = []
    kept: list[str] = []
    for note in laydown.auto_notes[start_index:]:
        key = note.split("，整段挪到")[0]
        if key in seen:
            continue
        seen.append(key)
        kept.append(note)
    laydown.auto_notes[start_index:] = kept


def _shift_scenario_to_water(laydown: Laydown) -> None:
    """舰船落在陆地上时，把整个想定平移到最近海面。

    模型默认把战场放在 30N/120E（内陆），舰船会直接压在陆地上。既然需求
    没规定绝对经纬度，就把**全部平台**一起平移，相对距离与方位完全不变，
    只有绝对方位变了——这样既保住需求里的几何关系，又不会让舰船停在陆地。
    平移之后仍可能有中途航路点在陆地，交给 `_nudge_route_off_land` 逐点纠偏。

    Args:
        laydown: 部署结构，就地修改。
    """
    naval = [
        platform for platform in laydown.platforms if platform.role in NAVAL_ROLES
    ]
    if not naval:
        return
    placed = resolve_routes(laydown)
    for platform in naval:
        route = placed.get(platform.name) or []
        if not route or not is_land(route[0].lat, route[0].lon):
            continue
        water = nearest_water(route[0].lat, route[0].lon)
        if not water:
            break
        shift_lat = water[0] - route[0].lat
        shift_lon = water[1] - route[0].lon
        shift_km = _point_distance(route[0].lat, route[0].lon, water[0], water[1])
        for item in laydown.platforms:
            # 卫星的星下点是需求点名的绝对位置，不随海面平移
            if item.domain == "space":
                continue
            for point in item.route:
                point.lat += shift_lat
                point.lon += shift_lon
        laydown.auto_notes.append(
            f"{platform.name} 落在陆地，整个想定平移 {shift_km:.0f} km 到海上"
        )
        break


def _physical_checks(laydown: Laydown, routes: dict | None = None) -> list[dict]:
    """水面与水下平台的整条航路都不能落在陆地上。

    Args:
        laydown: 部署结构。
        routes: 换算后的绝对航路；不传时退回声明里的原始航路。

    Returns:
        检查项列表。
    """
    routes = routes or {platform.name: platform.route for platform in laydown.platforms}
    stranded: list[str] = []
    for platform in laydown.platforms:
        if platform.role not in NAVAL_ROLES:
            continue
        route = routes.get(platform.name) or []
        on_land = [
            (index, point)
            for index, point in enumerate(route)
            if is_land(point.lat, point.lon)
        ]
        if on_land:
            index, point = on_land[0]
            stranded.append(
                f"{platform.name} 航路点 {index + 1} 在陆地（{point.lat:.2f}, {point.lon:.2f}）"
            )
    return [
        _check(
            "海陆位置",
            not stranded,
            "；".join(stranded) if stranded else "水面/水下平台的整条航路都在海上",
        )
    ]


# 速度单位换算：需求写“900 公里/小时”，7B 常把 900 直接写进 speed_kts
SPEED_KMH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米)\s*/\s*(?:小时|时)")


def _apply_speed(requirement: str, laydown: Laydown) -> None:
    """把需求里的“公里/小时”换算成 kts，写入航路首点。

    1 kt = 1.852 km/h。模型会把“900 公里/小时”直接写成 `speed_kts 900`
    （约 1667 km/h），偏大 85%，而且没有独立检查能发现——初始状态错了，
    后续所有航路推算都跟着错。只改被点名阵营的平台，避免把一个值套给全场。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构，就地修改。
    """
    match = SPEED_KMH_RE.search(requirement)
    if not match:
        return
    want = round(float(match.group(1)) / 1.852, 1)
    side = _side_before(requirement, match.start())
    touched = 0
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        for point in platform.route:
            if point.speed_kts is None:
                continue
            point.speed_kts = want
            touched += 1
            break
    if touched:
        laydown.auto_notes.append(
            f"需求 {match.group(1)} 公里/小时 → {want:g} kt，"
            f"已写入 {touched} 条平台声明的航路首点"
        )


# 中途变速：“第 180 秒加速到 0.9 马赫”“120 秒后减速到 500 公里/小时”。
# 只认带时刻的写法；不带时刻的“以 900 公里/小时飞行”由 `_apply_speed` 处理。
SPEED_EVENT_RE = re.compile(
    r"(?:第|在)?\s*(\d+(?:\.\d+)?)\s*(秒|分钟|分)\s*(?:时|后|时刻)?\s*"
    r"(?:加速|减速|提速|降速|加速到|减速到|"
    r"速度(?:变|改|调整)?(?:为|到))\s*(?:到|至|为)?\s*"
    r"(\d+(?:\.\d+)?)\s*(马赫|Mach|公里/小时|公里每小时|千米/小时|km/h|节|kts?)",
    re.IGNORECASE,
)
# 1 马赫按 11 km 标准大气折算（573 kt）；用海平面 661 kt 会把巡航段算快 15%
MACH_TO_KTS = 573.0


def _speed_events(requirement: str) -> list[tuple[float, float, str, int]]:
    """抽出需求里的中途变速事件。

    Args:
        requirement: 用户原始需求。

    Returns:
        (时刻秒, 目标速度节, 原文, 起始下标) 列表，按出现顺序。
    """
    events: list[tuple[float, float, str, int]] = []
    for match in SPEED_EVENT_RE.finditer(requirement):
        seconds = _to_seconds(float(match.group(1)), match.group(2))
        value = float(match.group(3))
        unit = match.group(4).lower()
        if unit.startswith(("马赫", "mach")):
            knots = value * MACH_TO_KTS
        elif unit.startswith(("节", "kt")):
            knots = value
        else:
            knots = value / 1.852
        events.append((seconds, round(knots, 1), match.group(0), match.start()))
    return events


def _apply_speed_events(laydown: Laydown, requirement: str) -> None:
    """把“第 N 秒变速到 M”落到航路上。

    AFSIM 的航路点按位置触发，没有“定时改速度”的写法。这里按当前速度算出
    事件时刻对应的航程，在该处插一个航路点并换速度——几何上等价，检查项再
    按“累计航程 ÷ 起始速度”反算时刻，能证明落到位了。

    只在该航段足够长时插入：事件时刻已经超出航路长度时不动，避免在末端
    造出一堆重复点。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    for seconds, want, text, position in _speed_events(requirement):
        side = _side_before(requirement, position)
        for platform in laydown.platforms:
            if side and platform.side != side:
                continue
            route = platform.route
            if len(route) < 2:
                continue
            start = route[0].speed_kts or 0.0
            if start <= 0:
                continue
            # 事件时刻对应的航程（km）
            target_km = start * 1.852 / 3600.0 * seconds
            travelled = 0.0
            placed = False
            for index in range(len(route) - 1):
                head, tail = route[index], route[index + 1]
                segment = _point_distance(
                    head.lat, head.lon, tail.lat, tail.lon
                )
                if travelled + segment < target_km:
                    travelled += segment
                    continue
                fraction = (
                    (target_km - travelled) / segment if segment > 0 else 0.0
                )
                if fraction <= 1e-3:
                    # 事件点正好落在既有航路点上：直接改这个点的速度
                    tail.speed_kts = want
                    for point in route[index + 1 :]:
                        point.speed_kts = want
                else:
                    route.insert(
                        index + 1,
                        Waypoint(
                            lat=head.lat + (tail.lat - head.lat) * fraction,
                            lon=head.lon + (tail.lon - head.lon) * fraction,
                            alt_m=head.alt_m + (tail.alt_m - head.alt_m) * fraction,
                            speed_kts=want,
                        ),
                    )
                    for point in route[index + 2 :]:
                        point.speed_kts = want
                # 事件之前一律是起始速度：模型常在航路上自己写一条 432→486→540
                # 的爬升曲线，留着会让“变速时刻”落在它编的那个点上
                for point in route[: index + 1]:
                    point.speed_kts = start
                placed = True
                break
            if placed:
                laydown.auto_notes.append(
                    f"{platform.name} 按需求“{text}”在 {seconds:g} s 处改为 {want:g} kt"
                )


def _speed_event_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """验收中途变速：目标速度要在需求时刻附近出现。

    只看“航路上有这个速度值”还不够——把全场速度都改成新值也能通过。这里
    按“累计航程 ÷ 起始速度”反算出现时刻，跟需求时刻比，误差 20% 以内才算
    落对位置。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。

    Returns:
        每个变速事件一条检查项。
    """
    checks: list[dict] = []
    for seconds, want, text, position in _speed_events(requirement):
        side = _side_before(requirement, position)
        members = [
            platform
            for platform in laydown.platforms
            if (not side or platform.side == side) and len(platform.route) >= 2
        ]
        if not members:
            continue
        problems: list[str] = []
        for platform in members:
            route = platform.route
            start = route[0].speed_kts or 0.0
            if start <= 0:
                problems.append(f"{platform.name} 没有起始速度，无法定变速时刻")
                continue
            travelled = 0.0
            reached: float | None = None
            for index in range(len(route) - 1):
                travelled += _point_distance(
                    route[index].lat,
                    route[index].lon,
                    route[index + 1].lat,
                    route[index + 1].lon,
                )
                speed = route[index + 1].speed_kts
                if speed is not None and abs(speed - want) <= max(1.0, want * 0.02):
                    reached = travelled
                    break
            if reached is None:
                problems.append(f"{platform.name} 航路里没有 {want:g} kt")
                continue
            actual = reached / (start * 1.852 / 3600.0)
            if abs(actual - seconds) > max(5.0, seconds * 0.2):
                problems.append(
                    f"{platform.name} 变速在 {actual:.0f} s，需求 {seconds:g} s"
                )
        checks.append(
            _check(
                "变速时序",
                not problems,
                "；".join(problems)
                or f"“{text}”已落在 {seconds:g} s（{want:g} kt）",
            )
        )
    return checks


# 无方位交战：把目标摆到射程的这个比例上，留出接近与武器解锁的余量
ENGAGEMENT_RANGE_RATIO = 0.6
# 需求写明的绝对航向：“朝北飞行”“向东”“正东方向”。不能直接查方位表——
# 表里全是单字（“北”“东”），“30 度北 120 度东”这种坐标也会命中
EXPLICIT_HEADING_RE = re.compile(
    r"(?:朝|向|往)\s*(?:正)?(?:东|南|西|北)(?:方向)?|正(?:东|南|西|北)方向"
)


def _apply_engagement_geometry(laydown: Laydown, requirement: str) -> None:
    """需求要求交战却没给方位时，把双方摆进射程并构造成迎面。

    实测形态：需求写“携带 2 枚空空导弹、射程 50 公里”，模型给两层各画一条
    **同向**航线。距离 40 km、射程 50 km 都满足，但两机同向平飞，导弹没有
    交会几何，验收表现为「火力交战：发射 0 次」——需求没错，缺的是几何。

    只在需求既没给距离、也没给方向词时动手；给了距离的由
    `_apply_requirement_geometry` 负责，给了迎面/追击的由 `_normalize_headings`
    负责，三者不重叠。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if len(laydown.sides) < 2 or _separation_targets(requirement):
        return
    if not any(word in requirement for word in FIRE_WORDS):
        return
    # 交战方：火力词所在小句的阵营；认不出时按先声明的一方
    positions = [requirement.find(word) for word in FIRE_WORDS if word in requirement]
    attacker = _side_before(requirement, min(positions)) if positions else None
    sides = list(laydown.sides)
    if attacker not in sides:
        attacker = sides[0]
    target = next((side for side in sides if side != attacker), None)
    if target is None:
        return
    shooters = [
        platform
        for platform in laydown.platforms
        if platform.side == attacker and WEAPON_ITEMS & set(platform.equipment)
    ]
    if not shooters:
        return
    reach = max(
        (platform.weapon_range_km or DEFAULT_WEAPON_RANGE_KM for platform in shooters)
    )
    want_km = max(reach * ENGAGEMENT_RANGE_RATIO, 3.0)
    routes = resolve_routes(laydown)
    anchor = next(
        (
            (routes.get(platform.name) or platform.route)[0]
            for platform in laydown.platforms
            if platform.side == attacker
            and platform.domain != "space"
            and (routes.get(platform.name) or platform.route)
        ),
        None,
    )
    movers = [
        platform
        for platform in laydown.platforms
        if platform.side == target and platform.domain != "space" and platform.route
    ]
    if anchor is None or not movers:
        return
    first = (routes.get(movers[0].name) or movers[0].route)[0]
    bearing = _point_bearing(anchor.lat, anchor.lon, first.lat, first.lon)
    lat, lon = destination(anchor.lat, anchor.lon, bearing, want_km)
    moved = False
    for platform in movers:
        route = routes.get(platform.name) or platform.route
        shift_lat = lat - route[0].lat
        shift_lon = lon - route[0].lon
        for point in route:
            point.lat += shift_lat
            point.lon += shift_lon
        platform.route = route
        moved = True
    # 航向：需求既没写相对运动、也没写绝对航向时才按相向重建。
    # `HEADING_WORDS` 是方位表（正东/西南…），需求写“朝东飞行”时航向是
    # 需求事实，不能被我们改成相向
    has_relation = any(word in requirement for word, _ in HEADING_RELATIONS)
    has_heading = EXPLICIT_HEADING_RE.search(requirement) is not None
    if not has_relation and not has_heading:
        # 相向 = 双方都朝对方飞：交战方沿 bearing（指向目标），
        # 目标方沿 bearing+180（指回交战方）。写反会变成互相飞离，
        # 探测与通信都正常、发射 0 次（踩过）
        toward = bearing
        away = (bearing + 180.0) % 360.0
        for platform in laydown.platforms:
            if platform.domain == "space" or not platform.route:
                continue
            heading = toward if platform.side == attacker else away
            start = platform.route[0]
            end_lat, end_lon = destination(
                start.lat, start.lon, heading, HEADING_RUN_KM
            )
            platform.route = [
                start.model_copy(),
                start.model_copy(
                    update={"lat": end_lat, "lon": end_lon, "speed_kts": None}
                ),
            ]
    if moved:
        laydown.auto_notes.append(
            f"需求要求交战但没给方位：{target} 摆到 {attacker} 的 "
            f"{bearing:.0f}° / {want_km:g} km"
            + (
                ""
                if has_relation or has_heading
                else "，并按相向设定航向"
            )
        )


def _normalize(laydown: Laydown, requirement: str) -> None:
    """把模型给的结构按事实纠正一遍，顺序不能随意调换。

    先按机型定角色与包线（机型比角色具体，角色由机型反推），再按角色补齐
    域与必备装备，然后裁掉越界装备、落火力参数、清航路，最后才处理相对位置
    与航向——几何修正必须基于最终的位置。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    _apply_models(laydown, requirement)
    # 编成要在角色补齐之前落：营/连/每连数量决定平台总数，补齐装备时才能一次到位
    _apply_organization(laydown, requirement)
    # 编成之后才覆写数量：需求里的“N 架”是事实，编成已经定死的不能再改
    _apply_declared_counts(laydown, requirement)
    _apply_roles(laydown)
    # 角色定下来才能按“这个角色在需求里只出现一次”重判阵营
    _apply_declared_sides(laydown, requirement)
    # 指挥节点要靠需求原文里的“负责指挥”落位：漏了不会失败，但会少一条数据链
    _apply_commander_hint(laydown, requirement)
    # 需求只给一个区域坐标时，先给缺位置的平台补上；卫星由 _apply_orbits 处理
    _fill_missing_positions(laydown, requirement)
    # 卫星的星下点/高度/倾角要早于几何修正：后面的摆位与海陆纠偏都假设
    # 平台在地面，卫星只保留一个星下点
    _apply_orbits(laydown, requirement)
    # 需求写了几处绝对坐标就落几处：模型常把第一处复制给所有平台，
    # 之后的海陆纠偏会拿着错的坐标整场景平移
    _apply_declared_positions(laydown, requirement)
    _prune_heading(laydown, requirement)
    _prune_equipment(laydown, requirement)
    _resolve_indirect_mix(laydown)
    _resolve_arm_mix(laydown)
    _resolve_tbm_mix(laydown)
    _apply_fire_equipment(laydown, requirement)
    # 否定与限定放在所有补装备之后：用户说“不带干扰机”时，角色与火力补齐都不能把它加回来
    _apply_negations(laydown, requirement)
    _apply_waves(laydown, requirement)
    _apply_weapon_params(laydown, requirement)
    _apply_formation_spacing(laydown, requirement)
    _clean_routes(laydown)
    _separate_coincident(laydown, requirement)
    _apply_requirement_geometry(laydown, requirement)
    # 编队展开会把队尾伸出去，需求只约束参照点的距离，队尾可能压到对方身上
    _avoid_formation_overlap(laydown, requirement)
    # 需求只写“携带导弹/射程”而不给方位时，把双方摆进射程并构造成迎面
    _apply_engagement_geometry(laydown, requirement)
    # “前者/后者”要在几何摆位之后解：指代对象是位置语义，不能先于基线位置
    _apply_ordinal_relative(laydown, requirement)
    # 间瞄射程要在位置定下来之后算：没写射程时按实际交战距离选射表
    _apply_indirect_range(laydown, _weapon_range(requirement))
    _shift_scenario_to_water(laydown)
    _apply_explicit_heading(laydown)
    _normalize_headings(laydown, requirement)
    _apply_turns(laydown, requirement)
    _apply_patrol(laydown, requirement)
    _apply_detour(laydown, requirement)
    # 巡逻闭环、转向与绕飞都会新造航路点，逐点海陆纠偏必须放在最后
    _nudge_route_off_land(laydown)

    # 速度放在几何之后：巡逻闭环长度由前面的速度推算，这里只订正数值
    _apply_speed(requirement, laydown)
    # 变速事件要在基准速度与最终航路都定下来之后落：它按“起始速度 × 时刻”
    # 反算插入点，早于巡逻闭环会把插入点算到另一条航路上
    _apply_speed_events(laydown, requirement)

    # 需求总数与部署总数不一致时留痕：少给由解析阶段的重试拦截，
    # 多给目前不判失败（需求没逐个点名时多出来的通常是隐含部署），
    # 但必须能在报告里查到，否则“2 架写成 4 架”会静默通过。
    hint = _platform_count_hint(requirement)
    if hint:
        actual = sum(total_instances(platform) for platform in laydown.platforms)
        if actual > hint:
            laydown.auto_notes.append(
                f"需求数到 {hint} 个平台，部署 {actual} 个；"
                "多出的可能是隐含部署，也可能是模型多给"
            )


def _sanitize_payload(data: dict) -> dict:
    """清掉模型写在火力参数上的 0，避免整份想定被一个 0 否掉。

    “只有雷达和干扰机、没有火力”的需求里，7B 模型偶尔会给干扰机补一个
    `weapon_quantity: 0` / `weapon_range_km: 0`。这两个字段的模型侧约束是
    ≥1 / >0，校验直接抛错；把错误原文回灌后，模型往往照抄同一个 0，三轮用完
    整条需求就废了。0 的语义本来就是“没有”，删键让默认值（2 枚 / 12 km）生效
    即可，不必再花一轮去求模型改。

    Args:
        data: 模型返回的 JSON 对象。

    Returns:
        就地清洗后的同一对象。
    """
    for platform in data.get("platforms") or []:
        if not isinstance(platform, dict):
            continue
        for key in ("weapon_quantity", "weapon_range_km"):
            value = platform.get(key)
            # bool 是 int 的子类，显式排除，避免 True/False 落进来
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value <= 0:
                platform.pop(key, None)
        # model 只接受字符串 key；模型偶尔写成对象或 null，直接删键退回“无机型”
        model = platform.get("model")
        if model is not None and not isinstance(model, str):
            platform.pop("model", None)
        # 轨道参数越界多半是把纬度/高度写串了（实测“34 度北”被填进
        # orbit_alt_km=34）：删键回到默认值，比让整条需求重试三次强
        alt = platform.get("orbit_alt_km")
        if isinstance(alt, (int, float)) and not isinstance(alt, bool):
            if not 150.0 <= float(alt) <= 40000.0:
                platform.pop("orbit_alt_km", None)
        incl = platform.get("orbit_incl_deg")
        if isinstance(incl, (int, float)) and not isinstance(incl, bool):
            if not 0.0 <= float(incl) <= 180.0:
                platform.pop("orbit_incl_deg", None)
        # 椭圆与变轨参数同样按范围清掉：模型常把远地点写成 1200 却忘了
        # 近地点比它低，反过来生成一条“负高度”的轨道
        apo = platform.get("orbit_apo_alt_km")
        if isinstance(apo, (int, float)) and not isinstance(apo, bool):
            peri = platform.get("orbit_alt_km")
            if not 150.0 <= float(apo) <= 40000.0 or (
                isinstance(peri, (int, float)) and float(apo) <= float(peri)
            ):
                platform.pop("orbit_apo_alt_km", None)
        ecc = platform.get("orbit_ecc")
        if isinstance(ecc, (int, float)) and not isinstance(ecc, bool):
            if not 0.0 <= float(ecc) <= 0.9:
                platform.pop("orbit_ecc", None)
        tle = platform.get("orbit_tle")
        if isinstance(tle, list) and not all(
            isinstance(line, str) and len(line) >= 65 for line in tle
        ):
            platform.pop("orbit_tle", None)
        # 变轨参数同理：模型见过一次“变轨”就爱给 dv=0，两个字段必须成对且为正
        burn_dv = platform.get("orbit_burn_dv_mps")
        if not (
            isinstance(burn_dv, (int, float))
            and not isinstance(burn_dv, bool)
            and 0 < float(burn_dv) <= 3000.0
        ):
            platform.pop("orbit_burn_dv_mps", None)
        burn_sec = platform.get("orbit_burn_sec")
        if not (
            isinstance(burn_sec, (int, float))
            and not isinstance(burn_sec, bool)
            and 0 <= float(burn_sec) <= 86400.0
        ):
            platform.pop("orbit_burn_sec", None)
    return data


# 需求里表达“相对部署”的词。距离之外还要有方位词，否则“飞行 100 公里”也会被当成相对关系
RELATIVE_WORDS = (
    "相距", "距离", "间隔", "方向", "方位",
    "后方", "前方", "侧翼", "外侧", "内侧", "前出", "背后",
    "东北", "东南", "西北", "西南", "正东", "正西", "正南", "正北",
)
# 小句分隔：逗号也切，才能把“红方巡逻，蓝方在东北 100 公里警戒”分开归因
CLAUSE_SPLIT_RE = re.compile(r"[。；;，,、\n]")


def _clause_spans(requirement: str) -> list[tuple[int, int]]:
    """按中文标点切小句，返回每句的 `[start, end)` 区间。

    保留区间而不是只保留文本：阵营归属要靠 `_side_before` 按原文位置回溯，
    切完再拼回去会丢失位置信息。

    Args:
        requirement: 用户原始需求。

    Returns:
        小句区间列表，按出现顺序。
    """
    spans: list[tuple[int, int]] = []
    start = 0
    for match in CLAUSE_SPLIT_RE.finditer(requirement):
        if match.start() > start:
            spans.append((start, match.start()))
        start = match.end()
    if start < len(requirement):
        spans.append((start, len(requirement)))
    return spans


def _clause_authorizes_relative(clause: str) -> bool:
    """这个小句是否在讲相对部署（有距离，且距离不是传感器指标）。"""
    if not DISTANCE_RE.search(clause):
        return False
    if not any(word in clause for word in RELATIVE_WORDS):
        return False
    # “探测 80 公里”“射程 100 公里”是装备指标，不是平台之间的部署距离
    if any(word in clause for word in RANGE_VERBS):
        return False
    if any(word in clause for word in RANGE_PHRASES):
        return False
    return True


def _relative_grants(requirement: str) -> list[tuple[str | None, str | None]]:
    """需求里被“距离 + 方位”授权的相对部署对象，按（阵营, 角色）给出。

    整份需求一刀切会误伤：一条需求里既有“蓝方预警机在东北 100 公里处”，
    又有只写了绝对坐标的红方机群，前者该保留 relative、后者该丢掉模型自造的
    relative。授权必须落到小句粒度。

    Args:
        requirement: 用户原始需求。

    Returns:
        (阵营或 None, 角色 key 或 None) 列表；小句没点名角色时角色为 None，
        表示该阵营任意平台都可用相对关系。
    """
    grants: list[tuple[str | None, str | None]] = []
    for start, end in _clause_spans(requirement):
        clause = requirement[start:end]
        if not _clause_authorizes_relative(clause):
            continue
        # 用句末位置回溯：阵营词通常写在小句开头（“蓝方 1 架预警机…”）
        side = _side_before(requirement, end)
        roles = [
            role.key
            for role in ROLES
            if any(alias in clause for alias in role.aliases if not alias.isascii())
        ]
        if not roles:
            grants.append((side, None))
            continue
        grants.extend((side, role_key) for role_key in roles)
    return grants


def _relative_granted(
    platform: PlatformSpec, grants: list[tuple[str | None, str | None]]
) -> bool:
    """该平台的 relative 是否被需求授权。"""
    role = role_by_key(platform.role) or role_by_name(platform.name)
    for side, role_key in grants:
        if side is not None and platform.side != side:
            continue
        if role_key is not None and (role is None or role.key != role_key):
            continue
        return True
    return False


def _drop_unrequested_relative(laydown: Laydown, requirement: str) -> None:
    """丢掉需求没授权的相对关系，让绝对坐标说话。

    7B 在多群需求里会给已经带绝对坐标的平台再补一个 `relative`（实测三个蓝方
    平台全部锚到同一架战斗机、统一 45°/100 km），而 `resolve_routes` 以相对
    关系优先，需求给的坐标被整体覆盖成另一处位置。

    授权按小句判定，不按整份需求判定：混写需求里“蓝方在东北 100 公里”是相对
    事实，红方那几条绝对坐标不是，一刀切会同时错两头。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    grants = _relative_grants(requirement)
    for platform in laydown.platforms:
        # 没有航路时 relative 是唯一的位置来源，不能删
        if not (platform.relative and platform.route):
            continue
        if _relative_granted(platform, grants):
            continue
        platform.relative = None
        laydown.auto_notes.append(
            f"{platform.name} 所在语句没有相对方位，忽略模型自填的 relative，"
            "按绝对坐标部署"
        )


def _merge_sibling_declarations(laydown: Laydown) -> None:
    """把“位置完全相同”的单实例声明合并成一条多实例声明。

    7B 表达“4 辆主战坦克”有两种写法：一条 `count: 4`，或 `red_tank_1..4`
    各 `count: 1`。后者实例数对得上，但四条声明停在同一坐标，渲染出的四辆车
    完全重叠；合并成一条 `count: 4` 才会走 `spacing_km` 编队展开。

    三种同位写法都要收：单点重合、同名航路重合、相对关系完全重合。判据是
    **位置与航路形状都一致**——只重合起点但航路不同的平台会自己飞开，合并
    反而丢掉其中一条航路。

    编制展开的车辆不能合并：指挥链是按车建的（`org_per_unit > 0`）。

    Args:
        laydown: 部署结构，就地修改。
    """

    def merge(groups: dict[tuple, list[PlatformSpec]], order: list[tuple]) -> None:
        """按分组结果合并，保留第一条声明作为载体。"""
        for key in order:
            items = groups[key]
            if len(items) < 2:
                continue
            keeper = items[0]
            for extra in items[1:]:
                if extra not in laydown.platforms:
                    continue
                laydown.platforms.remove(extra)
            keeper.count = len(items)
            base = re.sub(r"_\d+$", "", keeper.name)
            if all(re.sub(r"_\d+$", "", item.name) == base for item in items):
                keeper.name = base
            laydown.auto_notes.append(
                f"{keeper.name} 同位置单实例声明 {len(items)} 次，"
                f"合并为一条 count={len(items)}，按编队间隔展开"
            )

    # 第一类：绝对坐标相同（航路形状也相同）
    route_groups: dict[tuple, list[PlatformSpec]] = {}
    route_order: list[tuple] = []
    for platform in laydown.platforms:
        if platform.count != 1 or platform.org_per_unit or platform.relative:
            continue
        if not platform.route or not platform.role:
            continue
        shape = tuple(
            (round(point.lat, 3), round(point.lon, 3), round(point.alt_m, 1))
            for point in platform.route
        )
        key = (platform.side, platform.role, shape)
        if key not in route_groups:
            route_groups[key] = []
            route_order.append(key)
        route_groups[key].append(platform)
    merge(route_groups, route_order)

    # 第二类：相对关系相同（锚点、方位、距离一致）
    rel_groups: dict[tuple, list[PlatformSpec]] = {}
    rel_order: list[tuple] = []
    for platform in laydown.platforms:
        if platform.count != 1 or platform.org_per_unit or not platform.relative:
            continue
        if not platform.role:
            continue
        relative = platform.relative
        key = (
            platform.side,
            platform.role,
            relative.anchor,
            round(relative.bearing_deg, 1),
            round(relative.distance_km, 2),
        )
        if key not in rel_groups:
            rel_groups[key] = []
            rel_order.append(key)
        rel_groups[key].append(platform)
    merge(rel_groups, rel_order)


def _merge_duplicate_names(laydown: Laydown, requirement: str) -> None:
    """把同名同阵营的重复声明合并成一个对象。

    7B 有两种重复写法，语义完全不同，必须分开处理：

    - **按实例重复**：同一份声明按“每架一个对象”写出来（“红方 4 架”写成 4 个
      `count: 4` 的对象）。相加会变成 16 架，只能去重；
    - **按批拆分**：把“4 架分 2 批”写成两个 `count: 2` 的对象。相加才是对的。

    两者都表现为“同名”，区别在**相加后是否超过需求给的总数**：超过说明是重复
    声明，取一份即可；不超过说明是拆分，相加。

    上限优先取「阵营 + 角色」的数量（`_declared_role_counts`），取不到才回落到
    全场景平台总数（`_platform_count_hint`）。多域需求里全场景总数远大于单型
    数量，拿它当上限会把“红方 2 架战斗机”的两条重复声明判成分批相加成 4 架。

    同名但**不同阵营**无法合并（两侧各有各的“战斗机”），保留并改名。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求，用于判断重复还是拆分。
    """
    hint = _platform_count_hint(requirement)
    role_hints = _declared_role_counts(requirement)
    groups: dict[tuple[str, str], list[PlatformSpec]] = {}
    order: list[tuple[str, str]] = []
    for platform in laydown.platforms:
        key = (platform.side, platform.name)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(platform)

    kept: list[PlatformSpec] = []
    for key in order:
        items = groups[key]
        first = items[0]
        if len(items) > 1:
            counts = [item.count for item in items]
            total = sum(counts)
            # 角色名在模型漏填时为空，此时只能退回全场景总数
            role_limit = role_hints.get((first.side, first.role), 0) if first.role else 0
            limit = role_limit or hint
            repeat = limit and total > limit and len(set(counts)) == 1
            kept_count = counts[0] if repeat else total
            capped = min(kept_count, MAX_PLATFORM_COUNT)
            suffix = (
                ""
                if capped == kept_count
                else f"（原 {kept_count}，超过单平台上限 {MAX_PLATFORM_COUNT} 已截断）"
            )
            laydown.auto_notes.append(
                f"{first.name}（{first.side}）重复声明 {len(items)} 次，"
                f"按{'同一份声明去重' if repeat else '分批相加'}合并为 {capped}{suffix}"
            )
            # 合并后仍受单平台实例上限约束；超过时截断并留痕，不能把非法值带进渲染
            first.count = capped
        kept.append(first)

    # 同名不同阵营：后者改名，避免实例名与 platform_type 撞车
    seen: dict[str, int] = {}
    for platform in kept:
        index = seen.get(platform.name, 0)
        seen[platform.name] = index + 1
        if index:
            old = platform.name
            platform.name = f"{old}_{index + 1}"
            laydown.auto_notes.append(f"{old} 在多个阵营同名，已改名为 {platform.name}")
    laydown.platforms = kept


def _apply_formation_spacing(laydown: Laydown, requirement: str) -> None:
    """需求写明的编队间距要落到 `spacing_km`，不能只靠模型自己填。

    之前 `_formation_target` 只被「编队间距」检查用来判对错，没有任何一处把
    需求值写进结构：模型填 10 km 就按 10 km 展开，然后检查判“5 km 不符”，
    整条用例白跑。需求值是事实，像弹量与射程一样确定性落地。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    want, side = _formation_target(requirement)
    if not want:
        return
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        if platform.count <= 1 or platform.spacing_km == want:
            continue
        laydown.auto_notes.append(
            f"{platform.name} 编队间距按需求从 {platform.spacing_km:g} km 改为 {want:g} km"
        )
        platform.spacing_km = want


def parse_laydown(requirement: str) -> tuple[Laydown, str]:
    """把自然语言解析成部署态，失败或兵力残缺时重试一次。

    Args:
        requirement: 用户原始需求。

    Returns:
        部署态与错误信息；成功时错误为空字符串。
    """
    prompt = f"【用户想定】\n{requirement}"
    error = ""
    for _ in range(3):
        try:
            raw = chat(
                LAYDOWN_SYSTEM + (f"\n上一次校验失败：{error}" if error else ""),
                prompt,
                json_mode=True,
            )
            laydown = Laydown.model_validate(_sanitize_payload(json.loads(raw)))
            # 需求没写探测距离时清掉模型自填的值，避免把默认参数当成需求
            if not RADAR_RANGE_RE.search(requirement):
                laydown.radar_range_km = None
            _merge_duplicate_names(laydown, requirement)
            # 绝对坐标优先于模型自造的相对关系，必须在解析航路之前清
            _drop_unrequested_relative(laydown, requirement)
            # 同坐标的单实例声明合并成一条，否则编队间隔无从展开
            _merge_sibling_declarations(laydown)
            # 先把互相引用解开，再按依赖重排；两者都是书写顺序问题，不是语义
            _break_anchor_cycles(laydown, requirement)
            # 锚点写成实例名（red_destroyer_1）时先归一：count>1 的声明在结构里
            # 只叫 red_destroyer，照抄实例名会让整份结构判“锚点不存在”
            _normalize_anchors(laydown)
            # 需求点名具体角色（侦察卫星）而平台只写了上位角色（卫星）时升级，
            # 否则语义检查每轮都判“没有对应 role”，重试永远过不去
            _upgrade_declared_roles(laydown, requirement)
            # 补平台必须早于语义检查：模型把两个型号并成一条声明时，
            # 语义检查直接报“只解析出 N 个”，根本轮不到后面的归一化
            _complete_declared_units(laydown, requirement)
            problem = _order_by_anchors(laydown)
            if problem:
                error = problem
                continue
        except (json.JSONDecodeError, ValueError) as exc:
            # pydantic 的 ValidationError 属于 ValueError，一并按解析失败处理
            error = str(exc)[:500]
            continue
        problem = _semantic_problem(laydown, requirement)
        if not problem:
            _normalize(laydown, requirement)
            return laydown, ""
        error = problem
    return Laydown(scenario=requirement.strip()[:100]), error


def _contract_of(laydown: Laydown) -> ScenarioContract:
    """把部署声明转成验收契约，让既有检查项直接可用。

    期望事件由装备推导：谁有雷达就验探测、谁有干扰机就验干扰、谁有通信
    就验通联。部署态不对交战结果作要求，所以不推导 fire/hit/kill。
    """
    platforms: list[ContractPlatform] = []
    for platform in laydown.platforms:
        platforms.append(
            ContractPlatform(
                side=platform.side,
                domain=platform.domain,
                count=platform.count,
                main_entity=platform.name,
                sensors=[
                    {"radar": "雷达", "eoir": "光电", "esm": "电子侦察"}[item]
                    for item in platform.equipment
                    if item in {"radar", "eoir", "esm"}
                ],
                weapons=[
                    label
                    for item, label in (
                        ("jammer", "干扰机"),
                        ("aam", "武器"),
                        ("sam", "武器"),
                        # 直瞄火炮在契约里同样是“有武器”，验收只问有没有开火事件
                        ("gun", "武器"),
                    )
                    if item in platform.equipment
                ],
            )
        )

    # 不对具体某一方的事件提期望：部署态里“蓝方雷达被红方干扰压制”
    # 是合理结果，按方判会误伤。功能是否工作由 deploy 里的整体检查负责。
    expectations: list[Expectation] = []

    return ScenarioContract(
        summary=laydown.scenario,
        duration_sec=laydown.duration_sec,
        platforms=platforms,
        expectations=expectations,
    )


REPAIR_LAYDOWN_SYSTEM = LAYDOWN_SYSTEM + """
这次是修正任务：上一次生成的部署结构没有通过验收，失败原因随消息给出。
请只输出修正后的完整 JSON，保持结构不变，只改导致失败的部分，不要解释。
"""

# 块级补丁：让模型只报"改哪几个字段"，比整份重写省一半输出、也更容易守住
# 已经对的部分（整份重写经常顺手改坏原本通过的字段）
REPAIR_PATCH_SYSTEM = """你是 AFSIM 部署结构的补丁生成器。上一次部署没有通过验收，
请只输出修改补丁，不要输出完整结构，不要解释。

输出格式：
{"laydown": {"<顶层字段>": <新值>},
 "ops": [{"platform": "<已存在的平台名>", "set": {"<字段>": <新值>}}],
 "remove": ["<平台名>"]}

- 顶层字段：scenario、duration_sec、radar_frequency_mhz、radar_range_km；
- 平台字段：role、domain、equipment、count、route、relative、spacing_km、
  spacing_bearing_deg、commander、weapon_quantity、weapon_range_km、
  magazine_depth、reload_increment、wave_count、wave_interval_sec、wave_intervals；
- 不能新增平台；需要换位置就给 route（每点含 lat/lon/alt_m，首点带 speed_kts）；
- 只改导致失败的字段，能改一个字段就不要重写 route；数组字段整段替换。
"""

# 修复轮预算：两次足够覆盖“首轮漏平台 + 修完又踩装备约束”这类连锁问题，
# 再多会显著拉长单例耗时，而收益主要来自第一轮
REPAIR_BUDGET = 2


def _event_timeline(summary) -> str:
    """把 evt 里各类事件的首次时刻压成一行。

    检查项只说“没有发射”，看不出是没探测到还是射程外；带上时间线，
    修复轮才能判断该改装备、改位置还是改射程。

    Args:
        summary: `EvtSummary` 或 None。

    Returns:
        形如“首次探测 0s，首次发射 6s”的说明；没有事件时为空串。
    """
    if summary is None:
        return ""
    labels = (
        ("detections", "首次探测"),
        ("fires", "首次发射"),
        ("hits", "首次命中"),
        ("kills", "首次毁伤"),
        ("jammings", "首次干扰"),
        ("messages", "首次通信"),
    )
    parts = [
        f"{label} {items[0]['time']:g}s"
        for field_name, label in labels
        if (items := getattr(summary, field_name, None))
    ]
    return "，".join(parts)


def _failure_brief(attempt: dict) -> str:
    """把一次失败的证据压成一段可回灌给模型的说明。

    只列“哪条检查没过”对 7B 帮助有限，模型不知道该改哪个字段；补上运行
    证据与事件时间线后，“探测 0 次”“发射 0 次”“命中 0 次”能直接指向
    装备、位置或射程。

    Args:
        attempt: `_attempt` 的结果字典。

    Returns:
        不超过 1600 字的失败说明。
    """
    lines: list[str] = []
    if not attempt["mission"]["ok"]:
        errors = attempt["mission"].get("errors") or ["mission.exe 执行失败"]
        lines.append(
            "mission.exe 报错：" + "；".join(str(item)[:120] for item in errors[:4])
        )
    failed = [check for check in attempt["checks"] if not check["ok"]]
    if failed:
        lines.append(
            "未通过的检查："
            + "；".join(
                f"{check['name']}（{check['detail'][:80]}）" for check in failed[:8]
            )
        )
    evidence = attempt.get("evidence") or {}
    if evidence:
        lines.append(
            "运行证据：仿真 {last:g}s，探测 {detect} 次，发射 {fires} 次，命中 {hits} 次，"
            "毁伤 {kills} 个，干扰 {jam} 次，通信 {msg} 条，最大 J/S {js:g} dB".format(
                last=evidence.get("last_time_sec") or 0.0,
                detect=evidence.get("detections") or 0,
                fires=evidence.get("fires") or 0,
                hits=evidence.get("hits") or 0,
                kills=evidence.get("kills") or 0,
                jam=evidence.get("jammings") or 0,
                msg=evidence.get("messages") or 0,
                js=evidence.get("max_jammer_js_db") or 0.0,
            )
        )
    timeline = attempt.get("timeline") or ""
    if timeline:
        lines.append("事件时间线：" + timeline)
    return "\n".join(lines)[:1600]


def _repair_worthy(attempt: dict) -> bool:
    """判断这次失败值不值得回灌模型修结构。

    行为片段失败重写部署没用（片段有自己的重试）；mission 成功且只有行为项
    失败时直接跳过，省一次生成。
    """
    failed = [check for check in attempt["checks"] if not check["ok"]]
    if not failed:
        return not attempt["mission"]["ok"]
    if attempt["mission"]["ok"] and all(
        check["name"].startswith("行为") for check in failed
    ):
        return False
    return True


def _apply_patch(laydown: Laydown, patch: dict) -> tuple[Laydown | None, str]:
    """把块级补丁应用到现有结构上，返回新结构。

    补丁只描述“哪个平台改哪个字段”，已经对的平台与字段原样保留——这正是
    整份重写最容易搞坏的地方。应用后统一走一次 `model_validate`，让
    pydantic 重新校验取值范围，而不是把非法值直接写进结构。

    Args:
        laydown: 上一次的结构。
        patch: 模型输出的补丁字典。

    Returns:
        (补丁后的结构或 None, 失败原因)。
    """
    if not isinstance(patch, dict):
        return None, "补丁不是 JSON 对象"
    ops = patch.get("ops") or []
    remove = patch.get("remove") or []
    top = patch.get("laydown") or {}
    if not isinstance(ops, list) or not isinstance(remove, list) or not isinstance(top, dict):
        return None, "ops/remove/laydown 的类型不对"
    if not ops and not remove and not top:
        return None, "补丁为空"
    data = laydown.model_dump()
    platforms = {item["name"]: item for item in data["platforms"]}
    for field, value in top.items():
        if field not in Laydown.model_fields:
            return None, f"未知顶层字段 {field}"
        data[field] = value
    for op in ops:
        if not isinstance(op, dict):
            return None, "ops 里的条目必须是对象"
        name = op.get("platform")
        if name not in platforms:
            return None, f"补丁指向不存在的平台 {name}"
        changes = op.get("set") or {}
        if not isinstance(changes, dict) or not changes:
            return None, f"{name} 的补丁没有 set"
        for field, value in changes.items():
            if field not in PlatformSpec.model_fields:
                return None, f"未知平台字段 {field}"
            platforms[name][field] = value
    for name in remove:
        if name not in platforms:
            return None, f"删除不存在的平台 {name}"
        data["platforms"] = [item for item in data["platforms"] if item["name"] != name]
    try:
        return Laydown.model_validate(data), ""
    except ValueError as exc:
        return None, f"补丁应用后结构非法：{str(exc)[:200]}"


def _repair_laydown(
    requirement: str, laydown: Laydown, brief: str
) -> tuple[Laydown | None, str, list[dict]]:
    """按失败原因修正部署结构：先试块级补丁，不成立再整份重写。

    Args:
        requirement: 用户原始需求。
        laydown: 上一次的结构。
        brief: `_failure_brief` 生成的失败说明。

    Returns:
        (修正后的结构或 None, 跳过原因, 补丁内容)；补丁为空表示走了整份重写。
    """
    prompt = (
        f"【用户想定】\n{requirement}\n\n"
        f"【上一次的部署结构】\n{laydown.model_dump_json(indent=1)}\n\n"
        f"【失败原因】\n{brief}"
    )
    try:
        patch = json.loads(chat(REPAIR_PATCH_SYSTEM, prompt, json_mode=True))
    except (json.JSONDecodeError, ValueError):
        patch = None
    if patch is not None:
        fixed, patch_error = _apply_patch(laydown, patch)
        if fixed is not None:
            _merge_duplicate_names(fixed, requirement)
            problem = _semantic_problem(fixed, requirement)
            if not problem:
                _normalize(fixed, requirement)
                return fixed, "", [patch]
            patch_error = f"补丁后仍有语义问题：{problem}"
    else:
        patch_error = "补丁不是合法 JSON"
    # 补丁不成（模型没按格式给、指向不存在的平台、改完仍不合法）就退回整份重写
    try:
        raw = chat(REPAIR_LAYDOWN_SYSTEM, prompt, json_mode=True)
        fixed = Laydown.model_validate(_sanitize_payload(json.loads(raw)))
    except (json.JSONDecodeError, ValueError) as exc:
        return None, f"补丁失败（{patch_error}），整份重写也不合法：{str(exc)[:200]}", []
    _merge_duplicate_names(fixed, requirement)
    problem = _semantic_problem(fixed, requirement)
    if problem:
        return None, f"补丁失败（{patch_error}），整份重写仍有语义问题：{problem}", []
    _normalize(fixed, requirement)
    return fixed, "", []


def _files_text(files: dict[str, str]) -> str:
    """把工程全部文件按写入顺序拼起来，供契约检查读取声明。

    `evaluate` 检查的是“工程里有没有 end_time / 阵营 / 平台实例”，单文件链路
    只有 main.txt，蓝图链路还要把 globals 与组件文件一起给它——否则拆分之后
    的声明就“看不见”了。按 dict 插入顺序拼接，结果确定。

    Args:
        files: 文件名到内容的映射。

    Returns:
        合并后的工程文本。
    """
    return "\n".join(files.values())


def _attempt(
    laydown: Laydown,
    requirement: str,
    run_dir,
    with_behavior: bool,
    render_fn=None,
    check_patch=None,
) -> dict:
    """跑一次“渲染 → 静态检查 → mission → 验收”，产物写进 `run_dir`。

    Args:
        laydown: 本次尝试的部署结构。
        requirement: 用户原始需求。
        run_dir: 运行目录。
        with_behavior: 是否追加行为片段。
        render_fn: 渲染函数，默认 `render`；蓝图链路传它的三层渲染器。签名
            与 `render` 一致，返回文件名到内容的映射。
        check_patch: 检查项后处理钩子，接收 checks 列表并返回新列表；蓝图链路
            用它把“客户组件接管后不再成立的数值检查”降级为说明项。

    Returns:
        含 `files` / `behavior` / `mission` / `checks` / `evidence` /
        `contract` / `passed` 的结果字典。
    """
    files = (render_fn or render)(laydown)
    # 验收与火力判定都要用换算后的绝对坐标，算一次复用
    routes = resolve_routes(laydown)
    fragment = ""
    behavior: dict = {}
    if with_behavior:
        fragment, behavior_error = generate_behavior(requirement, laydown)
        if fragment:
            # 行为片段单独留痕，同时并进 main.txt 参与真正的编译
            files["behavior.txt"] = fragment
            files["main.txt"] = merge_behavior(files["main.txt"], fragment)
            behavior = describe_behavior(laydown, fragment)
        else:
            behavior = {"error": behavior_error}
    for name, text in files.items():
        path = run_dir / name
        # 蓝图链路会把组件放到 components/ 下，父目录必须先建出来
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    static_errors = (
        check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_instance_components(files)
    )
    mission: dict = {"ok": False, "errors": static_errors}
    mission_output = ""
    if not static_errors:
        result = run_mission(run_dir, timeout_sec=300)
        mission_output = result.output
        mission = {
            "ok": result.ok,
            "exit_code": result.exit_code,
            "elapsed_sec": round(result.elapsed_sec, 3),
            "errors": result.errors,
            "link_warnings": extract_link_warnings(result.output),
            "timed_out": result.timed_out,
        }
        (run_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")

    evt_path = find_evt(run_dir)
    summary = parse_evt(evt_path) if evt_path else None
    contract = _contract_of(laydown)
    checks, evidence = evaluate(contract, _files_text(files), summary)
    # 卫星的星下点/高度/倾角只能从平台遥测里取：evt 里没有周期性的位置事件
    evidence["orbit_samples"] = parse_orbit_states(mission_output)
    checks += _function_checks(laydown, evidence, routes, requirement)
    # 逐段检查都通过、链路却可能是断的：这里按同一阵营把四段串起来验收
    checks += _chain_checks(laydown, evidence, routes, requirement)
    # 契约是部署态反推出来的，这里再用需求原文卡一遍，避免自证
    checks += _requirement_checks(requirement, laydown)
    checks += _equipment_checks(requirement, laydown)
    checks += _physical_checks(laydown, routes)
    checks += _geometry_checks(requirement, laydown, routes)
    checks += _effect_checks(requirement, laydown, evidence)
    checks += _sequence_checks(requirement, summary, laydown)
    # 中途变速：目标速度要出现在需求时刻附近，不能只是“航路上有这个值”
    checks += _speed_event_checks(requirement, laydown)
    # 链接告警不阻塞引擎，但会让传感/通信静默失效，必须当成验收项
    link_warnings = mission.get("link_warnings") or []
    checks.append(
        _check(
            "构件链接",
            not link_warnings,
            "；".join(link_warnings) if link_warnings else "构件引用都有目标",
        )
    )
    if laydown.auto_notes:
        checks.append(_check("结构归一化", True, "；".join(laydown.auto_notes)))
    if with_behavior:
        checks.append(
            _check(
                "行为片段",
                bool(fragment),
                (
                    "编辑平台：" + "、".join(behavior.get("edited_platforms", []))
                    if fragment
                    else behavior.get("error", "未生成")
                ),
            )
        )
        if fragment:
            checks += _behavior_checks(
                fragment, files["main.txt"], evidence, requirement
            )

    if check_patch is not None:
        checks = check_patch(checks)

    return {
        "files": files,
        "behavior": behavior,
        "mission": mission,
        "checks": checks,
        "evidence": evidence,
        "timeline": _event_timeline(summary),
        "contract": contract,
        "passed": mission["ok"] and all(check["ok"] for check in checks),
    }


def deploy(
    requirement: str,
    run_id: str | None = None,
    with_behavior: bool = False,
    render_fn=None,
    chain: str = "laydown",
    meta: dict | None = None,
    check_patch=None,
) -> dict:
    """执行一次部署态生成与验收。

    解析、归一化、静态检查、mission 与三层验收全部复用，只有“结构怎么变成
    工程文件”这一步由 `render_fn` 决定：默认是单文件的 `render`，蓝图链路传
    三层渲染器。这样两条链路共用同一套验收口径，A/B 对比才有意义。

    Args:
        requirement: 用户自然语言需求。
        run_id: 指定运行标识；不传时按时间生成。
        with_behavior: 是否在态势之上追加行为层片段。
        render_fn: 渲染函数，签名 `(Laydown) -> dict[文件名, 内容]`。
        chain: 链路名，写进报告便于区分 `laydown` / `blueprint`。
        meta: 额外写进报告的字段（组件清单、客户覆盖等）。**不拷贝**：渲染器
            会把组件清单写进同一个字典，拷贝会让这些信息停在旧副本里。
        check_patch: 检查项后处理钩子，透传给 `_attempt`。

    Returns:
        含状态、部署结构、检查项与证据的摘要字典。
    """
    settings = get_settings()
    run_id = run_id or new_run_id(chain)
    run_dir = settings.runs_dir / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    # 早退分支也要带上行为层占位，先初始化避免未赋值就引用
    behavior: dict = {}
    extra = meta if meta is not None else {}

    capability = scan(requirement)
    (run_dir / "capabilities.json").write_text(
        json.dumps(capability.as_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    hard_unsupported = capability.hard
    soft_unsupported = capability.soft

    if hard_unsupported:
        # 明确不支持的需求不进入解析/渲染：否则“卫星”会被落成侦察机，
        # 跑完 mission 还可能判通过。这里直接如实失败。
        detail = capability.detail(hard_unsupported)
        laydown = Laydown(scenario=requirement.strip()[:100])
        (run_dir / "laydown.json").write_text(
            laydown.model_dump_json(indent=1), encoding="utf-8"
        )
        report = {
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "status": "failed",
            "parse_error": "",
            "laydown": laydown.model_dump(),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [f"能力边界不支持：{detail}"]},
            "checks": [_check("能力边界", False, detail)],
            "evidence": {},
            "repairs": [],
            "attempts": 0,
            "capabilities": capability.as_dict(),
            "run_dir": str(run_dir),
            **extra,
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report

    laydown, parse_error = parse_laydown(requirement)
    (run_dir / "laydown.json").write_text(
        laydown.model_dump_json(indent=1), encoding="utf-8"
    )
    if parse_error:
        (run_dir / "laydown_error.txt").write_text(parse_error, encoding="utf-8")

    if parse_error and not laydown.platforms and not soft_unsupported:
        # 解析彻底失败时不要拿空工程去跑，直接如实报错。
        # 软拦例外：需求本身就是不支持的编制，空工程正是“降级产物”，
        # 该继续走到渲染，让报告带 status=unsupported 而不是 failed。
        report = {
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "status": "failed",
            "parse_error": parse_error,
            "laydown": laydown.model_dump(),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [parse_error]},
            "checks": [],
            "evidence": {},
            "repairs": [],
            "attempts": 0,
            "capabilities": capability.as_dict(),
            "run_dir": str(run_dir),
            **extra,
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report

    attempt = _attempt(laydown, requirement, run_dir, with_behavior, render_fn, check_patch)
    if capability.approximated:
        # 近似项仍允许生成工程用于查看，但不能判通过
        check = _capability_check(capability, capability.approximated)
        if check:
            attempt["checks"].append(check)
            attempt["passed"] = False
    if soft_unsupported:
        # 软拦同样保留工程，但结论只能是 unsupported：编制被摊平成若干平台，
        # 态势能看，兵力关系不成立，不能算通过
        check = _capability_check(capability, soft_unsupported, "能力边界（软拦）")
        if check:
            attempt["checks"].append(check)
            attempt["passed"] = False
    repairs: list[dict] = []
    for round_no in range(1, REPAIR_BUDGET + 1):
        if capability.approximated or soft_unsupported:
            break
        if parse_error or attempt["passed"] or not _repair_worthy(attempt):
            break
        brief = _failure_brief(attempt)
        fixed, repair_error, patch = _repair_laydown(requirement, laydown, brief)
        if fixed is None:
            repairs.append(
                {
                    "attempt": round_no,
                    "reason": brief,
                    "status": "skipped",
                    "error": repair_error,
                }
            )
            break
        # 每轮都留痕：修正前的结构与工程，便于对比“模型改了什么”
        (run_dir / f"laydown.attempt{round_no}.json").write_text(
            laydown.model_dump_json(indent=1), encoding="utf-8"
        )
        (run_dir / f"main.attempt{round_no}.txt").write_text(
            attempt["files"]["main.txt"], encoding="utf-8"
        )
        laydown = fixed
        (run_dir / "laydown.json").write_text(
            laydown.model_dump_json(indent=1), encoding="utf-8"
        )
        attempt = _attempt(laydown, requirement, run_dir, with_behavior, render_fn, check_patch)
        repairs.append(
            {
                "attempt": round_no,
                "reason": brief,
                "status": "retried",
                "passed": attempt["passed"],
                # 补丁为空说明这一轮退回了整份重写，报告里能看出用的是哪条路
                "patch": patch,
                "mission_errors": attempt["mission"]["errors"][:5],
            }
        )

    passed = not parse_error and attempt["passed"]
    if soft_unsupported:
        # 软拦的工程照常产出，但结论必须如实记 unsupported；这是唯一一个
        # status 与 mission 可以不一致的状态：mission 跑通只说明语法成立
        status = "unsupported"
    else:
        status = "passed" if passed else "failed"
    report = {
        "run_id": run_id,
        "requirement": requirement,
        "chain": chain,
        "status": status,
        "parse_error": parse_error,
        "laydown": laydown.model_dump(),
        "behavior": attempt["behavior"],
        "contract": attempt["contract"].model_dump(),
        "mission": attempt["mission"],
        "checks": attempt["checks"],
        "evidence": attempt["evidence"],
        "repairs": repairs,
        "attempts": 1 + sum(1 for item in repairs if item["status"] == "retried"),
        "capabilities": capability.as_dict(),
        "run_dir": str(run_dir),
        **extra,
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _indirect_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """间瞄弹道检查：命中的飞行时间要够长，证明走的是弧线而不是直瞄。

    只有真的命中才判；没命中时「火力交战」已经判失败了，这里不重复报。

    Args:
        laydown: 部署结构。
        evidence: `parse_evt` 汇总出的证据。

    Returns:
        检查项列表（0–1 项）。
    """
    if not any(
        {"artillery", "rocket", "mortar"} & set(platform.equipment)
        for platform in laydown.platforms
    ):
        return []
    flights = evidence.get("indirect_flights") or []
    if not flights:
        return []
    return [
        _check(
            "间瞄射击",
            max(flights) >= 10.0,
            f"命中飞行时间 {min(flights):g}–{max(flights):g} s（弧线弹道要求 ≥10 s）",
        )
    ]


def _tbm_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """弹道导弹检查：命中的飞行时间必须够长，证明是高抛弹道。

    与间瞄共用 `indirect_flights`（按 Engagement 配对）；只有真的命中才判，
    没命中时「火力交战」已经判失败。

    Args:
        laydown: 部署结构。
        evidence: `parse_evt` 汇总出的证据。

    Returns:
        检查项列表（0–1 项）。
    """
    if not any("tbm" in platform.equipment for platform in laydown.platforms):
        return []
    flights = evidence.get("indirect_flights") or []
    if not flights:
        return []
    return [
        _check(
            "弹道导弹",
            max(flights) >= 60.0,
            f"命中飞行时间 {min(flights):g}–{max(flights):g} s（弹道要求 ≥60 s）",
        )
    ]


def _ground_fire_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """高炮/反坦克导弹弹道检查：用飞行时间区分“直瞄”与“制导”。

    两种弹的射程都是几公里，光看命中无法证明用的是对应构件：高炮若误用
    慢速制导弹会飞十几秒，反坦克导弹若退化成直瞄弹则一秒就到。探针实测
    高炮 3.47 s、反坦克导弹 15.63 s，这里留一倍余量做门限。只有真的命中
    才判，没命中时「火力交战」已经判失败。

    Args:
        laydown: 部署结构。
        evidence: `parse_evt` 汇总出的证据。

    Returns:
        检查项列表（0–2 项）。
    """
    flights = evidence.get("indirect_flights") or []
    if not flights:
        return []
    checks: list[dict] = []
    if any("spaa" in platform.equipment for platform in laydown.platforms):
        checks.append(
            _check(
                "高炮直瞄",
                min(flights) <= 6.0,
                f"命中飞行时间 {min(flights):g}–{max(flights):g} s"
                "（直线弹道要求 ≤6 s）",
            )
        )
    # 飞行时间门限来自地面发射探针（3 km / 15.63 s）。空中平台带初速、
    # 交战距离又短（武直打 2 km 内目标实测 0.77–1.37 s），拿同一个门限会误判，
    # 所以只对地面/水面发射的 atgm 生效；空中发射改由「火力交战」的命中数把关。
    if any(
        "atgm" in platform.equipment and platform.domain != "air"
        for platform in laydown.platforms
    ):
        checks.append(
            _check(
                "反坦克导弹",
                max(flights) >= 5.0,
                f"命中飞行时间 {min(flights):g}–{max(flights):g} s"
                "（制导弹道要求 ≥5 s）",
            )
        )
    return checks


def _space_checks(
    platforms: list[PlatformSpec],
    evidence: dict,
    routes: dict,
    laydown: Laydown,
) -> list[dict]:
    """卫星语义检查：星下点 / 轨道高度 / 倾角 / 过顶窗口。

    四条都用同一个证据源——平台类型自带的 `orbit_telemetry` 遥测（每 60 s
    一行星下点与高度）。只看“有探测事件”会把飞错位置、传感器关着的卫星
    也算通过；只看首帧又判不出椭圆与倾角，所以按样本序列算极值：

    - 星下点：首帧样本与需求坐标比对（TLE 卫星由根数决定，不按坐标核）；
    - 轨道高度：圆轨道看是否落在需求高度 ±3%；椭圆看近地点与远地点极值；
    - 倾角：|纬度| 不得超过倾角（飞不到更高纬度），覆盖够长时还要接近倾角；
    - 过顶窗口：探测事件的首末时刻（沿用既有口径）。

    Args:
        platforms: 场景里的卫星平台声明。
        evidence: `parse_evt` 汇总出的证据（含 `orbit_samples` 遥测）。
        routes: 换算后的绝对航路（卫星只有星下点）。
        laydown: 部署结构，用来看时长与阵营数。

    Returns:
        每个卫星 0–3 项检查，加最多 1 项过顶窗口检查。
    """
    checks: list[dict] = []
    samples = evidence.get("orbit_samples") or {}
    for platform in platforms:
        track = next(
            (samples[name] for name in instance_names(platform) if samples.get(name)),
            [],
        )
        if not track:
            checks.append(
                _check("卫星轨道", False, f"{platform.name} 没有轨道遥测样本")
            )
            continue
        first = track[0]
        # 星下点：TLE 卫星的星下点由根数与历元决定，需求坐标对它没有约束力
        if not platform.orbit_tle:
            point = (routes.get(platform.name) or platform.route or [None])[0]
            if point is not None:
                d_lat = abs(first["lat"] - point.lat)
                d_lon = abs(first["lon"] - point.lon)
                checks.append(
                    _check(
                        "卫星星下点",
                        d_lat <= 0.2 and d_lon <= 0.2,
                        f"首帧 {first['lat']:.2f}/{first['lon']:.2f}；"
                        f"需求 {point.lat:g}/{point.lon:g}",
                    )
                )
        alts = [sample["alt_km"] for sample in track]
        if platform.orbit_tle:
            # 根数卫星只看“能飞起来、高度合理”：星下点与倾角都由根数决定，
            # 椭圆/变轨参数已在归一化时清空
            checks.append(
                _check(
                    "卫星轨道",
                    min(alts) > 120.0,
                    f"高度 {min(alts):.0f}–{max(alts):.0f} km（两行根数推算）",
                )
            )
        elif platform.orbit_apo_alt_km:
            # 椭圆：近期点看最小值，远地点看最大值；采样窗口不够半周期时
            # 最大值可能还没到远地点，只卡“不超界”
            semi_major = (
                EARTH_RADIUS_KM
                + 0.5 * (platform.orbit_alt_km + platform.orbit_apo_alt_km)
            )
            period_sec = 2 * math.pi * math.sqrt(semi_major**3 / 398600.4418)
            reached = track[-1]["time"] - track[0]["time"] >= period_sec / 2
            near_ok = abs(min(alts) - platform.orbit_alt_km) <= 60.0
            far_ok = max(alts) <= platform.orbit_apo_alt_km * 1.08 and (
                not reached or max(alts) >= platform.orbit_apo_alt_km * 0.92
            )
            checks.append(
                _check(
                    "卫星轨道",
                    near_ok and far_ok,
                    f"高度 {min(alts):.0f}–{max(alts):.0f} km；"
                    f"需求近地点 {platform.orbit_alt_km:g}、远地点 "
                    f"{platform.orbit_apo_alt_km:g} km",
                )
            )
        elif platform.orbit_burn_sec is not None and platform.orbit_burn_dv_mps:
            # 变轨场景：点火前必须还在圆轨道上，点火后要有可见抬升。
            # 只卡“全程 ±3%”会把正确的变轨判成失败，只卡“有变化”又放过
            # 根本没点火的场景，所以按点火时刻切成两段分别判。
            burn = platform.orbit_burn_sec
            before = [sample["alt_km"] for sample in track if sample["time"] < burn]
            after = [sample["alt_km"] for sample in track if sample["time"] >= burn]
            pre_ok = all(
                abs(alt - platform.orbit_alt_km) / platform.orbit_alt_km <= 0.03
                for alt in before
            ) if before else True
            # 点火后至少观察 300 s 才判抬升：太短的窗口里抬高量还小于数值噪声
            long_enough = bool(after) and track[-1]["time"] - burn >= 300.0
            post_ok = (
                max(after) >= platform.orbit_alt_km + 50.0 if long_enough else True
            )
            checks.append(
                _check(
                    "卫星轨道",
                    pre_ok and post_ok and bool(after),
                    f"点火前 {min(before) if before else 0:.0f}–"
                    f"{max(before) if before else 0:.0f} km、点火后 "
                    f"{min(after) if after else 0:.0f}–{max(after) if after else 0:.0f} km；"
                    f"需求 {platform.orbit_alt_km:g} km + Δv "
                    f"{platform.orbit_burn_dv_mps:g} m/s",
                )
            )
        else:
            # 圆轨道判“地心半径”，不判椭球高度：极轨上椭球高度随纬度必然
            # 起伏 ±20 km（几何关系，不是漂移），拿它判 550 km 会把正确轨道
            # 判成失败——飞得越久覆盖纬度越多，误判越稳定。地心半径是
            # 圆轨道的不变量，偏心一眼就能看出来。
            radii = [
                geocentric_radius_km(sample["lat"], sample["alt_km"])
                for sample in track
            ]
            anchor_lat = (
                first["lat"]
                if platform.orbit_tle
                else (routes.get(platform.name) or platform.route or [first])[0].lat
            )
            target_radius = geocentric_radius_km(
                anchor_lat, platform.orbit_alt_km
            )
            drift = max(abs(value - target_radius) for value in radii)
            checks.append(
                _check(
                    "卫星轨道",
                    drift / target_radius <= 0.01,
                    f"地心半径偏差 {drift:.0f} km、起伏 "
                    f"{max(radii) - min(radii):.0f} km（目标 {target_radius:.0f} km）；"
                    f"椭球高度 {min(alts):.0f}–{max(alts):.0f} km；"
                    f"需求 {platform.orbit_alt_km:g} km",
                )
            )
        # 倾角：纬度极值不能超过倾角（极轨/顺行都成立），窗口够长时要接近它
        max_lat = max(abs(sample["lat"]) for sample in track)
        incl = platform.orbit_incl_deg
        span_ok = True
        if incl <= 89.0 and laydown.duration_sec >= 6000:
            span_ok = max_lat >= incl - 3.0
        checks.append(
            _check(
                "卫星倾角",
                max_lat <= incl + 0.5 and span_ok,
                f"|纬度| 峰值 {max_lat:.1f} 度；需求倾角 {incl:g} 度",
            )
        )
    # 过顶窗口只对“星下点由需求给定”的卫星成立：TLE 卫星的轨道由根数锁定，
    # 目标在不在其地面轨迹下方是需求作者管不了的事，硬判会让正确的根数失败
    if (
        len(laydown.sides) >= 2
        and laydown.duration_sec >= 30
        and any(not platform.orbit_tle for platform in platforms)
    ):
        detected = evidence.get("detected_attempts") or 0
        first_detected = evidence.get("first_detected_sec")
        last_detected = evidence.get("last_detected_sec")
        window = (
            f"{first_detected:g}–{last_detected:g} s"
            if first_detected is not None and last_detected is not None
            else "无"
        )
        checks.append(
            _check(
                "卫星探测", detected > 0, f"探测到 {detected} 次，窗口 {window}"
            )
        )
    return checks


def _function_checks(
    laydown: Laydown,
    evidence: dict,
    routes: dict | None = None,
    requirement: str = "",
) -> list[dict]:
    """检查各装备是否真的在运行。

    只问“有没有产生事件”，不问是哪一方、压没压制成功——部署态关心的是
    初始态势搭得对不对，战术胜负留给后续交战阶段。

    Args:
        laydown: 部署结构。
        evidence: evt 解析出的证据。
        routes: 绝对航路表；不传时退回声明里的原始航路。

    Returns:
        检查项列表。
    """
    routes = routes or {p.name: p.route for p in laydown.platforms}
    checks: list[dict] = []
    sides = laydown.sides
    # 单平台、单阵营时没有对端：探测与干扰本来就该是 0 次，
    # 这种场景不能因为"没产生事件"判失败
    instances = sum(platform.count for platform in laydown.platforms)
    engaging = len(sides) >= 2 and instances >= 2
    if engaging and any(laydown.has_equipment(side, "radar") for side in sides):
        # 只数“真的挂雷达的平台”的尝试：卫星的对地传感器也会刷
        # SENSOR_DETECTION_ATTEMPT，混在一起会让地面雷达白捡一次通过
        radar_names = {
            name
            for platform in laydown.platforms
            if "radar" in platform.equipment
            for name in instance_names(platform)
        }
        by_actor = evidence.get("attempts_by_actor") or {}
        attempts = (
            sum(count for actor, count in by_actor.items() if actor in radar_names)
            if by_actor
            else evidence.get("detect_attempts") or 0
        )
        # 探测距离是场景级参数（需求写“探测 200 公里”时落在 laydown 上）
        radar_range = laydown.radar_range_km or DEFAULT_RADAR_RANGE_NM * 1.852
        radar_sides = {
            platform.side for platform in laydown.platforms if "radar" in platform.equipment
        }
        points = _instance_points(laydown, routes)
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] in radar_sides or second[0] in radar_sides)
            ),
            default=float("inf"),
        )
        if not math.isfinite(nearest):
            checks.append(
                {
                    "name": "雷达挂载",
                    "ok": True,
                    "detail": "无对端地面/空中目标（卫星不计入），只验挂载",
                }
            )
        elif nearest > radar_range:
            checks.append(
                {
                    "name": "雷达挂载",
                    "ok": True,
                    "detail": f"敌方最近 {nearest:.0f} km，超出 {radar_range:g} km "
                    "探测距离，只验挂载",
                }
            )
        else:
            checks.append(
                {
                    "name": "雷达探测",
                    "ok": attempts > 0,
                    "detail": f"探测尝试 {attempts} 次，最远 "
                    f"{evidence.get('max_detect_range_km', 0.0):g} km",
                }
            )
    if engaging and any(laydown.has_equipment(side, "jammer") for side in sides):
        jammings = evidence.get("jammings") or 0
        checks.append(
            {
                "name": "干扰发射",
                "ok": jammings > 0,
                "detail": f"干扰尝试 {jammings} 次，最大 J/S "
                f"{evidence.get('max_jammer_js_db', 0.0):g} dB",
            }
        )
    checks += _indirect_checks(laydown, evidence)
    checks += _tbm_checks(laydown, evidence)
    checks += _ground_fire_checks(laydown, evidence)
    space_platforms = [
        platform for platform in laydown.platforms if platform.domain == "space"
    ]
    if space_platforms:
        checks += _space_checks(space_platforms, evidence, routes, laydown)
    fire_platforms = [
        platform
        for platform in laydown.platforms
        if set(FIRE_EQUIPMENT) & set(platform.equipment)
    ]
    if _arm_only_without_emitter(laydown, fire_platforms):
        checks.append(
            {
                "name": "反辐射目标",
                "ok": True,
                "detail": "敌方没有雷达/干扰源，反辐射弹只验挂载、不要求开火",
            }
        )
    elif fire_platforms and engaging:
        # 射程 12 km 内才要求真的开火；部署相距几十公里时只验挂载。
        # 这里用换算后的实例位置，相对部署的平台不能拿 (0,0) 占位坐标去算
        points = _instance_points(laydown, routes)
        fire_sides = {platform.side for platform in fire_platforms}
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] in fire_sides or second[0] in fire_sides)
            ),
            default=float("inf"),
        )
        # 交战门限按平台声明（需求给射程就按需求，否则按弹种默认）；部署更远时只验挂载
        weapon_range = max(_fire_range_km(platform) for platform in fire_platforms)
        if nearest <= weapon_range:
            fires = evidence.get("fires") or 0
            checks.append(
                {
                    "name": "火力交战",
                    "ok": fires > 0,
                    "detail": f"发射 {fires} 次，命中 {evidence.get('hits') or 0} 次，"
                    f"摧毁 {evidence.get('kills') or 0} 个",
                }
            )
        else:
            checks.append(
                {
                    "name": "火力挂载",
                    "ok": True,
                    "detail": f"最近敌方 {nearest:.0f} km，超出 {weapon_range:g} km "
                    "交战距离，只验挂载",
                }
            )

    # 同方只有一个通信节点时没有对端，发不出消息是正常的。这里必须按**同一方**
    # 算“有没有航迹”：全局口径会要求“探测方只有 1 个节点、另一方有 2 个节点
    # 却没航迹”的场景发消息，实际无从发出（实测 g100/g68 被这样误判）
    det_by_actor = evidence.get("detections_by_actor") or {}
    msg_by_actor = evidence.get("messages_by_actor") or {}
    # 只有需求明确要求组网/共享时才判“必须发出消息”；没要求组网时，
    # 有消息就验送达率，没消息也不算失败——航迹是否上报不属于该场景的要求
    c2_sides = _c2_sides(requirement) if requirement else set()
    for side in sides:
        members = laydown.of_side(side)
        nodes = [
            item for item in members if "comm" in item.equipment or item.commander
        ]
        if sum(item.count for item in nodes) < 2:
            continue
        track_names = {
            name
            for platform in members
            if SENSOR_ITEMS & set(platform.equipment)
            for name in instance_names(platform)
        }
        tracks = sum(det_by_actor.get(name, 0) for name in track_names)
        # 本方没有航迹就没有可共享的内容，0 条消息是合理的
        if tracks == 0:
            continue
        sent = sum(
            msg_by_actor.get(name, 0)
            for platform in nodes
            for name in instance_names(platform)
        )
        delivery = evidence.get("comm_delivery_ratio", 0.0)
        if side in c2_sides:
            checks.append(
                {
                    "name": "通信链路",
                    "ok": sent > 0,
                    "detail": f"{side} 消息 {sent} 条（需求要求组网），送达率 "
                    f"{delivery:g}",
                }
            )
        elif sent:
            checks.append(
                {
                    "name": "通信链路",
                    "ok": delivery >= 0.9,
                    "detail": f"{side} 消息 {sent} 条，送达率 {delivery:g}",
                }
            )
    return checks


# L2 链闭合：需求写了组网/通信才按“链”验收，纯火力场景交给「火力交战」。
# 刻意不收“指挥”：它和平台角色“指挥所/指挥车”同形，“蓝方 1 个指挥所在
# 20 公里外”是目标而不是组网要求，混进来会把一批火力用例判成链路失败。
CHAIN_REPORT_WORDS = ("通信", "数据链", "组网", "上报", "共享", "协同", "联通")
SENSOR_ITEMS = frozenset({"radar", "eoir", "esm"})
WEAPON_ITEMS = frozenset(
    {"aam", "sam", "gun", "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm"}
)


def _c2_sides(requirement: str) -> set[str]:
    """需求里点名要求组网/通信的那几方。

    “指挥所/指挥车”是平台角色而不是组网要求，所以判据只看
    `CHAIN_REPORT_WORDS`；取该词所在小句的阵营。

    Args:
        requirement: 用户原始需求。

    Returns:
        需要验链的阵营集合；需求没提组网时为空。
    """
    sides: set[str] = set()
    for word in CHAIN_REPORT_WORDS:
        start = 0
        while (index := requirement.find(word, start)) >= 0:
            side = _side_before(requirement, index)
            if side:
                sides.add(side)
            start = index + len(word)
    return sides


def _nearest_enemy_km(
    laydown: Laydown, side: str, routes: dict
) -> float | None:
    """该方到最近敌方平台的直线距离；没有对端时返回 None。

    卫星不计入：星下点在地面，拿它算“最近敌方”会把 500 km 外的目标
    算成 0 km。

    Args:
        laydown: 部署结构。
        side: 阵营。
        routes: 绝对航路表。

    Returns:
        最近距离（公里）或 None。
    """
    mine = [p for p in laydown.of_side(side) if p.domain != "space"]
    others = [
        p for p in laydown.platforms if p.side != side and p.domain != "space"
    ]
    best: float | None = None
    for platform in mine:
        first = (routes.get(platform.name) or platform.route or [None])[0]
        if first is None:
            continue
        for other in others:
            point = (routes.get(other.name) or other.route or [None])[0]
            if point is None:
                continue
            distance = _point_distance(
                first.lat, first.lon, point.lat, point.lon
            )
            if best is None or distance < best:
                best = distance
    return best


def _chain_checks(
    laydown: Laydown, evidence: dict, routes: dict, requirement: str
) -> list[dict]:
    """L2 功能就绪：按同一阵营核对“传感→跟踪→上报→交战”是否闭合。

    既有检查各看一段：「雷达探测」只问有没有探测尝试、「通信链路」只问全场景
    有没有消息、「行为开火」只问有没有发射。三段各自通过而链路其实是断的——
    最典型的是雷达站形成航迹却没组网：探测通过、通信因另一方发消息而通过，
    报告里看不出这台雷达的航迹从来没上报过。

    这里按**同一方**把四段串起来，缺哪一段就指名哪一段。只在该方请求了
    组网（需求里有 `CHAIN_REPORT_WORDS`）时验收；纯火力场景交给「火力交战」，
    避免同一件事报两遍。

    Args:
        laydown: 部署结构。
        evidence: evt 汇总证据（含按平台的探测/上报/发射计数）。
        routes: 绝对航路表。
        requirement: 用户原始需求。

    Returns:
        每个需要验链的阵营一条检查项。
    """
    if not any(word in requirement for word in CHAIN_REPORT_WORDS):
        return []
    # 只验“需求让它组网的那一方”：另一方的航迹本来就不需要上报，
    # 拿它判失败等于凭空加要求（实测开局把蓝方也一起判了）
    c2_sides = _c2_sides(requirement)
    det_by_actor = evidence.get("detections_by_actor") or {}
    msg_by_actor = evidence.get("messages_by_actor") or {}
    fire_by_actor = evidence.get("fires_by_actor") or {}
    delivery = evidence.get("comm_delivery_ratio") or 0.0
    wants_fire = any(word in requirement for word in FIRE_WORDS)
    radar_range = laydown.radar_range_km or DEFAULT_RADAR_RANGE_NM * 1.852
    checks: list[dict] = []
    for side in laydown.sides:
        if c2_sides and side not in c2_sides:
            continue
        members = laydown.of_side(side)
        sensors = [p for p in members if SENSOR_ITEMS & set(p.equipment)]
        comms = [p for p in members if "comm" in p.equipment or p.commander]
        if not sensors or not comms:
            continue
        nearest = _nearest_enemy_km(laydown, side, routes)
        # 没有对端或对端在探测范围外时，探测为 0 是几何结果，不是链路问题
        if nearest is None or nearest > radar_range:
            continue
        detected = sum(
            det_by_actor.get(name, 0)
            for platform in sensors
            for name in instance_names(platform)
        )
        sent = sum(
            msg_by_actor.get(name, 0)
            for platform in comms
            for name in instance_names(platform)
        )
        segments = [f"探测 {detected} 次"]
        ok = detected > 0
        if detected == 0:
            segments.append("未形成航迹，上报与交战无从谈起")
        # 上报：有航迹却发不出消息，说明数据链没挂上或没进本方网络。
        # 只有一个通信节点时没有对端，发不出消息是正常的，不判失败
        if sum(p.count for p in comms) >= 2:
            reported = sent > 0 and delivery >= 0.9
            ok = ok and reported
            segments.append(
                f"上报 {sent} 条（送达 {delivery:.2f}）"
                if sent
                else "上报 0 条（有航迹但未组网/未挂数据链）"
            )
        else:
            segments.append("单通信节点，不验上报")
        shooters = [p for p in members if WEAPON_ITEMS & set(p.equipment)]
        if wants_fire and shooters:
            reach = max(
                (p.weapon_range_km or DEFAULT_WEAPON_RANGE_KM for p in shooters)
            )
            if nearest <= reach:
                fired = sum(
                    fire_by_actor.get(name, 0)
                    for platform in shooters
                    for name in instance_names(platform)
                )
                ok = ok and fired > 0
                segments.append(f"交战 {fired} 次（最近敌 {nearest:.0f} km）")
        checks.append(
            _check(
                "链路闭合",
                ok,
                f"{side}：{' / '.join(segments)}",
            )
        )
    return checks


# 事件时序：需求里这些词出现的先后，就是要求的事件顺序
SEQUENCE_ACTIONS = (    ("radar", ("发现", "探测", "搜索", "侦察", "识别")),
    ("jam", ("干扰", "压制")),
    ("fire", ("发射", "开火", "打击", "攻击", "拦截")),
    ("kill", ("摧毁", "击落", "命中")),
)
SEQUENCE_LABELS = {"radar": "探测", "jam": "干扰", "fire": "发射", "kill": "摧毁"}


def _requirement_sequence(requirement: str) -> list[str]:
    """按需求原文里关键词出现的先后，提取事件顺序（去重相邻重复）。

    Args:
        requirement: 用户原始需求。

    Returns:
        形如 `["radar", "jam", "fire"]` 的动作序列。
    """
    hits: list[tuple[int, str]] = []
    for key, words in SEQUENCE_ACTIONS:
        positions = [requirement.find(word) for word in words if word in requirement]
        if positions:
            hits.append((min(positions), key))
    chain: list[str] = []
    for _, key in sorted(hits):
        if not chain or chain[-1] != key:
            chain.append(key)
    return chain


def _first_event_time(summary, key: str) -> float | None:
    """某类事件的首次发生时间；没有事件返回 None。"""
    events = {
        "radar": summary.detections,
        "jam": summary.jammings,
        "fire": summary.fires,
        "kill": summary.kills,
    }.get(key) or []
    return events[0]["time"] if events else None


def _resolve_tbm_mix(laydown: Laydown) -> None:
    """弹道导弹发射车只保留 `tbm`：同平台的防空/直瞄/间瞄火力都移除。

    7B 看到“导弹”会给发射车补 `sam`，于是类型名和武器块里同时出现两套
    火力；弹道导弹发射车在 v1 就是单一用途平台，保留一种并留痕。

    Args:
        laydown: 部署结构，就地修改。
    """
    other_fire = (
        "aam", "sam", "arm", "gun", "spaa", "atgm", "artillery", "rocket", "mortar"
    )
    for platform in laydown.platforms:
        if "tbm" not in platform.equipment:
            continue
        dropped = [item for item in other_fire if item in platform.equipment]
        for item in dropped:
            platform.equipment.remove(item)
        if dropped:
            laydown.auto_notes.append(
                f"{platform.name} 为弹道导弹发射车，移除其它火力 {'、'.join(dropped)}"
            )


def _arm_only_without_emitter(
    laydown: Laydown, fire_platforms: list[PlatformSpec]
) -> bool:
    """反辐射弹是唯一火力、敌方又没有辐射源时，本来就不该开火。

    只在确定“没有任何雷达/干扰源”时放行；只要敌方有辐射源，仍按正常
    火力交战判，避免把“该开火却没打”洗成通过。

    Args:
        laydown: 部署结构。
        fire_platforms: 挂火力的平台。

    Returns:
        是否属于“反辐射弹对无辐射源目标”的情形。
    """
    other_fire = {
        "aam", "sam", "gun", "spaa", "atgm", "artillery", "rocket", "mortar", "tbm"
    }
    arm_platforms = [
        platform for platform in fire_platforms if "arm" in platform.equipment
    ]
    if not arm_platforms:
        return False
    arm_sides = {platform.side for platform in arm_platforms}
    # 同一方还挂着常规火力时，本函数不适用：那一方本来就该按常规交战判
    if any(
        platform.side in arm_sides and (other_fire & set(platform.equipment))
        for platform in fire_platforms
    ):
        return False
    return not any(
        platform.side not in arm_sides
        and ({"radar", "jammer"} & set(platform.equipment))
        for platform in laydown.platforms
    )


def _fire_within_envelope(laydown: Laydown) -> bool:
    """敌方是否已进入火力平台的交战范围（决定“发射”是不是本该发生）。"""
    fire_platforms = [
        platform
        for platform in laydown.platforms
        if set(FIRE_EQUIPMENT) & set(platform.equipment)
    ]
    if not fire_platforms:
        return False
    if _arm_only_without_emitter(laydown, fire_platforms):
        return False
    points = _instance_points(laydown, resolve_routes(laydown))
    nearest = min(
        (
            _point_distance(first[2], first[3], second[2], second[3])
            for index, first in enumerate(points)
            for second in points[index + 1 :]
            if first[0] != second[0]
        ),
        default=float("inf"),
    )
    weapon_range = max(_fire_range_km(platform) for platform in fire_platforms)
    return nearest <= weapon_range


def _sequence_checks(
    requirement: str, summary, laydown: Laydown | None = None
) -> list[dict]:
    """检查需求里声明的先后关系是否真的成立。

    部署态只关心“有没有发生”，含行为的需求往往还要求顺序，比如“雷达发现后
    才发射”“先干扰再发射”。这里按需求里关键词的出现顺序取动作链，再用事件
    时间戳做最小验证，不追求覆盖所有时序表达。

    Args:
        requirement: 用户原始需求。
        summary: `parse_evt` 的结果。
        laydown: 部署结构，用于判断“发射”是否本来就不该发生。

    Returns:
        检查项列表（0 或 1 项）。
    """
    chain = _requirement_sequence(requirement)
    if summary is None or len(chain) < 2:
        return []
    times = {key: _first_event_time(summary, key) for key in chain}
    # 敌方在射程外时本来就不该发射：把它从链条里摘掉，而不是整条放弃
    if (
        times.get("fire") is None
        and laydown is not None
        and not _fire_within_envelope(laydown)
    ):
        chain = [key for key in chain if key != "fire"]
    if len(chain) < 2:
        return []
    ordered_text = "→".join(SEQUENCE_LABELS[key] for key in chain)
    missing = [key for key in chain if times[key] is None]
    if missing:
        labels = "、".join(SEQUENCE_LABELS[key] for key in missing)
        return [
            _check("事件顺序", False, f"要求 {ordered_text}，但缺少{labels}事件")
        ]
    detail = "，".join(
        f"首次{SEQUENCE_LABELS[key]} {times[key]:g}s" for key in chain
    )
    ordered = all(
        times[first] <= times[second] for first, second in zip(chain, chain[1:])
    )
    return [_check("事件顺序", ordered, detail)]
