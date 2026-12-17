"""阶段47 定向攻击接近几何：Stage A 目标感知几何/航向与 Stage B 周期接近导引。"""

from __future__ import annotations

import pytest

from afsim_lg.acceptance.checks import evaluate_behaviors
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.statics import check_builtin_types
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.domain.tactics import ActionSpec, BehaviorRule, Selector, TriggerSpec
from afsim_lg.laydown.behavior import check_fragment
from afsim_lg.laydown.behavior_compiler import _target_selector, compile_behaviors
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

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


def _spec(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    return spec


def _assert_heading_spec_matches_legacy(requirement: str, base: Laydown) -> Laydown:
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)
    geometry_rules._normalize_headings(legacy, requirement)
    geometry_rules._normalize_headings_spec(actual, _spec(requirement))
    assert actual.model_dump() == legacy.model_dump()
    return actual


def _assert_requirement_geometry_spec_matches_legacy(
    requirement: str, base: Laydown
) -> Laydown:
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)
    geometry_rules._apply_requirement_geometry(legacy, requirement)
    geometry_rules._apply_requirement_geometry_spec(actual, _spec(requirement))
    assert actual.model_dump() == legacy.model_dump()
    return actual


def _route_heading(platform: PlatformSpec) -> float:
    first, second = platform.route[0], platform.route[1]
    return geometry_rules._point_bearing(
        first.lat, first.lon, second.lat, second.lon
    )


def test_directed_attack_heading_and_requirement_geometry_match_legacy():
    """相对距离但无相对运动词时，定向打击也把攻击方朝点名目标延长航路。"""
    requirement = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东警戒，"
        "红方 2 架歼-20在正西 80 公里外，优先打击蓝方预警机，仿真 300 秒。"
    )
    base = Laydown(
        scenario="directed-heading",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420),
                    Waypoint(lat=30.4, lon=121.0, alt_m=9000),
                ],
            ),
        ],
    )
    actual = _assert_heading_spec_matches_legacy(requirement, base)
    red, blue = actual.platforms[1], actual.platforms[0]
    assert red.route[0].lat == pytest.approx(30.4, abs=1e-6)
    assert red.route[0].lon == pytest.approx(121.56, abs=1e-6)
    assert abs(_route_heading(red) - 90.0) < 2.0
    run_km = geometry_rules._point_distance(
        red.route[0].lat, red.route[0].lon, red.route[1].lat, red.route[1].lon
    )
    assert run_km > 80.0  # 不再被 HEADING_RUN_KM=50 截断在射程外
    assert any("定向接近 blue_awacs" in note for note in actual.auto_notes)

    # 需求几何同样按 subject_side/点名目标摆放，红方先声明也不反转
    for reversed_order in (False, True):
        layout = base.model_copy(deep=True)
        if reversed_order:
            layout.platforms = list(reversed(layout.platforms))
        placed = _assert_requirement_geometry_spec_matches_legacy(requirement, layout)
        blue_placed = next(p for p in placed.platforms if p.name == "blue_awacs")
        red_route = geometry_rules.resolve_routes(placed)["red_fighter"]
        blue_route = geometry_rules.resolve_routes(placed)["blue_awacs"]
        distance = geometry_rules._point_distance(
            red_route[0].lat, red_route[0].lon, blue_route[0].lat, blue_route[0].lon
        )
        bearing = geometry_rules._point_bearing(
            blue_route[0].lat, blue_route[0].lon, red_route[0].lat, red_route[0].lon
        )
        assert abs(distance - 80.0) < 1.0
        assert abs(bearing - 270.0) < 2.0
        assert blue_route[0].lon == pytest.approx(122.4, abs=1e-6)
        assert blue_placed.route


def test_priority_attack_targets_named_awacs_not_escort_regardless_declaration_order():
    """多平台护航场景下，红方相对位置与接近航向对准预警机而非护航机。"""

    def build(blue_fighter_first: bool) -> Laydown:
        blue_fighter = PlatformSpec(
            name="blue_fighter", side="blue", domain="air", role="fighter",
            model="f35a", count=2, equipment=["radar", "aam"],
            relative={"anchor": "blue_awacs", "bearing_deg": 0, "distance_km": 30},
            route=[Waypoint(lat=30.67, lon=122.4, alt_m=9000, speed_kts=420)],
        )
        blue_awacs = PlatformSpec(
            name="blue_awacs", side="blue", domain="air", role="awacs",
            model="e3g", count=1, equipment=["radar", "comm"],
            route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            commander=True,
        )
        red_fighter = PlatformSpec(
            name="red_fighter", side="red", domain="air", role="fighter",
            model="j20", count=2, equipment=["radar", "aam", "comm", "esm"],
            route=[Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420)],
            commander=True,
        )
        order = (
            [blue_fighter, blue_awacs, red_fighter]
            if blue_fighter_first
            else [red_fighter, blue_awacs, blue_fighter]
        )
        return Laydown(scenario="76", duration_sec=300.0, platforms=order)

    for blue_fighter_first in (True, False):
        laydown = build(blue_fighter_first)
        _normalize(laydown, _spec(REQ76))
        red = next(p for p in laydown.platforms if p.name == "red_fighter")
        awacs = next(p for p in laydown.platforms if p.name == "blue_awacs")
        escort = next(p for p in laydown.platforms if p.name == "blue_fighter")
        routes = geometry_rules.resolve_routes(laydown)
        red_start = routes["red_fighter"][0]
        awacs_start = routes["blue_awacs"][0]
        distance = geometry_rules._point_distance(
            red_start.lat, red_start.lon, awacs_start.lat, awacs_start.lon
        )
        assert abs(distance - 80.0) < 2.0
        assert red.relative is not None
        assert red.relative.anchor == "blue_awacs"
        assert abs(_route_heading(red) - 90.0) < 3.0
        # 护航机仍保持对预警机的相对伴随阵位
        assert escort.relative is not None
        assert escort.relative.anchor == awacs.name
        assert awacs.route
        assert any("定向接近 blue_awacs" in note for note in laydown.auto_notes)


