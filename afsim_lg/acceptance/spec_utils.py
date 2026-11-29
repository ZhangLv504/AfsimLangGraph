"""验收层使用的纯几何与装备策略，不依赖 domain.rules。"""

import math
import re

from afsim_lg.laydown.render import (
    DEFAULT_ARM_RANGE_KM,
    DEFAULT_ATGM_RANGE_KM,
    DEFAULT_GUN_RANGE_KM,
    DEFAULT_MORTAR_RANGE_KM,
    DEFAULT_SPAA_RANGE_KM,
    DEFAULT_TBM_RANGE_KM,
    DEFAULT_WEAPON_RANGE_KM,
    EARTH_RADIUS_KM,
    artillery_table,
    destination,
    instance_names,
    mortar_table,
    rocket_table,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec

SIDE_WORDS = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}
FIRE_EQUIPMENT = (
    "aam", "sam", "gun", "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm"
)
WEAPON_ITEMS = frozenset(FIRE_EQUIPMENT)
FIRE_WORDS = ("导弹", "火力", "打击", "攻击", "反击", "交战", "发射", "开火")
NAVAL_ROLES = frozenset(
    {"destroyer", "frigate", "amphibious", "missile_boat", "submarine", "carrier", "recon_ship"}
)


def _side_before(requirement: str, position: int) -> str | None:
    sentence = re.split(r"[；;。]", requirement[:position])[-1]
    hits = [(sentence.rfind(word), side) for side, word in SIDE_WORDS.items() if word in sentence]
    return max(hits)[1] if hits else None


def _point_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS_KM * 2 * math.asin(math.sqrt(h))


def _point_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _angle_diff(a: float, b: float) -> float:
    diff = abs(a - b) % 360
    return min(diff, 360 - diff)


def _instance_points(
    laydown: Laydown, routes: dict[str, list]
) -> list[tuple[str, str, float, float]]:
    points: list[tuple[str, str, float, float]] = []
    for platform in laydown.platforms:
        if platform.domain == "space":
            continue
        route = routes.get(platform.name) or platform.route
        if not route:
            continue
        for index, name in enumerate(instance_names(platform)):
            lat, lon = route[0].lat, route[0].lon
            if index and platform.spacing_km:
                lat, lon = destination(
                    lat, lon, platform.spacing_bearing_deg, index * platform.spacing_km
                )
            points.append((platform.side, name, lat, lon))
    return points


def _cross_pairs(points: list[tuple[str, str, float, float]]) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for index, first in enumerate(points):
        for second in points[index + 1 :]:
            if first[0] == second[0]:
                continue
            pairs.append(
                (
                    _point_distance(first[2], first[3], second[2], second[3]),
                    _point_bearing(first[2], first[3], second[2], second[3]),
                )
            )
    return pairs


def _fire_range_km(platform: PlatformSpec) -> float:
    if "tbm" in platform.equipment:
        return min(platform.weapon_range_km or DEFAULT_TBM_RANGE_KM, DEFAULT_TBM_RANGE_KM)
    if "arm" in platform.equipment:
        return min(platform.weapon_range_km or DEFAULT_ARM_RANGE_KM, DEFAULT_ARM_RANGE_KM)
    if "mortar" in platform.equipment:
        table = mortar_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or DEFAULT_MORTAR_RANGE_KM, table.max_km)
    if "spaa" in platform.equipment:
        return min(platform.weapon_range_km or DEFAULT_SPAA_RANGE_KM, DEFAULT_SPAA_RANGE_KM)
    if "atgm" in platform.equipment:
        return min(platform.weapon_range_km or DEFAULT_ATGM_RANGE_KM, DEFAULT_ATGM_RANGE_KM)
    if "rocket" in platform.equipment:
        table = rocket_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or table.max_km, table.max_km)
    if "artillery" in platform.equipment:
        table = artillery_table(platform.weapon_range_km)
        return min(platform.weapon_range_km or table.max_km, table.max_km)
    if platform.weapon_range_km:
        return platform.weapon_range_km
    if "gun" in platform.equipment and not ({"aam", "sam"} & set(platform.equipment)):
        return DEFAULT_GUN_RANGE_KM
    return DEFAULT_WEAPON_RANGE_KM
