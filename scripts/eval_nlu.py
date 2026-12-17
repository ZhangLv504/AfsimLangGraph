"""按人工 gold 评估当前部署态链路的覆盖率。

这个脚本只回答一个问题：**用户明确写下的实体、数量、装备、位置、时长、波次，
有多少真正落进了 `Laydown`。** 它不是 pytest 用例，也不替代 `mission.exe`
运行；每个案例都会真实跑一次 `deploy`，把工程、事件和检查项留在
`workspace/runs/nlu-<id>/`。

用法：
    .venv/Scripts/python.exe scripts/eval_nlu.py
    .venv/Scripts/python.exe scripts/eval_nlu.py --case g01-patrol-awacs
    .venv/Scripts/python.exe scripts/eval_nlu.py --limit 3
    .venv/Scripts/python.exe scripts/eval_nlu.py --repeat 3

`--repeat N` 会把每条需求重复跑 N 次，用来把“稳定”变成 pass@N 数字：
一次通过率只说明运气，pass@N 才说明模型波动有多大。

gold 格式见 `tests/nlu/gold.json`；分母来自人工标注，不来自模型输出。
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

# 直接以 `python scripts/eval_nlu.py` 运行时，sys.path[0] 是 scripts/，
# 需要把项目根加回来，否则 `afsim_lg` 不可见。
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.build import deploy
from afsim_lg.laydown.render import resolve_routes, wave_gaps
from afsim_lg.laydown.roles import role_by_name
from afsim_lg.laydown.schema import Laydown, PlatformSpec


def _load_gold(path: Path) -> list[dict]:
    """读取 gold 文件并返回案例列表。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise ValueError("gold 文件缺少 cases 数组")
    return cases


def _role_of(platform: PlatformSpec) -> str | None:
    """平台角色：优先显式字段，其次从英文名推断。"""
    if platform.role:
        return platform.role
    role = role_by_name(platform.name)
    return role.key if role else None


def _match(laydown: Laydown, expected: dict) -> PlatformSpec | None:
    """按阵营 + 角色/型号找匹配平台；多个候选取第一条。"""
    candidates = _match_all(laydown, expected)
    return candidates[0] if candidates else None


def _match_all(laydown: Laydown, expected: dict) -> list[PlatformSpec]:
    """按阵营 + 角色/型号取全部匹配平台。

    模型偶尔把“2 架战斗机”写成两条各 1 架的平台声明；渲染后实例数等价，
    所以数量要按同型声明求和，而不是只看第一条。
    """
    candidates = [p for p in laydown.platforms if p.side == expected["side"]]
    model = expected.get("model")
    if model:
        candidates = [p for p in candidates if p.model == model]
    role = expected.get("role")
    if role:
        candidates = [p for p in candidates if _role_of(p) == role]
    return candidates


def _has_item(platform: PlatformSpec, item: str) -> bool:
    """commander 等价于带 comm，与渲染器的口径一致。"""
    return item in platform.equipment or (item == "comm" and platform.commander)


def _check(kind: str, ok: bool, detail: str) -> dict:
    """统一的检查项结构。"""
    return {"kind": kind, "ok": bool(ok), "detail": detail}


def _bearing(route: list) -> float | None:
    """航路首段方位角；不足两点返回 None。"""
    if len(route) < 2:
        return None
    from afsim_lg.laydown.build import _point_bearing

    return _point_bearing(
        route[0].lat, route[0].lon, route[1].lat, route[1].lon
    )


def _angle_diff(a: float, b: float) -> float:
    """两个方位角的最小差值（0–180）。"""
    return abs((a - b + 180.0) % 360.0 - 180.0)


