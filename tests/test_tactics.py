"""阶段 46 S46-2 战术 IR 的 schema、选择器与宏展开测试。"""

import json
from dataclasses import FrozenInstanceError, fields
from typing import get_args

import pytest
from pydantic import ValidationError

from afsim_lg.domain.tactics import (
    TACTIC_MACRO_BY_KEY,
    TACTIC_MACROS,
    ActionOp,
    ActionSpec,
    AltitudeProfileSpec,
    BehaviorRule,
    BehaviorSpecPayload,
    MemberSlot,
    Selector,
    SelectorKind,
    TacticMacro,
    TIER3_GATES,
    TriggerSpec,
    TriggerType,
    UnmappedBehavior,
)


def _rule(**overrides) -> dict:
    value = {
        "id": "rule-1",
        "source_quote": "红方发现目标后反击",
        "actor": {"kind": "side", "side": "red"},
        "trigger": {"type": "on_detect"},
        "actions": [{"op": "engage_target"}],
    }
    value.update(overrides)
    return value


def test_schema_defines_controlled_vocabularies_and_exact_fields():
    assert get_args(MemberSlot) == ("leader", "wingman", "flagship", "escort", "vanguard")
    assert get_args(SelectorKind) == (
        "side",
        "group",
        "slot",
        "trigger_target",
        "nearest_hostile",
    )
    assert get_args(TriggerType) == (
        "on_start",
        "on_time",
        "on_interval",
        "on_detect",
        "on_in_range",
        "on_track_received",
        "on_message_received",
        "on_under_attack",
        "on_track_lost",
    )
    assert get_args(ActionOp) == (
        "set_altitude_profile",
        "sensor_off",
        "sensor_on",
        "hold_fire",
        "engage_target",
        "share_track",
        "send_message",
        "maneuver_intercept",
        "maneuver_escort",
        "maneuver_evade",
        "jam_on",
        "jam_off",
        "cease_fire",
        "assign_task",
        "set_speed_profile",
        "maneuver_orbit",
    )
    assert set(Selector.model_fields) == {"kind", "side", "platform_name", "slot"}
    assert set(TriggerSpec.model_fields) == {
        "type",
        "observer",
        "target",
        "range_km",
        "time_sec",
        "interval_sec",
    }
    assert set(ActionSpec.model_fields) == {
        "op",
        "target",
        "protect",
        "sensor",
        "weapon",
        "message_type",
        "profile",
        "altitude_m",
        "speed_mps",
        "duration_sec",
        "count",
        "interval_sec",
        "frequency_mhz",
        "bandwidth_mhz",
    }
    assert set(AltitudeProfileSpec.model_fields) == {
        "actor",
        "profile",
        "altitude_m",
        "source_quote",
    }
    assert set(BehaviorRule.model_fields) == {
        "id",
        "source_quote",
        "actor",
        "initial_state",
        "trigger",
        "actions",
        "macro_key",
        "resolution",
        "approximation_note",
    }
    assert set(UnmappedBehavior.model_fields) == {"source_quote", "reason", "category"}
    assert set(BehaviorSpecPayload.model_fields) == {
        "altitude_profiles",
        "behaviors",
        "unmapped_behaviors",
    }
    assert {field.name for field in fields(TacticMacro)} == {
        "key",
        "tier",
        "aliases",
        "requires_equipment",
        "requires_comm",
        "grounding_level",
        "approximation_note",
        "verifier_kind",
        "actions",
    }


def test_schema_defaults_and_numeric_constraints():
    trigger = TriggerSpec(type="on_time", time_sec=0)
    assert trigger.observer is None
    assert trigger.target is None
    assert trigger.range_km is None
    assert trigger.time_sec == 0

    action = ActionSpec(op="set_speed_profile")
    assert all(
        getattr(action, name) is None
        for name in (
            "speed_mps",
            "duration_sec",
            "count",
            "interval_sec",
            "frequency_mhz",
            "bandwidth_mhz",
        )
    )
    action = ActionSpec(
        op="jam_on",
        speed_mps=1,
        duration_sec=1,
        count=1,
        interval_sec=1,
        frequency_mhz=1,
        bandwidth_mhz=1,
    )
    assert action.count == 1

    rule = BehaviorRule.model_validate(_rule())
    assert rule.initial_state == []
    assert rule.macro_key is None
    assert rule.resolution == "exact"
    assert rule.approximation_note is None
    assert UnmappedBehavior(source_quote="原文", reason="未映射").category == "tactic_unmapped"
    assert BehaviorSpecPayload().model_dump() == {
        "altitude_profiles": [],
        "behaviors": [],
        "unmapped_behaviors": [],
    }


