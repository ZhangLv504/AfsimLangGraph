"""编制解析：把“N 个旅下辖 M 个营、K 个连、每连 J 辆”变成可渲染的编成参数。

这一层只做一件确定性的事：从需求原文里认出**旅/团—营—连**三级编成，算出
每个单元有多少实例，供 `build.py` 覆写平台数量、供 `render.py` 生成
`command_chain`。

刻意只支持这一族语法骨架（其余仍走能力边界软拦）：

    [N 个]<兵种>旅/团 [下辖 M 个<兵种>营]，[每营 P 个<兵种>连]，每连 K 辆
    [N 个]<兵种>营 [下辖 M 个<兵种>连]，每连 K 辆
    [N 个]<兵种>连，每连 K 辆

不支持混编营（一个营下辖两种兵种）、合成旅/营（兵种由装备决定）、排/班展开
——这些要么需要跨平台指挥链，要么要先按装备拆兵种，硬做只会把数量算错。
"""

import re
from dataclasses import dataclass

# 中文数字与阿拉伯数字都认；“两”在口语里等价于 2
CN_NUMBERS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
_NUM = r"[0-9]+|[一二两三四五六七八九十]+"

# 兵种词 → 角色 key。词表刻意短：只放当前角色目录里真有对应平台的兵种，
# 防空营/工兵营这类没有对应平台的写法继续被能力边界拦住。
BRANCH_ROLE = {
    "装甲": "tank",
    "坦克": "tank",
    "机步": "ifv",
    "装步": "ifv",
    "机械化步兵": "ifv",
    "步兵": "ifv",
    "炮兵": "spg",
    "自行火炮": "spg",
    "榴弹炮": "spg",
    "火箭炮": "mlrs",
}
_BRANCH = "|".join(sorted(BRANCH_ROLE, key=len, reverse=True))

# 营级：数量 + 兵种 + “营”，后面允许跟“下辖 M 个 X 连”
BATTALION_RE = re.compile(
    rf"(?P<count>{_NUM})\s*个?\s*(?P<branch>{_BRANCH})营"
    rf"(?P<middle>[^。；;\n]{{0,8}}?)(?:下辖|编有|辖|含)\s*"
    rf"(?P<subs>{_NUM})\s*个?\s*(?P<subbranch>{_BRANCH})连"
)
# 旅/团级：数量 + 兵种 + “旅/团”，后面下辖 M 个营
BRIGADE_RE = re.compile(
    rf"(?P<count>{_NUM})\s*个?\s*(?P<branch>{_BRANCH})(?:旅|团)"
    rf"(?P<middle>[^。；;\n]{{0,12}}?)(?:下辖|编有|辖|含)\s*"
    rf"(?P<subs>{_NUM})\s*个?\s*(?P<subbranch>{_BRANCH})营"
)
# 每营多少连：“每营 3 个连”；没写时用 DEFAULT_COMPANIES_PER_BATTALION
PER_BATTALION_RE = re.compile(
    rf"每(?:个)?营\s*(?:下辖|编有|辖|含|装备|配属)?\s*(?P<n>{_NUM})\s*个?\s*"
    rf"(?:{_BRANCH})?连"
)
# 连级：数量 + 兵种 + “连”
COMPANY_RE = re.compile(rf"(?P<count>{_NUM})\s*个?\s*(?P<branch>{_BRANCH})连")
# 每连多少辆/门/台/部
PER_UNIT_RE = re.compile(rf"每(?:个)?连\s*(?:装备|配属|编有|有)?\s*(?P<n>{_NUM})\s*(?:辆|门|台|部)")
# 每营默认连数：需求只给“下辖若干连”但没写数字时的兜底，不参与判定
DEFAULT_COMPANIES_PER_BATTALION = 3


def _number(text: str) -> int:
    """把“3”或“三”换成整数；认不出时返回 0。

    Args:
        text: 数字原文。

    Returns:
        整数值；无法解析时为 0。
    """
    if text.isdigit():
        return int(text)
    if text in CN_NUMBERS:
        return CN_NUMBERS[text]
    # “十三”这类两位写法：只在编制里出现，按十位 + 个位拆
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = CN_NUMBERS.get(head, 1) if head else 1
        ones = CN_NUMBERS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return 0


@dataclass(frozen=True)
class OrgPlan:
    """一条编成计划：某方若干旅/营/连，每连若干辆。"""

    side: str
    role_key: str
    branch: str
    battalions: int
    companies: int
    per_company: int
    # 旅/团数；0 表示需求只写到营或连
    brigades: int = 0
    # 需求原文里的区间，供能力边界与报告引用
    span: tuple[int, int] = (0, 0)

    @property
    def total(self) -> int:
        """总实例数（车辆/炮车数）。"""
        return max(self.battalions, 1) * self.companies * self.per_company

    @property
    def units(self) -> int:
        """连级单元数（营数 × 每营连数）。"""
        return max(self.battalions, 1) * self.companies

    @property
    def battalions_per_brigade(self) -> int:
        """每个旅/团下辖的营数；没有旅级编制时为 0。"""
        return self.battalions // self.brigades if self.brigades else 0

    def detail(self) -> str:
        """写进自动修正说明的一句话。"""
        if self.brigades:
            return (
                f"{self.branch}旅 {self.brigades} 个 × {self.battalions_per_brigade} 营 × "
                f"{self.companies} 连 × 每连 {self.per_company} 辆 = {self.total} 辆"
            )
        if self.battalions:
            return (
                f"{self.branch}营 {self.battalions} 个 × {self.companies} 连 × "
                f"每连 {self.per_company} 辆 = {self.total} 辆"
            )
        return (
            f"{self.branch}连 {self.companies} 个 × 每连 {self.per_company} 辆 "
            f"= {self.total} 辆"
        )


