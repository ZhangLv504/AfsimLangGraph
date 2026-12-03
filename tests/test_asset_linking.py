"""Slice B1：LLM 抽取 `model_mention` + 原文锚定 + 确定性资产链接测试。"""

from __future__ import annotations

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.parse import _sanitize_payload, _semantic_problem, parse_laydown
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def test_sanitize_payload_anchors_model_mention_and_strips_asset_key() -> None:
    requirement = "红方 2 架战斗机在 30 度北 120 度东巡逻，仿真 300 秒。"
    payload = {
        "scenario": requirement,
        "duration_sec": 300,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "role": "fighter",
                "model_mention": "F-35A",
                "asset_key": "f35a",
                "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 400.0}],
            }
        ],
    }

    cleaned = _sanitize_payload(payload, requirement=requirement)
    platform = cleaned["platforms"][0]
    assert "model_mention" not in platform
    assert "asset_key" not in platform


def test_out_of_table_model_migrates_to_model_mention_and_links() -> None:
    requirement = "蓝方 1 个 AN/FPS-132 雷达站在 32.5 度北 120.2 度东部署，仿真 600 秒。"
    payload = {
        "scenario": requirement,
        "duration_sec": 600,
        "platforms": [
            {
                "name": "blue_radar",
                "side": "blue",
                "domain": "ground",
                "role": "radar_site",
                "model": "AN/FPS-132",
                "equipment": ["radar"],
                "route": [{"lat": 32.5, "lon": 120.2, "alt_m": 0.0, "speed_kts": 0.0}],
            }
        ],
    }

    cleaned = _sanitize_payload(payload, requirement=requirement)
    laydown = Laydown.model_validate(cleaned)
    assert laydown.platforms[0].model is None
    assert laydown.platforms[0].model_mention == "AN/FPS-132"

    spec, _ = extract_requirement_spec(requirement)
    _normalize(laydown, spec)
    assert laydown.platforms[0].asset_key == "radar_an_fps_132_ewr"
    assert any("radar_an_fps_132_ewr" in note for note in laydown.auto_notes)


def test_facility_qualifier_not_flagged_and_domain_conflict_blocked() -> None:
    requirement = "蓝方 1 个 E-2D 指挥型指挥控制中心配备无线电在 32.5 度北 120.2 度东部署，仿真 600 秒。"
    laydown = Laydown(
        scenario=requirement,
        duration_sec=600.0,
        platforms=[
            PlatformSpec(
                name="blue_c2",
                side="blue",
                domain="ground",
                role="command_post",
                model_mention="E-2D",
                equipment=["comm"],
                commander=True,
                route=[Waypoint(lat=32.5, lon=120.2, alt_m=0.0, speed_kts=0.0)],
            )
        ],
    )

    assert _semantic_problem(laydown, requirement) == ""

    spec, _ = extract_requirement_spec(requirement)
    _normalize(laydown, spec)
    platform = laydown.platforms[0]
    assert platform.domain == "ground"
    assert platform.role == "command_post"
    assert platform.asset_key is None
    assert any("域冲突" in note for note in laydown.auto_notes)


def test_anti_false_positive_numbers_abbreviations_and_generic_names() -> None:
    requirement = (
        "蓝方 1 艘潜艇在 30.0 度北 120.2 度东巡逻，"
        "红方 1 架战斗机搭载 ESM 侦察，仿真 600 秒。"
    )
    for bad_mention in ("120.2", "600", "ESM", "blue_submarine", "潜艇", "战斗机"):
        laydown = Laydown(
            scenario=requirement,
            duration_sec=600.0,
            platforms=[
                PlatformSpec(
                    name="blue_submarine",
                    side="blue",
                    domain="subsurface",
                    role="submarine",
                    model_mention=bad_mention,
                    equipment=["comm"],
                    route=[Waypoint(lat=30.0, lon=120.2, alt_m=-100.0, speed_kts=10.0)],
                )
            ],
        )
        spec, _ = extract_requirement_spec(requirement)
        _normalize(laydown, spec)
        platform = laydown.platforms[0]
        assert platform.asset_key is None
        assert "radar" not in platform.equipment


def test_ambiguous_model_mention_is_not_guessed() -> None:
    requirement = "蓝方 1 艘伯克级驱逐舰在 25 度北 122 度东巡逻，仿真 300 秒。"
    laydown = Laydown(
        scenario=requirement,
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="blue_ddg",
                side="blue",
                domain="surface",
                role="destroyer",
                model_mention="伯克",
                equipment=["radar", "comm"],
                commander=True,
                route=[Waypoint(lat=25.0, lon=122.0, alt_m=0.0, speed_kts=20.0)],
            )
        ],
    )
    spec, _ = extract_requirement_spec(requirement)
    _normalize(laydown, spec)

    assert laydown.platforms[0].asset_key is None
    assert any("多个候选" in note for note in laydown.auto_notes)


def test_curated_models_sync_asset_key_from_model_or_mention() -> None:
    requirement = "红方 2 架歼-20 在 30 度北 120 度东空域巡逻，高度 8000 米，速度 450 节，仿真 300 秒。"
    spec, _ = extract_requirement_spec(requirement)

    # 1) 走 model 字段
    by_model = Laydown(
        scenario=requirement,
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                model="j20",
                count=2,
                equipment=["radar", "comm"],
                commander=True,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0)],
            )
        ],
    )
    _normalize(by_model, spec)
    assert by_model.platforms[0].model == "j20"
    assert by_model.platforms[0].asset_key == "j20"
    assert "esm" in by_model.platforms[0].equipment

    # 2) 只填 model_mention="歼-20" 也能同步收口到 model="j20" + asset_key="j20"
    by_mention = Laydown(
        scenario=requirement,
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                model_mention="歼-20",
                count=2,
                equipment=["radar", "comm"],
                commander=True,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0)],
            )
        ],
    )
    assert _semantic_problem(by_mention, requirement) == ""
    _normalize(by_mention, spec)
    assert by_mention.platforms[0].model == "j20"
    assert by_mention.platforms[0].asset_key == "j20"
    assert "esm" in by_mention.platforms[0].equipment


