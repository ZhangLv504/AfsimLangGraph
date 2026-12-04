"""AFSIM IR 构建：globals。"""

from __future__ import annotations

from afsim_lg.laydown.schema import Laydown, PlatformSpec, SeekerParams, Waypoint
from afsim_lg.laydown.platforms import PlatformModel, model_by_key
from afsim_lg.laydown.build_ir.iads import (
    iads_chains,
    iads_globals,
    iads_platform_names,
)
from afsim_lg.laydown.build_ir.common import (
    ARTILLERY_TABLES,
    MISSILE_WEAPON,
    MORTAR_TABLES,
    ROCKET_TABLES,
    SPACE_START_DATE,
    SPACE_START_TIME,
    artillery_table,
    mortar_table,
    radar_antenna_pattern_name,
    rocket_table,
)


def _missile_seeker_key(seeker: SeekerParams) -> str:
    """导引头参数指纹：同类参数共用一套导弹类型，避免重复定义。"""
    return (
        f"R{seeker.range_km:g}KM_F{seeker.frequency_mhz:g}MHZ".replace(".", "P")
    )


def _missile_seeker_lines(seeker: SeekerParams) -> list[str]:
    """主动雷达导引头的传感器与目标交接块。

    依据 `demos/base_types/weapons/aam/medium_range_radar_missile.txt`：
    导弹自带的 `WSF_RADAR_SENSOR` 负责末段建迹，`WSF_WEAPON_TRACK_PROCESSOR`
    控制开机时机，cue 脚本把航迹交给制导计算机。
    """
    frame_time = seeker.scan_interval_sec or 1.0
    power = seeker.power_w or 35.0
    maximum_range = seeker.range_km * 1.3
    return [
        "   sensor seeker WSF_RADAR_SENSOR",
        "      off",
        "      internal_link track_mgr",
        "      internal_link weapon_manager",
        f"      frame_time {frame_time:g} sec",
        f"      one_m2_detect_range {seeker.range_km:g} km",
        f"      maximum_range {maximum_range:g} km",
        "      slew_mode azimuth_and_elevation",
        "      azimuth_slew_limits -60 deg 60 deg",
        "      elevation_slew_limits -60 deg 60 deg",
        "      scan_mode azimuth_and_elevation",
        "      azimuth_scan_limits -60 deg 60 deg",
        "      elevation_scan_limits -60 deg 60 deg",
        "      transmitter",
        "         antenna_pattern SEEKER_ANTENNA",
        f"         power {power:g} w",
        f"         frequency {seeker.frequency_mhz:g} mhz",
        "         pulse_width 1.0 usec",
        "         pulse_repetition_interval 350 usec",
        "      end_transmitter",
        "      receiver",
        "         bandwidth 1 mhz",
        "      end_receiver",
        "      hits_to_establish_track 2 2",
        "      hits_to_maintain_track 1 3",
        "      reports_location",
        "      reports_velocity",
        "      track_quality 1.0",
        "      ignore_domain land",
        "      ignore_domain surface",
        "      ignore_domain subsurface",
        "      ignore_domain space",
        "   end_sensor",
        "",
        "   processor track_mgr WSF_TRACK_PROCESSOR",
        "      master_track_processor",
        "   end_processor",
        "",
        "   processor weapon_manager WSF_WEAPON_TRACK_PROCESSOR",
        "      turn_on_sensor seeker at_time 20 s before_intercept",
        "      coast_time 100 s",
        "      uplink_required false",
        "   end_processor",
        "",
        # 制导计算机读 CurrentTarget；没有航迹时保持最后目标（惯性记忆的近似）
        "   processor cue WSF_SCRIPT_PROCESSOR",
        "      update_interval 0.5 sec",
        "      on_update",
        '         WsfLocalTrackList tracks = PLATFORM.TrackList("track_mgr");',
        "         if (tracks.Count() > 0)",
        "         {",
        "            PLATFORM.SetCurrentTarget(tracks.Entry(0));",
        "         }",
        "      end_on_update",
        "   end_processor",
    ]


