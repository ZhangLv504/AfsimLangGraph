"""自然语言需求到部署结构的解析、清洗与语义校验。"""

from typing import get_args
import httpx
from afsim_lg.adapters.models import get_gateway
from afsim_lg.assets.catalog import normalize as normalize_asset_text
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.requirement.extract_iads import extract_iads
from afsim_lg.domain.requirement.vocab import EXPLICIT_WAYPOINT_RE
from afsim_lg.laydown.roles import catalog_text
from afsim_lg.laydown.roles import role_mentioned
from afsim_lg.domain.rules.equipment import _upgrade_declared_roles_spec
from afsim_lg.laydown.behavior_compiler import has_controlled_behavior
from afsim_lg.ports.model import (
    ModelError,
    ModelGateway,
    ModelOutputError,
    NON_RETRYABLE_MODEL_ERRORS,
    validate_structured,
)
from afsim_lg.laydown.schema import Equipment, PlatformSpec
from afsim_lg.domain.tactics import UnmappedBehavior
from afsim_lg.laydown.schema import MAX_PLATFORM_COUNT
from afsim_lg.laydown.render import instance_names, total_instances
from afsim_lg.domain.rules.geometry import _complete_declared_units_spec
from afsim_lg.domain.rules.geometry import _order_by_anchors
from afsim_lg.domain.rules.geometry import _point_distance
from afsim_lg.laydown.roles import ROLES
from afsim_lg.domain.rules.quantities import _apply_declared_counts_spec, _declared_role_counts
from afsim_lg.laydown.capability import audit_residual
from afsim_lg.laydown.count_hint import _platform_count_hint
from afsim_lg.domain.rules.equipment import RADAR_RANGE_RE
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.laydown.roles import role_synonym
from afsim_lg.laydown.roles import REQUIRED_ROLE_WORDS
import math
import re
from afsim_lg.laydown.behavior_compiler import parse_behaviors
from afsim_lg.laydown.behavior_compiler import apply_behavior_payload
from afsim_lg.laydown.platforms import catalog_text as model_catalog_text
import json
from afsim_lg.laydown.schema import Laydown, SinglePointLaydown
from afsim_lg.domain.rules.geometry import _normalize_anchors
from afsim_lg.laydown.platforms import MODELS, model_by_key, model_by_name, model_mentioned
from afsim_lg.laydown.capability import split_clauses
from afsim_lg.domain.rules.geometry import _break_anchor_cycles_spec
from afsim_lg.domain.rules.geometry import _relative_grants
from afsim_lg.domain.rules.quantities import SIDE_TERMS, SIDE_WORDS
from afsim_lg.domain.rules.geometry import _relative_granted
from afsim_lg.laydown.roles import role_by_name
from afsim_lg.laydown.roles import IADS_ROLES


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
     "weapon_quantity": 4,
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
               {"lat": 30.3, "lon": 120.2, "alt_m": 8000}]},
    {"name": "blue_awacs", "side": "blue", "domain": "air",
     "relative": {"anchor": "red_fighter", "bearing_deg": 45, "distance_km": 100},
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 10000, "speed_kts": 350}]}
  ]
}

