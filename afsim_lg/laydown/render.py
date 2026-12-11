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
from afsim_lg.laydown.layout import place_instance_route, reference_heading_deg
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
    # 同型一静一动共用同一 type_label 时，seen 只保留首声明——遥测须按标签聚合：
    # 任一映射到该标签的平台启用动态保持，该类型即挂 holding_telem（Slice 3.1）
    telemetry_labels: set[str] = set()
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        label = render_type_name(platform, controls)
        seen.setdefault(label, platform)
        if getattr(platform, "formation_holding", False) and getattr(
            platform, "formation_slots", None
        ):
            telemetry_labels.add(label)

    platform_types: list[PlatformType] = []
    for platform in seen.values():
        type_label = render_type_name(platform, controls)
        block_lines = _platform_type_block(
            platform,
            laydown.radar_frequency_mhz,
            laydown.radar_range_km,
            controls,
            type_label=type_label,
            telemetry=type_label in telemetry_labels,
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

    # 动态保持僚机类型：站位/长机不同即不同 platform_type（指纹含偏移摘要），
    # 须在实例之前生成。长机仍用上面的原类型（含遥测处理器）。
    follower_labels: set[str] = set()
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        if not (
            getattr(platform, "formation_holding", False)
            and getattr(platform, "formation_slots", None)
        ):
            continue
        names = instance_names(platform)
        leader_route = routes[platform.name]
        cruise_kts = holding_cruise_kts(platform, leader_route)
        first = leader_route[0] if leader_route else None
        for index in range(len(names)):
            lead_index = holding_leader_global_index(platform, index)
            if index == lead_index:
                continue
            slot = platform.formation_slots[index]
            label = follower_type_label(
                platform, controls, names[lead_index], slot.forward_m, slot.right_m
            )
            if label in follower_labels:
                continue
            follower_labels.add(label)
            spec = {
                "lead_name": names[lead_index],
                "forward_m": slot.forward_m,
                "right_m": slot.right_m,
                "cruise_kts": cruise_kts,
                "max_speed_kts": holding_max_speed_kts(cruise_kts),
                "lat": first.lat if first else 0.0,
                "lon": first.lon if first else 0.0,
                "alt_m": first.alt_m if first else 0.0,
                "heading_deg": reference_heading_deg(platform, leader_route),
            }
            block_lines = _platform_type_block(
                platform,
                laydown.radar_frequency_mhz,
                laydown.radar_range_km,
                controls,
                type_label=label,
                follower_spec=spec,
                telemetry=True,
            )
            lines += block_lines
            lines.append("")
            platform_types.append(
                PlatformType(
                    name=label,
                    base_type="WSF_PLATFORM",
                    lines=tuple(block_lines),
                    components=parse_type_components(tuple(block_lines)),
                )
            )

    platforms: list[PlatformInstance] = []
    for platform in laydown.platforms:
        if platform.name in iads_names:
            continue
        route = routes[platform.name]
        names = instance_names(platform)
        holding = bool(
            getattr(platform, "formation_holding", False)
            and getattr(platform, "formation_slots", None)
        )
        order = holding_instance_order(platform, len(names)) if holding else range(len(names))
        for index in order:
            name = names[index]
            if holding and index != holding_leader_global_index(platform, index):
                lead_index = holding_leader_global_index(platform, index)
                slot = platform.formation_slots[index]
                type_label = follower_type_label(
                    platform, controls, names[lead_index], slot.forward_m, slot.right_m
                )
                # 僚机不输出航路：初始位置由 mover initialize_at_offset 给出
                placed = []
            else:
                placed = place_instance_route(platform, route, index)
                type_label = render_type_name(platform, controls)
            instance_lines = _platform_instance(
                platform,
                name,
                placed,
                instance_creation_sec(platform, index),
                index=index,
                type_label=type_label,
                laydown=laydown,
            )
            lines += instance_lines
            lines.append("")
            platforms.append(
                PlatformInstance(
                    name=name,
                    type_name=type_label,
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
        or getattr(getattr(rule, "trigger", None), "type", None) == "on_track_lost"
        for rule in getattr(laydown, "behaviors", [])
    ):
        event_names += [
            "SENSOR_TRACK_UPDATED",
            "SENSOR_TRACK_DROPPED",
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
