"""抽取显式 IADS 单链事实；只认五个节点都写明的需求。"""

import re

from afsim_lg.domain.requirement.common import side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import IadsFact, SourceRef

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_COUNT_BEFORE_RE = re.compile(
    r"(\d+|[一二两三四五六七八九十]+)\s*(?:个|部|台|辆|架|门)\s*$"
)
_NODES = {
    "commander": re.compile(r"防空指挥所|防空指挥中心|防空指挥节点|IADS\s*指挥所", re.IGNORECASE),
    "battalions": re.compile(r"防空营|防空导弹营"),
    "early_warning_radars": re.compile(r"早期预警雷达|预警雷达站|预警雷达|EW\s*雷达", re.IGNORECASE),
    "acquisition_radars": re.compile(r"搜索雷达|警戒雷达|目标指示雷达|目标捕获雷达"),
    "tracking_radars": re.compile(r"跟踪雷达|跟踪照射雷达|制导雷达|火控雷达"),
    "launchers": re.compile(
        r"防空导弹发射器|地空导弹发射器|防空导弹发射车|地空导弹发射车|SAM\s*发射器",
        re.IGNORECASE,
    ),
}
# 空中目标白名单（B-4）：词→角色。最长匹配优先在 _target_matches 内裁决，
# “无人侦察机”整体归 uav 而非 recon_aircraft；裸“飞机/运输机/电子战机/
# 预警雷达”均不在表内，保持不完整软拦。
_TARGET_WORDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"无人侦察机|无人作战飞机|无人机|UCAV", re.IGNORECASE), "uav"),
    (re.compile(r"轰炸机"), "bomber"),
    (re.compile(r"预警机"), "awacs"),
    (re.compile(r"侦察机"), "recon_aircraft"),
    (re.compile(r"战斗机|歼击机"), "fighter"),
)


def _target_matches(raw: str) -> list[tuple[re.Match, str]]:
    """全部白名单目标命中，按起点升序、长度降序贪心认领（去重叠）。"""
    found: list[tuple[int, int, str, re.Match]] = []
    for pattern, role_key in _TARGET_WORDS:
        for match in pattern.finditer(raw):
            found.append((match.start(), -(match.end() - match.start()), role_key, match))
    found.sort(key=lambda item: (item[0], item[1]))
    claimed: list[tuple[int, int]] = []
    accepted: list[tuple[re.Match, str]] = []
    for _start, _neg_length, role_key, match in found:
        if any(match.start() < end and start < match.end() for start, end in claimed):
            continue
        claimed.append((match.start(), match.end()))
        accepted.append((match, role_key))
    accepted.sort(key=lambda item: item[0].start())
    return accepted
# 只有需求显式写 IFF/敌我识别/中立时才区分中立目标；否则维持首个无人机口径
_IFF_NEUTRAL_RE = re.compile(r"敌我识别|\bIFF\b|中立", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(r"[；;。]")

# ---- 目标航路可选参数（方位/距离/高度/速度） ----
_DIRECTION_DEG = {
    "正北": 0.0, "正南": 180.0, "正东": 90.0, "正西": 270.0,
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "北侧": 0.0, "南侧": 180.0, "东侧": 90.0, "西侧": 270.0,
    "以北": 0.0, "以南": 180.0, "以东": 90.0, "以西": 270.0,
    "北方": 0.0, "南方": 180.0, "东方": 90.0, "西方": 270.0,
    "北面": 0.0, "南面": 180.0, "东面": 90.0, "西面": 270.0,
}
_BARE_DIRECTION_DEG = {"北": 0.0, "东": 90.0, "南": 180.0, "西": 270.0}
_DIRECTION_ALT = "|".join(sorted(_DIRECTION_DEG, key=len, reverse=True))
_TARGET_DIR_DIST_RE = re.compile(
    rf"(?P<prep>从|由|自|往|向|朝|在|于)?\s*(?P<direction>{_DIRECTION_ALT})"
    r"(?:方向|方|面)?\s*(?:距离|约|距)?\s*(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?:公里|千米|km)"
)
_TARGET_DIRECTION_RE = re.compile(
    rf"(?P<prep>从|由|自|往|向|朝|在|于)?\s*(?P<direction>{_DIRECTION_ALT})(?:方向|方|面)?"
)
_BARE_DIRECTION_RE = re.compile(
    r"(?P<prep>从|由|自|往|向|朝)\s*(?P<direction>北|东|南|西)(?:方向|方|面)?"
)
_HEADING_PREPOSITIONS = frozenset({"往", "向", "朝"})
_TARGET_ALT_RE = re.compile(
    r"(?:飞行)?高度\s*(?:为|是|约|在)?\s*(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>公里|千米|km|米|m)(?![A-Za-z])"
)
_TARGET_ALT_BEFORE_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>公里|千米|km|米|m)(?![A-Za-z])"
    r"\s*(?:的)?(?:飞行)?高度"
)
_SPEED_UNITS = r"公里每小时|公里/小时|千米每小时|千米/小时|km/h|节|kts?|马赫|Mach"
_TARGET_SPEED_RE = re.compile(
    rf"(?:飞行)?速度\s*(?:为|是|约|达到|在)?\s*(?P<value>\d+(?:\.\d+)?)\s*"
    rf"(?P<unit>{_SPEED_UNITS})",
    re.IGNORECASE,
)
_TARGET_SPEED_BEFORE_RE = re.compile(
    rf"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>{_SPEED_UNITS})\s*(?:的)?(?:飞行)?速度",
    re.IGNORECASE,
)
_TARGET_SPEED_WITH_RE = re.compile(
    rf"(?:以|按)\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>{_SPEED_UNITS})",
    re.IGNORECASE,
)


