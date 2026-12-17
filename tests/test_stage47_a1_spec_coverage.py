"""阶段47-A1 写法覆盖与残差收敛：抽取层 span 认领与中文写法变体测试。"""

import json
from pathlib import Path

import pytest

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

GOLD_PATH = Path(__file__).parent / "nlu" / "gold.json"

# 阶段47收尾实测中 residual 指向这三类认领缺陷的 13 条用例（不含 g123 behavior 残差）。
RESIDUAL_CASE_IDS = (
    "g02-formation",
    "g17-formation-shape",
    "g45-echelon",
    "g104-wave-formation",
    "g108-formation-speed",
    "g115-diamond-formation",
    "g145-fighter-line-formation",
    "g146-fighter-column-formation",
    "g147-formation-holding",
    "g13-intervals",
    "g23-four-waves",
    "g84-wave-absolute-start",
    "g81-brigade-still-soft",
)


def _gold_cases() -> dict[str, dict]:
    data = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    return {case["id"]: case for case in data["cases"]}


def _assert_source_invariant(raw: str, spec) -> None:
    """I2：所有事实的 ref / side_ref 必须能在原文按区间原样回查。"""
    for field in spec.summary():
        if field == "residual":
            continue
        for fact in getattr(spec, field):
            assert raw[fact.ref.start : fact.ref.end] == fact.ref.quote, (
                field,
                fact.ref,
            )
            if fact.side_ref is not None:
                assert raw[fact.side_ref.start : fact.side_ref.end] == fact.side_ref.quote, (
                    field,
                    fact.side_ref,
                )


def _normalized(raw: str, *, count: int, duration: float = 300.0):
    spec, error = extract_requirement_spec(raw)
    assert error == ""
    laydown = Laydown(
        duration_sec=duration,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=count,
                spacing_km=1.0,
                route=[Waypoint(lat=30.0, lon=120.0)],
            )
        ],
    )
    _normalize(laydown, spec)
    return spec, laydown.platforms[0]


def test_a1_residual_cases_have_no_unclaimed_clauses():
    cases = _gold_cases()
    for case_id in RESIDUAL_CASE_IDS:
        raw = cases[case_id]["requirement"]
        spec, error = extract_requirement_spec(raw)
        assert error == "", case_id
        assert spec.residual == [], (case_id, [(f.kind, f.text) for f in spec.residual])
        _assert_source_invariant(raw, spec)


def test_a1_formation_spacing_fact_claims_full_clause():
    cases = _gold_cases()
    expected_km = {
        "g02-formation": 5.0,
        "g17-formation-shape": 5.0,
        "g45-echelon": 3.0,
        "g104-wave-formation": 3.0,
        "g108-formation-speed": 4.0,
        "g115-diamond-formation": 3.0,
        "g145-fighter-line-formation": 3.0,
        "g146-fighter-column-formation": 2.0,
        "g147-formation-holding": 3.0,
    }
    for case_id, want_km in expected_km.items():
        raw = cases[case_id]["requirement"]
        spec, error = extract_requirement_spec(raw)
        assert error == "", case_id
        facts = [f for f in spec.relations if f.relation == "formation_spacing"]
        assert len(facts) == 1, case_id
        fact = facts[0]
        assert fact.ref.quote == raw[fact.ref.start : fact.ref.end]
        assert "间距" in fact.ref.quote
        assert fact.ref.start > 0  # 不能错指到原文开头的“红方 N 架”
        assert fact.distance_km == pytest.approx(want_km)


def test_a1_g81_mixed_placeholder_claims_per_company_clause():
    raw = _gold_cases()["g81-brigade-still-soft"]["requirement"]
    spec, error = extract_requirement_spec(raw)
    assert error == ""
    assert spec.residual == []
    mixed = [fact for fact in spec.organization if fact.mixed]
    assert len(mixed) == 1
    fact = mixed[0]
    assert fact.per_company == 3
    assert "每连 3 辆" in fact.ref.quote
    assert raw[fact.ref.start : fact.ref.end] == fact.ref.quote
    # 混编营软拦能力边界不变：仍以 unsupported/organization 报告。
    assert any(
        item.category == "organization" for item in scan(spec).unsupported
    )


def test_a1_g123_behavior_residual_is_preserved():
    raw = _gold_cases()["g123-c2-chain"]["requirement"]
    spec, error = extract_requirement_spec(raw)
    assert error == ""
    assert [(item.kind, item.text) for item in spec.residual] == [
        ("behavior", "雷达站发现目标后上报给指挥所")
    ]