def test_explicit_coordinates_heading_patrol_diverge_and_domain_guards():
    """显式坐标不挪动；显式航向/巡逻/撤离与地面/卫星平台不强行定向。"""
    # 1. 双方显式坐标：位置保持，无航向词时只把红方航向指向点名预警机
    req_explicit = (
        "红方 2 架歼-20在 30.4 度北 121.6 度东部署，"
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东部署，"
        "红方优先打击蓝方预警机，仿真 300 秒。"
    )
    explicit = Laydown(
        scenario="explicit", duration_sec=300.0,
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
    _normalize(explicit, _spec(req_explicit))
    red = next(p for p in explicit.platforms if p.name == "red_fighter")
    awacs = next(p for p in explicit.platforms if p.name == "blue_awacs")
    assert red.route[0].lat == pytest.approx(30.4, abs=1e-6)
    assert red.route[0].lon == pytest.approx(121.6, abs=1e-6)
    assert awacs.route[0].lat == pytest.approx(30.4, abs=1e-6)
    assert awacs.route[0].lon == pytest.approx(122.4, abs=1e-6)
    assert abs(_route_heading(red) - 90.0) < 2.0
    assert any("双方均有明确坐标" in note for note in explicit.auto_notes)

    # 2. 显式航向（向西飞行）不得被定向攻击改成朝目标
    req_heading = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东部署，"
        "红方 2 架歼-20在 30.4 度北 121.6 度东部署，"
        "红方优先打击蓝方预警机，红方向西飞行，仿真 300 秒。"
    )
    explicit_heading = Laydown(
        scenario="heading", duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=121.6, alt_m=9000, speed_kts=420),
                    Waypoint(lat=30.4, lon=121.0, alt_m=9000),
                ],
            ),
        ],
    )
    actual_heading = _assert_heading_spec_matches_legacy(
        req_heading, explicit_heading
    )
    red_h = next(p for p in actual_heading.platforms if p.name == "red_fighter")
    assert abs(_route_heading(red_h) - 270.0) < 2.0
    assert not any("定向接近" in note for note in actual_heading.auto_notes)

    # 3. 固定巡逻区：不生成定向接近，保持巡逻闭环
    req_patrol = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东部署，"
        "红方 2 架歼-20在正西 80 公里外巡逻并优先打击蓝方预警机，仿真 300 秒。"
    )
    patrol = Laydown(
        scenario="patrol", duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420),
                    Waypoint(lat=30.4, lon=121.0, alt_m=9000),
                ],
            ),
        ],
    )
    _normalize(patrol, _spec(req_patrol))
    red_p = next(p for p in patrol.platforms if p.name == "red_fighter")
    assert len(red_p.route) >= 4
    assert not any("定向接近" in note for note in patrol.auto_notes)

    # 4. 撤离（diverge）：不把撤离方强行转向目标
    req_diverge = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东空域，"
        "红方 2 架歼-20在正西 80 公里外，优先打击蓝方预警机并撤离，仿真 300 秒。"
    )
    diverge = Laydown(
        scenario="diverge", duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420),
                    Waypoint(lat=30.4, lon=121.0, alt_m=9000),
                ],
            ),
        ],
    )
    actual_diverge = _assert_heading_spec_matches_legacy(req_diverge, diverge)
    red_d = next(p for p in actual_diverge.platforms if p.name == "red_fighter")
    assert abs(_route_heading(red_d) - 270.0) < 3.0
    assert not any("定向接近" in note for note in actual_diverge.auto_notes)

    # 5. 地面/卫星平台：正常航向关系不为其生成移动航路，定向也不指向它们
    ground = Laydown(
        scenario="ground", duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_ew", side="blue", domain="ground", role="ew_station",
                equipment=["jammer", "comm"], route=[Waypoint(lat=31.0, lon=121.0)],
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="ew_aircraft",
                model="j16d", count=2, equipment=["radar", "arm", "comm"],
                route=[Waypoint(lat=31.0, lon=120.54, alt_m=7000, speed_kts=450)],
            ),
        ],
    )
    ground_actual = _assert_heading_spec_matches_legacy(REQ87, ground)
    blue_ground = next(p for p in ground_actual.platforms if p.name == "blue_ew")
    red_air = next(p for p in ground_actual.platforms if p.name == "red_fighter")
    assert len(blue_ground.route) == 1
    assert len(red_air.route) == 2
    assert abs(_route_heading(red_air) - 90.0) < 3.0

    space = Laydown(
        scenario="space", duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_sat", side="red", domain="space", role="satellite",
                count=1, equipment=["eoir"], route=[Waypoint(lat=30.0, lon=120.0)],
            ),
            PlatformSpec(
                name="blue_fighter", side="blue", domain="air", role="fighter",
                equipment=["radar"], route=[Waypoint(lat=30.0, lon=120.8)],
            ),
        ],
    )
    space_actual = _assert_heading_spec_matches_legacy("红蓝战斗机迎面接近", space)
    sat = next(p for p in space_actual.platforms if p.name == "red_sat")
    assert len(sat.route) == 1


