"""Slice 1 静态队形与大规模布势测试（抽取 + 归一化 Pass + 几何一致性）。"""

from __future__ import annotations

import pytest

from afsim_lg.acceptance.geometry_checks import _geometry_checks, _physical_checks
from afsim_lg.acceptance.spec_utils import _point_distance
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.requirement.extract_formation import extract_formation
from afsim_lg.laydown.build_ir.common import resolve_routes
from afsim_lg.laydown.layout import (
    compute_layout_offsets,
    iter_instance_points,
    place_instance_route,
)
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def _run(text: str, platform: PlatformSpec) -> tuple[Laydown, object]:
    spec, _ = extract_requirement_spec(text)
    laydown = Laydown(scenario="formation-test", duration_sec=300, platforms=[platform])
    run_pipeline(laydown, spec)
    return laydown, spec


def _fighter(count: int = 4, **kwargs) -> PlatformSpec:
    route = kwargs.pop(
        "route", [Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0)]
    )
    return PlatformSpec(
        name="red_fighter",
        side="red",
        domain="air",
        role="fighter",
        count=count,
        route=route,
        **kwargs,
    )


def _tank(count: int, **kwargs) -> PlatformSpec:
    return PlatformSpec(
        name="red_tank",
        side="red",
        domain="ground",
        role="tank",
        count=count,
        route=[Waypoint(lat=34.0, lon=119.0)],
        **kwargs,
    )


def test_compute_layout_offsets_shapes():
    """横队居中、纵队向后、楔形左右交替、梯队斜向的站槽与长机下标。"""
    line, leader = compute_layout_offsets("line", 4, 3000.0)
    assert leader == 1
    assert line == [(0.0, -3000.0), (0.0, 0.0), (0.0, 3000.0), (0.0, 6000.0)]

    column, leader = compute_layout_offsets("column", 3, 2000.0)
    assert leader == 0
    assert column == [(0.0, 0.0), (-2000.0, 0.0), (-4000.0, 0.0)]

    wedge, leader = compute_layout_offsets("wedge", 4, 5000.0)
    assert leader == 0
    step = 5000.0 / 2**0.5
    assert wedge[0] == (0.0, 0.0)
    assert wedge[1] == pytest.approx((-step, step), abs=1e-6)
    assert wedge[2] == pytest.approx((-step, -step), abs=1e-6)
    assert wedge[3] == pytest.approx((-2 * step, 2 * step), abs=1e-6)
    # 楔形相邻站位最小距离等于间距（长机—首僚、优先长僚内侧）
    gaps = [
        ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
        for index, a in enumerate(wedge)
        for b in wedge[index + 1 :]
    ]
    assert min(gaps) == pytest.approx(5000.0, rel=1e-9)

    echelon, _ = compute_layout_offsets("echelon", 3, 3000.0)
    assert echelon[1] == pytest.approx((-3000.0 / 2**0.5, 3000.0 / 2**0.5), abs=1e-6)


def test_compute_layout_offsets_diamond_and_grid():
    """菱形仅 N=4 标准站位（其余退化楔形）；网格居中/首车两种锚点。"""
    diamond, leader = compute_layout_offsets("diamond", 4, 1000.0)
    assert leader == 0
    step = 1000.0 / 2**0.5
    assert diamond[0] == (0.0, 0.0)
    assert diamond[1] == pytest.approx((-step, step), abs=1e-6)
    assert diamond[2] == pytest.approx((-2.0 * step, 0.0), abs=1e-6)
    assert diamond[3] == pytest.approx((-step, -step), abs=1e-6)
    gaps = [
        ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
        for index, a in enumerate(diamond)
        for b in diamond[index + 1 :]
    ]
    assert min(gaps) == pytest.approx(1000.0, rel=1e-9)

    degraded, _ = compute_layout_offsets("diamond", 6, 1000.0)
    wedge, _ = compute_layout_offsets("wedge", 6, 1000.0)
    assert degraded == wedge

    centered, _ = compute_layout_offsets("grid", 30, 100.0, center_on_anchor=True)
    assert len(centered) == 30
    assert centered[0] == (200.0, -250.0)
    assert centered[-1] == (-200.0, 250.0)
    assert len(set(centered)) == 30

    anchored, _ = compute_layout_offsets("grid", 30, 100.0, files=6)
    assert anchored[0] == (0.0, 0.0)
    assert anchored[1] == (0.0, 100.0)
    assert anchored[6] == (-100.0, 0.0)

    single, _ = compute_layout_offsets("wedge", 1, 1000.0)
    assert single == [(0.0, 0.0)]


