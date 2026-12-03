"""确定性检查的通过、时长不足与缺少 evt 三种情况。"""

from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.contract import ScenarioContract
from afsim_lg.acceptance.checks import evaluate


def make_contract(duration=60.0):
    """构造“红方雷达探测蓝方飞机”的契约。"""
    return ScenarioContract.model_validate(
        {
            "summary": "红方雷达探测蓝方飞机",
            "duration_sec": duration,
            "platforms": [
                {"side": "red", "domain": "ground", "count": 1, "sensors": ["雷达"]},
                {"side": "blue", "domain": "air", "count": 1},
            ],
            "expectations": [
                {"kind": "detect", "actor_side": "red", "target_side": "blue", "min_count": 1}
            ],
        }
    )


def make_evt():
    """构造一次红方探测蓝方的事件摘要。"""
    evt = EvtSummary()
    evt.platform_sides = {"RedRadar": "red", "BlueJet": "blue"}
    evt.detections = [{"time": 130.0, "actor": "RedRadar", "target": "BlueJet"}]
    evt.last_time_sec = 130.0
    return evt


FILES = """
platform_type RADAR WSF_PLATFORM
   side red
   sensor radar1 WSF_RADAR_SENSOR
      frame_time 1 sec
   end_sensor
end_platform_type

platform_type PLANE WSF_PLATFORM
   side blue
   spatial_domain air
   mover WSF_AIR_MOVER end_mover
end_platform_type

platform RedRadar RADAR
   side red
end_platform

platform BlueJet PLANE
   side blue
end_platform

end_time 60 sec
"""


def test_all_checks_pass():
    """契约与运行结果一致时所有检查通过。"""
    checks, evidence = evaluate(make_contract(), FILES, make_evt())
    assert all(c["ok"] for c in checks), checks
    assert evidence["detections"] == 1
    assert evidence["evt_present"] is True


def test_duration_short_fails():
    """工程时长小于契约要求时应失败。"""
    checks, _ = evaluate(make_contract(duration=120), FILES, make_evt())
    duration = next(c for c in checks if c["name"] == "仿真时长")
    assert duration["ok"] is False


def test_missing_evt_fails_expectations():
    """契约要求事件但缺少 evt 时应失败。"""
    checks, evidence = evaluate(make_contract(), FILES, None)
    assert evidence["evt_present"] is False
    assert any(not c["ok"] and c["name"].startswith("事件") for c in checks)


def test_missing_domain_marker_fails():
    """要求 air 域但没有 spatial_domain 或 air mover 时失败。"""
    files = FILES.replace("   spatial_domain air\n", "").replace(
        "   mover WSF_AIR_MOVER end_mover\n", ""
    )
    checks, _ = evaluate(make_contract(), files, make_evt())
    domain = next(c for c in checks if c["name"] == "平台域")
    assert domain["ok"] is False


def test_missing_sensor_keyword_fails():
    """要求雷达但工程里只有几何传感器时失败。"""
    files = FILES.replace("WSF_RADAR_SENSOR", "WSF_GEOMETRIC_SENSOR")
    checks, _ = evaluate(make_contract(), files, make_evt())
    sensor = next(c for c in checks if c["name"] == "装备:传感器")
    assert sensor["ok"] is False


def test_equipment_outside_glossary_skipped():
    """词表外的装备描述不做确定性判断。"""
    contract = make_contract()
    contract.platforms[0].sensors = ["神秘装备"]
    checks, _ = evaluate(contract, FILES, make_evt())
    assert all(c["name"] != "装备:传感器" for c in checks)


