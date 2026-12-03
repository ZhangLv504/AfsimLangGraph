"""部署态渲染兼容壳；实现已拆分到 build_ir。"""

from __future__ import annotations

from afsim_lg.afsim_ir import (
    PlatformInstance,
    PlatformType,
    Scenario,
    TextBlock,
    parse_type_components,
    serialize_single,
)
from afsim_lg.config import render_mode
from afsim_lg.laydown.schema import Laydown, PlatformSpec
from afsim_lg.laydown.build_ir import *  # noqa: F401,F403

def build_ir(laydown: Laydown) -> Scenario:
    """把部署态构建为不可变 IR，并保留旧序列化的精确行序列。"""
    from afsim_lg.laydown.behavior_compiler import BehaviorControls, behavior_controls
    from afsim_lg.laydown.terrain import needs_low_alt_terrain

    header_lines = _header(laydown)
    routes = resolve_routes(laydown)
    global_lines = _globals(laydown, routes)
    lines = header_lines + global_lines

    controls = behavior_controls(laydown) if getattr(laydown, "behaviors", None) else None
    if needs_low_alt_terrain(laydown):
        if controls is None:
            controls = BehaviorControls(terrain_masking=True)
        else:
            controls.terrain_masking = True
    iads_names = iads_platform_names(laydown)
    seen: dict[str, PlatformSpec] = {}
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        seen.setdefault(render_type_name(platform, controls), platform)

    platform_types: list[PlatformType] = []
    for platform in seen.values():
        type_label = render_type_name(platform, controls)
        block_lines = _platform_type_block(
            platform,
            laydown.radar_frequency_mhz,
            laydown.radar_range_km,
            controls,
            type_label=type_label,
        )
        lines += block_lines
        lines.append("")
        platform_types.append(
            PlatformType(
                name=type_label,
                base_type="WSF_PLATFORM",
                lines=tuple(block_lines),
                components=parse_type_components(tuple(block_lines)),
            )
        )
    for platform_type in iads_platform_types(laydown):
        lines += list(platform_type.lines)
        lines.append("")
        platform_types.append(platform_type)

    platforms: list[PlatformInstance] = []
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        route = routes[platform.name]
        for index, name in enumerate(instance_names(platform)):
            placed = offset_route(
                route,
                platform.spacing_bearing_deg,
                (index % instances_per_wave(platform)) * platform.spacing_km,
            )
            instance_lines = _platform_instance(
                platform,
                name,
                placed,
                instance_creation_sec(platform, index),
                index=index,
                type_label=render_type_name(platform, controls),
            )
            lines += instance_lines
            lines.append("")
            platforms.append(
                PlatformInstance(
                    name=name,
                    type_name=render_type_name(platform, controls),
                    lines=tuple(instance_lines),
                )
            )
    for platform in iads_instances(laydown):
        lines += list(platform.lines)
        lines.append("")
        platforms.append(platform)

    event_names = list(EVENT_ENABLES)
    if iads_chains(laydown):
        event_names += IADS_EVENT_NAMES
    if getattr(laydown, "behaviors", None):
        event_names += ["SENSOR_TURNED_OFF", "SENSOR_TURNED_ON"]
    if any(
        rule.macro_key == "cooperative_engagement"
        for rule in getattr(laydown, "behaviors", [])
    ):
        event_names += [
            "SENSOR_TRACK_UPDATED",
            "LOCAL_TRACK_INITIATED",
            "LOCAL_TRACK_UPDATED",
            "LOCAL_TRACK_DROPPED",
        ]
    event_lines = ["event_output", "   file output/events.evt"]
    event_lines += [f"   enable {name}" for name in event_names]
    event_lines += ["end_event_output", ""]
    lines += event_lines
    lines.append(f"end_time {laydown.duration_sec:g} sec")
    lines.append("")

    return Scenario(
        duration_sec=laydown.duration_sec,
        globals=(
            TextBlock("header", "\n".join(header_lines)),
            TextBlock("globals", "\n".join(global_lines)),
        ),
        platform_types=tuple(platform_types),
        platforms=tuple(platforms),
        event_output=TextBlock("event_output", "\n".join(event_lines)),
        main_lines=tuple(lines),
        metadata=(("chain", "laydown"),),
    )


def _render_legacy(laydown: Laydown) -> dict[str, str]:
    return {"main.txt": "\n".join(build_ir(laydown).main_lines)}


def render(laydown: Laydown) -> dict[str, str]:
    """渲染单文件工程；默认走 IR，AFSIM_RENDER=legacy 可回退。"""
    if render_mode() == "legacy":
        return _render_legacy(laydown)
    return serialize_single(build_ir(laydown))
