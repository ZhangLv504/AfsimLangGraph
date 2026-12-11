"""shooter 与 track_proc 共享处理器组件。"""

from afsim_lg.catalog.registry import ComponentBuild, ComponentDef, Parameter, register
from afsim_lg.catalog.components._common import component, rehead

_FIRE_ITEMS = ("aam", "sam", "gun", "spaa", "atgm", "arm", "tbm")


def _shooter(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.common import (
        DEFAULT_ARM_RANGE_KM,
        DEFAULT_ATGM_RANGE_KM,
        DEFAULT_FIRE_GAP_SEC,
        DEFAULT_GUN_RANGE_KM,
        DEFAULT_SPAA_RANGE_KM,
        DEFAULT_TBM_RANGE_KM,
        MISSILE_LAUNCH_ENVELOPE_KM,
    )
    from afsim_lg.laydown.build_ir.weapons import _shooter_block

    item = values["item"]
    direct = item in ("gun", "spaa")
    envelope = values["envelope_km"]
    if envelope is None:
        envelope = (
            DEFAULT_SPAA_RANGE_KM
            if item == "spaa"
            else DEFAULT_ATGM_RANGE_KM
            if item == "atgm"
            else DEFAULT_GUN_RANGE_KM
            if item == "gun"
            else DEFAULT_ARM_RANGE_KM
            if item == "arm"
            else DEFAULT_TBM_RANGE_KM
            if item == "tbm"
            else MISSILE_LAUNCH_ENVELOPE_KM
        )
    omni = values["omni"]
    if omni is None:
        omni = direct or item == "atgm"
    emitter_only = values["emitter_only"]
    if emitter_only is None:
        emitter_only = item == "arm"
    fire_gap = values["fire_gap_sec"]
    if fire_gap is None:
        fire_gap = 1.0 if item == "spaa" else 5.0 if item == "atgm" else DEFAULT_FIRE_GAP_SEC
    key = f"SHOOTER_{item.upper()}_{round(values['range_m'])}M"
    lines = _shooter_block(
        item,
        values["range_m"],
        envelope,
        omni=omni,
        emitter_only=emitter_only,
        fire_gap_sec=fire_gap,
    )
    node = component(
        key,
        rehead(lines, "processor shooter WSF_SCRIPT_PROCESSOR", f"processor {key} WSF_SCRIPT_PROCESSOR"),
        (f"processor shooter {key}",),
        family="processor",
        base_type="WSF_SCRIPT_PROCESSOR",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


def _track_proc(values: dict) -> ComponentBuild:
    from afsim_lg.laydown.build_ir.sensors import _track_processor
    from afsim_lg.laydown.schema import PlatformSpec

    reporting = values["reporting"]
    key = f"TRACK_PROC_{values['side'].upper()}" + ("_RPT" if reporting else "")
    platform = PlatformSpec(
        name="component",
        side=values["side"],
        commander=reporting,
    )
    lines = _track_processor(platform)
    node = component(
        key,
        rehead(lines, "processor track_proc WSF_TRACK_PROCESSOR", f"processor {key} WSF_TRACK_PROCESSOR"),
        (f"processor track_proc {key}",),
        family="processor",
        base_type="WSF_TRACK_PROCESSOR",
    )
    return ComponentBuild(component=node, lines=tuple(lines), mounts=node.mounts)


register(
    ComponentDef(
        key="shooter",
        family="processor",
        domains=("air", "ground", "surface"),
        parameters=(
            Parameter("item", "aam", kind="enum", choices=_FIRE_ITEMS),
            Parameter("range_m", 12000.0, minimum=0),
            Parameter("envelope_km", None, minimum=0, nullable=True),
            Parameter("omni", None, kind="bool", nullable=True),
            Parameter("emitter_only", None, kind="bool", nullable=True),
            Parameter("fire_gap_sec", None, minimum=0, nullable=True),
        ),
        builder=_shooter,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段23-导弹命中与离轴包线.md"),
        support_level="supported",
        acceptance=("WEAPON_FIRED", "WEAPON_HIT"),
    )
)

register(
    ComponentDef(
        key="track_proc",
        family="processor",
        domains=("air", "ground", "surface", "subsurface"),
        parameters=(
            Parameter("side", "red", kind="enum", choices=("red", "blue", "green", "white")),
            Parameter("reporting", False, kind="bool"),
        ),
        builder=_track_proc,
        evidence=("架构及其文档/05-历史与归档/历史/阶段25-蓝图链路.md", "架构及其文档/05-历史与归档/历史/阶段32-固定站点补齐.md"),
        support_level="supported",
        acceptance=("SENSOR_TRACK_INITIATED", "MESSAGE_TRANSMITTED"),
    )
)
