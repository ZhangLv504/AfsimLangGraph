"""零发射的三分类：物理未进入射程 / 进圈未打 / 无采样无法判定。"""

from types import SimpleNamespace

from afsim_lg.acceptance.checks import evaluate_behaviors
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.laydown.build import _warnings_of
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def _selector(**values) -> SimpleNamespace:
    return SimpleNamespace(**values)


def _rule(
    *,
    macro: str,
    trigger_type: str,
    target: SimpleNamespace | None = None,
) -> SimpleNamespace:
    target = target or _selector(
        kind="slot", platform_name="blue_fighter", slot="leader"
    )
    return SimpleNamespace(
        id="r1",
        source_quote="",
        macro_key=macro,
        actor=_selector(kind="platform_name", platform_name="red_fighter"),
        initial_state=["hold_fire"],
        trigger=SimpleNamespace(
            type=trigger_type,
            time_sec=None,
            observer=None,
            target=None,
            range_km=None,
        ),
        actions=[SimpleNamespace(op="engage_target", target=target, sensor=None)],
    )


def _laydown(*behaviors) -> SimpleNamespace:
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000)],
                weapon_range_km=40.0,
            ),
            PlatformSpec(
                name="red_wingman",
                side="red",
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.05, lon=120.05, alt_m=8000)],
                weapon_range_km=40.0,
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                count=2,
                route=[Waypoint(lat=30.1, lon=120.1, alt_m=8000)],
            ),
        ]
    )
    return SimpleNamespace(platforms=laydown.platforms, behaviors=list(behaviors))


def _evt(
    ranges: list[float],
    *,
    detected: bool = True,
    kills: list[dict] | None = None,
    hits: list[dict] | None = None,
    sensor_events: list[dict] | None = None,
    sides: dict[str, str] | None = None,
) -> EvtSummary:
    return EvtSummary(
        platform_sides=sides or {},
        detections=(
            [{"time": 0.0, "actor": "red_fighter", "target": "blue_fighter_1"}]
            if detected
            else []
        ),
        detect_attempts=[
            {
                "time": float(index),
                "actor": "red_fighter",
                "target": "blue_fighter_1",
                "range_km": value,
                "sensor": "radar",
                "detected": True,
            }
            for index, value in enumerate(ranges)
        ],
        fires=[],
        hits=hits or [],
        kills=kills or [],
        sensor_events=sensor_events or [],
        last_time_sec=300.0,
    )


def _sides() -> dict[str, str]:
    return {
        "red_fighter": "red",
        "red_wingman": "red",
        "blue_fighter_1": "blue",
        "blue_fighter_2": "blue",
    }


def _attempt(
    time: float, range_km: float, *, target: str = "blue_fighter_1"
) -> dict:
    return {
        "time": float(time),
        "actor": "red_fighter",
        "target": target,
        "range_km": float(range_km),
        "sensor": "radar",
        "detected": True,
    }


def _kill_pair(killer: str, victim: str = "blue_fighter_1", time: float = 50.0):
    """构造 evt.py 真实杀伤口径的一对证据：WEAPON_HIT(KILLED) + kills。"""
    hits = [
        {
            "time": float(time),
            "actor": killer,
            "target": victim,
            "result": "KILLED",
            "engagement": 1,
            "miss_distance_m": None,
        }
    ]
    kills = [{"time": float(time), "victim": victim, "killer": killer}]
    return kills, hits


def _emcon_rule(*, sustained: bool = False, trigger_time: float = 100.0):
    actions = [SimpleNamespace(op="sensor_off", sensor="radar", target=None)]
    if not sustained:
        actions.append(SimpleNamespace(op="sensor_on", sensor="radar", target=None))
    return SimpleNamespace(
        id="emcon1",
        source_quote="",
        macro_key="emcon_ingress",
        actor=_selector(kind="platform_name", platform_name="red_fighter"),
        initial_state=["emcon_radar_off"],
        trigger=SimpleNamespace(
            type="on_start" if sustained else "on_time",
            time_sec=None if sustained else trigger_time,
            observer=None,
            target=None,
            range_km=None,
        ),
        actions=actions,
    )


def _emcon_text(state: str = "off") -> str:
    return f"""
platform_type RED_FIGHTER WSF_PLATFORM
   sensor radar WSF_RADAR_SENSOR
      {state}
   end_sensor
end_platform_type
platform red_fighter RED_FIGHTER
   side red
   position 30:00:00.00n 120:00:00.00e altitude 8000 m msl
end_platform
"""


def _check(checks: list[dict], name: str) -> dict:
    return next(item for item in checks if item["name"] == name)


