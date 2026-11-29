"""eoir 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, register
from afsim_lg.catalog.components._common import component, rehead


def _build(_values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _eoir_block

    lines = _eoir_block()
    node = component(
        "EOIR_DEFAULT",
        rehead(lines, "sensor eoir WSF_EOIR_SENSOR", "sensor EOIR_DEFAULT WSF_EOIR_SENSOR"),
        ("sensor eoir EOIR_DEFAULT",),
        family="sensor",
        base_type="WSF_EOIR_SENSOR",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


register(
    ComponentDef(
        key="eoir",
        family="eoir",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(),
        builder=_build,
        evidence=("Doc/历史/阶段25-蓝图链路.md", "Doc/历史/阶段32-固定站点补齐.md"),
        support_level="supported",
        acceptance=("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED"),
    ),
    default=True,
)
