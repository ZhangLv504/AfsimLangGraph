"""需求抽取层自有的正则、常量与原文解析 helper。

这里的内容从 domain.rules 原样迁入；rules 暂时保留旧实现，避免改变部署行为。
抽取层只依赖本模块与 laydown 目录，不反向依赖 domain.rules。
"""

import re
from typing import NamedTuple

from afsim_lg.constants import SIDE_ALIASES, SIDE_TERMS, SIDE_WORDS
from afsim_lg.domain.requirement.coords import iter_declared_points
from afsim_lg.domain.requirement.model import CapabilityFlagFact
from afsim_lg.laydown.platforms import MODELS
from afsim_lg.laydown.roles import ROLES, Role, role_by_key, role_by_name
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


# ---- quantities ----

CN_NUMBERS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

MISSILE_QTY_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*枚")

COUNT_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:架|个|部|艘|辆|台|门|颗)")
COUNT_EXCLUDES = ("目标", "批", "波次", "枚", "次", "条", "发", "架次")

# 量词后面跟的是这些词时，数到的不是平台：“3 个航路点”“2 个空域”“3 个阶段”。
# 只列多字词：单字词（连/营/旅）会和“防空营”这类平台名互相误伤。
COUNT_NON_PLATFORM_TAILS = COUNT_EXCLUDES + (
    "航路点", "航路", "航线", "空域", "区域", "阶段", "方向",
    "梯队", "波段", "批次", "周期", "任务",
)

# 设施量词：“1 座机场”这类设施数量单独扫描；raw.COUNT_RE 刻意不含座/处/栋（单位
# 事实侧由 extract_units._COUNT_RE 计入 count=1），验收上限再把它补在原文计数上
FACILITY_COUNT_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*(?:座|处|栋)")

WEAPON_RANGE_RE = re.compile(
    r"(?:射程|打击距离|攻击距离|交战距离|拦截距离)\s*(?:约|为|是)?\s*"
    r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
    r"|(\d+(?:\.\d+)?)\s*(?:公里|千米|km)\s*内[^，。；;]{0,6}?(?:打击|攻击|拦截|发射)"
)

PLATFORM_CLASSIFIERS = r"(?:架|艘|辆|台|部|门|颗)"
ROLE_COUNT_EXCLUDES = ("每", "各", "分别", "其中", "另")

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


def _model_alias_pattern(alias: str) -> str:
    """机型别名的匹配式：纯 ASCII 加前后词边界，混合词尾带 ASCII 字母数字加尾部边界。"""
    escaped = re.escape(alias)
    if (
        alias.endswith(("型", "式"))
        and len(alias) >= 2
        and alias[-2].isascii()
        and alias[-2].isalnum()
    ):
        prefix = re.escape(alias[:-1])
        suffix = re.escape(alias[-1])
        if alias[:-1].isascii():
            return rf"(?<![A-Za-z0-9]){prefix}\s*{suffix}"
        return rf"{prefix}\s*{suffix}"
    if alias.isascii():
        return rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    if alias and alias[-1].isascii() and alias[-1].isalnum():
        return rf"{escaped}(?![A-Za-z0-9])"
    return escaped


_MODEL_COUNT_PATTERNS = tuple(
    (
        model,
        re.compile(
            r"(\d+|[一二两三四五六七八九十]+)\s*(?:架|艘|辆|台|部|门|颗|个)\s*"
            + _model_alias_pattern(alias),
            re.IGNORECASE,
        ),
    )
    for model in MODELS
    for alias in model.aliases
)


def _missile_quantity(requirement: str) -> int | None:
    """需求写明的单机载弹量（“携带 4 枚”），没写时为 None。"""
    match = MISSILE_QTY_RE.search(requirement)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)


def _side_quantities(requirement: str) -> dict[str, int]:
    """按阵营取弹量（“红方携带 4 枚，蓝方各 2 枚”）。"""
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


def _side_before(requirement: str, pos: int) -> str | None:
    """同一句里、关键词之前最近提到的阵营。"""
    sentence = re.split(r"[；;。]", requirement[:pos])[-1]
    hits = [
        (sentence.rfind(word), side)
        for word, side in SIDE_TERMS.items()
        if word in sentence
    ]
    return max(hits)[1] if hits else None


def _is_platform_count(requirement: str, match: re.Match) -> bool:
    """字面“N + 量词”是否在数平台，而不是航路点/空域/阶段这类非平台对象。"""
    tail = requirement[match.end() : match.end() + 3]
    if any(word in tail for word in COUNT_NON_PLATFORM_TAILS):
        return False
    lead = requirement[max(0, match.start() - 3) : match.start()]
    return not any(word in lead for word in ("每批", "每波", "每次", "其中", "前者", "后者"))


