"""阶段 46 S46-2：行为抽取、选择器与确定性编译测试。"""

import inspect
from dataclasses import replace

import pytest

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.statics import check_builtin_types
from afsim_lg.domain.tactics import (
    TACTIC_MACRO_BY_KEY,
    ActionSpec,
    BehaviorRule,
    BehaviorSpecPayload,
    Selector,
    TriggerSpec,
)
from afsim_lg.laydown import behavior_compiler
from afsim_lg.laydown.behavior import check_fragment
from afsim_lg.laydown.behavior_compiler import (
    BehaviorControls,
    apply_behavior_payload,
    behavior_controls,
    compile_behaviors,
    has_controlled_behavior,
    parse_atomic_behaviors,
    parse_behaviors,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def make_laydown(*, red_range: float | None = 80.0) -> Laydown:
    return Laydown(
        scenario="双机交战",
        duration_sec=240,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                count=2,
                equipment=["radar", "aam"],
                weapon_range_km=red_range,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                count=2,
                equipment=["radar", "aam"],
                weapon_range_km=60.0,
                route=[Waypoint(lat=30.1, lon=120.1, alt_m=8000, speed_kts=400)],
            ),
        ],
    )


def make_dynamic_sead_laydown() -> Laydown:
    return Laydown(
        scenario="动态 SEAD",
        duration_sec=30,
        radar_frequency_mhz=900.0,
        platforms=[
            PlatformSpec(
                name="red_ew",
                side="red",
                domain="ground",
                equipment=["esm", "jammer"],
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
    )


def dynamic_sead_rule(*, bandwidth_mhz: float | None = None) -> BehaviorRule:
    actions = (
        [ActionSpec(op="jam_on", weapon="jammer", bandwidth_mhz=bandwidth_mhz)]
        if bandwidth_mhz is not None
        else None
    )
    return BehaviorRule(
        id="red_dynamic_sead",
        source_quote="红方电子战飞机截获即干扰",
        actor=Selector(kind="group", platform_name="red_ew"),
        trigger=TriggerSpec(
            type="on_detect", target=Selector(kind="nearest_hostile", side="blue")
        ),
        macro_key="dynamic_sead_jamming",
        actions=actions,
        resolution="exact",
    )


def make_cooperative_laydown() -> Laydown:
    return Laydown(
        scenario="A射B导",
        duration_sec=90,
        platforms=[
            PlatformSpec(
                name="shooter",
                side="blue",
                equipment=["radar", "comm", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=300)],
            ),
            PlatformSpec(
                name="tracker",
                side="blue",
                equipment=["radar", "comm"],
                route=[Waypoint(lat=30.0, lon=120.05, alt_m=8000, speed_kts=300)],
            ),
            PlatformSpec(
                name="target",
                side="red",
                route=[Waypoint(lat=30.05, lon=120.1, alt_m=8000, speed_kts=300)],
            ),
        ],
    )


def cooperative_rule() -> BehaviorRule:
    return BehaviorRule(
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


def valid_payload() -> dict:
    return {
        "altitude_profiles": [
            {
                "actor": {"kind": "group", "platform_name": "blue_fighter"},
                "profile": "low",
                "source_quote": "蓝方2架战斗机低空突防接近",
            }
        ],
        "behaviors": [
            {
                "id": "blue_attack",
                "source_quote": "进入射程后攻击红方长机",
                "actor": {"kind": "group", "platform_name": "blue_fighter"},
                "initial_state": ["hold_fire"],
                "trigger": {
                    "type": "on_in_range",
                    "range_km": 30,
                    "target": {
                        "kind": "slot",
                        "side": "red",
                        "platform_name": "red_fighter",
                        "slot": "leader",
                    },
                },
                "macro_key": "targeted_attack",
            },
            {
                "id": "red_counterattack",
                "source_quote": "红方发现目标后反击",
                "actor": {"kind": "side", "side": "red"},
                "initial_state": ["hold_fire"],
                "trigger": {
                    "type": "on_detect",
                    "target": {"kind": "nearest_hostile"},
                },
                "macro_key": "detect_and_counterattack",
            },
        ],
        "unmapped_behaviors": [
            {"source_quote": "实施复杂协同", "reason": "当前词库未覆盖"}
        ],
    }


REQUIREMENT = (
    "红方2架战斗机在空中巡逻；蓝方2架战斗机低空突防接近，"
    "进入射程后攻击红方长机，红方发现目标后反击，并实施复杂协同，仿真240秒"
)


def targeted_rule(*, rule_id: str = "blue_attack") -> BehaviorRule:
    return BehaviorRule(
        id=rule_id,
        source_quote="进入射程后攻击红方长机",
        actor=Selector(kind="group", platform_name="blue_fighter"),
        initial_state=["hold_fire"],
        trigger=TriggerSpec(
            type="on_in_range",
            range_km=30,
            target=Selector(
                kind="slot",
                side="red",
                platform_name="red_fighter",
                slot="leader",
            ),
        ),
        macro_key="targeted_attack",
    )


def counter_rule(*, rule_id: str = "red_counterattack") -> BehaviorRule:
    return BehaviorRule(
        id=rule_id,
        source_quote="红方发现目标后反击",
        actor=Selector(kind="side", side="red"),
        initial_state=["hold_fire"],
        trigger=TriggerSpec(
            type="on_detect", target=Selector(kind="nearest_hostile")
        ),
        macro_key="detect_and_counterattack",
    )


def wingman_rule(*, rule_id: str = "red_wingman_cover") -> BehaviorRule:
    return BehaviorRule(
        id=rule_id,
        source_quote="由僚机掩护并反击",
        actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
        initial_state=["hold_fire"],
        trigger=TriggerSpec(
            type="on_track_received",
            target=Selector(kind="nearest_hostile", side="blue"),
        ),
        macro_key="wingman_cover",
        resolution="approximated",
        approximation_note=TACTIC_MACRO_BY_KEY["wingman_cover"].approximation_note,
    )


@pytest.mark.parametrize(
    "phrase",
    [
        "蓝方战斗机低空突防接近",
        "攻击红方长机",
        "打击蓝方预警机",
        "红方发现目标后反击",
        "红方发现目标后实施反击",
        "探测到目标后立即交战",
        "蓝方实施电磁静默",
        "开启 EMCON 后接近",
        "僚机掩护",
        "长僚协同",
        "二号机护航",
        "僚机护航",
        "由僚机前出掩护并反击",
        "红方电子战飞机截获即干扰",
        "实施动态 SEAD",
        "按需压制",
    ],
)
def test_has_controlled_behavior_accepts_controlled_phrases(phrase):
    assert has_controlled_behavior(phrase) is True


@pytest.mark.parametrize(
    "phrase",
    [
        "",
        "红方战斗机攻击蓝方战斗机",
        "双方进入射程后交战",
        "红方巡逻并开启雷达搜索",
        "蓝方发射空空导弹",
        "红方打击蓝方阵地",
    ],
)
def test_has_controlled_behavior_does_not_behaviorize_generic_attack(phrase):
    assert has_controlled_behavior(phrase) is False


def test_parse_behaviors_uses_plain_structured_port_and_returns_valid_ir():
    gateway = FakeGateway(structured=[valid_payload()])

    payload, error = parse_behaviors(REQUIREMENT, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.altitude_profiles[0].profile == "low"
    assert [rule.id for rule in payload.behaviors] == [
        "blue_attack",
        "red_counterattack",
    ]
    assert [action.op for action in payload.behaviors[0].actions] == [
        "hold_fire",
        "engage_target",
    ]
    assert payload.unmapped_behaviors[0].source_quote == "实施复杂协同"
    assert len(gateway.structured_calls) == 1
    call = gateway.structured_calls[0]
    assert call["schema"] is BehaviorSpecPayload
    assert call["temperature"] == 0.0
    assert "red_fighter_1[leader]" in call["user"]
    assert "red_fighter_2[wingman]" in call["user"]
    assert "wingman_cover: tier=2" in call["user"]
    assert "requires_comm=true" in call["user"]
    assert gateway.text_calls == []


def test_parse_behaviors_skips_model_for_uncontrolled_requirement():
    gateway = FakeGateway(structured=[])
    payload, error = parse_behaviors("红方攻击蓝方", make_laydown(), gateway)
    assert (payload, error) == (None, "")
    assert gateway.structured_calls == []


def test_parse_behaviors_retries_quote_and_selector_errors_with_feedback():
    bad_quote = valid_payload()
    bad_quote["behaviors"][0]["source_quote"] = "模型改写的攻击长机"
    bad_selector = valid_payload()
    bad_selector["behaviors"][1]["actor"] = {
        "kind": "group",
        "platform_name": "ghost_fighter",
    }
    gateway = FakeGateway(
        structured=[bad_quote, bad_selector, valid_payload()]
    )

    payload, error = parse_behaviors(REQUIREMENT, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert len(gateway.structured_calls) == 3
    assert "source_quote 未锚定原文" in gateway.structured_calls[1]["system"]
    assert "platform_name 不存在" in gateway.structured_calls[2]["system"]


def test_parse_behaviors_uses_deterministic_fallback_after_invalid_spans():
    bad = valid_payload()
    bad["altitude_profiles"][0]["source_quote"] = "不在原文中的低空突防"
    gateway = FakeGateway(structured=[bad, bad, bad])

    payload, error = parse_behaviors(REQUIREMENT, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.altitude_profiles[0].source_quote == "低空突防"
    assert any(rule.macro_key == "detect_and_counterattack" for rule in payload.behaviors)
    assert len(gateway.structured_calls) == 3


def test_parse_behaviors_retries_gateway_exception():
    gateway = FakeGateway(structured=[ValueError("temporary"), valid_payload()])
    payload, error = parse_behaviors(REQUIREMENT, make_laydown(), gateway)
    assert error == ""
    assert payload is not None
    assert len(gateway.structured_calls) == 2


def test_source_span_is_original_character_offset_not_model_reported_position():
    requirement = "前文；红方发现目标后反击；后文"
    assert behavior_compiler._source_span(requirement, "红方发现目标后反击") == (
        3,
        12,
    )
    with pytest.raises(ValueError, match="未锚定原文"):
        behavior_compiler._source_span(requirement, "红方发现敌人后反击")


def test_selector_resolves_side_group_slot_and_dynamic_targets():
    laydown = make_laydown()
    assert behavior_compiler._resolve_selector(
        Selector(kind="side", side="red"), laydown
    ) == ["red_fighter_1", "red_fighter_2"]
    assert behavior_compiler._resolve_selector(
        Selector(kind="group", platform_name="blue_fighter"), laydown
    ) == ["blue_fighter_1", "blue_fighter_2"]
    assert behavior_compiler._resolve_selector(
        Selector(kind="slot", platform_name="red_fighter", slot="leader"),
        laydown,
    ) == ["red_fighter_1"]
    assert behavior_compiler._resolve_selector(
        Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
        laydown,
    ) == ["red_fighter_2"]
    assert behavior_compiler._resolve_selector(
        Selector(kind="trigger_target"),
        laydown,
        actor_names={"red_fighter_1"},
    ) == ["blue_fighter_1", "blue_fighter_2"]


def test_selector_rejects_unknown_group_wrong_side_and_missing_slot():
    laydown = make_laydown()
    with pytest.raises(ValueError, match="platform_name 不存在"):
        behavior_compiler._resolve_selector(
            Selector(kind="group", platform_name="ghost"), laydown
        )
    with pytest.raises(ValueError, match="属于 red"):
        behavior_compiler._resolve_selector(
            Selector(kind="group", side="blue", platform_name="red_fighter"),
            laydown,
        )
    with pytest.raises(ValueError, match="没有 flagship 槽位"):
        behavior_compiler._resolve_selector(
            Selector(kind="slot", platform_name="red_fighter", slot="flagship"),
            laydown,
        )


def test_dynamic_target_requires_a_real_hostile_candidate():
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30, lon=120)],
            )
        ]
    )
    with pytest.raises(ValueError, match="未解析到实例"):
        behavior_compiler._resolve_selector(
            Selector(kind="nearest_hostile"),
            laydown,
            actor_names={"red_fighter"},
        )


