"""时间规则：波次、时长、基础速度与变速事件。"""

import re
from typing import NamedTuple

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.raw import (
    _COMPOSITE_TIME_PATTERN,
    _composite_seconds,
)
from afsim_lg.domain.rules.geometry import _point_bearing, _point_distance
from afsim_lg.domain.rules.quantities import CN_NUMBERS, _side_before
from afsim_lg.laydown.render import destination, type_name
from afsim_lg.laydown.schema import MAX_PLATFORM_COUNT, Laydown, Waypoint

# 时间单位统一换算成秒：需求里的“2 分钟”“1 小时”与“120 秒”等价。
TIME_UNITS = {"秒": 1.0, "分钟": 60.0, "分": 60.0, "小时": 3600.0, "时": 3600.0}


TIME_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时)")


# 复用的子模式：值 + 单位，供波次与仿真时长共用
TIME_VALUE = r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|时)"


# 波次：“分两批次”“两个波次”，间隔写“每批间隔 30 秒”
WAVE_RE = re.compile(
    r"(\d+|[两二三四五六七八九十])\s*个?\s*(?:波次|批次)"
    r"|分\s*(?:为)?\s*(\d+|[两二三四五六七八九十])\s*批"
)


WAVE_INTERVAL_RE = re.compile(r"间隔\s*" + TIME_VALUE)


# 逐批间隔：“间隔分别为 30 秒和 60 秒”“间隔 1 分钟、90 秒”
WAVE_INTERVALS_RE = re.compile(
    r"间隔[^。；;]{0,8}?" + TIME_VALUE
    + r"(?:\s*[、,，/和与及]\s*(?:第[一二三四五六七八九十\d]+批\s*)?(?:间隔\s*)?"
    + TIME_VALUE + r")+"
)


# 每批架数：“每批 2 架”“每个波次两架”
PER_WAVE_RE = re.compile(
    r"每\s*个?\s*(?:批|波次)\s*(?:次|各|有|为|是)?\s*(\d+|[一二两三四五六七八九十])\s*"
    r"(?:架|个|艘|辆|台|部|门)"
)


# 逐批绝对时刻：“第 3 批 90 秒入场”“第 2 批 2 分钟进场”
WAVE_TIME_RE = re.compile(
    r"第\s*(\d+|[一二三四五六七八九十])\s*批[^。；;]{0,8}?" + TIME_VALUE
)


# 仿真时长：“仿真 240 秒”“仿真时长 3 分钟”“持续 2 小时”
DURATION_RE = re.compile(
    r"(?:仿真|运行|想定|持续)\s*(?:时长|时间)?\s*(?:为|是)?\s*" + TIME_VALUE
)


DEFAULT_WAVE_INTERVAL_SEC = 30.0


def _to_seconds(value: float, unit: str) -> float:
    """把需求里的时间单位统一成秒。"""
    return value * TIME_UNITS[unit]


_DURATION_COMPOSITE_RE = re.compile(
    r"(?:仿真|运行|想定|持续)\s*(?:时长|时间)?\s*(?:为|是)?\s*("
    + _COMPOSITE_TIME_PATTERN
    + r")"
)


def _duration_target(requirement: str) -> float | None:
    """需求写明仿真时长时返回秒数；没写返回 None。组合时间（如「1分30秒」）整体求和。"""
    match = _DURATION_COMPOSITE_RE.search(requirement)
    if not match:
        return None
    return _composite_seconds(match.group(1))


class WavePlan(NamedTuple):
    """需求里的波次要求；没有分批表述时 `count` 为 None。"""

    count: int | None = None
    interval: float | None = None
    intervals: tuple[float, ...] = ()
    per_wave: int | None = None
    # 首批入场时刻：需求写“第 1 批 30 秒入场”时不为 0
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
    """需求写“第 N 批 X 秒入场”时，把绝对时刻换成「首批偏移 + 相邻间隔」。

    绝对时刻比“间隔 N 秒”更直观（“第 1 批 30 秒、第 2 批 90 秒、第 3 批
    150 秒”），但引擎只认每批的 `creation_time`。首批可以晚于仿真开始，
    所以首批时刻要单独保留——早先把它当 0 处理，30/90 会被读成 90/150。

    Args:
        requirement: 用户原始需求。

    Returns:
        (首批偏移秒, 相邻批间隔列表)；少于两批或时刻不递增时退回 (0, [])。
    """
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
        # 只写了“第二批 90 秒入场”：第一批按 0 秒算，间隔就是 90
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
        # 只写了“第 3 批 90 秒入场”这类时刻时，批数由时刻表推出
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