@pytest.mark.parametrize(
    ("value", "invalid_path"),
    [
        ({"type": "unknown"}, ("type",)),
        ({"type": "on_in_range", "range_km": 0}, ("range_km",)),
        ({"type": "on_time", "time_sec": -1}, ("time_sec",)),
    ],
)
def test_trigger_rejects_invalid_values(value, invalid_path):
    with pytest.raises(ValidationError) as error:
        TriggerSpec.model_validate(value)
    assert all(error["loc"][0] in invalid_path for error in error.value.errors())


@pytest.mark.parametrize("name", ("speed_mps", "duration_sec", "interval_sec", "frequency_mhz", "bandwidth_mhz"))
def test_action_rejects_nonpositive_parameters(name):
    with pytest.raises(ValidationError) as error:
        ActionSpec.model_validate({"op": "jam_on", name: 0})
    assert error.value.errors()[0]["loc"] == (name,)


@pytest.mark.parametrize("count", [0, -1])
def test_action_rejects_nonpositive_count(count):
    with pytest.raises(ValidationError):
        ActionSpec(op="engage_target", count=count)


def test_selector_side_requires_side_and_platform_name_is_optional():
    selector = Selector(kind="side", side="red")
    assert selector.side == "red"
    assert selector.platform_name is None
    assert Selector(kind="side", side="blue", platform_name="blue_fighter").platform_name == "blue_fighter"
    with pytest.raises(ValidationError) as error:
        Selector(kind="side")
    assert error.value.errors()[0]["loc"] == ()


def test_selector_slot_requires_slot_and_allows_platform_binding():
    selector = Selector(kind="slot", slot="leader", platform_name="red_fighter")
    assert selector.slot == "leader"
    assert selector.platform_name == "red_fighter"
    with pytest.raises(ValidationError) as error:
        Selector(kind="slot")
    assert error.value.errors()[0]["loc"] == ()


@pytest.mark.parametrize("kind", ["group", "trigger_target", "nearest_hostile"])
def test_other_selector_kinds_need_no_side_or_slot(kind):
    assert Selector(kind=kind).model_dump() == {
        "kind": kind,
        "side": None,
        "platform_name": None,
        "slot": None,
    }


@pytest.mark.parametrize(
    "value",
    [
        {"kind": "unknown"},
        {"kind": "side", "side": "orange"},
        {"kind": "slot", "slot": "captain"},
    ],
)
def test_selector_rejects_values_outside_controlled_vocabulary(value):
    with pytest.raises(ValidationError):
        Selector.model_validate(value)


@pytest.mark.parametrize(
    "key",
    ["low_alt_penetration", "targeted_attack", "detect_and_counterattack", "emcon_ingress"],
)
def test_first_tier_macros_fill_omitted_actions(key):
    macro = TACTIC_MACRO_BY_KEY[key]
    data = _rule(macro_key=key)
    del data["actions"]

    rule = BehaviorRule.model_validate(data)

    assert rule.macro_key == key
    assert [action.op for action in rule.actions] == [action.op for action in macro.actions]
    assert rule.actions[0] is not macro.actions[0]
    assert all(isinstance(action, ActionSpec) for action in rule.actions)


def test_macro_actions_are_not_shared_between_rules_or_with_registry():
    data = _rule(macro_key="detect_and_counterattack")
    del data["actions"]
    first = BehaviorRule.model_validate(data)
    second = BehaviorRule.model_validate(data)

    first.actions[1].target.side = "blue"

    assert second.actions[1].target.side is None
    assert TACTIC_MACRO_BY_KEY["detect_and_counterattack"].actions[1].target.side is None


def test_explicit_actions_override_macro_defaults():
    rule = BehaviorRule.model_validate(
        _rule(macro_key="targeted_attack", actions=[{"op": "cease_fire"}])
    )
    assert [action.op for action in rule.actions] == ["cease_fire"]


