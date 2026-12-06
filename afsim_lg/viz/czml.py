"""把部署态与仿真事件编译成 CZML（Cesium Language）数据包数组。

前端 `Cesium.CzmlDataSource.load()` 一次加载即可驱动空间实体与时间轴动画，
后端因此成为**唯一的态势事实源**：

- 多实例偏移、波次入场时刻与航路时刻全部复用 `laydown/build_ir/common.py`
  的 `instance_names` / `offset_route` / `instance_creation_sec`，三维位置与
  `main.txt` 里 `mission.exe` 实际执行的位置一致；
- 事件取数据库写入口径（`db.repository` 的归一化事件），CZML 不再二次
  解析 `events.evt`，避免两套口径漂移；端点优先按事件时刻沿平台航路
  插值取位（见 `_position_at`），平台找不到时才回退事件自带坐标；
- 缺失参数（雷达量程、射程、轨道）一律**不画**，不用默认值编造包线。

时间约定：文档包声明 `epoch`（默认 2026-01-01T00:00:00Z）与场景时长，
其余包的 `availability` / `cartographicDegrees` 都以该历元的秒偏移表达。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from afsim_lg.laydown.build_ir.common import (
    FIRE_ITEMS,
    default_fire_range_km,
    instance_creation_sec,
    instance_names,
    instances_per_wave,
    offset_route,
    resolve_routes,
)
from afsim_lg.laydown.platforms import model_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.viz.icons import (
    EVENT_COLORS,
    SIDE_COLORS,
    event_rgba,
    icon_category,
    icon_image,
    model_for_category,
    side_rgba,
)

DEFAULT_EPOCH = "2026-01-01T00:00:00Z"
EPOCH_DT = datetime(2026, 1, 1, tzinfo=timezone.utc)

KTS_TO_MPS = 0.514444
# 事件几何：连线显示 3 秒，命中/毁伤标记显示 5 秒，BM 分配连线显示 6 秒
LINE_WINDOW_SEC = 3.0
MARK_WINDOW_SEC = 5.0
BM_WINDOW_SEC = 6.0
# 发射轨迹弧线采样点数：CZML 只需画出弹道形状，采样太密只会占包体
TRAJECTORY_SAMPLES = 9
# 前端一次加载的实体与事件上限：超出按时间顺序截断，宁少勿卡
MAX_EVENT_PACKETS = 800
MAX_POSITION_SAMPLES = 240
MAX_ORBIT_POINTS = 180

# 近景 3D 模型与远景军标的切换距离（相机到实体，米）：拉近看轮廓，
# 拉远只剩军标+名称，避免几十个真实比例模型在全球尺度上糊成一片
MODEL_NEAR_M = 200_000.0

# 轨道推进常数（与 build_ir 同源，避免两套物理量）
EARTH_MU = 3.986004418e14
EARTH_OMEGA = 7.2921159e-5
WGS84_A = 6378137.0
WGS84_F = 1 / 298.257223563
WGS84_E2 = WGS84_F * (2 - WGS84_F)

# 包线配色：填充 0.12、描边 0.65，与文档 §6.2 的 alpha 区间一致
ENVELOPE_FILL_ALPHA = 31
ENVELOPE_LINE_ALPHA = 166


@dataclass(frozen=True)
class InstancePlacement:
    """一个展开后平台实例的落位与航路。"""

    name: str
    platform: str
    side: str
    domain: str
    role: str
    model: str
    lat: float
    lon: float
    alt_m: float
    create_sec: float
    index: int
    route: tuple[Waypoint, ...]

    def as_dict(self) -> dict[str, Any]:
        """供 icon 规则读取的最小字典。"""
        return {
            "name": self.name,
            "side": self.side,
            "domain": self.domain,
            "role": self.role,
            "model": self.model,
        }


# --------------------------------------------------------------------------- #
# 实例展开
# --------------------------------------------------------------------------- #
def instance_layout(laydown: Laydown) -> dict[str, InstancePlacement]:
    """按渲染规则展开实例，返回「实例名 → 落位」。

    这是三维展示与 `main.txt` 位置一致性的唯一入口：偏移量与波次入场时刻
    都来自 `build_ir.common`，前端不自行推算。

    Args:
        laydown: 已校验的部署态。

    Returns:
        保持声明顺序的实例落位字典。
    """
    routes = resolve_routes(laydown)
    layout: dict[str, InstancePlacement] = {}
    for platform in laydown.platforms:
        route = routes.get(platform.name) or list(platform.route)
        per_wave = instances_per_wave(platform)
        names = instance_names(platform)
        for index, name in enumerate(names):
            placed = offset_route(
                route,
                platform.spacing_bearing_deg,
                (index % per_wave) * platform.spacing_km,
            )
            first = placed[0] if placed else None
            layout[name] = InstancePlacement(
                name=name,
                platform=platform.name,
                side=platform.side,
                domain=platform.domain,
                role=platform.role or "",
                model=platform.model or "",
                lat=first.lat if first else 0.0,
                lon=first.lon if first else 0.0,
                alt_m=first.alt_m if first else 0.0,
                create_sec=instance_creation_sec(platform, index),
                index=index,
                route=tuple(placed),
            )
    return layout


def _coerce_laydown(value: dict | Laydown | None) -> Laydown | None:
    """接受字典或已校验模型；损坏数据返回 None 而不是抛给路由层。"""
    if value is None:
        return None
    if isinstance(value, Laydown):
        return value
    try:
        return Laydown.model_validate(value)
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# 时间与几何
# --------------------------------------------------------------------------- #
def _iso(seconds: float) -> str:
    """历元秒偏移 → CZML 的 ISO8601 时间串（毫秒精度）。"""
    moment = EPOCH_DT + timedelta(seconds=float(seconds))
    return (
        moment.strftime("%Y-%m-%dT%H:%M:%S.")
        + f"{moment.microsecond // 1000:03d}Z"
    )


def _distance_km(a: Waypoint, b: Waypoint) -> float:
    """两点大圆距离（公里）。"""
    lat1, lon1 = math.radians(a.lat), math.radians(a.lon)
    lat2, lon2 = math.radians(b.lat), math.radians(b.lon)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def route_timeline(
    route: Sequence[Waypoint],
    create_sec: float,
) -> list[tuple[float, Waypoint]]:
    """按航路点距离与速度推算到达时刻（含波次入场偏移）。

    速度语义与 AFSIM 一致：某点的 `speed` 只作用于从该点出发的那一段；
    未给速度的航路点沿用上一段。速度为 0 或缺失时该段不推进时间，但仍
    保证时间戳严格递增，避免 CZML 采样点乱序。

    Args:
        route: 已解算的绝对航路。
        create_sec: 实例入场时刻（秒）。

    Returns:
        [(时刻, 航路点)]，时刻严格递增。
    """
    if not route:
        return []
    samples: list[tuple[float, Waypoint]] = [(float(create_sec), route[0])]
    elapsed = float(create_sec)
    speed_kts = route[0].speed_kts or 0.0
    for previous, current in zip(route, route[1:]):
        if speed_kts and speed_kts > 0:
            # 距离是公里、速度是 m/s：先换成米再相除，否则时间会小三个数量级
            elapsed += _distance_km(previous, current) * 1000.0 / (speed_kts * KTS_TO_MPS)
        if current.speed_kts:
            speed_kts = current.speed_kts
        if elapsed <= samples[-1][0]:
            elapsed = samples[-1][0] + 0.001
        samples.append((elapsed, current))
    return samples


def _cartographic_samples(
    samples: Sequence[tuple[float, Waypoint]],
) -> dict:
    """时序位置数组：`[t, lon, lat, height, ...]`。"""
    values: list[Any] = []
    for moment, point in samples:
        values.extend([_iso(moment), point.lon, point.lat, point.alt_m])
    return {"cartographicDegrees": values}


def _static_position(lon: float, lat: float, height: float) -> dict:
    """静态位置数组：`[lon, lat, height]`。"""
    return {"cartographicDegrees": [lon, lat, height]}


# --------------------------------------------------------------------------- #
# 轨道
# --------------------------------------------------------------------------- #
def _norm(vector: tuple[float, float, float]) -> float:
    return math.sqrt(sum(item * item for item in vector))


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _lla_to_ecef(lat_deg: float, lon_deg: float, alt_m: float) -> tuple[float, float, float]:
    """WGS-84 大地坐标 → 地心地固直角坐标（米）。"""
    phi = math.radians(lat_deg)
    lam = math.radians(lon_deg)
    sin_phi = math.sin(phi)
    prime = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_phi * sin_phi)
    return (
        (prime + alt_m) * math.cos(phi) * math.cos(lam),
        (prime + alt_m) * math.cos(phi) * math.sin(lam),
        (prime * (1.0 - WGS84_E2) + alt_m) * sin_phi,
    )


def _ecef_to_lla(x: float, y: float, z: float) -> tuple[float, float, float]:
    """地心地固直角坐标 → 大地坐标（Bowring 迭代，5 次足够到厘米级）。"""
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    height = 0.0
    for _ in range(5):
        sin_lat = math.sin(lat)
        prime = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
        height = p / math.cos(lat) - prime
        lat = math.atan2(z, p * (1.0 - WGS84_E2 * prime / (prime + height)))
    return math.degrees(lat), math.degrees(lon), height


def _orbit_initial_state(
    platform: PlatformSpec,
    placement: InstancePlacement,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """由部署态轨道参数得到历元时刻的 ECI 位置与速度。

    速度按 `build_ir.common.orbit_velocity` 的约定（地固 NED，已扣除地球自转
    东向分量）给出，这里加回 `ω × r` 得到惯性速度，否则轨道能量会偏低。
    """
    from afsim_lg.laydown.build_ir.common import orbit_velocity

    altitude_km = platform.orbit_alt_km
    try:
        north, east, down = orbit_velocity(
            placement.lat,
            altitude_km,
            platform.orbit_incl_deg,
            platform.orbit_ecc,
            platform.orbit_apo_alt_km,
        )
    except (ValueError, ZeroDivisionError):
        return None
    position = _lla_to_ecef(placement.lat, placement.lon, altitude_km * 1000.0)
    phi = math.radians(placement.lat)
    lam = math.radians(placement.lon)
    # NED → ECEF 旋转
    north_axis = (
        -math.sin(phi) * math.cos(lam),
        -math.sin(phi) * math.sin(lam),
        math.cos(phi),
    )
    east_axis = (-math.sin(lam), math.cos(lam), 0.0)
    down_axis = (
        -math.cos(phi) * math.cos(lam),
        -math.cos(phi) * math.sin(lam),
        -math.sin(phi),
    )
    relative = tuple(
        north * north_axis[i] + east * east_axis[i] + down * down_axis[i]
        for i in range(3)
    )
    # 惯性速度 = 地固速度 + ω × r
    omega_r = (
        -EARTH_OMEGA * position[1],
        EARTH_OMEGA * position[0],
        0.0,
    )
    velocity = tuple(relative[i] + omega_r[i] for i in range(3))
    if _norm(velocity) < 1.0:
        return None
    return position, velocity


def _solve_kepler(mean_anomaly: float, ecc: float) -> float:
    """牛顿法解开普勒方程 `E - e sin E = M`。"""
    guess = mean_anomaly + ecc * math.sin(mean_anomaly)
    for _ in range(8):
        residual = guess - ecc * math.sin(guess) - mean_anomaly
        slope = 1.0 - ecc * math.cos(guess)
        if abs(slope) < 1e-12:
            break
        guess -= residual / slope
    return guess


def _propagate_orbit(
    position: tuple[float, float, float],
    velocity: tuple[float, float, float],
    times: Sequence[float],
) -> list[tuple[float, float, float]]:
    """两体问题解析推进：返回各时刻的 ECI 位置（米）。

    Args:
        position: 历元 ECI 位置。
        velocity: 历元 ECI 速度。
        times: 相对历元的秒偏移序列。

    Returns:
        与 `times` 一一对应的 ECI 位置；参数退化时返回空列表。
    """
    radius = _norm(position)
    speed2 = sum(item * item for item in velocity)
    if radius <= 0 or speed2 <= 0:
        return []
    semi_major = 1.0 / (2.0 / radius - speed2 / EARTH_MU)
    if not math.isfinite(semi_major) or semi_major <= 0:
        return []
    angular = math.sqrt(EARTH_MU / semi_major**3)
    momentum = _cross(position, velocity)
    eccentricity_vec = tuple(
        _cross(velocity, momentum)[i] / EARTH_MU - position[i] / radius
        for i in range(3)
    )
    ecc = _norm(eccentricity_vec)
    if ecc < 1e-6:
        # 近圆轨道：解析式退化为平面内的匀速旋转
        p_hat = tuple(item / radius for item in position)
        h_hat = tuple(item / _norm(momentum) for item in momentum)
        q_hat = _cross(h_hat, p_hat)
        return [
            tuple(
                radius * (math.cos(angular * t) * p_hat[i] + math.sin(angular * t) * q_hat[i])
                for i in range(3)
            )
            for t in times
        ]
    p_hat = tuple(item / ecc for item in eccentricity_vec)
    h_hat = tuple(item / _norm(momentum) for item in momentum)
    q_hat = _cross(h_hat, p_hat)
    sin_e0 = sum(position[i] * velocity[i] for i in range(3)) / (
        ecc * math.sqrt(EARTH_MU * semi_major)
    )
    cos_e0 = (1.0 - radius / semi_major) / ecc
    eccentric_anomaly = math.atan2(sin_e0, cos_e0)
    mean_anomaly0 = eccentric_anomaly - ecc * math.sin(eccentric_anomaly)
    results: list[tuple[float, float, float]] = []
    for t in times:
        anomaly = _solve_kepler(mean_anomaly0 + angular * t, ecc)
        radius_t = semi_major * (1.0 - ecc * math.cos(anomaly))
        true_anomaly = math.atan2(
            math.sqrt(max(0.0, 1.0 - ecc * ecc)) * math.sin(anomaly),
            math.cos(anomaly) - ecc,
        )
        results.append(
            tuple(
                radius_t
                * (
                    math.cos(true_anomaly) * p_hat[i]
                    + math.sin(true_anomaly) * q_hat[i]
                )
                for i in range(3)
            )
        )
    return results


def _eci_to_lla(
    positions: Sequence[tuple[float, float, float]],
    times: Sequence[float],
) -> list[tuple[float, float, float]]:
    """ECI → 大地坐标：先按地球自转退到 ECEF，再解算经纬高。"""
    results: list[tuple[float, float, float]] = []
    for (x, y, z), moment in zip(positions, times):
        angle = EARTH_OMEGA * moment
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        results.append(_ecef_to_lla(x * cos_a + y * sin_a, -x * sin_a + y * cos_a, z))
    return results


def _orbit_period(position, velocity) -> float:
    """轨道周期（秒）；参数退化时返回 0。"""
    radius = _norm(position)
    speed2 = sum(item * item for item in velocity)
    if radius <= 0 or speed2 <= 0:
        return 0.0
    semi_major = 1.0 / (2.0 / radius - speed2 / EARTH_MU)
    if not math.isfinite(semi_major) or semi_major <= 0:
        return 0.0
    return 2 * math.pi * math.sqrt(semi_major**3 / EARTH_MU)


# --------------------------------------------------------------------------- #
# 包线参数
# --------------------------------------------------------------------------- #
def radar_range_km(platform: PlatformSpec) -> float | None:
    """雷达对 1 m² 目标的探测距离（km）：显式参数 > 机型指标 > 未知。"""
    for item in platform.equipment:
        if getattr(item, "family", str(item)) != "radar":
            continue
        params = getattr(item, "params", {}) or {}
        value = params.get("range_km")
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    model = model_by_key(platform.model)
    if model and model.radar_range_km:
        return float(model.radar_range_km)
    return None


def weapon_range_km(platform: PlatformSpec) -> float | None:
    """交战射程（km）：显式射程优先，否则按弹种默认表；无火力返回 None。"""
    if platform.weapon_range_km:
        return float(platform.weapon_range_km)
    families = {getattr(item, "family", str(item)) for item in platform.equipment}
    if families & set(FIRE_ITEMS):
        return float(default_fire_range_km(families))
    return None


def _equipment_summary(platform: PlatformSpec) -> list[dict]:
    """装备摘要：族、变体与参数，供前端属性面板使用。"""
    rows = []
    for item in platform.equipment:
        rows.append(
            {
                "family": getattr(item, "family", str(item)),
                "variant": getattr(item, "variant", None),
                "slot": getattr(item, "slot", None),
                "params": dict(getattr(item, "params", {}) or {}),
            }
        )
    return rows


# --------------------------------------------------------------------------- #
# 主构建流程
# --------------------------------------------------------------------------- #
def build_czml(
    laydown: dict | Laydown | None,
    *,
    events: Sequence[dict] | None = None,
    scenario: str = "",
    duration_sec: float | None = None,
    include_events: bool = True,
    include_envelopes: bool = True,
    include_topology: bool = True,
    include_orbits: bool = True,
    include_models: bool = False,
    max_events: int = MAX_EVENT_PACKETS,
) -> list[dict]:
    """编译一份完整的 CZML 文档。

    Args:
        laydown: 部署态字典或模型；None 时只返回文档包。
        events: 归一化事件（`db.repository` 口径），可选。
        scenario: 场景名，用于文档标题。
        duration_sec: 覆盖仿真时长；None 取部署态。
        include_events: 是否输出事件脉冲与毁伤标记。
        include_envelopes: 是否输出雷达/射程包线。
        include_topology: 是否输出编组与指挥链连线。
        include_orbits: 是否输出卫星轨道与星下点。
        include_models: 是否给平台/卫星包加近景 3D 模型（清单见
            `viz.icons.model_for_category`，无模型的分类只显示军标）。
            默认关闭：当前 res 通用模型无纹理且法线异常（全白平涂），
            质量达标后再打开路由层开关。
        max_events: 事件实体上限。

    Returns:
        CZML 包数组，首包为 `document`。
    """
    parsed = _coerce_laydown(laydown)
    duration = float(
        duration_sec
        if duration_sec is not None
        else (parsed.duration_sec if parsed else 300.0)
    )
    title = scenario or (parsed.scenario if parsed else "")
    packets: list[dict] = [
        {
            "id": "document",
            "name": f"AfsimLangGraph · {title or '想定'}",
            "version": "1.0",
            "clock": {
                "interval": f"{_iso(0)}/{_iso(duration)}",
                "currentTime": _iso(0),
                "multiplier": 1,
                "range": "CLAMPED",
                "step": "SYSTEM_CLOCK_MULTIPLIER",
            },
            "properties": {
                "epoch": DEFAULT_EPOCH,
                "duration_sec": duration,
                "scenario": title,
                "side_colors": SIDE_COLORS,
                "event_colors": EVENT_COLORS,
            },
        }
    ]
    if parsed is None or not parsed.platforms:
        return packets

    layout = instance_layout(parsed)
    # 毁伤时刻要在平台包里落 `destroyed_at_sec`，前端据此做状态切换；
    # 必须在平台包生成前算好，关掉事件层时不标记（口径保持一致）
    destroyed = (
        _destroyed_map(events or (), layout)
        if include_events and events
        else {}
    )
    # 卫星的位置由轨道推进接管；关掉轨道层时才退回静态落位
    packets.extend(
        _platform_packets(
            parsed,
            layout,
            duration,
            skip_space=include_orbits,
            destroyed=destroyed,
            include_models=include_models,
        )
    )
    if include_orbits:
        packets.extend(
            _orbit_packets(
                parsed, layout, duration, destroyed=destroyed, include_models=include_models
            )
        )
    if include_envelopes:
        packets.extend(_envelope_packets(parsed, layout, duration))
    packets.extend(_area_packets(parsed, duration))
    if include_topology:
        packets.extend(_topology_packets(parsed, layout, duration))
    if include_events and events:
        packets.extend(_event_packets(events, layout, duration, max_events))
    return packets


def _availability(start: float, end: float) -> str:
    """可用时间窗，`"起始/结束"` ISO 串（CZML 的 availability 只接受字符串）。

    起止两条 CZML 采样规则不能混用：`availability` 用斜杠字符串，而
    `position.cartographicDegrees` 的时序采样用 `[t, lon, lat, height]` 四元组。
    写成 `{"interval": ...}` 会被 Cesium 当成 TimeInterval 对象解析并直接抛错。
    """
    begin = max(0.0, float(start))
    finish = max(begin + 0.1, float(end))
    return f"{_iso(begin)}/{_iso(finish)}"


def _thin(samples: list[tuple[float, Waypoint]]) -> list[tuple[float, Waypoint]]:
    """按上限等间隔抽稀，保留首尾采样点。"""
    if len(samples) <= MAX_POSITION_SAMPLES:
        return samples
    step = len(samples) / MAX_POSITION_SAMPLES
    thinned = [samples[int(index * step)] for index in range(MAX_POSITION_SAMPLES)]
    thinned[-1] = samples[-1]
    return thinned


def _platform_packets(
    laydown: Laydown,
    layout: dict[str, InstancePlacement],
    duration: float,
    *,
    skip_space: bool,
    destroyed: dict[str, float] | None = None,
    include_models: bool = True,
) -> list[dict]:
    """平台实体 + 静态航路 + 高空垂线。"""
    packets: list[dict] = []
    for placement in layout.values():
        if skip_space and placement.domain == "space":
            continue
        samples = _thin(route_timeline(placement.route, placement.create_sec))
        if len(samples) <= 1:
            position = _static_position(
                placement.lon,
                placement.lat,
                placement.alt_m,
            )
        else:
            position = _cartographic_samples(samples)
        category = icon_category(placement.as_dict())
        # 潜航平台按真实深度会沉到椭球以下不可见：展示抬到海面，真实深度留在属性里
        display_alt = placement.alt_m
        if placement.domain == "subsurface":
            display_alt = 0.0
            if len(samples) <= 1:
                position = _static_position(placement.lon, placement.lat, 0.0)
            else:
                position = _cartographic_samples(
                    [(moment, point.model_copy(update={"alt_m": 0.0}))
                     for moment, point in samples]
                )
        properties = {
            "kind": "platform",
            "platform": placement.platform,
            "side": placement.side,
            "domain": placement.domain,
            "role": placement.role,
            "model": placement.model,
            "icon_category": category,
            "alt_m": placement.alt_m,
        }
        # 毁伤状态切换的唯一事实：前端在该时刻后隐藏平台实体、显示残骸标记
        if destroyed and placement.name in destroyed:
            properties["destroyed_at_sec"] = destroyed[placement.name]
        packets.append(
            {
                "id": f"plat-{placement.name}",
                "name": placement.name,
                "availability": _availability(placement.create_sec, duration),
                "position": position,
                "billboard": {
                    "image": icon_image(category),
                    "scale": 0.9,
                    "color": {"rgba": side_rgba(placement.side, 255)},
                    "verticalOrigin": "CENTER",
                    "horizontalOrigin": "CENTER",
                },
                "label": {
                    "text": placement.name,
                    "font": "12px 'Segoe UI', 'Microsoft YaHei', sans-serif",
                    "style": "FILL_AND_OUTLINE",
                    "fillColor": {"rgba": [248, 250, 252, 235]},
                    "outlineColor": {"rgba": [15, 23, 42, 210]},
                    "outlineWidth": 2,
                    "pixelOffset": {"cartesian2": [0, -20]},
                    "horizontalOrigin": "CENTER",
                    "verticalOrigin": "TOP",
                },
                "properties": properties,
            }
        )
        # 近景 3D 模型与远景军标共用一个实体，靠各自的距离条件分段显示：
        # 相机进入 MODEL_NEAR_M 后由模型接管，退出后军标继续（缩放无关紧要）
        model_entry = model_for_category(category) if include_models else None
        if model_entry is not None:
            model_uri, model_scale = model_entry
            packets[-1]["model"] = {
                "gltf": model_uri,
                "scale": model_scale,
                "distanceDisplayCondition": {
                    "lowerBound": 0.0,
                    "upperBound": MODEL_NEAR_M,
                },
            }
            packets[-1]["billboard"]["distanceDisplayCondition"] = {
                "lowerBound": MODEL_NEAR_M,
                "upperBound": 1.0e308,
            }
            packets[-1]["properties"]["model_uri"] = model_uri
        route_points = placement.route
        if len(route_points) > 1:
            packets.append(
                {
                    "id": f"route-{placement.name}",
                    "name": f"{placement.name} 航路",
                    "availability": _availability(placement.create_sec, duration),
                    "polyline": {
                        "positions": {
                            "cartographicDegrees": [
                                value
                                for point in route_points
                                for value in (point.lon, point.lat, point.alt_m)
                            ]
                        },
                        "material": {
                            "solidColor": {
                                "color": {"rgba": side_rgba(placement.side, 190)}
                            }
                        },
                        "width": 2,
                        "arcType": "GEODESIC",
                        "clampToGround": placement.domain in {"ground", "surface"},
                    },
                    "properties": {"kind": "route", "platform": placement.platform},
                }
            )
        if placement.domain == "air" and display_alt > 500:
            packets.append(
                {
                    "id": f"drop-{placement.name}",
                    "name": f"{placement.name} 高度垂线",
                    "availability": _availability(placement.create_sec, duration),
                    "polyline": {
                        "positions": {
                            "cartographicDegrees": [
                                placement.lon,
                                placement.lat,
                                display_alt,
                                placement.lon,
                                placement.lat,
                                0.0,
                            ]
                        },
                        "material": {
                            "polylineDash": {
                                "color": {"rgba": side_rgba(placement.side, 120)}
                            }
                        },
                        "width": 1,
                    },
                    "properties": {"kind": "altitude-drop"},
                }
            )
    return packets


def _orbit_packets(
    laydown: Laydown,
    layout: dict[str, InstancePlacement],
    duration: float,
    destroyed: dict[str, float] | None = None,
    include_models: bool = True,
) -> list[dict]:
    """卫星：三维轨道弧线、星下点轨迹与场景内位置采样。"""
    packets: list[dict] = []
    for platform in laydown.platforms:
        if platform.domain != "space":
            continue
        placement = layout.get(instance_names(platform)[0])
        if placement is None:
            continue
        state = _orbit_initial_state(platform, placement)
        if state is None:
            continue
        position, velocity = state
        period = _orbit_period(position, velocity)
        if period <= 0:
            continue
        # 轨道弧线画满一圈，移动采样只覆盖场景窗口
        arc_step = max(period / MAX_ORBIT_POINTS, 1.0)
        arc_times = [index * arc_step for index in range(MAX_ORBIT_POINTS + 1)]
        arc_eci = _propagate_orbit(position, velocity, arc_times)
        arc_lla = _eci_to_lla(arc_eci, arc_times)
        if not arc_lla:
            continue
        packets.append(
            {
                "id": f"orbit-{placement.name}",
                "name": f"{placement.name} 轨道",
                "availability": _availability(0.0, duration),
                "polyline": {
                    "positions": {
                        "cartographicDegrees": [
                            value
                            for lat, lon, alt in arc_lla
                            for value in (lon, lat, alt)
                        ]
                    },
                    "material": {
                        "solidColor": {"color": {"rgba": side_rgba(placement.side, 160)}}
                    },
                    "width": 1.5,
                    "arcType": "NONE",
                },
                "properties": {"kind": "orbit", "platform": placement.platform},
            }
        )
        packets.append(
            {
                "id": f"groundtrack-{placement.name}",
                "name": f"{placement.name} 星下点",
                "availability": _availability(0.0, duration),
                "polyline": {
                    "positions": {
                        "cartographicDegrees": [
                            value
                            for lat, lon, _alt in arc_lla
                            for value in (lon, lat, 0.0)
                        ]
                    },
                    "material": {
                        "polylineDash": {
                            "color": {"rgba": side_rgba(placement.side, 110)}
                        }
                    },
                    "width": 1,
                    "clampToGround": True,
                },
                "properties": {"kind": "ground-track", "platform": placement.platform},
            }
        )
        step = max(duration / MAX_POSITION_SAMPLES, 1.0)
        times = [index * step for index in range(int(duration / step) + 1)]
        if times and times[-1] < duration:
            times.append(duration)
        moving = _eci_to_lla(_propagate_orbit(position, velocity, times), times)
        if not moving:
            continue
        packets.append(
            {
                "id": f"plat-{placement.name}",
                "name": placement.name,
                "availability": _availability(0.0, duration),
                "position": {
                    "cartographicDegrees": [
                        value
                        for (lat, lon, alt), moment in zip(moving, times)
                        for value in (_iso(moment), lon, lat, alt)
                    ]
                },
                "billboard": {
                    "image": icon_image("satellite"),
                    "scale": 0.9,
                    "color": {"rgba": side_rgba(placement.side, 255)},
                },
                "label": {
                    "text": placement.name,
                    "font": "12px 'Segoe UI', 'Microsoft YaHei', sans-serif",
                    "style": "FILL_AND_OUTLINE",
                    "fillColor": {"rgba": [248, 250, 252, 235]},
                    "outlineColor": {"rgba": [15, 23, 42, 210]},
                    "outlineWidth": 2,
                    "pixelOffset": {"cartesian2": [0, -20]},
                },
                "properties": {
                    "kind": "platform",
                    "platform": placement.platform,
                    "side": placement.side,
                    "domain": "space",
                    "role": placement.role,
                    "model": placement.model,
                    "icon_category": "satellite",
                    "orbit_alt_km": platform.orbit_alt_km,
                    "orbit_incl_deg": platform.orbit_incl_deg,
                    **(
                        {"destroyed_at_sec": destroyed[placement.name]}
                        if destroyed and placement.name in destroyed
                        else {}
                    ),
                },
            }
        )
        # 卫星与地面平台同一套近景规则：拉近看星体，拉远看卫星军标
        model_entry = model_for_category("satellite") if include_models else None
        if model_entry is not None:
            model_uri, model_scale = model_entry
            packets[-1]["model"] = {
                "gltf": model_uri,
                "scale": model_scale,
                "distanceDisplayCondition": {
                    "lowerBound": 0.0,
                    "upperBound": MODEL_NEAR_M,
                },
            }
            packets[-1]["billboard"]["distanceDisplayCondition"] = {
                "lowerBound": MODEL_NEAR_M,
                "upperBound": 1.0e308,
            }
            packets[-1]["properties"]["model_uri"] = model_uri
    return packets


def _envelope_packets(
    laydown: Laydown,
    layout: dict[str, InstancePlacement],
    duration: float,
) -> list[dict]:
    """探测与火力包线：地面/海面用圆盘，空中平台用球体。"""
    packets: list[dict] = []
    for platform in laydown.platforms:
        names = instance_names(platform)
        placement = layout.get(names[0])
        if placement is None:
            continue
        entries: list[tuple[str, float, str]] = []
        radar = radar_range_km(platform)
        if radar:
            entries.append(("radar", radar, "探测"))
        weapon = weapon_range_km(platform)
        if weapon:
            entries.append(("weapon", weapon, "火力"))
        for kind, range_km, label in entries:
            radius_m = range_km * 1000.0
            base = {
                "id": f"env-{kind}-{platform.name}",
                "name": f"{platform.name} {label}圈 {range_km:g} km",
                "availability": _availability(0.0, duration),
                "position": _static_position(
                    placement.lon,
                    placement.lat,
                    0.0 if platform.domain in {"ground", "surface"} else placement.alt_m,
                ),
                "properties": {
                    "kind": f"envelope-{kind}",
                    "platform": platform.name,
                    "range_km": range_km,
                },
            }
            fill = side_rgba(platform.side, ENVELOPE_FILL_ALPHA)
            line = side_rgba(platform.side, ENVELOPE_LINE_ALPHA)
            if platform.domain in {"ground", "surface"}:
                base["ellipse"] = {
                    "semiMajorAxis": radius_m,
                    "semiMinorAxis": radius_m,
                    "height": 0.0,
                    "material": {"solidColor": {"color": {"rgba": fill}}},
                    "outline": True,
                    "outlineColor": {"rgba": line},
                    "outlineWidth": 1,
                }
            else:
                base["ellipsoid"] = {
                    "radii": {"cartesian": [radius_m, radius_m, radius_m]},
                    "material": {
                        "solidColor": {
                            "color": {"rgba": side_rgba(platform.side, ENVELOPE_FILL_ALPHA)}
                        }
                    },
                    "outline": True,
                    "outlineColor": {"rgba": line},
                    "outlineWidth": 1,
                }
            packets.append(base)
    return packets


def _area_packets(laydown: Laydown, duration: float) -> list[dict]:
    """任务区/巡逻区/禁飞区：圆形从圆心与半径重建，多边形逐点绘制。"""
    packets: list[dict] = []
    for area in laydown.areas:
        geometry = area.geometry
        base = {
            "id": f"area-{area.name}",
            "name": area.name,
            "availability": _availability(0.0, duration),
            "properties": {
                "kind": "area",
                "area_kind": area.kind,
                "source": area.source,
            },
        }
        color = {"red": [239, 68, 68], "blue": [59, 130, 246]}.get(
            "red" if area.kind == "no_fly" else "blue"
        )
        material = {"solidColor": {"color": {"rgba": [*color, 46]}}}
        outline = {"rgba": [*color, 170]}
        if geometry.shape == "circle":
            base["position"] = _static_position(geometry.center.lon, geometry.center.lat, 0.0)
            base["ellipse"] = {
                "semiMajorAxis": geometry.radius_km * 1000.0,
                "semiMinorAxis": geometry.radius_km * 1000.0,
                "height": 0.0,
                "material": material,
                "outline": True,
                "outlineColor": outline,
                "outlineWidth": 2,
            }
        else:
            base["polygon"] = {
                "positions": {
                    "cartographicDegrees": [
                        value
                        for point in geometry.points
                        for value in (point.lon, point.lat, 0.0)
                    ]
                },
                "material": material,
                "outline": True,
                "outlineColor": outline,
                "outlineWidth": 2,
                "height": 0.0,
            }
        base["label"] = {
            "text": f"{area.name}（{area.kind}）",
            "font": "12px 'Segoe UI', 'Microsoft YaHei', sans-serif",
            "style": "FILL_AND_OUTLINE",
            "fillColor": {"rgba": [241, 245, 249, 230]},
            "outlineColor": {"rgba": [15, 23, 42, 210]},
            "outlineWidth": 2,
        }
        packets.append(base)
    return packets


def _anchor_position(
    name: str,
    layout: dict[str, InstancePlacement],
) -> tuple[float, float, float] | None:
    """名称 → 坐标；先按实例名找，再按平台名找首个实例。"""
    placement = layout.get(name)
    if placement is not None:
        return placement.lon, placement.lat, placement.alt_m
    for item in layout.values():
        if item.platform == name:
            return item.lon, item.lat, item.alt_m
    return None


def _side_of(name: str, layout: dict[str, InstancePlacement]) -> str:
    """名称 → 阵营；实例名与平台名都认，取不到返回空串。"""
    placement = layout.get(name)
    if placement is not None:
        return placement.side
    for item in layout.values():
        if item.platform == name:
            return item.side
    return ""


def _topology_packets(
    laydown: Laydown,
    layout: dict[str, InstancePlacement],
    duration: float,
) -> list[dict]:
    """编组与指挥链连线：指挥链实线，数据链与编队虚线。"""
    packets: list[dict] = []

    def add_line(
        entity_id: str,
        name: str,
        anchors: list[str],
        color_rgba: list[int],
        *,
        dashed: bool,
        width: int,
    ) -> None:
        points = [
            _anchor_position(anchor, layout) for anchor in anchors
        ]
        if len(points) < 2 or any(point is None for point in points):
            return
        material = (
            {"polylineDash": {"color": {"rgba": color_rgba}}}
            if dashed
            else {"solidColor": {"color": {"rgba": color_rgba}}}
        )
        packets.append(
            {
                "id": entity_id,
                "name": name,
                "availability": _availability(0.0, duration),
                "polyline": {
                    "positions": {
                        "cartographicDegrees": [
                            value
                            for point in points
                            for value in (point[0], point[1], point[2])
                        ]
                    },
                    "material": material,
                    "width": width,
                    "arcType": "GEODESIC",
                },
                "properties": {"kind": "topology"},
            }
        )

    for network in laydown.networks:
        hub = network.commander or network.members[0]
        side = _side_of(hub, layout)
        chain = network.kind == "command_chain"
        for index, member in enumerate(network.members):
            if member == hub:
                continue
            add_line(
                f"net-{network.name}-{index}",
                f"{network.name}: {hub} → {member}",
                [hub, member],
                side_rgba(side, 210 if chain else 150),
                dashed=not chain,
                width=2 if chain else 1,
            )
    for group in laydown.groups:
        leader = group.leader or group.members[0]
        side = _side_of(leader, layout)
        for index, member in enumerate(group.members):
            if member == leader:
                continue
            add_line(
                f"group-{group.name}-{index}",
                f"{group.name}: {leader} · {member}",
                [leader, member],
                side_rgba(side, 120),
                dashed=True,
                width=1,
            )
    return packets


def _payload_of(item: dict) -> dict:
    """取事件负载：路由层给的是 `payload`，测试与旧数据可能用 `payload_json`。"""
    for key in ("payload", "payload_json"):
        value = item.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _placement_by_name(
    name: str,
    layout: dict[str, InstancePlacement],
) -> InstancePlacement | None:
    """名称 → 实例落位；按平台声明名给时取首个实例（与 `_anchor_position` 同口径）。"""
    if not name:
        return None
    placement = layout.get(name)
    if placement is not None:
        return placement
    for item in layout.values():
        if item.platform == name:
            return item
    return None


def _position_at(
    placement: InstancePlacement,
    moment: float,
) -> tuple[float, float, float]:
    """平台在 `moment` 时刻的位置 `(lon, lat, alt)`，沿已解算航路插值。

    事件发生在飞行途中时用初始落位画线会明显错位（长航路场景偏差可达
    数十公里），因此端点一律按事件时刻取位；时刻早于入场时钳制到首点，
    晚于末点时钳制到末点，不外推编造位置。
    """
    if len(placement.route) <= 1:
        return placement.lon, placement.lat, placement.alt_m
    samples = route_timeline(placement.route, placement.create_sec)
    if moment <= samples[0][0]:
        point = samples[0][1]
        return point.lon, point.lat, point.alt_m
    for (t0, a), (t1, b) in zip(samples, samples[1:]):
        if t0 <= moment <= t1:
            fraction = 0.0 if t1 <= t0 else (moment - t0) / (t1 - t0)
            return (
                a.lon + (b.lon - a.lon) * fraction,
                a.lat + (b.lat - a.lat) * fraction,
                a.alt_m + (b.alt_m - a.alt_m) * fraction,
            )
    point = samples[-1][1]
    return point.lon, point.lat, point.alt_m


def _position_at_name(
    name: str,
    layout: dict[str, InstancePlacement],
    moment: float,
) -> tuple[float, float, float] | None:
    """按名称取事件时刻的位置；平台不存在时返回 None，由调用方决定回退。"""
    placement = _placement_by_name(name, layout)
    if placement is None:
        return None
    return _position_at(placement, moment)


def _arc_points(
    start: tuple[float, float, float],
    end: tuple[float, float, float],
    count: int = TRAJECTORY_SAMPLES,
) -> list[float]:
    """两点之间的球面插值弧线（`[lon, lat, alt, ...]`），高度线性插值。

    弹道只知道起点（发射）与终点（命中/脱靶）两个真实时刻，中间路径是
    展示性插值而不是仿真真值，因此不叠加任何人为抬升；两点重合或近乎
    同点时退回到端点本身，避免除零。
    """
    lat1, lon1 = math.radians(start[1]), math.radians(start[0])
    lat2, lon2 = math.radians(end[1]), math.radians(end[0])
    a = (math.cos(lat1) * math.cos(lon1), math.cos(lat1) * math.sin(lon1), math.sin(lat1))
    b = (math.cos(lat2) * math.cos(lon2), math.cos(lat2) * math.sin(lon2), math.sin(lat2))
    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))
    omega = math.acos(dot)
    values: list[float] = []
    steps = max(2, count)
    for index in range(steps):
        fraction = index / (steps - 1)
        if omega < 1e-9:
            lon = start[0] + (end[0] - start[0]) * fraction
            lat = start[1] + (end[1] - start[1]) * fraction
        else:
            sin_omega = math.sin(omega)
            wa = math.sin((1.0 - fraction) * omega) / sin_omega
            wb = math.sin(fraction * omega) / sin_omega
            x = wa * a[0] + wb * b[0]
            y = wa * a[1] + wb * b[1]
            z = wa * a[2] + wb * b[2]
            lat = math.degrees(math.asin(max(-1.0, min(1.0, z))))
            lon = math.degrees(math.atan2(y, x))
        alt = start[2] + (end[2] - start[2]) * fraction
        values.extend([lon, lat, alt])
    return values


def _destroyed_map(
    events: Sequence[dict],
    layout: dict[str, InstancePlacement],
) -> dict[str, float]:
    """KILL 事件 → 「实例名 → 首次被毁时刻」，供平台包写 `destroyed_at_sec`。"""
    result: dict[str, float] = {}
    ordered = sorted(
        (item for item in events if isinstance(item, dict)),
        key=lambda item: float(item.get("sim_time_sec") or 0.0),
    )
    for item in ordered:
        if str(item.get("event_type") or "") != "KILL":
            continue
        placement = _placement_by_name(str(item.get("target") or ""), layout)
        if placement is not None and placement.name not in result:
            result[placement.name] = float(item.get("sim_time_sec") or 0.0)
    return result


def _event_packets(
    events: Sequence[dict],
    layout: dict[str, InstancePlacement],
    duration: float,
    max_events: int,
) -> list[dict]:
    """事件动画：波束、弹道、BM 链路、命中标记与毁伤状态切换。

    只渲染有空间含义的事件：既没有目标、也没有自带坐标的（例如无收方的
    通信广播）留在数据库里供列表查看，不占三维实体配额。端点一律取事件
    时刻的平台位置；FIRE 与其后的 HIT/MISS/KILL 配成一条完整弹道，中间
    路径是球面插值（见 `_arc_points`），不是仿真轨迹真值。
    """
    usable = [
        item
        for item in events
        if isinstance(item, dict) and _is_spatial_event(item)
    ]
    ordered = sorted(
        usable,
        key=lambda item: float(item.get("sim_time_sec") or 0.0),
    )[: max(0, max_events)]
    # 发射轨迹要和终端事件配对；同一发弹的命中/脱靶/毁伤只能被一发 FIRE 占用
    terminals = [
        item
        for item in ordered
        if str(item.get("event_type") or "") in {"HIT", "MISS", "KILL"}
    ]
    used_terminals: set[int] = set()
    packets: list[dict] = []

    def line_packet(
        packet_id: str,
        name: str,
        begin: float,
        finish: float,
        first: tuple[float, float, float],
        second: tuple[float, float, float],
        color: list[int],
        width: int,
        properties: dict,
        *,
        dashed: bool = False,
        positions: list[float] | None = None,
    ) -> dict:
        """一条事件连线包：positions 给定时画多点弧线，否则画两点直线。"""
        coords = positions if positions is not None else [
            first[0], first[1], first[2], second[0], second[1], second[2],
        ]
        material = (
            {"polylineDash": {"color": {"rgba": color}}}
            if dashed
            else {"polylineGlow": {"color": {"rgba": color}, "glowPower": 0.25}}
        )
        return {
            "id": packet_id,
            "name": name,
            "availability": _availability(begin, min(duration, finish)),
            "polyline": {
                "positions": {"cartographicDegrees": coords},
                "material": material,
                "width": width,
                "arcType": "GEODESIC",
            },
            "properties": properties,
        }

    def marker_packet(
        packet_id: str,
        name: str,
        begin: float,
        finish: float,
        point: tuple[float, float, float],
        color: list[int],
        label: str,
        properties: dict,
        *,
        pixel_size: int = 10,
    ) -> dict:
        """一个事件点标记包：命中/锁定/毁伤残骸共用同一形态。"""
        return {
            "id": packet_id,
            "name": name,
            "availability": _availability(begin, min(duration, finish)),
            "position": _static_position(point[0], point[1], point[2]),
            "point": {
                "pixelSize": pixel_size,
                "color": {"rgba": color},
                "outlineColor": {"rgba": [15, 23, 42, 220]},
                "outlineWidth": 2,
            },
            "label": {
                "text": label,
                "font": "12px 'Segoe UI', 'Microsoft YaHei', sans-serif",
                "style": "FILL_AND_OUTLINE",
                "fillColor": {"rgba": color},
                "outlineColor": {"rgba": [15, 23, 42, 220]},
                "outlineWidth": 2,
                "pixelOffset": {"cartesian2": [0, -22]},
            },
            "properties": properties,
        }
    for index, item in enumerate(ordered):
        event_type = str(item.get("event_type") or "")
        moment = float(item.get("sim_time_sec") or 0.0)
        if event_type in {"HIT", "MISS", "KILL"}:
            # 目标位置按事件时刻取（目标可能已离开初始落位）；找不到平台时
            # 才回退到事件自带坐标，坐标也没有才放弃这一条
            point = _position_at_name(str(item.get("target") or ""), layout, moment)
            if point is None:
                point = _event_point(item)
            if point is None:
                continue
            lon, lat, alt = point
            color = event_rgba(event_type, 255)
            packets.append(
                {
                    "id": f"evt-{index}-{event_type.lower()}",
                    "name": f"{event_type} {item.get('actor', '')} → {item.get('target', '')}",
                    "availability": _availability(
                        moment, min(duration, moment + MARK_WINDOW_SEC)
                    ),
                    "position": _static_position(lon, lat, alt or 0.0),
                    "point": {
                        "pixelSize": 12,
                        "color": {"rgba": color},
                        "outlineColor": {"rgba": [15, 23, 42, 220]},
                        "outlineWidth": 2,
                    },
                    "label": {
                        "text": "毁伤" if event_type == "KILL" else (
                            "命中" if event_type == "HIT" else "脱靶"
                        ),
                        "font": "12px 'Segoe UI', 'Microsoft YaHei', sans-serif",
                        "style": "FILL_AND_OUTLINE",
                        "fillColor": {"rgba": color},
                        "outlineColor": {"rgba": [15, 23, 42, 220]},
                        "outlineWidth": 2,
                        "pixelOffset": {"cartesian2": [0, -22]},
                    },
                    "properties": {
                        "kind": "event",
                        "event_type": event_type,
                        "actor": item.get("actor", ""),
                        "target": item.get("target", ""),
                        "sim_time_sec": moment,
                        "subkind": "marker",
                    },
                }
            )
            if event_type == "KILL":
                # 毁伤状态切换：残骸标记持续到场景结束，平台实体由前端在
                # destroyed_at_sec 后隐藏（见 web 的 applyDestroyed）
                packets.append(
                    marker_packet(
                        f"evt-{index}-kill-wreck",
                        f"残骸 {item.get('target', '')}",
                        moment,
                        duration,
                        (lon, lat, alt or 0.0),
                        [148, 163, 184, 255],
                        f"✕ 损毁 {item.get('target', '')}",
                        {
                            "kind": "event",
                            "event_type": event_type,
                            "actor": item.get("actor", ""),
                            "target": item.get("target", ""),
                            "sim_time_sec": moment,
                            "subkind": "wreck",
                            "destroyed_at_sec": moment,
                        },
                        pixel_size=11,
                    )
                )
            continue
        payload = _payload_of(item)
        actor_name = str(item.get("actor") or "")
        target_name = str(item.get("target") or "")
        start = _position_at_name(actor_name, layout, moment) or _event_point(item)
        color = event_rgba(event_type, 220)
        base = {
            "kind": "event",
            "event_type": event_type,
            "actor": item.get("actor", ""),
            "target": item.get("target", ""),
            "sim_time_sec": moment,
        }
        name = f"{event_type} {item.get('actor', '')} → {item.get('target', '')}"

        if event_type == "FIRE":
            # 配对规则：同发射方、同目标、时刻不早于发射的第一条终端事件；
            # 两边都带交战编号时必须一致（间瞄齐射靠编号区分是哪一发）
            terminal_moment: float | None = None
            for candidate in terminals:
                if id(candidate) in used_terminals:
                    continue
                if str(candidate.get("actor") or "") != actor_name:
                    continue
                if str(candidate.get("target") or "") != target_name:
                    continue
                candidate_moment = float(candidate.get("sim_time_sec") or 0.0)
                if candidate_moment < moment:
                    continue
                engagement = payload.get("engagement")
                candidate_engagement = _payload_of(candidate).get("engagement")
                if (
                    engagement is not None
                    and candidate_engagement is not None
                    and engagement != candidate_engagement
                ):
                    continue
                used_terminals.add(id(candidate))
                terminal_moment = candidate_moment
                break
            end_moment = terminal_moment if terminal_moment is not None else moment
            end = _position_at_name(target_name, layout, end_moment)
            if start is None or end is None:
                continue
            if terminal_moment is None:
                # 配不到终端事件：保留旧口径的瞬时发射连线，不编造飞行时长
                packets.append(line_packet(
                    f"evt-{index}-fire", name, moment, moment + LINE_WINDOW_SEC,
                    start, end, color, 3, {**base, "subkind": "line"},
                ))
                continue
            finish = min(duration, terminal_moment)
            packets.append(line_packet(
                f"evt-{index}-fire-traj", f"弹道 {name}", moment, finish,
                start, end, color, 3,
                {**base, "subkind": "trajectory",
                 "engagement": payload.get("engagement")},
                positions=_arc_points(start, end),
            ))
            weapon = str(payload.get("weapon") or "弹道")
            packets.append({
                "id": f"evt-{index}-fire-msl",
                "name": f"弹 {weapon} {actor_name} → {target_name}",
                "availability": _availability(moment, finish),
                "position": {"cartographicDegrees": [
                    _iso(moment), start[0], start[1], start[2],
                    _iso(terminal_moment), end[0], end[1], end[2],
                ]},
                "point": {
                    "pixelSize": 8,
                    "color": {"rgba": color},
                    "outlineColor": {"rgba": [15, 23, 42, 220]},
                    "outlineWidth": 2,
                },
                "label": {
                    "text": weapon,
                    "font": "11px 'Segoe UI', 'Microsoft YaHei', sans-serif",
                    "style": "FILL_AND_OUTLINE",
                    "fillColor": {"rgba": color},
                    "outlineColor": {"rgba": [15, 23, 42, 220]},
                    "outlineWidth": 2,
                    "pixelOffset": {"cartesian2": [0, -18]},
                },
                "properties": {
                    **base, "subkind": "missile",
                    "weapon": payload.get("weapon", ""),
                    "engagement": payload.get("engagement"),
                },
            })
            continue

        if event_type == "BM_ASSIGNMENT":
            # 分配链是两段的：指配节点 → 射手 → 目标。只画指配→目标会把
            # 承担射击的平台藏起来，IADS 回放时看不出是谁在打
            assigned = str(payload.get("assigned") or "")
            mid = _position_at_name(assigned, layout, moment) if assigned else None
            end = _position_at_name(target_name, layout, moment)
            drawn = False
            if start is not None and mid is not None:
                packets.append(line_packet(
                    f"evt-{index}-bm-assign", f"BM指配 {actor_name} → {assigned}",
                    moment, moment + BM_WINDOW_SEC, start, mid, color, 2,
                    {**base, "subkind": "bm-assign", "assigned": assigned},
                    dashed=True,
                ))
                drawn = True
            if mid is not None and end is not None:
                packets.append(line_packet(
                    f"evt-{index}-bm-engage", f"BM交战 {assigned} → {target_name}",
                    moment, moment + BM_WINDOW_SEC, mid, end, color, 2,
                    {**base, "subkind": "bm-engage", "assigned": assigned},
                ))
                drawn = True
            if not drawn and start is not None and end is not None:
                packets.append(line_packet(
                    f"evt-{index}-bm-assignment", name, moment,
                    moment + BM_WINDOW_SEC, start, end, color, 2,
                    {**base, "subkind": "line"},
                ))
            continue

        end = _position_at_name(target_name, layout, moment)
        if start is None or end is None:
            continue
        if event_type in {"DETECTION", "JAMMING"}:
            # 波束 = 发射方到目标的连线，锁定/压制标记落在目标当前位置；
            # 干扰线加粗只是同色系内的视觉区分，不改变事件口径
            packets.append(line_packet(
                f"evt-{index}-{event_type.lower()}", name, moment,
                moment + LINE_WINDOW_SEC, start, end, color,
                4 if event_type == "JAMMING" else 2,
                {**base, "subkind": "beam"},
            ))
            packets.append(marker_packet(
                f"evt-{index}-{event_type.lower()}-lock",
                f"{'锁定' if event_type == 'DETECTION' else '压制'} {target_name}",
                moment, moment + LINE_WINDOW_SEC, end, color,
                "锁定" if event_type == "DETECTION" else "压制",
                {
                    **base, "subkind": "lock",
                    **(
                        {"js_db": payload.get("js_db")}
                        if event_type == "JAMMING" and payload.get("js_db") is not None
                        else {}
                    ),
                },
                pixel_size=9,
            ))
            continue
        packets.append(line_packet(
            f"evt-{index}-{event_type.lower()}", name, moment,
            moment + LINE_WINDOW_SEC, start, end, color, 2,
            {**base, "subkind": "line"},
        ))
    return packets


def _is_spatial_event(item: dict) -> bool:
    """事件是否有空间含义：有目标，或自带有效坐标。"""
    if str(item.get("target") or ""):
        return True
    return item.get("lat") is not None and item.get("lon") is not None


def _event_point(item: dict) -> tuple[float, float, float] | None:
    """事件自带坐标（数据库已归一化），缺任一分量视为无效。"""
    lat = item.get("lat")
    lon = item.get("lon")
    if lat is None or lon is None:
        return None
    return float(lon), float(lat), float(item.get("alt_m") or 0.0)
