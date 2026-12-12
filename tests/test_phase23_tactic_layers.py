"""切片 3（Phase 2 + Phase 3）全链路回归测试。

覆盖：
1. 需求抽取字段级容错；
2. L1 受控宏加固（#179 目标选择器、#186 舰载 A 射 B 导配对与前置槽位自动补全）；
3. L2 9×16 原子积木组合编译、抽取兜底、L2 验收检查与真 mission.exe 冒烟；
4. L3 槽位约束校验、AFSIM_BEHAVIOR_LLM_MODEL 分级模型路由与 repair_behavior()；
5. tactic 快路径、失败来源分流、行为修复闭环、single/blueprint 原始底座重装懒回退与严格模式。
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from afsim_lg import llm
from afsim_lg.acceptance.checks import evaluate_behaviors
from afsim_lg.adapters.models import get_gateway
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary, find_evt, parse_evt
from afsim_lg.afsim.runner import MissionResult, run_mission
from afsim_lg.afsim.statics import check_builtin_types, check_instance_components
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extractor
from afsim_lg.domain.tactics import (
    TARGETED_ATTACK_RE,
    ActionSpec,
    BehaviorRule,
    Selector,
    TriggerSpec,
)
from afsim_lg.laydown import build
from afsim_lg.laydown.behavior import check_fragment, merge as merge_behavior, platform_slots
from afsim_lg.laydown.behavior_compiler import (
    _atomic_fallback_payload,
    _fallback_payload,
    apply_behavior_payload,
    compile_behaviors,
    parse_atomic_behaviors,
    parse_behaviors,
)
from afsim_lg.laydown.render import render
from afsim_lg.laydown.repair import repair_behavior
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.llm import LLMError


def _make_base_laydown(*, duration_sec: float = 120.0) -> Laydown:
    return Laydown(
        scenario="战术行为测试底座",
        duration_sec=duration_sec,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=2,
                commander=True,
                equipment=["radar", "aam", "jammer", "comm"],
                weapon_range_km=80.0,
                route=[
                    Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0),
                    Waypoint(lat=30.0, lon=120.3, alt_m=8000.0, speed_kts=420.0),
                ],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar", "comm"],
                route=[
                    Waypoint(lat=30.0, lon=120.5, alt_m=8000.0, speed_kts=420.0),
                    Waypoint(lat=30.0, lon=120.2, alt_m=8000.0, speed_kts=420.0),
                ],
            ),
        ],
    )


def test_extractor_field_level_fault_isolation(monkeypatch):
    monkeypatch.setattr(
        extractor,
        "extract_sensing",
        lambda _raw: (_ for _ in ()).throw(RuntimeError("sensing parser boom")),
    )
    spec, err = extractor.extract_requirement_spec(
        "红方 2 架战斗机在 30 度北 120 度东巡逻，蓝方 1 架预警机警戒，仿真 180 秒"
    )
    assert err == ""
    assert spec.sensing == []
    assert spec.units
    assert any(f.side == "red" for f in spec.sides)
    assert any(f.kind == "duration" for f in spec.timing)


def test_l1_targeted_attack_command_post_and_acceptance_179():
    req = (
        "红方 2 架战斗机打击敌方高价值目标指挥节点，"
        "蓝方 1 个指挥所部署在 31.4 度北 121.6 度东，仿真 120 秒"
    )
    assert TARGETED_ATTACK_RE.search(req)

    laydown = Laydown(
        scenario="打击指挥节点",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=2,
                equipment=["radar", "arm"],
                weapon_range_km=80.0,
                route=[Waypoint(lat=31.0, lon=121.2, alt_m=8000.0, speed_kts=420.0)],
            ),
            PlatformSpec(
                name="red_awacs",
                side="red",
                domain="air",
                role="awacs",
                count=1,
                equipment=["radar", "comm"],
                route=[Waypoint(lat=30.8, lon=121.0, alt_m=9000.0, speed_kts=380.0)],
            ),
            PlatformSpec(
                name="blue_command_post",
                side="blue",
                domain="ground",
                role="command_post",
                count=1,
                equipment=["comm"],
                route=[Waypoint(lat=31.4, lon=121.6, alt_m=0.0, speed_kts=0.0)],
            ),
        ],
    )
    payload = _fallback_payload(req, laydown)
    assert payload is not None
    rule = next(r for r in payload.behaviors if r.macro_key == "targeted_attack")
    assert rule.actor.kind == "group"
    assert rule.actor.platform_name == "red_fighter"
    assert rule.trigger.target is not None
    assert rule.trigger.target.platform_name == "blue_command_post"

    apply_behavior_payload(laydown, payload, req)
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []

    evt = EvtSummary(
        detections=[{"time": 5.0, "actor": "red_fighter_1", "target": "blue_command_post"}],
        fires=[{"time": 12.0, "actor": "red_fighter_1", "target": "blue_command_post"}],
    )
    checks = evaluate_behaviors(laydown, evt, render(laydown)["main.txt"] + "\n" + compiled.fragment)
    target_check = next(c for c in checks if c["name"] == "行为目标")
    assert target_check["ok"] is True, target_check


def test_l1_carrier_cooperative_pair_and_prerequisite_completion_186():
    req = "红方舰载预警机引导舰载战机 A 射 B 导攻击蓝方目标，仿真 180 秒"
    laydown = Laydown(
        scenario="舰载协同",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(
                name="red_carrier_fighter",
                side="red",
                domain="air",
                role="carrier_fighter",
                count=1,
                equipment=[],
                route=[Waypoint(lat=25.0, lon=123.0, alt_m=8000.0, speed_kts=420.0)],
            ),
            PlatformSpec(
                name="red_awacs",
                side="red",
                domain="air",
                role="awacs",
                count=1,
                equipment=["radar"],
                route=[Waypoint(lat=24.8, lon=122.8, alt_m=9000.0, speed_kts=380.0)],
            ),
            PlatformSpec(
                name="blue_destroyer",
                side="blue",
                domain="surface",
                role="destroyer",
                count=1,
                equipment=["radar", "sam"],
                route=[Waypoint(lat=25.5, lon=123.5, alt_m=0.0, speed_kts=20.0)],
            ),
        ],
    )
    payload, err = parse_behaviors(req, laydown, FakeGateway(structured=[{}, {}, {}]))
    assert err == ""
    assert payload is not None
    assert payload.behaviors[0].macro_key == "cooperative_engagement"
    apply_behavior_payload(laydown, payload, req)
    assert {"comm", "radar", "aam"}.issubset(set(laydown.platforms[0].equipment))
    assert {"comm", "radar"}.issubset(set(laydown.platforms[1].equipment))

    # wingman_cover 与 detect_and_report 与 dynamic_sead_jamming 前置槽位自动补全
    laydown2 = _make_base_laydown()
    laydown2.platforms[0].equipment = ["aam"]
    laydown2.platforms[1].equipment = []
    req2 = "红方双机僚机掩护反击，蓝方发现目标后向红方发送报告，仿真 120 秒"
    from afsim_lg.domain.tactics import BehaviorSpecPayload

    payload2 = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="wc_1",
                source_quote="僚机掩护",
                actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(
                    type="on_track_received",
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                macro_key="wingman_cover",
                resolution="exact",
            )
        ]
    )
    apply_behavior_payload(laydown2, payload2, req2)
    assert {"comm", "radar"}.issubset(set(laydown2.platforms[0].equipment))


def test_l2_all_9_triggers_and_16_actions_compile_and_pass_static_checks():
    laydown = _make_base_laydown(duration_sec=240.0)
    laydown.platforms[0].member_roles = ["leader", "wingman"]
    rules = [
        BehaviorRule(
            id="r_start_alt",
            source_quote="开局低空",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_start"),
            actions=[
                ActionSpec(op="set_altitude_profile", profile="low"),
                ActionSpec(op="sensor_off", sensor="radar"),
            ],
        ),
        BehaviorRule(
            id="r_time_jam",
            source_quote="定时干扰切换",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_time", time_sec=10.0),
            actions=[
                ActionSpec(op="sensor_on", sensor="radar"),
                ActionSpec(op="jam_on", weapon="jammer", frequency_mhz=9000.0, bandwidth_mhz=10.0),
                ActionSpec(op="set_speed_profile", speed_mps=280.0),
            ],
        ),
        BehaviorRule(
            id="r_interval_msg",
            source_quote="周期分配任务",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_interval", interval_sec=15.0),
            actions=[
                ActionSpec(
                    op="send_message",
                    target=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
                    message_type="REPORT",
                ),
                ActionSpec(
                    op="assign_task",
                    target=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
                    message_type="TASK_ASSIGN",
                ),
                ActionSpec(op="share_track"),
            ],
        ),
        BehaviorRule(
            id="r_detect_fire",
            source_quote="探测拦截",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(
                type="on_detect",
                target=Selector(kind="nearest_hostile", side="blue"),
            ),
            actions=[
                ActionSpec(op="hold_fire"),
                ActionSpec(op="maneuver_intercept", target=Selector(kind="trigger_target")),
                ActionSpec(op="engage_target", target=Selector(kind="trigger_target"), count=1),
            ],
        ),
        BehaviorRule(
            id="r_range_escort",
            source_quote="伴随护航",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
            trigger=TriggerSpec(
                type="on_in_range",
                target=Selector(kind="nearest_hostile", side="blue"),
                range_km=60.0,
            ),
            actions=[ActionSpec(op="maneuver_escort")],
        ),
        BehaviorRule(
            id="r_track_recv",
            source_quote="接收航迹盘旋",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
            trigger=TriggerSpec(
                type="on_track_received",
                target=Selector(kind="nearest_hostile", side="blue"),
            ),
            actions=[ActionSpec(op="maneuver_orbit", interval_sec=20.0)],
        ),
        BehaviorRule(
            id="r_msg_recv",
            source_quote="收到消息停干扰",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_message_received"),
            actions=[ActionSpec(op="jam_off", weapon="jammer")],
        ),
        BehaviorRule(
            id="r_under_atk",
            source_quote="遇袭规避",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_under_attack", range_km=25.0),
            actions=[
                ActionSpec(op="maneuver_evade", speed_mps=310.0, altitude_m=5000.0),
                ActionSpec(op="set_altitude_profile", altitude_m=5000.0),
            ],
        ),
        BehaviorRule(
            id="r_track_lost",
            source_quote="失跟停火",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(
                type="on_track_lost",
                target=Selector(kind="nearest_hostile", side="blue"),
            ),
            actions=[ActionSpec(op="cease_fire")],
        ),
    ]
    laydown.behaviors = rules
    compiled = compile_behaviors(laydown)
    assert compiled.errors == [], compiled.errors
    assert check_fragment(compiled.fragment, laydown) == ""

    files = render(laydown)
    assert "SENSOR_TRACK_DROPPED" in files["main.txt"]
    assert "LOCAL_TRACK_DROPPED" in files["main.txt"]
    files["behavior.txt"] = compiled.fragment
    files["main.txt"] = merge_behavior(files["main.txt"], compiled.fragment)
    assert check_builtin_types(files) == []
    assert check_instance_components(files) == []


def test_l2_atomic_parse_fallback_and_acceptance_checks():
    laydown = _make_base_laydown()
    req = (
        "红方战机第 15 秒停止干扰，第 25 秒停火，受到攻击后规避，仿真 120 秒"
    )
    fallback = _atomic_fallback_payload(req, laydown)
    assert fallback is not None
    ops = [a.op for rule in fallback.behaviors for a in rule.actions]
    assert "jam_off" in ops
    assert "cease_fire" in ops
    assert "maneuver_evade" in ops

    payload, err = parse_atomic_behaviors(req, laydown, FakeGateway(structured=[{}, {}]))
    assert err == ""
    assert payload is not None and payload.behaviors

    apply_behavior_payload(laydown, payload, req)
    files = render(laydown)
    mission_out = "\n".join(
        [
            f"ATOMIC_ACTION 15.0 actor=red_fighter_1 rule={payload.behaviors[0].id} op=jam_off",
            f"ATOMIC_ACTION 25.0 actor=red_fighter_1 rule={payload.behaviors[1].id} op=cease_fire",
            f"ATOMIC_ACTION 32.0 actor=red_fighter_1 rule={payload.behaviors[2].id} op=maneuver_evade",
        ]
    )
    evt = EvtSummary(fires=[{"time": 10.0, "actor": "red_fighter_1", "target": "blue_fighter"}])
    checks_ok = evaluate_behaviors(laydown, evt, files["main.txt"], mission_output=mission_out)
    atomic_checks = [c for c in checks_ok if c["name"] == "行为原子"]
    assert atomic_checks and all(c["ok"] for c in atomic_checks), atomic_checks

    # 缺少执行证据时应判失败
    checks_fail = evaluate_behaviors(laydown, evt, files["main.txt"], mission_output="")
    assert any(c["name"] == "行为原子" and not c["ok"] for c in checks_fail)


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(),
    reason="当前环境缺少 mission.exe",
)
def test_l2_atomic_real_mission_smoke(tmp_path: Path):
    laydown = _make_base_laydown(duration_sec=60.0)
    laydown.behaviors = [
        BehaviorRule(
            id="l2_speed_evade",
            source_quote="第 5 秒加速并规避",
            actor=Selector(kind="group", platform_name="red_fighter"),
            trigger=TriggerSpec(type="on_time", time_sec=5.0),
            actions=[
                ActionSpec(op="set_speed_profile", speed_mps=280.0),
                ActionSpec(op="maneuver_evade"),
            ],
        ),
        BehaviorRule(
            id="l2_jam_off",
            source_quote="第 12 秒关闭干扰",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_time", time_sec=12.0),
            actions=[ActionSpec(op="jam_off", weapon="jammer")],
        ),
        BehaviorRule(
            id="l2_cease",
            source_quote="第 18 秒停火",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_time", time_sec=18.0),
            actions=[ActionSpec(op="cease_fire")],
        ),
        BehaviorRule(
            id="l2_msg_tx",
            source_quote="第 5 秒向僚机发指令",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="leader"),
            trigger=TriggerSpec(type="on_time", time_sec=5.0),
            actions=[
                ActionSpec(
                    op="send_message",
                    target=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
                    message_type="WAKE_RADAR",
                )
            ],
        ),
        BehaviorRule(
            id="l2_msg_rx",
            source_quote="收到消息开启雷达",
            actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
            initial_state=["emcon_radar_off"],
            trigger=TriggerSpec(type="on_message_received"),
            actions=[ActionSpec(op="sensor_on", sensor="radar")],
        ),
    ]
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    files = render(laydown)
    files["behavior.txt"] = compiled.fragment
    files["main.txt"] = merge_behavior(files["main.txt"], compiled.fragment)
    workdir = tmp_path / "l2_smoke"
    (workdir / "output").mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (workdir / name).write_text(text, encoding="utf-8")

    result = run_mission(workdir, timeout_sec=120)
    assert result.ok is True, result.errors
    assert result.exit_code == 0
    assert result.errors == []
    assert "ATOMIC_ACTION" in result.output
    evt_path = find_evt(workdir)
    assert evt_path is not None
    summary = parse_evt(evt_path)
    checks = evaluate_behaviors(laydown, summary, files["main.txt"], mission_output=result.output)
    atomic_checks = [c for c in checks if c["name"] == "行为原子"]
    assert atomic_checks and all(c["ok"] for c in atomic_checks), atomic_checks


def test_l3_slot_validation_model_routing_and_repair_behavior(monkeypatch):
    laydown = _make_base_laydown()
    slots = platform_slots(laydown)
    assert slots["red_fighter_1"]["sensors"] == {"radar"}
    assert "aam" in slots["red_fighter_1"]["weapons"]
    assert slots["red_fighter_1"]["comms"] == {"datalink"}

    # 未挂载槽位拦截
    bad_frag = (
        "edit platform red_fighter_1\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         if (PLATFORM.Sensor("esm").IsValid()) { }\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    assert "不存在的设备槽位" in check_fragment(bad_frag, laydown)

    # 通过 add 新增的槽位放行
    add_frag = (
        "edit platform red_fighter_1\n"
        "   add sensor esm WSF_ESM_SENSOR\n"
        "   end_sensor\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         if (PLATFORM.Sensor("esm").IsValid()) { }\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    assert check_fragment(add_frag, laydown) == ""

    # 分级模型路由：设置 AFSIM_BEHAVIOR_LLM_MODEL 时仅对 for_behavior=True 传 model=
    monkeypatch.setenv("AFSIM_LLM_MODEL", "qwen2.5-coder-7b")
    monkeypatch.setenv("AFSIM_BEHAVIOR_LLM_MODEL", "qwen2.5-coder-32b")
    get_settings.cache_clear()
    seen_calls: list[dict] = []

    def _fake_chat(system, user, **kwargs):
        seen_calls.append(kwargs)
        return "ok"

    import afsim_lg.adapters.models.ollama as ollama_pkg

    monkeypatch.setattr(ollama_pkg, "chat", _fake_chat)
    try:
        gw_base = get_gateway()
        gw_beh = get_gateway(for_behavior=True)
        gw_base.text("sys", "usr")
        gw_beh.text("sys", "usr")
    finally:
        get_settings.cache_clear()

    assert "model" not in seen_calls[0]
    assert seen_calls[1].get("model") == "qwen2.5-coder-32b"

    # repair_behavior 不改动 laydown 且修复坏片段
    before = laydown.model_dump()
    good_frag = (
        "edit platform red_fighter_1\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         WsfWeapon w = PLATFORM.Weapon("aam");\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    fixed, err = repair_behavior(
        "红方协同压制", laydown, bad_frag, "Unknown sensor esm", gateway=FakeGateway(text=[good_frag])
    )
    assert err == ""
    assert fixed == good_frag
    assert laydown.model_dump() == before


def _patch_tactic_runtime(
    monkeypatch,
    tmp_path: Path,
    payload: dict,
    run_mission_fn,
    *,
    evt_fn=None,
):
    import afsim_lg.laydown.behavior as beh_mod
    import afsim_lg.laydown.behavior_compiler as bc_mod

    real = get_settings()
    gateway = FakeGateway(structured=[payload])
    monkeypatch.setattr(build, "get_settings", lambda: replace(real, runs_dir=tmp_path / "runs"))
    monkeypatch.setattr(build, "get_gateway", lambda **_kw: gateway)
    monkeypatch.setattr(bc_mod, "get_gateway", lambda **_kw: gateway)
    monkeypatch.setattr(beh_mod, "get_gateway", lambda **_kw: gateway)
    monkeypatch.setattr(
        build,
        "chat",
        lambda *a, **kw: (_ for _ in ()).throw(LLMError("offline test: chat disabled")),
    )
    monkeypatch.setattr(build, "run_mission", run_mission_fn)
    monkeypatch.setattr(build, "find_evt", lambda run_dir: Path(run_dir) / "output" / "events.evt")
    if evt_fn is None:
        summary = EvtSummary(
            counts=Counter({"PLATFORM_ADDED": 2, "SENSOR_DETECTION_ATTEMPT": 2, "WEAPON_FIRED": 1}),
            detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}],
            detect_attempts=[
                {"time": 10.0, "actor": "red_fighter", "target": "blue_fighter", "range_km": 30.0, "detected": True}
            ],
            attempts_by_actor=Counter({"red_fighter": 2}),
            detected_attempts=2,
            fires=[{"time": 15.0, "actor": "red_fighter", "target": "blue_fighter"}],
        )
        monkeypatch.setattr(build, "parse_evt", lambda _p: summary)
    else:
        monkeypatch.setattr(build, "parse_evt", evt_fn)


def _two_fighter_payload() -> dict:
    return {
        "scenario": "红蓝测试",
        "duration_sec": 120.0,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "equipment": ["radar", "aam", "comm"],
                "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}],
            },
            {
                "name": "blue_fighter",
                "side": "blue",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "equipment": [],
                "route": [{"lat": 30.0, "lon": 120.4, "alt_m": 8000.0, "speed_kts": 420.0}],
            },
        ],
    }


def test_tactic_fast_path_runs_engine_once(monkeypatch, tmp_path: Path):
    calls: list[Path] = []

    def _run_ok(workdir, input_file="main.txt", timeout_sec=600):
        calls.append(Path(workdir))
        (Path(workdir) / "output").mkdir(parents=True, exist_ok=True)
        (Path(workdir) / "output" / "events.evt").write_text("ok\n", encoding="utf-8")
        return MissionResult(
            ok=True,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            sim_end_sec=120.0,
        )

    _patch_tactic_runtime(monkeypatch, tmp_path, _two_fighter_payload(), _run_ok)
    rep = build.deploy(
        "红方 1 架战斗机携带空空导弹在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 30 度北 120.4 度东巡逻，红方发现目标后反击，仿真 120 秒",
        run_id="tactic-once",
        mode="tactic",
    )
    assert rep["deliverable"] is True
    assert rep["status"] == "passed"
    assert rep["behavior_layer"] == "L1_macro"
    assert len(calls) == 1


def test_tactic_environment_error_does_not_fallback(monkeypatch, tmp_path: Path):
    calls = 0

    def _run_timeout(workdir, input_file="main.txt", timeout_sec=600):
        nonlocal calls
        calls += 1
        (Path(workdir) / "output").mkdir(parents=True, exist_ok=True)
        return MissionResult(
            ok=False,
            exit_code=-1,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=1.0,
            errors=["timeout after 300s"],
            timed_out=True,
        )

    _patch_tactic_runtime(monkeypatch, tmp_path, _two_fighter_payload(), _run_timeout)
    rep = build.deploy(
        "红方 1 架战斗机携带空空导弹在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 30 度北 120.4 度东巡逻，红方发现目标后反击，仿真 120 秒",
        run_id="tactic-env-err",
        mode="tactic",
        fallback_to_laydown=True,
    )
    assert rep["deliverable"] is False
    assert rep["status"] == "failed"
    assert rep["error_code"] == "ENVIRONMENT_ERROR"
    assert calls == 1


def test_tactic_base_error_routes_to_laydown_repair(monkeypatch, tmp_path: Path):
    repair_calls: list[str] = []

    def _run_ok(workdir, input_file="main.txt", timeout_sec=600):
        (Path(workdir) / "output").mkdir(parents=True, exist_ok=True)
        (Path(workdir) / "output" / "events.evt").write_text("ok\n", encoding="utf-8")
        return MissionResult(
            ok=True,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            sim_end_sec=120.0,
        )

    bad_laydown = Laydown.model_validate(_two_fighter_payload())
    _patch_tactic_runtime(monkeypatch, tmp_path, _two_fighter_payload(), _run_ok)
    monkeypatch.setattr(build, "parse_laydown", lambda req, *, spec: (bad_laydown.model_copy(deep=True), ""))
    monkeypatch.setattr(
        build,
        "_repair_laydown",
        lambda req, ld, brief, **kw: (repair_calls.append(brief) or None, "mock stop", []),
    )
    rep = build.deploy(
        "红方 1 架战斗机在 30 度北 120 度东巡逻，蓝方 2 架战斗机在 30 度北 120.4 度东巡逻，红方发现目标后反击，仿真 120 秒",
        run_id="tactic-base-err",
        mode="tactic",
    )
    assert repair_calls, "底座问题应进入 _repair_laydown"
    assert rep["repairs"][0]["scope"] == "base"
    assert not any(d["code"] == "BEHAVIOR_FALLBACK_TO_LAYDOWN" for d in rep["degradations"])


def test_tactic_repair_behavior_succeeds_without_mutating_base(monkeypatch, tmp_path: Path):
    import afsim_lg.laydown.behavior as beh_mod

    bad_l3 = (
        "edit platform red_fighter\n"
        "   add processor custom WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         writeln("BAD_INIT");\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    good_l3 = (
        "edit platform red_fighter\n"
        "   add processor custom WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         writeln("GOOD_BEHAVIOR");\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    monkeypatch.setattr(beh_mod, "generate_behavior", lambda *a, **kw: (bad_l3, ""))
    monkeypatch.setattr(build, "generate_behavior", lambda *a, **kw: (bad_l3, ""))
    monkeypatch.setattr(build, "repair_behavior", lambda *a, **kw: (good_l3, ""))

    def _run_by_fragment(workdir, input_file="main.txt", timeout_sec=600):
        main_txt = (Path(workdir) / "main.txt").read_text(encoding="utf-8")
        ok = "GOOD_BEHAVIOR" in main_txt
        (Path(workdir) / "output").mkdir(parents=True, exist_ok=True)
        (Path(workdir) / "output" / "events.evt").write_text("ok\n", encoding="utf-8")
        return MissionResult(
            ok=ok,
            exit_code=0 if ok else 1,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=[] if ok else ["***** ERROR: bad script @ 'behavior.txt', line 4"],
            sim_end_sec=120.0 if ok else None,
        )

    _patch_tactic_runtime(monkeypatch, tmp_path, _two_fighter_payload(), _run_by_fragment)
    rep = build.deploy(
        "红方 1 架战斗机在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 30 度北 120.4 度东巡逻，当航迹变化时执行复杂自主决策，仿真 120 秒",
        run_id="tactic-beh-repair",
        mode="tactic",
    )
    assert rep["deliverable"] is True
    assert rep["status"] in {"passed", "degraded"}
    assert rep["behavior_layer"] == "L3_free"
    assert len(rep["repairs"]) == 1
    assert rep["repairs"][0]["scope"] == "behavior"
    assert rep["repairs"][0]["passed"] is True
    assert (tmp_path / "runs" / "tactic-beh-repair" / "behavior.attempt1.txt").is_file()


def test_cooperative_repair_attempt_keeps_globals_and_directed_acceptance_186(
    monkeypatch, tmp_path: Path
):
    """#186：行为修复轮曾清掉 behaviors IR，渲染不再发射 COOP_COMM 定义，
    修复片段必然以 Could not find comm COOP_COMM 的 FATAL 收场；
    且 override 路径跳过定向验收会让修复轮绕过因果检查。"""
    from afsim_lg.domain.requirement import RequirementSpec

    laydown = Laydown(
        scenario="A射B导修复轮",
        duration_sec=90,
        platforms=[
            PlatformSpec(
                name="shooter",
                side="blue",
                equipment=["radar", "comm", "aam"],
                route=[
                    Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.0, lon=120.2, alt_m=8000, speed_kts=300),
                ],
            ),
            PlatformSpec(
                name="tracker",
                side="blue",
                equipment=["radar", "comm"],
                route=[
                    Waypoint(lat=30.0, lon=120.05, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.0, lon=120.25, alt_m=8000, speed_kts=300),
                ],
            ),
            PlatformSpec(
                name="target",
                side="red",
                route=[
                    Waypoint(lat=30.05, lon=120.1, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.05, lon=120.3, alt_m=8000, speed_kts=300),
                ],
            ),
        ],
        behaviors=[
            BehaviorRule(
                id="blue_coop",
                source_quote="蓝方A射B导",
                actor=Selector(kind="group", platform_name="shooter"),
                trigger=TriggerSpec(
                    type="on_in_range",
                    observer=Selector(kind="group", platform_name="tracker"),
                    target=Selector(kind="nearest_hostile", side="red"),
                ),
                macro_key="cooperative_engagement",
                resolution="exact",
            )
        ],
    )
    compiled = compile_behaviors(laydown)
    assert compiled.errors == []
    assert "COOP_COMM" in compiled.fragment

    def _run_ok(workdir, input_file="main.txt", timeout_sec=600):
        out = Path(workdir) / "output"
        out.mkdir(parents=True, exist_ok=True)
        (out / "events.evt").write_text("ok\n", encoding="utf-8")
        return MissionResult(
            ok=True,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            sim_end_sec=90.0,
        )

    monkeypatch.setattr(build, "run_mission", _run_ok)
    # 修复轮的真实调用形态：behaviors IR 保留在 laydown 上，文本走 override_fragment
    attempt = build._attempt(
        laydown,
        "蓝方A射B导",
        tmp_path / "run",
        True,
        requirement_spec=RequirementSpec(raw="蓝方A射B导"),
        override_fragment=compiled.fragment,
        behavior_layer_hint="L1_macro",
    )
    main_text = attempt["files"]["main.txt"]
    assert "comm COOP_COMM WSF_COMM_TRANSCEIVER" in main_text
    assert "weapon COOP_AAM WSF_EXPLICIT_WEAPON" in main_text
    assert attempt["mission"]["errors"] == []
    # evt 为空也必须产出定向检查项，修复轮不得绕过因果验收只凭“能加载”通过
    assert any(check["name"] == "行为协同" for check in attempt["checks"])


@pytest.mark.parametrize("output_format", ["single", "blueprint"])
def test_tactic_lazy_fallback_reassembles_clean_base_and_strict_mode(
    monkeypatch, tmp_path: Path, output_format: str
):
    import afsim_lg.laydown.behavior as beh_mod

    bad_l3 = (
        "edit platform red_fighter\n"
        "   add processor custom WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        '         writeln("ALWAYS_BAD");\n'
        "      end_on_update\n"
        "   end_processor\n"
        "end_platform"
    )
    monkeypatch.setattr(beh_mod, "generate_behavior", lambda *a, **kw: (bad_l3, ""))
    monkeypatch.setattr(build, "generate_behavior", lambda *a, **kw: (bad_l3, ""))
    monkeypatch.setattr(build, "repair_behavior", lambda *a, **kw: (bad_l3, ""))

    def _run_conditional(workdir, input_file="main.txt", timeout_sec=600):
        main_txt = (Path(workdir) / "main.txt").read_text(encoding="utf-8")
        has_bad = "ALWAYS_BAD" in main_txt
        (Path(workdir) / "output").mkdir(parents=True, exist_ok=True)
        (Path(workdir) / "output" / "events.evt").write_text("ok\n", encoding="utf-8")
        return MissionResult(
            ok=not has_bad,
            exit_code=1 if has_bad else 0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=["***** ERROR: bad script @ 'main.txt', line 99"] if has_bad else [],
            sim_end_sec=None if has_bad else 120.0,
        )

    _patch_tactic_runtime(monkeypatch, tmp_path, _two_fighter_payload(), _run_conditional)
    req = "红方 1 架战斗机在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 30 度北 120.4 度东巡逻，当满足复杂条件时自主协同决策，仿真 120 秒"

    rep = build.deploy(
        req,
        run_id=f"tactic-fallback-{output_format}",
        mode="tactic",
        output_format=output_format,
        fallback_to_laydown=True,
    )
    assert rep["deliverable"] is True
    assert rep["status"] == "degraded"
    assert rep["mode"] == "tactic"
    assert rep["format"] == output_format
    assert rep["behavior_layer"] == "degraded"
    assert any(d["code"] == "BEHAVIOR_FALLBACK_TO_LAYDOWN" for d in rep["degradations"])
    run_dir = tmp_path / "runs" / f"tactic-fallback-{output_format}"
    assert not (run_dir / "behavior.txt").exists()
    assert "ALWAYS_BAD" not in (run_dir / "main.txt").read_text(encoding="utf-8")
    if output_format == "blueprint":
        assert (run_dir / "globals.txt").is_file()

    # 严格模式：禁止懒回退
    strict = build.deploy(
        req,
        run_id=f"tactic-strict-{output_format}",
        mode="tactic",
        output_format=output_format,
        fallback_to_laydown=False,
    )
    assert strict["deliverable"] is False
    assert strict["status"] == "failed"
    assert strict["error_code"] == "BEHAVIOR_STRICT_FAILED"
