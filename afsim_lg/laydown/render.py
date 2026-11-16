"""把部署态结构渲染成可运行的 AFSIM 工程文本。

渲染是确定性的：同一份 Laydown 永远产出同一份文本。所有组件都取自
已用 mission.exe 实测过的构件（雷达、EOIR、ESM、RF 干扰机、数据链、
航迹处理器），组合关系固定，不再依赖模型逐行写对块闭合与挂载。
"""

from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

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
EQUIP_CODE = {"radar": "R", "eoir": "O", "esm": "E", "jammer": "J", "aam": "M", "sam": "S"}

# 火力装备名到武器名，武器名同时用作 platform_type 内的 weapon 实例名
MISSILE_WEAPON = {"aam": "AAM", "sam": "SAM"}

# 每种空间域对应的 mover 与是否必须显式声明 spatial_domain
DOMAIN_MOVER = {
    "air": "WSF_AIR_MOVER",
    "ground": "WSF_GROUND_MOVER",
    "surface": "WSF_SURFACE_MOVER",
    "subsurface": "WSF_SUBSURFACE_MOVER",
}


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
    """platform_type 名：阵营 + 域 + 装备组合，同组合共用一个类型。"""
    return f"{platform.side.upper()}_{platform.domain.upper()}_{_equipment_key(platform)}"


def _instance_names(platform: PlatformSpec) -> list[str]:
    """实例名：单平台用原名，多平台加序号，避免重名。"""
    if platform.count == 1:
        return [platform.name]
    return [f"{platform.name}_{i}" for i in range(1, platform.count + 1)]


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


