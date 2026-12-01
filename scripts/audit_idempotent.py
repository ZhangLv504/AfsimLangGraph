"""对全部 L2 固定输入逐 pass 执行两次，审计归一化幂等性。"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.build import _normalize
from afsim_lg.laydown.pipeline import PIPELINE, PASSES, run_pass
from afsim_lg.laydown.schema import Laydown

GOLDEN_DIR = ROOT / "tests" / "golden"


def _canonical(value):
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    return value


def _state(laydown: Laydown) -> dict:
    payload = _canonical(laydown.model_dump())
    payload["platforms"] = sorted(payload["platforms"], key=lambda item: item["name"])
    payload["auto_notes"] = sorted(Counter(payload["auto_notes"]).items())
    return payload


def audit(case_names: set[str] | None = None) -> dict:
    cases = json.loads((GOLDEN_DIR / "cases.json").read_text(encoding="utf-8"))
    results = []
    for case in cases:
        if case_names and case["name"] not in case_names:
            continue
        spec, spec_error = extract_requirement_spec(case["requirement"])
        if spec_error:
            raise ValueError(f"{case['name']} 需求事实抽取失败：{spec_error}")
        source = GOLDEN_DIR / "fixtures" / f"{case['name']}.json"
        base = Laydown.model_validate_json(source.read_text(encoding="utf-8"))
        for name in PIPELINE:
            first = base.model_copy(deep=True)
            run_pass(first, spec, PASSES[name])
            second = first.model_copy(deep=True)
            run_pass(second, spec, PASSES[name])
            before = _state(first)
            after = _state(second)
            changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
            results.append(
                {
                    "case": case["name"],
                    "pass": name,
                    "ok": not changed,
                    "changed": changed,
                }
            )
        first = base.model_copy(deep=True)
        _normalize(first, spec)
        second = first.model_copy(deep=True)
        _normalize(second, spec)
        before = _state(first)
        after = _state(second)
        changed = sorted(key for key in set(before) | set(after) if before.get(key) != after.get(key))
        results.append(
            {
                "case": case["name"],
                "pass": "<pipeline>",
                "ok": not changed,
                "changed": changed,
            }
        )
    failures = [item for item in results if not item["ok"]]
    return {
        "kind": "idempotence-audit",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "total": len(results),
        "failed": len(failures),
        "results": results,
    }


def write_report(report: dict, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# 归一化幂等审计",
        "",
        f"- 检查：{report['total']}；失败：{report['failed']}",
        "- 口径：固定输入逐 pass 连跑两次；平台按名排序，浮点保留 1e-6，auto_notes 按多重集比较。",
        "",
    ]
    if report["failed"]:
        lines.extend(["| 用例 | pass | 二次变化字段 |", "| --- | --- | --- |"])
        for item in report["results"]:
            if not item["ok"]:
                lines.append(
                    f"| {item['case']} | {item['pass']} | {'、'.join(item['changed'])} |"
                )
    else:
        lines.append("全部 pass 二次执行无变化。")
    path = output_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", dest="case_names")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    settings = get_settings()
    output_dir = args.output_dir
    if output_dir is None:
        output_dir = settings.workspace_root / "nlu" / f"{datetime.now():%Y%m%d-%H%M%S}-idempotent"
    elif not output_dir.is_absolute():
        output_dir = settings.project_root / output_dir
    report = audit(set(args.case_names) if args.case_names else None)
    path = write_report(report, output_dir)
    print(f"检查 {report['total']} 项，失败 {report['failed']}；报告：{path}")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
