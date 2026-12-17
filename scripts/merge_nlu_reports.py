"""把分批跑出来的 gold 报告合并成一份汇总。

gold 到 100 条以上后单次跑完要 20 分钟以上，容易被宿主中断；分 3–4 批跑、
每批写自己的报告，再用这个脚本合并。汇总口径与 `eval_nlu._aggregate` 一致。

用法：
    .venv/Scripts/python.exe scripts/merge_nlu_reports.py \
        workspace/nlu/s42-a workspace/nlu/s42-b --out workspace/nlu/s42-final
"""

import argparse
import json
from pathlib import Path


def _load(path: Path) -> dict:
    """读一份 report.json。"""
    return json.loads((path / "report.json").read_text(encoding="utf-8"))


def _summary(cases: list[dict]) -> dict:
    """按 `eval_nlu` 的口径重算汇总。"""
    supported = [c for c in cases if c["expected_status"] == "supported"]
    passed_expected = [c for c in cases if c["expected_status"] == "passed"]
    unsupported = [c for c in cases if c["expected_status"] == "unsupported"]
    runs = [run for item in cases for run in item.get("runs") or [item]]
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

    total_runs = sum(item.get("repeat", 1) for item in cases)
    passed_runs = sum(
        item.get("passes", int(item.get("case_ok", False))) for item in cases
    )
    return {
        "cases": len(cases),
        "repeat": max((item.get("repeat", 1) for item in cases), default=1),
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
        "flaky_cases": [item["id"] for item in cases if item.get("flaky")],
        "failed_at_k": [
            item["id"]
            for item in cases
            if not item.get("pass_at_k", item.get("case_ok", False))
        ],
        "approximated_cases": sum(
            1 for item in cases if item["expected_status"] == "approximated"
        ),
        "approximated_cases_unreported": sum(
            1
            for item in cases
            if item["expected_status"] == "approximated"
            and not item.get("approximation_reported")
        ),
        "unsupported_cases": len(unsupported),
        "unsupported_cases_silently_passed": sum(
            1 for item in unsupported if item.get("silent_unsupported")
        ),
        "by_kind": by_kind,
    }


def main() -> int:
    """解析参数、合并、写汇总报告。"""
    parser = argparse.ArgumentParser(prog="merge-nlu-reports")
    parser.add_argument("reports", nargs="+", help="分批的报告目录")
    parser.add_argument("--out", required=True, help="合并后的输出目录")
    args = parser.parse_args()

    cases: list[dict] = []
    seen: set[str] = set()
    for raw in args.reports:
        for case in _load(Path(raw)).get("cases", []):
            if case["id"] in seen:
                continue
            seen.add(case["id"])
            cases.append(case)
    summary = _summary(cases)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(
        json.dumps({"summary": summary, "cases": cases}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