def plan_organizations(requirement: str, side_before) -> list[OrgPlan]:
    """从需求里抽出编成计划（旅/团、营、连三级）。

    只认“旅/团 + 下辖 M 个营”“营 + 下辖 M 个连”“每连 K 辆”这一族写法；
    同一段文本里一个（阵营, 兵种）只取第一次出现的计划，避免“3 个坦克连”
    既被当成营的下辖连又被当成独立连。

    “每连 K 辆”按**就近**原则绑定：一条需求里可以同时有“红方 3 辆/连”和
    “蓝方 4 辆/连”，取全局第一个会把蓝方的数量写错。

    Args:
        requirement: 用户原始需求。
        side_before: 传入 match 起点、返回该处所属阵营的回调（复用
            `domain.rules.quantities._side_before`，保证阵营词口径一致）。

    Returns:
        编成计划列表；没有可识别编成时为空。
    """
    per_matches = list(PER_UNIT_RE.finditer(requirement))
    fallback = _number(per_matches[0].group("n")) if per_matches else 0
    # 旅级写法常常省略“每营几个连”，按编制常识补 3 个连
    per_battalion = PER_BATTALION_RE.search(requirement)
    companies_per_battalion = (
        _number(per_battalion.group("n"))
        if per_battalion
        else DEFAULT_COMPANIES_PER_BATTALION
    )

    # 候选：(start, end, branch, role_key, brigades, battalions, companies)
    candidates: list[tuple[int, int, str, str, int, int, int]] = []
    covered: list[tuple[int, int]] = []

    for match in BRIGADE_RE.finditer(requirement):
        role_key = BRANCH_ROLE.get(match.group("branch")) or BRANCH_ROLE.get(
            match.group("subbranch")
        )
        if not role_key:
            continue
        brigades = _number(match.group("count")) or 1
        per_brigade = max(1, _number(match.group("subs")))
        covered.append(match.span())
        candidates.append(
            (
                match.start(),
                match.end(),
                match.group("branch"),
                role_key,
                brigades,
                brigades * per_brigade,
                max(1, companies_per_battalion),
            )
        )

    for match in BATTALION_RE.finditer(requirement):
        if any(start <= match.start() < end for start, end in covered):
            continue
        role_key = BRANCH_ROLE.get(match.group("branch")) or BRANCH_ROLE.get(
            match.group("subbranch")
        )
        if not role_key:
            continue
        covered.append(match.span())
        candidates.append(
            (
                match.start(),
                match.end(),
                match.group("branch"),
                role_key,
                0,
                _number(match.group("count")) or 1,
                max(1, _number(match.group("subs"))),
            )
        )

    for match in COMPANY_RE.finditer(requirement):
        if any(start <= match.start() < end for start, end in covered):
            continue
        role_key = BRANCH_ROLE.get(match.group("branch"))
        if not role_key:
            continue
        covered.append(match.span())
        candidates.append(
            (
                match.start(),
                match.end(),
                match.group("branch"),
                role_key,
                0,
                0,
                _number(match.group("count")) or 1,
            )
        )
    candidates.sort()
    plans: list[OrgPlan] = []
    seen: set[tuple[str, str, int, int, int]] = set()
    for position, (start, end, branch, role_key, brigades, battalions, companies) in enumerate(
        candidates
    ):
        side = side_before(requirement, start)
        if not side:
            continue
        # 绑定区间：本条候选之后、下一条候选之前（没有下一条时给 40 字窗口）
        limit = candidates[position + 1][0] if position + 1 < len(candidates) else end + 40
        per_company = next(
            (
                _number(match.group("n"))
                for match in per_matches
                if end <= match.start() < limit
            ),
            fallback,
        )
        per_company = per_company or fallback
        if not per_company:
            continue
        key = (side, role_key, brigades, battalions, companies)
        if key in seen:
            continue
        seen.add(key)
        plans.append(
            OrgPlan(
                side=side,
                role_key=role_key,
                branch=branch,
                battalions=battalions,
                companies=companies,
                per_company=per_company,
                brigades=brigades,
                span=(start, end),
            )
        )
    return plans


# 一个营下面可能挂多个“N 个 X 连”，跨度给到 30 字：够覆盖“下辖 2 个坦克连
# 和 1 个机步连”，又不至于跨句把下一段的连算进来
# “合成/混成/联合营”本身就意味着多兵种，不写出兵种连也要挡
MIXED_BATTALION_WORDS = ("合成", "混成", "联合")
MIXED_BATTALION_RE = re.compile(
    rf"(?P<count>{_NUM})\s*个?\s*(?P<branch>{_BRANCH}|{'|'.join(MIXED_BATTALION_WORDS)})"
    rf"营(?P<tail>[^。；;\n]{{0,30}})"
)