def extract_platform_count_hint(
    requirement: str,
    capability_flags: list[CapabilityFlagFact] | None = None,
) -> int:
    """原文平台总数提示：解析补位、归一化留痕与验收软告警共用这一份实现。

    编制、地面车辆、完整 IADS 与“各/分别 N 架”这类写法不按平台总数统计，返回 0。
    其余按“N + 平台量词”字面累加，`COUNT_NON_PLATFORM_TAILS` 里的非平台对象不数。

    Args:
        requirement: 用户原始需求。
        capability_flags: 已算好的能力边界事实；为空时现算，避免重复扫描。

    Returns:
        原文数到的平台总数；无法按平台统计时返回 0。
    """
    from afsim_lg.domain.requirement.extract_iads import extract_iads
    from afsim_lg.laydown.organization import plan_organizations

    if capability_flags is None:
        from afsim_lg.domain.requirement.extract_capability import extract_capability_flags

        capability_flags = extract_capability_flags(requirement)
    if any(
        fact.category in {"organization", "ground_vehicle"}
        for fact in capability_flags
    ):
        return 0
    if re.search(
        r"(?:各|分别)\s*(?:为|是|有)?\s*(?:\d+|[一二两三四五六七八九十])\s*"
        r"(?:架|艘|辆|台|部|门|枚)",
        requirement,
    ):
        return 0
    if any(fact.complete for fact in extract_iads(requirement)):
        return 0
    if plan_organizations(requirement, _side_before):
        return 0
    total = 0
    for match in COUNT_RE.finditer(requirement):
        if not _is_platform_count(requirement, match):
            continue
        raw = match.group(1)
        total += int(raw) if raw.isdigit() else CN_NUMBERS[raw]
    return total


def extract_facility_count(requirement: str) -> int:
    """原文按“座/处/栋”声明的设施数量（如“1 座机场”），给验收上限补位。"""
    total = 0
    for match in FACILITY_COUNT_RE.finditer(requirement):
        lead = requirement[max(0, match.start() - 3) : match.start()]
        if any(word in lead for word in ("每", "各", "分别", "其中")):
            continue
        raw = match.group(1)
        total += int(raw) if raw.isdigit() else CN_NUMBERS[raw]
    return total


# ---- geometry ----

DISTANCE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")

SEPARATION_HINTS = (
    "相距", "距离", "间隔", "方向", "方位",
)

RANGE_VERBS = ("探测", "发现", "搜索", "作用")

RANGE_PHRASES = ("射程", "半径", "范围", "作用距离", "探测距离", "最大距离")

DIRECTIONS = {
    "正北": 0.0, "北侧": 0.0, "以北": 0.0,
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "正东": 90.0, "东侧": 90.0, "以东": 90.0,
    "正南": 180.0, "南侧": 180.0, "以南": 180.0,
    "正西": 270.0, "西侧": 270.0, "以西": 270.0,
}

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


def _heading_target(requirement: str) -> tuple[float, int] | None:
    """抽出需求里的绝对朝向，返回 (角度, 匹配位置)；没有时返回 None。"""
    degree = HEADING_DEGREE_RE.search(requirement)
    if degree:
        return float(degree.group(1)) % 360.0, degree.start()
    phrase = HEADING_PHRASE_RE.search(requirement)
    if phrase:
        return HEADING_WORDS[phrase.group(1)], phrase.start()
    return None


# 编队间隔的显式写法：覆盖“编队/队形/保持/机间/舰间/车间距”等常见前缀与米制
# 单位；不含“相距”（跨阵营部署关系）与射程词，避免把武器包线误认成编队间距。
FORMATION_RE = re.compile(
    r"(?:(?:编队|队形|保持|机间|舰间|车间|机|舰|车)\s*)?(?:间距|间隔)\s*"
    r"(?:约|为|是)?\s*(\d+(?:\.\d+)?)\s*(公里|千米|km(?![a-zA-Z])|米|m(?![a-zA-Z]))"
)


def _formation_distance_km(match: re.Match) -> float:
    """把编队间距匹配换算成公里：米 / m 除以 1000，其余单位按公里原值。"""
    value = float(match.group(1))
    return value / 1000.0 if match.group(2) in ("米", "m") else value


def _separation_targets(requirement: str) -> list[tuple[float, float | None]]:
    """抽出需求里的部署间距与方位。"""
    targets: list[tuple[float, float | None]] = []
    for match in DISTANCE_RE.finditer(requirement):
        near = requirement[max(0, match.start() - 4) : match.start()]
        wide = requirement[max(0, match.start() - 8) : match.start()]
        after = requirement[match.end() : match.end() + 4]
        tail = requirement[match.end() : match.end() + 8]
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


FIRE_WORDS = ("导弹", "火力", "打击", "攻击", "反击", "交战", "发射", "开火", "迎击", "拦截", "抗击")

HEADING_RELATIONS = (
    ("迎面", "opposite"),
    ("对飞", "opposite"),
    ("相向", "opposite"),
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

DECLARED_POINT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*([南北])\s*[，,、\s]*(\d+(?:\.\d+)?)\s*度\s*([东西])"
)

PATROL_WORDS = ("巡逻", "盘旋", "警戒", "巡航", "待机")

