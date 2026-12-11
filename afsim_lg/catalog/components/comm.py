"""comm 组件族。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register


def _build(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _comm_block
    from afsim_lg.laydown.schema import PlatformSpec

    platform = PlatformSpec(
        name="component",
        side=values["side"],
        equipment=["comm"],
        commander=values["commander"],
    )
    return ComponentBuild(component=None, lines=tuple(_comm_block(platform)))


register(
    ComponentDef(
        key="comm",
        family="comm",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(
            Parameter("side", "red", kind="enum", choices=("red", "blue", "green", "white")),
            Parameter("commander", False, kind="bool"),
        ),
        builder=_build,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段32-固定站点补齐.md"),
        support_level="supported",
        acceptance=("MESSAGE_TRANSMITTED", "MESSAGE_RECEIVED"),
    ),
    default=True,
)
