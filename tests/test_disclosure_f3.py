"""S1 F3：默认取值与数量矛盾的报告披露。

覆盖两件事：
1. 原文没给坐标、或代码按默认值补了航路/间距/巡逻区尺寸时，最终报告必须有
   带稳定 code 的 warning（S1-VAG-01/VAG-04）；
2. “共 N 架……其中 M 架”里子集大于总数时点名矛盾并保持数量不变（S1-CON-03）。
"""

from __future__ import annotations

import pytest

from afsim_lg.application.generation import _disclosure_checks
from afsim_lg.application.results import _warnings_of
from afsim_lg.domain.requirement.extract_units import subset_count_conflicts
from afsim_lg.domain.requirement.extractor import extract_requirement_spec
from afsim_lg.laydown.disclosure import (
    DEFAULT_PATROL_AREA,
    DEFAULT_POSITION,
    DEFAULT_ROUTE,
    DEFAULT_SEPARATION,
    default_disclosures,
)
from afsim_lg.laydown.schema import Laydown

TWO_SIDES = "红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在附近空域接近，仿真 120 秒"
NO_COORDS = "红方一部地面雷达探测蓝方一架飞机，仿真 90 秒"
COUNT_CONFLICT = "红方共 2 架战斗机巡逻，其中 3 架携带空空导弹，仿真 300 秒"


def _laydown(notes: tuple[str, ...] = (), blue_lon: float = 120.4154) -> Laydown:
    return Laydown.model_validate(
        {
            "scenario": "披露测试",
            "duration_sec": 120,
            "auto_notes": list(notes),
            "platforms": [
                {
                    "name": "red_fighter",
                    "side": "red",
                    "role": "fighter",
                    "domain": "air",
                    "count": 2,
                    "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}],
                },
                {
                    "name": "blue_fighter",
                    "side": "blue",
                    "role": "fighter",
                    "domain": "air",
                    "route": [{"lat": 30.0, "lon": blue_lon, "alt_m": 8000.0, "speed_kts": 420.0}],
                },
            ],
        }
    )


def _codes(items: list[dict]) -> list[str]:
    return [item["code"] for item in items]


def test_position_default_names_only_undeclared_sides():
    """只有原文没给坐标的阵营才进“默认位置”，并带上实际落位坐标。"""
    laydown = _laydown()
    spec, _ = extract_requirement_spec(TWO_SIDES)

    items = [item for item in default_disclosures(laydown, spec) if item["code"] == DEFAULT_POSITION]
    assert len(items) == 1
    assert "blue_fighter" in items[0]["detail"]
    assert "red_fighter" not in items[0]["detail"]
    assert "120.42°E" in items[0]["detail"]

    none_declared, _ = extract_requirement_spec(NO_COORDS)
    both = [item for item in default_disclosures(laydown, none_declared) if item["code"] == DEFAULT_POSITION]
    assert len(both) == 1
    assert "red_fighter" in both[0]["detail"] and "blue_fighter" in both[0]["detail"]


def test_no_position_disclosure_when_every_side_declares_coordinates():
    """双方都写了坐标时不得凭空报“默认位置”。"""
    laydown = _laydown()
    spec, _ = extract_requirement_spec("红方 2 架战斗机在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 29 度北 121 度东巡逻，仿真 60 秒")

    assert DEFAULT_POSITION not in _codes(default_disclosures(laydown, spec))


def test_note_based_defaults_are_mapped_and_merged():
    """间距/航路/巡逻区三类默认按固定 code 归并，同一 code 合成一条。"""
    laydown = _laydown(
        notes=(
            "blue_fighter 与 red_fighter 初始重合，已按 40 km 默认间隔分开",
            "red_fighter 单点航路，沿 0° 补 50 km",
            "blue_fighter 单点航路，沿 0° 补 50 km",
            "red_fighter 按巡逻生成 8.64266×3 km 闭环航路",
            "red_fighter 指向歼-20，但需求未点名型号，按类别处理",
        )
    )
    spec, _ = extract_requirement_spec(TWO_SIDES)

    items = default_disclosures(laydown, spec)
    assert _codes(items) == [DEFAULT_POSITION, DEFAULT_SEPARATION, DEFAULT_ROUTE, DEFAULT_PATROL_AREA]
    route = next(item for item in items if item["code"] == DEFAULT_ROUTE)
    assert route["detail"].count("单点航路") == 2
    assert all("按类别处理" not in item["detail"] for item in items)