def test_jam_and_comm_expectations_are_counted():
    """干扰按尝试次数计，通信只算被对方真正收到的消息。"""
    contract = ScenarioContract.model_validate(
        {
            "summary": "蓝方干扰红方雷达并共享航迹",
            "expectations": [
                {"kind": "jam", "actor_side": "blue", "target_side": "red", "min_count": 2},
                {"kind": "comm", "actor_side": "blue", "min_count": 1},
            ],
        }
    )
    evt = EvtSummary()
    evt.platform_sides = {"jammer": "blue", "radar": "red", "p1": "blue", "p2": "blue"}
    evt.jammings = [
        {"time": 1.0, "jammer": "jammer", "victim": "radar", "js_db": 20.0, "range_km": 100.0},
        {"time": 2.0, "jammer": "jammer", "victim": "radar", "js_db": 21.0, "range_km": 99.0},
    ]
    evt.messages = [
        {"time": 1.0, "actor": "p1", "system": "datalink", "number": 1, "direction": "tx"},
        {"time": 1.1, "actor": "p2", "system": "datalink", "number": 1, "direction": "rx"},
        # 发出去没人收到的消息不算通联成功
        {"time": 2.0, "actor": "p1", "system": "datalink", "number": 2, "direction": "tx"},
    ]

    checks, evidence = evaluate(contract, "", evt)
    by_name = {check["name"]: check for check in checks}

    assert by_name["事件:jam"]["ok"] is True
    assert by_name["事件:comm"]["ok"] is True
    assert evidence["jammings"] == 2
    assert evidence["comm_delivery_ratio"] == 0.5


def test_detect_expectation_counts_unique_actor_target_pairs():
    contract = ScenarioContract.model_validate(
        {
            "summary": "探测计数不因多传感器重复放大",
            "expectations": [
                {"kind": "detect", "actor_side": "red", "target_side": "blue", "min_count": 2}
            ],
        }
    )
    evt = EvtSummary(
        platform_sides={"red_ew": "red", "blue_radar": "blue"},
        detections=[{"time": 0.0, "actor": "red_ew", "target": "blue_radar"}],
        sensor_detections=[
            {"time": 0.0, "actor": "red_ew", "target": "blue_radar", "sensor": "radar"},
            {"time": 0.0, "actor": "red_ew", "target": "blue_radar", "sensor": "esm"},
        ],
    )

    checks, evidence = evaluate(contract, "", evt)

    assert next(check for check in checks if check["name"] == "事件:detect")["ok"] is False
    assert evidence["detections"] == 1


def test_terminal_hits_and_indirect_flights_include_close_weapon_missed():
    """进入 5 m 近炸包线但 Pk 未抽中的 WEAPON_MISSED 计入末端到达，不伪造 hit。"""
    contract = ScenarioContract.model_validate({"summary": "反坦克导弹近炸包线"})
    evt = EvtSummary(
        platform_sides={"red_atgm": "red", "blue_cp": "blue"},
        fires=[{"time": 5.0, "actor": "red_atgm", "target": "blue_cp", "engagement": 1}],
        misses=[
            {
                "time": 21.205,
                "actor": "red_atgm",
                "target": "blue_cp",
                "result": "MISSED",
                "engagement": 1,
                "miss_distance_m": 0.00146,
            }
        ],
    )

    _, evidence = evaluate(contract, "", evt)

    assert evidence["hits"] == 0
    assert evidence["misses"] == 1
    assert evidence["terminal_hits"] == 1
    assert evidence["indirect_flights"] == [16.2]


def test_terminal_hits_excludes_far_weapon_missed():
    """远距离自毁（如 1 s 引信误判 MISS）不得计入 terminal_hits 与飞行时间。"""
    contract = ScenarioContract.model_validate({"summary": "反坦克导弹脱靶"})
    evt = EvtSummary(
        platform_sides={"red_atgm": "red", "blue_cp": "blue"},
        fires=[{"time": 5.0, "actor": "red_atgm", "target": "blue_cp", "engagement": 1}],
        misses=[
            {
                "time": 6.0,
                "actor": "red_atgm",
                "target": "blue_cp",
                "result": "MISSED",
                "engagement": 1,
                "miss_distance_m": 2800.0,
            }
        ],
    )

    _, evidence = evaluate(contract, "", evt)

    assert evidence["hits"] == 0
    assert evidence["misses"] == 1
    assert evidence["terminal_hits"] == 0
    assert evidence["indirect_flights"] == []