def test_rule_without_macro_requires_at_least_one_action():
    data = _rule()
    del data["actions"]
    with pytest.raises(ValidationError) as error:
        BehaviorRule.model_validate(data)
    assert error.value.errors()[0]["loc"] == ("actions",)
    with pytest.raises(ValidationError):
        BehaviorRule.model_validate(_rule(actions=[]))


def test_unknown_macro_is_rejected_instead_of_silently_ignored():
    with pytest.raises(ValidationError) as error:
        BehaviorRule.model_validate(_rule(macro_key="not_registered"))
    assert "未知战术宏" in str(error.value)


def test_tactic_macro_registry_metadata_and_immutability():
    assert len(TACTIC_MACROS) >= 5
    assert len({macro.key for macro in TACTIC_MACROS}) == len(TACTIC_MACROS)
    for macro in TACTIC_MACROS:
        assert macro.tier in {1, 2, 3}
        assert macro.aliases
        assert isinstance(macro.requires_equipment, tuple)
        assert isinstance(macro.requires_comm, bool)
        assert macro.grounding_level in {"exact", "approximated"}
        assert macro.approximation_note
        assert macro.verifier_kind
        assert macro.actions
        assert all(isinstance(action, ActionSpec) for action in macro.actions)
        assert TACTIC_MACRO_BY_KEY[macro.key] is macro
        if macro.tier == 1:
            assert macro.requires_comm is False

    low_alt = TACTIC_MACRO_BY_KEY["low_alt_penetration"]
    assert low_alt.grounding_level == "approximated"
    assert "DTED" in low_alt.approximation_note
    assert low_alt.actions == (ActionSpec(op="set_altitude_profile", profile="low"),)
    with pytest.raises(FrozenInstanceError):
        low_alt.tier = 2


def test_tier3_gates_require_explicit_engine_evidence():
    assert set(TIER3_GATES) == {
        "dynamic_sead_jamming",
        "cooperative_engagement",
    }
    assert "StartJamming" in TIER3_GATES["dynamic_sead_jamming"]
    assert "Noise_J/N >= 10 dB" in TIER3_GATES["dynamic_sead_jamming"]
    assert "approximated" in TIER3_GATES["dynamic_sead_jamming"]
    assert "WSF_PERFECT_TRACKER" in TIER3_GATES["cooperative_engagement"]
    assert "WSF_UPLINK_PROCESSOR" in TIER3_GATES["cooperative_engagement"]


def test_dynamic_sead_is_an_approximated_tier3_macro_with_explicit_bandwidth():
    macro = TACTIC_MACRO_BY_KEY["dynamic_sead_jamming"]

    assert macro.tier == 3
    assert macro.requires_equipment == ("esm", "jammer")
    assert macro.requires_comm is False
    assert macro.grounding_level == "approximated"
    assert "3 MHz" in macro.approximation_note
    assert macro.actions == (ActionSpec(op="jam_on", weapon="jammer"),)


def test_wingman_cover_is_an_approximated_communication_macro():
    macro = TACTIC_MACRO_BY_KEY["wingman_cover"]

    assert macro.tier == 2
    assert macro.aliases == ("僚机掩护", "长僚协同", "二号机护航", "僚机护航")
    assert macro.requires_equipment == ("comm",)
    assert macro.requires_comm is True
    assert macro.grounding_level == "approximated"
    assert macro.approximation_note == "掩护按僚机关闭本机雷达、接收长机共享航迹后伴随占位并优先拦截威胁近似"
    assert macro.verifier_kind == "wingman_cover"
    assert macro.actions == (
        ActionSpec(op="share_track"),
        ActionSpec(op="maneuver_escort"),
        ActionSpec(op="engage_target", target=Selector(kind="trigger_target")),
    )

    data = _rule(macro_key="wingman_cover", resolution="approximated")
    del data["actions"]
    rule = BehaviorRule.model_validate(data)
    assert [action.op for action in rule.actions] == [
        "share_track",
        "maneuver_escort",
        "engage_target",
    ]
    assert rule.actions[2].target == Selector(kind="trigger_target")
    assert rule.actions[0] is not macro.actions[0]


