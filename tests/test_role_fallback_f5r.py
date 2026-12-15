"""F5 复核修复：地标语境、设施量词计数与 TLE 标识词元等值。

复核在 F5 收口前发现三条问题：
- P1-01：数量词与角色别名之间可隔 6 个汉字却没有守卫，“2 架战斗机从机场起飞”
  被拼成 role_key=airbase 的候选，quote 同时含 fighter 与 airbase，抽取直接抛错；
- P2-01：“1 座机场”由设施量词抬高了平台数上限，却又按 count=None 在
  `_unverified_instances` 里扣一次，多生平台被静默吞掉；
- P2-02：TLE 标识判定用去空白后的整串子串比对，`B20`/`37B`/`0-5` 这类
  跨字段或片段巧合会误清真正点名的型号。
第二轮复核又补两处遗漏：
- `另有 1 座机场` 与 `红方与蓝方各 1 座机场` 两处量词正则没跟着补设施量词；
- `机场设施` 与 `机场` 重叠别名让短别名在长别名内部二次命中，绕过地标判定。
"""

from __future__ import annotations

import pytest

from afsim_lg.acceptance.requirement_checks import (
    _platform_count_hint,
    _requirement_checks,
    _unverified_instances,
)
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.equipment import (
    _apply_models_spec,
    _drop_tle_identifier_mention,
)
from afsim_lg.laydown.parse import parse_laydown
from afsim_lg.laydown.roles import role_by_key, role_mentioned
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

TLE_LINES = [
    "1 20580U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996",
    "2 20580  28.4681 168.2117 0002666 190.3324 294.3699 15.09238375401891",
]

LANDMARK_SENTENCES = [
    "红方 2 架战斗机从机场起飞巡逻，仿真 300 秒",
    "红方 2 架战斗机从空军基地起飞，在 30 度北 120 度东巡逻，仿真 300 秒",
    "红方 2 架战斗机在机场附近巡逻，仿真 300 秒",
    "红方 2 架战斗机飞往机场，仿真 300 秒",
    "红方 2 架战斗机巡逻后返回机场，仿真 300 秒",
    "红方 2 架战斗机分别从机场起飞，仿真 300 秒",
]


def _fighter_payload() -> dict:
    return {
        "scenario": "双机巡逻",
        "duration_sec": 300.0,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 2,
                "equipment": ["radar", "aam", "comm"],
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}
                ],
            }
        ],
    }


def _laydown(platforms: list[dict]) -> Laydown:
    return Laydown.model_validate(
        {"scenario": "数量口径", "duration_sec": 120, "platforms": platforms}
    )


def _by_name(checks: list[dict], name: str) -> list[dict]:
    return [check for check in checks if check["name"] == name]


@pytest.mark.parametrize("requirement", LANDMARK_SENTENCES)
def test_landmark_airport_does_not_break_unit_extraction(requirement: str):
    """机场只作起降/参照地标时，只抽出战斗机，不产生 airbase 候选也不抛错。"""
    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    assert [(u.side, u.role_key, u.count) for u in spec.units] == [
        ("red", "fighter", 2)
    ]


OVERLAPPING_LANDMARK_SENTENCES = [
    "红方 2 架战斗机从东部机场设施起飞，仿真 300 秒",
    "红方 2 架战斗机在北部机场设施附近巡逻，仿真 300 秒",
    "红方 2 架战斗机飞经机场设施上空巡逻，仿真 300 秒",
    "红方 2 架战斗机从机场设施起飞，仿真 300 秒",
]


@pytest.mark.parametrize("requirement", OVERLAPPING_LANDMARK_SENTENCES)
def test_overlapping_airbase_alias_landmark_is_not_extracted(requirement: str):
    """“机场设施”按最长别名整体判定地标，短别名“机场”不再在其内部二次命中。"""
    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    assert [(u.side, u.role_key, u.count) for u in spec.units] == [
        ("red", "fighter", 2)
    ]


def test_overlapping_airbase_alias_landmark_is_not_role_mention():
    """地标语境下长别名命中即跳过，短别名的内部命中不能把角色又算成点名。"""
    airbase = role_by_key("airbase")
    assert airbase is not None
    for requirement in OVERLAPPING_LANDMARK_SENTENCES:
        assert not role_mentioned(requirement, airbase), requirement
    assert role_mentioned("红方 1 座机场设施，仿真 120 秒", airbase)


