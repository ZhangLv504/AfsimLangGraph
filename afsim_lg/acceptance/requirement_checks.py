"""Spec 对应的数量、编制、装备与变速检查。"""

from afsim_lg.acceptance.checks import _check
from afsim_lg.acceptance.spec_utils import SIDE_WORDS, _angle_diff, _point_bearing, _point_distance
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.tactics import TACTIC_MACROS
from afsim_lg.laydown.platforms import MODELS
from afsim_lg.laydown.render import (
    DEFAULT_WEAPON_RANGE_KM,
    command_chain_target,
    instance_names,
    instances_per_wave,
    resolve_routes,
    total_instances,
    wave_gaps,
)
from afsim_lg.laydown.roles import role_by_key, role_by_name
from afsim_lg.laydown.schema import Laydown, PlatformSpec

DOMAIN_FORBIDDEN = {
    "subsurface": {
        "radar": "潜艇不挂雷达",
        "aam": "潜艇不挂空空导弹",
        "gun": "潜艇不挂直瞄火炮",
        "artillery": "潜艇不挂间瞄火炮",
        "rocket": "潜艇不挂火箭炮",
        "mortar": "潜艇不挂迫击炮",
        "spaa": "潜艇不挂高炮",
        "atgm": "潜艇不挂反坦克导弹",
        "arm": "潜艇不挂反辐射导弹",
        "tbm": "潜艇不挂弹道导弹",
    },
    "ground": {"aam": "地面平台不挂空空导弹", "arm": "地面平台不挂反辐射导弹"},
    "surface": {
        "aam": "水面平台不挂空空导弹",
        "arm": "水面平台不挂反辐射导弹",
        "tbm": "水面平台不挂弹道导弹",
        "mortar": "水面平台不挂迫击炮",
        "atgm": "水面平台不挂反坦克导弹",
    },
    "air": {
        "sam": "空中平台不挂地空导弹",
        "gun": "空中平台不挂直瞄火炮",
        "artillery": "空中平台不挂间瞄火炮",
        "rocket": "空中平台不挂火箭炮",
        "mortar": "空中平台不挂迫击炮",
        "spaa": "空中平台不挂高炮",
        "tbm": "空中平台不挂弹道导弹",
    },
}
CONTROLLED_EQUIPMENT = frozenset(
    {"jammer", "aam", "sam", "rocket", "arm", "tbm", "mortar", "spaa", "atgm"}
)
FIRE_EQUIPMENT = frozenset({"aam", "sam", "atgm", "arm", "tbm"})
ONLY_FIRE_EQUIPMENT = frozenset(
    {"aam", "sam", "gun", "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm"}
)
EQUIPMENT_OPTIONS = {
    "fire": FIRE_EQUIPMENT,
    "esm_or_eoir": frozenset({"esm", "eoir"}),
}


def _platform_role(platform: PlatformSpec):
    role = role_by_key(platform.role) or role_by_name(platform.name)
    if role is None and platform.role == "jammer":
        role = role_by_key("ew_aircraft")
    return role


def _declared_counts(spec: RequirementSpec) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for unit in spec.units:
        if unit.side is None or unit.count is None or unit.role_key == "battalion":
            continue
        key = (unit.side, unit.role_key)
        counts[key] = counts.get(key, 0) + unit.count
    for fact in spec.organization:
        if fact.mixed:
            continue
        total = max(fact.battalions, 1) * fact.companies * fact.per_company
        key = (fact.side, fact.role_key)
        counts[key] = counts.get(key, 0) + total
    return counts


def _platform_count_hint(spec: RequirementSpec) -> int:
    if any(
        fact.category in {"organization", "ground_vehicle"}
        for fact in spec.capability_flags
    ):
        return 0
    return sum(
        unit.count or 0
        for unit in spec.units
        if unit.role_key != "battalion"
    )


