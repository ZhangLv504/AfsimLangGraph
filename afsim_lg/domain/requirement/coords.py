"""绝对坐标解析：十进制度与度分秒（DMS）统一入口。

需求事实抽取和几何落位都走这里，避免两套正则各自漏一种写法。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 现有写法：30 度北 120 度东
_DECIMAL_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*([南北])\s*[，,、\s]*"
    r"(\d+(?:\.\d+)?)\s*度\s*([东西])"
)

# 中文 DMS：北纬 30 度 15 分 00 秒、东经 120 度 00 分 00 秒
# 必须带“分”才按 DMS 解析；裸“北纬 35 度 东经 120 度”仍按区域写法处理。
_CJK_DMS_RE = re.compile(
    r"([南北])纬\s*(\d+(?:\.\d+)?)\s*度\s*"
    r"(\d+(?:\.\d+)?)\s*分\s*"
    r"(?:(\d+(?:\.\d+)?)\s*秒)?"
    r"\s*[、,，]?\s*"
    r"([东西])经\s*(\d+(?:\.\d+)?)\s*度\s*"
    r"(\d+(?:\.\d+)?)\s*分\s*"
    r"(?:(\d+(?:\.\d+)?)\s*秒)?"
)

# 符号 DMS：30°15'00"N 120°00'00"E
# 同样要求“分”，避免把裸 30°N 120°E 当成 DMS 点。
_SYMBOL_DMS_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[°度]\s*"
    r"(\d+(?:\.\d+)?)\s*[′'分]\s*"
    r"(?:(\d+(?:\.\d+)?)\s*[″\"秒])?\s*"
    r"([NSns])\s*[,，、\s]*"
    r"(\d+(?:\.\d+)?)\s*[°度]\s*"
    r"(\d+(?:\.\d+)?)\s*[′'分]\s*"
    r"(?:(\d+(?:\.\d+)?)\s*[″\"秒])?\s*"
    r"([EWew])"
)

# 冒号 DMS：30:15:00N 120:00:00E
_COLON_DMS_RE = re.compile(
    r"(\d+)\s*:\s*(\d+)\s*:\s*(\d+(?:\.\d+)?)\s*([NSns])"
    r"\s*[,，、\s]*"
    r"(\d+)\s*:\s*(\d+)\s*:\s*(\d+(?:\.\d+)?)\s*([EWew])"
)


@dataclass(frozen=True)
class DeclaredPoint:
    """需求原文中的一个绝对坐标及其字符区间。"""

    lat: float
    lon: float
    start: int
    end: int
    source: str


def _dms_value(
    degrees: str,
    minutes: str | None,
    seconds: str | None,
    direction: str,
) -> float:
    value = float(degrees)
    if minutes is not None:
        value += float(minutes) / 60.0
    if seconds is not None:
        value += float(seconds) / 3600.0
    return -value if direction.upper() in {"S", "W", "南", "西"} else value


def _valid_dms(
    lat_deg: float,
    lat_min: float | None,
    lat_sec: float | None,
    lon_deg: float,
    lon_min: float | None,
    lon_sec: float | None,
) -> bool:
    return (
        lat_deg <= 90.0
        and lon_deg <= 180.0
        and (lat_min is None or lat_min < 60.0)
        and (lon_min is None or lon_min < 60.0)
        and (lat_sec is None or lat_sec < 60.0)
        and (lon_sec is None or lon_sec < 60.0)
    )


def iter_declared_points(text: str) -> list[DeclaredPoint]:
    """按出现顺序返回十进制度与 DMS 坐标，重叠写法只保留首个。"""
    points: list[DeclaredPoint] = []
    seen: set[tuple[int, int]] = set()

    def add(point: DeclaredPoint) -> None:
        span = (point.start, point.end)
        if span in seen:
            return
        seen.add(span)
        points.append(point)

    for match in _DECIMAL_RE.finditer(text):
        lat = float(match.group(1)) * (1.0 if match.group(2) == "北" else -1.0)
        lon = float(match.group(3)) * (1.0 if match.group(4) == "东" else -1.0)
        add(
            DeclaredPoint(
                lat=lat,
                lon=lon,
                start=match.start(),
                end=match.end(),
                source="declared_point",
            )
        )

    for match in _CJK_DMS_RE.finditer(text):
        lat_deg = float(match.group(2))
        lon_deg = float(match.group(6))
        lat_min = float(match.group(3)) if match.group(3) else None
        lat_sec = float(match.group(4)) if match.group(4) else None
        lon_min = float(match.group(7)) if match.group(7) else None
        lon_sec = float(match.group(8)) if match.group(8) else None
        if not _valid_dms(lat_deg, lat_min, lat_sec, lon_deg, lon_min, lon_sec):
            continue
        add(
            DeclaredPoint(
                lat=_dms_value(match.group(2), match.group(3), match.group(4), match.group(1)),
                lon=_dms_value(match.group(6), match.group(7), match.group(8), match.group(5)),
                start=match.start(),
                end=match.end(),
                source="dms_cjk",
            )
        )

    for match in _SYMBOL_DMS_RE.finditer(text):
        lat_deg = float(match.group(1))
        lon_deg = float(match.group(5))
        lat_min = float(match.group(2)) if match.group(2) else None
        lat_sec = float(match.group(3)) if match.group(3) else None
        lon_min = float(match.group(6)) if match.group(6) else None
        lon_sec = float(match.group(7)) if match.group(7) else None
        if not _valid_dms(lat_deg, lat_min, lat_sec, lon_deg, lon_min, lon_sec):
            continue
        add(
            DeclaredPoint(
                lat=_dms_value(match.group(1), match.group(2), match.group(3), match.group(4)),
                lon=_dms_value(match.group(5), match.group(6), match.group(7), match.group(8)),
                start=match.start(),
                end=match.end(),
                source="dms_symbol",
            )
        )

    for match in _COLON_DMS_RE.finditer(text):
        lat_deg = float(match.group(1))
        lon_deg = float(match.group(5))
        lat_min = float(match.group(2))
        lat_sec = float(match.group(3))
        lon_min = float(match.group(6))
        lon_sec = float(match.group(7))
        if not _valid_dms(lat_deg, lat_min, lat_sec, lon_deg, lon_min, lon_sec):
            continue
        add(
            DeclaredPoint(
                lat=_dms_value(match.group(1), match.group(2), match.group(3), match.group(4)),
                lon=_dms_value(match.group(5), match.group(6), match.group(7), match.group(8)),
                start=match.start(),
                end=match.end(),
                source="dms_colon",
            )
        )

    return sorted(points, key=lambda item: item.start)


__all__ = ["DeclaredPoint", "iter_declared_points"]