def test_carrier_takeoff_no_longer_borrows_fighter_count():
    """同一跨角色借数机制在“从航母起飞”上也存在：不再把 2 架战斗机拼给航母。"""
    spec, error = extract_requirement_spec("红方 2 架战斗机从航母起飞，仿真 300 秒")

    assert error == ""
    assert [(u.role_key, u.count) for u in spec.units] == [
        ("fighter", 2),
        ("carrier", None),
    ]


def test_landmark_airport_mention_is_not_a_required_role():
    """地标语境不算“需求点名机场”，显式数量或主语写法才算。"""
    airbase = role_by_key("airbase")
    assert airbase is not None
    assert not role_mentioned("红方 2 架战斗机从机场起飞巡逻", airbase)
    assert not role_mentioned("红方 2 架战斗机在机场附近巡逻", airbase)
    assert not role_mentioned("红方 2 架战斗机飞往空军基地", airbase)
    assert not role_mentioned("红方 2 架战斗机巡逻后返回机场", airbase)
    assert role_mentioned("红方 1 座机场、2 架战斗机巡逻", airbase)
    assert role_mentioned("红方机场在 30 度北 120 度东，仿真 60 秒", airbase)


def test_landmark_airport_sentence_passes_semantic_check_without_airbase():
    """模型只给战斗机时，地标机场不再触发“需求提到机场但没有 airbase 平台”。"""
    requirement = "红方 2 架战斗机从机场起飞巡逻，仿真 300 秒"
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    gateway = FakeGateway(structured=[_fighter_payload()])

    laydown, parse_error = parse_laydown(
        requirement, gateway=gateway, spec=spec, normalize_fn=lambda _l, _s: None
    )

    assert parse_error == ""
    assert [platform.role for platform in laydown.platforms] == ["fighter"]


def test_explicit_facility_quantity_is_a_counted_unit():
    """“1 座机场”要在单位事实里带出 count=1，而不是只靠设施量词抬高上限。"""
    spec, error = extract_requirement_spec("红方 1 座机场、2 架战斗机巡逻，仿真 120 秒")

    assert error == ""
    assert [(u.role_key, u.count) for u in spec.units] == [
        ("airbase", 1),
        ("fighter", 2),
    ]
    assert _platform_count_hint(spec) == 3


@pytest.mark.parametrize(
    "requirement, expected",
    [
        (
            "红方 2 架战斗机，另有 1 座机场，仿真 120 秒",
            [("red", "fighter", 2), ("red", "airbase", 1)],
        ),
        (
            "红方 2 架战斗机，另有 1 处雷达站，仿真 120 秒",
            [("red", "fighter", 2), ("red", "radar_site", 1)],
        ),
        (
            "红方 2 架战斗机，另有 1 栋通信枢纽，仿真 120 秒",
            [("red", "fighter", 2), ("red", "comm_hub", 1)],
        ),
    ],
)
def test_alternate_branch_accepts_facility_classifiers(requirement: str, expected):
    """“另有 1 座机场”走唯一放行“另”的带量词分支，设施量词必须同样被识别。"""
    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    assert [(u.side, u.role_key, u.count) for u in spec.units] == expected


@pytest.mark.parametrize(
    "requirement, role_key",
    [
        ("红方与蓝方各 1 座机场，仿真 120 秒", "airbase"),
        ("红方与蓝方各 1 处雷达站，仿真 120 秒", "radar_site"),
        ("红方与蓝方各 1 栋通信枢纽，仿真 120 秒", "comm_hub"),
    ],
)
def test_per_side_facility_quantity_is_extracted(requirement: str, role_key: str):
    """“红方与蓝方各 1 座机场”由“各”分支按设施量词拆成两方各 1 个实例。"""
    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    assert [(u.side, u.role_key, u.count) for u in spec.units] == [
        ("red", role_key, 1),
        ("blue", role_key, 1),
    ]