def test_extract_formation_facts():
    """形状词抽取带阵营/角色/间距（公里与米）；空中裸集结不套网格。"""
    facts = extract_formation("红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒")
    assert [(f.shape, f.side, f.role_key, f.spacing_m) for f in facts] == [
        ("wedge", "red", "fighter", 5000.0)
    ]

    facts = extract_formation("红方 4 架战斗机以楔形编队飞行，间距 500 米，仿真 180 秒")
    assert facts[0].spacing_m == 500.0

    facts = extract_formation("红方 30 辆坦克在 34 度北 119 度东集结地域待命，仿真 300 秒")
    assert [(f.shape, f.role_key) for f in facts] == [("grid", "tank")]

    # 空中“集结飞行”是会合语义，不能误判为地面网格布势
    assert extract_formation("红方 4 架战斗机集结飞行，仿真 180 秒") == []


def test_wedge_pipeline_slots_and_points():
    """楔形经管线展开后：长机在锚点、最小相邻间距约等于需求间距。"""
    laydown, _ = _run(
        "红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒", _fighter()
    )
    platform = laydown.platforms[0]
    assert platform.layout is not None and platform.layout.shape == "wedge"
    assert platform.layout.spacing_m == 5000.0
    assert len(platform.formation_slots) == 4
    assert (platform.formation_slots[0].forward_m, platform.formation_slots[0].right_m) == (0.0, 0.0)

    points = iter_instance_points(laydown, resolve_routes(laydown))
    assert (points[0][2], points[0][3]) == (30.0, 120.0)
    gaps = [
        _point_distance(a[2], a[3], b[2], b[3])
        for index, a in enumerate(points)
        for b in points[index + 1 :]
    ]
    assert min(gaps) == pytest.approx(5.0, rel=0.02)


def test_tank_assembly_grid_explicit_and_default():
    """显式集结地域与无关键词大规模地面默认都按 100 m 网格；小规模/空中不变。"""
    laydown, _ = _run(
        "红方 30 辆坦克在 34 度北 119 度东集结地域待命，仿真 300 秒", _tank(30)
    )
    platform = laydown.platforms[0]
    assert platform.layout is not None
    assert platform.layout.shape == "grid"
    assert platform.layout.spacing_m == 100.0
    assert platform.layout.center_on_anchor is True
    assert len(platform.formation_slots) == 30

    points = iter_instance_points(laydown, resolve_routes(laydown))
    assert len({(lat, lon) for _, _, lat, lon in points}) == 30
    # 6×5 网格以锚点为中心：实例均在锚点 1 km 内
    assert all(_point_distance(lat, lon, 34.0, 119.0) < 1.0 for _, _, lat, lon in points)

    laydown, _ = _run("红方 30 辆坦克在 34 度北 119 度东，仿真 300 秒", _tank(30))
    platform = laydown.platforms[0]
    assert platform.layout is not None and platform.layout.shape == "grid"
    assert any("集结地域网格" in note for note in laydown.auto_notes)

    laydown, _ = _run("红方 4 辆坦克在 34 度北 119 度东，仿真 300 秒", _tank(4))
    assert laydown.platforms[0].formation_slots == []

    laydown, _ = _run("红方 12 架战斗机编队飞行，间距 3 公里，仿真 180 秒", _fighter(12))
    assert laydown.platforms[0].formation_slots == []


def test_place_instance_route_matches_iter_points():
    """两点航路楔形：渲染整条航路平移的首点与单点取证逐坐标一致。"""
    laydown, _ = _run(
        "红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒",
        _fighter(
            route=[
                Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0),
                Waypoint(lat=30.0, lon=121.0, alt_m=8000.0, speed_kts=450.0),
            ]
        ),
    )
    platform = laydown.platforms[0]
    routes = resolve_routes(laydown)
    points = {
        name: (lat, lon) for _, name, lat, lon in iter_instance_points(laydown, routes)
    }
    for index in range(4):
        placed = place_instance_route(platform, routes[platform.name], index)
        expected = points[f"red_fighter_{index + 1}"]
        assert (placed[0].lat, placed[0].lon) == pytest.approx(expected, abs=1e-12)


