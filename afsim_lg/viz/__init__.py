"""三维可视化数据编译器：部署态 + 仿真事件 → 前端可直接消费的 CZML / 军标。"""

from afsim_lg.viz.czml import (
    DEFAULT_EPOCH,
    InstancePlacement,
    build_czml,
    instance_layout,
    radar_range_km,
    route_timeline,
    weapon_range_km,
)
from afsim_lg.viz.icons import (
    EVENT_COLORS,
    ICON_CATEGORIES,
    SIDE_COLORS,
    event_rgba,
    icon_category,
    icon_image,
    icon_key,
    side_color,
    side_rgba,
)

__all__ = [
    "DEFAULT_EPOCH",
    "EVENT_COLORS",
    "ICON_CATEGORIES",
    "SIDE_COLORS",
    "InstancePlacement",
    "build_czml",
    "event_rgba",
    "icon_category",
    "icon_image",
    "icon_key",
    "instance_layout",
    "radar_range_km",
    "route_timeline",
    "side_color",
    "side_rgba",
    "weapon_range_km",
]
