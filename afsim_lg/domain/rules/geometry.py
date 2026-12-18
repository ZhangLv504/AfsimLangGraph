"""几何规则：位置、航路、朝向与相对关系的确定性归一化。"""

import math
import re

from afsim_lg.assets import default_catalog
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.coords import iter_declared_points
from afsim_lg.domain.rules.orbit import SPACE_POINT_CJK_RE, SPACE_POINT_RE
from afsim_lg.domain.rules.quantities import (
    SIDE_TERMS,
    SIDE_WORDS,
    _declared_units,
    _declared_units_from_spec,
    _role_of_platform,
    _side_before,
)
from afsim_lg.laydown.geo import is_land, nearest_water
from afsim_lg.laydown.layout import iter_instance_points
from afsim_lg.laydown.platforms import model_by_key
from afsim_lg.laydown.render import (
    DEFAULT_WEAPON_RANGE_KM,
    EARTH_RADIUS_KM,
    destination,
    instance_names,
    resolve_routes,
)
from afsim_lg.laydown.roles import (
    REQUIRED_ROLE_WORDS,
    ROLES,
    Role,
    role_by_key,
    role_by_name,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec, RelativePlacement, Waypoint

# 需求里“相隔多远”的写法。只看数字前面的短语判断是不是部署间距：
# “探测 80 公里内”是传感器指标，“从 100 公里外接近”才是几何关系。
DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")


SEPARATION_HINTS = (
    "相距", "距离", "间隔", "方向", "方位",
)


# 紧贴数字的动词才算“传感器指标”；“探测，蓝方战斗机从 100 公里外”不算
RANGE_VERBS = ("探测", "发现", "搜索", "作用")


RANGE_PHRASES = ("射程", "半径", "范围", "作用距离", "探测距离", "最大距离")


DIRECTIONS = {
    "正北": 0.0, "北侧": 0.0, "以北": 0.0,
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "正东": 90.0, "东侧": 90.0, "以东": 90.0,
    "正南": 180.0, "南侧": 180.0, "以南": 180.0,
    "正西": 270.0, "西侧": 270.0, "以西": 270.0,
}


# 绝对朝向只认“朝北/朝向 45 度/航向 090”，不把“向东飞行”当朝向——
# 后者由 route 表达，强制要求 heading_deg 会把正常航路判失败。
HEADING_WORDS = {
    "正北": 0.0, "北侧": 0.0, "北": 0.0,
    "东北": 45.0, "正东": 90.0, "东侧": 90.0, "东": 90.0,
    "东南": 135.0, "正南": 180.0, "南侧": 180.0, "南": 180.0,
    "西南": 225.0, "正西": 270.0, "西侧": 270.0, "西": 270.0,
    "西北": 315.0,
}


HEADING_PHRASE_RE = re.compile(
    r"(?:朝|朝向|航向|机头)\s*"
    r"(正北|北侧|北|东北|正东|东侧|东|东南|正南|南侧|南|西南|正西|西侧|西|西北)"
    r"(?:\s*方向)?"
)


HEADING_DEGREE_RE = re.compile(r"(?:朝向|航向)\s*(\d+(?:\.\d+)?)\s*度")


# 编队间隔的显式写法；“间距 5 公里”
FORMATION_RE = re.compile(r"(?:间距|间隔)\s*(?:约|为|是)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")


def _separation_targets(requirement: str) -> list[tuple[float, float | None]]:
    """抽出需求里的部署间距与方位。

    只认“相距/距离/间隔/**外**/**处**/方向”附近的数字；“探测 80 公里内”
    这类传感器指标会被 RANGE_HINTS 排除，否则会把雷达作用距离当成平台间距。

    Args:
        requirement: 用户原始需求。

    Returns:
        (距离公里, 方位角或 None) 列表，按出现顺序。
    """
    targets: list[tuple[float, float | None]] = []
    for match in DISTANCE_RE.finditer(requirement):
        # 紧贴数字的动词（“探测 80 公里”）看 4 个字，成对的说法
        # （“作用距离 120 公里”）看 8 个字；再远就会把上一句算进来
        near = requirement[max(0, match.start() - 4) : match.start()]
        wide = requirement[max(0, match.start() - 8) : match.start()]
        after = requirement[match.end() : match.end() + 4]
        tail = requirement[match.end() : match.end() + 8]
        # “绕过 30 公里处的禁飞区”讲的是航路让开距离，不是敌我部署间距。
        # 这类句子里没有“相距/间隔”这类词，全靠“处”字命中，必须按上下文排掉。
        head = requirement[max(0, match.start() - 12) : match.start()]
        if any(word in head for word in DETOUR_WORDS) or "禁飞" in tail:
            continue
        if (
            "内" in after
            or any(word in near for word in RANGE_VERBS)
            or any(word in wide for word in RANGE_PHRASES)
        ):
            continue
        if not (
            any(word in wide for word in SEPARATION_HINTS)
            or "外" in after
            or "处" in after
        ):
            continue
        bearing = next(
            (deg for word, deg in DIRECTIONS.items() if word in wide), None
        )
        targets.append((float(match.group(1)), bearing))
    return targets


FIRE_WORDS = ("导弹", "火力", "打击", "攻击", "反击", "交战", "发射", "开火")


def _formation_target(requirement: str) -> tuple[float | None, str | None]:
    """取出需求写明的编队间距，以及它属于哪一方。

    “红方 4 架…间距 5 公里，蓝方 2 架…”里 5 公里只约束红方，直接套到
    蓝方会误判，所以顺带把间距前面最近提到的阵营带出来。

    Args:
        requirement: 用户原始需求。

    Returns:
        (间距公里或 None, 阵营或 None)。
    """
    match = FORMATION_RE.search(requirement)
    if not match:
        return None, None
    prefix = requirement[max(0, match.start() - 20) : match.start()]
    side = next(
        (name for word, name in SIDE_TERMS.items() if word in prefix), None
    )
    return float(match.group(1)), side


def _point_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """两点大圆距离（公里）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS_KM * 2 * math.asin(math.sqrt(h))


def _point_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """起点到终点的初始方位角，0 为正北，顺时针。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dlon)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _angle_diff(a: float, b: float) -> float:
    """两个方位角的最小夹角（0-180）。"""
    diff = abs(a - b) % 360
    return min(diff, 360 - diff)


def _instance_points(
    laydown: Laydown, routes: dict[str, list]
) -> list[tuple[str, str, float, float]]:
    """列出每个平台实例的初始位置，编队偏移已计入。

    卫星只登记星下点，不登记“平台位置”：它的真实位置在 500 km 以上，
    把星下点当成平台位置会让“跨阵营最近距离”算出 0 km 的假重叠。
    """
    return iter_instance_points(laydown, routes)


def _cross_pairs(
    points: list[tuple[str, str, float, float]]
) -> list[tuple[float, float]]:
    """跨阵营平台两两之间的 (距离, 方位)。"""
    pairs: list[tuple[float, float]] = []
    for index, first in enumerate(points):
        for second in points[index + 1 :]:
            if first[0] == second[0]:
                continue
            pairs.append(
                (
                    _point_distance(first[2], first[3], second[2], second[3]),
                    _point_bearing(first[2], first[3], second[2], second[3]),
                )
            )
    return pairs


def _break_anchor_cycles(laydown: Laydown, requirement: str) -> None:
    """打破“双方互相当锚点”的循环引用。

    需求写“红方 X 在 34 度北 119 度东，蓝方 Y 在正东 280 公里外”时，模型
    常把两台平台都写成 relative、anchor 互相指向，结果谁都解析不出坐标，
    重试也未必改对。需求里的绝对坐标已经指定了主体方，直接让该方落地、
    保留另一方的 relative，几何关系就闭合了。

    只在需求给了绝对坐标、且坐标所属阵营确实是环中一方时才动手；其余
    情况留给重试，避免猜错谁该绝对定位。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    match = SPACE_POINT_RE.search(requirement) or SPACE_POINT_CJK_RE.search(requirement)
    if not match:
        return
    side = _side_before(requirement, match.start())
    if not side:
        return
    _break_anchor_cycles_at(laydown, side, float(match.group(1)), float(match.group(2)))


def _break_anchor_cycles_at(
    laydown: Laydown, side: str, lat: float, lon: float
) -> None:
    """用已抽取的绝对坐标解开互为锚点的两方。"""
    by_name = {platform.name: platform for platform in laydown.platforms}
    for platform in laydown.platforms:
        relative = platform.relative
        if not relative or platform.side != side:
            continue
        other = by_name.get(relative.anchor)
        if not other or other.side == side:
            continue
        if not other.relative or other.relative.anchor != platform.name:
            continue
        # 主体方用需求坐标落地；它原来的 route 若是模型抄的锚点坐标，一并覆盖
        platform.relative = None
        platform.route = [Waypoint(lat=lat, lon=lon)]
        laydown.auto_notes.append(
            f"{platform.name} 与 {other.name} 互为相对锚点，"
            f"{platform.name} 按需求坐标 {lat:g}N/{lon:g}E 定位"
        )


def _break_anchor_cycles_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版锚点环修复；只消费坐标事实的结构化字段。"""
    fact = next(
        (
            item
            for item in sorted(spec.positions, key=lambda fact: fact.ref.start)
            if item.value.get("source_pattern") == "space_point"
        ),
        None,
    ) or next(
        (
            item
            for item in sorted(spec.positions, key=lambda fact: fact.ref.start)
            if item.value.get("source_pattern") == "space_point_cjk"
        ),
        None,
    )
    if fact is None or fact.side is None:
        return
    value = fact.value
    _break_anchor_cycles_at(laydown, fact.side, value["lat"], value["lon"])


def _add_declared_platform(
    laydown: Laydown,
    side: str,
    role: Role,
    model_key: str | None,
    count: int,
    reference: PlatformSpec | None,
    requirement: str = "",
    *,
    point: tuple[float, float] | None = None,
) -> PlatformSpec:
    """按需求补一台模型漏掉的平台，位置对齐同方参考平台。

    每补一台沿正东错开 2 km：两台声明用同一个坐标会完全重叠，而
    `_separate_coincident` 只分离敌对平台，同方的重叠不会被发现。

    Args:
        laydown: 部署结构，就地修改。
        side: 阵营。
        role: 角色。
        model_key: 机型 key；None 表示只到角色。
        count: 实例数。
        reference: 位置参考平台；None 时用需求里的绝对坐标。
        requirement: 用户原始需求，用于取绝对坐标。

    Returns:
        新建的平台声明。
    """
    base = f"{side}_{model_key or role.key}"
    name = base
    index = 2
    existing = {platform.name for platform in laydown.platforms}
    existing.update(
        instance
        for platform in laydown.platforms
        for instance in instance_names(platform)
    )
    # 名字不能以“_数字”结尾：`strip_duplicate_index` 会把 count>1 的
    # `red_fighter_2` 再剥成 `red_fighter`，等于自己造出一个重名
    while True:
        candidate = PlatformSpec(
            name=name,
            side=side,
            role=role.key,
            domain=role.domain,
            model=model_key,
            count=count,
        )
        if name not in existing and not (set(instance_names(candidate)) & existing):
            break
        name = f"{base}_unit{index}"
        index += 1
    route: list[Waypoint] = []
    if reference is not None and reference.route:
        route = [point.model_copy() for point in reference.route]
    elif point is not None:
        route = [Waypoint(lat=point[0], lon=point[1])]
    else:
        points = iter_declared_points(requirement or laydown.scenario)
        if points:
            route = [Waypoint(lat=points[0].lat, lon=points[0].lon)]
    # 同角色已有几台就错开几档，至少错开一档：同方重叠不会被自动分离
    offset = 2.0 * max(
        1,
        sum(
            1
            for platform in laydown.platforms
            if platform.side == side and _role_of_platform(platform) is role
        ),
    )
    if route and offset:
        lat, lon = destination(route[0].lat, route[0].lon, 90.0, offset)
        delta_lat = lat - route[0].lat
        delta_lon = lon - route[0].lon
        for point in route:
            point.lat += delta_lat
            point.lon += delta_lon
    platform = PlatformSpec(
        name=name,
        side=side,
        role=role.key,
        domain=role.domain,
        model=model_key,
        count=count,
        route=route,
    )
    laydown.platforms.append(platform)
    laydown.auto_notes.append(
        f"需求点名 {count} 个{model_key or role.label}，模型未输出，已按需求补一台 {name}"
    )
    return platform