规则：
- 只输出上述 v1 子集字段；不要输出 schema_version、groups、networks、areas、missions，也不要把 equipment 写成对象。
- name 用英文小写加下划线，同一方内不重名；count 表示同型平台数量。
- 需求里每提到一个阵营，就必须为该阵营单独输出至少一个平台对象。写“蓝方 1 架战斗机在对面空域”时，要输出一个 side 为 blue 的独立平台，不能并入红方。
- 需求用“和/以及/、”并列多个平台时（如“2 架战斗机和 1 艘驱逐舰”），每个平台单独输出一个对象；水面舰艇、潜艇、地面雷达站同样是平台，不能因为它在句子里像背景描述就省略，也不要把两个不同角色合并成一个对象。
- domain 只能是 air / ground / surface / subsurface（卫星用 space）。
- equipment 只能取 radar（搜索雷达/SAR 合成孔径雷达）、eoir（光电红外侦察）、esm（电子侦察）、jammer（噪声干扰）、comm（数据链通信）、aam（空空导弹）、sam（地空导弹）、gun（直瞄火炮）、artillery（管式间瞄火炮）、rocket（多管火箭炮）、mortar（迫击炮）、spaa（自行高炮）、atgm（反坦克导弹）、arm（反辐射导弹）、tbm（弹道导弹）。
- 需求写“携带/挂载/装备 X 枚导弹”“具备打击能力”时，给对应平台加 aam（空中平台）或 sam（地面/水面平台）；只是“侦察”“干扰”“通信”就不要加火力。
- 火箭炮挂 rocket，自行火炮/榴弹炮挂 artillery，坦克/步战车挂 gun，迫击炮挂 mortar，自行高炮挂 spaa，反坦克导弹发射车挂 atgm；这些由角色自动补齐，不用手写。迫击炮/火箭炮/管式炮的射程填 weapon_range_km。
- 弹道导弹挂 tbm（只挂地面发射车），需求写“弹道导弹/战术弹道导弹”时才挂，射程 50–300 公里。
- 反辐射导弹挂 arm（只挂空中平台），需求写“反辐射/压制防空/SEAD”时才挂；挂 arm 后不要再加 aam/sam。它只打雷达/传感器开机的目标，雷达关机的目标不会发射。
- 需求写“分 N 批次/波次”“分批进入”时，给对应平台写 wave_count N、wave_interval_sec 间隔秒数（没写默认 30）；间隔可以写秒、分钟或小时（如“间隔 1 分钟”“每批 2 小时”），系统会换算成秒。count 表示总数，分批由 wave_count 拆分（2 架分 2 批 = 每批 1 架）；需求写“每批 N 架”时 count 填 N×批数（2 架一批、共 2 批 = count 4）；逐批间隔不同时（“间隔分别是 30 秒和 60 秒”），给 wave_intervals 按顺序写各段间隔，共「批数-1」项；同一方同型平台只写一个对象，不要为每批各写一个平台。
- 需求点名了具体机型（“歼-20”“F-35”“空警-500”这类）时填 model，取值见下面的机型清单；只写“战斗机”“预警机”这类类别时不要填 model。model 与 role 冲突时以型号为准，系统会按机型反推 role。
- 需求点名了具体装备型号（无论是否在下方 19 个内置机型里，如 AN/FPS-132、C-130J、苏-57、伯克级），把原文里的型号原词填进 model_mention；只写“战斗机/潜艇/雷达站”等类别时留空；经纬度、数量、时长与 ESM/EOIR/SAR 等装备缩写绝不是 model_mention。
- 需求写了弹量就填 weapon_quantity（如“4 枚”→ 4）；写了射程就填 weapon_range_km（如“射程 80 公里”→ 80）；写“每轮发射 N 枚”就在 magazine_depth 填 N，写“每次装填 M 枚”就在 reload_increment 填 M。需求没写射程就不要填 weapon_range_km，系统按弹种默认（AAM/SAM 40 km、反辐射 40 km、弹道导弹 300 km、反坦克导弹 4 km、高炮 6 km、直瞄炮 3 km）；弹量没写默认 2 枚。
- 需求提到"路径 / 航线 / 巡逻 / 突防 / 飞行"时，未明确列出途经点就只给起点和终点（2 个点，首点必须带 speed_kts）；含定时变速或延时转向时先给 2 点，由系统展开。明确列出的关键途经点不得省略，但严禁按等步长密铺大量航路点；只是"部署 / 驻守 / 阵地"就给一个点。
- 需求写明“朝北/朝南/朝向 45 度/航向 090”这类绝对朝向时，给对应平台填 heading_deg（正北 0，顺时针 0-360）；只写“向东飞行/巡逻”时用 route 表达，不要填 heading_deg。
- 需求写编制（“1 个装甲营下辖 3 个坦克连，每连 3 辆坦克”“2 个机步连，每连 4 辆步战车”）时，按**兵种**各输出一个平台对象即可（坦克→tank、机步/装步→ifv、炮兵→spg、火箭炮→mlrs），count 写需求里最后一个数字也行、写 1 也行——营/连/每连数量由系统按编制展开，不要自己乘出总数，也不要为每个连各写一个对象。
- 高度：飞机 6000-12000 米，地面与水面 0 米，潜艇 -100 米左右。
- 卫星（role 为 satellite / recon_satellite）：domain 填 space，route 只写**一个**星下点（lat/lon，不写 speed_kts、不写多点航路）。orbit_alt_km 是**轨道高度公里数**（如 550），不是纬度，别把“34 度北”填进来；orbit_incl_deg 是倾角度数。需求没写就不要填，系统会用默认值。
- 卫星的椭圆轨道把**远地点**高度填进 orbit_apo_alt_km（orbit_alt_km 此时是近地点），偏心率填 orbit_ecc（0-0.9）；需求粘了两行根数就原样抄进 orbit_tle（两行各 69 字符，不要加序号和引号）。同步/静止卫星不用填高度与倾角，系统按 35786 km、倾角 0 处理。需求写了“某秒变轨 + 速度增量”就填 orbit_burn_sec 与 orbit_burn_dv_mps。
- 卫星不做相对部署：写“在 34 度北 119 度东上空”就用绝对坐标，不要用 relative。
- 每一方至少有一个平台 commander 为 true，作为指挥节点。
- 阵营写法：红方 / 我方 = red，蓝方 / 敌方 = blue；绿方、白方为中立。输出 side 只能用 red/blue/green/white。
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
    + model_catalog_text(prompt_only=True) + "\n"
)


def _build_single_point_prompt(multi_prompt: str) -> str:
    """无多点途经航路需求时，只要求模型输出单个 position 对象，从语法上消除 route 数组死循环。"""
    replacements = (
        (
            '     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},\n'
            '               {"lat": 30.3, "lon": 120.2, "alt_m": 8000}]},',
            '     "position": {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}},',
        ),
        (
            '     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 10000, "speed_kts": 350}]}',
            '     "position": {"lat": 30.0, "lon": 120.0, "alt_m": 10000, "speed_kts": 350}}',
        ),
        (
            "- 只输出上述 v1 子集字段；不要输出 schema_version、groups、networks、areas、missions，也不要把 equipment 写成对象。",
            '- 只输出上述 v1 子集字段；不要输出 schema_version、groups、networks、areas、missions，不要输出 "route" 数组，也不要把 equipment 写成对象。',
        ),
        (
            '- 需求提到"路径 / 航线 / 巡逻 / 突防 / 飞行"时，未明确列出途经点就只给起点和终点（2 个点，首点必须带 speed_kts）；含定时变速或延时转向时先给 2 点，由系统展开。明确列出的关键途经点不得省略，但严禁按等步长密铺大量航路点；只是"部署 / 驻守 / 阵地"就给一个点。',
            '- 本想定未指定多点途经航路，每个平台只输出单个 "position" 对象（不要输出 "route" 数组）；移动平台（飞行/巡逻/突防/航行/潜航）填写 speed_kts，静止平台（部署/驻守/阵地/卫星）可省略 speed_kts；航向、巡逻闭环、迎面接近、转向与中途变速均由系统自动展开航路。',
        ),
        (
            "卫星（role 为 satellite / recon_satellite）：domain 填 space，route 只写**一个**星下点（lat/lon，不写 speed_kts、不写多点航路）。",
            "卫星（role 为 satellite / recon_satellite）：domain 填 space，position 只写星下点（lat/lon，不写 speed_kts）。",
        ),
        (
            "此时 route 只保留一个点，经纬度由系统覆盖，写参照平台的坐标即可，同样不要写 0,0。",
            "此时 position 写参照平台的坐标即可，同样不要写 0,0。",
        ),
    )
    prompt = multi_prompt
    for old, new in replacements:
        assert old in prompt, f"LAYDOWN_SYSTEM 缺少片段: {old[:30]}"
        prompt = prompt.replace(old, new, 1)
    return prompt


