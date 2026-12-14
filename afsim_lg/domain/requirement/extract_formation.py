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

# 动态队形保持的**唯一**表达式：能力边界（`extract_capability`）直接复用本常量，
# 两处各写一份会在收紧对象词表时分叉（2026-12-15 复核 P1-01）。
# 「全程保持」是通用持续状语（“全程保持雷达静默/高度”），只有后接编队对象才算
# 保持要求；中间允许插空格、数值与修饰词：“全程保持 队形”“全程保持10米间距”
# “全程保持固定间距”都必须继续识别为动态保持要求。
_HOLDING_MODIFIER = r"(?:固定|原有|既定|当前|指定|标准|相对)"
_HOLDING_QUANTITY = r"[0-9０-９]+(?:\.\d+)?\s*(?:米|公里|千米|km|m)?\s*"
_HOLDING_OBJECT = r"(?:相对位置|站位|间距|队形|编队|阵型)"
_HOLDING_KEEP_RE = (
    rf"全程保持\s*{_HOLDING_MODIFIER}?\s*(?:{_HOLDING_QUANTITY})?\s*"
    rf"{_HOLDING_MODIFIER}?\s*{_HOLDING_OBJECT}"
)
_HOLDING_RE = re.compile(
    rf"(队形保持|保持\s*(?:楔形|横队|纵队|菱形|梯队|编队)?\s*(?:队形|编队|阵型)|"
    rf"动态保持|{_HOLDING_KEEP_RE}|转弯保持|跟随长机|"
    rf"随长机(?:飞行|机动|转弯)|长机跟随)"
)
_SENTENCE_MARKS = "。；;！？!?\n"


def _clause_hits_holding(raw: str, start: int, end: int, side: str | None) -> bool:
    """形状词所在句内是否命中动态保持词（允许跨逗号分句，但阵营须一致）。

    典型写法“楔形编队飞行，间距 5 公里，并在飞行中动态保持队形”中保持词位于
    逗号后的分句，故窗口按句号/分号分句、并用 `side_at` 校验保持词归属阵营。
    """
    left = max(raw.rfind(mark, 0, start) for mark in _SENTENCE_MARKS) + 1
    rights = [raw.find(mark, end) for mark in _SENTENCE_MARKS]
    right = min((pos for pos in rights if pos >= 0), default=len(raw))
    for match in _HOLDING_RE.finditer(raw[left:right]):
        holding_side = side_at(raw, left + match.start())
        if holding_side is None or side is None or holding_side == side:
            return True
    return False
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
        fact_side = side_at(raw, start)
        facts.append(
            FormationFact(
                side=fact_side,
                role_key=role_key,
                shape=shape,  # type: ignore[arg-type]
                spacing_m=_nearby_spacing_m(raw, start, end),
                files=_nearby_files(raw, start, end),
                holding=_clause_hits_holding(raw, start, end, fact_side),
                word=word,
                ref=source_ref(raw, start, end),
                side_ref=side_ref(raw, start),
            )
        )
    facts.sort(key=lambda fact: fact.ref.start)
    return facts