TURN_ABS_RE = re.compile(
    r"转向\s*(东北|东南|西北|西南|正东|正西|正南|正北|东|南|西|北)方?"
)

TURN_REL_RE = re.compile(r"(左转|右转|向左|向右)\s*(\d+(?:\.\d+)?)\s*度")

UTURN_WORDS = ("掉头",)

DETOUR_WORDS = ("绕过", "绕开", "绕飞", "避开")

COMPASS = {
    "东北": 45.0, "东南": 135.0, "西南": 225.0, "西北": 315.0,
    "正东": 90.0, "正西": 270.0, "正南": 180.0, "正北": 0.0,
    "东": 90.0, "南": 180.0, "西": 270.0, "北": 0.0,
}

EXPLICIT_HEADING_RE = re.compile(
    r"(?:朝|向|往)\s*(?:正)?(?:东|南|西|北)(?:方向)?|正(?:东|南|西|北)方向"
)

ORDINAL_WORDS = ("前者", "后者")

ORDINAL_BEARING = {"前方": 0.0, "前出": 0.0, "后方": 180.0, "背后": 180.0, "侧翼": 90.0}


def _ordered_entities(clause: str) -> list[str]:
    """按出现顺序列出一个小句里点名的角色 key，重复相邻项只留一个。"""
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


CLAUSE_SPLIT_RE = re.compile(r"[。；;，,、\n]")


def _clause_spans(requirement: str) -> list[tuple[int, int]]:
    """按中文标点切小句，返回每句的 `[start, end)` 区间。"""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in CLAUSE_SPLIT_RE.finditer(requirement):
        if match.start() > start:
            spans.append((start, match.start()))
        start = match.end()
    if start < len(requirement):
        spans.append((start, len(requirement)))
    return spans


def _apply_declared_positions(laydown: Laydown, requirement: str) -> None:
    """需求写了绝对坐标时，按子句把对应平台落到需求坐标。"""
    anchored: set[str] = set()
    for point in iter_declared_points(requirement):
        lat = point.lat
        lon = point.lon
        window = requirement[max(0, point.start - 30) : point.start]
        role = _last_role_in(window)
        if role is None or role.domain == "space":
            continue
        side = _side_before(requirement, point.start)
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


# ---- timing ----

TIME_UNITS = {"秒": 1.0, "分钟": 60.0, "分": 60.0, "小时": 3600.0, "时": 3600.0}

TIME_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时)")

TIME_VALUE = r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时)"

# 组合时间表达式：同一时刻的多个单位连写须整体求和，如「1分30秒」「2分钟」「1小时2分」
_COMPOSITE_TIME_PATTERN = (
    r"(?:\d+(?:\.\d+)?\s*(?:小时|时)\s*)?(?:\d+(?:\.\d+)?\s*(?:分钟|分)\s*)?(?:\d+(?:\.\d+)?\s*秒)"
    r"|(?:\d+(?:\.\d+)?\s*(?:小时|时)\s*)?(?:\d+(?:\.\d+)?\s*(?:分钟|分))"
    r"|\d+(?:\.\d+)?\s*(?:小时|时)"
)

_COMPOSITE_TIME_RE = re.compile(_COMPOSITE_TIME_PATTERN)

WAVE_RE = re.compile(
    r"(\d+|[两二三四五六七八九十])\s*个?\s*(?:波次|批次)"
    r"|分\s*(?:为)?\s*(\d+|[两二三四五六七八九十])\s*批"
)

WAVE_INTERVAL_RE = re.compile(r"间隔\s*" + TIME_VALUE)

WAVE_INTERVALS_RE = re.compile(
    r"(?:波次|批次)?(?:分别|依次)?\s*间隔[^。；;]{0,8}?" + TIME_VALUE
    + r"(?:\s*[、,，/和与及]\s*(?:第[一二三四五六七八九十\d]+(?:批|波次)\s*)?(?:间隔\s*)?"
    + TIME_VALUE + r")+"
)

PER_WAVE_RE = re.compile(
    r"每\s*个?\s*(?:批|波次)\s*(?:次|各|有|为|是)?\s*(\d+|[一二两三四五六七八九十])\s*"
    r"(?:架|个|艘|辆|台|部|门)"
)

# 逐批绝对时刻：“第 1 批 30 秒入场”“第 1 批于 30 秒进入”“第 1 波次 30 秒入场”
WAVE_TIME_RE = re.compile(
    r"第\s*(\d+|[一二三四五六七八九十])\s*(?:批|波次|波)[^。；;]{0,8}?" + TIME_VALUE
)

DURATION_RE = re.compile(
    r"(?:仿真|运行|想定|持续)\s*(?:时长|时间)?\s*(?:为|是)?\s*" + TIME_VALUE
)


def _to_seconds(value: float, unit: str) -> float:
    """把需求里的时间单位统一成秒。"""
    return value * TIME_UNITS[unit]


def _composite_seconds(text: str) -> float | None:
    """把组合时间表达式（如「1分30秒」）整体换算成秒；没有任何时间分量时返回 None。"""
    total = 0.0
    found = False
    for value, unit in TIME_TOKEN_RE.findall(text):
        total += _to_seconds(float(value), unit)
        found = True
    return total if found else None


