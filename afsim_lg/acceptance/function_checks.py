"""装备功能、效果与通信链路检查。"""

from afsim_lg.laydown.build_ir.common import default_fire_range_km
from afsim_lg.laydown.render import DEFAULT_WEAPON_RANGE_KM
from afsim_lg.laydown.render import geocentric_radius_km
from afsim_lg.laydown.render import DEFAULT_RADAR_RANGE_NM
from afsim_lg.laydown.schema import PlatformSpec
from afsim_lg.laydown.render import instance_names
import math
from afsim_lg.laydown.render import EARTH_RADIUS_KM
from afsim_lg.acceptance.spec_utils import (
    FIRE_EQUIPMENT,
    FIRE_WORDS,
    WEAPON_ITEMS,
    _fire_range_km,
    _instance_points,
    _point_distance,
    _side_before,
)
from afsim_lg.laydown.schema import Laydown
from afsim_lg.acceptance.checks import _check

# 干扰是否真的形成压制：J/S 达到 10 dB 才算压制量级，与回归集阈值一致
JAMMER_JS_THRESHOLD_DB = 10.0


def _effect_checks(requirement: str, laydown: Laydown, evidence: dict) -> list[dict]:
    """检查需求要求的“效果”而不只是“有没有事件”。

    有干扰机、需求也要求压制时，只数 JAMMING_ATTEMPT 会放过功率不足的空转：
    干扰事件刷满屏但 J/S 很低，雷达照样探测。这里用 J/S 阈值卡一道。
    """
    has_jammer = any(
        laydown.has_equipment(side, "jammer") for side in laydown.sides
    )
    # 只对“压制”提阈值要求：需求只说“有干扰机”时，干扰是否奏效不是验收目标；
    # 单阵营场景没有对端，更不该要求压出 J/S
    if not has_jammer or "压制" not in requirement or len(laydown.sides) < 2:
        return []
    js = evidence.get("max_jammer_js_db") or 0.0
    return [
        _check(
            "干扰压制",
            js >= JAMMER_JS_THRESHOLD_DB,
            f"最大 J/S {js:g} dB（阈值 {JAMMER_JS_THRESHOLD_DB:g} dB）",
        )
    ]


def _indirect_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """间瞄弹道检查：命中的飞行时间要够长，证明走的是弧线而不是直瞄。

    只有真的命中才判；没命中时「火力交战」已经判失败了，这里不重复报。

    Args:
        laydown: 部署结构。
        evidence: `parse_evt` 汇总出的证据。

    Returns:
        检查项列表（0–1 项）。
    """
    if not any(
        {"artillery", "rocket", "mortar"} & set(platform.equipment)
        for platform in laydown.platforms
    ):
        return []
    by_actor = evidence.get("indirect_flights_by_actor")
    if isinstance(by_actor, dict):
        indirect_actors = {
            name
            for platform in laydown.platforms
            if {"artillery", "rocket", "mortar"} & set(platform.equipment)
            for name in instance_names(platform)
        }
        flights = [
            flight
            for actor in sorted(indirect_actors)
            for flight in (by_actor.get(actor) or [])
        ]
    else:
        flights = evidence.get("indirect_flights") or []
    if not flights:
        return []
    return [
        _check(
            "间瞄射击",
            max(flights) >= 10.0,
            f"命中飞行时间 {min(flights):g}–{max(flights):g} s（弧线弹道要求 ≥10 s）",
        )
    ]


def _tbm_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """弹道导弹检查：命中的飞行时间必须够长，证明是高抛弹道。

    与间瞄共用 `indirect_flights`（按 Engagement 配对）；只有真的命中才判，
    没命中时「火力交战」已经判失败。

    Args:
        laydown: 部署结构。
        evidence: `parse_evt` 汇总出的证据。

    Returns:
        检查项列表（0–1 项）。
    """
    if not any("tbm" in platform.equipment for platform in laydown.platforms):
        return []
    by_actor = evidence.get("indirect_flights_by_actor")
    if isinstance(by_actor, dict):
        indirect_actors = {
            name
            for platform in laydown.platforms
            if {"artillery", "rocket", "mortar"} & set(platform.equipment)
            for name in instance_names(platform)
        }
        flights = [
            flight
            for actor in sorted(indirect_actors)
            for flight in (by_actor.get(actor) or [])
        ]
    else:
        flights = evidence.get("indirect_flights") or []
    if not flights:
        return []
    return [
        _check(
            "弹道导弹",
            max(flights) >= 60.0,
            f"命中飞行时间 {min(flights):g}–{max(flights):g} s（弹道要求 ≥60 s）",
        )
    ]