def _pad_gaps(intervals: tuple[float, ...], waves: int) -> list[float]:
    """把逐批间隔裁补到「批数-1」项：多则截断，少则重复最后一项。"""
    if not intervals or waves <= 1:
        return []
    gaps = list(intervals[: waves - 1])
    return gaps + [gaps[-1]] * (waves - 1 - len(gaps))


def _apply_waves(laydown: Laydown, requirement: str) -> None:
    """把“分 N 批次”落到结构：wave_count 是批数，count 是总数。

    渲染时第 k 批实例带 `creation_time`（前序间隔累加），用 AFSIM 的平台入场
    时刻表达波次，比按位置错开更贴近“分批进入”的语义。需求写“每批 N 架”
    时总数改为 N×批数，写“间隔 30 秒和 60 秒”时逐批间隔落到 `wave_intervals`。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    plan = _wave_plan(requirement)
    match = WAVE_RE.search(requirement)
    _apply_wave_values(laydown, plan, _side_before(requirement, match.start()) if match else None)


def _apply_waves_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按时间事实应用波次，不读取原文。"""
    fact = next((item for item in spec.timing if item.kind == "wave"), None)
    if fact is None:
        return
    value = fact.value
    plan = WavePlan(
        count=value["count"],
        interval=value.get("interval_sec"),
        intervals=tuple(value.get("intervals_sec") or ()),
        per_wave=value.get("per_wave"),
        start=value.get("start_sec", 0.0),
    )
    # legacy 只在显式“分 N 批”时按阵营限定；纯绝对时刻仍作用全场。
    side = value.get("side") if value.get("explicit_count") else None
    _apply_wave_values(laydown, plan, side)


def _apply_wave_values(
    laydown: Laydown, plan: WavePlan, side: str | None
) -> None:
    """原文与 Spec 共用的波次应用核心，冻结裁补、数量和留痕口径。"""
    if not plan.count:
        return
    _merge_wave_duplicates(laydown)
    delay = plan.interval if plan.interval is not None else DEFAULT_WAVE_INTERVAL_SEC
    gaps = _pad_gaps(plan.intervals, plan.count)
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        platform.wave_count = plan.count
        # 首批入场时刻：需求写“第 1 批 30 秒入场”时，整批都要后移
        platform.wave_start_sec = plan.start
        if plan.per_wave:
            wanted = plan.per_wave * plan.count
            platform.count = min(wanted, MAX_PLATFORM_COUNT)
            if wanted > MAX_PLATFORM_COUNT:
                laydown.auto_notes.append(
                    f"{platform.name} 每批 {plan.per_wave} 架 × {plan.count} 批 = "
                    f"{wanted}，超过单平台上限 {MAX_PLATFORM_COUNT}，已截断"
                )
        if gaps:
            platform.wave_intervals = gaps
            platform.wave_interval_sec = gaps[0]
            delay_note = "、".join(f"{gap:g}" for gap in gaps)
        else:
            platform.wave_intervals = []
            platform.wave_interval_sec = delay
            delay_note = f"{delay:g}"
        laydown.auto_notes.append(
            f"{platform.name} 按需求分 {plan.count} 批，批间隔 {delay_note} 秒"
        )


def _merge_wave_duplicates(laydown: Laydown) -> None:
    """把模型按批次拆开的同型声明合并回一个。

    模型常把“2 架分两批”写成两个平台、每个都带 wave_count=2，结果是
    4 架而不是 2 架。同方同型又都分批的声明合并计数，只保留一个。
    """
    groups: dict[tuple[str, str], object] = {}
    duplicates = []
    for platform in laydown.platforms:
        if platform.wave_count <= 1:
            continue
        key = (platform.side, type_name(platform))
        keeper = groups.get(key)
        if keeper is None:
            groups[key] = platform
            continue
        keeper.count += platform.count
        duplicates.append(platform)
        laydown.auto_notes.append(
            f"{platform.name} 与 {keeper.name} 同型同批，合并为 {keeper.count} 架"
        )
    for platform in duplicates:
        laydown.platforms.remove(platform)
    for platform in groups.values():
        # 合并后名字尾部的序号会引起双层序号，剥掉
        platform.name = re.sub(r"_\d+$", "", platform.name) or platform.name


