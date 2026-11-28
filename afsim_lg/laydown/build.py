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

from afsim_lg import SCHEMA_VERSION
from afsim_lg.afsim.evt import find_evt, parse_air_states, parse_evt, parse_orbit_states
from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract
from afsim_lg.acceptance.checks import evaluate, evaluate_behaviors
from afsim_lg.adapters.models import get_gateway
from afsim_lg.domain.requirement import extract_requirement_spec, write_requirement_spec
from afsim_lg.domain.tactics import TACTIC_MACROS, UnmappedBehavior
from afsim_lg.issues import (
    Issue,
    annotate_checks,
    issue_prompt,
    issues_from_attempt,
    patch_context,
    retry_policy,
)
from afsim_lg.laydown.behavior import check_fragment
from afsim_lg.laydown.behavior import EDIT_PLATFORM_RE
from afsim_lg.laydown.behavior import describe as describe_behavior
from afsim_lg.laydown.behavior import generate_behavior
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.behavior_compiler import (
    apply_behavior_payload,
    compile_behaviors,
    has_controlled_behavior,
    parse_behaviors,
)
from afsim_lg.laydown.capability import (
    CapabilityReport,
    audit_residual,
    scan,
    split_clauses,
)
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
from afsim_lg.domain.rules.quantities import (
    SIDE_WORDS,
    COUNT_RE,
    COUNT_EXCLUDES,
    CN_NUMBERS,
    PLATFORM_CLASSIFIERS,
    ROLE_COUNT_EXCLUDES,
    _ROLE_COUNT_PATTERNS,
    _side_before,
    _declared_role_counts,
    _allocate_declared,
    _apply_declared_counts,
    _apply_declared_sides,
    _apply_commander_hint,
    MISSILE_QTY_RE,
    WEAPON_RANGE_RE,
    _model_alias_pattern,
    _MODEL_COUNT_PATTERNS,
    _declared_units,
    _role_of_platform,
    _missile_quantity,
    _side_quantities,
    _weapon_range,
)
from afsim_lg.domain.rules.geometry import (
    DISTANCE_RE,
    SEPARATION_HINTS,
    RANGE_VERBS,
    RANGE_PHRASES,
    DIRECTIONS,
    HEADING_WORDS,
    HEADING_PHRASE_RE,
    HEADING_DEGREE_RE,
    _heading_target,
    FORMATION_RE,
    _separation_targets,
    DEFAULT_SEPARATION_KM,
    _separate_coincident,
    DECLARED_POINT_RE,
    _normalize_anchors,
    _order_by_anchors,
    _add_declared_platform,
    _complete_declared_units,
    _last_role_in,
    _apply_declared_positions,
    MIN_ENGAGEMENT_GAP_KM,
    _avoid_formation_overlap,
    _apply_requirement_geometry,
    PATROL_WORDS,
    PATROL_LEG_MIN_KM,
    PATROL_LEG_MAX_KM,
    TURN_ABS_RE,
    TURN_REL_RE,
    UTURN_WORDS,
    DETOUR_WORDS,
    DEFAULT_DETOUR_KM,
    COMPASS,
    _current_heading,
    _apply_turns,
    _apply_patrol,
    _apply_detour,
    NAVAL_ROLES,
    _smooth_route,
    _land_runs,
    _nudge_pass,
    _nudge_route_off_land,
    _shift_scenario_to_water,
    ENGAGEMENT_RANGE_RATIO,
    EXPLICIT_HEADING_RE,
    _apply_engagement_geometry,
    RELATIVE_WORDS,
    CLAUSE_SPLIT_RE,
    _clause_spans,
    _clause_authorizes_relative,
    _relative_grants,
    _relative_granted,
    _apply_formation_spacing,
    _point_distance,
    _point_bearing,
    _angle_diff,
    _instance_points,
    _cross_pairs,
    _formation_target,
    _prune_heading,
    _apply_explicit_heading,
    _normalize_headings,
    ORDINAL_WORDS,
    ORDINAL_BEARING,
    _ordered_entities,
    _apply_ordinal_relative,
    _platform_heading,
    _fill_missing_positions,
    _break_anchor_cycles,
    _enemy_bearing,
    _clean_routes,
    FIRE_WORDS,
    HEADING_RUN_KM,
    HEADING_RELATIONS,
    WEAPON_ITEMS,
)
from afsim_lg.domain.rules.organization import (
    _organization_plans,
    _apply_organization,
)
from afsim_lg.domain.rules.equipment import (
    EQUIPMENT_WORDS,
    RADAR_RANGE_RE,
    DOMAIN_FORBIDDEN,
    EQUIPMENT_TERMS,
    FIRE_EQUIPMENT,
    _fire_range_km,
    GROUND_ATTACK_RE,
    _upgrade_declared_roles,
    _apply_models,
    _apply_roles,
    _prune_equipment,
    _resolve_indirect_mix,
    _resolve_arm_mix,
    _apply_fire_equipment,
    _apply_weapon_params,
    _apply_indirect_range,
    NEGATION_WORDS,
    ONLY_WORDS,
    NEGATABLE_TERMS,
    MISSILE_FAMILY,
    _negatable_in,
    _negation_rules,
    _negated_items,
    _apply_negations,
    _resolve_tbm_mix,
)
from afsim_lg.domain.rules.orbit import (
    SPACE_ALT_AFTER_RE,
    SPACE_ALT_BEFORE_RE,
    SPACE_INCL_RE,
    SPACE_POINT_RE,
    SPACE_POINT_CJK_RE,
    SPACE_GEO_RE,
    SPACE_GEO_ALT_KM,
    SPACE_GEO_LON_RE,
    SPACE_PERIGEE_RE,
    SPACE_APOGEE_RE,
    SPACE_ECC_RE,
    SPACE_ALT_RANGE_RE,
    SPACE_TLE_RE,
    SPACE_BURN_RE,
    SPACE_BURN_DV_RE,
    SPACE_SPACING_DEG,
    _apply_orbits,
)
from afsim_lg.domain.rules.timing import (
    TIME_UNITS,
    TIME_TOKEN_RE,
    TIME_VALUE,
    WAVE_RE,
    WAVE_INTERVAL_RE,
    WAVE_INTERVALS_RE,
    PER_WAVE_RE,
    WAVE_TIME_RE,
    DURATION_RE,
    DEFAULT_WAVE_INTERVAL_SEC,
    _to_seconds,
    _duration_target,
    WavePlan,
    _wave_interval_list,
    _per_wave,
    _wave_absolute_times,
    _wave_plan,
    _pad_gaps,
    _apply_waves,
    _merge_wave_duplicates,
    SPEED_KMH_RE,
    _apply_speed,
    SPEED_EVENT_RE,
    MACH_TO_KTS,
    _speed_events,
    _apply_speed_events,
)
from afsim_lg.laydown.pipeline import DecisionLog, run_pipeline
from afsim_lg.llm import chat
from afsim_lg.ports.model import ModelGateway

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