def _complete_declared_units(laydown: Laydown, requirement: str) -> None:
    """把需求点名、但模型漏掉或并掉的平台确定性补出来。

    7B 有两种稳定失败：把“2 架歼-20 + 2 架歼-16”并成一条 count=4 的声明、
    把“雷达站和电子战飞机”并成一台。两种情况数量都对不上，语义检查只会
    报“需求列出 6 个平台，只解析出 4 个”然后重试——而它每一轮都并，重试
    永远改不动。

    这里按需求原文补：有型号的先占已有声明（必要时拆一条出来），没有可用
    声明就新建。只有需求写明“N 架 + 型号/角色”且该单元确实缺失时才动，
    编制展开的车辆不参与（数量由营×连×每连定死）。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    points = iter_declared_points(requirement or laydown.scenario)
    point = (points[0].lat, points[0].lon) if points else None
    _complete_declared_units_core(laydown, _declared_units(requirement), point)


def _match_corpus_asset_platform(
    platform: PlatformSpec,
    asset_keys: list[str],
    catalog,
) -> str | None:
    """判断未认领平台是否对应某一语料资产（通过歧义 model_mention 或平台名特征词）。"""
    if platform.model_mention:
        resolution = catalog.resolve(platform.model_mention)
        if resolution.profile is not None and resolution.profile.key in asset_keys:
            return resolution.profile.key
        if resolution.candidates:
            matched = next((ak for ak in asset_keys if ak in resolution.candidates), None)
            if matched is not None:
                return matched
    norm_name = platform.name.lower().replace("_", "")
    for asset_key in asset_keys:
        tokens = [
            tok
            for tok in asset_key.lower().split("_")
            if len(tok) >= 4 and tok.isalpha()
        ]
        if any(tok in norm_name for tok in tokens):
            return asset_key
    return None


def _complete_declared_units_core(
    laydown: Laydown,
    units: list[tuple[str, str, str | None, int]],
    point: tuple[float, float] | None,
    *,
    corpus_assets: dict[tuple[str, str], list[str]] | None = None,
) -> None:
    """按已抽取单位与坐标补齐声明，legacy 与 Spec 共用应用核心。"""
    if not units:
        return
    declared_roles_on_side: dict[str, set[str]] = {}
    declared_models_on_side: dict[str, set[str]] = {}
    for u_side, u_role, u_model, _ in units:
        declared_roles_on_side.setdefault(u_side, set()).add(u_role)
        if u_model:
            declared_models_on_side.setdefault(u_side, set()).add(u_model)
    for side, role_key, model_key, count in units:
        role = role_by_key(role_key)
        if role is None or count <= 0:
            continue
        members = [
            platform
            for platform in laydown.platforms
            if platform.side == side
            and (
                (p_role := _role_of_platform(platform)) is role
                or (
                    p_role is not None
                    and p_role.key in role.covers
                    and p_role.key not in declared_roles_on_side.get(side, set())
                )
            )
        ]
        if not members:
            recoverable = next(
                (
                    platform
                    for platform in laydown.platforms
                    if platform.side == side
                    and role_by_key(platform.role) is None
                    and set(role.equipment).issubset(platform.equipment)
                ),
                None,
            )
            if recoverable is not None:
                recoverable.role = role.key
                recoverable.domain = role.domain
                laydown.auto_notes.append(
                    f"{recoverable.name} 角色/域无效，按装备与需求纠正为 {role.key}/{role.domain}"
                )
                members = [recoverable]
        # 编制展开的平台数量由编成决定，补一台就会把营×连×每连算错
        if any(platform.org_per_unit for platform in members):
            continue
        # 同一（阵营, 角色）有几个型号单元：只有一个单元时“多出来的实例”
        # 只是模型给多了，按需求夹掉即可，不能拆出一台没人认领的平台
        same_role_units = sum(
            1 for item in units if item[0] == side and item[1] == role_key
        )
        if model_key:
            # 模型自己给合并的声明贴了一个型号、数量却是总数时，先按需求拆开：
            # “4 架都算歼-20”会让另一个型号凭空消失，数量也对不上
            over = next(
                (
                    platform
                    for platform in members
                    if platform.model == model_key and platform.count > count
                ),
                None,
            )
            if over is not None and same_role_units <= 1:
                over.count = count
                laydown.auto_notes.append(
                    f"{over.name} 需求 {count} 个{model_key}，多出的实例按需求夹掉"
                )
                continue
            if over is not None:
                spare = over.count - count
                over.count = count
                _add_declared_platform(
                    laydown, side, role, None, spare, over, point=point
                )
                laydown.auto_notes.append(
                    f"{over.name} 声明了 {count + spare} 个{model_key}，"
                    f"按需求拆出 {spare} 个未指定型号"
                )
                continue
            if any(platform.model == model_key for platform in members):
                continue
            # 拆一条：把多出来的实例留给下一个型号
            split = next(
                (
                    platform
                    for platform in members
                    if not platform.model and platform.count > count
                ),
                None,
            )
            if split is not None and same_role_units <= 1:
                split.count = count
                split.model = model_key
                laydown.auto_notes.append(
                    f"{split.name} 需求 {count} 个{model_key}，多出的实例按需求夹掉"
                )
                continue
            if split is not None:
                spare = split.count - count
                split.count = count
                split.model = model_key
                _add_declared_platform(
                    laydown, side, role, None, spare, split, point=point
                )
                laydown.auto_notes.append(
                    f"{split.name} 一条声明合并了多个型号，按需求拆为 "
                    f"{count} 个{model_key} + {spare} 个未指定型号"
                )
                continue
            plain = next(
                (
                    platform
                    for platform in members
                    if not platform.model and platform.count == count
                ),
                None,
            )
            if plain is not None:
                plain.model = model_key
                laydown.auto_notes.append(
                    f"{plain.name} 按需求标注型号 {model_key}"
                )
                continue
            # 7B 常把带字母后缀的同系机型误写成基础角色/旧型号（如“歼-16D”写成
            # red_fighter/j16，或“LHA-6 两栖攻击舰”写成 blue_carrier）：原地升级，避免多生幽灵平台
            unclaimed = next(
                (
                    platform
                    for platform in laydown.platforms
                    if platform.side == side
                    and platform.domain == role.domain
                    and platform.count == count
                    and platform.role not in declared_roles_on_side.get(side, set())
                    and (
                        platform.model is None
                        or platform.model not in declared_models_on_side.get(side, set())
                    )
                ),
                None,
            )
            if unclaimed is not None:
                old_desc = f"{unclaimed.role}/{unclaimed.model or 'none'}"
                unclaimed.role = role.key
                unclaimed.domain = role.domain
                unclaimed.model = model_key
                laydown.auto_notes.append(
                    f"{unclaimed.name} 由 {old_desc} 原地纠正为 {role.key}/{model_key}"
                )
                continue
            _add_declared_platform(
                laydown,
                side,
                role,
                model_key,
                count,
                members[0] if members else None,
                point=point,
            )
            continue
        # 只到角色：已经有这个角色的声明时，数量由 `_apply_declared_counts` 负责
        if members:
            continue
        asset_keys = (corpus_assets or {}).get((side, role_key)) or []
        if asset_keys:
            catalog = default_catalog()
            upgraded = False
            for candidate in laydown.platforms:
                if candidate.side != side or candidate.count != count:
                    continue
                if candidate.model is not None or candidate.asset_key is not None:
                    continue
                if candidate.role in declared_roles_on_side.get(side, set()):
                    continue
                c_role = role_by_key(candidate.role)
                effective_domain = c_role.domain if c_role is not None else candidate.domain
                if effective_domain != role.domain:
                    continue
                matched_asset = _match_corpus_asset_platform(candidate, asset_keys, catalog)
                if matched_asset is None:
                    continue
                old_desc = f"{candidate.role}/{candidate.model_mention or 'none'}"
                candidate.role = role.key
                candidate.domain = role.domain
                candidate.asset_key = matched_asset
                laydown.auto_notes.append(
                    f"{candidate.name} 由 {old_desc} 原地升级为 {role.key}/{matched_asset}"
                )
                upgraded = True
                break
            if upgraded:
                continue
        peers = laydown.of_side(side)
        _add_declared_platform(
            laydown, side, role, None, count, peers[0] if peers else None, point=point
        )


def _complete_declared_units_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版声明补全；单位与兜底坐标均来自结构化事实。"""
    fact = next(
        (item for item in sorted(spec.positions, key=lambda fact: fact.ref.start)
         if item.kind == "point"),
        None,
    )
    point = (fact.value["lat"], fact.value["lon"]) if fact is not None else None
    corpus_assets: dict[tuple[str, str], list[str]] = {}
    for unit in spec.units:
        if (
            unit.side is not None
            and unit.model_key is None
            and unit.asset_key is not None
            and unit.count is not None
        ):
            corpus_assets.setdefault((unit.side, unit.role_key), []).append(unit.asset_key)
    _complete_declared_units_core(
        laydown,
        _declared_units_from_spec(spec),
        point,
        corpus_assets=corpus_assets,
    )
    required_keys = {role.key for role in REQUIRED_ROLE_WORDS}
    for unit in spec.units:
        if unit.side is None or unit.count is not None or unit.role_key not in required_keys:
            continue
        role = role_by_key(unit.role_key)
        if role is None:
            continue
        side_roles = {
            r.key
            for p in laydown.platforms
            if p.side == unit.side and (r := _role_of_platform(p)) is not None
        }
        if unit.role_key in side_roles or any(cov in side_roles for cov in role.covers):
            continue
        if (
            unit.role_key == "spaa"
            and any(key in side_roles for key in ("sam_site", "sam_battalion"))
        ):
            continue
        if (
            unit.role_key == "atgm"
            and "helicopter" in side_roles
        ):
            continue
        peers = laydown.of_side(unit.side)
        _add_declared_platform(
            laydown,
            unit.side,
            role,
            unit.model_key,
            1,
            peers[0] if peers else None,
            point=point,
        )


def _normalize_anchors(laydown: Laydown) -> None:
    """锚点名对不上任何平台时，按角色在唯一候选里重绑。

    `Laydown` 的模型校验器只处理“锚点带实例序号”（`red_destroyer_1` →
    `red_destroyer`）。但模型也会凭空造锚点名：`red_destroyer_1` 而声明的
    平台叫 `red_ship_a`，去序号后依然对不上，语义检查判“锚点不存在”，重试
    三轮都从同一个错名字开始，永远改不对。

    这里只做一件保守的事：锚点名能认出兵种/角色、而该角色在全场景只有一台
    平台时，认定它就是锚点。多于一台就不猜，留给重试。

    Args:
        laydown: 部署结构，就地修改。
    """
    names = {platform.name for platform in laydown.platforms}
    for platform in laydown.platforms:
        relative = platform.relative
        if not relative or relative.anchor in names:
            continue
        role = role_by_name(relative.anchor)
        if role is None:
            continue
        candidates = [
            other
            for other in laydown.platforms
            if other is not platform
            and (role_by_key(other.role) or role_by_name(other.name)) is role
        ]
        if len(candidates) != 1:
            continue
        relative.anchor = candidates[0].name
        laydown.auto_notes.append(
            f"{platform.name} 的 relative.anchor「{role.label}」重绑到唯一候选 "
            f"{candidates[0].name}"
        )


def _order_by_anchors(laydown: Laydown) -> str:
    """按 `relative.anchor` 依赖重排平台，让锚点先于引用者出现。

    模型经常把红方发射车写在前、被参照的蓝方目标写在后，而相对部署要靠
    前文的锚点取坐标。书写顺序不是需求语义，为此判失败会让同一条需求
    时好时坏；这里做稳定拓扑重排，只有锚点确实不存在或存在循环引用时
    才报错。

    Args:
        laydown: 部署结构，就地重排。

    Returns:
        错误描述；重排成功（含无需重排）时为空字符串。
    """
    if not any(platform.relative for platform in laydown.platforms):
        return ""
    placed: set[str] = set()
    ordered: list[PlatformSpec] = []
    remaining = list(laydown.platforms)
    while remaining:
        ready = [
            platform
            for platform in remaining
            if not platform.relative or platform.relative.anchor in placed
        ]
        if not ready:
            # 剩下的都卡在未满足的锚点上：要么锚点名字不存在，要么成环
            stuck = remaining[0]
            anchor = stuck.relative.anchor if stuck.relative else ""
            return (
                f"{stuck.name} 的 relative.anchor「{anchor}」"
                "不在它之前声明的平台里"
            )
        for platform in ready:
            placed.add(platform.name)
            ordered.append(platform)
        remaining = [item for item in remaining if item.name not in placed]
    if [item.name for item in ordered] != [item.name for item in laydown.platforms]:
        laydown.platforms = ordered
        laydown.auto_notes.append("按 relative.anchor 依赖重排平台顺序")
    return ""


DEFAULT_SEPARATION_KM = 40.0


def _separate_coincident(laydown: Laydown, requirement: str) -> None:
    """需求没写几何关系时，把叠在一起的敌对平台按默认间隔摆开。

    模型遇到“双方在同一空域”这类描述经常给两边同一个坐标，结果镜头里
    只有一个点，探测与通信也全部失真。需求既然没规定距离，就按固定默认
    值沿正东分开，并记进 `auto_notes`，报告里可以看到这次归一化。

    Args:
        laydown: 部署结构，就地修改航路。
        requirement: 用户原始需求，给了几何关系时不做归一化。
    """
    if _separation_targets(requirement):
        return
    _separate_coincident_core(laydown)


def _separate_coincident_core(laydown: Laydown) -> None:
    """无显式几何关系时的默认重合分离。"""
    placed = resolve_routes(laydown)
    for index, platform in enumerate(laydown.platforms):
        if platform.relative or platform.domain == "space":
            continue
        for other in laydown.platforms[:index]:
            if platform.side == other.side or other.domain == "space":
                continue
            route = placed.get(platform.name) or []
            anchor_route = placed.get(other.name) or []
            if not route or not anchor_route:
                continue
            if (
                _point_distance(
                    route[0].lat,
                    route[0].lon,
                    anchor_route[0].lat,
                    anchor_route[0].lon,
                )
                >= 0.5
            ):
                continue
            for point in route:
                point.lat, point.lon = destination(
                    point.lat, point.lon, 90.0, DEFAULT_SEPARATION_KM
                )
            placed[platform.name] = route
            laydown.auto_notes.append(
                f"{platform.name} 与 {other.name} 初始重合，"
                f"已按 {DEFAULT_SEPARATION_KM:g} km 默认间隔分开"
            )


def _separation_facts(spec: RequirementSpec) -> list:
    """按 legacy 距离扫描顺序返回显式部署间距事实。"""
    return [
        fact
        for fact in sorted(spec.relations, key=lambda item: item.ref.start)
        if fact.value.get("separation_target") is True
    ]


def _separate_coincident_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版重合分离；显式间距只读关系事实。"""
    if _separation_facts(spec):
        return
    _separate_coincident_core(laydown)


# 重建航路时的航段长度：只要方向对，长度够 AFSIM 算出速度矢量即可
HEADING_RUN_KM = 50.0


# 需求里的相对运动描述 → 双方航向关系（迎面=对飞、追击=同向、撤离=背离）
HEADING_RELATIONS = (
    ("迎面", "opposite"),
    ("对飞", "opposite"),
    ("相向", "opposite"),
    # “从 N 公里外接近/逼近/来袭”也是迎面：漏了这三个词，目标会按模型给的
    # 航路一路飞远，导弹发射了也只能追尾
    ("接近", "opposite"),
    ("逼近", "opposite"),
    ("来袭", "opposite"),
    ("拦截", "opposite"),
    ("截击", "opposite"),
    ("追击", "same"),
    ("尾追", "same"),
    ("同向", "same"),
    ("背向", "diverge"),
    ("撤离", "diverge"),
)


# 绝对坐标子句：含南北/东西四个方向，供按子句给普通平台落位
DECLARED_POINT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*([南北])\s*[，,、\s]*(\d+(?:\.\d+)?)\s*度\s*([东西])"
)


def _fill_missing_positions(laydown: Laydown, requirement: str) -> None:
    """需求只给了一个区域坐标时，把没写位置的非卫星平台落到该坐标。

    模型经常把“红方 1 颗卫星在 34 度北 119 度东上空，蓝方 1 个雷达站在同处”
    写成只给卫星坐标，雷达站直接没有 route——渲染后它没有位置，卫星也就
    没有目标可看，整条想定白跑。需求里只有一个绝对坐标时，缺位置的平台按
    它落位并留痕；有相对关系的平台不动（相对部署由 `relative` 决定）。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    match = SPACE_POINT_RE.search(requirement) or SPACE_POINT_CJK_RE.search(requirement)
    if not match:
        return
    _fill_missing_positions_at(laydown, float(match.group(1)), float(match.group(2)))