# 速度单位换算：需求写“900 公里/小时”，7B 常把 900 直接写进 speed_kts
SPEED_KMH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米)\s*/\s*(?:小时|时)")


def _apply_speed(requirement: str, laydown: Laydown) -> None:
    """把需求里的“公里/小时”换算成 kts，写入航路首点。

    1 kt = 1.852 km/h。模型会把“900 公里/小时”直接写成 `speed_kts 900`
    （约 1667 km/h），偏大 85%，而且没有独立检查能发现——初始状态错了，
    后续所有航路推算都跟着错。只改被点名阵营的平台，避免把一个值套给全场。

    Args:
        requirement: 用户原始需求。
        laydown: 部署结构，就地修改。
    """
    match = SPEED_KMH_RE.search(requirement)
    if not match:
        return
    _apply_speed_values(
        laydown,
        float(match.group(1)),
        match.group(1),
        _side_before(requirement, match.start()),
    )


def _apply_speed_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按运动事实换算初始速度，不读取原文。"""
    fact = next((item for item in spec.motion if item.kind == "speed"), None)
    if fact is None:
        return
    kmh = float(fact.value["kmh"])
    value_text = fact.value.get("value_text", f"{kmh:g}")
    _apply_speed_values(laydown, kmh, value_text, fact.side)


def _apply_speed_values(
    laydown: Laydown, kmh: float, value_text: str, side: str | None
) -> None:
    """原文与 Spec 共用的速度换算核心，冻结作用域与留痕文案。"""
    want = round(kmh / 1.852, 1)
    touched = 0
    for platform in laydown.platforms:
        if side and platform.side != side:
            continue
        updated = False
        for point in platform.route:
            if point.speed_kts is None:
                continue
            point.speed_kts = want
            touched += 1
            updated = True
            break
        if (
            not updated
            and platform.domain != "space"
            and platform.route
            and (platform.domain != "ground" or len(platform.route) >= 2)
        ):
            platform.route[0].speed_kts = want
            touched += 1
    if touched:
        laydown.auto_notes.append(
            f"需求 {value_text} 公里/小时 → {want:g} kt，"
            f"已写入 {touched} 条平台声明的航路首点"
        )


# 中途变速：“第 180 秒加速到 0.9 马赫”“120 秒后减速到 500 公里/小时”。
# 只认带时刻的写法；不带时刻的“以 900 公里/小时飞行”由 `_apply_speed` 处理。
SPEED_EVENT_RE = re.compile(
    r"(?:第|在)?\s*(\d+(?:\.\d+)?)\s*(秒|分钟|分)\s*(?:时|后|时刻)?\s*"
    r"(?:加速|减速|提速|降速|加速到|减速到|"
    r"速度(?:变|改|调整)?(?:为|到))\s*(?:到|至|为)?\s*"
    r"(\d+(?:\.\d+)?)\s*(马赫|Mach|公里/小时|公里每小时|千米/小时|km/h|节|kts?)",
    re.IGNORECASE,
)

_SPEED_EVENT_COMPOSITE_RE = re.compile(
    r"(?:第|在)?\s*(" + _COMPOSITE_TIME_PATTERN + r")\s*(?:时|后|时刻)?\s*"
    r"(?:加速|减速|提速|降速|加速到|减速到|"
    r"速度(?:变|改|调整)?(?:为|到))\s*(?:到|至|为)?\s*"
    r"(\d+(?:\.\d+)?)\s*(马赫|Mach|公里/小时|公里每小时|千米/小时|km/h|节|kts?)",
    re.IGNORECASE,
)


# 1 马赫按 11 km 标准大气折算（573 kt）；用海平面 661 kt 会把巡航段算快 15%
MACH_TO_KTS = 573.0


def _speed_events(requirement: str) -> list[tuple[float, float, str, int]]:
    """抽出需求里的中途变速事件。

    Args:
        requirement: 用户原始需求。

    Returns:
        (时刻秒, 目标速度节, 原文, 起始下标) 列表，按出现顺序。
    """
    events: list[tuple[float, float, str, int]] = []
    for match in _SPEED_EVENT_COMPOSITE_RE.finditer(requirement):
        seconds = _composite_seconds(match.group(1))
        if seconds is None:
            continue
        value = float(match.group(2))
        unit = match.group(3).lower()
        if unit.startswith(("马赫", "mach")):
            knots = value * MACH_TO_KTS
        elif unit.startswith(("节", "kt")):
            knots = value
        else:
            knots = value / 1.852
        events.append((seconds, round(knots, 1), match.group(0), match.start()))
    return events


def _apply_speed_events(laydown: Laydown, requirement: str) -> None:
    """把“第 N 秒变速到 M”落到航路上。

    AFSIM 的航路点按位置触发，没有“定时改速度”的写法。这里按当前速度算出
    事件时刻对应的航程，在该处插一个航路点并换速度——几何上等价，检查项再
    按“累计航程 ÷ 起始速度”反算时刻，能证明落到位了。

    只在该航段足够长时插入；模型给的航路短于事件航程时，先沿最后一段
    延长并保留一段末段余量，避免 timed speed event 被静默跳过。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    events = [
        (seconds, want, text, _side_before(requirement, position))
        for seconds, want, text, position in _speed_events(requirement)
    ]
    _apply_speed_event_values(laydown, events)


