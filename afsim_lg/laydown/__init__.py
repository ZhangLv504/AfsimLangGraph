"""部署态想定的结构定义与模板渲染。

模型只输出 `Laydown` 结构（平台、阵营、航路、装备），AFSIM 文本由
`render.render` 按实测过的构件确定性拼装，避免逐行写代码带来的块闭合、
组件挂载与类型引用错误。
"""

from afsim_lg.laydown.render import render, type_name
from afsim_lg.laydown.schema import (
    AreaSpec,
    CircleArea,
    ComponentRef,
    GeoPoint,
    GroupSpec,
    Laydown,
    MissionSpec,
    NetworkSpec,
    PlatformSpec,
    PolygonArea,
    Waypoint,
    export_v1_subset,
    migrate_v1_to_v2,
)

__all__ = [
    "render", "type_name", "Laydown", "PlatformSpec", "Waypoint", "ComponentRef",
    "GroupSpec", "NetworkSpec", "AreaSpec", "CircleArea", "PolygonArea", "GeoPoint",
    "MissionSpec", "migrate_v1_to_v2", "export_v1_subset",
]
