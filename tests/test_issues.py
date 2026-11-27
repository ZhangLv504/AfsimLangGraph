"""稳定错误码与修复分流契约。"""

import json

import pytest

from afsim_lg.issues import (
    Issue,
    annotate_checks,
    classify_check,
    issues_from_attempt,
    patch_context,
    retry_policy,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


@pytest.mark.parametrize(
    ("name", "code", "action"),
    [
        ("行为片段", "BEHAVIOR_FRAGMENT", "skip"),
        ("行为开火", "BEHAVIOR_FRAGMENT", "skip"),
        ("能力边界", "CAPABILITY_UNSUPPORTED", "abort"),
        ("能力边界（软拦）", "CAPABILITY_UNSUPPORTED", "abort"),
        ("渲染失败", "RENDER_MISSION", "abort"),
        ("静态检查", "RENDER_MISSION", "abort"),
        ("装备适配", "EQUIPMENT_MISMATCH", "repair"),
        ("装备超出需求", "EQUIPMENT_MISMATCH", "repair"),
        ("雷达挂载", "EQUIPMENT_MISMATCH", "repair"),
        ("火力挂载", "EQUIPMENT_MISMATCH", "repair"),
        ("编制", "ORGANIZATION_MISMATCH", "repair"),
        ("需求数量", "REQUIREMENT_COUNT", "repair"),
        ("需求数量（分方）", "REQUIREMENT_COUNT", "repair"),
        ("需求间距", "GEOMETRY_MISMATCH", "repair"),
        ("需求方位", "GEOMETRY_MISMATCH", "repair"),
        ("初始间距", "GEOMETRY_MISMATCH", "repair"),
        ("平台域", "GEOMETRY_MISMATCH", "repair"),
        ("需求批次", "TIMING_MISMATCH", "repair"),
        ("卫星轨道", "ORBIT_MISMATCH", "repair"),
        ("雷达探测", "EVENT_EXPECTATION", "repair"),
    ],
)
def test_known_failure_classification(name, code, action):
    issue = classify_check({"name": name, "ok": False, "detail": "失败"})

    assert issue.code == code
    assert retry_policy([issue], mission_ok=True).action == action


def test_annotate_checks_double_writes_only_failures():
    checks = annotate_checks(
        [
            {"name": "需求数量", "ok": True, "detail": "一致"},
            {"name": "需求数量", "ok": False, "detail": "少给"},
        ]
    )

    assert checks[0] == {"name": "需求数量", "ok": True, "detail": "一致"}
    assert checks[1]["code"] == "REQUIREMENT_COUNT"
    assert checks[1]["path"] == "platforms[*].count"
    assert checks[1]["name"] == "需求数量"
    assert checks[1]["detail"] == "少给"


def test_mission_only_failure_is_render_abort():
    issues = issues_from_attempt(
        {"mission": {"ok": False, "errors": ["Unknown command"]}, "checks": []}
    )

    assert [issue.code for issue in issues] == ["RENDER_MISSION"]
    assert retry_policy(issues, mission_ok=False).action == "abort"


def test_patch_context_contains_only_routed_fields():
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                count=4,
                route=[Waypoint(lat=30, lon=120)],
            )
        ]
    )
    issue = Issue("REQUIREMENT_COUNT", "platforms[*].count", "需求数量", "少给")

    context = patch_context(laydown, [issue])
    platform = context["platforms"][0]

    assert platform["count"] == 4
    assert "route" not in platform
    assert platform["name"] == "red_fighter"


def test_patch_context_is_json_serializable():
    """几何修复上下文里的 route 必须转成字典，不能直接塞 Waypoint 对象。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[Waypoint(lat=30, lon=120)],
            )
        ]
    )
    issue = Issue("GEOMETRY_MISMATCH", "platforms[*].route", "航路", "位置错误")

    context = patch_context(laydown, [issue])

    assert context["platforms"][0]["route"] == [
        {"lat": 30.0, "lon": 120.0, "alt_m": 0.0, "speed_kts": None}
    ]
    json.dumps(context)