def _role_count_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """按（阵营, 角色）核对数量：少给与多给都算不一致。"""
    declared = _declared_counts(spec)
    if not declared:
        return []
    problems: list[str] = []
    for (side, role_key), want in sorted(declared.items()):
        role = role_by_key(role_key)
        if role is None:
            continue
        actual = sum(
            platform.count
            for platform in laydown.platforms
            if platform.side == side
            and _platform_role(platform) is role
        )
        if actual != want:
            problems.append(f"{SIDE_WORDS.get(side, side)}{role.label} 需求 {want}，部署 {actual}")
    if problems:
        return [_check("需求数量（分方）", False, "；".join(problems))]
    return [_check("需求数量（分方）", True, f"比对 {len(declared)} 项，一致")]


def _chain_depth(platform: PlatformSpec, total: int) -> int:
    depth = 1
    for index in range(total):
        current = index
        steps = 0
        while True:
            target = command_chain_target(platform, current)
            if not target:
                break
            steps += 1
            if steps > total:
                return 0
            try:
                current = int(target.rsplit("_", 1)[1]) - 1
            except (IndexError, ValueError):
                return 0
        depth = max(depth, steps + 1)
    return depth


def _organization_detail(fact) -> str:
    if fact.brigades:
        return (
            f"{fact.branch}旅 {fact.brigades} 个 × {fact.battalions // fact.brigades} 营 × "
            f"{fact.companies} 连 × 每连 {fact.per_company} 辆 = "
            f"{max(fact.battalions, 1) * fact.companies * fact.per_company} 辆"
        )
    if fact.battalions:
        return (
            f"{fact.branch}营 {fact.battalions} 个 × {fact.companies} 连 × "
            f"每连 {fact.per_company} 辆 = {max(fact.battalions, 1) * fact.companies * fact.per_company} 辆"
        )
    return (
        f"{fact.branch}连 {fact.companies} 个 × 每连 {fact.per_company} 辆 "
        f"= {fact.companies * fact.per_company} 辆"
    )


