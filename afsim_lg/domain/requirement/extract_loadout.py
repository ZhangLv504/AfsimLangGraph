"""装备、武器参数与传感参数事实抽取。"""

import re

from afsim_lg.domain.requirement.common import role_at, side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import EquipmentFact, SensingFact, WeaponParamFact
from afsim_lg.domain.rules.equipment import (
    EQUIPMENT_TERMS,
    NEGATION_WORDS,
    NEGATABLE_TERMS,
    ONLY_WORDS,
    RADAR_RANGE_RE,
    _negatable_in,
)
from afsim_lg.domain.rules.geometry import _clause_spans
from afsim_lg.domain.rules.quantities import (
    MISSILE_QTY_RE,
    WEAPON_RANGE_RE,
    _missile_quantity,
    _side_quantities,
    _weapon_range,
)


def _number(raw: str) -> int:
    from afsim_lg.domain.rules.quantities import CN_NUMBERS

    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw, 0)


def extract_equipment(raw: str) -> list[EquipmentFact]:
    """抽取装备肯定、否定与唯一限定。"""
    facts: list[EquipmentFact] = []
    for start, end in _clause_spans(raw):
        clause = raw[start:end]
        side = side_at(raw, end)
        role = role_at(raw, end)
        for markers, polarity in ((NEGATION_WORDS, "negative"), (ONLY_WORDS, "only")):
            for marker in markers:
                position = clause.find(marker)
                while position >= 0:
                    window = clause[position + len(marker) : position + len(marker) + 14]
                    for item in sorted(_negatable_in(window)):
                        match_start = start + position
                        match_end = min(end, start + position + len(marker) + len(window))
                        facts.append(
                            EquipmentFact(
                                side=side,
                                role_key=role.key if role else None,
                                item=item,
                                polarity=polarity,
                                ref=source_ref(raw, match_start, match_end),
                                side_ref=side_ref(raw, match_start),
                            )
                        )
                    position = clause.find(marker, position + 1)
        for item, terms in EQUIPMENT_TERMS.items():
            for term in terms:
                position = clause.find(term)
                if position < 0:
                    continue
                if any(
                    fact.ref.start <= start + position < fact.ref.end
                    and fact.polarity in {"negative", "only"}
                    for fact in facts
                ):
                    continue
                facts.append(
                    EquipmentFact(
                        side=side,
                        role_key=role.key if role else None,
                        item=item,
                        polarity="positive",
                        ref=source_ref(raw, start + position, start + position + len(term)),
                        side_ref=side_ref(raw, start + position),
                    )
                )
                break
    return facts


def extract_weapon_params(raw: str) -> list[WeaponParamFact]:
    """抽取弹量、射程、弹匣深度与装填增量。"""
    facts: list[WeaponParamFact] = []
    for match in MISSILE_QTY_RE.finditer(raw):
        facts.append(
            WeaponParamFact(
                side=side_at(raw, match.start()),
                kind="quantity",
                value=_number(match.group(1)),
                unit="枚",
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for match in WEAPON_RANGE_RE.finditer(raw):
        value = float(match.group(1) or match.group(2))
        facts.append(
            WeaponParamFact(
                side=side_at(raw, match.start()),
                kind="range_km",
                value=value,
                unit="km",
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for pattern, kind, unit in (
        (re.compile(r"每(?:轮|次)\s*(?:发射\s*)?(\d+|[一二两三四五六七八九十]+)\s*枚"), "magazine_depth", "枚"),
        (re.compile(r"每次\s*装填\s*(\d+|[一二两三四五六七八九十]+)\s*枚"), "reload_increment", "枚"),
    ):
        for match in pattern.finditer(raw):
            facts.append(
                WeaponParamFact(
                    side=side_at(raw, match.start()),
                    kind=kind,
                    value=_number(match.group(1)),
                    unit=unit,
                    ref=source_ref(raw, match.start(), match.end()),
                    side_ref=side_ref(raw, match.start()),
                )
            )
    return facts


def extract_sensing(raw: str) -> list[SensingFact]:
    """抽取雷达探测距离；频率只在需求显式给出时记录。"""
    facts: list[SensingFact] = []
    for match in RADAR_RANGE_RE.finditer(raw):
        facts.append(
            SensingFact(
                kind="radar_range_km",
                value=float(match.group(1)),
                unit="km",
                ref=source_ref(raw, match.start(), match.end()),
            )
        )
    for match in re.finditer(r"(?:雷达)?频率\s*(?:为|是|=)?\s*(\d+(?:\.\d+)?)\s*(MHz|GHz|兆赫)", raw, re.IGNORECASE):
        value = float(match.group(1))
        if match.group(2).lower() == "ghz":
            value *= 1000
        facts.append(
            SensingFact(
                kind="radar_frequency_mhz",
                value=value,
                unit="MHz",
                ref=source_ref(raw, match.start(), match.end()),
            )
        )
    return facts