# 单字「分/时」单独成单位时，紧跟这些字构成的是非时间复合词（如分队、时段），须排除。
_BARE_TIME_UNIT_BLOCKERS = frozenset("队舰艇人员支营连排班段区子析解间候速")

# 直接受持续时间语义支配的引入词：其后的时长表达式是持续量而非动作时刻。
_DURATION_CUE_SUFFIXES = (
    "仿真时长", "仿真时间", "运行时长", "运行时间", "持续时长", "持续时间",
    "想定时长", "想定时间", "总时长", "仿真", "运行", "想定",
    "共计", "总计", "一共", "长达", "持续",
)
_GAP_CONNECTIVES = ("然后", "随后", "接着", "紧接着", "开始", "实施", "进行", "触发", "后", "时", "时刻", "并", "且", "再次", "又", "再", "目标")
_BARE_PREFIX_WORDS = ("然后", "随后", "接着", "紧接着", "先", *SIDE_TERMS)

_ANGLE_BEFORE_RE = re.compile(r"\d+(?:\.\d+)?\s*度\s*$")


def _time_match_is_valid(segment: str, start: int, end: int) -> bool:
    """单字「分/时」与度分秒角度须按语境甄别，非时间数值不得冒充时间表达式。

    全称单位（秒/分钟/小时）恒为时间；单字分/时有后续数字分量（组合连写）时为时间，
    紧跟复合词字（队/段/区…）时为非时间，前置定位词（第/在/于）或时长引入语境下例外成立。
    度数紧后的表达式是角度分秒（如北纬 30 度 20 分 00 秒），整体排除。
    """
    if _ANGLE_BEFORE_RE.search(segment[:start]):
        return False
    components = list(TIME_TOKEN_RE.finditer(segment[start:end]))
    if not components:
        return False
    prefix = segment[:start].rstrip(" \t")
    # 「仿真时长 为 2 分」中 为/是 只是系词（可带空格），语境判定须先剥离系词与空格再看引入词
    prefix_core = prefix.rstrip("为是 \t")
    for index, comp in enumerate(components):
        unit = comp.group(2)
        if unit in ("秒", "分钟", "小时"):
            continue
        comp_end = start + comp.end()
        nxt = segment[start + comp.end() : end].lstrip(" \t")[:1] or segment[comp_end:].lstrip(" \t")[:1]
        if nxt.isdigit():
            continue
        if nxt in _BARE_TIME_UNIT_BLOCKERS:
            return False
        if index > 0:
            continue
        if prefix_core.endswith(("第", "在", "于", "时间", "时刻")) or prefix_core.endswith(_DURATION_CUE_SUFFIXES):
            continue
        return False
    return True


def _time_expressions(segment: str) -> list[tuple[float, int, int]]:
    """列出文本片段中的组合时间表达式：[(秒数, 起始下标, 结束下标)]，按出现顺序。"""
    expressions: list[tuple[float, int, int]] = []
    for match in _COMPOSITE_TIME_RE.finditer(segment):
        if not _time_match_is_valid(segment, match.start(), match.end()):
            continue
        seconds = _composite_seconds(match.group(0))
        if seconds is not None:
            expressions.append((seconds, match.start(), match.end()))
    return expressions


def _remove_words(text: str, words) -> str:
    for word in sorted(set(words), key=len, reverse=True):
        text = text.replace(word, "")
    return text.strip(" \t")


_CLAUSE_SEPARATORS = ("，", ",", "。", "；", ";", "\n")
_SENTENCE_SEPARATORS = ("。", "；", ";", "\n")
_TEMPORAL_CLAUSE_MARKERS = (
    "时刻", "时间", "发生在", "发生于", "开始于", "发生", "开始", "定在",
    "在第", "于第", "第", "在", "于", "为", "是", "的", "后", "时",
)


def _pure_temporal_clause(text: str) -> tuple[float, int, int] | None:
    """子句是否只是纯时间状语（无独立主语/事件）：返回其时间表达式 (秒数, 起, 止)。

    依据是结构而非词汇枚举：删去时间表达式与定位标记后子句残余为空。
    如「在第300秒」「时间为第90秒」为纯时间子句；「日志在第90秒自动清除」
    删去后残余「日志自动清除」，不是纯时间子句，不得被相邻事件引用。
    """
    expressions = _time_expressions(text)
    if not expressions:
        return None
    seconds, tstart, tend = expressions[-1]
    # 纯时间子句的表达式须带定位语境：前缀定位词、系词谓语（时间为…）或后缀后/时
    prefix = text[:tstart].rstrip(" \t")
    prefix_core = prefix.rstrip("为是 \t")
    suffix = text[tend:].lstrip(" \t")
    located = (
        prefix.endswith(("第", "在", "于"))
        or prefix_core.endswith(("时间", "时刻"))
        or suffix.startswith(("后", "时", "时刻"))
    )
    if not located:
        return None
    residual = _remove_words(text[:tstart] + text[tend:], _TEMPORAL_CLAUSE_MARKERS)
    if residual:
        return None
    return seconds, tstart, tend


