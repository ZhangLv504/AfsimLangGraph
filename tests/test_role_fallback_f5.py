"""F5 角色回退：机场角色缺席与 TLE 标识冒充点名型号两条路径。

两条基线样本都被记成 `DEFAULT_FALLBACK` 降级：
- S1-LNG-04：模型写的角色 `airfield` 不在目录里，按 surface 域退成
  `default_surface`（通用水面平台），机场被渲染成舰船；
- S1-LNG-05：TLE 第 1 行的星号 `20580U` 被当成点名型号，资产库查不到后
  记成“使用角色默认配置”，而轨道参数其实全来自两行根数。
"""

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.equipment import _apply_models_spec, _apply_roles
from afsim_lg.laydown.roles import ROLES, role_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

LNG_05_REQUIREMENT = (
    "红方 1 颗侦察卫星按两行根数部署：\n"
    "1 20580U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996\n"
    "2 20580  28.4681 168.2117 0002666 190.3324 294.3699 15.09238375401891\n"
    "蓝方 1 艘驱逐舰在 5 度北 112 度东海面待机，仿真 1800 秒"
)

TLE_LINES = [
    "1 20580U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996",
    "2 20580  28.4681 168.2117 0002666 190.3324 294.3699 15.09238375401891",
]


def test_role_catalog_has_airbase_entry():
    """机场必须是目录里的正式角色，否则只能按域退成水面/地面默认角色。"""
    role = role_by_key("airbase")

    assert role is not None
    assert role.label == "机场"
    assert role.domain == "ground"
    assert "airfield" in role.aliases and "机场" in role.aliases


def test_airfield_role_word_maps_to_airbase_on_ground():
    """模型写 `airfield` 时按别名命中机场，并把域从 surface 纠正为 ground。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_airfield", side="red", role="airfield", domain="surface")
        ]
    )

    _apply_roles(laydown)

    platform = laydown.platforms[0]
    assert platform.role == "airbase"
    assert platform.domain == "ground"
    assert "radar" in platform.equipment and "comm" in platform.equipment
    assert laydown.default_fallbacks == []
    assert any("纠正为 ground" in note for note in laydown.auto_notes)


def test_airport_platform_name_infers_airbase_without_role():
    """角色留空但平台名带 airport 时也要认出机场，而不是回退默认角色。"""
    laydown = Laydown(
        platforms=[PlatformSpec(name="red_airport", side="red", domain="surface", equipment=[])]
    )

    _apply_roles(laydown)

    platform = laydown.platforms[0]
    assert (platform.role, platform.domain) == ("airbase", "ground")
    assert laydown.default_fallbacks == []


def test_chinese_role_label_maps_to_catalog_key():
    """角色字段写成中文标签（“驱逐舰”）时按别名命中，不该回退默认角色。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_ship",
                side="red",
                role="驱逐舰",
                domain="surface",
                route=[Waypoint(lat=29.0, lon=122.0, alt_m=0.0, speed_kts=18.0)],
            )
        ]
    )

    _apply_roles(laydown)

    assert laydown.platforms[0].role == "destroyer"
    assert laydown.default_fallbacks == []


def test_unknown_role_still_falls_back_and_reports_catalog_size():
    """真正未知的角色仍要回退并留痕，文案里的目录规模跟随实际条目数。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_s",
                side="red",
                role="corvette",
                domain="surface",
                route=[Waypoint(lat=29.0, lon=122.0, alt_m=0.0, speed_kts=20.0)],
            )
        ]
    )

    _apply_roles(laydown)

    assert laydown.platforms[0].role == "default_surface"
    assert len(laydown.default_fallbacks) == 1
    assert f"不在 {len(ROLES)} 种角色目录中" in laydown.default_fallbacks[0]


def _tle_laydown(mention: str | None) -> Laydown:
    return Laydown(
        platforms=[
            PlatformSpec(
                name="red_satellite",
                side="red",
                role="recon_satellite",
                domain="space",
                model_mention=mention,
                orbit_tle=list(TLE_LINES),
                route=[Waypoint(lat=28.0, lon=120.0)],
            )
        ]
    )


def test_tle_catalog_number_is_not_treated_as_model_mention():
    """`20580U` 只出现在 TLE 行里，是星号不是型号：清掉且不记降级。"""
    spec, error = extract_requirement_spec(LNG_05_REQUIREMENT)
    assert error == ""
    laydown = _tle_laydown("20580U")

    _apply_models_spec(laydown, spec)

    platform = laydown.platforms[0]
    assert platform.model_mention is None
    assert platform.role == "recon_satellite"
    assert platform.orbit_tle == TLE_LINES
    assert laydown.default_fallbacks == []
    assert any("TLE 标识" in note for note in laydown.auto_notes)


def test_named_model_in_prose_survives_tle_presence():
    """正文里真正点名的型号仍保留，缺失资产时照旧记降级（不因 TLE 一律放过）。"""
    requirement = LNG_05_REQUIREMENT.replace("按两行根数部署", "按两行根数部署（型号 X-9）")
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    laydown = _tle_laydown("X-9")

    _apply_models_spec(laydown, spec)

    assert laydown.platforms[0].model_mention == "X-9"
    assert len(laydown.default_fallbacks) == 1
    assert "X-9" in laydown.default_fallbacks[0]