def test_p1_function_checks_exemptions():
    """#65 通信枢纽不触发链闭合；#66 无敌方雷达只验干扰挂载；#97 间瞄不混入直升机直瞄飞行时间。"""
    from afsim_lg.acceptance.function_checks import _chain_checks, _function_checks, _indirect_checks
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

    # #65
    l65 = Laydown(
        platforms=[
            PlatformSpec(name="red_spg", side="red", role="spg", domain="ground", count=4, equipment=["artillery"], route=[Waypoint(lat=33.8, lon=118.2)]),
            PlatformSpec(name="blue_cp", side="blue", role="command_post", domain="ground", equipment=["comm", "radar"], route=[Waypoint(lat=33.8, lon=118.44)]),
            PlatformSpec(name="blue_hub", side="blue", role="comm_hub", domain="ground", equipment=["comm"], route=[Waypoint(lat=33.8, lon=118.45)]),
        ]
    )
    assert _chain_checks(l65, {}, {}, "红方 4 辆自行榴弹炮向正东 22 公里外蓝方 1 个指挥所和 1 个通信枢纽实施间瞄炮击，仿真 360 秒") == []

    # #66
    l66 = Laydown(
        platforms=[
            PlatformSpec(name="red_mlrs", side="red", role="mlrs", domain="ground", count=2, equipment=["rocket"], route=[Waypoint(lat=34.0, lon=118.5)]),
            PlatformSpec(name="blue_ew", side="blue", role="ew_station", domain="ground", equipment=["esm", "jammer"], route=[Waypoint(lat=34.0, lon=118.95)]),
        ]
    )
    fchecks = _function_checks(
        l66,
        {"fires": 24, "hits": 1, "kills": 1, "jammings": 0, "indirect_flights": [70.0]},
        {},
        "红方 2 辆多管火箭炮对蓝方 1 个电子对抗站实施齐射打击，仿真 360 秒",
    )
    assert all(c["ok"] for c in fchecks), fchecks

    # #97
    l97 = Laydown(
        platforms=[
            PlatformSpec(name="red_heli", side="red", role="helicopter", domain="air", equipment=["eoir", "atgm"]),
            PlatformSpec(name="red_spg", side="red", role="spg", domain="ground", count=2, equipment=["artillery"]),
        ]
    )
    assert _indirect_checks(
        l97,
        {"indirect_flights": [2.4], "indirect_flights_by_actor": {"red_heli": [2.4]}},
    ) == []


def test_chain_checks_include_space_and_exempt_subsurface():
    """#91 卫星内置几何传感器计入链路闭合，#47 水下潜艇因地平线物理约束跳过 RF 链路闭合强判。"""
    from afsim_lg.acceptance.function_checks import _chain_checks
    from afsim_lg.laydown.render import resolve_routes
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

    sat_ld = Laydown(
        platforms=[
            PlatformSpec(name="red_sat", side="red", role="recon_satellite", domain="space", equipment=["comm"], route=[Waypoint(lat=32.0, lon=121.0)]),
            PlatformSpec(name="red_cp", side="red", role="command_post", domain="ground", equipment=["comm"], route=[Waypoint(lat=32.0, lon=121.0)]),
            PlatformSpec(name="blue_ddg", side="blue", role="destroyer", domain="surface", equipment=["radar"], route=[Waypoint(lat=32.0, lon=121.0)]),
        ]
    )
    checks_sat = _chain_checks(
        sat_ld,
        {"detections_by_actor": {"red_sat": 1}, "messages_by_actor": {"red_sat": 1}, "fires_by_actor": {}, "comm_delivery_ratio": 1.0},
        resolve_routes(sat_ld),
        "红方 1 颗遥感卫星携带通信终端过顶侦察，发现目标后向红方 1 个指挥所发送目标消息",
    )
    assert len(checks_sat) == 1
    assert checks_sat[0]["ok"] is True

    sub_ld = Laydown(
        platforms=[
            PlatformSpec(name="red_sub", side="red", role="submarine", domain="subsurface", equipment=["comm", "esm"], route=[Waypoint(lat=30.0, lon=121.0, alt_m=-90.0)]),
            PlatformSpec(name="blue_awacs", side="blue", role="awacs", domain="air", equipment=["radar", "comm"], route=[Waypoint(lat=30.5, lon=121.5, alt_m=10000.0)]),
        ]
    )
    checks_sub = _chain_checks(
        sub_ld,
        {"detections_by_actor": {}, "messages_by_actor": {}, "fires_by_actor": {}, "comm_delivery_ratio": 0.0},
        resolve_routes(sub_ld),
        "红方 1 艘潜艇配备数据链与 ESM 电子侦察设备潜航，蓝方 1 架预警机巡逻",
    )
    assert checks_sub == []


