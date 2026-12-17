"""IADS 单链事实、归一化、渲染与事件验收测试。"""

from pathlib import Path

import pytest

from afsim_lg.acceptance.iads_checks import evaluate_iads_chain
from afsim_lg.afsim.evt import parse_evt
from afsim_lg.blueprint.compose import render_blueprint
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import IadsChainSpec, Laydown, PlatformSpec

REQUIREMENT = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
    "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；"
    "蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒"
)
IFF_REQUIREMENT = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
    "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署，具备敌我识别能力；"
    "蓝方 1 架无人机从东侧远距离接近；绿方 1 架无人机从东侧远距离接近；"
    "仿真 1800 秒"
)
IADS_ROLE_SET = {
    "iads_cmdr",
    "sam_battalion",
    "ew_radar",
    "acq_radar",
    "ttr",
    "sam_launcher",
    "uav",
}


def _build():
    spec, error = extract_requirement_spec(REQUIREMENT)
    assert error == ""
    laydown = Laydown(platforms=[])
    run_pipeline(laydown, spec)
    return spec, laydown


def test_extract_complete_iads_fact():
    spec, _ = extract_requirement_spec(REQUIREMENT)
    assert len(spec.iads) == 1
    fact = spec.iads[0]
    assert fact.complete
    assert fact.side == "red"
    assert fact.target_side == "blue"
    assert fact.early_warning_radars == 1
    assert {unit.role_key for unit in spec.units} == IADS_ROLE_SET


def test_incomplete_iads_is_unsupported():
    requirement = (
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 个防空导弹发射器在 34 度北 119 度东部署；蓝方 1 架无人机接近；仿真 1800 秒"
    )
    spec, _ = extract_requirement_spec(requirement)
    assert not spec.iads[0].complete
    report = scan(spec)
    assert any(item.category == "iads_chain_incomplete" for item in report.unsupported)


def test_complete_iads_is_supported():
    spec, _ = extract_requirement_spec(REQUIREMENT)
    report = scan(spec)
    assert report.items == ()


def test_pipeline_builds_chain_and_mission():
    _, laydown = _build()
    roles = {platform.role for platform in laydown.platforms}
    assert roles == IADS_ROLE_SET
    assert len(laydown.platforms) == 7
    mission = next(mission for mission in laydown.missions if mission.iads)
    assert mission.executors == ["red_sam_launcher"]
    assert mission.target == "blue_ucav"
    assert mission.iads.early_warning_radar == "red_ew_radar"
    assert {group.name for group in laydown.groups} == {
        "red_iads_c2",
        "red_iads_battalion",
    }
    assert laydown.duration_sec == 1800


def test_pipeline_is_idempotent():
    spec, laydown = _build()
    first = laydown.model_dump()
    run_pipeline(laydown, spec)
    assert laydown.model_dump() == first


def test_render_contains_iads_plugins_and_events():
    _, laydown = _build()
    text = render(laydown)["main.txt"]
    assert "WSF_UNCLASS_BM" in text
    assert "WSF_UNCLASS_ASSET_MANAGER" in text
    assert "EW_RADAR" in text
    assert "platform_type UCAV WSF_PLATFORM" in text
    assert "enable BM_ASSIGNMENT_CREATION" in text
    assert "commander red_sam_battalion" in text


def test_blueprint_supports_iads_chain():
    """P3-1：IADS 族全局定义入 globals、平台类型与实例入 main，双格式兼容。"""
    _, laydown = _build()
    files = render_blueprint(laydown)
    assert set(files) == {"globals.txt", "main.txt"}
    assert "weapon IADS_SAM_WEAPON WSF_EXPLICIT_WEAPON" in files["globals.txt"]
    assert "platform_type RED_IADS_CMDR WSF_PLATFORM" in files["main.txt"]
    assert "platform red_sam_launcher RED_SAM_LAUNCHER" in files["main.txt"]
    assert "platform blue_ucav UCAV" in files["main.txt"]
    assert "enable BM_ASSIGNMENT_CREATION" in files["main.txt"]


def _build_iff():
    spec, error = extract_requirement_spec(IFF_REQUIREMENT)
    assert error == ""
    laydown = Laydown(platforms=[])
    run_pipeline(laydown, spec)
    return spec, laydown


def test_extract_iff_neutral_fact():
    spec, _ = extract_requirement_spec(IFF_REQUIREMENT)
    fact = spec.iads[0]
    assert fact.complete
    assert fact.target_side == "blue"
    assert fact.neutral_side == "green"