def _apply_speed_events_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按运动事实应用中途变速，不读取原文。"""
    events = [
        (
            float(fact.value["time_sec"]),
            float(fact.value["speed_kts"]),
            fact.value.get("text", ""),
            fact.side,
        )
        for fact in spec.motion
        if fact.kind == "speed_event"
    ]
    _apply_speed_event_values(laydown, events)


def _apply_speed_event_values(
    laydown: Laydown,
    events: list[tuple[float, float, str, str | None]],
) -> None:
    """原文与 Spec 共用的变速事件核心，冻结插点、速度传播与留痕文案。"""
    for seconds, want, text, side in events:
        for platform in laydown.platforms:
            if side and platform.side != side:
                continue
            route = platform.route
            if len(route) < 2:
                continue
            start = route[0].speed_kts or 0.0
            if start <= 0:
                continue
            # 事件时刻对应的航程（km）
            target_km = start * 1.852 / 3600.0 * seconds
            route_length = sum(
                _point_distance(head.lat, head.lon, tail.lat, tail.lon)
                for head, tail in zip(route, route[1:])
            )
            last_leg = _point_distance(
                route[-2].lat, route[-2].lon, route[-1].lat, route[-1].lon
            )
            if target_km > route_length and last_leg > 0:
                heading = _point_bearing(
                    route[-2].lat, route[-2].lon, route[-1].lat, route[-1].lon
                )
                extension = target_km - route_length + last_leg
                lat, lon = destination(route[-1].lat, route[-1].lon, heading, extension)
                route.append(
                    route[-1].model_copy(
                        update={"lat": lat, "lon": lon, "speed_kts": None}
                    )
                )
                laydown.auto_notes.append(
                    f"{platform.name} 航路短于变速航程，沿末段延长 {extension:g} km"
                )
            travelled = 0.0
            placed = False
            for index in range(len(route) - 1):
                head, tail = route[index], route[index + 1]
                segment = _point_distance(
                    head.lat, head.lon, tail.lat, tail.lon
                )
                if travelled + segment < target_km:
                    travelled += segment
                    continue
                fraction = (
                    (target_km - travelled) / segment if segment > 0 else 0.0
                )
                if (
                    fraction <= 1e-3
                    and head.speed_kts is not None
                    and abs(head.speed_kts - want) <= max(1.0, want * 0.02)
                ):
                    for point in route[:index]:
                        point.speed_kts = start
                    for point in route[index:]:
                        point.speed_kts = want
                    placed = True
                    break
                if fraction <= 1e-3 or fraction >= 1.0 - 1e-3:
                    # 事件点正好落在既有航路点上：直接改这个点的速度
                    tail.speed_kts = want
                    for point in route[index + 1 :]:
                        point.speed_kts = want
                else:
                    route.insert(
                        index + 1,
                        Waypoint(
                            lat=head.lat + (tail.lat - head.lat) * fraction,
                            lon=head.lon + (tail.lon - head.lon) * fraction,
                            alt_m=head.alt_m + (tail.alt_m - head.alt_m) * fraction,
                            speed_kts=want,
                        ),
                    )
                    for point in route[index + 2 :]:
                        point.speed_kts = want
                # 事件之前一律是起始速度：模型常在航路上自己写一条 432→486→540
                # 的爬升曲线，留着会让“变速时刻”落在它编的那个点上
                for point in route[: index + 1]:
                    point.speed_kts = start
                placed = True
                break
            if placed:
                laydown.auto_notes.append(
                    f"{platform.name} 按需求“{text}”在 {seconds:g} s 处改为 {want:g} kt"
                )
