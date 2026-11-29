"""esm 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, rehead


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _esm_block

    frequency = values["frequency_mhz"]
    key = f"ESM_{frequency:g}MHZ" + ("_SIDE" if values["reports_side"] else "")
    lines = _esm_block(frequency, reports_side=values["reports_side"])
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
        ),
        builder=_build,
        evidence=("Doc/历史/阶段25-蓝图链路.md", "Doc/历史/阶段29-反辐射导弹与辐射源门控.md"),
        support_level="supported",
        acceptance=("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED"),
    ),
    default=True,
)