def _fill_missing_positions_at(laydown: Laydown, lat: float, lon: float) -> None:
    """把无位置、无相对关系的非卫星平台落到给定区域。"""
    for platform in laydown.platforms:
        if platform.domain == "space" or platform.route or platform.relative:
            continue
        platform.route = [Waypoint(lat=lat, lon=lon)]
        laydown.auto_notes.append(
            f"{platform.name} 未给位置，按需求区域 {lat:g}N/{lon:g}E 落位"
        )


def _fill_missing_positions_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版区域补位；保持标准坐标先于中文坐标的 legacy 口径。"""
    positions = sorted(spec.positions, key=lambda fact: fact.ref.start)
    fact = next(
        (item for item in positions if item.value.get("source_pattern") == "space_point"),
        None,
    ) or next(
        (item for item in positions if item.value.get("source_pattern") == "space_point_cjk"),
        None,
    )
    if fact is not None:
        _fill_missing_positions_at(laydown, fact.value["lat"], fact.value["lon"])


def _enemy_bearing(
    laydown: Laydown, platform, start: Waypoint, resolved: dict
) -> float:
    """平台到首个敌方平台初始位置的方位；没有敌方时按正东。"""
    for other in laydown.platforms:
        if other.side == platform.side:
            continue
        other_route = resolved.get(other.name) or []
        if other_route:
            return _point_bearing(
                start.lat, start.lon, other_route[0].lat, other_route[0].lon
            )
    return 90.0


def _clean_routes(laydown: Laydown) -> None:
    """合并重合航路点，并给只有单点的空中平台补一段航路。

    `mission.exe` 遇到连续重合的航路点会直接报
    `Coincident waypoints!` 并拒绝装载；模型给 `route` 时经常第二点照抄第一点。
    空中平台只有单点还会停在原地，这里按朝向敌方的方向补一段。

    Args:
        laydown: 部署结构，就地修改。
    """
    resolved = resolve_routes(laydown)
    for platform in laydown.platforms:
        route = platform.route
        if not route and platform.relative and platform.domain in {"air", "subsurface"}:
            actual = resolved.get(platform.name) or []
            if actual:
                model = model_by_key(platform.model)
                role = role_by_key(platform.role)
                if model and model.alt_m:
                    default_alt = round(0.5 * (model.alt_m[0] + model.alt_m[1]), 1)
                elif role:
                    default_alt = round(0.5 * (role.alt_m[0] + role.alt_m[1]), 1)
                else:
                    default_alt = 3000.0 if platform.domain == "air" else -50.0
                default_speed = _default_route_speed_kts(platform)
                route = [
                    Waypoint(
                        lat=actual[0].lat,
                        lon=actual[0].lon,
                        alt_m=default_alt,
                        speed_kts=default_speed,
                    )
                ]
                platform.route = route
                laydown.auto_notes.append(
                    f"{platform.name} 仅给相对位置未给航路，补默认高度 {default_alt:g} m"
                )
        if not route:
            continue
        start = route[0]
        actual_start = (resolved.get(platform.name) or route)[0]
        unique = [start.model_copy()]
        removed = 0
        for point in route[1:]:
            if (
                _point_distance(
                    unique[-1].lat, unique[-1].lon, point.lat, point.lon
                )
                < 0.1
            ):
                removed += 1
                continue
            unique.append(point.model_copy())
        platform.route = unique
        if removed:
            laydown.auto_notes.append(f"{platform.name} 合并 {removed} 个重合航路点")
        if len(unique) == 1 and platform.domain == "air":
            if unique[0].speed_kts is None:
                role = role_by_key(platform.role)
                default_speed = (
                    round(0.5 * (role.speed_kts[0] + role.speed_kts[1]), 1)
                    if role and role.speed_kts[1] > 0
                    else 420.0
                )
                unique[0] = unique[0].model_copy(update={"speed_kts": default_speed})
                start = unique[0]
            heading = _enemy_bearing(laydown, platform, actual_start, resolved)
            lat, lon = destination(
                actual_start.lat, actual_start.lon, heading, HEADING_RUN_KM
            )
            unique.append(
                start.model_copy(
                    update={
                        "lat": start.lat + lat - actual_start.lat,
                        "lon": start.lon + lon - actual_start.lon,
                        "speed_kts": None,
                    }
                )
            )
            platform.route = unique
            laydown.auto_notes.append(
                f"{platform.name} 单点航路，沿 {heading:.0f}° 补 {HEADING_RUN_KM:g} km"
            )


def _prune_heading(laydown: Laydown, requirement: str) -> None:
    """需求只给一方写了绝对朝向时，清掉其它方的 `heading_deg`。

    7B 看到“朝北”会给所有平台都填 0；朝向是需求侧事实，不能扩散到未点名的
    一方。多方向描述（“红方朝北、蓝方朝南”）不在这里处理，保留模型值，避免
    把另一方真正需要的朝向误删。
    """
    phrases = [
        *HEADING_PHRASE_RE.finditer(requirement),
        *HEADING_DEGREE_RE.finditer(requirement),
    ]
    if len(phrases) != 1:
        return
    _prune_heading_side(laydown, _side_before(requirement, phrases[0].start()))


def _prune_heading_side(laydown: Laydown, side: str | None) -> None:
    """清掉非点名阵营模型自填的绝对朝向。"""
    if not side:
        return
    for platform in laydown.platforms:
        if platform.side != side and platform.heading_deg is not None:
            platform.heading_deg = None
            laydown.auto_notes.append(
                f"{platform.name} 不是需求点名朝向的一方，已清空 heading_deg"
            )


def _prune_heading_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版朝向裁剪；只统计绝对朝向事实，不计路线提示。"""
    headings = [
        fact for fact in spec.motion
        if fact.kind == "heading" and fact.value.get("route_only") is not True
    ]
    if len(headings) == 1:
        _prune_heading_side(laydown, headings[0].side)


def _apply_explicit_heading(laydown: Laydown) -> None:
    """把需求写明的绝对朝向落到航路首段。

    `heading` 命令只决定初始朝向，平台一进入 `route` 就会被首段方向覆盖；
    需求写“朝北”时实际航路也必须朝北，否则验收看到的是东向航路。单点静止
    平台没有航路，保留 `heading` 命令即可。
    """
    for platform in laydown.platforms:
        if platform.heading_deg is None or len(platform.route) < 2:
            continue
        start, second = platform.route[0], platform.route[1]
        length = max(
            _point_distance(start.lat, start.lon, second.lat, second.lon), 1.0
        )
        lat, lon = destination(start.lat, start.lon, platform.heading_deg, length)
        platform.route[1] = second.model_copy(update={"lat": lat, "lon": lon})
        laydown.auto_notes.append(
            f"{platform.name} 按需求朝向 {platform.heading_deg:g}° 重设航路首段"
        )


def _default_route_speed_kts(platform: PlatformSpec) -> float:
    """按平台角色或域返回默认巡航速度（节），供单点展开使用。"""
    role = role_by_key(platform.role)
    if role and role.speed_kts[1] > 0:
        return round(0.5 * (role.speed_kts[0] + role.speed_kts[1]), 1)
    if platform.domain == "air":
        return 420.0
    if platform.domain in ("surface", "subsurface"):
        return 15.0
    return 20.0


def _apply_explicit_heading_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """用 Spec 的绝对航向覆盖模型值，并按路线方向词展开或对齐两段航路。"""
    for fact in spec.motion:
        if fact.kind != "heading" or fact.value.get("route_only") is True:
            continue
        heading = float(fact.value["heading_deg"])
        for platform in laydown.platforms:
            if fact.side is None or platform.side == fact.side:
                platform.heading_deg = heading
    _apply_explicit_heading(laydown)

    for fact in spec.motion:
        if fact.kind != "heading" or fact.value.get("route_only") is not True:
            continue
        heading = float(fact.value["heading_deg"])
        for platform in laydown.platforms:
            if fact.side is not None and platform.side != fact.side:
                continue
            if (
                platform.domain == "space"
                or not platform.route
                or platform.heading_deg is not None
                or len(platform.route) >= 3
            ):
                continue
            role = role_by_key(platform.role)
            if platform.domain == "ground" and role is not None and role.speed_kts == (0.0, 0.0):
                continue
            if len(platform.route) == 1:
                start = platform.route[0]
                if start.speed_kts is None:
                    start = start.model_copy(
                        update={"speed_kts": _default_route_speed_kts(platform)}
                    )
                run_km = HEADING_RUN_KM if platform.domain == "air" else 10.0
                lat, lon = destination(start.lat, start.lon, heading, run_km)
                end = start.model_copy(update={"lat": lat, "lon": lon, "speed_kts": None})
                platform.route = [start, end]
                laydown.auto_notes.append(
                    f"{platform.name} 按需求方向 {heading:g}° 补齐 {run_km:g} km 航路"
                )
            else:
                start, second = platform.route[0], platform.route[1]
                current = _point_bearing(start.lat, start.lon, second.lat, second.lon)
                if _angle_diff(current, heading) > 15.0:
                    length = max(
                        _point_distance(start.lat, start.lon, second.lat, second.lon),
                        1.0,
                    )
                    lat, lon = destination(start.lat, start.lon, heading, length)
                    platform.route[1] = second.model_copy(update={"lat": lat, "lon": lon})
                    laydown.auto_notes.append(
                        f"{platform.name} 按需求方向 {heading:g}° 调整航路方向"
                    )


DIRECTED_ATTACK_KEYS = ("targeted_attack", "detect_and_counterattack")
HIGH_VALUE_TARGET_ROLES = (
    "awacs", "command_post", "tanker", "carrier", "radar_site", "sam_site", "ew_station",
)
DIRECTED_TARGET_RUN_MARGIN_KM = 10.0


def _fact_value(fact) -> dict:
    value = getattr(fact, "value", None)
    return value if isinstance(value, dict) else {}


def _legacy_motion_facts(requirement: str) -> list:
    from afsim_lg.domain.requirement.extract_motion_timing import extract_motion
    return extract_motion(requirement)


def _legacy_relation_facts(requirement: str) -> list:
    from afsim_lg.domain.requirement.extract_scene import extract_relations
    return extract_relations(requirement)


def _legacy_tactic_facts(requirement: str) -> list:
    from afsim_lg.domain.requirement.extract_tactics import extract_tactics
    return extract_tactics(requirement)


def _explicit_heading_map(laydown: Laydown, motion_facts) -> dict[str, float]:
    """需求显式声明航向（绝对朝向/路线方向）的阵营 → 航向度数。

    只汇总需求级运动事实中的阵营航向；单平台 `heading_deg` 由
    `_normalize_headings_core` 与 `_apply_directed_attack_headings` 逐平台检查，
    不得提升为阵营级航向，避免同阵营单个平台阻断或污染其他平台。
    """
    headings: dict[str, float] = {}
    for fact in motion_facts:
        if getattr(fact, "kind", None) != "heading":
            continue
        heading = _fact_value(fact).get("heading_deg")
        if heading is None:
            continue
        side = getattr(fact, "side", None)
        if side:
            headings[side] = float(heading)
        else:
            for item in laydown.sides:
                headings[item] = float(heading)
    return headings


def _directed_attack_plans(
    laydown: Laydown, tactics
) -> dict[str, tuple[str, str | None]]:
    """从受控战术事实提取 (攻击方 → 目标阵营/目标角色) 计划。"""
    sides = list(laydown.sides)
    plans: dict[str, tuple[str, str | None]] = {}
    if len(sides) < 2:
        return plans
    for key in DIRECTED_ATTACK_KEYS:
        for fact in tactics:
            if getattr(fact, "key", None) != key:
                continue
            attacker = getattr(fact, "side", None)
            if attacker not in sides or attacker in plans:
                continue
            value = _fact_value(fact)
            target_side = value.get("target_side")
            if target_side not in sides or target_side == attacker:
                target_side = next((side for side in sides if side != attacker), None)
            if target_side is None:
                continue
            target_role: str | None = None
            if key == "targeted_attack":
                target_role = value.get("target_role")
                if target_role == "high_value":
                    target_role = next(
                        (
                            role
                            for role in HIGH_VALUE_TARGET_ROLES
                            if any(
                                platform.side == target_side and platform.role == role
                                for platform in laydown.platforms
                            )
                        ),
                        None,
                    )
            plans[attacker] = (target_side, target_role)
    return plans


def _resolved_route_start(platform, routes: dict) -> Waypoint | None:
    route = routes.get(platform.name) or platform.route
    return route[0] if route else None


def _apply_directed_attack_headings(
    laydown: Laydown,
    tactics,
    motion_facts,
    relation_facts,
) -> None:
    """定向/优先打击/迎击类需求无显式航向时，把攻击平台朝向点名目标。

    只改可机动平台（air/surface/subsurface）的航路方向并把首段延伸到目标
    距离之外，绝不挪动起点坐标；显式航向、撤离、绕飞、巡逻与地面/太空平台
    全部豁免。目标角色来自受控战术事实，多平台场景优先对准被点名目标。
    """
    plans = _directed_attack_plans(laydown, tactics)
    if not plans:
        return
    fixed_headings = _explicit_heading_map(laydown, motion_facts)
    routes = resolve_routes(laydown)
    for attacker_side, (target_side, target_role) in plans.items():
        if attacker_side in fixed_headings:
            continue
        if any(
            getattr(fact, "kind", None) in {"detour", "patrol", "turn"}
            and getattr(fact, "side", None) in {None, attacker_side}
            for fact in motion_facts
        ):
            continue
        if any(
            _fact_value(fact).get("motion") == "diverge"
            and _fact_value(fact).get("subject_side") in {None, attacker_side}
            for fact in relation_facts
        ):
            continue
        targets = [
            platform
            for platform in laydown.platforms
            if platform.side == target_side
            and _resolved_route_start(platform, routes) is not None
        ]
        if not targets:
            continue
        if target_role:
            matched = [platform for platform in targets if platform.role == target_role]
            if matched:
                targets = matched
        attackers = [
            platform
            for platform in laydown.platforms
            if platform.side == attacker_side
            and platform.domain not in {"ground", "space"}
            and platform.heading_deg is None
            and _resolved_route_start(platform, routes) is not None
            # 已有多段显式航路与 `_apply_explicit_heading_spec` 同口径豁免，不截断为 2 点
            and len(routes.get(platform.name) or platform.route) < 3
        ]
        armed = [
            platform
            for platform in attackers
            if WEAPON_ITEMS & set(platform.equipment)
        ]
        if armed:
            attackers = armed
        target_entries = [
            (platform, _resolved_route_start(platform, routes))
            for platform in targets
        ]
        for platform in attackers:
            start = _resolved_route_start(platform, routes)
            if start is None:
                continue
            target_platform, target_start = min(
                target_entries,
                key=lambda item: _point_distance(
                    start.lat, start.lon, item[1].lat, item[1].lon
                ),
            )
            distance = _point_distance(
                start.lat, start.lon, target_start.lat, target_start.lon
            )
            if distance < 0.5:
                continue
            heading = _point_bearing(
                start.lat, start.lon, target_start.lat, target_start.lon
            )
            run_km = max(
                HEADING_RUN_KM,
                round(distance + DIRECTED_TARGET_RUN_MARGIN_KM, 3),
            )
            end_lat, end_lon = destination(start.lat, start.lon, heading, run_km)
            start_copy = start.model_copy()
            end = start_copy.model_copy(
                update={"lat": end_lat, "lon": end_lon, "speed_kts": None}
            )
            platform.route = [start_copy, end]
            laydown.auto_notes.append(
                f"{platform.name} 定向接近 {target_platform.name} "
                f"设定航向 {heading:.0f}°（{run_km:.0f} km）"
            )