def _ground_fire_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """高炮/反坦克导弹弹道检查：用飞行时间区分“直瞄”与“制导”。

    两种弹的射程都是几公里，光看命中无法证明用的是对应构件：高炮若误用
    慢速制导弹会飞十几秒，反坦克导弹若退化成直瞄弹则一秒就到。探针实测
    高炮 3.47 s、反坦克导弹 15.63 s，这里留一倍余量做门限。只有真的命中
    才判，没命中时「火力交战」已经判失败。

    Args:
        laydown: 部署结构。
        evidence: `parse_evt` 汇总出的证据。

    Returns:
        检查项列表（0–2 项）。
    """
    by_actor = evidence.get("indirect_flights_by_actor")
    if isinstance(by_actor, dict):
        indirect_actors = {
            name
            for platform in laydown.platforms
            if {"artillery", "rocket", "mortar"} & set(platform.equipment)
            for name in instance_names(platform)
        }
        flights = [
            flight
            for actor in sorted(indirect_actors)
            for flight in (by_actor.get(actor) or [])
        ]
    else:
        flights = evidence.get("indirect_flights") or []
    if not flights:
        return []
    checks: list[dict] = []
    if any("spaa" in platform.equipment for platform in laydown.platforms):
        checks.append(
            _check(
                "高炮直瞄",
                min(flights) <= 6.0,
                f"命中飞行时间 {min(flights):g}–{max(flights):g} s"
                "（直线弹道要求 ≤6 s）",
            )
        )
    # 飞行时间门限来自地面发射探针（3 km / 15.63 s）。空中平台带初速、
    # 交战距离又短（武直打 2 km 内目标实测 0.77–1.37 s），拿同一个门限会误判，
    # 所以只对地面/水面发射的 atgm 生效；空中发射改由「火力交战」的命中数把关。
    if any(
        "atgm" in platform.equipment and platform.domain != "air"
        for platform in laydown.platforms
    ):
        checks.append(
            _check(
                "反坦克导弹",
                max(flights) >= 5.0,
                f"命中飞行时间 {min(flights):g}–{max(flights):g} s"
                "（制导弹道要求 ≥5 s）",
            )
        )
    return checks