def _air_pair() -> Laydown:
    return Laydown(
        scenario="behavior",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                count=2, equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420)],
            ),
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
        ],
    )


def _targeted_rule(**overrides) -> BehaviorRule:
    values = dict(
        id="targeted_attack_1",
        source_quote="优先打击蓝方预警机",
        actor=Selector(kind="side", side="red"),
        initial_state=["hold_fire"],
        trigger=TriggerSpec(
            type="on_in_range",
            target=Selector(kind="group", side="blue", platform_name="blue_awacs"),
        ),
        actions=[
            ActionSpec(op="hold_fire"),
            ActionSpec(op="engage_target"),
        ],
        macro_key="targeted_attack",
    )
    values.update(overrides)
    return BehaviorRule(**values)


def test_behavior_compiler_adds_periodic_approach_guard_and_passes_syntax():
    """可机动空中攻击平台的 engage_target 补齐周期接近导引且保持开火门限。"""
    laydown = _air_pair()
    laydown.behaviors = [_targeted_rule()]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    fragment = compiled.fragment
    assert "next_approach_1" in fragment
    assert "PLATFORM.SlantRangeTo(trk) > 40000" in fragment
    assert (
        "PLATFORM.GoToLocation(trk.Latitude(), trk.Longitude(), PLATFORM.Altitude());"
        in fragment
    )
    # 射程外才导引、射程内才开火的原有门限保持不变
    assert "PLATFORM.SlantRangeTo(trk) <= 40000" in fragment
    assert "wpn.CueToTarget(trk)" in fragment and "wpn.Fire(trk)" in fragment
    assert fragment.index("PLATFORM.GoToLocation(trk.Latitude()") < fragment.index(
        "wpn.CueToTarget(trk)"
    )
    assert check_fragment(fragment, laydown) == ""
    assert check_builtin_types({"behavior.txt": fragment}) == []


@pytest.mark.parametrize(
    "op,extra",
    [
        ("maneuver_evade", {}),
        ("maneuver_orbit", {"interval_sec": 10.0}),
        ("maneuver_intercept", {}),
        ("maneuver_escort", {"protect": Selector(kind="group", platform_name="red_awacs")}),
        ("cease_fire", {}),
        ("set_speed_profile", {"speed_mps": 280.0}),
        ("set_altitude_profile", {"profile": "low"}),
    ],
)
def test_behavior_compiler_skips_approach_on_explicit_maneuver_or_cease_fire(op, extra):
    """已有显式机动/停火动作时不追加周期接近，避免覆盖用户约束。"""
    laydown = _air_pair()
    laydown.platforms.append(
        PlatformSpec(
            name="red_awacs", side="red", domain="air", role="awacs",
            count=1, equipment=["radar", "comm"],
            route=[Waypoint(lat=30.2, lon=121.5, alt_m=9000, speed_kts=350)],
        )
    )
    laydown.behaviors = [
        _targeted_rule(
            actor=Selector(kind="group", platform_name="red_fighter"),
            actions=[ActionSpec(op=op, **extra), ActionSpec(op="engage_target")],
        )
    ]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert "next_approach" not in compiled.fragment
    assert "PLATFORM.GoToLocation(trk.Latitude(), trk.Longitude(), PLATFORM.Altitude());" not in compiled.fragment


def test_behavior_compiler_skips_approach_for_ground_space_and_fixed_patrol():
    """ground/space 攻击方与闭环固定巡逻航路都不生成 GoToLocation 接近导引。"""
    for domain, route in (
        ("ground", [Waypoint(lat=30.0, lon=120.0)]),
        ("space", [Waypoint(lat=30.0, lon=120.0)]),
    ):
        laydown = Laydown(
            scenario=f"skip-{domain}",
            duration_sec=300.0,
            platforms=[
                PlatformSpec(
                    name="red_shooter", side="red", domain=domain, role="sam_site",
                    count=1, equipment=["radar", "sam", "comm"], route=route,
                ),
                PlatformSpec(
                    name="blue_awacs", side="blue", domain="air", role="awacs",
                    count=1, equipment=["radar", "comm"],
                    route=[Waypoint(lat=30.0, lon=120.8, alt_m=8000)],
                ),
            ],
        )
        laydown.behaviors = [
            _targeted_rule(
                id="targeted_attack_1",
                actor=Selector(kind="group", platform_name="red_shooter"),
                actions=[ActionSpec(op="engage_target")],
            )
        ]
        compiled = compile_behaviors(laydown)
        assert compiled.errors == []
        assert "next_approach" not in compiled.fragment
        assert "PLATFORM.GoToLocation(trk.Latitude(), trk.Longitude(), PLATFORM.Altitude());" not in compiled.fragment

    patrol = _air_pair()
    patrol.platforms[0].route = [
        Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420),
        Waypoint(lat=30.4, lon=121.76, alt_m=9000),
        Waypoint(lat=30.42, lon=121.76, alt_m=9000),
        Waypoint(lat=30.42, lon=121.56, alt_m=9000),
        Waypoint(lat=30.4, lon=121.56, alt_m=9000),
    ]
    patrol.behaviors = [_targeted_rule()]
    compiled = compile_behaviors(patrol)
    assert compiled.errors == []
    assert "next_approach" not in compiled.fragment