def _is_predicate_time_clause(text: str, tstart: int) -> bool:
    """纯时间子句是谓语式（「时间在第N秒」）还是状语式（「在第N秒」）。

    谓语式以时间/时刻为主语陈述时刻，归属紧邻的前一动作；状语式只是时间
    状语，归属紧随其后的动作。两者位于两动作之间时由此决定唯一归属方向。
    """
    prefix = text[:tstart]
    return "时间" in prefix or "时刻" in prefix


def _classify_pre_segment(segment: str, action_words=()) -> tuple[float, int] | None:
    """单个逗号子句内的前置时刻判定：(秒数, 子句内引句起始)。"""
    expressions = _time_expressions(segment)
    if not expressions:
        return None
    seconds, tstart, tend = expressions[-1]
    gap = segment[tend:]
    if gap.lstrip(" \t").startswith("内"):
        return None
    prefix = segment[:tstart].rstrip(" \t")
    has_di = prefix.endswith("第")
    prefix_core = prefix.rstrip("为是 \t")
    if not has_di and prefix_core.endswith(_DURATION_CUE_SUFFIXES):
        return None
    suffix_marker = gap.lstrip(" \t").startswith(("后", "时", "时刻"))
    if has_di or prefix.endswith(("在", "于")) or suffix_marker:
        quote_start = tstart
        while quote_start > 0 and segment[quote_start - 1] in "在于第 \t":
            quote_start -= 1
        while quote_start < tstart and segment[quote_start] in " \t":
            quote_start += 1
        return seconds, quote_start
    if _remove_words(gap, [*action_words, *_GAP_CONNECTIVES]):
        return None
    bare = segment[:tstart].rstrip(" \t")
    changed = True
    while changed:
        changed = False
        for word in _BARE_PREFIX_WORDS:
            if bare.endswith(word):
                bare = bare[: -len(word)].rstrip(" \t")
                changed = True
    if not bare:
        return seconds, tstart
    return None


def _point_time_before(raw: str, position: int, action_words=()) -> tuple[float, int] | None:
    """动作/事件词之前的绝对时刻：(秒数, 引句起始下标)；无定位时刻时返回 None。

    统一口径供序列动作、转向延迟与变速事件共用，避免不同路径判定不一致：
    - 时刻归属以逗号子句为单位：本子句内的定位时刻（第N…、在/于N…、N…后/时）
      恒成立，时刻与动作之间的主语、修饰语或其他动作词不影响归属；
    - 本子句无时刻时，仅当紧邻的前一子句是纯时间子句（无独立事件）时才可
      向后绑定（如「在第300秒，我方…开火」），含自身事件的子句时刻不外借，
      避免把前一事件的后置时刻误绑到当前事件；
    - 直接受持续时间语义支配的裸时长与「N…内」区间上界不是动作时刻；
    - 无定位标记的裸时刻仅在本子句起始处成立。
    """
    sent_start = max(
        (raw.rfind(sep, 0, position) for sep in _SENTENCE_SEPARATORS),
        default=-1,
    ) + 1
    clause_start = max(
        [sent_start - 1]
        + [raw.rfind(sep, sent_start, position) for sep in _CLAUSE_SEPARATORS]
    ) + 1
    local = raw[clause_start:position]
    found = _classify_pre_segment(local, action_words)
    if found is not None:
        seconds, quote_start = found
        return seconds, clause_start + quote_start
    if clause_start <= sent_start:
        return None
    prev_end = clause_start - 1
    prev_start = max(
        [sent_start - 1]
        + [raw.rfind(sep, sent_start, prev_end) for sep in _CLAUSE_SEPARATORS]
    ) + 1
    pure = _pure_temporal_clause(raw[prev_start:prev_end])
    if pure is None:
        return None
    seconds, tstart, _tend = pure
    # 谓语式纯时间子句若紧跟在另一动作子句之后（如「第一次识别车牌，时间在第10秒，
    # 第二次识别…」），它已是前一动作的后置时刻，不得再向前绑定到当前动作；
    # 状语式纯时间子句（「在第90秒，识别站牌」）则只向前绑定，不受此限
    if (
        prev_start > sent_start
        and action_words
        and _is_predicate_time_clause(raw[prev_start:prev_end], tstart)
    ):
        pp_end = prev_start - 1
        pp_start = max(
            [sent_start - 1]
            + [raw.rfind(sep, sent_start, pp_end) for sep in _CLAUSE_SEPARATORS]
        ) + 1
        if any(word in raw[pp_start:pp_end] for word in action_words):
            return None
    classified = _classify_pre_segment(raw[prev_start:prev_end], action_words)
    if classified is not None:
        return seconds, prev_start + classified[1]
    # 「时间为第N秒」类系词小句：定位由谓语本身给出，引句从时间词起
    quote_start = prev_start + tstart
    while quote_start > prev_start and raw[quote_start - 1] in "在于第为是 \t":
        quote_start -= 1
    while quote_start < prev_start + tstart and raw[quote_start] in " \t":
        quote_start += 1
    return seconds, quote_start


