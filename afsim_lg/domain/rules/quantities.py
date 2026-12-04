"""数量规则：平台数量、单位事实与按方覆写。"""

import re

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.organization import OrgPlan, plan_organizations
from afsim_lg.laydown.platforms import MODELS
from afsim_lg.laydown.roles import ROLES, Role, role_by_key, role_by_name
from afsim_lg.laydown.schema import MAX_PLATFORM_COUNT, Laydown, PlatformSpec

SIDE_WORDS = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}
SIDE_ALIASES = {"我方": "red", "敌方": "blue"}
SIDE_TERMS = {
    **{word: side for side, word in SIDE_WORDS.items()},
    **SIDE_ALIASES,
}


# 量词只收“平台个数”用的那几种；枚是弹药数，混进来会把平台数算错
COUNT_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:架|个|部|艘|辆|台|门|颗)")


# 这些量词后面跟的是目标/批次/次数，不是平台，数进来会把数量判错
COUNT_EXCLUDES = ("目标", "批", "波次", "枚", "次", "条", "发", "架次")


CN_NUMBERS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


# 载弹量：“携带 4 枚”“挂载两枚”
MISSILE_QTY_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*枚")


# 武器射程：既认“射程 100 公里”，也认“100 公里内实施打击”
WEAPON_RANGE_RE = re.compile(
    r"(?:射程|打击距离|攻击距离|交战距离|拦截距离)\s*(?:约|为|是)?\s*"
    r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
    r"|(\d+(?:\.\d+)?)\s*(?:公里|千米|km)\s*内[^，。；;]{0,6}?(?:打击|攻击|拦截|发射)"
)


# 平台量词：只认这几种，避免把“2 个目标”“3 批”当成平台数
PLATFORM_CLASSIFIERS = r"(?:架|艘|辆|台|部|门|颗)"


# 这些词后面的数量不是“该方总数”：“每批 2 架”“各 2 架”“其中 2 架”
ROLE_COUNT_EXCLUDES = ("每", "各", "分别", "其中", "另")


# “2 架战斗机”这类“数量 + 量词 + 角色别名”的写法。只收中文别名：
# 英文别名在需求里少见，而且容易和平台名里的英文片段互相误伤。
_ROLE_COUNT_PATTERNS = tuple(
    (
        role.key,
        re.compile(
            rf"(\d+|[一二两三四五六七八九十])\s*{PLATFORM_CLASSIFIERS}\s*"
            + re.escape(alias)
        ),
    )
    for role in ROLES
    for alias in role.aliases
    if not alias.isascii()
)


def _declared_role_counts(requirement: str) -> dict[tuple[str, str], int]:
    """抽取需求里明确写出的“阵营 + 角色 + 数量”。

    只认“N 架/艘/辆/台/部/门 + 角色别名”这一种语序（“红方 2 架战斗机”）。
    带“每/各/分别/其中/另”的数量不是该方总数，直接跳过；“战斗机 2 架”
    这种倒装也跳过——宁可漏检，也不要把含糊写法判成错误。

    Args:
        requirement: 用户原始需求。

    Returns:
        (阵营, 角色 key) → 数量；没有可确定项时为空字典。
    """
    matches: list[tuple[str, str, int, int, str, int]] = []
    for role_key, pattern in _ROLE_COUNT_PATTERNS:
        for match in pattern.finditer(requirement):
            lead = requirement[max(0, match.start() - 3) : match.start()]
            if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                continue
            side = _side_before(requirement, match.start())
            if not side:
                continue
            raw = match.group(1)
            value = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)
            if not value:
                continue
            matches.append((side, role_key, match.start(), match.end(), raw, value))

    counts: dict[tuple[str, str], int] = {}
    # “反坦克导弹发射车”里的“反坦克导弹”会被同一角色的两条别名各命中一次，
    # 不去重就会把“1 辆”读成 2 辆。短别名完全落在长别名里时只保留长的。
    for side, role_key, start, end, raw, value in matches:
        covered = any(
            other_side == side
            and other_role == role_key
            and other_start <= start
            and other_end >= end
            and (other_start < start or other_end > end)
            for other_side, other_role, other_start, other_end, _, _ in matches
        )
        if covered:
            continue
        key = (side, role_key)
        counts[key] = counts.get(key, 0) + value
    # 编制写法里“3 个坦克连”不是 3 辆坦克：编成计划给出的是营×连×每连数量，
    # 必须以它为准，否则 9 辆会被按 3 辆核对直接判失败
    for plan in _organization_plans(requirement):
        counts[(plan.side, plan.role_key)] = plan.total
    return counts


