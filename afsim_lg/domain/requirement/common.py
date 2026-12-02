"""需求事实抽取共用的原文定位 helper。"""

import re

from afsim_lg.domain.requirement.model import SourceRef
from afsim_lg.domain.requirement.raw import SIDE_TERMS, _side_before
from afsim_lg.laydown.platforms import MODELS
from afsim_lg.laydown.roles import ROLES, role_by_key


def source_ref(raw: str, start: int, end: int, quote: str | None = None) -> SourceRef:
    """按半开区间构造可回查的 SourceRef。"""
    return SourceRef(quote=raw[start:end] if quote is None else quote, start=start, end=end)


def match_ref(raw: str, match) -> SourceRef:
    """把正则 match 转成 SourceRef。"""
    return source_ref(raw, match.start(), match.end())


def side_at(raw: str, position: int) -> str | None:
    """复用现行数量规则的阵营回溯口径。"""
    return _side_before(raw, position)


def side_ref(raw: str, position: int) -> SourceRef | None:
    """定位 position 之前最近的阵营词。"""
    side = side_at(raw, position)
    if side is None:
        return None
    best: tuple[int, str] | None = None
    for word, word_side in SIDE_TERMS.items():
        if word_side != side:
            continue
        start = raw.rfind(word, 0, position + len(word))
        if start >= 0 and (best is None or start > best[0]):
            best = (start, word)
    if best is None:
        return None
    return source_ref(raw, best[0], best[0] + len(best[1]))


def role_at(raw: str, position: int, window: int = 30):
    """取最近的角色或机型别名；重叠时优先更长、更具体的角色。"""
    prefix = raw[max(0, position - window) : position]
    matches: list[tuple[int, int, object]] = []
    for role in ROLE_CATALOG:
        for alias in role.aliases:
            pattern = re.escape(alias)
            if alias.isascii():
                pattern = rf"(?<![A-Za-z0-9-]){pattern}(?![A-Za-z0-9-])"
            for match in re.finditer(pattern, prefix, re.IGNORECASE):
                matches.append((match.start(), match.end(), role))
    for model in MODELS:
        role = role_by_key(model.role)
        if role is None:
            continue
        for alias in model.aliases:
            pattern = re.escape(alias)
            if alias.isascii():
                pattern = rf"(?<![A-Za-z0-9-]){pattern}(?![A-Za-z0-9-])"
            for match in re.finditer(pattern, prefix, re.IGNORECASE):
                matches.append((match.start(), match.end(), role))
    selected: list[tuple[int, int, object]] = []
    for start, end, role in sorted(matches, key=lambda item: (-(item[1] - item[0]), item[0])):
        if any(start < other_end and end > other_start for other_start, other_end, _ in selected):
            continue
        selected.append((start, end, role))
    return max(selected, key=lambda item: item[0])[2] if selected else None


ROLE_CATALOG = tuple(ROLES)