def _space_checks(
    platforms: list[PlatformSpec],
    evidence: dict,
    routes: dict,
    laydown: Laydown,
) -> list[dict]:
    """卫星语义检查：星下点 / 轨道高度 / 倾角 / 过顶窗口。

    四条都用同一个证据源——平台类型自带的 `orbit_telemetry` 遥测（每 60 s
    一行星下点与高度）。只看“有探测事件”会把飞错位置、传感器关着的卫星
    也算通过；只看首帧又判不出椭圆与倾角，所以按样本序列算极值：

    - 星下点：首帧样本与需求坐标比对（TLE 卫星由根数决定，不按坐标核）；
    - 轨道高度：圆轨道看是否落在需求高度 ±3%；椭圆看近地点与远地点极值；
    - 倾角：|纬度| 不得超过倾角（飞不到更高纬度），覆盖够长时还要接近倾角；
    - 过顶窗口：探测事件的首末时刻（沿用既有口径）。

    Args:
        platforms: 场景里的卫星平台声明。
        evidence: `parse_evt` 汇总出的证据（含 `orbit_samples` 遥测）。
        routes: 换算后的绝对航路（卫星只有星下点）。
        laydown: 部署结构，用来看时长与阵营数。

    Returns:
        每个卫星 0–3 项检查，加最多 1 项过顶窗口检查。
    """
    checks: list[dict] = []
    samples = evidence.get("orbit_samples") or {}
    for platform in platforms:
        track = next(
            (samples[name] for name in instance_names(platform) if samples.get(name)),
            [],
        )
        if not track:
            checks.append(
                _check("卫星轨道", False, f"{platform.name} 没有轨道遥测样本")
            )
            continue
        first = track[0]
        # 星下点：TLE 卫星的星下点由根数与历元决定，需求坐标对它没有约束力
        if not platform.orbit_tle:
            point = (routes.get(platform.name) or platform.route or [None])[0]
            if point is not None:
                d_lat = abs(first["lat"] - point.lat)
                d_lon = abs(first["lon"] - point.lon)
                checks.append(
                    _check(
                        "卫星星下点",
                        d_lat <= 0.2 and d_lon <= 0.2,
                        f"首帧 {first['lat']:.2f}/{first['lon']:.2f}；"
                        f"需求 {point.lat:g}/{point.lon:g}",
                    )
                )
        alts = [sample["alt_km"] for sample in track]
        if platform.orbit_tle:
            # 根数卫星只看“能飞起来、高度合理”：星下点与倾角都由根数决定，
            # 椭圆/变轨参数已在归一化时清空
            checks.append(
                _check(
                    "卫星轨道",
                    min(alts) > 120.0,
                    f"高度 {min(alts):.0f}–{max(alts):.0f} km（两行根数推算）",
                )
            )
        elif platform.orbit_apo_alt_km:
            # 椭圆：近期点看最小值，远地点看最大值；采样窗口不够半周期时
            # 最大值可能还没到远地点，只卡“不超界”
            semi_major = (
                EARTH_RADIUS_KM
                + 0.5 * (platform.orbit_alt_km + platform.orbit_apo_alt_km)
            )
            period_sec = 2 * math.pi * math.sqrt(semi_major**3 / 398600.4418)
            reached = track[-1]["time"] - track[0]["time"] >= period_sec / 2
            near_ok = abs(min(alts) - platform.orbit_alt_km) <= 60.0
            far_ok = max(alts) <= platform.orbit_apo_alt_km * 1.08 and (
                not reached or max(alts) >= platform.orbit_apo_alt_km * 0.92
            )
            checks.append(
                _check(
                    "卫星轨道",
                    near_ok and far_ok,
                    f"高度 {min(alts):.0f}–{max(alts):.0f} km；"
                    f"需求近地点 {platform.orbit_alt_km:g}、远地点 "
                    f"{platform.orbit_apo_alt_km:g} km",
                )
            )
        elif platform.orbit_burn_sec is not None and platform.orbit_burn_dv_mps:
            # 变轨场景：点火前必须还在圆轨道上，点火后要有可见抬升。
            # 只卡“全程 ±3%”会把正确的变轨判成失败，只卡“有变化”又放过
            # 根本没点火的场景，所以按点火时刻切成两段分别判。
            burn = platform.orbit_burn_sec
            before = [sample["alt_km"] for sample in track if sample["time"] < burn]
            after = [sample["alt_km"] for sample in track if sample["time"] >= burn]
            pre_ok = all(
                abs(alt - platform.orbit_alt_km) / platform.orbit_alt_km <= 0.03
                for alt in before
            ) if before else True
            # 点火后至少观察 300 s 才判抬升：太短的窗口里抬高量还小于数值噪声
            long_enough = bool(after) and track[-1]["time"] - burn >= 300.0
            post_ok = (
                max(after) >= platform.orbit_alt_km + 50.0 if long_enough else True
            )
            checks.append(
                _check(
                    "卫星轨道",
                    pre_ok and post_ok and bool(after),
                    f"点火前 {min(before) if before else 0:.0f}–"
                    f"{max(before) if before else 0:.0f} km、点火后 "
                    f"{min(after) if after else 0:.0f}–{max(after) if after else 0:.0f} km；"
                    f"需求 {platform.orbit_alt_km:g} km + Δv "
                    f"{platform.orbit_burn_dv_mps:g} m/s",
                )
            )
        else:
            # 圆轨道判“地心半径”，不判椭球高度：极轨上椭球高度随纬度必然
            # 起伏 ±20 km（几何关系，不是漂移），拿它判 550 km 会把正确轨道
            # 判成失败——飞得越久覆盖纬度越多，误判越稳定。地心半径是
            # 圆轨道的不变量，偏心一眼就能看出来。
            radii = [
                geocentric_radius_km(sample["lat"], sample["alt_km"])
                for sample in track
            ]
            anchor_lat = (
                first["lat"]
                if platform.orbit_tle
                else (routes.get(platform.name) or platform.route or [first])[0].lat
            )
            target_radius = geocentric_radius_km(
                anchor_lat, platform.orbit_alt_km
            )
            drift = max(abs(value - target_radius) for value in radii)
            checks.append(
                _check(
                    "卫星轨道",
                    drift / target_radius <= 0.01,
                    f"地心半径偏差 {drift:.0f} km、起伏 "
                    f"{max(radii) - min(radii):.0f} km（目标 {target_radius:.0f} km）；"
                    f"椭球高度 {min(alts):.0f}–{max(alts):.0f} km；"
                    f"需求 {platform.orbit_alt_km:g} km",
                )
            )
        # 倾角：纬度极值不能超过倾角（极轨/顺行都成立），窗口够长时要接近它
        max_lat = max(abs(sample["lat"]) for sample in track)
        incl = platform.orbit_incl_deg
        span_ok = True
        if incl <= 89.0 and laydown.duration_sec >= 6000:
            span_ok = max_lat >= incl - 3.0
        checks.append(
            _check(
                "卫星倾角",
                max_lat <= incl + 0.5 and span_ok,
                f"|纬度| 峰值 {max_lat:.1f} 度；需求倾角 {incl:g} 度",
            )
        )
    # 过顶窗口只对“星下点由需求给定”的卫星成立：TLE 卫星的轨道由根数锁定，
    # 目标在不在其地面轨迹下方是需求作者管不了的事，硬判会让正确的根数失败
    if (
        len(laydown.sides) >= 2
        and laydown.duration_sec >= 30
        and any(not platform.orbit_tle for platform in platforms)
        and any(
            other.domain != "space"
            and any(sat.side != other.side and not sat.orbit_tle for sat in platforms)
            for other in laydown.platforms
        )
    ):
        detected = evidence.get("detected_attempts") or 0
        first_detected = evidence.get("first_detected_sec")
        last_detected = evidence.get("last_detected_sec")
        window = (
            f"{first_detected:g}–{last_detected:g} s"
            if first_detected is not None and last_detected is not None
            else "无"
        )
        checks.append(
            _check(
                "卫星探测", detected > 0, f"探测到 {detected} 次，窗口 {window}"
            )
        )
    return checks