def test_residual_excludes_coop_patrol_movement_and_capability_consumed_clauses():
    """#76 护航(capability 近似已覆盖)、#99 外围机动、#100 协同巡逻不应误报行为残差。"""
    from afsim_lg.adapters.models.fake import FakeGateway
    from afsim_lg.laydown.capability import audit_residual, split_clauses
    from afsim_lg.laydown.parse import _prepare_behaviors
    from afsim_lg.laydown.schema import Laydown, PlatformSpec

    req99 = "红方 2 架翼龙-2无人机在 34.0 度北 118.0 度东巡逻，一旦发现目标就向红方 1 个地面雷达站发送告警消息，蓝方 2 辆步战车在正东 10 公里外机动，仿真 300 秒。"
    clauses99 = split_clauses(req99)
    assert not any("机动" in c.text and c.kind == "behavior" for c in clauses99)

    req100 = "红方 1 艘福建舰和 1 架空警-600在 23.0 度北 122.5 度东海域协同巡逻，空警-600一旦发现目标就向福建舰发送敌情消息，蓝方 2 架 F-35C 在正东 90 公里外飞临，仿真 300 秒。"
    clauses100 = split_clauses(req100)
    assert not any("协同巡逻" in c.text and c.kind == "behavior" for c in clauses100)

    # #76 护航已进入 capability.approximated，阶段 2 残差审计不再重复报失败
    from afsim_lg.laydown import behavior_compiler as bc

    req76 = "蓝方 1 架 E-3G 预警机在 30.4 度北 122.4 度东警戒，另有 2 架 F-35A 在前方 30 公里护航，红方 2 架歼-20从正西 80 公里外接近并优先打击蓝方预警机，仿真 300 秒。"
    l76 = Laydown(
        platforms=[
            PlatformSpec(name="blue_e3g", side="blue", role="awacs", domain="air", equipment=["radar", "comm"]),
            PlatformSpec(name="blue_f35", side="blue", role="fighter", domain="air", count=2, equipment=["radar", "aam"]),
            PlatformSpec(name="red_j20", side="red", role="fighter", domain="air", model="j20", count=2, equipment=["radar", "aam"]),
        ]
    )
    orig_gw = bc.get_gateway
    try:
        bc.get_gateway = lambda: FakeGateway(structured=[{"behaviors": []}, {"behaviors": []}, {"behaviors": []}])
        _, residual, err = _prepare_behaviors(req76, l76)
    finally:
        bc.get_gateway = orig_gw
    assert err == ""
    assert residual.unmapped == ()
    assert l76.unmapped_behaviors == []


def test_forward_same_side_offset_is_not_pushed_behind_enemy():
    """#81 同阵营前出 40 km + 敌方 90 km 时，avoid_formation_overlap 不得把前出舰推到敌方后方。"""
    from afsim_lg.domain.requirement import extract_requirement_spec
    from afsim_lg.laydown.pipeline import run_pipeline
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

    req = "红方 1 架空警-500在 26.2 度北 121.4 度东高空监视，红方 1 艘 052D 驱逐舰在其正东 40 公里处待命携带 4 枚防空导弹，蓝方 2 架战斗机从正东 90 公里外高速接近，红方实施 A 射 B 导协同交战，仿真 360 秒。"
    spec, _ = extract_requirement_spec(req)
    ld = Laydown(
        platforms=[
            PlatformSpec(name="red_awacs", side="red", role="awacs", domain="air", model="kj500", route=[Waypoint(lat=26.2, lon=121.4, alt_m=10000.0, speed_kts=300.0)]),
            PlatformSpec(name="red_destroyer", side="red", role="destroyer", domain="surface", model="type052d", equipment=["radar", "comm", "sam"], route=[Waypoint(lat=26.2, lon=121.4, alt_m=0.0, speed_kts=20.0)]),
            PlatformSpec(name="blue_fighter", side="blue", role="fighter", domain="air", count=2, equipment=["radar", "aam"], route=[Waypoint(lat=26.2, lon=121.4, alt_m=8000.0, speed_kts=500.0)]),
        ]
    )
    run_pipeline(ld, spec)
    ddg = next(p for p in ld.platforms if p.name == "red_destroyer")
    assert ddg.relative is not None
    assert ddg.relative.anchor == "red_awacs"
    assert abs(ddg.relative.distance_km - 40.0) <= 2.0


