"""阶段47 R9-IADS-P3-2：双防空营生产接入（P0 Case3b 委派模板）。"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from afsim_lg.afsim.evt import EvtSummary, parse_evt
from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.acceptance.iads_checks import evaluate_iads_chain
from afsim_lg.blueprint.compose import render_blueprint
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

ROOT = Path(__file__).resolve().parents[1]
REQ_DUAL = (
    "红方 1 个防空指挥所、1 部预警雷达、2 个防空营、2 部搜索雷达、2 部跟踪雷达、"
    "2 个防空导弹发射器在 34.0 度北 119.0 度东部署；"
    "蓝方 2 架无人机分别从正北、正南 150 公里外来袭；仿真 900 秒。"
)
REQ_DUAL_SPLIT = REQ_DUAL
G140_REQ = (
    "红方 2 个防空营、1 个防空指挥所、1 部预警雷达、1 部搜索雷达、1 部跟踪雷达、"
    "1 个防空导弹发射器在 34 度北 119 度东部署；蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒"
)


def _build(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == "", error
    laydown = Laydown(platforms=[])
    run_pipeline(laydown, spec)
    return spec, laydown


def _chain(laydown: Laydown):
    return next(m.iads for m in laydown.missions if m.iads is not None)


def _platform(laydown: Laydown, name: str) -> PlatformSpec:
    return next(p for p in laydown.platforms if p.name == name)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


def _assert_statics_ok(files: dict[str, str]) -> None:
    errors = (
        check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_instance_components(files)
    )
    assert errors == [], errors


def _checks_by_name(checks: list[dict]) -> dict[str, dict]:
    return {check["name"]: check for check in checks}


# ---------------------------------------------------------------------------
# Spec 与能力边界
# ---------------------------------------------------------------------------


def test_extract_and_capability_allow_dual_battalion():
    spec, _laydown = _build(REQ_DUAL)
    fact = spec.iads[0]
    assert fact.side == "red"
    assert fact.commander == 1
    assert fact.early_warning_radars == 1
    assert fact.battalions == 2
    assert fact.acquisition_radars == 2
    assert fact.tracking_radars == 2
    assert fact.launchers == 2
    assert fact.targets == 2
    assert fact.dual_battalion is True
    assert fact.complete is True
    report = scan(spec)
    assert report.items == (), report.items
    assert spec.residual == []


def test_capability_keeps_g140_and_boundaries_soft_blocked():
    spec_g140, error = extract_requirement_spec(G140_REQ)
    assert error == ""
    items = scan(spec_g140).items
    assert any(item.status == "unsupported" and item.category == "iads_multi" for item in items)

    three = (
        "红方 1 个防空指挥所、1 部预警雷达、3 个防空营、3 部搜索雷达、3 部跟踪雷达、"
        "3 个防空导弹发射器在 34.0 度北 119.0 度东部署；蓝方 2 架无人机来袭；仿真 900 秒"
    )
    spec_three, _ = extract_requirement_spec(three)
    assert any(item.category == "iads_multi" for item in scan(spec_three).soft)

    one_target = (
        "红方 1 个防空指挥所、1 部预警雷达、2 个防空营、2 部搜索雷达、2 部跟踪雷达、"
        "2 个防空导弹发射器在 34.0 度北 119.0 度东部署；蓝方 1 架无人机来袭；仿真 900 秒"
    )
    spec_one, _ = extract_requirement_spec(one_target)
    spec_one_flags = scan(spec_one).soft
    assert any(item.category == "iads_multi" for item in spec_one_flags)
    assert "2 架敌方 UCAV 目标" in next(
        item.reason for item in spec_one_flags if item.category == "iads_multi"
    )

    three_targets = one_target.replace("1 架无人机", "3 架无人机").replace("2 个防空营", "2 个防空营")
    spec_three_targets, _ = extract_requirement_spec(three_targets)
    assert any(item.category == "iads_multi" for item in scan(spec_three_targets).soft)

    two_cmdrs = one_target.replace("1 个防空指挥所", "2 个防空指挥所").replace(
        "1 架无人机", "2 架无人机"
    )
    spec_two_cmdrs, _ = extract_requirement_spec(two_cmdrs)
    assert any(item.category == "iads_multi" for item in scan(spec_two_cmdrs).soft)


# ---------------------------------------------------------------------------
# 归一化、拆分与幂等
# ---------------------------------------------------------------------------


def test_pipeline_dual_battalion_structure_and_idempotent():
    spec, laydown = _build(REQ_DUAL)
    roles = {}
    for platform in laydown.platforms:
        roles.setdefault(platform.role, []).append(platform)
    assert len(roles["iads_cmdr"]) == 1
    assert len(roles["ew_radar"]) == 1
    for role in ("sam_battalion", "acq_radar", "ttr", "sam_launcher"):
        assert [p.name for p in roles[role]] == [f"red_{role}", f"red_{role}_2"]
        assert all(p.count == 1 for p in roles[role])
        assert roles[role][0].route[0].lat == pytest.approx(34.4)
        assert roles[role][1].route[0].lat == pytest.approx(33.6)
        assert roles[role][0].route[0].lon == pytest.approx(119.0)
    assert roles["iads_cmdr"][0].route[0].lat == pytest.approx(34.0)
    assert roles["ew_radar"][0].route[0].lat == pytest.approx(34.0)
    # 模型若给单个 count=2 声明，角色数量汇总仍为 2
    assert sum(p.count for p in roles["sam_battalion"]) == 2
    assert sum(p.count for p in roles["sam_launcher"]) == 2

    target1 = _platform(laydown, "blue_ucav")
    target2 = _platform(laydown, "blue_ucav_2")
    assert target1.count == target2.count == 1
    assert target1.route[0].alt_m == 10668.0
    assert target1.route[0].speed_kts == 460.0
    # 北营正北 150 km、南营正南 150 km
    assert _distance_km(
        roles["sam_launcher"][0].route[0].lat,
        roles["sam_launcher"][0].route[0].lon,
        target1.route[0].lat,
        target1.route[0].lon,
    ) == pytest.approx(150.0, abs=0.5)
    assert target1.route[0].lat > roles["sam_launcher"][0].route[0].lat
    assert _distance_km(
        roles["sam_launcher"][1].route[0].lat,
        roles["sam_launcher"][1].route[0].lon,
        target2.route[0].lat,
        target2.route[0].lon,
    ) == pytest.approx(150.0, abs=0.5)
    assert target2.route[0].lat < roles["sam_launcher"][1].route[0].lat

    chain = _chain(laydown)
    assert chain.target == "blue_ucav"
    assert chain.bm_target_kind == "any"
    assert chain.weapon_quantity == 8
    assert roles["sam_launcher"][0].weapon_quantity == 8
    assert roles["sam_launcher"][1].weapon_quantity == 8
    assert len(chain.battalions) == 1
    second = chain.battalions[0]
    assert second.battalion == "red_sam_battalion_2"
    assert second.target == "blue_ucav_2"
    assert second.target_bearing_deg == 180.0
    assert second.target_distance_km == 150.0
    assert {group.name for group in laydown.groups} == {
        "red_iads_c2",
        "red_iads_battalion",
        "red_iads_battalion_2",
    }
    assert {network.name for network in laydown.networks} == {
        "red_iads_c2_net",
        "red_iads_battalion_net",
        "red_iads_battalion_net_2",
    }
    mission = next(m for m in laydown.missions if m.iads is not None)
    assert mission.executors == ["red_sam_launcher", "red_sam_launcher_2"]

    snapshot = laydown.model_dump()
    run_pipeline(laydown, spec)
    assert laydown.model_dump() == snapshot


def test_pipeline_splits_model_count2_declarations_and_is_idempotent():
    spec, error = extract_requirement_spec(REQ_DUAL_SPLIT)
    assert error == ""
    point = [Waypoint(lat=34.0, lon=119.0)]
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_iads_cmdr", side="red", role="iads_cmdr", domain="ground", count=1, route=list(point)),
            PlatformSpec(name="red_ew_radar", side="red", role="ew_radar", domain="ground", count=1, route=list(point)),
            PlatformSpec(name="red_sam_battalion", side="red", role="sam_battalion", domain="ground", count=2, route=list(point)),
            PlatformSpec(name="red_acq_radar", side="red", role="acq_radar", domain="ground", count=2, route=list(point)),
            PlatformSpec(name="red_ttr", side="red", role="ttr", domain="ground", count=2, route=list(point)),
            PlatformSpec(name="red_sam_launcher", side="red", role="sam_launcher", domain="ground", count=2, route=list(point)),
            PlatformSpec(
                name="blue_uav",
                side="blue",
                role="uav",
                domain="air",
                count=2,
                route=[Waypoint(lat=34.0, lon=121.0, alt_m=10668.0, speed_kts=460.0)],
            ),
        ]
    )
    run_pipeline(laydown, spec)
    by_role: dict[str, list[PlatformSpec]] = {}
    for platform in laydown.platforms:
        by_role.setdefault(platform.role, []).append(platform)
    for role in ("sam_battalion", "acq_radar", "ttr", "sam_launcher"):
        assert [p.name for p in by_role[role]] == [f"red_{role}", f"red_{role}_2"]
        assert all(p.count == 1 for p in by_role[role])
    assert [p.name for p in by_role["uav"]] == ["blue_uav", "blue_uav_2"]
    assert all(p.count == 1 for p in by_role["uav"])
    assert sum(p.count for p in by_role["uav"]) == 2
    # 两个目标各自独立航路（北/南）
    first, second = by_role["uav"]
    assert first.route[0].lat > 34.0
    assert second.route[0].lat < 34.0
    snapshot = laydown.model_dump()
    run_pipeline(laydown, spec)
    assert laydown.model_dump() == snapshot


# ---------------------------------------------------------------------------
# IR / 双格式
# ---------------------------------------------------------------------------


def _assert_dual_render_text(text: str, globals_text: str | None = None) -> None:
    assert "platform_type RED_SAM_BATTALION_BM WSF_PLATFORM" in text
    assert "commit_authority false" in text
    assert "shot_doctrine Shoot-1" in text
    assert "         pk 0" in text
    assert 'target_pref priority 1 "Any" "Any" all all_alt 0.7 1 1 0' in text
    assert "platform red_sam_battalion RED_SAM_BATTALION_BM" in text
    assert "   commander red_iads_cmdr\n   command_chain ARMY red_iads_cmdr" in text
    assert "platform red_sam_battalion_2 RED_SAM_BATTALION_BM" in text
    assert "platform red_acq_radar_2 RED_ACQ_RADAR" in text
    assert "   commander red_sam_battalion_2\n   command_chain ARMY red_sam_battalion_2" in text
    assert "platform blue_ucav UCAV" in text
    assert "platform blue_ucav_2 UCAV" in text
    # 独立营内子网靠 <local:master>/<local:slave> 自动隔离
    assert "network_name <local:master>" in text
    assert "network_name <local:slave>" in text
    launcher_blocks = text.count("quantity 8")
    assert launcher_blocks >= (1 if globals_text is not None else 2)
    if globals_text is not None:
        assert "weapon IADS_SAM_WEAPON WSF_EXPLICIT_WEAPON" in globals_text
        assert "   quantity 8" in globals_text
        assert "sensor EW_RADAR WSF_RADAR_SENSOR" in globals_text


def test_single_format_dual_battalion_render_and_statics():
    _spec, laydown = _build(REQ_DUAL)
    files = render(laydown)
    _assert_statics_ok(files)
    _assert_dual_render_text(files["main.txt"])


def test_blueprint_format_dual_battalion_render_and_statics():
    _spec, laydown = _build(REQ_DUAL)
    files = render_blueprint(laydown)
    assert set(files) == {"globals.txt", "main.txt"}
    _assert_statics_ok(files)
    _assert_dual_render_text(files["main.txt"], files["globals.txt"])
    assert "enable BM_ASSIGNMENT_CREATION" in files["main.txt"]


# ---------------------------------------------------------------------------
# 验收（合成事件）
# ---------------------------------------------------------------------------


def _dual_evt(*, drop_delegate_target=None, drop_south_terminal=False, cross_target=None) -> EvtSummary:
    sensor_detections = [
        {"time": 80.0, "actor": "red_ew_radar", "target": "blue_ucav", "sensor": "ew"},
        {"time": 90.0, "actor": "red_ew_radar", "target": "blue_ucav_2", "sensor": "ew"},
        {"time": 489.0, "actor": "red_acq_radar", "target": "blue_ucav", "sensor": "acq_radar"},
        {"time": 497.0, "actor": "red_ttr", "target": "blue_ucav", "sensor": "ttr"},
        {"time": 483.0, "actor": "red_acq_radar_2", "target": "blue_ucav_2", "sensor": "acq_radar"},
        {"time": 489.0, "actor": "red_ttr_2", "target": "blue_ucav_2", "sensor": "ttr"},
    ]
    bm_cues = [
        {"time": 459.0, "target": "blue_ucav_2", "actor_side": "red", "sensor_type": "TAR", "actor": "red_acq_radar_2", "assigning": "red_sam_battalion_2"},
        {"time": 460.0, "target": "blue_ucav", "actor_side": "red", "sensor_type": "TAR", "actor": "red_acq_radar", "assigning": "red_sam_battalion"},
        {"time": 485.0, "target": "blue_ucav_2", "actor_side": "red", "sensor_type": "TTR", "actor": "red_ttr_2", "assigning": "red_sam_battalion_2"},
        {"time": 491.0, "target": "blue_ucav", "actor_side": "red", "sensor_type": "TTR", "actor": "red_ttr", "assigning": "red_sam_battalion"},
    ]
    bm_assignments = [
        {"time": 457.0, "target": "blue_ucav_2", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "assigning": "red_iads_cmdr", "assign_type": "DELEGATE", "track_id": "red_iads_cmdr:2", "assigned_platform": "red_iads_cmdr"},
        {"time": 458.0, "target": "blue_ucav", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "assigning": "red_iads_cmdr", "assign_type": "DELEGATE", "track_id": "red_iads_cmdr:1", "assigned_platform": "red_iads_cmdr"},
        {"time": 458.0, "target": "blue_ucav_2", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "assigning": "red_sam_battalion_2", "assign_type": "COMMANDED", "track_id": "red_sam_battalion_2:1", "assigned_platform": "red_sam_battalion_2"},
        {"time": 459.0, "target": "blue_ucav", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "assigning": "red_sam_battalion", "assign_type": "COMMANDED", "track_id": "red_sam_battalion:1", "assigned_platform": "red_sam_battalion"},
        {"time": 459.0, "target": "blue_ucav_2", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "assigning": "red_sam_battalion_2", "assign_type": "COMMANDED", "track_id": "red_sam_launcher_2:1", "assigned_platform": "red_sam_launcher_2"},
        {"time": 460.0, "target": "blue_ucav", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "assigning": "red_sam_battalion", "assign_type": "COMMANDED", "track_id": "red_sam_launcher:1", "assigned_platform": "red_sam_launcher"},
    ]
    if drop_delegate_target is not None:
        bm_assignments = [
            row
            for row in bm_assignments
            if not (
                row["target"] == drop_delegate_target
                and row.get("assign_type") == "DELEGATE"
            )
        ]
    if cross_target is not None:
        for row in bm_assignments:
            if row["target"] == cross_target and row["assigned_platform"] in {
                "red_sam_launcher",
                "red_sam_launcher_2",
            }:
                row["assigned_platform"] = "red_sam_launcher_2"
                row["track_id"] = "red_sam_launcher_2:9"
                row["assigning"] = "red_sam_battalion_2"
    bm_statuses = [
        {"time": 459.0, "status": "Wilco", "asset": "red_sam_launcher_2", "target": "blue_ucav_2"},
        {"time": 460.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_ucav"},
        {"time": 491.0, "status": "Firing", "asset": "red_sam_launcher_2", "target": "blue_ucav_2"},
        {"time": 499.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_ucav"},
        {"time": 514.0, "status": "Havco", "asset": "red_sam_launcher_2", "target": "unknown"},
        {"time": 521.0, "status": "Havco", "asset": "red_sam_launcher", "target": "unknown"},
    ]
    fire_requests = [
        {"time": 491.0, "actor": "red_sam_launcher_2", "target": "blue_ucav_2"},
        {"time": 499.0, "actor": "red_sam_launcher", "target": "blue_ucav"},
    ]
    fires = [
        {"time": 491.5, "actor": "red_sam_launcher_2", "target": "blue_ucav_2"},
        {"time": 499.5, "actor": "red_sam_launcher", "target": "blue_ucav"},
    ]
    hits = [
        {"time": 513.7, "actor": "red_sam_launcher_2", "target": "blue_ucav_2", "result": "KILLED"},
        {"time": 520.6, "actor": "red_sam_launcher", "target": "blue_ucav", "result": "KILLED"},
    ]
    if drop_south_terminal:
        fires = [row for row in fires if row["actor"] != "red_sam_launcher_2"]
        hits = [row for row in hits if row["actor"] != "red_sam_launcher_2"]
    return EvtSummary(
        sensor_detections=sensor_detections,
        bm_cues=bm_cues,
        bm_assignments=bm_assignments,
        bm_statuses=bm_statuses,
        fire_requests=fire_requests,
        fires=fires,
        hits=hits,
        bm_cantcos=[
            {"time": 522.0, "target": "unknown", "assignee": "red_sam_launcher", "reason": "No Master Track"}
        ],
    )


def test_acceptance_dual_battalion_positive():
    _spec, laydown = _build(REQ_DUAL)
    checks = evaluate_iads_chain(laydown, _dual_evt())
    by_name = _checks_by_name(checks)
    assert by_name["IADS 营链 red_sam_battalion"]["ok"] is True, by_name["IADS 营链 red_sam_battalion"]
    assert by_name["IADS 营链 red_sam_battalion_2"]["ok"] is True, by_name["IADS 营链 red_sam_battalion_2"]
    assert by_name["IADS 目标链 blue_ucav"]["ok"] is True
    assert by_name["IADS 目标链 blue_ucav_2"]["ok"] is True
    assert by_name["IADS 分配拓扑 blue_ucav"]["ok"] is True
    assert by_name["IADS 分配拓扑 blue_ucav_2"]["ok"] is True
    assert "分配 red_sam_launcher_2 使用 sam" in by_name["IADS 分配"]["detail"]
    assert by_name["IADS 目标航路"]["ok"] is True
    assert by_name["IADS 分配去重"]["ok"] is True
    assert by_name["IADS 击杀前 CANTCO"]["ok"] is True
    assert all(check["ok"] for check in checks), [c for c in checks if not c["ok"]]


def test_acceptance_dual_battalion_negative_cases():
    _spec, laydown = _build(REQ_DUAL)

    cross = _checks_by_name(evaluate_iads_chain(laydown, _dual_evt(cross_target="blue_ucav")))
    assert cross["IADS 分配拓扑 blue_ucav"]["ok"] is False
    assert "cross" not in cross["IADS 分配拓扑 blue_ucav"]["detail"]
    assert "跨营" in cross["IADS 分配拓扑 blue_ucav"]["detail"]

    missing_delegate = _checks_by_name(
        evaluate_iads_chain(laydown, _dual_evt(drop_delegate_target="blue_ucav_2"))
    )
    assert missing_delegate["IADS 分配拓扑 blue_ucav_2"]["ok"] is False
    assert "DELEGATE" in missing_delegate["IADS 分配拓扑 blue_ucav_2"]["detail"]

    missing_terminal = _checks_by_name(
        evaluate_iads_chain(laydown, _dual_evt(drop_south_terminal=True))
    )
    assert missing_terminal["IADS 营链 red_sam_battalion_2"]["ok"] is False
    assert missing_terminal["IADS 目标链 blue_ucav_2"]["ok"] is False
    assert missing_terminal["IADS 营链 red_sam_battalion"]["ok"] is True


# ---------------------------------------------------------------------------
# 真引擎（single + blueprint 双格式）
# ---------------------------------------------------------------------------


def _run_files(tmp_path: Path, files: dict[str, str]) -> tuple[str, object]:
    for fname, content in files.items():
        path = tmp_path / fname
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    result = run_mission(tmp_path, "main.txt", timeout_sec=300, settings=get_settings())
    assert result.ok, result.output[-1500:]
    assert result.errors == [], result.errors
    assert extract_link_warnings(result.output) == []
    evt_path = tmp_path / "output" / "events.evt"
    return evt_path.read_text(encoding="utf-8", errors="ignore"), parse_evt(evt_path)


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS P3-2 验证",
)
def test_engine_dual_battalion_single_format(tmp_path):
    _spec, laydown = _build(REQ_DUAL)
    evt_text, evt = _run_files(tmp_path, render(laydown))
    checks = evaluate_iads_chain(laydown, evt)
    failing = [check for check in checks if not check["ok"]]
    assert not failing, failing
    by_name = _checks_by_name(checks)
    assert by_name["IADS 营链 red_sam_battalion"]["ok"] is True
    assert by_name["IADS 营链 red_sam_battalion_2"]["ok"] is True
    assert by_name["IADS 目标链 blue_ucav"]["ok"] is True
    assert by_name["IADS 目标链 blue_ucav_2"]["ok"] is True
    assert evt_text.count("WEAPON_FIRED") >= 2


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS P3-2 验证",
)
def test_engine_dual_battalion_blueprint_format(tmp_path):
    _spec, laydown = _build(REQ_DUAL)
    files = render_blueprint(laydown)
    _assert_statics_ok(files)
    evt_text, evt = _run_files(tmp_path, files)
    checks = evaluate_iads_chain(laydown, evt)
    failing = [check for check in checks if not check["ok"]]
    assert not failing, failing
    assert evt_text.count("WEAPON_FIRED") >= 2