_SPEED_KTS_TO_KM_S = 1.852 / 3600.0


def _platform_max_speed_km_s(platform: PlatformSpec) -> float:
    speeds = [
        float(wp.speed_kts)
        for wp in platform.route
        if wp.speed_kts is not None and wp.speed_kts > 0
    ]
    if speeds:
        return max(speeds) * _SPEED_KTS_TO_KM_S
    if platform.domain == "air":
        return 420.0 * _SPEED_KTS_TO_KM_S
    return 0.0


def _all_fire_targets_unreachable(
    laydown: Laydown,
    fire_platforms: list[PlatformSpec],
    points: list[tuple[str, str, float, float]],
) -> bool:
    if not fire_platforms or not points:
        return False
    platform_by_name = {
        name: platform
        for platform in laydown.platforms
        for name in instance_names(platform)
    }
    has_pair = False
    for fp in fire_platforms:
        fire_items = [item for item in fp.equipment if item in FIRE_EQUIPMENT]
        if not fire_items:
            continue
        effective_range = min(
            _fire_range_km(fp), default_fire_range_km([fire_items[0]])
        )
        fp_names = set(instance_names(fp))
        fp_pts = [pt for pt in points if pt[1] in fp_names]
        enemy_pts = [pt for pt in points if pt[0] != fp.side]
        if not fp_pts or not enemy_pts:
            continue
        fp_speed = _platform_max_speed_km_s(fp)
        for pt in fp_pts:
            for enemy in enemy_pts:
                has_pair = True
                enemy_platform = platform_by_name.get(enemy[1])
                enemy_speed = (
                    _platform_max_speed_km_s(enemy_platform)
                    if enemy_platform is not None
                    else 0.0
                )
                dist = _point_distance(pt[2], pt[3], enemy[2], enemy[3])
                max_closing = (fp_speed + enemy_speed) * laydown.duration_sec
                if dist - max_closing <= effective_range:
                    return False
    return has_pair


