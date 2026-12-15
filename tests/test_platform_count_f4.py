"""S1 F4：平台数量警告的口径与豁免。

三件事：
1. 验收基准与解析/归一化用同一口径（原文计数 + 抽到的单位数量取大）；
2. 原文没给数量的平台（`count is None`）与 IADS 结构补齐的指挥节点不参与“多生”判断；
3. 真正的重复部署仍要报，平台少于需求仍要判失败。
"""

from __future__ import annotations

from afsim_lg.acceptance.requirement_checks import (
    _platform_count_hint,
    _requirement_checks,
    _unverified_instances,
)
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.schema import Laydown

MULTI_DOMAIN = (
    "红方 1 颗通信卫星在北纬 31 度 00 分 00 秒、东经 121 度 00 分 00 秒上空运行；"
    "空中 2 架战斗机和 1 架预警机在北纬 31 度 15 分 00 秒、东经 121 度 30 分 00 秒空域警戒；"
    "海面 1 艘驱逐舰在北纬 30 度 45 分 00 秒、东经 122 度 15 分 00 秒海域航行，仿真 600 秒。"
)
FIGHTER_ONLY = "红方 2 架战斗机巡逻，仿真 60 秒"
MISSING_COUNT = "红方 2 架战斗机、指挥所各一处，仿真 60 秒"


def _laydown(platforms: list[dict]) -> Laydown:
    return Laydown.model_validate(
        {"scenario": "数量口径", "duration_sec": 60, "platforms": platforms}
    )


def _fighter(name: str = "red_fighter", count: int = 2, side: str = "red") -> dict:
    return {
        "name": name,
        "side": side,
        "role": "fighter",
        "domain": "air",
        "count": count,
        "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}],
    }


def _by_name(checks: list[dict], name: str) -> list[dict]:
    return [check for check in checks if check["name"] == name]


def test_hint_uses_raw_count_when_units_are_under_extracted():
    """长文本只抽到 1 个单位时，基准仍取原文计数的 5，不再把补位判成多生。"""
    spec, _ = extract_requirement_spec(MULTI_DOMAIN)
    trimmed = spec.model_copy(update={"units": spec.units[:1]})

    assert sum(unit.count or 0 for unit in trimmed.units) == 1
    assert trimmed.platform_count_hint == 5
    assert _platform_count_hint(trimmed) == 5


def test_long_text_backfill_is_not_reported_as_duplication():
    """S1-LNG-01/02 形态：原文数到 5 个、部署 5 个，不得报“多生”。"""
    spec, _ = extract_requirement_spec(MULTI_DOMAIN)
    spec = spec.model_copy(update={"units": spec.units[:1]})
    laydown = _laydown(
        [
            {"name": "red_sat", "side": "red", "role": "satellite", "domain": "space",
             "orbit_alt_km": 800.0, "orbit_incl_deg": 30.0},
            _fighter(count=2),
            {"name": "red_awacs", "side": "red", "role": "awacs", "domain": "air", "count": 1,
             "route": [{"lat": 31.0, "lon": 121.0, "alt_m": 9000.0, "speed_kts": 400.0}]},
            {"name": "red_destroyer", "side": "red", "role": "destroyer", "domain": "surface",
             "count": 1, "route": [{"lat": 30.75, "lon": 122.25, "alt_m": 0.0, "speed_kts": 20.0}]},
        ]
    )

    checks = _requirement_checks(spec, laydown)

    assert _by_name(checks, "平台数量") == []
    assert _by_name(checks, "需求数量")[0]["ok"] is True


def test_real_duplication_still_warns_with_explained_count():
    """需求 2 架却部署 4 架：仍要报，并写清未解释实例数。"""
    spec, _ = extract_requirement_spec(FIGHTER_ONLY)
    laydown = _laydown([_fighter(count=2), _fighter("red_fighter_dup", count=2)])

    checks = _requirement_checks(spec, laydown)

    warnings = _by_name(checks, "平台数量")
    assert len(warnings) == 1
    assert warnings[0]["ok"] is True and warnings[0]["severity"] == "warning"
    assert "需求约 2 个实例，实际部署 4 个" in warnings[0]["detail"]
    assert "仍有 2 个未解释实例" in warnings[0]["detail"]