LAYDOWN_SYSTEM_SINGLE_POINT = _build_single_point_prompt(LAYDOWN_SYSTEM)


def _has_explicit_waypoints(requirement: str, spec: RequirementSpec) -> bool:
    """判断需求是否明确提供了多点途经航路；否则改走单点 position 抽取。"""
    if EXPLICIT_WAYPOINT_RE.search(requirement):
        return True
    grouped: dict[tuple[str | None, str], list[tuple[float, float]]] = {}
    for fact in spec.positions:
        if fact.role_key is None or fact.lat is None or fact.lon is None:
            continue
        bucket = grouped.setdefault((fact.side, fact.role_key), [])
        point = (float(fact.lat), float(fact.lon))
        if all(_point_distance(lat, lon, point[0], point[1]) >= 0.1 for lat, lon in bucket):
            bucket.append(point)
            if len(bucket) >= 2:
                return True
    return False


def _lift_route_relative(platform: dict) -> None:
    """把误写进 route 点的 relative 提升到平台级，丢掉无坐标的航路点。

    7B 在“从某平台方位 N 公里外接近”时，偶尔把 relative 写进 route[0]，
    航路点因此缺 lat/lon，整份 Laydown 校验失败。relative 的语义属于平台
    而不是航路点；提升后由几何 Pass 正常展开首点。
    """
    route = platform.get("route")
    if not isinstance(route, list):
        return
    lifted = None
    cleaned: list = []
    for point in route:
        if not isinstance(point, dict):
            cleaned.append(point)
            continue
        relative = point.get("relative")
        if not isinstance(relative, dict) and all(
            key in point for key in ("anchor", "bearing_deg", "distance_km")
        ):
            relative = {
                key: point[key]
                for key in ("anchor", "bearing_deg", "distance_km")
            }
        if not isinstance(relative, dict):
            cleaned.append(point)
            continue
        if lifted is None and not isinstance(platform.get("relative"), dict):
            lifted = relative
        if "lat" in point and "lon" in point:
            cleaned.append(
                {
                    key: value
                    for key, value in point.items()
                    if key not in {"relative", "anchor", "bearing_deg", "distance_km"}
                }
            )
    if lifted is not None:
        platform["relative"] = lifted
    if cleaned != route:
        platform["route"] = cleaned


_FACILITY_QUALIFIERS = ("指挥型", "指挥控制", "指挥中心", "地面型", "雷达站", "设施")


def _model_as_facility(model, requirement: str) -> str | None:
    """型号后面紧跟“指挥型/雷达站”等设施词时返回对应地面角色，否则返回 None。"""
    for alias in model.aliases:
        match = re.search(re.escape(alias), requirement, re.IGNORECASE)
        if not match:
            continue
        tail = requirement[match.end() : match.end() + 10]
        if any(word in tail for word in _FACILITY_QUALIFIERS):
            if "雷达站" in tail and "指挥" not in tail:
                return "radar_site"
            return "command_post"
    return None


def _complete_digit_mention(mention: str, requirement: str | None) -> str:
    """纯数字提及补全：原文该数字后紧跟（可带空格）“型”时才补，不猜测（B-5）。

    模型常把“093 型”写成 `model_mention="093"`，裸数字解析被拒；
    仅当原文确为“数字[空格]型”语序时补回“型”，否则原样保留。
    """
    cleaned = mention.strip()
    if requirement is None or not cleaned.isdigit():
        return cleaned
    start = 0
    while True:
        index = requirement.find(cleaned, start)
        if index < 0:
            return cleaned
        tail = requirement[index + len(cleaned) :].lstrip()
        if tail.startswith("型"):
            return f"{cleaned}型"
        start = index + len(cleaned)


_VALID_EQUIPMENT = frozenset(get_args(Equipment))
_SIDE_SYNONYMS = {
    "红方": "red",
    "我方": "red",
    "friendly": "red",
    "蓝方": "blue",
    "敌方": "blue",
    "hostile": "blue",
    "enemy": "blue",
    "绿方": "green",
    "中立": "green",
    "neutral": "green",
    "白方": "white",
}
_NUMERIC_UNIT_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:[A-Za-z\u4e00-\u9fff°/]*)\s*$"
)
_INT_UNIT_RE = re.compile(r"^\s*([+-]?\d+)\s*(?:[A-Za-z\u4e00-\u9fff]*)\s*$")


def _coerce_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return val if math.isfinite(val) else None
    if isinstance(value, str):
        match = _NUMERIC_UNIT_RE.match(value)
        if match:
            val = float(match.group(1))
            return val if math.isfinite(val) else None
    return None


