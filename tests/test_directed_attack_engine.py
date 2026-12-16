"""阶段47 定向攻击接近几何：真实 mission.exe 验证（优先打击/显式坐标/移动目标/不可达反例）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from afsim_lg.acceptance.checks import evaluate_behaviors
from afsim_lg.afsim.evt import find_evt, parse_air_states, parse_evt
from afsim_lg.afsim.runner import run_mission
from afsim_lg.afsim.statics import check_builtin_types
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.laydown.behavior import check_fragment, merge as merge_behavior
from afsim_lg.laydown.behavior_compiler import (
    apply_behavior_payload,
    compile_behaviors,
    has_controlled_behavior,
    parse_behaviors,
)
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

pytestmark = pytest.mark.engine

REQ76 = (
    "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东警戒，"
    "另有 2 架 F-35A 在前方 30 公里护航，"
    "红方 2 架歼-20从正西 80 公里外接近并优先打击蓝方预警机，仿真 300 秒。"
)
REQ87 = (
    "蓝方 1 个电子对抗站在 31.0 度北 121.0 度东对海空实施噪声干扰，"
    "红方 2 架歼-16D 携带反辐射导弹从正西 38 公里外接近，"
    "定向打击蓝方电子对抗站，仿真 300 秒。"
)


@pytest.fixture(scope="module", autouse=True)
def require_afsim():
    if not get_settings().mission_exe.is_file():
        pytest.skip("mission.exe 未安装")


class _OfflineGateway:
    """模拟模型不可用，走确定性词表兜底，不依赖本机 Ollama。"""

    def structured(self, *_args, **_kwargs):
        raise RuntimeError("offline deterministic fallback")

    def text(self, *_args, **_kwargs):
        raise RuntimeError("offline deterministic fallback")


def _run_engine(tmp_path: Path, name: str, requirement: str, laydown: Laydown):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    _normalize(laydown, spec)
    if has_controlled_behavior(requirement):
        payload, behavior_error = parse_behaviors(
            requirement, laydown, gateway=_OfflineGateway()
        )
        assert behavior_error == ""
        assert payload is not None and payload.behaviors
        apply_behavior_payload(laydown, payload, requirement)
    compiled = (
        compile_behaviors(laydown)
        if (laydown.behaviors or any(p.altitude_profile for p in laydown.platforms))
        else None
    )
    if compiled is not None:
        assert compiled.errors == []
    fragment = compiled.fragment if compiled is not None and not compiled.errors else ""
    if fragment:
        assert check_fragment(fragment, laydown) == ""
        assert check_builtin_types({"behavior.txt": fragment}) == []
    files = render(laydown)
    if fragment:
        files["behavior.txt"] = fragment
        files["main.txt"] = merge_behavior(files["main.txt"], fragment)
    workdir = tmp_path / name
    (workdir / "output").mkdir(parents=True, exist_ok=True)
    for filename, text in files.items():
        (workdir / filename).write_text(text, encoding="utf-8")
    result = run_mission(workdir, timeout_sec=120)
    assert result.ok is True, result.errors
    assert result.errors == []
    evt_path = find_evt(workdir)
    assert evt_path is not None
    summary = parse_evt(evt_path)
    checks = evaluate_behaviors(
        laydown,
        summary,
        files["main.txt"],
        parse_air_states(result.output),
        result.output,
    )
    return laydown, fragment, summary, checks


def test_engine_priority_attack_escorts_first_fires_on_awacs(tmp_path: Path):
    """#76 多平台护航且护航机先声明时，红方仍对准预警机并在射程内发射。"""
    requirement = REQ76
    laydown = Laydown(
        scenario="76-engine",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_fighter", side="blue", domain="air", role="fighter",
                model="f35a", count=2, equipment=["radar", "aam"],
                relative={"anchor": "blue_awacs", "bearing_deg": 0, "distance_km": 30},
                route=[Waypoint(lat=30.67, lon=122.4, alt_m=9000, speed_kts=420)],
            ),
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
                commander=True,
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm", "esm"],
                route=[Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420)],
                commander=True,
            ),
        ],
    )
    laydown, fragment, summary, checks = _run_engine(
        tmp_path, "engine-76", requirement, laydown
    )
    red_fires = [
        row for row in summary.fires
        if row.get("actor") in {"red_fighter_1", "red_fighter_2"}
        and row.get("target") == "blue_awacs"
    ]
    assert red_fires, summary.fires
    assert "next_approach_1" in fragment
    target = next(item for item in checks if item["name"] == "行为目标")
    assert target["ok"] is True, target
    red = next(p for p in laydown.platforms if p.name == "red_fighter")
    assert abs(
        geometry_rules._point_bearing(
            red.route[0].lat, red.route[0].lon, red.route[1].lat, red.route[1].lon
        ) - 90.0
    ) < 3.0


