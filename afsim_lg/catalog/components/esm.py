"""esm 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, rehead


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _esm_block

    frequency = values["frequency_mhz"]
    mast_height_m = values["mast_height_m"]
    key = f"ESM_{frequency:g}MHZ"
    if mast_height_m > 0:
        key += f"_H{mast_height_m:g}M".replace(".", "P")
    if values["reports_side"]:
        key += "_SIDE"
    lines = _esm_block(
        frequency,
        reports_side=values["reports_side"],
        mast_height_m=mast_height_m,
    )
    node = component(
        key,
        rehead(lines, "sensor esm WSF_ESM_SENSOR", f"sensor {key} WSF_ESM_SENSOR"),
        (f"sensor esm {key}",),
        family="sensor",
        base_type="WSF_ESM_SENSOR",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


register(
    ComponentDef(
        key="esm",
        family="esm",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(
            Parameter("frequency_mhz", 9000.0, minimum=0),
            Parameter("reports_side", False, kind="bool"),
            Parameter("mast_height_m", 0.0, minimum=0, maximum=200),
        ),
        builder=_build,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段29-反辐射导弹与辐射源门控.md"),
        support_level="supported",
        acceptance=("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED"),
    ),
    default=True,
)
