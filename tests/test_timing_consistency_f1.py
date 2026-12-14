"""F1：绝对时刻超出仿真时长须降级披露，不得静默 passed。

通用口径：需求事实（转向/变速/波次/带时刻的序列动作）与部署结构
（任务窗口、行为定时触发、多波次入场、变轨）中任一绝对时刻大于
仿真时长时，报告须同时出现「时间一致性」告警检查与
TIMED_EVENT_BEYOND_DURATION 降级记录，最终状态不得为 passed。
"""

from dataclasses import replace

import pytest

from afsim_lg.acceptance.requirement_checks import (
    _requirement_checks,
    _timed_overflows,
)
from afsim_lg.config import get_settings
from afsim_lg.contract import guess_duration
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.timing import _duration_target as _legacy_duration_target
from afsim_lg.domain.rules.timing import _speed_events as _legacy_speed_events
from afsim_lg.domain.requirement.model import (
    RequirementSpec,
    SourceRef,
    TimingFact,
)
from afsim_lg.domain.requirement.raw import _speed_events, _time_expressions
from afsim_lg.domain.tactics import ActionSpec, BehaviorRule, Selector, TriggerSpec
from afsim_lg.laydown import build
from afsim_lg.laydown.schema import (
    Laydown,
    MissionSpec,
    PlatformSpec,
    Waypoint,
)