def test_iff_neutral_target_can_appear_first():
    requirement = (
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署，具备敌我识别能力；"
        "绿方 1 架无人机从东侧远距离接近；蓝方 1 架无人机从东侧远距离接近；"
        "仿真 1800 秒"
    )
    spec, _ = extract_requirement_spec(requirement)
    fact = spec.iads[0]
    assert fact.target_side == "blue"
    assert fact.neutral_side == "green"


def test_iff_neutral_on_chain_side_is_ignored():
    requirement = (
        "绿方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署，具备敌我识别能力；"
        "红方 1 架无人机从东侧远距离接近；绿方 1 架无人机从东侧远距离接近；"
        "仿真 1800 秒"
    )
    spec, _ = extract_requirement_spec(requirement)
    fact = spec.iads[0]
    assert fact.side == "green"
    assert fact.target_side == "red"
    assert fact.neutral_side is None


def test_iff_requirement_reports_approximation():
    spec, _ = extract_requirement_spec(IFF_REQUIREMENT)
    report = scan(spec)
    assert report.approximated == ()
    assert report.unsupported == ()

    unknown_spec, _ = extract_requirement_spec(
        IFF_REQUIREMENT.replace("具备敌我识别能力；", "具备敌我识别能力，可识别未知目标；")
    )
    unknown_report = scan(unknown_spec)
    assert [item.category for item in unknown_report.approximated] == ["iads_iff"]
    assert "未知目标" in unknown_report.approximated[0].reason
    assert unknown_report.unsupported == ()


def test_iff_without_neutral_keeps_old_reason():
    spec, _ = extract_requirement_spec(REQUIREMENT.replace("部署；", "部署，具备敌我识别能力；"))
    report = scan(spec)
    assert "未提供非敌对目标" in report.approximated[0].reason


def test_pipeline_builds_iff_chain_and_neutral_target():
    _, laydown = _build_iff()
    mission = next(mission for mission in laydown.missions if mission.iads)
    assert mission.iads.iff
    assert mission.iads.target == "blue_ucav"
    assert mission.iads.neutral_target == "green_ucav"
    neutral = next(platform for platform in laydown.platforms if platform.name == "green_ucav")
    hostile = next(platform for platform in laydown.platforms if platform.name == "blue_ucav")
    assert neutral.side == "green"
    assert neutral.role == "uav"
    assert neutral.route[0].alt_m != hostile.route[0].alt_m
    assert neutral.route[0].lat != hostile.route[0].lat


def test_iff_pipeline_is_idempotent():
    spec, laydown = _build_iff()
    first = laydown.model_dump()
    run_pipeline(laydown, spec)
    assert laydown.model_dump() == first


def test_render_contains_iff_mapping():
    _, laydown = _build_iff()
    text = render(laydown)["main.txt"]
    assert "iff_mapping" in text
    assert "reports friend for_side red" in text
    assert "reports foe for_side blue" in text
    assert "reports neutral for_side green" in text
    assert "platform green_ucav UCAV" in text
    assert "hostiles true" in text


def test_schema_rejects_iff_without_neutral():
    with pytest.raises(ValueError, match="成对"):
        IadsChainSpec(
            commander="a",
            battalion="b",
            early_warning_radar="c",
            acquisition_radar="d",
            tracking_radar="e",
            launcher="f",
            target="g",
            iff=True,
        )


def test_schema_rejects_neutral_on_chain_side():
    _, laydown = _build_iff()
    data = laydown.model_dump(mode="json")
    mission = next(item for item in data["missions"] if item.get("iads"))
    mission["iads"]["neutral_target"] = "red_ew_radar"
    with pytest.raises(ValueError, match="不同阵营"):
        Laydown.model_validate(data)


def test_green_target_without_iff_words_keeps_old_behavior():
    requirement = (
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；"
        "蓝方 1 架无人机从东侧远距离接近；绿方 1 架无人机从东侧远距离接近；"
        "仿真 1800 秒"
    )
    spec, _ = extract_requirement_spec(requirement)
    assert spec.iads[0].neutral_side is None
    assert scan(spec).approximated == ()
    laydown = Laydown(platforms=[])
    run_pipeline(laydown, spec)
    mission = next(item for item in laydown.missions if item.iads)
    assert not mission.iads.iff
    assert "iff_mapping" not in render(laydown)["main.txt"]


