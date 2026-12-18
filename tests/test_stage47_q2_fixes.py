"""阶段47-Q2：清零 156 基线剩余 3 条失败根因的离线回归。

覆盖：
1. g56 角色同义归一（`rocket` → `mlrs`，域修正为 ground；未知角色回退不放宽）；
2. g98 三方/多条相对关系几何落位（从属阵营锚回主锚点、防重叠不二次推歪）；
3. g155 IADS 未声明同义杂散平台清理（command_post / sam_site，幂等）。
"""

from __future__ import annotations

import pytest

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import equipment as equipment_rules
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.domain.rules import iads as iads_rules
from afsim_lg.laydown.parse import _sanitize_payload, parse_laydown
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.roles import (
    ROLES,
    ROLE_BY_KEY,
    role_by_key,
    role_synonym,
)
from afsim_lg.laydown.schema import (
    Laydown,
    PlatformSpec,
    RelativePlacement,
    Waypoint,
    platform_instance_names,
)


def _spec(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    return spec


G56_REQUIREMENT = "红方 2 辆火箭炮在 34 度北 119 度东，蓝方 1 个指挥所在 25 公里外，射程 30 公里，仿真 300 秒"


def _g56_raw_payload() -> dict:
    """复现 g56 失败现场：模型把“火箭炮”写成 role=rocket 且未给装备。"""
    return {
        "scenario": "火箭炮阵地",
        "duration_sec": 300.0,
        "platforms": [
            {
                "name": "red_rocket",
                "side": "red",
                "domain": "surface",
                "role": "rocket",
                "count": 2,
            },
            {
                "name": "blue_command_post",
                "side": "blue",
                "domain": "ground",
                "role": "command_post",
                "count": 1,
                "equipment": ["comm"],
            },
        ],
    }


def test_role_synonym_table_is_narrow_and_catalog_untouched():
    """同义表只做等值命中，不污染 41 种角色目录与别名表。"""
    assert role_synonym("rocket").key == "mlrs"
    assert role_synonym(" Rocket ").key == "mlrs"
    assert role_synonym("hovercraft") is None
    assert role_synonym(None) is None
    assert role_synonym("") is None
    # 别名表不收录 rocket：避免 role_by_name 用子串把 red_rocket 猜成 mlrs
    assert role_by_key("rocket") is None
    assert len(ROLES) == 41
    assert len(ROLE_BY_KEY) == 41


def test_sanitize_payload_normalizes_rocket_role_domain_and_note_is_stable():
    payload = _g56_raw_payload()
    _sanitize_payload(payload, requirement=G56_REQUIREMENT)
    red = payload["platforms"][0]
    assert red["role"] == "mlrs"
    assert red["domain"] == "ground"
    notes = payload.get("auto_notes") or []
    assert any("「rocket」" in note and "mlrs" in note for note in notes)
    # 重复清洗不得重复追加说明
    _sanitize_payload(payload, requirement=G56_REQUIREMENT)
    assert payload["auto_notes"].count(notes[0]) == 1 and len(notes) == 1


def test_g56_rocket_alias_no_default_fallback_and_no_duplicate_mlrs():
    """g56 现场：red_rocket 归一为 mlrs，不再补 red_mlrs、不再回退 default_surface。"""
    requirement = G56_REQUIREMENT
    spec = _spec(requirement)
    gateway = FakeGateway(structured=[_g56_raw_payload()])
    laydown, error = parse_laydown(requirement, gateway=gateway, spec=spec)
    assert error == ""

    names = [platform.name for platform in laydown.platforms]
    assert names == ["red_rocket", "blue_command_post"]
    assert not any("red_mlrs" in name for name in names)
    red = laydown.platforms[0]
    assert red.side == "red"
    assert red.role == "mlrs"
    assert red.domain == "ground"
    assert red.count == 2
    assert "rocket" in red.equipment
    assert laydown.default_fallbacks == []
    assert not any(
        "默认角色" in note or "default_surface" in note for note in laydown.auto_notes
    )
    assert not any("默认角色兜底" in note for note in laydown.auto_notes)
    routes = geometry_rules.resolve_routes(laydown)
    red_pt = routes["red_rocket"][0]
    blue_pt = routes["blue_command_post"][0]
    assert red_pt.lat == pytest.approx(34.0, abs=0.05)
    assert red_pt.lon == pytest.approx(119.0, abs=0.05)
    assert geometry_rules._point_distance(
        red_pt.lat, red_pt.lon, blue_pt.lat, blue_pt.lon
    ) == pytest.approx(25.0, abs=1.0)


def test_unknown_role_still_falls_back_to_default_and_records_fallback():
    """守卫：真正未知角色仍走 DEFAULT_FALLBACK 原口径，不被同义表放行。"""
    requirement = "红方 1 辆坦克在 34 度北 119 度东，蓝方 1 个指挥所在 25 公里外，仿真 120 秒"
    raw = {
        "scenario": "未知角色",
        "duration_sec": 120.0,
        "platforms": [
            {
                "name": "red_mech",
                "side": "red",
                "domain": "ground",
                "role": "mech_walker",
                "count": 1,
                "equipment": ["comm"],
            },
            {
                "name": "blue_command_post",
                "side": "blue",
                "domain": "ground",
                "role": "command_post",
                "count": 1,
                "equipment": ["comm"],
            },
        ],
    }
    # 清洗层不认识真正未知角色：role 原样保留，不被同义表改写
    cleaned = _sanitize_payload(
        {
            "duration_sec": 120.0,
            "platforms": [dict(item) for item in raw["platforms"]],
        },
        requirement=requirement,
    )
    assert cleaned["platforms"][0]["role"] == "mech_walker"
    assert cleaned["platforms"][0]["domain"] == "ground"
    assert not cleaned.get("auto_notes")

    laydown = Laydown(
        scenario="未知角色",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_mech",
                side="red",
                domain="ground",
                role="mech_walker",
                count=1,
                equipment=["comm"],
                route=[Waypoint(lat=34.0, lon=119.0)],
            ),
            PlatformSpec(
                name="blue_command_post",
                side="blue",
                domain="ground",
                role="command_post",
                count=1,
                equipment=["comm"],
                route=[Waypoint(lat=34.2, lon=119.0)],
            ),
        ],
    )
    run_pipeline(laydown, _spec(requirement))
    red = next(platform for platform in laydown.platforms if platform.name == "red_mech")
    assert red.role in {"default_ground_static", "default_ground_mobile"}
    assert laydown.default_fallbacks
    assert any("mech_walker" in reason for reason in laydown.default_fallbacks)
    assert any("默认角色" in note for note in laydown.auto_notes)