def _coerce_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    if isinstance(value, str):
        match = _INT_UNIT_RE.match(value)
        if match:
            return int(match.group(1))
    return None


def _spec_duration_sec(spec: RequirementSpec | None) -> float | None:
    if spec is None:
        return None
    for fact in spec.timing:
        if fact.kind == "duration":
            val = fact.value.get("duration_sec")
            if isinstance(val, (int, float)) and float(val) > 0:
                return float(val)
    return None


def _sanitize_payload(
    data: dict,
    *,
    requirement: str | None = None,
    spec: RequirementSpec | None = None,
) -> dict:
    """清掉模型写在火力参数上的 0，并锚定/清洗 `model_mention`。

    “只有雷达和干扰机、没有火力”的需求里，7B 模型偶尔会给干扰机补一个
    `weapon_quantity: 0` / `weapon_range_km: 0`。这两个字段的模型侧约束是
    ≥1 / >0，校验直接抛错；把错误原文回灌后，模型往往照抄同一个 0，三轮用完
    整条需求就废了。0 的语义本来就是“没有”，删键让默认值（2 枚 / 12 km）生效
    即可，不必再花一轮去求模型改。

    同时移除模型自造的 `asset_key`，并用原文子串校验 `model_mention`（把表外
    `model` 迁入 `model_mention`），防止模型幻觉污染资产链接。

    Args:
        data: 模型返回的 JSON 对象。
        requirement: 可选用户原文；传入时强制 `model_mention` 必须在原文出现。

    Returns:
        就地清洗后的同一对象。
    """
    norm_req = normalize_asset_text(requirement) if requirement is not None else None
    if "duration_sec" in data:
        coerced_duration = _coerce_float(data.get("duration_sec"))
        if coerced_duration is not None and coerced_duration > 0:
            data["duration_sec"] = coerced_duration
        else:
            recovered_duration = _spec_duration_sec(spec)
            if recovered_duration is not None:
                data["duration_sec"] = recovered_duration
            else:
                data.pop("duration_sec", None)
    raw_platforms = [p for p in (data.get("platforms") or []) if isinstance(p, dict)]
    used_names = {
        p["name"].strip()
        for p in raw_platforms
        if isinstance(p.get("name"), str)
        and p["name"].strip()
        and not p["name"].strip()[0].isdigit()
    }
    name_renames: dict[str, str] = {}
    for platform in raw_platforms:
        raw_name = platform.get("name")
        if not isinstance(raw_name, str):
            continue
        stripped = raw_name.strip()
        if stripped and stripped[0].isdigit():
            side = platform.get("side")
            prefix = side.strip() if isinstance(side, str) and side.strip() else "p"
            candidate = f"{prefix}_{stripped}"
            if candidate in used_names:
                idx = 2
                while f"{candidate}_{idx}" in used_names:
                    idx += 1
                candidate = f"{candidate}_{idx}"
            used_names.add(candidate)
            name_renames[stripped] = candidate
            name_renames[raw_name] = candidate
            platform["name"] = candidate
    for platform in raw_platforms:
        # 已知中英文同义阵营映射；保留任意非法值（如 bogus）让模型重试接管
        raw_side = platform.get("side")
        if isinstance(raw_side, str):
            stripped_side = raw_side.strip()
            lowered_side = stripped_side.lower()
            if lowered_side in {"red", "blue", "green", "white"}:
                platform["side"] = lowered_side
            elif stripped_side in _SIDE_SYNONYMS:
                platform["side"] = _SIDE_SYNONYMS[stripped_side]
            elif lowered_side in _SIDE_SYNONYMS:
                platform["side"] = _SIDE_SYNONYMS[lowered_side]
        if "count" in platform:
            coerced_count = _coerce_int(platform.get("count"))
            if coerced_count is not None and 1 <= coerced_count <= MAX_PLATFORM_COUNT:
                platform["count"] = coerced_count
            else:
                platform.pop("count", None)
        # asset_key 只能由归一化阶段确定性写入
        platform.pop("asset_key", None)
        # 无路径点模式下模型输出单个 position 对象，这里统一折叠成单点 route
        position = platform.pop("position", None)
        if isinstance(position, dict) and not platform.get("route"):
            platform["route"] = [position]
        _lift_route_relative(platform)
        raw_route = platform.get("route")
        if isinstance(raw_route, list):
            cleaned_route = []
            for wp in raw_route:
                if not isinstance(wp, dict):
                    continue
                lat_val = _coerce_float(wp.get("lat"))
                lon_val = _coerce_float(wp.get("lon"))
                if lat_val is not None and isinstance(wp.get("lat"), str):
                    wp["lat"] = lat_val
                if lon_val is not None and isinstance(wp.get("lon"), str):
                    wp["lon"] = lon_val
                lat = wp.get("lat")
                lon = wp.get("lon")
                # 跨日界等价经度先回绕：180<|lon|≤360 归一到 [-180,180]；
                # ±180 原样保留，|lon|>360 仍走下方丢弃（明显荒谬值不猜测）
                if (
                    isinstance(lon, (int, float))
                    and not isinstance(lon, bool)
                    and math.isfinite(float(lon))
                    and 180.0 < abs(float(lon)) <= 360.0
                ):
                    lon = ((float(lon) + 540.0) % 360.0) - 180.0
                    wp["lon"] = lon
                if (
                    isinstance(lat, bool)
                    or isinstance(lon, bool)
                    or not isinstance(lat, (int, float))
                    or not isinstance(lon, (int, float))
                    or not math.isfinite(lat)
                    or not math.isfinite(lon)
                    or not (-90.0 <= float(lat) <= 90.0)
                    or not (-180.0 <= float(lon) <= 180.0)
                ):
                    continue
                if "alt_m" in wp:
                    alt_val = _coerce_float(wp.get("alt_m"))
                    if alt_val is not None and -1000.0 <= alt_val <= 40000.0:
                        wp["alt_m"] = alt_val
                    else:
                        wp.pop("alt_m", None)
                if "speed_kts" in wp:
                    spd_val = _coerce_float(wp.get("speed_kts"))
                    if spd_val is not None:
                        if spd_val < 0:
                            spd_val = abs(spd_val)
                        if spd_val <= 3000.0:
                            wp["speed_kts"] = spd_val
                        else:
                            wp.pop("speed_kts", None)
                    else:
                        wp.pop("speed_kts", None)
                cleaned_route.append(wp)
            platform["route"] = cleaned_route
        relative = platform.get("relative")
        if isinstance(relative, dict) and isinstance(relative.get("anchor"), str) and name_renames:
            mapped_anchor = name_renames.get(relative["anchor"].strip())
            if mapped_anchor:
                relative["anchor"] = mapped_anchor
        if relative is not None:
            if not isinstance(relative, dict):
                platform.pop("relative", None)
            else:
                dist = relative.get("distance_km")
                anchor = relative.get("anchor")
                if (
                    not isinstance(anchor, str)
                    or not anchor.strip()
                    or isinstance(dist, bool)
                    or not isinstance(dist, (int, float))
                    or dist <= 0
                ):
                    platform.pop("relative", None)
                else:
                    bearing = relative.get("bearing_deg")
                    if isinstance(bearing, (int, float)) and not isinstance(bearing, bool):
                        relative["bearing_deg"] = float(bearing) % 360.0
        equipment = platform.get("equipment")
        if isinstance(equipment, list):
            normalized_eq: list[str] = []
            for item in equipment:
                if not isinstance(item, str):
                    continue
                mapped = "radar" if item.strip().lower() == "sar" else item.strip().lower()
                if mapped in _VALID_EQUIPMENT and mapped not in normalized_eq:
                    normalized_eq.append(mapped)
            platform["equipment"] = normalized_eq
        for key in ("weapon_quantity", "weapon_range_km"):
            raw_val = platform.get(key)
            coerced_val = _coerce_float(raw_val)
            if isinstance(raw_val, str):
                if coerced_val is not None and coerced_val > 0:
                    platform[key] = int(coerced_val) if key == "weapon_quantity" else coerced_val
                else:
                    platform.pop(key, None)
            # bool 是 int 的子类，显式排除，避免 True/False 落进来
            elif isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool) and raw_val <= 0:
                platform.pop(key, None)
        mention = platform.get("model_mention")
        if mention is not None:
            if not isinstance(mention, str) or not mention.strip():
                platform.pop("model_mention", None)
            else:
                cleaned_mention = _complete_digit_mention(mention, requirement)
                norm_mention = normalize_asset_text(cleaned_mention)
                if norm_req is not None and (not norm_mention or norm_mention not in norm_req):
                    platform.pop("model_mention", None)
                else:
                    platform["model_mention"] = cleaned_mention
        # model 只接受内置机型 key；表外型号若在原文出现过则迁入 model_mention
        model = platform.get("model")
        if model is not None and not isinstance(model, str):
            platform.pop("model", None)
        elif isinstance(model, str):
            stripped_model = model.strip()
            if not stripped_model:
                platform.pop("model", None)
            elif model_by_key(stripped_model) is None:
                norm_model = normalize_asset_text(stripped_model)
                if not platform.get("model_mention") and (
                    norm_req is None or (norm_model and norm_model in norm_req)
                ):
                    platform["model_mention"] = _complete_digit_mention(
                        stripped_model, requirement
                    )
                platform.pop("model", None)
        # 7B 对“侦察车/卡车运输车”易混写成 recon 或空中 transport，先按域/原文纠偏
        role_val = platform.get("role")
        if role_val == "recon" and platform.get("domain") == "ground":
            platform["role"] = "ifv"
        elif role_val == "transport" and (
            platform.get("domain") == "ground"
            or (
                requirement is not None
                and any(word in requirement for word in ("运输车", "卡车", "后勤车"))
                and "运输机" not in requirement
            )
        ):
            platform["role"] = "truck"
            platform["domain"] = "ground"
        # 模型把角色写成同名装备（实测把“火箭炮”输出成 role="rocket"）时按
        # 同义表确定性归并为目录角色并修正域，早于补平台/角色回退执行，避免
        # 误退 default_surface 与重复补平台；真正未知角色仍交回退逻辑留痕
        elif isinstance(role_val, str) and (synonym := role_synonym(role_val)) is not None:
            platform["role"] = synonym.key
            platform["domain"] = synonym.domain
            note = (
                f"{platform.get('name', '未命名平台')} 角色「{role_val.strip()}」"
                f"按装备同义归一为 {synonym.key}（域修正为 {synonym.domain}）"
            )
            existing_notes = data.get("auto_notes")
            if not isinstance(existing_notes, list):
                existing_notes = []
                data["auto_notes"] = existing_notes
            if note not in existing_notes:
                existing_notes.append(note)
        if requirement is not None:
            fac_model = model_by_key(platform.get("model")) or model_by_name(
                str(platform.get("model_mention") or "")
            )
            fac_role_obj = role_by_key(fac_model.role) if fac_model is not None else None
            if (
                fac_model is not None
                and (fac_target := _model_as_facility(fac_model, requirement)) is not None
                and (platform.get("role") == fac_model.role or platform.get("domain") == "air")
                and (fac_role_obj is None or not role_mentioned(requirement, fac_role_obj))
            ):
                platform["domain"] = "ground"
                platform["role"] = fac_target
                platform.pop("model", None)
                platform.pop("model_mention", None)
                for pt in platform.get("route") or []:
                    if isinstance(pt, dict):
                        pt["alt_m"] = 0.0
                        pt["speed_kts"] = 0.0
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
    _drop_unrequested_relative_core(laydown, _relative_grants(requirement))


