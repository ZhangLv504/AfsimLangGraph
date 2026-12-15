"""Spec 对应的数量、编制、装备与变速检查。"""

from afsim_lg.acceptance.checks import _check
from afsim_lg.acceptance.spec_utils import (
    SIDE_WORDS,
    _angle_diff,
    _instance_points,
    _point_bearing,
    _point_distance,
)
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.raw import extract_facility_count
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
    "fire": ONLY_FIRE_EQUIPMENT,
    "esm_or_eoir": frozenset({"esm", "eoir"}),
}

# 指挥链角色：只在“完整 IADS 由结构补齐、原文没逐个点名”时豁免（不是多生）
CHAIN_ROLES = frozenset({"command_post", "iads_cmdr"})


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


def _skips_total_count(spec: RequirementSpec) -> bool:
    """编制与地面车辆按编成展开，不核对平台总数。"""
    return any(
        fact.category in {"organization", "ground_vehicle"}
        for fact in spec.capability_flags
    )


def _declared_platform_total(spec: RequirementSpec) -> int:
    """抽取事实口径的需求平台数：抽到的单位数量之和（营/连编制另算）。"""
    if _skips_total_count(spec):
        return 0
    return sum(
        unit.count or 0
        for unit in spec.units
        if unit.role_key != "battalion"
    )


def _platform_count_hint(spec: RequirementSpec) -> int:
    """多生软告警用的需求总数上限：原文计数口径与抽取事实口径取大。

    原文计数（`spec.platform_count_hint`，`raw.extract_platform_count_hint`）是字面
    扫描，长文本里漏抽几个单位时它比抽取口径更全，补位才不会被当成多生；
    `raw.COUNT_RE` 只认架/艘/辆…，按座/处/栋声明的设施要再补 `extract_facility_count`
    才与单位事实口径对齐。
    **这个值是软告警上限，不能拿去做「需求数量」硬检查**：字面扫描剩余误差会让
    正常部署被判失败。
    """
    declared = _declared_platform_total(spec)
    raw = spec.platform_count_hint or 0
    if raw:
        # raw.COUNT_RE 不含座/处/栋，单独补齐；原文按“各/分别”写时 hint 为 0，不补
        raw += extract_facility_count(spec.raw or "")
    return max(declared, raw)


def _count_less_roles(spec: RequirementSpec) -> dict[str, set[str]]:
    """原文提到但没给数量的（阵营, 角色）：只能核对“有没有”，不能核对“几个”。"""
    roles: dict[str, set[str]] = {}
    for unit in spec.units:
        if unit.count is None and unit.side is not None:
            roles.setdefault(unit.side, set()).add(unit.role_key)
    return roles


def _counted_roles(spec: RequirementSpec) -> dict[str, set[str]]:
    """原文给了数量的（阵营, 角色）：这些角色必须参与总数比较，不能豁免。"""
    roles: dict[str, set[str]] = {}
    for side, role_key in _declared_counts(spec):
        roles.setdefault(side, set()).add(role_key)
    return roles


def _role_is_counted(role, counted: set[str]) -> bool:
    """平台角色是否与某个角色互为覆盖（侦察卫星也算卫星）。"""
    if role is None:
        return False
    if role.key in counted:
        return True
    if any(key in role.covers for key in counted):
        return True
    for key in counted:
        declared_role = role_by_key(key)
        if declared_role is not None and role.key in declared_role.covers:
            return True
    return False


def _iads_structure(spec: RequirementSpec) -> bool:
    """原文构造成了 IADS 层级：指挥节点由结构补齐，原文通常不逐个点名。"""
    return bool(spec.iads)