def test_never_in_range_is_warning_not_failure() -> None:
    """全程 147→81 km，射程 40 km：判通过 + 显式 warning。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    checks = evaluate_behaviors(laydown, _evt([147.0, 120.0, 81.4]), "")

    target = _check(checks, "行为目标")
    assert target["ok"] is True
    assert target["severity"] == "warning"
    assert target["code"] == "engagement_out_of_range"
    assert "物理未进入射程" in target["detail"]
    assert "81.4" in target["detail"]


def test_entered_range_without_fire_is_failure() -> None:
    """最近 39 km ≤ 40 km 却没发射：说明脚本或装备有问题，必须判失败。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    checks = evaluate_behaviors(laydown, _evt([147.0, 39.0]), "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "已进入射程但未发射" in target["detail"]


def test_no_detection_samples_is_failure() -> None:
    """没有探测采样时不敢放行，仍按证据不足判失败。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    checks = evaluate_behaviors(laydown, _evt([]), "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "无法判定是否进入射程" in target["detail"]


def test_counterattack_timing_uses_same_exemption() -> None:
    """反击败的“行为时序”与“行为目标”共用同一套射程判据。"""
    laydown = _laydown(
        _rule(macro="detect_and_counterattack", trigger_type="on_detect")
    )
    checks = evaluate_behaviors(laydown, _evt([147.0, 81.4]), "")

    timing = _check(checks, "行为时序")
    assert timing["ok"] is True
    assert timing["severity"] == "warning"
    assert "物理未进入射程" in timing["detail"]


def test_counterattack_in_range_without_fire_is_failure() -> None:
    """反击败进入射程仍无发射记录：保持失败。"""
    laydown = _laydown(
        _rule(macro="detect_and_counterattack", trigger_type="on_detect")
    )
    checks = evaluate_behaviors(laydown, _evt([39.0]), "")

    timing = _check(checks, "行为时序")
    assert timing["ok"] is False
    assert "已进入射程但未发射" in timing["detail"]


def test_warnings_are_aggregated_from_checks() -> None:
    """manifest 级 warnings 只收 severity=warning 的检查项。"""
    checks = [
        {"name": "阵营覆盖", "ok": True, "detail": "阵营齐全"},
        {
            "name": "行为目标",
            "ok": True,
            "detail": "物理未进入射程",
            "severity": "warning",
            "code": "engagement_out_of_range",
        },
    ]
    warnings = _warnings_of(checks)
    assert warnings == [
        {
            "name": "行为目标",
            "code": "engagement_out_of_range",
            "detail": "物理未进入射程",
        }
    ]


# --- ENG-02：目标已被友方他机提前击毁 ---------------------------------


def test_target_destroyed_by_wingman_is_warning_not_failure() -> None:
    """目标在 50s 被僚机击毁、本方零发射：passed + warning，证据含时刻与击毁者。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    kills, hits = _kill_pair("red_wingman")
    evt = _evt([120.0], kills=kills, hits=hits, sides=_sides())
    checks = evaluate_behaviors(laydown, evt, "")

    target = _check(checks, "行为目标")
    assert target["ok"] is True
    assert target["severity"] == "warning"
    assert target["code"] == "engagement_target_destroyed"
    assert "目标已提前被击毁" in target["detail"]
    assert "blue_fighter_1" in target["detail"]
    assert "red_wingman" in target["detail"]
    assert "50s" in target["detail"]


def test_target_destroyed_counterattack_timing_uses_same_exemption() -> None:
    """反击败的行为时序与行为目标共用同一套目标已毁判据。"""
    laydown = _laydown(
        _rule(macro="detect_and_counterattack", trigger_type="on_detect")
    )
    kills, hits = _kill_pair("red_wingman")
    evt = _evt([147.0, 81.4], kills=kills, hits=hits, sides=_sides())
    checks = evaluate_behaviors(laydown, evt, "")

    timing = _check(checks, "行为时序")
    assert timing["ok"] is True
    assert timing["severity"] == "warning"
    assert timing["code"] == "engagement_target_destroyed"
    assert "目标已提前被击毁" in timing["detail"]


def test_entered_range_before_kill_is_failure() -> None:
    """目标存活期（10s）已进 30 km 射程却拒打，50s 才被击毁：不豁免，仍失败。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    kills, hits = _kill_pair("red_wingman")
    evt = _evt([], kills=kills, hits=hits, sides=_sides())
    evt.detect_attempts = [_attempt(10.0, 30.0)]
    checks = evaluate_behaviors(laydown, evt, "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "severity" not in target
    assert "已进入射程但未发射" in target["detail"]
    assert "已提前被击毁" not in target["detail"]


def test_partial_targets_destroyed_is_not_exempt() -> None:
    """规则目标有两架、只击毁一架：不满足“全部目标已毁”，不豁免。"""
    rule = _rule(
        macro="targeted_attack",
        trigger_type="on_in_range",
        target=_selector(kind="group", platform_name="blue_fighter"),
    )
    laydown = _laydown(rule)
    kills, hits = _kill_pair("red_wingman")
    evt = _evt([], kills=kills, hits=hits, sides=_sides())
    checks = evaluate_behaviors(laydown, evt, "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "severity" not in target


def test_kill_by_enemy_is_not_exempt() -> None:
    """击毁者阵营不是友方（蓝方互殴）不能证明“友方他机击毁”，不豁免。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    kills, hits = _kill_pair("blue_fighter_2")
    evt = _evt([], kills=kills, hits=hits, sides=_sides())
    checks = evaluate_behaviors(laydown, evt, "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "severity" not in target


def test_kill_without_named_killer_is_not_exempt() -> None:
    """只有 PLATFORM_BROKEN 口径（killer 为空）无法证明友方击毁者，不豁免。"""
    laydown = _laydown(_rule(macro="targeted_attack", trigger_type="on_in_range"))
    evt = _evt(
        [],
        kills=[{"time": 50.0, "victim": "blue_fighter_1", "killer": ""}],
        sides=_sides(),
    )
    checks = evaluate_behaviors(laydown, evt, "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "severity" not in target


# --- ENG-02：EMCON 静默期 ----------------------------------------------


def test_emcon_silent_phase_explains_zero_fire() -> None:
    """雷达初始 off、触发后仍未开机且 0 次主动探测：零发射判 warning 豁免。

    开机未触发本身仍由行为开关机单独判失败，交战豁免不掩盖该失败项。
    """
    laydown = _laydown(
        _rule(macro="targeted_attack", trigger_type="on_in_range"),
        _emcon_rule(),
    )
    evt = _evt([], detected=False, sides=_sides())
    checks = evaluate_behaviors(laydown, evt, _emcon_text())

    target = _check(checks, "行为目标")
    assert target["ok"] is True
    assert target["severity"] == "warning"
    assert target["code"] == "engagement_emcon_silent"
    assert "EMCON 静默期" in target["detail"]
    assert "初始 off" in target["detail"]
    assert "100s" in target["detail"]


def test_emcon_sustained_silence_explains_zero_fire() -> None:
    """持续静默型 EMCON（无 sensor_on）：交战与开关机两项均通过，交战挂 warning。"""
    laydown = _laydown(
        _rule(macro="targeted_attack", trigger_type="on_in_range"),
        _emcon_rule(sustained=True),
    )
    evt = _evt([], detected=False)
    checks = evaluate_behaviors(laydown, evt, _emcon_text())

    target = _check(checks, "行为目标")
    assert target["ok"] is True
    assert target["code"] == "engagement_emcon_silent"
    assert "持续静默" in target["detail"]
    switch = _check(checks, "行为开关机")
    assert switch["ok"] is True


def test_emcon_counterattack_without_detection_is_warning() -> None:
    """反击败在静默期无首次探测：时序项按 EMCON 豁免判 warning，不再证据不足。"""
    laydown = _laydown(
        _rule(macro="detect_and_counterattack", trigger_type="on_detect"),
        _emcon_rule(sustained=True),
    )
    evt = _evt([], detected=False)
    checks = evaluate_behaviors(laydown, evt, _emcon_text())

    timing = _check(checks, "行为时序")
    assert timing["ok"] is True
    assert timing["severity"] == "warning"
    assert timing["code"] == "engagement_emcon_silent"


def test_emcon_without_sensor_evidence_is_failure() -> None:
    """无初始状态声明、无开关机事件时不能证明传感器挂载与静默，不豁免。"""
    laydown = _laydown(
        _rule(macro="targeted_attack", trigger_type="on_in_range"),
        _emcon_rule(sustained=True),
    )
    evt = _evt([], detected=False)
    checks = evaluate_behaviors(laydown, evt, "")

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "severity" not in target
    assert "无法判定是否进入射程" in target["detail"]


def test_counterattack_fire_without_detection_is_not_exempt() -> None:
    """已有发射却无探测不是零发射：即使目标后被他机击毁，时序仍判失败。"""
    laydown = _laydown(
        _rule(macro="detect_and_counterattack", trigger_type="on_detect")
    )
    kills, hits = _kill_pair("red_wingman")
    evt = _evt([], detected=False, kills=kills, hits=hits, sides=_sides())
    evt.fires = [{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter_1"}]
    checks = evaluate_behaviors(laydown, evt, "")

    timing = _check(checks, "行为时序")
    assert timing["ok"] is False
    assert "没有首次探测记录" in timing["detail"]


def test_turned_on_then_in_range_without_fire_is_failure() -> None:
    """开机解禁后已进射程（30 km）仍零发射：静默期结束，不豁免，必须失败。"""
    laydown = _laydown(
        _rule(macro="targeted_attack", trigger_type="on_in_range"),
        _emcon_rule(),
    )
    evt = _evt(
        [],
        sensor_events=[
            {"time": 100.0, "actor": "red_fighter", "sensor": "radar", "state": "on"}
        ],
    )
    evt.detect_attempts = [_attempt(110.0, 30.0)]
    checks = evaluate_behaviors(laydown, evt, _emcon_text())

    target = _check(checks, "行为目标")
    assert target["ok"] is False
    assert "severity" not in target
    assert "已进入射程但未发射" in target["detail"]
