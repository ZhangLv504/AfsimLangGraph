"""需求原文对应的数量、编制、装备与变速检查。"""

from afsim_lg.laydown.render import DEFAULT_WEAPON_RANGE_KM
from afsim_lg.domain.rules.organization import _organization_plans
from afsim_lg.domain.rules.quantities import COUNT_EXCLUDES
from afsim_lg.domain.rules.equipment import EQUIPMENT_WORDS
from afsim_lg.domain.rules.timing import _wave_plan
from afsim_lg.domain.rules.quantities import _weapon_range
from afsim_lg.laydown.schema import PlatformSpec
from afsim_lg.domain.rules.quantities import _missile_quantity
from afsim_lg.domain.rules.timing import _speed_events
from afsim_lg.laydown.render import total_instances
from afsim_lg.laydown.render import instance_names
from afsim_lg.domain.rules.geometry import _point_distance
from afsim_lg.domain.rules.quantities import _side_quantities
from afsim_lg.domain.rules.quantities import _declared_role_counts
from afsim_lg.domain.rules.timing import _pad_gaps
from afsim_lg.laydown.render import command_chain_target
from afsim_lg.domain.rules.equipment import _negated_items
from afsim_lg.domain.rules.equipment import RADAR_RANGE_RE
from afsim_lg.laydown.roles import role_by_key
from afsim_lg.domain.rules.equipment import DOMAIN_FORBIDDEN
from afsim_lg.laydown.render import resolve_routes
from afsim_lg.domain.rules.timing import _duration_target
from afsim_lg.domain.rules.quantities import _side_before
from afsim_lg.laydown.platforms import model_mentioned
from afsim_lg.domain.rules.geometry import _angle_diff
import re
from afsim_lg.domain.rules.equipment import _negation_rules
from afsim_lg.laydown.render import instances_per_wave
from afsim_lg.laydown.schema import Laydown
from afsim_lg.domain.rules.quantities import CN_NUMBERS
from afsim_lg.domain.rules.quantities import COUNT_RE
from afsim_lg.laydown.platforms import MODELS
from afsim_lg.laydown.render import wave_gaps
from afsim_lg.domain.rules.geometry import _point_bearing
from afsim_lg.laydown.capability import scan
from afsim_lg.domain.rules.geometry import _heading_target
from afsim_lg.domain.rules.quantities import SIDE_WORDS
from afsim_lg.laydown.roles import role_by_name
from afsim_lg.domain.tactics import TACTIC_MACROS
from afsim_lg.domain.rules.equipment import EQUIPMENT_TERMS
from afsim_lg.acceptance.checks import _check


def _platform_count_hint(requirement: str) -> int:
    """从需求里数出平台个数。

    只认“数字/中文数字 + 平台量词”这一种写法。需求本身含糊（“各两架”“分别部署”）
    时返回 0，由调用方跳过这项检查，避免把含糊表述判成失败。

    Args:
        requirement: 用户原始需求。

    Returns:
        平台个数；无法确定时为 0。
    """
    # “各 2 架”“分别 3 艘”无法折算成单一总量，跳过核对；
    # 但“间隔分别是 20 秒和 40 秒”里的“分别”与兵力无关，不能据此放弃数量检查。
    if re.search(
        r"(?:各|分别)\s*(?:为|是|有)?\s*(?:\d+|[一二两三四五六七八九十])\s*"
        r"(?:架|艘|辆|台|部|门|枚)",
        requirement,
    ):
        return 0
    # 编制/车辆级数量不是平台数：31 辆坦克 + 30 辆步战车不能当成 61 个平台。
    # 这类需求由 capability 扫描判 unsupported，数量提示直接放弃。
    if scan(requirement).has_org_or_vehicle:
        return 0
    # 可解析的编成同样放弃：营/连数字是单元数，不是平台数
    if _organization_plans(requirement):
        return 0
    total = 0
    for match in COUNT_RE.finditer(requirement):
        # “3 个目标”“两批次”不是在数平台
        tail = requirement[match.end() : match.end() + 2]
        if any(word in tail for word in COUNT_EXCLUDES):
            continue
        # “每批 2 架”“每次 2 架”是单批兵力，总数已经由“6 架”给过一遍，
        # 再数一次会把需求平台数算多（实测 6+2+2 被算成 10，判定“少给”而失败）
        # “其中一架”“其中 2 架”是已有平台的真子集，不是新增平台
        lead = requirement[max(0, match.start() - 3) : match.start()]
        if any(word in lead for word in ("每批", "每波", "每次", "其中", "前者", "后者")):
            continue
        raw = match.group(1)
        total += int(raw) if raw.isdigit() else CN_NUMBERS[raw]
    return total