def _normalize_headings(laydown: Laydown, requirement: str) -> None:
    """把“迎面/追击/撤离”落成航向：按双方相对位置重建航路方向。

    模型给的坐标只决定“在哪”，航向取决于航路点顺序，常常两边同向飞行。
    需求既然写明了相对运动，就按几何关系重建两点的航路，保证矢量朝对。
    定向/优先打击/迎击类需求即使没有相对运动词，也按受控战术点名目标定向。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    motion_facts = _legacy_motion_facts(requirement)
    relation_facts = _legacy_relation_facts(requirement)
    tactics = _legacy_tactic_facts(requirement)
    fixed_headings = _explicit_heading_map(laydown, motion_facts)
    relation = next(
        ((word, kind) for word, kind in HEADING_RELATIONS if word in requirement),
        None,
    )
    if relation and len(laydown.sides) >= 2:
        _normalize_headings_core(laydown, *relation, fixed_headings=fixed_headings)
    _apply_directed_attack_headings(laydown, tactics, motion_facts, relation_facts)


def _normalize_headings_core(
    laydown: Laydown,
    word: str,
    kind: str,
    *,
    fixed_headings: dict[str, float] | None = None,
) -> None:
    """按相对运动种类与当前实例位置重建双方航路。"""
    fixed_headings = fixed_headings or {}
    routes = resolve_routes(laydown)
    starts: dict[str, Waypoint] = {}
    for platform in laydown.platforms:
        route = routes.get(platform.name) or []
        if route:
            starts.setdefault(platform.side, route[0])
    sides = [side for side in laydown.sides if side in starts]
    if len(sides) < 2:
        return
    first, second = starts[sides[0]], starts[sides[1]]
    toward = _point_bearing(first.lat, first.lon, second.lat, second.lon)
    away = (toward + 180) % 360
    if kind == "opposite":
        headings = {sides[0]: toward, sides[1]: away}
    elif kind == "diverge":
        headings = {sides[0]: away, sides[1]: toward}
    else:
        headings = {sides[0]: toward, sides[1]: toward}

    for platform in laydown.platforms:
        # 固定地面站/卫星不生成移动航路
        if platform.domain in {"ground", "space"}:
            continue
        route = routes.get(platform.name) or []
        if not route:
            continue
        explicit_heading = fixed_headings.get(platform.side)
        if explicit_heading is None and platform.heading_deg is not None:
            explicit_heading = float(platform.heading_deg)
        if explicit_heading is not None:
            # 显式航向只补齐单点航路，不覆盖已有多段航路方向
            if len(route) >= 2:
                continue
            start = route[0]
            lat, lon = destination(start.lat, start.lon, explicit_heading, HEADING_RUN_KM)
            end = start.model_copy(update={"lat": lat, "lon": lon, "speed_kts": None})
            platform.route = [start.model_copy(), end]
            continue
        heading = headings.get(platform.side)
        if heading is None:
            continue
        start = route[0]
        lat, lon = destination(start.lat, start.lon, heading, HEADING_RUN_KM)
        end = start.model_copy(update={"lat": lat, "lon": lon, "speed_kts": None})
        platform.route = [start.model_copy(), end]
        laydown.auto_notes.append(
            f"{platform.name} 按“{word}”设定航向 {heading:.0f}°"
        )


def _normalize_headings_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版相对航向；运动词、种类与优先级均来自关系 value。"""
    motion_facts = spec.motion
    relation_facts = spec.relations
    fixed_headings = _explicit_heading_map(laydown, motion_facts)
    fact = min(
        (item for item in spec.relations if item.value.get("motion") is not None),
        key=lambda item: item.value["heading_rank"],
        default=None,
    )
    if fact is not None and len(laydown.sides) >= 2:
        value = fact.value
        kind = {"head_on": "opposite", "pursuit": "same", "diverge": "diverge"}[
            value["motion"]
        ]
        _normalize_headings_core(
            laydown, value["phrase"], kind, fixed_headings=fixed_headings
        )
    _apply_directed_attack_headings(
        laydown, getattr(spec, "tactics", ()), motion_facts, relation_facts
    )


# “前者/后者”是顺序指代：指代对象由前一小句的并列顺序决定，不由模型猜
ORDINAL_WORDS = ("前者", "后者")


# 前后方位换算：相对锚点（另一平台）的航向
ORDINAL_BEARING = {"前方": 0.0, "前出": 0.0, "后方": 180.0, "背后": 180.0, "侧翼": 90.0}


def _ordered_entities(clause: str) -> list[str]:
    """按出现顺序列出一个小句里点名的角色 key，重复相邻项只留一个。

    “1 架预警机和 1 架战斗机” → ["awacs", "fighter"]，供“前者/后者”按位置取用。

    Args:
        clause: 小句原文。

    Returns:
        角色 key 列表；没有可识别角色时为空。
    """
    hits: list[tuple[int, str]] = []
    for role in ROLES:
        for alias in role.aliases:
            if alias.isascii():
                continue
            pos = clause.find(alias)
            while pos >= 0:
                hits.append((pos, role.key))
                pos = clause.find(alias, pos + 1)
    hits.sort()
    ordered: list[str] = []
    for _, key in hits:
        if not ordered or ordered[-1] != key:
            ordered.append(key)
    return ordered


def _apply_ordinal_relative(laydown: Laydown, requirement: str) -> None:
    """把“前者/后者”绑到前一小句并列的平台，并按“前后 N 公里”设相对位置。

    模型拿到“前者在后方 100 公里警戒”只能猜：要么随便挑一个平台当参照，
    要么干脆忽略。指代对象是确定事实——就是前一句里先说的那个——所以由代码
    解出来，再换算成 `relative`，比让 7B 猜可靠。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if not any(word in requirement for word in ORDINAL_WORDS):
        return
    spans = _clause_spans(requirement)
    for index, (start, end) in enumerate(spans):
        clause = requirement[start:end]
        word = next((item for item in ORDINAL_WORDS if item in clause), None)
        if not word or index == 0:
            continue
        entities = _ordered_entities(requirement[spans[index - 1][0] : spans[index - 1][1]])
        position = 0 if word == "前者" else 1
        if position >= len(entities):
            continue
        distance = DISTANCE_RE.search(clause)
        direction = next((item for item in ORDINAL_BEARING if item in clause), None)
        if distance is None or direction is None:
            continue
        _apply_ordinal_relative_core(
            laydown,
            word,
            entities[position],
            entities[1 - position] if len(entities) > 1 else None,
            ORDINAL_BEARING[direction],
            float(distance.group(1)),
            distance.group(1),
        )


def _apply_ordinal_relative_core(
    laydown: Laydown,
    word: str,
    target_role_key: str,
    anchor_role_key: str | None,
    relative_bearing: float,
    distance_km: float,
    distance_text: str,
) -> None:
    """把已解析的 ordinal 指代与相对方位落到部署结构。"""
    target_role = role_by_key(target_role_key)
    other_role = role_by_key(anchor_role_key) if anchor_role_key else None
    if target_role is None:
        return
    target = next(
        (
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name)) is target_role
        ),
        None,
    )
    anchor = (
        next(
            (
                platform
                for platform in laydown.platforms
                if (role_by_key(platform.role) or role_by_name(platform.name)) is other_role
            ),
            None,
        )
        if other_role
        else None
    )
    if not target or not anchor:
        return
    heading = _platform_heading(anchor)
    bearing = (heading + relative_bearing) % 360.0
    target.relative = RelativePlacement(
        anchor=anchor.name,
        bearing_deg=bearing,
        distance_km=distance_km,
    )
    laydown.auto_notes.append(
        f"{target.name} 按“{word}”绑定到 {anchor.name} 的 "
        f"{bearing:.0f}° / {distance_text} km"
    )


def _apply_ordinal_relative_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版 ordinal 相对部署；指代、方位与距离只读关系 value。"""
    for fact in sorted(spec.relations, key=lambda item: item.ref.start):
        if fact.relation != "ordinal":
            continue
        value = fact.value
        distance = value.get("distance_km")
        bearing = value.get("bearing_deg")
        if distance is None or bearing is None or not value.get("subject_role"):
            continue
        _apply_ordinal_relative_core(
            laydown,
            value["phrase"],
            value["subject_role"],
            value.get("anchor_role"),
            bearing,
            distance,
            value.get("distance_text") or f"{distance:g}",
        )


def _platform_heading(platform: PlatformSpec) -> float:
    """平台初始航向：航路首段优先，其次 `heading_deg`，都没有时按正东。"""
    if len(platform.route) >= 2:
        first, second = platform.route[0], platform.route[1]
        return _point_bearing(first.lat, first.lon, second.lat, second.lon)
    if platform.heading_deg is not None:
        return platform.heading_deg
    return 90.0


def _last_role_in(window: str) -> Role | None:
    """窗口里离末尾最近的角色；用于把坐标子句绑到紧邻的角色上。"""
    best: tuple[int, Role] | None = None
    for role in ROLES:
        for alias in role.aliases:
            if alias.isascii():
                continue
            end = window.rfind(alias)
            if end < 0:
                continue
            if best is None or end > best[0]:
                best = (end, role)
    return best[1] if best else None


# 编队展开后最近的一对实例不得低于这个距离（需求没写间距时用）
MIN_ENGAGEMENT_GAP_KM = 1.0