def _drop_unrequested_relative_core(
    laydown: Laydown, grants: list[tuple[str | None, str | None]]
) -> None:
    """按已抽取的小句授权列表清理模型自造的相对关系。"""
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


def _drop_unrequested_relative_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版相对关系清理；授权范围只读关系事实 value。"""
    grants: list[tuple[str | None, str | None]] = []
    for fact in spec.relations:
        value = fact.value
        if value.get("relative_authorized") is not True:
            continue
        side = value.get("relative_side")
        roles = value.get("relative_roles") or []
        if roles:
            grants.extend((side, role) for role in roles)
        else:
            grants.append((side, None))
    _drop_unrequested_relative_core(laydown, grants)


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
        key = (
            platform.side,
            platform.role,
            platform.model or "",
            (platform.model_mention or "").strip().lower(),
            shape,
        )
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
            platform.model or "",
            (platform.model_mention or "").strip().lower(),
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


def parse_laydown(
    requirement: str,
    *,
    gateway: ModelGateway | None = None,
    spec: RequirementSpec,
    allow_fallback: bool = False,
    normalize_fn=None,
) -> tuple[Laydown, str]:
    """把自然语言解析成部署态，失败或兵力残缺时最多重试三次。

    Args:
        requirement: 用户原始需求。
        gateway: 可选模型网关；默认按配置选择。
        spec: 调用方已抽取的需求事实；仅归一化读取，模型提示与语义校验仍用原文。
        allow_fallback: 解析彻底失败时是否允许确定性兜底合成。
        normalize_fn: 可选归一化函数；默认使用 `afsim_lg.laydown.normalize._normalize`。

    Returns:
        部署态与错误信息；成功时错误为空字符串。
    """
    prompt = f"【用户想定】\n{requirement}"
    explicit_waypoints = _has_explicit_waypoints(requirement, spec)
    base_system = (
        LAYDOWN_SYSTEM
        if explicit_waypoints
        else LAYDOWN_SYSTEM_SINGLE_POINT
    )
    request_schema: type[Laydown] = Laydown if explicit_waypoints else SinglePointLaydown
    model = gateway or get_gateway()
    normalize = normalize_fn or _normalize
    error = ""
    retry_feedback = ""
    truncated_retry = False
    last_laydown: Laydown | None = None
    for _ in range(3):
        try:
            user_prompt = (
                f"{prompt}\n\n【注意】{retry_feedback}"
                if truncated_retry and retry_feedback
                else prompt
            )
            payload = model.structured(
                base_system + (f"\n上一次校验失败：{retry_feedback}" if retry_feedback else ""),
                user_prompt,
                schema=request_schema,
                temperature=0.3 if truncated_retry else 0.2,
            )
            laydown = validate_structured(
                Laydown,
                _sanitize_payload(payload, requirement=requirement, spec=spec),
                gateway=model,
            )
            # 需求没写探测距离时清掉模型自填的值，避免把默认参数当成需求
            if not RADAR_RANGE_RE.search(requirement):
                laydown.radar_range_km = None
            _merge_duplicate_names(laydown, requirement)
            # 绝对坐标优先于模型自造的相对关系，必须在解析航路之前清
            _drop_unrequested_relative_spec(laydown, spec)
            # 同坐标的单实例声明合并成一条，否则编队间隔无从展开
            _merge_sibling_declarations(laydown)
            # 先把互相引用解开，再按依赖重排；两者都是书写顺序问题，不是语义
            _break_anchor_cycles_spec(laydown, spec)
            # 锚点写成实例名（red_destroyer_1）时先归一：count>1 的声明在结构里
            # 只叫 red_destroyer，照抄实例名会让整份结构判“锚点不存在”
            _normalize_anchors(laydown)
            # 需求点名具体角色（侦察卫星）而平台只写了上位角色（卫星）时升级，
            # 否则语义检查每轮都判“没有对应 role”，重试永远过不去
            _upgrade_declared_roles_spec(laydown, spec)
            # 补平台必须早于语义检查：模型把两个型号并成一条声明时，
            # 语义检查直接报“只解析出 N 个”，根本轮不到后面的归一化
            _complete_declared_units_spec(laydown, spec)
            # 数量是需求侧事实，必须先于语义检查生效；否则“4 架分 2 批”被模型
            # 写成每批 2 架时，语义检查会把可确定性修正的数量偏差当成解析失败。
            _apply_declared_counts_spec(laydown, spec)
            problem = _order_by_anchors(laydown)
            if problem:
                error = problem
                retry_feedback = problem
                truncated_retry = False
                continue
        except (ModelOutputError, json.JSONDecodeError) as exc:
            # 模型输出截断或非 JSON，按解析失败进入重试提示
            error = str(exc)[:500]
            if isinstance(exc, ModelOutputError) and exc.truncated:
                error += "（输出可能因达到上限被截断）"
                retry_feedback = (
                    "上一次 JSON 可能因输出过长被截断（通常是 route 航路点重复过多）。"
                    "请严格精简：没有明确途经点要求时，每个平台 route 只给起点和终点（2 点）；"
                    "明确列出的关键途经点不得省略，但严禁按等步长密铺坐标，不要输出多余字段。"
                )
                truncated_retry = True
            else:
                retry_feedback = error
                truncated_retry = False
            continue
        except (
            *NON_RETRYABLE_MODEL_ERRORS,
            httpx.HTTPError,
            TimeoutError,
            ConnectionError,
            OSError,
        ) as exc:
            detail = (
                exc.safe_summary()
                if isinstance(exc, ModelError)
                else f"{type(exc).__name__}: {exc}"
            )
            error = detail[:500]
            break
        except ValueError as exc:
            # pydantic ValidationError 与业务语义校验错误按解析失败重试
            error = str(exc)[:500]
            if any(tok in error for tok in (".lon", ".lat")) and (
                "less_than_equal" in error or "greater_than_equal" in error
            ):
                retry_feedback = (
                    error
                    + "；经度范围 -180~180、纬度范围 -90~90，"
                    "相对距离（如正东 120 公里）必须填写在 relative 字段，严禁把公里数加到经纬度度数上。"
                )
                truncated_retry = False
            else:
                retry_feedback = error
                truncated_retry = False
            continue
        if laydown.platforms:
            last_laydown = laydown.model_copy(deep=True)
        problem = _semantic_problem(laydown, requirement, spec=spec)
        if not problem:
            normalize(laydown, spec)
            return laydown, ""
        error = problem
        retry_feedback = problem
        truncated_retry = False
    if last_laydown is not None and spec is not None:
        _complete_declared_units_spec(last_laydown, spec)
        _apply_declared_counts_spec(last_laydown, spec)
        if not _semantic_problem(last_laydown, requirement, spec=spec):
            normalize(last_laydown, spec)
            return last_laydown, ""
    if allow_fallback:
        from afsim_lg.laydown.fallback_synth import synthesize_laydown

        synth, _ = synthesize_laydown(requirement, spec)
        if synth is not None:
            _complete_declared_units_spec(synth, spec)
            _apply_declared_counts_spec(synth, spec)
            problem = _semantic_problem(synth, requirement, spec=spec)
            if not problem:
                normalize(synth, spec)
                return synth, ""
            error = error or problem
    return Laydown(scenario=requirement.strip()[:100]), error


def _prepare_behaviors(
    requirement: str,
    laydown: Laydown,
    *,
    gateway: ModelGateway | None = None,
):
    """Stage 2：抽取受控行为、残差审计并回填 Laydown。"""
    if laydown.behaviors or not has_controlled_behavior(requirement):
        return None, None, ""
    payload, error = parse_behaviors(requirement, laydown, gateway=gateway)
    if error or payload is None:
        return None, None, error or "行为抽取未返回结果"
    apply_behavior_payload(laydown, payload, requirement)

    clauses = split_clauses(requirement)
    quotes = [item.source_quote for item in payload.behaviors]
    quotes += [item.source_quote for item in payload.altitude_profiles]
    quotes += [item.source_quote for item in payload.unmapped_behaviors]
    consumed: list[tuple[int, int]] = []
    for quote in quotes:
        start = requirement.find(quote)
        if start < 0:
            continue
        end = start + len(quote)
        for clause in clauses:
            if start < clause.span[1] and end > clause.span[0]:
                consumed.append(clause.span)
    for flag in extract_capability_flags(requirement):
        if flag.status not in {"approximated", "unsupported"}:
            continue
        start, end = flag.ref.start, flag.ref.end
        for clause in clauses:
            if start < clause.span[1] and end > clause.span[0]:
                consumed.append(clause.span)

    residual = audit_residual(requirement, consumed)
    known = {item.source_quote for item in laydown.unmapped_behaviors}
    for clause in residual.unmapped:
        if clause.text in known:
            continue
        laydown.unmapped_behaviors.append(
            UnmappedBehavior(
                source_quote=clause.text,
                reason="子句级残差审计未发现已映射的受控行为或显式 unsupported 说明",
                category="tactic_unmapped",
            )
        )
        known.add(clause.text)
        consumed.append(clause.span)
    residual = audit_residual(requirement, consumed)
    if laydown._decision_log is not None:
        laydown._decision_log.record_note(
            "parse_behaviors",
            f"受控行为 {len(laydown.behaviors)} 条，未映射残差 {len(laydown.unmapped_behaviors)} 条",
        )
    return payload, residual, ""


def _semantic_problem(
    laydown: Laydown,
    requirement: str,
    spec: RequirementSpec | None = None,
) -> str:
    """检查解析结果是否漏了需求里点名的阵营或平台。

    7B 常把“蓝方在同一空域接近”这类描述整段丢掉，只输出红方平台。
    结构本身合法，但兵力残缺，必须在重试阶段就发现。

    Args:
        laydown: 解析出的部署态。
        requirement: 用户原始需求。

    Returns:
        问题描述；没有问题时为空字符串。
    """
    for word, side in SIDE_TERMS.items():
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
    instances = [
        instance
        for platform in laydown.platforms
        for instance in instance_names(platform)
    ]
    duplicated_instances = {name for name in instances if instances.count(name) > 1}
    if duplicated_instances:
        return (
            f"平台实例名重复：{'、'.join(sorted(duplicated_instances))}；"
            "请调整 name 或 count，避免多平台展开后重名"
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
        if spec is not None and spec.units:
            wanted = "、".join(
                f"{u.side}/{u.model_key or u.role_key}×{u.count or 1}"
                for u in spec.units
                if u.side and u.role_key != "battalion"
            )
            if wanted:
                return (
                    f"需求列出 {hint} 个平台（{wanted}），只解析出 {actual} 个；"
                    "并列的每个型号/角色都要各自单独输出一个平台对象，不要合并"
                )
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
    iads_complete = any(fact.complete for fact in extract_iads(requirement))
    missing_roles = (
        []
        if iads_complete
        else [
            role
            for role in REQUIRED_ROLE_WORDS
            if role_mentioned(requirement, role)
            and role.key not in effective
            # “防空阵地配……地空导弹和高炮”中的高炮属阵地配属火力，不强制独立 spaa 平台
            and not (
                role.key == "spaa"
                and "阵地" in requirement
                and any(key in effective for key in ("sam_site", "sam_battalion"))
            )
            # 武装直升机搭载反坦克导弹时，不强制要求独立的地面 atgm 发射车平台
            and not (
                role.key == "atgm"
                and "helicopter" in effective
                and not any(word in requirement for word in ("发射车", "反坦克车", "导弹车"))
            )
        ]
    )
    if missing_roles:
        keys = "、".join(role.key for role in missing_roles)
        labels = "、".join(role.label for role in missing_roles)
        return f"需求提到{labels}，但没有平台声明对应 role（应写 {keys}）"
    # 机型同理：需求写“歼-20”却没有任何平台填 model=j20，渲染出来只是通用战斗机，
    # 雷达特征与包线全丢——这种“看起来生成了、实则没对上型号”的情况要早退
    declared_models = {platform.model for platform in laydown.platforms if platform.model}
    if any(platform.model_mention for platform in laydown.platforms):
        from afsim_lg.assets import default_catalog

        catalog = default_catalog()
        for platform in laydown.platforms:
            if not platform.model_mention:
                continue
            res = catalog.resolve(platform.model_mention)
            if res.profile is not None and res.profile.tier == "curated":
                declared_models.add(res.profile.key)

    missing_models = [
        model for model in MODELS
        if model_mentioned(requirement, model)
        and model.key not in declared_models
        and _model_as_facility(model, requirement) is None
        and not (not model.in_prompt and model.role in effective)
    ]
    if missing_models:
        labels = "、".join(model.label for model in missing_models)
        keys = "、".join(model.key for model in missing_models)
        return (
            f"需求点名{labels}，但没有平台的 model 是 {keys}；"
            "点名的机型要填到对应平台的 model 字段"
        )
    grounding = _grounding_problem(laydown, requirement, spec)
    if grounding:
        return grounding
    return ""


def _platform_grounded(
    platform: PlatformSpec,
    requirement: str,
    spec: RequirementSpec | None,
    norm_requirement: str,
) -> bool:
    """平台的角色 / 型号 / 单位事实是否能在原文中找到依据。"""
    role = role_by_key(platform.role) or role_by_name(platform.name)
    if role is not None:
        if role_mentioned(requirement, role):
            return True
        # 上下位角色互认：写“卫星”可落成侦察卫星，写“侦察卫星”也满足“卫星”
        for other in ROLES:
            related = role.key in other.covers or other.key in role.covers
            if related and role_mentioned(requirement, other):
                return True
        if role.key in IADS_ROLES and (
            (spec is not None and spec.iads) or extract_iads(requirement)
        ):
            return True
    model = model_by_key(platform.model) if platform.model else None
    if model is not None and model_mentioned(requirement, model):
        return True
    if platform.model_mention and norm_requirement:
        mention = normalize_asset_text(platform.model_mention)
        if mention and mention in norm_requirement:
            return True
    if spec is not None:
        for unit in spec.units:
            if role is not None and unit.role_key == role.key:
                return True
            if platform.model and unit.model_key == platform.model:
                return True
    return False


def _has_scenario_facts(spec: RequirementSpec | None) -> bool:
    if spec is None:
        return False
    return bool(
        spec.units
        or spec.positions
        or spec.equipment
        or spec.weapon_params
        or spec.weapon_models
        or spec.motion
        or spec.orbit
        or spec.sensing
        or spec.tactics
        or spec.organization
        or spec.iads
        or spec.formation
    )


def _grounding_problem(
    laydown: Laydown,
    requirement: str,
    spec: RequirementSpec | None = None,
) -> str:
    """拦截无原文依据的凭空平台。

    模型（或兜底合成）在原文没有任何部署实体时仍可能“补”出一架运输机，
    该工程能跑通引擎却与需求毫无关系，绝不能判为可交付。要求至少一个
    平台的角色、型号或单位事实能在原文中找到依据，或在明确军事想定事实
    前提下与需求点名阵营一致；“红方今天天气真不错”等无事实输入仍被拦截。
    """
    if not laydown.platforms:
        return ""
    norm_requirement = normalize_asset_text(requirement) if requirement else ""
    if any(
        _platform_grounded(platform, requirement, spec, norm_requirement)
        for platform in laydown.platforms
    ):
        return ""
    effective_spec = spec
    if effective_spec is None and requirement:
        from afsim_lg.domain.requirement import extract_requirement_spec

        effective_spec, _ = extract_requirement_spec(requirement)
    mentioned_sides = {
        side for word, side in SIDE_TERMS.items() if requirement and word in requirement
    }
    if mentioned_sides and _has_scenario_facts(effective_spec) and any(
        platform.side in mentioned_sides for platform in laydown.platforms
    ):
        return ""
    names = "、".join(platform.name for platform in laydown.platforms)
    return (
        f"原文没有可部署实体依据：{names} 的角色/型号都未在需求中点名，"
        "不得凭空生成平台"
    )
