"""运动与时间事实抽取。"""

import re

from afsim_lg.domain.requirement.common import side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import MotionFact, TimingFact
from afsim_lg.domain.requirement.raw import (
    COMPASS,
    DETOUR_WORDS,
    EXPLICIT_HEADING_RE,
    HEADING_DEGREE_RE,
    HEADING_PHRASE_RE,
    HEADING_WORDS,
    MACH_TO_KTS,
    PATROL_WORDS,
    PER_WAVE_RE,
    SPEED_EVENT_RE,
    SPEED_KMH_RE,
    TURN_ABS_RE,
    TURN_REL_RE,
    UTURN_WORDS,
    WAVE_INTERVAL_RE,
    WAVE_INTERVALS_RE,
    WAVE_RE,
    WAVE_TIME_RE,
    _duration_match,
    _is_predicate_time_clause,
    _per_wave,
    _point_time_before,
    _pure_temporal_clause,
    _speed_events,
    _time_expressions,
    _wave_absolute_times,
    _wave_interval_list,
    _wave_plan,
    _side_before,
)
from afsim_lg.domain.requirement.vocab import (
    DETOUR_CLEARANCE_RE,
    ROUTE_HEADING_RE,
    TIMED_TURN_SECONDS_RE,
)


def _turn_delay(raw: str, position: int) -> tuple[float, int] | None:
    """转向延迟经统一前置时刻判定取得：只认本子句/同句定位时刻，跨子句持续时间不引用。"""
    return _point_time_before(
        raw, position, ("转向", "掉头", "转弯", "回转", "调头")
    )


_CLAUSE_SEPS = ("，", "。", "；", ";", ",", "\n")

# 后置时刻的定位标记须紧贴时间表达式（「时刻为第…」「发生在第…」）；仅以标记后缀判定，
# 标记与时刻之间的修饰语（大约/约等）不影响归属，不逐词枚举间隔内容。
_POST_TIME_SUFFIXES = (
    "时刻为第", "时间为第", "时刻在第", "时间在第", "发生在第", "发生于第",
    "开始于第", "定在第", "为第", "是第", "在第", "于第",
    "时刻为", "时间为", "时刻在", "时间在", "时刻是", "时间是",
    "发生在", "发生于", "开始于", "定在",
)


def _clause_bounds(raw: str, position: int) -> tuple[int, int]:
    start = max((raw.rfind(sep, 0, position) for sep in _CLAUSE_SEPS), default=-1) + 1
    ends = [idx for sep in _CLAUSE_SEPS if (idx := raw.find(sep, position)) >= 0]
    return start, min(ends) if ends else len(raw)


def _action_time_after(raw: str, end: int) -> tuple[float, int] | None:
    """动作词之后的时刻表述（「开火时刻为第 300 秒」「开火发生在第 300 秒」）。

    归属以子句为单位：本子句内的后置时刻直接归属；跨子句时仅当紧邻的下一
    子句是纯时间子句（无独立主语/事件）才回绑，如「识别车牌，时间在第90秒」；
    下一子句含自身事件（如「日志在第90秒自动清除」）时不得误绑到当前动作。
    """
    _clause_start, clause_end = _clause_bounds(raw, end)
    segment = raw[end:clause_end]
    for seconds, tstart, tend in _time_expressions(segment):
        compact = segment[:tstart].replace(" ", "").replace("\t", "")
        suffix = segment[tend:].lstrip(" \t")
        if compact.endswith("时长") or suffix.startswith("内"):
            continue
        located = compact.endswith(_POST_TIME_SUFFIXES) or compact.endswith(("在", "于"))
        if located or (not compact and suffix.startswith(("后", "时", "时刻"))):
            quote_end = end + tend
            tail = segment[tend:]
            if tail.startswith("时刻"):
                quote_end += 2
            elif tail[:1] in ("后", "时"):
                quote_end += 1
            return seconds, quote_end
    # 跨子句回绑只允许逗号分隔（同句内）；句号/分号/换行是句界，不得跨界归属
    if clause_end >= len(raw) or raw[clause_end] not in ("，", ","):
        return None
    next_start = clause_end + 1
    ends = [idx for sep in _CLAUSE_SEPS if (idx := raw.find(sep, next_start)) >= 0]
    next_end = min(ends) if ends else len(raw)
    pure = _pure_temporal_clause(raw[next_start:next_end])
    if pure is None:
        return None
    seconds, _tstart, tend = pure
    # 状语式纯时间子句（「在第90秒」）归属其后的动作，不回绑前一动作；
    # 仅当它位于句末（其后无同句子句）时才可回绑。谓语式（「时间在第90秒」）
    # 则回绑前一动作，与前置方向互斥不争用。
    if not _is_predicate_time_clause(raw[next_start:next_end], _tstart):
        if next_end < len(raw) and raw[next_end] in ("，", ","):
            return None
    quote_end = next_start + tend
    tail = raw[quote_end:next_end]
    if tail.startswith("时刻"):
        quote_end += 2
    elif tail[:1] in ("后", "时"):
        quote_end += 1
    return seconds, quote_end


