"""生成或核对不依赖模型与 mission.exe 的渲染快照。"""

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from afsim_lg.acceptance.checks import evaluate
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.blueprint.compose import render_blueprint
from afsim_lg.afsim_ir import validate_ir
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.build import (
    _check,
    _contract_of,
    _effect_checks,
    _equipment_checks,
    _files_text,
    _geometry_checks,
    _physical_checks,
    _requirement_checks,
    _speed_event_checks,
)
from afsim_lg.laydown.render import render, resolve_routes
from afsim_lg.laydown.schema import Laydown

GOLDEN_DIR = ROOT / "tests" / "golden"
CASES_PATH = GOLDEN_DIR / "cases.json"
SNAPSHOTS_PATH = GOLDEN_DIR / "snapshots.json"
FIXTURES_DIR = GOLDEN_DIR / "fixtures"


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _resolve_path(path: Path) -> Path:
    return path if path.is_absolute() else ROOT / path


def collect_report(report_path: Path) -> list[dict]:
    report_path = _resolve_path(report_path)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    cases: list[dict] = []
    for result in report["results"]:
        run_dir = _resolve_path(Path(result["run_dir"]))
        fixture_name = f"{result['name']}.json"
        shutil.copyfile(run_dir / "laydown.json", FIXTURES_DIR / fixture_name)
        behavior_source = run_dir / "behavior.txt"
        behavior_fixture = None
        if behavior_source.is_file():
            behavior_fixture = f"{result['name']}.behavior.txt"
            shutil.copyfile(behavior_source, FIXTURES_DIR / behavior_fixture)
        cases.append(
            {
                "name": result["name"],
                "requirement": result["requirement"],
                "route": result["route"],
                "behavior_fixture": behavior_fixture,
                "source_report": report_path.relative_to(ROOT).as_posix(),
                "run_id": result["run_id"],
            }
        )
    return cases


def build_snapshot(case: dict) -> dict:
    fixture_path = FIXTURES_DIR / f"{case['name']}.json"
    laydown = Laydown.model_validate_json(fixture_path.read_text(encoding="utf-8"))
    if case["route"] == "blueprint":
        files = render_blueprint(laydown)
    elif case["route"] in {"laydown", "laydown+behavior"}:
        files = render(laydown)
    else:
        raise ValueError(f"未知快照路由：{case['route']}")

    if case.get("behavior_fixture"):
        behavior_path = FIXTURES_DIR / case["behavior_fixture"]
        fragment = behavior_path.read_text(encoding="utf-8")
        files["behavior.txt"] = fragment
        files["main.txt"] = merge_behavior(files["main.txt"], fragment)

    ir_errors = validate_ir(files.ir) if hasattr(files, "ir") else []
    static_errors = (
        ir_errors
        + check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_instance_components(files)
    )
    if static_errors:
        raise ValueError(f"{case['name']} 静态检查失败：{static_errors}")

    routes = resolve_routes(laydown)
    spec, _ = extract_requirement_spec(case["requirement"])
    contract = _contract_of(laydown)
    checks, _ = evaluate(contract, _files_text(files), None)
    checks += _requirement_checks(spec, laydown)
    checks += _equipment_checks(spec, laydown)
    checks += _physical_checks(laydown, routes)
    checks += _geometry_checks(spec, laydown, routes)
    checks += _effect_checks(case["requirement"], laydown, {})
    checks += _speed_event_checks(spec, laydown)
    if laydown.auto_notes:
        checks.append(_check("结构归一化", True, "；".join(laydown.auto_notes)))

    return {
        "files": files,
        "statics": static_errors,
        "contract": contract.model_dump(),
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="显式写入或更新快照")
    parser.add_argument("--from-report", type=Path, help="从回归 report.json 采集输入")
    args = parser.parse_args()

    if args.from_report and not args.write:
        parser.error("--from-report 必须与 --write 一起使用")
    if args.write:
        FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
        if args.from_report:
            _write_json(CASES_PATH, collect_report(args.from_report))

    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    snapshots = {case["name"]: build_snapshot(case) for case in cases}
    if args.write:
        _write_json(SNAPSHOTS_PATH, {"version": 1, "cases": snapshots})
        print(f"已写入 {len(snapshots)} 份快照：{SNAPSHOTS_PATH.relative_to(ROOT)}")
        return 0

    expected = json.loads(SNAPSHOTS_PATH.read_text(encoding="utf-8"))["cases"]
    changed = [name for name in snapshots if snapshots[name] != expected.get(name)]
    missing = sorted(set(expected) - set(snapshots))
    if changed or missing:
        print("快照不一致：" + "、".join(changed + missing))
        print("确认是有意变更后运行：python scripts/update_golden.py --write")
        return 1
    print(f"{len(snapshots)} 份快照一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