DURATION_COMPOSITE_RE = re.compile(
    r"(?:仿真|运行|想定|持续)\s*(?:时长|时间)?\s*(?:为|是)?\s*("
    + _COMPOSITE_TIME_PATTERN
    + r")"
)


_LATIN_TIME_TOKEN_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(secs|sec|mins|min|hours|hour|hrs|hr|s|m|h)(?![a-z])",
    re.IGNORECASE,
)
_LATIN_TIME_FACTOR = {
    "s": 1.0, "sec": 1.0, "secs": 1.0,
    "m": 60.0, "min": 60.0, "mins": 60.0,
    "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0,
}
_LATIN_DURATION_CUE_RE = re.compile(
    r"(?:仿真|运行|想定|持续)\s*(?:时长|时间)?\s*(?:为|是)?\s*"
)


def _latin_duration_at(requirement: str, position: int) -> tuple[float, int] | None:
    """时长引入语境后的英文（可混中文全称秒）连续分量求和，如「60s」「1min30秒」。"""
    total = 0.0
    found = False
    probe = position
    while probe < len(requirement):
        while probe < len(requirement) and requirement[probe] in " \t":
            probe += 1
        match = _LATIN_TIME_TOKEN_RE.match(requirement, probe)
        if match is not None:
            total += float(match.group(1)) * _LATIN_TIME_FACTOR[match.group(2).lower()]
            found = True
            probe = match.end()
            continue
        cn = TIME_TOKEN_RE.match(requirement, probe)
        if cn is not None and cn.group(2) in ("秒", "分钟", "小时"):
            total += _to_seconds(float(cn.group(1)), cn.group(2))
            found = True
            probe = cn.end()
            continue
        break
    return (total, probe) if found else None


def _duration_match(requirement: str) -> tuple[float, int, int] | None:
    """时长引入命中的 (秒数, 引用起, 引用止)，中文与英文取最早命中者。

   _span 覆盖引入词到最后一个时间分量，供抽取事实引用定位（英文时长同样有引用，
    不再因中文正则失配而整段时机事实丢失）。无引入语境时返回 None。
    """
    candidates: list[tuple[int, float, int, int]] = []
    for match in DURATION_COMPOSITE_RE.finditer(requirement):
        if _time_match_is_valid(requirement, match.start(1), match.end(1)):
            seconds = _composite_seconds(match.group(1))
            if seconds is not None:
                candidates.append((match.start(), seconds, match.start(), match.end()))
    for match in _LATIN_DURATION_CUE_RE.finditer(requirement):
        found = _latin_duration_at(requirement, match.end())
        if found is not None:
            total, token_end = found
            candidates.append((match.start(), total, match.start(), token_end))
    if not candidates:
        return None
    # 同一引入词起点上中英文候选并存时取跨度最长者（「1分钟30s」须整体求和，
    # 不得被只消费中文分量的短候选截断）；不同起点仍按出现顺序取最早者
    candidates.sort(key=lambda item: (item[0], -item[3]))
    _start, seconds, ref_start, ref_end = candidates[0]
    return seconds, ref_start, ref_end


def _duration_target(requirement: str) -> float | None:
    """需求写明仿真时长时返回秒数；没写返回 None。

    中文与英文时长引入语境（仿真/运行/想定/持续）取最早命中者，组合时间
    （如「1分30秒」「1min30秒」）整体求和；无引入语境的事件时刻不冒充时长。
    """
    found = _duration_match(requirement)
    return found[0] if found is not None else None


class WavePlan(NamedTuple):
    """需求里的波次要求；没有分批表述时 `count` 为 None。"""

    count: int | None = None
    interval: float | None = None
    intervals: tuple[float, ...] = ()
    per_wave: int | None = None
    start: float = 0.0


def _wave_interval_list(requirement: str) -> list[float]:
    """需求写了“分别 30 秒和 60 秒”这类逐批间隔时返回序列，否则空列表。"""
    match = WAVE_INTERVALS_RE.search(requirement)
    if not match:
        return []
    return [
        _to_seconds(float(value), unit)
        for value, unit in TIME_TOKEN_RE.findall(match.group(0))
    ]


def _per_wave(requirement: str) -> int | None:
    """需求写“每批 N 架”时返回每批数量，没写时为 None。"""
    match = PER_WAVE_RE.search(requirement)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if raw.isdigit() else CN_NUMBERS.get(raw)