def _avoid_formation_overlap(laydown: Laydown, requirement: str) -> None:
    """编队展开后队尾压到敌方目标上时，把后来声明的一方整体外推。

    `N 辆`按间距展开会向两侧各伸出 (N-1)/2 档，而需求写的“相距 R 公里”
    只约束参照点：实测“8 辆坦克、敌方在正东 3 公里”时队尾正好落在对方
    身上，「初始间距」判 0 km 重叠——这不是需求不合理，是展开没考虑队形
    宽度。这里按实例位置算最近的一对，沿连线把后来的一方外推到需求距离。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    relations = _legacy_relation_facts(requirement)
    facts = [
        fact
        for fact in sorted(relations, key=lambda item: item.ref.start)
        if _fact_value(fact).get("separation_target") is True
    ]
    if facts:
        _avoid_formation_overlap_from_facts(laydown, facts)
        return
    targets = _separation_targets(requirement)
    _avoid_formation_overlap_core(
        laydown,
        targets[0][0] if targets else MIN_ENGAGEMENT_GAP_KM,
        targets[0][1] if targets else None,
    )


def _relative_chain(laydown: Laydown, platform: PlatformSpec) -> list[PlatformSpec]:
    """沿 relative.anchor 向上的依赖链（含自身，遇环截断）。"""
    by_name = {item.name: item for item in laydown.platforms}
    chain: list[PlatformSpec] = []
    seen: set[str] = set()
    current: PlatformSpec | None = platform
    while current is not None and current.name not in seen:
        seen.add(current.name)
        chain.append(current)
        anchor_name = current.relative.anchor if current.relative else None
        current = by_name.get(anchor_name) if anchor_name else None
    return chain


def _ensure_anchor_before(
    laydown: Laydown, moving: PlatformSpec, anchor: PlatformSpec
) -> bool:
    """保证 `anchor` 及其依赖链按“根→叶”排在 `moving` 之前。

    `resolve_routes` 按 `laydown.platforms` 声明顺序解析 `relative.anchor`，
    前向引用会被静默忽略。只在依赖顺序不满足时调整，并尽量保持其他平台原有
    顺序。返回 False 表示把 `moving` 挂到 `anchor` 上会形成依赖环，调用方应改为
    平移 `moving.route`。
    """
    if moving.name == anchor.name:
        return False
    ordered_chain = list(reversed(_relative_chain(laydown, anchor)))
    if any(item.name == moving.name for item in ordered_chain):
        return False
    positions = {item.name: index for index, item in enumerate(laydown.platforms)}
    if any(item.name not in positions for item in ordered_chain):
        return False
    moving_index = positions[moving.name]
    chain_indices = [positions[item.name] for item in ordered_chain]
    if chain_indices == sorted(chain_indices) and all(
        index < moving_index for index in chain_indices
    ):
        return True
    # 只向左移动越界/逆序祖先，绝不右移已在 moving 之前的合法根锚点，以免破坏兄弟引用
    target = moving
    for node in reversed(ordered_chain):
        node_index = next(
            i for i, item in enumerate(laydown.platforms) if item.name == node.name
        )
        target_index = next(
            i for i, item in enumerate(laydown.platforms) if item.name == target.name
        )
        if node_index > target_index:
            item = laydown.platforms.pop(node_index)
            laydown.platforms.insert(target_index, item)
        target = node
    return True


def _translate_route_to(
    laydown: Laydown,
    platform: PlatformSpec,
    lat: float,
    lon: float,
    routes: dict | None = None,
) -> None:
    """把平台解析后的航路整体平移，使首点落到 `(lat, lon)` 并清除 relative。"""
    placed = routes if routes is not None else resolve_routes(laydown)
    route = placed.get(platform.name) or platform.route
    if route:
        dlat = lat - route[0].lat
        dlon = lon - route[0].lon
        platform.route = [
            point.model_copy(update={"lat": point.lat + dlat, "lon": point.lon + dlon})
            for point in route
        ]
    else:
        platform.route = [Waypoint(lat=lat, lon=lon)]
    platform.relative = None


def _avoid_formation_overlap_core(
    laydown: Laydown,
    required: float,
    bearing_hint: float | None,
    *,
    moving_side: str | None = None,
    anchor_side: str | None = None,
) -> None:
    """按最近跨阵营实例对整体外推，避免编队宽度压到目标。"""
    logged: set[str] = set()
    for _ in range(4):
        routes = resolve_routes(laydown)
        points = _instance_points(laydown, routes)
        closest = None
        for index, first in enumerate(points):
            for second in points[index + 1 :]:
                if first[0] == second[0]:
                    continue
                distance = _point_distance(
                    first[2], first[3], second[2], second[3]
                )
                if closest is None or distance < closest[0]:
                    closest = (distance, first, second)
        gun_short_gap = required <= 4.0 and any(
            "gun" in platform.equipment for platform in laydown.platforms
        )
        target_gap = max(0.5, required - 0.01) if gun_short_gap else required
        # 留 10 m 余量：外推后浮点距离常差几厘米，不然会白跑剩下的轮次
        if closest is None or closest[0] >= target_gap - 0.01:
            return
        distance, first, second = closest
        moving_pt, anchor_pt = second, first
        if moving_side is not None and anchor_side is not None:
            if first[0] == moving_side and second[0] == anchor_side:
                moving_pt, anchor_pt = first, second
            elif second[0] == moving_side and first[0] == anchor_side:
                moving_pt, anchor_pt = second, first
        moving = next(
            (
                platform
                for platform in laydown.platforms
                if moving_pt[1] in instance_names(platform)
                and platform.domain != "space"
            ),
            None,
        )
        anchor = next(
            (
                platform
                for platform in laydown.platforms
                if anchor_pt[1] in instance_names(platform) and platform.domain != "space"
            ),
            None,
        )
        if moving is None or anchor is None:
            return
        bearing = (
            bearing_hint
            if bearing_hint is not None
            else _point_bearing(
                anchor_pt[2], anchor_pt[3], moving_pt[2], moving_pt[3]
            )
        )
        lat, lon = destination(moving_pt[2], moving_pt[3], bearing, target_gap - distance)
        # moving_pt 可能是编队中的某个实例而非平台首点：把实例位移换算为平台航路
        # 首点位移，保证平移后该实例恰好落到目标间距处
        moving_route = routes.get(moving.name) or moving.route
        if moving_route:
            lat += moving_route[0].lat - moving_pt[2]
            lon += moving_route[0].lon - moving_pt[3]
        if not _ensure_anchor_before(laydown, moving, anchor):
            # 反向相对依赖会成环：改用绝对航路平移，不制造前向/循环 relative 引用
            _translate_route_to(laydown, moving, lat, lon, routes)
        else:
            placed = resolve_routes(laydown)
            anchor_route = placed.get(anchor.name) or anchor.route
            if not anchor_route:
                return
            relative_bearing = _point_bearing(
                anchor_route[0].lat, anchor_route[0].lon, lat, lon
            )
            relative_distance = _point_distance(
                anchor_route[0].lat, anchor_route[0].lon, lat, lon
            )
            moving.relative = RelativePlacement(
                anchor=anchor.name,
                bearing_deg=relative_bearing,
                distance_km=relative_distance,
            )
        if moving.name not in logged:
            logged.add(moving.name)
            laydown.auto_notes.append(
                f"{moving.name} 队形展开后最近一对只有 {distance:.2f} km，"
                f"整体外推到 {required:g} km"
            )


def _is_explicit_same_side(item) -> bool:
    """关系事实是否显式声明了同阵营锚点（如“蓝方 F-35A 在蓝方预警机正北 30 公里处”）。"""
    value = _fact_value(item)
    anchor_side = value.get("anchor_side")
    anchor_role = value.get("anchor_role")
    return (
        anchor_side is not None
        and anchor_side == value.get("subject_side")
        and anchor_role is not None
        and anchor_role != value.get("subject_role")
    )


def _select_cross_relation(laydown: Laydown, facts):
    """按 subject_side/anchor_side 选取跨阵营关系事实，并给出主体侧/锚点侧。

    口径与 `_apply_requirement_geometry_facts` 一致：优先显式跨阵营 anchor_side，
    其次非显式同阵营且非首声明阵营主体（两边都无显式锚点阵营时以后声明阵营为移动方），
    再其次非显式同阵营任意候选，最后退回首条候选。
    """
    sides = laydown.sides
    if len(sides) < 2:
        # 单阵营部署没有跨阵营外推对象：保留基线口径，只按首条事实距离做同阵营防重叠
        return (facts[0] if facts else None), None, None
    candidates = [
        item for item in facts if _fact_value(item).get("subject_side") in sides
    ]
    non_explicit_same = [
        item for item in candidates if not _is_explicit_same_side(item)
    ]
    cross_fact = (
        next(
            (
                item
                for item in candidates
                if _fact_value(item).get("anchor_side") in sides
                and _fact_value(item).get("anchor_side")
                != _fact_value(item).get("subject_side")
            ),
            None,
        )
        or next(
            (
                item
                for item in non_explicit_same
                if _fact_value(item).get("subject_side") == sides[1]
            ),
            None,
        )
        or (non_explicit_same[0] if non_explicit_same else None)
        or next(
            (
                item
                for item in candidates
                if _fact_value(item).get("subject_side") == sides[1]
            ),
            None,
        )
        or (candidates[0] if candidates else (facts[0] if facts else None))
    )
    if cross_fact is None:
        return None, None, None
    value = _fact_value(cross_fact)
    subject_side = value.get("subject_side")
    if subject_side in sides and len(sides) >= 2:
        moving_side = subject_side
        declared_anchor = value.get("anchor_side")
        if declared_anchor in sides and declared_anchor != moving_side:
            anchor_side = declared_anchor
        else:
            anchor_side = next(
                (side for side in sides if side != moving_side), sides[0]
            )
    else:
        moving_side = anchor_side = None
    return cross_fact, moving_side, anchor_side


def _avoid_formation_overlap_from_facts(laydown: Laydown, facts) -> None:
    """按关系主体侧/锚点侧外推，与红蓝声明顺序无关。"""
    if not facts:
        return
    fact, moving_side, anchor_side = _select_cross_relation(laydown, facts)
    if fact is None:
        return
    value = _fact_value(fact)
    has_same_side_offset = bool(
        anchor_side is not None
        and any(
            item is not fact
            and _fact_value(item).get("subject_side") == anchor_side
            for item in facts
        )
    )
    # 三方及以上：多条不同从属阵营的隐式相对事实各有自己的方位/距离（如蓝方
    # 90°/80 km、绿方 0°/60 km），不能拿第一条关系的方位和距离去推其他阵营；
    # 已各自落位后只按其中的最小需求间距兜底，且不叠加单条关系的方位提示
    implicit_moving_sides = {
        _fact_value(item).get("subject_side")
        for item in facts
        if _is_implicit_primary_relative(item)
        and _fact_value(item).get("subject_side") not in (None, anchor_side)
    }
    if len(implicit_moving_sides) >= 2 and not has_same_side_offset:
        required_multi = min(
            float(_fact_value(item)["distance_km"])
            for item in facts
            if _is_implicit_primary_relative(item)
            and _fact_value(item).get("subject_side") in implicit_moving_sides
        )
        _avoid_formation_overlap_core(laydown, required_multi, None)
        return
    required = (
        MIN_ENGAGEMENT_GAP_KM
        if has_same_side_offset
        else value.get("distance_km", MIN_ENGAGEMENT_GAP_KM)
    )
    _avoid_formation_overlap_core(
        laydown,
        required,
        None if has_same_side_offset else value.get("bearing_deg"),
        moving_side=moving_side,
        anchor_side=anchor_side,
    )


def _avoid_formation_overlap_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版编队重叠修复；多锚点同阵营前出部署时只保底最小防重叠间距。"""
    _avoid_formation_overlap_from_facts(laydown, _separation_facts(spec))


def _apply_targeted_requirement_geometry(laydown: Laydown, facts, tactics) -> bool:
    """定向攻击/迎击类需求：按受控战术把攻击方摆到点名目标的相对方位。"""
    plans = _directed_attack_plans(laydown, tactics)
    if not plans or len(laydown.sides) < 2:
        return False
    handled = False
    for attacker_side, (target_side, target_role) in plans.items():
        relation = next(
            (
                fact
                for fact in facts
                if getattr(fact, "relation", None) in {"separation", "approach"}
                and _fact_value(fact).get("distance_km") is not None
                and _fact_value(fact).get("subject_side") == attacker_side
            ),
            None,
        )
        if relation is None:
            continue
        value = _fact_value(relation)
        _apply_requirement_geometry_core(
            laydown,
            float(value["distance_km"]),
            value.get("bearing_deg"),
            anchor_role=target_role,
            anchor_side=target_side,
            moving_side=attacker_side,
        )
        handled = True
    return handled


