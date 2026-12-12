"""Phase 1B 正交双模式（laydown / tactic × single / blueprint）与清理 pure 回归测试。"""

from __future__ import annotations

import importlib
import inspect
import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.afsim.statics import check_component_types, check_instance_components
from afsim_lg.blueprint import compose
from afsim_lg.blueprint.customer import load as load_customer
from afsim_lg.config import get_settings
from afsim_lg.domain.tactics import ActionSpec, BehaviorRule, Selector, TriggerSpec
from afsim_lg.laydown import build
from afsim_lg.laydown.behavior import check_fragment, merge as merge_behavior
from afsim_lg.laydown.behavior_compiler import compile_behaviors
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.llm import LLMError


def _patch_offline_runtime(
    monkeypatch,
    tmp_path: Path,
    gateway: FakeGateway,
    *,
    mission_ok: bool = True,
    sim_end_sec: float = 120.0,
) -> None:
    real = get_settings()
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(build, "get_settings", lambda: replace(real, runs_dir=runs_dir))
    monkeypatch.setattr(build, "get_gateway", lambda: gateway)
    monkeypatch.setattr(
        build,
        "chat",
        lambda *a, **kw: (_ for _ in ()).throw(LLMError("offline test: chat disabled")),
    )

    def _fake_run_mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock_evt\n", encoding="utf-8")
        return MissionResult(
            ok=mission_ok,
            exit_code=0 if mission_ok else 1,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=[] if mission_ok else ["FATAL: mock error"],
            output="",
            sim_end_sec=sim_end_sec,
        )

    summary = EvtSummary(
        counts=Counter(
            {
                "PLATFORM_ADDED": 2,
                "SENSOR_DETECTION_ATTEMPT": 3,
                "JAMMING_ATTEMPT": 2,
                "WEAPON_FIRED": 1,
            }
        ),
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter",
                "range_km": 30.0,
                "detected": True,
            }
        ],
        attempts_by_actor=Counter({"red_fighter": 3, "red_ew": 3}),
        detected_attempts=3,
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}],
        jammings=[
            {
                "time": 12.0,
                "jammer": "red_ew",
                "victim": "blue_fighter",
                "js_db": 15.0,
                "range_km": 40.0,
            }
        ],
        fires=[{"time": 15.0, "actor": "red_fighter", "target": "blue_fighter"}],
    )
    monkeypatch.setattr(build, "run_mission", _fake_run_mission)
    monkeypatch.setattr(build, "find_evt", lambda run_dir: Path(run_dir) / "output" / "events.evt")
    monkeypatch.setattr(build, "parse_evt", lambda _evt_path: summary)


def _two_fighter_payload(duration_sec: float = 120.0) -> dict:
    return {
        "scenario": "红蓝双机巡逻",
        "duration_sec": duration_sec,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}
                ],
            },
            {
                "name": "blue_fighter",
                "side": "blue",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 120.5, "alt_m": 8000, "speed_kts": 420}
                ],
            },
        ],
    }


def test_purity_module_and_deploy_pure_param_removed():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("afsim_lg.purity")
    sig = inspect.signature(build.deploy)
    assert "pure" not in sig.parameters
    assert "output_format" in sig.parameters
    assert "customer_path" in sig.parameters
    assert "fallback_to_laydown" in sig.parameters


