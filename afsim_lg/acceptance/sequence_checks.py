"""Spec 行为片段与事件顺序检查。"""

import re

from afsim_lg.acceptance.checks import _check
from afsim_lg.acceptance.function_checks import _arm_only_without_emitter
from afsim_lg.acceptance.spec_utils import (
    FIRE_EQUIPMENT,
    _fire_range_km,
    _instance_points,
    _point_distance,
)
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.behavior import EDIT_PLATFORM_RE
from afsim_lg.laydown.render import resolve_routes
from afsim_lg.laydown.schema import Laydown

SEQUENCE_ACTIONS = (
    ("radar", ("发现", "探测", "搜索", "侦察", "识别")),
    ("jam", ("干扰", "压制")),
    ("fire", ("发射", "开火", "打击", "攻击", "拦截")),
    ("kill", ("摧毁", "击落", "命中")),
)
SEQUENCE_LABELS = {"radar": "探测", "jam": "干扰", "fire": "发射", "kill": "摧毁"}


def _behavior_checks(
    fragment: str, main_text: str, evidence: dict, spec: RequirementSpec
) -> list[dict]:
    """检查行为片段是否落到真实平台并产生 Spec 要求的事件。"""
    checks: list[dict] = []
    instances = set(re.findall(r"(?mi)^\s*platform\s+([A-Za-z_][A-Za-z0-9_]*)\s", main_text))
    edited = sorted({match.group(1) for match in EDIT_PLATFORM_RE.finditer(fragment)})
    if edited:
        missing = [name for name in edited if name not in instances]
        checks.append(
            _check(
                "行为目标",
                not missing,
                f"工程里没有 {'、'.join(missing)}" if missing else f"编辑了 {'、'.join(edited)}",
            )
        )
    asked = {fact.item for fact in spec.equipment if fact.polarity == "positive"}
    tactic_keys = {fact.key for fact in spec.tactics}
    wants_fire = "fire" in asked or bool(asked & set(FIRE_EQUIPMENT))
    if "Fire(" in fragment and (
        wants_fire
        or tactic_keys
        & {
            "targeted_attack",
            "detect_and_counterattack",
            "cooperative_engagement",
            "detect_jam_fire",
            "per_unit_salvo",
        }
    ):
        fires = evidence.get("fires") or 0
        checks.append(_check("行为开火", fires > 0, f"片段要求开火，实际发射 {fires} 次"))
    if "StartJamming(" in fragment and (
        "jammer" in asked or bool(tactic_keys & {"dynamic_sead_jamming", "detect_jam_fire"})
    ):
        jammings = evidence.get("jammings") or 0
        checks.append(_check("行为干扰", jammings > 0, f"片段要求干扰，实际 {jammings} 次"))
    return checks


def _requirement_sequence(spec: RequirementSpec) -> list[str]:
    fact = next((item for item in spec.timing if item.kind == "sequence"), None)
    return list(fact.value.get("actions", [])) if fact else []


def _first_event_time(summary, key: str) -> float | None:
    events = {
        "radar": summary.detections,
        "jam": summary.jammings,
        "fire": summary.fires,
        "kill": summary.kills,
    }.get(key) or []
    return events[0]["time"] if events else None


def _fire_within_envelope(laydown: Laydown) -> bool:
    fire_platforms = [
        platform for platform in laydown.platforms if set(FIRE_EQUIPMENT) & set(platform.equipment)
    ]
    if not fire_platforms:
        return False
    if _arm_only_without_emitter(laydown, fire_platforms):
        return False
    points = _instance_points(laydown, resolve_routes(laydown))
    nearest = min(
        (
            _point_distance(first[2], first[3], second[2], second[3])
            for index, first in enumerate(points)
            for second in points[index + 1 :]
            if first[0] != second[0]
        ),
        default=float("inf"),
    )
    weapon_range = max(_fire_range_km(platform) for platform in fire_platforms)
    return nearest <= weapon_range


def _sequence_checks(
    spec: RequirementSpec, summary, laydown: Laydown | None = None
) -> list[dict]:
    """按 Spec 事件链核对真实事件顺序。"""
    chain = _requirement_sequence(spec)
    if summary is None or len(chain) < 2:
        return []
    times = {key: _first_event_time(summary, key) for key in chain}
    if times.get("fire") is None and laydown is not None and not _fire_within_envelope(laydown):
        chain = [key for key in chain if key != "fire"]
    if len(chain) < 2:
        return []
    ordered_text = "→".join(SEQUENCE_LABELS[key] for key in chain)
    missing = [key for key in chain if times[key] is None]
    if missing:
        labels = "、".join(SEQUENCE_LABELS[key] for key in missing)
        return [_check("事件顺序", False, f"要求 {ordered_text}，但缺少{labels}事件")]
    detail = "，".join(f"首次{SEQUENCE_LABELS[key]} {times[key]:g}s" for key in chain)
    ordered = all(times[first] <= times[second] for first, second in zip(chain, chain[1:]))
    return [_check("事件顺序", ordered, detail)]
