"""真实 mission.exe 的探测证据链集成测试。"""

from pathlib import Path

import pytest

from afsim_lg.afsim.evt import find_evt, parse_evt
from afsim_lg.afsim.runner import run_mission
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract
from afsim_lg.acceptance.checks import evaluate, evaluate_behaviors
from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.behavior_compiler import compile_behaviors
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

SCENARIO = """platform_type BLUE_AIR WSF_PLATFORM
   side blue
   mover WSF_AIR_MOVER
   end_mover
end_platform_type

platform_type RED_RADAR WSF_PLATFORM
   side red
   sensor search WSF_GEOMETRIC_SENSOR
      frame_time 1 sec
      maximum_range 200 km
      reports_location
      ignore_same_side
      on
   end_sensor
end_platform_type

platform blue_jet BLUE_AIR
   route
      position 30:00:00n 120:00:00e altitude 10000 ft msl
         speed 300 kts
      position 30:20:00n 120:20:00e altitude 10000 ft msl
         speed 300 kts
   end_route
end_platform

platform red_radar RED_RADAR
   position 30:10:00n 120:10:00e altitude 0 ft msl
end_platform

event_output
   file output/events.evt
   enable PLATFORM_ADDED
   enable SENSOR_TRACK_INITIATED
   enable WEAPON_FIRED
   enable WEAPON_HIT
   enable PLATFORM_BROKEN
end_event_output

end_time 120 sec
"""


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(), reason="mission.exe not installed"
)
def test_detection_evidence_pipeline(tmp_path: Path):
    """雷达场景应产生探测事件，并通过全部确定性检查。"""
    (tmp_path / "output").mkdir()
    (tmp_path / "main.txt").write_text(SCENARIO, encoding="utf-8")

    result = run_mission(tmp_path)
    assert result.ok, result.errors

    evt_path = find_evt(tmp_path)
    assert evt_path is not None
    evt = parse_evt(evt_path)
    assert evt.platform_sides == {"blue_jet": "blue", "red_radar": "red"}
    assert len(evt.detections) == 1

    contract = ScenarioContract.model_validate(
        {
            "duration_sec": 120,
            "platforms": [
                {"side": "red", "domain": "ground", "count": 1},
                {"side": "blue", "domain": "air", "count": 1},
            ],
            "expectations": [
                {"kind": "detect", "actor_side": "red", "target_side": "blue", "min_count": 1}
            ],
        }
    )
    checks, evidence = evaluate(contract, SCENARIO, evt)
    assert all(c["ok"] for c in checks), checks
    assert evidence["detections"] == 1


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(), reason="mission.exe not installed"
)
def test_dynamic_sead_production_pipeline(tmp_path: Path):
    laydown = Laydown(
        scenario="动态 SEAD 生产闭环",
        duration_sec=30,
        radar_frequency_mhz=900.0,
        platforms=[
            PlatformSpec(
                name="red_ew",
                side="red",
                domain="ground",
                equipment=["radar", "esm", "jammer"],
                route=[Waypoint(lat=30.0, lon=120.05, alt_m=6, speed_kts=1)],
            ),
            PlatformSpec(
                name="blue_radar",
                side="blue",
                domain="ground",
                equipment=["radar"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=6, speed_kts=1)],
            ),
        ],
        behaviors=[
            BehaviorRule(
                id="red_dynamic_sead",
                source_quote="红方电子战飞机截获即干扰",
                actor=Selector(kind="group", platform_name="red_ew"),
                trigger=TriggerSpec(
                    type="on_detect",
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                macro_key="dynamic_sead_jamming",
                resolution="approximated",
            )
        ],
    )
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    files = render(laydown)
    assert "processor ecm WSF_SCRIPT_PROCESSOR" not in files["main.txt"]
    files["behavior.txt"] = compiled.fragment
    files["main.txt"] = merge_behavior(files["main.txt"], compiled.fragment)
    (tmp_path / "output").mkdir()
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")

    result = run_mission(tmp_path)
    assert result.ok, result.errors

    evt_path = find_evt(tmp_path)
    assert evt_path is not None
    evt = parse_evt(evt_path)
    checks = evaluate_behaviors(laydown, evt, files["main.txt"])
    assert any(row["actor"] == "red_ew" for row in evt.detections)
    assert any(row["jammer"] == "red_ew" for row in evt.jammings)
    assert max(row["js_db"] or 0.0 for row in evt.jammings) >= 10.0
    assert "DYNAMIC_SEAD_START" in result.output
    assert "bandwidth_hz=" in result.output
    assert all(check["ok"] for check in checks), checks


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(), reason="mission.exe not installed"
)
def test_cooperative_engagement_production_pipeline(tmp_path: Path):
    laydown = Laydown(
        scenario="A射B导生产闭环",
        duration_sec=90,
        platforms=[
            PlatformSpec(
                name="shooter",
                side="blue",
                equipment=["radar", "comm", "aam"],
                route=[
                    Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.0, lon=120.2, alt_m=8000, speed_kts=300),
                ],
            ),
            PlatformSpec(
                name="tracker",
                side="blue",
                equipment=["radar", "comm"],
                route=[
                    Waypoint(lat=30.0, lon=120.05, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.0, lon=120.25, alt_m=8000, speed_kts=300),
                ],
            ),
            PlatformSpec(
                name="target",
                side="red",
                route=[
                    Waypoint(lat=30.05, lon=120.1, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.05, lon=120.3, alt_m=8000, speed_kts=300),
                ],
            ),
        ],
        behaviors=[
            BehaviorRule(
                id="blue_coop",
                source_quote="蓝方A射B导",
                actor=Selector(kind="group", platform_name="shooter"),
                trigger=TriggerSpec(
                    type="on_in_range",
                    observer=Selector(kind="group", platform_name="tracker"),
                    target=Selector(kind="nearest_hostile", side="red"),
                ),
                macro_key="cooperative_engagement",
                resolution="exact",
            )
        ],
    )
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    files = render(laydown)
    assert "platform_type COOP_MISSILE" in files["main.txt"]
    assert "guide_to_truth false" in files["main.txt"]
    assert "uplink_required true" in files["main.txt"]
    files["behavior.txt"] = compiled.fragment
    files["main.txt"] = merge_behavior(files["main.txt"], compiled.fragment)
    (tmp_path / "output").mkdir()
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")

    result = run_mission(tmp_path)
    assert result.ok, result.errors

    evt_path = find_evt(tmp_path)
    assert evt_path is not None
    evt = parse_evt(evt_path)
    checks = evaluate_behaviors(laydown, evt, files["main.txt"])
    assert not [row for row in evt.detect_attempts if row["actor"] == "shooter"]
    assert any(row["actor"] == "tracker" for row in evt.detections)
    assert any(row["actor"] == "shooter" for row in evt.fires)
    assert any(row["actor"] == "shooter" for row in evt.hits)
    assert "COOP_FIRE" in result.output
    assert "COOP_UPLINK_START" in result.output
    assert all(check["ok"] for check in checks), checks