def test_apply_behavior_payload_sets_fields_and_is_idempotent():
    laydown = make_laydown()
    payload = BehaviorSpecPayload.model_validate(valid_payload())
    before_unrelated = (
        laydown.scenario,
        laydown.duration_sec,
        [item.equipment for item in laydown.platforms],
        [item.route for item in laydown.platforms],
    )

    apply_behavior_payload(laydown, payload, REQUIREMENT)
    first = laydown.model_dump()
    apply_behavior_payload(laydown, payload, REQUIREMENT)

    assert laydown.model_dump() == first
    assert before_unrelated == (
        laydown.scenario,
        laydown.duration_sec,
        [item.equipment for item in laydown.platforms],
        [item.route for item in laydown.platforms],
    )
    assert all(
        item.member_roles == ["leader", "wingman"] for item in laydown.platforms
    )
    assert laydown.platforms[1].altitude_profile == "low"
    assert laydown.platforms[0].altitude_profile is None
    assert laydown.behaviors == payload.behaviors
    assert laydown.unmapped_behaviors == payload.unmapped_behaviors


def test_apply_payload_copies_ir_and_handles_action_altitude_profile():
    laydown = make_laydown()
    payload = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="low",
                source_quote="低空突防",
                actor=Selector(kind="group", platform_name="blue_fighter"),
                trigger=TriggerSpec(type="on_start"),
                actions=[ActionSpec(op="set_altitude_profile", altitude_m=500)],
            )
        ]
    )
    apply_behavior_payload(laydown, payload, "蓝方低空突防")
    payload.behaviors[0].actions[0].altitude_m = 9000
    assert laydown.behaviors[0].actions[0].altitude_m == 500
    assert laydown.platforms[1].altitude_profile == "low"


def test_apply_payload_rejects_unanchored_quote_without_partial_mutation():
    laydown = make_laydown()
    before = laydown.model_dump()
    payload = BehaviorSpecPayload.model_validate(valid_payload())
    payload.behaviors[0].source_quote = "伪造引用"
    with pytest.raises(ValueError, match="未锚定原文"):
        apply_behavior_payload(laydown, payload, REQUIREMENT)
    assert laydown.model_dump() == before


def test_behavior_controls_returns_declaration_names_and_emcon_state():
    laydown = make_laydown()
    laydown.behaviors = [
        targeted_rule(),
        counter_rule(),
        BehaviorRule(
            id="blue_emcon",
            source_quote="蓝方电磁静默",
            actor=Selector(kind="group", platform_name="blue_fighter"),
            initial_state=["emcon_radar_off"],
            trigger=TriggerSpec(type="on_time", time_sec=10),
            macro_key="emcon_ingress",
        ),
    ]

    controls = behavior_controls(laydown)

    assert controls == BehaviorControls(
        skip_shooter={"red_fighter", "blue_fighter"},
        reports_side={"red_fighter", "blue_fighter"},
        radar_off={"blue_fighter"},
    )


def test_dynamic_sead_controls_disable_static_jammer_and_request_side_reports():
    laydown = make_dynamic_sead_laydown()
    laydown.behaviors = [dynamic_sead_rule()]

    controls = behavior_controls(laydown)

    assert controls.skip_static_jammer == {"red_ew"}
    assert controls.reports_side == {"red_ew"}
    assert controls.skip_shooter == set()


def test_compile_dynamic_sead_reads_esm_frequency_and_uses_default_bandwidth():
    laydown = make_dynamic_sead_laydown()
    laydown.behaviors = [dynamic_sead_rule()]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.edited_platforms == ["red_ew"]
    assert "PLATFORM.MasterRawTrackList()" in result.fragment
    assert 'trk.SensorType() == "WSF_ESM_SENSOR"' in result.fragment
    assert "trk.SignalFrequency(signal_index)" in result.fragment
    assert "trk.SignalPW(signal_index)" in result.fragment
    assert 'jam.StartJamming("noise_jamming", trk)' in result.fragment
    assert "source=航迹脉宽解算" in result.fragment
    assert result.macro_expansions[0]["parameters"] == {
        "frequency_source": "esm_track",
        "bandwidth_mhz": None,
        "bandwidth_source": "航迹脉宽解算",
    }
    assert check_fragment(result.fragment, laydown) == ""
    assert check_builtin_types({"behavior.txt": result.fragment}) == []


def test_compile_dynamic_sead_actor_observer_keeps_raw_track_list():
    laydown = make_dynamic_sead_laydown()
    rule = dynamic_sead_rule()
    rule.trigger.observer = Selector(kind="group", platform_name="red_ew")
    laydown.behaviors = [rule]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert "PLATFORM.MasterRawTrackList()" in result.fragment
    assert "PLATFORM.MasterTrackList()" not in result.fragment


def test_compile_dynamic_sead_preserves_manual_bandwidth_source():
    laydown = make_dynamic_sead_laydown()
    laydown.behaviors = [dynamic_sead_rule(bandwidth_mhz=5.0)]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert "jam.StartJamming(freq_hz, 5000000.0" in result.fragment
    assert "source=手动配置" in result.fragment
    assert result.macro_expansions[0]["parameters"]["bandwidth_source"] == "手动配置"


