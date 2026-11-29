"""Spec 作为独立信源抓住归一化/部署错误的测试。"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from afsim_lg.acceptance.geometry_checks import _geometry_checks, _physical_checks
from afsim_lg.acceptance.requirement_checks import (
    _equipment_checks,
    _requirement_checks,
    _speed_event_checks,
)
from afsim_lg.acceptance_legacy import requirement_checks as legacy_requirement_checks
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import RequirementSpec, extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown.render import resolve_routes
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def _platform(
    name: str,
    side: str,
    role: str,
    *,
    count: int = 1,
    model: str | None = None,
    equipment: list[str] | None = None,
    route: list[Waypoint] | None = None,
    **kwargs,
) -> PlatformSpec:
    return PlatformSpec(
        name=name,
        side=side,
        role=role,
        domain="air" if role in {"fighter", "awacs", "ew_aircraft"} else "ground",
        count=count,
        model=model,
        equipment=equipment or [],
        route=route or [Waypoint(lat=30.0, lon=120.0)],
        **kwargs,
    )


CASES = [
    pytest.param(
        "红方 2 架战斗机巡逻",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter")]),
        "需求数量（分方）",
        id="side-role-count",
    ),
    pytest.param(
        "红方 1 架战斗机，蓝方 1 架预警机警戒",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter")]),
        "需求阵营",
        id="missing-side",
    ),
    pytest.param(
        "红方 1 架战斗机巡逻",
        Laydown(platforms=[_platform("red_awacs", "red", "awacs")]),
        "需求数量（分方）",
        id="wrong-role",
    ),
    pytest.param(
        "红方 1 架歼-20 巡逻",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter", model="j16")]),
        "需求机型",
        id="wrong-model",
    ),
    pytest.param(
        "红方 1 架战斗机携带 4 枚导弹，仿真 120 秒",
        Laydown(
            duration_sec=120,
            platforms=[_platform("red_fighter", "red", "fighter", equipment=["aam"], weapon_quantity=2)],
        ),
        "需求弹量",
        id="wrong-missile-quantity",
    ),
    pytest.param(
        "红方 1 架战斗机携带导弹，射程 80 公里，仿真 120 秒",
        Laydown(
            duration_sec=120,
            platforms=[_platform("red_fighter", "red", "fighter", equipment=["aam"], weapon_range_km=40)],
        ),
        "需求射程",
        id="wrong-weapon-range",
    ),
    pytest.param(
        "红方 1 架战斗机巡逻，仿真 300 秒",
        Laydown(duration_sec=120, platforms=[_platform("red_fighter", "red", "fighter")]),
        "需求时长",
        id="wrong-duration",
    ),
    pytest.param(
        "红方 1 架战斗机朝向 90 度巡逻",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter", heading_deg=0)]),
        "需求朝向",
        id="wrong-heading",
    ),
    pytest.param(
        "红方 1 个地面雷达站在 30 度北 120 度东，蓝方 1 架战斗机在 100 公里外接近",
        Laydown(
            platforms=[
                _platform("red_radar", "red", "radar_site"),
                _platform("blue_fighter", "blue", "fighter"),
            ]
        ),
        "需求间距",
        id="wrong-relative-distance",
    ),
    pytest.param(
        "红方 1 架战斗机携带空空导弹巡逻",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter", equipment=["radar"])]),
        "需求装备",
        id="missing-equipment",
    ),
    pytest.param(
        "红方 1 架战斗机不携带雷达巡逻",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter", equipment=["radar"])]),
        "否定装备",
        id="negated-equipment-restored",
    ),
    pytest.param(
        "红方 1 架战斗机第 180 秒加速到 900 公里/小时，仿真 300 秒",
        Laydown(
            duration_sec=300,
            platforms=[
                _platform(
                    "red_fighter",
                    "red",
                    "fighter",
                    route=[
                        Waypoint(lat=30.0, lon=120.0, speed_kts=420),
                        Waypoint(lat=30.1, lon=120.1, speed_kts=420),
                    ],
                )
            ],
        ),
        "变速时序",
        id="wrong-speed-event",
    ),
    pytest.param(
        "红方部署 1 个地面雷达站和 1 架干扰机，蓝方 1 架飞机接近",
        Laydown(
            platforms=[
                _platform("red_radar", "red", "radar_site"),
                _platform("red_jammer", "red", "jammer", count=2, equipment=["jammer"]),
                _platform("blue_plane", "blue", "fighter"),
            ]
        ),
        "需求数量（分方）",
        id="generic-jammer-alias",
    ),
    pytest.param(
        "红方与蓝方各 1 架战斗机在同一空域活动",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter")]),
        "需求阵营",
        id="each-side-expansion",
    ),
    pytest.param(
        "红方 1 架战斗机巡逻，另有 1 个地面雷达站警戒",
        Laydown(platforms=[_platform("red_fighter", "red", "fighter")]),
        "需求数量（分方）",
        id="adjacent-unit-inherits-side",
    ),
    pytest.param(
        "红方 1 架战斗机只携带空空导弹和雷达",
        Laydown(
            platforms=[
                _platform(
                    "red_fighter",
                    "red",
                    "fighter",
                    equipment=["aam", "sam", "radar"],
                )
            ]
        ),
        "否定装备",
        id="only-equipment-limit",
    ),
]


@pytest.mark.parametrize("requirement,laydown,check_name", CASES)
def test_spec_checks_catch_normalization_error(requirement, laydown, check_name):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    routes = resolve_routes(laydown)
    checks = (
        _requirement_checks(spec, laydown)
        + _equipment_checks(spec, laydown)
        + _physical_checks(laydown, routes)
        + _geometry_checks(spec, laydown, routes)
        + _speed_event_checks(spec, laydown)
    )
    matched = [check for check in checks if check["name"] == check_name]
    assert matched and not matched[0]["ok"], (check_name, checks)


def test_only_equipment_is_allowed_and_not_reported_as_invented():
    requirement = "红方 2 架战斗机只携带空空导弹，不携带雷达，仿真 180 秒"
    spec, error = extract_requirement_spec(requirement)
    laydown = Laydown(
        platforms=[_platform("red_fighter", "red", "fighter", count=2, equipment=["aam"])]
    )

    checks = _equipment_checks(spec, laydown)

    assert error == ""
    assert all(check["ok"] for check in checks), checks


def test_negated_engagement_is_not_positive_fire_demand():
    spec, error = extract_requirement_spec("红方 2 架战斗机只负责侦察、不携带导弹，仿真 180 秒")
    assert error == ""
    assert not any(
        fact.item == "fire" and fact.polarity == "positive"
        for fact in spec.equipment
    )


def test_legacy_requirement_checks_remain_callable():
    requirement = "红方 2 架战斗机，蓝方 1 架预警机"
    laydown = Laydown(
        platforms=[
            _platform("red_fighter", "red", "fighter", count=2),
            _platform("blue_awacs", "blue", "awacs"),
        ]
    )
    checks = legacy_requirement_checks._requirement_checks(requirement, laydown)
    assert checks and all(check["ok"] for check in checks)


def test_spec_error_check_has_stable_code_and_path(tmp_path, monkeypatch):
    requirement = "红方 1 架战斗机巡逻"
    settings = replace(get_settings(), runs_dir=tmp_path, checks_mode="spec")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(build, "render", lambda laydown: {"main.txt": "platform red_fighter RED_AIR\nend_platform\n"})
    for name in ("check_platform_types", "check_component_types", "check_builtin_types", "check_instance_components"):
        monkeypatch.setattr(build, name, lambda files: [])
    monkeypatch.setattr(
        build,
        "run_mission",
        lambda run_dir, timeout_sec: SimpleNamespace(
            output="",
            ok=True,
            exit_code=0,
            elapsed_sec=0.0,
            errors=[],
            timed_out=False,
            environment_errors=[],
            sim_end_sec=None,
        ),
    )
    monkeypatch.setattr(build, "find_evt", lambda run_dir: None)
    monkeypatch.setattr(build, "evaluate", lambda *args: ([], {}))
    monkeypatch.setattr(build, "parse_orbit_states", lambda output: {})
    monkeypatch.setattr(build, "parse_air_states", lambda output: {})
    laydown = Laydown(platforms=[_platform("red_fighter", "red", "fighter")])

    attempt = build._attempt(
        laydown,
        requirement,
        tmp_path,
        False,
        requirement_spec=RequirementSpec(raw=requirement),
        spec_error="spec unavailable",
    )

    check = next(item for item in attempt["checks"] if item["name"] == "需求事实抽取")
    assert check["ok"] is False
    assert check["code"]
    assert check["path"]
