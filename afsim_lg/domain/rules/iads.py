"""IADS 单链归一化：把显式五节点事实落成平台、指挥组和拦截任务。"""

import math

from afsim_lg.domain.requirement.model import RequirementSpec
from afsim_lg.domain.rules.quantities import (
    _missile_quantity_from_spec,
    _side_quantities_from_spec,
)
from afsim_lg.domain.rules.timing import DEFAULT_WAVE_INTERVAL_SEC, _pad_gaps
from afsim_lg.laydown.roles import IADS_ROLES, role_by_key, role_by_name
from afsim_lg.laydown.schema import (
    GroupSpec,
    IadsBattalionSpec,
    IadsChainSpec,
    Laydown,
    MissionSpec,
    NetworkSpec,
    PlatformSpec,
    Waypoint,
    platform_instance_names,
)

_EARTH_RADIUS_KM = 6371.0088
_TARGET_ALT_M = 10668.0
# 官方 IFF 探针的中立对照绿方 UCAV 用 34000 ft；生产再加南向偏移，
# 避免与敌方靶机同点起飞被「初始间距」判重叠
_NEUTRAL_ALT_M = 10363.2
_NEUTRAL_LAT_OFFSET_DEG = -0.15
_TARGET_SPEED_KTS = 460.0
_TARGET_LEG_KM = 400.0
# 多目标未写间距时的横向间隔：沿用 P0 Case 2 的 20 km 不重叠布势
_MULTI_TARGET_SPACING_KM = 20.0
# 官方 UCAV BM 的高度带只匹配 high（30000–100000 ft）且速度带只匹配 med（250–600 kts）
_UCAV_BM_MIN_ALT_M = 9144.0
_UCAV_BM_SPEED_MIN_KTS = 250.0
_UCAV_BM_SPEED_MAX_KTS = 600.0
# P3-2 双防空营：中心南北 ±0.4°（约 89 km）、各营 1 架目标 150 km 外来袭、每发射器 8 枚（P0 Case3b）
_DUAL_BATTALION_LAT_OFFSET_DEG = 0.4
_DUAL_TARGET_DISTANCE_KM = 150.0
_DUAL_SAM_QUANTITY = 8


def _bm_target_kind(target_role: str, alt_m: float, speed_kts: float) -> str:
    """低空或速度带外目标改走 any 宽带 BM，避免 UCAV 高度带静默无分配。"""
    if target_role != "uav":
        return "any"
    if alt_m < _UCAV_BM_MIN_ALT_M:
        return "any"
    if not (_UCAV_BM_SPEED_MIN_KTS <= speed_kts < _UCAV_BM_SPEED_MAX_KTS):
        return "any"
    return "ucav"


def _destination(lat: float, lon: float, bearing_deg: float, distance_km: float) -> tuple[float, float]:
    """按球面公式求目标点，避免规则层依赖渲染层。"""
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    bearing = math.radians(bearing_deg)
    angular = distance_km / _EARTH_RADIUS_KM
    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular)
        + math.cos(lat1) * math.sin(angular) * math.cos(bearing)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(angular) * math.cos(lat1),
        math.cos(angular) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2)


def _unique_name(laydown: Laydown, base: str) -> str:
    names = {platform.name for platform in laydown.platforms}
    if base not in names:
        return base
    index = 2
    while f"{base}_{index}" in names:
        index += 1
    return f"{base}_{index}"


def _chain_point(laydown: Laydown, spec: RequirementSpec, side: str) -> tuple[float, float]:
    for fact in spec.positions:
        if fact.side == side and (fact.role_key in IADS_ROLES or fact.role_key is None):
            return fact.lat, fact.lon
    for platform in laydown.platforms:
        if platform.side == side and platform.role in IADS_ROLES and platform.route:
            return platform.route[0].lat, platform.route[0].lon
    for platform in laydown.of_side(side):
        if platform.route:
            return platform.route[0].lat, platform.route[0].lon
    return 34.0, 119.0


def _reset_ground_platform(
    platform: PlatformSpec,
    role_key: str,
    side: str,
    point: tuple[float, float],
) -> PlatformSpec:
    """把平台复位成确定性 IADS 地面节点（双营拆分/幂等共用）。"""
    role = role_by_key(role_key)
    if role is None:
        raise ValueError(f"未知 IADS 角色：{role_key}")
    platform.side = side
    platform.role = role_key
    platform.domain = "ground"
    platform.count = 1
    platform.route = [Waypoint(lat=point[0], lon=point[1], alt_m=0.0)]
    platform.equipment = list(role.equipment)
    platform.heading_deg = None
    platform.relative = None
    platform.member_roles = []
    platform.altitude_profile = None
    platform.spacing_km = 1.0
    platform.spacing_bearing_deg = 90.0
    platform.weapon_quantity = 4 if role_key == "sam_launcher" else 2
    platform.magazine_depth = 2
    platform.reload_increment = None
    platform.wave_count = 1
    platform.wave_interval_sec = 0.0
    platform.wave_intervals = []
    platform.wave_start_sec = 0.0
    return platform


