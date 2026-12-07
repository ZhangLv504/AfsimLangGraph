"""同型多实例编队与布势几何计算（唯一实现）。

本模块不依赖 `domain.rules` 与 `build_ir`，供 `render`、`blueprint`、`viz`、
`domain.rules` 与 `acceptance` 共同复用，既避免循环导入，也遵守
`import-linter` 分层契约。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

EARTH_RADIUS_KM = 6371.0


def destination(
    lat: float, lon: float, bearing_deg: float, distance_km: float
) -> tuple[float, float]:
    """由起点、方位角、距离算出终点（球面正算）。

    Args:
        lat: 起点纬度（十进制度）。
        lon: 起点经度（十进制度）。
        bearing_deg: 方位角，0 为正北，顺时针。
        distance_km: 距离（公里）。

    Returns:
        (lat, lon) 十进制度；经度已回绕到 [-180, 180]。
    """
    phi1, lam1 = math.radians(lat), math.radians(lon)
    theta = math.radians(bearing_deg)
    delta = distance_km / EARTH_RADIUS_KM
    phi2 = math.asin(
        math.sin(phi1) * math.cos(delta)
        + math.cos(phi1) * math.sin(delta) * math.cos(theta)
    )
    lam2 = lam1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), (math.degrees(lam2) + 540) % 360 - 180


def offset_route(
    route: Sequence[Waypoint], bearing_deg: float, distance_km: float
) -> list[Waypoint]:
    """把整条航路沿指定方位平移，用于编队展开。

    Args:
        route: 原始航路。
        bearing_deg: 平移方位角。
        distance_km: 平移距离；0 时原样返回。

    Returns:
        平移后的航路（逐点大圆正算，保持航路形状）。
    """
    if not route or not distance_km:
        return list(route)
    shifted = []
    for point in route:
        lat, lon = destination(point.lat, point.lon, bearing_deg, distance_km)
        shifted.append(point.model_copy(update={"lat": lat, "lon": lon}))
    return shifted


def offset_point_local(
    lat: float,
    lon: float,
    ref_bearing_deg: float,
    forward_m: float,
    right_m: float,
) -> tuple[float, float]:
    """按参考航向系中的局部偏移 (forward_m, right_m) 算出目标经纬度。

    Args:
        lat: 参考点纬度（十进制度）。
        lon: 参考点经度（十进制度）。
        ref_bearing_deg: 参考前向方位角（0 为正北，顺时针）。
        forward_m: 沿参考前向的偏移（米，向前为正）。
        right_m: 沿参考右向的偏移（米，向右为正）。

    Returns:
        目标点 `(lat, lon)` 十进制度。
    """
    if forward_m == 0 and right_m == 0:
        return (lat, lon)
    distance_km = math.hypot(forward_m, right_m) / 1000.0
    local_angle = math.degrees(math.atan2(right_m, forward_m))
    bearing = (ref_bearing_deg + local_angle) % 360.0
    return destination(lat, lon, bearing, distance_km)


def route_bearing_deg(route: Sequence[Waypoint]) -> float | None:
    """首段航路方位角（0 正北顺时针）；单点/同点航路返回 None。"""
    for first, second in zip(route, route[1:]):
        if first.lat == second.lat and first.lon == second.lon:
            continue
        y = math.sin(math.radians(second.lon - first.lon)) * math.cos(
            math.radians(second.lat)
        )
        x = math.cos(math.radians(first.lat)) * math.sin(math.radians(second.lat)) - (
            math.sin(math.radians(first.lat))
            * math.cos(math.radians(second.lat))
            * math.cos(math.radians(second.lon - first.lon))
        )
        return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return None


def reference_heading_deg(
    platform: PlatformSpec, route: Sequence[Waypoint] | None = None
) -> float:
    """局部航向系的参考前向方位：`layout.heading_deg` > 平台航向 > 首段航路 > 展开方位。"""
    layout = getattr(platform, "layout", None)
    if layout is not None and layout.heading_deg is not None:
        return float(layout.heading_deg)
    if platform.heading_deg is not None:
        return float(platform.heading_deg)
    bearing = route_bearing_deg(route or platform.route)
    if bearing is not None:
        return bearing
    return float(platform.spacing_bearing_deg)


def compute_layout_offsets(
    shape: str,
    count: int,
    spacing_m: float,
    *,
    files: int | None = None,
    center_on_anchor: bool = False,
) -> tuple[list[tuple[float, float]], int]:
    """按形状生成一波实例的局部槽位偏移 `(forward_m, right_m)` 与长机下标。

    菱形只定义 N=4 标准站位；其它 N 退化为楔形（调用方负责写说明）。
    ``line`` 长机取中间槽（下标 ``(N-1)//2``），其余战术形状长机为顶点/首车。
    """
    if count <= 1 or spacing_m <= 0:
        return [(0.0, 0.0)] * max(count, 0), 0
    d = float(spacing_m)
    if shape == "grid":
        cols = files or math.ceil(math.sqrt(count))
        rows = math.ceil(count / cols)
        offsets = []
        for index in range(count):
            row, col = divmod(index, cols)
            if center_on_anchor:
                forward = -(row - (rows - 1) / 2.0) * d
                right = (col - (cols - 1) / 2.0) * d
            else:
                forward = -row * d
                right = col * d
            offsets.append((forward, right))
        return offsets, 0
    if shape == "diamond" and count == 4:
        half = d * math.cos(math.radians(45.0))
        return [(0.0, 0.0), (-half, half), (-2.0 * half, 0.0), (-half, -half)], 0
    if shape in ("wedge", "diamond"):
        cos45 = math.cos(math.radians(45.0))
        sin45 = math.sin(math.radians(45.0))
        offsets = [(0.0, 0.0)]
        for k in range(1, count):
            ring = (k + 1) // 2
            side = 1.0 if k % 2 == 1 else -1.0
            offsets.append((-ring * d * cos45, side * ring * d * sin45))
        return offsets, 0
    if shape == "echelon":
        cos45 = math.cos(math.radians(45.0))
        sin45 = math.sin(math.radians(45.0))
        return [(-k * d * cos45, k * d * sin45) for k in range(count)], 0
    if shape == "column":
        return [(-k * d, 0.0) for k in range(count)], 0
    # line（横队）：居中站槽，长机槽位为中间，偏移相对长机槽归零
    absolute = [(0.0, (k - (count - 1) / 2.0) * d) for k in range(count)]
    leader = (count - 1) // 2
    leader_forward, leader_right = absolute[leader]
    return [
        (forward - leader_forward, right - leader_right)
        for forward, right in absolute
    ], leader


def instance_local_offsets(
    platform: PlatformSpec,
) -> list[tuple[float, float]] | None:
    """返回全部实例的局部槽位 `(forward_m, right_m)`；无有效槽位时返回 None。

    槽位长度必须等于波次展开后的实例总数，否则视为未归一化完成而回退到
    旧极坐标展开，避免渲染层拿到半截数据时静默错位。
    """
    slots = getattr(platform, "formation_slots", None) or []
    if not slots or len(slots) != _total_instances(platform):
        return None
    return [(float(slot.forward_m), float(slot.right_m)) for slot in slots]


def _instances_per_wave(platform: PlatformSpec) -> int:
    """每批实例数；避免反导 `build_ir.common` 引起循环依赖。"""
    if platform.wave_count <= 1:
        return platform.count
    return -(-platform.count // platform.wave_count)


def _total_instances(platform: PlatformSpec) -> int:
    """展开波次后的实例总数。"""
    return _instances_per_wave(platform) * platform.wave_count


def _instance_names(platform: PlatformSpec) -> list[str]:
    """平台实例名列表；单实例用原名，多实例加 `_1 ... _N` 后缀。"""
    total = _total_instances(platform)
    if total == 1:
        return [platform.name]
    return [f"{platform.name}_{i}" for i in range(1, total + 1)]


def instance_polar_offsets(platform: PlatformSpec) -> list[tuple[float, float]]:
    """计算平台全部实例的极坐标偏移 `(bearing_deg, distance_km)`。

    Args:
        platform: 平台声明。

    Returns:
        长度等于 `total_instances(platform)` 的 `(方位角, 距离公里)` 列表。
    """
    local = instance_local_offsets(platform)
    if local is not None:
        ref = reference_heading_deg(platform)
        polar = []
        for forward_m, right_m in local:
            distance_km = math.hypot(forward_m, right_m) / 1000.0
            if distance_km == 0:
                polar.append((ref, 0.0))
                continue
            angle = math.degrees(math.atan2(right_m, forward_m))
            polar.append(((ref + angle) % 360.0, distance_km))
        return polar
    per_wave = _instances_per_wave(platform)
    total = per_wave * platform.wave_count
    return [
        (platform.spacing_bearing_deg, (index % per_wave) * platform.spacing_km)
        for index in range(total)
    ]


def _offset_for_index(platform: PlatformSpec, index: int) -> tuple[float, float]:
    """取第 index 个实例的 `(bearing_deg, distance_km)`；越界时按波内取模回退。"""
    offsets = instance_polar_offsets(platform)
    if 0 <= index < len(offsets):
        return offsets[index]
    per_wave = _instances_per_wave(platform)
    return (platform.spacing_bearing_deg, (index % per_wave) * platform.spacing_km)


def place_instance_route(
    platform: PlatformSpec, route: Sequence[Waypoint], index: int
) -> list[Waypoint]:
    """按实例下标偏移整条航路，统一供渲染、蓝图、IADS 与 CZML 调用。

    Args:
        platform: 平台声明。
        route: 平台基准航路。
        index: 实例下标（0 起）。

    Returns:
        偏移后的实例航路。
    """
    local = instance_local_offsets(platform)
    if local is not None and 0 <= index < len(local):
        forward_m, right_m = local[index]
        if forward_m == 0 and right_m == 0:
            return list(route)
        ref = reference_heading_deg(platform, route)
        shifted = []
        for point in route:
            lat, lon = offset_point_local(point.lat, point.lon, ref, forward_m, right_m)
            shifted.append(point.model_copy(update={"lat": lat, "lon": lon}))
        return shifted
    bearing_deg, distance_km = _offset_for_index(platform, index)
    return offset_route(route, bearing_deg, distance_km)


def place_instance_point(
    platform: PlatformSpec,
    lat: float,
    lon: float,
    index: int,
    *,
    ref_bearing_deg: float | None = None,
) -> tuple[float, float]:
    """按实例下标计算单点偏移坐标。

    Args:
        platform: 平台声明。
        lat: 基准点纬度（十进制度）。
        lon: 基准点经度（十进制度）。
        index: 实例下标（0 起）。
        ref_bearing_deg: 局部航向系参考前向；缺省时由平台字段推导。
            持有完整航路的调用方应传入首段航路方位，保证与整条航路平移一致。

    Returns:
        偏移后的 `(lat, lon)`。
    """
    local = instance_local_offsets(platform)
    if local is not None and 0 <= index < len(local):
        forward_m, right_m = local[index]
        if forward_m == 0 and right_m == 0:
            return (lat, lon)
        ref = ref_bearing_deg
        if ref is None:
            ref = reference_heading_deg(platform)
        return offset_point_local(lat, lon, ref, forward_m, right_m)
    bearing_deg, distance_km = _offset_for_index(platform, index)
    if not distance_km:
        return (lat, lon)
    return destination(lat, lon, bearing_deg, distance_km)


def iter_instance_points(
    laydown: Laydown, routes: Mapping[str, Sequence[Waypoint]]
) -> list[tuple[str, str, float, float]]:
    """列出每个非卫星平台实例的初始位置 `(side, name, lat, lon)`。

    供几何规则与验收层共用，保证两处取证与渲染偏移完全一致。

    Args:
        laydown: 部署态对象。
        routes: 平台名到已解析绝对航路的映射。

    Returns:
        `(side, instance_name, lat, lon)` 列表（已跳过 `space` 域平台）。
    """
    points: list[tuple[str, str, float, float]] = []
    for platform in laydown.platforms:
        if platform.domain == "space":
            continue
        route = routes.get(platform.name) or platform.route
        if not route:
            continue
        first = route[0]
        ref_bearing = reference_heading_deg(platform, route)
        for index, name in enumerate(_instance_names(platform)):
            lat, lon = place_instance_point(
                platform, first.lat, first.lon, index, ref_bearing_deg=ref_bearing
            )
            points.append((platform.side, name, lat, lon))
    return points
