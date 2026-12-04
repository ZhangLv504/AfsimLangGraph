"""导引头对照探针：perfect tracker vs 真实主动雷达导引头。

场景复用 `afsim_lg.missile_probe`（巡逻射手 + 迎面直飞目标），只在导弹
platform_type 内替换制导环节，量化命中/PCA 变化。产物写在 workspace，
不入库。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from afsim_lg.afsim.evt import parse_evt  # noqa: E402
from afsim_lg.afsim.runner import run_mission  # noqa: E402
from afsim_lg.laydown.render import render  # noqa: E402
from afsim_lg.laydown.schema import Waypoint  # noqa: E402
from afsim_lg.missile_probe import inject_tracker, parse_pca, probe_laydown  # noqa: E402

# 每次运行一个独立目录，便于与历史报告逐项对照
_STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
_OUT_DIR = ROOT / "workspace" / "probes" / f"seeker-{_STAMP}"

SEEKER_PATTERN = """antenna_pattern SEEKER_ANTENNA
  circular_pattern
    beamwidth 4.0 deg
    peak_gain 30.0 dB
    minimum_gain -10.0 dB
  end_circular_pattern
end_antenna_pattern

"""

PERFECT = """   processor tracker WSF_PERFECT_TRACKER
      update_interval 0.10 s
   end_processor"""

REAL_SEEKER = """   sensor seeker WSF_RADAR_SENSOR
      off
      internal_link track_mgr
      internal_link weapon_manager
      frame_time 1.0 sec
      one_m2_detect_range 13.89 km
      maximum_range 30 km
      slew_mode azimuth_and_elevation
      azimuth_slew_limits -60 deg 60 deg
      elevation_slew_limits -60 deg 60 deg
      scan_mode azimuth_and_elevation
      azimuth_scan_limits -60 deg 60 deg
      elevation_scan_limits -60 deg 60 deg
      transmitter
         antenna_pattern SEEKER_ANTENNA
         power 35 w
         frequency 9000 mhz
         pulse_width 1.0 usec
         pulse_repetition_interval 350 usec
      end_transmitter
      receiver
         bandwidth 1 mhz
      end_receiver
      hits_to_establish_track 2 2
      hits_to_maintain_track 1 3
      reports_location
      reports_velocity
      track_quality 1.0
      ignore_domain land
      ignore_domain surface
      ignore_domain subsurface
      ignore_domain space
   end_sensor

   processor track_mgr WSF_TRACK_PROCESSOR
      master_track_processor
   end_processor

   processor weapon_manager WSF_WEAPON_TRACK_PROCESSOR
      turn_on_sensor seeker at_time 20 s before_intercept
      coast_time 100 s
      uplink_required false
   end_processor

   processor cue WSF_SCRIPT_PROCESSOR
      update_interval 0.5 sec
      on_update
         WsfLocalTrackList tracks = PLATFORM.TrackList("track_mgr");
         if (tracks.Count() > 0)
         {
            PLATFORM.SetCurrentTarget(tracks.Entry(0));
         }
      end_on_update
   end_processor"""


def maneuver_laydown():
    """目标在约 35 s 时右转 90°：只靠发射交接的直线预测会打偏。"""
    base = probe_laydown()
    platforms = []
    for platform in base.platforms:
        if platform.name == "blue_target":
            platform = platform.model_copy(deep=True)
            platform.route = [
                Waypoint(lat=30.36, lon=120.0, alt_m=8000, speed_kts=420),
                Waypoint(lat=30.292, lon=120.0, alt_m=8000, speed_kts=420),
                Waypoint(lat=30.292, lon=120.20, alt_m=8000, speed_kts=420),
                Waypoint(lat=30.0, lon=120.20, alt_m=8000, speed_kts=420),
            ]
        platforms.append(platform)
    return base.model_copy(update={"platforms": platforms})


def build_variant(mode: str, maneuver: bool = False) -> str:
    """生成 perfect / 真实导引头 / 低截获距离 / 失明等变体的工程文本。"""
    laydown = maneuver_laydown() if maneuver else probe_laydown()
    text = render(laydown)["main.txt"]
    if mode == "perfect":
        return inject_tracker(text)
    if PERFECT not in text:
        raise SystemExit("main.txt 中找不到 perfect tracker 块，模板已变化")
    block = REAL_SEEKER
    if mode == "low_range":
        block = block.replace("13.89 km", "2.0 km").replace(
            "20 s before_intercept", "5 s before_intercept"
        )
    if mode == "tiny":
        block = block.replace("13.89 km", "0.3 km").replace(
            "20 s before_intercept", "25 s before_intercept"
        )
    if mode == "blind":
        # 导引头对空中目标完全失明；若仍命中，说明制导来自 uplink 而非导引头
        block = block.replace("ignore_domain land", "ignore_domain air")
    if mode in {"no_uplink", "no_uplink_blind"}:
        # 删除 weapon_manager 并让导引头常开：目标航迹只能来自弹载导引头
        block = block.replace("      off\n", "      on\n", 1)
        block = re.sub(
            r"\n   processor weapon_manager WSF_WEAPON_TRACK_PROCESSOR.*?end_processor",
            "",
            block,
            count=1,
            flags=re.S,
        )
        if mode == "no_uplink_blind":
            block = block.replace("ignore_domain land", "ignore_domain air")
    return inject_tracker(SEEKER_PATTERN + text.replace(PERFECT, block, 1))


def run_case(name: str, mode: str, maneuver: bool = False) -> dict:
    """跑单个变体并返回命中/PCA 摘要。"""
    work = _OUT_DIR / name
    (work / "output").mkdir(parents=True, exist_ok=True)
    (work / "main.txt").write_text(build_variant(mode, maneuver), encoding="utf-8")
    result = run_mission(work, timeout_sec=600)
    (work / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    evt = work / "output" / "events.evt"
    summary = parse_evt(evt) if evt.is_file() else None
    return {
        "case": name,
        "mission_ok": result.ok,
        "fires": len(summary.fires) if summary else 0,
        "hits": len(summary.hits) if summary else 0,
        "kills": len(summary.kills) if summary else 0,
        "pca": [record.__dict__ for record in parse_pca(result.output)],
        "errors": result.errors[:5],
        "elapsed_sec": round(result.elapsed_sec, 1),
    }


if __name__ == "__main__":
    report = [
        run_case("a_perfect", "perfect"),
        run_case("b_real_seeker", "real"),
        run_case("c_low_range", "low_range"),
        run_case("d_tiny_range", "tiny"),
        run_case("e_blind_seeker", "blind"),
        run_case("f_seeker_only", "no_uplink"),
        run_case("g_seeker_only_blind", "no_uplink_blind"),
        run_case("h1_maneuver_perfect", "perfect", True),
        run_case("h2_maneuver_seeker_only_blind", "no_uplink_blind", True),
        run_case("h3_maneuver_seeker_only", "no_uplink", True),
    ]
    out = _OUT_DIR / "report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
