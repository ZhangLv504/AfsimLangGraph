"""radar 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, rehead


def _slug(value: float) -> str:
    return f"{value:g}".replace(".", "P")


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.common import (
        DEFAULT_RADAR_RANGE_NM,
        radar_antenna_pattern_name,
    )
    from afsim_lg.laydown.build_ir.sensors import _radar_block

    range_km = values["range_km"]
    frequency = values["frequency_mhz"]
    power_w = values["power_w"]
    azimuth_beamwidth = values["azimuth_beamwidth_deg"]
    elevation_beamwidth = values["elevation_beamwidth_deg"]
    pulse_width_us = values["pulse_width_us"]
    prf_hz = values["prf_hz"]
    mast_height_m = values["mast_height_m"]
    pattern = (
        radar_antenna_pattern_name(azimuth_beamwidth, elevation_beamwidth)
        if azimuth_beamwidth and elevation_beamwidth
        else "SEARCH_ANTENNA"
    )
    label = f"{round(range_km):g}KM" if range_km else f"{DEFAULT_RADAR_RANGE_NM:g}NM"
    key = f"RADAR_{label}_{frequency:g}MHZ".replace(".", "P")
    # 参数进类型名，避免不同功率或波束的雷达共用同一份部件定义
    if power_w is not None:
        key += f"_P{_slug(power_w)}W"
    if pattern != "SEARCH_ANTENNA":
        key += f"_B{_slug(azimuth_beamwidth)}X{_slug(elevation_beamwidth)}"
    if pulse_width_us is not None:
        key += f"_PW{_slug(pulse_width_us)}US"
    if prf_hz is not None:
        key += f"_PRF{_slug(prf_hz)}HZ"
    if mast_height_m > 0:
        key += f"_H{_slug(mast_height_m)}M"
    if values["reports_side"]:
        key += "_SIDE"
    if values["terrain_masking"]:
        key += "_TM"
    if not values["initially_on"]:
        key += "_OFF"
    lines = _radar_block(
        frequency,
        range_km,
        reports_side=values["reports_side"],
        initially_on=values["initially_on"],
        power_w=power_w,
        pulse_width_us=pulse_width_us,
        prf_hz=prf_hz,
        antenna_pattern=pattern,
        mast_height_m=mast_height_m,
        terrain_masking=values["terrain_masking"],
    )
    node = component(
        key,
        rehead(lines, "sensor radar WSF_RADAR_SENSOR", f"sensor {key} WSF_RADAR_SENSOR"),
        (f"sensor radar {key}",),
        family="sensor",
        base_type="WSF_RADAR_SENSOR",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


register(
    ComponentDef(
        key="radar",
        family="radar",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(
            Parameter("range_km", None, minimum=0, maximum=1000, nullable=True),
            Parameter("frequency_mhz", 9000.0, minimum=0),
            Parameter("power_w", None, minimum=0, nullable=True),
            Parameter("azimuth_beamwidth_deg", None, minimum=0, maximum=180, nullable=True),
            Parameter("elevation_beamwidth_deg", None, minimum=0, maximum=180, nullable=True),
            Parameter("pulse_width_us", None, minimum=0, nullable=True),
            Parameter("prf_hz", None, minimum=0, nullable=True),
            Parameter("mast_height_m", 0.0, minimum=0, maximum=200),
            Parameter("reports_side", False, kind="bool"),
            Parameter("terrain_masking", False, kind="bool"),
            Parameter("initially_on", True, kind="bool"),
        ),
        builder=_build,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段26-交战门限与解析健壮性.md"),
        support_level="supported",
        acceptance=("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED"),
        description=(
            "搜索雷达；range_km=None 保留 80 nm 默认指纹。"
            "power_w/波束/脉宽/PRF 为 None 时保留原模板值。"
        ),
    ),
    default=True,
)