def test_sanitize_payload_drops_zero_distance_relative():
    """#100 7B 误填 distance_km=0 的相对位移应在入口被清洗，但直接 schema 校验仍拒绝 0。"""
    import pytest
    from pydantic import ValidationError

    from afsim_lg.laydown.parse import _sanitize_payload
    from afsim_lg.laydown.schema import Laydown

    with pytest.raises(ValidationError):
        Laydown.model_validate(
            {
                "scenario": "zero dist",
                "platforms": [
                    {
                        "name": "red_carrier",
                        "side": "red",
                        "domain": "surface",
                        "role": "carrier",
                        "route": [{"lat": 23.0, "lon": 122.5, "alt_m": 0}],
                    },
                    {
                        "name": "red_awacs",
                        "side": "red",
                        "domain": "air",
                        "role": "awacs",
                        "relative": {"anchor": "red_carrier", "bearing_deg": 0, "distance_km": 0},
                        "route": [{"lat": 23.0, "lon": 122.5, "alt_m": 9000}],
                    },
                ],
            }
        )

    cleaned = _sanitize_payload(
        {
            "scenario": "coop patrol",
            "platforms": [
                {
                    "name": "red_carrier",
                    "side": "red",
                    "domain": "surface",
                    "role": "carrier",
                    "route": [{"lat": 23.0, "lon": 122.5, "alt_m": 0}],
                },
                {
                    "name": "red_awacs",
                    "side": "red",
                    "domain": "air",
                    "role": "awacs",
                    "relative": {"anchor": "red_carrier", "bearing_deg": 0, "distance_km": 0},
                    "route": [{"lat": 23.0, "lon": 122.5, "alt_m": 9000}],
                },
                {
                    "name": "blue_fighter",
                    "side": "blue",
                    "domain": "air",
                    "role": "fighter",
                    "relative": {"anchor": "red_carrier", "bearing_deg": 360, "distance_km": 90},
                    "route": [{"lat": 23.0, "lon": 122.5, "alt_m": 8000}],
                },
            ],
        }
    )
    validated = Laydown.model_validate(cleaned)
    assert validated.platforms[1].relative is None
    assert validated.platforms[2].relative is not None
    assert validated.platforms[2].relative.distance_km == 90.0
    assert validated.platforms[2].relative.bearing_deg == 0.0


