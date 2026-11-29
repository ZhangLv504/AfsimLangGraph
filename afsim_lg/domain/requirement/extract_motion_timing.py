"""运动与时间事实抽取。"""

from afsim_lg.domain.requirement.common import side_at, side_ref, source_ref
from afsim_lg.domain.requirement.model import MotionFact, TimingFact
from afsim_lg.domain.rules.geometry import (
    DETOUR_WORDS,
    HEADING_DEGREE_RE,
    HEADING_PHRASE_RE,
    PATROL_WORDS,
    TURN_ABS_RE,
    TURN_REL_RE,
    UTURN_WORDS,
    _heading_target,
)
from afsim_lg.domain.rules.timing import (
    DURATION_RE,
    MACH_TO_KTS,
    SPEED_EVENT_RE,
    SPEED_KMH_RE,
    TIME_UNITS,
    WAVE_INTERVAL_RE,
    WAVE_INTERVALS_RE,
    WAVE_RE,
    WAVE_TIME_RE,
    PER_WAVE_RE,
    _duration_target,
    _per_wave,
    _speed_events,
    _to_seconds,
    _wave_absolute_times,
    _wave_interval_list,
    _wave_plan,
)


def extract_motion(raw: str) -> list[MotionFact]:
    """抽取航向、速度、巡逻、绕飞、转向与中途变速。"""
    facts: list[MotionFact] = []
    heading = _heading_target(raw)
    if heading:
        value, position = heading
        match = HEADING_DEGREE_RE.search(raw) or HEADING_PHRASE_RE.search(raw, position)
        if match:
            facts.append(
                MotionFact(
                    side=side_at(raw, match.start()),
                    kind="heading",
                    value={"heading_deg": value},
                    ref=source_ref(raw, match.start(), match.end()),
                    side_ref=side_ref(raw, match.start()),
                )
            )
    for match in SPEED_KMH_RE.finditer(raw):
        facts.append(
            MotionFact(
                side=side_at(raw, match.start()),
                kind="speed",
                value={"kmh": float(match.group(1)), "kts": round(float(match.group(1)) / 1.852, 1)},
                ref=source_ref(raw, match.start(), match.end()),
                side_ref=side_ref(raw, match.start()),
            )
        )
    for kind, words in (("patrol", PATROL_WORDS), ("detour", DETOUR_WORDS), ("turn", UTURN_WORDS)):
        for word in words:
            start = raw.find(word)
            if start >= 0:
                facts.append(
                    MotionFact(
                        side=side_at(raw, start),
                        kind=kind,
                        value={"phrase": word},
                        ref=source_ref(raw, start, start + len(word)),
                        side_ref=side_ref(raw, start),
                    )
                )
    for pattern in (TURN_ABS_RE, TURN_REL_RE):
        for match in pattern.finditer(raw):
            facts.append(
                MotionFact(
                    side=side_at(raw, match.start()),
                    kind="turn",
                    value={"phrase": match.group(0)},
                    ref=source_ref(raw, match.start(), match.end()),
                    side_ref=side_ref(raw, match.start()),
                )
            )
    for seconds, speed, text, position in _speed_events(raw):
        end = raw.find(text, position)
        facts.append(
            MotionFact(
                side=side_at(raw, position),
                kind="speed_event",
                value={"time_sec": seconds, "speed_kts": speed},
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
        match = DURATION_RE.search(raw)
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
    hits: list[tuple[int, str]] = []
    for key, words in actions:
        positions = [raw.find(word) for word in words if word in raw]
        if positions:
            hits.append((min(positions), key))
    chain: list[str] = []
    for _, key in sorted(hits):
        if not chain or chain[-1] != key:
            chain.append(key)
    if chain:
        facts.append(
            TimingFact(
                kind="sequence",
                value={"actions": chain},
                ref=source_ref(raw, min(pos for pos, _ in hits), max(raw.find(word) + len(word) for _, key in hits for word in actions[[k for k, _ in actions].index(key)][1] if word in raw)),
            )
        )
    return facts