def _apply_requirement_geometry(laydown: Laydown, requirement: str) -> None:
    """需求写明“相距/某方向 N 公里”时，把敌对平台按该距离摆到位。

    模型经常忽略相对关系，或干脆不用 `relative` 直接给绝对坐标。既然需求
    已经规定了距离（有时还有方位），就按需求的距离与方位重算位置——比要求
    7B 自己算大圆距离可靠。需求只给距离时沿用模型给的方位。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    tactics = _legacy_tactic_facts(requirement)
    relations = _legacy_relation_facts(requirement)
    facts = [
        fact
        for fact in sorted(relations, key=lambda item: item.ref.start)
        if _fact_value(fact).get("separation_target") is True
    ]
    if facts:
        declared_position_sides = {
            side
            for point in iter_declared_points(requirement)
            if (side := _side_before(requirement, point.start))
        }
        _apply_requirement_geometry_facts(
            laydown,
            facts,
            tactics,
            declared_position_sides=declared_position_sides,
        )
        return
    targets = _separation_targets(requirement)
    if not targets:
        return
    _apply_requirement_geometry_core(laydown, *targets[0])


def _apply_requirement_geometry_core(
    laydown: Laydown,
    distance_target: float,
    bearing_target: float | None,
    *,
    anchor_role: str | None = None,
    anchor_side: str | None = None,
    moving_side: str | None = None,
    anchor_platform: str | None = None,
) -> None:
    """按显式距离与可选方位重算后声明阵营的位置。

    Args:
        laydown: 部署结构，就地修改。
        distance_target: 需求给出的相对距离（km）。
        bearing_target: 需求给出的方位角（度）；None 时沿用当前连线方位。
        anchor_role: 锚点侧优先选用的角色（定向打击点名目标等场景）。
        anchor_side: 显式锚点阵营；缺省按 `laydown.sides` 前两方。
        moving_side: 显式移动阵营；缺省按 `laydown.sides` 前两方。
        anchor_platform: 显式锚点平台名（多条从属关系锚回主锚点平台时用）；
            给定时该平台排在锚点侧首位并强制作为 relative 锚点。
    """
    sides = laydown.sides
    if len(sides) < 2:
        return
    if (
        anchor_side in sides
        and moving_side in sides
        and anchor_side != moving_side
    ):
        anchor_enum, moving_enum = anchor_side, moving_side
    else:
        anchor_enum, moving_enum = sides[0], sides[1]
    moving = [platform for platform in laydown.platforms if platform.side == moving_enum]
    anchors = [platform for platform in laydown.platforms if platform.side == anchor_enum]
    if anchor_role:
        preferred = [platform for platform in anchors if platform.role == anchor_role]
        if preferred:
            anchors = preferred + [platform for platform in anchors if platform not in preferred]
    if anchor_platform:
        matched = next((item for item in anchors if item.name == anchor_platform), None)
        if matched is not None:
            anchors = [matched] + [item for item in anchors if item is not matched]
    if not moving or not anchors:
        return
    placed = resolve_routes(laydown)
    anchor_route = placed.get(anchors[0].name) or anchors[0].route
    moving_route = placed.get(moving[0].name) or moving[0].route
    if not anchor_route or not moving_route:
        return
    bearing = (
        bearing_target
        if bearing_target is not None
        else _point_bearing(
            anchor_route[0].lat,
            anchor_route[0].lon,
            moving_route[0].lat,
            moving_route[0].lon,
        )
    )
    lat, lon = destination(
        anchor_route[0].lat, anchor_route[0].lon, bearing, distance_target
    )
    shift_lat = lat - moving_route[0].lat
    shift_lon = lon - moving_route[0].lon
    for platform in moving:
        # 卫星星下点按需求原文落位，不参与相对距离重算（v1 不支持卫星的相对部署）
        if platform.domain == "space":
            laydown.auto_notes.append(
                f"{platform.name} 是卫星，忽略相对距离重算，星下点保持需求坐标"
            )
            continue
        if platform.relative:
            use_fixed_anchor = bool(anchor_role) or anchor_platform is not None
            anchor_name = anchors[0].name if use_fixed_anchor else platform.relative.anchor
            anchor_obj = (
                anchors[0]
                if use_fixed_anchor
                else next(
                    (item for item in laydown.platforms if item.name == anchor_name),
                    None,
                )
            )
            anchor_route_i = placed.get(anchor_name) or []
            current = placed.get(platform.name) or []
            tolerance_ok = False
            if anchor_route_i and current:
                current_distance = _point_distance(
                    anchor_route_i[0].lat,
                    anchor_route_i[0].lon,
                    current[0].lat,
                    current[0].lon,
                )
                current_bearing = _point_bearing(
                    anchor_route_i[0].lat,
                    anchor_route_i[0].lon,
                    current[0].lat,
                    current[0].lon,
                )
                tolerance_ok = abs(current_distance - distance_target) <= 0.25 * distance_target and (
                    bearing_target is None
                    or _angle_diff(current_bearing, bearing_target) <= 30
                )
            # 点名目标角色或显式锚点平台时，旧 relative 必须确实挂在 anchors[0] 上，
            # 错锚点即便距离/方位恰好落在容差内也要纠正到点名目标
            anchor_ok = (
                platform.relative.anchor == anchors[0].name
                if use_fixed_anchor
                else True
            )
            if anchor_ok and tolerance_ok:
                if anchor_obj is not None and not _ensure_anchor_before(
                    laydown, platform, anchor_obj
                ):
                    # 反向相对依赖成环：改用绝对航路平移
                    if anchor_route_i:
                        fallback_lat, fallback_lon = destination(
                            anchor_route_i[0].lat,
                            anchor_route_i[0].lon,
                            bearing,
                            distance_target,
                        )
                        _translate_route_to(
                            laydown, platform, fallback_lat, fallback_lon, placed
                        )
                continue
            if anchor_obj is not None and not _ensure_anchor_before(
                laydown, platform, anchor_obj
            ):
                if anchor_route_i:
                    fallback_lat, fallback_lon = destination(
                        anchor_route_i[0].lat,
                        anchor_route_i[0].lon,
                        bearing,
                        distance_target,
                    )
                    _translate_route_to(
                        laydown, platform, fallback_lat, fallback_lon, placed
                    )
                    laydown.auto_notes.append(
                        f"{platform.name} 按需求摆到 {anchors[0].name} 的 "
                        f"{bearing:.0f}° / {distance_target:g} km"
                    )
                continue
            # 相对平台的位置由 bearing/distance 决定，平移临时 route 不会写回声明；
            # 直接把相对关系改成需求给定的值，否则方位写反时纠正不生效
            platform.relative = RelativePlacement(
                anchor=anchor_name,
                bearing_deg=bearing,
                distance_km=distance_target,
            )
        else:
            route = placed.get(platform.name) or platform.route
            for point in route:
                point.lat += shift_lat
                point.lon += shift_lon
            platform.route = route
        laydown.auto_notes.append(
            f"{platform.name} 按需求摆到 {anchors[0].name} 的 {bearing:.0f}° / "
            f"{distance_target:g} km"
        )


def _place_same_side_relative(
    laydown: Laydown,
    anchor: PlatformSpec,
    target: PlatformSpec,
    distance_km: float,
    bearing_deg: float | None,
) -> None:
    """将同阵营非主锚点平台按需求方位与距离重算到主锚点相对位置。"""
    if target.domain == "space":
        return
    placed = resolve_routes(laydown)
    anchor_route = placed.get(anchor.name) or anchor.route
    target_route = placed.get(target.name) or target.route
    if not anchor_route or not target_route:
        return
    bearing = (
        bearing_deg
        if bearing_deg is not None
        else _point_bearing(
            anchor_route[0].lat,
            anchor_route[0].lon,
            target_route[0].lat,
            target_route[0].lon,
        )
    )
    current_distance = _point_distance(
        anchor_route[0].lat, anchor_route[0].lon, target_route[0].lat, target_route[0].lon
    )
    current_bearing = _point_bearing(
        anchor_route[0].lat, anchor_route[0].lon, target_route[0].lat, target_route[0].lon
    )
    same_anchor = bool(target.relative and target.relative.anchor == anchor.name)
    if (
        abs(current_distance - distance_km) <= 0.25 * distance_km
        and (bearing_deg is None or _angle_diff(current_bearing, bearing_deg) <= 30)
        and (not target.relative or same_anchor)
    ):
        if target.relative and same_anchor and not _ensure_anchor_before(
            laydown, target, anchor
        ):
            # 反向相对依赖成环：改用绝对航路平移
            lat, lon = destination(
                anchor_route[0].lat, anchor_route[0].lon, bearing, distance_km
            )
            _translate_route_to(laydown, target, lat, lon, placed)
            laydown.auto_notes.append(
                f"{target.name} 与 {anchor.name} 互为相对锚点，改用绝对航路平移"
            )
        return
    # 保证声明顺序中 anchor 及其依赖链位于 target 之前，避免 relative 前向引用
    if not _ensure_anchor_before(laydown, target, anchor):
        lat, lon = destination(
            anchor_route[0].lat, anchor_route[0].lon, bearing, distance_km
        )
        _translate_route_to(laydown, target, lat, lon, placed)
    else:
        if bearing_deg is None:
            placed = resolve_routes(laydown)
            anchor_route = placed.get(anchor.name) or anchor.route
            target_route = placed.get(target.name) or target.route
            if not anchor_route or not target_route:
                return
            bearing = _point_bearing(
                anchor_route[0].lat,
                anchor_route[0].lon,
                target_route[0].lat,
                target_route[0].lon,
            )
        target.relative = RelativePlacement(
            anchor=anchor.name,
            bearing_deg=bearing,
            distance_km=distance_km,
        )
    laydown.auto_notes.append(
        f"{target.name} 按需求摆到 {anchor.name} 的 {bearing:.0f}° / {distance_km:g} km"
    )


def _place_same_side_facts(
    laydown: Laydown,
    facts,
    anchor_side: str,
    *,
    primary_role: str | None = None,
) -> None:
    """按同阵营相对事实摆放非主锚点平台；点名目标角色时优先作为主锚点。"""
    anchor_candidates = laydown.of_side(anchor_side)
    if not anchor_candidates or not facts:
        return
    primary = None
    if primary_role:
        primary = next(
            (p for p in anchor_candidates if p.role == primary_role), None
        )
    anchor = primary or anchor_candidates[0]
    used: set[str] = {anchor.name}
    for fact in facts:
        value = _fact_value(fact)
        if value.get("distance_km") is None:
            continue
        role_key = value.get("subject_role")
        candidate = next(
            (
                p
                for p in anchor_candidates
                if p.name not in used and (not role_key or p.role == role_key)
            ),
            None,
        )
        if candidate is None:
            continue
        used.add(candidate.name)
        _place_same_side_relative(
            laydown,
            anchor,
            candidate,
            value["distance_km"],
            value.get("bearing_deg"),
        )


def _is_implicit_primary_relative(item) -> bool:
    """关系事实是否只是“某阵营在主锚点某方位 N 公里”（未点名别的锚点）。

    与 `_is_explicit_same_side` 互斥：显式同阵营（如“蓝方 F-35 在蓝方预警机
    正北 30 公里”）有独立的锚点角色，不能改锚到主锚点；这里只收
    `anchor_side` 缺省或等于自身、且 `anchor_role` 缺省或只是自身回声的事实。
    """
    if _is_explicit_same_side(item):
        return False
    value = _fact_value(item)
    subject_side = value.get("subject_side")
    if subject_side is None:
        return False
    if value.get("anchor_side") not in (None, subject_side):
        return False
    return value.get("distance_km") is not None


def _place_subordinate_side_relations(
    laydown: Laydown,
    facts,
    *,
    primary_fact,
    primary_anchor_side: str | None,
    primary_moving_side: str | None,
    declared_position_sides=None,
) -> None:
    """三方及以上：把其余从属阵营的隐式相对事实锚回主锚点侧。

    需求只给主锚点（有显式经纬度的一方）坐标、其余阵营用“在正北 N 公里”描述时，
    模型常自行编造近似坐标（实测 `lat=30.3`）或把后一方挂到前一方 `relative` 上。
    主跨阵营关系处理完后，逐条把带距离的从属阵营按需求方位/距离重算到主锚点侧，
    同一从属阵营只处理一次；有显式坐标的阵营以显式坐标为准，不改写。
    """
    sides = laydown.sides
    if len(sides) < 3 or not facts:
        return
    declared = {side for side in (declared_position_sides or ()) if side in sides}
    anchor_side = primary_anchor_side
    if anchor_side not in sides or (declared and anchor_side not in declared):
        anchor_side = next(iter(declared)) if len(declared) == 1 else None
    if anchor_side is None or anchor_side not in sides:
        return
    anchor_candidates = [
        platform for platform in laydown.platforms if platform.side == anchor_side
    ]
    if not anchor_candidates:
        return
    anchor_platform_name = anchor_candidates[0].name
    handled: set[str] = {anchor_side}
    if primary_moving_side:
        handled.add(primary_moving_side)
    for fact in facts:
        if fact is primary_fact or not _is_implicit_primary_relative(fact):
            continue
        value = _fact_value(fact)
        subject_side = value.get("subject_side")
        if subject_side not in sides or subject_side in handled:
            continue
        handled.add(subject_side)
        if subject_side in declared:
            # 该阵营在需求原文有自己的经纬度，以显式坐标为准
            continue
        _apply_requirement_geometry_core(
            laydown,
            float(value["distance_km"]),
            value.get("bearing_deg"),
            anchor_role=None,
            anchor_side=anchor_side,
            moving_side=subject_side,
            anchor_platform=anchor_platform_name,
        )


def _apply_requirement_geometry_facts(
    laydown: Laydown,
    facts,
    tactics,
    *,
    declared_position_sides=None,
) -> None:
    """按结构化关系事实摆放相对位置（Spec 版与 legacy 版共用）。

    Args:
        laydown: 部署结构，就地修改。
        facts: 带距离/方位的相对关系事实列表。
        tactics: 受控战术事实（定向攻击判定用）。
        declared_position_sides: 需求给了显式经纬度的阵营集合（Spec 版来自
            `spec.positions`）；用于三方及以上从属阵营锚回主锚点。
    """
    if not facts:
        return
    sides = laydown.sides
    if len(sides) == 1:
        same_platforms = laydown.of_side(sides[0])
        if len(same_platforms) < 2:
            return
        anchor = same_platforms[0]
        used: set[str] = {anchor.name}
        for fact in facts:
            role_key = fact.value.get("subject_role")
            candidate = next(
                (
                    p
                    for p in same_platforms
                    if p.name not in used and (not role_key or p.role == role_key)
                ),
                next((p for p in same_platforms if p.name not in used), None),
            )
            if candidate is None:
                continue
            used.add(candidate.name)
            _place_same_side_relative(
                laydown,
                anchor,
                candidate,
                fact.value["distance_km"],
                fact.value.get("bearing_deg"),
            )
        return

    plans = _directed_attack_plans(laydown, tactics)
    if plans:
        # 定向打击命中时，被点名目标阵营的同阵营相对事实（如护航机相对预警机）
        # 仍须先摆位；主锚点优先选中被点名目标角色。
        handled_targets: set[str] = set()
        for target_side, target_role in plans.values():
            if target_side in handled_targets:
                continue
            handled_targets.add(target_side)
            same_side_facts = [
                fact
                for fact in facts
                if _fact_value(fact).get("subject_side") == target_side
                and _fact_value(fact).get("anchor_side") in {None, target_side}
                and (
                    target_role is None
                    or _fact_value(fact).get("anchor_role") == target_role
                    or _fact_value(fact).get("subject_role")
                    != _fact_value(fact).get("anchor_role")
                )
            ]
            _place_same_side_facts(
                laydown, same_side_facts, target_side, primary_role=target_role
            )
        if _apply_targeted_requirement_geometry(laydown, facts, tactics):
            return

    cross_fact, moving_side, anchor_side = _select_cross_relation(laydown, facts)
    if cross_fact is None:
        return
    same_side_facts = [
        fact
        for fact in facts
        if fact is not cross_fact
        and _fact_value(fact).get("subject_side") == anchor_side
    ]
    _place_same_side_facts(laydown, same_side_facts, anchor_side)
    value = _fact_value(cross_fact)
    _apply_requirement_geometry_core(
        laydown,
        value["distance_km"],
        value.get("bearing_deg"),
        anchor_role=value.get("anchor_role"),
        anchor_side=anchor_side,
        moving_side=moving_side,
    )
    _place_subordinate_side_relations(
        laydown,
        facts,
        primary_fact=cross_fact,
        primary_anchor_side=anchor_side,
        primary_moving_side=moving_side,
        declared_position_sides=declared_position_sides,
    )


def _apply_requirement_geometry_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版需求几何；支持同阵营+跨阵营多相对锚点与纯同阵营多节点部署。"""
    declared_position_sides = {
        fact.side
        for fact in spec.positions
        if fact.kind in {"point", "region"} and fact.side
    }
    _apply_requirement_geometry_facts(
        laydown,
        _separation_facts(spec),
        getattr(spec, "tactics", ()),
        declared_position_sides=declared_position_sides,
    )


# 巡逻/盘旋：按速度与时长生成闭环跑道航路，避免飞出任务区
PATROL_WORDS = ("巡逻", "盘旋", "警戒", "巡航", "待机")


PATROL_LEG_MIN_KM = 8.0


PATROL_LEG_MAX_KM = 60.0


# 转向：绝对（转向正东）与相对（右转 30 度、掉头）
TURN_ABS_RE = re.compile(
    r"转向\s*(东北|东南|西北|西南|正东|正西|正南|正北|东|南|西|北)方?"
)


TURN_REL_RE = re.compile(r"(左转|右转|向左|向右)\s*(\d+(?:\.\d+)?)\s*度")


UTURN_WORDS = ("掉头",)


# 绕飞：绕过某点，横向让开一段距离
DETOUR_WORDS = ("绕过", "绕开", "绕飞", "避开")


DEFAULT_DETOUR_KM = 30.0


COMPASS = {
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "正东": 90.0, "正西": 270.0, "正南": 180.0, "正北": 0.0,
    "东": 90.0, "南": 180.0, "西": 270.0, "北": 0.0,
}


def _current_heading(route: list[Waypoint]) -> float | None:
    """航路首段的方位角；不足两点时为 None。"""
    if len(route) < 2:
        return None
    return _point_bearing(route[0].lat, route[0].lon, route[1].lat, route[1].lon)