def test_dynamic_sead_rejects_non_detect_trigger_and_exact_resolution():
    laydown = make_dynamic_sead_laydown()
    rule = dynamic_sead_rule()
    rule.trigger.type = "on_start"
    rule.resolution = "approximated"
    laydown.behaviors = [rule]

    result = compile_behaviors(laydown)

    assert result.fragment == ""
    assert any("on_detect" in error for error in result.errors)
    assert any("exact" in error for error in result.errors)


def test_parse_dynamic_sead_uses_controlled_tier3_catalog():
    requirement = "红方电子战飞机发现蓝方雷达后截获即干扰，仿真 30 秒"
    raw = {
        "behaviors": [
            {
                "id": "red_dynamic_sead",
                "source_quote": "截获即干扰",
                "actor": {"kind": "group", "platform_name": "red_ew"},
                "trigger": {
                    "type": "on_detect",
                    "target": {"kind": "nearest_hostile", "side": "blue"},
                },
                "macro_key": "dynamic_sead_jamming",
                "resolution": "exact",
            }
        ],
        "unmapped_behaviors": [],
    }
    gateway = FakeGateway(structured=[raw])

    payload, error = parse_behaviors(requirement, make_dynamic_sead_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.behaviors[0].macro_key == "dynamic_sead_jamming"
    assert "dynamic_sead_jamming: tier=3" in gateway.structured_calls[0]["user"]


def test_dynamic_sead_fallback_selects_esm_jammer_declaration():
    requirement = "红方电子战飞机发现蓝方雷达后截获即干扰，仿真 30 秒"
    gateway = FakeGateway(structured=[{}, {}, {}])

    payload, error = parse_behaviors(requirement, make_dynamic_sead_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.behaviors[0].actor.platform_name == "red_ew"
    assert payload.behaviors[0].resolution == "exact"
    assert payload.behaviors[0].actions[0].bandwidth_mhz is None


def test_dynamic_sead_fallback_preserves_explicit_bandwidth():
    requirement = "红方电子战飞机截获即干扰，带宽 5 MHz，仿真 30 秒"
    gateway = FakeGateway(structured=[{}, {}, {}])

    payload, error = parse_behaviors(requirement, make_dynamic_sead_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.behaviors[0].actions[0].bandwidth_mhz == 5.0


def test_dynamic_sead_fallback_does_not_cross_clauses_for_bandwidth():
    requirement = "红方截获即干扰，仿真 30 秒，蓝方雷达带宽 5 MHz"
    gateway = FakeGateway(structured=[{}, {}, {}])

    payload, error = parse_behaviors(requirement, make_dynamic_sead_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.behaviors[0].actions[0].bandwidth_mhz is None


def test_dynamic_sead_fallback_adds_required_esm_to_jammer_platform():
    requirement = "红方电子战飞机发现蓝方雷达后截获即干扰，仿真 30 秒"
    laydown = make_dynamic_sead_laydown()
    laydown.platforms[0].equipment = ["jammer"]
    gateway = FakeGateway(structured=[{}, {}, {}])

    payload, error = parse_behaviors(requirement, laydown, gateway)
    assert error == ""
    assert payload is not None
    apply_behavior_payload(laydown, payload, requirement)

    assert laydown.platforms[0].equipment == ["jammer", "esm"]
    assert compile_behaviors(laydown).errors == []


def test_render_dynamic_sead_omits_static_ecm_processor():
    from afsim_lg.laydown.render import render

    laydown = make_dynamic_sead_laydown()
    laydown.behaviors = [dynamic_sead_rule()]

    main = render(laydown)["main.txt"]

    assert "weapon jammer WSF_RF_JAMMER" in main
    assert "processor ecm WSF_SCRIPT_PROCESSOR" not in main
    assert "reports_side" in main


def test_render_splits_same_type_static_and_dynamic_jammers():
    from afsim_lg.laydown.render import render

    laydown = make_dynamic_sead_laydown()
    static_ew = laydown.platforms[0].model_copy(deep=True)
    static_ew.name = "red_ew_static"
    laydown.platforms.insert(0, static_ew)
    laydown.behaviors = [dynamic_sead_rule()]

    main = render(laydown)["main.txt"]

    assert main.count("platform_type ") == 3
    assert main.count("processor ecm WSF_SCRIPT_PROCESSOR") == 1
    dynamic_instance = next(
        line for line in main.splitlines() if line.startswith("platform red_ew ")
    )
    static_instance = next(
        line for line in main.splitlines() if line.startswith("platform red_ew_static ")
    )
    assert "_BRJ" in dynamic_instance
    assert "_B" not in static_instance


def test_cooperative_controls_keep_shooter_radar_off_and_tracker_on():
    laydown = make_cooperative_laydown()
    laydown.behaviors = [cooperative_rule()]

    controls = behavior_controls(laydown)

    assert controls.coop_shooters == {"shooter"}
    assert controls.coop_trackers == {"tracker"}
    assert controls.radar_off == {"shooter"}
    assert controls.skip_shooter == {"shooter"}
    assert controls.reports_side == {"shooter", "tracker"}


def test_compile_cooperative_engagement_uses_remote_tracks_and_uplink():
    laydown = make_cooperative_laydown()
    laydown.behaviors = [cooperative_rule()]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.edited_platforms == ["shooter", "tracker"]
    assert 'WsfSimulation.FindPlatform("tracker").MasterTrackList()' in result.fragment
    assert "wpn.CueToTarget(trk)" in result.fragment
    assert "wpn.Fire(trk)" in result.fragment
    assert "WSF_UPLINK_PROCESSOR" in result.fragment
    assert "StartUplinking(weapon, trk)" in result.fragment
    assert result.macro_expansions[0]["parameters"] == {
        "shooter": "shooter",
        "tracker": "tracker",
        "frequency_source": "tracker_radar",
        "uplink_required": True,
        "perfect_tracker": False,
    }


def test_compile_cooperative_engagement_rejects_same_actor_and_observer():
    laydown = make_cooperative_laydown()
    rule = cooperative_rule()
    rule.trigger.observer = Selector(kind="group", platform_name="shooter")
    laydown.behaviors = [rule]

    result = compile_behaviors(laydown)

    assert result.fragment == ""
    assert any("唯一且不同" in error for error in result.errors)


def test_compile_rejects_contradictory_toggle_actions_in_one_trigger():
    """同触发 jam_on+jam_off（或 sensor_on+sensor_off）按序执行只会自相抵消，
    编译期直接拒绝，不浪费真引擎与修复轮次（L2/E2 实测：干扰尝试 0 次）。"""
    laydown = make_laydown()
    laydown.platforms[0].equipment.append("jammer")
    laydown.behaviors = [
        BehaviorRule(
            id="jam_toggle",
            source_quote="开关干扰",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_interval", interval_sec=10.0),
            actions=[
                ActionSpec(op="jam_on", weapon="jammer"),
                ActionSpec(op="jam_off", weapon="jammer"),
            ],
        ),
        BehaviorRule(
            id="radar_toggle",
            source_quote="开关雷达",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_interval", interval_sec=10.0),
            actions=[
                ActionSpec(op="sensor_on", sensor="radar"),
                ActionSpec(op="sensor_off", sensor="radar"),
            ],
        ),
    ]

    result = compile_behaviors(laydown)

    assert result.fragment == ""
    assert any("jam_on 与 jam_off 不能在同一触发下同时执行" in error for error in result.errors)
    assert any(
        "sensor_on 与 sensor_off 不能在同一触发下同时执行" in error
        for error in result.errors
    )


def test_apply_payload_corrects_side_actor_to_clause_subject():
    """停火规则 actor 阵营颠倒（side=blue 而原文主语是红方）时确定性纠偏为 red。"""
    laydown = make_laydown()
    requirement = (
        "红方 2 架战斗机在 30 度北 120 度东巡逻，蓝方 2 架战斗机在附近接近。"
        "红方战斗机雷达锁定蓝方目标后开火；一旦航迹丢失立即停火并脱离交战，仿真 240 秒。"
    )
    payload = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="atomic_track_lost_1",
                source_quote="一旦航迹丢失立即停火并脱离交战",
                actor=Selector(kind="side", side="blue"),
                trigger=TriggerSpec(
                    type="on_track_lost",
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                actions=[ActionSpec(op="cease_fire")],
            )
        ]
    )

    apply_behavior_payload(laydown, payload, requirement)

    assert payload.behaviors[0].actor.side == "red"


def test_apply_payload_rejects_group_actor_on_wrong_side():
    """group 选择器指向他方平台时不猜测改绑，直接报错回灌重抽。"""
    laydown = make_laydown()
    requirement = (
        "红方 2 架战斗机在 30 度北 120 度东巡逻，蓝方 2 架战斗机在附近接近。"
        "红方战斗机雷达锁定蓝方目标后开火；一旦航迹丢失立即停火并脱离交战，仿真 240 秒。"
    )
    payload = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="atomic_track_lost_1",
                source_quote="一旦航迹丢失立即停火并脱离交战",
                actor=Selector(kind="group", platform_name="blue_fighter"),
                trigger=TriggerSpec(
                    type="on_track_lost",
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                actions=[ActionSpec(op="cease_fire")],
            )
        ]
    )

    with pytest.raises(ValueError, match="原文主语"):
        apply_behavior_payload(laydown, payload, requirement)