def _spec(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    return spec


def _fighter(duration_sec: float = 60.0, **kwargs) -> PlatformSpec:
    return PlatformSpec(
        name="red_fighter",
        side="red",
        role="fighter",
        domain="air",
        equipment=["radar", "aam"],
        route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
        **kwargs,
    )


def _laydown(duration_sec: float = 60.0, **kwargs) -> Laydown:
    return Laydown(
        duration_sec=duration_sec,
        platforms=[_fighter(duration_sec)],
        **kwargs,
    )


def _sequence_value(spec):
    return next(fact.value for fact in spec.timing if fact.kind == "sequence")


# --- 抽取：带绝对时刻的序列动作 ---


def test_sequence_captures_preceding_absolute_time():
    spec = _spec("红方 1 架战斗机在 30 度北 120 度东空域巡逻，仿真 60 秒，第 300 秒开火")
    value = _sequence_value(spec)
    assert value["actions"] == ["fire"]
    assert value["action_times"] == [
        {"action": "fire", "word": "开火", "time_sec": 300.0, "quote": "第 300 秒开火"}
    ]


def test_sequence_action_time_supports_minutes_and_multiple_actions():
    spec = _spec("红方 1 架战斗机巡逻，第 10 秒发现目标，第 20 秒开火，仿真 15 秒")
    value = _sequence_value(spec)
    assert value["actions"] == ["radar", "fire"]
    assert [(item["action"], item["time_sec"]) for item in value["action_times"]] == [
        ("radar", 10.0),
        ("fire", 20.0),
    ]

    minute_spec = _spec("红方 1 架战斗机巡逻，仿真 60 秒，第 2 分钟开火")
    assert _sequence_value(minute_spec)["action_times"][0]["time_sec"] == 120.0


def test_sequence_without_time_keeps_value_shape():
    spec = _spec("红方 1 架战斗机巡逻，发现目标后开火，仿真 120 秒")
    assert _sequence_value(spec) == {"actions": ["radar", "fire"]}


# --- 第二轮复核：重复动作 / 语序 / 持续时间 / 组合时间 ---


def test_repeated_action_later_occurrence_time_is_captured():
    spec = _spec("红方 1 架战斗机巡逻，仿真 120 秒，第 60 秒开火，第 300 秒再次开火")
    times = [(item["action"], item["time_sec"]) for item in _sequence_value(spec)["action_times"]]
    assert times == [("fire", 60.0), ("fire", 300.0)]
    overflows = _timed_overflows(spec, _laydown(duration_sec=120.0))
    assert [item["time_sec"] for item in overflows] == [300.0]


def test_repeated_action_within_duration_stays_normal():
    spec = _spec("红方 1 架战斗机巡逻，仿真 120 秒，第 60 秒开火，第 90 秒再次开火")
    assert _timed_overflows(spec, _laydown(duration_sec=120.0)) == []


@pytest.mark.parametrize(
    "requirement",
    [
        "红方 1 架战斗机巡逻，仿真 60 秒，开火时刻为第 300 秒",
        "红方 1 架战斗机巡逻，仿真 60 秒，开火发生在第 300 秒",
        "红方 1 架战斗机巡逻，仿真 60 秒，开火在第 300 秒",
    ],
    ids=["time-is", "occurs-at", "at-postposed"],
)
def test_postposed_action_time_matches_preposed(requirement):
    spec = _spec(requirement)
    assert _sequence_value(spec)["action_times"][0]["time_sec"] == 300.0
    overflows = _timed_overflows(spec, _laydown())
    assert [item["time_sec"] for item in overflows] == [300.0]


def test_postposed_action_time_within_duration_stays_normal():
    spec = _spec("红方 1 架战斗机巡逻，仿真 600 秒，开火时刻为第 300 秒")
    assert _timed_overflows(spec, _laydown(duration_sec=600.0)) == []


@pytest.mark.parametrize(
    "requirement",
    [
        "红方 1 架战斗机持续搜索空域 300 秒并开火，仿真 60 秒",
        "红方 1 架战斗机巡逻，仿真 300 秒内开火，仿真时长 600 秒",
        "红方 1 架战斗机巡逻 300 秒开火，仿真 600 秒",
        "红方 1 架战斗机巡逻，持续时间 300 秒后开火，仿真 600 秒",
    ],
    ids=["continuous-activity-duration", "within-simulation-range", "patrol-duration-bare", "duration-cue"],
)
def test_duration_expression_is_not_action_moment(requirement):
    spec = _spec(requirement)
    value = _sequence_value(spec)
    assert "action_times" not in value


def test_elapsed_marker_still_captures_action_moment():
    spec = _spec("红方 1 架战斗机巡逻 300 秒后发现目标并开火，仿真 60 秒")
    times = {item["action"]: item["time_sec"] for item in _sequence_value(spec)["action_times"]}
    assert times == {"radar": 300.0, "fire": 300.0}


def test_composite_time_action_and_duration():
    spec = _spec("红方 1 架战斗机巡逻，仿真 60 秒，第 1 分 30 秒开火")
    assert _sequence_value(spec)["action_times"][0]["time_sec"] == 90.0
    assert [item["time_sec"] for item in _timed_overflows(spec, _laydown())] == [90.0]

    boundary = _spec("红方 1 架战斗机巡逻，仿真 1 分 30 秒，第 90 秒开火")
    duration = next(f.value["duration_sec"] for f in boundary.timing if f.kind == "duration")
    assert duration == 90.0
    assert _timed_overflows(boundary, _laydown(duration_sec=90.0)) == []


def test_composite_time_speed_event_and_turn_delay():
    speed_spec = _spec("红方 1 架战斗机第 1 分 30 秒加速到 900 公里/小时，仿真 60 秒")
    speed_fact = next(f for f in speed_spec.motion if f.kind == "speed_event")
    assert speed_fact.value["time_sec"] == 90.0
    assert [item["time_sec"] for item in _timed_overflows(speed_spec, _laydown())] == [90.0]

    turn_spec = _spec("红方 1 架战斗机巡逻，1 分 30 秒后转向正北，仿真 60 秒")
    turn_fact = next(f for f in turn_spec.motion if f.kind == "turn")
    assert turn_fact.value["delay_sec"] == 90.0


def test_composite_time_consistent_across_legacy_paths():
    assert guess_duration("仿真 1 分 30 秒") == 90.0
    assert guess_duration("仿真 60 秒后结束") == 60.0
    assert _legacy_duration_target("仿真 1 分 30 秒") == 90.0
    events = _legacy_speed_events("红方战斗机第 1 分 30 秒加速到 900 公里/小时")
    assert events and events[0][0] == 90.0


# --- 第三轮复核：主语/修饰语间隔、转向跨子句、单字时/分 ---


@pytest.mark.parametrize(
    "requirement",
    [
        "第 300 秒红方战斗机开火，仿真 60 秒",
        "在第 300 秒，我方战斗机开火，仿真 60 秒",
        "第 300 秒时红方战斗机开火，仿真 60 秒",
        "第 300 秒立即开火，仿真 60 秒",
        "红方战斗机在第 300 秒开火，仿真 60 秒",
    ],
    ids=["subject-after-time", "comma-subject", "time-point-subject", "modifier", "subject-before-time"],
)
def test_point_time_with_subject_or_modifier_between(requirement):
    spec = _spec(requirement)
    assert _sequence_value(spec)["action_times"][0]["time_sec"] == 300.0
    assert [i["time_sec"] for i in _timed_overflows(spec, _laydown())] == [300.0]


def test_point_time_with_subject_stays_normal_within_duration():
    spec = _spec("第 30 秒红方战斗机开火，仿真 60 秒")
    assert _timed_overflows(spec, _laydown()) == []


def test_speed_event_time_with_subject_between():
    spec = _spec("第 300 秒红方战斗机加速到 900 公里/小时，仿真 60 秒")
    fact = next(f for f in spec.motion if f.kind == "speed_event")
    assert fact.value["time_sec"] == 300.0
    assert _speed_events("第 300 秒红方战斗机加速到 900 公里/小时")[0][0] == 300.0


def test_postposed_time_with_modifier_between():
    spec = _spec("红方战斗机巡逻，仿真 60 秒，开火时间大约在第 300 秒")
    assert _sequence_value(spec)["action_times"][0]["time_sec"] == 300.0


@pytest.mark.parametrize(
    "requirement",
    [
        "红方战斗机巡逻 300 秒，转向正北，仿真 600 秒",
        "红方战斗机持续巡逻 300 秒转向正北，仿真 600 秒",
    ],
    ids=["cross-clause-duration", "duration-complement"],
)
def test_turn_delay_does_not_borrow_other_clause_duration(requirement):
    spec = _spec(requirement)
    turn = next(f for f in spec.motion if f.kind == "turn")
    assert "delay_sec" not in turn.value


@pytest.mark.parametrize(
    "requirement,delay",
    [
        ("红方战斗机巡逻，60 秒后转向正北，仿真 240 秒", 60.0),
        ("红方战斗机在第 60 秒转向正北，仿真 240 秒", 60.0),
        ("红方战斗机巡逻 300 秒后转向正北，仿真 600 秒", 300.0),
    ],
    ids=["elapsed", "ordinal-point", "elapsed-after-duration"],
)
def test_turn_delay_own_clause_point_time(requirement, delay):
    spec = _spec(requirement)
    turn = next(f for f in spec.motion if f.kind == "turn")
    assert turn.value["delay_sec"] == delay


@pytest.mark.parametrize(
    "text",
    [
        "红方第 3 分队巡逻",
        "第 2 时段红方战斗机巡逻",
        "北纬 30 度 20 分 00 秒空域",
        "得分 90 分后返航",
    ],
    ids=["detachment", "period", "angle-dms", "score"],
)
def test_single_char_units_do_not_parse_non_time_numbers(text):
    assert _time_expressions(text) == []


def test_single_char_units_still_parse_real_times():
    assert _time_expressions("第 30 分开火")[0][0] == 1800.0
    assert _time_expressions("仿真 2 分钟")[0][0] == 120.0
    assert _time_expressions("第 1 分 30 秒开火")[0][0] == 90.0
    assert _time_expressions("持续 1 小时 30 分")[0][0] == 5400.0


def test_non_time_numbers_do_not_create_action_times_or_durations():
    spec = _spec("红方 1 架战斗机巡逻，红方第 3 分队开火，仿真 60 秒")
    assert "action_times" not in _sequence_value(spec)
    assert guess_duration("红方第3分队巡逻，仿真300秒") == 300.0
    assert _legacy_speed_events("红方第 3 分队加速到 900 公里/小时") == []


def test_dms_coordinates_do_not_create_action_time():
    spec = _spec("红方战斗机在北纬 30 度 20 分 00 秒空域巡逻开火，仿真 60 秒")
    assert "action_times" not in _sequence_value(spec)
    assert _timed_overflows(spec, _laydown()) == []


# --- 第四轮复核：多后置时刻绑定 / 时长单字单位 / 后置跨子句 / 兜底一致性 ---


@pytest.mark.parametrize(
    "sep",
    ["，", "。", "；", "\n"],
    ids=["comma", "period", "semicolon", "newline"],
)
def test_multiple_postposed_times_bind_to_own_occurrences(sep):
    spec = _spec(f"仿真60秒，第一次识别发生在第10秒{sep}第二次识别发生在第90秒")
    times = [item["time_sec"] for item in _sequence_value(spec)["action_times"]]
    assert times == [10.0, 90.0]
    assert [i["time_sec"] for i in _timed_overflows(spec, _laydown())] == [90.0]


@pytest.mark.parametrize(
    "requirement",
    [
        "仿真2分，第150秒识别路标",
        "仿真时长为2分钟，第150秒识别路标",
        "仿真时长为2分，第150秒识别路标",
    ],
    ids=["bare-fen", "full-minute", "duration-cue-bare-fen"],
)
def test_simu_duration_bare_fen_variants_all_extracted(requirement):
    spec = _spec(requirement)
    duration = next(f.value["duration_sec"] for f in spec.timing if f.kind == "duration")
    assert duration == 120.0
    assert [i["time_sec"] for i in _timed_overflows(spec, _laydown(duration_sec=120.0))] == [150.0]
    assert guess_duration(requirement) == 120.0


def test_postposed_time_does_not_borrow_other_clause():
    spec = _spec("仿真60秒，识别车牌，日志在第90秒自动清除")
    assert "action_times" not in _sequence_value(spec)
    assert _timed_overflows(spec, _laydown()) == []


def test_postposed_pure_time_clause_still_binds_back():
    spec = _spec("仿真60秒，识别车牌，时间在第90秒")
    assert _sequence_value(spec)["action_times"][0]["time_sec"] == 90.0


@pytest.mark.parametrize(
    "requirement,expected",
    [
        ("仿真2分", 120.0),
        ("仿真2分。", 120.0),
        ("运行1小时30分", 5400.0),
        ("北纬30度20分00秒，仿真60秒", 60.0),
    ],
    ids=["bare-fen", "bare-fen-period", "hour-plus-bare-fen", "angle-then-duration"],
)
def test_duration_extraction_and_fallback_agree(requirement, expected):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    extracted = next(
        (f.value["duration_sec"] for f in spec.timing if f.kind == "duration"), None
    )
    if "仿真" in requirement or "运行" in requirement:
        assert extracted == expected
    assert guess_duration(requirement) == expected


@pytest.mark.parametrize(
    "requirement,action_times,turn_delays,speed_times",
    [
        ("仿真60秒，第20秒识别路标，第90秒识别站牌", [20.0, 90.0], [], []),
        ("仿真60秒，120秒后转向正北", [], [120.0], []),
        ("120秒后转向正北，仿真60秒", [], [120.0], []),
        ("仿真60秒，日志保留300秒并识别文件类型", [], [], []),
        ("仿真60秒，第1分30秒识别车牌", [90.0], [], []),
        ("仿真60秒，第90秒自动识别站牌", [90.0], [], []),
        ("仿真60秒，第90秒车辆识别站牌", [90.0], [], []),
        ("仿真60秒，第90秒只识别一次", [90.0], [], []),
        ("仿真60秒，日志保留5分钟，车辆转向正北", [], [], []),
        ("仿真60秒，车辆到达站点2时转向正北", [], [], []),
        ("仿真60秒，温度达到20时加速到50公里/小时", [], [], []),
    ],
    ids=[
        "r1-two-identifications", "r1-turn-duration-first", "r1-turn-reordered",
        "r1-retention-not-moment", "r1-composite-identification",
        "r2-auto-modifier", "r2-vehicle-subject", "r2-only-once",
        "r2-retention-vs-turn", "r2-station-number", "r2-temperature-when",
    ],
)
def test_prior_round_original_texts(requirement, action_times, turn_delays, speed_times):
    spec = _spec(requirement)
    value = _sequence_value(spec) if any(f.kind == "sequence" for f in spec.timing) else {}
    got_times = [item["time_sec"] for item in value.get("action_times", [])]
    assert got_times == action_times
    got_turns = [
        f.value["delay_sec"] for f in spec.motion
        if f.kind == "turn" and "delay_sec" in f.value
    ]
    assert got_turns == turn_delays
    got_speeds = [
        f.value["time_sec"] for f in spec.motion if f.kind == "speed_event"
    ]
    assert got_speeds == speed_times


def test_prior_round_score_text_duration():
    spec = _spec("评分达到90分，仿真60秒")
    duration = next(f.value["duration_sec"] for f in spec.timing if f.kind == "duration")
    assert duration == 60.0
    assert guess_duration("评分达到90分，仿真60秒") == 60.0


# --- 第五轮复核：连续纯时间子句 / 系词空格 / 后置句界 / 兜底选时 ---


def test_consecutive_pure_time_clauses_bind_backward_each():
    spec = _spec("仿真60秒，第一次识别车牌，时间在第10秒，第二次识别车牌，时间在第90秒")
    times = [item["time_sec"] for item in _sequence_value(spec)["action_times"]]
    assert times == [10.0, 90.0]
    assert [i["time_sec"] for i in _timed_overflows(spec, _laydown())] == [90.0]


@pytest.mark.parametrize(
    "requirement",
    [
        "仿真时长为 2 分，第150秒识别路标",
        "仿真时长 为 2 分，第150秒识别路标",
    ],
    ids=["cue-with-copula", "space-before-copula"],
)
def test_duration_cue_with_space_before_copula(requirement):
    spec = _spec(requirement)
    duration = next(f.value["duration_sec"] for f in spec.timing if f.kind == "duration")
    assert duration == 120.0
    assert [i["time_sec"] for i in _timed_overflows(spec, _laydown(duration_sec=120.0))] == [150.0]
    checks = {c["name"]: c for c in _requirement_checks(spec, _laydown(duration_sec=120.0))}
    assert checks["需求时长"]["ok"] is True


@pytest.mark.parametrize(
    "sep",
    ["。", "；", "\n"],
    ids=["period", "semicolon", "newline"],
)
def test_postposed_time_never_crosses_sentence_boundary(sep):
    spec = _spec(f"仿真60秒，识别车牌{sep}第90秒，日志自动清除")
    assert "action_times" not in _sequence_value(spec)
    assert _timed_overflows(spec, _laydown()) == []


@pytest.mark.parametrize(
    "requirement,expected",
    [
        ("仿真60s，第90秒识别路标", 60.0),
        ("仿真1min30秒", 90.0),
        ("第90秒识别站牌，仿真60秒", 60.0),
        ("日志保留300秒，仿真60秒", 60.0),
    ],
    ids=["latin-duration-first", "latin-composite", "event-before-duration", "retention-before-duration"],
)
def test_guess_duration_prefers_cued_duration(requirement, expected):
    assert guess_duration(requirement) == expected


def test_latin_duration_extracted_in_spec_and_keeps_sequence():
    spec = _spec("仿真60s，第90秒识别路标")
    duration = next(f.value["duration_sec"] for f in spec.timing if f.kind == "duration")
    assert duration == 60.0
    assert _sequence_value(spec)["action_times"][0]["time_sec"] == 90.0
    spec2 = _spec("仿真1min30秒")
    assert next(f.value["duration_sec"] for f in spec2.timing if f.kind == "duration") == 90.0


# --- 第六轮复核：连续前置纯时间子句 / 中英文混合时长 ---


@pytest.mark.parametrize(
    "requirement",
    [
        "仿真60秒，在第10秒，识别路标，在第90秒，识别站牌",
        "仿真60秒，在第10秒，识别路标，在第90秒识别站牌",
        "仿真60秒，在第10秒识别路标，在第90秒识别站牌",
    ],
    ids=["both-leading-clauses", "second-leading-same-clause", "both-same-clause"],
)
def test_consecutive_leading_pure_time_clauses_bind_forward(requirement):
    spec = _spec(requirement)
    times = [item["time_sec"] for item in _sequence_value(spec)["action_times"]]
    assert times == [10.0, 90.0]
    assert [i["time_sec"] for i in _timed_overflows(spec, _laydown())] == [90.0]


def test_predicate_vs_adverbial_pure_clause_direction():
    # 谓语式纯时间子句归前一动作，状语式归后一动作，交替出现互不争用
    spec = _spec("仿真60秒，第一次识别车牌，时间在第10秒，在第90秒，第二次识别车牌")
    times = [item["time_sec"] for item in _sequence_value(spec)["action_times"]]
    assert times == [10.0, 90.0]


@pytest.mark.parametrize(
    "requirement",
    [
        "仿真1分钟30秒，第75秒识别路标",
        "仿真1min30s，第75秒识别路标",
        "仿真1min30秒，第75秒识别路标",
        "仿真1分钟30s，第75秒识别路标",
    ],
    ids=["cn-cn", "en-en", "en-cn", "cn-en"],
)
def test_mixed_language_composite_duration_consistent(requirement):
    spec = _spec(requirement)
    duration = next(f.value["duration_sec"] for f in spec.timing if f.kind == "duration")
    assert duration == 90.0
    assert guess_duration(requirement) == 90.0
    # 75 秒事件在 90 秒时长内：无超时披露
    assert _timed_overflows(spec, _laydown(duration_sec=90.0)) == []


# --- 通用溢出判定：需求事实来源 ---


@pytest.mark.parametrize(
    "requirement,time_sec",
    [
        ("红方 1 架战斗机巡逻，120 秒后转向正北，仿真 60 秒", 120.0),
        ("红方 1 架战斗机第 180 秒加速到 900 公里/小时，仿真 120 秒", 180.0),
        (
            "蓝方 6 架战斗机分 3 批进入空域，每批 2 架，各批间隔分别为 20 秒和 50 秒，仿真 60 秒",
            70.0,
        ),
    ],
    ids=["turn", "speed-event", "wave-last"],
)
def test_timed_overflows_cover_motion_and_wave_sources(requirement, time_sec):
    spec = _spec(requirement)
    laydown = _laydown(duration_sec=next(
        fact.value["duration_sec"] for fact in spec.timing if fact.kind == "duration"
    ))
    overflows = _timed_overflows(spec, laydown)
    assert [item["time_sec"] for item in overflows] == [time_sec]
    assert overflows[0]["source"] == "requirement_spec"
    assert f"超出仿真时长" in overflows[0]["detail"]


@pytest.mark.parametrize(
    "requirement",
    [
        "红方 1 架战斗机巡逻，仿真 60 秒，第 30 秒开火",
        "红方 1 架战斗机巡逻，仿真 60 秒，第 60 秒开火",
        "红方 1 架战斗机巡逻，发现目标后开火，仿真 120 秒",
        "红方 1 架战斗机巡逻，仿真 60 秒",
    ],
    ids=["within-duration", "at-duration-boundary", "untimed-action", "no-timed-event"],
)
def test_timed_overflows_empty_for_normal_and_boundary(requirement):
    spec = _spec(requirement)
    laydown = _laydown(duration_sec=next(
        (fact.value["duration_sec"] for fact in spec.timing if fact.kind == "duration"),
        60.0,
    ))
    assert _timed_overflows(spec, laydown) == []
    assert not any(
        check["name"] == "时间一致性" for check in _requirement_checks(spec, laydown)
    )


def test_timed_overflows_tolerates_malformed_action_times():
    raw = "红方战斗机巡逻"
    spec = RequirementSpec(
        raw=raw,
        timing=[
            TimingFact(
                kind="sequence",
                value={
                    "actions": ["fire"],
                    "action_times": ["bogus", {"action": "fire", "time_sec": "x"}],
                },
                ref=SourceRef(quote="巡逻", start=5, end=7),
            )
        ],
    )
    assert _timed_overflows(spec, _laydown()) == []


def test_timed_overflow_check_is_warning_not_failure():
    spec = _spec("红方 1 架战斗机在 30 度北 120 度东空域巡逻，仿真 60 秒，第 300 秒开火")
    checks = _requirement_checks(spec, _laydown())
    check = next(item for item in checks if item["name"] == "时间一致性")
    assert check["ok"] is True
    assert check["severity"] == "warning"
    assert "300" in check["detail"] and "60" in check["detail"]


# --- 通用溢出判定：部署结构来源 ---


def test_timed_overflows_cover_deployed_structures():
    laydown = Laydown(
        duration_sec=60.0,
        platforms=[
            _fighter(wave_count=3, wave_start_sec=50.0, wave_interval_sec=20.0),
            PlatformSpec(
                name="red_sat",
                side="red",
                domain="space",
                role="recon_satellite",
                route=[Waypoint(lat=31.0, lon=121.0)],
                orbit_burn_sec=90.0,
            ),
        ],
        missions=[
            MissionSpec(
                name="guard",
                executors=["red_fighter"],
                start_sec=90.0,
                end_sec=120.0,
            )
        ],
        behaviors=[
            BehaviorRule(
                id="timed_fire",
                source_quote="第 90 秒开火",
                actor=Selector(kind="side", side="red"),
                trigger=TriggerSpec(type="on_time", time_sec=90.0),
                actions=[ActionSpec(op="engage_target")],
            )
        ],
    )
    spec = _spec("红方 1 架战斗机巡逻，仿真 60 秒")
    overflows = _timed_overflows(spec, laydown)
    by_time = {item["time_sec"]: item for item in overflows}
    assert set(by_time) == {90.0, 120.0}
    assert all(item["source"] == "laydown" for item in overflows)
    # 同一时刻的多条部署来源合并披露，不重复成多条
    assert "定时触发" in "、".join(by_time[90.0]["labels"])
    assert "多波次入场" in "、".join(by_time[90.0]["labels"])


# --- 生成集成：状态与报告一致性 ---


def _deploy_with_mock(tmp_path, monkeypatch, requirement, laydown, mode):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(build, "parse_laydown", lambda req, *, spec: (laydown, ""))

    def fake_attempt(current, req, run_dir, with_behavior, *args, **kwargs):
        return {
            "files": {"main.txt": "platform red_fighter RED_AIR\n"},
            "behavior": {},
            "mission": {"ok": True, "errors": []},
            "checks": [],
            "evidence": {},
            "contract": build._contract_of(current),
            "passed": True,
        }

    monkeypatch.setattr(build, "_attempt", fake_attempt)
    return build.deploy(requirement, run_id="f1-timing", mode=mode, runs_dir=tmp_path / "runs")


TIMED_FIRE = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，仿真 60 秒，第 300 秒开火"


def test_generation_degrades_and_discloses_timed_overflow(tmp_path, monkeypatch):
    report = _deploy_with_mock(
        tmp_path, monkeypatch, TIMED_FIRE, _laydown(), mode="laydown"
    )
    assert report["status"] == "degraded"
    assert report["deliverable"] is True
    degradations = [
        item for item in report["degradations"]
        if item["code"] == "TIMED_EVENT_BEYOND_DURATION"
    ]
    assert len(degradations) == 1
    assert degradations[0]["stage"] == "timing_consistency"
    assert "300" in degradations[0]["detail"]


def test_generation_keeps_passed_when_timed_event_within_duration(tmp_path, monkeypatch):
    report = _deploy_with_mock(
        tmp_path,
        monkeypatch,
        "红方 1 架战斗机巡逻，仿真 60 秒，第 30 秒开火",
        _laydown(),
        mode="laydown",
    )
    assert report["status"] == "passed"
    assert report["deliverable"] is True
    assert not any(
        item["code"] == "TIMED_EVENT_BEYOND_DURATION" for item in report["degradations"]
    )


def test_generation_legacy_mode_marks_timed_overflow_approximated(tmp_path, monkeypatch):
    report = _deploy_with_mock(tmp_path, monkeypatch, TIMED_FIRE, _laydown(), mode=None)
    assert report["status"] == "approximated"
    assert report["deliverable"] is True
