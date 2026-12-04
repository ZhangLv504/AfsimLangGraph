"""SEEK-01：雷达型主动导引头的资产、抽取、渲染与验收。"""

from __future__ import annotations

import pytest

from afsim_lg.acceptance.function_checks import _seeker_checks
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.assets import WeaponCatalog, default_weapon_catalog
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.weapons import _apply_weapon_models_spec
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, SeekerParams, Waypoint


@pytest.fixture(scope="module")
def weapons() -> WeaponCatalog:
    catalog = default_weapon_catalog()
    if not len(catalog):
        pytest.skip("需要 equip_data 编译产物 data/catalog/weapons.compiled.json")
    return catalog


def _seeker() -> SeekerParams:
    return SeekerParams(
        model_key="wp_pl_15",
        label="PL-15",
        kind="active_radar",
        range_km=22.224,
        frequency_mhz=9000.0,
        power_w=35.0,
        scan_interval_sec=1.0,
    )


def _laydown(seeker: SeekerParams | None = None) -> Laydown:
    return Laydown(
        scenario="seeker 测试",
        duration_sec=120,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                domain="air",
                equipment=["radar", "aam"],
                weapon_seeker=seeker,
            ),
            PlatformSpec(
                name="blue_target",
                side="blue",
                role="fighter",
                domain="air",
                equipment=["radar"],
                route=[
                    Waypoint(lat=30.3, lon=120.0, alt_m=8000, speed_kts=420),
                    Waypoint(lat=29.9, lon=120.0, alt_m=8000, speed_kts=420),
                ],
            ),
        ],
    )


def test_catalog_has_active_radar_seekers(weapons: WeaponCatalog) -> None:
    seekers = [
        seeker
        for weapon in weapons
        for seeker in weapon.seekers
        if seeker.kind == "active_radar"
    ]
    assert len(seekers) >= 200
    pl15 = weapons.get("wp_pl_15")
    assert pl15 is not None
    assert pl15.active_radar_seeker is not None
    assert pl15.active_radar_seeker.range_km == pytest.approx(22.224)
    assert pl15.active_radar_seeker.frequency_mhz == pytest.approx(9000.0)


def test_catalog_rejects_generic_terms(weapons: WeaponCatalog) -> None:
    assert weapons.find_mention("携带空空导弹") is None
    hit = weapons.find_mention("携带 PL-15")
    assert hit is not None and hit[0].key == "wp_pl_15"


def test_catalog_prefers_longest_model_alias(weapons: WeaponCatalog) -> None:
    hit = weapons.find_mention("携带 AIM-120C-5")
    assert hit is not None
    assert hit[0].key == "wp_aim_120c_5_amraam_p3i_2"


def test_extract_weapon_models_binds_side() -> None:
    spec, error = extract_requirement_spec(
        "红方 2 架歼-20 携带 PL-15，蓝方 2 架 F-35A 携带 AIM-120C，仿真 240 秒。"
    )
    assert error == ""
    assert {fact.side for fact in spec.weapon_models} == {"red", "blue"}
    assert {fact.weapon_family for fact in spec.weapon_models} == {"aam"}


def test_pass_binds_active_radar_seeker(weapons: WeaponCatalog) -> None:
    spec, _ = extract_requirement_spec("红方 2 架歼-20 携带 PL-15，仿真 240 秒。")
    laydown = Laydown(
        scenario="seek",
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                domain="air",
                equipment=["radar", "aam"],
            )
        ],
    )
    _apply_weapon_models_spec(laydown, spec)
    seeker = laydown.platforms[0].weapon_seeker
    assert seeker is not None
    assert seeker.kind == "active_radar"
    assert seeker.range_km == pytest.approx(22.224)


def test_render_emits_seeker_missile_and_weapon() -> None:
    text = render(_laydown(_seeker()))["main.txt"]
    assert "platform_type MISSILE_R22P224KM_F9000MHZ" in text
    assert "sensor seeker WSF_RADAR_SENSOR" in text
    assert "weapon aam AAM_R22P224KM_F9000MHZ" in text
    assert "antenna_pattern SEEKER_ANTENNA" in text
    assert "WSF_PERFECT_TRACKER" not in text


def test_render_keeps_perfect_tracker_without_seeker() -> None:
    text = render(_laydown())["main.txt"]
    assert "WSF_PERFECT_TRACKER" in text
    assert "sensor seeker" not in text


def test_seeker_checks_pass_when_track_precedes_hit() -> None:
    evt = EvtSummary()
    evt.fires = [{"time": 10.0, "actor": "red_fighter"}]
    evt.sensor_detections = [
        {"time": 12.0, "actor": "red_fighter_aam_1", "target": "blue_target", "sensor": "seeker"}
    ]
    evt.hits = [{"time": 40.0, "actor": "red_fighter_aam_1"}]
    checks = _seeker_checks(_laydown(_seeker()), evt)
    assert len(checks) == 1
    assert checks[0]["name"] == "导引头建迹"
    assert checks[0]["ok"] is True


def test_seeker_checks_fail_when_blind() -> None:
    evt = EvtSummary()
    evt.fires = [{"time": 10.0, "actor": "red_fighter"}]
    evt.hits = [{"time": 40.0, "actor": "red_fighter_aam_1"}]
    checks = _seeker_checks(_laydown(_seeker()), evt)
    assert len(checks) == 1
    assert checks[0]["ok"] is False


def test_seeker_checks_skip_without_launch() -> None:
    evt = EvtSummary()
    assert _seeker_checks(_laydown(_seeker()), evt) == []