def test_space_and_relative_platforms_are_not_position_defaults():
    """轨道平台与本队成员不属于“默认落位”，不进位置披露。"""
    laydown = Laydown.model_validate(
        {
            "scenario": "轨道与编队",
            "duration_sec": 60,
            "platforms": [
                {
                    "name": "red_sat",
                    "side": "red",
                    "role": "recon_satellite",
                    "domain": "space",
                    "orbit_alt_km": 800.0,
                    "orbit_incl_deg": 28.47,
                },
                {
                    "name": "red_wing",
                    "side": "red",
                    "role": "fighter",
                    "domain": "air",
                    "relative": {"anchor": "red_sat", "distance_km": 5.0, "bearing_deg": 90.0},
                },
            ],
        }
    )
    spec, _ = extract_requirement_spec("红方 1 颗卫星在 30 度北 120 度东运行，仿真 60 秒")

    assert DEFAULT_POSITION not in _codes(default_disclosures(laydown, spec))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (COUNT_CONFLICT, [(2, 3)]),
        ("红方共 2 架战斗机巡逻，其中 三 架携带空空导弹，仿真 300 秒", [(2, 3)]),
        # 子集不大于总数：不是矛盾
        ("红方共 4 架战斗机巡逻，其中 3 架携带空空导弹，仿真 300 秒", []),
        ("红方共 3 架战斗机巡逻，其中 3 架携带空空导弹，仿真 300 秒", []),
        # 没有总数事实：缺事实不等于矛盾
        ("红方战斗机巡逻，其中 3 架携带空空导弹，仿真 300 秒", []),
        # 子集句不属于任何阵营且各方总数都够：不报
        ("红方 4 架战斗机巡逻，蓝方 5 架战斗机巡逻，其中 2 架携带导弹，仿真 300 秒", []),
    ],
)
def test_subset_count_conflicts(text: str, expected: list[tuple[int, int]]):
    """只判“子集大于总数”这一确定矛盾，其余写法一律放过。"""
    spec, _ = extract_requirement_spec(text)

    conflicts = subset_count_conflicts(spec, text)

    assert [(item["total"], item["subset"]) for item in conflicts] == expected


def test_count_conflict_warning_keeps_count_untouched():
    """矛盾只披露：检查项是 warning，平台数量仍是原文总数 2。"""
    laydown = _laydown()
    spec, _ = extract_requirement_spec(COUNT_CONFLICT)

    checks = [item for item in _disclosure_checks(laydown, spec, COUNT_CONFLICT) if item["name"] == "数量矛盾"]

    assert len(checks) == 1
    check = checks[0]
    assert check["ok"] is True
    assert check["severity"] == "warning"
    assert check["code"] == "REQUIREMENT_COUNT_CONFLICT"
    assert "总数 2" in check["detail"] and "其中 3 架" in check["detail"]
    assert "未自行修正数量" in check["detail"]
    assert [platform.count for platform in laydown.platforms] == [2, 1]


def test_disclosure_checks_become_manifest_warnings():
    """披露项必须是 manifest 级 warning，而不是埋在某个通过检查的 detail 里。"""
    laydown = _laydown(notes=("blue_fighter 与 red_fighter 初始重合，已按 40 km 默认间隔分开",))
    spec, _ = extract_requirement_spec(TWO_SIDES)

    checks = _disclosure_checks(laydown, spec, TWO_SIDES)
    warnings = _warnings_of(checks)

    assert {item["code"] for item in warnings} == {DEFAULT_POSITION, DEFAULT_SEPARATION}
    assert all(item["name"] and item["detail"] for item in warnings)