def _missile_type_lines(name: str, seeker: SeekerParams | None = None) -> list[str]:
    """生成一个导弹 platform_type；seeker 为 None 时保持 perfect tracker。"""
    lines = [
        f"platform_type {name} WSF_PLATFORM",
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
    ]
    if seeker is None:
        lines += [
            "   processor tracker WSF_PERFECT_TRACKER",
            "      update_interval 0.10 s",
            "   end_processor",
        ]
    else:
        lines += _missile_seeker_lines(seeker)
    lines += [
        "   processor fuse WSF_AIR_TARGET_FUSE",
        "      max_time_of_flight_to_detonate 120.0 sec",
        "   end_processor",
        "end_platform_type",
        "",
    ]
    return lines


def _missile_weapon_lines(item: str, platform_type: str, key: str = "") -> list[str]:
    """生成一枚导弹的 weapon 定义；key 非空时武器名也带同指纹。"""
    name = MISSILE_WEAPON[item]
    if key:
        name = f"{name}_{key}"
    return [
        f"weapon {name} WSF_EXPLICIT_WEAPON",
        f"   launched_platform_type {platform_type}",
        "   launch_delta_v 10.0 0.0 0.0 m/s",
        "   weapon_effects MISSILE_EFFECT",
        "end_weapon",
        "",
    ]


def _missile_globals(laydown: Laydown, exclude: frozenset[str] | set[str] = frozenset()) -> list[str]:
    """导弹平台与武器定义：只有平台真的挂了火力才输出。

    阻力系数是这套模板能不能打中的第一决定因素。早期这里给的是 cd 1.35–2.0，
    比真实空空弹高一个量级：同场景下（巡逻射手 28 km 拦截）导弹末段被阻力
    拖到只剩 269 m/s，而目标 216 m/s，接近速度 53 m/s，制导再好也追不上。
    把整条 cd 曲线压到 0.25–0.5 后，同一场景 PCA 从 36 m 收到 0.6 m 并真的
    击落目标。数值按原曲线等比缩放 0.25，形状（跨声速抬升）保持不变。

    需求点名武器型号时额外生成一套真实主动雷达导引头导弹类型；没点名的
    想定继续用 perfect tracker，保持既有回归不变。
    """
    platforms = [p for p in laydown.platforms if p.name not in exclude]
    equipment = {str(item) for platform in platforms for item in platform.equipment}
    items = sorted(equipment & {"aam", "sam"})
    if not items:
        return []
    seekers: dict[str, SeekerParams] = {}
    for platform in platforms:
        if platform.weapon_seeker is not None:
            seekers.setdefault(
                _missile_seeker_key(platform.weapon_seeker), platform.weapon_seeker
            )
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
    ]
    for key in sorted(seekers):
        lines += _missile_type_lines(f"MISSILE_{key}", seekers[key])
    # 只有真的存在没绑定导引头的导弹平台时才保留 perfect 模板，避免全
    # 导引头场景里多出一套没人用的死定义
    has_plain = any(
        platform.weapon_seeker is None
        and {"aam", "sam"} & {str(item) for item in platform.equipment}
        for platform in platforms
    )
    if has_plain:
        lines += _missile_type_lines("MISSILE")
    # 制导已经能把脱靶量收到 1 m 内，10 m/0.5 会让“命中却不毁伤”占掉一半，
    # 验收读起来像打不中。20 m 是官方中距弹的破片半径量级，pk 取 0.8。
    lines += [
        "weapon_effects MISSILE_EFFECT WSF_GRADUATED_LETHALITY",
        "   radius_and_pk 20.0 m 0.8",
        "end_weapon_effects",
        "",
    ]
    for key in sorted(seekers):
        for item in items:
            lines += _missile_weapon_lines(item, f"MISSILE_{key}", key)
    if has_plain:
        for item in items:
            lines += _missile_weapon_lines(item, "MISSILE")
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