def test_unreachable_directed_attack_keeps_eng01_warning_and_range_policy():
    """物理追击不及（150 km/120 s）时仍由 ENG-01 如实报 warning，不扩大射程。"""
    laydown = _air_pair()
    laydown.duration_sec = 120.0
    laydown.behaviors = [_targeted_rule()]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    # 默认弹种射程仍为 40 km，导引与开火条件都读同一门限，未偷偷拉大
    assert "PLATFORM.SlantRangeTo(trk) > 40000" in compiled.fragment
    assert "PLATFORM.SlantRangeTo(trk) <= 40000" in compiled.fragment
    files = render(laydown)
    files_text = files["main.txt"] + "\n" + compiled.fragment

    evt = EvtSummary(
        detect_attempts=[
            {
                "time": float(index * 5),
                "actor": actor,
                "target": "blue_awacs",
                "range_km": 150.0 - index * 2.0,
                "sensor": "radar",
                "detected": True,
            }
            for actor in ("red_fighter_1", "red_fighter_2")
            for index in range(10)
        ],
        detections=[], fires=[], last_time_sec=120.0,
    )
    checks = evaluate_behaviors(laydown, evt, files_text)
    target = next(item for item in checks if item["name"] == "行为目标")
    assert target["ok"] is True
    assert target.get("severity") == "warning"
    assert target.get("code") == "engagement_out_of_range"
    assert "有效射程 40 km" in target["detail"]

    # 进入过包线却零发射仍是真失败，不被豁免
    in_range_evt = EvtSummary(
        detect_attempts=[
            {
                "time": 10.0,
                "actor": actor,
                "target": "blue_awacs",
                "range_km": 30.0,
                "sensor": "radar",
                "detected": True,
            }
            for actor in ("red_fighter_1", "red_fighter_2")
        ],
        detections=[], fires=[], last_time_sec=120.0,
    )
    in_range_checks = evaluate_behaviors(laydown, in_range_evt, files_text)
    failed = next(item for item in in_range_checks if item["name"] == "行为目标")
    assert failed["ok"] is False
    assert "已进入射程但未发射" in failed["detail"]


# ---------- 阶段 47 复核修复：前向引用 / 同阵营护航 / 引导门禁 ----------

ESCORT_REQ = (
    "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东警戒，"
    "蓝方 2 架 F-35A 在蓝方预警机正北 30 公里处护航，"
    "红方 2 架歼-20从正西 80 公里外接近并优先打击蓝方预警机，仿真 300 秒。"
)
RED_FIRST_FORMATION_REQ = (
    "红方 4 架歼-20 在蓝方 E-3G 预警机正西 100 公里处，"
    "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东警戒，"
    "红方优先打击蓝方预警机，仿真 300 秒。"
)


def _forward_relative_refs(laydown: Laydown) -> list[str]:
    index = {platform.name: i for i, platform in enumerate(laydown.platforms)}
    return [
        f"{platform.name}->{platform.relative.anchor}"
        for platform in laydown.platforms
        if platform.relative is not None
        and index.get(platform.relative.anchor, len(index)) > index[platform.name]
    ]


def _nearest_cross_distance(laydown: Laydown) -> float:
    points = geometry_rules._instance_points(laydown, geometry_rules.resolve_routes(laydown))
    return min(
        geometry_rules._point_distance(a[2], a[3], b[2], b[3])
        for i, a in enumerate(points)
        for b in points[i + 1 :]
        if a[0] != b[0]
    )


def test_avoid_formation_overlap_red_declared_first_has_no_forward_relative():
    """P1-1：红方先声明且编队外推时不得留下前向 relative，实际最近距离达标。"""

    def build() -> Laydown:
        return Laydown(
            scenario="red-first-formation",
            duration_sec=300.0,
            platforms=[
                PlatformSpec(
                    name="red_fighter", side="red", domain="air", role="fighter",
                    model="j20", count=4, equipment=["radar", "aam", "comm"],
                    spacing_km=10.0, spacing_bearing_deg=90.0,
                    route=[Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420)],
                ),
                PlatformSpec(
                    name="blue_awacs", side="blue", domain="air", role="awacs",
                    model="e3g", count=1, equipment=["radar", "comm"],
                    route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
                ),
            ],
        )

    spec = _spec(RED_FIRST_FORMATION_REQ)
    legacy = build()
    actual = build()
    geometry_rules._apply_requirement_geometry(legacy, RED_FIRST_FORMATION_REQ)
    geometry_rules._apply_requirement_geometry_spec(actual, spec)
    geometry_rules._avoid_formation_overlap(legacy, RED_FIRST_FORMATION_REQ)
    geometry_rules._avoid_formation_overlap_spec(actual, spec)
    assert actual.model_dump() == legacy.model_dump()
    assert _forward_relative_refs(actual) == []
    red = next(p for p in actual.platforms if p.name == "red_fighter")
    assert red.relative is not None and red.relative.anchor == "blue_awacs"
    assert _nearest_cross_distance(actual) >= 99.9
    assert any("整体外推" in note for note in actual.auto_notes)


