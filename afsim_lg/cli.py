"""命令行入口：环境检查、建库、检索、单次校验、部署态渲染、自动路由、回归集与导弹探针。"""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from afsim_lg.afsim.runner import check_env, run_mission
from afsim_lg.blueprint import deploy_blueprint
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.build import deploy
from afsim_lg.missile_probe import run_probe
from afsim_lg.regression import CASES, run_all
from afsim_lg.router import detect_mode


def _mission_dict(result) -> dict:
    """把 MissionResult 转成可打印的字典。"""
    return {
        "ok": result.ok,
        "exit_code": result.exit_code,
        "workdir": str(result.workdir),
        "input_file": result.input_file,
        "elapsed_sec": round(result.elapsed_sec, 3),
        "timed_out": result.timed_out,
        "errors": result.errors,
    }


def _laydown_summary(report: dict, explain: bool = False) -> dict:
    """把部署态报告压成 CLI 输出摘要，去掉整份部署与契约明细。"""
    summary = {
        "run_id": report["run_id"],
        "status": report["status"],
        "fail": report.get("fail", 0 if report.get("status") == "passed" else 1),
        "fail_reason": report.get("fail_reason", ""),
        "default_fallbacks": report.get("default_fallbacks", []),
        "run_dir": report["run_dir"],
        "parse_error": report["parse_error"],
        "platforms": len(report["laydown"]["platforms"]),
        "behavior": report.get("behavior", {}),
        "behavior_residual": report.get(
            "behavior_residual", {"clauses": [], "unmapped": 0}
        ),
        "sides": sorted({p["side"] for p in report["laydown"]["platforms"]}),
        "mission": report["mission"],
        "checks": report["checks"],
        "warnings": report.get("warnings", []),
        "evidence": report["evidence"],
        "capabilities": report.get("capabilities", {}),
        "manifest": str(Path(report["run_dir"]) / "manifest.json"),
    }
    if "purity" in report:
        summary["purity"] = report["purity"]
    if explain:
        summary["decisions"] = report.get("decisions", {"version": 1, "passes": []})
    return summary


def _split_values(values: list[str] | None) -> list[str]:
    """拆开可重复的逗号分隔参数，保留顺序并去掉空白项。"""
    if not values:
        return []
    return [
        item.strip()
        for value in values
        for item in value.split(",")
        if item.strip()
    ]