def _missile_quantity(requirement: str) -> int | None:
    """需求写明的单机载弹量（“携带 4 枚”），没写时为 None。"""
    match = MISSILE_QTY_RE.search(requirement)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)


def _side_quantities(requirement: str) -> dict[str, int]:
    """按阵营取弹量（“红方携带 4 枚，蓝方各 2 枚”）。

    只认同一句里“N 枚”前面最近的阵营词；同一阵营出现多次时以第一次为准，
    免得“红方 4 枚…红方主力”这种重复描述把数值改来改去。

    Args:
        requirement: 用户原始需求。

    Returns:
        阵营 → 弹量；没有按方写法时为空字典。
    """
    result: dict[str, int] = {}
    for match in MISSILE_QTY_RE.finditer(requirement):
        side = _side_before(requirement, match.start())
        if not side or side in result:
            continue
        raw = match.group(1)
        value = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)
        if value:
            result[side] = value
    return result


def _weapon_range(requirement: str) -> float | None:
    """需求写明的武器射程（“射程 100 公里”“100 公里内实施打击”）。"""
    match = WEAPON_RANGE_RE.search(requirement)
    if not match:
        return None
    return float(match.group(1) or match.group(2))


# 机型级数量：“2 架歼-20”“1 艘 054A”。角色级写法由 `_ROLE_COUNT_PATTERNS` 负责
def _model_alias_pattern(alias: str) -> str:
    """机型别名的匹配式：中文直接匹配，英文按词边界（F-35 不能命中 F-35A 之外的名字）。

    Args:
        alias: 机型别名。

    Returns:
        正则片段。
    """
    escaped = re.escape(alias)
    if alias.isascii():
        return rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    return escaped


# 机型级数量：“2 架歼-20”“2 架 F-35A”。英文别名必须带词边界，否则
# “F-35”会把“F-35A”也命中一次，两架被数成四架
_MODEL_COUNT_PATTERNS = tuple(
    (
        model,
        re.compile(
            r"(\d+|[一二两三四五六七八九十]+)\s*(?:架|艘|辆|台|部|门|颗|个)\s*"
            + _model_alias_pattern(alias),
            # 别名表是小写，需求里常写 “F-35A”；中文别名不受大小写影响
            re.IGNORECASE,
        ),
    )
    for model in MODELS
    for alias in model.aliases
)


def _declared_units(requirement: str) -> list[tuple[str, str, str | None, int]]:
    """需求点名的平台单元：(阵营, 角色, 机型或 None, 数量)。

    两级粒度：先认“N 架<型号>”，再用角色级计数扣掉已被型号覆盖的部分，
    剩下的才是“N 架<角色>”。这样“2 架歼-20 和 2 架歼-16”不会被再读成
    “4 架战斗机”，也不会漏掉型号。

    Args:
        requirement: 用户原始需求。

    Returns:
        按出现顺序排列的平台单元；没有可确定项时为空。
    """
    hits: list[tuple[int, int, str, str, str | None, int]] = []
    for model, pattern in _MODEL_COUNT_PATTERNS:
        for match in pattern.finditer(requirement):
            lead = requirement[max(0, match.start() - 3) : match.start()]
            if any(word in lead for word in ROLE_COUNT_EXCLUDES):
                continue
            side = _side_before(requirement, match.start())
            if not side:
                continue
            raw = match.group(1)
            value = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)
            if not value:
                continue
            hits.append(
                (match.start(), match.end(), side, model.role, model.key, value)
            )
    # 同一型号的多个别名（“歼-10C”与“歼-10”）会命中同一段文字，长的留下
    kept: list[tuple[int, int, str, str, str | None, int]] = []
    for item in hits:
        covered = any(
            other[2] == item[2]
            and other[4] == item[4]
            and other[0] <= item[0]
            and other[1] >= item[1]
            and (other[0] < item[0] or other[1] > item[1])
            for other in hits
        )
        if not covered:
            kept.append(item)
    kept.sort()
    units: list[tuple[str, str, str | None, int]] = [
        (side, role, model, count) for _, _, side, role, model, count in kept
    ]
    # 角色级：扣掉型号覆盖掉的数量，剩下的才是没点名型号的那部分
    covered_counts: dict[tuple[str, str], int] = {}
    for side, role, _, count in units:
        covered_counts[(side, role)] = covered_counts.get((side, role), 0) + count
    for (side, role), total in _declared_role_counts(requirement).items():
        remainder = total - covered_counts.get((side, role), 0)
        if remainder > 0:
            units.append((side, role, None, remainder))
    return units


