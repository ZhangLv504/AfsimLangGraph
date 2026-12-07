"""编队形状/大规模布势事实抽取（Slice 1 F1）。

只按需求原文中的显式形状词/布势词产出 `FormationFact`，不决定最终落位；
落位由归一化 Pass `apply_formation_shape` 消费。动态队形保持（跟随长机、
转弯保持等）不属于静态事实，仍由能力边界的 `formation_holding` 报告近似。
"""

import re

from afsim_lg.domain.requirement.common import role_at, side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import FormationFact
from afsim_lg.laydown.roles import role_by_key

# 顺序即优先级：长词在前，避免“集结地域”被裸词“集结”重复命中。
_SHAPE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("wedge", re.compile(r"楔形")),
    ("diamond", re.compile(r"菱形")),
    ("echelon", re.compile(r"梯队")),
    ("column", re.compile(r"纵队")),
    ("line", re.compile(r"横队|横排")),
    (
        "grid",
        re.compile(r"集结地域|待机地域|待命阵地|疏散配置|分散配置|集结待命|集结|待机"),
    ),
)

_BARE_GRID_WORDS = frozenset({"集结", "待机"})
_SPACING_NEAR_RE = re.compile(
    r"(?:间距|间隔)\s*(?:约|为|是)?\s*(\d+(?:\.\d+)?)\s*(公里|千米|km|米|m)"
)
_FILES_NEAR_RE = re.compile(r"(?:每排|每行|每列)\s*(\d+)")


def _nearby_spacing_m(raw: str, start: int, end: int) -> float | None:
    """形状词附近 40 字内的显式间距，统一换算为米；公里间距与 relations 口径一致。"""
    window = raw[max(0, start - 10) : end + 40]
    match = _SPACING_NEAR_RE.search(window)
    if match is None:
        return None
    value = float(match.group(1))
    return value * 1000.0 if match.group(2) in ("公里", "千米", "km") else value


def _nearby_files(raw: str, start: int, end: int) -> int | None:
    """形状词附近的“每排 N”类列数表述；0 视为无效忽略。"""
    window = raw[max(0, start - 20) : end + 40]
    match = _FILES_NEAR_RE.search(window)
    if not match:
        return None
    value = int(match.group(1))
    return value if value > 0 else None


def extract_formation(raw: str) -> list[FormationFact]:
    """抽取静态队形/布势事实；同一子句同一形状只保留第一处命中。"""
    hits: list[tuple[int, int, str, str]] = []
    for shape, pattern in _SHAPE_PATTERNS:
        for match in pattern.finditer(raw):
            hits.append((match.start(), match.end(), shape, match.group(0)))
    hits.sort(key=lambda item: (item[0], -(item[1] - item[0])))

    facts: list[FormationFact] = []
    claimed: list[tuple[int, int]] = []
    seen_clause_shapes: set[tuple[int, str]] = set()
    for start, end, shape, word in hits:
        if any(start < c_end and c_start < end for c_start, c_end in claimed):
            continue
        role = role_at(raw, start)
        role_key = role.key if role else None
        # 裸“集结/待机”只对地面角色成立；空中会合集结不能套网格布势。
        if shape == "grid" and word in _BARE_GRID_WORDS:
            role_obj = role_by_key(role_key) if role_key else None
            if role_obj is None or role_obj.domain != "ground":
                continue
        clause_start = max(raw.rfind(mark, 0, start) for mark in "，。；;！？!?\n") + 1
        key = (clause_start, shape)
        if key in seen_clause_shapes:
            continue
        seen_clause_shapes.add(key)
        claimed.append((start, end))
        facts.append(
            FormationFact(
                side=side_at(raw, start),
                role_key=role_key,
                shape=shape,  # type: ignore[arg-type]
                spacing_m=_nearby_spacing_m(raw, start, end),
                files=_nearby_files(raw, start, end),
                word=word,
                ref=source_ref(raw, start, end),
                side_ref=side_ref(raw, start),
            )
        )
    facts.sort(key=lambda fact: fact.ref.start)
    return facts
