"""零模型确定性底座合成器（Phase 1A）。

当模型服务不可用、超时、返回损坏 JSON 或校验重试耗尽时，
基于确定性抽取的 `RequirementSpec` 原文事实合成基础 `Laydown`，
绝不在事实不足时编造假占位工程。
"""

from __future__ import annotations

from afsim_lg.domain.requirement.model import PositionFact, RequirementSpec, UnitFact
from afsim_lg.laydown.platforms import model_by_key
from afsim_lg.laydown.roles import Role, role_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

DEFAULT_THEATER_LAT = 30.0
DEFAULT_THEATER_LON = 120.0
SYNTH_NOTE = "模型解析不可用或失败，已基于 RequirementSpec 确定性合成基础态势"
DEFAULT_POS_NOTE = "部分实体在原文未声明绝对坐标，已落位到默认任务区参考坐标"


def _default_alt_and_speed(role: Role) -> tuple[float, float | None]:
    if role.domain == "space":
        return 0.0, None
    if role.domain == "subsurface":
        alt = round(0.5 * (role.alt_m[0] + role.alt_m[1]), 1) if role.alt_m else -100.0
        spd = round(0.5 * (role.speed_kts[0] + role.speed_kts[1]), 1) if role.speed_kts[1] > 0 else 10.0
        return alt, spd
    if role.domain == "air":
        alt = round(0.5 * (role.alt_m[0] + role.alt_m[1]), 1) if role.alt_m[1] > 0 else 8000.0
        spd = round(0.5 * (role.speed_kts[0] + role.speed_kts[1]), 1) if role.speed_kts[1] > 0 else 420.0
        return alt, spd
    spd = round(0.5 * (role.speed_kts[0] + role.speed_kts[1]), 1) if role.speed_kts[1] > 0 else 0.0
    return 0.0, spd


def _resolve_unit_side(unit: UnitFact, spec: RequirementSpec) -> str | None:
    if unit.side is not None:
        return unit.side
    prior = [fact for fact in spec.sides if fact.ref.start <= unit.ref.start]
    if prior:
        return prior[-1].side
    distinct_sides = list(dict.fromkeys(fact.side for fact in spec.sides))
    if len(distinct_sides) == 1:
        return distinct_sides[0]
    return None


def _duration_from_spec(spec: RequirementSpec) -> float:
    for fact in spec.timing:
        if fact.kind == "duration":
            val = fact.value.get("duration_sec")
            if isinstance(val, (int, float)) and val > 0:
                return float(val)
    return 300.0


def _match_positions(
    side: str,
    role: Role,
    same_side_units: int,
    spec: RequirementSpec,
) -> list[PositionFact]:
    positions = sorted(spec.positions, key=lambda item: item.ref.start)
    by_side_role = [
        fact for fact in positions if fact.side == side and fact.role_key == role.key
    ]
    if by_side_role:
        return by_side_role
    by_side = [fact for fact in positions if fact.side == side]
    if by_side:
        return by_side if same_side_units == 1 else [by_side[0]]
    by_role = [fact for fact in positions if fact.side is None and fact.role_key == role.key]
    if by_role:
        return [by_role[0]]
    return [positions[0]] if positions else []


def degradations_from_laydown(laydown: Laydown) -> list[dict]:
    """从合成后的 Laydown 留痕提取结构化降级记录。"""
    notes = getattr(laydown, "auto_notes", None) or []
    items: list[dict] = []
    if SYNTH_NOTE in notes:
        items.append(
            {
                "code": "FALLBACK_SYNTHESIS",
                "stage": "parse",
                "detail": SYNTH_NOTE,
                "source": "requirement_spec",
            }
        )
    if DEFAULT_POS_NOTE in notes:
        items.append(
            {
                "code": "DEFAULT_THEATER_POSITION",
                "stage": "parse",
                "detail": DEFAULT_POS_NOTE,
                "source": "fallback_synth",
            }
        )
    return items