def test_directed_attack_keeps_same_side_escort_relative_without_prefilled_relative():
    """P1-2：未预填 relative 的护航机在定向打击共存时仍按预警机摆位。"""
    spec = _spec(ESCORT_REQ)

    def build(blue_fighter_first: bool) -> Laydown:
        blue_awacs = PlatformSpec(
            name="blue_awacs", side="blue", domain="air", role="awacs",
            model="e3g", count=1, equipment=["radar", "comm"],
            route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
        )
        blue_fighter = PlatformSpec(
            name="blue_fighter", side="blue", domain="air", role="fighter",
            model="f35a", count=2, equipment=["radar", "aam"],
            route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=420)],
        )
        red_fighter = PlatformSpec(
            name="red_fighter", side="red", domain="air", role="fighter",
            model="j20", count=2, equipment=["radar", "aam", "comm", "esm"],
            route=[Waypoint(lat=30.4, lon=121.56, alt_m=9000, speed_kts=420)],
        )
        order = (
            [blue_fighter, blue_awacs, red_fighter]
            if blue_fighter_first
            else [red_fighter, blue_awacs, blue_fighter]
        )
        return Laydown(scenario="escort", duration_sec=300.0, platforms=order)

    for blue_fighter_first in (True, False):
        base = build(blue_fighter_first)
        legacy = base.model_copy(deep=True)
        actual = base.model_copy(deep=True)
        geometry_rules._apply_requirement_geometry(legacy, ESCORT_REQ)
        geometry_rules._apply_requirement_geometry_spec(actual, spec)
        assert actual.model_dump() == legacy.model_dump()
        assert _forward_relative_refs(actual) == []
        routes = geometry_rules.resolve_routes(actual)
        escort = next(p for p in actual.platforms if p.name == "blue_fighter")
        assert escort.relative is not None
        assert escort.relative.anchor == "blue_awacs"
        awacs_start = routes["blue_awacs"][0]
        escort_start = routes["blue_fighter"][0]
        red_start = routes["red_fighter"][0]
        escort_distance = geometry_rules._point_distance(
            awacs_start.lat, awacs_start.lon, escort_start.lat, escort_start.lon
        )
        escort_bearing = geometry_rules._point_bearing(
            awacs_start.lat, awacs_start.lon, escort_start.lat, escort_start.lon
        )
        assert abs(escort_distance - 30.0) < 0.5
        assert min(abs(escort_bearing - 0.0), abs(escort_bearing - 360.0)) < 2.0
        red_distance = geometry_rules._point_distance(
            awacs_start.lat, awacs_start.lon, red_start.lat, red_start.lon
        )
        red_bearing = geometry_rules._point_bearing(
            awacs_start.lat, awacs_start.lon, red_start.lat, red_start.lon
        )
        assert abs(red_distance - 80.0) < 1.0
        assert abs(red_bearing - 270.0) < 2.0
        assert any(
            "blue_fighter" in note and "blue_awacs" in note and "30 km" in note
            for note in actual.auto_notes
        )


def test_directed_attack_corrects_wrong_prefilled_anchor_to_named_target():
    """P1-3：旧 relative 错指护航机且恰在容差内时仍纠正到点名目标。"""
    spec = _spec(ESCORT_REQ)

    def build() -> Laydown:
        return Laydown(
            scenario="wrong-anchor",
            duration_sec=300.0,
            platforms=[
                # 红方先声明且原 relative 指向护航机（错锚点），蓝方预警机在最后
                PlatformSpec(
                    name="red_fighter", side="red", domain="air", role="fighter",
                    model="j20", count=2, equipment=["radar", "aam", "comm", "esm"],
                    relative={"anchor": "blue_fighter", "bearing_deg": 270.0, "distance_km": 80.0},
                    route=[Waypoint(lat=30.4, lon=122.0, alt_m=9000, speed_kts=420)],
                ),
                PlatformSpec(
                    name="blue_fighter", side="blue", domain="air", role="fighter",
                    model="f35a", count=2, equipment=["radar", "aam"],
                    route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=420)],
                ),
                PlatformSpec(
                    name="blue_awacs", side="blue", domain="air", role="awacs",
                    model="e3g", count=1, equipment=["radar", "comm"],
                    route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
                ),
            ],
        )

    legacy = build()
    actual = build()
    geometry_rules._apply_requirement_geometry(legacy, ESCORT_REQ)
    geometry_rules._apply_requirement_geometry_spec(actual, spec)
    assert actual.model_dump() == legacy.model_dump()
    assert _forward_relative_refs(actual) == []
    red = next(p for p in actual.platforms if p.name == "red_fighter")
    assert red.relative is not None
    assert red.relative.anchor == "blue_awacs"
    routes = geometry_rules.resolve_routes(actual)
    awacs_start = routes["blue_awacs"][0]
    red_start = routes["red_fighter"][0]
    assert abs(
        geometry_rules._point_distance(
            awacs_start.lat, awacs_start.lon, red_start.lat, red_start.lon
        )
        - 80.0
    ) < 1.0