EVT_TEXT = """
1500.0 SENSOR_TRACK_INITIATED red_ew_radar blue_ucav Sensor: ew_radar TrackId: red_ew_radar.1
1522.0 BM_SENSOR_CUE TAR red_acq_radar (red) blue_ucav (blue) red_sam_battalion (red) Type: acq_radar TrackId: red_sam_battalion:1 TruthId: 32
1522.0 BM_ASSIGNMENT_CREATION red_iads_cmdr blue_ucav (blue) red_iads_cmdr (red) TrackId: red_sam_launcher:1 Start_Time: 1522 COMMANDED Truth: LLA: 34 119 0 Sensor_Type: EW Weapon_Type: sam Source_TrackId: red_iads_cmdr:1 Shoot-2
1522.0 BM_ASSIGNMENT_STATUS Wilco red_sam_launcher blue_ucav (blue) red_iads_cmdr (red) TrackId: red_sam_launcher:1 Start_Time: 1522 Weapon_Type: sam
1562.0 BM_ASSIGNMENT_STATUS Firing red_sam_launcher blue_ucav (blue) red_iads_cmdr (red) TrackId: red_sam_launcher:1 Start_Time: 1522 Weapon_Type: sam
1562.0 WEAPON_FIRE_REQUESTED red_sam_launcher blue_ucav Weapon: sam Target_Track: red_sam_launcher.1 Quantity: 2
1562.5 WEAPON_FIRED red_sam_launcher blue_ucav red_sam_launcher_sam_1 Engagement: 1 Start_Time: 1562.5
1583.5 WEAPON_MISSED red_sam_launcher blue_ucav red_sam_launcher_sam_1 Engagement: 1 Start_Time: 1562.5 Miss_Distance: 100 m Result: Target_proximity
""".strip()


def test_parse_bm_events_and_acceptance(tmp_path: Path):
    path = tmp_path / "iads.evt"
    path.write_text(EVT_TEXT, encoding="utf-8")
    summary = parse_evt(path)
    assert len(summary.bm_cues) == 1
    assert len(summary.bm_assignments) == 1
    assert len(summary.bm_statuses) == 2
    assert len(summary.fire_requests) == 1
    _, laydown = _build()
    checks = evaluate_iads_chain(laydown, summary)
    assert checks
    assert all(check["ok"] for check in checks)


def test_acceptance_fails_without_fire(tmp_path: Path):
    path = tmp_path / "iads.evt"
    path.write_text(
        "\n".join(
            line
            for line in EVT_TEXT.splitlines()
            if not line.startswith(("1562.0 WEAPON_FIRE_REQUESTED", "1562.5 WEAPON_FIRED"))
        ),
        encoding="utf-8",
    )
    summary = parse_evt(path)
    _, laydown = _build()
    checks = evaluate_iads_chain(laydown, summary)
    assert any(not check["ok"] for check in checks)


IFF_TRACK_TEXT = (
    "1490.0 SENSOR_TRACK_INITIATED red_ew_radar green_ucav "
    "Sensor: ew_radar TrackId: red_ew_radar.2"
)
IFF_NEUTRAL_ASSIGNMENT = (
    "1522.0 BM_ASSIGNMENT_CREATION red_iads_cmdr green_ucav (green) red_iads_cmdr (red) "
    "TrackId: red_sam_launcher:1 Start_Time: 1522 COMMANDED Truth: LLA: 34 119 0 "
    "Sensor_Type: EW Weapon_Type: sam Source_TrackId: red_iads_cmdr:1 Shoot-2"
)


def test_acceptance_iff_negative_passes(tmp_path: Path):
    path = tmp_path / "iff.evt"
    path.write_text(EVT_TEXT + "\n" + IFF_TRACK_TEXT, encoding="utf-8")
    summary = parse_evt(path)
    _, laydown = _build_iff()
    checks = evaluate_iads_chain(laydown, summary)
    assert checks
    assert all(check["ok"] for check in checks)


def test_acceptance_iff_requires_neutral_track(tmp_path: Path):
    path = tmp_path / "iff.evt"
    path.write_text(EVT_TEXT, encoding="utf-8")
    summary = parse_evt(path)
    _, laydown = _build_iff()
    checks = evaluate_iads_chain(laydown, summary)
    failing = {check["name"] for check in checks if not check["ok"]}
    assert failing == {"IADS IFF 中立目标可见"}


def test_acceptance_iff_flags_neutral_assignment(tmp_path: Path):
    path = tmp_path / "iff.evt"
    path.write_text(
        "\n".join([EVT_TEXT, IFF_TRACK_TEXT, IFF_NEUTRAL_ASSIGNMENT]),
        encoding="utf-8",
    )
    summary = parse_evt(path)
    _, laydown = _build_iff()
    checks = evaluate_iads_chain(laydown, summary)
    failing = {check["name"] for check in checks if not check["ok"]}
    assert failing == {"IADS IFF 中立目标不交战"}