def _missile_globals(equipment: set[str]) -> list[str]:
    """导弹平台与武器定义：只有平台真的挂了火力才输出。

    参数取自 blocks/weapon_aam_ir.txt，那里已验证迎头 11 km 能命中。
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
        "   mach_and_cd    0.0 1.35",
        "   mach_and_cd    0.8 1.35",
        "   mach_and_cd    1.0 1.85",
        "   mach_and_cd    1.2 2.0",
        "   mach_and_cd    1.5 1.8",
        "   mach_and_cd    2.0 1.65",
        "   mach_and_cd    3.0 1.2",
        "   mach_and_cd    4.0 1.0",
        "   reference_area 0.13635 ft2",
        "   cl_max 10.0",
        "   aspect_ratio 17.7",
        "   oswalds_factor 0.9",
        "end_aero",
        "",
        "platform_type MISSILE WSF_PLATFORM",
        "   category missile",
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
        "weapon_effects MISSILE_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 10.0 m 0.5",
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


def _weapon_block(item: str) -> list[str]:
    """挂载火力武器：实例名与装备名一致，便于脚本按名字取用。"""
    return [
        f"   weapon {item} {MISSILE_WEAPON[item]}",
        "      quantity 2",
        "   end_weapon",
    ]


def _shooter_block(item: str) -> list[str]:
    """自动交战脚本：到点后找射程内最近的敌方平台开火一次。

    遍历平台而不写死目标名，因为部署态里目标名由模型决定。射程外不发射，
    避免部署距离很远时打一堆注定脱靶的弹。
    """
    return [
        "   processor shooter WSF_SCRIPT_PROCESSOR",
        "      script_variables",
        "         double LAUNCH_AT = 5;",
        "         double MAX_RANGE = 12000;",
        "         bool fired = false;",
        "      end_script_variables",
        "      update_interval 1 sec",
        "      on_update",
        "         if (fired == false && TIME_NOW >= LAUNCH_AT)",
        "         {",
        "            for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
        "            {",
        "               WsfPlatform tgt = WsfSimulation.PlatformEntry(i);",
        "               if (fired == false && tgt.IsValid()",
        "                   && tgt.Side() != PLATFORM.Side())",
        "               {",
        "                  if (PLATFORM.SlantRangeTo(tgt) <= MAX_RANGE)",
        "                  {",
        "                     WsfTrack trk = tgt.MakeTrack();",
        f'                     WsfWeapon wpn = PLATFORM.Weapon("{item}");',
        "                     if (wpn.IsValid())",
        "                     {",
        "                        wpn.CueToTarget(trk);",
        "                        wpn.Fire(trk);",
        "                        fired = true;",
        "                     }",
        "                  }",
        "               }",
        "            }",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]

def _radar_block(frequency_mhz: float) -> list[str]:
    """搜索雷达：与 blocks 里验证过的参数一致，只是频率按想定替换。"""
    return [
        "   sensor radar WSF_RADAR_SENSOR",
        "      frame_time 4 sec",
        "      one_m2_detect_range 80 nm",
        "      maximum_range 150 nm",
        "      ignore_same_side",
        "      reports_location",
        "      reports_velocity",
        "      reports_bearing",
        "      internal_link track_proc",
        "      on",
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


def _esm_block(frequency_mhz: float) -> list[str]:
    """被动电子侦察：只收不发，必须声明频段，否则初始化阶段直接失败。"""
    return [
        "   sensor esm WSF_ESM_SENSOR",
        "      frame_time 2 sec",
        "      maximum_range 200 nm",
        "      ignore_same_side",
        "      reports_bearing",
        "      reports_frequency",
        f"      frequency_band {max(frequency_mhz - 1000.0, 1.0):g} mhz "
        f"{frequency_mhz + 1000.0:g} mhz",
        "      internal_link track_proc",
        "      on",
        "   end_sensor",
    ]


def _jammer_block(platform: PlatformSpec, frequency_mhz: float) -> list[str]:
    """RF 噪声干扰机：武器本体 + 到点开机的脚本处理器。"""
    low = max(frequency_mhz - 500.0, 1.0)
    high = frequency_mhz + 500.0
    return [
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


def _platform_type_block(
    platform: PlatformSpec, frequency_mhz: float
) -> list[str]:
    """渲染一个 platform_type：mover + 装备组件。"""
    lines = [f"platform_type {type_name(platform)} WSF_PLATFORM"]
    if platform.domain == "air":
        lines.append("   spatial_domain air")
    lines.append(f"   mover {DOMAIN_MOVER[platform.domain]}")
    lines.append("   end_mover")
    lines.append("")

    if "radar" in platform.equipment:
        lines += _radar_block(frequency_mhz)
    if "eoir" in platform.equipment:
        lines += _eoir_block()
    if "esm" in platform.equipment:
        lines += _esm_block(frequency_mhz)
    if "jammer" in platform.equipment:
        lines += _jammer_block(platform, frequency_mhz)
    fire_items = [item for item in ("aam", "sam") if item in platform.equipment]
    for item in fire_items:
        lines += _weapon_block(item)
    # 一门自动交战脚本即可覆盖该平台所有火力，避免多弹种重复开火
    if fire_items:
        lines += _shooter_block(fire_items[0])
    # 有雷达或需要共享航迹时才挂处理器，避免空处理器被引擎忽略
    if "radar" in platform.equipment or "comm" in platform.equipment:
        lines += _track_processor(platform)
    if "comm" in platform.equipment or platform.commander:
        lines += _comm_block(platform)

    lines.append("end_platform_type")
    return lines


def _platform_instance(platform: PlatformSpec, name: str) -> list[str]:
    """渲染一个平台实例：阵营 + 航路或定点。"""
    lines = [f"platform {name} {type_name(platform)}", f"   side {platform.side}"]
    if len(platform.route) >= 2:
        lines += _route_block(platform.route, "   ")
    elif platform.route:
        point = platform.route[0]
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
    lines = [
        "radar_signature TARGET_SIG",
        "   constant 10 m^2",
        "end_radar_signature",
        "",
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
    lines += _missile_globals(
        {item for platform in laydown.platforms for item in platform.equipment}
    )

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

    # 同型平台共用一个 platform_type，避免重复定义撑大工程
    seen: dict[str, PlatformSpec] = {}
    for platform in laydown.platforms:
        seen.setdefault(type_name(platform), platform)
    for platform in seen.values():
        lines += _platform_type_block(platform, laydown.radar_frequency_mhz)
        lines.append("")

    for platform in laydown.platforms:
        for name in _instance_names(platform):
            lines += _platform_instance(platform, name)
            lines.append("")

    lines.append("event_output")
    lines.append("   file output/events.evt")
    lines += [f"   enable {name}" for name in EVENT_ENABLES]
    lines.append("end_event_output")
    lines.append("")
    lines.append(f"end_time {laydown.duration_sec:g} sec")
    lines.append("")

    return {"main.txt": "\n".join(lines)}