def _select_dual_candidates(
    laydown: Laydown, role_key: str, side: str, base_name: str
) -> tuple[PlatformSpec | None, PlatformSpec | None, list[PlatformSpec]]:
    """为双营选择主营/第二营候选平台，并返回需剔除的多余同角色平台。"""
    candidates = [
        platform
        for platform in laydown.platforms
        if platform.side == side and platform.role == role_key
    ]
    if not candidates:
        return None, None, []
    primary = next(
        (platform for platform in candidates if platform.name == base_name),
        None,
    )
    if primary is None:
        primary = next(
            (platform for platform in candidates if not platform.name.endswith("_2")),
            candidates[0],
        )
    secondary_name = f"{base_name}_2"
    secondary = next(
        (
            platform
            for platform in candidates
            if platform is not primary and platform.name == secondary_name
        ),
        None,
    )
    if secondary is None:
        secondary = next(
            (
                platform
                for platform in candidates
                if platform is not primary
                and platform.name != base_name
            ),
            None,
        )
    extras = [
        platform for platform in candidates if platform not in (primary, secondary)
    ]
    return primary, secondary, extras


def _ensure_dual_ground_platforms(
    laydown: Laydown,
    role_key: str,
    side: str,
    primary_point: tuple[float, float],
    secondary_point: tuple[float, float],
    *,
    extra_names: set[str],
) -> tuple[PlatformSpec, PlatformSpec]:
    """把 count=2 的模型声明确定性拆成主营原名 + 第二营 `_2` 两个 count=1 平台。"""
    base_name = f"{side}_{role_key}"
    primary_existing, secondary_existing, extras = _select_dual_candidates(
        laydown, role_key, side, base_name
    )
    extra_names.update(platform.name for platform in extras)
    if extras:
        extra_ids = {id(platform) for platform in extras}
        laydown.platforms[:] = [
            platform for platform in laydown.platforms if id(platform) not in extra_ids
        ]
    if primary_existing is None:
        primary = PlatformSpec(
            name=base_name,
            side=side,
            role=role_key,
            domain="ground",
            count=1,
            route=[Waypoint(lat=primary_point[0], lon=primary_point[1], alt_m=0.0)],
        )
        laydown.platforms.append(primary)
    else:
        primary = primary_existing
        primary.name = base_name
    _reset_ground_platform(primary, role_key, side, primary_point)
    secondary_name = f"{base_name}_2"
    if secondary_existing is None:
        secondary = PlatformSpec(
            name=secondary_name,
            side=side,
            role=role_key,
            domain="ground",
            count=1,
            route=[Waypoint(lat=secondary_point[0], lon=secondary_point[1], alt_m=0.0)],
        )
        laydown.platforms.append(secondary)
    else:
        secondary = secondary_existing
        secondary.name = secondary_name
    _reset_ground_platform(secondary, role_key, side, secondary_point)
    return primary, secondary


def _reset_air_target_platform(
    platform: PlatformSpec,
    side: str,
    point: tuple[float, float],
    *,
    alt_m: float,
    start_bearing_deg: float,
    start_distance_km: float,
    speed_kts: float,
    role_key: str,
    model_key: str | None,
) -> PlatformSpec:
    """把靶机平台复位成单实例、独立航路的确定性目标。"""
    platform.side = side
    platform.domain = "air"
    platform.role = role_key
    if model_key:
        platform.model = model_key
    platform.count = 1
    platform.equipment = []
    platform.spacing_km = 0.0
    platform.spacing_bearing_deg = (
        0.0 if start_bearing_deg == 90.0 else (start_bearing_deg + 90.0) % 360.0
    )
    platform.heading_deg = None
    platform.relative = None
    platform.member_roles = []
    platform.altitude_profile = None
    platform.weapon_quantity = 2
    platform.magazine_depth = 2
    platform.reload_increment = None
    platform.wave_count = 1
    platform.wave_interval_sec = 0.0
    platform.wave_intervals = []
    platform.wave_start_sec = 0.0
    entry = _destination(
        point[0], point[1], start_bearing_deg, start_distance_km
    )
    exit_point = _destination(
        point[0],
        point[1],
        (start_bearing_deg + 180.0) % 360.0,
        max(_TARGET_LEG_KM, start_distance_km),
    )
    platform.route = [
        Waypoint(
            lat=entry[0], lon=entry[1], alt_m=alt_m, speed_kts=speed_kts
        ),
        Waypoint(
            lat=exit_point[0],
            lon=exit_point[1],
            alt_m=alt_m,
            speed_kts=speed_kts,
        ),
    ]
    return platform