def test_iads_cleans_orphan_multi_uav_group():
    """多架 UAV 在 IADS 归一化降为 count=1 时，前序派生的 group 不得残留。"""
    from afsim_lg.laydown.schema import GroupSpec, PlatformSpec

    spec, error = extract_requirement_spec(
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 33.5 度北 119.5 度东部署；"
        "蓝方 2 架无人机接近；仿真 1800 秒"
    )
    assert error == ""
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="blue_uav", side="blue", role="uav", domain="air", count=2)
        ],
        groups=[
            GroupSpec(
                name="blue_uav_group",
                members=["blue_uav_1", "blue_uav_2"],
                leader="blue_uav_1",
                source="derived",
            )
        ],
    )
    run_pipeline(laydown, spec)
    assert all(group.name != "blue_uav_group" for group in laydown.groups)


def test_airborne_fire_control_radar_does_not_trigger_iads():
    """空中平台写“火控雷达”不得误判为不完整地面 IADS 链。"""
    req = "蓝方 2 架 F-35C 雷达静默接近，120 秒后开启火控雷达搜索，红方 1 艘 054A 护卫舰警戒，仿真 300 秒"
    spec, _ = extract_requirement_spec(req)
    assert spec.iads == []
    assert scan(spec).unsupported == ()


def test_iads_multi_batch_builds_waves_and_scales_sam_quantity():
    """#84 单链多批 IADS 应放行边界、落地波次与备弹量，并通过分批拦截验收。"""
    req = (
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 34.0 度北 119.2 度东部署，"
        "蓝方 4 架巡飞型无人机分 2 批间隔 60 秒从东北 150 公里外接近，仿真 1800 秒。"
    )
    spec, err = extract_requirement_spec(req)
    assert err == ""
    report = scan(spec)
    assert all(item.category != "iads_multi_target" for item in report.soft)
    assert all(item.category != "iads_multi_target" for item in report.unsupported)

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_sam_launcher", side="red", role="sam_launcher", domain="ground"),
            PlatformSpec(name="blue_uav", side="blue", role="uav", domain="air", count=4),
        ]
    )
    run_pipeline(laydown, spec)
    target = next(p for p in laydown.platforms if p.side == "blue" and p.role == "uav")
    launcher = next(p for p in laydown.platforms if p.role == "sam_launcher")
    assert target.count == 4
    assert target.wave_count == 2
    assert target.wave_interval_sec == 60.0
    assert launcher.weapon_quantity == 8

    files = render(laydown)
    main_txt = files["main.txt"]
    assert "quantity 8" in main_txt
    assert "platform blue_uav_3 UCAV\n   side blue\n   creation_time 60 sec" in main_txt
    assert "platform blue_uav_4 UCAV\n   side blue\n   creation_time 60 sec" in main_txt

    from afsim_lg.afsim.evt import EvtSummary

    ok_evt = EvtSummary(
        sensor_detections=[
            {"time": 60.0, "actor": "red_ew_radar", "target": "blue_uav_1", "sensor": "ew"},
            {"time": 170.0, "actor": "red_ew_radar", "target": "blue_uav_3", "sensor": "ew"},
        ],
        bm_cues=[{"time": 65.0, "target": "blue_uav_1", "actor_side": "red", "sensor_type": "EW"}],
        bm_assignments=[
            {"time": 70.0, "target": "blue_uav_1", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:1"},
            {"time": 180.0, "target": "blue_uav_3", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:2"},
        ],
        bm_statuses=[
            {"time": 71.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 72.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_uav_1"},
        ],
        fire_requests=[{"time": 73.0, "actor": "red_sam_launcher", "target": "blue_uav_1"}],
        fires=[
            {"time": 74.0, "actor": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 185.0, "actor": "red_sam_launcher", "target": "blue_uav_3"},
        ],
        hits=[
            {"time": 90.0, "actor": "red_sam_launcher", "target": "blue_uav_1", "result": "KILLED"},
            {"time": 200.0, "actor": "red_sam_launcher", "target": "blue_uav_3", "result": "KILLED"},
        ],
    )
    checks_ok = evaluate_iads_chain(laydown, ok_evt)
    batch_ok = [c for c in checks_ok if c["name"] == "IADS 分批拦截"]
    assert len(batch_ok) == 1 and batch_ok[0]["ok"] is True, checks_ok

    single_evt = EvtSummary(
        sensor_detections=[
            {"time": 60.0, "actor": "red_ew_radar", "target": "blue_uav_1", "sensor": "ew"},
        ],
        bm_cues=[{"time": 65.0, "target": "blue_uav_1", "actor_side": "red", "sensor_type": "EW"}],
        bm_assignments=[
            {"time": 70.0, "target": "blue_uav_1", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:1"},
        ],
        bm_statuses=[
            {"time": 71.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 72.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_uav_1"},
        ],
        fire_requests=[{"time": 73.0, "actor": "red_sam_launcher", "target": "blue_uav_1"}],
        fires=[{"time": 74.0, "actor": "red_sam_launcher", "target": "blue_uav_1"}],
        hits=[{"time": 90.0, "actor": "red_sam_launcher", "target": "blue_uav_1", "result": "KILLED"}],
    )
    checks_fail = evaluate_iads_chain(laydown, single_evt)
    batch_fail = [c for c in checks_fail if c["name"] == "IADS 分批拦截"]
    assert len(batch_fail) == 1 and batch_fail[0]["ok"] is False


def test_iads_simultaneous_or_oversized_target_still_soft_blocks():
    """同时并发拦截或超出 8 架规模的 IADS 仍应触发 iads_multi_target 软拦。"""
    req_sim = (
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 34.0 度北 119.2 度东部署，"
        "蓝方 4 架无人机同时拦截，仿真 1800 秒"
    )
    spec_sim, _ = extract_requirement_spec(req_sim)
    assert any(item.category == "iads_multi_target" for item in scan(spec_sim).soft)

    req_over = (
        "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
        "1 部跟踪雷达、1 个防空导弹发射器在 34.0 度北 119.2 度东部署，"
        "蓝方 12 架无人机分 3 批间隔 60 秒接近，仿真 1800 秒"
    )
    spec_over, _ = extract_requirement_spec(req_over)
    assert any(item.category == "iads_multi_target" for item in scan(spec_over).soft)


def test_iads_preserves_explicit_distance_and_multi_uav_target_instances():
    """#82 IADS 应按需求保留 180 km 距离与 2 架靶机实例，并正确展开与验收多目标事件。"""
    req = (
        "红方 1 个防空指挥所、1 个防空营、1 部早期预警雷达、1 部目标捕获雷达、"
        "1 部火控雷达和 1 个地空导弹发射器在 33.5 度北 119.5 度东部署成网，"
        "拦截从正东 180 公里外飞来的蓝方 2 架无人机，仿真 1800 秒。"
    )
    spec, err = extract_requirement_spec(req)
    assert err == ""
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_uav", side="red", role="uav", domain="air", count=2),
            PlatformSpec(name="blue_uav", side="blue", role="uav", domain="air", count=2),
        ]
    )
    run_pipeline(laydown, spec)
    assert all(p.side != "red" or p.role != "uav" for p in laydown.platforms)
    target = next(p for p in laydown.platforms if p.side == "blue" and p.role == "uav")
    assert target.count == 2
    files = render(laydown)
    assert "platform blue_uav_1 UCAV" in files["main.txt"]
    assert "platform blue_uav_2 UCAV" in files["main.txt"]

    evt = parse_evt_text_summary()
    checks = evaluate_iads_chain(laydown, evt)
    assert all(check["ok"] for check in checks), checks


def parse_evt_text_summary():
    from afsim_lg.afsim.evt import EvtSummary

    return EvtSummary(
        sensor_detections=[
            {"time": 100.0, "actor": "red_ew_radar", "target": "blue_uav_1", "sensor": "ew"},
            {"time": 150.0, "actor": "red_ew_radar", "target": "blue_uav_2", "sensor": "ew"},
        ],
        bm_cues=[
            {"time": 101.0, "target": "blue_uav_1", "actor_side": "red", "sensor_type": "EW"},
            {"time": 151.0, "target": "blue_uav_2", "actor_side": "red", "sensor_type": "EW"},
        ],
        bm_assignments=[
            {"time": 102.0, "target": "blue_uav_1", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:1"},
            {"time": 152.0, "target": "blue_uav_2", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:2"},
        ],
        bm_statuses=[
            {"time": 103.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 104.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 153.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_uav_2"},
            {"time": 154.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_uav_2"},
        ],
        fire_requests=[
            {"time": 105.0, "actor": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 155.0, "actor": "red_sam_launcher", "target": "blue_uav_2"},
        ],
        fires=[
            {"time": 106.0, "actor": "red_sam_launcher", "target": "blue_uav_1"},
            {"time": 156.0, "actor": "red_sam_launcher", "target": "blue_uav_2"},
        ],
        hits=[
            {"time": 120.0, "actor": "red_sam_launcher", "target": "blue_uav_1", "result": "KILLED"},
            {"time": 170.0, "actor": "red_sam_launcher", "target": "blue_uav_2", "result": "KILLED"},
        ],
    )