@pytest.mark.parametrize(
    ("raw", "expected_km", "expected_quote"),
    [
        (
            "红方 4 架战斗机以楔形编队飞行，编队间距 3 公里，仿真 180 秒",
            3.0,
            "编队间距 3 公里",
        ),
        (
            "红方 4 架战斗机以梯队编队飞行，队形间距 800 米，仿真 180 秒",
            0.8,
            "队形间距 800 米",
        ),
        (
            "红方 4 架战斗机编队飞行，保持间距 2 公里，仿真 180 秒",
            2.0,
            "保持间距 2 公里",
        ),
        (
            "红方 4 架战斗机编队飞行，机间距 500 米，仿真 180 秒",
            0.5,
            "机间距 500 米",
        ),
        (
            "红方 4 架战斗机编队飞行，舰间距 1.5 公里，仿真 180 秒",
            1.5,
            "舰间距 1.5 公里",
        ),
        (
            "红方 4 架战斗机编队飞行，车间距 400 米，仿真 180 秒",
            0.4,
            "车间距 400 米",
        ),
    ],
)
def test_a1_spacing_writing_variants_extract_and_normalize(
    raw, expected_km, expected_quote
):
    spec, platform = _normalized(raw, count=4, duration=180.0)
    _assert_source_invariant(raw, spec)
    facts = [f for f in spec.relations if f.relation == "formation_spacing"]
    assert len(facts) == 1
    assert facts[0].ref.quote == expected_quote
    assert facts[0].distance_km == pytest.approx(expected_km)
    assert platform.spacing_km == pytest.approx(expected_km)
    assert spec.residual == []


@pytest.mark.parametrize(
    ("raw", "count", "expected_count", "expected_intervals", "expected_start", "quote_part"),
    [
        (
            "红方 6 架战斗机分 3 批进入，分别间隔 20 秒和 40 秒，"
            "在 30 度北 120 度东空域巡逻，仿真 240 秒",
            6,
            3,
            [20.0, 40.0],
            0.0,
            "分别间隔 20 秒和 40 秒",
        ),
        (
            "红方 8 架战斗机分 4 批进入，依次间隔 15 秒、30 秒和 45 秒，"
            "在 30 度北 120 度东空域巡逻，仿真 300 秒",
            8,
            4,
            [15.0, 30.0, 45.0],
            0.0,
            "依次间隔 15 秒、30 秒和 45 秒",
        ),
        (
            "红方 6 架战斗机分 3 批进入，波次间隔分别为 20 秒和 40 秒，仿真 240 秒",
            6,
            3,
            [20.0, 40.0],
            0.0,
            "波次间隔分别为 20 秒和 40 秒",
        ),
        (
            "红方 4 架战斗机分两批进入，第 1 批于 30 秒进入、第 2 批于 90 秒进入，"
            "仿真 300 秒",
            4,
            2,
            [60.0],
            30.0,
            "第 1 批于 30 秒进入",
        ),
        (
            "红方 4 架战斗机分两批进入，第 1 波次 30 秒入场、第 2 波次 90 秒入场，"
            "仿真 300 秒",
            4,
            2,
            [60.0],
            30.0,
            "第 1 波次 30 秒入场",
        ),
        (
            "红方 4 架战斗机分两批进入，第一批 30 秒入场、第二批 90 秒入场，仿真 300 秒",
            4,
            2,
            [60.0],
            30.0,
            "第一批 30 秒入场",
        ),
    ],
)
def test_a1_wave_writing_variants_extract_and_normalize(
    raw,
    count,
    expected_count,
    expected_intervals,
    expected_start,
    quote_part,
):
    spec, platform = _normalized(raw, count=count)
    _assert_source_invariant(raw, spec)
    waves = [f for f in spec.timing if f.kind == "wave"]
    assert len(waves) == 1
    wave = waves[0]
    assert quote_part in wave.ref.quote
    assert wave.value["count"] == expected_count
    assert wave.value["intervals_sec"] == expected_intervals
    assert wave.value["start_sec"] == pytest.approx(expected_start)
    assert platform.wave_count == expected_count
    assert platform.wave_intervals == expected_intervals
    assert platform.wave_start_sec == pytest.approx(expected_start)


def test_a1_wave_span_stays_within_its_own_sentence():
    raw = (
        "红方 6 架战斗机分 3 批进入，间隔分别是 20 秒和 40 秒。"
        "蓝方 2 架战斗机在 30 度北 120 度东巡逻，仿真 240 秒。"
    )
    spec, error = extract_requirement_spec(raw)
    assert error == ""
    wave = next(f for f in spec.timing if f.kind == "wave")
    assert "。" not in wave.ref.quote
    assert wave.ref.end <= raw.index("。")


@pytest.mark.parametrize(
    ("raw", "expected_km"),
    [
        ("红方 4 架战斗机编队飞行，间距 500 m，仿真 180 秒", 0.5),
        ("红方 4 架战斗机编队飞行，间距 2 km，仿真 180 秒", 2.0),
    ],
)
def test_a1_spacing_english_units_require_word_boundary(raw, expected_km):
    spec, error = extract_requirement_spec(raw)
    assert error == ""
    facts = [f for f in spec.relations if f.relation == "formation_spacing"]
    assert len(facts) == 1
    assert facts[0].distance_km == pytest.approx(expected_km)


@pytest.mark.parametrize(
    "raw",
    [
        "红方 4 架战斗机分 2 批进入，间隔 2 min，仿真 300 秒",
        "红方 4 架战斗机分 2 批进入，间隔 500 ms，仿真 300 秒",
    ],
)
def test_a1_spacing_does_not_truncate_min_or_ms_units(raw):
    spec, error = extract_requirement_spec(raw)
    assert error == ""
    assert [f for f in spec.relations if f.relation == "formation_spacing"] == []
