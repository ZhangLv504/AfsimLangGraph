"""切片 B-3：显式混编营 MVP（抽取/链接/块布势/跨平台指挥链验收）。"""

from __future__ import annotations

import pytest

from afsim_lg.acceptance.requirement_checks import _mixed_organization_checks
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.build_ir.common import resolve_routes
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.layout import iter_instance_points
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import FormationSlot, Laydown, PlatformSpec, Waypoint

EXPLICIT = "红方 1 个合成营下辖 2 个坦克连和 1 个机步连，每连 3 辆，在 34 度北 119 度东，仿真 300 秒"
BARE = "红方 1 个合成营在 34.1 度北 119.5 度东集结，仿真 600 秒"
BRIGADE = "红方 1 个合成旅下辖 3 个合成营，每连 3 辆，在 34 度北 119 度东，仿真 300 秒"
EQUIPMENT_TOTAL = "红方 1 个合成营在 34.1 度北 119.5 度东集结，下辖 3 个连，装备主战坦克 31 辆、步战车 30 辆，仿真 600 秒"


def _run(text: str, platforms: list[PlatformSpec]) -> tuple[Laydown, object]:
    spec, _ = extract_requirement_spec(text)
    laydown = Laydown(scenario="mixed-test", duration_sec=300, platforms=platforms)
    run_pipeline(laydown, spec)
    return laydown, spec


def _mixed_platforms() -> list[PlatformSpec]:
    return [
        PlatformSpec(name="red_tank", side="red", domain="ground", role="tank", count=2,
                     route=[Waypoint(lat=34.0, lon=119.0)]),
        PlatformSpec(name="red_ifv", side="red", domain="ground", role="ifv", count=1,
                     route=[Waypoint(lat=34.0, lon=119.0)]),
        PlatformSpec(name="red_battalion", side="red", domain="ground", role="battalion", count=1,
                     route=[Waypoint(lat=34.0, lon=119.0)]),
    ]


def test_extract_explicit_mixed_groups_and_soft_tail():
    """显式分连抽取连组；裸合成营/合成旅/装备总数式无显式计划并仍软拦。"""
    spec, _ = extract_requirement_spec(EXPLICIT)
    mixed = [fact for fact in spec.organization if fact.mixed]
    assert len(mixed) == 1
    fact = mixed[0]
    assert fact.companies == 3 and fact.per_company == 3
    assert [(g.branch, g.role_key, g.companies) for g in fact.company_groups] == [
        ("坦克", "tank", 2),
        ("机步", "ifv", 1),
    ]
    assert scan(spec).items == ()

    for text in (BARE, BRIGADE, EQUIPMENT_TOTAL):
        spec, _ = extract_requirement_spec(text)
        org_flags = [item for item in scan(spec).items if item.category == "organization"]
        assert org_flags and org_flags[0].status == "unsupported", text
        assert all(not fact.company_groups for fact in spec.organization if fact.mixed), text


def test_pipeline_links_parent_and_cleans_shell():
    """首组为营长车声明、子组挂父链、空壳占位清理、计数按连乘积。"""
    laydown, _spec = _run(EXPLICIT, _mixed_platforms())
    by_name = {platform.name: platform for platform in laydown.platforms}
    assert "red_battalion" not in by_name  # battalion 空壳已清理
    tank, ifv = by_name["red_tank"], by_name["red_ifv"]
    assert (tank.count, tank.org_companies, tank.org_per_unit) == (6, 2, 3)
    assert (ifv.count, ifv.org_companies, ifv.org_per_unit) == (3, 1, 3)
    assert getattr(tank, "org_parent_platform", None) is None
    assert ifv.org_parent_platform == "red_tank"
    assert tank.count == tank.org_companies * tank.org_per_unit


