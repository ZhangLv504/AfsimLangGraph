"""需求事实的受控词表与跨抽取器语义映射。"""

import re

from afsim_lg.domain.requirement.raw import HEADING_RELATIONS, SIDE_TERMS

COMMANDER_RE = re.compile(r"负责指挥")
EXPLICIT_ALTITUDE_RE = re.compile(
    r"(?:高度|altitude)\s*(?:为|是)?\s*(\d+(?:\.\d+)?)\s*(?:米|m)\b",
    re.IGNORECASE,
)
ROUTE_HEADING_RE = re.compile(
    r"向(东北|东南|西北|西南|东|西|南|北)(?:方向)?(?:飞行|巡逻|突防|航行|机动|推进|进发|前进|潜航)"
)
EXPLICIT_WAYPOINT_RE = re.compile(
    r"(?:途经|经由|飞经|经过|依次(?:飞|经|到|前往)|航路点|路径点|多点航线"
    r"|先(?:飞|到|前往).{0,20}再(?:飞|到|前往)"
    r"|从.{0,24}(?:飞往|飞向|前往|驶向|到达))"
)
BEHAVIOR_CLAUSE_PATTERNS = (
    re.compile(r"(发现|探测|识别|定位|确认|告警).{0,8}(后|之后|以后)"),
    re.compile(r"(一旦|随后|然后|接着|紧接着)"),
    re.compile(r"(先.{0,12}再|依次|逐个)"),
    re.compile(r"(协同(?!巡逻)|接力|转火|接管|交替)"),
    re.compile(r"(每隔|定时|每\s*\d+\s*秒|周期)"),
)
TURN_DELAY_RE = re.compile(r"(\d+(?:\.\d+)?)\s*秒")
TIMED_TURN_SECONDS_RE = re.compile(r"\d+(?:\.\d+)?\s*秒")
DETOUR_CLEARANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")
GROUND_ATTACK_RE = re.compile(r"对地|地面目标|反装甲|装甲目标|打坦克|攻击装甲|压制地面")

MOTION_KINDS = {
    "opposite": "head_on",
    "same": "pursuit",
    "diverge": "diverge",
}

_SIDE_PATTERN_RE = re.compile(
    "|".join(re.escape(word) for word in sorted(SIDE_TERMS, key=len, reverse=True))
)
_SIDE_BY_WORD = dict(SIDE_TERMS)


def nearest_side(raw: str, position: int) -> tuple[str | None, tuple[int, int] | None]:
    """取 position 之前最近声明的阵营及其原文区间，不跨句限制。"""
    matches = list(_SIDE_PATTERN_RE.finditer(raw[:position]))
    if not matches:
        return None, None
    match = matches[-1]
    return _SIDE_BY_WORD[match.group(0)], match.span()


def relative_motion(clause: str) -> tuple[str, str] | None:
    """按现行几何规则顺序返回相对运动词与 Spec 运动类型。"""
    for word, kind in HEADING_RELATIONS:
        if word in clause:
            return word, MOTION_KINDS[kind]
    return None