def _occurrence_time(raw: str, start: int, end: int, action_words) -> tuple[float, int, int] | None:
    """单个动作出现位置的时刻（优先前置表述，其次后置表述）：(秒数, 引句起, 引句止)。"""
    before = _point_time_before(raw, start, action_words)
    if before is not None:
        seconds, quote_start = before
        return seconds, quote_start, end
    after = _action_time_after(raw, end)
    if after is not None:
        seconds, quote_end = after
        return seconds, start, quote_end
    return None


def extract_motion(raw: str) -> list[MotionFact]:
    """抽取航向、速度、巡逻、绕飞、转向与中途变速。"""
    facts: list[MotionFact] = []
    engagement_heading = EXPLICIT_HEADING_RE.search(raw) is not None
    heading_matches = sorted(
        [*HEADING_DEGREE_RE.finditer(raw), *HEADING_PHRASE_RE.finditer(raw)],
        key=lambda item: item.start(),
    )
    for match in heading_matches:
        value = (
            float(match.group(1)) % 360.0
            if match.re is HEADING_DEGREE_RE
            else HEADING_WORDS[match.group(1)]
        )
        facts.append(
            MotionFact(
                side=side_at(raw, match.start()),
                kind="heading",
                value={
                    "phrase": match.group(0),
                    "heading_deg": value,
                    "route_only": False,
                    "engagement_heading": engagement_heading,
                },
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for match in ROUTE_HEADING_RE.finditer(raw):
        facts.append(
            MotionFact(
                side=side_at(raw, match.start()),
                kind="heading",
                value={
                    "phrase": match.group(0),
                    "heading_deg": COMPASS[match.group(1)],
                    "route_only": True,
                    "engagement_heading": engagement_heading,
                },
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    if engagement_heading and not any(fact.kind == "heading" for fact in facts):
        match = EXPLICIT_HEADING_RE.search(raw)
        phrase = match.group(0)
        heading_deg = next(
            value for word, value in COMPASS.items()
            if word in phrase and len(word) == 1
        )
        facts.append(
            MotionFact(
                side=side_at(raw, match.start()),
                kind="heading",
                value={
                    "phrase": phrase,
                    "heading_deg": heading_deg,
                    "route_only": True,
                    "engagement_heading": True,
                },
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for match in SPEED_KMH_RE.finditer(raw):
        facts.append(
            MotionFact(
                side=side_at(raw, match.start()),
                kind="speed",
                value={
                    "kmh": float(match.group(1)),
                    "kts": round(float(match.group(1)) / 1.852, 1),
                    "value_text": match.group(1),
                },
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    has_timed_turn = bool(
        TIMED_TURN_SECONDS_RE.search(raw)
        and (
            TURN_ABS_RE.search(raw)
            or TURN_REL_RE.search(raw)
            or any(word in raw for word in UTURN_WORDS)
        )
    )
    for kind, words in (("patrol", PATROL_WORDS), ("detour", DETOUR_WORDS), ("turn", UTURN_WORDS)):
        for word in words:
            start = raw.find(word)
            if start < 0:
                continue
            value: dict = {"phrase": word}
            ref_start, ref_end = start, start + len(word)
            if kind == "patrol":
                value["suppress_turn"] = has_timed_turn
                if has_timed_turn:
                    value["suppressed"] = True
                    value["suppression_reason"] = "timed_turn"
            elif kind == "detour":
                clearance = DETOUR_CLEARANCE_RE.search(raw[start : start + 24])
                if clearance:
                    value["clearance_km"] = float(clearance.group(1))
                    ref_end = start + clearance.end()
            else:
                value.update({"kind": "uturn", "delta_deg": 180.0})
                delay = _turn_delay(raw, start)
                if delay:
                    value["delay_sec"] = delay[0]
                    ref_start = delay[1]
            facts.append(
                MotionFact(
                    side=side_at(raw, start),
                    kind=kind,
                    value=value,
                    ref=source_ref(raw, ref_start, ref_end),
                    side_ref=side_ref(raw, start),
                )
            )
    for pattern in (TURN_ABS_RE, TURN_REL_RE):
        for match in pattern.finditer(raw):
            value = {"phrase": match.group(0)}
            if pattern is TURN_ABS_RE:
                value.update({
                    "kind": "absolute",
                    "heading_deg": COMPASS[match.group(1)],
                })
            else:
                delta = float(match.group(2))
                value.update({
                    "kind": "relative",
                    "turn_side": "left" if match.group(1) in ("左转", "向左") else "right",
                    "delta_deg": -delta if match.group(1) in ("左转", "向左") else delta,
                })
            ref_start = match.start()
            delay = _turn_delay(raw, match.start())
            if delay:
                value["delay_sec"] = delay[0]
                ref_start = delay[1]
            facts.append(
                MotionFact(
                    side=side_at(raw, match.start()),
                    kind="turn",
                    value=value,
                    ref=source_ref(raw, ref_start, match.end()),
                    side_ref=side_ref(raw, match.start()),
                )
            )
    for seconds, speed, text, position in _speed_events(raw):
        end = raw.find(text, position)
        facts.append(
            MotionFact(
                side=side_at(raw, position),
                kind="speed_event",
                value={"time_sec": seconds, "speed_kts": speed, "text": text},
                ref=source_ref(raw, position, end + len(text) if end >= 0 else position + len(text)),
                side_ref=side_ref(raw, position),
            )
        )
    return facts


def extract_timing(raw: str) -> list[TimingFact]:
    """抽取仿真时长、波次参数与事件顺序。"""
    facts: list[TimingFact] = []
    duration_match = _duration_match(raw)
    if duration_match is not None:
        duration, ref_start, ref_end = duration_match
        facts.append(
            TimingFact(
                kind="duration",
                value={"duration_sec": duration},
                ref=source_ref(raw, ref_start, ref_end),
            )
        )
    plan = _wave_plan(raw)
    if plan.count:
        start, absolute = _wave_absolute_times(raw)
        wave_match = WAVE_RE.search(raw)
        # 波次相关片段都要纳入引用区间：逐批间隔列举（WAVE_INTERVALS_RE）与
        # 每批绝对入场时刻（WAVE_TIME_RE）此前未被认领，导致对应子句残留为
        # residual；只在同一句内合并，避免把别句的“间隔/第 N 批”跨句吞进来。
        candidates = [
            wave_match,
            WAVE_INTERVAL_RE.search(raw),
            WAVE_INTERVALS_RE.search(raw),
            PER_WAVE_RE.search(raw),
            *WAVE_TIME_RE.finditer(raw),
        ]
        candidates = [item for item in candidates if item]
        if candidates:
            # 句界优先锚定波次主短语；没有主短语（纯绝对时刻推断批数）时才退回最早候选。
            anchor = (
                wave_match.start()
                if wave_match is not None
                else min(item.start() for item in candidates)
            )
            sent_start = (
                max(
                    (raw.rfind(mark, 0, anchor) for mark in ("。", "；", ";", "\n")),
                    default=-1,
                )
                + 1
            )
            sent_end = min(
                (
                    position
                    for mark in ("。", "；", ";", "\n")
                    if (position := raw.find(mark, anchor)) >= 0
                ),
                default=len(raw),
            )
            spans = [
                item
                for item in candidates
                if sent_start <= item.start() and item.end() <= sent_end
            ]
        else:
            spans = []
        if spans:
            ref_start = min(item.start() for item in spans)
            ref_end = max(item.end() for item in spans)
        else:
            ref_start, ref_end = 0, len(raw)
        facts.append(
            TimingFact(
                side=side_at(raw, ref_start),
                kind="wave",
                value={
                    "count": plan.count,
                    "interval_sec": plan.interval,
                    "intervals_sec": list(plan.intervals),
                    "per_wave": plan.per_wave,
                    "start_sec": start,
                    "absolute_times_sec": absolute,
                    "explicit_count": wave_match is not None,
                    "side": _side_before(raw, wave_match.start()) if wave_match else None,
                },
                ref=source_ref(raw, ref_start, ref_end),
                side_ref=side_ref(raw, ref_start),
            )
        )
    actions = (
        ("radar", ("发现", "探测", "搜索", "侦察", "识别")),
        ("jam", ("干扰", "压制")),
        ("fire", ("发射", "开火", "打击", "攻击", "拦截")),
        ("kill", ("摧毁", "击落", "命中")),
    )
    negated_prefix_re = re.compile(
        r"(?:不|无|未|禁|免|关闭|禁用)(?:携带|挂载|配备|装备|开启|使用|实施|进行|发射)?\s*$"
    )

    def _positive_action_positions(text: str, word: str) -> list[int]:
        positions: list[int] = []
        start_idx = 0
        while True:
            pos = text.find(word, start_idx)
            if pos < 0:
                return positions
            clause_start, _clause_end = _clause_bounds(text, pos)
            prefix = text[max(clause_start, pos - 6) : pos]
            if not negated_prefix_re.search(prefix):
                positions.append(pos)
            start_idx = pos + len(word)

    all_action_words = [word for _key, words in actions for word in words]
    hits: list[tuple[int, str]] = []
    timed_actions: list[tuple[int, dict]] = []
    pos_spans: list[tuple[int, int]] = []
    for key, words in actions:
        first_spans: list[tuple[int, int]] = []
        occurrence_spans: list[tuple[int, int]] = []
        for word in words:
            positions = _positive_action_positions(raw, word)
            if positions:
                first_spans.append((positions[0], positions[0] + len(word)))
                occurrence_spans.extend((pos, pos + len(word)) for pos in positions)
        if occurrence_spans:
            first_pos, _first_end = min(first_spans)
            hits.append((first_pos, key))
            pos_spans.extend(first_spans)
            # 同类动作的每一次出现都须单独核对时刻，后续出现不得被首出现吞掉
            for occ_start, occ_end in sorted(set(occurrence_spans)):
                found = _occurrence_time(raw, occ_start, occ_end, all_action_words)
                if found is None:
                    continue
                seconds, quote_start, quote_end = found
                timed_actions.append(
                    (
                        occ_start,
                        {
                            "action": key,
                            "word": raw[occ_start:occ_end],
                            "time_sec": seconds,
                            "quote": raw[quote_start:quote_end],
                        },
                    )
                )
    chain: list[str] = []
    for _, key in sorted(hits):
        if not chain or chain[-1] != key:
            chain.append(key)
    if chain:
        value: dict = {"actions": chain}
        if timed_actions:
            value["action_times"] = [item for _, item in sorted(timed_actions)]
        facts.append(
            TimingFact(
                kind="sequence",
                value=value,
                ref=source_ref(
                    raw,
                    min(s for s, _ in pos_spans),
                    max(e for _, e in pos_spans),
                ),
            )
        )
    return facts