def mixed_battalion_span(requirement: str) -> tuple[int, int, str] | None:
    """找出“一个营下辖两种兵种连”的写法。

    `plan_organizations` 会把它拆成两条独立连级计划（“2 个坦克连”和
    “1 个机步连”），数量看着都对，但营级聚合与跨兵种指挥链根本没有——
    合成营/混编营必须由能力边界挡住，不能让“两条连级计划”冒充可展开。

    Args:
        requirement: 用户原始需求。

    Returns:
        (起点, 终点, 原文片断)；不是混编营时返回 None。
    """
    for match in MIXED_BATTALION_RE.finditer(requirement):
        branch = match.group("branch")
        branches = {
            item.group("branch")
            for item in COMPANY_RE.finditer(match.group("tail"))
        }
        if branch in MIXED_BATTALION_WORDS or len(branches) >= 2:
            # 跨度只覆盖“N 个X营”本身：后面的“下辖 M 个连”是另一条独立
            # 判定项，两个都要报，不能互相吞掉
            return match.start(), match.start("tail"), match.group(0)
    return None


# ---- 显式混编营计划（B-3 MVP）----

_MIXED_HEAD_RE = re.compile(
    rf"(?P<count>{_NUM})\s*个?\s*(?P<branch>{_BRANCH}|{'|'.join(MIXED_BATTALION_WORDS)})营"
)
_SENTENCE_END_RE = re.compile(r"[。；;\n]")


@dataclass(frozen=True)
class MixedCompanyGroup:
    """混编营内一个兵种的连数组成。"""

    branch: str
    role_key: str
    companies: int


@dataclass(frozen=True)
class MixedOrgPlan:
    """显式写明各兵种连及每连数量的单个混编营计划（MVP 唯一放行形态）。

    恰好 1 个营、无旅级、至少 2 个不同兵种连组、全局唯一的“每连 K 辆”；
    任一条件不满足都不产生计划，继续走能力边界软拦。
    """

    side: str
    battalion_word: str
    groups: tuple[MixedCompanyGroup, ...]
    per_company: int
    span: tuple[int, int]

    @property
    def total_companies(self) -> int:
        return sum(group.companies for group in self.groups)

    @property
    def total(self) -> int:
        return self.total_companies * self.per_company

    def detail(self) -> str:
        groups = "、".join(
            f"{group.companies} 个{group.branch}连" for group in self.groups
        )
        return (
            f"{self.battalion_word}营下辖 {groups}，每连 {self.per_company} 辆 "
            f"= {self.total} 辆"
        )


def plan_mixed_battalion(requirement: str, side_before) -> MixedOrgPlan | None:
    """从原文认出显式混编营；条件不全时返回 None（保持软拦，绝不猜测构成）。

    判定顺序：单营头（数量恰为 1、无旅/团在同句）→ 下辖分句内至少两个
    不同兵种连组 → 本句“每连 K 辆”恰好一个取值。装备总数式（无连级归属）
    无法通过连组与每连数量两关，自然被排除。
    """
    for match in _MIXED_HEAD_RE.finditer(requirement):
        if (_number(match.group("count")) or 1) != 1:
            continue
        seg_start = max(requirement.rfind(mark, 0, match.start()) for mark in "。；;\n") + 1
        end_match = _SENTENCE_END_RE.search(requirement, match.end())
        seg_end = end_match.start() if end_match else len(requirement)
        if any(word in requirement[seg_start : match.end()] for word in ("旅", "团")):
            continue
        side = side_before(requirement, match.start())
        if not side:
            continue
        tail = requirement[match.end() : seg_end]
        groups: dict[str, MixedCompanyGroup] = {}
        last_end = match.end()
        for company in COMPANY_RE.finditer(tail):
            role_key = BRANCH_ROLE.get(company.group("branch"))
            if role_key is None:
                continue
            companies = _number(company.group("count")) or 1
            existing = groups.get(role_key)
            if existing is None:
                groups[role_key] = MixedCompanyGroup(
                    branch=company.group("branch"),
                    role_key=role_key,
                    companies=companies,
                )
            else:
                groups[role_key] = MixedCompanyGroup(
                    branch=existing.branch,
                    role_key=role_key,
                    companies=existing.companies + companies,
                )
            last_end = max(last_end, match.end() + company.end())
        if len(groups) < 2:
            continue
        per_values: set[int] = set()
        span_end = last_end
        for per in PER_UNIT_RE.finditer(requirement[match.start() : seg_end]):
            value = _number(per.group("n"))
            if value > 0:
                per_values.add(value)
                span_end = max(span_end, match.start() + per.end())
        if len(per_values) != 1:
            continue
        return MixedOrgPlan(
            side=side,
            battalion_word=match.group("branch"),
            groups=tuple(groups.values()),
            per_company=next(iter(per_values)),
            span=(match.start(), span_end),
        )
    return None
