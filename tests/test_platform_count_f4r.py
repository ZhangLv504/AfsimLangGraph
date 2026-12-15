"""S1 F4 复核修复：硬检查基准、豁免边界与两处计数口径同源。

对应复核意见：
- P1-01 原文计数不能喂给「需求数量」硬检查；
- P1-02 已给数量的角色不能再从 `actual` 侧扣一遍；
- P1-03 指挥链/回退角色不能无条件豁免；
- P2-01 `laydown/count_hint.py` 与抽取层必须是同一份实现。
"""

from __future__ import annotations

from afsim_lg.acceptance.requirement_checks import (
    _platform_count_hint,
    _requirement_checks,
    _unverified_instances,
)
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.raw import extract_platform_count_hint
from afsim_lg.laydown.count_hint import _platform_count_hint as laydown_hint
from afsim_lg.laydown.schema import Laydown

WAYPOINT_TEXT = "红方 2 架战斗机依次飞经 3 个航路点巡逻，仿真 120 秒"
AIRSPACE_TEXT = "红方 2 架战斗机在 2 个空域巡逻，仿真 120 秒"
PHASE_TEXT = "红方 2 架战斗机分 3 个阶段巡逻，仿真 120 秒"
COMMAND_TEXT = "红方 1 个指挥控制中心、2 架战斗机巡逻，仿真 120 秒"
FIGHTER_ONLY = "红方 2 架战斗机巡逻，仿真 60 秒"
IADS_TEXT = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、1 部跟踪雷达、"
    "1 个防空导弹发射器在 34 度北 119 度东部署，具备敌我识别能力；"
    "蓝方 1 架无人机从东侧远距离接近；绿方 1 架无人机从东侧远距离接近；仿真 1800 秒"
)


def _laydown(platforms: list[dict], duration: float = 120) -> Laydown:
    return Laydown.model_validate(
        {"scenario": "复核口径", "duration_sec": duration, "platforms": platforms}
    )


def _fighter(name: str = "red_fighter", count: int = 2) -> dict:
    return {
        "name": name,
        "side": "red",
        "role": "fighter",
        "domain": "air",
        "count": count,
        "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}],
    }


def _ground(name: str, role: str, count: int = 1) -> dict:
    return {
        "name": name,
        "side": "red",
        "role": role,
        "domain": "ground",
        "count": count,
        "route": [{"lat": 31.0, "lon": 121.0, "alt_m": 0.0, "speed_kts": 0.0}],
    }


def _destroyer(name: str = "red_destroyer") -> dict:
    return {
        "name": name,
        "side": "red",
        "role": "destroyer",
        "domain": "surface",
        "count": 1,
        "route": [{"lat": 30.5, "lon": 121.0, "alt_m": 0.0, "speed_kts": 20.0}],
    }


def _by_name(checks: list[dict], name: str) -> list[dict]:
    return [check for check in checks if check["name"] == name]


def test_non_platform_quantifiers_are_not_counted():
    """航路点/空域/阶段不是平台：原文计数回到 2，正常部署不再被硬判失败。"""
    for text in (WAYPOINT_TEXT, AIRSPACE_TEXT, PHASE_TEXT):
        spec, _ = extract_requirement_spec(text)
        assert extract_platform_count_hint(text) == 2, text
        assert _platform_count_hint(spec) == 2, text

        checks = _requirement_checks(spec, _laydown([_fighter()]))
        assert _by_name(checks, "需求数量")[0]["ok"] is True, text
        assert _by_name(checks, "平台数量") == [], text


def test_hard_count_check_uses_declared_units_only():
    """「需求数量」的基准是抽取到的单位数量，原文计数只做软告警上限。"""
    spec, _ = extract_requirement_spec(WAYPOINT_TEXT)
    checks = _requirement_checks(spec, _laydown([_fighter()]))

    assert _by_name(checks, "需求数量")[0]["detail"] == "需求数到 2 个平台，部署 2 个"


def test_counted_chain_role_is_not_deducted_twice():
    """原文给了数量的指挥所已计入 hint，不能再从 actual 侧扣除，否则多生的驱逐舰被吞掉。"""
    spec, _ = extract_requirement_spec(COMMAND_TEXT)
    laydown = _laydown([_ground("red_cp", "command_post"), _fighter(), _destroyer()])

    assert _unverified_instances(spec, laydown) == 0
    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "需求约 3 个实例，实际部署 4 个" in warnings[0]["detail"]
    assert "仍有 1 个未解释实例" in warnings[0]["detail"]


def test_counted_chain_role_extra_fighter_is_not_swallowed():
    """多生落在已给数量的角色上（战斗机）同样要报，不能被指挥所豁免带过。"""
    spec, _ = extract_requirement_spec(COMMAND_TEXT)
    laydown = _laydown([_ground("red_cp", "command_post"), _fighter(count=3)])

    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "仍有 1 个未解释实例" in warnings[0]["detail"]


def test_hallucinated_chain_role_without_iads_warns():
    """原文没有指挥链、也没提指挥所，凭空多出的指挥所要告警。"""
    spec, _ = extract_requirement_spec(FIGHTER_ONLY)
    laydown = _laydown([_fighter(), _ground("red_cp", "command_post")], duration=60)

    assert _unverified_instances(spec, laydown) == 0
    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "仍有 1 个未解释实例" in warnings[0]["detail"]
    assert "疑似原文未声明：red_cp" in warnings[0]["detail"]


