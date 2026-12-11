"""S46-2 事件解析与行为因果验收测试。"""

from types import SimpleNamespace

import pytest

from afsim_lg.acceptance.checks import evaluate, evaluate_behaviors
from afsim_lg.afsim.evt import EvtSummary, parse_air_states, parse_evt
from afsim_lg.contract import ScenarioContract
from afsim_lg.issues import classify_check, patch_context, retry_policy
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def selector(**values):
    return SimpleNamespace(**values)


def rule(
    *,
    rule_id="r1",
    macro=None,
    actor=None,
    target=None,
    initial=(),
    trigger_type="on_time",
    trigger_time=10.0,
    actions=None,
):
    if actions is None:
        actions = [SimpleNamespace(op="engage_target", target=target, sensor=None)]
    return SimpleNamespace(
        id=rule_id,
        source_quote="",
        macro_key=macro,
        actor=actor or selector(kind="platform_name", platform_name="red_fighter"),
        initial_state=list(initial),
        trigger=SimpleNamespace(
            type=trigger_type,
            time_sec=trigger_time,
            observer=None,
            target=None,
            range_km=None,
        ),
        actions=actions,
    )


def laydown_with(*behaviors):
    """当前 schema 尚未扩展 behaviors，用只读替身固定验收输入。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30, lon=120, alt_m=400)],
                weapon_range_km=40,
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                count=2,
                route=[Waypoint(lat=30.1, lon=120.1, alt_m=400)],
            ),
        ]
    )
    return SimpleNamespace(platforms=laydown.platforms, behaviors=list(behaviors))


def engaged_rule():
    return rule(
        macro="targeted_attack",
        target=selector(kind="slot", platform_name="blue_fighter", slot="leader"),
    )


def emcon_text(state="off"):
    return f"""
platform_type RED_FIGHTER WSF_PLATFORM
   sensor radar WSF_RADAR_SENSOR
      {state}
   end_sensor
end_platform_type
platform red_fighter RED_FIGHTER
   side red
   position 30:00:00.00n 120:00:00.00e altitude 400 m msl
end_platform
"""


def test_parse_sensor_switch_events_and_to_dict(tmp_path):
    path = tmp_path / "sensor.evt"
    path.write_text(
        "\n".join(
            [
                "0.00000 SENSOR_TURNED_OFF red_fighter Sensor: radar Type: WSF_RADAR_SENSOR",
                "10.00000 SENSOR_TURNED_ON red_fighter Sensor: radar Type: WSF_RADAR_SENSOR",
            ]
        ),
        encoding="utf-8",
    )

    summary = parse_evt(path)

    assert summary.sensor_events == [
        {"time": 0.0, "actor": "red_fighter", "sensor": "radar", "state": "off"},
        {"time": 10.0, "actor": "red_fighter", "sensor": "radar", "state": "on"},
    ]
    assert summary.to_dict()["sensor_events"] == summary.sensor_events
    assert summary.counts["SENSOR_TURNED_OFF"] == 1
    assert summary.counts["SENSOR_TURNED_ON"] == 1


def test_evaluate_evidence_contains_sensor_and_target_dimensions():
    evt = EvtSummary(
        sensor_events=[
            {"time": 0.0, "actor": "red_fighter", "sensor": "radar", "state": "off"}
        ],
        detections=[
            {"time": 5.0, "actor": "red_fighter", "target": "blue_fighter_1"}
        ],
        fires=[
            {"time": 6.0, "actor": "red_fighter", "target": "blue_fighter_1"}
        ],
    )

    _, evidence = evaluate(ScenarioContract(), "", evt)

    assert evidence["sensor_events"] == 1
    assert evidence["detections_by_target"] == {"blue_fighter_1": 1}
    assert evidence["fires_by_target"] == {"blue_fighter_1": 1}
    assert evidence["counts"]["SENSOR_TURNED_OFF"] == 0
    assert evidence["counts"]["SENSOR_TURNED_ON"] == 0


def test_engage_target_accepts_exact_slot_instance():
    evt = EvtSummary(
        fires=[
            {"time": 12.0, "actor": "red_fighter", "target": "blue_fighter_1"}
        ]
    )

    checks = evaluate_behaviors(laydown_with(engaged_rule()), evt, "")

    assert checks == [
        {
            "name": "行为目标",
            "ok": True,
            "detail": "r1：actor=red_fighter，实际发射目标=blue_fighter_1，精确匹配",
        }
    ]


@pytest.mark.parametrize(
    ("actor", "target", "fragment"),
    [
        ("blue_fighter_1", "blue_fighter_1", "存在越界发射"),
        ("red_fighter", "blue_fighter_2", "存在越界发射"),
    ],
)
def test_engage_target_rejects_wrong_actor_or_target(actor, target, fragment):
    evt = EvtSummary(fires=[{"time": 12.0, "actor": actor, "target": target}])

    checks = evaluate_behaviors(laydown_with(engaged_rule()), evt, "")

    assert checks[0]["name"] == "行为目标"
    assert checks[0]["ok"] is False
    assert fragment in checks[0]["detail"]


def test_engage_target_reports_missing_fire_evidence():
    checks = evaluate_behaviors(laydown_with(engaged_rule()), EvtSummary(), "")

    assert checks[0]["ok"] is False
    assert "证据不足" in checks[0]["detail"]


def test_counterattack_allows_fire_at_first_detection():
    behavior = rule(
        macro="detect_and_counterattack",
        initial=("hold_fire",),
        trigger_type="on_detect",
        trigger_time=None,
        target=selector(kind="trigger_target"),
    )
    evt = EvtSummary(
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"}],
        fires=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"}],
    )

    checks = evaluate_behaviors(laydown_with(behavior), evt, "")

    assert [check["name"] for check in checks] == ["行为目标", "行为时序"]
    assert all(check["ok"] for check in checks)
    assert "无偷跑" in checks[1]["detail"]


def test_counterattack_rejects_hold_fire_premature_fire():
    behavior = rule(
        macro="detect_and_counterattack",
        initial=("hold_fire",),
        trigger_type="on_detect",
        trigger_time=None,
        target=selector(kind="trigger_target"),
    )
    evt = EvtSummary(
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"}],
        fires=[
            {"time": 9.0, "actor": "red_fighter", "target": "blue_fighter_1"},
            {"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"},
        ],
    )

    checks = evaluate_behaviors(laydown_with(behavior), evt, "")
    timing = next(check for check in checks if check["name"] == "行为时序")

    assert timing["ok"] is False
    assert "偷跑" in timing["detail"]


def test_counterattack_reports_missing_detection_evidence():
    behavior = rule(
        macro="detect_and_counterattack",
        initial=("hold_fire",),
        trigger_type="on_detect",
        trigger_time=None,
        target=selector(kind="trigger_target"),
    )
    evt = EvtSummary(
        fires=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"}]
    )

    checks = evaluate_behaviors(laydown_with(behavior), evt, "")
    timing = next(check for check in checks if check["name"] == "行为时序")

    assert timing["ok"] is False
    assert "证据不足" in timing["detail"]


def test_targeted_attack_uses_trigger_target_when_action_omits_it():
    behavior = rule(
        macro="targeted_attack",
        actions=[SimpleNamespace(op="engage_target", target=None, sensor=None)],
    )
    behavior.trigger.target = selector(kind="group", platform_name="blue_fighter")
    evt = EvtSummary(
        fires=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"}]
    )
    checks = evaluate_behaviors(laydown_with(behavior), evt, "")
    target = next(check for check in checks if check["name"] == "行为目标")
    assert target["ok"] is True


def emcon_rule():
    return rule(
        macro="emcon_ingress",
        initial=("emcon_radar_off",),
        actions=[
            SimpleNamespace(op="sensor_off", sensor="radar", target=None),
            SimpleNamespace(op="sensor_on", sensor="radar", target=None),
        ],
    )


def test_emcon_accepts_initial_off_and_post_trigger_sensor_on():
    evt = EvtSummary(
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter_1",
                "detected": True,
            }
        ],
        sensor_events=[
            {"time": 10.0, "actor": "red_fighter", "sensor": "radar", "state": "on"}
        ],
    )

    checks = evaluate_behaviors(laydown_with(emcon_rule()), evt, emcon_text())

    assert checks[0]["name"] == "行为开关机"
    assert checks[0]["ok"] is True
    assert "初始 off" in checks[0]["detail"]


def test_emcon_accepts_blueprint_component_initial_off():
    evt = EvtSummary(
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter_1",
                "detected": True,
            }
        ],
        sensor_events=[
            {"time": 10.0, "actor": "red_fighter", "sensor": "radar", "state": "on"}
        ],
    )
    text = """