def _role_count_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """按（阵营, 角色）核对数量：少给与多给都算不一致。

    「需求数量」只比总量、且只查少给；模型把“2 架战斗机”写成 4 架时
    总量检查抓不到。这里只在需求明确写出“N 架 + 角色”时逐项比对，
    比对不上就直接判失败。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。

    Returns:
        一条检查项；没有可确定的数量声明时返回空列表。
    """
    declared = _declared_role_counts(requirement)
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
            and (role_by_key(platform.role) or role_by_name(platform.name)) == role
        )
        if actual != want:
            problems.append(
                f"{SIDE_WORDS.get(side, side)}{role.label} 需求 {want}，部署 {actual}"
            )
    if problems:
        return [_check("需求数量（分方）", False, "；".join(problems))]
    return [_check("需求数量（分方）", True, f"比对 {len(declared)} 项，一致")]


def _chain_depth(platform: PlatformSpec, total: int) -> int:
    """沿指挥链走到根，返回最长路径的层数（实例数超过 1 时至少为 2）。

    Args:
        platform: 平台声明（取编成参数）。
        total: 实例总数。

    Returns:
        层级数；链上有环时返回 0（调用方据此判失败，而不是死循环）。
    """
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


def _organization_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """编制检查：编成数量、指挥链完整性与层级深度。

    编制是聚合语义里唯一能用结构证伪的部分：数量由“营×连×每连”唯一确定，
    指挥链必须是一棵以营长车为根的树。这里同时核两件事——部署数量与编成
    是否一致、链上每个上级是否真的存在。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。

    Returns:
        一条检查项；需求里没有可识别编成时返回空列表。
    """
    plans = _organization_plans(requirement)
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
        if getattr(platform, "org_parent_platform", None):
            # 混编营子声明由 Spec 口径跨平台验收负责（B-3），旧口径跳过
            continue
        total = total_instances(platform)
        if total != plan.total:
            problems.append(
                f"{SIDE_WORDS.get(plan.side, plan.side)}{plan.branch} 编制 "
                f"{plan.total} 辆，部署 {total} 辆"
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
        # 营级编制每营一个根（营长车）；有旅级时每旅一个根；只有连级时每连各是一个根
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
        details.append(f"{plan.detail()}，{roots} 个根、{depth} 层")
    if problems:
        return [_check("编制", False, "；".join(problems))]
    return [_check("编制", True, "；".join(details))]


def _requirement_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """按需求原文检查部署结果，作为契约自证之外的第二个信源。

    部署态的契约是由 `Laydown` 反推出来的，渲染又是确定性的，所以
    「阵营覆盖/平台数量/装备」这类检查等于在验渲染器。这里改从需求原文
    抽阵营词、装备词与平台个数，直接和部署结果比对。

    Args:
        requirement: 用户原始需求。
        laydown: 解析并校验后的部署态。

    Returns:
        检查项列表；需求没有提到的维度不产生检查项。
    """
    checks: list[dict] = []

    named = [word for word in SIDE_WORDS.values() if word in requirement]
    if named:
        missing = [
            word
            for side, word in SIDE_WORDS.items()
            if word in requirement and not laydown.of_side(side)
        ]
        detail = (
            f"缺少 {'、'.join(missing)} 平台"
            if missing
            else f"需求点名的 {'、'.join(named)} 都有平台"
        )
        checks.append(_check("需求阵营", not missing, detail))

    missing_equipment: list[str] = []
    asked = False
    # 用户明确说“不携带 X”时，需求里出现 X 不等于要求挂 X
    negated = _negated_items(requirement)
    for words, items in EQUIPMENT_WORDS:
        if not any(word in requirement for word in words):
            continue
        if set(items) <= negated:
            continue
        asked = True
        # 卫星的“侦察”由固定几何传感器承担，不需要 esm/eoir 组件
        space_sensor = bool(set(items) & {"esm", "eoir"}) and any(
            platform.domain == "space" for platform in laydown.platforms
        )
        if not space_sensor and not any(
            laydown.has_equipment(side, item)
            for side in laydown.sides
            for item in items
        ):
            missing_equipment.append("/".join(items))
    if asked:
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
        model for model in MODELS if model_mentioned(requirement, model)
    ]
    if asked_models:
        missing_models = [
            model.label for model in asked_models if model.key not in declared_models
        ]
        checks.append(
            _check(
                "需求机型",
                not missing_models,
                f"缺少 {'、'.join(missing_models)}"
                if missing_models
                else "点名机型已落地：" + "、".join(m.label for m in asked_models),
            )
        )

    hint = _platform_count_hint(requirement)
    if hint:
        actual = sum(total_instances(platform) for platform in laydown.platforms)
        # 只查“少给”：需求没逐个点名敌方平台时，多出来的通常是隐含部署
        checks.append(
            _check(
                "需求数量",
                actual >= hint,
                f"需求数到 {hint} 个平台，部署 {actual} 个",
            )
        )

    # 总量检查只查少给；逐（阵营, 角色）比对才能抓住“2 架写成 4 架”
    checks += _role_count_checks(requirement, laydown)
    checks += _organization_checks(requirement, laydown)

    range_match = RADAR_RANGE_RE.search(requirement)
    if range_match:
        want = float(range_match.group(1))
        actual_range = laydown.radar_range_km
        checks.append(
            _check(
                "探测距离",
                actual_range is not None and abs(actual_range - want) <= 0.2 * want,
                f"需求 {want:g} km，部署 {actual_range:g} km"
                if actual_range
                else f"需求 {want:g} km，但没设置 radar_range_km",
            )
        )

    # 这里核“按枚计”的弹种：坦克/高炮的“N 发”不是同一口径，把它们算进来
    # 会让导弹场景因默认弹量判失败；反坦克导弹按枚计，所以要包含 atgm。
    fire = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam", "atgm", "arm", "tbm"} & set(platform.equipment)
    ]
    quantity = _missile_quantity(requirement)
    demands = _side_quantities(requirement)
    if demands and fire:
        # 按方口径：每一方都要对上自己的那个数，不能拿全局第一个数糊过去
        wrong = [
            f"{platform.name} 载 {platform.weapon_quantity} 枚"
            for platform in fire
            if platform.side in demands
            and platform.weapon_quantity != demands[platform.side]
        ]
        checks.append(
            _check(
                "需求弹量",
                not wrong,
                "；".join(wrong)
                if wrong
                else "按方载弹量一致："
                + "、".join(
                    f"{SIDE_WORDS[side]} {value} 枚" for side, value in demands.items()
                ),
            )
        )
    elif quantity and fire:
        actual_quantity = sorted({platform.weapon_quantity for platform in fire})
        checks.append(
            _check(
                "需求弹量",
                quantity in actual_quantity,
                f"需求 {quantity} 枚，部署 {actual_quantity}",
            )
        )
    weapon_range = _weapon_range(requirement)
    if weapon_range and fire:
        actual_ranges = [
            platform.weapon_range_km
            for platform in fire
            if platform.weapon_range_km
        ]
        covers = bool(actual_ranges) and all(
            abs(value - weapon_range) <= 0.2 * weapon_range for value in actual_ranges
        )
        checks.append(
            _check(
                "需求射程",
                covers,
                f"需求 {weapon_range:g} km，部署 "
                + (
                    "、".join(f"{value:g}" for value in actual_ranges)
                    if actual_ranges
                    else f"默认 {DEFAULT_WEAPON_RANGE_KM:g}"
                )
                + " km",
            )
        )

    plan = _wave_plan(requirement)
    if plan.count:
        deployed = sorted({platform.wave_count for platform in laydown.platforms})
        ok = plan.count in deployed
        detail = f"需求 {plan.count} 批，部署 {deployed}"
        targets = [
            platform
            for platform in laydown.platforms
            if platform.wave_count == plan.count
        ]
        if ok and plan.intervals:
            # 与落地时同一套归一化：多写的间隔截断，少写的重复最后一项
            wanted = _pad_gaps(plan.intervals, plan.count)
            actual = [wave_gaps(platform) for platform in targets]
            ok = any(
                len(gaps) == len(wanted)
                and all(abs(got - want) <= 1.0 for got, want in zip(gaps, wanted))
                for gaps in actual
            )
            detail += f"，逐批间隔 {wanted} / 部署 {actual}"
        elif ok and plan.interval is not None:
            actual_intervals = [platform.wave_interval_sec for platform in targets]
            ok = any(
                abs(value - plan.interval) <= 1.0 for value in actual_intervals
            )
            detail += f"，批间隔 {plan.interval:g}s / 部署 {actual_intervals}"
        if plan.per_wave:
            per_wave_actual = [instances_per_wave(platform) for platform in targets]
            ok = ok and plan.per_wave in per_wave_actual
            detail += f"，每批 {plan.per_wave} 架 / 部署 {per_wave_actual}"
        checks.append(_check("需求批次", ok, detail))

    duration = _duration_target(requirement)
    if duration is not None:
        checks.append(
            _check(
                "需求时长",
                abs(laydown.duration_sec - duration) <= 1.0,
                f"需求 {duration:g} 秒，部署 {laydown.duration_sec:g} 秒",
            )
        )

    heading = _heading_target(requirement)
    if heading is not None:
        target, pos = heading
        side = _side_before(requirement, pos)
        candidates = laydown.of_side(side) if side else laydown.platforms
        routes = resolve_routes(laydown)
        actual: list[float] = []
        for platform in candidates:
            route = routes.get(platform.name) or []
            # 有航路时以实际首段为准：heading 命令只决定初始朝向，航路会立刻
            # 把它覆盖掉，拿 heading_deg 判会放过“写着朝北、实际朝东”的航路。
            if len(route) >= 2:
                actual.append(
                    _point_bearing(
                        route[0].lat, route[0].lon, route[1].lat, route[1].lon
                    )
                )
            elif platform.heading_deg is not None:
                actual.append(platform.heading_deg)
        ok = any(abs(_angle_diff(value, target)) <= 15.0 for value in actual)
        checks.append(
            _check(
                "需求朝向",
                ok,
                f"需求 {target:g}°，部署 "
                + (
                    "、".join(f"{value:.0f}°" for value in actual)
                    if actual
                    else "未表达"
                ),
            )
        )
    return checks


