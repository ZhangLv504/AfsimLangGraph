"""AFSIM IR 构建：sensors。"""

from __future__ import annotations

from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.laydown.build_ir.common import DEFAULT_RADAR_MAX_NM, DEFAULT_RADAR_RANGE_NM


def _radar_block(
    frequency_mhz: float,
    range_km: float | None,
    *,
    reports_side: bool = False,
    initially_on: bool = True,
    power_w: float | None = None,
    pulse_width_us: float | None = None,
    prf_hz: float | None = None,
    antenna_pattern: str = "SEARCH_ANTENNA",
    mast_height_m: float = 0.0,
    terrain_masking: bool = False,
) -> list[str]:
    """搜索雷达：与 blocks 里验证过的参数一致，频率与探测距离按想定替换。

    Args:
        frequency_mhz: 工作频率。
        range_km: 需求给出的探测距离（公里）；None 时用模板默认 80 nm。
        reports_side: 是否让航迹携带敌我阵营，受控行为编译器按需开启。
        initially_on: 传感器初始状态；EMCON 初始静默时写 off。
        power_w: 发射峰值功率（瓦）；None 保留模板 200 kw。
        pulse_width_us: 脉宽（微秒）；None 保留模板 1.0 usec。
        prf_hz: 脉冲重复频率（赫兹）；None 保留模板 PRI 350 usec。
        antenna_pattern: 全局方向图名；默认 SEARCH_ANTENNA。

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
        *(["      location 0 0 -" + f"{mast_height_m:g} m"] if mast_height_m > 0 else []),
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
        f"         antenna_pattern {antenna_pattern}",
        f"         power {power_w:g} w" if power_w is not None else "         power 200 kw",
        f"         frequency {frequency_mhz:g} mhz",
        f"         pulse_width {pulse_width_us:g} usec"
        if pulse_width_us is not None
        else "         pulse_width 1.0 usec",
        f"         pulse_repetition_interval {1e6 / prf_hz:g} usec"
        if prf_hz
        else "         pulse_repetition_interval 350 usec",
        *(["         check_terrain_masking true"] if terrain_masking else []),
        "      end_transmitter",
        "      receiver",
        f"         antenna_pattern {antenna_pattern}",
        "         bandwidth 1.0 mhz",
        *(["         check_terrain_masking true"] if terrain_masking else []),
        "      end_receiver",
        "   end_sensor",
    ]

def _eoir_block(mast_height_m: float = 0.0) -> list[str]:
    """光电/红外侦察传感器。

    angular_resolution 是 EOIR 的必填项，缺了引擎在初始化阶段就报
    `Either 'angular_resolution' or 'pixel_count' must be specified`。
    """
    return [
        "   sensor eoir WSF_EOIR_SENSOR",
        *(["      location 0 0 -" + f"{mast_height_m:g} m"] if mast_height_m > 0 else []),
        "      frame_time 2 sec",
        "      maximum_range 40 nm",
        "      ignore_same_side",
        "      reports_location",
        "      angular_resolution 0.1 degrees",
        "      internal_link track_proc",
        "      on",
        "   end_sensor",
    ]

def _esm_block(
    frequency_mhz: float,
    reports_side: bool = False,
    mast_height_m: float = 0.0,
) -> list[str]:
    """被动电子侦察：只收不发，必须声明频段，否则初始化阶段直接失败。"""
    return [
        "   sensor esm WSF_ESM_SENSOR",
        *(["      location 0 0 -" + f"{mast_height_m:g} m"] if mast_height_m > 0 else []),
        "      frame_time 2 sec",
        "      maximum_range 200 nm",
        "      ignore_same_side",
        "      reports_bearing",
        "      reports_frequency",
        "      reports_pulsewidth",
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
