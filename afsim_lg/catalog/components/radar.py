"""radar 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, rehead


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.common import DEFAULT_RADAR_RANGE_NM
    from afsim_lg.laydown.build_ir.sensors import _radar_block

    range_km = values["range_km"]
    frequency = values["frequency_mhz"]
    label = f"{round(range_km):g}KM" if range_km else f"{DEFAULT_RADAR_RANGE_NM:g}NM"
    key = f"RADAR_{label}_{frequency:g}MHZ".replace(".", "P")
    if values["reports_side"]:
        key += "_SIDE"
    if not values["initially_on"]:
        key += "_OFF"
    lines = _radar_block(
        frequency,
        range_km,
        reports_side=values["reports_side"],
        initially_on=values["initially_on"],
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
            Parameter("reports_side", False, kind="bool"),
            Parameter("initially_on", True, kind="bool"),
        ),
        builder=_build,
        evidence=("Doc/历史/阶段25-蓝图链路.md", "Doc/历史/阶段26-交战门限与解析健壮性.md"),
        support_level="supported",
        acceptance=("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED"),
        description="搜索雷达；range_km=None 保留 80 nm 默认指纹。",
    ),
    default=True,
)