def test_detect_jam_fire_compilation_and_checks():
    """#075 detect_jam_fire 确定性编译屏蔽静态干扰并强制 探测→干扰→发射 顺序验收。"""
    from afsim_lg.acceptance.checks import evaluate_behaviors
    from afsim_lg.laydown.behavior_compiler import (
        _fallback_payload,
        apply_behavior_payload,
        behavior_controls,
        compile_behaviors,
    )
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

    req = "红方 1 架电子战飞机在 28.8 度北 120.5 度东巡逻，蓝方 2 架战斗机从正东 55 公里外接近，红方先探测目标，再实施电子干扰，随后发射空空导弹，仿真 300 秒。"
    ld = Laydown(
        platforms=[
            PlatformSpec(
                name="red_ew",
                side="red",
                role="ew_aircraft",
                domain="air",
                equipment=["radar", "jammer", "comm", "aam"],
                route=[Waypoint(lat=28.8, lon=120.5, alt_m=9000.0, speed_kts=300.0)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                role="fighter",
                domain="air",
                count=2,
                equipment=["radar", "aam"],
                route=[Waypoint(lat=28.8, lon=121.0, alt_m=8000.0, speed_kts=420.0)],
            ),
        ]
    )
    payload = _fallback_payload(req, ld)
    assert payload is not None
    assert [r.macro_key for r in payload.behaviors] == ["detect_jam_fire"]
    apply_behavior_payload(ld, payload, req)
    controls = behavior_controls(ld)
    assert controls.skip_shooter == {"red_ew"}
    assert controls.skip_static_jammer == {"red_ew"}
    compiled = compile_behaviors(ld)
    assert compiled.errors == []
    assert "StartJamming(" in compiled.fragment
    assert "jam_time = TIME_NOW;" in compiled.fragment
    assert "jamming_started && TIME_NOW >= jam_time + 2.0" in compiled.fragment
    assert "wpn.Fire(trk)" in compiled.fragment

    evt_ok = EvtSummary(
        detections=[{"time": 2.0, "actor": "red_ew", "target": "blue_fighter_1"}],
        jammings=[{"time": 2.0, "jammer": "red_ew", "victim": "blue_fighter_1"}],
        fires=[{"time": 4.0, "actor": "red_ew", "target": "blue_fighter_1"}],
    )
    checks_ok = evaluate_behaviors(ld, evt_ok, "")
    assert all(c["ok"] for c in checks_ok), checks_ok

    evt_bad = EvtSummary(
        detections=[{"time": 5.0, "actor": "red_ew", "target": "blue_fighter_1"}],
        jammings=[{"time": 2.0, "jammer": "red_ew", "victim": "blue_fighter_1"}],
        fires=[{"time": 6.0, "actor": "red_ew", "target": "blue_fighter_1"}],
    )
    checks_bad = evaluate_behaviors(ld, evt_bad, "")
    assert any(c["name"] == "行为时序" and not c["ok"] for c in checks_bad)

    from afsim_lg.adapters.models.fake import FakeGateway
    from afsim_lg.laydown.behavior_compiler import _payload_problem, parse_behaviors
    from afsim_lg.domain.tactics import BehaviorRule, BehaviorSpecPayload, Selector, TriggerSpec

    bad_payload = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="bad_djf",
                source_quote="先探测目标，再实施电子干扰，随后发射空空导弹",
                actor=Selector(kind="side", side="red"),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(type="on_time", time_sec=300.0),
                macro_key="detect_jam_fire",
                resolution="approximated",
            )
        ]
    )
    assert _payload_problem(bad_payload, req, ld) is not None
    bad_raw = bad_payload.model_dump()
    parsed, err = parse_behaviors(
        req, ld, gateway=FakeGateway(structured=[bad_raw, bad_raw, bad_raw])
    )
    assert err == ""
    assert parsed is not None
    assert parsed.behaviors[0].trigger.type == "on_detect"
    assert parsed.behaviors[0].resolution == "exact"


def test_per_unit_salvo_compilation_and_checks():
    """#085 per_unit_salvo 应按实例分别限制发射枚数并验收每架定量齐射。"""
    from afsim_lg.acceptance.checks import evaluate_behaviors
    from afsim_lg.laydown.behavior_compiler import (
        _fallback_payload,
        apply_behavior_payload,
        compile_behaviors,
    )
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

    req = "红方 2 架 J-20A 各携带 2 枚空空导弹在 30.2 度北 120.6 度东巡逻，蓝方 2 架 F-35A 在正东 50 公里外接近，每架红方战斗机发现目标后各发射一枚导弹，仿真 240 秒。"
    ld = Laydown(
        platforms=[
            PlatformSpec(
                name="red_j20",
                side="red",
                role="fighter",
                model="j20",
                domain="air",
                count=2,
                weapon_quantity=2,
                equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=30.2, lon=120.6, alt_m=9000.0, speed_kts=420.0)],
            ),
            PlatformSpec(
                name="blue_f35",
                side="blue",
                role="fighter",
                domain="air",
                count=2,
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.2, lon=121.1, alt_m=8000.0, speed_kts=420.0)],
            ),
        ]
    )
    payload = _fallback_payload(req, ld)
    assert payload is not None
    assert [r.macro_key for r in payload.behaviors] == ["per_unit_salvo"]
    apply_behavior_payload(ld, payload, req)
    compiled = compile_behaviors(ld)
    assert compiled.errors == []
    assert "edit platform red_j20_1" in compiled.fragment
    assert "edit platform red_j20_2" in compiled.fragment
    assert compiled.fragment.count("shots_1 < 1") >= 4

    evt_ok = EvtSummary(
        detections=[
            {"time": 10.0, "actor": "red_j20_1", "target": "blue_f35_1"},
            {"time": 12.0, "actor": "red_j20_2", "target": "blue_f35_2"},
        ],
        fires=[
            {"time": 15.0, "actor": "red_j20_1", "target": "blue_f35_1"},
            {"time": 16.0, "actor": "red_j20_2", "target": "blue_f35_2"},
        ],
    )
    checks_ok = evaluate_behaviors(ld, evt_ok, "")
    assert all(c["ok"] for c in checks_ok), checks_ok

    evt_bad = EvtSummary(
        detections=[
            {"time": 10.0, "actor": "red_j20_1", "target": "blue_f35_1"},
            {"time": 12.0, "actor": "red_j20_2", "target": "blue_f35_2"},
        ],
        fires=[
            {"time": 15.0, "actor": "red_j20_1", "target": "blue_f35_1"},
            {"time": 18.0, "actor": "red_j20_1", "target": "blue_f35_1"},
            {"time": 16.0, "actor": "red_j20_2", "target": "blue_f35_2"},
        ],
    )
    checks_bad = evaluate_behaviors(ld, evt_bad, "")
    assert any(c["name"] == "行为齐射" and not c["ok"] for c in checks_bad)