def _role_of_platform(platform: PlatformSpec) -> Role | None:
    """平台角色：显式字段优先，其次按平台名猜。"""
    return role_by_key(platform.role) or role_by_name(platform.name)


def _allocate_declared(total: int, weights: list[int]) -> list[int]:
    """把总数按现有声明比例分到多条同型声明上，保证相加正好等于总数。

    按比例取整后会有零头，用最大余数法补齐/回收；每项至少 1，否则会出现
    `count=0` 的非法平台。

    Args:
        total: 需求给的总数。
        weights: 各条声明当前的 count。

    Returns:
        与 `weights` 等长的分配结果。
    """
    if not weights:
        return []
    base = sum(weights) or len(weights)
    raw = [total * weight / base for weight in weights]
    shares = [max(1, int(value)) for value in raw]
    while sum(shares) < total:
        index = max(range(len(raw)), key=lambda k: raw[k] - shares[k])
        shares[index] += 1
    while sum(shares) > total:
        candidates = [k for k in range(len(shares)) if shares[k] > 1]
        if not candidates:
            break
        index = max(candidates, key=lambda k: shares[k])
        shares[index] -= 1
    return shares


def _trim_excess_declarations(
    laydown: Laydown,
    items: list[PlatformSpec],
    want: int,
    label: str,
) -> None:
    """当同角色声明条数多于需求总数时，优先淘汰无型号无资产的冗余声明。"""
    referenced = {
        platform.relative.anchor
        for platform in laydown.platforms
        if platform.relative
    }

    def _sig(platform: PlatformSpec) -> tuple[str | None, str | None]:
        return (platform.model, platform.asset_key)

    while len(items) > want:
        extra = next(
            (
                platform
                for platform in reversed(items)
                if _sig(platform) == (None, None) and platform.name not in referenced
            ),
            None,
        )
        if extra is None:
            counts: dict[tuple[str | None, str | None], int] = {}
            for platform in items:
                sig = _sig(platform)
                counts[sig] = counts.get(sig, 0) + 1
            extra = next(
                (
                    platform
                    for platform in reversed(items)
                    if _sig(platform) != (None, None)
                    and counts[_sig(platform)] > 1
                    and platform.name not in referenced
                ),
                None,
            )
        if extra is None:
            extra = next(
                (
                    platform
                    for platform in reversed(items)
                    if _sig(platform) == (None, None)
                ),
                None,
            )
        if extra is None:
            extra = items[-1]

        items.remove(extra)
        extra_sig = _sig(extra)
        keeper = (
            next((p for p in items if _sig(p) == extra_sig), None)
            if extra_sig != (None, None)
            else None
        ) or items[0]
        if extra.model and not any(p.model == extra.model for p in items) and keeper.model is None:
            keeper.model = extra.model
        if extra.asset_key and not any(p.asset_key == extra.asset_key for p in items) and keeper.asset_key is None:
            keeper.asset_key = extra.asset_key
        for other in laydown.platforms:
            if other.relative and other.relative.anchor == extra.name:
                other.relative.anchor = keeper.name
        referenced = {
            platform.relative.anchor
            for platform in laydown.platforms
            if platform.relative
        }
        laydown.platforms.remove(extra)
        laydown.auto_notes.append(
            f"{extra.name} 与 {keeper.name} 重复声明，按{label} {want} 个合并"
        )

    if len(items) == 1:
        items[0].count = min(want, MAX_PLATFORM_COUNT)
        return
    shares = _allocate_declared(want, [platform.count for platform in items])
    for platform, share in zip(items, shares):
        if platform.count != share:
            laydown.auto_notes.append(
                f"{platform.name} 数量按{label} {want} 个从 {platform.count} 改为 {share}"
            )
            platform.count = share


