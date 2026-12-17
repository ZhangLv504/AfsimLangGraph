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


def _apply_iads_chain_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """在官方 P0 构型上生成单链；非完整单链交给能力边界处理。"""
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
    # 清理 7B 误补的我方无需求 UAV，避免产生与防空链无关的红方杂散平台
    if not any(unit.side == side and unit.role_key == "uav" for unit in spec.units):
        laydown.platforms[:] = [
            platform
            for platform in laydown.platforms
            if not (platform.side == side and platform.role == "uav")
        ]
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
