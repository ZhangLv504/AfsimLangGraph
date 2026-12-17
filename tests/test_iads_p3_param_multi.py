"""阶段47 R9-IADS-P3-1：目标航路参数化、低空 BM 适配与多目标逐目标验收。"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from afsim_lg.afsim.evt import EvtSummary, parse_evt
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.acceptance.iads_checks import evaluate_iads_chain
from afsim_lg.blueprint.compose import render_blueprint
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.layout import destination
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown

ROOT = Path(__file__).resolve().parents[1]
NODES = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
    "1 部跟踪雷达、1 个防空导弹发射器在 34.0 度北 119.0 度东部署；"
)
REQ_NORTH = (
    NODES + "蓝方 1 架无人机从正北 180 公里外高度 6000 米以 420 节速度飞来，仿真 900 秒。"
)
REQ_WEST = (
    NODES + "拦截从正西 250 公里外高度 12000 米、速度 460 节飞来的蓝方 1 架无人机，仿真 1200 秒。"
)
REQ_TWO = (
    NODES + "蓝方 2 架无人机从正东 150 公里外高度 6000 米、速度 420 节接近，仿真 900 秒。"
)
REQ_FOUR = (
    NODES + "蓝方 4 架无人机从正东 150 公里外高度 12000 米、速度 460 节接近，仿真 1800 秒。"
)
REQ_DEFAULT = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
    "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；"
    "蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒"
)


def _build(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == "", error
    laydown = Laydown(platforms=[])
    run_pipeline(laydown, spec)
    return spec, laydown


def _target(laydown: Laydown):
    return next(p for p in laydown.platforms if p.role == "uav" and p.side == "blue")


def _launcher(laydown: Laydown):
    return next(p for p in laydown.platforms if p.role == "sam_launcher")


def _chain(laydown: Laydown):
    return next(m.iads for m in laydown.missions if m.iads is not None)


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


# ---------------------------------------------------------------------------
# Spec 抽取
# ---------------------------------------------------------------------------


def test_extract_north_180km_6000m_420kts():
    spec, _laydown = _build(REQ_NORTH)
    fact = spec.iads[0]
    assert fact.complete
    assert fact.target_bearing_deg == 0.0
    assert fact.target_distance_km == 180.0
    assert fact.target_alt_m == 6000.0
    assert fact.target_speed_kts == 420.0
    assert fact.param_refs
    assert spec.residual == []
    assert scan(spec).unsupported == ()


def test_extract_west_250km_12000m_speed_kmh_conversion():
    spec, _laydown = _build(REQ_WEST)
    fact = spec.iads[0]
    assert fact.target_bearing_deg == 270.0
    assert fact.target_distance_km == 250.0
    assert fact.target_alt_m == 12000.0
    assert fact.target_speed_kts == 460.0

    kmh_spec, _ = extract_requirement_spec(
        NODES + "蓝方 1 架无人机从西南 160 公里外高度 6 公里、速度 800 公里每小时接近，仿真 900 秒。"
    )
    kmh = kmh_spec.iads[0]
    assert kmh.target_bearing_deg == 225.0
    assert kmh.target_distance_km == 160.0
    assert kmh.target_alt_m == 6000.0
    assert kmh.target_speed_kts == pytest.approx(800 / 1.852, abs=0.2)
    assert kmh_spec.residual == []


def test_extract_two_targets_param_and_no_residual():
    spec, _laydown = _build(REQ_TWO)
    fact = spec.iads[0]
    assert fact.complete
    assert fact.target_bearing_deg == 90.0
    assert fact.target_distance_km == 150.0
    assert fact.target_alt_m == 6000.0
    assert fact.target_speed_kts == 420.0
    assert spec.residual == []
    assert scan(spec).unsupported == ()
    assert any(unit.side == "blue" and unit.role_key == "uav" and unit.count == 2 for unit in spec.units)


def test_extract_defaults_stay_none_without_explicit_params():
    spec, _laydown = _build(REQ_DEFAULT)
    fact = spec.iads[0]
    assert fact.target_bearing_deg == 90.0
    assert fact.target_distance_km is None
    assert fact.target_alt_m is None
    assert fact.target_speed_kts is None


# ---------------------------------------------------------------------------
# 归一化、IR 与双格式
# ---------------------------------------------------------------------------


def test_pipeline_parameterized_route_and_low_alt_bm():
    _spec, laydown = _build(REQ_NORTH)
    launcher = _launcher(laydown)
    target = _target(laydown)
    chain = _chain(laydown)
    origin = launcher.route[0]
    first = target.route[0]
    distance = _distance_km(origin.lat, origin.lon, first.lat, first.lon)
    assert distance == pytest.approx(180.0, abs=0.2)
    assert first.lat > origin.lat  # 正北
    assert abs(first.lon - origin.lon) < 0.05
    assert first.alt_m == 6000.0
    assert first.speed_kts == 420.0
    # 终点在反方向延伸，飞越阵地后仍可继续飞行
    assert target.route[1].lat < origin.lat
    assert chain.target_bearing_deg == 0.0
    assert chain.target_distance_km == 180.0
    assert chain.target_alt_m == 6000.0
    assert chain.target_speed_kts == 420.0
    assert chain.bm_target_kind == "any"
    assert launcher.weapon_quantity == 4
    text = render(laydown)["main.txt"]
    assert 'target_pref priority 1 "Any" "Any" all all_alt 0.7 1 1 0' in text
    assert "attrib all_alt 0 ft < 100000 ft" in text
    assert 'target_pref priority 1 "UCAV" "Any" med high' not in text


def test_pipeline_high_alt_keeps_ucav_bm_and_speed():
    _spec, laydown = _build(REQ_WEST)
    target = _target(laydown)
    chain = _chain(laydown)
    assert target.route[0].alt_m == 12000.0
    assert target.route[0].speed_kts == 460.0
    assert chain.target_bearing_deg == 270.0
    assert chain.target_distance_km == 250.0
    assert chain.bm_target_kind == "ucav"
    text = render(laydown)["main.txt"]
    assert 'target_pref priority 1 "UCAV" "Any" med high 0.7 1 1 0' in text


def test_pipeline_default_route_unchanged():
    _spec, laydown = _build(REQ_DEFAULT)
    launcher = _launcher(laydown)
    target = _target(laydown)
    chain = _chain(laydown)
    origin = launcher.route[0]
    first = target.route[0]
    expected_lat, expected_lon = destination(origin.lat, origin.lon, 90.0, 400.0)
    assert first.lat == pytest.approx(expected_lat, abs=0.01)
    assert first.lon == pytest.approx(expected_lon, abs=0.01)
    assert _distance_km(origin.lat, origin.lon, first.lat, first.lon) == pytest.approx(400.0, abs=0.5)
    assert first.alt_m == 10668.0
    assert first.speed_kts == 460.0
    assert chain.bm_target_kind == "ucav"
    assert chain.target_alt_m is None
    assert chain.target_speed_kts is None


def test_pipeline_multi_target_spacing_idempotent_and_ammo():
    spec, laydown = _build(REQ_TWO)
    target = _target(laydown)
    launcher = _launcher(laydown)
    chain = _chain(laydown)
    assert target.count == 2
    assert target.spacing_km == 20.0
    assert target.spacing_bearing_deg == 0.0
    assert launcher.weapon_quantity == max(4, target.count * 2)
    assert chain.weapon_quantity == launcher.weapon_quantity
    assert chain.bm_target_kind == "any"
    # 两个实例横向分开约 20 km，不重叠
    from afsim_lg.laydown.layout import place_instance_route

    first_route = place_instance_route(target, target.route, 0)
    second_route = place_instance_route(target, target.route, 1)
    gap = _distance_km(
        first_route[0].lat, first_route[0].lon, second_route[0].lat, second_route[0].lon
    )
    assert gap == pytest.approx(20.0, abs=0.5)
    snapshot = laydown.model_dump()
    run_pipeline(laydown, spec)
    assert laydown.model_dump() == snapshot


def test_pipeline_parameterized_idempotent():
    spec, laydown = _build(REQ_NORTH)
    snapshot = laydown.model_dump()
    run_pipeline(laydown, spec)
    assert laydown.model_dump() == snapshot


def test_single_and_blueprint_render_parameterized_and_sync_global_ammo():
    _spec, laydown = _build(REQ_FOUR)
    launcher = _launcher(laydown)
    assert launcher.weapon_quantity == max(4, 4 * 2) == 8
    single = render(laydown)
    blueprint = render_blueprint(laydown)
    _assert_statics_ok(single)
    _assert_statics_ok(blueprint)
    assert "platform_type RED_IADS_CMDR WSF_PLATFORM" in single["main.txt"]
    assert "platform_type RED_IADS_CMDR WSF_PLATFORM" in blueprint["main.txt"]
    # single: 全局弹量与发射器 quantity 同步为 8
    single_lines = single["main.txt"].splitlines()
    weapon_index = single_lines.index("weapon IADS_SAM_WEAPON WSF_EXPLICIT_WEAPON")
    assert "   quantity 8" in single_lines[weapon_index : weapon_index + 12]
    assert "      quantity 8" in single_lines
    assert "platform blue_ucav_4 UCAV" in single["main.txt"]
    # blueprint: globals 全局弹量 8、main 发射器 quantity 8、事件使能齐全
    assert "   quantity 8" in blueprint["globals.txt"]
    assert "      quantity 8" in blueprint["main.txt"]
    assert "enable BM_ASSIGNMENT_CREATION" in blueprint["main.txt"]
    assert "platform blue_ucav_1 UCAV" in blueprint["main.txt"]


def test_blueprint_iads_parameterized_route_and_bm_any():
    _spec, laydown = _build(REQ_NORTH)
    blueprint = render_blueprint(laydown)
    assert set(blueprint) == {"globals.txt", "main.txt"}
    assert 'target_pref priority 1 "Any" "Any" all all_alt 0.7 1 1 0' in blueprint["main.txt"]
    assert "platform blue_ucav UCAV" in blueprint["main.txt"]
    assert "route" in blueprint["main.txt"]
    assert "sensor EW_RADAR WSF_RADAR_SENSOR" in blueprint["globals.txt"]


# ---------------------------------------------------------------------------
# 事件解析与逐目标验收
# ---------------------------------------------------------------------------


def _two_target_evt(**overrides) -> EvtSummary:
    targets = ("blue_ucav_1", "blue_ucav_2")
    base = dict(
        sensor_detections=[
            {"time": 50.0, "actor": "red_ew_radar", "target": "blue_ucav_1", "sensor": "ew"},
            {"time": 70.0, "actor": "red_ew_radar", "target": "blue_ucav_2", "sensor": "ew"},
        ],
        bm_cues=[
            {"time": 60.0, "target": "blue_ucav_1", "actor_side": "red", "sensor_type": "EW"},
            {"time": 80.0, "target": "blue_ucav_2", "actor_side": "red", "sensor_type": "EW"},
        ],
        bm_assignments=[
            {"time": 400.0, "target": "blue_ucav_1", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:1", "assigned_platform": "red_sam_launcher"},
            {"time": 470.0, "target": "blue_ucav_2", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:2", "assigned_platform": "red_sam_launcher"},
        ],
        bm_statuses=[
            {"time": 401.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_ucav_1"},
            {"time": 402.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_ucav_1"},
            {"time": 471.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_ucav_2"},
            {"time": 472.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_ucav_2"},
        ],
        fire_requests=[
            {"time": 403.0, "actor": "red_sam_launcher", "target": "blue_ucav_1"},
            {"time": 473.0, "actor": "red_sam_launcher", "target": "blue_ucav_2"},
        ],
        fires=[
            {"time": 410.0, "actor": "red_sam_launcher", "target": "blue_ucav_1"},
            {"time": 480.0, "actor": "red_sam_launcher", "target": "blue_ucav_2"},
        ],
        hits=[
            {"time": 430.0, "actor": "red_sam_launcher", "target": "blue_ucav_1", "result": "KILLED"},
            {"time": 500.0, "actor": "red_sam_launcher", "target": "blue_ucav_2", "result": "KILLED"},
        ],
        bm_cantcos=[
            {"time": 520.0, "target": "unknown", "assignee": "red_sam_launcher", "reason": "No Master Track"},
        ],
    )
    base.update(overrides)
    return EvtSummary(**base)


def _checks_by_name(checks: list[dict]) -> dict[str, dict]:
    return {check["name"]: check for check in checks}


def test_acceptance_multi_target_per_target_positive():
    _spec, laydown = _build(REQ_TWO)
    checks = evaluate_iads_chain(laydown, _two_target_evt())
    by_name = _checks_by_name(checks)
    for inst in ("blue_ucav_1", "blue_ucav_2"):
        assert by_name[f"IADS 目标链 {inst}"]["ok"] is True, by_name[f"IADS 目标链 {inst}"]
    assert by_name["IADS 分配去重"]["ok"] is True
    assert by_name["IADS 击杀前 CANTCO"]["ok"] is True
    assert by_name["IADS 目标航路"]["ok"] is True
    assert all(check["ok"] for check in checks), [check for check in checks if not check["ok"]]


def test_acceptance_multi_target_missing_terminal_fails_that_target():
    _spec, laydown = _build(REQ_TWO)
    evt = _two_target_evt(
        hits=[{"time": 430.0, "actor": "red_sam_launcher", "target": "blue_ucav_1", "result": "KILLED"}]
    )
    by_name = _checks_by_name(evaluate_iads_chain(laydown, evt))
    assert by_name["IADS 目标链 blue_ucav_1"]["ok"] is True
    assert by_name["IADS 目标链 blue_ucav_2"]["ok"] is False


def test_acceptance_duplicate_launcher_assignment_fails():
    _spec, laydown = _build(REQ_TWO)
    base = _two_target_evt()
    extra = dict(base.bm_assignments[0], time=405.0, track_id="red_sam_launcher:3")
    base.bm_assignments.append(extra)
    by_name = _checks_by_name(evaluate_iads_chain(laydown, base))
    assert by_name["IADS 分配去重"]["ok"] is False
    assert "blue_ucav_1" in by_name["IADS 分配去重"]["detail"]


def test_acceptance_cantco_before_kill_fails_after_kill_unknown_ignored():
    _spec, laydown = _build(REQ_TWO)
    bad = _two_target_evt(
        bm_cantcos=[
            {"time": 395.0, "target": "blue_ucav_1", "assignee": "red_sam_launcher", "reason": "No Asset"},
            {"time": 520.0, "target": "unknown", "assignee": "red_sam_launcher", "reason": "No Master Track"},
        ]
    )
    by_name = _checks_by_name(evaluate_iads_chain(laydown, bad))
    assert by_name["IADS 击杀前 CANTCO"]["ok"] is False
    assert "blue_ucav_1" in by_name["IADS 击杀前 CANTCO"]["detail"]

    ok = _two_target_evt()
    by_name_ok = _checks_by_name(evaluate_iads_chain(laydown, ok))
    assert by_name_ok["IADS 击杀前 CANTCO"]["ok"] is True


def test_acceptance_parameterized_route_mismatch_fails():
    _spec, laydown = _build(REQ_NORTH)
    evt = _two_target_evt(
        sensor_detections=[{"time": 50.0, "actor": "red_ew_radar", "target": "blue_ucav", "sensor": "ew"}],
        bm_cues=[{"time": 60.0, "target": "blue_ucav", "actor_side": "red", "sensor_type": "EW"}],
        bm_assignments=[{"time": 400.0, "target": "blue_ucav", "target_side": "blue", "assigning_side": "red", "weapon_type": "sam", "track_id": "red_sam_launcher:1", "assigned_platform": "red_sam_launcher"}],
        bm_statuses=[
            {"time": 401.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_ucav"},
            {"time": 402.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_ucav"},
        ],
        fire_requests=[{"time": 403.0, "actor": "red_sam_launcher", "target": "blue_ucav"}],
        fires=[{"time": 410.0, "actor": "red_sam_launcher", "target": "blue_ucav"}],
        hits=[{"time": 430.0, "actor": "red_sam_launcher", "target": "blue_ucav", "result": "KILLED"}],
        bm_cantcos=[],
    )
    ok_checks = _checks_by_name(evaluate_iads_chain(laydown, evt))
    assert ok_checks["IADS 目标航路"]["ok"] is True
    assert all(check["ok"] for check in ok_checks.values()), [c for c in ok_checks.values() if not c["ok"]]

    target = _target(laydown)
    target.route[0].alt_m = 8000.0
    bad_checks = _checks_by_name(evaluate_iads_chain(laydown, evt))
    assert bad_checks["IADS 目标航路"]["ok"] is False


def test_parse_bm_assignment_track_prefix_and_cantco(tmp_path: Path):
    text = "\n".join(
        [
            "1522.0 BM_ASSIGNMENT_CREATION red_iads_cmdr blue_ucav_2 (blue) red_iads_cmdr (red) TrackId: red_sam_launcher:2 Start_Time: 1522 COMMANDED Truth: LLA: 34 119 0 Sensor_Type: EW Weapon_Type: sam Source_TrackId: red_iads_cmdr:2 Shoot-2",
            "581.0 BM_CANTCO_ASSIGNMENT red_sam_launcher blue_ucav_2 (blue) red_iads_cmdr (red) TrackId: red_sam_launcher:2 Start_Time: 537 mReason: No Master Track SourceTrackId: red_sam_launcher:2",
        ]
    )
    path = tmp_path / "events.evt"
    path.write_text(text, encoding="utf-8")
    summary = parse_evt(path)
    assert summary.bm_assignments[0]["assigned_platform"] == "red_sam_launcher"
    assert summary.bm_assignments[0]["assigned"] == "red_sam_launcher"
    assert summary.bm_assignments[0]["assigning"] == "red_iads_cmdr"
    assert summary.bm_cantcos[0]["target"] == "blue_ucav_2"
    assert summary.bm_cantcos[0]["reason"] == "No Master Track"
    assert summary.to_dict()["bm_cantcos"] == summary.bm_cantcos


# ---------------------------------------------------------------------------
# 真引擎
# ---------------------------------------------------------------------------


def _run_mission_text(tmp_path: Path, laydown: Laydown):
    from afsim_lg.afsim.runner import run_mission
    from afsim_lg.config import get_settings

    for fname, content in render(laydown).items():
        path = tmp_path / fname
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    result = run_mission(tmp_path, "main.txt", timeout_sec=300, settings=get_settings())
    assert result.ok, result.output[-1500:]
    assert not result.errors, result.errors
    evt_path = tmp_path / "output" / "events.evt"
    return evt_path.read_text(encoding="utf-8", errors="ignore"), parse_evt(evt_path)


def _assert_iads_ok(laydown: Laydown, evt) -> list[dict]:
    checks = evaluate_iads_chain(laydown, evt)
    assert checks
    failing = [check for check in checks if not check["ok"]]
    assert not failing, failing
    return checks


def test_iads_dedup_allows_salvo2_reengagement_after_miss_and_rejects_overlap():
    """二轮补射需在前轮脱靶/Havco 结算后；无结算重叠或同 Start_Time 判重复。"""
    _spec, laydown = _build(REQ_NORTH)

    def _salvo2_evt(assignments):
        return EvtSummary(
            sensor_detections=[
                {"time": 100.0, "actor": "red_ew_radar", "target": "blue_ucav", "sensor": "ew"}
            ],
            bm_cues=[
                {"time": 101.0, "target": "blue_ucav", "actor_side": "red", "sensor_type": "EW"}
            ],
            bm_assignments=assignments,
            bm_statuses=[
                {"time": 640.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_ucav"},
                {"time": 641.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_ucav"},
                {"time": 706.0, "status": "Havco", "asset": "red_sam_launcher", "target": "blue_ucav"},
                {"time": 712.0, "status": "Wilco", "asset": "red_sam_launcher", "target": "blue_ucav"},
                {"time": 713.0, "status": "Firing", "asset": "red_sam_launcher", "target": "blue_ucav"},
            ],
            fire_requests=[{"time": 642.0, "actor": "red_sam_launcher", "target": "blue_ucav"}],
            fires=[{"time": 643.0, "actor": "red_sam_launcher", "target": "blue_ucav"}],
            misses=[
                {"time": 700.0, "actor": "red_sam_launcher", "target": "blue_ucav", "result": "Target_proximity"},
                {"time": 705.0, "actor": "red_sam_launcher", "target": "blue_ucav", "result": "Target_proximity"},
            ],
            hits=[
                {"time": 738.0, "actor": "red_sam_launcher", "target": "blue_ucav", "result": "KILLED"}
            ],
            bm_cantcos=[],
        )

    def _assignment(time, track_suffix, start_time):
        return {
            "time": time,
            "target": "blue_ucav",
            "target_side": "blue",
            "assigning_side": "red",
            "weapon_type": "sam",
            "track_id": f"red_sam_launcher:{track_suffix}",
            "assigned_platform": "red_sam_launcher",
            "start_time": start_time,
        }

    # 正例：639 首轮分配 → 700/705 脱靶 + 706 Havco → 711 二轮补射 → 738 命中
    positive = _salvo2_evt([_assignment(639.0, 1, "639"), _assignment(711.0, 2, "711")])
    checks = _checks_by_name(evaluate_iads_chain(laydown, positive))
    assert checks["IADS 分配去重"]["ok"] is True, checks["IADS 分配去重"]
    assert checks["IADS 目标链 blue_ucav"]["ok"] is True, checks["IADS 目标链 blue_ucav"]
    assert checks["IADS 目标链 blue_ucav"]["detail"].find("639") >= 0
    assert all(check["ok"] for check in checks.values()), [c for c in checks.values() if not c["ok"]]

    # 反例 1：639 与 640 两条分配之间无 Havco/终端结算 → 并发重叠
    overlap = _salvo2_evt([_assignment(639.0, 1, "639"), _assignment(640.0, 2, "640")])
    overlap_checks = _checks_by_name(evaluate_iads_chain(laydown, overlap))
    assert overlap_checks["IADS 分配去重"]["ok"] is False
    assert "blue_ucav" in overlap_checks["IADS 分配去重"]["detail"]

    # 反例 2：同一 Start_Time 重复下发（即使其后有结算）仍判同轮重复
    same_start = _salvo2_evt([_assignment(639.0, 1, "639"), _assignment(711.0, 2, "639")])
    same_start_checks = _checks_by_name(evaluate_iads_chain(laydown, same_start))
    assert same_start_checks["IADS 分配去重"]["ok"] is False


def test_extract_iads_heading_preposition_inverts_entry_bearing():
    """往/向/朝表航向时起点在反方向；来向介词与无介词保持原方位语义。"""
    cases = [
        ("向西飞来", 90.0),
        ("朝南突防", 0.0),
        ("从正西飞来", 270.0),
        ("从正北 180 公里外飞来", 0.0),
        ("东北方向 150 公里外接近", 45.0),
    ]
    for phrase, expected in cases:
        spec, error = extract_requirement_spec(
            NODES + f"蓝方 1 架无人机{phrase}，仿真 900 秒。"
        )
        assert error == "", (phrase, error)
        fact = spec.iads[0]
        assert fact.target_bearing_deg == expected, (phrase, fact.target_bearing_deg)


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS P3-1 验证",
)
def test_engine_parameterized_north_180km_6000m_full_chain(tmp_path):
    _spec, laydown = _build(REQ_NORTH)
    evt_text, evt = _run_mission_text(tmp_path, laydown)
    checks = _assert_iads_ok(laydown, evt)
    by_name = _checks_by_name(checks)
    assert by_name["IADS 目标航路"]["ok"] is True
    assert "WEAPON_FIRED" in evt_text
    assert '"Any"' in render(laydown)["main.txt"]


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS P3-1 验证",
)
def test_engine_two_targets_all_assign_fire_terminal(tmp_path):
    _spec, laydown = _build(REQ_TWO)
    evt_text, evt = _run_mission_text(tmp_path, laydown)
    checks = _assert_iads_ok(laydown, evt)
    by_name = _checks_by_name(checks)
    for inst in ("blue_ucav_1", "blue_ucav_2"):
        assert by_name[f"IADS 目标链 {inst}"]["ok"] is True, by_name[f"IADS 目标链 {inst}"]
    assert by_name["IADS 分配去重"]["ok"] is True
    assert by_name["IADS 击杀前 CANTCO"]["ok"] is True
    assert evt_text.count("WEAPON_FIRED") >= 2