G98_REQUIREMENT = (
    "红方 2 架战斗机在 30 度北 120 度东空域；"
    "蓝方 1 架预警机在正东方向 80 公里；"
    "绿方 1 架电子战飞机在正北方向 60 公里，仿真 240 秒"
)


def _g98_base(*, mode: str) -> Laydown:
    """复现 g98 失败现场。

    Args:
        mode: `hallucinated` = 模型自造绿方 lat=30.3、无 relative；
            `mis_anchored` = 模型把绿方 relative 挂到 blue_awacs 65°/80 km。
    """
    red = PlatformSpec(
        name="red_fighter",
        side="red",
        domain="air",
        role="fighter",
        count=2,
        spacing_km=1.0,
        spacing_bearing_deg=90.0,
        route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0)],
    )
    blue = PlatformSpec(
        name="blue_awacs",
        side="blue",
        domain="air",
        role="awacs",
        route=[Waypoint(lat=29.997, lon=120.83, alt_m=9000.0, speed_kts=400.0)],
    )
    if mode == "hallucinated":
        # 正北 60 km 应为 30.54N，模型自造近似坐标 30.3N
        green = PlatformSpec(
            name="green_ew_aircraft",
            side="green",
            domain="air",
            role="ew_aircraft",
            route=[Waypoint(lat=30.3, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
        )
    else:
        green = PlatformSpec(
            name="green_ew_aircraft",
            side="green",
            domain="air",
            role="ew_aircraft",
            relative=RelativePlacement(
                anchor="blue_awacs", bearing_deg=65.0, distance_km=80.0
            ),
        )
    return Laydown(
        scenario="三阵营相对混编",
        duration_sec=240.0,
        platforms=[red, blue, green],
    )


def _check_ok(spec, laydown: Laydown, name: str) -> bool:
    from afsim_lg.acceptance import geometry_checks

    checks = geometry_checks._geometry_checks(
        spec, laydown, geometry_rules.resolve_routes(laydown)
    )
    matched = [item for item in checks if item.get("name") == name]
    assert matched, f"缺少检查项 {name}"
    return bool(matched[0]["ok"])


def _assert_g98_geometry(requirement: str, laydown: Laydown) -> dict:
    spec = _spec(requirement)
    routes = geometry_rules.resolve_routes(laydown)
    red_pt = routes["red_fighter"][0]
    blue_pt = routes["blue_awacs"][0]
    green_pt = routes["green_ew_aircraft"][0]
    assert red_pt.lat == pytest.approx(30.0, abs=0.05)
    assert red_pt.lon == pytest.approx(120.0, abs=0.05)
    blue_distance = geometry_rules._point_distance(
        red_pt.lat, red_pt.lon, blue_pt.lat, blue_pt.lon
    )
    blue_bearing = geometry_rules._point_bearing(
        red_pt.lat, red_pt.lon, blue_pt.lat, blue_pt.lon
    )
    green_distance = geometry_rules._point_distance(
        red_pt.lat, red_pt.lon, green_pt.lat, green_pt.lon
    )
    green_bearing = geometry_rules._point_bearing(
        red_pt.lat, red_pt.lon, green_pt.lat, green_pt.lon
    )
    assert blue_distance == pytest.approx(80.0, abs=0.5)
    assert geometry_rules._angle_diff(blue_bearing, 90.0) <= 1.0
    assert green_distance == pytest.approx(60.0, abs=0.5)
    assert geometry_rules._angle_diff(green_bearing, 0.0) <= 1.0
    green_platform = next(
        item for item in laydown.platforms if item.name == "green_ew_aircraft"
    )
    blue_platform = next(
        item for item in laydown.platforms if item.name == "blue_awacs"
    )
    # 绿方不得锚到蓝方：要么改为锚回主锚点 red_fighter，要么直接按航路落位
    if green_platform.relative is not None:
        assert green_platform.relative.anchor == "red_fighter"
    if blue_platform.relative is not None:
        assert blue_platform.relative.anchor == "red_fighter"
    assert blue_platform.relative is None or blue_platform.relative.anchor == "red_fighter"
    assert _check_ok(spec, laydown, "需求间距")
    assert _check_ok(spec, laydown, "需求方位")
    assert _check_ok(spec, laydown, "初始间距")
    return routes


def test_g98_hallucinated_green_coordinates_are_anchored_to_primary_anchor():
    """复现①：绿方模型自造 lat=30.3 且无 relative，按 0°/60 km 锚回红方。"""
    requirement = G98_REQUIREMENT
    laydown = _g98_base(mode="hallucinated")
    geometry_rules._apply_requirement_geometry_spec(laydown, _spec(requirement))
    geometry_rules._avoid_formation_overlap_spec(laydown, _spec(requirement))
    _assert_g98_geometry(requirement, laydown)
    assert not any("队形展开后" in note for note in laydown.auto_notes)
    assert any(
        "green_ew_aircraft" in note and "red_fighter" in note
        for note in laydown.auto_notes
    )


def test_g98_green_relative_mis_anchored_to_blue_is_rewritten_to_primary_anchor():
    """复现②：模型把绿方挂到 blue_awacs 65°/80 km，也必须改锚回红方 0°/60 km。"""
    requirement = G98_REQUIREMENT
    laydown = _g98_base(mode="mis_anchored")
    geometry_rules._apply_requirement_geometry_spec(laydown, _spec(requirement))
    geometry_rules._avoid_formation_overlap_spec(laydown, _spec(requirement))
    _assert_g98_geometry(requirement, laydown)
    assert not any("队形展开后" in note for note in laydown.auto_notes)


def test_g98_avoid_formation_overlap_does_not_push_placed_sides():
    """三条关系已分别落位（蓝 90°/80 km、绿 0°/60 km）后，防重叠不应二次推歪任何一方。"""
    requirement = G98_REQUIREMENT
    spec = _spec(requirement)
    laydown = _g98_base(mode="hallucinated")
    geometry_rules._apply_requirement_geometry_spec(laydown, spec)
    before = {
        name: (route[0].lat, route[0].lon)
        for name, route in geometry_rules.resolve_routes(laydown).items()
    }
    geometry_rules._avoid_formation_overlap_spec(laydown, spec)
    after = {
        name: (route[0].lat, route[0].lon)
        for name, route in geometry_rules.resolve_routes(laydown).items()
    }
    assert after == before
    assert not any("队形展开后" in note for note in laydown.auto_notes)


def test_g98_legacy_and_spec_geometry_parity():
    """legacy 与 Spec 版在 g98 三方需求上输出完全一致（含防重叠 pass）。"""
    requirement = G98_REQUIREMENT
    spec = _spec(requirement)
    for mode in ("hallucinated", "mis_anchored"):
        legacy = _g98_base(mode=mode)
        actual = _g98_base(mode=mode)
        geometry_rules._apply_requirement_geometry(legacy, requirement)
        geometry_rules._apply_requirement_geometry_spec(actual, spec)
        assert actual.model_dump() == legacy.model_dump(), mode
        geometry_rules._avoid_formation_overlap(legacy, requirement)
        geometry_rules._avoid_formation_overlap_spec(actual, spec)
        assert actual.model_dump() == legacy.model_dump(), mode
        _assert_g98_geometry(requirement, actual)


def test_g98_guard_two_side_relative_unchanged():
    """守卫：两阵营单条相对关系行为与改前一致（不触发三方从属落位分支）。"""
    requirement = "红方 1 架空警-500 在 30 度北 120 度东；蓝方 2 架 F-15 在正北方向 150 公里，仿真 300 秒"
    spec = _spec(requirement)
    laydown = Laydown(
        scenario="两方",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_awacs",
                side="red",
                domain="air",
                role="awacs",
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=9000.0, speed_kts=400.0)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=2,
                spacing_km=2.0,
                spacing_bearing_deg=90.0,
                route=[Waypoint(lat=31.0, lon=120.5, alt_m=8000.0, speed_kts=450.0)],
            ),
        ],
    )
    geometry_rules._apply_requirement_geometry_spec(laydown, spec)
    routes = geometry_rules.resolve_routes(laydown)
    red_pt = routes["red_awacs"][0]
    blue_pt = routes["blue_fighter"][0]
    assert red_pt.lat == pytest.approx(30.0, abs=0.01)
    assert red_pt.lon == pytest.approx(120.0, abs=0.01)
    distance = geometry_rules._point_distance(
        red_pt.lat, red_pt.lon, blue_pt.lat, blue_pt.lon
    )
    bearing = geometry_rules._point_bearing(
        red_pt.lat, red_pt.lon, blue_pt.lat, blue_pt.lon
    )
    assert distance == pytest.approx(150.0, abs=0.5)
    assert geometry_rules._angle_diff(bearing, 0.0) <= 1.0
    assert _check_ok(spec, laydown, "需求间距")
    assert _check_ok(spec, laydown, "需求方位")