def test_floatgrid_terrain_generation_and_masking_check(tmp_path):
    """验证低空突防触发 FloatGrid 地形块生成、地面雷达地形遮蔽及验收闭环。"""
    from afsim_lg.acceptance.checks import evaluate_behaviors
    from afsim_lg.domain.tactics import ActionSpec, BehaviorRule, Selector, TriggerSpec
    from afsim_lg.laydown.render import render
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
    from afsim_lg.laydown.terrain import (
        needs_low_alt_terrain,
        plan_terrain_spec,
        terrain_block_lines,
        write_terrain_files,
    )

    ld = Laydown(
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_b2",
                side="red",
                domain="air",
                count=1,
                equipment=["esm"],
                altitude_profile="low",
                route=[
                    Waypoint(lat=30.0, lon=121.0, alt_m=200.0, speed_kts=450.0),
                    Waypoint(lat=30.0, lon=121.6, alt_m=200.0, speed_kts=450.0),
                ],
            ),
            PlatformSpec(
                name="blue_sam",
                side="blue",
                domain="ground",
                count=1,
                equipment=["radar", "sam"],
                route=[Waypoint(lat=30.0, lon=121.6, alt_m=0.0, speed_kts=0.0)],
            ),
        ],
        behaviors=[
            BehaviorRule(
                id="low_alt_1",
                source_quote="红方战机低空突防蓝方防空雷达",
                actor=Selector(kind="group", platform_name="red_b2"),
                trigger=TriggerSpec(type="on_start"),
                actions=[ActionSpec(op="set_altitude_profile", profile="low")],
                macro_key="low_alt_penetration",
            )
        ],
    )

    assert needs_low_alt_terrain(ld) is True
    spec = plan_terrain_spec(ld)
    assert spec is not None and spec["tiles"]
    block_text = "\n".join(terrain_block_lines(spec))
    assert "float_grid terrain_fg" in block_text

    written = write_terrain_files(spec, tmp_path)
    assert len(written) == len(spec["tiles"]) * 2
    hdr_files = [p for p in written if p.suffix == ".hdr"]
    flt_files = [p for p in written if p.suffix == ".flt"]
    assert hdr_files and flt_files
    for hdr in hdr_files:
        raw = hdr.read_bytes()
        assert b"\n" in raw and b"\r\n" not in raw
    for flt in flt_files:
        assert flt.stat().st_size == 11 * 11 * 4

    files = render(ld)
    joined = "\n".join(files.values())
    assert "float_grid terrain_fg" in joined
    assert "check_terrain_masking true" in joined

    checks_zero = evaluate_behaviors(ld, EvtSummary(terrain_masked_attempts=0), joined)
    mask_zero = [c for c in checks_zero if c["name"] == "地形遮蔽"]
    assert len(mask_zero) == 1 and mask_zero[0]["ok"] is False

    checks_ok = evaluate_behaviors(ld, EvtSummary(terrain_masked_attempts=5), joined)
    mask_ok = [c for c in checks_ok if c["name"] == "地形遮蔽"]
    assert len(mask_ok) == 1 and mask_ok[0]["ok"] is True


