"""部署几何与海陆位置检查。"""

from afsim_lg.acceptance.checks import _check
from afsim_lg.acceptance.spec_utils import (
    NAVAL_ROLES,
    _angle_diff,
    _cross_pairs,
    _instance_points,
    _point_bearing,
    _point_distance,
)
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.geo import is_land
from afsim_lg.laydown.render import instance_names
from afsim_lg.laydown.schema import Laydown


def _same_side_pairs(laydown: Laydown, routes: dict) -> list[tuple[float, float, str]]:
    """计算同阵营不同平台声明之间的有向距离、方位与目标阵营。"""
    platform_heads: list[tuple[str, str, float, float]] = []
    for platform in laydown.platforms:
        if platform.domain == "space":
            continue
        route = routes.get(platform.name) or platform.route
        if not route:
            continue
        platform_heads.append((platform.side, platform.name, route[0].lat, route[0].lon))
    pairs: list[tuple[float, float, str]] = []
    for i, first in enumerate(platform_heads):
        for j, second in enumerate(platform_heads):
            if i == j or first[0] != second[0] or first[1] == second[1]:
                continue
            pairs.append(
                (
                    _point_distance(first[2], first[3], second[2], second[3]),
                    _point_bearing(first[2], first[3], second[2], second[3]),
                    second[0],
                )
            )
    return pairs


def _directed_cross_pairs(
    points: list[tuple[str, str, float, float]],
) -> list[tuple[float, float, str]]:
    """计算跨阵营实例间的双向距离、方位与目标阵营（与平台声明顺序无关）。"""
    pairs: list[tuple[float, float, str]] = []
    for first in points:
        for second in points:
            if first[0] == second[0]:
                continue
            pairs.append(
                (
                    _point_distance(first[2], first[3], second[2], second[3]),
                    _point_bearing(first[2], first[3], second[2], second[3]),
                    second[0],
                )
            )
    return pairs


def _geometry_checks(spec: RequirementSpec, laydown: Laydown, routes: dict) -> list[dict]:
    """对照 Spec 中的相对关系，检查部署出来的几何是否成立。"""
    checks: list[dict] = []
    points = _instance_points(laydown, routes)
    pairs = _cross_pairs(points)
    nearest_pair = min(pairs, key=lambda item: item[0]) if pairs else None
    if nearest_pair:
        checks.append(
            _check(
                "初始间距",
                nearest_pair[0] >= 0.5,
                f"跨阵营最近 {nearest_pair[0]:.1f} km"
                + ("，已重叠" if nearest_pair[0] < 0.5 else ""),
            )
        )

    targets = [
        (fact.distance_km, fact.bearing_deg, fact.subject_side)
        for fact in spec.relations
        if fact.relation in {"separation", "approach"} and fact.distance_km is not None
    ]
    if targets:
        same_pairs = _same_side_pairs(laydown, routes)
        directed_pairs = _directed_cross_pairs(points) + same_pairs
        check_pairs = pairs + [(distance, bearing) for distance, bearing, _ in same_pairs]
        if not check_pairs:
            checks.append(_check("需求间距", False, "需求给了相对距离，但没有可对照的平台对"))
        else:
            ref_pair = nearest_pair or min(check_pairs, key=lambda item: item[0])
            missing = [
                f"{distance:g} km"
                for distance, _, _ in targets
                if not any(abs(actual - distance) <= 0.25 * distance for actual, _ in check_pairs)
            ]
            checks.append(
                _check(
                    "需求间距",
                    not missing,
                    f"需求 {'、'.join(missing)}，实际最近 {ref_pair[0]:.0f} km"
                    if missing
                    else f"最近一对 {ref_pair[0]:.0f} km，与需求一致",
                )
            )
        directional = [
            (distance, bearing, subject_side)
            for distance, bearing, subject_side in targets
            if bearing is not None
        ]
        if directional and directed_pairs:
            wrong = [
                f"{int(bearing)}°/{distance:g} km"
                for distance, bearing, subject_side in directional
                if not any(
                    abs(actual - distance) <= 0.3 * distance
                    and _angle_diff(actual_bearing, bearing) <= 30
                    for actual, actual_bearing, dst_side in directed_pairs
                    if subject_side is None or dst_side == subject_side
                )
            ]
            checks.append(
                _check(
                    "需求方位",
                    not wrong,
                    f"方位不符：{'、'.join(wrong)}"
                    if wrong
                    else "方位与距离都落在需求范围内",
                )
            )

    grouped = [platform for platform in laydown.platforms if platform.count > 1]
    if grouped:
        spacing = next(
            (fact for fact in spec.relations if fact.relation == "formation_spacing"),
            None,
        )
        want = spacing.distance_km if spacing else None
        want_side = spacing.subject_side if spacing else None
        problems: list[str] = []
        for platform in grouped:
            if platform.spacing_km <= 0:
                problems.append(f"{platform.name} 未展开（间距 0）")
            elif (
                want
                and (want_side is None or platform.side == want_side)
                and abs(platform.spacing_km - want) > 0.4 * want
            ):
                problems.append(
                    f"{platform.name} 间距 {platform.spacing_km:g} km ≠ 需求 {want:g} km"
                )
        checks.append(
            _check(
                "编队间距",
                not problems,
                "；".join(problems)
                if problems
                else f"同型平台已按 {', '.join(f'{p.spacing_km:g} km' for p in grouped)} 展开",
            )
        )
    return checks


def _physical_checks(laydown: Laydown, routes: dict | None = None) -> list[dict]:
    """水面与水下平台的整条航路都不能落在陆地上。"""
    routes = routes or {platform.name: platform.route for platform in laydown.platforms}
    stranded: list[str] = []
    for platform in laydown.platforms:
        if platform.role not in NAVAL_ROLES:
            continue
        route = routes.get(platform.name) or []
        on_land = [
            (index, point)
            for index, point in enumerate(route)
            if is_land(point.lat, point.lon)
        ]
        if on_land:
            index, point = on_land[0]
            stranded.append(
                f"{platform.name} 航路点 {index + 1} 在陆地（{point.lat:.2f}, {point.lon:.2f}）"
            )
    return [
        _check(
            "海陆位置",
            not stranded,
            "；".join(stranded) if stranded else "水面/水下平台的整条航路都在海上",
        )
    ]