def _function_checks(
    laydown: Laydown,
    evidence: dict,
    routes: dict | None = None,
    requirement: str = "",
) -> list[dict]:
    """检查各装备是否真的在运行。

    只问“有没有产生事件”，不问是哪一方、压没压制成功——部署态关心的是
    初始态势搭得对不对，战术胜负留给后续交战阶段。

    Args:
        laydown: 部署结构。
        evidence: evt 解析出的证据。
        routes: 绝对航路表；不传时退回声明里的原始航路。

    Returns:
        检查项列表。
    """
    routes = routes or {p.name: p.route for p in laydown.platforms}
    checks: list[dict] = []
    sides = laydown.sides
    # 单平台、单阵营时没有对端：探测与干扰本来就该是 0 次，
    # 这种场景不能因为"没产生事件"判失败
    instances = sum(platform.count for platform in laydown.platforms)
    engaging = len(sides) >= 2 and instances >= 2
    if engaging and any(laydown.has_equipment(side, "radar") for side in sides):
        # 只数“真的挂雷达的平台”的尝试：卫星的对地传感器也会刷
        # SENSOR_DETECTION_ATTEMPT，混在一起会让地面雷达白捡一次通过
        radar_names = {
            name
            for platform in laydown.platforms
            if "radar" in platform.equipment
            for name in instance_names(platform)
        }
        by_actor = evidence.get("attempts_by_actor") or {}
        attempts = (
            sum(count for actor, count in by_actor.items() if actor in radar_names)
            if by_actor
            else evidence.get("detect_attempts") or 0
        )
        # 探测距离是场景级参数（需求写“探测 200 公里”时落在 laydown 上）
        radar_range = laydown.radar_range_km or DEFAULT_RADAR_RANGE_NM * 1.852
        radar_sides = {
            platform.side for platform in laydown.platforms if "radar" in platform.equipment
        }
        points = _instance_points(laydown, routes)
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] in radar_sides or second[0] in radar_sides)
            ),
            default=float("inf"),
        )
        if not math.isfinite(nearest):
            checks.append(
                {
                    "name": "雷达挂载",
                    "ok": True,
                    "detail": "无对端地面/空中目标（卫星不计入），只验挂载",
                }
            )
        elif nearest > radar_range:
            checks.append(
                {
                    "name": "雷达挂载",
                    "ok": True,
                    "detail": f"敌方最近 {nearest:.0f} km，超出 {radar_range:g} km "
                    "探测距离，只验挂载",
                }
            )
        else:
            checks.append(
                {
                    "name": "雷达探测",
                    "ok": attempts > 0,
                    "detail": f"探测尝试 {attempts} 次，最远 "
                    f"{evidence.get('max_detect_range_km', 0.0):g} km",
                }
            )
    if engaging and any(laydown.has_equipment(side, "jammer") for side in sides):
        has_enemy_radar = any(
            laydown.has_equipment(other, "radar")
            for side in sides
            if laydown.has_equipment(side, "jammer")
            for other in sides
            if other != side
        )
        if not has_enemy_radar:
            checks.append(
                {
                    "name": "干扰挂载",
                    "ok": True,
                    "detail": "敌方没有雷达接收机，干扰机只验挂载、不要求干扰尝试",
                }
            )
        else:
            jammings = evidence.get("jammings") or 0
            checks.append(
                {
                    "name": "干扰发射",
                    "ok": jammings > 0,
                    "detail": f"干扰尝试 {jammings} 次，最大 J/S "
                    f"{evidence.get('max_jammer_js_db', 0.0):g} dB",
                }
            )
    checks += _indirect_checks(laydown, evidence)
    checks += _tbm_checks(laydown, evidence)
    checks += _ground_fire_checks(laydown, evidence)
    space_platforms = [
        platform for platform in laydown.platforms if platform.domain == "space"
    ]
    if space_platforms:
        checks += _space_checks(space_platforms, evidence, routes, laydown)
    fire_platforms = [
        platform
        for platform in laydown.platforms
        if set(FIRE_EQUIPMENT) & set(platform.equipment)
    ]
    if _arm_only_without_emitter(laydown, fire_platforms):
        checks.append(
            {
                "name": "反辐射目标",
                "ok": True,
                "detail": "敌方没有雷达/干扰源，反辐射弹只验挂载、不要求开火",
            }
        )
    elif fire_platforms and engaging:
        # 射程 12 km 内才要求真的开火；部署相距几十公里时只验挂载。
        # 这里用换算后的实例位置，相对部署的平台不能拿 (0,0) 占位坐标去算
        points = _instance_points(laydown, routes)
        fire_sides = {platform.side for platform in fire_platforms}
        nearest = min(
            (
                _point_distance(first[2], first[3], second[2], second[3])
                for index, first in enumerate(points)
                for second in points[index + 1 :]
                if first[0] != second[0]
                and (first[0] in fire_sides or second[0] in fire_sides)
            ),
            default=float("inf"),
        )
        # 交战门限按平台声明（需求给射程就按需求，否则按弹种默认）；部署更远时只验挂载
        weapon_range = max(_fire_range_km(platform) for platform in fire_platforms)
        if nearest <= weapon_range:
            fires = evidence.get("fires") or 0
            if fires == 0 and _all_fire_targets_unreachable(
                laydown, fire_platforms, points
            ):
                checks.append(
                    {
                        "name": "火力挂载",
                        "ok": True,
                        "detail": (
                            f"最近敌方在 {laydown.duration_sec:g} 秒内仍超出实际发射门限，"
                            "只验挂载"
                        ),
                    }
                )
            else:
                checks.append(
                    {
                        "name": "火力交战",
                        "ok": fires > 0,
                        "detail": f"发射 {fires} 次，命中 {evidence.get('hits') or 0} 次，"
                        f"摧毁 {evidence.get('kills') or 0} 个",
                    }
                )
        else:
            checks.append(
                {
                    "name": "火力挂载",
                    "ok": True,
                    "detail": f"最近敌方 {nearest:.0f} km，超出 {weapon_range:g} km "
                    "交战距离，只验挂载",
                }
            )

    # 同方只有一个通信节点时没有对端，发不出消息是正常的。这里必须按**同一方**
    # 算“有没有航迹”：全局口径会要求“探测方只有 1 个节点、另一方有 2 个节点
    # 却没航迹”的场景发消息，实际无从发出（实测 g100/g68 被这样误判）
    det_by_actor = evidence.get("detections_by_actor") or {}
    msg_by_actor = evidence.get("messages_by_actor") or {}
    # 只有需求明确要求组网/共享时才判“必须发出消息”；没要求组网时，
    # 有消息就验送达率，没消息也不算失败——航迹是否上报不属于该场景的要求
    c2_sides = _c2_sides(requirement) if requirement else set()
    for side in sides:
        members = laydown.of_side(side)
        nodes = [
            item for item in members if "comm" in item.equipment or item.commander
        ]
        if sum(item.count for item in nodes) < 2:
            continue
        # 卫星几何传感器的探测是过顶窗口证据（由「卫星探测」单独裁决），
        # 无 track_proc 链路时不计入可共享航迹，避免数据链场景误判未上报（B-1）
        track_names = {
            name
            for platform in members
            if platform.domain != "space" and SENSOR_ITEMS & set(platform.equipment)
            for name in instance_names(platform)
        }
        tracks = sum(det_by_actor.get(name, 0) for name in track_names)
        # 本方没有航迹就没有可共享的内容，0 条消息是合理的
        if tracks == 0:
            continue
        sent = sum(
            msg_by_actor.get(name, 0)
            for platform in nodes
            for name in instance_names(platform)
        )
        delivery = evidence.get("comm_delivery_ratio", 0.0)
        if side in c2_sides:
            checks.append(
                {
                    "name": "通信链路",
                    "ok": sent > 0,
                    "detail": f"{side} 消息 {sent} 条（需求要求组网），送达率 "
                    f"{delivery:g}",
                }
            )
        elif sent:
            checks.append(
                {
                    "name": "通信链路",
                    "ok": delivery >= 0.9,
                    "detail": f"{side} 消息 {sent} 条，送达率 {delivery:g}",
                }
            )
    return checks