def _equipment_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """检查装备是否与平台域相容、是否超出需求。

    域约束是物理常识（潜艇不挂雷达），伪造成本低但一眼假；"需求未提及"
    只覆盖会改变场景性质的武器与电子战装备，radar/comm 按机型常识放行。
    """
    checks: list[dict] = []

    violations = [
        f"{platform.name}（{platform.domain}）{reason}"
        for platform in laydown.platforms
        for item, reason in DOMAIN_FORBIDDEN.get(platform.domain, {}).items()
        if item in platform.equipment
    ]
    checks.append(
        _check(
            "装备适配",
            not violations,
            "；".join(violations) if violations else "装备与平台域相容",
        )
    )

    required_by_behavior: dict[str, set[str]] = {}
    for rule in laydown.behaviors:
        macro = next(
            (item for item in TACTIC_MACROS if item.key == rule.macro_key), None
        )
        if macro is None:
            continue
        for platform in laydown.platforms:
            if (
                rule.actor.platform_name == platform.name
                or (rule.actor.kind == "side" and rule.actor.side == platform.side)
            ):
                required_by_behavior.setdefault(platform.name, set()).update(
                    macro.requires_equipment
                )

    invented = [
        f"{platform.name} 挂了 {item}"
        for platform in laydown.platforms
        for item in platform.equipment
        if item in EQUIPMENT_TERMS
        and item not in required_by_behavior.get(platform.name, set())
        and not any(word in requirement for word in EQUIPMENT_TERMS[item])
    ]
    if invented:
        checks.append(_check("装备超出需求", False, "；".join(invented)))

    # 否定语义的验收：用户说“不携带 X”时，工程里就不能出现 X。
    # 角色补齐与火力补齐都会把装备加回来，只有这里能证明裁剪真的生效了。
    # 口径与 `_apply_negations` 一致：否定按阵营生效，别把对方的装备也判掉
    rules = _negation_rules(requirement)
    if rules:
        all_negated = set().union(*(rule[1] for rule in rules))
        leftovers = [
            f"{platform.name} 仍带 {item}"
            for platform in laydown.platforms
            for item in platform.equipment
            if item
            in set().union(
                *(
                    rule[1]
                    for rule in rules
                    if rule[0] is None or rule[0] == platform.side
                )
            )
        ]
        checks.append(
            _check(
                "否定装备",
                not leftovers,
                "；".join(leftovers)
                if leftovers
                else f"需求否定的 {'、'.join(sorted(all_negated))} 均已移除",
            )
        )
    return checks


def _speed_event_checks(requirement: str, laydown: Laydown) -> list[dict]:
    """验收中途变速：目标速度要在需求时刻附近出现。

    只看“航路上有这个速度值”还不够——把全场速度都改成新值也能通过。这里
    按“累计航程 ÷ 起始速度”反算出现时刻，跟需求时刻比，误差 20% 以内才算
    落对位置。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构。

    Returns:
        每个变速事件一条检查项。
    """
    checks: list[dict] = []
    for seconds, want, text, position in _speed_events(requirement):
        side = _side_before(requirement, position)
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
                    route[index].lat,
                    route[index].lon,
                    route[index + 1].lat,
                    route[index + 1].lon,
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
                problems.append(
                    f"{platform.name} 变速在 {actual:.0f} s，需求 {seconds:g} s"
                )
        checks.append(
            _check(
                "变速时序",
                not problems,
                "；".join(problems)
                or f"“{text}”已落在 {seconds:g} s（{want:g} kt）",
            )
        )
    return checks