def _apply_turns(laydown: Laydown, requirement: str) -> None:
    """把“转向正东 / 右转 30 度 / 掉头”落到航路。

    需求里的转向是相对态势的动作，模型给不出正确航向，这里按当前航向
    旋转或直接改成绝对方位。带“N 秒后”的写法会先生成一段保持航向的
    航路，再拐弯——用几何距离表达时间，比写 AFSIM 定时命令更直接。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    abs_match = TURN_ABS_RE.search(requirement)
    rel_match = TURN_REL_RE.search(requirement)
    uturn = next((word for word in UTURN_WORDS if word in requirement), None)
    if not (abs_match or rel_match or uturn):
        return
    if abs_match:
        anchor = abs_match.start()
        turn_kind = "absolute"
        heading_target = COMPASS[abs_match.group(1)]
        delta = 0.0
        action = f"转向{abs_match.group(1)}"
    elif rel_match:
        anchor = rel_match.start()
        turn_kind = "relative"
        heading_target = 0.0
        delta = float(rel_match.group(2))
        if rel_match.group(1) in ("左转", "向左"):
            delta = -delta
        action = f"{rel_match.group(1)} {abs(delta):g} 度"
    else:
        anchor = requirement.find(uturn)
        turn_kind = "uturn"
        heading_target = 0.0
        delta = 180.0
        action = "掉头"
    side = _side_before(requirement, anchor)
    # “120 秒后转向” → 先沿当前航向飞 120 秒对应的距离
    hold = re.search(r"(\d+(?:\.\d+)?)\s*秒", requirement[max(0, anchor - 14) : anchor])
    _apply_turns_core(
        laydown, side, turn_kind, heading_target, delta, action,
        float(hold.group(1)) if hold else None,
    )


def _apply_turns_core(
    laydown: Laydown,
    side: str | None,
    turn_kind: str,
    heading_target: float,
    delta: float,
    action: str,
    delay_sec: float | None,
) -> None:
    """把已解析转向动作应用到符合条件的航路。"""
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        route = platform.route
        heading = _current_heading(route)
        # 多于三点说明已经是闭环巡逻航路，改末段会把闭环掰歪
        if heading is None or len(route) > 3:
            continue
        if turn_kind == "absolute":
            new_heading = heading_target
        elif turn_kind == "relative":
            new_heading = (heading + delta) % 360
        else:
            new_heading = (heading + 180) % 360
        speed = route[0].speed_kts or 0.0
        if delay_sec is not None and speed > 0 and len(route) == 2:
            seconds = delay_sec
            hold_km = speed * 0.514444 * seconds / 1000.0
            if hold_km >= 1.0:
                start = route[0]
                lat, lon = destination(start.lat, start.lon, heading, hold_km)
                corner = start.model_copy(
                    update={"lat": lat, "lon": lon, "speed_kts": None}
                )
                lat2, lon2 = destination(lat, lon, new_heading, HEADING_RUN_KM)
                end = start.model_copy(
                    update={"lat": lat2, "lon": lon2, "speed_kts": None}
                )
                platform.route = [start, corner, end]
                laydown.auto_notes.append(
                    f"{platform.name} 先沿 {heading:.0f}° 飞 {seconds:g} 秒"
                    f"（{hold_km:.0f} km），再{action}"
                )
                continue
        previous = route[-2]
        last = route[-1]
        length = max(
            _point_distance(previous.lat, previous.lon, last.lat, last.lon), 10.0
        )
        lat, lon = destination(previous.lat, previous.lon, new_heading, length)
        route[-1] = last.model_copy(update={"lat": lat, "lon": lon})
        laydown.auto_notes.append(
            f"{platform.name} 按“{action}”把航向改为 {new_heading:.0f}°"
        )


def _apply_turns_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版转向；绝对、相对、掉头与延时均读取 MotionFact.value。"""
    turns = [fact for fact in spec.motion if fact.kind == "turn"]
    fact = next(
        (item for item in turns if item.value.get("kind") == "absolute"),
        None,
    ) or next(
        (item for item in turns if item.value.get("kind") == "relative"),
        None,
    ) or next(
        (item for item in turns if item.value.get("kind") == "uturn"),
        None,
    )
    if fact is None:
        return
    value = fact.value
    _apply_turns_core(
        laydown,
        fact.side,
        value["kind"],
        value.get("heading_deg", 0.0),
        value.get("delta_deg", 0.0),
        value["phrase"],
        value.get("delay_sec"),
    )


def _apply_patrol(laydown: Laydown, requirement: str) -> None:
    """需求写“巡逻/盘旋/警戒”时，生成闭环跑道航路。

    两点直线航路在几百秒的仿真里会飞出任务区；闭环航路能让平台始终
    留在需求描述的空域内，也符合“巡逻”的战术含义。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    hit = next(
        ((word, requirement.find(word)) for word in PATROL_WORDS if word in requirement),
        None,
    )
    if not hit:
        return
    # “巡逻，120 秒后转向”已经由分段航路表达时序，再套闭环会把转向抹掉
    suppress_turn = bool(re.search(r"\d+(?:\.\d+)?\s*秒", requirement)) and bool(
        TURN_ABS_RE.search(requirement)
        or TURN_REL_RE.search(requirement)
        or any(word in requirement for word in UTURN_WORDS)
    )
    if suppress_turn:
        return
    _apply_patrol_core(laydown, _side_before(requirement, hit[1]))


def _apply_patrol_core(laydown: Laydown, side: str | None) -> None:
    """按当前速度与想定时长生成闭环巡逻航路。"""
    duration = laydown.duration_sec
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        if platform.domain not in ("air", "surface"):
            continue
        route = platform.route
        speed = route[0].speed_kts if route else None
        if not route or not speed:
            continue
        # 已经是闭环航路就不再重生成（修复轮会把归一化后的结构再送进来）
        if len(route) >= 3 and (
            _point_distance(
                route[0].lat, route[0].lon, route[-1].lat, route[-1].lon
            )
            < 0.1
        ):
            continue
        heading = (
            platform.heading_deg
            if platform.heading_deg is not None
            else (_current_heading(route) or 90.0)
        )
        # 一圈大致等于仿真时长：两条长边 + 两条短边
        distance_km = speed * 0.514444 * duration / 1000.0
        leg = min(max(distance_km / 3.0, PATROL_LEG_MIN_KM), PATROL_LEG_MAX_KM)
        width = min(max(leg * 0.3, 3.0), 20.0)
        start = route[0]
        far = destination(start.lat, start.lon, heading, leg)
        side_point = destination(far[0], far[1], (heading + 90) % 360, width)
        back = destination(side_point[0], side_point[1], (heading + 180) % 360, leg)

        def point(lat: float, lon: float) -> Waypoint:
            return start.model_copy(
                update={"lat": lat, "lon": lon, "speed_kts": None}
            )

        platform.route = [
            start,
            point(*far),
            point(*side_point),
            point(*back),
            point(start.lat, start.lon),
        ]
        laydown.auto_notes.append(
            f"{platform.name} 按巡逻生成 {leg:g}×{width:g} km 闭环航路"
        )


def _apply_patrol_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版巡逻；只读动作事实与结构化抑制标记。"""
    fact = next((item for item in spec.motion if item.kind == "patrol"), None)
    if fact is None or fact.value.get("suppress_turn") is True:
        return
    _apply_patrol_core(laydown, fact.side)


def _apply_detour(laydown: Laydown, requirement: str) -> None:
    """需求写“绕过/绕开”时，给航路加一个横向让开的折线。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    hit = next(((word, requirement.find(word)) for word in DETOUR_WORDS if word in requirement), None)
    if not hit or any(word in requirement for word in PATROL_WORDS):
        return
    word, pos = hit
    clearance_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)", requirement[pos:pos + 24])
    clearance = float(clearance_match.group(1)) if clearance_match else DEFAULT_DETOUR_KM
    _apply_detour_core(laydown, _side_before(requirement, pos), word, clearance)


def _apply_detour_core(
    laydown: Laydown, side: str | None, word: str, clearance: float
) -> None:
    """给原始直线航路插入横向让开点。"""
    obstacle = next(
        (
            platform
            for platform in laydown.platforms
            if platform.side != side and platform.route
        ),
        None,
    )
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        route = platform.route
        # 只处理原始的直线航段；已是绕飞或闭环的形状不重复插点
        if len(route) != 2:
            continue
        start, end = route[0], route[1]
        bearing = _point_bearing(start.lat, start.lon, end.lat, end.lon)
        legs = []
        for ratio in (1.0 / 3.0, 2.0 / 3.0):
            seg_lat = start.lat + (end.lat - start.lat) * ratio
            seg_lon = start.lon + (end.lon - start.lon) * ratio
            best = None
            for sign in (1.0, -1.0):
                lat, lon = destination(
                    seg_lat, seg_lon, (bearing + 90.0 * sign) % 360, clearance
                )
                gap = (
                    _point_distance(lat, lon, obstacle.route[0].lat, obstacle.route[0].lon)
                    if obstacle
                    else 0.0
                )
                if best is None or gap > best[0]:
                    best = (gap, lat, lon)
            legs.append(
                start.model_copy(
                    update={"lat": best[1], "lon": best[2], "speed_kts": None}
                )
            )
        platform.route = [start, legs[0], legs[1], *route[1:]]
        laydown.auto_notes.append(
            f"{platform.name} 按“{word}”横向让开 {clearance:g} km"
        )


def _apply_detour_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版绕飞；动作、净空与巡逻互斥只读 MotionFact.value。"""
    if any(item.kind == "patrol" for item in spec.motion):
        return
    fact = next((item for item in spec.motion if item.kind == "detour"), None)
    if fact is not None:
        value = fact.value
        _apply_detour_core(
            laydown,
            fact.side,
            value["phrase"],
            value.get("clearance_km", DEFAULT_DETOUR_KM),
        )


# 需要待在海上（或水下）的角色；雷达站虽然也是 surface，但就该在陆地
NAVAL_ROLES = frozenset(
    {
        "destroyer",
        "frigate",
        "amphibious",
        "missile_boat",
        "submarine",
        "carrier",
        "recon_ship",
    }
)


def _smooth_route(points: list[Waypoint], rounds: int = 1) -> None:
    """把折线拉顺：内点取前后邻点的加权平均，端点保持不动。

    单点纠偏会把一个航路点横向甩出几十公里，航向在那里出现一个尖角。
    用一次 1-2-1 加权平均把拐点摊到相邻点上，航向变化就回到可飞的量级。

    Args:
        points: 航路点列表，就地修改。
        rounds: 平滑轮数。
    """
    if len(points) < 3:
        return
    for _ in range(rounds):
        source = [(point.lat, point.lon) for point in points]
        for index in range(1, len(points) - 1):
            lat_prev, lon_prev = source[index - 1]
            lat_now, lon_now = source[index]
            lat_next, lon_next = source[index + 1]
            points[index].lat = 0.25 * lat_prev + 0.5 * lat_now + 0.25 * lat_next
            points[index].lon = 0.25 * lon_prev + 0.5 * lon_now + 0.25 * lon_next


def _land_runs(route: list[Waypoint]) -> list[tuple[int, int]]:
    """航路上连续的“在陆地”区间，返回 [start, end) 列表（首点已单独处理）。

    Args:
        route: 航路点列表。

    Returns:
        连续陆地段的半开区间，按出现顺序。
    """
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, point in enumerate(route):
        on_land = index > 0 and is_land(point.lat, point.lon)
        if on_land and start is None:
            start = index
        elif not on_land and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, len(route)))
    return runs


def _nudge_pass(laydown: Laydown) -> int:
    """把落在陆地的**连续航路段**整体挪到最近海面，返回挪动点数。

    逐点各找最近海面会出事：航路穿过半岛时，半岛两侧的点会被分别吸到
    左右两片水，路线变成沿海岸来回折的锯齿。这里改用**整段统一位移**——
    取段内离海最远的那个点的纠偏量，整段一起平移：航路形状不变，只多出
    进出口两个拐角。

    Args:
        laydown: 部署结构，就地修改。

    Returns:
        被挪动的航路点个数。
    """
    placed = resolve_routes(laydown)
    moved = 0
    for platform in laydown.platforms:
        if platform.role not in NAVAL_ROLES:
            continue
        route = placed.get(platform.name) or []
        for start, end in _land_runs(route):
            deepest: tuple[float, float] | None = None
            worst = -1.0
            for index in range(start, end):
                point = route[index]
                water = nearest_water(point.lat, point.lon)
                if not water:
                    continue
                distance = _point_distance(point.lat, point.lon, water[0], water[1])
                if distance > worst:
                    deepest, worst = water, distance
            if deepest is None:
                continue
            delta_lat = deepest[0] - route[start].lat
            delta_lon = deepest[1] - route[start].lon
            for index in range(start, end):
                if index >= len(platform.route):
                    break
                target = platform.route[index]
                target.lat += delta_lat
                target.lon += delta_lon
            moved += end - start
            span = (
                f"航路点 {start + 1}"
                if end - start == 1
                else f"航路点 {start + 1}–{end}"
            )
            laydown.auto_notes.append(
                f"{platform.name} {span} 在陆地，整段挪到最近海面 {worst:.0f} km"
            )
    return moved


def _nudge_route_off_land(laydown: Laydown) -> None:
    """把舰船航路上落在陆地的中途点挪到最近海面，并把折线拉顺。

    整场景平移只保证首点在海上，长航路仍可能横穿半岛或岛屿。这里只动
    **该平台自己的**航路点，其他平台的位置与相互距离不变，因此不会破坏
    需求里的相对几何。纠偏 → 平滑 → 再纠偏，直到整条航路都在水上；
    平滑可能把点推回陆地，所以最后一轮只纠偏，硬约束优先。

    Args:
        laydown: 部署结构，就地修改。
    """
    start_index = len(laydown.auto_notes)
    for _ in range(3):
        if not _nudge_pass(laydown):
            break
        for platform in laydown.platforms:
            if platform.role in NAVAL_ROLES:
                _smooth_route(platform.route, rounds=2)
    _nudge_pass(laydown)
    # 同一个点会在“纠偏 ↔ 平滑”之间来回几次，报告里只留一条说明
    seen: list[str] = []
    kept: list[str] = []
    for note in laydown.auto_notes[start_index:]:
        key = note.split("，整段挪到")[0]
        if key in seen:
            continue
        seen.append(key)
        kept.append(note)
    laydown.auto_notes[start_index:] = kept


def _shift_scenario_to_water(laydown: Laydown) -> None:
    """舰船落在陆地上时，把整个想定平移到最近海面。

    模型默认把战场放在 30N/120E（内陆），舰船会直接压在陆地上。既然需求
    没规定绝对经纬度，就把**全部平台**一起平移，相对距离与方位完全不变，
    只有绝对方位变了——这样既保住需求里的几何关系，又不会让舰船停在陆地。
    平移之后仍可能有中途航路点在陆地，交给 `_nudge_route_off_land` 逐点纠偏。

    Args:
        laydown: 部署结构，就地修改。
    """
    naval = [
        platform for platform in laydown.platforms if platform.role in NAVAL_ROLES
    ]
    if not naval:
        return
    for _ in range(len(naval)):
        placed = resolve_routes(laydown)
        moved = False
        for platform in naval:
            route = placed.get(platform.name) or []
            if not route or not is_land(route[0].lat, route[0].lon):
                continue
            water = nearest_water(route[0].lat, route[0].lon)
            if not water:
                continue
            shift_lat = water[0] - route[0].lat
            shift_lon = water[1] - route[0].lon
            shift_km = _point_distance(
                route[0].lat, route[0].lon, water[0], water[1]
            )
            for item in laydown.platforms:
                # 卫星的星下点是需求点名的绝对位置，不随海面平移
                if item.domain == "space":
                    continue
                for point in item.route:
                    point.lat += shift_lat
                    point.lon += shift_lon
            laydown.auto_notes.append(
                f"{platform.name} 落在陆地，整个想定平移 {shift_km:.0f} km 到海上"
            )
            moved = True
            break
        if not moved:
            break


# 无方位交战：把目标摆到射程的这个比例上，留出接近与武器解锁的余量
ENGAGEMENT_RANGE_RATIO = 0.6


