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
from afsim_lg.laydown.schema import Laydown

REQUIREMENT = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
    "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；"
    "蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒"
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


def test_blueprint_refuses_iads_chain():
    _, laydown = _build()
    with pytest.raises(ValueError, match="蓝图"):
        render_blueprint(laydown)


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