def _header(laydown: Laydown) -> list[str]:
    """文件头：只写想定摘要，不写会干扰解析的字符。"""
    return [
        f"# 想定：{laydown.scenario}",
        f"# 生成方式：部署态模板渲染（确定性），时长 {laydown.duration_sec:g} 秒",
        "",
    ]

def _radar_beam_patterns(laydown: Laydown) -> list[str]:
    """按雷达方位/俯仰波束宽度生成全局方向图并按名去重。"""
    lines: list[str] = []
    seen: set[str] = set()
    for platform in laydown.platforms:
        for item in platform.equipment:
            if getattr(item, "family", str(item)) != "radar":
                continue
            params = getattr(item, "params", None) or {}
            azimuth = params.get("azimuth_beamwidth_deg")
            elevation = params.get("elevation_beamwidth_deg")
            if not (azimuth and elevation):
                continue
            name = radar_antenna_pattern_name(float(azimuth), float(elevation))
            if name in seen:
                continue
            seen.add(name)
            lines += [
                f"antenna_pattern {name}",
                "   rectangular_pattern",
                "      peak_gain 0 dB",
                "      minimum_gain -20 dB",
                f"      azimuth_beamwidth {float(azimuth):g} deg",
                f"      elevation_beamwidth {float(elevation):g} deg",
                "   end_rectangular_pattern",
                "end_antenna_pattern",
                "",
            ]
    return lines


def _globals(
    laydown: Laydown, routes: dict[str, list[Waypoint]] | None = None
) -> list[str]:
    """全局共享定义：信号特征、天线、数据链、通信组、低空地形。"""
    from afsim_lg.laydown.terrain import (
        needs_low_alt_terrain,
        plan_terrain_spec,
        terrain_block_lines,
    )

    # 平台没有通用签名：未引用 radar_signature 时引擎按默认（实测等效 1000 m^2）
    # 处理，`TARGET_SIG` 这块定义了也没人引用，属于会误导人的死输出，已删除。
    lines: list[str] = []
    if needs_low_alt_terrain(laydown):
        lines += terrain_block_lines(plan_terrain_spec(laydown, routes))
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
    ]
    # 只有导弹真的绑定了导引头才输出，避免给普通想定多加无用定义
    if any(
        platform.weapon_seeker is not None for platform in laydown.platforms
    ):
        lines += [
            "antenna_pattern SEEKER_ANTENNA",
            "   circular_pattern",
            "      beamwidth 4.0 deg",
            "      peak_gain 30.0 dB",
            "      minimum_gain -10.0 dB",
            "   end_circular_pattern",
            "end_antenna_pattern",
            "",
        ]
    lines += [
        "antenna_pattern JAMMER_ANTENNA",
        "   circular_pattern",
        "      peak_gain 10 dB",
        "      beamwidth 10 deg",
        "   end_circular_pattern",
        "end_antenna_pattern",
        "",
    ]
    lines += _radar_beam_patterns(laydown)
    lines += [
        "comm BASIC_COMM WSF_COMM_TRANSCEIVER",
        "end_comm",
        "",
    ]
    # 火力构件只在真的挂载时输出，避免空工程里塞一堆没用的导弹定义
    iads_names = iads_platform_names(laydown)
    equipment = {
        item
        for platform in laydown.platforms
        if platform.name not in iads_names
        for item in platform.equipment
    }
    lines += _missile_globals(laydown, iads_names)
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
    if iads_chains(laydown):
        lines += iads_globals(laydown)

    # 任一方有通信需求才建网络，否则 group 会成为空壳
    if any(
        (platform.commander or "comm" in platform.equipment)
        and platform.name not in iads_names
        for platform in laydown.platforms
    ):
        # 组模板与组实例必须不同名，CreateGroup 的第二个参数是模板
        lines.append("group NET_TPL WSF_GROUP end_group")
        lines.append("")
        lines.append("script void CreateGroups()")
        for side in laydown.sides:
            if any(
                (p.commander or "comm" in p.equipment) and p.name not in iads_names
                for p in laydown.of_side(side)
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