def test_same_side_heading_does_not_leak_and_multisegment_route_preserved():
    """P2-6：同阵营单平台 heading 不阻断定向接近；3 点显式航路不截断。"""
    requirement = (
        "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东部署，"
        "红方 2 架歼-20在 30.4 度北 121.6 度东部署，"
        "红方优先打击蓝方预警机，仿真 300 秒。"
    )
    spec = _spec(requirement)

    def build() -> Laydown:
        return Laydown(
            scenario="side-heading-leak",
            duration_sec=300.0,
            platforms=[
                PlatformSpec(
                    name="red_awacs", side="red", domain="air", role="awacs",
                    model="kj500", count=1, equipment=["radar", "comm"],
                    heading_deg=180.0,
                    route=[Waypoint(lat=30.0, lon=121.0, alt_m=9000, speed_kts=350)],
                ),
                PlatformSpec(
                    name="blue_awacs", side="blue", domain="air", role="awacs",
                    model="e3g", count=1, equipment=["radar", "comm"],
                    route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
                ),
                PlatformSpec(
                    name="red_fighter", side="red", domain="air", role="fighter",
                    model="j20", count=2, equipment=["radar", "aam", "comm"],
                    route=[Waypoint(lat=30.4, lon=121.6, alt_m=9000, speed_kts=420)],
                ),
            ],
        )

    leak = _assert_heading_spec_matches_legacy(requirement, build())
    red_fighter = next(p for p in leak.platforms if p.name == "red_fighter")
    red_awacs = next(p for p in leak.platforms if p.name == "red_awacs")
    assert len(red_fighter.route) == 2
    assert abs(_route_heading(red_fighter) - 90.0) < 2.0
    assert red_awacs.heading_deg == 180.0
    assert len(red_awacs.route) == 1

    multi = Laydown(
        scenario="multi-segment",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_awacs", side="blue", domain="air", role="awacs",
                model="e3g", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000, speed_kts=350)],
            ),
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                model="j20", count=2, equipment=["radar", "aam", "comm"],
                route=[
                    Waypoint(lat=30.4, lon=121.6, alt_m=9000, speed_kts=420),
                    Waypoint(lat=30.6, lon=121.2, alt_m=9000),
                    Waypoint(lat=30.2, lon=120.8, alt_m=9000),
                ],
            ),
        ],
    )
    multi_actual = _assert_heading_spec_matches_legacy(requirement, multi)
    red_multi = next(p for p in multi_actual.platforms if p.name == "red_fighter")
    assert len(red_multi.route) == 3
    assert red_multi.route[1].lat == pytest.approx(30.6, abs=1e-6)
    assert red_multi.route[2].lon == pytest.approx(120.8, abs=1e-6)


@pytest.mark.parametrize("op", ["maneuver_evade", "cease_fire"])
def test_behavior_compiler_skips_approach_on_cross_rule_conflict(op):
    """P1-4：同平台另一条规则含冲突动作时，规则 2 也不生成周期接近。"""
    laydown = _air_pair()
    laydown.behaviors = [
        BehaviorRule(
            id="conflict_1",
            source_quote="规避",
            actor=Selector(kind="side", side="red"),
            trigger=TriggerSpec(type="on_start"),
            actions=[ActionSpec(op=op)],
        ),
        _targeted_rule(),
    ]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert "next_approach" not in compiled.fragment


def test_behavior_compiler_skips_approach_when_altitude_profile_set():
    """P1-4：平台 altitude_profile 非空时不生成周期接近导引。"""
    laydown = _air_pair()
    laydown.platforms[0].altitude_profile = "low"
    laydown.behaviors = [_targeted_rule()]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert "next_approach" not in compiled.fragment


def test_behavior_compiler_approach_gates_for_trigger_ammo_and_track_validity():
    """P2-5：延迟触发/弹药耗尽/航迹有效性门禁与 air 域收紧。"""
    laydown = _air_pair()
    laydown.behaviors = [
        _targeted_rule(
            trigger=TriggerSpec(type="on_time", time_sec=120.0),
            actions=[
                ActionSpec(op="hold_fire"),
                ActionSpec(op="engage_target", count=2),
            ],
        )
    ]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    fragment = compiled.fragment
    assert "if (triggered && shots_1 < 2 && TIME_NOW >= next_approach_1)" in fragment
    assert "if (trk.IsValid() && trk.LocationValid())" in fragment
    assert check_fragment(fragment, laydown) == ""
    assert check_builtin_types({"behavior.txt": fragment}) == []

    # on_in_range 仍允许在 triggered 前开始接近导引
    eager = _air_pair()
    eager.behaviors = [_targeted_rule()]
    eager_compiled = compile_behaviors(eager)
    assert eager_compiled.errors == []
    assert "if (shots_1 < 1 && TIME_NOW >= next_approach_1)" in eager_compiled.fragment
    assert "triggered && shots_1 < 1 && TIME_NOW >= next_approach_1" not in eager_compiled.fragment

    # 水面舰不再生成周期接近导引（证据先行，仅保留 air 域）
    surface = _air_pair()
    surface.platforms.append(
        PlatformSpec(
            name="red_ship", side="red", domain="surface", role="destroyer",
            count=1, equipment=["radar", "sam", "comm"],
            route=[Waypoint(lat=30.4, lon=121.6, alt_m=0.0, speed_kts=20.0)],
        )
    )
    surface.behaviors = [
        _targeted_rule(actor=Selector(kind="group", platform_name="red_ship"))
    ]
    surface_compiled = compile_behaviors(surface)
    assert surface_compiled.errors == []
    assert "next_approach" not in surface_compiled.fragment