def _evaluate_case(case: dict, run_id: str) -> dict:
    """跑一次 deploy 并逐项比对 gold。"""
    result: dict = {
        "id": case["id"],
        "requirement": case["requirement"],
        "expected_status": case.get("expected_status", "supported"),
        "checks": [],
        "unsupported_items": case.get("unsupported_items", []),
        "unsupported_reported": False,
        "approximation_reported": False,
        "capabilities": {},
        "status": "error",
        "parse_error": "",
        "mission_ok": False,
        "run_dir": "",
        # 单例抛异常时结果会提前返回，报告里仍要有覆盖率字段，
        # 否则一条异常会让整份报告写不出来（历史上踩过）
        "coverage": 0.0,
    }
    mode = "laydown"
    try:
        spec, _ = extract_requirement_spec(case["requirement"])
        has_behavior = bool(spec.controlled_tactics) or any(
            item.kind == "behavior" for item in spec.residual
        )
        mode = "tactic" if has_behavior else "laydown"
        report = deploy(
            case["requirement"],
            run_id=run_id,
            mode=mode,
        )
        laydown = Laydown.model_validate(report["laydown"])
    except Exception as exc:  # noqa: BLE001 - 单例异常不能中断整批
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    capabilities = report.get("capabilities") or {}
    result.update(
        {
            "status": report.get("status", "error"),
            "parse_error": report.get("parse_error", ""),
            "mission_ok": bool(report.get("mission", {}).get("ok")),
            "run_dir": report.get("run_dir", ""),
            "attempts": report.get("attempts", 0),
            "capabilities": capabilities,
            "route_mode": mode,
            "behavior_mode": (report.get("behavior") or {}).get("mode", ""),
            "behavior_resolution": (report.get("behavior") or {}).get("resolution", ""),
            "behavior_error": (report.get("behavior") or {}).get("error", ""),
            "behavior_checks_ok": all(
                check.get("ok", False)
                for check in report.get("checks") or []
                if str(check.get("name") or "").startswith("行为")
            ),
            "behavior_residual": report.get("behavior_residual") or {},
            "unsupported_reported": bool(capabilities.get("unsupported")),
            "approximation_reported": bool(capabilities.get("approximated")),
        }
    )

    checks: list[dict] = []

    expected_sides = case.get("sides") or []
    actual_sides = set(laydown.sides)
    missing_sides = [s for s in expected_sides if s not in actual_sides]
    checks.append(
        _check(
            "sides",
            not missing_sides,
            f"缺少阵营 {missing_sides}" if missing_sides else "阵营齐全",
        )
    )

    for expected in case.get("entities", []):
        matched = _match_all(laydown, expected)
        label = f"{expected['side']}/{expected.get('model') or expected.get('role')}"
        if not matched:
            checks.append(_check("entity", False, f"{label} 未找到"))
            checks.append(_check("quantity", False, f"{label} 无平台可比"))
            continue
        actual_count = sum(platform.count for platform in matched)
        checks.append(
            _check("entity", True, f"{label} 已存在（{len(matched)} 条声明）")
        )
        checks.append(
            _check(
                "quantity",
                actual_count == expected["count"],
                f"{label} 需求 {expected['count']}，实际 {actual_count}"
                + (f"（{len(matched)} 条声明合计）" if len(matched) > 1 else ""),
            )
        )

    for expected in case.get("equipment", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        missing = [
            item for item in expected["items"] if platform is None or not _has_item(platform, item)
        ]
        checks.append(
            _check(
                "equipment",
                not missing,
                f"{label} 缺少 {missing}" if missing else f"{label} 装备齐全",
            )
        )

    for expected in case.get("absent_equipment", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        present = [
            item
            for item in expected["items"]
            if platform is not None and _has_item(platform, item)
        ]
        checks.append(
            _check(
                "absent_equipment",
                not present,
                f"{label} 不应携带 {present}" if present else f"{label} 未携带 {expected['items']}",
            )
        )

    routes = resolve_routes(laydown)
    for expected in case.get("positions", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        route = routes.get(platform.name) if platform else None
        if not route:
            checks.append(_check("position", False, f"{label} 没有航路/位置"))
            continue
        point = route[0]
        failures: list[str] = []
        tol_deg = expected.get("tol_deg", 0.25)
        if expected.get("lat") is not None and abs(point.lat - expected["lat"]) > tol_deg:
            failures.append(f"lat {point.lat:.3f}≠{expected['lat']}")
        if expected.get("lon") is not None and abs(point.lon - expected["lon"]) > tol_deg:
            failures.append(f"lon {point.lon:.3f}≠{expected['lon']}")
        if expected.get("alt_m") is not None:
            alt_tol = max(500.0, abs(expected["alt_m"]) * 0.1)
            if abs(point.alt_m - expected["alt_m"]) > alt_tol:
                failures.append(f"alt {point.alt_m:g}≠{expected['alt_m']}")
        if expected.get("speed_kts") is not None and point.speed_kts is not None:
            if abs(point.speed_kts - expected["speed_kts"]) > 0.1 * expected["speed_kts"]:
                failures.append(f"speed {point.speed_kts:g}≠{expected['speed_kts']}")
        checks.append(_check("position", not failures, "；".join(failures) or "位置一致"))

    if case.get("duration_sec") is not None:
        expected = float(case["duration_sec"])
        checks.append(
            _check(
                "duration",
                abs(laydown.duration_sec - expected) <= 1.0,
                f"需求 {expected:g}s，实际 {laydown.duration_sec:g}s",
            )
        )

    for expected in case.get("waves", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        if platform is None:
            checks.append(_check("wave", False, f"{label} 未找到"))
            continue
        gaps = wave_gaps(platform) or ([platform.wave_interval_sec] if platform.wave_interval_sec else [])
        ok = platform.wave_count == expected["count"] and (
            not expected.get("interval_sec")
            or any(abs(gap - expected["interval_sec"]) <= 1.0 for gap in gaps)
        )
        if expected.get("start_sec") is not None:
            ok = ok and abs(platform.wave_start_sec - expected["start_sec"]) <= 1.0
        checks.append(
            _check(
                "wave",
                ok,
                f"{label} 需求 {expected['count']} 批/间隔 {expected.get('interval_sec')}s"
                f"/首批 {expected.get('start_sec')}s，"
                f"实际 {platform.wave_count} 批/{gaps}/首批 {platform.wave_start_sec:g}s",
            )
        )

    for expected in case.get("spacing", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        ok = platform is not None and abs(platform.spacing_km - expected["km"]) <= 0.1
        checks.append(
            _check(
                "spacing",
                ok,
                f"{label} 需求 {expected['km']} km，实际 "
                f"{platform.spacing_km if platform else '无平台'} km",
            )
        )

    for expected in case.get("weapon", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        if platform is None:
            checks.append(_check("weapon", False, f"{label} 未找到"))
            continue
        ok = platform.weapon_quantity == expected["quantity"] and (
            expected.get("range_km") is None
            or (
                platform.weapon_range_km is not None
                and abs(platform.weapon_range_km - expected["range_km"]) <= 0.2 * expected["range_km"]
            )
        )
        checks.append(
            _check(
                "weapon",
                ok,
                f"{label} 需求 {expected['quantity']} 枚/"
                f"{expected.get('range_km')} km，实际 {platform.weapon_quantity} 枚/"
                f"{platform.weapon_range_km} km",
            )
        )

    for expected in case.get("radar_range", []):
        want = float(expected["km"])
        actual = laydown.radar_range_km
        ok = actual is not None and abs(actual - want) <= 0.1 * want
        checks.append(
            _check(
                "radar_range",
                ok,
                f"需求探测距离 {want:g} km，实际 "
                f"{f'{actual:g} km' if actual is not None else '未表达'}",
            )
        )

    for expected in case.get("commander", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        ok = platform is not None and bool(platform.commander)
        checks.append(
            _check(
                "commander",
                ok,
                f"{label} 需求指挥节点，实际 "
                f"{'是' if ok else '否'}",
            )
        )

    for expected in case.get("heading", []):
        platform = _match(laydown, expected)
        label = f"{expected['side']}/{expected.get('role')}"
        route = routes.get(platform.name) if platform else None
        actual = _bearing(route) if route else (platform.heading_deg if platform else None)
        ok = actual is not None and _angle_diff(actual, expected["deg"]) <= 15.0
        checks.append(
            _check(
                "heading",
                ok,
                f"{label} 需求 {expected['deg']:g}°，实际 "
                f"{f'{actual:.0f}°' if actual is not None else '未表达'}",
            )
        )

    # 区域尺寸当前不解析：gold 标 approximated 时显式记一条失败，
    # 避免报告里出现“100% 覆盖”的假象。
    area = case.get("patrol_area_km")
    if area:
        checks.append(
            _check(
                "area",
                False,
                f"需求区域 {area[0]:g}×{area[1]:g} km，"
                "当前只生成按速度/时长估算的闭环，未按尺寸校验",
            )
        )

    result["checks"] = checks
    result["coverage"] = (
        round(sum(1 for check in checks if check["ok"]) / len(checks), 3)
        if checks
        else 1.0
    )
    result["silent_unsupported"] = (
        result["expected_status"] == "unsupported" and result["status"] == "passed"
    )
    return result


def _case_ok(case: dict, result: dict) -> bool:
    """判断一次运行是否达到该案例的预期，不只看 status。

    supported 要求“系统声称通过且逐项对齐”；approximated / unsupported
    要求“系统如实报告”，否则算静默失真。
    """
    expected = case.get("expected_status", "supported")
    if expected == "passed":
        # 历史 gold 用 passed 直接标注“应 overall 通过”：必须真的 passed、引擎跑通且全项对齐
        return (
            result.get("status") == "passed"
            and bool(result.get("mission_ok"))
            and all(check["ok"] for check in result.get("checks", []))
        )
    if expected == "supported":
        return result.get("status") == "passed" and all(
            check["ok"] for check in result.get("checks", [])
        )
    if expected == "approximated":
        return (
            bool(result.get("approximation_reported"))
            and bool(result.get("mission_ok"))
            and not result.get("behavior_error")
            and result.get("behavior_checks_ok", True)
        )
    return bool(result.get("unsupported_reported")) and not result.get(
        "silent_unsupported"
    )


def _run_case(case: dict, repeat: int, prefix: str = "nlu") -> dict:
    """把一条需求跑 `repeat` 次，返回首次结果 + 重复统计。

    顶层字段沿用首次运行，报告里其余章节（逐案例表、近似项、静默项）
    不必感知重复；重复信息只放在 `runs` 与 `passes` / `pass_at_k`。
    """
    runs: list[dict] = []
    for index in range(1, repeat + 1):
        suffix = f"-r{index}" if repeat > 1 else ""
        runs.append(_evaluate_case(case, f"{prefix}-{case['id']}{suffix}"))

    merged = dict(runs[0])
    oks = [_case_ok(case, run) for run in runs]
    merged.update(
        {
            "runs": runs,
            "repeat": repeat,
            "passes": sum(oks),
            "pass_at_k": any(oks),
            "case_ok": oks[0],
            # 同一需求多次运行结论不一致，说明模型抽取有波动，值得单独列出
            "flaky": len(set(oks)) > 1,
            "statuses": [run.get("status", "error") for run in runs],
        }
    )
    return merged


def _aggregate(results: list[dict]) -> dict:
    """按能力状态与检查类型汇总；重复运行时按全部次数统计项覆盖率。"""
    supported = [r for r in results if r["expected_status"] == "supported"]
    passed_expected = [r for r in results if r["expected_status"] == "passed"]
    unsupported = [r for r in results if r["expected_status"] == "unsupported"]
    # 每条案例可能跑了多次；by_kind 与覆盖率都按“次数”统计，避免重复运行被折叠
    runs = [run for item in results for run in item.get("runs") or [item]]

    by_kind: dict[str, dict[str, int]] = {}
    for run in runs:
        for check in run.get("checks", []):
            bucket = by_kind.setdefault(check["kind"], {"total": 0, "ok": 0})
            bucket["total"] += 1
            bucket["ok"] += int(check["ok"])

    def ratio(items: list[dict]) -> float:
        total = sum(len(run.get("checks", [])) for run in items)
        ok = sum(1 for run in items for check in run.get("checks", []) if check["ok"])
        return round(ok / total, 3) if total else 1.0

    repeat = max((item.get("repeat", 1) for item in results), default=1)
    total_runs = sum(item.get("repeat", 1) for item in results)
    passed_runs = sum(item.get("passes", int(item.get("case_ok", False))) for item in results)

    return {
        "cases": len(results),
        "repeat": repeat,
        "total_runs": total_runs,
        "case_run_pass_rate": round(passed_runs / total_runs, 3) if total_runs else 1.0,
        "supported_cases": len(supported),
        "supported_cases_passed": sum(
            1 for item in supported if item.get("case_ok", item["status"] == "passed")
        ),
        "supported_cases_passed_at_k": sum(
            1 for item in supported if item.get("pass_at_k", item.get("case_ok", False))
        ),
        "supported_item_coverage": ratio(supported),
        "passed_cases": len(passed_expected),
        "passed_cases_passed": sum(
            1
            for item in passed_expected
            if item.get("case_ok", item["status"] == "passed")
        ),
        "passed_cases_passed_at_k": sum(
            1
            for item in passed_expected
            if item.get("pass_at_k", item.get("case_ok", False))
        ),
        "flaky_cases": [
            item["id"] for item in results if item.get("flaky")
        ],
        "failed_at_k": [
            item["id"]
            for item in results
            if not item.get("pass_at_k", item.get("case_ok", False))
        ],
        "approximated_cases": sum(
            1 for item in results if item["expected_status"] == "approximated"
        ),
        "approximated_cases_unreported": sum(
            1
            for item in results
            if item["expected_status"] == "approximated"
            and not item.get("approximation_reported")
        ),
        "unsupported_cases": len(unsupported),
        "unsupported_cases_silently_passed": sum(
            1 for item in unsupported if item.get("silent_unsupported")
        ),
        "by_kind": by_kind,
    }


def _write_report(out_dir: Path, gold_path: Path, results: list[dict], summary: dict) -> None:
    """写 report.json 与 report.md。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(
        json.dumps(
            {"gold": str(gold_path), "summary": summary, "cases": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    lines = [
        "# 需求覆盖率基线",
        "",
        f"- gold：`{gold_path}`",
        f"- 案例数：{summary['cases']}，每条重复 {summary['repeat']} 次"
        f"（共 {summary['total_runs']} 次运行）",
        f"- supported 案例：{summary['supported_cases']}，"
        f"首次全项通过 {summary['supported_cases_passed']}，"
        f"pass@{summary['repeat']} {summary['supported_cases_passed_at_k']}",
        f"- 单次运行平均通过率：{summary['case_run_pass_rate']:.0%}",
        f"- supported 项覆盖率：{summary['supported_item_coverage']:.0%}",
        f"- expected=passed 案例：{summary['passed_cases']}，"
        f"首次全项通过 {summary['passed_cases_passed']}，"
        f"pass@{summary['repeat']} {summary['passed_cases_passed_at_k']}",
        f"- approximated 案例：{summary['approximated_cases']}，"
        f"未报告近似 {summary['approximated_cases_unreported']}",
        f"- unsupported 案例：{summary['unsupported_cases']}，"
        f"静默通过 {summary['unsupported_cases_silently_passed']}",
        "",
        "## 按检查类型",
        "",
        "| 类型 | 通过 / 总数 |",
        "| --- | --- |",
    ]
    for kind, bucket in sorted(summary["by_kind"].items()):
        lines.append(f"| {kind} | {bucket['ok']} / {bucket['total']} |")

    lines += [
        "",
        "## 逐案例",
        "",
        "| 案例 | 预期 | 通过 | 系统状态 | mission | 覆盖率 | 未通过项 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for result in results:
        failed = [
            f"{check['kind']}: {check['detail']}"
            for check in result["checks"]
            if not check["ok"]
        ]
        if result.get("error"):
            failed.insert(0, f"异常: {result['error'][:120]}")
        lines.append(
            f"| {result['id']} | {result['expected_status']} | "
            f"{result.get('passes', 0)}/{result.get('repeat', 1)} | "
            f"{result['status']} | "
            f"{'ok' if result['mission_ok'] else 'fail'} | "
            f"{result.get('coverage', 0.0):.0%} | {'<br>'.join(failed) or '—'} |"
        )

    flaky = [r for r in results if r.get("flaky")]
    if flaky:
        lines += ["", "## 波动案例", ""]
        for result in flaky:
            lines.append(
                f"- `{result['id']}`：{result.get('passes')}/{result.get('repeat')} 次通过，"
                f"各次状态 {result.get('statuses')}；需求：{result['requirement']}"
            )

    failed_at_k = [r for r in results if not r.get("pass_at_k", r.get("case_ok", False))]
    if failed_at_k:
        lines += ["", "## 重复运行仍未通过", ""]
        for result in failed_at_k:
            lines.append(f"- `{result['id']}`：{result.get('passes', 0)}/{result.get('repeat', 1)} 次")

    approximated = [r for r in results if r["expected_status"] == "approximated"]
    if approximated:
        lines += ["", "## 近似项", ""]
        for result in approximated:
            items = "、".join(result["unsupported_items"]) or "—"
            lines.append(
                f"- `{result['id']}`：预期 approximated，系统 `{result['status']}`；"
                f"近似内容：{items}"
            )

    silent = [r for r in results if r.get("silent_unsupported")]
    if silent:
        lines += ["", "## 静默不支持", ""]
        for result in silent:
            lines.append(
                f"- `{result['id']}`：预期 unsupported，系统 `status=passed`，"
                f"未报告：{'、'.join(result['unsupported_items']) or '—'}"
            )

    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """解析参数、逐案评估并写报告。"""
    parser = argparse.ArgumentParser(prog="eval-nlu")
    parser.add_argument("--gold", default="tests/nlu/gold.json")
    parser.add_argument("--out", help="报告目录；默认 workspace/nlu/<时间>")
    parser.add_argument("--case", action="append", dest="case_ids", help="只跑指定 id，可重复")
    parser.add_argument("--limit", type=int, help="只跑前 N 条")
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="每条需求重复运行次数，用来算 pass@N；默认 1",
    )
    parser.add_argument(
        "--run-prefix",
        default="nlu",
        help="运行目录前缀（workspace/runs/<前缀>-<id>），避免覆盖已有证据",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat 至少为 1")

    settings = get_settings()
    root = settings.project_root
    gold_path = Path(args.gold)
    if not gold_path.is_absolute():
        gold_path = root / gold_path
    cases = _load_gold(gold_path)
    if args.case_ids:
        wanted = set(args.case_ids)
        cases = [case for case in cases if case["id"] in wanted]
    if args.limit:
        cases = cases[: args.limit]

    out_dir = Path(args.out) if args.out else settings.workspace_root / "nlu" / datetime.now().strftime("%Y%m%d-%H%M%S")
    if not out_dir.is_absolute():
        out_dir = root / out_dir

    results: list[dict] = []
    for index, case in enumerate(cases, 1):
        print(
            f"[{index}/{len(cases)}] {case['id']}"
            f"{f' ×{args.repeat}' if args.repeat > 1 else ''}",
            file=sys.stderr,
            flush=True,
        )
        results.append(_run_case(case, args.repeat, args.run_prefix))

    summary = _aggregate(results)
    _write_report(out_dir, gold_path, results, summary)
    print(
        json.dumps(
            {"summary": summary, "out": str(out_dir)},
            ensure_ascii=False,
            indent=2,
        )
    )
    supported_ok = summary["supported_cases"] == summary["supported_cases_passed_at_k"]
    passed_ok = summary["passed_cases"] == summary["passed_cases_passed_at_k"]
    return 0 if supported_ok and passed_ok else 1


if __name__ == "__main__":
    sys.exit(main())