def main(argv: list[str] | None = None) -> int:
    """解析子命令并执行。

    Args:
        argv: 参数列表；None 时使用 sys.argv。

    Returns:
        进程退出码；validate 或部署态验收未通过时返回 1。
    """
    parser = argparse.ArgumentParser(prog="afsim-lg")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check-afsim", help="检查 AFSIM 安装与 mission.exe 版本")

    validate = sub.add_parser("validate", help="在工程目录内运行 mission.exe")
    validate.add_argument("workdir")
    validate.add_argument("--input", default="main.txt")
    validate.add_argument("--timeout", type=float, default=600)

    index = sub.add_parser("index", help="切块两套技能语料并写入选定检索后端")
    index.add_argument("--rebuild", action="store_true")
    index.add_argument("--backend", choices=["fts", "chroma"])

    find = sub.add_parser("search", help="检索技能语料")
    find.add_argument("query")
    find.add_argument("-k", type=int, default=8)
    find.add_argument("--skill", choices=["afsim-skill", "afsim-projectskill"])
    find.add_argument("--backend", choices=["fts", "chroma"])

    regress = sub.add_parser("regress", help="跑固定需求的端到端回归集")
    regress.add_argument(
        "--attempts", type=int, default=3, help="兼容旧脚本保留，主线固定单轮生成"
    )
    regress.add_argument("--case", action="append", dest="case_names", help="只跑指定用例，可重复")
    regress.add_argument("--report-dir", help="报告目录，相对路径按项目根解析")

    probe = sub.add_parser(
        "probe-missile", help="受控场景下量模板导弹的末端精度（PCA、命中、毁伤）"
    )
    probe.add_argument("--out", help="产物目录，相对路径按项目根解析")
    probe.add_argument("--timeout", type=float, default=600.0, help="mission.exe 超时秒数")

    asset_parser = sub.add_parser(
        "asset", help="统一资产库 → AFSIM 想定（main.txt + 降级报告）"
    )
    asset_parser.add_argument(
        "--ids", action="append", help="精确主键或 corpus_id，可重复、可逗号分隔"
    )
    asset_parser.add_argument(
        "--names", action="append", help="型号名/中文简称，可重复、可逗号分隔"
    )
    asset_parser.add_argument(
        "--side", default="blue", choices=["red", "blue", "green", "white"]
    )
    asset_parser.add_argument("--scenario", default="asset")
    asset_parser.add_argument("--duration", type=float, default=300.0)
    asset_parser.add_argument("--out", help="产物目录，相对路径按项目根解析")
    asset_parser.add_argument(
        "--list", action="store_true", dest="list_catalog", help="只列资产库摘要"
    )

    asset_batch_parser = sub.add_parser(
        "asset-batch", help="按角色抽样生成统一资产库批量基线（main.txt + IR 校验）"
    )
    asset_batch_parser.add_argument("--per-role", type=int, default=3)
    asset_batch_parser.add_argument(
        "--side", default="blue", choices=["red", "blue", "green", "white"]
    )
    asset_batch_parser.add_argument("--duration", type=float, default=300.0)
    asset_batch_parser.add_argument("--out", help="产物目录，相对路径按项目根解析")

    laydown_parser = sub.add_parser(
        "laydown", help="自然语言需求 → 兵力部署态想定（模板渲染）"
    )
    laydown_parser.add_argument("requirement")
    laydown_parser.add_argument("--run-id")
    laydown_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")
    laydown_parser.add_argument(
        "--pure", action="store_true", help="P0 纯净基础：只允许纯部署，拒绝行为与近似"
    )

    blueprint_parser = sub.add_parser(
        "blueprint",
        help="自然语言需求 → 三层蓝图工程（平台类型 + 组件蓝图 + 全局定义）",
    )
    blueprint_parser.add_argument("requirement")
    blueprint_parser.add_argument("--run-id")
    blueprint_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")
    blueprint_parser.add_argument(
        "--customer", help="客户组件覆盖表（JSON），相对路径按项目根解析"
    )

    build_parser = sub.add_parser(
        "build", help="统一入口：自动判定走部署态模板还是行为层生成"
    )
    build_parser.add_argument("requirement")
    build_parser.add_argument("--run-id")
    build_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")
    build_parser.add_argument("--max-attempts", type=int, default=3)
    build_parser.add_argument(
        "--pure", action="store_true", help="P0 纯净基础：只允许纯部署，拒绝行为与近似"
    )

    args = parser.parse_args(argv)
    if args.command == "check-afsim":
        print(json.dumps(check_env(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "validate":
        result = run_mission(args.workdir, args.input, timeout_sec=args.timeout)
        print(json.dumps(_mission_dict(result), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1
    if args.command == "index":
        from afsim_lg.rag.provider import build_index

        stats = build_index(
            get_settings().corpus_root,
            rebuild=args.rebuild,
            backend=args.backend,
            references_root=get_settings().references_root,
        )
        print(json.dumps(asdict(stats), indent=2, ensure_ascii=False))
        return 0
    if args.command == "search":
        from afsim_lg.rag.provider import is_lexical_query, lexical_search, search

        where = {"skill": args.skill} if args.skill else None
        retrieve = lexical_search if is_lexical_query(args.query, args.backend) else search
        hits = retrieve(args.query, k=args.k, where=where, backend=args.backend)
        for i, hit in enumerate(hits, 1):
            meta = hit["metadata"]
            print(
                f"[{i}] {meta['skill']}/{meta['path']} "
                f"(kind={meta['kind']}, dist={hit['distance']:.4f})"
            )
            print(hit["document"][:300].replace("\n", " "))
            print()
        return 0
    if args.command == "regress":
        known = {case["name"] for case in CASES}
        unknown = set(args.case_names or []) - known
        if unknown:
            print("unknown case: " + ", ".join(sorted(unknown)), file=sys.stderr)
            return 2
        cases = [
            case
            for case in CASES
            if not args.case_names or case["name"] in set(args.case_names)
        ]
        report = run_all(cases, args.attempts, args.report_dir)
        print(
            json.dumps(
                {"summary": report["summary"], "report": report["report_dir"]},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if report["summary"]["failed"] == 0 else 1
    if args.command == "laydown":
        summary = _laydown_summary(
            deploy(args.requirement, args.run_id, pure=args.pure), args.explain
        )
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0 if summary["status"] == "passed" else 1

    if args.command == "blueprint":
        customer = Path(args.customer) if args.customer else None
        if customer is not None and not customer.is_absolute():
            customer = get_settings().project_root / customer
        try:
            report = deploy_blueprint(args.requirement, args.run_id, customer)
        except ValueError as exc:
            # 配置错误（槽位写错、客户文件缺失、派生基类型不存在）重试无益
            print(f"蓝图配置错误：{exc}", file=sys.stderr)
            return 2
        summary = _laydown_summary(report, args.explain)
        summary["chain"] = report.get("chain", "blueprint")
        summary["components"] = report.get("components", [])
        summary["customer"] = report.get("customer", {})
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0 if summary["status"] == "passed" else 1

    if args.command == "build":
        spec, _ = extract_requirement_spec(args.requirement)
        mode, reason = detect_mode(spec)
        if mode == "laydown":
            summary = _laydown_summary(
                deploy(args.requirement, args.run_id, pure=args.pure), args.explain
            )
        else:
            # 含行为的需求也走同一套态势渲染，只是多追加一层行为片段
            summary = _laydown_summary(
                deploy(
                    args.requirement,
                    args.run_id,
                    with_behavior=True,
                    pure=args.pure,
                ),
                args.explain,
            )
        summary["route"] = {"mode": mode, "reason": reason}
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0 if summary["status"] == "passed" else 1

    if args.command == "probe-missile":
        report = run_probe(args.out, args.timeout)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        # 未命中说明模板退化了，和 mission 报错一样值得让 CI 红
        return 0 if report["ok"] and report["hit"] else 1
    if args.command == "asset":
        from afsim_lg.assets import PlatformCatalog
        from afsim_lg.assets.render_bridge import build_asset_scenario, select_profiles

        catalog = PlatformCatalog.load()
        if args.list_catalog:
            print(json.dumps(catalog.summary(), indent=2, ensure_ascii=False))
            return 0
        if args.duration <= 0:
            print("--duration 必须大于 0", file=sys.stderr)
            return 2
        try:
            profiles, issues, matches = select_profiles(
                catalog,
                ids=tuple(_split_values(args.ids)),
                names=tuple(_split_values(args.names)),
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if issues:
            print(
                json.dumps(
                    {"selection": [issue.as_dict() for issue in issues]},
                    ensure_ascii=False,
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 2
        built = build_asset_scenario(
            profiles,
            side=args.side,
            scenario=args.scenario,
            duration_sec=args.duration,
            queries=matches,
        )
        out = Path(args.out) if args.out else get_settings().runs_dir / args.scenario
        if not out.is_absolute():
            out = get_settings().project_root / out
        written = built.write(out)
        print(
            json.dumps(
                {**built.report["summary"], "out": str(out), "files": written},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0
    if args.command == "asset-batch":
        from afsim_lg.assets import PlatformCatalog
        from afsim_lg.assets.render_bridge import run_asset_baseline, write_asset_baseline

        if args.per_role < 1:
            print("--per-role 必须大于 0", file=sys.stderr)
            return 2
        if args.duration <= 0:
            print("--duration 必须大于 0", file=sys.stderr)
            return 2
        catalog = PlatformCatalog.load()
        baseline = run_asset_baseline(
            catalog,
            per_role=args.per_role,
            side=args.side,
            duration_sec=args.duration,
        )
        out = (
            Path(args.out)
            if args.out
            else get_settings().runs_dir / "asset-baseline"
        )
        if not out.is_absolute():
            out = get_settings().project_root / out
        written = write_asset_baseline(baseline, out)
        print(
            json.dumps(
                {**baseline.summary, "out": str(out), "files": written},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0 if baseline.summary["totals"].get("ir_errors", 0) == 0 else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
