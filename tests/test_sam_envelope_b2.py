"""切片 B-2 提交1：防串台守卫 + SAM 显式射程包线口径。"""

from __future__ import annotations

import re

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

HAIYANG_REQ = (
    "红方 1 颗 Haiyang 海洋卫星携带通信终端在 26.5 度北 123.5 度东上空过顶侦察，"
    "发现目标后向红方 1 个指挥所发送目标消息，仿真 600 秒"
)


def test_side_unique_fallback_does_not_mislink_valid_role():
    """有效角色平台（command_post）不因同侧唯一资产被按侧兜底误链。"""
    spec, _ = extract_requirement_spec(HAIYANG_REQ)
    laydown = Laydown(
        scenario="b2-guard",
        duration_sec=600,
        platforms=[
            PlatformSpec(
                name="red_command_post",
                side="red",
                domain="ground",
                role="command_post",
                count=1,
                route=[Waypoint(lat=26.5, lon=123.5)],
            ),
            PlatformSpec(
                name="red_satellite",
                side="red",
                domain="space",
                role="satellite",
                count=1,
                route=[Waypoint(lat=26.5, lon=123.5)],
            ),
        ],
    )
    run_pipeline(laydown, spec)
    by_name = {platform.name: platform for platform in laydown.platforms}
    assert by_name["red_satellite"].asset_key == "sat_haiyang"
    assert by_name["red_command_post"].asset_key is None


def _sam_laydown(range_km: float | None, equipment=("radar", "sam")) -> Laydown:
    return Laydown(
        scenario="b2-envelope",
        duration_sec=360,
        platforms=[
            PlatformSpec(
                name="blue_sam",
                side="blue",
                domain="ground",
                role="sam_site",
                count=1,
                equipment=list(equipment),
                weapon_range_km=range_km,
                route=[Waypoint(lat=32.9, lon=121.6)],
            )
        ],
    )


def _fire_range(text: str) -> float:
    match = re.search(r"double FIRE_RANGE = ([\d.]+);", text)
    assert match, "未找到 FIRE_RANGE"
    return float(match.group(1))


def test_sam_explicit_range_raises_envelope_gate():
    """#142：SAM 需求射程 90 km 时发射门限跟随射程，不再被 40 km 模板包线钳死。"""
    text = render(_sam_laydown(90.0))["main.txt"]
    assert "double MAX_RANGE = 90000;" in text
    assert _fire_range(text) == 90000.0


def test_sam_without_explicit_range_keeps_template_envelope():
    """未显式设射程的 SAM 仍用模板包线 40 km（快照口径不变）。"""
    text = render(_sam_laydown(None))["main.txt"]
    assert _fire_range(text) == 40000.0


def test_aam_explicit_range_keeps_template_envelope():
    """口径 A 只放宽 sam：AAM 显式射程仍按模板包线门限（既有快照不变）。"""
    laydown = Laydown(
        scenario="b2-aam",
        duration_sec=300,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=1,
                equipment=["radar", "aam"],
                weapon_range_km=80.0,
                route=[
                    Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0),
                    Waypoint(lat=30.0, lon=120.5, alt_m=8000.0, speed_kts=450.0),
                ],
            )
        ],
    )
    assert _fire_range(render(laydown)["main.txt"]) == 40000.0


def test_blueprint_sam_envelope_mirrors_explicit_range():
    """蓝图路线与单文件链路同口径：SAM 显式射程抬升发射门限。"""
    from afsim_lg.blueprint.compose import render_blueprint

    files = render_blueprint(_sam_laydown(90.0))
    text = "\n".join(files.values())
    assert _fire_range(text) == 90000.0