def _apply_declared_counts(laydown: Laydown, requirement: str) -> None:
    """需求明确写出“N 架/艘/辆 + 角色”时，按需求覆写该（阵营, 角色）的数量。

    模型对数量的偏差有两个方向：把“2 架”写成 4 架（凭空多给），把“4 架”写成
    2 架（漏给）。两种都不该靠“校验失败→重试三轮”解决——需求里的数字是事实，
    直接覆写并留痕，比让 7B 再猜一次可靠。重试只留给“平台根本没解析出来”。

    编成平台（`org_per_unit > 0`）不参与：营×连×每连已经由 `_apply_organization`
    定死，再按“N 架”覆写会把 9 辆改成 3 辆。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    declared = _declared_role_counts(requirement)
    if not declared:
        return
    for (side, role_key), want in sorted(declared.items()):
        role = role_by_key(role_key)
        if role is None or want <= 0:
            continue
        items = [
            platform
            for platform in laydown.platforms
            if platform.side == side
            and platform.domain != "space"
            and platform.org_per_unit == 0
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if not items:
            continue
        actual = sum(platform.count for platform in items)
        if actual == want:
            continue
        label = f"{SIDE_WORDS.get(side, side)}{role.label}"
        if len(items) == 1:
            capped = min(want, MAX_PLATFORM_COUNT)
            laydown.auto_notes.append(
                f"{items[0].name} 数量按需求从 {items[0].count} 改为 {capped}"
                f"（{label} {want} 个）"
            )
            items[0].count = capped
            continue
        if want < len(items):
            # 声明条数已经超过需求总数：优先淘汰无型号冗余声明并留痕，保留不同型号
            _trim_excess_declarations(laydown, items, want, label)
            continue
        shares = _allocate_declared(want, [platform.count for platform in items])
        for platform, share in zip(items, shares):
            if platform.count != share:
                laydown.auto_notes.append(
                    f"{platform.name} 数量按{label} {want} 个从 {platform.count} 改为 {share}"
                )
                platform.count = share


def _apply_commander_hint(laydown: Laydown, requirement: str) -> None:
    """需求点名“负责指挥”时把该平台标成指挥节点。

    指挥节点决定是否输出数据链块，靠模型自己填 `commander` 时经常整方缺失，
    这一项又不会让验收失败，于是静默地少一条链。需求写了就确定性落位。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    if "指挥" not in requirement:
        return
    for match in re.finditer(r"指挥", requirement):
        side = _side_before(requirement, match.start())
        window = requirement[max(0, match.start() - 12) : match.start()]
        role = next(
            (
                item
                for item in ROLES
                for alias in item.aliases
                if not alias.isascii() and alias in window
            ),
            None,
        )
        candidates = [
            platform
            for platform in laydown.platforms
            if side is None or platform.side == side
        ]
        if role is not None:
            candidates = [
                platform
                for platform in candidates
                if (role_by_key(platform.role) or role_by_name(platform.name)) is role
            ]
        if not candidates:
            continue
        target = candidates[0]
        if target.commander:
            continue
        target.commander = True
        laydown.auto_notes.append(f"{target.name} 需求写明负责指挥，标为指挥节点")


