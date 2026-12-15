"""F6：事件解析复用与单行事件格式的回归测试。

覆盖三件事：
1. 渲染出的 `event_output` 带单行格式开关（只影响 I/O，不影响仿真结果）；
2. 单行与续行两种 evt 写法解析结果完全一致，证据不丢；
3. 同一 evt 的重复解析命中缓存且互不污染，文件被重写后自动失效。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from afsim_lg.afsim.evt import (
    clear_evt_cache,
    parse_evt,
    read_records,
)
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "golden" / "fixtures"
BS = chr(92)

# 同一组事件：`multi` 用反斜杠续行，`single` 一行一条，二者应等价
MULTI = "\n".join(
    [
        f"0.00000 PLATFORM_ADDED red_radar Type: RED_RADAR Side: red {BS}",
        " LLA: 34:00:00.00n 119:00:00.00e 0 m",
        "0.00000 PLATFORM_ADDED blue_jet Type: BLUE_AIR Side: blue",
        f"1.00000 SENSOR_DETECTION_ATTEMPT red_radar blue_jet Sensor: radar {BS}",
        f" Xmtr/Rcvr->Tgt: Range: 88.5 km (47.8 nm) Brg: 90 deg {BS}",
        f" Rcvr: Type: WSF_RADAR_SENSOR LLA: 34:00:00.00n 119:00:00.00e 0 m {BS}",
        " S/N: 22.5 dB S/(N+C+J): 12.5 dB Pd: 0.9 Detected: 1",
        f"1.10000 SENSOR_TRACK_INITIATED red_radar blue_jet Sensor: radar {BS}",
        " TrackId: red_radar.1",
        f"4.00000 MESSAGE_TRANSMITTED red_radar System: datalink Number: 7 {BS}",
        " Type: WSF_TRACK_MESSAGE",
        f"4.10000 MESSAGE_RECEIVED red_cmd System: datalink Number: 7 {BS}",
        " Type: WSF_TRACK_MESSAGE",
        f"9.00000 WEAPON_FIRED red_radar blue_jet Missile_1 Engagement: 3 {BS}",
        " Launch: LLA: 34:00:00.00n 119:00:00.00e 0 m",
    ]
)
SINGLE = "\n".join(
    [
        "0.00000 PLATFORM_ADDED red_radar Type: RED_RADAR Side: red LLA: 34:00:00.00n 119:00:00.00e 0 m",
        "0.00000 PLATFORM_ADDED blue_jet Type: BLUE_AIR Side: blue",
        "1.00000 SENSOR_DETECTION_ATTEMPT red_radar blue_jet Sensor: radar "
        "Xmtr/Rcvr->Tgt: Range: 88.5 km (47.8 nm) Brg: 90 deg "
        "Rcvr: Type: WSF_RADAR_SENSOR LLA: 34:00:00.00n 119:00:00.00e 0 m "
        "S/N: 22.5 dB S/(N+C+J): 12.5 dB Pd: 0.9 Detected: 1",
        "1.10000 SENSOR_TRACK_INITIATED red_radar blue_jet Sensor: radar TrackId: red_radar.1",
        "4.00000 MESSAGE_TRANSMITTED red_radar System: datalink Number: 7 "
        "Type: WSF_TRACK_MESSAGE",
        "4.10000 MESSAGE_RECEIVED red_cmd System: datalink Number: 7 "
        "Type: WSF_TRACK_MESSAGE",
        "9.00000 WEAPON_FIRED red_radar blue_jet Missile_1 Engagement: 3 "
        "Launch: LLA: 34:00:00.00n 119:00:00.00e 0 m",
    ]
)


@pytest.fixture(autouse=True)
def _clean_cache():
    clear_evt_cache()
    yield
    clear_evt_cache()


def test_render_declares_single_line_event_output():
    """渲染出的 main.txt 必须带单行开关，否则长时长场景的 evt 会重新膨胀。"""
    case = json.loads((ROOT / "tests" / "golden" / "cases.json").read_text(encoding="utf-8"))
    laydown_case = next(item for item in case if item["route"] == "laydown")
    laydown = Laydown.model_validate_json(
        (FIXTURES / f"{laydown_case['name']}.json").read_text(encoding="utf-8")
    )

    main_text = render(laydown)["main.txt"]

    assert "print_single_line_per_event true" in main_text
    assert "file output/events.evt" in main_text


def test_single_line_and_continued_records_are_equivalent(tmp_path: Path):
    """单行格式不改变任何证据：计数、探测、通信、发射逐项一致。"""
    multi_path = tmp_path / "multi.evt"
    single_path = tmp_path / "single.evt"
    multi_path.write_text(MULTI, encoding="utf-8")
    single_path.write_text(SINGLE, encoding="utf-8")

    multi = parse_evt(multi_path)
    single = parse_evt(single_path)

    assert (multi.counts, single.counts) == (single.counts, multi.counts)
    assert multi.detections == single.detections
    assert multi.detect_attempts == single.detect_attempts
    assert multi.messages == single.messages
    assert multi.fires == single.fires
    assert multi.platform_sides == single.platform_sides
    assert multi.detected_attempts == single.detected_attempts == 1
    assert multi.receiver_lla == single.receiver_lla
    assert multi.parse_errors == single.parse_errors == 0


def test_read_records_merges_continuations_and_stops_at_blank_line():
    """续行合并成一条记录；空行终止记录；末尾残留缓冲也会落盘。"""
    text = "\n".join(
        [
            f"1.0 WEAPON_FIRED a b w1 {BS}",
            f" Launch: LLA: 1:2:3.0n 4:5:6.0e 0 m {BS}",
            " Pk: 0.7",
            "",
            "2.0 PLATFORM_ADDED c Type: T Side: red",
            "",
            "3.0 PLATFORM_BROKEN d",
        ]
    )

    records, errors = read_records(text)

    assert errors == 0
    assert records[0] == "1.0 WEAPON_FIRED a b w1 Launch: LLA: 1:2:3.0n 4:5:6.0e 0 m Pk: 0.7"
    assert records[1] == "2.0 PLATFORM_ADDED c Type: T Side: red"
    assert records[2] == "3.0 PLATFORM_BROKEN d"


def test_weapon_and_actor_fields_survive_token_truncation(tmp_path: Path):
    """截断切分后仍能取到主体、对象与武器名（第四段起是余下字段）。"""
    path = tmp_path / "fired.evt"
    path.write_text(
        f"9.0 WEAPON_FIRED red_radar blue_jet Missile_1 Engagement: 3 Start_Time: 9.0 {BS}\n"
        " Launch: LLA: 34:00:00.00n 119:00:00.00e 0 m",
        encoding="utf-8",
    )

    summary = parse_evt(path)

    assert summary.fires[0]["actor"] == "red_radar"
    assert summary.fires[0]["target"] == "blue_jet"
    assert summary.fires[0]["weapon"] == "Missile_1"
    assert summary.fires[0]["engagement"] == 3


def test_repeated_parse_reuses_cache_and_returns_independent_copies(tmp_path: Path):
    """第二次解析命中缓存，但返回的是副本：改动不会串到下一次。"""
    path = tmp_path / "events.evt"
    path.write_text(SINGLE, encoding="utf-8")

    first = parse_evt(path)
    first.detections.append({"actor": "污染", "target": "缓存"})
    first.counts["DIRTY"] += 1

    second = parse_evt(path)

    assert second is not first
    assert len(second.detections) == 1
    assert "DIRTY" not in second.counts


def test_cache_invalidates_when_file_rewritten(tmp_path: Path):
    """文件被重写（大小或 mtime 变化）后必须重新解析，不能返回旧结果。"""
    path = tmp_path / "events.evt"
    path.write_text("0.0 PLATFORM_ADDED a Type: T Side: red\n", encoding="utf-8")
    assert parse_evt(path).platform_sides == {"a": "red"}

    path.write_text(
        "0.0 PLATFORM_ADDED a Type: T Side: red\n0.0 PLATFORM_ADDED b Type: T Side: blue\n",
        encoding="utf-8",
    )
    assert parse_evt(path).platform_sides == {"a": "red", "b": "blue"}


def test_missing_file_is_not_cached(tmp_path: Path):
    """不可读路径不写缓存：文件稍后补上时仍是重新解析，不会命中空结果。"""
    missing = tmp_path / "nope.evt"

    with pytest.raises(OSError):
        parse_evt(missing)

    missing.write_text("0.0 PLATFORM_ADDED a Type: T Side: red\n", encoding="utf-8")

    assert parse_evt(missing).platform_sides == {"a": "red"}