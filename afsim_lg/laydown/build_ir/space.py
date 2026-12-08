"""AFSIM IR 构建：space。"""

from __future__ import annotations

from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.laydown.build_ir.common import SPACE_EPOCH, _lat_text, _lon_text, orbit_velocity, type_name


def _space_sensor_block(
    alt_km: float,
    *,
    reports_side: bool = False,
    link_track_proc: bool = False,
    sensor_name: str = "geo",
) -> list[str]:
    """卫星对地几何传感器。

    用 `WSF_GEOMETRIC_SENSOR` 而不是雷达：它只做几何可见性判定（视场 + 距离 +
    遮挡），正好对应“卫星能不能看到这块地面”。`on` 必须显式写——关着的话
    一条探测事件都不会产生（实测）。

    最大距离随轨道高度放大：固定 2000 km 时 35786 km 的同步卫星永远看不见
    地面，星下点就在正下方也不会产生一次探测。

    Args:
        alt_km: 轨道高度（公里），用于推算到地面的斜距上限。
        reports_side: 为 True 时输出 `reports_side` 供行为脚本识别敌我阵营。
        link_track_proc: 为 True 时连接到站内 `track_proc` 以填充 `MasterTrackList`。

    Returns:
        渲染出的 sensor 块行。
    """
    # 星下点斜距就是高度本身，再加 2500 km 覆盖视场边缘的地面点
    reach_km = max(alt_km + 2500.0, 2000.0)
    lines = [
        f"   sensor {sensor_name} WSF_GEOMETRIC_SENSOR",
        "      tilt -90 deg",
        "      frame_time 10 s",
        f"      maximum_range {reach_km:g} km",
        "      field_of_view circular",
        "         half_angle 60 deg",
        "      end_field_of_view",
        "      ignore_same_side",
        "      reports_location",
    ]
    if reports_side:
        lines.append("      reports_side")
    if link_track_proc:
        lines.append("      internal_link track_proc")
    lines.extend([
        "      on",
        "   end_sensor",
    ])
    return lines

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

def _space_type_block(platform: PlatformSpec, *, controls=None) -> list[str]:
    """卫星平台类型：space 域 + 轨道 mover + 对地传感器 + 遥测。

    两种轨道来源：

    - 需求给星下点：`WSF_SPACE_MOVER` + 实例上的 `initial_state_lla`，历元固定；
    - 需求给两行根数：`WSF_NORAD_SPACE_MOVER` + `orbit` 块，星下点由根数决定。

    变轨脚本挂在类型里，因为同名类型的轨道参数已经完全一致（`type_name()`
    把高度/倾角/偏心率都编进了名字）。

    Args:
        platform: 平台声明（取轨道参数与变轨参数）。
        controls: 行为编译器输出的声明级渲染控制。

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
    needs_tracks = controls is not None and platform.name in getattr(
        controls, "reports_side", frozenset()
    )
    # 几何传感器按声明载荷族命名（物理仍为几何可见性抽象，见 §20）；
    # 无载荷声明的通用卫星保持 geo 名，历史快照不变
    sensor_name = next(
        (family for family in ("radar", "eoir", "esm") if family in platform.equipment),
        "geo",
    )
    lines += _space_sensor_block(
        platform.orbit_alt_km,
        reports_side=needs_tracks,
        link_track_proc=needs_tracks,
        sensor_name=sensor_name,
    )
    if needs_tracks:
        lines += [
            "   processor track_proc WSF_TRACK_PROCESSOR",
            "   end_processor",
        ]
    if "comm" in platform.equipment:
        # 卫星通信终端：加入本阵营网络；需要星上航迹处理时补最小 track_proc
        lines += [
            "   comm datalink BASIC_COMM",
            f"      group_join {platform.side.upper()}_NET",
            "   end_comm",
        ]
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
    type_label: str | None = None,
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
        type_label: 渲染后的平台类型名；未传时回退 `type_name(platform)`。

    Returns:
        渲染出的 platform 块行。
    """
    lines = [
        f"platform {name} {type_label or type_name(platform)}",
        f"   side {platform.side}",
    ]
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