# 需求写明的绝对航向：“朝北飞行”“向东”“正东方向”。不能直接查方位表——
# 表里全是单字（“北”“东”），“30 度北 120 度东”这种坐标也会命中
EXPLICIT_HEADING_RE = re.compile(
    r"(?:朝|向|往)\s*(?:正)?(?:东|南|西|北)(?:方向)?|正(?:东|南|西|北)方向"
)


def _apply_engagement_geometry(laydown: Laydown, requirement: str) -> None:
    """需求要求交战却没给方位时，把双方摆进射程并构造成迎面。

    实测形态：需求写“携带 2 枚空空导弹、射程 50 公里”，模型给两层各画一条
    **同向**航线。距离 40 km、射程 50 km 都满足，但两机同向平飞，导弹没有
    交会几何，验收表现为「火力交战：发射 0 次」——需求没错，缺的是几何。

    只在需求既没给距离、也没给方向词时动手；给了距离的由
    `_apply_requirement_geometry` 负责，给了迎面/追击的由 `_normalize_headings`
    负责，三者不重叠。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if len(laydown.sides) < 2 or _separation_targets(requirement):
        return
    if not any(word in requirement for word in FIRE_WORDS):
        return
    # 交战方：火力词所在小句的阵营；认不出时按先声明的一方
    positions = [requirement.find(word) for word in FIRE_WORDS if word in requirement]
    attacker = _side_before(requirement, min(positions)) if positions else None
    has_relation = any(word in requirement for word, _ in HEADING_RELATIONS)
    has_heading = EXPLICIT_HEADING_RE.search(requirement) is not None
    explicit_sides = {
        side
        for point in iter_declared_points(requirement)
        if (side := _side_before(requirement, point.start)) is not None
    }
    _apply_engagement_geometry_core(
        laydown, attacker, has_relation, has_heading, explicit_sides
    )


def _apply_engagement_geometry_core(
    laydown: Laydown,
    attacker: str | None,
    has_relation: bool,
    has_heading: bool,
    explicit_position_sides: set[str] | None = None,
) -> None:
    """把交战双方摆入射程，并在未指定航向时构造成相向。

    双方都给了明确坐标时直接返回：坐标是硬需求，不能为了“保证交战”
    悄悄改掉；是否打得起来交给验收如实报告。
    """
    sides = list(laydown.sides)
    if attacker not in sides:
        attacker = sides[0]
    target = next((side for side in sides if side != attacker), None)
    if target is None:
        return
    if explicit_position_sides and {attacker, target} <= explicit_position_sides:
        laydown.auto_notes.append(
            f"双方均有明确坐标（{attacker}/{target}），跳过交战几何归一化"
        )
        return
    shooters = [
        platform
        for platform in laydown.platforms
        if platform.side == attacker and WEAPON_ITEMS & set(platform.equipment)
    ]
    if not shooters:
        return
    reach = max(
        (platform.weapon_range_km or DEFAULT_WEAPON_RANGE_KM for platform in shooters)
    )
    want_km = max(reach * ENGAGEMENT_RANGE_RATIO, 3.0)
    routes = resolve_routes(laydown)
    anchor = next(
        (
            (routes.get(platform.name) or platform.route)[0]
            for platform in laydown.platforms
            if platform.side == attacker
            and platform.domain != "space"
            and (routes.get(platform.name) or platform.route)
        ),
        None,
    )
    movers = [
        platform
        for platform in laydown.platforms
        if platform.side == target and platform.domain != "space" and platform.route
    ]
    if anchor is None or not movers:
        return
    first = (routes.get(movers[0].name) or movers[0].route)[0]
    bearing = _point_bearing(anchor.lat, anchor.lon, first.lat, first.lon)
    lat, lon = destination(anchor.lat, anchor.lon, bearing, want_km)
    moved = False
    for platform in movers:
        route = routes.get(platform.name) or platform.route
        shift_lat = lat - route[0].lat
        shift_lon = lon - route[0].lon
        for point in route:
            point.lat += shift_lat
            point.lon += shift_lon
        platform.route = route
        moved = True
    # 航向：需求既没写相对运动、也没写绝对航向时才按相向重建。
    # `HEADING_WORDS` 是方位表（正东/西南…），需求写“朝东飞行”时航向是
    # 需求事实，不能被我们改成相向
    if not has_relation and not has_heading:
        # 相向 = 双方都朝对方飞：交战方沿 bearing（指向目标），
        # 目标方沿 bearing+180（指回交战方）。写反会变成互相飞离，
        # 探测与通信都正常、发射 0 次（踩过）
        toward = bearing
        away = (bearing + 180.0) % 360.0
        for platform in laydown.platforms:
            if platform.domain == "space" or not platform.route:
                continue
            heading = toward if platform.side == attacker else away
            start = platform.route[0]
            end_lat, end_lon = destination(
                start.lat, start.lon, heading, HEADING_RUN_KM
            )
            platform.route = [
                start.model_copy(),
                start.model_copy(
                    update={"lat": end_lat, "lon": end_lon, "speed_kts": None}
                ),
            ]
    if moved:
        laydown.auto_notes.append(
            f"需求要求交战但没给方位：{target} 摆到 {attacker} 的 "
            f"{bearing:.0f}° / {want_km:g} km"
            + (
                ""
                if has_relation or has_heading
                else "，并按相向设定航向"
            )
        )


def _apply_engagement_geometry_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版交战几何；火力、相对运动和显式航向均来自事实字段。"""
    if len(laydown.sides) < 2 or _separation_facts(spec):
        return
    fire_facts = [fact for fact in spec.equipment if fact.item == "fire"]
    if not fire_facts:
        return
    first_fire = min(
        fire_facts,
        key=lambda fact: (
            fact.value["fire_position"]
            if fact.value.get("fire_position") is not None
            else fact.ref.start
        ),
    )
    has_relation = any(fact.value.get("motion") is not None for fact in spec.relations)
    has_heading = any(
        fact.kind == "heading" and fact.value.get("engagement_heading") is True
        for fact in spec.motion
    )
    explicit_sides = {
        fact.side for fact in spec.positions if fact.kind in {"point", "region"} and fact.side
    }
    _apply_engagement_geometry_core(
        laydown,
        first_fire.side,
        has_relation,
        has_heading,
        explicit_sides,
    )


# 需求里表达“相对部署”的词。距离之外还要有方位词，否则“飞行 100 公里”也会被当成相对关系
RELATIVE_WORDS = (
    "相距", "距离", "间隔", "方向", "方位",
    "后方", "前方", "侧翼", "外侧", "内侧", "前出", "背后",
    "东北", "东南", "西北", "西南", "正东", "正西", "正南", "正北",
)


# 小句分隔：逗号也切，才能把“红方巡逻，蓝方在东北 100 公里警戒”分开归因
CLAUSE_SPLIT_RE = re.compile(r"[。；;，,、\n]")


def _clause_spans(requirement: str) -> list[tuple[int, int]]:
    """按中文标点切小句，返回每句的 `[start, end)` 区间。

    保留区间而不是只保留文本：阵营归属要靠 `_side_before` 按原文位置回溯，
    切完再拼回去会丢失位置信息。

    Args:
        requirement: 用户原始需求。

    Returns:
        小句区间列表，按出现顺序。
    """
    spans: list[tuple[int, int]] = []
    start = 0
    for match in CLAUSE_SPLIT_RE.finditer(requirement):
        if match.start() > start:
            spans.append((start, match.start()))
        start = match.end()
    if start < len(requirement):
        spans.append((start, len(requirement)))
    return spans


def _clause_authorizes_relative(clause: str) -> bool:
    """这个小句是否在讲相对部署（有距离，且距离不是传感器指标）。"""
    if not DISTANCE_RE.search(clause):
        return False
    if not any(word in clause for word in RELATIVE_WORDS):
        return False
    # “探测 80 公里”“射程 100 公里”是装备指标，不是平台之间的部署距离
    if any(word in clause for word in RANGE_VERBS):
        return False
    if any(word in clause for word in RANGE_PHRASES):
        return False
    return True


def _relative_grants(requirement: str) -> list[tuple[str | None, str | None]]:
    """需求里被“距离 + 方位”授权的相对部署对象，按（阵营, 角色）给出。

    整份需求一刀切会误伤：一条需求里既有“蓝方预警机在东北 100 公里处”，
    又有只写了绝对坐标的红方机群，前者该保留 relative、后者该丢掉模型自造的
    relative。授权必须落到小句粒度。

    Args:
        requirement: 用户原始需求。

    Returns:
        (阵营或 None, 角色 key 或 None) 列表；小句没点名角色时角色为 None，
        表示该阵营任意平台都可用相对关系。
    """
    grants: list[tuple[str | None, str | None]] = []
    for start, end in _clause_spans(requirement):
        clause = requirement[start:end]
        if not _clause_authorizes_relative(clause):
            continue
        # 用句末位置回溯：阵营词通常写在小句开头（“蓝方 1 架预警机…”）
        side = _side_before(requirement, end)
        roles = [
            role.key
            for role in ROLES
            if any(alias in clause for alias in role.aliases if not alias.isascii())
        ]
        if not roles:
            grants.append((side, None))
            continue
        grants.extend((side, role_key) for role_key in roles)
    return grants


def _relative_granted(
    platform: PlatformSpec, grants: list[tuple[str | None, str | None]]
) -> bool:
    """该平台的 relative 是否被需求授权。"""
    role = role_by_key(platform.role) or role_by_name(platform.name)
    for side, role_key in grants:
        if side is not None and platform.side != side:
            continue
        if role_key is not None and (role is None or role.key != role_key):
            continue
        return True
    return False


def _apply_formation_spacing(laydown: Laydown, requirement: str) -> None:
    """需求写明的编队间距要落到 `spacing_km`，不能只靠模型自己填。

    之前 `_formation_target` 只被「编队间距」检查用来判对错，没有任何一处把
    需求值写进结构：模型填 10 km 就按 10 km 展开，然后检查判“5 km 不符”，
    整条用例白跑。需求值是事实，像弹量与射程一样确定性落地。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    want, side = _formation_target(requirement)
    if not want:
        return
    _apply_formation_spacing_core(laydown, want, side)


def _apply_formation_spacing_core(
    laydown: Laydown, want: float, side: str | None
) -> None:
    """把已抽取的编队间距写到多实例平台。"""
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        if platform.count <= 1 or platform.spacing_km == want:
            continue
        laydown.auto_notes.append(
            f"{platform.name} 编队间距按需求从 {platform.spacing_km:g} km 改为 {want:g} km"
        )
        platform.spacing_km = want


def _apply_formation_spacing_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版编队间距；只取首条 formation_spacing 事实。"""
    fact = next(
        (item for item in sorted(spec.relations, key=lambda fact: fact.ref.start)
         if item.relation == "formation_spacing"),
        None,
    )
    if fact is not None:
        _apply_formation_spacing_core(
            laydown, fact.value["distance_km"], fact.value.get("subject_side")
        )


def _apply_declared_positions(laydown: Laydown, requirement: str) -> None:
    """需求写了绝对坐标时，按子句把对应平台落到需求坐标。"""
    positions: list[tuple[float, float, str | None, str | None]] = []
    for point in iter_declared_points(requirement):
        window = requirement[max(0, point.start - 30) : point.start]
        role = _last_role_in(window)
        positions.append((
            point.lat, point.lon, role.key if role else None,
            _side_before(requirement, point.start),
        ))
    _apply_declared_positions_core(laydown, positions)


def _apply_declared_positions_core(
    laydown: Laydown,
    positions: list[tuple[float, float, str | None, str | None]],
    *,
    allow_theater_pull: bool | None = None,
) -> None:
    """把已抽取坐标按角色与阵营落到平台航路；同一平台多途经点只用首点落位。"""
    if allow_theater_pull is None:
        allow_theater_pull = len(positions) == 1
    anchored: set[str] = set()
    for lat, lon, role_key, side in positions:
        role = role_by_key(role_key) if role_key else None
        if role is None or role.domain == "space":
            continue
        targets = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name)) is role
            and (side is None or platform.side == side)
        ]
        for platform in targets:
            if platform.relative or platform.name in anchored:
                continue
            anchored.add(platform.name)
            if not platform.route:
                platform.route = [Waypoint(lat=lat, lon=lon)]
                laydown.auto_notes.append(
                    f"{platform.name} 未给位置，按需求坐标 {lat:g}N/{lon:g}E 落位"
                )
                continue
            shift_lat = lat - platform.route[0].lat
            shift_lon = lon - platform.route[0].lon
            if abs(shift_lat) < 1e-6 and abs(shift_lon) < 1e-6:
                continue
            for point in platform.route:
                point.lat += shift_lat
                point.lon += shift_lon
            laydown.auto_notes.append(
                f"{platform.name} 按需求坐标 {lat:g}N/{lon:g}E 落位"
            )
    if allow_theater_pull and len(positions) == 1:
        theater_lat, theater_lon, _, _ = positions[0]
        for platform in laydown.platforms:
            if (
                platform.relative
                or platform.name in anchored
                or platform.domain == "space"
                or not platform.route
            ):
                continue
            if (
                _point_distance(
                    platform.route[0].lat,
                    platform.route[0].lon,
                    theater_lat,
                    theater_lon,
                )
                > 200.0
            ):
                shift_lat = theater_lat - platform.route[0].lat
                shift_lon = theater_lon - platform.route[0].lon
                for point in platform.route:
                    point.lat += shift_lat
                    point.lon += shift_lon
                laydown.auto_notes.append(
                    f"{platform.name} 落位偏离战区基准超过 200 km，拉回 {theater_lat:g}N/{theater_lon:g}E"
                )


def _apply_declared_positions_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版绝对坐标落位；坐标、角色和阵营只读 PositionFact.value。"""
    positions: list[tuple[float, float, str | None, str | None]] = []
    seen: set[tuple[int, int]] = set()
    all_spans: set[tuple[int, int]] = set()
    for fact in sorted(spec.positions, key=lambda item: item.ref.start):
        span = (fact.ref.start, fact.ref.end)
        if fact.kind in {"point", "region"}:
            all_spans.add(span)
        if fact.kind != "point" or span in seen:
            continue
        seen.add(span)
        value = fact.value
        positions.append((
            value["lat"], value["lon"], value.get("role_key"), value.get("side")
        ))
    _apply_declared_positions_core(
        laydown, positions, allow_theater_pull=(len(all_spans) == 1)
    )


WEAPON_ITEMS = frozenset(
    {"aam", "sam", "gun", "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm"}
)