def test_pipeline_idempotent_for_formation():
    """管线重跑不重复槽位、不重复追加布势说明。"""
    text = "红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒"
    spec, _ = extract_requirement_spec(text)
    laydown = Laydown(
        scenario="formation-test", duration_sec=180, platforms=[_fighter()]
    )
    run_pipeline(laydown, spec)
    first_slots = laydown.platforms[0].formation_slots
    first_notes = list(laydown.auto_notes)
    run_pipeline(laydown, spec)
    assert laydown.platforms[0].formation_slots == first_slots
    assert laydown.auto_notes == first_notes


def test_acceptance_checks_shape_aware_and_terrain_warning():
    """验收识别静态队形；地面网格额外给出地形未校验 warning（不硬拦）。"""
    laydown, spec = _run(
        "红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒", _fighter()
    )
    routes = resolve_routes(laydown)
    checks = {item["name"]: item for item in _geometry_checks(spec, laydown, routes)}
    assert checks["初始队形"]["ok"] is True
    assert "静态队形" in checks["编队间距"]["detail"]

    laydown, spec = _run(
        "红方 30 辆坦克在 34 度北 119 度东集结地域待命，仿真 300 秒", _tank(30)
    )
    routes = resolve_routes(laydown)
    checks = {item["name"]: item for item in _geometry_checks(spec, laydown, routes)}
    assert checks["初始队形"]["ok"] is True

    physical = {item["name"]: item for item in _physical_checks(laydown, routes)}
    assert physical["地面地形"]["ok"] is True
    assert physical["地面地形"].get("severity") == "warning"
    assert "未校验" in physical["地面地形"]["detail"]


def test_slice1_1_diamond_checks_and_group_sync():
    """4 机菱形最小间距等于 3 km 验收通过，且 GroupSpec 同步形状与居中长机。"""
    laydown, spec = _run(
        "红方 4 架战斗机以菱形编队飞行，间距 3 公里，仿真 180 秒", _fighter()
    )
    routes = resolve_routes(laydown)
    checks = {item["name"]: item for item in _geometry_checks(spec, laydown, routes)}
    assert checks["编队间距"]["ok"] is True
    assert checks["初始队形"]["ok"] is True
    assert laydown.groups[0].formation == "diamond"
    assert laydown.groups[0].leader == "red_fighter_1"

    line_ld, _ = _run(
        "红方 4 架战斗机以横队队形飞行，间距 3 公里，仿真 180 秒", _fighter()
    )
    assert line_ld.platforms[0].formation_leader_index == 1
    assert line_ld.groups[0].formation == "line"
    assert line_ld.groups[0].leader == "red_fighter_2"


def test_slice1_1_zero_spacing_no_crash_and_meter_sync():
    """间距 0 / 每排 0 辆不抛异常；米单位间距同步写入 spacing_km。"""
    laydown, _ = _run(
        "红方 4 架战斗机以楔形编队飞行，间距 0 米，仿真 180 秒", _fighter()
    )
    assert laydown.platforms[0].formation_slots == []
    assert any("编队间距为 0" in note for note in laydown.auto_notes)

    tank_ld, _ = _run(
        "红方 30 辆坦克集结地域每排 0 辆，仿真 300 秒", _tank(30)
    )
    assert tank_ld.platforms[0].layout is not None
    assert tank_ld.platforms[0].layout.files is None
    assert tank_ld.platforms[0].spacing_km == pytest.approx(0.1)

    meter_ld, _ = _run(
        "红方 4 架战斗机以楔形编队飞行，间距 500 米，仿真 180 秒", _fighter()
    )
    assert meter_ld.platforms[0].spacing_km == pytest.approx(0.5)


def test_slice1_1_acceptance_against_requirement_and_holding_regex():
    """篡改布势间距时验收必须对照需求判失败；“保持<形状>队形”命中近似拦截。"""
    laydown, spec = _run(
        "红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒", _fighter()
    )
    platform = laydown.platforms[0]
    assert platform.layout is not None
    platform.layout.spacing_m = 1000.0
    offsets, _ = compute_layout_offsets("wedge", 4, 1000.0)
    for slot, (forward, right) in zip(platform.formation_slots, offsets):
        slot.forward_m = forward
        slot.right_m = right
    checks = {
        item["name"]: item
        for item in _geometry_checks(spec, laydown, resolve_routes(laydown))
    }
    assert checks["编队间距"]["ok"] is False
    assert "≠ 需求 5000 m" in checks["编队间距"]["detail"]

    flags = extract_capability_flags("红方 4 架战斗机保持楔形队形飞行，间距 3 公里，仿真 180 秒")
    assert any(flag.category == "formation_holding" for flag in flags)