def test_platform_without_declared_count_is_exempt():
    """原文没给数量的角色：多出的那一个不算多生，但仍计入实际部署数。"""
    spec, _ = extract_requirement_spec(MISSING_COUNT)
    laydown = _laydown(
        [
            _fighter(count=2),
            {"name": "red_cp", "side": "red", "role": "command_post", "domain": "ground",
             "count": 1, "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 0.0, "speed_kts": 0.0}]},
        ]
    )

    assert _unverified_instances(spec, laydown) == 1
    checks = _requirement_checks(spec, laydown)

    assert _by_name(checks, "平台数量") == []
    assert _by_name(checks, "需求数量")[0]["ok"] is True


def test_unmentioned_role_platform_still_warns():
    """原文只提预警机却多出一架战斗机：不是“没给数量”，仍算未解释多生。"""
    spec, _ = extract_requirement_spec("红方 1 架预警机在 30 度北 120 度东巡逻，蓝方 1 架预警机警戒，仿真 300 秒")
    laydown = _laydown(
        [
            {"name": "red_awacs", "side": "red", "role": "awacs", "domain": "air", "count": 1,
             "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 9000.0, "speed_kts": 400.0}]},
            _fighter("red_extra", count=1),
            {"name": "blue_awacs", "side": "blue", "role": "awacs", "domain": "air", "count": 1,
             "route": [{"lat": 30.0, "lon": 121.0, "alt_m": 9000.0, "speed_kts": 400.0}]},
        ]
    )

    assert _unverified_instances(spec, laydown) == 0
    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "实际部署 3 个" in warnings[0]["detail"]


def test_unbacked_fallback_role_warns():
    """原文连设施都没提就多出一座回退平台：不能按角色类别无条件豁免。"""
    spec, _ = extract_requirement_spec("红方 1 架预警机在 30 度北 120 度东巡逻，仿真 300 秒")
    laydown = _laydown(
        [
            {"name": "red_awacs", "side": "red", "role": "awacs", "domain": "air", "count": 1,
             "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 9000.0, "speed_kts": 400.0}]},
            {"name": "red_airport", "side": "red", "role": "default_surface", "domain": "surface",
             "count": 1, "route": [{"lat": 31.0, "lon": 121.0, "alt_m": 0.0, "speed_kts": 0.0}]},
        ]
    )

    assert _unverified_instances(spec, laydown) == 0
    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "仍有 1 个未解释实例" in warnings[0]["detail"]


def test_facility_declaration_raises_hint_without_exemption():
    """“1 座机场”在单位事实侧带出 count=1（F5 复核修复），上限为 3，不靠角色豁免。"""
    spec, _ = extract_requirement_spec("红方 1 座机场、2 架战斗机巡逻，仿真 120 秒")
    laydown = _laydown(
        [
            _fighter(count=2),
            {"name": "red_airfield", "side": "red", "role": "default_surface", "domain": "surface",
             "count": 1, "route": [{"lat": 31.0, "lon": 121.0, "alt_m": 0.0, "speed_kts": 0.0}]},
        ]
    )

    assert [(u.role_key, u.count) for u in spec.units] == [("airbase", 1), ("fighter", 2)]
    assert _platform_count_hint(spec) == 3
    assert _unverified_instances(spec, laydown) == 0
    assert _by_name(_requirement_checks(spec, laydown), "平台数量") == []


def test_shorter_than_required_still_fails():
    """部署少于原文计数时「需求数量」仍判失败，不被豁免逻辑放过。"""
    spec, _ = extract_requirement_spec("红方 4 架战斗机巡逻，仿真 60 秒")
    laydown = _laydown([_fighter(count=2)])

    checks = _requirement_checks(spec, laydown)

    count_check = _by_name(checks, "需求数量")[0]
    assert count_check["ok"] is False
    assert "需求数到 4 个平台，部署 2 个" in count_check["detail"]


def test_organization_requirement_skips_total_counting():
    """编制与地面车辆按编成展开，两者都不核对总数（保持既有口径）。"""
    spec, _ = extract_requirement_spec("红方一个防空营，含 3 个连，每连 4 辆发射车，仿真 600 秒")

    assert _platform_count_hint(spec) == 0
    checks = _requirement_checks(spec, _laydown([_fighter(count=2)]))
    assert _by_name(checks, "需求数量") == []
    assert _by_name(checks, "平台数量") == []