def test_high_value_target_selector_matches_ew_station():
    """P3-7：高价值目标选择器补齐 ew_station，与 HIGH_VALUE_TARGET_ROLES 一致。"""
    laydown = Laydown(
        scenario="ew-station",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_fighter", side="red", domain="air", role="fighter",
                count=2, equipment=["radar", "arm", "comm"],
                route=[Waypoint(lat=31.0, lon=120.54, alt_m=7000, speed_kts=450)],
            ),
            PlatformSpec(
                name="blue_ew", side="blue", domain="ground", role="ew_station",
                count=1, equipment=["jammer", "comm"],
                route=[Waypoint(lat=31.0, lon=121.0)],
            ),
        ],
    )
    selector = _target_selector("", "red", "高价值目标", laydown)
    assert selector.kind == "group"
    assert selector.side == "blue"
    assert selector.platform_name == "blue_ew"
    assert "ew_station" in geometry_rules.HIGH_VALUE_TARGET_ROLES


def test_ensure_anchor_before_preserves_sibling_anchor_references():
    """P2：仅左移逆序祖先，不得右移合法根锚点而破坏兄弟 relative 引用。"""
    from afsim_lg.laydown.schema import RelativePlacement

    sibling_ld = Laydown(
        scenario="sibling-anchor",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="A", side="blue", domain="air", role="awacs", count=1,
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000)],
            ),
            PlatformSpec(
                name="C", side="blue", domain="air", role="fighter", count=1,
                relative=RelativePlacement(anchor="A", bearing_deg=0.0, distance_km=20.0),
                route=[Waypoint(lat=30.6, lon=122.4, alt_m=9000)],
            ),
            PlatformSpec(
                name="moving", side="red", domain="air", role="fighter", count=1,
                route=[Waypoint(lat=30.4, lon=121.6, alt_m=9000)],
            ),
            PlatformSpec(
                name="anchor", side="blue", domain="air", role="fighter", count=1,
                relative=RelativePlacement(anchor="A", bearing_deg=180.0, distance_km=20.0),
                route=[Waypoint(lat=30.2, lon=122.4, alt_m=9000)],
            ),
        ],
    )
    assert geometry_rules._ensure_anchor_before(
        sibling_ld, sibling_ld.platforms[2], sibling_ld.platforms[3]
    ) is True
    assert [p.name for p in sibling_ld.platforms] == ["A", "C", "anchor", "moving"]
    assert _forward_relative_refs(sibling_ld) == []

    chained_ld = Laydown(
        scenario="chained-anchor",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="mid", side="blue", domain="air", role="fighter", count=1,
                relative=RelativePlacement(anchor="root", bearing_deg=0.0, distance_km=20.0),
                route=[Waypoint(lat=30.6, lon=122.4, alt_m=9000)],
            ),
            PlatformSpec(
                name="C", side="blue", domain="air", role="fighter", count=1,
                relative=RelativePlacement(anchor="mid", bearing_deg=90.0, distance_km=10.0),
                route=[Waypoint(lat=30.6, lon=122.5, alt_m=9000)],
            ),
            PlatformSpec(
                name="root", side="blue", domain="air", role="awacs", count=1,
                route=[Waypoint(lat=30.4, lon=122.4, alt_m=9000)],
            ),
            PlatformSpec(
                name="moving", side="red", domain="air", role="fighter", count=1,
                route=[Waypoint(lat=30.4, lon=121.6, alt_m=9000)],
            ),
            PlatformSpec(
                name="anchor", side="blue", domain="air", role="fighter", count=1,
                relative=RelativePlacement(anchor="mid", bearing_deg=180.0, distance_km=20.0),
                route=[Waypoint(lat=30.2, lon=122.4, alt_m=9000)],
            ),
        ],
    )
    assert geometry_rules._ensure_anchor_before(
        chained_ld, chained_ld.platforms[3], chained_ld.platforms[4]
    ) is True
    assert _forward_relative_refs(chained_ld) == []
    names = [p.name for p in chained_ld.platforms]
    assert names.index("root") < names.index("mid") < names.index("anchor") < names.index("moving")
    assert names.index("mid") < names.index("C")


def test_behavior_compiler_on_interval_declares_triggered_for_engage_and_approach():
    """P3：on_interval 组合 engage_target 时必须声明并置位 triggered。"""
    laydown = _air_pair()
    laydown.behaviors = [
        _targeted_rule(
            id="interval_attack",
            trigger=TriggerSpec(
                type="on_interval",
                interval_sec=30.0,
                target=Selector(kind="group", side="blue", platform_name="blue_awacs"),
            ),
            actions=[ActionSpec(op="engage_target")],
        )
    ]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    fragment = compiled.fragment
    assert "bool triggered = false;" in fragment
    assert "triggered = true;" in fragment
    assert "double next_report = 30;" in fragment
    assert "if (triggered && shots_0 < 1 && TIME_NOW >= next_approach_0)" in fragment
    assert check_fragment(fragment, laydown) == ""
    assert check_builtin_types({"behavior.txt": fragment}) == []