sensor RADAR_OFF WSF_RADAR_SENSOR
   off
end_sensor
platform_type RED_FIGHTER WSF_PLATFORM
   sensor radar RADAR_OFF
   end_sensor
end_platform_type
platform red_fighter RED_FIGHTER
   side red
   position 30:00:00.00n 120:00:00.00e altitude 400 m msl
end_platform
"""
    checks = evaluate_behaviors(laydown_with(emcon_rule()), evt, text)
    assert checks[0]["name"] == "行为开关机"
    assert checks[0]["ok"] is True


@pytest.mark.parametrize(
    ("text_state", "attempt_time", "sensor_events", "fragment"),
    [
        ("on", 10.0, [{"time": 10.0, "actor": "red_fighter", "sensor": "radar", "state": "on"}], "初始传感器未关闭"),
        (
            "off",
            9.0,
            [{"time": 10.0, "actor": "red_fighter", "sensor": "radar", "state": "on"}],
            "触发前",
        ),
        ("off", 10.0, [], "没有 SENSOR_TURNED_ON"),
    ],
)
def test_emcon_rejects_bad_initial_state_or_causality(
    text_state, attempt_time, sensor_events, fragment
):
    evt = EvtSummary(
        detect_attempts=[
            {
                "time": attempt_time,
                "actor": "red_fighter",
                "target": "blue_fighter_1",
                "detected": True,
            }
        ],
        sensor_events=sensor_events,
    )

    checks = evaluate_behaviors(
        laydown_with(emcon_rule()), evt, emcon_text(text_state)
    )

    assert checks[0]["ok"] is False
    assert fragment in checks[0]["detail"]


def test_emcon_reports_insufficient_initial_and_trigger_evidence():
    checks = evaluate_behaviors(laydown_with(emcon_rule()), EvtSummary(), "")

    assert checks[0]["ok"] is False
    assert "证据不足" in checks[0]["detail"]


def sustained_emcon_rule():
    return rule(
        macro="emcon_ingress",
        initial=("emcon_radar_off",),
        trigger_type="on_start",
        trigger_time=None,
        actions=[SimpleNamespace(op="sensor_off", sensor="radar", target=None)],
    )


def test_sustained_emcon_accepts_initial_off_with_zero_detections_and_no_turn_on():
    checks = evaluate_behaviors(
        laydown_with(sustained_emcon_rule()),
        EvtSummary(),
        emcon_text("off"),
    )

    assert len(checks) == 1
    assert checks[0]["name"] == "行为开关机"
    assert checks[0]["ok"] is True
    assert "持续静默" in checks[0]["detail"]


@pytest.mark.parametrize(
    ("text_state", "detect_attempts", "sensor_events", "fragment"),
    [
        ("on", [], [], "初始传感器未关闭"),
        (
            "off",
            [{"time": 12.0, "actor": "red_fighter", "target": "blue_fighter_1", "detected": False}],
            [],
            "主动探测",
        ),
        (
            "off",
            [],
            [{"time": 12.0, "actor": "red_fighter", "sensor": "radar", "state": "on"}],
            "SENSOR_TURNED_ON",
        ),
    ],
)
def test_sustained_emcon_rejects_initial_on_active_detect_or_turn_on(
    text_state, detect_attempts, sensor_events, fragment
):
    evt = EvtSummary(
        detect_attempts=detect_attempts,
        sensor_events=sensor_events,
    )
    checks = evaluate_behaviors(
        laydown_with(sustained_emcon_rule()),
        evt,
        emcon_text(text_state),
    )

    assert checks[0]["name"] == "行为开关机"
    assert checks[0]["ok"] is False
    assert fragment in checks[0]["detail"]


def dynamic_sead_rule(*, bandwidth_mhz=None):
    return rule(
        rule_id="red_dynamic_sead",
        macro="dynamic_sead_jamming",
        actor=selector(kind="group", platform_name="red_ew"),
        trigger_type="on_detect",
        trigger_time=None,
        actions=[
            SimpleNamespace(
                op="jam_on", weapon="jammer", bandwidth_mhz=bandwidth_mhz, target=None
            )
        ],
    )


def dynamic_sead_laydown():
    return SimpleNamespace(
        platforms=[
            PlatformSpec(
                name="red_ew",
                side="red",
                equipment=["esm", "jammer"],
                route=[Waypoint(lat=30.0, lon=120.05, alt_m=6)],
            ),
            PlatformSpec(
                name="blue_radar",
                side="blue",
                equipment=["radar"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=6)],
            ),
        ],
        behaviors=[dynamic_sead_rule()],
    )


def test_dynamic_sead_accepts_detection_before_jamming_and_high_jn():
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "blue_radar": "blue"},
        sensor_detections=[
            {"time": 2.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 47.3555}
        ],
    )

    checks = evaluate_behaviors(dynamic_sead_laydown(), evt, "")

    assert checks == [
        {
            "name": "行为干扰",
            "ok": True,
            "detail": "red_dynamic_sead：首次截获 2s，首次干扰 2s，最大 Noise_J/N 47.3555 dB，带宽 航迹脉宽解算（1/PW）",
        }
    ]


def test_atomic_jam_on_is_not_subject_to_sead_esm_causality():
    """原子 jam_on（macro_key=None）只按 JAMMING_ATTEMPT 事件验收（行为原子），
    不套 dynamic_sead 的 ESM 截获因果链——原子干扰平台未必配 ESM，
    套用 SEAD 要求会让合法原子干扰永远无法通过（L2/E2 真模型实测）。"""
    atomic_rule = rule(
        rule_id="atomic_jam",
        macro=None,
        trigger_type="on_interval",
        actions=[
            SimpleNamespace(op="jam_on", weapon="jammer", bandwidth_mhz=None, target=None)
        ],
    )
    evt = EvtSummary(
        platform_sides={"red_fighter": "red", "blue_fighter": "blue"},
        jammings=[
            {"time": 12.0, "jammer": "red_fighter", "victim": "blue_fighter", "js_db": 15.0}
        ],
    )

    checks = evaluate_behaviors(laydown_with(atomic_rule), evt, "")

    assert not any(check["name"] == "行为干扰" for check in checks)
    atomic = [check for check in checks if check["name"] == "行为原子"]
    assert atomic and all(check["ok"] for check in atomic), checks


@pytest.mark.parametrize(
    ("detections", "jammings", "fragment"),
    [
        ([], [{"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 47.0}], "缺少 ESM"),
        ([{"time": 2.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}], [], "缺少 JAMMING_ATTEMPT"),
        (
            [{"time": 3.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}],
            [{"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 47.0}],
            "前没有对应 ESM 截获事件",
        ),
        (
            [{"time": 2.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}],
            [{"time": 2.0, "jammer": "red_ew", "victim": "other_radar", "js_db": 47.0}],
            "前没有对应 ESM 截获事件",
        ),
        (
            [{"time": 2.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}],
            [{"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 9.9}],
            "< 10 dB",
        ),
    ],
)
def test_dynamic_sead_rejects_missing_or_wrong_causal_evidence(
    detections, jammings, fragment
):
    evt = EvtSummary(
        platform_sides={
            "red_ew": "red",
            "blue_radar": "blue",
            "other_radar": "blue",
        },
        sensor_detections=detections,
        jammings=jammings,
    )

    checks = evaluate_behaviors(dynamic_sead_laydown(), evt, "")

    assert checks[0]["ok"] is False
    assert fragment in checks[0]["detail"]


def test_dynamic_sead_reports_manual_bandwidth_source():
    laydown = dynamic_sead_laydown()
    laydown.behaviors = [dynamic_sead_rule(bandwidth_mhz=5.0)]
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "blue_radar": "blue"},
        sensor_detections=[
            {"time": 2.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 47.0}
        ],
    )

    checks = evaluate_behaviors(laydown, evt, "")

    assert checks[0]["ok"] is True
    assert "带宽 5 MHz（手动配置）" in checks[0]["detail"]


def test_dynamic_sead_rejects_target_outside_rule_selector():
    laydown = dynamic_sead_laydown()
    laydown.behaviors[0].trigger.target = selector(
        kind="group", platform_name="blue_radar"
    )
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "other_radar": "blue"},
        sensor_detections=[
            {"time": 1.0, "actor": "red_ew", "target": "other_radar", "sensor": "esm"}
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "other_radar", "js_db": 47.0}
        ],
    )

    checks = evaluate_behaviors(laydown, evt, "")

    assert checks[0]["ok"] is False
    assert "不匹配规则选择器" in checks[0]["detail"]


def test_dynamic_sead_jn_ignores_unrelated_jammer_events():
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "blue_radar": "blue", "other_jammer": "red"},
        sensor_detections=[
            {"time": 1.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"}
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 5.0},
            {"time": 2.0, "jammer": "other_jammer", "victim": "blue_radar", "js_db": 50.0},
        ],
    )

    checks = evaluate_behaviors(dynamic_sead_laydown(), evt, "")

    assert checks[0]["ok"] is False
    assert "5 dB < 10 dB" in checks[0]["detail"]


def test_dynamic_sead_accepts_external_esm_observer():
    laydown = dynamic_sead_laydown()
    laydown.platforms.append(
        PlatformSpec(
            name="red_observer",
            side="red",
            equipment=["esm"],
            route=[Waypoint(lat=30.0, lon=120.05, alt_m=6)],
        )
    )
    laydown.behaviors[0].trigger.observer = selector(
        kind="group", platform_name="red_observer"
    )
    evt = EvtSummary(
        platform_sides={
            "red_ew": "red",
            "red_observer": "red",
            "blue_radar": "blue",
        },
        sensor_detections=[
            {"time": 1.0, "actor": "red_observer", "target": "blue_radar", "sensor": "esm"}
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 47.0}
        ],
    )

    checks = evaluate_behaviors(laydown, evt, "")

    assert checks[0]["ok"] is True


def test_dynamic_sead_rejects_non_hostile_target_without_explicit_side():
    laydown = dynamic_sead_laydown()
    laydown.platforms.append(
        PlatformSpec(
            name="red_friendly",
            side="red",
            equipment=["radar"],
            route=[Waypoint(lat=30.0, lon=120.04, alt_m=6)],
        )
    )
    laydown.behaviors[0].trigger.target = selector(kind="nearest_hostile")
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "red_friendly": "red"},
        sensor_detections=[
            {"time": 1.0, "actor": "red_ew", "target": "red_friendly", "sensor": "esm"}
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "red_friendly", "js_db": 47.0}
        ],
    )

    checks = evaluate_behaviors(laydown, evt, "")

    assert checks[0]["ok"] is False
    assert "不是可确认的敌方目标" in checks[0]["detail"]


def test_dynamic_sead_requires_each_actor_to_reach_jn_threshold():
    laydown = dynamic_sead_laydown()
    laydown.platforms.append(
        PlatformSpec(
            name="red_ew_2",
            side="red",
            equipment=["esm", "jammer"],
            route=[Waypoint(lat=30.0, lon=120.06, alt_m=6)],
        )
    )
    laydown.behaviors[0].actor = selector(kind="side", side="red")
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "red_ew_2": "red", "blue_radar": "blue"},
        sensor_detections=[
            {"time": 1.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"},
            {"time": 1.0, "actor": "red_ew_2", "target": "blue_radar", "sensor": "esm"},
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_ew", "victim": "blue_radar", "js_db": 5.0},
            {"time": 2.0, "jammer": "red_ew_2", "victim": "blue_radar", "js_db": 50.0},
        ],
    )

    checks = evaluate_behaviors(laydown, evt, "")

    assert checks[0]["ok"] is False
    assert "red_ew 最大 Noise_J/N 5 dB < 10 dB" in checks[0]["detail"]


def low_altitude_rule():
    return rule(
        macro="low_alt_penetration",
        actor=selector(kind="platform_name", platform_name="blue_fighter_1"),
        actions=[SimpleNamespace(op="set_altitude_profile", profile="low", target=None)],
    )


def test_low_altitude_checks_corresponding_generated_platform():
    text = """