def _wave_absolute_times(requirement: str) -> tuple[float, list[float]]:
    """把逐批绝对时刻换成「首批偏移 + 相邻间隔」。"""
    pairs: list[tuple[int, float]] = []
    for match in WAVE_TIME_RE.finditer(requirement):
        raw = match.group(1)
        index = int(raw) if raw.isdigit() else CN_NUMBERS.get(raw, 0)
        if index:
            pairs.append(
                (index, _to_seconds(float(match.group(2)), match.group(3)))
            )
    if not pairs:
        return 0.0, []
    pairs.sort()
    if len(pairs) == 1:
        index, time = pairs[0]
        if index == 1:
            return time, []
        return (0.0, [time]) if index == 2 else (0.0, [])
    start = pairs[0][1] if pairs[0][0] == 1 else 0.0
    times = [time for _, time in pairs]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    if any(gap < 0 for gap in gaps):
        return 0.0, []
    return start, gaps


def _wave_plan(requirement: str) -> WavePlan:
    """从需求里取出批数、首批时刻、批间隔（固定/逐批/绝对时刻）与每批架数。"""
    start, absolute = _wave_absolute_times(requirement)
    match = WAVE_RE.search(requirement)
    if match:
        raw = next((group for group in match.groups() if group), None)
        count = int(raw) if raw and raw.isdigit() else CN_NUMBERS.get(raw or "", 0)
    else:
        count = 0
    if count < 2 and absolute:
        count = len(absolute) + 1
    if count < 2:
        return WavePlan()
    if absolute:
        return WavePlan(
            count, absolute[0], tuple(absolute), _per_wave(requirement), start
        )
    intervals = _wave_interval_list(requirement)
    if intervals:
        return WavePlan(
            count, intervals[0], tuple(intervals), _per_wave(requirement), start
        )
    interval_match = WAVE_INTERVAL_RE.search(requirement)
    interval = (
        _to_seconds(float(interval_match.group(1)), interval_match.group(2))
        if interval_match
        else None
    )
    return WavePlan(count, interval, (), _per_wave(requirement), start)


SPEED_KMH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米)\s*/\s*(?:小时|时)")

SPEED_EVENT_RE = re.compile(
    r"(?:第|在)?\s*(\d+(?:\.\d+)?)\s*(秒|分钟|分)\s*(?:时|后|时刻)?\s*"
    r"(?:加速|减速|提速|降速|加速到|减速到|"
    r"速度(?:变|改|调整)?(?:为|到))\s*(?:到|至|为)?\s*"
    r"(\d+(?:\.\d+)?)\s*(马赫|Mach|公里/小时|公里每小时|千米/小时|km/h|节|kts?)",
    re.IGNORECASE,
)

_SPEED_CHANGE_RE = re.compile(
    r"(?:加速到|减速到|加速|减速|提速|降速|"
    r"速度(?:变|改|调整)?(?:为|到))\s*(?:到|至|为)?\s*"
    r"(\d+(?:\.\d+)?)\s*(马赫|Mach|公里/小时|公里每小时|千米/小时|km/h|节|kts?)",
    re.IGNORECASE,
)

_SPEED_CHANGE_WORDS = ("加速到", "减速到", "加速", "减速", "提速", "降速", "速度")

MACH_TO_KTS = 573.0


def _speed_events(requirement: str) -> list[tuple[float, float, str, int]]:
    """抽出需求里的中途变速事件。

    时刻经统一的前置时刻判定（`_point_time_before`）取得，与序列动作、转向延迟
    同口径：定位语法引出的时刻成立（主语/修饰语间隔不影响），组合时间整体求和，
    持续时间表达式不冒充变速时刻。
    """
    events: list[tuple[float, float, str, int]] = []
    for match in _SPEED_CHANGE_RE.finditer(requirement):
        found = _point_time_before(requirement, match.start(), _SPEED_CHANGE_WORDS)
        if found is None:
            continue
        seconds, quote_start = found
        value = float(match.group(1))
        unit = match.group(2).lower()
        if unit.startswith(("马赫", "mach")):
            knots = value * MACH_TO_KTS
        elif unit.startswith(("节", "kt")):
            knots = value
        else:
            knots = value / 1.852
        events.append(
            (seconds, round(knots, 1), requirement[quote_start : match.end()], quote_start)
        )
    return events


# ---- equipment ----

EQUIPMENT_WORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("雷达",), ("radar",)),
    (("光电", "红外"), ("eoir",)),
    (("侦察",), ("esm", "eoir")),
    (("干扰", "压制"), ("jammer",)),
    (("数据链", "通信", "组网", "共享"), ("comm",)),
    (("导弹", "火力", "打击", "交战", "发射"), ("aam", "sam", "atgm", "arm", "tbm")),
    (("反辐射", "反辐射导弹", "压制防空", "SEAD"), ("arm",)),
    (("弹道导弹", "战术弹道导弹", "TBM"), ("tbm",)),
    (("迫击炮",), ("mortar",)),
    (("自行高炮", "高射炮", "高炮", "防空炮"), ("spaa",)),
    (("反坦克导弹", "反坦克炮"), ("atgm",)),
)