G155_REQUIREMENT = (
    "红方 1 个防空指挥所、1 部预警雷达、2 个防空营、2 部搜索雷达、2 部跟踪雷达、"
    "2 个防空导弹发射器在 34.0 度北 119.0 度东部署；蓝方 2 架无人机来袭；仿真 900 秒"
)
G155_EXPLICIT_REQUIREMENT = (
    "红方 1 个指挥所、1 个防空阵地、1 个防空指挥所、1 部预警雷达、2 个防空营、"
    "2 部搜索雷达、2 部跟踪雷达、2 个防空导弹发射器在 34.0 度北 119.0 度东部署；"
    "蓝方 2 架无人机来袭；仿真 900 秒"
)
IADS_CLEANUP_NOTE = "IADS 链清理 red 方需求未声明的杂散平台（防空指挥所/防空阵地同义角色）"


def _g155_model_laydown(*, sam_site_count: int = 2, battalion_count: int = 2) -> Laydown:
    """复现 g155 失败现场：模型在官方 IADS 节点外多拆出指挥所与防空阵地。"""
    point = [Waypoint(lat=34.0, lon=119.0)]
    platforms = [
        PlatformSpec(
            name="red_command_post",
            side="red",
            domain="ground",
            role="command_post",
            count=1,
            equipment=["comm", "radar"],
            route=[item.model_copy() for item in point],
        ),
        PlatformSpec(
            name="red_ew_radar",
            side="red",
            domain="ground",
            role="ew_radar",
            count=1,
            equipment=["radar", "comm"],
            route=[item.model_copy() for item in point],
        ),
    ]
    if battalion_count > 1:
        platforms.append(
            PlatformSpec(
                name="red_sam_battalion",
                side="red",
                domain="ground",
                role="sam_battalion",
                count=battalion_count,
                route=[item.model_copy() for item in point],
            )
        )
        platforms.append(
            PlatformSpec(
                name="red_acq_radar",
                side="red",
                domain="ground",
                role="acq_radar",
                count=battalion_count,
                route=[item.model_copy() for item in point],
            )
        )
        platforms.append(
            PlatformSpec(
                name="red_ttr",
                side="red",
                domain="ground",
                role="ttr",
                count=battalion_count,
                route=[item.model_copy() for item in point],
            )
        )
        platforms.append(
            PlatformSpec(
                name="red_sam_launcher",
                side="red",
                domain="ground",
                role="sam_launcher",
                count=battalion_count,
                route=[item.model_copy() for item in point],
            )
        )
    else:
        for name, role in (
            ("red_sam_battalion", "sam_battalion"),
            ("red_acq_radar", "acq_radar"),
            ("red_ttr", "ttr"),
            ("red_sam_launcher", "sam_launcher"),
        ):
            platforms.append(
                PlatformSpec(
                    name=name,
                    side="red",
                    domain="ground",
                    role=role,
                    count=1,
                    route=[item.model_copy() for item in point],
                )
            )
    platforms.append(
        PlatformSpec(
            name="red_sam_site",
            side="red",
            domain="ground",
            role="sam_site",
            count=sam_site_count,
            equipment=["sam", "radar", "comm"],
            route=[item.model_copy() for item in point],
        )
    )
    platforms.append(
        PlatformSpec(
            name="blue_uav",
            side="blue",
            domain="air",
            role="uav",
            count=2,
            route=[Waypoint(lat=34.6, lon=119.0, alt_m=10668.0, speed_kts=460.0)],
        )
    )
    return Laydown(
        scenario="IADS 双营杂散清理",
        duration_sec=900.0,
        platforms=platforms,
        auto_notes=[
            "red_command_post 角色为指挥所，补齐 comm",
            "red_sam_site_1 按需求坐标 34N/119E 落位",
            "red_sam_site_2 按需求坐标 34N/119E 落位",
        ],
    )