def _sentence_bounds(raw: str, position: int) -> tuple[int, int]:
    """取 position 所在句（以句号/分号/换行为界），供目标参数查找。"""
    start = max(
        (raw.rfind(mark, 0, position) for mark in "。；;\n"),
        default=-1,
    ) + 1
    ends = [
        index
        for mark in "。；;\n"
        if (index := raw.find(mark, position)) >= 0
    ]
    end = min(ends) if ends else len(raw)
    return start, end


def _altitude_m(value: float, unit: str) -> float:
    return value * 1000.0 if unit.lower() in {"公里", "千米", "km"} else value


def _speed_kts(value: float, unit: str) -> float:
    lowered = unit.lower()
    if lowered.startswith(("公里", "千米")) or lowered == "km/h":
        return round(value / 1.852, 1)
    if lowered.startswith(("马赫", "mach")):
        return round(value * 573.0, 1)
    return round(value, 1)


def _extract_target_params(
    raw: str, target: re.Match | None
) -> tuple[dict[str, float], list[SourceRef]]:
    """从目标所在句提取显式的方位/距离/高度/速度；缺项保持 None。"""
    if target is None:
        return {}, []
    start, end = _sentence_bounds(raw, target.start())
    sentence = raw[start:end]
    params: dict[str, float] = {}
    refs: list[SourceRef] = []

    def _entry_bearing(match: re.Match, degrees: float) -> float:
        """方位/位置介词取起点方位；往/向/朝表示航向时起点在反方向。"""
        if match.group("prep") in _HEADING_PREPOSITIONS:
            return (degrees + 180.0) % 360.0
        return degrees

    direction_match = _TARGET_DIR_DIST_RE.search(sentence)
    if direction_match is not None:
        params["target_bearing_deg"] = _entry_bearing(
            direction_match, _DIRECTION_DEG[direction_match.group("direction")]
        )
        params["target_distance_km"] = float(direction_match.group("value"))
        refs.append(
            source_ref(raw, start + direction_match.start(), start + direction_match.end())
        )
    else:
        direction = _TARGET_DIRECTION_RE.search(sentence) or _BARE_DIRECTION_RE.search(sentence)
        if direction is not None:
            word = direction.group("direction")
            degrees = _DIRECTION_DEG.get(word, _BARE_DIRECTION_DEG.get(word, 90.0))
            params["target_bearing_deg"] = _entry_bearing(direction, degrees)
            refs.append(source_ref(raw, start + direction.start(), start + direction.end()))

    altitude = _TARGET_ALT_RE.search(sentence) or _TARGET_ALT_BEFORE_RE.search(sentence)
    if altitude is not None:
        prefix = sentence[max(0, altitude.start() - 4) : altitude.start()]
        if "轨道" not in prefix:
            alt_m = _altitude_m(float(altitude.group("value")), altitude.group("unit"))
            if 0.0 < alt_m <= 40000.0:
                params["target_alt_m"] = alt_m
                refs.append(
                    source_ref(raw, start + altitude.start(), start + altitude.end())
                )

    speed = (
        _TARGET_SPEED_RE.search(sentence)
        or _TARGET_SPEED_BEFORE_RE.search(sentence)
        or _TARGET_SPEED_WITH_RE.search(sentence)
    )
    if speed is not None:
        knots = _speed_kts(float(speed.group("value")), speed.group("unit"))
        if 0.0 < knots <= 3000.0:
            params["target_speed_kts"] = knots
            refs.append(source_ref(raw, start + speed.start(), start + speed.end()))
    return params, refs


def _clause_prefix(raw: str, position: int) -> str:
    """取 position 所在小句的前缀，供“中立”等修饰词回看。"""
    return _CLAUSE_SPLIT_RE.split(raw[:position])[-1]


