"""阵营、绝对坐标与相对关系事实抽取。"""

import re

from afsim_lg.domain.requirement.common import role_at, side_at, side_ref, source_ref
from afsim_lg.domain.requirement.coords import iter_declared_points
from afsim_lg.domain.requirement.model import PositionFact, RelationFact, SideFact
from afsim_lg.domain.requirement.raw import (
    DIRECTIONS,
    DISTANCE_RE,
    FORMATION_RE,
    HEADING_RELATIONS,
    ORDINAL_BEARING,
    ORDINAL_WORDS,
    ROLES,
    SIDE_TERMS,
    SIDE_WORDS,
    SPACE_POINT_CJK_RE,
    SPACE_POINT_RE,
    _apply_declared_positions,
    _clause_spans,
    _formation_distance_km,
    _last_role_in,
    _ordered_entities,
    _separation_targets,
)
from afsim_lg.domain.requirement.vocab import relative_motion
from afsim_lg.laydown.capability import split_clauses
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec


def extract_sides(raw: str) -> list[SideFact]:
    """按子句记录阵营归属。"""
    facts: list[SideFact] = []
    for clause in split_clauses(raw):
        start, end = clause.span
        hits: list[tuple[int, str, str]] = []
        for word, side in SIDE_TERMS.items():
            position = raw.find(word, start, end)
            if position >= 0:
                hits.append((position, word, side))
        seen_sides: set[str] = set()
        for position, word, side in sorted(hits):
            if side in seen_sides:
                continue
            seen_sides.add(side)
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
    """抽取绝对点坐标与区域坐标，保持角色与平台口径一致。"""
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
    region_matches = sorted(
        [*SPACE_POINT_RE.finditer(raw), *SPACE_POINT_CJK_RE.finditer(raw)],
        key=lambda item: item.start(),
    )
    matches = iter_declared_points(raw)
    facts: list[PositionFact] = []
    for platform in laydown.platforms:
        if not platform.route:
            continue
        point = platform.route[0]
        match = next(
            (
                item
                for item in matches
                if abs(item.lat - point.lat) < 1e-6
                and abs(item.lon - point.lon) < 1e-6
            ),
            None,
        )
        if match is None:
            continue
        source_pattern = match.source
        if source_pattern == "declared_point":
            source_pattern = (
                "space_point"
                if any(item.span() == (match.start, match.end) for item in SPACE_POINT_RE.finditer(raw))
                else "space_point_cjk"
                if any(item.span() == (match.start, match.end) for item in SPACE_POINT_CJK_RE.finditer(raw))
                else "declared_point"
            )
        facts.append(
            PositionFact(
                side=side_at(raw, match.start),
                role_key=platform.role,
                model_key=units_by_name[platform.name].model_key,
                lat=point.lat,
                lon=point.lon,
                kind="point",
                value={
                    "side": side_at(raw, match.start),
                    "role_key": platform.role,
                    "model_key": units_by_name[platform.name].model_key,
                    "lat": point.lat,
                    "lon": point.lon,
                    "kind": "point",
                    "source_pattern": source_pattern,
                },
                ref=source_ref(raw, match.start, match.end),
                side_ref=side_ref(raw, match.start),
            )
        )
    for match in region_matches:
        if any(
            (fact.ref.start, fact.ref.end) == match.span()
            for fact in facts
        ):
            continue
        role = _last_role_in(raw[max(0, match.start() - 30) : match.start()])
        side = side_at(raw, match.start())
        candidates = (
            [
                unit
                for unit in positioned_units
                if unit.role_key == role.key and (side is None or unit.side == side)
            ]
            if role is not None
            else []
        )
        if not candidates:
            candidates = [None]
        for unit in candidates:
            facts.append(
                PositionFact(
                    side=side,
                    role_key=role.key if role else None,
                    model_key=unit.model_key if unit else None,
                    lat=float(match.group(1)),
                    lon=float(match.group(2)),
                    kind="region",
                    value={
                        "side": side,
                        "role_key": role.key if role else None,
                        "model_key": unit.model_key if unit else None,
                        "lat": float(match.group(1)),
                        "lon": float(match.group(2)),
                        "kind": "region",
                        "source_pattern": (
                            "space_point"
                            if match.re is SPACE_POINT_RE
                            else "space_point_cjk"
                        ),
                    },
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


def _relative_value(raw: str, start: int, end: int) -> dict:
    """小句级相对部署授权信息，供解析预处理不读原文。"""
    clause = raw[start:end]
    relative_words = (
        "相距", "距离", "间隔", "方向", "方位",
        "后方", "前方", "侧翼", "外侧", "内侧", "前出", "背后",
        "东北", "东南", "西北", "西南", "正东", "正西", "正南", "正北",
    )
    return {
        "relative_authorized": bool(
            DISTANCE_RE.search(clause)
            and any(word in clause for word in relative_words)
            and not any(word in clause for word in ("探测", "发现", "搜索", "作用"))
            and not any(
                word in clause
                for word in ("射程", "半径", "范围", "作用距离", "探测距离", "最大距离")
            )
        ),
        "relative_side": side_at(raw, end),
        "relative_roles": [
            role.key
            for role in ROLES
            if any(alias in clause for alias in role.aliases if not alias.isascii())
        ],
    }


def _motion_value(word: str | None, kind: str | None) -> dict:
    """相对运动的结构化文案、种类与 legacy 优先级。"""
    if word is None or kind is None:
        return {}
    return {
        "phrase": word,
        "motion": kind,
        "heading_rank": next(
            index for index, (candidate, _) in enumerate(HEADING_RELATIONS)
            if candidate == word
        ),
    }


def extract_relations(raw: str) -> list[RelationFact]:
    """抽取相对距离、接近、 ordinal、编队间距与相对运动。"""
    facts: list[RelationFact] = []
    spans = _clause_spans(raw)
    motion_covered: set[int] = set()
    for index, (start, end) in enumerate(spans):
        clause = raw[start:end]
        side = side_at(raw, end)
        role = role_at(raw, end)
        motion = relative_motion(clause)
        motion_kind = motion[1] if motion else None
        ordinal_word = next((word for word in ORDINAL_WORDS if word in clause), None)
        if ordinal_word and index > 0:
            previous = raw[spans[index - 1][0] : spans[index - 1][1]]
            entities = _ordered_entities(previous)
            position = 0 if ordinal_word == "前者" else 1
            target_role = entities[position] if position < len(entities) else None
            anchor_role = entities[1 - position] if len(entities) > 1 else None
            distance = DISTANCE_RE.search(clause)
            bearing = next((value for word, value in ORDINAL_BEARING.items() if word in clause), None)
            if bearing is not None:
                facts.append(
                    RelationFact(
                        relation="ordinal",
                        subject_side=side,
                        subject_role=target_role,
                        anchor_side=None,
                        anchor_role=anchor_role,
                        bearing_deg=bearing,
                        distance_km=float(distance.group(1)) if distance else None,
                        motion=motion_kind,
                        value={
                            "phrase": ordinal_word,
                            "subject_side": side,
                            "subject_role": target_role,
                            "anchor_role": anchor_role,
                            "bearing_deg": bearing,
                            "distance_km": float(distance.group(1)) if distance else None,
                            "distance_text": distance.group(1) if distance else None,
                            "separation_target": False,
                            **_relative_value(raw, start, end),
                            **_motion_value(motion[0] if motion else None, motion_kind),
                        },
                        ref=source_ref(raw, start, end),
                        side_ref=side_ref(raw, end),
                    )
                )
                if motion_kind:
                    motion_covered.add(index)
        spacing = FORMATION_RE.search(clause)
        if spacing:
            # 正则匹配在子句内是相对偏移，回查原文须补子句起点，否则 ref 会
            # 错指到原文开头，子句也无法被 residual 认领。
            spacing_start = start + spacing.start()
            spacing_end = start + spacing.end()
            spacing_side = side_at(raw, spacing_start)
            spacing_km = _formation_distance_km(spacing)
            facts.append(
                RelationFact(
                    relation="formation_spacing",
                    subject_side=spacing_side,
                    subject_role=role.key if role else None,
                    distance_km=spacing_km,
                    motion=motion_kind,
                    value={
                        "phrase": spacing.group(0),
                        "subject_side": spacing_side,
                        "subject_role": role.key if role else None,
                        "distance_km": spacing_km,
                        "separation_target": False,
                        **_relative_value(raw, start, end),
                        **_motion_value(motion[0] if motion else None, motion_kind),
                    },
                    ref=source_ref(raw, spacing_start, spacing_end),
                    side_ref=side_ref(raw, spacing_start),
                )
            )
            if motion_kind:
                motion_covered.add(index)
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
        start = max((start for start, _ in spans if start <= match.start()), default=0)
        end = min((start for start, _ in spans if start > match.start()), default=len(raw))
        clause = raw[start:end]
        # “蓝方 2 架战斗机在红方战斗机正西 70 公里处”里，“在/从/距”前是主语，
        # “在/从/距”后紧邻的是参照锚点；若直接用 clause 末尾反查会误取锚点阵营
        rel_in_clause = match.start() - start
        prep_idx = max(
            (clause.rfind(prep, 0, rel_in_clause) for prep in ("在", "从", "距")),
            default=-1,
        )
        has_prep = prep_idx >= 0
        subj_end = start + prep_idx if has_prep else end
        before_side = side_at(raw, subj_end) if has_prep else None
        before_role = role_at(raw, subj_end) if has_prep else None
        subj_side = before_side if before_side is not None else side_at(raw, end)
        subj_role = before_role if before_role is not None else role_at(raw, end)
        if has_prep:
            # “从正东 170 公里外飞来的蓝方轰炸机”：主语在距离短语之后。
            # 仅当介词前片段既无阵营也无角色、且距离短语后片段显式出现
            # 主语阵营或角色时才向前覆盖；介词前已有主语线索时保持原口径，
            # 防止“蓝方在红方正西处”类句式被锚点阵营污染（B-4 收口）。
            # 同时区分定语修饰主语（“…的蓝方…”）与攻击/目标动词后的宾语
            # （“进入射程后攻击红方预警机”），后者不得覆盖介词前已取到的主语（#81/g131）。
            prefix = clause[:prep_idx]
            if side_at(prefix, prep_idx) is None and role_at(prefix, prep_idx) is None:
                after_dist = raw[match.end() : end]
                after_side = side_at(after_dist, len(after_dist))
                after_role = role_at(after_dist, len(after_dist))
                if after_side is not None or after_role is not None:
                    modifier_tail = (
                        after_dist[after_dist.rfind("的") + 1 :]
                        if "的" in after_dist
                        else None
                    )
                    modifier_side = (
                        side_at(modifier_tail, len(modifier_tail))
                        if modifier_tail is not None
                        else None
                    )
                    modifier_role = (
                        role_at(modifier_tail, len(modifier_tail))
                        if modifier_tail is not None
                        else None
                    )
                    is_modifier = modifier_side is not None or modifier_role is not None
                    attack_object = bool(
                        re.search(r"攻击|打击|拦截|迎击|摧毁|击落|击毁|突防", after_dist)
                    )
                    before_known = before_side is not None or before_role is not None
                    if is_modifier or (not attack_object and not before_known):
                        if is_modifier:
                            after_side = modifier_side
                            after_role = modifier_role
                        if after_side is not None:
                            subj_side = after_side
                        if after_role is not None:
                            subj_role = after_role
        anchor_side = side_at(raw, match.start()) if prep_idx > 0 else None
        anchor_role = role_at(raw, match.start()) if prep_idx > 0 else None
        if anchor_side == subj_side and prep_idx <= 0:
            anchor_side = None
        if anchor_role == subj_role and prep_idx <= 0:
            anchor_role = None
        role = subj_role
        motion = relative_motion(clause)
        motion_position: int | None = None
        if motion:
            motion_position = start + clause.find(motion[0])
        else:
            sentence_start = (
                max(raw.rfind(mark, 0, match.start()) for mark in ("。", "；", ";")) + 1
            )
            sentence_end = min(
                (
                    position
                    for mark in ("。", "；", ";")
                    if (position := raw.find(mark, match.end())) >= 0
                ),
                default=len(raw),
            )
            sentence = raw[sentence_start:sentence_end]
            motion = relative_motion(sentence)
            if motion:
                motion_position = sentence_start + sentence.find(motion[0])
        motion_kind = motion[1] if motion else None
        ref_start, ref_end = match.start(), match.end()
        if motion and motion_position is not None:
            ref_start = min(ref_start, motion_position)
            ref_end = max(ref_end, motion_position + len(motion[0]))
            motion_covered.add(
                next(
                    index
                    for index, (clause_start, clause_end) in enumerate(spans)
                    if clause_start <= motion_position < clause_end
                )
            )
        facts.append(
            RelationFact(
                relation="approach" if motion_kind in {"head_on", "pursuit"} or any(
                    word in clause for word in ("接近", "逼近", "来袭", "相向", "对飞")
                ) else "separation",
                subject_side=subj_side,
                subject_role=subj_role.key if subj_role else None,
                anchor_side=anchor_side,
                anchor_role=anchor_role.key if anchor_role else None,
                bearing_deg=bearing,
                distance_km=distance,
                motion=motion_kind,
                value={
                    "phrase": motion[0] if motion else None,
                    "subject_side": subj_side,
                    "subject_role": subj_role.key if subj_role else None,
                    "anchor_side": anchor_side,
                    "anchor_role": anchor_role.key if anchor_role else None,
                    "bearing_deg": bearing,
                    "distance_km": distance,
                    "separation_target": True,
                    **_relative_value(raw, start, end),
                    **_motion_value(motion[0] if motion else None, motion_kind),
                },
                ref=source_ref(raw, ref_start, ref_end),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for index, (start, end) in enumerate(spans):
        if index in motion_covered:
            continue
        clause = raw[start:end]
        motion = relative_motion(clause)
        if motion is None:
            continue
        word, motion_kind = motion
        position = start + clause.find(word)
        role = role_at(raw, end)
        facts.append(
            RelationFact(
                relation="approach" if motion_kind in {"head_on", "pursuit"} else "separation",
                subject_side=side_at(raw, end),
                subject_role=role.key if role else None,
                motion=motion_kind,
                value={
                    "phrase": word,
                    "subject_side": side_at(raw, end),
                    "subject_role": role.key if role else None,
                    "separation_target": False,
                    **_relative_value(raw, start, end),
                    **_motion_value(word, motion_kind),
                },
                ref=source_ref(raw, position, position + len(word)),
                side_ref=side_ref(raw, position),
            )
        )
    return sorted(facts, key=lambda fact: fact.ref.start)