# L2 链闭合：需求写了组网/通信才按“链”验收，纯火力场景交给「火力交战」。
# 刻意不收“指挥”：它和平台角色“指挥所/指挥车”同形，“蓝方 1 个指挥所在
# 20 公里外”是目标而不是组网要求，混进来会把一批火力用例判成链路失败。
CHAIN_REPORT_WORDS = ("通信", "数据链", "组网", "上报", "共享", "协同", "联通")


SENSOR_ITEMS = frozenset({"radar", "eoir", "esm"})


_COMM_FACILITY_WORDS = ("通信枢纽", "通信中心", "通信站")


def _seeker_checks(laydown: Laydown, evt) -> list[dict]:
    """导引头建迹验收：发射后必须由弹载 seeker 建立过航迹。

    探针已证明：导引头失明时导弹仍可能靠发射交接的直线预测命中。只改
    模板不加这项检查，会出现“参数接进去了、实际没起作用”的假通过。

    Args:
        laydown: 部署结构。
        evt: 事件摘要；None 时跳过。

    Returns:
        每个绑定导引头且已发射的平台一条检查项。
    """
    if evt is None:
        return []
    detections = evt.sensor_detections or []
    fires = evt.fires or []
    hits = evt.hits or []
    checks: list[dict] = []
    for platform in laydown.platforms:
        seeker = platform.weapon_seeker
        if seeker is None:
            continue
        names = set(instance_names(platform))
        if not any(row.get("actor") in names for row in fires):
            continue
        prefix = f"{platform.name}_"
        tracks = [
            row
            for row in detections
            if row.get("sensor") == "seeker"
            and str(row.get("actor", "")).startswith(prefix)
        ]
        own_hits = [
            row for row in hits if str(row.get("actor", "")).startswith(prefix)
        ]
        first_track = min((row["time"] for row in tracks), default=None)
        first_hit = min((row["time"] for row in own_hits), default=None)
        if first_track is None:
            ok = False
            detail = f"{platform.name} 已发射，但弹载导引头没有建立航迹"
        elif first_hit is not None and first_track > first_hit + 0.05:
            ok = False
            detail = f"导引头建迹 {first_track:g}s 晚于命中 {first_hit:g}s"
        else:
            ok = True
            detail = (
                f"导引头 {seeker.label or seeker.model_key} 于 {first_track:g}s 建立航迹"
                f"（截获 {seeker.range_km:g} km）"
            )
        checks.append(_check("导引头建迹", ok, detail))
    return checks