platform blue_fighter_1 BLUE_FIGHTER
   side blue
   position 30:00:00.00n 120:00:00.00e altitude 400 m msl
end_platform
"""

    checks = evaluate_behaviors(laydown_with(low_altitude_rule()), EvtSummary(), text)

    assert checks[0]["name"] == "行为低空"
    assert checks[0]["ok"] is True
    assert "400 m msl" in checks[0]["detail"]


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        (
            "platform red_fighter RED_FIGHTER\n"
            "   position 30:00:00.00n 120:00:00.00e altitude 400 m msl\n"
            "end_platform\n",
            "缺少平台块",
        ),
        (
            "platform blue_fighter_1 BLUE_FIGHTER\n"
            "   position 30:00:00.00n 120:00:00.00e altitude 8000 m msl\n"
            "end_platform\n",
            "高度不是 400 m msl",
        ),
    ],
)
def test_low_altitude_rejects_wrong_platform_or_height(text, fragment):
    checks = evaluate_behaviors(laydown_with(low_altitude_rule()), EvtSummary(), text)

    assert checks[0]["ok"] is False
    assert fragment in checks[0]["detail"]


@pytest.mark.parametrize(
    ("name", "code", "action"),
    [
        ("行为编译", "BEHAVIOR_COMPILER", "abort"),
        ("行为编译器", "BEHAVIOR_COMPILER", "abort"),
        ("行为目标", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为时序", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为开关机", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为低空", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为协同", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为机动", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为干扰", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为通联", "BEHAVIOR_CAUSALITY", "repair"),
        ("行为片段", "BEHAVIOR_FRAGMENT", "skip"),
    ],
)
def test_behavior_issue_classification(name, code, action):
    issue = classify_check({"name": name, "ok": False, "detail": "失败"})

    assert issue.code == code
    assert issue.path == ("behavior.txt" if code == "BEHAVIOR_FRAGMENT" else "behaviors")
    assert retry_policy([issue], mission_ok=True).action == action


def test_behavior_causality_patch_fields_are_routed():
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30, lon=120, alt_m=400)],
                weapon_range_km=40,
            )
        ]
    )
    issue = classify_check({"name": "行为目标", "ok": False, "detail": "打错目标"})

    context = patch_context(laydown, [issue])

    assert context["platforms"][0]["equipment"] == ["radar", "aam"]
    assert context["platforms"][0]["route"][0]["alt_m"] == 400.0
    assert context["platforms"][0]["weapon_range_km"] == 40.0


def test_parse_message_type_and_track_id_preserves_existing_fields(tmp_path):
    path = tmp_path / "messages.evt"
    path.write_text(
        "\n".join(
            [
                "0.85795 MESSAGE_TRANSMITTED red_fighter_1 System: datalink "
                "Number: 26 Type: WSF_TRACK_MESSAGE TrackId: red_fighter_1.1",
                "0.85795 MESSAGE_RECEIVED red_fighter_2 System: datalink "
                "Number: 26 Type: WSF_TRACK_MESSAGE TrackId: red_fighter_1.1",
                "1.00000 MESSAGE_RECEIVED red_fighter_2 System: datalink Number: 27",
            ]
        ),
        encoding="utf-8",
    )

    messages = parse_evt(path).messages

    assert messages[0] == {
        "time": 0.85795,
        "actor": "red_fighter_1",
        "system": "datalink",
        "number": 26,
        "type": "WSF_TRACK_MESSAGE",
        "track_id": "red_fighter_1.1",
        "direction": "tx",
    }
    assert messages[1]["direction"] == "rx"
    assert messages[1]["track_id"] == "red_fighter_1.1"
    assert messages[2]["type"] == ""
    assert messages[2]["track_id"] == ""


def test_parse_air_states_sorts_fields_and_thins_to_240_samples():
    from afsim_lg.afsim.evt import MAX_AIR_SAMPLES

    text = (
        "noise before\n"
        "AIR_TELEM 6 name=red_fighter_2 lat=30.02 lon=120.01 alt=8000 "
        "speed=205.778 heading=1.1e1\n"
        "AIR_TELEM 4 name=red_fighter_2 lat=30.01 lon=120 alt=8000 "
        "speed=205.778 heading=0\n"
        "AIR_TELEM 4 name=red_fighter_1 lat=29.99 lon=119.99 alt=9000 "
        "speed=200 heading=359.5\n"
    )

    states = parse_air_states(text)

    assert [row["time"] for row in states["red_fighter_2"]] == [4.0, 6.0]
    assert states["red_fighter_2"][0] == {
        "time": 4.0,
        "name": "red_fighter_2",
        "lat": 30.01,
        "lon": 120.0,
        "alt_m": 8000.0,
        "speed": 205.778,
        "heading": 0.0,
    }
    assert states["red_fighter_2"][1]["heading"] == 11.0
    assert states["red_fighter_1"][0]["alt_m"] == 9000.0

    many = "".join(
        f"AIR_TELEM {index} name=red_fighter_2 lat=30 lon=120 alt=8000 "
        "speed=200 heading=0\n"
        for index in range(MAX_AIR_SAMPLES * 2)
    )
    thinned = parse_air_states(many)["red_fighter_2"]
    assert len(thinned) == MAX_AIR_SAMPLES == 240
    assert thinned[0]["time"] == 0.0
    assert thinned[-1]["time"] == float(MAX_AIR_SAMPLES * 2 - 1)


def wingman_cover_rule():
    return rule(
        rule_id="cover",
        macro="wingman_cover",
        actor=selector(
            kind="slot", platform_name="red_fighter", slot="wingman"
        ),
        trigger_type="on_track_received",
        trigger_time=None,
        actions=[
            SimpleNamespace(op="share_track", target=None, sensor=None),
            SimpleNamespace(op="maneuver_escort", target=None, sensor=None),
        ],
    )


def wingman_laydown(behavior=None, roles=("leader", "wingman")):
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=2,
                member_roles=list(roles),
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30, lon=120, alt_m=8000)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                count=2,
                route=[Waypoint(lat=30.1, lon=120.1, alt_m=8000)],
            ),
        ]
    )
    return SimpleNamespace(
        platforms=laydown.platforms,
        behaviors=[behavior or wingman_cover_rule()],
    )


def track_message(
    time,
    actor,
    direction,
    *,
    number=26,
    message_type="WSF_TRACK_MESSAGE",
    track_id="red_fighter_1.1",
):
    return {
        "time": time,
        "actor": actor,
        "system": "datalink",
        "number": number,
        "type": message_type,
        "track_id": track_id,
        "direction": direction,
    }


def cover_messages():
    return [
        track_message(1.0, "red_fighter_1", "tx"),
        track_message(1.0, "red_fighter_2", "rx"),
    ]


def cover_evt(*, fire_time=1.0, messages=None):
    return EvtSummary(
        messages=cover_messages() if messages is None else messages,
        fires=[
            {
                "time": fire_time,
                "actor": "red_fighter_2",
                "target": "blue_fighter_1",
            }
        ],
    )


def air_sample(name, time, *, lat=30.0, lon=120.0, heading=0.0, alt_m=8000.0):
    return {
        "time": time,
        "name": name,
        "lat": lat,
        "lon": lon,
        "alt_m": alt_m,
        "speed": 205.778,
        "heading": heading,
    }


def cover_air_samples():
    return {
        "red_fighter_2": [
            air_sample("red_fighter_2", 1.0),
            air_sample("red_fighter_2", 3.0, lat=30.01, heading=10.0),
        ],
        "red_fighter_1": [
            air_sample("red_fighter_1", 1.0, lat=30.005),
            air_sample("red_fighter_1", 3.0, lat=30.005),
        ],
    }


def test_wingman_cover_accepts_paired_track_fire_timing_and_maneuver():
    checks = evaluate_behaviors(
        wingman_laydown(), cover_evt(), "", cover_air_samples()
    )

    assert [check["name"] for check in checks] == ["行为协同", "行为机动"]
    assert all(check["ok"] for check in checks)
    assert "red_fighter_1→red_fighter_2" in checks[0]["detail"]
    assert "Number=26" in checks[0]["detail"]
    assert "TrackId=red_fighter_1.1" in checks[0]["detail"]
    assert "发射不早于收航迹" in checks[0]["detail"]
    assert "机动且保持伴随" in checks[1]["detail"]


def test_wingman_cover_rejects_fire_before_first_received_track():
    checks = evaluate_behaviors(
        wingman_laydown(), cover_evt(fire_time=0.5), "", cover_air_samples()
    )

    assert checks[0]["name"] == "行为协同"
    assert checks[0]["ok"] is False
    assert "发射早于收到航迹" in checks[0]["detail"]


@pytest.mark.parametrize(
    ("row_index", "field", "value"),
    [
        (0, "actor", "red_fighter_2"),
        (1, "actor", "red_fighter_1"),
        (1, "number", 27),
        (1, "direction", "tx"),
        (1, "track_id", "red_fighter_1.2"),
        (0, "type", "WSF_COMMAND_MESSAGE"),
        (1, "track_id", ""),
    ],
)
def test_wingman_cover_requires_matching_valid_track_message_pair(
    row_index, field, value
):
    messages = cover_messages()
    messages[row_index][field] = value

    checks = evaluate_behaviors(
        wingman_laydown(), cover_evt(messages=messages), "", cover_air_samples()
    )

    assert checks[0]["name"] == "行为协同"
    assert checks[0]["ok"] is False
    assert "证据不足" in checks[0]["detail"]
    assert checks[1]["ok"] is False
    assert "无法确定触发时刻" in checks[1]["detail"]


def test_wingman_cover_derives_leader_from_declared_member_roles():
    behavior = wingman_cover_rule()
    messages = [
        track_message(1.0, "red_fighter_2", "tx", track_id="red_fighter_2.1"),
        track_message(1.0, "red_fighter_1", "rx", track_id="red_fighter_2.1"),
    ]
    samples = {
        "red_fighter_1": [
            air_sample("red_fighter_1", 1.0),
            air_sample("red_fighter_1", 3.0, lat=30.01),
        ],
        "red_fighter_2": [
            air_sample("red_fighter_2", 1.0, lat=30.005),
            air_sample("red_fighter_2", 3.0, lat=30.005),
        ],
    }
    evt = EvtSummary(
        messages=messages,
        fires=[{"time": 1.0, "actor": "red_fighter_1", "target": "blue_fighter_1"}],
    )

    checks = evaluate_behaviors(
        wingman_laydown(behavior, roles=("wingman", "leader")),
        evt,
        "",
        samples,
    )

    assert all(check["ok"] for check in checks)
    assert "red_fighter_2→red_fighter_1" in checks[0]["detail"]


def test_wingman_cover_rejects_actor_not_declared_as_wingman():
    behavior = wingman_cover_rule()
    behavior.actor = selector(
        kind="platform_name", platform_name="red_fighter_1"
    )

    checks = evaluate_behaviors(
        wingman_laydown(behavior), cover_evt(), "", cover_air_samples()
    )

    assert [check["name"] for check in checks] == ["行为协同", "行为机动"]
    assert all(not check["ok"] for check in checks)
    assert all("不是 wingman" in check["detail"] for check in checks)


def test_wingman_cover_reports_missing_fire_evidence():
    checks = evaluate_behaviors(
        wingman_laydown(), EvtSummary(messages=cover_messages()), "", cover_air_samples()
    )

    assert checks[0]["ok"] is False
    assert "证据不足" in checks[0]["detail"]
    assert "没有 WEAPON_FIRED" in checks[0]["detail"]


@pytest.mark.parametrize(
    ("samples", "fragment"),
    [
        (
            {
                "red_fighter_2": [
                    air_sample("red_fighter_2", 1.0),
                    air_sample("red_fighter_2", 3.0, lat=30.001, heading=2.0),
                ],
                "red_fighter_1": [
                    air_sample("red_fighter_1", 1.0),
                    air_sample("red_fighter_1", 3.0),
                ],
            },
            "未超过 >500m 或 >5deg",
        ),
        (
            {
                "red_fighter_2": [
                    air_sample("red_fighter_2", 1.0),
                    air_sample("red_fighter_2", 3.0, lat=30.01),
                ],
                "red_fighter_1": [
                    air_sample("red_fighter_1", 1.0, lon=120.6),
                    air_sample("red_fighter_1", 3.0, lon=120.6),
                    air_sample("red_fighter_1", 100.0, lat=30.01),
                ],
            },
            ">50km",
        ),
    ],
)
def test_wingman_cover_rejects_insufficient_maneuver_or_lost_cover(
    samples, fragment
):
    checks = evaluate_behaviors(
        wingman_laydown(), cover_evt(), "", samples
    )

    assert checks[0]["ok"] is True
    assert checks[1]["name"] == "行为机动"
    assert checks[1]["ok"] is False
    assert fragment in checks[1]["detail"]


def test_wingman_cover_accepts_heading_only_maneuver_across_north():
    samples = {
        "red_fighter_2": [
            air_sample("red_fighter_2", 1.0, heading=359.0),
            air_sample("red_fighter_2", 3.0, heading=10.0),
        ],
        "red_fighter_1": [
            air_sample("red_fighter_1", 1.0),
            air_sample("red_fighter_1", 3.0),
        ],
    }

    checks = evaluate_behaviors(
        wingman_laydown(), cover_evt(), "", samples
    )

    assert checks[1]["ok"] is True
    assert "最大航向变化 11.0deg" in checks[1]["detail"]


@pytest.mark.parametrize(
    "samples",
    [
        None,
        {"red_fighter_2": cover_air_samples()["red_fighter_2"]},
        {"red_fighter_1": cover_air_samples()["red_fighter_1"]},
        {
            "red_fighter_2": [
                air_sample("red_fighter_2", 0.5),
                air_sample("red_fighter_2", 1.0, lat=30.01),
            ],
            "red_fighter_1": cover_air_samples()["red_fighter_1"],
        },
    ],
)
def test_wingman_cover_reports_insufficient_air_evidence(samples):
    checks = evaluate_behaviors(
        wingman_laydown(), cover_evt(), "", samples
    )

    assert checks[0]["ok"] is True
    assert checks[1]["name"] == "行为机动"
    assert checks[1]["ok"] is False
    assert "证据不足" in checks[1]["detail"]


def cooperative_laydown_and_rule():
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="shooter", side="blue", equipment=["radar", "comm", "aam"]),
            PlatformSpec(name="tracker", side="blue", equipment=["radar", "comm"]),
            PlatformSpec(name="target", side="red"),
        ]
    )
    coop_rule = rule(
        rule_id="coop",
        macro="cooperative_engagement",
        actor=selector(kind="group", platform_name="shooter"),
        trigger_type="on_in_range",
        trigger_time=None,
        actions=[SimpleNamespace(op="engage_target", target=None)],
    )
    coop_rule.trigger.observer = selector(kind="group", platform_name="tracker")
    coop_rule.trigger.target = selector(kind="nearest_hostile", side="red")
    laydown.behaviors = [coop_rule]
    return laydown, coop_rule


def test_cooperative_engagement_accepts_full_uplink_chain():
    laydown, coop_rule = cooperative_laydown_and_rule()
    evt = EvtSummary(
        platform_types={"shooter_aam_1": "COOP_MISSILE"},
        detections=[{"time": 0.0, "actor": "tracker", "target": "target"}],
        fires=[{"time": 1.0, "actor": "shooter", "target": "target"}],
        hits=[{"time": 20.0, "actor": "shooter", "target": "target", "result": "KILLED"}],
        track_updates=[
            {"time": 2.0, "actor": "shooter_aam_1", "target": "target", "source_track_id": "tracker.1", "event": "LOCAL_TRACK_UPDATED"},
            {"time": 19.0, "actor": "shooter_aam_1", "target": "target", "source_track_id": "tracker.1", "event": "LOCAL_TRACK_UPDATED"},
        ],
    )

    checks = evaluate_behaviors(
        laydown, evt, "guide_to_truth false uplink_required true"
    )

    coop_check = next(check for check in checks if check["name"] == "行为协同")
    assert coop_check["ok"] is True
    assert "2 次上行更新" in coop_check["detail"]


def test_cooperative_engagement_rejects_shooter_radar_and_short_uplink_chain():
    laydown, coop_rule = cooperative_laydown_and_rule()
    evt = EvtSummary(
        platform_types={"shooter_aam_1": "COOP_MISSILE"},
        detections=[{"time": 0.0, "actor": "tracker", "target": "target"}],
        detect_attempts=[{"time": 0.0, "actor": "shooter", "target": "target"}],
        fires=[{"time": 1.0, "actor": "shooter", "target": "target"}],
        hits=[{"time": 20.0, "actor": "shooter", "target": "target", "result": "KILLED"}],
        track_updates=[
            {"time": 19.0, "actor": "shooter_aam_1", "target": "target", "source_track_id": "tracker.1", "event": "LOCAL_TRACK_UPDATED"},
        ],
    )

    checks = evaluate_behaviors(
        laydown, evt, "guide_to_truth false uplink_required true"
    )

    coop_check = next(check for check in checks if check["name"] == "行为协同")
    assert coop_check["ok"] is False
    assert "A 机出现雷达" in coop_check["detail"]
    assert "至少需要 2 次" in coop_check["detail"]


def test_parse_cooperative_track_updates_preserves_source(tmp_path):
    path = tmp_path / "coop.evt"
    path.write_text(
        "0.00000 PLATFORM_ADDED shooter_aam_1 Type: COOP_MISSILE Side: blue\n"
        "2.00000 LOCAL_TRACK_UPDATED shooter_aam_1 target TrackId: shooter_aam_1.1 Source_TrackId: tracker.1\n",
        encoding="utf-8",
    )

    summary = parse_evt(path)

    assert summary.platform_types == {"shooter_aam_1": "COOP_MISSILE"}
    assert summary.track_updates[0]["source_track_id"] == "tracker.1"


def test_dynamic_sead_ignores_same_side_rf_coupling_jamming():
    """#80 动态 SEAD 验收应忽略 AFSIM 物理层同频耦合到友机雷达的 JAMMING_ATTEMPT。"""
    from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_j16d", side="red", role="ew_aircraft", count=2, equipment=["esm", "jammer"]),
            PlatformSpec(name="blue_sam", side="blue", role="sam_site", domain="ground", equipment=["radar", "sam"]),
        ],
        behaviors=[
            BehaviorRule(
                id="dynamic_sead_1",
                source_quote="动态电子压制",
                actor=Selector(kind="group", platform_name="red_j16d"),
                trigger=TriggerSpec(type="on_detect", target=Selector(kind="nearest_hostile", side="blue")),
                macro_key="dynamic_sead_jamming",
                resolution="approximated",
            )
        ],
    )
    evt = EvtSummary(
        platform_sides={"red_j16d_1": "red", "red_j16d_2": "red", "blue_sam": "blue"},
        sensor_detections=[
            {"time": 1.0, "actor": "red_j16d_1", "target": "blue_sam", "sensor": "esm"},
            {"time": 1.0, "actor": "red_j16d_2", "target": "blue_sam", "sensor": "esm"},
        ],
        detections=[
            {"time": 1.0, "actor": "red_j16d_1", "target": "blue_sam", "sensor": "esm"},
            {"time": 1.0, "actor": "red_j16d_2", "target": "blue_sam", "sensor": "esm"},
        ],
        jammings=[
            {"time": 2.0, "jammer": "red_j16d_1", "victim": "red_j16d_2", "js_db": 5.0},
            {"time": 2.0, "jammer": "red_j16d_1", "victim": "blue_sam", "js_db": 25.0},
            {"time": 2.0, "jammer": "red_j16d_2", "victim": "blue_sam", "js_db": 22.0},
        ],
    )
    checks = evaluate_behaviors(laydown, evt, "")
    jam_checks = [c for c in checks if c["name"] == "行为干扰"]
    assert len(jam_checks) == 1
    assert jam_checks[0]["ok"] is True, jam_checks[0]


