"""evt 解析测试：时间格式、续行、阵营与交战事件。"""

from pathlib import Path

from afsim_lg.afsim.evt import parse_evt, time_to_seconds

BS = chr(92)
FIXTURE = "\n".join(
    [
        f"0.00000 PLATFORM_ADDED RedRadar Type: SAM Side: red {BS}",
        " LLA: 40:00:00.00n 116:00:00.00e 0 m",
        "0.00000 PLATFORM_ADDED BlueJet Type: AIR Side: blue",
        f"00:02:10.0 SENSOR_TRACK_INITIATED RedRadar BlueJet Sensor: radar {BS}",
        " TrackId: RedRadar.1 Quality: 0.9",
        f"300.00000 WEAPON_FIRED RedRadar BlueJet Missile_1 Engagement: 1 {BS}",
        " Launch: LLA: 40:00:00.00n 116:00:00.00e 0 m",
        f"381.70000 WEAPON_HIT RedRadar BlueJet Missile_1 Engagement: 1 {BS}",
        " Pk: 0.5 Result: KILLED",
    ]
)


def test_time_to_seconds():
    """两种时间戳写法都应得到相同的秒数语义。"""
    assert time_to_seconds("381.7") == 381.7
    assert time_to_seconds("00:02:10.0") == 130.0
    assert time_to_seconds("01:00:00") == 3600.0


def test_parse_evt(tmp_path: Path):
    """续行合并后应正确识别阵营、探测、发射与毁伤。"""
    path = tmp_path / "events.evt"
    path.write_text(FIXTURE, encoding="utf-8")
    summary = parse_evt(path)

    assert summary.platform_sides == {"RedRadar": "red", "BlueJet": "blue"}
    assert len(summary.detections) == 1
    assert summary.detections[0]["actor"] == "RedRadar"
    assert summary.detections[0]["target"] == "BlueJet"
    assert summary.detections[0]["sensor"] == "radar"
    assert summary.fires[0]["weapon"] == "Missile_1"
    assert summary.hits[0]["result"] == "KILLED"
    assert summary.kills == [{"time": 381.7, "victim": "BlueJet", "killer": "RedRadar"}]
    assert summary.last_time_sec == 381.7
    assert summary.counts["WEAPON_FIRED"] == 1


def test_detection_dedup_keeps_distinct_sensors(tmp_path: Path):
    path = tmp_path / "events.evt"
    path.write_text(
        "\n".join(
            [
                "0.0 SENSOR_TRACK_INITIATED red_ew blue_radar Sensor: radar TrackId: red_ew.1",
                "0.0 SENSOR_TRACK_INITIATED red_ew blue_radar Sensor: esm TrackId: red_ew.2",
                "1.0 SENSOR_TRACK_INITIATED red_ew blue_radar Sensor: esm TrackId: red_ew.2",
            ]
        ),
        encoding="utf-8",
    )

    summary = parse_evt(path)

    assert [(row["target"], row["sensor"]) for row in summary.detections] == [
        ("blue_radar", "radar")
    ]
    assert [(row["target"], row["sensor"]) for row in summary.sensor_detections] == [
        ("blue_radar", "radar"),
        ("blue_radar", "esm"),
    ]
    assert summary.to_dict()["sensor_detections"] == summary.sensor_detections


def test_parses_jamming_message_and_detection_metrics():
    """干扰、通信、检测尝试三类事件要能取出可验收的指标。"""
    text = "\n".join(
        [
            f"1.5 JAMMING_ATTEMPT jammer radar-1 Xmtr: jammer BeamNumber: 1 {BS}",
            " Xmtr->Rcvr: Range: 133.665 km (72.1736 nm) Brg: 270.45 deg {BS}",
            " Noise_J/N: 19.7709 dB",
            f"2.0 MESSAGE_TRANSMITTED p1 System: datalink Number: 35 {BS}",
            " Type: WSF_TRACK_MESSAGE",
            f"2.1 MESSAGE_RECEIVED p2 System: datalink Number: 35 {BS}",
            " Type: WSF_TRACK_MESSAGE",
            f"3.0 SENSOR_DETECTION_ATTEMPT radar-1 target-1 Sensor: search {BS}",
            " Xmtr/Rcvr->Tgt: Range: 18.7297 km (10.1133 nm) Brg: 360 deg {BS}",
            " S/N: 40.7632 dB S/(N+C+J): -27.11 dB {BS}",
            " Pd: 1 RequiredPd: 0.117702 Detected: 1",
        ]
    ).replace("{BS}", BS)
    path = Path(__file__).parent / "_tmp_metric.evt"
    path.write_text(text, encoding="utf-8")
    try:
        summary = parse_evt(path)
    finally:
        path.unlink()

    assert summary.jammings[0]["jammer"] == "jammer"
    assert summary.jammings[0]["js_db"] == 19.7709
    assert summary.jammings[0]["range_km"] == 133.665

    assert [m["direction"] for m in summary.messages] == ["tx", "rx"]
    assert summary.messages[0]["number"] == 35
    assert summary.messages[0]["system"] == "datalink"

    attempt = summary.detect_attempts[0]
    assert attempt["range_km"] == 18.7297
    assert attempt["snr_db"] == 40.7632
    # S/(N+C+J) 是干扰是否生效的唯一依据，必须单独取出
    assert attempt["snr_j_db"] == -27.11
    assert attempt["detected"] is True


