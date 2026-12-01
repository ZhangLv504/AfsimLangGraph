"""射程来源策略：需求写了直接用，没写按弹种默认表，模型填的值不保留。"""

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.equipment import _fire_range_km
from afsim_lg.laydown import Laydown, PlatformSpec, Waypoint
from afsim_lg.laydown.build_ir.common import default_fire_range_km
from afsim_lg.laydown.build_ir.common import type_name
from afsim_lg.laydown.normalize import _normalize


def _fighter(**kwargs) -> PlatformSpec:
    payload = {
        "name": "red_fighter",
        "side": "red",
        "role": "fighter",
        "domain": "air",
        "count": 1,
        "equipment": ["radar", "comm", "aam"],
        "route": [Waypoint(lat=30.0, lon=120.0)],
    }
    payload.update(kwargs)
    return PlatformSpec(**payload)


def _normalize_with(requirement: str, *platforms: PlatformSpec) -> Laydown:
    laydown = Laydown(scenario=requirement, platforms=list(platforms))
    spec, _ = extract_requirement_spec(requirement)
    _normalize(laydown, spec)
    return laydown


def test_explicit_range_is_used_as_written() -> None:
    """需求显式写射程时原样落到 Laydown，不查默认表。"""
    requirement = "红方 1 架战斗机携带 2 枚空空导弹，射程 60 公里，在 30 度北 120 度东空域巡逻，仿真 120 秒。"
    laydown = _normalize_with(requirement, _fighter())
    assert laydown.platforms[0].weapon_range_km == 60.0


def test_model_range_is_ignored_without_requirement() -> None:
    """需求没写射程时，模型填的 200 km 必须被清掉并留痕。"""
    requirement = "红方 1 架战斗机发现目标后开火，仿真 120 秒。"
    laydown = _normalize_with(requirement, _fighter(weapon_range_km=200.0))
    platform = laydown.platforms[0]
    assert platform.weapon_range_km is None
    assert any("忽略模型给的 200 km" in note for note in laydown.auto_notes)


def test_default_table_covers_every_fire_family() -> None:
    """默认射程表按弹种取值；未知装备回落到通用兜底。"""
    assert default_fire_range_km(["aam"]) == 40.0
    assert default_fire_range_km(["sam"]) == 40.0
    assert default_fire_range_km(["arm"]) == 40.0
    assert default_fire_range_km(["tbm"]) == 300.0
    assert default_fire_range_km(["atgm"]) == 4.0
    assert default_fire_range_km(["spaa"]) == 6.0
    assert default_fire_range_km(["gun"]) == 3.0
    assert default_fire_range_km(["radar"]) == 12.0


def test_acceptance_range_uses_table_when_unset() -> None:
    """验收侧 `_fire_range_km` 与渲染侧共用同一张表。"""
    assert _fire_range_km(_fighter()) == 40.0


def test_explicit_range_wins_over_table_in_acceptance() -> None:
    """需求写了射程时，验收侧也用需求值。"""
    assert _fire_range_km(_fighter(weapon_range_km=60.0)) == 60.0


def test_indirect_range_model_value_is_cleared() -> None:
    """间瞄平台同样不允许模型填射程：清空后由射表按最近敌方距离决定。"""
    requirement = "红方 1 辆自行火炮在 34 度北 119 度东阵地部署，仿真 300 秒。"
    platform = PlatformSpec(
        name="red_spg",
        side="red",
        role="spg",
        domain="ground",
        count=1,
        equipment=["artillery"],
        route=[Waypoint(lat=34.0, lon=119.0)],
        weapon_range_km=25.0,
    )
    laydown = _normalize_with(requirement, platform)
    assert laydown.platforms[0].weapon_range_km is None
    assert any("忽略模型给的 25 km" in note for note in laydown.auto_notes)


def test_type_name_has_no_range_suffix_when_unset() -> None:
    """射程没写时不进类型指纹，避免同名类型被无意义地拆开。"""
    assert "_r" not in type_name(_fighter())
