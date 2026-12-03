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