def _ensure_dual_target_platforms(
    laydown: Laydown,
    side: str,
    *,
    north_point: tuple[float, float],
    south_point: tuple[float, float],
    alt_m: float,
    distance_km: float,
    speed_kts: float,
    role_key: str,
    model_key: str | None,
    extra_names: set[str],
) -> tuple[PlatformSpec, PlatformSpec]:
    """为双营创建/复位两个 count=1 目标：北营目标自正北、南营目标自正南来袭。"""
    def _role_of(platform: PlatformSpec) -> str | None:
        role_obj = role_by_key(platform.role) or role_by_name(platform.name)
        return role_obj.key if role_obj is not None else platform.role

    candidates = [
        platform
        for platform in laydown.platforms
        if platform.side == side and _role_of(platform) == role_key
    ]
    base_name = f"{side}_ucav" if role_key == "uav" else f"{side}_{role_key}"
    primary_existing = next(
        (platform for platform in candidates if not platform.name.endswith("_2")),
        candidates[0] if candidates else None,
    )
    if primary_existing is not None:
        base_name = primary_existing.name
    secondary_name = f"{base_name}_2"
    secondary_existing = next(
        (
            platform
            for platform in candidates
            if platform is not primary_existing
            and platform.name == secondary_name
        ),
        None,
    )
    if secondary_existing is None:
        secondary_existing = next(
            (
                platform
                for platform in candidates
                if platform is not primary_existing
            ),
            None,
        )
    extras = [
        platform
        for platform in candidates
        if platform not in (primary_existing, secondary_existing)
    ]
    extra_names.update(platform.name for platform in extras)
    if extras:
        extra_ids = {id(platform) for platform in extras}
        laydown.platforms[:] = [
            platform for platform in laydown.platforms if id(platform) not in extra_ids
        ]
    if primary_existing is None:
        primary = PlatformSpec(
            name=base_name,
            side=side,
            role=role_key,
            domain="air",
            count=1,
            model=model_key,
            equipment=[],
        )
        laydown.platforms.append(primary)
    else:
        primary = _reset_air_target_platform(
            primary_existing,
            side,
            north_point,
            alt_m=alt_m,
            start_bearing_deg=0.0,
            start_distance_km=distance_km,
            speed_kts=speed_kts,
            role_key=role_key,
            model_key=model_key,
        )
    if primary_existing is None:
        _reset_air_target_platform(
            primary,
            side,
            north_point,
            alt_m=alt_m,
            start_bearing_deg=0.0,
            start_distance_km=distance_km,
            speed_kts=speed_kts,
            role_key=role_key,
            model_key=model_key,
        )
    if secondary_existing is None:
        secondary = PlatformSpec(
            name=secondary_name,
            side=side,
            role=role_key,
            domain="air",
            count=1,
            model=model_key,
            equipment=[],
        )
        laydown.platforms.append(secondary)
    else:
        secondary = secondary_existing
        secondary.name = secondary_name
    _reset_air_target_platform(
        secondary,
        side,
        south_point,
        alt_m=alt_m,
        start_bearing_deg=180.0,
        start_distance_km=distance_km,
        speed_kts=speed_kts,
        role_key=role_key,
        model_key=model_key,
    )
    return primary, secondary


def _ensure_platform(
    laydown: Laydown,
    role_key: str,
    side: str,
    point: tuple[float, float],
) -> PlatformSpec:
    role = role_by_key(role_key)
    if role is None:
        raise ValueError(f"未知 IADS 角色：{role_key}")
    existing = next(
        (
            platform
            for platform in laydown.platforms
            if platform.side == side and platform.role == role_key
        ),
        None,
    )
    if existing is None:
        existing = PlatformSpec(
            name=_unique_name(laydown, f"{side}_{role_key}"),
            side=side,
            role=role_key,
            domain="ground",
            count=1,
            equipment=list(role.equipment),
            route=[Waypoint(lat=point[0], lon=point[1], alt_m=0.0)],
        )
        laydown.platforms.append(existing)
    else:
        existing.domain = "ground"
        existing.role = role_key
        existing.count = 1
        existing.route = [Waypoint(lat=point[0], lon=point[1], alt_m=0.0)]
        existing.equipment = list(role.equipment)
    existing.heading_deg = None
    existing.relative = None
    existing.member_roles = []
    existing.altitude_profile = None
    existing.weapon_quantity = 4 if role_key == "sam_launcher" else 2
    existing.magazine_depth = 2
    existing.reload_increment = None
    existing.wave_count = 1
    existing.wave_interval_sec = 0.0
    existing.wave_intervals = []
    existing.wave_start_sec = 0.0
    return existing


