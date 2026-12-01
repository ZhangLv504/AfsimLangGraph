"""绝对坐标解析：十进制度与 DMS 写法。"""

import pytest

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.coords import iter_declared_points
from afsim_lg.domain.requirement.raw import _apply_declared_positions
from afsim_lg.laydown.schema import Laydown, PlatformSpec


def test_decimal_point_stays_supported():
    points = iter_declared_points("红方在 30 度北 120 度东空域巡逻")

    assert len(points) == 1
    assert points[0].lat == pytest.approx(30.0)
    assert points[0].lon == pytest.approx(120.0)
    assert points[0].source == "declared_point"


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("北纬 30 度 15 分 00 秒、东经 120 度 00 分 00 秒", "dms_cjk"),
        ("30°15'00\"N 120°00'00\"E", "dms_symbol"),
        ("30:15:00N 120:00:00E", "dms_colon"),
    ],
)
def test_dms_formats_parse_to_decimal_degrees(text, source):
    points = iter_declared_points(text)

    assert len(points) == 1
    assert points[0].lat == pytest.approx(30.25)
    assert points[0].lon == pytest.approx(120.0)
    assert points[0].source == source


def test_dms_fact_extraction_and_declared_position_application():
    requirement = (
        "红方 1 架战斗机在北纬 30 度 15 分 00 秒、"
        "东经 120 度 00 分 00 秒空域巡逻，仿真 300 秒"
    )
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    assert len(spec.positions) == 1
    assert spec.positions[0].lat == pytest.approx(30.25)
    assert spec.positions[0].lon == pytest.approx(120.0)
    assert spec.positions[0].value["source_pattern"] == "dms_cjk"

    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_fighter", side="red", role="fighter", count=1)
        ]
    )
    _apply_declared_positions(laydown, requirement)

    assert laydown.platforms[0].route[0].lat == pytest.approx(30.25)
    assert laydown.platforms[0].route[0].lon == pytest.approx(120.0)


def test_invalid_dms_minutes_are_ignored():
    assert iter_declared_points("北纬 30 度 75 分 00 秒、东经 120 度 00 分 00 秒") == []