RADAR_RANGE_RE = re.compile(
    r"(?:探测|发现|作用|搜索)[^，。；;]{0,8}?(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)

EQUIPMENT_TERMS = {
    "jammer": ("干扰", "压制", "电子战", "电子对抗"),
    # “迎击/拦截/抗击”表示要开火：战斗机默认挂弹后靠这几个词放行，
    # 否则“发现目标后迎击”会被当成需求未提及武器，把默认 aam 裁掉
    "aam": (
        "导弹", "空空", "空对空", "火力", "打击", "攻击", "反击", "交战", "发射",
        "开火", "击落", "迎击", "拦截", "抗击",
    ),
    "sam": ("导弹", "地空", "防空", "火力", "打击", "攻击", "反击", "交战", "发射", "开火"),
    "rocket": ("火箭炮", "火箭弹", "齐射"),
    "arm": ("反辐射", "反辐射导弹", "压制防空", "雷达压制", "SEAD"),
    "tbm": ("弹道导弹", "战术弹道导弹", "TBM"),
    "mortar": ("迫击炮",),
    "spaa": ("自行高炮", "高炮", "高射炮", "防空炮"),
    "atgm": ("反坦克导弹", "反坦克炮", "反坦克", "对地攻击", "对地打击", "反装甲", "打坦克"),
}

NEGATION_WORDS = ("不携带", "不带", "不挂", "不装", "不配", "不具备", "没有", "不含")

ONLY_WORDS = ("只携带", "只挂", "只装", "仅有", "只有")

NEGATABLE_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("radar", ("雷达",)),
    ("eoir", ("光电", "红外")),
    ("esm", ("电子侦察", "侦察设备", "ESM")),
    ("comm", ("数据链", "通信", "电台")),
    ("jammer", ("干扰机", "干扰吊舱", "干扰设备", "电子战吊舱")),
    ("aam", ("空空导弹",)),
    ("sam", ("地空导弹", "防空导弹")),
    ("atgm", ("反坦克导弹",)),
    ("arm", ("反辐射导弹", "反辐射")),
    ("tbm", ("弹道导弹", "战术弹道导弹")),
    ("rocket", ("火箭炮", "火箭弹")),
    ("mortar", ("迫击炮",)),
    ("spaa", ("高炮", "高射炮")),
    ("gun", ("主炮", "航炮", "机关炮")),
    ("missile", ("导弹",)),
)

MISSILE_FAMILY = frozenset({"aam", "sam", "atgm", "arm", "tbm"})


def _negatable_in(window: str) -> set[str]:
    """一段文字里提到的装备 key；泛指“导弹”时展开成整个导弹族。"""
    found: set[str] = set()
    generic = False
    for item, terms in NEGATABLE_TERMS:
        if not any(term in window for term in terms):
            continue
        if item == "missile":
            generic = True
        else:
            found.add(item)
    if generic and not (found & MISSILE_FAMILY):
        found |= MISSILE_FAMILY
    return found


# ---- orbit ----

SPACE_ALT_AFTER_RE = re.compile(r"(?:轨道)?高度\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")

SPACE_ALT_BEFORE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)\s*(?:轨道)?高度")

SPACE_INCL_RE = re.compile(r"倾角\s*(\d+(?:\.\d+)?)\s*(?:度|°)")

SPACE_POINT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*北\s*[，,、\s]*(\d+(?:\.\d+)?)\s*度\s*东"
)

SPACE_POINT_CJK_RE = re.compile(
    r"北纬\s*(\d+(?:\.\d+)?)\s*度\s*[，,、\s]*东经\s*(\d+(?:\.\d+)?)\s*度"
)

SPACE_GEO_RE = re.compile(
    r"(地球同步|地球静止|同步轨道|静止轨道|(?<![A-Za-z0-9])GEO(?![A-Za-z0-9]))",
    re.IGNORECASE,
)

SPACE_GEO_LON_RE = re.compile(
    r"(?:定点|固定|定位|位于|在)\s*(?:于)?\s*(\d+(?:\.\d+)?)\s*(?:度|°)\s*"
    r"(东经|西经|东|西)(?:上空|附近|定点)?"
)

SPACE_PERIGEE_RE = re.compile(r"近地点(?:高度)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")

SPACE_APOGEE_RE = re.compile(r"远地点(?:高度)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")

SPACE_ECC_RE = re.compile(r"偏心率\s*([01](?:\.\d+)?)")

SPACE_ALT_RANGE_RE = re.compile(
    r"高度\s*(\d+(?:\.\d+)?)\s*(?:到|至|~|-|—)\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)

SPACE_TLE_RE = re.compile(
    r"^\s*(1 [0-9]{5}[A-Z].{20,}|2 [0-9]{5}\s.{20,})\s*$", re.MULTILINE
)

SPACE_BURN_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:时|时刻)?\s*"
    r"[^，。；;\n]{0,14}?变轨"
)

SPACE_BURN_DV_RE = re.compile(
    r"(?:速度增量|Δv|delta[-_ ]?v|变轨)\s*(?:为|是|=|约)?\s*(\d+(?:\.\d+)?)\s*"
    r"(?:米每秒|米/秒|m/s)",
    re.IGNORECASE,
)
