"""验证 AFSIM IADS Battle Manager 的 IFF 权限过滤。"""

import argparse
import json
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from probe_iads import _event_rows
from afsim_lg.afsim.runner import extract_link_warnings, run_mission
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown

REQUIREMENT = (
    "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、"
    "1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；"
    "蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒"
)
FIRST_INSTANCE = "platform red_iads_cmdr RED_IADS_CMDR"
CONTACTS = {
    "green_ucav": ("green", 34000),
    "red_ucav": ("red", 36000),
    "white_ucav": ("white", 38000),
}
VARIANTS = {
    "hostiles": {
        "policy": {"hostiles": "true", "friendlies": "false", "neutrals": "false", "unknowns": "false"},
        "allowed": "blue_ucav",
        "forbidden": ("green_ucav",),
        "contacts": ("green_ucav",),
        "sensor": None,
        "required": True,
    },
    "neutrals": {
        "policy": {"hostiles": "false", "friendlies": "false", "neutrals": "true", "unknowns": "false"},
        "allowed": "green_ucav",
        "forbidden": ("blue_ucav",),
        "contacts": ("green_ucav",),
        "sensor": None,
        "required": True,
    },
    "friendlies": {
        "policy": {"hostiles": "false", "friendlies": "true", "neutrals": "false", "unknowns": "false"},
        "allowed": "red_ucav",
        "forbidden": ("blue_ucav",),
        "contacts": ("red_ucav",),
        "sensor": "all",
        "required": True,
    },
    "unknowns": {
        "policy": {"hostiles": "false", "friendlies": "false", "neutrals": "false", "unknowns": "true"},
        "allowed": "white_ucav",
        "forbidden": ("blue_ucav",),
        "contacts": ("white_ucav",),
        "sensor": None,
        "required": False,
    },
}


def _base_main() -> str:
    spec, error = extract_requirement_spec(REQUIREMENT)
    if error:
        raise RuntimeError(error)
    laydown = Laydown(platforms=[])
    run_pipeline(laydown, spec)
    return render(laydown)["main.txt"]


def _block(text: str, header: str, end: str) -> str:
    start = text.index(header)
    stop = text.index(end, start) + len(end)
    return text[start:stop]


def _add_iff_mapping(main: str) -> str:
    mapping = """iff_mapping
   side red
      reports friend for_side red
      reports foe for_side blue
      reports neutral for_side green
   end_side
end_iff_mapping"""
    marker = "platform_type RED_IADS_CMDR"
    return main.replace(marker, mapping + "\n\n" + marker, 1)


def _polar(alt_ft: int) -> str:
    return f"""platform {{name}} UCAV
   side {{side}}
   commander SELF
   route
      position 33:55:26.00n 123:20:11.46e altitude {alt_ft} ft msl speed 460 kts
      position 33:55:26.00n 114:39:48.54e altitude {alt_ft} ft msl speed 400 kts
   end_route
end_platform"""


def _patch_policy(main: str, policy: dict[str, str]) -> str:
    for key, value in policy.items():
        main, count = re.subn(
            rf"(\b{key}\s+)(true|false)", rf"\g<1>{value}", main, count=1
        )
        if count != 1:
            raise RuntimeError(f"engage_iff_permissions 缺少 {key}")
    return main


def _build_variant(base: str, name: str) -> str:
    spec = VARIANTS[name]
    main = _patch_policy(base, spec["policy"])
    extra = []
    if spec["sensor"] == "all":
        extra.append(_block(base, "platform_type RED_EW_RADAR", "end_platform_type").replace(
            "platform_type RED_EW_RADAR", "platform_type RED_EW_ALL"
        ).replace("      ignore_same_side\n", ""))
    if extra:
        main = main.replace(FIRST_INSTANCE, "\n\n".join(extra) + "\n\n" + FIRST_INSTANCE, 1)
    instances = []
    if spec["sensor"] == "all":
        instances.append(
            "platform red_ew_all RED_EW_ALL\n   side red\n   commander red_iads_cmdr\n"
            "   position 34:00:00.00n 119:00:00.00e altitude 0 m msl\nend_platform"
        )
    for contact in spec["contacts"]:
        side, alt_ft = CONTACTS[contact]
        instances.append(_polar(alt_ft).format(name=contact, side=side))
    return main.replace("event_output", "\n\n".join(instances) + "\n\nevent_output", 1)


def _targets(rows, event: str) -> list[str]:
    targets: list[str] = []
    for row in rows:
        if row["event"] != event:
            continue
        tokens = row["rest"].split()
        if event == "BM_SENSOR_CUE" and len(tokens) >= 4:
            targets.append(tokens[3])
        elif len(tokens) >= 2:
            targets.append(tokens[1])
    return targets


def _run_variant(base: str, output: Path, name: str) -> dict:
    case = output / name
    if case.exists():
        raise FileExistsError(case)
    (case / "output").mkdir(parents=True)
    (case / "main.txt").write_text(_build_variant(base, name), encoding="utf-8")
    result = run_mission(case, timeout_sec=300)
    (case / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    evt = case / "output" / "events.evt"
    rows = _event_rows(evt) if evt.is_file() else []
    assignments = _targets(rows, "BM_ASSIGNMENT_CREATION")
    fires = _targets(rows, "WEAPON_FIRED")
    cues = _targets(rows, "BM_SENSOR_CUE")
    spec = VARIANTS[name]
    checks = {
        "mission_ok": result.ok and not result.errors,
        "no_link_warnings": not extract_link_warnings(result.output),
        "allowed_assigned": spec["allowed"] in assignments,
        "forbidden_not_assigned": not any(item in spec["forbidden"] for item in assignments),
        "forbidden_not_fired": not any(item in spec["forbidden"] for item in fires),
    }
    summary = {
        "passed": all(checks.values()),
        "verified": all(checks.values()),
        "required": spec["required"],
        "checks": checks,
        "policy": spec["policy"],
        "allowed": spec["allowed"],
        "forbidden": list(spec["forbidden"]),
        "assignments": assignments,
        "fires": fires,
        "cues": cues,
        "mission": {
            "ok": result.ok,
            "exit_code": result.exit_code,
            "errors": result.errors,
            "sim_end_sec": result.sim_end_sec,
        },
    }
    (case / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="新的探针目录；已存在时拒绝覆盖",
    )
    args = parser.parse_args()
    base = _add_iff_mapping(_base_main())
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    summary = {
        "requirement": REQUIREMENT,
        "variants": {
            name: _run_variant(base, output, name)
            for name in VARIANTS
        },
    }
    summary["passed"] = all(
        item["passed"]
        for name, item in summary["variants"].items()
        if VARIANTS[name]["required"]
    )
    summary["unknown_verified"] = summary["variants"]["unknowns"]["verified"]
    summary["notes"] = (
        "BM 权限只证明是否创建分配；默认 WSF_WEAPONS_MANAGER_SAM 对非 hostile 目标"
        "不执行自防御开火，因此 neutral/friendly 的验收看分配而不是发射。"
        "unknowns 没有在官方 EW 航迹上得到分配，保持未证实。"
    )
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