def test_extra_platform_is_not_swallowed_after_facility_count():
    """1 座机场 + 2 架战斗机之外多出一艘未提及的驱逐舰，仍要报多生。"""
    spec, _ = extract_requirement_spec("红方 1 座机场、2 架战斗机巡逻，仿真 120 秒")
    base = [
        {
            "name": "red_airbase",
            "side": "red",
            "role": "airbase",
            "domain": "ground",
            "count": 1,
            "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 0.0, "speed_kts": 0.0}],
        },
        {
            "name": "red_fighter",
            "side": "red",
            "role": "fighter",
            "domain": "air",
            "count": 2,
            "route": [
                {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}
            ],
        },
    ]
    extra = {
        "name": "red_destroyer",
        "side": "red",
        "role": "destroyer",
        "domain": "surface",
        "count": 1,
        "route": [{"lat": 30.5, "lon": 120.5, "alt_m": 0.0, "speed_kts": 20.0}],
    }

    exact = _laydown(base)
    assert _unverified_instances(spec, exact) == 0
    assert _by_name(_requirement_checks(spec, exact), "平台数量") == []

    over = _laydown([*base, extra])
    assert _unverified_instances(spec, over) == 0
    warnings = _by_name(_requirement_checks(spec, over), "平台数量")
    assert len(warnings) == 1
    assert "需求约 3 个实例，实际部署 4 个" in warnings[0]["detail"]
    assert "仍有 1 个未解释实例" in warnings[0]["detail"]


def _tle_laydown(mention: str, orbit_tle: list[str] | None = None) -> Laydown:
    return Laydown(
        platforms=[
            PlatformSpec(
                name="red_satellite",
                side="red",
                role="recon_satellite",
                domain="space",
                model_mention=mention,
                orbit_tle=list(orbit_tle or TLE_LINES),
                route=[Waypoint(lat=28.0, lon=120.0)],
            )
        ]
    )


@pytest.mark.parametrize("mention", ["B20", "U90", "0-5", "37B"])
def test_tle_fragment_mentions_are_not_cleared(mention: str):
    """跨字段拼接或词元片段的巧合子串不是 TLE 标识，型号提及必须保留。"""
    laydown = _tle_laydown(mention)

    _drop_tle_identifier_mention(laydown, laydown.platforms[0])

    assert laydown.platforms[0].model_mention == mention
    assert laydown.auto_notes == []


@pytest.mark.parametrize("mention", ["20580U", "20580u", "20580", "90037B", "92680-5"])
def test_tle_identifier_tokens_are_cleared(mention: str):
    """完整词元（星号、国际编号、根数片段）仍按 TLE 标识清掉并留痕。"""
    laydown = _tle_laydown(mention)

    _drop_tle_identifier_mention(laydown, laydown.platforms[0])

    assert laydown.platforms[0].model_mention is None
    assert any("TLE 标识" in note for note in laydown.auto_notes)


@pytest.mark.parametrize("mention", ["0", "1", "2", "u"])
def test_single_char_tle_tokens_are_not_identifiers(mention: str):
    """TLE 的行号与单字符分类字母不是装备型号，不能被当成标识符清空。"""
    laydown = _tle_laydown(mention)

    _drop_tle_identifier_mention(laydown, laydown.platforms[0])

    assert laydown.platforms[0].model_mention == mention
    assert laydown.auto_notes == []


def test_spaced_tle_satellite_number_is_cleared():
    """非标准写法把星号与分类字母拆成 `20580 U` 时，相邻组合仍算标识。"""
    spaced = [
        "1 20580 U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996",
        TLE_LINES[1],
    ]
    for mention in ("20580U", "20580 U", "20580"):
        laydown = _tle_laydown(mention, orbit_tle=spaced)
        _drop_tle_identifier_mention(laydown, laydown.platforms[0])
        assert laydown.platforms[0].model_mention is None


def test_tle_fragment_mention_still_records_fallback():
    """片段提及不被清掉后，按原有口径进资产解析并如实记降级（不静默消失）。"""
    requirement = (
        "红方 1 颗侦察卫星按两行根数部署：\n"
        + "\n".join(TLE_LINES)
        + "\n蓝方 1 艘驱逐舰在 5 度北 112 度东海面待机，仿真 1800 秒"
    )
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    laydown = _tle_laydown("37B")

    _apply_models_spec(laydown, spec)

    assert laydown.platforms[0].model_mention == "37B"
    assert len(laydown.default_fallbacks) == 1
    assert "37B" in laydown.default_fallbacks[0]