def test_clause_subject_not_borrowed_when_quote_clause_names_side():
    """引文子句句首即蓝方（含句内红方宾语）时不跨句借上一句主语：
    合法蓝方规则（side 与 group 两种选择器）既不被篡改也不被拒绝。"""
    requirement = "红方战斗机巡逻。蓝方干扰机发现红方雷达后立即开启电子干扰，仿真 180 秒。"
    quote = "蓝方干扰机发现红方雷达后立即开启电子干扰"

    def _payload(actor):
        return BehaviorSpecPayload(
            behaviors=[
                BehaviorRule(
                    id="blue_jam",
                    source_quote=quote,
                    actor=actor,
                    trigger=TriggerSpec(
                        type="on_detect",
                        target=Selector(kind="nearest_hostile", side="red"),
                    ),
                    actions=[
                        ActionSpec(
                            op="engage_target",
                            target=Selector(kind="nearest_hostile", side="red"),
                        )
                    ],
                )
            ]
        )

    laydown = make_laydown()
    side_payload = _payload(Selector(kind="side", side="blue"))
    apply_behavior_payload(laydown, side_payload, requirement)
    assert side_payload.behaviors[0].actor.side == "blue"

    laydown2 = make_laydown()
    group_payload = _payload(Selector(kind="group", platform_name="blue_fighter"))
    apply_behavior_payload(laydown2, group_payload, requirement)
    assert group_payload.behaviors[0].actor.platform_name == "blue_fighter"


def test_clause_subject_skipped_when_previous_clause_has_both_sides():
    """上一子句是红蓝并列逗号句时主语不唯一，跳过校核：不误翻 actor 阵营。"""
    laydown = make_laydown()
    requirement = (
        "红方 2 架战斗机巡逻，蓝方 2 架战斗机接近；"
        "一旦航迹丢失立即停火并脱离交战，仿真 240 秒。"
    )
    payload = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="atomic_track_lost_1",
                source_quote="一旦航迹丢失立即停火并脱离交战",
                actor=Selector(kind="side", side="blue"),
                trigger=TriggerSpec(
                    type="on_track_lost",
                    target=Selector(kind="nearest_hostile", side="red"),
                ),
                actions=[ActionSpec(op="cease_fire")],
            )
        ]
    )

    apply_behavior_payload(laydown, payload, requirement)

    assert payload.behaviors[0].actor.side == "blue"


def test_compile_rejects_share_track_and_wingman_without_wingman_slot():
    """share_track/wingman_cover 的 actor 不是唯一 wingman 时编译期先拦，
    不把注定过不了长僚航迹链验收的规则送进真引擎（B 用例根因）。"""
    laydown = make_laydown()
    # 无长僚槽位的单实例平台（类比 B 用例的雷达站/防空营）才触发 share_track 拒绝；
    # 双机声明默认带 leader/wingman 槽位、leader 发起共享是合法方向，不在此拦。
    laydown.platforms[0].count = 1
    laydown.platforms[0].member_roles = []
    laydown.behaviors = [
        BehaviorRule(
            id="link_share",
            source_quote="把航迹发给SAM",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_message_received"),
            actions=[ActionSpec(op="share_track")],
        )
    ]
    result = compile_behaviors(laydown)
    assert result.fragment == ""
    assert any("wingman" in error for error in result.errors)

    laydown2 = make_laydown()
    laydown2.behaviors = [
        BehaviorRule(
            id="fake_wingman",
            source_quote="僚机掩护",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(
                type="on_track_received",
                target=Selector(kind="nearest_hostile", side="blue"),
            ),
            macro_key="wingman_cover",
            resolution="exact",
        )
    ]
    result2 = compile_behaviors(laydown2)
    assert any("wingman" in error for error in result2.errors)


def test_atomic_payload_with_wingman_macro_rejected_then_deterministic_fallback():
    """L2 抽取误返 wingman_cover 宏 + share_track 时两轮校验拒绝，最终落回
    确定性兜底的 on_message_received 发射规则，而不是把宏误吞进编译。"""
    laydown = make_laydown()
    requirement = "红方战斗机在前方巡逻，一旦收到消息随即发射导弹拦截蓝方目标，仿真 240 秒。"
    bad = {
        "behaviors": [
            {
                "id": "link_share",
                "source_quote": "一旦收到消息随即发射导弹拦截蓝方目标",
                "actor": {"kind": "group", "platform_name": "red_fighter"},
                "trigger": {"type": "on_message_received"},
                "actions": [{"op": "share_track"}],
                "macro_key": "wingman_cover",
            }
        ],
        "altitude_profiles": [],
        "unmapped_behaviors": [],
    }
    gateway = FakeGateway(structured=[bad, bad])

    payload, error = parse_atomic_behaviors(requirement, laydown, gateway)

    assert payload is not None, error
    assert all(rule.macro_key is None for rule in payload.behaviors)
    assert any(rule.trigger.type == "on_message_received" for rule in payload.behaviors)
    validated = Laydown.model_validate(
        {**laydown.model_dump(), "behaviors": [r.model_dump() for r in payload.behaviors]}
    )
    if "comm" not in validated.platforms[0].equipment:
        validated.platforms[0].equipment.append("comm")
    assert compile_behaviors(validated).errors == []


def test_cooperative_fallback_and_payload_add_required_equipment():
    requirement = "蓝方A射B导攻击红方目标，仿真 90 秒"
    laydown = make_cooperative_laydown()
    laydown.platforms[0].equipment = ["aam"]
    laydown.platforms[1].equipment = []
    gateway = FakeGateway(structured=[{}, {}, {}])

    payload, error = parse_behaviors(requirement, laydown, gateway)

    assert error == ""
    assert payload is not None
    assert payload.behaviors[0].macro_key == "cooperative_engagement"
    apply_behavior_payload(laydown, payload, requirement)
    assert laydown.platforms[0].equipment == ["aam", "comm", "radar"]
    assert laydown.platforms[1].equipment == ["radar", "comm"]
    assert compile_behaviors(laydown).errors == []


def test_render_cooperative_engagement_uses_dedicated_missile_and_closed_radar():
    from afsim_lg.laydown.render import render

    laydown = make_cooperative_laydown()
    laydown.behaviors = [cooperative_rule()]

    main = render(laydown)["main.txt"]

    assert "platform_type COOP_MISSILE" in main
    assert "guide_to_truth false" in main
    assert "uplink_required true" in main
    assert "weapon aam COOP_AAM" in main
    assert "processor shooter WSF_SCRIPT_PROCESSOR" not in main
    assert "LOCAL_TRACK_UPDATED" in main


def test_compile_targeted_attack_uses_slot_target_filter_and_cue_before_fire():
    laydown = make_laydown()
    laydown.behaviors = [targeted_rule()]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.edited_platforms == ["blue_fighter_1", "blue_fighter_2"]
    assert result.fragment.count("add processor tactic_blue_attack WSF_SCRIPT_PROCESSOR") == 2
    assert 'target_name == "red_fighter_1"' in result.fragment
    assert 'target_type != "MISSILE"' in result.fragment
    assert "PLATFORM.SlantRangeTo(trk) <= 30000" in result.fragment
    assert "trigger: on_in_range" in result.fragment
    assert result.fragment.index("wpn.CueToTarget(trk)") < result.fragment.index(
        "wpn.Fire(trk)"
    )
    assert result.macro_expansions[0]["macro_key"] == "targeted_attack"
    assert result.macro_expansions[0]["actions"] == ["hold_fire", "engage_target"]
    assert check_fragment(result.fragment, laydown) == ""
    assert check_builtin_types({"behavior.txt": result.fragment}) == []