def test_phase1b_laydown_blueprint_delivers_three_layers_and_customer_overrides(
    monkeypatch, tmp_path: Path
):
    radar_file = tmp_path / "cust_radar.txt"
    radar_file.write_text(
        "sensor CUST_RADAR WSF_RADAR_SENSOR\n"
        "   one_m2_detect_range 120 nm\n"
        "end_sensor\n",
        encoding="utf-8",
    )
    jammer_file = tmp_path / "cust_jammer.txt"
    jammer_file.write_text(
        "weapon CUST_JAMMER WSF_RF_JAMMER\n"
        "   maximum_number_of_spots 4\n"
        "end_weapon\n",
        encoding="utf-8",
    )
    customer_json = tmp_path / "customer.json"
    customer_json.write_text(
        json.dumps(
            {
                "radar": {"type": "CUST_RADAR", "files": [str(radar_file)]},
                "jammer": {"type": "CUST_JAMMER", "files": [str(jammer_file)]},
            }
        ),
        encoding="utf-8",
    )

    payload = {
        "scenario": "电子战飞机蓝图",
        "duration_sec": 120.0,
        "platforms": [
            {
                "name": "red_ew",
                "side": "red",
                "domain": "air",
                "role": "ew_aircraft",
                "count": 1,
                "equipment": ["radar", "jammer", "comm"],
                "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}],
            },
            {
                "name": "blue_fighter",
                "side": "blue",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "equipment": ["radar", "comm"],
                "route": [{"lat": 30.0, "lon": 120.5, "alt_m": 8000, "speed_kts": 420}],
            },
        ],
    }
    requirement = (
        "红方 1 架电子战飞机在 30 度北 120 度东执行雷达与干扰任务，"
        "蓝方 1 架战斗机在 30 度北 120.5 度东巡逻；红方发现目标后发送报告，仿真 120 秒"
    )
    gateway = FakeGateway(structured=[payload])
    _patch_offline_runtime(monkeypatch, tmp_path, gateway, sim_end_sec=120.0)

    report = build.deploy(
        requirement,
        run_id="p1b-bp-laydown",
        mode="laydown",
        output_format="blueprint",
        customer_path=customer_json,
    )

    assert report["deliverable"] is True
    assert report["status"] == "degraded"
    assert report["mode"] == "laydown"
    assert report["format"] == "blueprint"
    assert report["chain"] == "blueprint"
    assert report["behavior_layer"] == "none"
    assert any(item["code"] == "BEHAVIOR_OMITTED_IN_LAYDOWN" for item in report["degradations"])
    assert set(report["customer"]) == {"jammer", "radar"}

    run_dir = tmp_path / "runs" / "p1b-bp-laydown"
    assert (run_dir / "globals.txt").is_file()
    assert (run_dir / "main.txt").is_file()
    assert (run_dir / "customer" / "cust_radar.txt").is_file()
    assert (run_dir / "customer" / "cust_jammer.txt").is_file()
    main_text = (run_dir / "main.txt").read_text(encoding="utf-8")
    assert "sensor radar CUST_RADAR" in main_text
    assert "weapon jammer CUST_JAMMER" in main_text
    assert not (run_dir / "behavior.txt").exists()


def test_phase1b_laydown_fault_tolerance_and_boundary_statuses(
    monkeypatch, tmp_path: Path
):
    gateway = FakeGateway(structured=[_two_fighter_payload(120.0)])
    _patch_offline_runtime(monkeypatch, tmp_path, gateway, sim_end_sec=120.0)

    # 1. 近似能力（巡逻区尺寸）在 laydown 模式下交付 degraded 并记录 CAPABILITY_APPROXIMATED
    approx_req = (
        "红方 1 架战斗机在 30 度北 120 度东 50x50 公里区域巡逻，"
        "蓝方 1 架战斗机在 30 度北 120.5 度东空域巡逻，仿真 120 秒"
    )
    approx_rep = build.deploy(approx_req, run_id="p1b-approx", mode="laydown")
    assert approx_rep["deliverable"] is True
    assert approx_rep["status"] == "degraded"
    assert any(item["code"] == "CAPABILITY_APPROXIMATED" for item in approx_rep["degradations"])

    # 2. 软拦（合成营）：产出诊断工程，但忠实保持 unsupported 且 deliverable=False
    soft_rep = build.deploy(
        "红方 1 个合成营在 34.1 度北 119.5 度东集结，仿真 120 秒",
        run_id="p1b-soft",
        mode="laydown",
        output_format="blueprint",
    )
    assert soft_rep["deliverable"] is False
    assert soft_rep["status"] == "unsupported"
    assert soft_rep["format"] == "blueprint"

    # 3. 硬拦（空间站交会对接）：拒出工程且 deliverable=False
    hard_rep = build.deploy(
        "红方 1 座空间站在 550 公里轨道进行交会对接，仿真 300 秒",
        run_id="p1b-hard",
        mode="laydown",
        output_format="blueprint",
    )
    assert hard_rep["deliverable"] is False
    assert hard_rep["status"] == "unsupported"
    assert not (tmp_path / "runs" / "p1b-hard" / "main.txt").exists()

    # 4. customer_path 不能用于 single 格式
    with pytest.raises(ValueError, match="blueprint"):
        build.deploy(
            "红方 1 架战斗机巡逻",
            run_id="p1b-bad-cfg",
            mode="laydown",
            output_format="single",
            customer_path="customer.json",
        )