def _unverified_instances(spec: RequirementSpec, laydown: Laydown) -> int:
    """无法与“需求数”比较的实例数，只在“实际比需求多”时先扣除再判断。

    能豁免的只有两类：

    - 原文只写存在、没写数量（`count is None`）的角色——只能核对有没有；
    - IADS 结构里由层级补齐的指挥节点（`CHAIN_ROLES`）——原文通常不逐个点名。

    **原文已经给了数量的角色不豁免**：否则 `hint` 侧算过一遍、`actual` 侧又扣一遍，
    同角色多出来的实例会被静默吞掉。原文根本没提的平台、以及角色未识别的平台同样
    不豁免：这类平台上没有可核对的数量依据，只能靠软告警提示。
    """
    counted = _counted_roles(spec)
    implicit = _count_less_roles(spec)
    iads_structure = _iads_structure(spec)
    total = 0
    for platform in laydown.platforms:
        role = _platform_role(platform)
        if _role_is_counted(role, counted.get(platform.side, set())):
            continue
        if _role_is_counted(role, implicit.get(platform.side, set())):
            total += total_instances(platform)
            continue
        if role is not None and role.key in CHAIN_ROLES and iads_structure:
            total += total_instances(platform)
    return total


def _undeclared_platforms(spec: RequirementSpec, laydown: Laydown) -> list[str]:
    """列出不在 spec.units 覆盖范围内的平台名，供「平台数量」软告警定位。

    豁免口径与 `_unverified_instances` 一致：原文给了数量或只写存在（count is None）
    的角色，以及 IADS 结构补齐的指挥节点都不算嫌疑；其余平台（原文未声明的角色、
    角色未识别、按角色覆盖关系也未命中的部署）按出现顺序去重返回平台名。
    只用于告警文案，不参与数量判定，也不改变状态。
    """
    counted = _counted_roles(spec)
    implicit = _count_less_roles(spec)
    iads_structure = _iads_structure(spec)
    names: list[str] = []
    for platform in laydown.platforms:
        role = _platform_role(platform)
        if _role_is_counted(role, counted.get(platform.side, set())):
            continue
        if _role_is_counted(role, implicit.get(platform.side, set())):
            continue
        if role is not None and role.key in CHAIN_ROLES and iads_structure:
            continue
        if platform.name not in names:
            names.append(platform.name)
    return names


def _role_count_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """按（阵营, 角色）核对数量：少给与多给都算不一致。"""
    declared = _declared_counts(spec)
    if not declared:
        return []
    declared_roles_on_side: dict[str, set[str]] = {}
    for side, role_key in declared:
        declared_roles_on_side.setdefault(side, set()).add(role_key)
    problems: list[str] = []
    for (side, role_key), want in sorted(declared.items()):
        role = role_by_key(role_key)
        if role is None:
            continue
        covered_roles = {
            covered
            for covered in role.covers
            if covered not in declared_roles_on_side.get(side, set())
        }
        actual = sum(
            platform.count
            for platform in laydown.platforms
            if platform.side == side
            and (
                (p_role := _platform_role(platform)) is role
                or (p_role is not None and p_role.key in covered_roles)
            )
        )
        if actual != want:
            problems.append(f"{SIDE_WORDS.get(side, side)}{role.label} 需求 {want}，部署 {actual}")
    if problems:
        return [_check("需求数量（分方）", False, "；".join(problems))]
    return [_check("需求数量（分方）", True, f"比对 {len(declared)} 项，一致")]


def _chain_depth(platform: PlatformSpec, total: int, laydown: Laydown | None = None) -> int:
    depth = 1
    for index in range(total):
        current = index
        steps = 0
        while True:
            target = command_chain_target(platform, current, laydown)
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
        if getattr(platform, "org_parent_platform", None):
            # 混编营子声明由跨平台混编验收负责，单声明口径在此跳过
            continue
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
            target = command_chain_target(platform, index, laydown)
            if not target:
                roots += 1
            elif target not in names:
                problems.append(f"上级 {target} 不存在")
        depth = _chain_depth(platform, total, laydown)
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


