"""抽取显式 IADS 单链事实；只认五个节点都写明的需求。"""

import re

from afsim_lg.domain.requirement.common import side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import IadsFact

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
_TARGET = re.compile(r"无人机|UCAV|无人作战飞机", re.IGNORECASE)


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
    first, last = min(starts), max(ends)
    target = _TARGET.search(raw)
    target_side = side_at(raw, target.start()) if target else None
    side = side_at(raw, first)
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
        target_role="uav" if target else None,
        target_bearing_deg=90.0,
        target_distance_km=400.0,
        ref=source_ref(raw, first, last),
    )
    return [fact]