def test_compile_counterattack_is_gated_by_detection_and_uses_platform_range():
    laydown = make_laydown(red_range=None)
    laydown.behaviors = [counter_rule()]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.edited_platforms == ["red_fighter_1", "red_fighter_2"]
    assert "trigger: on_detect" in result.fragment
    assert "PLATFORM.MasterTrackList().TrackCount()" in result.fragment
    assert "trk.SideValid()" in result.fragment
    # 平台没写射程时走弹种默认表：aam = 模板包线 40 km（不再是旧的 12 km 兜底）
    assert "PLATFORM.SlantRangeTo(trk) <= 40000" in result.fragment
    assert "if (triggered && shots_1 < 1" in result.fragment
    assert result.fragment.index("trigger_matched = true") < result.fragment.index(
        "wpn.CueToTarget(trk)"
    )


def test_compile_emcon_uses_sensor_initial_off_and_only_turns_on_at_trigger():
    laydown = make_laydown()
    laydown.behaviors = [
        BehaviorRule(
            id="blue_emcon",
            source_quote="蓝方电磁静默",
            actor=Selector(kind="group", platform_name="blue_fighter"),
            initial_state=["emcon_radar_off"],
            trigger=TriggerSpec(type="on_time", time_sec=10),
            macro_key="emcon_ingress",
        )
    ]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert behavior_controls(laydown).radar_off == {"blue_fighter"}
    assert "TIME_NOW >= 10" in result.fragment
    assert 'PLATFORM.Sensor("radar").TurnOn()' in result.fragment
    assert 'PLATFORM.Sensor("radar").TurnOff()' not in result.fragment
    assert "radar 初态 off 由传感器块处理" in result.fragment


def test_emcon_initial_off_does_not_suppress_another_rules_timed_off():
    laydown = make_laydown()
    actor = Selector(kind="group", platform_name="blue_fighter")
    laydown.behaviors = [
        BehaviorRule(
            id="blue_emcon",
            source_quote="蓝方电磁静默",
            actor=actor,
            initial_state=["emcon_radar_off"],
            trigger=TriggerSpec(type="on_time", time_sec=10),
            macro_key="emcon_ingress",
        ),
        BehaviorRule(
            id="blue_radar_off_later",
            source_quote="20秒关闭雷达",
            actor=actor,
            trigger=TriggerSpec(type="on_time", time_sec=20),
            actions=[ActionSpec(op="sensor_off", sensor="radar")],
        ),
    ]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.fragment.count('PLATFORM.Sensor("radar").TurnOff()') == 2
    assert result.fragment.count('PLATFORM.Sensor("radar").TurnOn()') == 2
    assert "TIME_NOW >= 20" in result.fragment


def test_compile_rejects_ambiguous_observer_without_raising():
    laydown = make_laydown()
    laydown.behaviors = [
        BehaviorRule(
            id="remote_observer",
            source_quote="观察员发现目标",
            actor=Selector(
                kind="slot", platform_name="red_fighter", slot="leader"
            ),
            trigger=TriggerSpec(
                type="on_detect",
                observer=Selector(kind="group", platform_name="blue_fighter"),
            ),
            actions=[ActionSpec(op="hold_fire")],
        )
    ]

    result = compile_behaviors(laydown)

    assert result.fragment == ""
    assert any("observer 必须唯一" in error for error in result.errors)


def test_compile_all_first_tier_triggers():
    laydown = make_laydown()
    laydown.behaviors = [
        BehaviorRule(
            id="start",
            source_quote="开始",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_start"),
            actions=[ActionSpec(op="sensor_on", sensor="radar")],
        ),
        BehaviorRule(
            id="time",
            source_quote="定时",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_time", time_sec=5),
            actions=[ActionSpec(op="sensor_off", sensor="radar")],
        ),
        BehaviorRule(
            id="detect",
            source_quote="发现",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_detect"),
            actions=[ActionSpec(op="sensor_on", sensor="radar")],
        ),
        BehaviorRule(
            id="range",
            source_quote="进入射程",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_in_range", range_km=25),
            actions=[ActionSpec(op="sensor_on", sensor="radar")],
        ),
    ]

    result = compile_behaviors(laydown)

    assert result.errors == []
    for trigger in ("on_start", "on_time", "on_detect", "on_in_range"):
        assert f"trigger: {trigger}" in result.fragment
    assert "TIME_NOW >= 5" in result.fragment
    assert "PLATFORM.SlantRangeTo(trk) <= 25000" in result.fragment
    assert 'PLATFORM.Sensor("radar").TurnOff()' in result.fragment
    assert 'PLATFORM.Sensor("radar").TurnOn()' in result.fragment


def test_fallback_emcon_quote_covers_timed_radar_clause():
    requirement = "红方 1 架战斗机电磁静默接近，10 秒后开启雷达搜索；蓝方 1 架战斗机接近，仿真 120 秒"
    gateway = FakeGateway(structured=[ValueError("bad")] * 3)
    payload, error = parse_behaviors(requirement, make_laydown(), gateway)
    assert error == ""
    assert payload is not None
    rule = next(item for item in payload.behaviors if item.macro_key == "emcon_ingress")
    assert "10 秒后开启雷达搜索" in rule.source_quote
    assert rule.trigger.time_sec == 10.0