def _apply_declared_sides(laydown: Laydown, requirement: str) -> None:
    """角色在需求里只出现一次时，按那一处的阵营词重判平台归属。

    7B 判断阵营靠“离我最近的阵营词”，而不是句子主语：实测“红方 4 架战斗机
    分 2 批进入，每批间隔 40 秒，另派 1 艘护卫舰在 30 度北 122 度东海域”会把
    护卫舰挂到后面才出现的蓝方名下——数量、位置都对，只有阵营错，验收表现
    为“红方护卫舰未找到”。角色只出现一次时阵营没有歧义，按需求改比重试稳。

    角色在两方都存在时跳过：那种写法下“只出现一次”不代表单方所有。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    for role in ROLES:
        positions = {
            match.start()
            for alias in role.aliases
            if not alias.isascii()
            for match in re.finditer(re.escape(alias), requirement)
        }
        if len(positions) != 1:
            continue
        anchor = next(iter(positions))
        side = _side_before(requirement, anchor)
        if not side:
            continue
        members = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        owner_sides = {platform.side for platform in members}
        if len(owner_sides) != 1 or side in owner_sides:
            continue
        wrong = next(iter(owner_sides))
        for platform in members:
            old = platform.name
            platform.side = side
            # 平台名带阵营前缀时跟着改，`relative.anchor` 也一起重指，
            # 否则改名会把相对部署的锚点指向一个不存在的平台
            if old.startswith(f"{wrong}_"):
                new = side + old[len(wrong) :]
                platform.name = new
                for other in laydown.platforms:
                    if other.relative and other.relative.anchor == old:
                        other.relative.anchor = new
            laydown.auto_notes.append(
                f"{platform.name} 需求只在一处提到该角色（{role.label}），"
                f"按该处阵营词从 {wrong} 改判为 {side}"
            )


def _side_before(requirement: str, pos: int) -> str | None:
    """同一句里、关键词之前最近提到的阵营。

    按句号/分号切句而不是按逗号：像“红方战斗机巡逻，120 秒后掉头”这种
    逗号分句里没有阵营，但整句的主语仍是红方；靠逗号切会把动作套给双方。
    """
    sentence = re.split(r"[；;。]", requirement[:pos])[-1]
    hits = [
        (sentence.rfind(word), side)
        for word, side in SIDE_TERMS.items()
        if word in sentence
    ]
    return max(hits)[1] if hits else None


def _organization_plans(requirement: str) -> list[OrgPlan]:
    """需求里的编成计划（阵营 + 兵种 + 营/连/每连数量）。

    独立成函数是为了让数量核对、能力边界与归一化三处用同一份口径——三处
    各写一套正则，迟早出现“边界放行但数量按错的基数核对”的分裂。

    Args:
        requirement: 用户原始需求。

    Returns:
        编成计划列表；没有可识别编成时为空。
    """
    return plan_organizations(requirement, _side_before)


# R3.1：以下规则只读取 RequirementSpec；原文 helper 保留给尚未迁移的规则与验收。
def _organization_plans_from_spec(spec: RequirementSpec) -> list[OrgPlan]:
    """把带来源的编制事实还原为渲染层复用的计划。"""
    return [
        OrgPlan(
            side=fact.side,
            role_key=fact.role_key,
            branch=fact.branch,
            battalions=fact.battalions,
            companies=fact.companies,
            per_company=fact.per_company,
            brigades=fact.brigades,
            span=(fact.ref.start, fact.ref.end),
        )
        for fact in spec.organization
        if not fact.mixed
    ]


def _declared_role_counts_from_spec(
    spec: RequirementSpec,
) -> dict[tuple[str, str], int]:
    """按阵营与角色汇总数量，编制总数仍优先于其中出现的平台数量。"""
    counts: dict[tuple[str, str], int] = {}
    for unit in spec.units:
        if unit.side is None or unit.count is None or unit.role_key == "battalion":
            continue
        key = (unit.side, unit.role_key)
        counts[key] = counts.get(key, 0) + unit.count
    for plan in _organization_plans_from_spec(spec):
        counts[(plan.side, plan.role_key)] = plan.total
    return counts


def _missile_quantity_from_spec(spec: RequirementSpec) -> int | None:
    """第一条明确弹量；未声明时不补默认值。"""
    fact = next(
        (item for item in spec.weapon_params if item.kind == "quantity"),
        None,
    )
    return int(fact.value) if fact is not None else None


def _side_quantities_from_spec(spec: RequirementSpec) -> dict[str, int]:
    """按阵营取首次出现的弹量，保持原文规则的先到先得口径。"""
    result: dict[str, int] = {}
    for fact in spec.weapon_params:
        if fact.kind != "quantity" or fact.side is None or fact.side in result:
            continue
        result[fact.side] = int(fact.value)
    return result


def _weapon_range_from_spec(spec: RequirementSpec) -> float | None:
    """第一条明确武器射程。"""
    fact = next(
        (item for item in spec.weapon_params if item.kind == "range_km"),
        None,
    )
    return float(fact.value) if fact is not None else None


def _declared_units_from_spec(
    spec: RequirementSpec,
) -> list[tuple[str, str, str | None, int]]:
    """从单位事实还原型号单元，再用角色总数扣除型号覆盖部分。"""
    declared = [
        unit
        for unit in spec.units
        if unit.side is not None
        and unit.count is not None
        and unit.role_key != "battalion"
    ]
    units = [
        (unit.side, unit.role_key, unit.model_key, unit.count)
        for unit in declared
        if unit.model_key is not None
    ]
    covered: dict[tuple[str, str], int] = {}
    generic: dict[tuple[str, str], int] = {}
    for unit in declared:
        key = (unit.side, unit.role_key)
        if unit.model_key is not None:
            covered[key] = covered.get(key, 0) + unit.count
        else:
            generic[key] = generic.get(key, 0) + unit.count
    for (side, role), total in _declared_role_counts_from_spec(spec).items():
        remainder = max(0, total - covered.get((side, role), 0))
        unnamed = min(remainder, generic.get((side, role), 0))
        if unnamed:
            units.append((side, role, None, unnamed))
            remainder -= unnamed
        if remainder > 0:
            units.append((side, role, None, remainder))
    return units


def _apply_declared_counts_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版数量覆写；优先级、上限、分配与说明文案保持不变。"""
    declared = _declared_role_counts_from_spec(spec)
    if not declared:
        return
    for (side, role_key), want in sorted(declared.items()):
        role = role_by_key(role_key)
        if role is None or want <= 0:
            continue
        items = [
            platform
            for platform in laydown.platforms
            if platform.side == side
            and platform.domain != "space"
            and platform.org_per_unit == 0
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if not items:
            continue
        actual = sum(platform.count for platform in items)
        if actual == want:
            continue
        label = f"{SIDE_WORDS.get(side, side)}{role.label}"
        if len(items) == 1:
            capped = min(want, MAX_PLATFORM_COUNT)
            laydown.auto_notes.append(
                f"{items[0].name} 数量按需求从 {items[0].count} 改为 {capped}"
                f"（{label} {want} 个）"
            )
            items[0].count = capped
            continue
        if want < len(items):
            _trim_excess_declarations(laydown, items, want, label)
            continue
        shares = _allocate_declared(want, [platform.count for platform in items])
        for platform, share in zip(items, shares):
            if platform.count != share:
                laydown.auto_notes.append(
                    f"{platform.name} 数量按{label} {want} 个从 {platform.count} 改为 {share}"
                )
                platform.count = share


def _apply_commander_hint_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """只按单位事实上的指挥标记选首个对应平台，不扫描原文。"""
    for unit in sorted(
        (item for item in spec.units if item.commander is True),
        key=lambda item: item.ref.start,
    ):
        role = role_by_key(unit.role_key)
        candidates = [
            platform
            for platform in laydown.platforms
            if (unit.side is None or platform.side == unit.side)
            and (
                role is None
                or (role_by_key(platform.role) or role_by_name(platform.name)) is role
            )
            and not platform.commander
        ]
        if not candidates:
            continue
        target = candidates[0]
        target.commander = True
        laydown.auto_notes.append(f"{target.name} 需求写明负责指挥，标为指挥节点")


def _apply_declared_sides_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """角色只在单位事实中出现一次时，按该事实的侧别纠正平台。"""
    for role in ROLES:
        mentions = {
            (unit.ref.start, unit.ref.end)
            for unit in spec.units
            if unit.role_key == role.key and unit.side is not None
        }
        if len(mentions) != 1:
            continue
        side = next(
            unit.side
            for unit in spec.units
            if unit.role_key == role.key and unit.side is not None
        )
        if not side:
            continue
        members = [
            platform
            for platform in laydown.platforms
            if (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        owner_sides = {platform.side for platform in members}
        if len(owner_sides) != 1 or side in owner_sides:
            continue
        wrong = next(iter(owner_sides))
        for platform in members:
            old = platform.name
            platform.side = side
            if old.startswith(f"{wrong}_"):
                new = side + old[len(wrong) :]
                platform.name = new
                for other in laydown.platforms:
                    if other.relative and other.relative.anchor == old:
                        other.relative.anchor = new
            laydown.auto_notes.append(
                f"{platform.name} 需求只在一处提到该角色（{role.label}），"
                f"按该处阵营词从 {wrong} 改判为 {side}"
            )
