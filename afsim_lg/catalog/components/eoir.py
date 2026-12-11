"""eoir 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, rehead


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _eoir_block

    mast_height_m = values["mast_height_m"]
    key = "EOIR_DEFAULT" + (
        f"_H{mast_height_m:g}M".replace(".", "P") if mast_height_m > 0 else ""
    )
    lines = _eoir_block(mast_height_m=mast_height_m)
    node = component(
        key,
        rehead(lines, "sensor eoir WSF_EOIR_SENSOR", f"sensor {key} WSF_EOIR_SENSOR"),
        (f"sensor eoir {key}",),
        family="sensor",
        base_type="WSF_EOIR_SENSOR",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


register(
    ComponentDef(
        key="eoir",
        family="eoir",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(Parameter("mast_height_m", 0.0, minimum=0, maximum=200),),
        builder=_build,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段32-固定站点补齐.md"),
        support_level="supported",
        acceptance=("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED"),
    ),
    default=True,
)