def test_escort_guard_compilation_and_check():
    """验证 escort_guard 受控宏提取、编译与护航轨迹验收。"""
    from afsim_lg.acceptance.checks import evaluate_behaviors
    from afsim_lg.laydown.behavior_compiler import (
        _fallback_payload,
        _telemetry_instances,
        apply_behavior_payload,
        compile_behaviors,
    )
    from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

    prompt = "红方两架歼-20为红方预警机全程护航并拦截靠近的蓝方战机，仿真300秒"
    ld = Laydown(
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_j20",
                side="red",
                role="fighter",
                model="j20",
                domain="air",
                count=2,
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.0, lon=121.0, alt_m=8000.0, speed_kts=450.0)],
            ),
            PlatformSpec(
                name="red_awacs",
                side="red",
                role="awacs",
                model="kj500",
                domain="air",
                count=1,
                equipment=["radar"],
                route=[
                    Waypoint(lat=30.0, lon=121.02, alt_m=7000.0, speed_kts=320.0),
                    Waypoint(lat=30.3, lon=121.02, alt_m=7000.0, speed_kts=320.0),
                ],
            ),
            PlatformSpec(
                name="blue_f35",
                side="blue",
                role="fighter",
                model="f35",
                domain="air",
                count=1,
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.5, lon=121.2, alt_m=8000.0, speed_kts=450.0)],
            ),
        ],
    )

    payload = _fallback_payload(prompt, ld)
    assert payload is not None
    escort_rules = [r for r in payload.behaviors if r.macro_key == "escort_guard"]
    assert len(escort_rules) == 1
    assert any(
        a.op == "maneuver_escort"
        and a.protect is not None
        and a.protect.platform_name == "red_awacs"
        for a in escort_rules[0].actions
    )

    apply_behavior_payload(ld, payload, prompt)
    compiled = compile_behaviors(ld)
    assert compiled.errors == []
    assert "GoToLocation" in compiled.fragment
    assert "edit platform red_j20_1" in compiled.fragment
    assert "red_awacs" in _telemetry_instances(escort_rules[0], ld)

    ok_samples = {
        "red_awacs": [
            {"time": 10.0, "lat": 30.0, "lon": 121.02, "alt_m": 7000.0, "speed": 165.0, "heading": 0.0},
            {"time": 120.0, "lat": 30.15, "lon": 121.02, "alt_m": 7000.0, "speed": 165.0, "heading": 0.0},
        ],
        "red_j20_1": [
            {"time": 10.0, "lat": 30.01, "lon": 121.0, "alt_m": 8000.0, "speed": 230.0, "heading": 0.0},
            {"time": 120.0, "lat": 30.16, "lon": 121.0, "alt_m": 8000.0, "speed": 230.0, "heading": 0.0},
        ],
        "red_j20_2": [
            {"time": 10.0, "lat": 29.99, "lon": 121.04, "alt_m": 8000.0, "speed": 230.0, "heading": 0.0},
            {"time": 120.0, "lat": 30.14, "lon": 121.04, "alt_m": 8000.0, "speed": 230.0, "heading": 0.0},
        ],
    }
    checks_ok = evaluate_behaviors(ld, EvtSummary(), "", air_samples=ok_samples)
    guard_ok = [c for c in checks_ok if c["name"] == "行为护航"]
    assert len(guard_ok) == 1 and guard_ok[0]["ok"] is True, checks_ok

    drifted_samples = {
        **ok_samples,
        "red_j20_1": [
            {"time": 10.0, "lat": 30.01, "lon": 121.0, "alt_m": 8000.0, "speed": 230.0, "heading": 0.0},
            {"time": 120.0, "lat": 32.5, "lon": 121.0, "alt_m": 8000.0, "speed": 230.0, "heading": 0.0},
        ],
    }
    checks_bad = evaluate_behaviors(ld, EvtSummary(), "", air_samples=drifted_samples)
    guard_bad = [c for c in checks_bad if c["name"] == "行为护航"]
    assert len(guard_bad) == 1 and guard_bad[0]["ok"] is False, checks_bad