def _select_targets(
    raw: str, chain_side: str | None
) -> tuple[re.Match | None, str | None, str | None, re.Match | None, str | None, str | None]:
    """区分敌方目标与中立目标及其角色；无 IFF 写法时优先异侧目标。

    中立目标只认绿方或未标阵营但同句写“中立”的空中目标；白方属于 unknown，
    探针未证实，不能按中立处理。中立目标存在时，敌方目标取第一个非中立、
    非本链阵营的目标，避免把绿方对照误当交战目标。无 IFF 时优先首个显式
    异侧匹配（防己方预警机/战斗机出现在前文被误选），无异侧才回退首个。
    """
    matches = _target_matches(raw)
    if not matches:
        return None, None, None, None, None, None
    if not _IFF_NEUTRAL_RE.search(raw):
        for match, role_key in matches:
            side = side_at(raw, match.start())
            if side is not None and side != chain_side:
                return match, side, role_key, None, None, None
        first, first_role = matches[0]
        return first, side_at(raw, first.start()), first_role, None, None, None
    neutral = None
    neutral_role = None
    neutral_side = None
    for match, role_key in matches:
        side = side_at(raw, match.start())
        is_neutral = side == "green" or (
            side is None and "中立" in _clause_prefix(raw, match.start())
        )
        # 链本身在绿方时，同阵营目标不能当“中立对照”，按普通目标忽略
        if not is_neutral or side == chain_side:
            continue
        neutral = match
        neutral_role = role_key
        neutral_side = "green"
        break
    hostile = None
    hostile_role = None
    for match, role_key in matches:
        if match is neutral:
            continue
        side = side_at(raw, match.start())
        if side is not None and side != chain_side:
            hostile = match
            hostile_role = role_key
            break
    if hostile is None and neutral is None:
        hostile, hostile_role = matches[0]
    return (
        hostile,
        side_at(raw, hostile.start()) if hostile else None,
        hostile_role,
        neutral,
        neutral_side,
        neutral_role,
    )


def _number(text: str) -> int:
    if text.isdigit():
        return int(text)
    if "十" in text:
        head, _, tail = text.partition("十")
        return (_CN_DIGITS.get(head, 1) if head else 1) * 10 + _CN_DIGITS.get(tail, 0)
    return _CN_DIGITS.get(text, 0)


def _count_before(raw: str, start: int, default: int = 1) -> int:
    window = raw[max(0, start - 20) : start]
    match = _COUNT_BEFORE_RE.search(window)
    return _number(match.group(1)) if match else default


def _node_count(raw: str, pattern: re.Pattern) -> tuple[int, int | None, int | None]:
    matches = list(pattern.finditer(raw))
    if not matches:
        return 0, None, None
    total = sum(_count_before(raw, match.start()) for match in matches)
    return total, matches[0].start(), matches[-1].end()


def extract_iads(raw: str) -> list[IadsFact]:
    """抽取显式 IADS 单链；缺项保留计数，由能力边界决定处置。"""
    if not raw:
        return []
    counts: dict[str, int] = {}
    starts: list[int] = []
    ends: list[int] = []
    for name, pattern in _NODES.items():
        count, start, end = _node_count(raw, pattern)
        counts[name] = count
        if start is not None and end is not None:
            starts.append(start)
            ends.append(end)
    if not starts:
        return []
    matched_kinds = sum(1 for value in counts.values() if value > 0)
    has_core = (
        counts["commander"] > 0
        or counts["battalions"] > 0
        or counts["launchers"] > 0
    )
    if not has_core and matched_kinds <= 1 and "iads" not in raw.lower():
        return []
    first, last = min(starts), max(ends)
    side = side_at(raw, first)
    target, target_side, target_role, _neutral, neutral_side, neutral_role = _select_targets(raw, side)
    params, param_refs = _extract_target_params(raw, target)
    target_total = 0
    if target is not None and target_role is not None:
        # 单位事实是目标数量的唯一信源（与 parse / 验收共用），双营要求恰好 2 架
        from afsim_lg.domain.requirement.extract_units import extract_units

        units, _ = extract_units(raw)
        declared = [
            unit
            for unit in units
            if unit.side == target_side and unit.role_key == target_role
        ]
        pool = [unit for unit in declared if unit.count] or declared
        target_total = sum(unit.count or 1 for unit in pool)
    fact = IadsFact(
        side=side,
        side_ref=side_ref(raw, first) if side else None,
        commander=counts["commander"],
        battalions=counts["battalions"],
        early_warning_radars=counts["early_warning_radars"],
        acquisition_radars=counts["acquisition_radars"],
        tracking_radars=counts["tracking_radars"],
        launchers=counts["launchers"],
        target_side=target_side,
        target_role=target_role if target else None,
        targets=target_total,
        neutral_side=neutral_side,
        neutral_role=neutral_role,
        param_refs=param_refs,
        ref=source_ref(raw, first, last),
        **params,
    )
    return [fact]