def _ensure_ucav(
    laydown: Laydown,
    side: str,
    point: tuple[float, float],
    alt_m: float,
    lat_offset_deg: float = 0.0,
    *,
    start_bearing_deg: float = 90.0,
    start_distance_km: float = _TARGET_LEG_KM,
    count: int = 1,
    wave_count: int = 1,
    wave_interval_sec: float = 0.0,
    wave_intervals: list[float] | None = None,
    wave_start_sec: float = 0.0,
    role_key: str = "uav",
    model_key: str | None = None,
    speed_kts: float = _TARGET_SPEED_KTS,
) -> PlatformSpec:
    """复用或创建固定靶路目标；敌方目标与中立对照共用同一模板。

    `role_key="uav"` 时命名({side}_ucav)与原 UCAV 路径逐字节一致；非 UCAV
    角色用 `{side}_{role}` 命名。靶标一律清空装备（仅保留型号签名），
    避免 fighter 挂 aam、awacs 挂 comm 等声明装备干扰单链验收（B-4）。
    """
    def _role_of(platform) -> str | None:
        role_obj = role_by_key(platform.role) or role_by_name(platform.name)
        return role_obj.key if role_obj is not None else platform.role

    target = next(
        (
            platform
            for platform in laydown.platforms
            if platform.side == side and _role_of(platform) == role_key
        ),
        None,
    )
    if target is None:
        target = PlatformSpec(
            name=_unique_name(
                laydown, f"{side}_ucav" if role_key == "uav" else f"{side}_{role_key}"
            ),
            side=side,
            role=role_key,
            domain="air",
            count=count,
            model=model_key,
            equipment=[],
        )
        laydown.platforms.append(target)
    else:
        target.domain = "air"
        target.role = role_key
        if model_key:
            target.model = model_key
        target.count = count
        target.equipment = []
    target.spacing_km = _MULTI_TARGET_SPACING_KM if count > 1 else 0.0
    target.spacing_bearing_deg = (
        0.0 if start_bearing_deg == 90.0 else (start_bearing_deg + 90.0) % 360.0
    )
    target.heading_deg = None
    target.relative = None
    target.member_roles = []
    target.altitude_profile = None
    target.weapon_quantity = 2
    target.magazine_depth = 2
    target.reload_increment = None
    target.wave_count = wave_count
    target.wave_interval_sec = wave_interval_sec
    target.wave_intervals = list(wave_intervals or [])
    target.wave_start_sec = wave_start_sec
    base_lat = point[0] + lat_offset_deg
    entry = _destination(base_lat, point[1], start_bearing_deg, start_distance_km)
    exit_bearing = (start_bearing_deg + 180.0) % 360.0
    exit_point = _destination(
        base_lat, point[1], exit_bearing, max(_TARGET_LEG_KM, start_distance_km)
    )
    target.route = [
        Waypoint(lat=entry[0], lon=entry[1], alt_m=alt_m, speed_kts=speed_kts),
        Waypoint(lat=exit_point[0], lon=exit_point[1], alt_m=alt_m, speed_kts=speed_kts),
    ]
    return target


def _ensure_target(
    laydown: Laydown,
    side: str,
    point: tuple[float, float],
    *,
    start_bearing_deg: float = 90.0,
    start_distance_km: float = _TARGET_LEG_KM,
    alt_m: float = _TARGET_ALT_M,
    speed_kts: float = _TARGET_SPEED_KTS,
    count: int = 1,
    wave_count: int = 1,
    wave_interval_sec: float = 0.0,
    wave_intervals: list[float] | None = None,
    wave_start_sec: float = 0.0,
    role_key: str = "uav",
    model_key: str | None = None,
) -> PlatformSpec:
    return _ensure_ucav(
        laydown,
        side,
        point,
        alt_m,
        start_bearing_deg=start_bearing_deg,
        start_distance_km=start_distance_km,
        count=count,
        wave_count=wave_count,
        wave_interval_sec=wave_interval_sec,
        wave_intervals=wave_intervals,
        wave_start_sec=wave_start_sec,
        role_key=role_key,
        model_key=model_key,
        speed_kts=speed_kts,
    )


def _target_model_key(spec: RequirementSpec, side: str, role_key: str) -> str | None:
    """同侧同角色单位事实的型号 key（靶标型号回填，如 B-1B）。"""
    for unit in spec.units:
        if unit.side == side and unit.role_key == role_key and unit.model_key:
            return unit.model_key
    return None


