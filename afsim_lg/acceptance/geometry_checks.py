"""部署几何与海陆位置检查。"""

import math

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
from afsim_lg.laydown.schema import Laydown, PlatformSpec


def _required_spacing_m(
    spec: RequirementSpec,
    platform: PlatformSpec,
    want_km: float | None,
    want_side: str | None,
) -> float | None:
    """从需求事实取与平台最匹配的期望间距（米），避免验收自验自。"""
    best: float | None = None
    best_score = -1
    for fact in spec.formation:
        if fact.side is not None and fact.side != platform.side:
            continue
        if fact.role_key is not None and fact.role_key != platform.role:
            continue
        if fact.spacing_m is None:
            continue
        score = (2 if fact.role_key else 0) + (1 if fact.side else 0)
        if score > best_score:
            best, best_score = fact.spacing_m, score
    if best is not None:
        return best
    if want_km and (want_side is None or platform.side == want_side):
        return want_km * 1000.0
    return None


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
        shaped: list[str] = []
        for platform in grouped:
            slots = getattr(platform, "formation_slots", None) or []
            if slots:
                # 形状感知：校验一波内槽位无重合，且最小间距同时满足布势与需求间距
                layout = getattr(platform, "layout", None)
                expected_m = (
                    layout.spacing_m
                    if layout is not None and layout.spacing_m
                    else platform.spacing_km * 1000.0
                )
                req_spacing_m = _required_spacing_m(spec, platform, want, want_side)
                unique = {
                    (slot.forward_m, slot.right_m) for slot in slots
                }
                if len(unique) < 2:
                    problems.append(f"{platform.name} 静态队形槽位不足 2 个，不成形")
                    continue
                slot_points = sorted(unique)
                min_gap = min(
                    math.hypot(a[0] - b[0], a[1] - b[1])
                    for index, a in enumerate(slot_points)
                    for b in slot_points[index + 1 :]
                )
                if expected_m > 0 and abs(min_gap - expected_m) > 0.4 * expected_m:
                    problems.append(
                        f"{platform.name} 静态队形最小间距 {min_gap:.0f} m "
                        f"≠ 布势间距 {expected_m:g} m"
                    )
                elif (
                    req_spacing_m is not None
                    and req_spacing_m > 0
                    and abs(min_gap - req_spacing_m) > 0.4 * req_spacing_m
                ):
                    problems.append(
                        f"{platform.name} 静态队形最小间距 {min_gap:.0f} m "
                        f"≠ 需求 {req_spacing_m:g} m"
                    )
                else:
                    shaped.append(
                        f"{platform.name} {layout.shape if layout else '布势'}"
                        f"@{expected_m:g} m"
                    )
                continue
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
        detail_parts = []
        if shaped:
            detail_parts.append("静态队形已展开：" + "、".join(shaped))
        plain = [
            p
            for p in grouped
            if not (getattr(p, "formation_slots", None) or [])
        ]
        if plain:
            # 无槽位旧路径保持原文案，L2 快照逐字节不变
            detail_parts.append(
                "同型平台已按 "
                + ", ".join(f"{p.spacing_km:g} km" for p in plain)
                + " 展开"
            )
        checks.append(
            _check(
                "编队间距",
                not problems,
                "；".join(problems) if problems else "；".join(detail_parts),
            )
        )

    shaped_platforms = [
        platform
        for platform in laydown.platforms
        if getattr(platform, "formation_slots", None)
    ]
    if shaped_platforms:
        problems = []
        for platform in shaped_platforms:
            per_wave = (
                -(-platform.count // platform.wave_count)
                if platform.wave_count > 1
                else platform.count
            )
            slots = platform.formation_slots
            total = per_wave * platform.wave_count
            if len(slots) != total:
                problems.append(
                    f"{platform.name} 槽位 {len(slots)} 个 ≠ 实例总数 {total}"
                )
                continue
            wave_slots = {
                (slot.forward_m, slot.right_m) for slot in slots[:per_wave]
            }
            if len(wave_slots) != per_wave:
                problems.append(f"{platform.name} 同波槽位重合")
        holding_any = any(
            getattr(platform, "formation_holding", False)
            for platform in shaped_platforms
        )
        checks.append(
            _check(
                "初始队形",
                not problems,
                "；".join(problems)
                if problems
                else "静态初始队形槽位与实例数一致、同波无重合（"
                + ("动态保持已启用" if holding_any else "动态保持未建模")
                + "）",
            )
        )

    # Slice 3 白名单 fail-closed：命中动态保持词但无合格跟随平台时明确失败，
    # 不静默降级为静态初始队形冒充动态保持
    if any(
        flag.category == "formation_holding" for flag in spec.capability_flags
    ):
        problems = []
        eligible = [
            platform
            for platform in laydown.platforms
            if getattr(platform, "formation_holding", False)
            and getattr(platform, "formation_slots", None)
            and platform.domain == "air"
        ]
        if not eligible:
            problems.append(
                "命中动态保持词，但无合格动态编队平台"
                "（仅 air 域同声明多实例战术队形支持；地面/海上/卫星/网格不支持）"
            )
        for platform in eligible:
            per_wave = (
                -(-platform.count // platform.wave_count)
                if platform.wave_count > 1
                else platform.count
            )
            if not (0 <= platform.formation_leader_index < per_wave):
                problems.append(
                    f"{platform.name} 长机下标 {platform.formation_leader_index} "
                    f"不在首波范围 [0,{per_wave})，无法保证长机先行初始化"
                )
            if len(platform.formation_slots) != per_wave * platform.wave_count:
                problems.append(f"{platform.name} 槽位数量与实例总数不一致")
        # 混合场景逐台点名：任一保持事实命中不合格平台都须失败，
        # 不许借另一合格平台的成立而静默放行（Slice 3.1）
        reported = {platform.name for platform in eligible}
        for fact in spec.formation:
            if not fact.holding:
                continue
            matched_any = False
            for platform in laydown.platforms:
                if platform.count <= 1:
                    continue
                if fact.side is not None and platform.side != fact.side:
                    continue
                if fact.role_key is not None and platform.role != fact.role_key:
                    continue
                matched_any = True
                if platform.name in reported:
                    continue
                if platform.domain != "air":
                    reason = "非 air 域不支持动态保持"
                elif (
                    getattr(platform, "layout", None) is not None
                    and platform.layout.shape == "grid"
                ):
                    reason = "grid 布势不支持动态保持"
                elif not getattr(platform, "formation_slots", None):
                    reason = "未生成队形槽位"
                else:
                    reason = "未满足动态保持白名单"
                problems.append(
                    f"{platform.name} 命中动态保持但{reason}"
                    "（按静态站位展开，动态保持不予启用）"
                )
                reported.add(platform.name)
            if not matched_any:
                problems.append(
                    f"动态保持事实（“{fact.word}”）未找到对应多实例平台"
                )
        checks.append(
            _check(
                "动态编队保持白名单",
                not problems,
                "；".join(problems)
                if problems
                else "动态保持白名单合格：air 域战术队形已启用跟随保持（精度由 AER 验收裁决）",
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
    checks = [
        _check(
            "海陆位置",
            not stranded,
            "；".join(stranded) if stranded else "水面/水下平台的整条航路都在海上",
        )
    ]
    # §10.10：近岸陆地数据精度有限，地面布势只标注未校验，不硬拦截
    if any(
        platform.domain == "ground"
        and getattr(platform, "formation_slots", None)
        for platform in laydown.platforms
    ):
        checks.append(
            _check(
                "地面地形",
                True,
                "地面布势地形未校验（陆地数据近岸精度有限，未做落点硬拦截）",
                severity="warning",
                code="ground_terrain_unverified",
            )
        )
    return checks