def test_render_chain_and_battalion_group():
    """渲染：步战连长车报营长车、单一营级组；蓝图同链。"""
    laydown, _spec = _run(EXPLICIT, _mixed_platforms())
    text = render(laydown)["main.txt"]
    assert "platform red_ifv_1 " in text
    ifv_block = text[text.index("platform red_ifv_1 ") :]
    ifv_block = ifv_block[: ifv_block.index("end_platform")]
    assert "command_chain ARMY red_tank_1" in ifv_block
    tank1_block = text[text.index("platform red_tank_1 ") :]
    tank1_block = tank1_block[: tank1_block.index("end_platform")]
    assert "command_chain ARMY SELF" in tank1_block

    groups = [group for group in laydown.groups if group.source == "derived"]
    battalion_groups = [g for g in groups if "red_ifv_1" in g.members]
    assert len(battalion_groups) == 1
    assert battalion_groups[0].name == "red_tank_group"
    assert battalion_groups[0].leader == "red_tank_1"
    assert len(battalion_groups[0].members) == 9

    from afsim_lg.blueprint.compose import render_blueprint

    bp_text = "\n".join(render_blueprint(laydown).values())
    assert "command_chain ARMY red_tank_1" in bp_text


def test_battalion_block_layout_no_overlap_unified_heading():
    """跨声明块布势：9 槽位互不重合、统一航向、锚点居中紧凑。"""
    laydown, _spec = _run(EXPLICIT, _mixed_platforms())
    by_name = {platform.name: platform for platform in laydown.platforms}
    for platform in by_name.values():
        assert platform.layout is not None and platform.layout.shape == "grid"
    headings = {platform.layout.heading_deg for platform in by_name.values()}
    assert len(headings) == 1  # 全营统一参考航向锁定

    points = iter_instance_points(laydown, resolve_routes(laydown))
    coords = [(lat, lon) for _side, _name, lat, lon in points]
    assert len(coords) == 9
    assert len(set(coords)) == 9  # 零重合


def test_mixed_acceptance_pass_and_tamper_failures():
    """验收：正常态通过；断链/多波次/压叠三类篡改逐项失败并点名。"""
    laydown, spec = _run(EXPLICIT, _mixed_platforms())
    checks = _mixed_organization_checks(spec, laydown)
    assert checks and checks[0]["ok"] is True, checks

    by_name = {platform.name: platform for platform in laydown.platforms}
    by_name["red_ifv"].org_parent_platform = None
    broken = _mixed_organization_checks(spec, laydown)
    assert broken[0]["ok"] is False and "red_ifv" in broken[0]["detail"]

    laydown, spec = _run(EXPLICIT, _mixed_platforms())
    by_name = {platform.name: platform for platform in laydown.platforms}
    by_name["red_ifv"].wave_count = 2
    waved = _mixed_organization_checks(spec, laydown)
    assert waved[0]["ok"] is False and "多波次" in waved[0]["detail"]

    laydown, spec = _run(EXPLICIT, _mixed_platforms())
    by_name = {platform.name: platform for platform in laydown.platforms}
    by_name["red_ifv"].formation_slots = [
        FormationSlot(forward_m=slot.forward_m, right_m=slot.right_m)
        for slot in by_name["red_tank"].formation_slots[:3]
    ]
    overlapped = _mixed_organization_checks(spec, laydown)
    assert overlapped[0]["ok"] is False and "重合" in overlapped[0]["detail"]


def test_bare_mixed_still_soft_and_no_parent_link():
    """裸合成营不产生父子链接（软拦口径保持）。"""
    spec, _ = extract_requirement_spec(BARE)
    laydown = Laydown(
        scenario="bare",
        duration_sec=600,
        platforms=[
            PlatformSpec(name="red_tank", side="red", domain="ground", role="tank", count=6,
                         route=[Waypoint(lat=34.1, lon=119.5)])
        ],
    )
    run_pipeline(laydown, spec)
    assert getattr(laydown.platforms[0], "org_parent_platform", None) is None
    assert _mixed_organization_checks(spec, laydown) == []


