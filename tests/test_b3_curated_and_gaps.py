"""Slice B3：单一事实源、经典装备晋升、轨道回填与基础缺口修复回归测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.runner import run_mission
from afsim_lg.assets import default_catalog, load_curated_overlay
from afsim_lg.blueprint.compose import render_blueprint
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.extract_units import extract_units
from afsim_lg.laydown.build_ir import type_name
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.parse import LAYDOWN_SYSTEM, _sanitize_payload, _semantic_problem, parse_laydown
from afsim_lg.laydown.platforms import (
    MODELS,
    PROMPT_MODELS,
    model_by_key,
    model_by_name,
    model_mentioned,
)
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def test_single_source_of_truth_and_prompt_isolation() -> None:
    overlay = load_curated_overlay()
    assert len(MODELS) == len(overlay) == 61
    assert len(PROMPT_MODELS) == 19
    assert {model.key for model in PROMPT_MODELS} == {
        "j20", "j16", "j10c", "kj500", "wl2", "f35a", "f22a", "f15e", "e2d", "mq9",
        "hy6", "kc135r", "kc46a", "z9", "z10", "z20", "ah64e", "mi17", "type815a",
    }
    # 晋升机型不得注入主线 7B 提示词，防止上下文膨胀
    assert "type052d" not in LAYDOWN_SYSTEM
    assert "patriot" not in LAYDOWN_SYSTEM
    assert "- f35a（F-35A）" in LAYDOWN_SYSTEM


def test_boundary_safe_model_matching_and_sam_battalion_quote() -> None:
    f35a = model_by_key("f35a")
    f15e = model_by_key("f15e")
    j16 = model_by_key("j16")
    assert f35a is not None and f15e is not None and j16 is not None

    assert not model_mentioned("蓝方 2 架 F-35C 护航", f35a)
    assert not model_mentioned("蓝方 2 架 F-15EX 巡逻", f15e)
    assert not model_mentioned("红方 2 架歼-16D 电子压制", j16)
    assert model_mentioned("红方两架J20A 突防", model_by_key("j20"))
    assert model_by_name("red_sub_2") is None

    units, err = extract_units(
        "红方 1 个红旗-9B防空导弹营在 31 度北 120 度东部署，仿真 600 秒。"
    )
    assert err == ""
    assert [(unit.side, unit.role_key, unit.count) for unit in units] == [
        ("red", "sam_battalion", None)
    ]


@pytest.mark.parametrize(
    ("requirement", "platform_kwargs", "expected_model", "expected_sig", "expected_nm"),
    [
        (
            "红方 1 艘 052D 驱逐舰在 25 度北 122 度东巡逻，仿真 300 秒。",
            {
                "name": "red_ddg",
                "side": "red",
                "domain": "surface",
                "role": "destroyer",
                "model_mention": "052D",
                "equipment": ["radar", "comm"],
                "commander": True,
                "route": [Waypoint(lat=25.0, lon=122.0, alt_m=0.0, speed_kts=20.0)],
            },
            "type052d",
            "TYPE052D_SIG",
            "172.8 nm",
        ),
        (
            "蓝方 1 艘伯克级驱逐舰在 25 度北 123 度东巡逻，仿真 300 秒。",
            {
                "name": "blue_ddg",
                "side": "blue",
                "domain": "surface",
                "role": "destroyer",
                "model_mention": "伯克级",
                "equipment": ["radar", "comm"],
                "commander": True,
                "route": [Waypoint(lat=25.0, lon=123.0, alt_m=0.0, speed_kts=20.0)],
            },
            "ddg51",
            "DDG51_SIG",
            "172.8 nm",
        ),
        (
            "红方 1 架轰-6K在 30 度北 120 度东巡逻，高度 8000 米，速度 450 节，仿真 300 秒。",
            {
                "name": "red_bomber",
                "side": "red",
                "domain": "air",
                "role": "bomber",
                "model_mention": "轰-6K",
                "equipment": ["radar", "comm"],
                "commander": True,
                "route": [Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0)],
            },
            "h6k",
            "H6K_SIG",
            "97.2 nm",
        ),
        (
            "蓝方 1 个爱国者防空阵地在 31 度北 121 度东部署，仿真 300 秒。",
            {
                "name": "blue_sam",
                "side": "blue",
                "domain": "ground",
                "role": "sam_site",
                "model_mention": "爱国者",
                "equipment": ["radar", "sam", "comm"],
                "commander": True,
                "route": [Waypoint(lat=31.0, lon=121.0, alt_m=0.0, speed_kts=0.0)],
            },
            "patriot",
            "PATRIOT_SIG",
            "91.8 nm",
        ),
        (
            "红方 1 辆东风-17弹道导弹发射车在 32 度北 119 度东发射弹道导弹打击目标，仿真 600 秒。",
            {
                "name": "red_tbm",
                "side": "red",
                "domain": "ground",
                "role": "tbm_launcher",
                "model_mention": "东风-17",
                "equipment": ["tbm", "comm"],
                "commander": True,
                "route": [Waypoint(lat=32.0, lon=119.0, alt_m=0.0, speed_kts=0.0)],
            },
            "df17",
            "DF17_SIG",
            None,
        ),
    ],
)
def test_promoted_classic_models_link_and_render_dual_pipelines(
    requirement: str,
    platform_kwargs: dict,
    expected_model: str,
    expected_sig: str,
    expected_nm: str | None,
) -> None:
    laydown = Laydown(
        scenario=requirement,
        duration_sec=300.0,
        platforms=[PlatformSpec(**platform_kwargs)],
    )
    spec, _ = extract_requirement_spec(requirement)
    _normalize(laydown, spec)

    platform = laydown.platforms[0]
    assert platform.model == expected_model
    assert platform.asset_key == expected_model

    single_txt = render(laydown)["main.txt"]
    bp_files = render_blueprint(laydown)
    bp_all = "\n".join(bp_files.values())

    assert f"radar_signature {expected_sig}" in single_txt
    assert f"radar_signature {expected_sig}" in bp_all
    if expected_nm is not None:
        assert f"one_m2_detect_range {expected_nm}" in single_txt
        assert f"one_m2_detect_range {expected_nm}" in bp_all


def test_space_orbit_backfill_and_strict_override_and_idempotency() -> None:
    # 1) 未指定轨道参数：由资产库遥感卫星轨道回填
    req_default = "红方 1 颗遥感卫星在 34 度北 119 度东上空过顶侦察，仿真 300 秒。"
    spec_def, _ = extract_requirement_spec(req_default)
    lay_def = Laydown(
        scenario=req_default,
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_yg",
                side="red",
                domain="space",
                role="recon_satellite",
                model_mention="遥感卫星",
                equipment=["comm"],
                route=[Waypoint(lat=34.0, lon=119.0)],
            )
        ],
    )
    _normalize(lay_def, spec_def)
    sat = lay_def.platforms[0]
    assert sat.model == "yaogan" and sat.asset_key == "yaogan"
    assert sat.orbit_alt_km == pytest.approx(701.7)
    assert sat.orbit_incl_deg == pytest.approx(98.2)
    assert sat.orbit_apo_alt_km == pytest.approx(703.9)
    # B-1：已链接资产的载荷族按并集填充（yaogan 为 esm 载荷），保留 comm
    assert sat.equipment == ["comm", "esm"]

    # 二次归一化严格幂等
    snapshot = lay_def.model_dump()
    notes_snapshot = list(lay_def.auto_notes)
    _normalize(lay_def, spec_def)
    assert lay_def.model_dump() == snapshot
    assert lay_def.auto_notes == notes_snapshot

    # 2) 需求显式给定高度与倾角：严格覆盖资产库轨道
    req_override = (
        "红方 1 颗遥感卫星在 34 度北 119 度东上空、轨道高度 500 公里、倾角 45 度过顶，仿真 300 秒。"
    )
    spec_ov, _ = extract_requirement_spec(req_override)
    lay_ov = Laydown(
        scenario=req_override,
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_yg",
                side="red",
                domain="space",
                role="recon_satellite",
                model_mention="遥感卫星",
                route=[Waypoint(lat=34.0, lon=119.0)],
            )
        ],
    )
    _normalize(lay_ov, spec_ov)
    assert lay_ov.platforms[0].orbit_alt_km == pytest.approx(500.0)
    assert lay_ov.platforms[0].orbit_incl_deg == pytest.approx(45.0)
    assert lay_ov.platforms[0].orbit_apo_alt_km is None


def test_p0_gaps_roles_space_comm_spaa_and_side_aliases() -> None:
    # 1) 侦察车 & 运输车（卡车后勤运输车不拆成两个单位）
    units_recon, err1 = extract_units(
        "红方 2 辆 ZSL-93 型侦察车在 33.2 度北 119.4 度东部署，仿真 600 秒。"
    )
    assert err1 == ""
    assert [(u.side, u.role_key, u.count) for u in units_recon] == [("red", "ifv", 2)]

    units_truck, err2 = extract_units(
        "蓝方 4 辆 M939 卡车后勤运输车搭载无线电从 35.1 度北 118.2 度东向 34.6 度北 118.8 度东机动，仿真 1200 秒。"
    )
    assert err2 == ""
    assert [(u.side, u.role_key, u.count) for u in units_truck] == [("blue", "truck", 4)]

    # 2) 卫星 comm 保留、单文件与蓝图共用渲染且区分 type_name
    sat_comm = PlatformSpec(
        name="red_sat_comm",
        side="red",
        domain="space",
        role="satellite",
        equipment=["comm"],
        route=[Waypoint(lat=30.0, lon=120.0)],
    )
    sat_plain = PlatformSpec(
        name="red_sat_plain",
        side="red",
        domain="space",
        role="satellite",
        equipment=[],
        route=[Waypoint(lat=30.0, lon=120.0)],
    )
    assert type_name(sat_comm) != type_name(sat_plain)
    lay_sat = Laydown(scenario="sat_comm", duration_sec=60.0, platforms=[sat_comm])
    assert "comm datalink BASIC_COMM" in render(lay_sat)["main.txt"]
    assert "group_join RED_NET" in render(lay_sat)["main.txt"]
    bp_sat = "\n".join(render_blueprint(lay_sat).values())
    assert "comm datalink BASIC_COMM" in bp_sat

    # 3) 防空阵地含“高炮”不强求独立 spaa 车
    sam_only = Laydown(
        platforms=[
            PlatformSpec(
                name="red_sam",
                side="red",
                domain="ground",
                role="sam_site",
                equipment=["radar", "sam"],
                model="hq9b",
            )
        ]
    )
    assert (
        _semantic_problem(
            sam_only,
            "红方 1 个红旗-9B防空阵地配备防空雷达、无线电以及地空导弹和高炮在 31.2 度北 120.8 度东部署，仿真 600 秒。",
        )
        == ""
    )

    # 4) 我方 / 敌方阵营别称端到端解析与归一化
    req_sides = "我方 2 架歼-20 在 30 度北 120 度东空域向东巡逻，敌方 2 架 F-35C 在 30 度北 121 度东迎面飞行，仿真 300 秒。"
    spec_sides, err_spec = extract_requirement_spec(req_sides)
    assert err_spec == ""
    assert {(u.side, u.role_key, u.count) for u in spec_sides.units} == {
        ("red", "fighter", 2),
        ("blue", "fighter", 2),
    }
    payload_sides = {
        "scenario": req_sides,
        "duration_sec": 300,
        "platforms": [
            {
                "name": "our_j20",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "model": "j20",
                "count": 2,
                "spacing_km": 2,
                "spacing_bearing_deg": 90,
                "equipment": ["radar", "comm"],
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 450.0},
                    {"lat": 30.0, "lon": 120.5, "alt_m": 8000.0},
                ],
            },
            {
                "name": "enemy_f35c",
                "side": "blue",
                "domain": "air",
                "role": "fighter",
                "model_mention": "F-35C",
                "count": 2,
                "spacing_km": 2,
                "spacing_bearing_deg": 90,
                "equipment": ["radar", "comm"],
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 121.0, "alt_m": 8000.0, "speed_kts": 450.0},
                    {"lat": 30.0, "lon": 120.5, "alt_m": 8000.0},
                ],
            },
        ],
    }
    gateway = FakeGateway(structured=[payload_sides])
    cleaned = _sanitize_payload(payload_sides, requirement=req_sides)
    assert cleaned["platforms"][1]["model_mention"] == "F-35C"
    lay_parsed, err_parse = parse_laydown(req_sides, gateway=gateway, spec=spec_sides)
    assert err_parse == ""
    _normalize(lay_parsed, spec_sides)
    assert lay_parsed.platforms[1].model == "f35c"
    assert lay_parsed.platforms[1].asset_key == "f35c"


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(), reason="mission.exe not installed"
)
def test_mission_loads_promoted_classic_and_space_comm(tmp_path: Path) -> None:
    req = (
        "我方 1 艘 052D 驱逐舰在 25 度北 122 度东巡逻，"
        "1 颗遥感卫星携带通信终端在 25 度北 122 度东上空过顶，"
        "敌方 1 架 F-35C 在 25.5 度北 122.5 度东巡逻，仿真 60 秒。"
    )
    laydown = Laydown(
        scenario="b3_engine_smoke",
        duration_sec=60.0,
        platforms=[
            PlatformSpec(
                name="red_052d",
                side="red",
                domain="surface",
                role="destroyer",
                model_mention="052D",
                equipment=["radar", "comm"],
                commander=True,
                route=[
                    Waypoint(lat=25.0, lon=122.0, alt_m=0.0, speed_kts=20.0),
                    Waypoint(lat=25.1, lon=122.0, alt_m=0.0),
                ],
            ),
            PlatformSpec(
                name="red_yaogan",
                side="red",
                domain="space",
                role="recon_satellite",
                model_mention="遥感卫星",
                equipment=["comm"],
                route=[Waypoint(lat=25.0, lon=122.0)],
            ),
            PlatformSpec(
                name="blue_f35c",
                side="blue",
                domain="air",
                role="fighter",
                model_mention="F-35C",
                equipment=["radar", "comm"],
                commander=True,
                route=[
                    Waypoint(lat=25.5, lon=122.5, alt_m=8000.0, speed_kts=420.0),
                    Waypoint(lat=25.2, lon=122.2, alt_m=8000.0),
                ],
            ),
        ],
    )
    spec, _ = extract_requirement_spec(req)
    _normalize(laydown, spec)

    single_dir = tmp_path / "single"
    single_dir.mkdir()
    (single_dir / "output").mkdir()
    (single_dir / "main.txt").write_text(render(laydown)["main.txt"], encoding="utf-8")
    res_single = run_mission(single_dir, "main.txt", timeout_sec=60)
    assert res_single.ok, res_single.errors

    bp_dir = tmp_path / "blueprint"
    bp_dir.mkdir()
    (bp_dir / "output").mkdir()
    for rel, content in render_blueprint(laydown).items():
        target = bp_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    res_bp = run_mission(bp_dir, "main.txt", timeout_sec=60)
    assert res_bp.ok, res_bp.errors


def test_corpus_model_and_facility_modifier_unit_extraction() -> None:
    units_corpus, err_corpus = extract_units(
        "红方 2 架 C-130J Hercules 运输机配备无线电从 30 度北 120 度东向 30.5 度北 120.5 度东飞行，"
        "蓝方 1 架苏-57在 80 公里外探测，雷达探测距离 150 公里，仿真 240 秒"
    )
    assert err_corpus == ""
    assert [(u.side, u.role_key, u.count) for u in units_corpus] == [
        ("red", "transport", 2),
        ("blue", "fighter", 1),
    ]

    units_fac, err_fac = extract_units(
        "蓝方 1 个 E-2D 指挥型指挥控制中心在正东 50 公里外，仿真 300 秒"
    )
    assert err_fac == ""
    assert [(u.side, u.role_key, u.count) for u in units_fac] == [
        ("blue", "command_post", 1),
    ]


def test_recon_vehicle_does_not_falsely_trigger_esm_or_eoir() -> None:
    from afsim_lg.domain.requirement.extract_loadout import extract_equipment

    bare = extract_equipment("红方 2 辆 ZSL-93 型侦察车在 33 度北 119 度东部署，仿真 300 秒")
    assert all(fact.item != "esm_or_eoir" for fact in bare)

    explicit = extract_equipment("红方 2 辆 ZSL-93 型侦察车在 33 度北 119 度东执行侦察任务，仿真 300 秒")
    assert any(fact.item == "esm_or_eoir" and fact.polarity == "positive" for fact in explicit)


def test_sanitize_payload_fixes_ground_recon_and_transport_slips() -> None:
    req_ground = "红方 2 辆 ZSL-93 型侦察车和蓝方 4 辆 M939 卡车后勤运输车搭载无线电在 33 度北 119 度东部署，仿真 300 秒"
    cleaned = _sanitize_payload(
        {
            "scenario": req_ground,
            "duration_sec": 300,
            "platforms": [
                {
                    "name": "red_zsl",
                    "side": "red",
                    "domain": "ground",
                    "role": "recon",
                    "count": 2,
                    "equipment": ["comm"],
                    "route": [{"lat": 33.0, "lon": 119.0, "alt_m": 0.0, "speed_kts": 0.0}],
                },
                {
                    "name": "blue_m939",
                    "side": "blue",
                    "domain": "air",
                    "role": "transport",
                    "count": 4,
                    "equipment": ["comm"],
                    "route": [{"lat": 33.0, "lon": 119.0, "alt_m": 0.0, "speed_kts": 0.0}],
                },
            ],
        },
        requirement=req_ground,
    )
    assert cleaned["platforms"][0]["role"] == "ifv"
    assert cleaned["platforms"][1]["role"] == "truck"
    assert cleaned["platforms"][1]["domain"] == "ground"

    req_air = "红方 2 架运-20运输机从 30 度北 120 度东向 30.5 度北 120.5 度东飞行，仿真 300 秒"
    cleaned_air = _sanitize_payload(
        {
            "scenario": req_air,
            "duration_sec": 300,
            "platforms": [
                {
                    "name": "red_y20",
                    "side": "red",
                    "domain": "air",
                    "role": "transport",
                    "count": 2,
                    "equipment": ["comm"],
                    "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 7000.0, "speed_kts": 320.0}],
                }
            ],
        },
        requirement=req_air,
    )
    assert cleaned_air["platforms"][0]["role"] == "transport"
    assert cleaned_air["platforms"][0]["domain"] == "air"


def test_unit_fact_asset_key_and_facility_rewriting_for_b302_and_b306() -> None:
    req02 = (
        "红方 2 架 C-130J Hercules 运输机配备无线电从 30 度北 120 度东向 30.5 度北 120.5 度东飞行，"
        "蓝方 1 架苏-57在 80 公里外探测，雷达探测距离 150 公里，仿真 240 秒"
    )
    units02, err02 = extract_units(req02)
    assert err02 == ""
    assert [(u.side, u.role_key, u.asset_key, u.count) for u in units02] == [
        ("red", "transport", "c_130j_hercules", 2),
        ("blue", "fighter", "su_57_felon", 1),
    ]

    # 即使 7B 把 C-130J Hercules 截断为 c130j 且丢掉苏-57 model_mention，规则层也能按 spec.units 回填
    spec02, _ = extract_requirement_spec(req02)
    lay02 = Laydown(
        scenario=req02,
        duration_sec=240.0,
        radar_range_km=150.0,
        platforms=[
            PlatformSpec(
                name="red_transport",
                side="red",
                domain="air",
                role="transport",
                model_mention="c130j",
                count=2,
                equipment=["comm"],
                commander=True,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=7000.0, speed_kts=300.0)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=1,
                equipment=["radar"],
                commander=True,
                route=[Waypoint(lat=30.5, lon=120.8, alt_m=8000.0, speed_kts=450.0)],
            ),
        ],
    )
    _normalize(lay02, spec02)
    assert lay02.platforms[0].asset_key == "c_130j_hercules"
    assert lay02.platforms[1].asset_key == "su_57_felon"

    # b3-06：1 个红旗-9B防空阵地应抽成 hq9b + count=1；7B 若把 E-2D 指挥型误成 awacs 应在洗荷时纠成 ground/command_post
    req06 = (
        "红方 1 个红旗-9B防空阵地配备防空雷达、无线电以及地空导弹和高炮在 31.2 度北 120.8 度东部署，"
        "蓝方 1 个 E-2D 指挥型指挥控制中心在正东 50 公里外，仿真 300 秒"
    )
    units06, err06 = extract_units(req06)
    assert err06 == ""
    assert [(u.side, u.role_key, u.model_key, u.count) for u in units06] == [
        ("red", "sam_site", "hq9b", 1),
        ("red", "spaa", None, None),
        ("blue", "command_post", None, 1),
    ]

    cleaned06 = _sanitize_payload(
        {
            "scenario": req06,
            "duration_sec": 300,
            "platforms": [
                {
                    "name": "red_sam_site",
                    "side": "red",
                    "domain": "ground",
                    "role": "sam_site",
                    "model_mention": "红旗-9B",
                    "equipment": ["radar", "sam", "comm"],
                    "commander": True,
                    "route": [{"lat": 31.2, "lon": 120.8, "alt_m": 0.0, "speed_kts": 0.0}],
                },
                {
                    "name": "blue_awacs",
                    "side": "blue",
                    "domain": "air",
                    "role": "awacs",
                    "model_mention": "E-2D",
                    "equipment": ["radar", "comm"],
                    "commander": True,
                    "route": [{"lat": 31.2, "lon": 121.3, "alt_m": 9000.0, "speed_kts": 320.0}],
                },
            ],
        },
        requirement=req06,
    )
    assert cleaned06["platforms"][1]["domain"] == "ground"
    assert cleaned06["platforms"][1]["role"] == "command_post"
    assert "model" not in cleaned06["platforms"][1]
    assert "model_mention" not in cleaned06["platforms"][1]

    spec06, _ = extract_requirement_spec(req06)
    lay06 = Laydown.model_validate(cleaned06)
    _normalize(lay06, spec06)
    assert lay06.platforms[0].asset_key == "hq9b"
    assert lay06.platforms[0].model == "hq9b"
    assert lay06.platforms[1].domain == "ground"
    assert lay06.platforms[1].role == "command_post"

    # 若原文显式要求了“预警机”，不能把 awacs 误洗成 ground/command_post
    req_with_awacs = (
        "蓝方 1 架 E-2D 指挥型预警机在 31.2 度北 121.3 度东巡逻，仿真 300 秒"
    )
    cleaned_awacs = _sanitize_payload(
        {
            "scenario": req_with_awacs,
            "duration_sec": 300,
            "platforms": [
                {
                    "name": "blue_awacs",
                    "side": "blue",
                    "domain": "air",
                    "role": "awacs",
                    "model": "e2d",
                    "equipment": ["radar", "comm"],
                    "commander": True,
                    "route": [{"lat": 31.2, "lon": 121.3, "alt_m": 9000.0, "speed_kts": 320.0}],
                }
            ],
        },
        requirement=req_with_awacs,
    )
    assert cleaned_awacs["platforms"][0]["domain"] == "air"
    assert cleaned_awacs["platforms"][0]["role"] == "awacs"