# 干扰是否真的形成压制：J/S 达到 10 dB 才算压制量级，与回归集阈值一致
JAMMER_JS_THRESHOLD_DB = 10.0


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

    required_by_behavior: dict[str, set[str]] = {}
    for rule in laydown.behaviors:
        macro = next(
            (item for item in TACTIC_MACROS if item.key == rule.macro_key), None
        )
        if macro is None:
            continue
        for platform in laydown.platforms:
            if (
                rule.actor.platform_name == platform.name
                or (rule.actor.kind == "side" and rule.actor.side == platform.side)
            ):
                required_by_behavior.setdefault(platform.name, set()).update(
                    macro.requires_equipment
                )

    invented = [
        f"{platform.name} 挂了 {item}"
        for platform in laydown.platforms
        for item in platform.equipment
        if item in EQUIPMENT_TERMS
        and item not in required_by_behavior.get(platform.name, set())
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


def _normalize(laydown: Laydown, requirement: str) -> DecisionLog:
    """把模型给的结构按事实纠正一遍，顺序不能随意调换。

    先按机型定角色与包线（机型比角色具体，角色由机型反推），再按角色补齐
    域与必备装备，然后裁掉越界装备、落火力参数、清航路，最后才处理相对位置
    与航向——几何修正必须基于最终的位置。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。

    Returns:
        本次归一化的逐 pass 决策留痕。
    """
    decision_log = run_pipeline(laydown, requirement)

    # 需求总数与部署总数不一致时留痕：少给由解析阶段的重试拦截，
    # 多给目前不判失败（需求没逐个点名时多出来的通常是隐含部署），
    # 但必须能在报告里查到，否则“2 架写成 4 架”会静默通过。
    hint = _platform_count_hint(requirement)
    if hint:
        actual = sum(total_instances(platform) for platform in laydown.platforms)
        if actual > hint:
            note = (
                f"需求数到 {hint} 个平台，部署 {actual} 个；"
                "多出的可能是隐含部署，也可能是模型多给"
            )
            laydown.auto_notes.append(note)
            decision_log.record_note("count_hint", note)
    return decision_log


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


def parse_laydown(
    requirement: str, *, gateway: ModelGateway | None = None
) -> tuple[Laydown, str]:
    """把自然语言解析成部署态，失败或兵力残缺时最多重试三次。

    Args:
        requirement: 用户原始需求。
        gateway: 可选模型网关；默认按配置选择。

    Returns:
        部署态与错误信息；成功时错误为空字符串。
    """
    prompt = f"【用户想定】\n{requirement}"
    model = gateway or get_gateway()
    error = ""
    for _ in range(3):
        try:
            payload = model.structured(
                LAYDOWN_SYSTEM + (f"\n上一次校验失败：{error}" if error else ""),
                prompt,
                schema=Laydown,
            )
            laydown = Laydown.model_validate(_sanitize_payload(payload))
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
            # 模型 JSON/结构与 pydantic ValidationError 都按解析失败处理
            error = str(exc)[:500]
            continue
        problem = _semantic_problem(laydown, requirement)
        if not problem:
            _normalize(laydown, requirement)
            return laydown, ""
        error = problem
    return Laydown(scenario=requirement.strip()[:100]), error


def _prepare_behaviors(requirement: str, laydown: Laydown):
    """Stage 2：抽取受控行为、残差审计并回填 Laydown。"""
    if laydown.behaviors or not has_controlled_behavior(requirement):
        return None, None, ""
    payload, error = parse_behaviors(requirement, laydown)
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


def _contract_of(laydown: Laydown) -> ScenarioContract:
    """从部署态事实源派生验收契约。"""
    return ScenarioContract.from_laydown(laydown)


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
- 消息会给出稳定的错误码与路径（如 REQUIREMENT_COUNT @ platforms[*].count），
  patch 必须对应该 code + path，不要按中文检查名猜字段。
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
    """判断这次失败值不值得回灌模型修结构。"""
    issues = issues_from_attempt(attempt)
    return retry_policy(issues, bool(attempt.get("mission", {}).get("ok"))).action == "repair"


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
    requirement: str,
    laydown: Laydown,
    brief: str,
    issues: list[Issue] | None = None,
) -> tuple[Laydown | None, str, list[dict]]:
    """按失败原因修正部署结构：先试块级补丁，不成立再整份重写。

    Args:
        requirement: 用户原始需求。
        laydown: 上一次的结构。
        brief: `_failure_brief` 生成的失败说明。
        issues: 稳定错误码与路径；提供时 patch 提示词只携带相关字段。

    Returns:
        (修正后的结构或 None, 跳过原因, 补丁内容)；补丁为空表示走了整份重写。
    """
    issue_list = issues or []
    failure = issue_prompt(issue_list) if issue_list else brief
    context = patch_context(laydown, issue_list) if issue_list else {}
    if not context:
        context = laydown.model_dump()
    patch_prompt = (
        f"【用户想定】\n{requirement}\n\n"
        f"【失败项】\n{failure}\n\n"
        f"【相关字段】\n{json.dumps(context, ensure_ascii=False, indent=1)}"
    )
    full_prompt = (
        f"【用户想定】\n{requirement}\n\n"
        f"【上一次的部署结构】\n{laydown.model_dump_json(indent=1)}\n\n"
        f"【失败原因】\n{brief}"
    )
    try:
        patch = json.loads(chat(REPAIR_PATCH_SYSTEM, patch_prompt, json_mode=True))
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
        raw = chat(REPAIR_LAYDOWN_SYSTEM, full_prompt, json_mode=True)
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
    behavior_error: str = "",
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
    compiled = (
        compile_behaviors(laydown)
        if laydown.behaviors or any(p.altitude_profile for p in laydown.platforms)
        else None
    )
    compiler_errors = ([behavior_error] if behavior_error else []) + (
        compiled.errors if compiled is not None else []
    )
    files = (render_fn or render)(laydown)
    # 验收与火力判定都要用换算后的绝对坐标，算一次复用
    routes = resolve_routes(laydown)
    fragment = ""
    behavior: dict = {}
    controlled_channel = has_controlled_behavior(requirement)
    if compiled is not None and not compiled.errors and not compiler_errors:
        fragment = compiled.fragment
        behavior = {
            "mode": "controlled",
            "edited_platforms": list(compiled.edited_platforms),
            "rules": [rule.model_dump() for rule in laydown.behaviors],
            "altitude_profiles": [
                {"platform": platform.name, "profile": platform.altitude_profile}
                for platform in laydown.platforms
                if platform.altitude_profile is not None
            ],
            "macro_expansions": list(compiled.macro_expansions),
            "unmapped": [item.model_dump() for item in laydown.unmapped_behaviors],
        }
    elif controlled_channel:
        behavior = {"mode": "controlled", "error": "；".join(compiler_errors) or "未生成行为"}
    elif with_behavior:
        fragment, behavior_error = generate_behavior(requirement, laydown)
        if fragment:
            behavior = {"mode": "legacy", **describe_behavior(laydown, fragment)}
        else:
            behavior = {"mode": "legacy", "error": behavior_error}
    if fragment:
        files["behavior.txt"] = fragment
        files["main.txt"] = merge_behavior(files["main.txt"], fragment)
        if compiled is not None:
            problem = check_fragment(fragment, laydown)
            if problem:
                compiler_errors.append(problem)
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
    mission: dict = {"ok": False, "errors": static_errors + compiler_errors}
    mission_output = ""
    if not static_errors and not compiler_errors:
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
    # 卫星与空中机动都依赖周期性遥测；evt 本身没有连续轨迹事件
    evidence["orbit_samples"] = parse_orbit_states(mission_output)
    evidence["air_samples"] = parse_air_states(mission_output)
    if compiled is not None and not compiled.errors and not compiler_errors:
        checks += evaluate_behaviors(
            laydown, summary, _files_text(files), evidence.get("air_samples")
        )
    checks += _function_checks(laydown, evidence, routes, requirement)
    # 逐段检查都通过、链路却可能是断的：这里按同一阵营把四段串起来验收
    checks += _chain_checks(laydown, evidence, routes, requirement)
    # 契约是部署态反推出来的，这里再用需求原文卡一遍，避免自证
    checks += _requirement_checks(requirement, laydown)
    checks += _equipment_checks(requirement, laydown)
    checks += _physical_checks(laydown, routes)
    checks += _geometry_checks(requirement, laydown, routes)
    checks += _effect_checks(requirement, laydown, evidence)
    if compiled is None:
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
    if compiler_errors:
        checks.append(_check("行为编译", False, "；".join(compiler_errors)))
    if laydown.unmapped_behaviors:
        checks.append(
            _check(
                "行为残差",
                False,
                "；".join(
                    f"{item.source_quote}（{item.reason}）"
                    for item in laydown.unmapped_behaviors
                ),
            )
        )
    if fragment:
        checks.append(
            _check(
                "行为片段",
                True,
                "编辑平台：" + "、".join(behavior.get("edited_platforms", [])),
            )
        )
        if compiled is None:
            checks += _behavior_checks(
                fragment, files["main.txt"], evidence, requirement
            )
    elif with_behavior and not controlled_channel:
        checks.append(
            _check("行为片段", False, behavior.get("error", "未生成行为片段"))
        )

    if check_patch is not None:
        checks = check_patch(checks)
    checks = annotate_checks(checks)
    issues = issues_from_attempt({"checks": checks, "mission": mission})

    return {
        "files": files,
        "behavior": behavior,
        "mission": mission,
        "checks": checks,
        "issues": [issue.as_dict() for issue in issues],
        "evidence": evidence,
        "timeline": _event_timeline(summary),
        "contract": contract,
        "passed": mission["ok"] and all(check["ok"] for check in checks),
    }


