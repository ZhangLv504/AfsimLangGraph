"""阶段47-R9-IADS-P3 P0 探针：目标航路参数化、单营多目标与双营协同。

纯探针脚本：只在 ``workspace/experiments/r9_iads_multi_probe/`` 下生成 AFSIM
输入并调用真实 ``mission.exe``，不修改 ``afsim_lg/`` 生产代码与
``afsim2.9en/`` 官方 demo。平台类型块直接复用生产 ``build_ir/iads.py`` 的
单链模板函数（只读导入），实例拓扑由本脚本按探针需要拼装。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.catalog import build as build_component
from afsim_lg.config import get_settings
from afsim_lg.laydown.build_ir.common import to_dms
from afsim_lg.laydown.build_ir.iads import (
    _acq_radar_block,
    _ew_radar_block,
    _iads_cmdr_block,
    _sam_battalion_block,
    _sam_launcher_block,
    _ttr_block,
    _ucav_block,
    iads_globals,
)
from afsim_lg.laydown.schema import Laydown

EVENT_NAMES = (
    "BM_ASSIGNMENT_CREATION",
    "BM_ASSIGNMENT_STATUS",
    "BM_ASSIGNMENT_CANCEL",
    "BM_CANTCO_ASSIGNMENT",
    "BM_SENSOR_CUE",
    "BM_SENSOR_DROP_CUE",
    "BM_SENSOR_TRACKING",
    "SENSOR_TRACK_INITIATED",
    "SENSOR_DETECTION_ATTEMPT",
    "WEAPON_FIRE_REQUESTED",
    "WEAPON_FIRED",
    "WEAPON_HIT",
    "WEAPON_MISSED",
)
EVENT_LINE_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2}(?:\.\d+)?|\d+(?:\.\d+)?)\s+"
    r"(?P<event>[A-Z0-9_]+)\b(?P<rest>.*)$"
)
_EARTH_RADIUS_KM = 6371.0088
_TARGET_LEG_KM = 400.0


# ---------------------------------------------------------------------------
# 几何与输入模板
# ---------------------------------------------------------------------------


def _destination(
    lat: float, lon: float, bearing_deg: float, distance_km: float
) -> tuple[float, float]:
    """按球面公式求目标点（与生产 ``domain/rules/iads._destination`` 同口径）。"""
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    bearing = math.radians(bearing_deg)
    angular = distance_km / _EARTH_RADIUS_KM
    lat2 = math.asin(
        math.sin(lat1) * math.cos(angular)
        + math.cos(lat1) * math.sin(angular) * math.cos(bearing)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(angular) * math.cos(lat1),
        math.cos(angular) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2)


@dataclass(frozen=True)
class TargetSpec:
    """一架来袭靶机的航路参数（从 origin 的 bearing/distance 飞向 origin）。"""

    name: str
    origin_lat: float
    origin_lon: float
    bearing_deg: float
    distance_km: float
    alt_m: float
    speed_kts: float
    lat_offset_deg: float = 0.0

    def route_points(self) -> tuple[tuple[float, float], tuple[float, float]]:
        base_lat = self.origin_lat + self.lat_offset_deg
        entry = _destination(base_lat, self.origin_lon, self.bearing_deg, self.distance_km)
        exit_point = _destination(
            base_lat, self.origin_lon, (self.bearing_deg + 180.0) % 360.0, _TARGET_LEG_KM
        )
        return entry, exit_point


@dataclass(frozen=True)
class BattalionSpec:
    """一个防空营的实例命名与位置；TAR/TTR/发射器与该营同点部署。"""

    battalion: str
    acq_radar: str
    ttr: str
    launcher: str
    lat: float
    lon: float


def _globals_lines(launcher_quantity: int) -> list[str]:
    """生产全局定义（签名/通信/传感器/武器/脚本），按需改 SAM 总弹量。"""
    lines = list(iads_globals(Laydown()))
    if launcher_quantity != 4:
        for index, line in enumerate(lines):
            if line.strip() == "weapon IADS_SAM_WEAPON WSF_EXPLICIT_WEAPON":
                for probe in range(index + 1, min(index + 12, len(lines))):
                    if lines[probe].strip().startswith("quantity "):
                        lines[probe] = f"   quantity {launcher_quantity}"
                        break
                break
    return lines


def _commander_block(label: str, target_kind: str, pk_zero: bool) -> list[str]:
    lines = list(_iads_cmdr_block(label, target_kind))
    if pk_zero:
        lines = ["         pk 0" if line == "         pk 1" else line for line in lines]
    return lines


def _battalion_with_bm_block(label: str, target_kind: str) -> list[str]:
    """生产营块 + 营级 BM（delegate_battle_manager 的 commit_authority=false / Shoot-1）。"""
    lines = list(_sam_battalion_block(label))
    bm_lines = list(build_component("iads_battle_manager", {"target_kind": target_kind}).lines)
    bm_lines = [
        line.replace("commit_authority true", "commit_authority false").replace(
            "shot_doctrine Shoot-2", "shot_doctrine Shoot-1"
        )
        for line in bm_lines
    ]
    assert lines[-1] == "end_platform_type"
    return lines[:-1] + bm_lines + ["end_platform_type"]


def _instance_ground(
    name: str, type_name: str, side: str, commander: str, lat: float, lon: float
) -> list[str]:
    return [
        f"platform {name} {type_name}",
        f"   side {side}",
        f"   commander {commander}",
        f"   command_chain ARMY {commander}",
        f"   position {to_dms(lat, True)} {to_dms(lon, False)} altitude 0 m msl",
        "end_platform",
    ]


def _instance_target(spec: TargetSpec) -> list[str]:
    entry, exit_point = spec.route_points()
    return [
        f"platform {spec.name} UCAV",
        "   side blue",
        "   route",
        f"      position {to_dms(entry[0], True)} {to_dms(entry[1], False)} "
        f"altitude {spec.alt_m:g} m msl speed {spec.speed_kts:g} kts",
        f"      position {to_dms(exit_point[0], True)} {to_dms(exit_point[1], False)} "
        f"altitude {spec.alt_m:g} m msl speed {spec.speed_kts:g} kts",
        "   end_route",
        "end_platform",
    ]


def _event_output_lines() -> list[str]:
    return [
        "event_output",
        "   file output/events.evt",
        "   print_single_line_per_event true",
        *(f"   enable {name}" for name in EVENT_NAMES),
        "end_event_output",
    ]


def _build_input(
    *,
    commander_lat: float,
    commander_lon: float,
    ew_lat: float,
    ew_lon: float,
    battalions: list[BattalionSpec],
    targets: list[TargetSpec],
    duration_sec: float,
    target_kind: str = "any",
    launcher_quantity: int = 4,
    battalion_with_bm: bool = False,
    commander_pk_zero: bool = False,
) -> str:
    """拼出独立的 AFSIM 想定输入（不依赖官方 demo include）。"""
    lines: list[str] = [
        "# 阶段47-R9-IADS-P3 P0 探针输入（probe_iads_multi.py 生成，不改生产代码/官方 demo）",
        "",
    ]
    lines += _globals_lines(launcher_quantity)
    lines.append("")
    lines += _commander_block("RED_IADS_CMDR", target_kind, commander_pk_zero)
    lines.append("")
    if battalion_with_bm:
        lines += _battalion_with_bm_block("RED_SAM_BATTALION_BM", target_kind)
    else:
        lines += _sam_battalion_block("RED_SAM_BATTALION")
    lines.append("")
    lines += _ew_radar_block("RED_EW_RADAR")
    lines.append("")
    lines += _acq_radar_block("RED_ACQ_RADAR")
    lines.append("")
    lines += _ttr_block("RED_TTR")
    lines.append("")
    lines += _sam_launcher_block("RED_SAM_LAUNCHER", launcher_quantity)
    lines.append("")
    lines += _ucav_block()
    lines.append("")
    lines += _instance_ground(
        "red_iads_cmdr", "RED_IADS_CMDR", "red", "SELF", commander_lat, commander_lon
    )
    lines.append("")
    lines += _instance_ground(
        "red_ew_radar", "RED_EW_RADAR", "red", "red_iads_cmdr", ew_lat, ew_lon
    )
    lines.append("")
    battalion_type = "RED_SAM_BATTALION_BM" if battalion_with_bm else "RED_SAM_BATTALION"
    for item in battalions:
        lines += _instance_ground(
            item.battalion, battalion_type, "red", "red_iads_cmdr", item.lat, item.lon
        )
        lines.append("")
        lines += _instance_ground(
            item.acq_radar, "RED_ACQ_RADAR", "red", item.battalion, item.lat, item.lon
        )
        lines.append("")
        lines += _instance_ground(
            item.ttr, "RED_TTR", "red", item.battalion, item.lat, item.lon
        )
        lines.append("")
        lines += _instance_ground(
            item.launcher, "RED_SAM_LAUNCHER", "red", item.battalion, item.lat, item.lon
        )
        lines.append("")
    for target in targets:
        lines += _instance_target(target)
        lines.append("")
    lines += _event_output_lines()
    lines.append("")
    lines.append(f"end_time {duration_sec:g} sec")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 事件解析
# ---------------------------------------------------------------------------


def _plugin_info() -> dict:
    path = get_settings().afsim_home / "bin" / "mission_plugins" / "wsf_iads_c2.dll"
    if not path.is_file():
        return {"path": str(path), "exists": False, "sha256": None}
    return {
        "path": str(path),
        "exists": True,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _seconds(value: str) -> float:
    if ":" not in value:
        return float(value)
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _event_rows(evt_path: Path) -> list[dict]:
    rows: list[dict] = []
    current: dict | None = None
    for line in evt_path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = EVENT_LINE_RE.match(line)
        if match is not None:
            current = {
                "time": _seconds(match.group("time")),
                "event": match.group("event"),
                "rest": match.group("rest"),
                "raw": line,
            }
            rows.append(current)
        elif current is not None and line.startswith("  "):
            current["rest"] += " " + line.strip()
            current["raw"] += "\n" + line
    return rows


def _body(row: dict) -> str:
    return f"{row['event']} {row['rest'].strip()}"


def _parse_track(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"SENSOR_TRACK_INITIATED\s+(\S+)\s+(\S+)\s+Sensor:\s*(\S+)\s+TrackId:\s*(\S+)",
        body,
    )
    if match is None:
        return None
    geo = re.search(
        r"Truth:\s*Range:\s*([\d.]+)\s*m\s+Bearing:\s*([-\d.]+)\s*deg\s+Elevation:\s*([-\d.]+)\s*deg",
        body,
    )
    return {
        "time": row["time"],
        "sensor_platform": match.group(1),
        "target": match.group(2),
        "sensor": match.group(3),
        "track_id": match.group(4),
        "range_m": float(geo.group(1)) if geo else None,
        "bearing_deg": float(geo.group(2)) if geo else None,
        "elevation_deg": float(geo.group(3)) if geo else None,
    }


def _parse_cue(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"BM_SENSOR_CUE\s+(\S+)\s+(\S+)\s+\((\w+)\)\s+(\S+)\s+\((\w+)\)\s+(\S+)\s+\((\w+)\)",
        body,
    )
    if match is None:
        return None
    sensor_type = re.search(r"Type:\s*(\S+)", body)
    track_id = re.search(r"TrackId:\s*(\S+)", body)
    truth_id = re.search(r"TruthId:\s*(\S+)", body)
    return {
        "time": row["time"],
        "cue_kind": match.group(1),
        "sensor_platform": match.group(2),
        "sensor_side": match.group(3),
        "target": match.group(4),
        "target_side": match.group(5),
        "battalion": match.group(6),
        "battalion_side": match.group(7),
        "sensor_type": sensor_type.group(1) if sensor_type else None,
        "track_id": track_id.group(1) if track_id else None,
        "truth_id": truth_id.group(1) if truth_id else None,
    }


def _parse_creation(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"BM_ASSIGNMENT_CREATION\s+(\S+)\s+(\S+)\s+\((\w+)\)\s+(\S+)\s+\((\w+)\)\s+TrackId:\s*(\S+)",
        body,
    )
    if match is None:
        return None
    mode = next(
        (token for token in ("DELEGATE", "COMMANDED") if f" {token}" in body), None
    )
    sensor = re.search(r"Sensor_Type:\s*(\S+)", body)
    weapon = re.search(r"Weapon_Type:\s*(\S+)", body)
    source = re.search(r"Source_TrackId:\s*(\S+)", body)
    track_id = match.group(6)
    # WsfBMEventResults.cpp 把 assigning platform 打印两次；被分配平台由
    # TrackId 前缀（<platform>:<n>）给出，不能把第 1/4 个 token 当成被分配者。
    return {
        "time": row["time"],
        "assigning_platform": match.group(1),
        "target": match.group(2),
        "target_side": match.group(3),
        "assigned_platform": track_id.split(":", 1)[0],
        "track_id": track_id,
        "mode": mode,
        "sensor_type": sensor.group(1) if sensor else None,
        "weapon_type": weapon.group(1) if weapon else None,
        "source_track_id": source.group(1) if source else None,
    }


def _parse_status(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"BM_ASSIGNMENT_STATUS\s+(.+?)\s+(\S+)\s+(\S+)\s+\(\s*(\w+)\s*\)\s+(\S+)\s+\(\s*(\w+)\s*\)\s+TrackId:\s*(\S+)",
        body,
    )
    if match is None:
        return None
    return {
        "time": row["time"],
        "status": match.group(1).strip(),
        "assignee": match.group(2),
        "target": match.group(3),
        "target_side": match.group(4),
        "commander": match.group(5),
        "commander_side": match.group(6),
        "track_id": match.group(7),
    }


def _parse_cancel(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"BM_ASSIGNMENT_CANCEL\s+(\S+)\s+(\S+)\s+\(\s*(\w+)\s*\)\s+(\S+)\s+\(\s*(\w+)\s*\)\s+TrackId:\s*(\S+)",
        body,
    )
    if match is None:
        return None
    reason = re.search(r"mReason:\s*(.+?)\s*(?:SourceTrackId:|$)", body)
    return {
        "time": row["time"],
        "assignee": match.group(1),
        "target": match.group(2),
        "commander": match.group(4),
        "track_id": match.group(6),
        "reason": reason.group(1).strip() if reason else None,
    }


def _parse_fire_request(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"WEAPON_FIRE_REQUESTED\s+(\S+)\s+(\S+)\s+Weapon:\s*(\S+)\s+Target_Track:\s*(\S+)\s+Quantity:\s*(\d+)",
        body,
    )
    if match is None:
        return None
    return {
        "time": row["time"],
        "launcher": match.group(1),
        "target": match.group(2),
        "weapon": match.group(3),
        "target_track": match.group(4),
        "quantity": int(match.group(5)),
    }


def _parse_fired(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"WEAPON_FIRED\s+(\S+)\s+(\S+)\s+(\S+)\s+Engagement:\s*(\d+)", body
    )
    if match is None:
        return None
    slant = re.search(r"Slant_Range:\s*([\d.]+)\s*m", body)
    ground = re.search(r"Ground_Range:\s*([\d.]+)\s*m", body)
    return {
        "time": row["time"],
        "launcher": match.group(1),
        "target": match.group(2),
        "weapon_name": match.group(3),
        "engagement": int(match.group(4)),
        "slant_range_m": float(slant.group(1)) if slant else None,
        "ground_range_m": float(ground.group(1)) if ground else None,
    }


def _parse_terminal(row: dict) -> dict | None:
    body = _body(row)
    match = re.search(
        r"WEAPON_(HIT|MISSED)\s+(\S+)\s+(\S+)\s+(\S+)\s+Engagement:\s*(\d+)", body
    )
    if match is None:
        return None
    result = re.search(r"Result:\s*(\S+)", body)
    return {
        "time": row["time"],
        "event": f"WEAPON_{match.group(1)}",
        "launcher": match.group(2),
        "target": match.group(3),
        "weapon_name": match.group(4),
        "engagement": int(match.group(5)),
        "result": result.group(1) if result else None,
    }


def _parse_cantco(row: dict) -> dict:
    body = _body(row)
    match = re.search(
        r"BM_CANTCO_ASSIGNMENT\s+(\S+)\s+(\S+)\s+\(\s*(\w+)\s*\)\s+(\S+)\s+\(\s*(\w+)\s*\)\s+TrackId:\s*(\S+)",
        body,
    )
    reason = re.search(r"mReason:\s*(.+?)\s*(?:SourceTrackId:|$)", body)
    return {
        "time": row["time"],
        "assignee": match.group(1) if match else None,
        "target": match.group(2) if match else None,
        "commander": match.group(4) if match else None,
        "track_id": match.group(6) if match else None,
        "reason": reason.group(1).strip() if reason else None,
        "raw": body,
    }


def _parse_events(evt_path: Path) -> dict[str, Any]:
    rows = _event_rows(evt_path)
    parsed: dict[str, Any] = {
        "counts": {name: 0 for name in EVENT_NAMES},
        "tracks": [],
        "cues": [],
        "creations": [],
        "statuses": [],
        "cancels": [],
        "fire_requests": [],
        "fired": [],
        "terminals": [],
        "cantco": [],
    }
    for row in rows:
        event = row["event"]
        if event in parsed["counts"]:
            parsed["counts"][event] += 1
        if event == "SENSOR_TRACK_INITIATED":
            item = _parse_track(row)
            if item:
                parsed["tracks"].append(item)
        elif event == "BM_SENSOR_CUE":
            item = _parse_cue(row)
            if item:
                parsed["cues"].append(item)
        elif event == "BM_ASSIGNMENT_CREATION":
            item = _parse_creation(row)
            if item:
                parsed["creations"].append(item)
        elif event == "BM_ASSIGNMENT_STATUS":
            item = _parse_status(row)
            if item:
                parsed["statuses"].append(item)
        elif event == "BM_ASSIGNMENT_CANCEL":
            item = _parse_cancel(row)
            if item:
                parsed["cancels"].append(item)
        elif event == "WEAPON_FIRE_REQUESTED":
            item = _parse_fire_request(row)
            if item:
                parsed["fire_requests"].append(item)
        elif event == "WEAPON_FIRED":
            item = _parse_fired(row)
            if item:
                parsed["fired"].append(item)
        elif event in {"WEAPON_HIT", "WEAPON_MISSED"}:
            item = _parse_terminal(row)
            if item:
                parsed["terminals"].append(item)
        elif event == "BM_CANTCO_ASSIGNMENT":
            parsed["cantco"].append(_parse_cantco(row))
    return parsed


# ---------------------------------------------------------------------------
# 逐目标/逐营汇总
# ---------------------------------------------------------------------------


def _target_timeline(
    target: str,
    parsed: dict[str, Any],
    *,
    sensor_names: set[str],
    launcher_names: set[str],
    battalion_by_launcher: dict[str, str],
) -> dict[str, Any]:
    tracks = [
        item
        for item in parsed["tracks"]
        if item["target"] == target and item["sensor_platform"] in sensor_names
    ]
    cues = [item for item in parsed["cues"] if item["target"] == target]
    creations = [item for item in parsed["creations"] if item["target"] == target]
    statuses = [item for item in parsed["statuses"] if item["target"] == target]
    fire_requests = [
        item for item in parsed["fire_requests"] if item["target"] == target
    ]
    fired = [item for item in parsed["fired"] if item["target"] == target]
    terminals = [item for item in parsed["terminals"] if item["target"] == target]

    def _first_time(items: list[dict]) -> float | None:
        return min((item["time"] for item in items), default=None)

    track_time = _first_time(tracks)
    cue_time = _first_time(cues)
    creation_time = _first_time(creations)
    wilco_times = [
        item["time"] for item in statuses if item["status"].lower().startswith("wilco")
    ]
    firing_times = [
        item["time"] for item in statuses if item["status"].lower().startswith("firing")
    ]
    fire_req_time = _first_time(fire_requests)
    fired_time = _first_time(fired)
    terminal_time = _first_time(terminals)

    checks = {
        "sensor_track": bool(tracks),
        "sensor_cue": bool(cues),
        "assignment_creation": bool(creations),
        "assignment_wilco": bool(wilco_times),
        "assignment_firing": bool(firing_times),
        "fire_requested": bool(fire_requests),
        "weapon_fired": bool(fired),
        "terminal_hit_or_missed": bool(terminals),
        # 生产单链的真实因果：EW 建迹 → 指挥所 BM 分配 → TAR/TTR cue → 建迹 → 发射。
        # 指挥所分配可能早于 TAR cue（g136 与 1a 实测均如此），故不要求 cue 先于分配。
        "track_before_assignment": bool(
            track_time is not None
            and creation_time is not None
            and track_time <= creation_time
        ),
        "assignment_before_wilco": bool(
            creation_time is not None and wilco_times and creation_time <= min(wilco_times)
        ),
        "cue_before_fire": bool(
            cue_time is not None
            and fire_req_time is not None
            and cue_time <= fire_req_time
        ),
        "fire_requested_before_fired": bool(
            fire_req_time is not None
            and fired_time is not None
            and fire_req_time <= fired_time
        ),
        "fire_before_terminal": bool(
            fired_time is not None
            and terminal_time is not None
            and fired_time <= terminal_time
        ),
    }
    launcher_assignees = sorted(
        {
            item["assigned_platform"]
            for item in creations
            if item["assigned_platform"] in launcher_names
        }
    )
    return {
        "target": target,
        "first_track_sec": track_time,
        "first_track_by_sensor": {
            item["sensor"]: item["time"]
            for item in sorted(tracks, key=lambda item: item["time"])
        },
        "sensor_tracks": [
            {
                "time": item["time"],
                "sensor_platform": item["sensor_platform"],
                "sensor": item["sensor"],
                "range_m": item["range_m"],
                "bearing_deg": item["bearing_deg"],
                "elevation_deg": item["elevation_deg"],
            }
            for item in sorted(tracks, key=lambda item: item["time"])
        ],
        "cues": [
            {
                "time": item["time"],
                "cue_kind": item["cue_kind"],
                "sensor_platform": item["sensor_platform"],
                "battalion": item["battalion"],
                "sensor_type": item["sensor_type"],
            }
            for item in sorted(cues, key=lambda item: item["time"])
        ],
        "assignments": [
            {
                "time": item["time"],
                "assigning_platform": item["assigning_platform"],
                "assigned_platform": item["assigned_platform"],
                "mode": item["mode"],
                "sensor_type": item["sensor_type"],
                "weapon_type": item["weapon_type"],
                "track_id": item["track_id"],
            }
            for item in sorted(creations, key=lambda item: item["time"])
        ],
        "launcher_assignees": launcher_assignees,
        "statuses": [
            {
                "time": item["time"],
                "status": item["status"],
                "assignee": item["assignee"],
                "commander": item["commander"],
            }
            for item in sorted(statuses, key=lambda item: item["time"])
        ],
        "fire_requests": [
            {
                "time": item["time"],
                "launcher": item["launcher"],
                "quantity": item["quantity"],
                "target_track": item["target_track"],
            }
            for item in sorted(fire_requests, key=lambda item: item["time"])
        ],
        "fired": [
            {
                "time": item["time"],
                "launcher": item["launcher"],
                "engagement": item["engagement"],
                "slant_range_m": item["slant_range_m"],
                "ground_range_m": item["ground_range_m"],
                "battalion": battalion_by_launcher.get(item["launcher"]),
            }
            for item in sorted(fired, key=lambda item: item["time"])
        ],
        "terminals": [
            {
                "time": item["time"],
                "event": item["event"],
                "launcher": item["launcher"],
                "engagement": item["engagement"],
                "result": item["result"],
                "battalion": battalion_by_launcher.get(item["launcher"]),
            }
            for item in sorted(terminals, key=lambda item: item["time"])
        ],
        "timeline_sec": {
            "first_track": track_time,
            "first_cue": cue_time,
            "first_assignment": creation_time,
            "first_wilco": min(wilco_times) if wilco_times else None,
            "first_firing": min(firing_times) if firing_times else None,
            "first_fire_requested": fire_req_time,
            "first_fired": fired_time,
            "first_terminal": terminal_time,
        },
        "chain_checks": checks,
        "chain_ok": all(checks.values()),
    }


def _battalion_activity(
    parsed: dict[str, Any],
    battalions: list[BattalionSpec],
) -> dict[str, dict[str, Any]]:
    activity: dict[str, dict[str, Any]] = {}
    for item in battalions:
        launcher = item.launcher
        cues = [
            cue
            for cue in parsed["cues"]
            if cue["battalion"] == item.battalion
            or cue["sensor_platform"] in {item.acq_radar, item.ttr}
        ]
        statuses = [
            status
            for status in parsed["statuses"]
            if status["assignee"] == launcher
            or status["commander"] == item.battalion
        ]
        fire_requests = [
            req for req in parsed["fire_requests"] if req["launcher"] == launcher
        ]
        fired = [item2 for item2 in parsed["fired"] if item2["launcher"] == launcher]
        terminals = [
            item2 for item2 in parsed["terminals"] if item2["launcher"] == launcher
        ]
        activity[item.battalion] = {
            "launcher": launcher,
            "cue_count": len(cues),
            "cue_kinds": sorted({cue["cue_kind"] for cue in cues}),
            "status_count": len(statuses),
            "statuses": [status["status"] for status in statuses],
            "fire_request_count": len(fire_requests),
            "fired_count": len(fired),
            "terminal_count": len(terminals),
            "targets_fired_at": sorted({entry["target"] for entry in fired}),
            "targets_terminal": sorted({entry["target"] for entry in terminals}),
            "has_full_chain": bool(
                cues and statuses and fire_requests and fired and terminals
            ),
        }
    return activity


# ---------------------------------------------------------------------------
# 用例定义与运行
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseSpec:
    case_id: str
    group: str
    description: str
    input_text: str
    targets: tuple[TargetSpec, ...]
    battalions: tuple[BattalionSpec, ...]
    duration_sec: float
    commander_lat: float
    commander_lon: float
    extra: dict[str, Any] | None = None


def _single_battalion(
    *, lat: float, lon: float, prefix: str = ""
) -> BattalionSpec:
    return BattalionSpec(
        battalion=f"{prefix}red_sam_battalion",
        acq_radar=f"{prefix}red_acq_radar",
        ttr=f"{prefix}red_ttr",
        launcher=f"{prefix}red_sam_launcher",
        lat=lat,
        lon=lon,
    )


def _build_cases() -> list[CaseSpec]:
    cases: list[CaseSpec] = []
    base_lat, base_lon = 34.0, 119.0

    # Case 1a：正北 180 km / 6000 m / 420 kts / 900 s（target_kind=any 以隔离传感器）
    battery_1 = _single_battalion(lat=base_lat, lon=base_lon)
    target_1a = TargetSpec(
        name="blue_ucav",
        origin_lat=base_lat,
        origin_lon=base_lon,
        bearing_deg=0.0,
        distance_km=180.0,
        alt_m=6000.0,
        speed_kts=420.0,
    )
    cases.append(
        CaseSpec(
            case_id="case1a_north_180km",
            group="case1",
            description="单链 + 正北 180 km / 6000 m / 420 kts / 900 s（target_kind=any）",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[battery_1],
                targets=[target_1a],
                duration_sec=900.0,
                target_kind="any",
                launcher_quantity=4,
            ),
            targets=(target_1a,),
            battalions=(battery_1,),
            duration_sec=900.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )

    # Case 1a-ucav-band：同一航路但 target_kind=ucav（验证生产 UCAV BM 高度带门控）
    cases.append(
        CaseSpec(
            case_id="case1a_ucav_bm_6000m",
            group="case1",
            description="单链 target_kind=ucav + 正北 180 km / 6000 m / 420 kts / 900 s（验证 BM 高度带）",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[battery_1],
                targets=[target_1a],
                duration_sec=900.0,
                target_kind="ucav",
                launcher_quantity=4,
            ),
            targets=(target_1a,),
            battalions=(battery_1,),
            duration_sec=900.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )

    # Case 1b：正西 250 km / 12000 m / 460 kts / 1200 s
    target_1b = TargetSpec(
        name="blue_ucav",
        origin_lat=base_lat,
        origin_lon=base_lon,
        bearing_deg=270.0,
        distance_km=250.0,
        alt_m=12000.0,
        speed_kts=460.0,
    )
    cases.append(
        CaseSpec(
            case_id="case1b_west_250km",
            group="case1",
            description="单链 + 正西 250 km / 12000 m / 460 kts / 1200 s（target_kind=any）",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[battery_1],
                targets=[target_1b],
                duration_sec=1200.0,
                target_kind="any",
                launcher_quantity=4,
            ),
            targets=(target_1b,),
            battalions=(battery_1,),
            duration_sec=1200.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )

    # Case 1b-ucav-band：正西 250 km / 12000 m（39370 ft，落在 UCAV BM high 带内）
    cases.append(
        CaseSpec(
            case_id="case1b_ucav_bm_12000m",
            group="case1",
            description="单链 target_kind=ucav + 正西 250 km / 12000 m / 460 kts / 1200 s（BM 高度带对照）",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[battery_1],
                targets=[target_1b],
                duration_sec=1200.0,
                target_kind="ucav",
                launcher_quantity=4,
            ),
            targets=(target_1b,),
            battalions=(battery_1,),
            duration_sec=1200.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )

    # Case 2：单营单链 + 2 架同方位横向相隔约 20 km 的目标（SAM 8 枚）
    targets_2 = [
        TargetSpec(
            name="blue_ucav_1",
            origin_lat=base_lat,
            origin_lon=base_lon,
            bearing_deg=90.0,
            distance_km=150.0,
            alt_m=10668.0,
            speed_kts=460.0,
            lat_offset_deg=10.0 / 111.32,
        ),
        TargetSpec(
            name="blue_ucav_2",
            origin_lat=base_lat,
            origin_lon=base_lon,
            bearing_deg=90.0,
            distance_km=150.0,
            alt_m=10668.0,
            speed_kts=460.0,
            lat_offset_deg=-10.0 / 111.32,
        ),
    ]
    cases.append(
        CaseSpec(
            case_id="case2_two_targets",
            group="case2",
            description="单营单链 + 2 架正东 150 km 横向相隔 20 km 目标 / 460 kts / 900 s / SAM 8 枚",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[battery_1],
                targets=targets_2,
                duration_sec=900.0,
                target_kind="any",
                launcher_quantity=8,
            ),
            targets=tuple(targets_2),
            battalions=(battery_1,),
            duration_sec=900.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )

    # Case 3：1 指挥所 + 1 预警雷达 + 2 个南北相距约 89 km 的防空营 + 2 架分别来袭目标
    north = BattalionSpec(
        battalion="red_sam_battalion_n",
        acq_radar="red_acq_radar_n",
        ttr="red_ttr_n",
        launcher="red_sam_launcher_n",
        lat=34.4,
        lon=119.0,
    )
    south = BattalionSpec(
        battalion="red_sam_battalion_s",
        acq_radar="red_acq_radar_s",
        ttr="red_ttr_s",
        launcher="red_sam_launcher_s",
        lat=33.6,
        lon=119.0,
    )
    targets_3 = [
        TargetSpec(
            name="blue_ucav_n",
            origin_lat=north.lat,
            origin_lon=north.lon,
            bearing_deg=0.0,
            distance_km=150.0,
            alt_m=10668.0,
            speed_kts=460.0,
        ),
        TargetSpec(
            name="blue_ucav_s",
            origin_lat=south.lat,
            origin_lon=south.lon,
            bearing_deg=180.0,
            distance_km=150.0,
            alt_m=10668.0,
            speed_kts=460.0,
        ),
    ]
    cases.append(
        CaseSpec(
            case_id="case3a_commander_bm",
            group="case3",
            description="双营 + 仅上级指挥所 BM（commit_authority=true，target_kind=any）/ 2 目标 / 900 s",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[north, south],
                targets=targets_3,
                duration_sec=900.0,
                target_kind="any",
                launcher_quantity=8,
            ),
            targets=tuple(targets_3),
            battalions=(north, south),
            duration_sec=900.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )
    cases.append(
        CaseSpec(
            case_id="case3b_delegated_bm",
            group="case3",
            description="双营 + 营级 BM 委派（上级 pk=0；营 BM commit_authority=false / Shoot-1）/ 2 目标 / 900 s",
            input_text=_build_input(
                commander_lat=base_lat,
                commander_lon=base_lon,
                ew_lat=base_lat,
                ew_lon=base_lon,
                battalions=[north, south],
                targets=targets_3,
                duration_sec=900.0,
                target_kind="any",
                launcher_quantity=8,
                battalion_with_bm=True,
                commander_pk_zero=True,
            ),
            targets=tuple(targets_3),
            battalions=(north, south),
            duration_sec=900.0,
            commander_lat=base_lat,
            commander_lon=base_lon,
        )
    )
    return cases


def _run_case(case: CaseSpec, output_root: Path, *, force: bool) -> dict[str, Any]:
    case_dir = output_root / case.case_id
    if case_dir.exists():
        if not force:
            raise FileExistsError(f"case directory already exists: {case_dir}")
        import shutil

        shutil.rmtree(case_dir)
    (case_dir / "output").mkdir(parents=True)
    (case_dir / "main.txt").write_text(case.input_text, encoding="utf-8")
    result = run_mission(case_dir, "main.txt", timeout_sec=600)
    (case_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    evt_path = case_dir / "output" / "events.evt"
    link_warnings = extract_link_warnings(result.output)
    parsed = _parse_events(evt_path) if evt_path.is_file() else {
        "counts": {},
        "tracks": [],
        "cues": [],
        "creations": [],
        "statuses": [],
        "cancels": [],
        "fire_requests": [],
        "fired": [],
        "terminals": [],
        "cantco": [],
    }
    sensor_names = set()
    launcher_names = set()
    battalion_by_launcher: dict[str, str] = {}
    for item in case.battalions:
        sensor_names.update({item.acq_radar, item.ttr})
        launcher_names.add(item.launcher)
        battalion_by_launcher[item.launcher] = item.battalion
    # 预警雷达名固定为 red_ew_radar
    sensor_names.add("red_ew_radar")

    per_target = [
        _target_timeline(
            target.name,
            parsed,
            sensor_names=sensor_names,
            launcher_names=launcher_names,
            battalion_by_launcher=battalion_by_launcher,
        )
        for target in case.targets
    ]
    battalion_activity = _battalion_activity(parsed, list(case.battalions))
    mission_ok = bool(
        result.ok
        and not result.errors
        and not link_warnings
        and result.sim_end_sec is not None
        and result.sim_end_sec >= case.duration_sec - 1.0
    )
    checks = {
        "mission_ok": result.ok,
        "no_errors": not result.errors,
        "no_link_warnings": not link_warnings,
        "simulation_completed": bool(
            result.sim_end_sec is not None
            and result.sim_end_sec >= case.duration_sec - 1.0
        ),
        "all_targets_chain_ok": all(item["chain_ok"] for item in per_target),
    }
    summary: dict[str, Any] = {
        "case_id": case.case_id,
        "group": case.group,
        "description": case.description,
        "duration_sec": case.duration_sec,
        "targets": [target.name for target in case.targets],
        "battalions": [
            {
                "battalion": item.battalion,
                "acq_radar": item.acq_radar,
                "ttr": item.ttr,
                "launcher": item.launcher,
                "lat": item.lat,
                "lon": item.lon,
            }
            for item in case.battalions
        ],
        "mission": {
            "ok": result.ok,
            "exit_code": result.exit_code,
            "elapsed_sec": round(result.elapsed_sec, 3),
            "timed_out": result.timed_out,
            "errors": result.errors,
            "environment_errors": result.environment_errors,
            "link_warnings": link_warnings,
            "sim_end_sec": result.sim_end_sec,
        },
        "plugin": _plugin_info(),
        "event_counts": parsed["counts"],
        "per_target": per_target,
        "battalion_activity": battalion_activity,
        "cancels": parsed["cancels"],
        "cantco": parsed["cantco"],
        "checks": checks,
        "passed": all(checks.values()),
        "artifacts": {
            "input": str(case_dir / "main.txt"),
            "evt": str(evt_path),
            "mission_log": str(case_dir / "mission.log"),
            "summary": str(case_dir / "summary.json"),
        },
    }
    (case_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=PROJECT_ROOT / "workspace" / "experiments" / "r9_iads_multi_probe",
        help="探针实验根目录（默认 workspace/experiments/r9_iads_multi_probe）",
    )
    parser.add_argument(
        "--case",
        action="append",
        dest="case_ids",
        help="只运行指定 case_id，可重复；默认全部",
    )
    parser.add_argument("--force", action="store_true", help="覆盖已存在的 case 目录")
    args = parser.parse_args(argv)
    output_root = args.output_root if args.output_root.is_absolute() else PROJECT_ROOT / args.output_root
    output_root.mkdir(parents=True, exist_ok=True)
    cases = _build_cases()
    if args.case_ids:
        wanted = set(args.case_ids)
        unknown = wanted - {case.case_id for case in cases}
        if unknown:
            parser.error("unknown case: " + ", ".join(sorted(unknown)))
        cases = [case for case in cases if case.case_id in wanted]
    summaries = []
    for case in cases:
        summary = _run_case(case, output_root, force=args.force)
        summaries.append(summary)
        print(
            f"[{case.case_id}] passed={summary['passed']} "
            f"ok={summary['mission']['ok']} errors={len(summary['mission']['errors'])} "
            f"link_warnings={len(summary['mission']['link_warnings'])} "
            f"summary={summary['artifacts']['summary']}",
            flush=True,
        )
    index = {
        "probe": "r9_iads_multi_probe",
        "plugin": _plugin_info(),
        "cases": [
            {
                "case_id": summary["case_id"],
                "passed": summary["passed"],
                "summary": summary["artifacts"]["summary"],
                "evt": summary["artifacts"]["evt"],
            }
            for summary in summaries
        ],
    }
    (output_root / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0 if all(summary["passed"] for summary in summaries) else 1


if __name__ == "__main__":
    raise SystemExit(main())