def test_emcon_check_ignores_passive_esm_detection_attempts(tmp_path: Path):
    """被动传感器 ESM 的 SENSOR_DETECTION_ATTEMPT 不应判定为雷达主动探测。"""
    evt_path = tmp_path / "emcon_esm.evt"
    evt_path.write_text(
        "\n".join(
            [
                "0.00000 PLATFORM_ADDED red_fighter RED_AIR Side: red",
                "0.00000 SENSOR_TURNED_ON red_fighter Sensor: esm Type: WSF_ESM_SENSOR",
                "10.00000 SENSOR_DETECTION_ATTEMPT red_fighter blue_destroyer Sensor: esm Mode: default Beam: 1 Rcvr->Tgt: Range: 70 km S/N: 15.0 Detected: 1",
                "100.00000 SENSOR_TURNED_ON red_fighter Sensor: radar Type: WSF_RADAR_SENSOR",
            ]
        ),
        encoding="utf-8",
    )
    evt = parse_evt(evt_path)
    assert evt.detect_attempts[0]["sensor"] == "esm"
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_fighter", side="red", role="fighter", equipment=["radar", "esm"]),
        ],
        behaviors=[
            BehaviorRule(
                id="emcon_ingress_1",
                source_quote="雷达静默，第 100 秒打开雷达",
                actor=Selector(kind="side", side="red"),
                initial_state=["emcon_radar_off"],
                trigger=TriggerSpec(type="on_time", time_sec=100.0),
                macro_key="emcon_ingress",
            )
        ],
    )
    main_txt = (
        "platform_type RED_AIR WSF_PLATFORM\n"
        "   sensor radar WSF_RADAR_SENSOR\n"
        "      off\n"
        "   end_sensor\n"
        "end_platform_type\n"
        "platform red_fighter RED_AIR\n"
        "end_platform\n"
    )
    checks = evaluate_behaviors(laydown, evt, main_txt)
    emcon_checks = [ck for ck in checks if ck["name"] == "行为开关机"]
    assert len(emcon_checks) == 1
    assert emcon_checks[0]["ok"] is True, emcon_checks[0]