def synthesize_laydown(
    requirement: str,
    spec: RequirementSpec | None,
) -> tuple[Laydown | None, list[dict]]:
    """根据 `RequirementSpec` 确定性合成基础部署结构。

    Args:
        requirement: 用户原始想定文本。
        spec: 已抽取的唯一需求事实。

    Returns:
        `(Laydown | None, degradations)`；若原文缺少有效实体或阵营事实，
        返回 `(None, [])`，不编造假占位工程。
    """
    if not requirement or not requirement.strip() or spec is None:
        return None, []

    valid_units = [
        unit
        for unit in spec.units
        if unit.role_key != "battalion" and role_by_key(unit.role_key) is not None
    ]
    if not valid_units:
        return None, []

    resolved_pairs: list[tuple[UnitFact, Role, str]] = []
    for unit in valid_units:
        role = role_by_key(unit.role_key)
        if role is None:
            continue
        side = _resolve_unit_side(unit, spec)
        if side is None:
            continue
        resolved_pairs.append((unit, role, side))

    if not resolved_pairs:
        return None, []

    side_unit_counts: dict[str, int] = {}
    for _, _, side in resolved_pairs:
        side_unit_counts[side] = side_unit_counts.get(side, 0) + 1

    platforms: list[PlatformSpec] = []
    used_names: set[str] = set()
    used_default_pos = False
    side_offset_index: dict[str, int] = {}

    for unit, role, side in resolved_pairs:
        base_name = f"{side}_{role.key}"
        name = base_name
        suffix = 2
        while name in used_names:
            name = f"{base_name}_u{suffix}"
            suffix += 1
        used_names.add(name)

        count = unit.count if unit.count is not None and unit.count > 0 else 1
        model_key = unit.model_key if unit.model_key and model_by_key(unit.model_key) else None
        model_mention = None if model_key else unit.model_word

        alt_m, speed_kts = _default_alt_and_speed(role)
        matched_positions = _match_positions(
            side, role, side_unit_counts.get(side, 1), spec
        )
        route: list[Waypoint] = []
        if matched_positions:
            for wp_idx, pos in enumerate(matched_positions):
                wp_alt = float(pos.alt_m) if pos.alt_m is not None else alt_m
                wp_kwargs: dict = {
                    "lat": float(pos.lat),
                    "lon": float(pos.lon),
                    "alt_m": wp_alt,
                }
                if speed_kts is not None and wp_idx == 0:
                    wp_kwargs["speed_kts"] = speed_kts
                route.append(Waypoint(**wp_kwargs))
                if role.domain == "space":
                    break
        else:
            used_default_pos = True
            side_idx = side_offset_index.get(side, 0)
            side_offset_index[side] = side_idx + 1
            lon_shift = 0.0 if side == "red" else (0.5 if side == "blue" else 0.25)
            wp_kwargs = {
                "lat": DEFAULT_THEATER_LAT + side_idx * 0.05,
                "lon": DEFAULT_THEATER_LON + lon_shift,
                "alt_m": alt_m,
            }
            if speed_kts is not None:
                wp_kwargs["speed_kts"] = speed_kts
            route.append(Waypoint(**wp_kwargs))

        platforms.append(
            PlatformSpec(
                name=name,
                side=side,
                role=role.key,
                model=model_key,
                model_mention=model_mention,
                domain=role.domain,
                count=count,
                route=route,
                equipment=list(role.equipment),
                commander=bool(unit.commander),
            )
        )

    for side in dict.fromkeys(p.side for p in platforms):
        side_platforms = [p for p in platforms if p.side == side]
        if side_platforms and not any(p.commander for p in side_platforms):
            side_platforms[0].commander = True

    duration_sec = _duration_from_spec(spec)
    laydown = Laydown(
        scenario=requirement.strip()[:100],
        duration_sec=duration_sec,
        platforms=platforms,
    )
    laydown.auto_notes.append(SYNTH_NOTE)
    if used_default_pos:
        laydown.auto_notes.append(DEFAULT_POS_NOTE)
    return laydown, degradations_from_laydown(laydown)