def test_warning_points_out_undeclared_platform_names():
    """多生告警点名不在 spec.units 覆盖范围内的平台，已声明角色不列入嫌疑清单。"""
    spec, error = extract_requirement_spec(
        "红方 2 架战斗机、蓝方 1 艘潜艇巡逻，仿真 120 秒"
    )
    assert error == ""
    laydown = _laydown(
        [
            _fighter(),
            {
                "name": "blue_submarine",
                "side": "blue",
                "role": "submarine",
                "domain": "subsurface",
                "count": 1,
                "route": [{"lat": 30.0, "lon": 121.0, "alt_m": -50.0, "speed_kts": 8.0}],
            },
            {
                "name": "red_submarine",
                "side": "red",
                "role": "submarine",
                "domain": "subsurface",
                "count": 1,
                "route": [{"lat": 30.5, "lon": 121.5, "alt_m": -50.0, "speed_kts": 8.0}],
            },
            _destroyer("red_destroyer"),
        ]
    )

    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert warnings[0]["ok"] is True and warnings[0]["severity"] == "warning"
    assert "疑似原文未声明：red_submarine、red_destroyer" in warnings[0]["detail"]
    assert "blue_submarine" not in warnings[0]["detail"]
    assert "red_fighter" not in warnings[0]["detail"]


def test_warning_suspects_exclude_count_less_and_chain_roles():
    """原文只写存在（count is None）的角色与 IADS 补齐节点不列入嫌疑平台名。"""
    spec, _ = extract_requirement_spec("红方 2 架战斗机、指挥所各一处，仿真 60 秒")
    laydown = _laydown(
        [
            _fighter(),
            _ground("red_cp", "command_post"),
            _ground("red_awacs", "awacs"),
            _ground("red_extra_post", "default_ground_static"),
        ]
    )

    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "疑似原文未声明：red_awacs、red_extra_post" in warnings[0]["detail"]
    assert "red_cp" not in warnings[0]["detail"]

    iads_spec, _ = extract_requirement_spec(IADS_TEXT)
    iads_laydown = _laydown(
        [
            _ground("red_sam_battalion", "sam_battalion", count=1),
            _ground("red_cp", "command_post"),
            _ground("red_ew_radar", "ew_radar"),
            _ground("red_acq_radar", "acq_radar"),
            _ground("red_ttr", "ttr"),
            _ground("red_launcher", "sam_launcher"),
            _ground("red_iads_cmdr", "iads_cmdr"),
            _ground("red_extra_1", "default_ground_static"),
            _ground("red_extra_2", "default_ground_static"),
            _ground("red_extra_3", "default_ground_static"),
        ]
    )

    iads_warnings = _by_name(_requirement_checks(iads_spec, iads_laydown), "平台数量")
    assert len(iads_warnings) == 1
    assert "疑似原文未声明：red_extra_1、red_extra_2、red_extra_3" in iads_warnings[0]["detail"]
    for exempt in ("red_cp", "red_iads_cmdr", "red_ew_radar"):
        assert exempt not in iads_warnings[0]["detail"]


def test_hallucinated_fallback_role_warns():
    """原文没提任何设施，凭空多出的回退角色平台要告警。"""
    spec, _ = extract_requirement_spec(FIGHTER_ONLY)
    laydown = _laydown([_fighter(), _ground("red_facility", "default_surface", count=3)], duration=60)

    assert _unverified_instances(spec, laydown) == 0
    warnings = _by_name(_requirement_checks(spec, laydown), "平台数量")
    assert len(warnings) == 1
    assert "仍有 3 个未解释实例" in warnings[0]["detail"]
    assert "疑似原文未声明：red_facility" in warnings[0]["detail"]


def test_iads_structure_chain_node_is_exempt():
    """原文确实构造成 IADS 层级时，结构补齐的指挥节点不算多生。"""
    spec, _ = extract_requirement_spec(IADS_TEXT)
    laydown = _laydown(
        [
            _ground("red_sam_battalion", "sam_battalion", count=1),
            _ground("red_cp", "command_post"),
            _ground("red_ew_radar", "ew_radar"),
            _ground("red_acq_radar", "acq_radar"),
            _ground("red_ttr", "ttr"),
            _ground("red_launcher", "sam_launcher"),
            _ground("red_iads_cmdr", "iads_cmdr"),
        ]
    )

    assert _unverified_instances(spec, laydown) == 1
    assert _by_name(_requirement_checks(spec, laydown), "平台数量") == []


def test_count_hint_has_single_implementation():
    """P2-01：解析侧与抽取侧必须是同一份实现，完整 IADS 上不得再分叉。"""
    for text in (
        WAYPOINT_TEXT,
        COMMAND_TEXT,
        FIGHTER_ONLY,
        IADS_TEXT,
        "红方一个防空营，含 3 个连，每连 4 辆发射车，仿真 600 秒",
    ):
        assert laydown_hint(text) == extract_platform_count_hint(text), text

    assert extract_platform_count_hint(IADS_TEXT) == 0
    spec, _ = extract_requirement_spec(IADS_TEXT)
    assert spec.platform_count_hint == 0
    # 验收侧上限仍取抽取到的单位数量之和，用于软告警比较
    assert _platform_count_hint(spec) == 8