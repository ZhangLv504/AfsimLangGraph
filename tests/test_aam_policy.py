"""角色空空导弹策略：fighter 默认挂载，支援机 never，特定角色 explicit。"""

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import Laydown, PlatformSpec, Waypoint
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.roles import aam_policy_for, role_by_key


def _platform(
    name: str,
    role: str,
    *,
    side: str = "red",
    equipment: list[str] | None = None,
) -> PlatformSpec:
    return PlatformSpec(
        name=name,
        side=side,
        role=role,
        domain="air",
        count=1,
        equipment=list(equipment or ["radar", "comm"]),
        route=[Waypoint(lat=30.0, lon=120.0)],
    )


def _normalize_with(requirement: str, *platforms: PlatformSpec) -> Laydown:
    laydown = Laydown(scenario=requirement, platforms=list(platforms))
    spec, _ = extract_requirement_spec(requirement)
    _normalize(laydown, spec)
    return laydown


def test_fighter_declares_aam_default() -> None:
    """fighter 的默认装备里必须有 aam，策略为 default。"""
    fighter = role_by_key("fighter")
    assert fighter is not None
    assert "aam" in fighter.equipment
    assert fighter.aam_policy == "default"


def test_unknown_role_is_never() -> None:
    """未知角色按 never 处理，新增角色忘标记时不会静默获得空战能力。"""
    assert aam_policy_for(None) == "never"
    assert aam_policy_for("not_a_role") == "never"


def test_fighter_keeps_aam_when_requirement_engages() -> None:
    """需求写“迎击”时，fighter 的默认 aam 不能被当作未提及装备裁掉。"""
    requirement = "蓝方 1 架战斗机巡逻，红方 1 架战斗机接近，蓝方发现目标后迎击，仿真 300 秒。"
    laydown = _normalize_with(
        requirement,
        _platform("blue_fighter", "fighter", side="blue"),
        _platform("red_fighter", "fighter"),
    )
    for platform in laydown.platforms:
        assert "aam" in platform.equipment


def test_fighter_loses_aam_without_engagement() -> None:
    """纯巡逻没有交战语义时，默认 aam 仍按“需求未提及”裁掉。"""
    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，仿真 300 秒。"
    laydown = _normalize_with(requirement, _platform("red_fighter", "fighter"))
    assert "aam" not in laydown.platforms[0].equipment
    assert any("aam" in note for note in laydown.auto_notes)


def test_never_role_does_not_get_aam_from_fire_words() -> None:
    """预警机即使出现在“开火”语境，也不按域兜底补空空导弹。"""
    requirement = "红方 1 架预警机发现目标后开火，仿真 120 秒。"
    laydown = _normalize_with(requirement, _platform("red_awacs", "awacs"))
    assert "aam" not in laydown.platforms[0].equipment


def test_never_role_drops_model_added_aam() -> None:
    """模型给轰炸机硬塞的 aam 要按角色策略移除。"""
    requirement = "红方 1 架轰炸机打击蓝方驱逐舰，仿真 300 秒。"
    laydown = _normalize_with(
        requirement,
        _platform("red_bomber", "bomber", equipment=["radar", "aam"]),
    )
    assert "aam" not in laydown.platforms[0].equipment
    assert any("已移除 aam" in note for note in laydown.auto_notes)


def test_explicit_role_gets_aam_on_fire_request() -> None:
    """电子战飞机属于 explicit 档：需求要求火力时仍按域兜底补 aam。"""
    requirement = "红方 1 架电子战飞机发射导弹，仿真 120 秒。"
    laydown = _normalize_with(
        requirement,
        _platform("red_ew", "ew_aircraft", equipment=["radar", "jammer", "comm"]),
    )
    assert "aam" in laydown.platforms[0].equipment


def test_negation_still_removes_default_aam() -> None:
    """否定句优先级高于角色默认：不携带空空导弹必须移除。"""
    requirement = "红方 1 架战斗机不携带空空导弹，在 30 度北 120 度东空域巡逻，仿真 300 秒。"
    laydown = _normalize_with(requirement, _platform("red_fighter", "fighter"))
    assert "aam" not in laydown.platforms[0].equipment


def test_arm_mix_drops_default_aam() -> None:
    """战斗机挂反辐射导弹时，默认 aam 仍按既有规则移除。"""
    requirement = "红方 1 架战斗机携带反辐射导弹，在 30 度北 120 度东空域巡逻，仿真 300 秒。"
    laydown = _normalize_with(
        requirement,
        _platform("red_fighter", "fighter", equipment=["radar", "comm", "arm"]),
    )
    assert "arm" in laydown.platforms[0].equipment
    assert "aam" not in laydown.platforms[0].equipment
