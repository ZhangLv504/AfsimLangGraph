"""同型多实例偏移统一 helper (`afsim_lg.laydown.layout`) 单元测试。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from afsim_lg.acceptance.spec_utils import _instance_points as acceptance_instance_points
from afsim_lg.domain.rules.geometry import _instance_points as rules_instance_points
from afsim_lg.laydown.build_ir.common import resolve_routes
from afsim_lg.laydown.layout import (
    destination,
    instance_polar_offsets,
    iter_instance_points,
    offset_point_local,
    offset_route,
    place_instance_point,
    place_instance_route,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.viz.czml import instance_layout

ROOT = Path(__file__).resolve().parents[1]


def test_destination_and_offset_route_basics():
    """距离 0 原样返回，正东/正北与跨 ±180° 经度回绕正确。"""
    route = [
        Waypoint(lat=30.0, lon=120.0, alt_m=5000.0, speed_kts=400.0),
        Waypoint(lat=30.5, lon=120.0, alt_m=5000.0, speed_kts=400.0),
    ]
    unchanged = offset_route(route, 90.0, 0.0)
    assert unchanged == route

    shifted = offset_route(route, 90.0, 5.0)
    assert len(shifted) == 2
    assert shifted[0].lat == pytest.approx(30.0, abs=1e-3)
    assert shifted[0].lon > 120.0
    assert shifted[0].alt_m == 5000.0

    # 跨国际日期变更线回绕到 [-180, 180]
    _, wrapped_lon = destination(0.0, 179.9, 90.0, 50.0)
    assert -180.0 <= wrapped_lon < 0.0


def test_offset_point_local_matches_destination():
    """局部航向系 (forward_m, right_m) 在 0°/90°/180° 下与 destination 一致。"""
    lat0, lon0 = 32.0, 118.0
    assert offset_point_local(lat0, lon0, 90.0, 0.0, 0.0) == (lat0, lon0)

    # 航向 0°（正北）：向前 2000m 即正北 2km，向右 1000m 即正东 1km
    lat_n, lon_n = offset_point_local(lat0, lon0, 0.0, 2000.0, 0.0)
    exp_n = destination(lat0, lon0, 0.0, 2.0)
    assert lat_n == pytest.approx(exp_n[0], abs=1e-6)
    assert lon_n == pytest.approx(exp_n[1], abs=1e-6)

    # 航向 90°（正东）：向右 1500m 即正南 1.5km
    lat_s, lon_s = offset_point_local(lat0, lon0, 90.0, 0.0, 1500.0)
    exp_s = destination(lat0, lon0, 180.0, 1.5)
    assert lat_s == pytest.approx(exp_s[0], abs=1e-6)
    assert lon_s == pytest.approx(exp_s[1], abs=1e-6)

    # 航向 180°（正南）：向前 1000m 向右 1000m 即西南 225° 方向 sqrt(2) km
    lat_sw, lon_sw = offset_point_local(lat0, lon0, 180.0, 1000.0, 1000.0)
    exp_sw = destination(lat0, lon0, 225.0, 2**0.5)
    assert lat_sw == pytest.approx(exp_sw[0], abs=1e-6)
    assert lon_sw == pytest.approx(exp_sw[1], abs=1e-6)


def test_instance_polar_offsets_single_multi_wave_and_zero_spacing():
    """单实例、多实例、多波次与 0 间距的偏移序列均准确。"""
    single = PlatformSpec(
        name="red_awacs",
        side="red",
        domain="air",
        count=1,
        spacing_km=3.0,
        spacing_bearing_deg=45.0,
        route=[Waypoint(lat=30.0, lon=120.0)],
    )
    assert instance_polar_offsets(single) == [(45.0, 0.0)]

    multi = PlatformSpec(
        name="red_fighter",
        side="red",
        domain="air",
        count=4,
        spacing_km=2.0,
        spacing_bearing_deg=90.0,
        route=[Waypoint(lat=30.0, lon=120.0)],
    )
    assert instance_polar_offsets(multi) == [
        (90.0, 0.0),
        (90.0, 2.0),
        (90.0, 4.0),
        (90.0, 6.0),
    ]

    waved = PlatformSpec(
        name="blue_fighter",
        side="blue",
        domain="air",
        count=6,
        wave_count=3,
        spacing_km=2.0,
        spacing_bearing_deg=180.0,
        route=[Waypoint(lat=31.0, lon=121.0)],
    )
    assert instance_polar_offsets(waved) == [
        (180.0, 0.0),
        (180.0, 2.0),
        (180.0, 0.0),
        (180.0, 2.0),
        (180.0, 0.0),
        (180.0, 2.0),
    ]
    assert place_instance_point(waved, 31.0, 121.0, 2) == (31.0, 121.0)
    assert place_instance_route(waved, waved.route, 2) == waved.route

    zero_gap = PlatformSpec(
        name="red_tank",
        side="red",
        domain="ground",
        count=3,
        spacing_km=0.0,
        spacing_bearing_deg=90.0,
        route=[Waypoint(lat=32.0, lon=118.0)],
    )
    assert instance_polar_offsets(zero_gap) == [(90.0, 0.0), (90.0, 0.0), (90.0, 0.0)]


def test_all_callers_share_identical_instance_coordinates():
    """rules、acceptance 与 czml 对多实例+多波次算出完全一致的首点坐标（含跳过 space）。"""
    laydown = Laydown(
        scenario="layout-consistency",
        duration_sec=300,
        platforms=[
            PlatformSpec(
                name="red_strike",
                side="red",
                domain="air",
                role="fighter",
                count=6,
                wave_count=3,
                wave_interval_sec=60.0,
                spacing_km=2.5,
                spacing_bearing_deg=135.0,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=6000.0, speed_kts=450.0)],
            ),
            PlatformSpec(
                name="blue_sat",
                side="blue",
                domain="space",
                role="satellite",
                count=2,
                orbit_alt_km=500.0,
                spacing_km=50.0,
                spacing_bearing_deg=90.0,
                route=[Waypoint(lat=0.0, lon=110.0, alt_m=0.0)],
            ),
        ],
    )
    routes = resolve_routes(laydown)
    pts_layout = iter_instance_points(laydown, routes)
    pts_rules = rules_instance_points(laydown, routes)
    pts_accept = acceptance_instance_points(laydown, routes)
    czml_map = instance_layout(laydown)

    assert pts_layout == pts_rules == pts_accept
    assert len(pts_layout) == 6
    assert all(name.startswith("red_strike_") for _, name, _, _ in pts_layout)

    for _, name, lat, lon in pts_layout:
        assert czml_map[name].lat == pytest.approx(lat, abs=1e-12)
        assert czml_map[name].lon == pytest.approx(lon, abs=1e-12)

    # 第 1、3、5 架（每波首架）与第 2、4、6 架（每波次架）分别重合
    assert (pts_layout[0][2], pts_layout[0][3]) == (pts_layout[2][2], pts_layout[2][3])
    assert (pts_layout[1][2], pts_layout[1][3]) == (pts_layout[3][2], pts_layout[3][3])


def test_layout_module_has_no_circular_import():
    """干净子进程直接导入 afsim_lg.laydown.layout 与相关模块不报循环导入。"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import afsim_lg.laydown.layout; "
                "import afsim_lg.laydown.build_ir.common; "
                "import afsim_lg.laydown.render; "
                "import afsim_lg.viz.czml"
            ),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