def _mask_comm_facilities(requirement: str) -> str:
    """等长屏蔽平台角色设施名，避免“通信枢纽”误触发组网词“通信”。"""
    masked = requirement
    for word in _COMM_FACILITY_WORDS:
        masked = masked.replace(word, " " * len(word))
    return masked


def _c2_sides(requirement: str) -> set[str]:
    """需求里点名要求组网/通信的那几方。

    “指挥所/指挥车/通信枢纽”是平台角色而不是组网要求，所以判据只看
    `CHAIN_REPORT_WORDS`；取该词所在小句的阵营。

    Args:
        requirement: 用户原始需求。

    Returns:
        需要验链的阵营集合；需求没提组网时为空。
    """
    masked = _mask_comm_facilities(requirement)
    sides: set[str] = set()
    for word in CHAIN_REPORT_WORDS:
        start = 0
        while (index := masked.find(word, start)) >= 0:
            side = _side_before(masked, index)
            if side:
                sides.add(side)
            start = index + len(word)
    return sides


def _nearest_enemy_km(
    laydown: Laydown, side: str, routes: dict
) -> float | None:
    """该方到最近敌方平台的直线距离；没有对端时返回 None。

    卫星不计入：星下点在地面，拿它算“最近敌方”会把 500 km 外的目标
    算成 0 km。

    Args:
        laydown: 部署结构。
        side: 阵营。
        routes: 绝对航路表。

    Returns:
        最近距离（公里）或 None。
    """
    mine = [p for p in laydown.of_side(side) if p.domain != "space"]
    others = [
        p for p in laydown.platforms if p.side != side and p.domain != "space"
    ]
    best: float | None = None
    for platform in mine:
        first = (routes.get(platform.name) or platform.route or [None])[0]
        if first is None:
            continue
        for other in others:
            point = (routes.get(other.name) or other.route or [None])[0]
            if point is None:
                continue
            distance = _point_distance(
                first.lat, first.lon, point.lat, point.lon
            )
            if best is None or distance < best:
                best = distance
    return best