def _all_instance_names(laydown: Laydown) -> set[str]:
    return {
        inst for platform in laydown.platforms for inst in platform_instance_names(platform)
    }


def test_g155_dual_iads_cleans_undeclared_command_post_and_sam_site_and_is_idempotent():
    requirement = G155_REQUIREMENT
    spec = _spec(requirement)
    laydown = _g155_model_laydown()
    run_pipeline(laydown, spec)

    names = [platform.name for platform in laydown.platforms]
    assert not any("command_post" in name for name in names)
    assert not any("sam_site" in name for name in names)
    instances = _all_instance_names(laydown)
    assert not any("command_post" in name or "sam_site" in name for name in instances)
    total_instances = sum(
        len(platform_instance_names(platform)) for platform in laydown.platforms
    )
    assert total_instances == 12
    # 官方双营节点完整保留
    red_roles = {}
    for platform in laydown.platforms:
        if platform.side == "red":
            red_roles.setdefault(platform.role, []).append(platform)
    assert len(red_roles["iads_cmdr"]) == 1
    assert len(red_roles["ew_radar"]) == 1
    assert len(red_roles["sam_battalion"]) == 2
    assert len(red_roles["acq_radar"]) == 2
    assert len(red_roles["ttr"]) == 2
    assert len(red_roles["sam_launcher"]) == 2
    assert "sam_site" not in red_roles and "command_post" not in red_roles

    # 相关 auto_notes 同步清理，并留一条不含平台名的汇总说明
    assert not any(
        "red_command_post" in note
        or "red_sam_site" in note
        or "sam_site" in note
        for note in laydown.auto_notes
    )
    assert laydown.auto_notes.count(IADS_CLEANUP_NOTE) == 1
    # derived 组/网络/任务不悬挂已删平台
    mission = next(item for item in laydown.missions if item.name == "red_iads_intercept")
    assert mission.executors and set(mission.executors) <= instances
    chain = mission.iads
    assert chain is not None
    for ref in (
        chain.commander,
        chain.battalion,
        chain.early_warning_radar,
        chain.acquisition_radar,
        chain.tracking_radar,
        chain.launcher,
        chain.target,
    ):
        assert ref in instances
    for group in laydown.groups:
        assert set(group.members) <= instances
    for network in laydown.networks:
        assert set(network.members) <= instances

    # 二次 run_pipeline 严格幂等（不重复追加说明、不丢说明）
    again = laydown.model_copy(deep=True)
    run_pipeline(again, spec)
    assert again.model_dump() == laydown.model_dump()
    assert again.auto_notes.count(IADS_CLEANUP_NOTE) == 1