def _mixed_organization_checks(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """显式混编营跨平台验收（B-3）：数量/父子链接/唯一根无环/零重合。

    只处理带 `company_groups` 的显式混编事实；裸混编占位事实由能力边界
    软拦报告，此处不重复裁决。
    """
    facts = [fact for fact in spec.organization if fact.mixed and fact.company_groups]
    if not facts:
        return []
    problems: list[str] = []
    details: list[str] = []
    routes = resolve_routes(laydown)
    for fact in facts:
        resolved: list[tuple[object, PlatformSpec]] = []
        for group in fact.company_groups:
            role = role_by_key(group.role_key)
            if role is None:
                continue
            matches = [
                platform
                for platform in laydown.platforms
                if platform.side == fact.side
                and (role_by_key(platform.role) or role_by_name(platform.name)) is role
            ]
            if not matches:
                problems.append(f"{SIDE_WORDS.get(fact.side, fact.side)}{group.branch}编制没有平台")
                continue
            platform = matches[0]
            wanted = group.companies * fact.per_company
            total = total_instances(platform)
            if total != wanted:
                problems.append(
                    f"{SIDE_WORDS.get(fact.side, fact.side)}{group.branch}连编制 {wanted} 辆，部署 {total} 辆"
                )
            if platform.wave_count != 1:
                problems.append(f"{platform.name} 多波次混编营本期不支持")
            resolved.append((group, platform))
        if len(resolved) != len(fact.company_groups) or not resolved:
            continue
        primary = resolved[0][1]
        if getattr(primary, "org_parent_platform", None):
            problems.append(f"{primary.name} 应为营长车声明，不应有上级声明")
        for _group, platform in resolved[1:]:
            if getattr(platform, "org_parent_platform", None) != primary.name:
                problems.append(
                    f"{platform.name} 未挂接到营长车声明 {primary.name}"
                )
        universe: set[str] = set()
        parent_of: dict[str, str] = {}
        for _group, platform in resolved:
            names = instance_names(platform)
            universe.update(names)
            for index, instance in enumerate(names):
                target = command_chain_target(platform, index, laydown)
                if target:
                    parent_of[instance] = target
        root_name = (
            f"{primary.name}_1" if total_instances(primary) > 1 else primary.name
        )
        roots: set[str] = set()
        max_depth = 1
        for instance in sorted(universe):
            seen: list[str] = []
            current = instance
            while True:
                if current in seen:
                    problems.append("指挥链有环")
                    break
                seen.append(current)
                target = parent_of.get(current)
                if not target:
                    roots.add(current)
                    max_depth = max(max_depth, len(seen))
                    break
                if target not in universe:
                    problems.append(f"上级 {target} 不存在")
                    break
                current = target
        if roots != {root_name}:
            problems.append(
                f"指挥链应有唯一根 {root_name}，实际 {sorted(roots) or '无'}"
            )
        points = {
            name: (lat, lon)
            for _side, name, lat, lon in _instance_points(laydown, routes)
            if name in universe
        }
        ordered = [name for _g, p in resolved for name in instance_names(p)]
        for index, first in enumerate(ordered):
            if first not in points:
                continue
            for second in ordered[index + 1 :]:
                if second not in points:
                    continue
                distance_km = _point_distance(*points[first], *points[second])
                if distance_km < 0.001:
                    problems.append(f"{first} 与 {second} 位置重合")
        total_all = sum(total_instances(platform) for _g, platform in resolved)
        details.append(
            f"混编营 {len(fact.company_groups)} 兵种 {fact.companies} 连共 {total_all} 辆，"
            f"唯一根 {root_name}、{max_depth} 层"
        )
    if problems:
        return [_check("编制（混编营）", False, "；".join(problems))]
    return [_check("编制（混编营）", True, "；".join(details))]


def _pad_gaps(intervals: list[float], waves: int) -> list[float]:
    if not intervals or waves <= 1:
        return []
    gaps = list(intervals[: waves - 1])
    return gaps + [gaps[-1]] * (waves - 1 - len(gaps))


_TIMED_ACTION_LABELS = {"radar": "探测", "jam": "干扰", "fire": "开火", "kill": "摧毁"}


def _timed_overflows(spec: RequirementSpec, laydown: Laydown) -> list[dict]:
    """绝对时刻超出仿真时长的条目（通用一致性核对，不依赖具体文本数值）。

    来源包括需求事实（转向延迟、变速时刻、波次入场、带时刻的序列动作）
    与部署结构（任务窗口、行为定时触发、多波次入场、变轨时刻）。
    同一时刻同一时长的多条来源合并披露为一条。
    """
    entries: list[dict] = []

    def _add(label: str, time_sec, duration_sec, source: str, quote: str = "") -> None:
        try:
            moment = float(time_sec)
            duration = float(duration_sec)
        except (TypeError, ValueError):
            return
        if duration <= 0 or moment <= duration + 1e-9:
            return
        entries.append(
            {
                "label": label,
                "time_sec": moment,
                "duration_sec": duration,
                "source": source,
                "quote": quote,
            }
        )

    spec_duration = next(
        (
            fact.value.get("duration_sec")
            for fact in spec.timing
            if fact.kind == "duration"
        ),
        None,
    )
    spec_ref = spec_duration if spec_duration is not None else laydown.duration_sec
    for fact in spec.motion:
        if fact.kind == "turn":
            _add("转向", fact.value.get("delay_sec"), spec_ref, "requirement_spec", fact.ref.quote)
        elif fact.kind == "speed_event":
            _add("变速", fact.value.get("time_sec"), spec_ref, "requirement_spec", fact.ref.quote)
    for fact in spec.timing:
        if fact.kind == "wave":
            try:
                count = int(fact.value.get("count") or 0)
                start = float(fact.value.get("start_sec") or 0.0)
                if count > 1:
                    intervals = [
                        float(item) for item in fact.value.get("intervals_sec") or []
                    ]
                    gaps = _pad_gaps(intervals, count)
                    if not gaps and fact.value.get("interval_sec") is not None:
                        gaps = [float(fact.value["interval_sec"])] * (count - 1)
                    last = start + sum(gaps)
                else:
                    last = start
            except (TypeError, ValueError):
                continue
            if last > 0:
                _add(f"第{count}批入场", last, spec_ref, "requirement_spec", fact.ref.quote)
        elif fact.kind == "sequence":
            for item in fact.value.get("action_times") or []:
                if not isinstance(item, dict):
                    continue
                label = str(item.get("word") or _TIMED_ACTION_LABELS.get(item.get("action", ""), "动作"))
                _add(
                    label,
                    item.get("time_sec"),
                    spec_ref,
                    "requirement_spec",
                    str(item.get("quote") or fact.ref.quote),
                )

    deployed_duration = laydown.duration_sec
    for mission in laydown.missions:
        _add(f"任务 {mission.name} 开始", mission.start_sec, deployed_duration, "laydown", mission.name)
        _add(f"任务 {mission.name} 结束", mission.end_sec, deployed_duration, "laydown", mission.name)
    for rule in laydown.behaviors:
        _add(
            f"行为 {rule.id} 定时触发",
            rule.trigger.time_sec,
            deployed_duration,
            "laydown",
            rule.source_quote,
        )
    for platform in laydown.platforms:
        last_wave = float(platform.wave_start_sec or 0.0) + sum(wave_gaps(platform))
        if last_wave > 0:
            _add(f"{platform.name} 多波次入场", last_wave, deployed_duration, "laydown", platform.name)
        _add(
            f"{platform.name} 变轨",
            getattr(platform, "orbit_burn_sec", None),
            deployed_duration,
            "laydown",
            platform.name,
        )

    merged: dict[tuple[float, float], dict] = {}
    for entry in entries:
        key = (entry["time_sec"], entry["duration_sec"])
        current = merged.get(key)
        if current is None:
            merged[key] = {
                **entry,
                "labels": [entry["label"]],
                "quotes": [entry["quote"]] if entry["quote"] else [],
            }
        else:
            if entry["label"] not in current["labels"]:
                current["labels"].append(entry["label"])
            if entry["quote"] and entry["quote"] not in current["quotes"]:
                current["quotes"].append(entry["quote"])
    overflows: list[dict] = []
    for (moment, duration), entry in sorted(merged.items()):
        labels = "、".join(entry["labels"])
        detail = f"{labels}在 {moment:g} 秒，超出仿真时长 {duration:g} 秒"
        if entry["quotes"]:
            detail += f"（{'；'.join(entry['quotes'])}）"
        detail += "，该时刻在本次仿真内不会发生"
        overflows.append(
            {
                "labels": entry["labels"],
                "time_sec": moment,
                "duration_sec": duration,
                "source": entry["source"],
                "detail": detail,
            }
        )
    return overflows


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
        if (
            options == {"radar"}
            and laydown.platforms
            and all(platform.domain == "space" for platform in laydown.platforms)
        ):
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
    asked_units = [
        (unit.side, model)
        for model in MODELS
        for unit in spec.units
        if unit.model_key == model.key
    ]
    # 去重同时保留每个 (side, model.key) 顺序
    seen_model_checks: set[tuple[str | None, str]] = set()
    unique_asked: list[tuple[str | None, object]] = []
    for unit_side, model in asked_units:
        key = (unit_side, model.key)
        if key not in seen_model_checks:
            seen_model_checks.add(key)
            unique_asked.append((unit_side, model))
    if unique_asked:
        hard_missing: list[str] = []
        fallback_models: list[str] = []
        matched_labels: list[str] = []
        for unit_side, model in unique_asked:
            if model.key in declared_models:
                matched_labels.append(model.label)
                continue
            model_role = role_by_key(model.role)
            covered_by_default = False
            for platform in laydown.platforms:
                if unit_side is not None and platform.side != unit_side:
                    continue
                if platform.model is not None:
                    continue
                p_role = role_by_key(platform.role) or role_by_name(platform.name)
                if p_role is None:
                    continue
                if (
                    p_role.key == model.role
                    or model.role in p_role.covers
                    or (model_role is not None and p_role.key in model_role.covers)
                ):
                    covered_by_default = True
                    fallback_models.append(f"{model.label}（已用角色 {p_role.key} 默认配置）")
                    break
            if not covered_by_default:
                hard_missing.append(model.label)
        if hard_missing:
            checks.append(_check("需求机型", False, f"缺少 {'、'.join(dict.fromkeys(hard_missing))}"))
        elif fallback_models:
            checks.append(
                {
                    "name": "需求机型",
                    "ok": True,
                    "severity": "warning",
                    "fallback": True,
                    "detail": "点名机型未绑定具体型号，已使用对应角色默认配置："
                    + "、".join(dict.fromkeys(fallback_models)),
                }
            )
        else:
            checks.append(
                _check(
                    "需求机型",
                    True,
                    "点名机型已落地：" + "、".join(dict.fromkeys(matched_labels)),
                )
            )

    needed = _declared_platform_total(spec)
    actual = sum(total_instances(platform) for platform in laydown.platforms)
    if needed:
        # 硬检查只认抽取事实口径：原文计数含字面扫描误差，拿来当门槛会把正常部署判失败
        checks.append(
            _check(
                "需求数量",
                actual >= needed,
                f"需求数到 {needed} 个平台，部署 {actual} 个",
            )
        )
    hint = _platform_count_hint(spec)
    if hint:
        unverified = _unverified_instances(spec, laydown)
        explained = actual - unverified
        if explained > hint:
            detail = f"需求约 {hint} 个实例，实际部署 {actual} 个"
            if unverified:
                detail += f"（其中 {unverified} 个平台原文未给数量，已排除）"
            detail += f"，仍有 {explained - hint} 个未解释实例，可能存在多生或重复平台"
            suspects = _undeclared_platforms(spec, laydown)
            if suspects:
                detail += "；疑似原文未声明：" + "、".join(suspects)
            checks.append(
                {
                    "name": "平台数量",
                    "ok": True,
                    "severity": "warning",
                    "detail": detail,
                }
            )
    checks += _role_count_checks(spec, laydown)
    checks += _organization_checks(spec, laydown)
    checks += _mixed_organization_checks(spec, laydown)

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

    timed_overflows = _timed_overflows(spec, laydown)
    if timed_overflows:
        checks.append(
            _check(
                "时间一致性",
                True,
                "；".join(item["detail"] for item in timed_overflows),
                severity="warning",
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
                allowed_by_macro = set(macro.requires_equipment)
                if macro.key == "cooperative_engagement":
                    allowed_by_macro.add("sam" if platform.domain == "surface" else "aam")
                required_by_behavior.setdefault(platform.name, set()).update(allowed_by_macro)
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