def _apply_dual_iads_chain(
    laydown: Laydown,
    spec: RequirementSpec,
    fact,
    point: tuple[float, float],
    *,
    stray_names: set[str] | None = None,
) -> None:
    """按 P0 Case3b 生成双防空营：上级 DELEGATE + 营级 BM COMMANDED（Shoot-1/any）。"""
    side = fact.side
    target_side = fact.target_side
    if side is None or target_side is None:
        return
    target_role = fact.target_role or "uav"
    target_distance_km = (
        fact.target_distance_km
        if fact.target_distance_km is not None
        else _DUAL_TARGET_DISTANCE_KM
    )
    target_alt_m = fact.target_alt_m if fact.target_alt_m is not None else _TARGET_ALT_M
    target_speed_kts = (
        fact.target_speed_kts if fact.target_speed_kts is not None else _TARGET_SPEED_KTS
    )
    extra_names: set[str] = set()
    center = point
    north_point = (center[0] + _DUAL_BATTALION_LAT_OFFSET_DEG, center[1])
    south_point = (center[0] - _DUAL_BATTALION_LAT_OFFSET_DEG, center[1])
    commander = _ensure_platform(laydown, "iads_cmdr", side, center)
    ew_radar = _ensure_platform(laydown, "ew_radar", side, center)
    battalion1, battalion2 = _ensure_dual_ground_platforms(
        laydown, "sam_battalion", side, north_point, south_point, extra_names=extra_names
    )
    tar1, tar2 = _ensure_dual_ground_platforms(
        laydown, "acq_radar", side, north_point, south_point, extra_names=extra_names
    )
    ttr1, ttr2 = _ensure_dual_ground_platforms(
        laydown, "ttr", side, north_point, south_point, extra_names=extra_names
    )
    launcher1, launcher2 = _ensure_dual_ground_platforms(
        laydown, "sam_launcher", side, north_point, south_point, extra_names=extra_names
    )
    model_key = _target_model_key(spec, target_side, target_role)
    target1, target2 = _ensure_dual_target_platforms(
        laydown,
        target_side,
        north_point=north_point,
        south_point=south_point,
        alt_m=target_alt_m,
        distance_km=target_distance_km,
        speed_kts=target_speed_kts,
        role_key=target_role,
        model_key=model_key,
        extra_names=extra_names,
    )
    explicit_qty = (
        _side_quantities_from_spec(spec).get(side)
        or _missile_quantity_from_spec(spec)
    )
    if explicit_qty is not None:
        quantity = max(1, int(explicit_qty))
    else:
        quantity = max(_DUAL_SAM_QUANTITY, 2 * 2)
    launcher1.weapon_quantity = quantity
    launcher2.weapon_quantity = quantity
    neutral = (
        _ensure_ucav(
            laydown,
            fact.neutral_side,
            center,
            _NEUTRAL_ALT_M,
            _NEUTRAL_LAT_OFFSET_DEG,
            role_key=fact.neutral_role or target_role,
            model_key=_target_model_key(spec, fact.neutral_side, fact.neutral_role or target_role),
        )
        if fact.neutral_side is not None
        else None
    )
    cleanup_names = {
        commander.name,
        ew_radar.name,
        battalion1.name,
        battalion2.name,
        tar1.name,
        tar2.name,
        ttr1.name,
        ttr2.name,
        launcher1.name,
        launcher2.name,
        target1.name,
        target2.name,
        *platform_instance_names(target1),
        *platform_instance_names(target2),
        *extra_names,
    }
    if neutral is not None:
        cleanup_names.update({neutral.name, *platform_instance_names(neutral)})
    if stray_names:
        cleanup_names.update(stray_names)
    laydown.auto_notes[:] = [
        note
        for note in laydown.auto_notes
        if "不需要交战" not in note
        and "交战但没给方位" not in note
        and not any(name in note for name in cleanup_names)
    ]
    group_names = {
        f"{side}_iads_c2",
        f"{side}_iads_battalion",
        f"{side}_iads_battalion_2",
    }
    network_names = {
        f"{side}_iads_c2_net",
        f"{side}_iads_battalion_net",
        f"{side}_iads_battalion_net_2",
    }
    mission_names = {f"{side}_iads_intercept"}
    valid_instances = {
        inst for platform in laydown.platforms for inst in platform_instance_names(platform)
    }
    laydown.groups = [
        item
        for item in laydown.groups
        if item.source != "derived"
        and set(item.members) <= valid_instances
    ]
    laydown.networks = [
        item
        for item in laydown.networks
        if item.source != "derived"
        and set(item.members) <= valid_instances
    ]
    laydown.missions = [
        item
        for item in laydown.missions
        if not (item.source == "derived" and item.name in mission_names)
    ]
    c2_members = [commander.name, ew_radar.name, battalion1.name, battalion2.name]
    laydown.groups += [
        GroupSpec(
            name=f"{side}_iads_c2",
            members=list(c2_members),
            leader=commander.name,
            formation="line",
            source="derived",
        ),
        GroupSpec(
            name=f"{side}_iads_battalion",
            members=[battalion1.name, tar1.name, ttr1.name, launcher1.name],
            leader=battalion1.name,
            formation="line",
            source="derived",
        ),
        GroupSpec(
            name=f"{side}_iads_battalion_2",
            members=[battalion2.name, tar2.name, ttr2.name, launcher2.name],
            leader=battalion2.name,
            formation="line",
            source="derived",
        ),
    ]
    laydown.networks += [
        NetworkSpec(
            name=f"{side}_iads_c2_net",
            members=list(c2_members),
            kind="command_chain",
            commander=commander.name,
            source="derived",
        ),
        NetworkSpec(
            name=f"{side}_iads_battalion_net",
            members=[battalion1.name, tar1.name, ttr1.name, launcher1.name],
            kind="command_chain",
            commander=battalion1.name,
            source="derived",
        ),
        NetworkSpec(
            name=f"{side}_iads_battalion_net_2",
            members=[battalion2.name, tar2.name, ttr2.name, launcher2.name],
            kind="command_chain",
            commander=battalion2.name,
            source="derived",
        ),
    ]
    laydown.missions.append(
        MissionSpec(
            name=f"{side}_iads_intercept",
            executors=[launcher1.name, launcher2.name],
            target=target1.name,
            iads=IadsChainSpec(
                commander=commander.name,
                battalion=battalion1.name,
                early_warning_radar=ew_radar.name,
                acquisition_radar=tar1.name,
                tracking_radar=ttr1.name,
                launcher=launcher1.name,
                target=target1.name,
                neutral_target=neutral.name if neutral is not None else None,
                iff=neutral is not None,
                weapon_quantity=quantity,
                target_bearing_deg=0.0,
                target_distance_km=target_distance_km,
                target_alt_m=target_alt_m,
                target_speed_kts=target_speed_kts,
                bm_target_kind="any",
                battalions=[
                    IadsBattalionSpec(
                        battalion=battalion2.name,
                        acquisition_radar=tar2.name,
                        tracking_radar=ttr2.name,
                        launcher=launcher2.name,
                        target=target2.name,
                        target_bearing_deg=180.0,
                        target_distance_km=target_distance_km,
                        target_alt_m=target_alt_m,
                        target_speed_kts=target_speed_kts,
                    )
                ],
            ),
            source="derived",
        )
    )
    laydown.auto_notes.append(
        "IADS P3-2：按官方双营委派模板生成 1 个上级指挥所、1 部预警雷达与 2 个防空营"
        "（每营 TAR/TTR/发射器 + 独立子网），上级 BM DELEGATE + 营级 BM COMMANDED（Shoot-1）"
    )
    if neutral is not None:
        laydown.auto_notes.append(
            f"IADS IFF：生成官方 iff_mapping，{fact.neutral_side} 方目标仅作中立负向对照"
        )
    laydown.link_behaviors_to_entities()


