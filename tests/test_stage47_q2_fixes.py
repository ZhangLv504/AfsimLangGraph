"""阶段47-Q2：清零 156 基线剩余 3 条失败根因的离线回归。

覆盖：
1. g56 角色同义归一（`rocket` → `mlrs`，域修正为 ground；未知角色回退不放宽）；
2. g98 三方/多条相对关系几何落位（从属阵营锚回主锚点、防重叠不二次推歪）；
3. g155 IADS 未声明同义杂散平台清理（command_post / sam_site，幂等）。
"""

from __future__ import annotations

import pytest

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import equipment as equipment_rules
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.domain.rules import iads as iads_rules
from afsim_lg.laydown.parse import _sanitize_payload, parse_laydown
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.roles import (
    ROLES,
    ROLE_BY_KEY,
    role_by_key,
    role_synonym,
)
from afsim_lg.laydown.schema import (
    Laydown,
    PlatformSpec,
    RelativePlacement,
    Waypoint,
)


def _spec(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    return spec


G56_REQUIREMENT = "红方 2 辆火箭炮在 34 度北 119 度东，蓝方 1 个指挥所在 25 公里外，射程 30 公里，仿真 300 秒"


def _g56_raw_payload() -> dict:
    """复现 g56 失败现场：模型把“火箭炮”写成 role=rocket 且未给装备。"""
    return {
        "scenario": "火箭炮阵地",
        "duration_sec": 300.0,
        "platforms": [
            {
                "name": "red_rocket",
                "side": "red",
                "domain": "surface",
                "role": "rocket",
                "count": 2,
            },
            {
                "name": "blue_command_post",
                "side": "blue",
                "domain": "ground",
                "role": "command_post",
                "count": 1,
                "equipment": ["comm"],
            },
        ],
    }


def test_role_synonym_table_is_narrow_and_catalog_untouched():
    """同义表只做等值命中，不污染 41 种角色目录与别名表。"""
    assert role_synonym("rocket").key == "mlrs"
    assert role_synonym(" Rocket ").key == "mlrs"
    assert role_synonym("hovercraft") is None
    assert role_synonym(None) is None
    assert role_synonym("") is None
    # 别名表不收录 rocket：避免 role_by_name 用子串把 red_rocket 猜成 mlrs
    assert role_by_key("rocket") is None
    assert len(ROLES) == 41
    assert len(ROLE_BY_KEY) == 41


def test_sanitize_payload_normalizes_rocket_role_domain_and_note_is_stable():
    payload = _g56_raw_payload()
    _sanitize_payload(payload, requirement=G56_REQUIREMENT)
    red = payload["platforms"][0]
    assert red["role"] == "mlrs"
    assert red["domain"] == "ground"
    notes = payload.get("auto_notes") or []
    assert any("「rocket」" in note and "mlrs" in note for note in notes)
    # 重复清洗不得重复追加说明
    _sanitize_payload(payload, requirement=G56_REQUIREMENT)
    assert payload["auto_notes"].count(notes[0]) == 1 and len(notes) == 1


def test_g56_rocket_alias_no_default_fallback_and_no_duplicate_mlrs():
    """g56 现场：red_rocket 归一为 mlrs，不再补 red_mlrs、不再回退 default_surface。"""
    requirement = G56_REQUIREMENT
    spec = _spec(requirement)
    gateway = FakeGateway(structured=[_g56_raw_payload()])
    laydown, error = parse_laydown(requirement, gateway=gateway, spec=spec)
    assert error == ""

    names = [platform.name for platform in laydown.platforms]
    assert names == ["red_rocket", "blue_command_post"]
    assert not any("red_mlrs" in name for name in names)
    red = laydown.platforms[0]
    assert red.side == "red"
    assert red.role == "mlrs"
    assert red.domain == "ground"
    assert red.count == 2
    assert "rocket" in red.equipment
    assert laydown.default_fallbacks == []
    assert not any(
        "默认角色" in note or "default_surface" in note for note in laydown.auto_notes
    )
    assert not any("默认角色兜底" in note for note in laydown.auto_notes)
    routes = geometry_rules.resolve_routes(laydown)
    red_pt = routes["red_rocket"][0]
    blue_pt = routes["blue_command_post"][0]
    assert red_pt.lat == pytest.approx(34.0, abs=0.05)
    assert red_pt.lon == pytest.approx(119.0, abs=0.05)
    assert geometry_rules._point_distance(
        red_pt.lat, red_pt.lon, blue_pt.lat, blue_pt.lon
    ) == pytest.approx(25.0, abs=1.0)


def test_unknown_role_still_falls_back_to_default_and_records_fallback():
    """守卫：真正未知角色仍走 DEFAULT_FALLBACK 原口径，不被同义表放行。"""
    requirement = "红方 1 辆坦克在 34 度北 119 度东，蓝方 1 个指挥所在 25 公里外，仿真 120 秒"
    raw = {
        "scenario": "未知角色",
        "duration_sec": 120.0,
        "platforms": [
            {
                "name": "red_mech",
                "side": "red",
                "domain": "ground",
                "role": "mech_walker",
                "count": 1,
                "equipment": ["comm"],
            },
            {
                "name": "blue_command_post",
                "side": "blue",
                "domain": "ground",
                "role": "command_post",
                "count": 1,
                "equipment": ["comm"],
            },
        ],
    }
    # 清洗层不认识真正未知角色：role 原样保留，不被同义表改写
    cleaned = _sanitize_payload(
        {
            "duration_sec": 120.0,
            "platforms": [dict(item) for item in raw["platforms"]],
        },
        requirement=requirement,
    )
    assert cleaned["platforms"][0]["role"] == "mech_walker"
    assert cleaned["platforms"][0]["domain"] == "ground"
    assert not cleaned.get("auto_notes")

    laydown = Laydown(
        scenario="未知角色",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_mech",
                side="red",
                domain="ground",
                role="mech_walker",
                count=1,
                equipment=["comm"],
                route=[Waypoint(lat=34.0, lon=119.0)],
            ),
            PlatformSpec(
                name="blue_command_post",
                side="blue",
                domain="ground",
                role="command_post",
                count=1,
                equipment=["comm"],
                route=[Waypoint(lat=34.2, lon=119.0)],
            ),
        ],
    )
    run_pipeline(laydown, _spec(requirement))
    red = next(platform for platform in laydown.platforms if platform.name == "red_mech")
    assert red.role in {"default_ground_static", "default_ground_mobile"}
    assert laydown.default_fallbacks
    assert any("mech_walker" in reason for reason in laydown.default_fallbacks)
    assert any("默认角色" in note for note in laydown.auto_notes)