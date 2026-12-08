"""AFSIM IR 构建：platforms。"""

from __future__ import annotations

from afsim_lg.catalog import build as build_component
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.laydown.platforms import model_by_key
from afsim_lg.laydown.build_ir.common import (
    DEFAULT_FIRE_GAP_SEC,
    FIRE_ITEMS,
    ROCKET_SALVO,
    _route_block,
    _route_with_profile,
    artillery_table,
    build_platform_component,
    build_sensor_builds,
    default_fire_range_km,
    instance_names,
    mortar_table,
    mover_of,
    rocket_table,
    to_dms,
    total_instances,
    type_name,
)
from afsim_lg.laydown.build_ir.globals import (
    _missile_seeker_key,
    _model_signature_name,
)
from afsim_lg.laydown.build_ir.weapons import _artillery_block, _weapon_block
from afsim_lg.laydown.build_ir.space import _space_instance_block, _space_type_block


def _follower_mover_lines(spec: dict) -> list[str]:
    """动态保持僚机 mover 块（P0-A 变体 E 参数口径）。

    限值按长机巡航速度放宽（最大速保底 650 kts、轴向/径向 3 g），否则硬转弯后
    外侧僚机纵向掉队数公里不收敛（默认轴向加速度为 0）。初始位置/高度/速度/航向
    为长机首点回落值；`initialize_at_offset` 正常生效时被长机站位覆盖。
    """
    return [
        "   mover WSF_FORMATION_FLYER",
        "      update_interval 0.1 sec",
        f"      lead_aircraft {spec['lead_name']}",
        f"      offset_forward_from_lead {spec['forward_m']:g} m",
        f"      offset_right_from_lead {spec['right_m']:g} m",
        "      offset_down_from_lead 0 m",
        "      initialize_at_offset",
        "      maximum_axial_acceleration 3 g",
        "      maximum_radial_acceleration 3 g",
        f"      maximum_speed {spec['max_speed_kts']:g} kts",
        f"      position {to_dms(spec['lat'], True)} {to_dms(spec['lon'], False)}",
        f"      altitude {spec['alt_m']:g} m",
        f"      speed {spec['cruise_kts']:g} kts",
        f"      heading {spec['heading_deg']:g} deg",
        "   end_mover",
        "",
    ]


def _holding_telemetry_lines() -> list[str]:
    """动态保持遥测处理器：每 2 秒输出 AIR_TELEM，供 AER 站位误差验收复算。"""
    return [
        "   processor holding_telem WSF_SCRIPT_PROCESSOR",
        "      update_interval 2 sec",
        "      on_update",
        '         writeln("AIR_TELEM ", TIME_NOW, " name=", PLATFORM.Name(),'
        ' " lat=", PLATFORM.Latitude(), " lon=", PLATFORM.Longitude(),'
        ' " alt=", PLATFORM.Altitude(), " speed=", PLATFORM.Speed(),'
        ' " heading=", PLATFORM.Heading());',
        "      end_on_update",
        "   end_processor",
    ]