def test_asset_linking_is_strictly_idempotent() -> None:
    cases = [
        (
            "蓝方 1 个 AN/FPS-132 雷达站在 32.5 度北 120.2 度东部署，仿真 600 秒。",
            PlatformSpec(
                name="blue_radar",
                side="blue",
                domain="ground",
                role="radar_site",
                model_mention="AN/FPS-132",
                equipment=["radar"],
                commander=True,
                route=[Waypoint(lat=32.5, lon=120.2, alt_m=0.0, speed_kts=0.0)],
            ),
        ),
        (
            "蓝方 1 个 E-2D 指挥型指挥控制中心配备无线电在 32.5 度北 120.2 度东部署，仿真 600 秒。",
            PlatformSpec(
                name="blue_c2",
                side="blue",
                domain="ground",
                role="command_post",
                model_mention="E-2D",
                equipment=["comm"],
                commander=True,
                route=[Waypoint(lat=32.5, lon=120.2, alt_m=0.0, speed_kts=0.0)],
            ),
        ),
        (
            "蓝方 1 艘伯克级驱逐舰在 25 度北 122 度东巡逻，仿真 300 秒。",
            PlatformSpec(
                name="blue_ddg",
                side="blue",
                domain="surface",
                role="destroyer",
                model_mention="伯克",
                equipment=["radar", "comm"],
                commander=True,
                route=[Waypoint(lat=25.0, lon=122.0, alt_m=0.0, speed_kts=20.0)],
            ),
        ),
    ]
    for requirement, platform in cases:
        spec, _ = extract_requirement_spec(requirement)
        laydown = Laydown(scenario=requirement, duration_sec=600.0, platforms=[platform])
        _normalize(laydown, spec)
        after_first = laydown.model_dump()
        notes_first = list(laydown.auto_notes)
        _normalize(laydown, spec)
        assert laydown.model_dump() == after_first
        assert laydown.auto_notes == notes_first


def test_parse_laydown_with_fake_gateway_links_and_renders() -> None:
    requirement = "红方 2 架 C-130J Hercules 运输机配备无线电从 30 度北 120 度东向 30.5 度北 120.5 度东飞行，高度 7000 米，速度 300 节，仿真 300 秒。"
    gateway = FakeGateway(
        structured=[
            {
                "scenario": requirement,
                "duration_sec": 300,
                "platforms": [
                    {
                        "name": "red_transport",
                        "side": "red",
                        "domain": "air",
                        "role": "transport",
                        "model_mention": "C-130J Hercules",
                        "count": 2,
                        "equipment": ["comm"],
                        "commander": True,
                        "route": [
                            {"lat": 30.0, "lon": 120.0, "alt_m": 7000.0, "speed_kts": 300.0},
                            {"lat": 30.5, "lon": 120.5, "alt_m": 7000.0},
                        ],
                    }
                ],
            }
        ]
    )
    spec, _ = extract_requirement_spec(requirement)
    laydown, error = parse_laydown(requirement, gateway=gateway, spec=spec)
    assert error == ""
    _normalize(laydown, spec)

    assert laydown.platforms[0].asset_key == "c_130j_hercules"
    files = render(laydown)
    assert "platform red_transport_1" in files["main.txt"]
    assert "platform red_transport_2" in files["main.txt"]


def test_apply_models_spec_backfills_unique_side_role_curated_model_and_clears_wrong_side() -> None:
    """#07 错挂它方模型应清除，并按 (side, role) 确定性回填唯一点名审校机型。"""
    req = "我方 1 架空警-600警戒，敌方 1 架 E-2D 预警机警戒，仿真 300 秒。"
    spec, _ = extract_requirement_spec(req)
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_awacs", side="red", domain="air", role="awacs", model="e2d", equipment=["radar", "comm"]),
            PlatformSpec(name="blue_awacs", side="blue", domain="air", role="awacs", model=None, equipment=["radar", "comm"]),
        ]
    )
    _normalize(laydown, spec)
    by_name = {p.name: p for p in laydown.platforms}
    assert by_name["red_awacs"].model == "kj600"
    assert by_name["blue_awacs"].model == "e2d"


def test_attack_submarine_noun_does_not_demand_fire_equipment() -> None:
    """#24 攻击核潜艇名词里的“攻击”不应误抽取为 fire 装备约束。"""
    req = "我方 1 艘 039A型常规潜艇和 1 艘 093型攻击核潜艇水下潜航，敌方 1 艘弗吉尼亚级核潜艇潜航，仿真 1200 秒。"
    spec, _ = extract_requirement_spec(req)
    assert all(f.item != "fire" for f in spec.equipment)


def test_surface_sensors_render_30m_mast_height() -> None:
    """#92 水面舰艇传感器默认挂载 30m 桅杆，避免 40km 海面雷达/ESM 被地平线遮挡。"""
    ld = Laydown(
        platforms=[
            PlatformSpec(name="red_815a", side="red", role="recon_ship", domain="surface", model="type815a", equipment=["esm", "eoir", "comm"]),
            PlatformSpec(name="blue_ddg", side="blue", role="destroyer", domain="surface", model="ddg51", equipment=["radar", "comm"]),
        ]
    )
    text = render(ld)["main.txt"]
    assert "location 0 0 -30 m" in text
