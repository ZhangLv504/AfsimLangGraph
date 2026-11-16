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
    assert summary.fires[0]["weapon"] == "Missile_1"
    assert summary.hits[0]["result"] == "KILLED"
    assert summary.kills == [{"time": 381.7, "victim": "BlueJet", "killer": "RedRadar"}]
    assert summary.last_time_sec == 381.7
    assert summary.counts["WEAPON_FIRED"] == 1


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
