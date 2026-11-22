"""陆地判定：用 Natural Earth 110m 陆地面做点包含测试。

数据已离线转成紧凑 JSON（坐标保留 0.01 度，约 1 km），随仓库分发，运行时不联网。
精度只够回答“舰船是不是明显压在陆地上”，不做海岸线级判定——110m 精度在
近岸会有 1–5 km 误差，因此它只用于拦截“把驱逐舰放在内陆城市”这类错误。

数据来源与许可见 `geo/land_110m.json` 顶部的 `source` / `license` 字段
（Natural Earth，公有领域）。
"""

import json
from functools import lru_cache
from pathlib import Path

from afsim_lg.laydown.render import destination

DATA_PATH = Path(__file__).with_name("geo") / "land_110m.json"


@lru_cache(maxsize=1)
def _polygons() -> tuple[tuple[tuple[float, ...], list], ...]:
    """读取陆地面：((bbox, rings), …)，惰性加载且只解析一次。"""
    payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return tuple(
        (tuple(poly["bbox"]), poly["rings"]) for poly in payload["polygons"]
    )


def _in_ring(lat: float, lon: float, ring: list) -> bool:
    """射线法：判断点是否在单个环内（环首尾已闭合）。"""
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        if (y1 > lat) != (y2 > lat):
            cross = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lon < cross:
                inside = not inside
    return inside


def is_land(lat: float, lon: float) -> bool:
    """点是否落在陆地上（含内陆湖以外的陆地；湖被当作洞处理）。

    Args:
        lat: 纬度（十进制度）。
        lon: 经度（十进制度）。

    Returns:
        True 表示陆地。
    """
    for bbox, rings in _polygons():
        min_lon, min_lat, max_lon, max_lat = bbox
        if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
            continue
        if _in_ring(lat, lon, rings[0]) and not any(
            _in_ring(lat, lon, hole) for hole in rings[1:]
        ):
            return True
    return False


def nearest_water(
    lat: float, lon: float, max_km: float = 400.0, step_km: float = 20.0
) -> tuple[float, float] | None:
    """找最近的疑似海面点，用于把落在陆地上的舰船挪到水里。

    Args:
        lat: 起点纬度。
        lon: 起点经度。
        max_km: 最远搜索半径。
        step_km: 半径步长。

    Returns:
        (lat, lon)；点本来就在海上时原样返回；超范围返回 None。
    """
    if not is_land(lat, lon):
        return (lat, lon)
    radius = step_km
    while radius <= max_km:
        for bearing in range(0, 360, 22):
            lat2, lon2 = destination(lat, lon, float(bearing), radius)
            if not is_land(lat2, lon2):
                return (lat2, lon2)
        radius += step_km
    return None