def test_cross_side_battalion_shell_retained():
    """清理空壳只限本方声明：蓝方 battalion 占位不被红方混编营误删（B-3.1）。"""
    platforms = _mixed_platforms() + [
        PlatformSpec(name="blue_battalion", side="blue", domain="ground", role="battalion", count=1,
                     route=[Waypoint(lat=34.0, lon=120.0)])
    ]
    laydown, _spec = _run(EXPLICIT, platforms)
    names = {platform.name for platform in laydown.platforms}
    assert "blue_battalion" in names
    assert "red_battalion" not in names


DUAL_SIDE = (
    "红方 1 个合成营下辖 2 个坦克连和 1 个机步连，每连 3 辆，在 34 度北 119 度东；"
    "蓝方 1 个装甲营下辖 3 个坦克连，每连 3 辆，在 34 度北 120 度东，仿真 300 秒"
)


def test_dual_side_mixed_and_single_battalion_coexist():
    """同需求另一方单兵种营不被混编覆盖误删：事实与链接双保留（B-3.1）。"""
    spec, _ = extract_requirement_spec(DUAL_SIDE)
    mixed = [fact for fact in spec.organization if fact.mixed]
    singles = [fact for fact in spec.organization if not fact.mixed]
    assert len(mixed) == 1 and mixed[0].company_groups
    assert any(
        fact.side == "blue" and fact.role_key == "tank" and fact.battalions == 1
        for fact in singles
    ), [(f.side, f.role_key, f.battalions) for f in singles]
    # 能力扫描也不得把蓝方单兵种营误报为组织软拦
    assert [item for item in scan(spec).items if item.category == "organization"] == []

    laydown, _spec = _run(
        DUAL_SIDE,
        _mixed_platforms()[:2]
        + [
            PlatformSpec(name="blue_tank", side="blue", domain="ground", role="tank", count=3,
                         route=[Waypoint(lat=34.0, lon=120.0)])
        ],
    )
    by_name = {platform.name: platform for platform in laydown.platforms}
    assert by_name["red_ifv"].org_parent_platform == "red_tank"
    assert by_name["blue_tank"].count == 9
    assert by_name["blue_tank"].org_companies == 3
    assert getattr(by_name["blue_tank"], "org_parent_platform", None) is None


def test_mixed_relative_anchor_synced_to_children():
    """首组带 relative 时子声明同步相对定位（同锚点展开，B-3.1）。"""
    from afsim_lg.laydown.schema import RelativePlacement

    laydown, _spec = _run(
        EXPLICIT,
        [
            PlatformSpec(name="blue_anchor", side="blue", domain="ground", role="tank", count=1,
                         route=[Waypoint(lat=34.0, lon=121.0)]),
            PlatformSpec(
                name="red_tank", side="red", domain="ground", role="tank", count=2,
                relative=RelativePlacement(anchor="blue_anchor", bearing_deg=90.0, distance_km=10.0),
                route=[Waypoint(lat=34.0, lon=119.5)],
            ),
            PlatformSpec(name="red_ifv", side="red", domain="ground", role="ifv", count=1,
                         route=[Waypoint(lat=34.0, lon=119.0)]),
        ],
    )
    by_name = {platform.name: platform for platform in laydown.platforms}
    assert by_name["red_ifv"].relative is not None
    assert by_name["red_ifv"].relative.anchor == "blue_anchor"
    assert by_name["red_ifv"].relative.bearing_deg == pytest.approx(90.0)
    assert by_name["red_ifv"].relative.distance_km == pytest.approx(10.0)
    tank_first = by_name["red_tank"].route[0]
    ifv_first = by_name["red_ifv"].route[0]
    assert (ifv_first.lat, ifv_first.lon) == (tank_first.lat, tank_first.lon)
    assert any("相对锚点同步" in note for note in laydown.auto_notes)