def test_message_report_check_verifies_causality_and_periodic_ticks():
    from afsim_lg.domain.tactics import ActionSpec, BehaviorRule, Selector, TriggerSpec

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_uav", side="red", role="uav", domain="air", equipment=["radar", "comm"]),
            PlatformSpec(name="red_cmd", side="red", role="command_post", domain="ground", equipment=["comm"]),
        ],
        behaviors=[
            BehaviorRule(
                id="periodic_report_1",
                source_quote="每隔 30 秒向红方指挥所发送一次位置消息",
                actor=Selector(kind="group", platform_name="red_uav"),
                trigger=TriggerSpec(type="on_interval", interval_sec=30.0),
                actions=[
                    ActionSpec(
                        op="send_message",
                        target=Selector(kind="group", platform_name="red_cmd"),
                        message_type="POS_REPORT",
                    )
                ],
                macro_key="periodic_report",
            )
        ],
    )
    ok_evt = EvtSummary(
        last_time_sec=300.0,
        messages=[
            {"time": 30.0, "actor": "red_uav", "system": "datalink", "number": 10, "type": "POS_REPORT", "track_id": "", "direction": "tx"},
            {"time": 30.001, "actor": "red_cmd", "system": "datalink", "number": 10, "type": "POS_REPORT", "track_id": "", "direction": "rx"},
            {"time": 60.0, "actor": "red_uav", "system": "datalink", "number": 11, "type": "POS_REPORT", "track_id": "", "direction": "tx"},
            {"time": 60.001, "actor": "red_cmd", "system": "datalink", "number": 11, "type": "POS_REPORT", "track_id": "", "direction": "rx"},
        ],
    )
    ok_check = next(c for c in evaluate_behaviors(laydown, ok_evt, "") if c["name"] == "行为通联")
    assert ok_check["ok"] is True, ok_check

    one_tick_evt = EvtSummary(
        last_time_sec=300.0,
        messages=[
            {"time": 30.0, "actor": "red_uav", "system": "datalink", "number": 10, "type": "POS_REPORT", "track_id": "", "direction": "tx"},
            {"time": 30.001, "actor": "red_cmd", "system": "datalink", "number": 10, "type": "POS_REPORT", "track_id": "", "direction": "rx"},
        ],
    )
    fail_periodic = next(c for c in evaluate_behaviors(laydown, one_tick_evt, "") if c["name"] == "行为通联")
    assert fail_periodic["ok"] is False
    assert "至少应为 2 次" in fail_periodic["detail"]

    timed_laydown = Laydown(
        platforms=laydown.platforms,
        behaviors=[
            BehaviorRule(
                id="detect_and_report_1",
                source_quote="一旦仿真时间超过 120 秒就向蓝方 1 个指挥所发送情报消息",
                actor=Selector(kind="group", platform_name="red_uav"),
                trigger=TriggerSpec(type="on_time", time_sec=120.0),
                actions=[
                    ActionSpec(
                        op="send_message",
                        target=Selector(kind="group", platform_name="red_cmd"),
                        message_type="INTEL",
                    )
                ],
                macro_key="detect_and_report",
            )
        ],
    )
    early_evt = EvtSummary(
        last_time_sec=300.0,
        messages=[
            {"time": 20.0, "actor": "red_uav", "system": "datalink", "number": 5, "type": "INTEL", "track_id": "", "direction": "tx"},
            {"time": 20.001, "actor": "red_cmd", "system": "datalink", "number": 5, "type": "INTEL", "track_id": "", "direction": "rx"},
        ],
    )
    fail_time = next(c for c in evaluate_behaviors(timed_laydown, early_evt, "") if c["name"] == "行为通联")
    assert fail_time["ok"] is False
    assert "早于定时阈值" in fail_time["detail"]