def test_g155_explicitly_declared_command_post_and_sam_site_are_kept():
    """守卫：需求原文与 spec.units 显式要求指挥所/防空阵地时不得误清。"""
    requirement = G155_EXPLICIT_REQUIREMENT
    spec = _spec(requirement)
    declared = {(unit.side, unit.role_key) for unit in spec.units}
    assert ("red", "command_post") in declared and ("red", "sam_site") in declared
    laydown = _g155_model_laydown()
    run_pipeline(laydown, spec)
    names = [platform.name for platform in laydown.platforms]
    assert "red_command_post" in names
    assert "red_sam_site" in names
    assert IADS_CLEANUP_NOTE not in laydown.auto_notes
    again = laydown.model_copy(deep=True)
    run_pipeline(again, spec)
    assert again.model_dump() == laydown.model_dump()


def test_g155_single_chain_also_cleans_undeclared_command_post_and_sam_site():
    requirement = (
        "红方 1 个防空指挥所、1 部预警雷达、1 个防空营、1 部搜索雷达、1 部跟踪雷达、"
        "1 个防空导弹发射器在 34 度北 119 度东部署；蓝方 1 架无人机来袭；仿真 600 秒"
    )
    spec = _spec(requirement)
    laydown = _g155_model_laydown(sam_site_count=1, battalion_count=1)
    run_pipeline(laydown, spec)
    names = [platform.name for platform in laydown.platforms]
    assert not any("command_post" in name for name in names)
    assert not any("sam_site" in name for name in names)
    total_instances = sum(
        len(platform_instance_names(platform)) for platform in laydown.platforms
    )
    assert total_instances == 7
    assert not any("sam_site" in note or "command_post" in note for note in laydown.auto_notes)
    assert laydown.auto_notes.count(IADS_CLEANUP_NOTE) == 1
    again = laydown.model_copy(deep=True)
    run_pipeline(again, spec)
    assert again.model_dump() == laydown.model_dump()