def _platform_type_block(
    platform: PlatformSpec,
    frequency_mhz: float,
    range_km: float | None,
    controls=None,
    type_label: str | None = None,
    follower_spec: dict | None = None,
    telemetry: bool = False,
) -> list[str]:
    """渲染一个 platform_type：mover + 装备组件。"""
    model = model_by_key(platform.model)
    lines = [f"platform_type {type_label or type_name(platform)} WSF_PLATFORM"]
    # 机型自带雷达特征时才挂签名；需求给了全局探测距离时仍以需求为准
    if model and model.radar_rcs_m2 is not None:
        lines.append(f"   radar_signature {_model_signature_name(model)}")
    if platform.domain == "space":
        # 卫星既没有航路也不挂雷达/干扰，传感器固定在类型里
        lines += _space_type_block(platform, controls=controls)
        lines.append("end_platform_type")
        return lines
    if platform.domain == "air":
        lines.append("   spatial_domain air")
    if follower_spec is not None:
        lines += _follower_mover_lines(follower_spec)
    else:
        lines.append(f"   mover {mover_of(platform)}")
        lines.append("   end_mover")
        lines.append("")

    for family in ("radar", "eoir", "esm", "jammer"):
        for build in build_sensor_builds(
            platform, family, frequency_mhz, range_km, controls
        ):
            lines += build.lines
    # arm 优先：同一平台挂了反辐射弹时，shooter 必须先按 arm 组脚本
    fire_items = sorted(
        (item for item in FIRE_ITEMS if item in platform.equipment),
        key=lambda item: item not in ("arm", "tbm"),
    )
    if "mortar" in platform.equipment:
        # 迫击炮走隐式武器 + 按坐标射击，与榴弹炮同链路但射表族不同
        table = mortar_table(platform.weapon_range_km)
        lines += build_platform_component(
            platform,
            "mortar",
            {"weapon_range_km": platform.weapon_range_km},
            protected=("weapon_range_km",),
        ).lines
        lines += _artillery_block(table, platform.weapon_range_km or table.max_km)
    if "rocket" in platform.equipment:
        # 火箭炮与管式炮共用隐式武器链路，但表是 elevation 三列、且要齐射
        table = rocket_table(platform.weapon_range_km)
        lines += build_platform_component(
            platform,
            "rocket",
            {"weapon_range_km": platform.weapon_range_km},
            protected=("weapon_range_km",),
        ).lines
        lines += _artillery_block(
            table, platform.weapon_range_km or table.max_km, ROCKET_SALVO
        )
    if "artillery" in platform.equipment:
        # 间瞄与直瞄/导弹是两套武器模型：射表 + 隐式武器 + 按坐标齐射
        table = artillery_table(platform.weapon_range_km)
        lines += build_platform_component(
            platform,
            "artillery",
            {"weapon_range_km": platform.weapon_range_km},
            protected=("weapon_range_km",),
        ).lines
        lines += _artillery_block(table, platform.weapon_range_km or table.max_km)
    # 需求没写射程时用弹种默认表；与验收、行为编译共用同一份定义
    default_range_km = default_fire_range_km(fire_items)
    weapon_range_m = (platform.weapon_range_km or default_range_km) * 1000.0
    for item in fire_items:
        cooperative = platform.name in getattr(controls, "coop_shooters", frozenset())
        if item in {"aam", "sam"} and platform.weapon_seeker is not None:
            # 需求点名型号且已绑定导引头：直接引用带导引头的导弹类型，
            # 不再经过组件注册表（注册表参数不支持嵌套对象）
            lines += _weapon_block(
                item,
                platform.weapon_quantity,
                platform.magazine_depth,
                platform.reload_increment,
                cooperative=cooperative,
                seeker_key=_missile_seeker_key(platform.weapon_seeker),
            )
            continue
        lines += build_platform_component(
            platform,
            item,
            {
                "quantity": platform.weapon_quantity,
                "depth": platform.magazine_depth,
                "increment": platform.reload_increment,
                "cooperative": cooperative,
                "weapon_range_km": platform.weapon_range_km,
            },
            protected=("weapon_range_km", "cooperative") if controls is not None else ("weapon_range_km",),
        ).lines
    # 一门自动交战脚本即可覆盖该平台所有火力，避免多弹种重复开火
    if fire_items and platform.name not in getattr(controls, "skip_shooter", frozenset()):
        primary = fire_items[0]
        direct = primary in ("gun", "spaa")
        anti_radiation = primary == "arm"
        # SAM 显式射程（如需求 90 km）时包线取平台射程：模板导引头可在
        # 远距对头接近目标上交战，40 km 通用模板包线会把已探测的来袭
        # 目标挡在门外整场不发（#142）；未显式设射程仍用模板包线口径
        envelope_km = (
            float(platform.weapon_range_km)
            if primary == "sam" and platform.weapon_range_km
            else default_fire_range_km([primary])
        )
        fire_gap_sec = (
            1.0
            if primary == "spaa"
            else 5.0
            if primary == "atgm"
            else DEFAULT_FIRE_GAP_SEC
        )
        lines += build_component(
            "shooter",
            {
                "item": primary,
                "range_m": weapon_range_m,
                "envelope_km": envelope_km,
                "omni": direct or primary == "atgm",
                "emitter_only": anti_radiation,
                "fire_gap_sec": fire_gap_sec,
            },
        ).lines
    # 所有会产生航迹的传感器都要挂处理器：esm/eoir 的 internal_link 直接指向
    # track_proc，只按 radar/comm 判断会让“只挂电子侦察的对抗站”报
    # `Platform part unable to link`，检测结果进不了航迹。
    # commander 也要算：指挥节点即使没挂 comm 也会输出 datalink 块
    # （见下面的 `_comm_block` 条件），没有 track_proc 同样断链。
    if platform.commander or {"radar", "comm", "esm", "eoir"} & set(
        platform.equipment
    ):
        lines += build_component(
            "track_proc",
            {
                "side": platform.side,
                "reporting": platform.commander or "comm" in platform.equipment,
            },
        ).lines
    if "comm" in platform.equipment or platform.commander:
        lines += build_platform_component(
            platform,
            "comm",
            {"side": platform.side, "commander": platform.commander},
            protected=("side", "commander"),
        ).lines

    if telemetry:
        lines += _holding_telemetry_lines()
    lines.append("end_platform_type")
    return lines

def command_chain_target(
    platform: PlatformSpec, index: int, laydown: Laydown | None = None
) -> str:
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
    # 混编营子声明：连长车报营长车（首组声明首实例），其余报本连连长车
    parent_name = getattr(platform, "org_parent_platform", None) if laydown is not None else None
    if parent_name:
        parent = next((p for p in laydown.platforms if p.name == parent_name), None)
        if parent is not None:
            if index % per == 0:
                return f"{parent.name}_1" if total_instances(parent) > 1 else parent.name
            return f"{platform.name}_{index - index % per + 1}"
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
    laydown: Laydown | None = None,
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
        return _space_instance_block(
            platform, name, point, creation_sec, type_label=type_label
        )
    route = _route_with_profile(platform, route)
    lines = [f"platform {name} {type_label or type_name(platform)}", f"   side {platform.side}"]
    # 编成：链根报自己（`SELF`），其余报上级；没有编成时整行不输出
    if platform.org_per_unit > 0 and (
        total_instances(platform) > 1 or getattr(platform, "org_parent_platform", None)
    ):
        target = command_chain_target(platform, index, laydown)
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