def test_dynamic_sead_ignores_collateral_hostile_rf_coupling():
    """#80：合法截获并干扰一处敌方雷达后，同刻耦合到其它敌方目标的物理事件不应判为缺 ESM。"""
    from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_j16d", side="red", role="ew_aircraft", count=1, equipment=["esm", "jammer"]),
            PlatformSpec(name="blue_sam_site", side="blue", role="sam_site", domain="ground", equipment=["radar"]),
            PlatformSpec(name="blue_patriot", side="blue", role="sam_site", domain="ground", equipment=["radar"]),
        ],
        behaviors=[
            BehaviorRule(
                id="dynamic_sead_1",
                source_quote="动态电子压制",
                actor=Selector(kind="group", platform_name="red_j16d"),
                trigger=TriggerSpec(type="on_detect", target=Selector(kind="nearest_hostile", side="blue")),
                macro_key="dynamic_sead_jamming",
            )
        ],
    )
    ok_evt = EvtSummary(
        platform_sides={"red_j16d": "red", "blue_sam_site": "blue", "blue_patriot": "blue"},
        sensor_detections=[
            {"time": 0.0, "actor": "red_j16d", "target": "blue_sam_site", "sensor": "esm"},
        ],
        jammings=[
            {"time": 0.0, "jammer": "red_j16d", "victim": "blue_sam_site", "js_db": 25.0},
            {"time": 0.0, "jammer": "red_j16d", "victim": "blue_patriot", "js_db": 20.0},
        ],
    )
    ok_check = next(c for c in evaluate_behaviors(laydown, ok_evt, "") if c["name"] == "行为干扰")
    assert ok_check["ok"] is True, ok_check

    # 若耦合事件早于首次合法 ESM→干扰，仍必须拒绝
    early_evt = EvtSummary(
        platform_sides={"red_j16d": "red", "blue_sam_site": "blue", "blue_patriot": "blue"},
        sensor_detections=[
            {"time": 2.0, "actor": "red_j16d", "target": "blue_sam_site", "sensor": "esm"},
        ],
        jammings=[
            {"time": 1.0, "jammer": "red_j16d", "victim": "blue_patriot", "js_db": 20.0},
            {"time": 2.0, "jammer": "red_j16d", "victim": "blue_sam_site", "js_db": 25.0},
        ],
    )
    bad_check = next(c for c in evaluate_behaviors(laydown, early_evt, "") if c["name"] == "行为干扰")
    assert bad_check["ok"] is False
    assert "前没有对应 ESM 截获事件" in bad_check["detail"]


def test_behavior_compiler_dedupes_dynamic_sead_same_actor():
    """#80：同一句中同时出现“动态电子压制（截获即干扰）”时只编译一条规则。"""
    from afsim_lg.laydown.behavior_compiler import _fallback_payload

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_j16d", side="red", role="ew_aircraft", count=2, equipment=["esm", "jammer", "comm"]),
            PlatformSpec(name="blue_sam_site", side="blue", role="sam_site", domain="ground", equipment=["radar"]),
        ]
    )
    payload = _fallback_payload(
        "蓝方 1 个萨德反导系统在 31.5 度北 121.8 度东开机搜索，红方 2 架歼-16D 在正西 50 公里外实施动态电子压制（截获即干扰），仿真 240 秒。",
        laydown,
    )
    sead_rules = [r for r in payload.behaviors if r.macro_key == "dynamic_sead_jamming"]
    assert len(sead_rules) == 1