def test_space_detection_window_and_receiver_lla():
    """卫星的探测尝试要能区分“尝试”和“探测到”，并取出接收机真实位置。"""
    text = "\n".join(
        [
            f"0.00000 SENSOR_DETECTION_ATTEMPT sat target Sensor: geo {BS}",
            f" Rcvr: Type: WSF_GEOMETRIC_SENSOR LLA: 34:00:00.00n 119:00:00.00e 561000.00 m {BS}",
            f" Rcvr->Tgt: Range: 561.0 km Brg: 180 deg El: -90 deg {BS}",
            " Pd: 1 RequiredPd: 0.7 Detected: 1",
            f"10.00000 SENSOR_DETECTION_ATTEMPT sat target Sensor: geo {BS}",
            f" Rcvr: Type: WSF_GEOMETRIC_SENSOR LLA: 34:05:00.00n 119:00:00.00e 561200.00 m {BS}",
            f" Rcvr->Tgt: Range: 700.0 km Brg: 180 deg El: -53 deg {BS}",
            " Detected: 1",
            f"20.00000 SENSOR_DETECTION_ATTEMPT sat target Sensor: geo {BS}",
            f" Rcvr: Type: WSF_GEOMETRIC_SENSOR LLA: 34:10:00.00n 119:00:00.00e 561400.00 m {BS}",
            f" Rcvr->Tgt: Range: 2100.0 km Brg: 180 deg El: -15 deg {BS}",
            " Rcvr_Range_Limits_Exceeded Detected: 0",
        ]
    )
    path = Path(__file__).parent / "_tmp_space.evt"
    path.write_text(text, encoding="utf-8")
    try:
        summary = parse_evt(path)
    finally:
        path.unlink()

    assert summary.detected_attempts == 2
    assert summary.first_detected_sec == 0.0
    assert summary.last_detected_sec == 10.0
    assert summary.attempts_by_actor["sat"] == 3
    # 几何传感器的距离写法只有 Rcvr->Tgt，也要能取到
    assert summary.detect_attempts[0]["range_km"] == 561.0
    lla = summary.receiver_lla
    assert lla["actor"] == "sat"
    assert abs(lla["lat"] - 34.0) < 1e-6
    assert abs(lla["lon"] - 119.0) < 1e-6
    assert lla["alt_m"] == 561000.0


def test_parse_orbit_states_reads_telemetry_lines():
    """卫星遥测按平台分组、按时间排序，并且能被抽稀到上限以内。"""
    from afsim_lg.afsim.evt import MAX_ORBIT_SAMPLES, parse_orbit_states

    text = (
        "Something else\n"
        "ORBIT_STATE red_sat 60 30.5 120.25 501.2\n"
        "ORBIT_STATE red_sat 0 30 120 500\n"
        "ORBIT_STATE blue_sat 0 -0.5 -110.25 35786.7\n"
    )
    states = parse_orbit_states(text)
    assert set(states) == {"red_sat", "blue_sat"}
    assert [sample["time"] for sample in states["red_sat"]] == [0.0, 60.0]
    assert states["red_sat"][0]["alt_km"] == 500.0
    assert states["blue_sat"][0]["lon"] == -110.25

    many = "".join(
        f"ORBIT_STATE sat {index} 1 1 500\n" for index in range(MAX_ORBIT_SAMPLES * 2)
    )
    thinned = parse_orbit_states(many)["sat"]
    assert len(thinned) == MAX_ORBIT_SAMPLES
    assert thinned[0]["time"] == 0.0
    assert thinned[-1]["time"] == float(MAX_ORBIT_SAMPLES * 2 - 1)


def test_parse_weapon_missed_records_miss_distance_without_counting_hit_or_kill(tmp_path: Path):
    """WEAPON_MISSED 应取出脱靶量与交战号，但不计入 hits 或 kills。"""
    text = "\n".join(
        [
            f"5.00000 WEAPON_FIRED red_atgm blue_command_post red_atgm_atgm_1 Engagement: 1 Start_Time: 5.00000 {BS}",
            " Launch: LLA: 34:00:00.00n 119:00:00.00e 0 m",
            f"21.20500 WEAPON_MISSED red_atgm blue_command_post red_atgm_atgm_1 Engagement: 1 Start_Time: 5.00000 {BS}",
            " Miss_Distance: 0.00146148 m Pk: 0.8 Pk_Drawn: 0.963663 Result: MISSED",
        ]
    )
    path = tmp_path / "events.evt"
    path.write_text(text, encoding="utf-8")

    summary = parse_evt(path)

    assert summary.counts["WEAPON_MISSED"] == 1
    assert summary.hits == []
    assert summary.kills == []
    assert summary.misses == [
        {
            "time": 21.205,
            "actor": "red_atgm",
            "target": "blue_command_post",
            "result": "MISSED",
            "engagement": 1,
            "miss_distance_m": 0.00146148,
        }
    ]
    assert summary.to_dict()["misses"] == summary.misses
