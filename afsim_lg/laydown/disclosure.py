"""默认取值披露：把位置、航路、区域尺寸等默认翻成报告可读的告警（F3）。

`auto_notes` 是写给人看的散文，最终报告只认 `checks` 里的 warning；这里把
“用了哪一类默认值”翻成稳定 code，保证同一默认值每次都以同一条警告出现。
新增默认逻辑时只需在 `_NOTE_RULES` 里补一行，不必改报告组装。

“位置是否默认”按原文判定：原文出现过的坐标点（十进制或度分秒）、以及
“正东 50 公里”这类方位加距离短语，都算该阵营已有位置信息；只有两者都没有、
且平台坐标不落在任何声明点上的平台才算默认落位。
"""

from __future__ import annotations

import re

from afsim_lg.constants import SIDE_TERMS
from afsim_lg.domain.requirement.common import side_at
from afsim_lg.domain.requirement.coords import iter_declared_points
from afsim_lg.domain.requirement.model import RequirementSpec
from afsim_lg.laydown.schema import Laydown

DEFAULT_POSITION = "DEFAULT_POSITION"
DEFAULT_SEPARATION = "DEFAULT_SEPARATION"
DEFAULT_ROUTE = "DEFAULT_ROUTE"
DEFAULT_PATROL_AREA = "DEFAULT_PATROL_AREA"

# 固定输出顺序：位置 → 间距 → 航路 → 区域尺寸
_ORDER: tuple[str, ...] = (
    DEFAULT_POSITION,
    DEFAULT_SEPARATION,
    DEFAULT_ROUTE,
    DEFAULT_PATROL_AREA,
)

# (auto_notes 片段, code, 检查项名)：片段取自 `domain/rules/geometry.py` 的留痕原文。
_NOTE_RULES: tuple[tuple[str, str, str], ...] = (
    ("初始重合，已按", DEFAULT_SEPARATION, "默认间距"),
    ("单点航路，沿", DEFAULT_ROUTE, "默认航路"),
    ("按巡逻生成", DEFAULT_PATROL_AREA, "默认巡逻区"),
)

# “方位 + 距离”说明该阵营是按另一实体推算的，不算默认落位（如“在红方正东 50 公里”）
_BEARING_DISTANCE_RE = re.compile(
    r"(?:正东|正西|正南|正北|东北|东南|西北|西南|以东|以西|以南|以北)"
    r"[^，。；]{0,10}?(?:公里|千米|km|KM)"
)

# 声明点与平台落位坐标的匹配容差（度）：只吸收浮点换算误差，不放宽到“同区域”
_SAME_POINT_DEG = 0.01

# 坐标写在阵营词之前时的前向回溯窗口（字）
_FORWARD_WINDOW = 15


def default_disclosures(
    laydown: Laydown, spec: RequirementSpec
) -> list[dict[str, str]]:
    """按“位置 → 间距 → 航路 → 区域尺寸”的固定顺序返回默认取值披露项。

    Args:
        laydown: 已归一化的部署结构，`auto_notes` 记录本次自动调整。
        spec: 需求事实；用于判断原文是否给过位置信息。

    Returns:
        `{code, name, detail}` 列表；同一 code 合并为一条，没有默认值时为空。
    """
    merged: dict[str, dict[str, str]] = {}
    for note in getattr(laydown, "auto_notes", None) or []:
        for marker, code, name in _NOTE_RULES:
            if marker not in note:
                continue
            entry = merged.setdefault(code, {"code": code, "name": name, "detail": note})
            if note not in entry["detail"]:
                entry["detail"] += "；" + note
            break

    missing, declared_anywhere = _default_position_names(laydown, spec)
    if missing:
        reason = "原文坐标未覆盖该平台" if declared_anywhere else "原文未声明坐标"
        merged[DEFAULT_POSITION] = {
            "code": DEFAULT_POSITION,
            "name": "默认位置",
            "detail": f"{reason}，按默认任务区落位：" + "、".join(missing),
        }
    return [merged[code] for code in _ORDER if code in merged]


def _default_position_names(
    laydown: Laydown, spec: RequirementSpec
) -> tuple[list[str], bool]:
    """列出只能按默认任务区落位的平台，并说明原文是否给过坐标。

    Returns:
        `(平台描述列表, 原文是否有坐标或方位距离事实)`。
    """
    points = _declared_points(spec)
    sides = _declared_sides(spec, points)
    names: list[str] = []
    for platform in laydown.platforms:
        # 轨道平台走初态参数、编队成员走相对锚点，都不属于“默认落位”
        if platform.domain == "space" or platform.relative is not None:
            continue
        if platform.side and platform.side in sides:
            continue
        point = platform.route[0] if platform.route else None
        if point is not None and _matches(point.lat, point.lon, points):
            continue
        where = _format_point(point.lat, point.lon) if point is not None else "任务区中心"
        names.append(f"{platform.name}（{where}）")
    return names, bool(points or sides)


def _declared_points(spec: RequirementSpec) -> list[tuple[float, float]]:
    """原文声明过的坐标点：抽取结果与原文直接解析合并去重。"""
    points: list[tuple[float, float]] = [(fact.lat, fact.lon) for fact in spec.positions]
    raw = getattr(spec, "raw", "") or ""
    points.extend((point.lat, point.lon) for point in iter_declared_points(raw))
    return points


def _declared_sides(
    spec: RequirementSpec, points: list[tuple[float, float]]
) -> set[str]:
    """原文已有位置信息的阵营：坐标事实、声明点归属、方位加距离短语。"""
    sides = {fact.side for fact in spec.positions if fact.side}
    raw = getattr(spec, "raw", "") or ""
    if not raw:
        return sides
    for point in iter_declared_points(raw):
        # 坐标常写在阵营词之前，先向前取、再向后取，避免整句被当成“无坐标”
        side = side_at(raw, point.start) or _side_after(raw, point.end)
        if side:
            sides.add(side)
    for match in _BEARING_DISTANCE_RE.finditer(raw):
        sides.update(_sides_in_sentence(raw, match.start()))
    return sides


def _side_after(raw: str, end: int) -> str | None:
    """取坐标之后最近提到的阵营（同一句内）。"""
    window = raw[end : end + _FORWARD_WINDOW]
    best: tuple[int, str] | None = None
    for word, side in SIDE_TERMS.items():
        index = window.find(word)
        if index >= 0 and (best is None or index < best[0]):
            best = (index, side)
    return best[1] if best else None


def _sides_in_sentence(raw: str, position: int) -> set[str]:
    """取 position 所在整句里提到的全部阵营。"""
    breakers = "。；;"
    start = max((raw.rfind(char, 0, position) for char in breakers), default=-1)
    ends = [raw.find(char, position) for char in breakers]
    end = min((index for index in ends if index >= 0), default=len(raw))
    sentence = raw[start + 1 : end]
    return {side for word, side in SIDE_TERMS.items() if word in sentence}


def _matches(lat: float, lon: float, points: list[tuple[float, float]]) -> bool:
    return any(
        abs(lat - point_lat) <= _SAME_POINT_DEG and abs(lon - point_lon) <= _SAME_POINT_DEG
        for point_lat, point_lon in points
    )


def _format_point(lat: float, lon: float) -> str:
    """按半球输出坐标，南纬与西经不得写成负数的 N/E。"""
    lat_mark = "N" if lat >= 0 else "S"
    lon_mark = "E" if lon >= 0 else "W"
    return f"{abs(lat):.2f}°{lat_mark}, {abs(lon):.2f}°{lon_mark}"