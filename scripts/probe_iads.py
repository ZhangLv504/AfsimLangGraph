"""运行 AFSIM 2.9 官方 IADS C2 demo 并验证最小指挥链证据。"""

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.config import get_settings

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


def _prepare_case(output_dir: Path) -> Path:
    """复制官方 demo 到新目录，只补充事件输出开关。"""
    settings = get_settings()
    source = settings.afsim_home / "demos" / "iads_c2_demos"
    if not source.is_dir():
        raise FileNotFoundError(f"IADS demo not found: {source}")
    if output_dir.exists():
        raise FileExistsError(f"output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        source,
        output_dir,
        ignore=shutil.ignore_patterns("output", "mission.log", "*.evt", "*.aer", "*.log"),
    )
    (output_dir / "output").mkdir()
    entry = output_dir / "basic_iads.txt"
    text = entry.read_text(encoding="utf-8")
    original = "event_output file output/$(CASE).evt end_event_output"
    enabled = "\n".join(
        [
            "event_output file output/$(CASE).evt",
            *(f"   enable {name}" for name in EVENT_NAMES),
            "end_event_output",
        ]
    )
    if original not in text:
        raise RuntimeError("official demo event_output block changed")
    entry.write_text(text.replace(original, enabled, 1), encoding="utf-8")
    return output_dir


def _plugin_info() -> dict:
    """记录实际加载目录中的插件文件与哈希。"""
    path = get_settings().afsim_home / "bin" / "mission_plugins" / "wsf_iads_c2.dll"
    if not path.is_file():
        return {"path": str(path), "exists": False, "sha256": None}
    return {
        "path": str(path),
        "exists": True,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _seconds(value: str) -> float:
    """把事件时间统一换算成秒。"""
    if ":" not in value:
        return float(value)
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _event_rows(evt_path: Path) -> list[dict]:
    """解析本探针启用的事件行，并拼接 AFSIM 的缩进续行。"""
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


def _first(rows: list[dict], event: str, after: float | None = None) -> dict | None:
    """取指定事件在时间门槛后的首条记录。"""
    return next(
        (
            row
            for row in rows
            if row["event"] == event and (after is None or row["time"] >= after)
        ),
        None,
    )


def _analyze_events(evt_path: Path, sim_end_sec: float | None) -> dict:
    """验证传感、C2 分配、发射与终端事件的因果顺序。"""
    if not evt_path.is_file():
        return {"passed": False, "checks": {"events_file_exists": False}}
    rows = _event_rows(evt_path)
    sensor = _first(rows, "SENSOR_TRACK_INITIATED")
    cue = _first(rows, "BM_SENSOR_CUE")
    assignment = next(
        (
            row
            for row in rows
            if row["event"] == "BM_ASSIGNMENT_CREATION"
            and "2930_sam_launcher" in row["rest"]
            and "100_ucav" in row["rest"]
            and "(blue)" in row["rest"]
            and "Weapon_Type: sam" in row["rest"]
            and ("10_iads_cmdr" in row["rest"] or "2900_sam_battalion" in row["rest"])
        ),
        None,
    )
    assignment_time = assignment["time"] if assignment else None
    status = _first(rows, "BM_ASSIGNMENT_STATUS", assignment_time)
    fire_requested = _first(rows, "WEAPON_FIRE_REQUESTED", assignment_time)
    fired = _first(rows, "WEAPON_FIRED", assignment_time)
    terminal = None
    if fired is not None:
        terminal = next(
            (
                row
                for row in rows
                if row["event"] in {"WEAPON_HIT", "WEAPON_MISSED"}
                and row["time"] >= fired["time"]
            ),
            None,
        )

    checks = {
        "events_file_exists": True,
        "sensor_before_cue": bool(
            sensor and cue and sensor["time"] <= cue["time"]
        ),
        "cue_before_assignment": bool(
            cue and assignment and cue["time"] <= assignment["time"]
        ),
        "assignment_targets_blue_ucav": assignment is not None,
        "assignment_uses_sam_launcher": bool(
            assignment and "2930_sam_launcher" in assignment["rest"]
        ),
        "assignment_from_red_c2": bool(
            assignment
            and ("10_iads_cmdr" in assignment["rest"] or "2900_sam_battalion" in assignment["rest"])
        ),
        "assignment_status_observed": status is not None,
        "fire_requested_after_assignment": bool(
            fire_requested and assignment and fire_requested["time"] >= assignment["time"]
        ),
        "fired_after_assignment": bool(
            fired and assignment and fired["time"] >= assignment["time"]
        ),
        "terminal_after_fire": bool(terminal and fired and terminal["time"] >= fired["time"]),
        "simulation_completed": bool(sim_end_sec is not None and sim_end_sec >= 1799.0),
    }
    status_rows = [row for row in rows if row["event"] == "BM_ASSIGNMENT_STATUS"]
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "timeline_sec": {
            "sensor_track": sensor["time"] if sensor else None,
            "sensor_cue": cue["time"] if cue else None,
            "assignment": assignment_time,
            "assignment_status": status["time"] if status else None,
            "fire_requested": fire_requested["time"] if fire_requested else None,
            "fired": fired["time"] if fired else None,
            "terminal": terminal["time"] if terminal else None,
            "simulation_end": sim_end_sec,
        },
        "counts": {
            name: sum(row["event"] == name for row in rows) for name in EVENT_NAMES
        },
        "assignment": assignment["raw"] if assignment else None,
        "assignment_status": [row["raw"] for row in status_rows],
        "terminal": terminal["raw"] if terminal else None,
        "probability_note": "WEAPON_HIT 与 WEAPON_MISSED 均为有效终端证据，不要求概率杀伤必中。",
    }


def main() -> int:
    """准备实验目录、运行官方 demo 并写出可审计摘要。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="新的实验目录；已存在时拒绝覆盖",
    )
    args = parser.parse_args()
    output_dir = args.output_dir.resolve()
    case_dir = _prepare_case(output_dir)
    result = run_mission(case_dir, "basic_iads.txt", timeout_sec=600)
    (case_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    evt_path = case_dir / "output" / "basic_iads.evt"
    summary = _analyze_events(evt_path, result.sim_end_sec)
    link_warnings = extract_link_warnings(result.output)
    summary["mission"] = {
        "ok": result.ok,
        "exit_code": result.exit_code,
        "elapsed_sec": result.elapsed_sec,
        "timed_out": result.timed_out,
        "errors": result.errors,
        "environment_errors": result.environment_errors,
        "link_warnings": link_warnings,
    }
    summary["plugin"] = _plugin_info()
    summary["source_demo"] = str(
        get_settings().afsim_home / "demos" / "iads_c2_demos" / "basic_iads.txt"
    )
    summary["passed"] = bool(
        summary["passed"]
        and result.ok
        and not result.errors
        and not link_warnings
        and summary["plugin"]["exists"]
    )
    (case_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