def _apply_iads_chain_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """在官方 P0 构型上生成单链或 P3-2 双防空营；不完整拓扑交给能力边界处理。"""
    if len(spec.iads) != 1 or not spec.iads[0].complete:
        return
    fact = spec.iads[0]
    side = fact.side
    target_side = fact.target_side
    if side is None or target_side is None:
        return
    for timing in spec.timing:
        if timing.kind == "duration":
            duration = timing.value.get("duration_sec") or timing.value.get("seconds")
            if duration:
                laydown.duration_sec = float(duration)
    # 清理 7B 误补的我方无需求杂散平台：未声明的 uav；完整 IADS 单链/双营只认
    # 官方节点，需求未独立要求指挥所/防空阵地（command_post/sam_site）时，模型
    # 把“防空指挥所 / 防空营”误拆出的同义杂散平台也一并清掉，避免幽灵平台残留
    # 和误开火。removed_names 同时收平台名与实例名（count=2 的 _1/_2 残留说明）
    declared_side_roles = {
        unit.role_key for unit in spec.units if unit.side == side
    }
    stray_roles = {
        role_key
        for role_key in ("uav", "command_post", "sam_site")
        if role_key not in declared_side_roles
    }
    removed_names: set[str] = set()
    removed_roles: set[str] = set()
    if stray_roles:
        kept_platforms = []
        for platform in laydown.platforms:
            if platform.side == side and platform.role in stray_roles:
                removed_names.add(platform.name)
                removed_names.update(platform_instance_names(platform))
                removed_roles.add(platform.role)
                continue
            kept_platforms.append(platform)
        laydown.platforms[:] = kept_platforms
    if removed_roles & {"command_post", "sam_site"}:
        # 汇总说明不写平台名：避开下文按平台名过滤旧 note 时误删自身，且只在
        # 确有清理时追加，二次 run_pipeline 不再触发、不重复追加
        laydown.auto_notes.append(
            f"IADS 链清理 {side} 方需求未声明的杂散平台（防空指挥所/防空阵地同义角色）"
        )
    if fact.dual_battalion:
        _apply_dual_iads_chain(
            laydown,
            spec,
            fact,
            _chain_point(laydown, spec, side),
            stray_names=removed_names,
        )
        return
    target_role = fact.target_role or "uav"
    target_count = 1
    _declared = [
        unit
        for unit in spec.units
        if unit.side == target_side and unit.role_key == target_role
    ]
    # 同一提及可能拆成“型号单位(有计数)+角色回声单位(无计数)”两条（如 B-1B 战略轰炸机）：
    # 组内有显式计数时忽略无计数回声，避免靶标翻倍
    _pool = [unit for unit in _declared if unit.count] or _declared
    declared_uavs = [unit.count or 1 for unit in _pool]
    if declared_uavs and 1 <= sum(declared_uavs) <= 8:
        target_count = sum(declared_uavs)
    wave_fact = next((timing.value for timing in spec.timing if timing.kind == "wave"), None)
    wave_count = 1
    wave_interval_sec = 0.0
    wave_intervals: list[float] = []
    wave_start_sec = 0.0
    if wave_fact is not None and (
        not wave_fact.get("explicit_count") or wave_fact.get("side") in {None, target_side}
    ):
        wave_count = max(1, min(int(wave_fact["count"]), 12))
        if wave_fact.get("per_wave"):
            target_count = min(int(wave_fact["per_wave"]) * wave_count, 8)
        raw_intervals = tuple(float(x) for x in (wave_fact.get("intervals_sec") or ()))
        if raw_intervals and wave_count > 1:
            wave_intervals = _pad_gaps(raw_intervals, wave_count)
            wave_interval_sec = wave_intervals[0]
        elif wave_count > 1:
            wave_interval_sec = (
                float(wave_fact["interval_sec"])
                if wave_fact.get("interval_sec") is not None
                else DEFAULT_WAVE_INTERVAL_SEC
            )
        wave_start_sec = float(wave_fact.get("start_sec", 0.0))
    explicit_bearing = fact.target_bearing_deg
    explicit_distance = fact.target_distance_km
    if explicit_bearing is None or explicit_distance is None:
        for rel in spec.relations:
            dist = rel.value.get("distance_km")
            if dist is not None and 80.0 <= float(dist) <= 400.0:
                if explicit_distance is None:
                    explicit_distance = float(dist)
                if explicit_bearing is None and rel.value.get("bearing_deg") is not None:
                    explicit_bearing = float(rel.value["bearing_deg"])
                break
    start_bearing_deg = explicit_bearing if explicit_bearing is not None else 90.0
    start_distance_km = (
        explicit_distance if explicit_distance is not None else _TARGET_LEG_KM
    )
    target_alt_m = fact.target_alt_m if fact.target_alt_m is not None else _TARGET_ALT_M
    target_speed_kts = (
        fact.target_speed_kts if fact.target_speed_kts is not None else _TARGET_SPEED_KTS
    )
    point = _chain_point(laydown, spec, side)
    commander = _ensure_platform(laydown, "iads_cmdr", side, point)
    battalion = _ensure_platform(laydown, "sam_battalion", side, point)
    ew_radar = _ensure_platform(laydown, "ew_radar", side, point)
    tar = _ensure_platform(laydown, "acq_radar", side, point)
    ttr = _ensure_platform(laydown, "ttr", side, point)
    launcher = _ensure_platform(laydown, "sam_launcher", side, point)
    target = _ensure_target(
        laydown,
        target_side,
        point,
        start_bearing_deg=start_bearing_deg,
        start_distance_km=start_distance_km,
        alt_m=target_alt_m,
        speed_kts=target_speed_kts,
        count=target_count,
        wave_count=wave_count,
        wave_interval_sec=wave_interval_sec,
        wave_intervals=wave_intervals,
        wave_start_sec=wave_start_sec,
        role_key=target_role,
        model_key=_target_model_key(spec, target_side, target_role),
    )
    total_targets = len(platform_instance_names(target))
    explicit_qty = (
        _side_quantities_from_spec(spec).get(side)
        or _missile_quantity_from_spec(spec)
    )
    if explicit_qty is not None:
        launcher.weapon_quantity = max(1, int(explicit_qty))
    else:
        launcher.weapon_quantity = max(4, total_targets * 2)
    bm_target_kind = _bm_target_kind(target_role, target_alt_m, target_speed_kts)
    neutral_role = fact.neutral_role or target_role
    neutral = (
        _ensure_ucav(
            laydown,
            fact.neutral_side,
            point,
            _NEUTRAL_ALT_M,
            _NEUTRAL_LAT_OFFSET_DEG,
            role_key=neutral_role,
            model_key=_target_model_key(spec, fact.neutral_side, neutral_role),
        )
        if fact.neutral_side is not None
        else None
    )
    iads_names = {
        commander.name, battalion.name, ew_radar.name,
        tar.name, ttr.name, launcher.name,
        target.name, *platform_instance_names(target),
        *removed_names,
    }
    if neutral is not None:
        iads_names.update({neutral.name, *platform_instance_names(neutral)})
    laydown.auto_notes[:] = [
        note
        for note in laydown.auto_notes
        if "不需要交战" not in note
        and "交战但没给方位" not in note
        and not any(name in note for name in iads_names)
    ]

    group_names = {f"{side}_iads_c2", f"{side}_iads_battalion"}
    network_names = {f"{side}_iads_c2_net", f"{side}_iads_battalion_net"}
    mission_names = {f"{side}_iads_intercept"}
    # 通用实体投影在本 Pass 之前执行；单链 IADS 只保留由本链重建的 C2 组与靶机实例，
    # 旧 derived 编队组（如 blue_uav_group）一并清理，防止出现孤儿组或不幂等残留。
    valid_instances = {
        inst for platform in laydown.platforms for inst in platform_instance_names(platform)
    }
    laydown.groups = [
        item
        for item in laydown.groups
        if item.source != "derived"
        and set(item.members) <= valid_instances
    ]
    laydown.networks = [
        item
        for item in laydown.networks
        if item.source != "derived"
        and set(item.members) <= valid_instances
    ]
    laydown.missions = [
        item
        for item in laydown.missions
        if not (item.source == "derived" and item.name in mission_names)
    ]

    laydown.groups += [
        GroupSpec(
            name=f"{side}_iads_c2",
            members=[commander.name, battalion.name, ew_radar.name],
            leader=commander.name,
            formation="line",
            source="derived",
        ),
        GroupSpec(
            name=f"{side}_iads_battalion",
            members=[battalion.name, tar.name, ttr.name, launcher.name],
            leader=battalion.name,
            formation="line",
            source="derived",
        ),
    ]
    laydown.networks += [
        NetworkSpec(
            name=f"{side}_iads_c2_net",
            members=[commander.name, battalion.name, ew_radar.name],
            kind="command_chain",
            commander=commander.name,
            source="derived",
        ),
        NetworkSpec(
            name=f"{side}_iads_battalion_net",
            members=[battalion.name, tar.name, ttr.name, launcher.name],
            kind="command_chain",
            commander=battalion.name,
            source="derived",
        ),
    ]
    laydown.missions.append(
        MissionSpec(
            name=f"{side}_iads_intercept",
            executors=[launcher.name],
            target=target.name,
            iads=IadsChainSpec(
                commander=commander.name,
                battalion=battalion.name,
                early_warning_radar=ew_radar.name,
                acquisition_radar=tar.name,
                tracking_radar=ttr.name,
                launcher=launcher.name,
                target=target.name,
                neutral_target=neutral.name if neutral is not None else None,
                iff=neutral is not None,
                weapon_quantity=launcher.weapon_quantity,
                target_bearing_deg=explicit_bearing,
                target_distance_km=explicit_distance,
                target_alt_m=fact.target_alt_m,
                target_speed_kts=fact.target_speed_kts,
                bm_target_kind=bm_target_kind,
            ),
            source="derived",
        )
    )
    laydown.auto_notes.append(
        "IADS P1：按官方单链模板生成两个 C2 节点、预警雷达、TAR/TTR/发射器与固定 UCAV 靶路"
        if target_role == "uav"
        else f"IADS P1：按官方单链模板生成两个 C2 节点、预警雷达、TAR/TTR/发射器与固定{target_role}靶路"
    )
    if target.wave_count > 1:
        laydown.auto_notes.append(
            f"IADS 多批目标：{target.name} 共 {total_targets} 架分 {target.wave_count} 批（间隔 {target.wave_interval_sec:g}s），发射器备弹 {launcher.weapon_quantity} 枚"
        )
    if neutral is not None:
        laydown.auto_notes.append(
            f"IADS IFF：生成官方 iff_mapping，{fact.neutral_side} 方目标仅作中立负向对照"
            if neutral_role != "uav"
            else f"IADS IFF：生成官方 iff_mapping，{fact.neutral_side} 方 UCAV 仅作中立负向对照"
        )
    laydown.link_behaviors_to_entities()
