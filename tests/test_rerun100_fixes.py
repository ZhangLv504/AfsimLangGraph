"""回归测试：2026-12-04 100 条实测报告暴露的问题修复（#29/#30/#37/#96）。"""

from __future__ import annotations

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.geometry import _complete_declared_units_spec
from afsim_lg.domain.rules.quantities import _apply_declared_counts_spec
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.parse import _semantic_problem
from afsim_lg.laydown.schema import Laydown, PlatformSpec, RelativePlacement, Waypoint


def test_complete_declared_units_adds_missing_uncounted_command_post():
    """#29：需求点名无数量词“蓝方指挥所”而模型漏写时，应确定性补齐并通过语义检查。"""
    req = (
        "蓝方 1 个萨德反导系统在 35.2 度北 126.8 度东部署警戒，"
        "红方 1 辆东风-26弹道导弹发射车在 35.2 度北 124.2 度东发射弹道导弹打击 250 公里外蓝方指挥所，仿真 600 秒。"
    )
    spec, error = extract_requirement_spec(req)
    assert error == ""
    laydown = Laydown(
        scenario=req,
        duration_sec=600.0,
        platforms=[
            PlatformSpec(
                name="blue_thaad",
                side="blue",
                role="sam_site",
                model="thaad",
                domain="ground",
                route=[Waypoint(lat=35.2, lon=126.8)],
            ),
            PlatformSpec(
                name="red_df26",
                side="red",
                role="tbm_launcher",
                model="df26",
                domain="ground",
                route=[Waypoint(lat=35.2, lon=124.2)],
            ),
        ],
    )
    _complete_declared_units_spec(laydown, spec)
    assert any(p.side == "blue" and p.role == "command_post" for p in laydown.platforms)
    assert _semantic_problem(laydown, req, spec=spec) == ""


def test_apply_declared_counts_trims_untyped_duplicate_and_keeps_distinct_models():
    """#30：同角色多出无型号冗余声明时优先裁剪无型号项，保留 df17 与 df21d。"""
    req = (
        "红方 1 辆东风-17 弹道导弹发射车和 1 辆东风-21D 反舰弹道导弹发射车在 29.0 度北 118.8 度东部署，"
        "向正东 280 公里外蓝方 1 艘福特级航母实施弹道导弹打击，仿真 600 秒。"
    )
    spec, _ = extract_requirement_spec(req)
    laydown = Laydown(
        scenario=req,
        platforms=[
            PlatformSpec(name="red_tbm_1", side="red", role="tbm_launcher", model="df17", domain="ground", count=1),
            PlatformSpec(name="red_tbm_2", side="red", role="tbm_launcher", model="df21d", domain="ground", count=1),
            PlatformSpec(name="red_tbm_unit2", side="red", role="tbm_launcher", model=None, domain="ground", count=1),
            PlatformSpec(name="blue_carrier", side="blue", role="carrier", model="cvn78", domain="surface", count=1),
        ],
    )
    _apply_declared_counts_spec(laydown, spec)
    red_tbms = [p for p in laydown.platforms if p.side == "red" and p.role == "tbm_launcher"]
    assert len(red_tbms) == 2
    assert {p.model for p in red_tbms} == {"df17", "df21d"}


def test_complete_declared_units_upgrades_corpus_asset_platform_in_place():
    """#37：P-8A Poseidon 被模型误标为 recon_aircraft/surface/model_mention=p8a 时原地升级而不生幽灵台。"""
    req = (
        "蓝方 1 架 P-8A Poseidon 和 1 架 MQ-4C 无人机在 24.0 度北 123.5 度东海域上空盘旋侦察，"
        "红方 1 艘 Type 052C 驱逐舰在正西 130 公里外巡逻，仿真 420 秒。"
    )
    spec, _ = extract_requirement_spec(req)
    laydown = Laydown(
        scenario=req,
        duration_sec=420.0,
        platforms=[
            PlatformSpec(
                name="blue_poseidon",
                side="blue",
                role="recon_aircraft",
                domain="surface",
                model_mention="p8a",
                count=1,
                route=[Waypoint(lat=24.0, lon=123.5)],
            ),
            PlatformSpec(
                name="blue_mq4c",
                side="blue",
                role="uav",
                domain="air",
                model_mention="mq4c",
                count=1,
                route=[Waypoint(lat=24.0, lon=123.5)],
            ),
            PlatformSpec(
                name="red_destroyer",
                side="red",
                role="destroyer",
                domain="surface",
                model_mention="type052c",
                count=1,
                relative=RelativePlacement(anchor="blue_poseidon", bearing_deg=270.0, distance_km=130.0),
            ),
        ],
    )
    _complete_declared_units_spec(laydown, spec)
    _normalize(laydown, spec)
    assert len(laydown.platforms) == 3
    poseidon = next(p for p in laydown.platforms if p.name == "blue_poseidon")
    assert poseidon.role == "asw_aircraft"
    assert poseidon.domain == "air"
    assert poseidon.asset_key == "p_8a_poseidon"
    assert laydown.default_fallbacks == []


def test_relative_air_platform_with_empty_route_gets_default_altitude_and_is_idempotent():
    """#96：仅填 relative 而 route 为空的空中平台在归一化后应获得合理巡航高度与航路，且二次归一化幂等。"""
    req = (
        "红方 1 艘 052D型驱逐舰在 26.0 度北 122.5 度东海域搜索，"
        "一旦航迹数大于 0 就向红方 1 架空警-600预警机发送目标状态消息，"
        "蓝方 1 架 MQ-9 在正东 60 公里外飞行，仿真 300 秒。"
    )
    spec, _ = extract_requirement_spec(req)
    laydown = Laydown(
        scenario=req,
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_destroyer",
                side="red",
                role="destroyer",
                model="type052d",
                domain="surface",
                route=[Waypoint(lat=26.0, lon=122.5)],
            ),
            PlatformSpec(
                name="red_awacs",
                side="red",
                role="awacs",
                model="kj600",
                domain="air",
                route=[Waypoint(lat=26.0, lon=122.5, alt_m=8000.0, speed_kts=350.0)],
            ),
            PlatformSpec(
                name="blue_uav",
                side="blue",
                role="uav",
                model="mq9",
                domain="air",
                route=[],
                relative=RelativePlacement(anchor="red_destroyer", bearing_deg=90.0, distance_km=60.0),
            ),
        ],
    )
    _normalize(laydown, spec)
    uav = next(p for p in laydown.platforms if p.name == "blue_uav")
    assert len(uav.route) >= 2
    assert uav.route[0].alt_m > 200.0
    snapshot = laydown.model_dump(exclude={"auto_notes"})
    _normalize(laydown, spec)
    assert laydown.model_dump(exclude={"auto_notes"}) == snapshot
