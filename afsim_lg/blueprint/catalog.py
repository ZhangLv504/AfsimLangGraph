"""蓝图组件预设：委托数据驱动注册表生成 IR Component。"""

from afsim_lg.afsim_ir import Component
from afsim_lg.catalog import build as build_component
from afsim_lg.laydown.render import FIRE_ITEMS, build_platform_component
from afsim_lg.laydown.schema import PlatformSpec


def mount_lines(component: Component) -> list[str]:
    lines: list[str] = []
    for mount in component.mounts:
        lines.append(f"   {mount}")
        lines.append(f"   end_{mount.split()[0]}")
    return lines


def radar(
    range_km: float | None,
    frequency_mhz: float,
    *,
    reports_side: bool = False,
    initially_on: bool = True,
) -> Component:
    return build_component(
        "radar",
        {
            "range_km": range_km,
            "frequency_mhz": frequency_mhz,
            "reports_side": reports_side,
            "initially_on": initially_on,
        },
    ).component


def eoir() -> Component:
    return build_component("eoir").component


def esm(frequency_mhz: float, reports_side: bool = False) -> Component:
    return build_component(
        "esm",
        {"frequency_mhz": frequency_mhz, "reports_side": reports_side},
    ).component


def jammer(frequency_mhz: float, auto_start: bool = True) -> Component:
    return build_component(
        "jammer",
        {"frequency_mhz": frequency_mhz, "auto_start": auto_start},
    ).component


def shooter(item: str, range_m: float) -> Component:
    return build_component("shooter", {"item": item, "range_m": range_m}).component


def track_proc(platform: PlatformSpec) -> Component:
    return build_component(
        "track_proc",
        {
            "side": platform.side,
            "reporting": "comm" in platform.equipment or platform.commander,
        },
    ).component


def weapon_mounts(platform: PlatformSpec, controls=None) -> list[str]:
    lines: list[str] = []
    for item in FIRE_ITEMS:
        if item not in platform.equipment:
            continue
        lines += build_platform_component(
            platform,
            item,
            {
                "quantity": platform.weapon_quantity,
                "depth": platform.magazine_depth,
                "increment": platform.reload_increment,
                "cooperative": platform.name
                in getattr(controls, "coop_shooters", frozenset()),
                "weapon_range_km": platform.weapon_range_km,
            },
            protected=("weapon_range_km", "cooperative") if controls is not None else ("weapon_range_km",),
        ).lines
    return lines


def comm_mounts(platform: PlatformSpec) -> list[str]:
    if "comm" not in platform.equipment and not platform.commander:
        return []
    return list(
        build_platform_component(
            platform,
            "comm",
            {"side": platform.side, "commander": platform.commander},
            protected=("side", "commander"),
        ).lines
    )


__all__ = [
    "Component",
    "comm_mounts",
    "eoir",
    "esm",
    "jammer",
    "mount_lines",
    "radar",
    "shooter",
    "track_proc",
    "weapon_mounts",
]
