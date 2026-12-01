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
                name="blue_fighter",
                side="blue",
                count=2,
                route=[Waypoint(lat=30.1, lon=120.1, alt_m=8000)],
            ),
        ]
    )
    return SimpleNamespace(platforms=laydown.platforms, behaviors=list(behaviors))


def _evt(ranges: list[float], *, detected: bool = True) -> EvtSummary:
    return EvtSummary(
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
                "detected": True,
            }
            for index, value in enumerate(ranges)
        ],
        fires=[],
        last_time_sec=300.0,
    )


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