def test_parse_emcon_rejects_hallucinated_engagement_rules_and_uses_fallback():
    requirement = (
        "红方 1 架战斗机电磁静默接近，10 秒后开启雷达搜索；"
        "蓝方 1 架战斗机从正东 40 公里外接近，仿真 120 秒"
    )
    actor = {"kind": "side", "side": "red"}
    hostile = {"kind": "nearest_hostile", "side": "blue"}
    bad = {
        "behaviors": [
            {
                "id": "emcon_ingress",
                "source_quote": "红方 1 架战斗机电磁静默接近，10 秒后开启雷达搜索",
                "actor": actor,
                "initial_state": ["emcon_radar_off"],
                "trigger": {"type": "on_time", "time_sec": 10.0},
                "macro_key": "emcon_ingress",
            },
            {
                "id": "targeted_attack",
                "source_quote": "红方 1 架战斗机电磁静默接近",
                "actor": actor,
                "initial_state": ["hold_fire"],
                "trigger": {"type": "on_in_range", "target": hostile},
                "macro_key": "targeted_attack",
            },
            {
                "id": "detect_and_counterattack",
                "source_quote": "10 秒后开启雷达搜索",
                "actor": actor,
                "initial_state": ["hold_fire"],
                "trigger": {"type": "on_detect", "target": hostile},
                "macro_key": "detect_and_counterattack",
            },
        ]
    }
    gateway = FakeGateway(structured=[bad, bad, bad])

    payload, error = parse_behaviors(requirement, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert [rule.macro_key for rule in payload.behaviors] == ["emcon_ingress"]
    assert payload.behaviors[0].trigger.time_sec == 10.0
    assert payload.unmapped_behaviors == []
    assert len(gateway.structured_calls) == 3
    assert "source_quote 未表达 targeted_attack" in gateway.structured_calls[1]["system"]


def test_parse_counterattack_filters_duration_residual_without_retry():
    requirement = (
        "红方 1 架战斗机携带 2 枚空空导弹、射程 60 公里，"
        "在 30 度北 120 度东空域；蓝方 1 架战斗机从正东 40 公里外接近，"
        "红方发现目标后实施反击，仿真 120 秒"
    )
    raw = {
        "behaviors": [
            {
                "id": "red_counterattack",
                "source_quote": "红方发现目标后实施反击",
                "actor": {"kind": "side", "side": "red"},
                "initial_state": ["hold_fire"],
                "trigger": {
                    "type": "on_detect",
                    "target": {"kind": "nearest_hostile"},
                },
                "macro_key": "detect_and_counterattack",
            }
        ],
        "unmapped_behaviors": [
            {"source_quote": "仿真 120 秒", "reason": "当前词库未覆盖"}
        ],
    }
    gateway = FakeGateway(structured=[raw])

    payload, error = parse_behaviors(requirement, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert [rule.macro_key for rule in payload.behaviors] == ["detect_and_counterattack"]
    assert payload.unmapped_behaviors == []
    # 仿真时长不是行为，直接过滤，不该消耗一次重试。
    assert len(gateway.structured_calls) == 1


def test_parse_duration_residual_is_filtered_even_with_trailing_punctuation():
    requirement = "红方 1 架战斗机发现目标后反击，仿真 300 秒。"
    raw = {
        "behaviors": [
            {
                "id": "red_counterattack",
                "source_quote": "发现目标后反击",
                "actor": {"kind": "side", "side": "red"},
                "initial_state": ["hold_fire"],
                "trigger": {"type": "on_detect", "target": {"kind": "nearest_hostile"}},
                "macro_key": "detect_and_counterattack",
            }
        ],
        "unmapped_behaviors": [
            {"source_quote": "仿真 300 秒。", "reason": "当前词库未覆盖"}
        ],
    }
    gateway = FakeGateway(structured=[raw])

    payload, error = parse_behaviors(requirement, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert payload.unmapped_behaviors == []
    assert len(gateway.structured_calls) == 1


def test_apply_behavior_payload_drops_duration_residual():
    laydown = make_laydown()
    payload = BehaviorSpecPayload.model_validate(valid_payload())
    payload.unmapped_behaviors.append(
        payload.unmapped_behaviors[0].model_copy(
            update={"source_quote": "仿真240秒"}
        )
    )

    apply_behavior_payload(laydown, payload, REQUIREMENT)

    assert [item.source_quote for item in laydown.unmapped_behaviors] == ["实施复杂协同"]


def test_behavior_prompt_demands_verbatim_quote_without_example_phrases():
    system = behavior_compiler.BEHAVIOR_SYSTEM

    assert "逐字复制" in system
    # 示例不得嵌入可能被模型照抄的战术短语。
    assert "低空突防" not in system
    assert "发现目标后反击" not in system
    assert "由僚机掩护并反击" not in system
    assert "<原文连续子串>" in system


def test_low_altitude_macro_is_field_only_but_recorded_as_expansion():
    laydown = make_laydown()
    laydown.behaviors = [
        BehaviorRule(
            id="blue_low",
            source_quote="蓝方低空突防",
            actor=Selector(kind="group", platform_name="blue_fighter"),
            trigger=TriggerSpec(type="on_start"),
            macro_key="low_alt_penetration",
            resolution="approximated",
            approximation_note="无 DTED，仅低空剖面",
        )
    ]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.fragment == ""
    assert result.edited_platforms == []
    assert result.macro_expansions == [
        {
            "rule_id": "blue_low",
            "macro_key": "low_alt_penetration",
            "tier": 1,
            "actions": ["set_altitude_profile"],
            "resolution": "approximated",
            "approximation_note": "无 DTED，仅低空剖面",
        }
    ]


@pytest.mark.parametrize(
    "op",
    [
        "maneuver_evade",
        "jam_off",
        "cease_fire",
        "assign_task",
        "set_speed_profile",
        "maneuver_orbit",
    ],
)
def test_compile_supports_expanded_l2_atomic_actions(op):
    laydown = make_laydown()
    laydown.platforms[0].equipment = ["radar", "aam", "jammer", "comm"]
    laydown.platforms[1].equipment = ["radar", "comm"]
    action = (
        ActionSpec(op=op, target=Selector(kind="group", platform_name="blue_fighter"))
        if op == "assign_task"
        else ActionSpec(op=op)
    )
    laydown.behaviors = [
        BehaviorRule(
            id="atomic_l2",
            source_quote="复合战术",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_start"),
            actions=[action],
        )
    ]

    result = compile_behaviors(laydown)

    assert result.errors == [], result.errors
    assert "edit platform red_fighter_1" in result.fragment
    assert f"op={op}" in result.fragment


def test_compile_supports_expanded_l2_triggers():
    laydown = make_laydown()
    laydown.platforms[0].equipment = ["radar", "aam", "jammer", "comm"]
    laydown.behaviors = [
        targeted_rule(),
        BehaviorRule(
            id="remote",
            source_quote="接收消息",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_message_received"),
            actions=[ActionSpec(op="cease_fire")],
        ),
        BehaviorRule(
            id="evade_threat",
            source_quote="遇袭规避",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_under_attack", range_km=25.0),
            actions=[ActionSpec(op="maneuver_evade")],
        ),
        BehaviorRule(
            id="lost_stop",
            source_quote="失跟停火",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(
                type="on_track_lost",
                target=Selector(kind="nearest_hostile", side="blue"),
            ),
            actions=[ActionSpec(op="cease_fire")],
        ),
    ]

    result = compile_behaviors(laydown)

    assert result.errors == [], result.errors
    assert "on_message" in result.fragment
    assert "internal_link tactic_remote" in result.fragment
    assert "under_attack" in result.fragment
    assert "had_track" in result.fragment


def test_compile_checks_duplicate_ids_and_equipment_preconditions():
    laydown = make_laydown()
    laydown.behaviors = [targeted_rule(), targeted_rule()]
    duplicate = compile_behaviors(laydown)
    assert duplicate.fragment == ""
    assert any("id 重复" in error for error in duplicate.errors)

    laydown.behaviors = [targeted_rule(rule_id="no_weapon")]
    laydown.platforms[1].equipment = ["radar"]
    missing = compile_behaviors(laydown)
    assert missing.fragment == ""
    assert any("没有可用于 engage_target" in error for error in missing.errors)


def test_compile_is_deterministic_and_does_not_import_render():
    laydown = make_laydown()
    laydown.behaviors = [targeted_rule(), counter_rule()]
    first = compile_behaviors(laydown)
    second = compile_behaviors(laydown)
    assert first == second
    source = inspect.getsource(behavior_compiler)
    assert "from afsim_lg.laydown.render import" not in source
    assert "import afsim_lg.laydown.render" not in source


@pytest.mark.parametrize(
    ("requirement", "quote"),
    [
        ("僚机掩护", "僚机掩护"),
        ("红方2架战斗机巡逻，由僚机前出掩护并立即反击，仿真120秒", "由僚机前出掩护并立即反击"),
        ("红方2架战斗机巡逻，由僚机实施掩护，再实施反击", "由僚机实施掩护，再实施反击"),
    ],
)
def test_parse_fallback_builds_red_wingman_cover_from_original_quote(requirement, quote):
    gateway = FakeGateway(structured=[ValueError("bad")] * 3)

    payload, error = parse_behaviors(requirement, make_laydown(), gateway)

    assert error == ""
    assert payload is not None
    assert len(payload.behaviors) == 1
    rule = payload.behaviors[0]
    assert rule.id == "wingman_cover_1"
    assert rule.source_quote == quote
    assert quote in requirement
    assert rule.actor.model_dump() == {
        "kind": "slot",
        "side": None,
        "platform_name": "red_fighter",
        "slot": "wingman",
    }
    assert rule.trigger.type == "on_track_received"
    assert rule.trigger.target.model_dump() == {
        "kind": "nearest_hostile",
        "side": "blue",
        "platform_name": None,
        "slot": None,
    }
    assert rule.initial_state == ["hold_fire"]
    assert rule.macro_key == "wingman_cover"
    assert rule.resolution == "exact"
    assert rule.approximation_note == TACTIC_MACRO_BY_KEY["wingman_cover"].approximation_note
    assert [action.op for action in rule.actions] == [
        "share_track",
        "maneuver_escort",
        "engage_target",
    ]
    assert len(gateway.structured_calls) == 3


def test_apply_wingman_cover_adds_comm_once_and_compile_checks_precondition():
    laydown = make_laydown()
    payload = BehaviorSpecPayload(behaviors=[wingman_rule()])
    requirement = "由僚机掩护并反击"

    missing_laydown = laydown.model_copy(deep=True)
    missing_laydown.behaviors = payload.behaviors
    missing = compile_behaviors(missing_laydown)
    assert missing.fragment == ""
    assert any("comm" in error for error in missing.errors)

    apply_behavior_payload(laydown, payload, requirement)
    first = laydown.model_dump()
    apply_behavior_payload(laydown, payload, requirement)

    assert laydown.model_dump() == first
    assert laydown.platforms[0].equipment == ["radar", "aam", "comm"]
    assert laydown.platforms[1].equipment == ["radar", "aam"]
    assert laydown.platforms[0].member_roles == ["leader", "wingman"]
    assert compile_behaviors(laydown).errors == []


@pytest.mark.parametrize(
    ("trigger", "actions", "skip_shooter"),
    [
        (TriggerSpec(type="on_track_received"), [ActionSpec(op="hold_fire")], {"red_fighter"}),
        (TriggerSpec(type="on_start"), [ActionSpec(op="share_track")], set()),
        (
            TriggerSpec(type="on_start"),
            [ActionSpec(op="engage_target")],
            {"red_fighter"},
        ),
    ],
)
def test_behavior_controls_report_tracks_and_skip_only_controlled_shooters(
    trigger, actions, skip_shooter
):
    laydown = make_laydown()
    laydown.behaviors = [
        BehaviorRule(
            id="track_control",
            source_quote="航迹控制",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
            trigger=trigger,
            actions=actions,
        )
    ]

    controls = behavior_controls(laydown)

    assert controls.reports_side == {"red_fighter"}
    assert controls.skip_shooter == skip_shooter
    assert controls.radar_off == set()


def test_compile_wingman_cover_uses_real_tracks_periodic_escort_and_telemetry():
    laydown = make_laydown()
    payload = BehaviorSpecPayload(behaviors=[wingman_rule()])
    apply_behavior_payload(laydown, payload, "由僚机掩护并反击")

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert result.edited_platforms == ["red_fighter_2", "red_fighter_1"]
    assert result.fragment.count("add processor tactic_red_wingman_cover WSF_SCRIPT_PROCESSOR") == 1
    assert "trigger: on_track_received" in result.fragment
    assert behavior_controls(laydown).radar_off == {"red_fighter"}
    assert "add processor tactic_red_wingman_cover_leader_radar WSF_SCRIPT_PROCESSOR" in result.fragment
    assert 'PLATFORM.Sensor("radar").TurnOn();' in result.fragment
    assert "PLATFORM.MasterTrackList().TrackCount()" in result.fragment
    assert 'trk.Side() == "blue"' in result.fragment
    assert "share_track：由渲染侧 comm/track_proc 实现航迹共享" in result.fragment
    assert "SendMessage" not in result.fragment
    assert 'WsfSimulation.FindPlatform("red_fighter_1")' in result.fragment
    assert result.fragment.count(
        "PLATFORM.GoToLocation(leader.Latitude()+0.01, leader.Longitude(), leader.Altitude());"
    ) == 1
    assert "maneuver_escort：每周期跟随长机当前位置" in result.fragment
    assert "         if (triggered)" in result.fragment
    assert result.fragment.index("         if (triggered)") < result.fragment.index(
        "PLATFORM.GoToLocation(leader.Latitude()+0.01"
    )
    assert result.fragment.index("trigger_matched = true") < result.fragment.index(
        "PLATFORM.GoToLocation(leader.Latitude()+0.01"
    )
    assert result.fragment.index("wpn.CueToTarget(trk)") < result.fragment.index("wpn.Fire(trk)")
    assert result.fragment.count("add processor tactic_telemetry_red_wingman_cover WSF_SCRIPT_PROCESSOR") == 2
    assert result.fragment.count("update_interval 2 sec") == 2
    assert result.fragment.count('writeln("AIR_TELEM ", TIME_NOW,') == 2
    for method in ("Latitude", "Longitude", "Altitude", "Speed", "Heading"):
        assert result.fragment.count(f"PLATFORM.{method}()") == 2
    assert '" name=red_fighter_2"' in result.fragment
    assert '" name=red_fighter_1"' in result.fragment
    assert result.macro_expansions == [
        {
            "rule_id": "red_wingman_cover",
            "macro_key": "wingman_cover",
            "tier": 2,
            "actions": ["share_track", "maneuver_escort", "engage_target"],
            "resolution": "approximated",
            "approximation_note": TACTIC_MACRO_BY_KEY["wingman_cover"].approximation_note,
        }
    ]
    assert check_builtin_types({"behavior.txt": result.fragment}) == []


def test_compile_intercept_goes_to_first_matching_track_and_adds_telemetry():
    laydown = make_laydown()
    laydown.platforms[0].member_roles = ["leader", "wingman"]
    laydown.behaviors = [
        BehaviorRule(
            id="red_intercept",
            source_quote="僚机截击首个目标",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
            trigger=TriggerSpec(
                type="on_detect", target=Selector(kind="nearest_hostile", side="blue")
            ),
            actions=[ActionSpec(op="maneuver_intercept")],
        )
    ]

    result = compile_behaviors(laydown)

    assert result.errors == []
    goto = "PLATFORM.GoToLocation(trk.Latitude(),trk.Longitude(),trk.Altitude());"
    assert result.fragment.count(goto) == 1
    assert result.fragment.index('target_type != "MISSILE"') < result.fragment.index(goto)
    assert result.fragment.index(goto) < result.fragment.index("break;")
    assert result.fragment.count("add processor tactic_telemetry_red_intercept WSF_SCRIPT_PROCESSOR") == 2
    assert result.edited_platforms == ["red_fighter_2", "red_fighter_1"]
    assert check_builtin_types({"behavior.txt": result.fragment}) == []


def test_compile_derives_leader_from_declared_member_role_order():
    laydown = make_laydown()
    laydown.platforms[0].member_roles = ["wingman", "leader"]
    laydown.platforms[0].equipment.append("comm")
    laydown.behaviors = [wingman_rule()]

    result = compile_behaviors(laydown)

    assert result.errors == []
    assert "edit platform red_fighter_1\n   add processor tactic_red_wingman_cover" in result.fragment
    assert 'WsfSimulation.FindPlatform("red_fighter_2")' in result.fragment
    assert result.edited_platforms == ["red_fighter_1", "red_fighter_2"]


def test_compile_still_rejects_tier_three_macro(monkeypatch):
    laydown = make_laydown()
    laydown.platforms[0].equipment.append("comm")
    rule = wingman_rule()
    laydown.behaviors = [rule]
    tier_three = replace(TACTIC_MACRO_BY_KEY["wingman_cover"], tier=3)
    monkeypatch.setattr(behavior_compiler, "TACTIC_MACROS", (tier_three,))

    result = compile_behaviors(laydown)

    assert result.fragment == ""
    assert result.edited_platforms == []
    assert any("unsupported macro tier 3" in error for error in result.errors)


def test_parse_unbounded_emcon_rejects_in_range_sensor_on_and_keeps_sustained_off():
    """无明确退出触发的 EMCON 不得编造 on_in_range -> sensor_on，必须保持持续静默。"""
    requirement = "红方 1 架战斗机电磁静默接近蓝方 1 架战斗机，仿真 120 秒"
    laydown = make_laydown()
    bad = {
        "behaviors": [
            {
                "id": "emcon_ingress_1",
                "source_quote": "电磁静默",
                "actor": {"kind": "side", "side": "red"},
                "initial_state": ["emcon_radar_off"],
                "trigger": {
                    "type": "on_in_range",
                    "target": {"kind": "nearest_hostile", "side": "blue"},
                },
                "macro_key": "emcon_ingress",
            }
        ]
    }
    gateway = FakeGateway(structured=[bad, bad, bad])

    payload, error = parse_behaviors(requirement, laydown, gateway)

    assert error == ""
    assert payload is not None
    assert len(payload.behaviors) == 1
    emcon_rule = payload.behaviors[0]
    assert emcon_rule.macro_key == "emcon_ingress"
    assert emcon_rule.trigger.type == "on_start"
    assert [action.op for action in emcon_rule.actions] == ["sensor_off"]
    assert emcon_rule.resolution == "approximated"
    assert "持续雷达静默近似" in (emcon_rule.approximation_note or "")
    assert "持续雷达静默近似" in gateway.structured_calls[1]["system"]

    laydown.behaviors = payload.behaviors
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert "TurnOn()" not in compiled.fragment
    assert "MasterTrackList" not in compiled.fragment
    assert "trigger: on_start" in compiled.fragment
    assert check_builtin_types({"behavior.txt": compiled.fragment}) == []


def test_wingman_on_track_received_excludes_own_esm_tracks():
    """僚机 on_track_received 必须排除本机被动传感自产航迹，等待长机共享航迹。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                member_roles=["leader", "wingman"],
                equipment=["radar", "esm", "comm", "aam"],
            ),
            PlatformSpec(name="blue_fighter", side="blue", role="fighter", count=2),
        ],
        behaviors=[
            BehaviorRule(
                id="wingman_cover_1",
                source_quote="由僚机掩护并实施反击",
                actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(type="on_track_received", target=Selector(kind="nearest_hostile", side="blue")),
                macro_key="wingman_cover",
                resolution="approximated",
            )
        ],
    )
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert "trk.OriginatorName() != PLATFORM.Name()" in compiled.fragment


def test_timed_emcon_variants_parse_as_exact_on_time():
    """第 N 秒打开雷达 / N 秒后开机 均应解析为定时开机 exact 规则。"""
    laydown = make_laydown()
    gateway = FakeGateway(structured=[{"behaviors": []}, {"behaviors": []}, {"behaviors": []}])
    for req in (
        "红方 1 架战斗机以雷达静默突防，第 100 秒打开雷达，蓝方 1 架战斗机警戒，仿真 300 秒",
        "红方 1 架战斗机雷达静默接近，90 秒后开机并打击蓝方雷达站，仿真 300 秒",
    ):
        payload, err = parse_behaviors(req, laydown, gateway)
        assert err == ""
        assert payload is not None
        emcon = [b for b in payload.behaviors if b.macro_key == "emcon_ingress"]
        assert len(emcon) == 1
        assert emcon[0].trigger.type == "on_time"
        assert emcon[0].resolution == "exact"


def test_p1_see_enemy_fire_and_sea_air_cooperative_fallback():
    """#72 见敌开火 与 #81 海空 A射B导 均应由确定性兜底成功生成且通过校验。"""
    # #72
    l72 = Laydown(
        platforms=[
            PlatformSpec(name="red_j16", side="red", role="fighter", count=2, equipment=["radar", "aam"]),
            PlatformSpec(name="blue_f15e", side="blue", role="fighter", count=2, equipment=["radar", "aam"]),
        ]
    )
    req72 = "蓝方 2 架 F-15E 向西飞行，红方 2 架歼-16巡逻，红方见敌开火拦截来袭编队，仿真 240 秒"
    gw = FakeGateway(structured=[{"behaviors": []}, {"behaviors": []}, {"behaviors": []}])
    p72, err72 = parse_behaviors(req72, l72, gw)
    assert err72 == "", err72
    assert p72 is not None and p72.behaviors[0].macro_key == "detect_and_counterattack"

    # #81
    l81 = Laydown(
        platforms=[
            PlatformSpec(name="red_awacs", side="red", role="awacs", domain="air", model="kj500", equipment=["radar", "comm"]),
            PlatformSpec(name="red_destroyer", side="red", role="destroyer", domain="surface", model="type052d", equipment=["radar", "comm", "sam"]),
            PlatformSpec(name="blue_fighter", side="blue", role="fighter", domain="air", count=2, equipment=["radar"]),
        ]
    )
    req81 = "红方 1 架空警-500监视，红方 1 艘 052D 驱逐舰待命携带 4 枚防空导弹，蓝方 2 架战斗机接近，红方实施 A 射 B 导协同交战，仿真 360 秒"
    p81, err81 = parse_behaviors(req81, l81, gw)
    assert err81 == "", err81
    assert p81 is not None and len(p81.behaviors) == 1
    assert p81.behaviors[0].macro_key == "cooperative_engagement"
    apply_behavior_payload(l81, p81, req81)
    compiled = compile_behaviors(l81)
    assert compiled.errors == []
    assert 'PLATFORM.Weapon("sam")' in compiled.fragment


def test_controlled_comm_templates_fallback_compile_and_space_track_proc():
    """#91 卫星到指挥所、#93 定时上报、#94 收到航迹二次分发、#100 空警到航母均可确定性编译。"""
    from afsim_lg.laydown.render import render

    gw = FakeGateway(structured=[{"behaviors": []}, {"behaviors": []}, {"behaviors": []}])

    # #91 space detect_and_report -> ground command_post
    l91 = Laydown(
        platforms=[
            PlatformSpec(name="red_sat", side="red", role="recon_satellite", domain="space", equipment=["comm"], route=[Waypoint(lat=32.0, lon=121.0)]),
            PlatformSpec(name="red_cmd", side="red", role="command_post", domain="ground", equipment=["radar"], commander=True, route=[Waypoint(lat=32.5, lon=119.5)]),
            PlatformSpec(name="blue_burke", side="blue", role="destroyer", domain="surface", equipment=["radar"], route=[Waypoint(lat=32.0, lon=121.0)]),
        ]
    )
    req91 = "红方 1 颗遥感卫星携带通信终端在 32.0 度北 121.0 度东上空过顶侦察，发现目标后向红方 1 个指挥所发送目标消息，蓝方 1 艘阿利·伯克级驱逐舰航行，仿真 600 秒"
    p91, err91 = parse_behaviors(req91, l91, gw)
    assert err91 == "", err91
    assert p91 is not None and p91.behaviors[0].macro_key == "detect_and_report"
    assert p91.behaviors[0].trigger.type == "on_detect"
    assert p91.behaviors[0].actions[0].target.platform_name == "red_cmd"
    apply_behavior_payload(l91, p91, req91)
    assert "comm" in l91.platforms[1].equipment  # command_post 自动补 comm
    compiled91 = compile_behaviors(l91)
    assert compiled91.errors == []
    assert 'tx.SendMessage(msg_0, rx_0);' in compiled91.fragment
    rendered91 = render(l91)["main.txt"]
    assert "reports_side" in rendered91
    assert "internal_link track_proc" in rendered91
    assert "processor track_proc WSF_TRACK_PROCESSOR" in rendered91
    assert "RED_SPACE_RECON_SATELLITE_550K90I_C_BR" in rendered91
    assert "platform red_sat RED_SPACE_RECON_SATELLITE_550K90I_C_BR" in rendered91

    # #93 periodic_report on_interval
    l93 = Laydown(
        platforms=[
            PlatformSpec(name="red_wz7", side="red", role="uav", model="wz7", domain="air", equipment=["radar"], route=[Waypoint(lat=28.0, lon=121.5, alt_m=15000)]),
            PlatformSpec(name="red_cmd", side="red", role="command_post", domain="ground", equipment=["radar"], commander=True, route=[Waypoint(lat=28.2, lon=120.5)]),
        ]
    )
    req93 = "红方 1 架无侦-7无人机在 28.0 度北 121.5 度东空域巡逻，每隔 30 秒向红方指挥所发送一次位置消息，仿真 300 秒"
    p93, err93 = parse_behaviors(req93, l93, gw)
    assert err93 == "", err93
    assert p93 is not None and p93.behaviors[0].macro_key == "periodic_report"
    assert p93.behaviors[0].trigger.type == "on_interval"
    assert p93.behaviors[0].trigger.interval_sec == 30.0
    apply_behavior_payload(l93, p93, req93)
    compiled93 = compile_behaviors(l93)
    assert compiled93.errors == []
    assert "double next_report = 30;" in compiled93.fragment
    assert 'msg_0.SetType("POS_REPORT");' in compiled93.fragment

    # #94 on_track_received -> MasterRawTrackList + same-side comm/reports_side
    l94 = Laydown(
        platforms=[
            PlatformSpec(name="red_kj500", side="red", role="awacs", model="kj500", domain="air", equipment=["radar"], route=[Waypoint(lat=29.0, lon=121.0, alt_m=9000)]),
            PlatformSpec(name="red_j16", side="red", role="fighter", model="j16", domain="air", count=2, equipment=["radar", "aam"], route=[Waypoint(lat=29.0, lon=121.4, alt_m=8000)]),
            PlatformSpec(name="blue_fighter", side="blue", role="fighter", domain="air", count=2, equipment=["radar"], route=[Waypoint(lat=29.0, lon=122.0, alt_m=8000)]),
        ]
    )
    req94 = "红方 1 架空警-500预警机警戒，一旦收到目标航迹消息就向红方 2 架歼-16发送引导消息，蓝方 2 架战斗机接近，仿真 300 秒"
    p94, err94 = parse_behaviors(req94, l94, gw)
    assert err94 == "", err94
    assert p94 is not None and p94.behaviors[0].trigger.type == "on_track_received"
    apply_behavior_payload(l94, p94, req94)
    assert "comm" in l94.platforms[0].equipment
    assert "comm" in l94.platforms[1].equipment
    controls94 = behavior_controls(l94)
    assert "red_j16" in controls94.reports_side
    compiled94 = compile_behaviors(l94)
    assert compiled94.errors == []
    assert "MasterRawTrackList()" in compiled94.fragment
    assert "trk.OriginatorName() != PLATFORM.Name()" in compiled94.fragment

    # #100 空警-600 -> 福建舰 inside single compound clause
    l100 = Laydown(
        platforms=[
            PlatformSpec(name="red_fujian", side="red", role="carrier", model="type003", domain="surface", equipment=["radar"]),
            PlatformSpec(name="red_kj600", side="red", role="awacs", model="kj600", domain="air", equipment=["radar"]),
            PlatformSpec(name="blue_f35", side="blue", role="fighter", domain="air", count=2, equipment=["radar"]),
        ]
    )
    req100 = "红方 1 艘福建舰和 1 架空警-600在 23.0 度北 122.5 度东海域协同巡逻，空警-600一旦发现目标就向福建舰发送敌情消息，蓝方 2 架 F-35C 飞临，仿真 300 秒"
    p100, err100 = parse_behaviors(req100, l100, gw)
    assert err100 == "", err100
    assert p100 is not None
    assert p100.behaviors[0].actor.platform_name == "red_kj600"
    assert p100.behaviors[0].actions[0].target.platform_name == "red_fujian"
    assert p100.behaviors[0].actions[0].message_type == "ENEMY_REPORT"


def test_check_fragment_allows_base_methods_on_platform_and_rejects_unknown():
    from afsim_lg.laydown.behavior import check_fragment

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_uav", side="red", role="uav", domain="air", equipment=["comm"]),
        ]
    )
    ok_fragment = (
        "edit platform red_uav\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         writeln(PLATFORM.Name(), " ", PLATFORM.IsValid());\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform\n"
    )
    assert check_fragment(ok_fragment, laydown) == ""

    bad_fragment = ok_fragment.replace("PLATFORM.Name()", "PLATFORM.FakeMethod()")
    assert "FakeMethod" in check_fragment(bad_fragment, laydown)