def _chain_checks(
    laydown: Laydown, evidence: dict, routes: dict, requirement: str
) -> list[dict]:
    """L2 功能就绪：按同一阵营核对“传感→跟踪→上报→交战”是否闭合。

    既有检查各看一段：「雷达探测」只问有没有探测尝试、「通信链路」只问全场景
    有没有消息、「行为开火」只问有没有发射。三段各自通过而链路其实是断的——
    最典型的是雷达站形成航迹却没组网：探测通过、通信因另一方发消息而通过，
    报告里看不出这台雷达的航迹从来没上报过。

    这里按**同一方**把四段串起来，缺哪一段就指名哪一段。只在该方请求了
    组网（需求里有 `CHAIN_REPORT_WORDS`）时验收；纯火力场景交给「火力交战」，
    避免同一件事报两遍。

    Args:
        laydown: 部署结构。
        evidence: evt 汇总证据（含按平台的探测/上报/发射计数）。
        routes: 绝对航路表。
        requirement: 用户原始需求。

    Returns:
        每个需要验链的阵营一条检查项。
    """
    if not any(word in _mask_comm_facilities(requirement) for word in CHAIN_REPORT_WORDS):
        return []
    # 只验“需求让它组网的那一方”：另一方的航迹本来就不需要上报，
    # 拿它判失败等于凭空加要求（实测开局把蓝方也一起判了）
    c2_sides = _c2_sides(requirement)
    det_by_actor = evidence.get("detections_by_actor") or {}
    msg_by_actor = evidence.get("messages_by_actor") or {}
    fire_by_actor = evidence.get("fires_by_actor") or {}
    delivery = evidence.get("comm_delivery_ratio") or 0.0
    wants_fire = any(word in requirement for word in FIRE_WORDS)
    radar_range = laydown.radar_range_km or DEFAULT_RADAR_RANGE_NM * 1.852
    checks: list[dict] = []
    for side in laydown.sides:
        if c2_sides and side not in c2_sides:
            continue
        members = laydown.of_side(side)
        sensors = [
            p
            for p in members
            if (SENSOR_ITEMS & set(p.equipment)) or p.domain == "space"
        ]
        comms = [p for p in members if "comm" in p.equipment or p.commander]
        if not sensors or not comms:
            continue
        if all(p.domain == "subsurface" for p in sensors):
            continue
        if all(p.role in {"command_post", "comm_hub"} for p in sensors) and all(
            p.domain == "ground" for p in laydown.platforms if p.side != side
        ):
            continue
        nearest = _nearest_enemy_km(laydown, side, routes)
        # 没有对端或对端在探测范围外时，探测为 0 是几何结果，不是链路问题
        if nearest is None or nearest > radar_range:
            continue
        detected = sum(
            det_by_actor.get(name, 0)
            for platform in sensors
            for name in instance_names(platform)
        )
        sent = sum(
            msg_by_actor.get(name, 0)
            for platform in comms
            for name in instance_names(platform)
        )
        segments = [f"探测 {detected} 次"]
        ok = detected > 0
        if detected == 0:
            segments.append("未形成航迹，上报与交战无从谈起")
        # 上报：有航迹却发不出消息，说明数据链没挂上或没进本方网络。
        # 只有一个通信节点时没有对端，发不出消息是正常的，不判失败
        if sum(p.count for p in comms) >= 2:
            reported = sent > 0 and delivery >= 0.9
            ok = ok and reported
            segments.append(
                f"上报 {sent} 条（送达 {delivery:.2f}）"
                if sent
                else "上报 0 条（有航迹但未组网/未挂数据链）"
            )
        else:
            segments.append("单通信节点，不验上报")
        shooters = [p for p in members if WEAPON_ITEMS & set(p.equipment)]
        if wants_fire and shooters:
            reach = max(
                (p.weapon_range_km or DEFAULT_WEAPON_RANGE_KM for p in shooters)
            )
            if nearest <= reach:
                fired = sum(
                    fire_by_actor.get(name, 0)
                    for platform in shooters
                    for name in instance_names(platform)
                )
                ok = ok and fired > 0
                segments.append(f"交战 {fired} 次（最近敌 {nearest:.0f} km）")
        checks.append(
            _check(
                "链路闭合",
                ok,
                f"{side}：{' / '.join(segments)}",
            )
        )
    return checks


def _arm_only_without_emitter(
    laydown: Laydown, fire_platforms: list[PlatformSpec]
) -> bool:
    """反辐射弹是唯一火力、敌方又没有辐射源时，本来就不该开火。

    只在确定“没有任何雷达/干扰源”时放行；只要敌方有辐射源，仍按正常
    火力交战判，避免把“该开火却没打”洗成通过。

    Args:
        laydown: 部署结构。
        fire_platforms: 挂火力的平台。

    Returns:
        是否属于“反辐射弹对无辐射源目标”的情形。
    """
    other_fire = {
        "aam", "sam", "gun", "spaa", "atgm", "artillery", "rocket", "mortar", "tbm"
    }
    arm_platforms = [
        platform for platform in fire_platforms if "arm" in platform.equipment
    ]
    if not arm_platforms:
        return False
    arm_sides = {platform.side for platform in arm_platforms}
    # 同一方还挂着常规火力时，本函数不适用：那一方本来就该按常规交战判
    if any(
        platform.side in arm_sides and (other_fire & set(platform.equipment))
        for platform in fire_platforms
    ):
        return False
    return not any(
        platform.side not in arm_sides
        and ({"radar", "jammer"} & set(platform.equipment))
        for platform in laydown.platforms
    )
