"""jammer 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, dedent


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _jammer_block

    frequency = values["frequency_mhz"]
    auto_start = values["auto_start"]
    key = f"JAMMER_{frequency:g}MHZ" + ("" if auto_start else "_BEHAVIOR")
    lines = _jammer_block(frequency, auto_start=auto_start)
    text = "\n".join(dedent(lines))
    text = text.replace(
        "weapon jammer WSF_RF_JAMMER", f"weapon {key}_RF WSF_RF_JAMMER", 1
    ).replace(
        "processor ecm WSF_SCRIPT_PROCESSOR",
        f"processor {key}_CTRL WSF_SCRIPT_PROCESSOR",
        1,
    )
    mounts = [f"weapon jammer {key}_RF"]
    if auto_start:
        mounts.append(f"processor ecm {key}_CTRL")
    node = component(
        key,
        text + "\n",
        tuple(mounts),
        family="weapon",
        base_type="WSF_RF_JAMMER",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


register(
    ComponentDef(
        key="jammer",
        family="jammer",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(
            Parameter("frequency_mhz", 9000.0, minimum=0),
            Parameter("auto_start", True, kind="bool"),
        ),
        builder=_build,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段46-AFSIM探针结论.md"),
        support_level="supported",
        acceptance=("JAMMING_ATTEMPT",),
    ),
    default=True,
)