def test_behavior_payload_round_trips_as_ordinary_json():
    payload = BehaviorSpecPayload.model_validate(
        {
            "altitude_profiles": [
                {
                    "actor": {"kind": "group", "platform_name": "blue_fighter"},
                    "profile": "low",
                    "source_quote": "蓝方战斗机低空突防",
                }
            ],
            "behaviors": [
                {
                    "id": "red-counterattack",
                    "source_quote": "红方发现目标后反击",
                    "actor": {"kind": "side", "side": "red"},
                    "trigger": {
                        "type": "on_detect",
                        "target": {"kind": "nearest_hostile"},
                    },
                    "macro_key": "detect_and_counterattack",
                },
                _rule(
                    id="blue-emcon",
                    actor={"kind": "side", "side": "blue"},
                    trigger={"type": "on_in_range", "range_km": 30},
                    macro_key="emcon_ingress",
                    actions=None,
                ),
            ],
            "unmapped_behaviors": [
                {"source_quote": "实施复杂协同", "reason": "当前词库未覆盖"}
            ],
        }
    )

    dumped = payload.model_dump(mode="json")
    encoded = json.dumps(dumped, ensure_ascii=False)
    decoded = json.loads(encoded)

    assert decoded == dumped
    assert BehaviorSpecPayload.model_validate(decoded) == payload
    assert decoded["altitude_profiles"][0]["altitude_m"] is None
    assert decoded["behaviors"][0]["macro_key"] == "detect_and_counterattack"
    assert [item["op"] for item in decoded["behaviors"][0]["actions"]] == [
        "hold_fire",
        "engage_target",
    ]
    assert [item["op"] for item in decoded["behaviors"][1]["actions"]] == [
        "sensor_off",
        "sensor_on",
    ]
    assert json.loads(payload.model_dump_json()) == dumped
    assert set(decoded) == {"altitude_profiles", "behaviors", "unmapped_behaviors"}


def test_comm_macros_regexes_cover_controlled_comm_scenarios_without_gold_drift():
    from afsim_lg.domain.tactics import (
        DETECT_REPORT_RE,
        PERIODIC_REPORT_RE,
        has_controlled_tactic,
    )

    detect_cases = [
        "红方 1 颗遥感卫星携带通信终端过顶侦察，发现目标后向红方 1 个指挥所发送目标消息，仿真 600 秒",
        "红方 1 艘 815A电子侦察船侦察，发现蓝方 1 艘伯克级驱逐舰后向红方 1 艘 052D 驱逐舰发送航迹，仿真 300 秒",
        "红方 1 架空警-500预警机警戒，一旦收到目标航迹消息就向红方 2 架歼-16发送引导消息，仿真 300 秒",
        "蓝方 1 架 RQ-4B 无人机巡逻，一旦仿真时间超过 120 秒就向蓝方 1 个指挥所发送情报消息，仿真 300 秒",
        "红方 1 艘 052D型驱逐舰搜索，一旦航迹数大于 0 就向红方 1 架空警-600预警机发送目标状态消息，仿真 300 秒",
        "红方 1 架直-10直升机侦察，发现目标后向红方 2 辆 155 毫米自行火炮发送目标坐标消息，仿真 300 秒",
        "红方 2 架翼龙-2无人机巡逻，一旦发现目标就向红方 1 个地面雷达站发送告警消息，仿真 300 秒",
        "空警-600一旦发现目标就向福建舰发送敌情消息，仿真 300 秒",
    ]
    for req in detect_cases:
        assert DETECT_REPORT_RE.search(req) is not None, req
        assert has_controlled_tactic(req) is True, req

    periodic_cases = [
        "红方 1 架无侦-7无人机巡逻，每隔 30 秒向红方指挥所发送一次位置消息，仿真 300 秒",
        "红方 1 个观通站部署，每隔 45 秒向红方指挥所发送一次海面态势摘要，仿真 300 秒",
    ]
    for req in periodic_cases:
        assert PERIODIC_REPORT_RE.search(req) is not None, req
        assert has_controlled_tactic(req) is True, req

    # g123-c2-chain 仍保留 behavior_fallback 边界，不被受控通联抢走
    assert not has_controlled_tactic(
        "红方 1 个地面雷达站和 1 个指挥所组网，雷达站发现目标后上报给指挥所，仿真 120 秒"
    )
    assert TACTIC_MACRO_BY_KEY["detect_and_report"].requires_comm is True
    assert TACTIC_MACRO_BY_KEY["periodic_report"].requires_comm is True