def _organization_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    plans = [fact for fact in spec.organization if not fact.mixed]
    if not plans:
        return []
    problems: list[str] = []
    details: list[str] = []
    for plan in plans:
        role = role_by_key(plan.role_key)
        if role is None:
            continue
        matches = [
            platform
            for platform in laydown.platforms
            if platform.side == plan.side
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if not matches:
            problems.append(f"{SIDE_WORDS.get(plan.side, plan.side)}{plan.branch} 编制没有平台")
            continue
        platform = matches[0]
        wanted = max(plan.battalions, 1) * plan.companies * plan.per_company
        total = total_instances(platform)
        if total != wanted:
            problems.append(
                f"{SIDE_WORDS.get(plan.side, plan.side)}{plan.branch} 编制 {wanted} 辆，部署 {total} 辆"
            )
            continue
        names = set(instance_names(platform))
        roots = 0
        for index in range(total):
            target = command_chain_target(platform, index)
            if not target:
                roots += 1
            elif target not in names:
                problems.append(f"上级 {target} 不存在")
        depth = _chain_depth(platform, total)
        if depth == 0:
            problems.append("指挥链有环")
        if platform.org_companies > 0:
            per_battalion = platform.org_per_unit * platform.org_companies
            per_brigade = per_battalion * max(1, platform.org_battalions)
            wanted_roots = max(1, total // per_brigade)
        else:
            wanted_roots = max(1, total // max(1, platform.org_per_unit))
        if roots != wanted_roots:
            problems.append(f"指挥链应有 {wanted_roots} 个根，实际 {roots} 个")
        if platform.org_per_unit <= 0:
            problems.append("编成缺少每连数量")
        details.append(f"{_organization_detail(plan)}，{roots} 个根、{depth} 层")
    if problems:
        return [_check("编制", False, "；".join(problems))]
    return [_check("编制", True, "；".join(details))]


def _pad_gaps(intervals: list[float], waves: int) -> list[float]:
    if not intervals or waves <= 1:
        return []
    gaps = list(intervals[: waves - 1])
    return gaps + [gaps[-1]] * (waves - 1 - len(gaps))


def _requirement_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """按 Spec 检查部署结果，不再读取需求原文。"""
    checks: list[dict] = []
    named_sides = {fact.side for fact in spec.sides}
    if named_sides:
        named = [SIDE_WORDS[side] for side in SIDE_WORDS if side in named_sides]
        missing = [SIDE_WORDS[side] for side in named_sides if not laydown.of_side(side)]
        detail = (
            f"缺少 {'、'.join(missing)} 平台"
            if missing
            else f"需求点名的 {'、'.join(named)} 都有平台"
        )
        checks.append(_check("需求阵营", not missing, detail))

    positive_equipment = {
        fact.item for fact in spec.equipment if fact.polarity == "positive"
    }
    missing_equipment: list[str] = []
    for item in sorted(positive_equipment):
        options = EQUIPMENT_OPTIONS.get(item, frozenset({item}))
        if options & {"esm", "eoir"} and any(platform.domain == "space" for platform in laydown.platforms):
            continue
        if not any(laydown.has_equipment(side, option) for side in laydown.sides for option in options):
            missing_equipment.append(item)
    if positive_equipment:
        checks.append(
            _check(
                "需求装备",
                not missing_equipment,
                f"缺少 {'、'.join(missing_equipment)}"
                if missing_equipment
                else "需求提到的装备都已挂载",
            )
        )

    declared_models = {platform.model for platform in laydown.platforms if platform.model}
    asked_models = [
        model for model in MODELS if any(unit.model_key == model.key for unit in spec.units)
    ]
    if asked_models:
        missing_models = [model.label for model in asked_models if model.key not in declared_models]
        checks.append(
            _check(
                "需求机型",
                not missing_models,
                f"缺少 {'、'.join(missing_models)}"
                if missing_models
                else "点名机型已落地：" + "、".join(model.label for model in asked_models),
            )
        )

    hint = _platform_count_hint(spec)
    if hint:
        actual = sum(total_instances(platform) for platform in laydown.platforms)
        checks.append(
            _check(
                "需求数量",
                actual >= hint,
                f"需求数到 {hint} 个平台，部署 {actual} 个",
            )
        )
    checks += _role_count_checks(spec, laydown)
    checks += _organization_checks(spec, laydown)

    radar_range = next((fact.value for fact in spec.sensing if fact.kind == "radar_range_km"), None)
    if radar_range is not None:
        actual_range = laydown.radar_range_km
        checks.append(
            _check(
                "探测距离",
                actual_range is not None and abs(actual_range - radar_range) <= 0.2 * radar_range,
                f"需求 {radar_range:g} km，部署 {actual_range:g} km"
                if actual_range
                else f"需求 {radar_range:g} km，但没设置 radar_range_km",
            )
        )

    fire = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam", "atgm", "arm", "tbm"} & set(platform.equipment)
    ]
    quantity_facts = [fact for fact in spec.weapon_params if fact.kind == "quantity"]
    demands: dict[str, int] = {}
    for fact in quantity_facts:
        if fact.side is not None:
            demands.setdefault(fact.side, int(fact.value))
    quantity = int(quantity_facts[0].value) if quantity_facts else None
    if demands and fire:
        wrong = [
            f"{platform.name} 载 {platform.weapon_quantity} 枚"
            for platform in fire
            if platform.side in demands and platform.weapon_quantity != demands[platform.side]
        ]
        checks.append(
            _check(
                "需求弹量",
                not wrong,
                "；".join(wrong)
                if wrong
                else "按方载弹量一致："
                + "、".join(f"{SIDE_WORDS[side]} {value} 枚" for side, value in demands.items()),
            )
        )
    elif quantity and fire:
        actual_quantity = sorted({platform.weapon_quantity for platform in fire})
        checks.append(
            _check("需求弹量", quantity in actual_quantity, f"需求 {quantity} 枚，部署 {actual_quantity}")
        )
    weapon_range = next(
        (fact.value for fact in spec.weapon_params if fact.kind == "range_km"), None
    )
    if weapon_range and fire:
        actual_ranges = [platform.weapon_range_km for platform in fire if platform.weapon_range_km]
        covers = bool(actual_ranges) and all(
            abs(value - weapon_range) <= 0.2 * weapon_range for value in actual_ranges
        )
        checks.append(
            _check(
                "需求射程",
                covers,
                f"需求 {weapon_range:g} km，部署 "
                + ("、".join(f"{value:g}" for value in actual_ranges) if actual_ranges else f"默认 {DEFAULT_WEAPON_RANGE_KM:g}")
                + " km",
            )
        )

    wave = next((fact.value for fact in spec.timing if fact.kind == "wave"), None)
    if wave:
        count = int(wave["count"])
        deployed = sorted({platform.wave_count for platform in laydown.platforms})
        ok = count in deployed
        detail = f"需求 {count} 批，部署 {deployed}"
        targets = [platform for platform in laydown.platforms if platform.wave_count == count]
        if ok and wave.get("intervals_sec"):
            wanted = _pad_gaps(wave["intervals_sec"], count)
            actual = [wave_gaps(platform) for platform in targets]
            ok = any(
                len(gaps) == len(wanted)
                and all(abs(got - want) <= 1.0 for got, want in zip(gaps, wanted))
                for gaps in actual
            )
            detail += f"，逐批间隔 {wanted} / 部署 {actual}"
        elif ok and wave.get("interval_sec") is not None:
            actual_intervals = [platform.wave_interval_sec for platform in targets]
            ok = any(abs(value - wave["interval_sec"]) <= 1.0 for value in actual_intervals)
            detail += f"，批间隔 {wave['interval_sec']:g}s / 部署 {actual_intervals}"
        if wave.get("per_wave"):
            per_wave_actual = [instances_per_wave(platform) for platform in targets]
            ok = ok and wave["per_wave"] in per_wave_actual
            detail += f"，每批 {wave['per_wave']} 架 / 部署 {per_wave_actual}"
        checks.append(_check("需求批次", ok, detail))

    duration = next((fact.value["duration_sec"] for fact in spec.timing if fact.kind == "duration"), None)
    if duration is not None:
        checks.append(
            _check(
                "需求时长",
                abs(laydown.duration_sec - duration) <= 1.0,
                f"需求 {duration:g} 秒，部署 {laydown.duration_sec:g} 秒",
            )
        )

    # “向东/向西飞行”由航路表达，不能按绝对 heading_deg 强制验收。
    heading = next(
        (
            fact
            for fact in spec.motion
            if fact.kind == "heading" and not fact.value.get("route_only", False)
        ),
        None,
    )
    if heading:
        target = heading.value["heading_deg"]
        candidates = laydown.of_side(heading.side) if heading.side else laydown.platforms
        routes = resolve_routes(laydown)
        actual: list[float] = []
        for platform in candidates:
            route = routes.get(platform.name) or []
            if len(route) >= 2:
                actual.append(_point_bearing(route[0].lat, route[0].lon, route[1].lat, route[1].lon))
            elif platform.heading_deg is not None:
                actual.append(platform.heading_deg)
        ok = any(abs(_angle_diff(value, target)) <= 15.0 for value in actual)
        checks.append(
            _check(
                "需求朝向",
                ok,
                f"需求 {target:g}°，部署 "
                + ("、".join(f"{value:.0f}°" for value in actual) if actual else "未表达"),
            )
        )
    return checks


def _equipment_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """检查装备域约束、超出需求与否、否定限定。"""
    checks: list[dict] = []
    violations = [
        f"{platform.name}（{platform.domain}）{reason}"
        for platform in laydown.platforms
        for item, reason in DOMAIN_FORBIDDEN.get(platform.domain, {}).items()
        if item in platform.equipment
    ]
    checks.append(
        _check("装备适配", not violations, "；".join(violations) if violations else "装备与平台域相容")
    )
    required_by_behavior: dict[str, set[str]] = {}
    for rule in laydown.behaviors:
        macro = next((item for item in TACTIC_MACROS if item.key == rule.macro_key), None)
        if macro is None:
            continue
        for platform in laydown.platforms:
            if rule.actor.platform_name == platform.name or (
                rule.actor.kind == "side" and rule.actor.side == platform.side
            ):
                required_by_behavior.setdefault(platform.name, set()).update(macro.requires_equipment)
    asked = {
        fact.item for fact in spec.equipment if fact.polarity == "positive"
    }
    allowed = set(asked)
    allowed.update(fact.item for fact in spec.equipment if fact.polarity == "only")
    if "fire" in asked:
        allowed.update(FIRE_EQUIPMENT)
    invented = [
        f"{platform.name} 挂了 {item}"
        for platform in laydown.platforms
        for item in platform.equipment
        if item in CONTROLLED_EQUIPMENT
        and item not in required_by_behavior.get(platform.name, set())
        and item not in allowed
    ]
    if invented:
        checks.append(_check("装备超出需求", False, "；".join(invented)))
    rules = [fact for fact in spec.equipment if fact.polarity in {"negative", "only"}]
    if rules:
        all_negated = {fact.item for fact in rules if fact.polarity == "negative"}
        leftovers: list[str] = []
        for platform in laydown.platforms:
            applicable = [fact for fact in rules if fact.side is None or fact.side == platform.side]
            negated = {fact.item for fact in applicable if fact.polarity == "negative"}
            only = {fact.item for fact in applicable if fact.polarity == "only"}
            for item in platform.equipment:
                if item in negated:
                    leftovers.append(f"{platform.name} 仍带 {item}")
                elif only and item in ONLY_FIRE_EQUIPMENT and item not in only:
                    leftovers.append(f"{platform.name} 违反只携带限定，仍带 {item}")
        if leftovers:
            detail = "；".join(leftovers)
        elif all_negated:
            detail = f"需求否定的 {'、'.join(sorted(all_negated))} 均已移除"
        else:
            detail = "只携带限定已满足"
        checks.append(_check("否定装备", not leftovers, detail))
    return checks


def _speed_event_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """按 Spec 的变速事件核对目标速度与出现时刻。"""
    checks: list[dict] = []
    for fact in spec.motion:
        if fact.kind != "speed_event":
            continue
        seconds = float(fact.value["time_sec"])
        want = float(fact.value["speed_kts"])
        side = fact.side
        members = [
            platform
            for platform in laydown.platforms
            if (not side or platform.side == side) and len(platform.route) >= 2
        ]
        if not members:
            continue
        problems: list[str] = []
        for platform in members:
            route = platform.route
            start = route[0].speed_kts or 0.0
            if start <= 0:
                problems.append(f"{platform.name} 没有起始速度，无法定变速时刻")
                continue
            travelled = 0.0
            reached: float | None = None
            for index in range(len(route) - 1):
                travelled += _point_distance(
                    route[index].lat, route[index].lon, route[index + 1].lat, route[index + 1].lon
                )
                speed = route[index + 1].speed_kts
                if speed is not None and abs(speed - want) <= max(1.0, want * 0.02):
                    reached = travelled
                    break
            if reached is None:
                problems.append(f"{platform.name} 航路里没有 {want:g} kt")
                continue
            actual = reached / (start * 1.852 / 3600.0)
            if abs(actual - seconds) > max(5.0, seconds * 0.2):
                problems.append(f"{platform.name} 变速在 {actual:.0f} s，需求 {seconds:g} s")
        checks.append(
            _check(
                "变速时序",
                not problems,
                "；".join(problems) or f"“{fact.ref.quote}”已落在 {seconds:g} s（{want:g} kt）",
            )
        )
    return checks
