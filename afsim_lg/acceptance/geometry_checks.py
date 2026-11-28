"""部署几何与海陆位置检查。"""

from afsim_lg.domain.rules.geometry import NAVAL_ROLES
from afsim_lg.domain.rules.geometry import _formation_target
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.geo import is_land
from afsim_lg.domain.rules.geometry import _cross_pairs
from afsim_lg.domain.rules.geometry import _separation_targets
from afsim_lg.domain.rules.geometry import _instance_points
from afsim_lg.domain.rules.geometry import _angle_diff
from afsim_lg.acceptance.checks import _check


def _geometry_checks(requirement: str, laydown: Laydown, routes: dict) -> list[dict]:
    """对照需求里的相对关系，检查部署出来的几何是否成立。

    这段是“像不像”的分水岭：需求写“东北 100 公里”，部署却把两个平台放在
    同一个点上，事件再多也不算符合要求。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。
        routes: 已换算成绝对坐标的航路表。

    Returns:
        检查项列表；需求没写几何关系时不产生检查项。
    """
    checks: list[dict] = []
    pairs = _cross_pairs(_instance_points(laydown, routes))
    nearest_pair = min(pairs, key=lambda item: item[0]) if pairs else None
    # 敌对平台重叠在一个点在任何想定里都不是本意，与需求怎么写无关
    if nearest_pair:
        checks.append(
            _check(
                "初始间距",
                nearest_pair[0] >= 0.5,
                f"跨阵营最近 {nearest_pair[0]:.1f} km"
                + ("，已重叠" if nearest_pair[0] < 0.5 else ""),
            )
        )

    targets = _separation_targets(requirement)
    if targets:
        if not pairs:
            checks.append(_check("需求间距", False, "需求给了相对距离，但没有跨阵营平台对"))
        else:
            missing = [
                f"{distance:g} km"
                for distance, _ in targets
                if not any(abs(actual - distance) <= 0.25 * distance for actual, _ in pairs)
            ]
            checks.append(
                _check(
                    "需求间距",
                    not missing,
                    f"需求 {'、'.join(missing)}，实际最近 {nearest_pair[0]:.0f} km"
                    if missing
                    else f"最近一对 {nearest_pair[0]:.0f} km，与需求一致",
                )
            )
        directional = [item for item in targets if item[1] is not None]
        if directional and pairs:
            wrong = [
                f"{int(bearing)}°/{distance:g} km"
                for distance, bearing in directional
                if not any(
                    abs(actual - distance) <= 0.3 * distance
                    and _angle_diff(actual_bearing, bearing) <= 30
                    for actual, actual_bearing in pairs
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
        want, want_side = _formation_target(requirement)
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
    """水面与水下平台的整条航路都不能落在陆地上。

    Args:
        laydown: 部署结构。
        routes: 换算后的绝对航路；不传时退回声明里的原始航路。

    Returns:
        检查项列表。
    """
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