def test_phase1b_tactic_blueprint_customer_preserves_slot_names(
    monkeypatch, tmp_path: Path
):
    """tactic + blueprint + --customer 只换组件类型名，不改平台挂载槽位名。"""
    radar_file = tmp_path / "tactic_radar.txt"
    radar_file.write_text(
        "sensor TACTIC_CUST_RADAR WSF_RADAR_SENSOR\n"
        "   one_m2_detect_range 150 nm\n"
        "end_sensor\n",
        encoding="utf-8",
    )
    customer_json = tmp_path / "customer_tactic.json"
    customer_json.write_text(
        json.dumps({"radar": {"type": "TACTIC_CUST_RADAR", "files": [str(radar_file)]}}),
        encoding="utf-8",
    )

    laydown = Laydown(
        scenario="蓝图战术槽位契约",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar", "comm", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar", "comm"],
                route=[Waypoint(lat=30.0, lon=120.4, alt_m=8000, speed_kts=420)],
            ),
        ],
        behaviors=[
            BehaviorRule(
                id="red_engage",
                source_quote="红方发现目标后发射导弹",
                actor=Selector(kind="group", platform_name="red_fighter"),
                trigger=TriggerSpec(
                    type="on_detect",
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                actions=[
                    ActionSpec(
                        op="engage_target",
                        target=Selector(kind="trigger_target"),
                        weapon="aam",
                    )
                ],
                resolution="exact",
            )
        ],
    )

    overrides = load_customer(customer_json)
    blueprint = compose(laydown, overrides, tmp_path)
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert compiled.fragment
    merged_files = dict(blueprint.files)
    merged_files["behavior.txt"] = compiled.fragment
    merged_files["main.txt"] = merge_behavior(merged_files["main.txt"], compiled.fragment)

    assert "sensor radar TACTIC_CUST_RADAR" in merged_files["main.txt"]
    assert "comm datalink" in merged_files["main.txt"]
    assert "weapon aam " in merged_files["main.txt"]
    assert check_fragment(compiled.fragment, laydown) == ""
    assert check_component_types(merged_files) == []
    assert check_instance_components(merged_files) == []

    # 通过 deploy(mode="tactic", output_format="blueprint", customer_path=...) 跑通端到端编排
    gateway = FakeGateway(structured=[_two_fighter_payload(120.0)])
    _patch_offline_runtime(monkeypatch, tmp_path, gateway, sim_end_sec=120.0)
    monkeypatch.setattr(build, "parse_laydown", lambda req, *, spec: (laydown, ""))

    report = build.deploy(
        "红方 1 架战斗机携带导弹在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 30 度北 120.4 度东空域接近，红方发现目标后发射导弹，仿真 120 秒",
        run_id="p1b-tactic-bp",
        mode="tactic",
        output_format="blueprint",
        customer_path=customer_json,
        fallback_to_laydown=False,
    )
    assert report["deliverable"] is True, (
        report["status"],
        report["fail_reason"],
        [c for c in report["checks"] if not c["ok"]],
    )
    assert report["mode"] == "tactic"
    assert report["format"] == "blueprint"
    assert report["behavior_layer"] == "L2_atomic"
    assert report["fallback_to_laydown"] is False
    run_dir = tmp_path / "runs" / "p1b-tactic-bp"
    assert (run_dir / "behavior.txt").is_file()
    assert "sensor radar TACTIC_CUST_RADAR" in (run_dir / "main.txt").read_text(encoding="utf-8")


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(),
    reason="当前环境缺少 mission.exe",
)
def test_phase1b_real_mission_smoke_single_and_blueprint(monkeypatch, tmp_path: Path):
    real = get_settings()
    monkeypatch.setattr(
        build,
        "get_settings",
        lambda: replace(real, runs_dir=tmp_path / "runs"),
    )
    monkeypatch.setattr(
        build,
        "chat",
        lambda *a, **kw: (_ for _ in ()).throw(LLMError("offline test: chat disabled")),
    )
    requirement = (
        "红方 1 架战斗机在 30 度北 120 度东空域巡逻，"
        "蓝方 1 架战斗机在 30 度北 120.4 度东空域巡逻，仿真 120 秒"
    )
    customer_json = tmp_path / "derived_radar.json"
    customer_json.write_text(
        json.dumps(
            {
                "radar": {
                    "type": "PHASE1B_X_RADAR",
                    "base": "default",
                    "overrides": ["one_m2_detect_range 80 nm"],
                }
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        build,
        "get_gateway",
        lambda: FakeGateway(structured=[_two_fighter_payload(120.0)]),
    )
    single_report = build.deploy(
        requirement,
        run_id="p1b-real-single",
        mode="laydown",
        output_format="single",
    )
    assert single_report["mission"]["ok"] is True, single_report["mission"]
    assert single_report["deliverable"] is True
    assert single_report["status"] == "passed"

    monkeypatch.setattr(
        build,
        "get_gateway",
        lambda: FakeGateway(structured=[_two_fighter_payload(120.0)]),
    )
    bp_report = build.deploy(
        requirement,
        run_id="p1b-real-blueprint",
        mode="laydown",
        output_format="blueprint",
        customer_path=customer_json,
    )
    assert bp_report["mission"]["ok"] is True, bp_report["mission"]
    assert bp_report["deliverable"] is True
    assert bp_report["status"] == "passed"
    assert bp_report["format"] == "blueprint"
    assert (tmp_path / "runs" / "p1b-real-blueprint" / "components" / "customer_overrides.txt").is_file()