def test_same_side_forward_offset_not_selected_as_cross_relation_matches_legacy():
    """#81：同阵营前出 40 km 不得抢占蓝方接近 90 km 的跨阵营移动方口径。"""
    requirement = (
        "红方 1 架空警-500在 26.2 度北 121.4 度东高空监视，"
        "红方 1 艘 052D 驱逐舰在其正东 40 公里处待命携带 4 枚防空导弹，"
        "蓝方 2 架战斗机从正东 90 公里外高速接近，"
        "红方实施 A 射 B 导协同交战，仿真 360 秒。"
    )
    base = Laydown(
        scenario="same-side-forward-offset",
        duration_sec=360.0,
        platforms=[
            PlatformSpec(
                name="red_awacs", side="red", domain="air", role="awacs",
                model="kj500", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=26.2, lon=121.4, alt_m=10000.0, speed_kts=300)],
            ),
            PlatformSpec(
                name="red_destroyer", side="red", domain="surface", role="destroyer",
                model="type052d", count=1, equipment=["radar", "comm", "sam"],
                route=[Waypoint(lat=26.2, lon=121.4, alt_m=0.0, speed_kts=20)],
            ),
            PlatformSpec(
                name="blue_fighter", side="blue", domain="air", role="fighter",
                model="f35a", count=2, equipment=["radar", "aam"],
                route=[Waypoint(lat=26.2, lon=121.4, alt_m=8000.0, speed_kts=500)],
            ),
        ],
    )
    actual = _assert_requirement_geometry_spec_matches_legacy(requirement, base)
    assert _forward_relative_refs(actual) == []
    destroyer = next(p for p in actual.platforms if p.name == "red_destroyer")
    assert destroyer.relative is not None
    assert destroyer.relative.anchor == "red_awacs"
    assert abs(destroyer.relative.distance_km - 40.0) < 1e-6
    assert abs(destroyer.relative.bearing_deg - 90.0) < 1e-6
    routes = geometry_rules.resolve_routes(actual)
    awacs_start = routes["red_awacs"][0]
    destroyer_start = routes["red_destroyer"][0]
    blue_start = routes["blue_fighter"][0]
    assert abs(
        geometry_rules._point_distance(
            awacs_start.lat, awacs_start.lon, destroyer_start.lat, destroyer_start.lon
        )
        - 40.0
    ) < 1.0
    assert abs(
        geometry_rules._point_bearing(
            awacs_start.lat, awacs_start.lon, destroyer_start.lat, destroyer_start.lon
        )
        - 90.0
    ) < 2.0
    assert abs(
        geometry_rules._point_distance(
            awacs_start.lat, awacs_start.lon, blue_start.lat, blue_start.lon
        )
        - 90.0
    ) < 1.0
    assert abs(
        geometry_rules._point_bearing(
            awacs_start.lat, awacs_start.lon, blue_start.lat, blue_start.lon
        )
        - 90.0
    ) < 2.0


def test_clause_leading_preposition_subject_and_b4_forward_modifier():
    """g131：子句首“从正东 40 公里外……”主语取前文蓝方战斗机；B-4 定语仍取蓝方轰炸机。"""
    requirement = (
        "红方 1 架预警机在 30 度北 120 度东空域巡逻；"
        "蓝方 1 架战斗机携带 2 枚空空导弹、射程 60 公里，"
        "从正东 40 公里外进入射程后攻击红方预警机，仿真 120 秒"
    )
    spec = _spec(requirement)
    relation = next(fact for fact in spec.relations if fact.distance_km == 40.0)
    assert relation.subject_side == "blue"
    assert relation.subject_role == "fighter"

    laydown = Laydown(
        scenario="clause-leading-preposition",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_awacs", side="red", domain="air", role="awacs",
                model="kj500", count=1, equipment=["radar", "comm"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=9000.0, speed_kts=350)],
            ),
            PlatformSpec(
                name="blue_fighter", side="blue", domain="air", role="fighter",
                model="f35a", count=1, equipment=["radar", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=9000.0, speed_kts=500)],
            ),
        ],
    )
    _normalize(laydown, spec)
    routes = geometry_rules.resolve_routes(laydown)
    awacs_start = routes["red_awacs"][0]
    blue_start = routes["blue_fighter"][0]
    assert awacs_start.lat == pytest.approx(30.0, abs=1e-9)
    assert awacs_start.lon == pytest.approx(120.0, abs=1e-9)
    assert abs(
        geometry_rules._point_distance(
            awacs_start.lat, awacs_start.lon, blue_start.lat, blue_start.lon
        )
        - 40.0
    ) < 1.0
    assert abs(
        geometry_rules._point_bearing(
            awacs_start.lat, awacs_start.lon, blue_start.lat, blue_start.lon
        )
        - 90.0
    ) < 2.0

    bomber_requirement = (
        "红方 1 个防空指挥所、1 个防空营、1 部早期预警雷达、1 部目标捕获雷达、"
        "1 部火控雷达和 1 个地空导弹发射器在 33.7 度北 119.8 度东部署成网，"
        "拦截从正东 170 公里外飞来的蓝方 1 架 B-1B 枪骑兵轰炸机，仿真 1800 秒。"
    )
    bomber_spec = _spec(bomber_requirement)
    bomber_relation = next(fact for fact in bomber_spec.relations if fact.distance_km == 170.0)
    assert bomber_relation.subject_side == "blue"
    assert bomber_relation.subject_role == "bomber"
