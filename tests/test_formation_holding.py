"""Slice 3 动态编队保持（F2）测试：抽取、Pass 白名单、渲染指纹与 AER 验收。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from afsim_lg.acceptance.checks import _formation_holding_check
from afsim_lg.acceptance.geometry_checks import _geometry_checks
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.extract_formation import extract_formation
from afsim_lg.laydown.build_ir.common import (
    follower_type_label,
    holding_cruise_kts,
    holding_max_speed_kts,
    render_type_name,
    resolve_routes,
)
from afsim_lg.laydown.layout import offset_point_local
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

ROOT = Path(__file__).resolve().parents[1]

WEDGE_HOLDING = "红方 4 架战斗机以楔形编队飞行，间距 5 公里，并在飞行中动态保持队形，仿真 180 秒"
LINE_HOLDING = "红方 4 架战斗机以横队队形飞行，间距 3 公里，并保持横队编队全程跟随长机，仿真 180 秒"


def _run(text: str, platform: PlatformSpec) -> tuple[Laydown, object]:
    spec, _ = extract_requirement_spec(text)
    laydown = Laydown(scenario="holding-test", duration_sec=180, platforms=[platform])
    run_pipeline(laydown, spec)
    return laydown, spec


def _fighter(count: int = 4) -> PlatformSpec:
    return PlatformSpec(
        name="red_fighter",
        side="red",
        domain="air",
        role="fighter",
        count=count,
        route=[
            Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=450.0),
            Waypoint(lat=30.3, lon=120.5, alt_m=8000.0, speed_kts=450.0),
        ],
    )


def _tank(count: int = 12) -> PlatformSpec:
    return PlatformSpec(
        name="red_tank",
        side="red",
        domain="ground",
        role="tank",
        count=count,
        route=[Waypoint(lat=34.0, lon=119.0)],
    )


def test_extract_formation_holding_same_sentence():
    """动态保持词在同句另一分句也命中；他方分句的保持词不归属本方。"""
    facts = extract_formation(WEDGE_HOLDING)
    assert [(f.shape, f.holding) for f in facts] == [("wedge", True)]

    facts = extract_formation("红方 4 架战斗机以楔形编队飞行，间距 5 公里，仿真 180 秒")
    assert [(f.shape, f.holding) for f in facts] == [("wedge", False)]

    facts = extract_formation(
        "红方 4 架战斗机以楔形编队飞行，间距 5 公里，蓝方战斗机保持队形动态跟随长机，仿真 180 秒"
    )
    assert facts[0].holding is False


def test_pass_holding_whitelist():
    """仅 air 域战术形状置位 formation_holding；地面/网格不置位。"""
    laydown, _ = _run(WEDGE_HOLDING, _fighter())
    platform = laydown.platforms[0]
    assert platform.formation_holding is True
    assert platform.layout is not None and platform.layout.shape == "wedge"

    laydown, _ = _run(
        "红方 12 辆坦克以纵队沿公路开进，并在行进中保持队形，仿真 300 秒", _tank()
    )
    platform = laydown.platforms[0]
    assert platform.formation_slots  # 静态槽位仍生成
    assert platform.formation_holding is False

    laydown, _ = _run(
        "红方 4 架战斗机在集结地域待命，并保持队形飞行，仿真 180 秒", _fighter()
    )
    platform = laydown.platforms[0]
    assert platform.layout is not None and platform.layout.shape == "grid"
    assert platform.formation_holding is False


def test_render_follower_types_and_order_wedge():
    """楔形动态保持：长机原类型、僚机专属 FF 类型、长机在先、僚机无航路。"""
    laydown, _ = _run(WEDGE_HOLDING, _fighter())
    platform = laydown.platforms[0]
    text = render(laydown)["main.txt"]

    leader_label = render_type_name(platform)
    assert f"platform_type {leader_label} " in text
    follower_labels = re.findall(r"platform_type (\S+_FF[0-9A-F]{6}) ", text)
    assert len(follower_labels) == 3
    assert len(set(follower_labels)) == 3
    assert "mover WSF_FORMATION_FLYER" in text
    assert text.count("lead_aircraft red_fighter_1") == 3
    assert "initialize_at_offset" in text
    assert "update_interval 0.1 sec" in text
    assert "maximum_speed 675 kts" in text  # max(450*1.5, 650)

    order = re.findall(r"^platform (\S+) ", text, re.MULTILINE)
    assert order[0] == "red_fighter_1"
    # 只有长机输出航路块，僚机靠 initialize_at_offset 定位
    assert text.count("end_route") == 1

    # 指纹隔离：偏移或长机不同即不同类型名，相同输入稳定
    one = follower_type_label(platform, None, "red_fighter_1", -1000.0, 2000.0)
    two = follower_type_label(platform, None, "red_fighter_1", -1000.0, -2000.0)
    three = follower_type_label(platform, None, "red_fighter_5", -1000.0, 2000.0)
    assert len({one, two, three}) == 3
    assert one == follower_type_label(platform, None, "red_fighter_1", -1000.0, 2000.0)
    assert holding_max_speed_kts(450.0) == 675.0
    assert holding_max_speed_kts(300.0) == 650.0
    assert holding_cruise_kts(platform, platform.route) == 450.0


def test_render_line_holding_leader_first():
    """横队居中长机（下标 1）也须在文件顺序里第一个出现，僚机跟随它。"""
    laydown, _ = _run(LINE_HOLDING, _fighter())
    platform = laydown.platforms[0]
    assert platform.formation_holding is True
    assert platform.formation_leader_index == 1
    text = render(laydown)["main.txt"]
    order = re.findall(r"^platform (\S+) ", text, re.MULTILINE)
    assert order[0] == "red_fighter_2"
    assert "lead_aircraft red_fighter_2" in text


def test_geometry_checks_fail_closed_when_ineligible():
    """命中动态保持词但不合格（地面）时白名单检查失败，不静默降级。"""
    laydown, spec = _run(
        "红方 12 辆坦克以纵队沿公路开进，并在行进中保持队形，仿真 300 秒", _tank()
    )
    checks = {
        item["name"]: item
        for item in _geometry_checks(spec, laydown, resolve_routes(laydown))
    }
    assert checks["动态编队保持白名单"]["ok"] is False

    laydown, spec = _run(WEDGE_HOLDING, _fighter())
    checks = {
        item["name"]: item
        for item in _geometry_checks(spec, laydown, resolve_routes(laydown))
    }
    assert checks["动态编队保持白名单"]["ok"] is True


def _synthetic_samples(
    platform: PlatformSpec,
    *,
    displace_deg: float = 0.0,
    turn: bool = True,
    drop_name: str | None = None,
):
    names = [platform.name] if platform.count == 1 else [
        f"{platform.name}_{i}" for i in range(1, platform.count + 1)
    ]
    offsets = [(slot.forward_m, slot.right_m) for slot in platform.formation_slots]
    samples: dict[str, list[dict]] = {}
    for t in range(0, 181, 10):
        if turn and t >= 100:
            lat, lon, hdg = 30.0 + 0.0025 * (t - 100), 120.2, 0.0
        elif turn:
            lat, lon, hdg = 30.0, 120.0 + 0.002 * t, 90.0
        else:
            lat, lon, hdg = 30.0, 120.0 + 0.002 * t, 90.0
        for index, name in enumerate(names):
            if name == drop_name:
                continue
            forward, right = offsets[index]
            elat, elon = offset_point_local(lat, lon, hdg, forward, right)
            # 位移只加在僚机上（长机是参照系），否则相对误差会被整体平移抵消
            shift = displace_deg if index != platform.formation_leader_index else 0.0
            samples.setdefault(name, []).append(
                {
                    "time": float(t),
                    "lat": elat + shift,
                    "lon": elon,
                    "alt_m": 8000.0,
                    "speed": 231.5,
                    "heading": hdg,
                }
            )
    return samples


def test_holding_aer_check_windows():
    """AER 双窗口口径：精确站位通过、整体偏移失败、缺证据失败、无转弯只判直线段。"""
    laydown, _ = _run(WEDGE_HOLDING, _fighter())
    platform = laydown.platforms[0]

    exact = _formation_holding_check(laydown, _synthetic_samples(platform))
    assert exact is not None and exact["ok"] is True

    displaced = _formation_holding_check(
        laydown, _synthetic_samples(platform, displace_deg=0.02)
    )
    assert displaced is not None and displaced["ok"] is False

    straight_only = _formation_holding_check(
        laydown, _synthetic_samples(platform, turn=False)
    )
    assert straight_only is not None and straight_only["ok"] is True
    assert "无转弯窗口" in straight_only["detail"]

    missing = _formation_holding_check(laydown, None)
    assert missing is not None and missing["ok"] is False

    # 个别僚机零样本必须点名失败，不得被其余僚机达标掩盖（Slice 3.1）
    dropped = _formation_holding_check(
        laydown, _synthetic_samples(platform, drop_name="red_fighter_4")
    )
    assert dropped is not None and dropped["ok"] is False
    assert "red_fighter_4" in dropped["detail"]


def test_geometry_checks_mixed_scene_fail_closed():
    """合格空中保持不能掩盖不合格地面保持：混合场景逐台点名失败（Slice 3.1）。"""
    text = (
        "红方 4 架战斗机以楔形编队飞行，间距 5 公里，并在飞行中动态保持队形；"
        "红方 12 辆坦克以纵队沿公路开进，并在行进中保持队形，仿真 300 秒"
    )
    laydown = Laydown(
        scenario="mixed-holding",
        duration_sec=300,
        platforms=[_fighter(), _tank(12)],
    )
    spec, _ = extract_requirement_spec(text)
    run_pipeline(laydown, spec)
    by_name = {platform.name: platform for platform in laydown.platforms}
    assert by_name["red_fighter"].formation_holding is True
    assert by_name["red_tank"].formation_holding is False

    checks = {
        item["name"]: item
        for item in _geometry_checks(spec, laydown, resolve_routes(laydown))
    }
    whitelist = checks["动态编队保持白名单"]
    assert whitelist["ok"] is False
    assert "red_tank" in whitelist["detail"]


def test_render_shared_type_label_still_gets_telemetry():
    """同名一静一动两支平台：共享类型名时遥测处理器按标签聚合挂载（Slice 3.1）。"""
    from afsim_lg.laydown.layout import compute_layout_offsets
    from afsim_lg.laydown.schema import FormationSlot

    static = PlatformSpec(
        name="red_patrol",
        side="red",
        domain="air",
        role="fighter",
        count=2,
        route=[
            Waypoint(lat=31.0, lon=121.0, alt_m=8000.0, speed_kts=450.0),
            Waypoint(lat=31.0, lon=121.5, alt_m=8000.0, speed_kts=450.0),
        ],
    )
    holding = _fighter(4)
    offsets, leader = compute_layout_offsets("wedge", 4, 5000.0)
    holding.formation_slots = [
        FormationSlot(forward_m=fwd, right_m=right) for fwd, right in offsets
    ]
    holding.formation_leader_index = leader
    holding.formation_holding = True
    # 前提：两支平台类型名相同（同阵营/域/机型/装备），会共用一个 platform_type
    assert render_type_name(static) == render_type_name(holding)

    laydown = Laydown(
        scenario="mixed-static-holding", duration_sec=180, platforms=[static, holding]
    )
    text = render(laydown)["main.txt"]
    label = render_type_name(static)
    type_start = text.index(f"platform_type {label} ")
    type_block = text[type_start : text.index("end_platform_type", type_start)]
    assert "holding_telem" in type_block


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过 deploy 主链路动态保持验证",
)
def test_deploy_pure_laydown_runs_holding_check(tmp_path, monkeypatch):
    """纯部署态（无行为编译）主链路必须执行动态保持 AER 验收（Slice 3.1 P0-1）。"""
    from dataclasses import replace

    from afsim_lg.config import get_settings
    from afsim_lg.laydown import build

    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)

    def fake_parse(requirement, *, spec):
        return Laydown(scenario="holding-deploy", platforms=[_fighter(4)]), ""

    monkeypatch.setattr(build, "parse_laydown", fake_parse)
    report = build.deploy(WEDGE_HOLDING, run_id="holding-deploy")
    holding_checks = [
        item for item in report["checks"] if item["name"] == "动态编队保持"
    ]
    assert holding_checks, "deploy 主链路未执行动态编队保持检查"
    assert holding_checks[0]["ok"] is True, holding_checks[0]["detail"]


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎动态保持验证",
)
def test_engine_wedge_holding_aer(tmp_path):
    """真引擎：楔形动态保持夹具跑 mission，AER 复算站位误差过线、4 平台入场。"""
    from afsim_lg.afsim.evt import parse_air_states
    from afsim_lg.afsim.runner import run_mission
    from afsim_lg.config import get_settings

    fixture = ROOT / "tests" / "golden" / "fixtures" / "laydown-formation-holding-wedge.json"
    laydown = Laydown.model_validate_json(fixture.read_text(encoding="utf-8"))
    assert laydown.platforms[0].formation_holding is True
    files = render(laydown)
    for fname, content in files.items():
        (tmp_path / fname).write_text(content, encoding="utf-8")
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    result = run_mission(tmp_path, "main.txt", timeout_sec=300, settings=get_settings())
    assert result.ok, result.output[-1500:]
    evt_text = (tmp_path / "output" / "events.evt").read_text(encoding="utf-8", errors="ignore")
    assert evt_text.count("PLATFORM_ADDED") >= 4
    samples = parse_air_states(result.output)
    check = _formation_holding_check(laydown, samples)
    assert check is not None and check["ok"] is True, check
