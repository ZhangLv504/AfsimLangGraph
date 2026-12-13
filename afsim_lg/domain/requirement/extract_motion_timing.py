"""运动与时间事实抽取。"""

import re

from afsim_lg.domain.requirement.common import side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import MotionFact, TimingFact
from afsim_lg.domain.requirement.raw import (
    COMPASS,
    DETOUR_WORDS,
    DURATION_COMPOSITE_RE,
    DURATION_RE,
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
    WAVE_RE,
    WAVE_TIME_RE,
    _duration_target,
    _per_wave,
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
    """按现行转向规则取动作前 14 字内的延迟；组合时间（如「1分30秒后」）整体求和。"""
    window_start = max(0, position - 14)
    expressions = _time_expressions(raw[window_start:position])
    if not expressions:
        return None
    seconds, start, _end = expressions[-1]
    return seconds, window_start + start


_CLAUSE_SEPS = ("，", "。", "；", ";", ",", "\n")

# 时刻须由定位语法引出（第N秒/在N秒/N秒后）；直接受持续时间支配的裸时长不是动作时刻。
_DURATION_CUE_SUFFIXES = (
    "仿真时长", "仿真时间", "运行时长", "运行时间", "持续时长", "持续时间",
    "想定时长", "想定时间", "总时长", "仿真", "运行", "想定",
    "共计", "总计", "一共", "长达", "持续",
)
_GAP_CONNECTIVES = ("然后", "随后", "接着", "紧接着", "开始", "实施", "进行", "触发", "后", "时", "时刻", "并", "且", "再次", "又", "再", "目标")
_BARE_PREFIX_WORDS = ("然后", "随后", "接着", "紧接着", "先", "红方", "蓝方", "绿方", "白方", "我方", "敌方")
_POST_TIME_MARKERS = ("发生在", "发生于", "开始于", "时刻", "时间", "定在", "在第", "于第", "第", "的", "在", "于", "为", "是", "时")


def _clause_bounds(raw: str, position: int) -> tuple[int, int]:
    start = max((raw.rfind(sep, 0, position) for sep in _CLAUSE_SEPS), default=-1) + 1
    ends = [idx for sep in _CLAUSE_SEPS if (idx := raw.find(sep, position)) >= 0]
    return start, min(ends) if ends else len(raw)


def _remove_words(text: str, words) -> str:
    for word in sorted(set(words), key=len, reverse=True):
        text = text.replace(word, "")
    return text.strip(" \t")


def _action_time_before(raw: str, position: int, action_words) -> tuple[float, int] | None:
    """动作词之前的绝对时刻（「第 300 秒开火」「300 秒后开火」）；持续时间表达式不算时刻。"""
    clause_start, _clause_end = _clause_bounds(raw, position)
    segment = raw[clause_start:position]
    expressions = _time_expressions(segment)
    if not expressions:
        return None
    seconds, tstart, tend = expressions[-1]
    gap = segment[tend:]
    if gap.lstrip(" \t").startswith("内"):
        return None
    if _remove_words(gap, [*action_words, *_GAP_CONNECTIVES]):
        return None
    prefix = segment[:tstart].rstrip(" \t")
    has_di = prefix.endswith("第")
    if not has_di and prefix.endswith(_DURATION_CUE_SUFFIXES):
        return None
    suffix_marker = gap.lstrip(" \t").startswith(("后", "时", "时刻"))
    if has_di or prefix.endswith(("在", "于")) or suffix_marker:
        quote_start = clause_start + tstart
        while quote_start > clause_start and raw[quote_start - 1] in "在于第 \t":
            quote_start -= 1
        while quote_start < clause_start + tstart and raw[quote_start] in " \t":
            quote_start += 1
        return seconds, quote_start
    bare = prefix
    changed = True
    while changed:
        changed = False
        for word in _BARE_PREFIX_WORDS:
            if bare.endswith(word):
                bare = bare[: -len(word)].rstrip(" \t")
                changed = True
    if not bare:
        return seconds, clause_start + tstart
    return None


def _action_time_after(raw: str, end: int) -> tuple[float, int] | None:
    """动作词之后同子句的时刻表述（「开火时刻为第 300 秒」「开火发生在第 300 秒」）。"""
    _clause_start, clause_end = _clause_bounds(raw, end)
    segment = raw[end:clause_end]
    for seconds, tstart, tend in _time_expressions(segment):
        gap = segment[:tstart]
        suffix = segment[tend:].lstrip(" \t")
        if "时长" in gap or suffix.startswith("内"):
            continue
        if _remove_words(gap, _POST_TIME_MARKERS):
            continue
        if gap.strip(" \t") or suffix.startswith(("后", "时", "时刻")):
            quote_end = end + tend
            tail = segment[tend:]
            if tail.startswith("时刻"):
                quote_end += 2
            elif tail[:1] in ("后", "时"):
                quote_end += 1
            return seconds, quote_end
    return None


def _occurrence_time(raw: str, start: int, end: int, action_words) -> tuple[float, int, int] | None:
    """单个动作出现位置的时刻（优先前置表述，其次后置表述）：(秒数, 引句起, 引句止)。"""
    before = _action_time_before(raw, start, action_words)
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
    duration = _duration_target(raw)
    if duration is not None:
        match = DURATION_COMPOSITE_RE.search(raw) or DURATION_RE.search(raw)
        facts.append(
            TimingFact(
                kind="duration",
                value={"duration_sec": duration},
                ref=source_ref(raw, match.start(), match.end()),
            )
        )
    plan = _wave_plan(raw)
    if plan.count:
        start, absolute = _wave_absolute_times(raw)
        interval_match = WAVE_INTERVAL_RE.search(raw)
        per_wave_match = PER_WAVE_RE.search(raw)
        wave_match = WAVE_RE.search(raw)
        spans = [item for item in (wave_match, interval_match, per_wave_match) if item]
        if not spans:
            spans = [WAVE_TIME_RE.search(raw)]
        spans = [item for item in spans if item]
        ref_start = min(item.start() for item in spans)
        ref_end = max(item.end() for item in spans)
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
