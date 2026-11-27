"""对照 124 条 gold 评估影子 RequirementSpec 的单位数量事实。

用法：
    .venv/Scripts/python.exe scripts/compare_spec.py
    .venv/Scripts/python.exe scripts/compare_spec.py --limit 3
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import (
    RequirementSpec,
    aggregate_unit_counts,
    extract_requirement_spec,
    write_requirement_spec,
)
from afsim_lg.laydown.build import (
    _declared_role_counts,
    _declared_units,
    _organization_plans,
)

ALLOWED_CATEGORIES = {"none", "现有规则漏", "spec 抽错", "口径差异", "待人工归因"}
REVIEWED_CATEGORIES = {"现有规则漏", "spec 抽错", "口径差异"}
REVIEW_PATH = PROJECT_ROOT / "tests/nlu/spec_review.json"


def _load_gold(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise ValueError("gold 文件缺少 cases 数组")
    return cases


def _load_review(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("spec_review.json 必须是对象")
    return data


def _gold_counts(case: dict) -> dict[tuple[str, str, str | None], int] | None:
    entities = case.get("entities") or []
    if not entities:
        return None
    counts: dict[tuple[str, str, str | None], int] = {}
    for entity in entities:
        key = (entity["side"], entity["role"], entity.get("model"))
        counts[key] = counts.get(key, 0) + int(entity["count"])
    return counts


def _rule_counts(requirement: str) -> dict[tuple[str, str, str | None], int]:
    counts: dict[tuple[str, str, str | None], int] = {}
    for side, role, model, count in _declared_units(requirement):
        key = (side, role, model)
        counts[key] = counts.get(key, 0) + count
    return counts


def _normalize_org_counts(
    requirement: str,
    spec: RequirementSpec,
    counts: dict[tuple[str | None, str, str | None], int],
) -> tuple[dict[tuple[str | None, str, str | None], int], list[str]]:
    """仅在比较器里按来源区间绑定“每连 N 辆”，不改写 L1 spec。"""
    normalized = dict(counts)
    labels: list[str] = []
    plans = _organization_plans(requirement)
    limits = [
        plans[index + 1].span[0] if index + 1 < len(plans) else len(requirement)
        for index in range(len(plans))
    ]
    matched_plans: dict[tuple[str, str, str | None], list] = {}
    for index, plan in enumerate(plans):
        key = (plan.side, plan.role_key, None)
        limit = limits[index]
        matched = any(
            unit.side == plan.side
            and unit.role_key == plan.role_key
            and unit.model_key is None
            and unit.per_unit == plan.per_company
            and unit.ref.start < limit
            and unit.ref.end > plan.span[0]
            for unit in spec.units
        )
        if matched:
            matched_plans.setdefault(key, []).append(plan)
            labels.append(
                f"{plan.side}/{plan.role_key}: 来源[{plan.span[0]}:{limit}) "
                f"每连 {plan.per_company} → {plan.total}"
            )
    for key, matched in matched_plans.items():
        normalized[key] = normalized.get(key, 0) + sum(plan.total for plan in matched)
    return normalized, labels


def _count_rows(counts: dict) -> list[dict]:
    return [
        {"side": side, "role": role, "model": model, "count": counts[(side, role, model)]}
        for side, role, model in sorted(
            counts, key=lambda key: (str(key[0]), key[1], str(key[2]))
        )
    ]


def _matches_gold(
    counts: dict[tuple[str, str, str | None], int],
    gold: dict[tuple[str, str, str | None], int],
) -> bool:
    for (side, role, model), expected in gold.items():
        if model is None:
            actual = sum(
                value
                for (count_side, count_role, _), value in counts.items()
                if count_side == side and count_role == role
            )
        else:
            actual = counts.get((side, role, model), 0)
        if actual != expected:
            return False
    return True


def _gold_differences(
    spec_counts: dict,
    rule_counts: dict,
    gold_counts: dict,
) -> tuple[list[dict], list[dict]]:
    differences = []
    covered: set[tuple[str, str, str | None]] = set()
    for (side, role, model), expected in gold_counts.items():
        if model is None:
            spec_value = sum(
                value
                for (count_side, count_role, _), value in spec_counts.items()
                if count_side == side and count_role == role
            )
            rule_value = sum(
                value
                for (count_side, count_role, _), value in rule_counts.items()
                if count_side == side and count_role == role
            )
            covered.update(
                key for key in spec_counts if key[0] == side and key[1] == role
            )
        else:
            spec_value = spec_counts.get((side, role, model), 0)
            rule_value = rule_counts.get((side, role, model), 0)
            covered.add((side, role, model))
        if spec_value != expected:
            differences.append(
                {
                    "side": side,
                    "role": role,
                    "model": model,
                    "spec": spec_value,
                    "rule": rule_value,
                    "truth": expected,
                }
            )
    additional = [
        {"side": side, "role": role, "model": model, "count": value}
        for (side, role, model), value in sorted(
            ((key, value) for key, value in spec_counts.items() if key not in covered),
            key=lambda item: (str(item[0][0]), item[0][1], str(item[0][2])),
        )
    ]
    return differences, additional


def _classify(
    spec_counts: dict,
    rule_counts: dict,
    gold_counts: dict | None,
    spec_error: str,
) -> tuple[str, str]:
    if spec_error:
        return "spec 抽错", spec_error
    if gold_counts is None:
        if spec_counts == rule_counts:
            return "none", ""
        if not spec_counts and rule_counts:
            return "spec 抽错", "无人工实体标注：spec 漏掉现有规则已识别的数量"
        return "待人工归因", "无人工实体标注：spec 与现有规则数量不同，需人工复核"
    if _matches_gold(spec_counts, gold_counts):
        return "none", ""
    if _matches_gold(rule_counts, gold_counts):
        return "spec 抽错", "现有规则与人工 gold 一致，spec 数量不同"
    if spec_counts == rule_counts:
        return "现有规则漏", "spec 与现有规则一致，但都与人工 gold 数量不同"
    return "待人工归因", "spec、现有规则与人工 gold 三者不完全一致，需人工复核"


def compare_case(case: dict, spec: RequirementSpec, spec_error: str = "", review: dict | None = None) -> dict:
    rule_counts = _rule_counts(case["requirement"])
    legacy_role_counts = _declared_role_counts(case["requirement"])
    gold_counts = _gold_counts(case)
    spec_counts, org_normalized = _normalize_org_counts(
        case["requirement"], spec, aggregate_unit_counts(spec)
    )
    category, reason = _classify(spec_counts, rule_counts, gold_counts, spec_error)
    if category == "待人工归因" and review and case["id"] in review:
        entry = review[case["id"]]
        category = entry.get("category", "")
        reason = entry.get("reason", "")
        if category not in REVIEWED_CATEGORIES or not reason:
            raise ValueError(f"{case['id']} 的人工归因缺少合法 category/reason")
    if gold_counts is not None:
        differences, additional = _gold_differences(spec_counts, rule_counts, gold_counts)
        gold_agreement = _matches_gold(spec_counts, gold_counts)
    else:
        differences = []
        additional = []
        for key in sorted(
            set(spec_counts) | set(rule_counts),
            key=lambda item: (str(item[0]), item[1], str(item[2])),
        ):
            if spec_counts.get(key) != rule_counts.get(key):
                differences.append(
                    {
                        "side": key[0],
                        "role": key[1],
                        "model": key[2],
                        "spec": spec_counts.get(key),
                        "rule": rule_counts.get(key),
                        "truth": rule_counts.get(key),
                    }
                )
        gold_agreement = None
    return {
        "id": case["id"],
        "expected_status": case.get("expected_status", "supported"),
        "requirement": case["requirement"],
        "truth_source": "gold_entities" if gold_counts is not None else "rule_counts",
        "evaluable": gold_counts is not None,
        "spec_error": spec_error,
        "spec_counts": _count_rows(spec_counts),
        "rule_counts": _count_rows(rule_counts),
        "legacy_role_counts": _count_rows(
            {(side, role, None): count for (side, role), count in legacy_role_counts.items()}
        ),
        "gold_counts": _count_rows(gold_counts) if gold_counts is not None else None,
        "org_normalized": org_normalized,
        "rule_agreement": spec_counts == rule_counts,
        "gold_agreement": gold_agreement,
        "consistent": gold_agreement,
        "additional_counts": additional,
        "category": category,
        "reason": reason,
        "differences": differences,
    }


def write_report(results: list[dict], output_dir: Path, total_gold: int) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    gold_results = [result for result in results if result["evaluable"]]
    rule_results = [result for result in results if not result["evaluable"]]
    gold_consistent = sum(result["consistent"] is True for result in gold_results)
    gold_consistency = gold_consistent / len(gold_results) if gold_results else 0.0
    rule_consistent = sum(result["rule_agreement"] for result in rule_results)
    rule_agreement = sum(result["rule_agreement"] for result in results)
    categories = Counter(result["category"] for result in results)
    unclassified = categories.get("待人工归因", 0)
    all_classified = unclassified == 0 and all(
        result["category"] in ALLOWED_CATEGORIES for result in results
    )
    full = len(results) == total_gold
    if not full:
        status = "partial"
        exit_code = 1
    elif gold_consistency >= 0.95 and all_classified:
        status = "passed"
        exit_code = 0
    elif gold_consistency < 0.90:
        status = "stopped"
        exit_code = 2
    else:
        status = "needs_fix"
        exit_code = 1
    report = {
        "kind": "requirement-spec-shadow-compare",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "total_gold": total_gold,
        "evaluated": len(results),
        "gold_evaluable": len(gold_results),
        "gold_consistent": gold_consistent,
        "gold_consistency": gold_consistency,
        "rule_backed": len(rule_results),
        "rule_backed_consistent": rule_consistent,
        "rule_agreement": rule_agreement,
        "categories": dict(categories),
        "unclassified": unclassified,
        "all_classified": all_classified,
        "status": status,
        "cases": results,
    }
    (output_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# S4 影子 RequirementSpec 对比",
        "",
        f"- 状态：`{status}`",
        f"- 处理：{len(results)}/{total_gold}",
        f"- 人工 gold 数量可评估：{len(gold_results)} 条，一致 {gold_consistent}/{len(gold_results)}（{gold_consistency:.2%}）",
        f"- 无人工实体标注：{len(rule_results)} 条，仅作现有规则对照，一致 {rule_consistent}/{len(rule_results)}，不计入 go/no-go",
        f"- 与现有规则直接一致：{rule_agreement}/{len(results)}",
        f"- 差异归因：{dict(categories)}；待人工归因 {unclassified}",
        "- 口径：spec 保留原文数量；编制仅在比较器里按来源区间把“每连 N 辆”换算成现有规则总数，不回写 L1。",
        "",
        "| 用例 | 状态 | gold 一致 | 归因 | 差异数 |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for result in results:
        agreement = "—" if result["consistent"] is None else ("是" if result["consistent"] else "否")
        lines.append(
            f"| {result['id']} | {result['expected_status']} | {agreement} | "
            f"{result['category']} | {len(result['differences'])} |"
        )
    (output_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report["exit_code"] = exit_code
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gold", type=Path, default=PROJECT_ROOT / "tests/nlu/gold.json")
    parser.add_argument("--review", type=Path, default=REVIEW_PATH)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--reuse-specs", type=Path, help="从已有 specs 目录重算报告，不调用模型")
    args = parser.parse_args()
    gold_path = args.gold if args.gold.is_absolute() else PROJECT_ROOT / args.gold
    review_path = args.review if args.review.is_absolute() else PROJECT_ROOT / args.review
    all_cases = _load_gold(gold_path)
    cases = all_cases[: args.limit] if args.limit is not None else all_cases
    review = _load_review(review_path)
    settings = get_settings()
    output_dir = args.out
    if output_dir is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        output_dir = settings.workspace_root / "nlu" / f"{stamp}-spec"
    elif not output_dir.is_absolute():
        output_dir = settings.project_root / output_dir
    reuse_dir = args.reuse_specs
    if reuse_dir is not None and not reuse_dir.is_absolute():
        reuse_dir = PROJECT_ROOT / reuse_dir

    results = []
    for index, case in enumerate(cases, 1):
        if reuse_dir is None:
            try:
                spec, error = extract_requirement_spec(case["requirement"])
            except Exception as exc:  # noqa: BLE001 - 单例异常不能中断整批
                spec, error = RequirementSpec(raw=case["requirement"]), f"{type(exc).__name__}: {exc}"
        else:
            spec_path = reuse_dir / f"{case['id']}.json"
            spec = RequirementSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
            error_path = reuse_dir / f"{case['id']}.error.txt"
            error = error_path.read_text(encoding="utf-8") if error_path.is_file() else ""
        write_requirement_spec(spec, output_dir / "specs" / f"{case['id']}.json")
        if error:
            (output_dir / "specs" / f"{case['id']}.error.txt").write_text(
                error, encoding="utf-8"
            )
        result = compare_case(case, spec, error, review)
        results.append(result)
        label = "一致" if result["consistent"] is True else result["category"]
        print(f"[{index}/{len(cases)}] {case['id']}: {label}", flush=True)
    report = write_report(results, output_dir, len(all_cases))
    print(
        f"状态={report['status']} gold一致={report['gold_consistent']}/{report['gold_evaluable']} "
        f"({report['gold_consistency']:.2%}) 待归因={report['unclassified']} "
        f"报告={output_dir / 'report.md'}"
    )
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