def test_engine_explicit_coordinates_priority_attack_keeps_position_and_fires(tmp_path: Path):
    """双方显式坐标时坐标不被改写，红方航向指向预警机并进入射程开火。"""
    requirement = (
        "红方 2 架歼-20在 30.4 度北 121.6 度东部署，"
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东部署，"
        "红方优先打击蓝方预警机，仿真 300 秒。"
    )
    laydown = Laydown(
        scenario="explicit-engine",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=121.6, alt_m=9000, speed_kts=420),
                    Waypoint(lat=30.4, lon=121.0, alt_m=9000),
                ],
            ),
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
        ],
    )
    laydown, _fragment, summary, checks = _run_engine(
        tmp_path, "engine-explicit", requirement, laydown
    )
    red = next(p for p in laydown.platforms if p.name == "red_fighter")
    awacs = next(p for p in laydown.platforms if p.name == "blue_awacs")
    assert red.route[0].lon == pytest.approx(121.6, abs=1e-6)
    assert awacs.route[0].lon == pytest.approx(122.4, abs=1e-6)
    assert any(
        row.get("actor") in {"red_fighter_1", "red_fighter_2"}
        and row.get("target") == "blue_awacs"
        for row in summary.fires
    ), summary.fires
    target = next(item for item in checks if item["name"] == "行为目标")
    assert target["ok"] is True, target


def test_engine_priority_attack_moving_target_approach_fires(tmp_path: Path):
    """目标横向移动时仅靠静态航路会错失；周期导引跟踪航迹后进入射程开火。"""
    requirement = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东空域向北飞行，"
        "红方 2 架歼-20在正西 80 公里外，优先打击蓝方预警机，仿真 300 秒。"
    )
    laydown = Laydown(
        scenario="moving-engine",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=280),
                    Waypoint(lat=31.0, lon=122.4, alt_m=9000),
                ],
                commander=True,
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420)],
                commander=True,
            ),
        ],
    )
    laydown, fragment, summary, checks = _run_engine(
        tmp_path, "engine-moving", requirement, laydown
    )
    assert "next_approach_1" in fragment
    assert any(
        row.get("actor") in {"red_fighter_1", "red_fighter_2"}
        and row.get("target") == "blue_awacs"
        for row in summary.fires
    ), summary.fires
    target = next(item for item in checks if item["name"] == "行为目标")
    assert target["ok"] is True, target


def test_engine_ep_station_directed_strike_both_orders_fires(tmp_path: Path):
    """#87 两种声明顺序下蓝方电子对抗站位置不动，红方反辐射弹药进入射程发射。"""
    for name, red_first in (("engine-87-blue-first", False), ("engine-87-red-first", True)):
        platforms = [
            PlatformSpec(
                name="blue_ew", side="blue", domain="ground", role="ew_station",
                equipment=["jammer", "comm"], route=[Waypoint(lat=31.0, lon=121.0)],
                commander=True,
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="ew_aircraft",
                model="j16d", count=2, equipment=["radar", "arm", "comm"],
                route=[Waypoint(lat=31.0, lon=120.54, alt_m=7000, speed_kts=450)],
                commander=True,
            ),
        ]
        if red_first:
            platforms.reverse()
        laydown = Laydown(scenario="87-engine", duration_sec=300.0, platforms=platforms)
        laydown, _fragment, summary, _checks = _run_engine(
            tmp_path, name, REQ87, laydown
        )
        blue = next(p for p in laydown.platforms if p.name == "blue_ew")
        assert len(blue.route) == 1
        assert any(
            row.get("actor") in {"red_fighter_1", "red_fighter_2"}
            and row.get("target") == "blue_ew"
            for row in summary.fires
        ), summary.fires


def test_engine_unreachable_150km_120s_keeps_eng01_warning(tmp_path: Path):
    """150 km / 120 s 物理追不上：仍零发射并由 ENG-01 如实报 warning。"""
    requirement = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东警戒，"
        "红方 2 架歼-20从正西 150 公里外接近并优先打击蓝方预警机，仿真 120 秒。"
    )
    laydown = Laydown(
        scenario="far-engine",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
                commander=True,
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=30.4, lon=120.8, alt_m=9000, speed_kts=420)],
                commander=True,
            ),
        ],
    )
    laydown, fragment, summary, checks = _run_engine(
        tmp_path, "engine-far", requirement, laydown
    )
    assert "PLATFORM.SlantRangeTo(trk) <= 40000" in fragment
    red_fires = [
        row for row in summary.fires
        if row.get("actor") in {"red_fighter_1", "red_fighter_2"}
    ]
    assert red_fires == []
    target = next(item for item in checks if item["name"] == "行为目标")
    assert target["ok"] is True
    assert target.get("severity") == "warning"
    assert target.get("code") == "engagement_out_of_range"
    assert "有效射程 40 km" in target["detail"]
