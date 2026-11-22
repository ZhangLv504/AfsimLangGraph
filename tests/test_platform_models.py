"""机型目录的单元测试：识别、派生、包线与渲染。"""

from afsim_lg.laydown import Laydown, PlatformSpec, Waypoint, render, type_name
from afsim_lg.laydown.build import _apply_roles, _apply_models, _semantic_problem
from afsim_lg.laydown.platforms import (
    MODELS,
    catalog_text,
    model_by_key,
    model_by_name,
    model_mentioned,
)


def _laydown(*platforms: PlatformSpec) -> Laydown:
    return Laydown(scenario="机型用例", duration_sec=240.0, platforms=list(platforms))


def test_catalog_covers_every_key() -> None:
    """清单文本要覆盖全部机型，否则提示词里的选项与代码会脱节。"""
    text = catalog_text()
    for model in MODELS:
        assert model.key in text
        assert model.label in text


def test_model_by_name_matches_aliases() -> None:
    """平台名里的机型片段要能认出来，且不误认通用名。"""
    assert model_by_name("red_j20").key == "j20"
    assert model_by_name("blue_f35a_1").key == "f35a"
    assert model_by_name("RED_F22A").key == "f22a"
    assert model_by_name("red_fighter") is None


def test_model_by_key_rejects_unknown() -> None:
    """目录外的 key 返回 None，交给调用方兜底而不是抛错。"""
    assert model_by_key("su57") is None
    assert model_by_key(None) is None


def test_model_mentioned_handles_separators() -> None:
    """“歼-20 / 歼20 / J-20”都算点名了同一机型。"""
    j20 = model_by_key("j20")
    assert model_mentioned("红方 2 架歼-20 突防", j20)
    assert model_mentioned("红方两架J20", j20)
    assert not model_mentioned("红方 2 架战斗机", j20)


def test_apply_models_derives_role_and_equipment() -> None:
    """机型反推角色与固有传感器，并把纠正写进 auto_notes。"""
    laydown = _laydown(
        PlatformSpec(name="red_j20", side="red", domain="air", model="j20"),
    )
    _apply_models(laydown, "红方歼-20 巡逻")
    platform = laydown.platforms[0]
    assert platform.role == "fighter"
    assert "esm" in platform.equipment
    assert any("歼-20" in note for note in laydown.auto_notes)


def test_apply_models_clamps_to_model_envelope() -> None:
    """机型包线优先于角色包线：歼-20 升限 18000 m 不能被角色夹到 13000。"""
    laydown = _laydown(
        PlatformSpec(
            name="red_j20", side="red", domain="air", model="j20",
            route=[Waypoint(lat=34.0, lon=119.6, alt_m=18000, speed_kts=900)],
        ),
    )
    _apply_models(laydown, "红方歼-20 在 18000 米高度巡逻")
    _apply_roles(laydown)
    assert laydown.platforms[0].route[0].alt_m == 18000


def test_apply_models_ignores_unknown_key() -> None:
    """未知机型要丢掉 key 并留痕，不能带着假型号进渲染层。"""
    laydown = _laydown(
        PlatformSpec(name="red_unknown", side="red", domain="air", model="su57"),
    )
    _apply_models(laydown, "红方 su57 巡逻")
    platform = laydown.platforms[0]
    assert platform.model is None
    assert any("su57" in note for note in laydown.auto_notes)


def test_type_name_separates_models() -> None:
    """同域同装备的两型机必须落成两个 platform_type，否则会互相同化。"""
    j20 = PlatformSpec(name="red_j20", side="red", domain="air", model="j20",
                       equipment=["radar"])
    j16 = PlatformSpec(name="red_j16", side="red", domain="air", model="j16",
                       equipment=["radar"])
    generic = PlatformSpec(name="red_fighter", side="red", domain="air",
                           equipment=["radar"])
    assert type_name(j20) != type_name(j16)
    assert "J20" in type_name(j20)
    # 没填机型的平台保持原有命名，老产物不受影响
    assert type_name(generic) == "RED_AIR_R"


def test_render_emits_model_signature_and_range() -> None:
    """填了 RCS 的机型要输出签名块，雷达距离取机型指标。"""
    laydown = _laydown(
        PlatformSpec(name="red_j20", side="red", domain="air", model="j20",
                     equipment=["radar"], role="fighter"),
        PlatformSpec(name="blue_f35a", side="blue", domain="air", model="f35a",
                     equipment=["radar"], role="fighter"),
    )
    text = render(laydown)["main.txt"]
    assert "radar_signature J20_SIG" in text
    assert "constant 0.05 m^2" in text
    assert "radar_signature F35A_SIG" in text
    assert "constant 0.005 m^2" in text
    # 200 km / 1.852 ≈ 108 nm；150 km ≈ 81 nm
    assert "one_m2_detect_range 108.0 nm" in text
    assert "one_m2_detect_range 81.0 nm" in text


def test_render_keeps_requirement_radar_range() -> None:
    """需求写了探测距离时以需求为准，机型指标只做默认值。"""
    laydown = _laydown(
        PlatformSpec(name="red_j20", side="red", domain="air", model="j20",
                     equipment=["radar"], role="fighter"),
    )
    laydown.radar_range_km = 60.0
    text = render(laydown)["main.txt"]
    assert "one_m2_detect_range 32.4 nm" in text


def test_render_without_model_is_unchanged() -> None:
    """没填机型的平台不输出任何签名块，行为与加机型之前一致。"""
    laydown = _laydown(
        PlatformSpec(name="red_fighter", side="red", domain="air", role="fighter",
                     equipment=["radar"]),
    )
    text = render(laydown)["main.txt"]
    assert "_SIG" not in text.replace("TARGET_SIG", "")
    assert "one_m2_detect_range 80 nm" in text


def test_semantic_problem_flags_missing_model() -> None:
    """需求点名机型却没有平台认领时，要在重试阶段就报出来。"""
    laydown = _laydown(
        PlatformSpec(name="red_fighter", side="red", domain="air", role="fighter"),
    )
    problem = _semantic_problem(laydown, "红方歼-20 巡逻")
    assert "歼-20" in problem and "j20" in problem


def test_semantic_problem_accepts_declared_model() -> None:
    """机型已落地时不再报错。"""
    laydown = _laydown(
        PlatformSpec(name="red_j20", side="red", domain="air", role="fighter",
                     model="j20"),
    )
    assert _semantic_problem(laydown, "红方歼-20 巡逻") == ""


def test_apply_models_requires_requirement_mention() -> None:
    """需求没点名型号时，模型自己填的机型必须丢弃。

    7B 看到“无人机”会顺手填 wl2，等于给普通需求套上翼龙-2 的雷达特征与包线；
    实测这会把一个通过的想定改成不通过（laydown-uav 的消息数从 2000 掉到 0）。
    """
    laydown = _laydown(
        PlatformSpec(name="red_uav", side="red", domain="air", role="uav",
                     model="wl2", equipment=["radar", "comm"]),
    )
    _apply_models(laydown, "红方 6 架无人机在 5000 米高度巡逻")
    platform = laydown.platforms[0]
    assert platform.model is None
    assert any("未点名型号" in note for note in laydown.auto_notes)