def _decisions(laydown: Laydown) -> dict:
    log = getattr(laydown, "_decision_log", None)
    return log.as_dict() if log is not None else {"version": 1, "passes": []}


def _write_decisions(run_dir, laydown: Laydown) -> None:
    (run_dir / "decisions.json").write_text(
        json.dumps(_decisions(laydown), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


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
    if settings.requirement_spec_mode not in {"off", "shadow"}:
        raise ValueError(f"未知 AFSIM_REQUIREMENT_SPEC：{settings.requirement_spec_mode}")
    if settings.requirement_spec_mode == "shadow":
        try:
            requirement_spec, spec_error = extract_requirement_spec(requirement)
            if requirement_spec is not None:
                write_requirement_spec(requirement_spec, run_dir / "requirement_spec.json")
            if spec_error:
                (run_dir / "requirement_spec.error.txt").write_text(
                    spec_error, encoding="utf-8"
                )
        except Exception as exc:  # noqa: BLE001 - 影子抽取或写盘失败都不能阻断主线
            try:
                (run_dir / "requirement_spec.error.txt").write_text(
                    f"{type(exc).__name__}: {exc}", encoding="utf-8"
                )
            except OSError:
                pass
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
        _write_decisions(run_dir, laydown)
        report = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "status": "failed",
            "parse_error": "",
            "laydown": laydown.model_dump(),
        "decisions": _decisions(laydown),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [f"能力边界不支持：{detail}"]},
            "checks": annotate_checks([_check("能力边界", False, detail)]),
            "issues": [
                issue.as_dict()
                for issue in issues_from_attempt(
                    {
                        "checks": [_check("能力边界", False, detail)],
                        "mission": {"ok": False, "errors": []},
                    }
                )
            ],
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
    _write_decisions(run_dir, laydown)
    if parse_error:
        (run_dir / "laydown_error.txt").write_text(parse_error, encoding="utf-8")

    if parse_error and not laydown.platforms and not soft_unsupported:
        # 解析彻底失败时不要拿空工程去跑，直接如实报错。
        # 软拦例外：需求本身就是不支持的编制，空工程正是“降级产物”，
        # 该继续走到渲染，让报告带 status=unsupported 而不是 failed。
        report = {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "requirement": requirement,
            "chain": chain,
            "status": "failed",
            "parse_error": parse_error,
            "laydown": laydown.model_dump(),
        "decisions": _decisions(laydown),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [parse_error]},
            "checks": [],
            "issues": [],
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

    _behavior_payload, behavior_residual, behavior_error = (
        _prepare_behaviors(requirement, laydown) if not parse_error else (None, None, "")
    )
    (run_dir / "laydown.json").write_text(
        laydown.model_dump_json(indent=1), encoding="utf-8"
    )
    _write_decisions(run_dir, laydown)

    attempt = _attempt(
        laydown,
        requirement,
        run_dir,
        with_behavior,
        render_fn,
        check_patch,
        behavior_error,
    )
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
        if parse_error or attempt["passed"]:
            break
        issues = issues_from_attempt(attempt)
        policy = retry_policy(issues, bool(attempt["mission"].get("ok")))
        if policy.action != "repair":
            repairs.append(
                {
                    "attempt": round_no,
                    "reason": _failure_brief(attempt),
                    "status": "skipped",
                    "error": policy.reason,
                }
            )
            break
        brief = _failure_brief(attempt)
        fixed, repair_error, patch = _repair_laydown(
            requirement, laydown, brief, issues=issues
        )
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
        attempt = _attempt(
            laydown,
            requirement,
            run_dir,
            with_behavior,
            render_fn,
            check_patch,
            behavior_error,
        )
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
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "requirement": requirement,
        "chain": chain,
        "status": status,
        "parse_error": parse_error,
        "laydown": laydown.model_dump(),
        "decisions": _decisions(laydown),
        "behavior": attempt["behavior"],
        "behavior_residual": (
            behavior_residual.as_dict()
            if behavior_residual is not None
            else {"clauses": [], "unmapped": 0}
        ),
        "contract": attempt["contract"].model_dump(),
        "mission": attempt["mission"],
        "checks": attempt["checks"],
        "issues": [issue.as_dict() for issue in issues_from_attempt(attempt)],
        "evidence": attempt["evidence"],
        "repairs": repairs,
        "attempts": 1 + sum(1 for item in repairs if item["status"] == "retried"),
        "capabilities": capability.as_dict(),
        "run_dir": str(run_dir),
        **extra,
    }
    _write_decisions(run_dir, laydown)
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
