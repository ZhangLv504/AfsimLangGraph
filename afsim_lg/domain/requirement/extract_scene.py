"""阵营、绝对坐标与相对关系事实抽取。"""

from afsim_lg.domain.requirement.common import role_at, side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import PositionFact, RelationFact, SideFact
from afsim_lg.domain.rules.quantities import SIDE_WORDS
from afsim_lg.domain.rules.geometry import (
    DECLARED_POINT_RE,
    DIRECTIONS,
    DISTANCE_RE,
    FORMATION_RE,
    ORDINAL_BEARING,
    ORDINAL_WORDS,
    _clause_spans,
    _apply_declared_positions,
    _separation_targets,
)
from afsim_lg.laydown.capability import split_clauses
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec


def extract_sides(raw: str) -> list[SideFact]:
    """按子句记录阵营归属。"""
    facts: list[SideFact] = []
    for clause in split_clauses(raw):
        start, end = clause.span
        for side, word in SIDE_WORDS.items():
            position = raw.find(word, start, end)
            if position < 0:
                continue
            facts.append(
                SideFact(
                    side=side,
                    clause=raw[start:end],
                    ref=source_ref(raw, start, end),
                    side_ref=source_ref(raw, position, position + len(word)),
                )
            )
    return facts


def extract_positions(raw: str, units: list) -> list[PositionFact]:
    """复用现行绝对坐标落位规则，保持角色与平台口径一致。"""
    platforms: list[PlatformSpec] = []
    positioned_units = [unit for unit in units if unit.count is not None or unit.per_unit is not None]
    units_by_name: dict[str, object] = {}
    for index, unit in enumerate(positioned_units):
        role = role_by_key(unit.role_key)
        name = f"spec_position_{index}"
        units_by_name[name] = unit
        platforms.append(
            PlatformSpec(
                name=name,
                side=unit.side or "red",
                domain=role.domain if role else "ground",
                role=unit.role_key,
                route=[],
            )
        )
    laydown = Laydown(platforms=platforms)
    _apply_declared_positions(laydown, raw)
    matches = list(DECLARED_POINT_RE.finditer(raw))
    facts: list[PositionFact] = []
    for platform in laydown.platforms:
        if not platform.route:
            continue
        point = platform.route[0]
        match = next(
            (
                item
                for item in matches
                if abs(float(item.group(1)) * (1.0 if item.group(2) == "北" else -1.0) - point.lat) < 1e-6
                and abs(float(item.group(3)) * (1.0 if item.group(4) == "东" else -1.0) - point.lon) < 1e-6
            ),
            None,
        )
        if match is None:
            continue
        facts.append(
            PositionFact(
                side=platform.side,
                role_key=platform.role,
                model_key=units_by_name[platform.name].model_key,
                lat=point.lat,
                lon=point.lon,
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    return facts


def _bearing(clause: str) -> float | None:
    for word, bearing in DIRECTIONS.items():
        if word in clause:
            return bearing
    return None


def extract_relations(raw: str) -> list[RelationFact]:
    """抽取相对距离、接近、 ordinal 与编队间距。"""
    facts: list[RelationFact] = []
    for start, end in _clause_spans(raw):
        clause = raw[start:end]
        side = side_at(raw, end)
        role = role_at(raw, end)
        if any(word in clause for word in ORDINAL_WORDS):
            bearing = next((value for word, value in ORDINAL_BEARING.items() if word in clause), None)
            if bearing is not None:
                facts.append(
                    RelationFact(
                        relation="ordinal",
                        subject_side=side,
                        subject_role=role.key if role else None,
                        bearing_deg=bearing,
                        ref=source_ref(raw, start, end),
                        side_ref=side_ref(raw, end),
                    )
                )
        spacing = FORMATION_RE.search(clause)
        if spacing:
            facts.append(
                RelationFact(
                    relation="formation_spacing",
                    subject_side=side,
                    subject_role=role.key if role else None,
                    distance_km=float(spacing.group(1)),
                    ref=source_ref(raw, spacing.start(), spacing.end()),
                    side_ref=side_ref(raw, spacing.start()),
                )
            )
    distance_matches = list(DISTANCE_RE.finditer(raw))
    used: set[tuple[int, int]] = set()
    for distance, bearing in _separation_targets(raw):
        match = next(
            (
                item
                for item in distance_matches
                if float(item.group(1)) == distance and item.span() not in used
            ),
            None,
        )
        if match is None:
            continue
        used.add(match.span())
        start = max((start for start, _ in _clause_spans(raw) if start <= match.start()), default=0)
        end = min((start for start, _ in _clause_spans(raw) if start > match.start()), default=len(raw))
        clause = raw[start:end]
        role = role_at(raw, end)
        facts.append(
            RelationFact(
                relation="approach" if any(
                    word in clause for word in ("接近", "逼近", "来袭", "相向", "对飞")
                ) else "separation",
                subject_side=side_at(raw, end),
                subject_role=role.key if role else None,
                bearing_deg=bearing,
                distance_km=distance,
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    return facts
