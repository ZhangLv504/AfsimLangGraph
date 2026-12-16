"""命令行入口：环境检查、建库、检索、单次校验、部署态渲染、自动路由、回归集与导弹探针。"""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from afsim_lg.afsim.runner import check_env, run_mission
from afsim_lg.application.formats import (
    format_choices,
    format_from_chain,
    supports_customer_override,
)
from afsim_lg.application.generation import generate
from afsim_lg.application.manifest import ManifestPublishError
from afsim_lg.application.requests import GenerationRequest, resolve_customer_path
from afsim_lg.config import get_settings
from afsim_lg.missile_probe import run_probe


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
    output_format = report.get("format", format_from_chain(report.get("chain")))
    deliverable = bool(
        report.get(
            "deliverable",
            report.get("status") in {"passed", "degraded", "approximated"},
        )
    )
    summary = {
        "run_id": report["run_id"],
        "status": report["status"],
        "deliverable": deliverable,
        "mode": report.get("mode", "laydown"),
        "format": output_format,
        "behavior_layer": report.get("behavior_layer", "none"),
        "degradations": report.get("degradations", []),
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
    for key in ("error_code", "components", "customer"):
        if key in report:
            summary[key] = report[key]
    if explain:
        summary["decisions"] = report.get("decisions", {"version": 1, "passes": []})
    return summary


def _resolve_customer_path(raw: str | None) -> Path | None:
    """把客户组件覆盖表路径解析为绝对路径。"""
    return resolve_customer_path(raw, get_settings().project_root)


def _run_generate(
    args: argparse.Namespace,
    *,
    mode: str,
    output_format: str,
    strict: bool = False,
) -> int:
    """执行正交双模式生成并输出统一摘要。"""
    raw_customer = getattr(args, "customer", None)
    if raw_customer and raw_customer.strip() and not supports_customer_override(
        output_format
    ):
        print("配置错误：--customer 仅在 --format blueprint 时可用", file=sys.stderr)
        return 2
    customer = _resolve_customer_path(raw_customer)
    settings = get_settings()
    try:
        report = generate(
            GenerationRequest(
                requirement=args.requirement,
                run_id=args.run_id,
                mode=mode,
                output_format=output_format,
                customer_path=customer,
                root=settings.project_root,
                runs_dir=settings.runs_dir,
                fallback_to_laydown=not strict,
            )
        ).to_report_dict()
    except ManifestPublishError as exc:
        print(f"报告发布失败：{exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    summary = _laydown_summary(report, args.explain)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0 if summary["deliverable"] else 1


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

    export_parser = sub.add_parser(
        "export-summary", help="只读导出一次运行的摘要 JSON（不触发模型与仿真）"
    )
    export_parser.add_argument("run_dir", help="运行目录，相对路径按项目根解析")
    export_parser.add_argument(
        "--out", help="导出文件路径，相对路径按项目根解析；不得位于源运行目录内"
    )

    metrics_parser = sub.add_parser(
        "metrics-baseline", help="只读汇总本地运行目录与任务表的 M4.3 指标基线"
    )
    metrics_parser.add_argument("--runs-dir", help="运行根目录，默认取配置 runs_dir")
    metrics_parser.add_argument("--legacy-dir", help="历史夹具根目录，可选")
    metrics_parser.add_argument(
        "--no-builtin-legacy",
        action="store_true",
        help="不运行内置历史夹具探测（未传 --legacy-dir 时输出无数据）",
    )
    metrics_parser.add_argument("--limit", type=int, default=200)
    metrics_parser.add_argument(
        "--out", help="导出 JSON 路径，不得位于运行根目录内"
    )

    diag_parser = sub.add_parser(
        "diagnose", help="只读查看单次运行的用户可见诊断（含模型留痕与耗时）"
    )
    diag_parser.add_argument("run_dir", help="运行目录，相对路径按项目根解析")

    doctor_parser = sub.add_parser(
        "doctor", help="一键环境诊断：Python/前端构建/AFSIM/模型服务/运行目录/资产语料/数据库"
    )
    doctor_parser.add_argument(
        "--json", action="store_true", help="输出完整 JSON 报告（默认人类可读表格）"
    )
    doctor_parser.add_argument(
        "--ollama-timeout",
        type=float,
        default=None,
        help="Ollama 探测超时秒数（默认 1.5 秒，不阻塞）",
    )

    cleanup_parser = sub.add_parser(
        "runs-cleanup",
        help="运行目录空间统计与安全归档（默认干跑预览；--archive --yes 才打包 zip 并移除源目录）",
    )
    cleanup_parser.add_argument("--runs-dir", help="运行根目录，默认取配置 runs_dir")
    cleanup_parser.add_argument(
        "--archive-dir",
        help="独立归档目录，默认 <runs_dir>/../archive；不得位于运行根目录内",
    )
    cleanup_mode = cleanup_parser.add_mutually_exclusive_group()
    cleanup_mode.add_argument(
        "--dry-run", action="store_true", help="仅预览受影响目录与预计释放空间（默认）"
    )
    cleanup_mode.add_argument(
        "--archive",
        action="store_true",
        help="执行归档：打包 zip 到独立归档目录，校验后移除源目录（需 --yes 确认）",
    )
    cleanup_parser.add_argument(
        "--yes", action="store_true", help="确认执行 --archive（写盘并移除源目录）"
    )
    cleanup_parser.add_argument(
        "--older-than-days",
        type=int,
        default=None,
        help="仅归档最后修改早于 N 天的目录（默认不限）",
    )
    cleanup_parser.add_argument(
        "--keep-latest",
        type=int,
        default=0,
        help="保护最近修改的 N 个目录不被归档（默认 0）",
    )
    cleanup_parser.add_argument(
        "--run-id",
        action="append",
        dest="run_ids",
        help="只处理指定 run_id，可重复或逗号分隔",
    )
    cleanup_parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="允许归档缺少 manifest.json 的目录（默认跳过未完成/非方案目录）",
    )
    cleanup_parser.add_argument(
        "--json", action="store_true", help="输出结构化 JSON 结果"
    )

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
        "laydown", help="自然语言需求 → 纯态势必达想定（支持单文件与三层蓝图）"
    )
    laydown_parser.add_argument("requirement")
    laydown_parser.add_argument("--run-id")
    laydown_parser.add_argument(
        "--format",
        choices=format_choices(),
        default="single",
        help="输出格式：single（单文件）或 blueprint（三层蓝图）",
    )
    laydown_parser.add_argument(
        "--customer", help="客户组件覆盖表（JSON，仅 --format blueprint 可用）"
    )
    laydown_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")

    tactic_parser = sub.add_parser(
        "tactic", help="自然语言需求 → 战术行为想定（支持单文件与三层蓝图）"
    )
    tactic_parser.add_argument("requirement")
    tactic_parser.add_argument("--run-id")
    tactic_parser.add_argument(
        "--format",
        choices=format_choices(),
        default="single",
        help="输出格式：single（单文件）或 blueprint（三层蓝图）",
    )
    tactic_parser.add_argument(
        "--customer", help="客户组件覆盖表（JSON，仅 --format blueprint 可用）"
    )
    tactic_parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：行为失败时不回退为纯态势",
    )
    tactic_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")

    blueprint_parser = sub.add_parser(
        "blueprint",
        help="三层蓝图快捷入口（等价于 --format blueprint）",
    )
    blueprint_parser.add_argument("requirement")
    blueprint_parser.add_argument("--run-id")
    blueprint_parser.add_argument(
        "--mode",
        choices=["laydown", "tactic"],
        default="laydown",
        help="生成模式：laydown（纯态势必达）或 tactic（战术行为）",
    )
    blueprint_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")
    blueprint_parser.add_argument(
        "--customer", help="客户组件覆盖表（JSON），相对路径按项目根解析"
    )
    blueprint_parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式（仅 --mode tactic 有效）：行为失败时不回退为纯态势",
    )

    build_parser = sub.add_parser(
        "build", help="tactic 命令别名：在纯态势底座上生成战术行为"
    )
    build_parser.add_argument("requirement")
    build_parser.add_argument("--run-id")
    build_parser.add_argument(
        "--format",
        choices=format_choices(),
        default="single",
        help="输出格式：single（单文件）或 blueprint（三层蓝图）",
    )
    build_parser.add_argument(
        "--customer", help="客户组件覆盖表（JSON，仅 --format blueprint 可用）"
    )
    build_parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：行为失败时不回退为纯态势",
    )
    build_parser.add_argument("--explain", action="store_true", help="输出逐 pass 决策留痕")
    build_parser.add_argument(
        "--max-attempts", type=int, default=3, help=argparse.SUPPRESS
    )

    args = parser.parse_args(argv)
    if args.command == "check-afsim":
        print(json.dumps(check_env(), indent=2, ensure_ascii=False))
        return 0
    if args.command == "validate":
        result = run_mission(args.workdir, args.input, timeout_sec=args.timeout)
        print(json.dumps(_mission_dict(result), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1
    if args.command == "export-summary":
        from afsim_lg.application.export import ExportError, export_run_summary

        project_root = get_settings().project_root
        run_dir = Path(args.run_dir)
        if not run_dir.is_absolute():
            run_dir = project_root / run_dir
        out = Path(args.out) if args.out else None
        if out is not None and not out.is_absolute():
            out = project_root / out
        try:
            summary = export_run_summary(run_dir, out)
        except ExportError as exc:
            print(f"导出失败：{exc}", file=sys.stderr)
            return 1
        except ValueError as exc:
            print(f"配置错误：{exc}", file=sys.stderr)
            return 2
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    if args.command == "metrics-baseline":
        from afsim_lg.application.metrics import collect_baseline_metrics
        from afsim_lg.config import db_url
        from afsim_lg.db.engine import configured_url
        from afsim_lg.db.recovery import SqlTaskRecoveryStore

        settings = get_settings()
        project_root = settings.project_root
        runs_dir = (
            Path(args.runs_dir) if args.runs_dir else settings.runs_dir
        )
        if not runs_dir.is_absolute():
            runs_dir = project_root / runs_dir
        resolved_runs = runs_dir.resolve()
        legacy_dir = Path(args.legacy_dir) if args.legacy_dir else None
        if legacy_dir is not None and not legacy_dir.is_absolute():
            legacy_dir = project_root / legacy_dir
        out = Path(args.out) if args.out else None
        if out is not None:
            if not out.is_absolute():
                out = project_root / out
            resolved_out = out.resolve()
            if resolved_out == resolved_runs or resolved_runs in resolved_out.parents:
                print("配置错误：--out 不得位于运行根目录之内", file=sys.stderr)
                return 2
        url = configured_url(db_url(settings))
        store = SqlTaskRecoveryStore(url) if url else None
        report = collect_baseline_metrics(
            resolved_runs,
            store=store,
            limit=args.limit,
            legacy_fixtures_dir=legacy_dir,
            include_builtin_legacy_probe=not args.no_builtin_legacy,
        )
        payload = asdict(report)
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        print(text)
        return 0
    if args.command == "diagnose":
        from afsim_lg.application.metrics import diagnose_run
        from afsim_lg.config import db_url
        from afsim_lg.db.engine import configured_url
        from afsim_lg.db.recovery import SqlTaskRecoveryStore
        from afsim_lg.ports.recovery import (
            RecoveryNotFound,
            RecoveryUnavailable,
            RecoveryValidationError,
        )

        settings = get_settings()
        project_root = settings.project_root
        run_dir = Path(args.run_dir)
        if not run_dir.is_absolute():
            run_dir = project_root / run_dir
        resolved_dir = run_dir.resolve()
        run_id = resolved_dir.name
        record = None
        scenario = None
        url = configured_url(db_url(settings))
        if url:
            try:
                store = SqlTaskRecoveryStore(url)
                scenario = store.find_scenario_by_run_id(run_id)
                matching = store.find_tasks_by_run_id(run_id)
                if not matching and scenario is not None:
                    matching = store.find_tasks_by_scenario_id(scenario.scenario_id)
                if matching:
                    record = max(
                        matching, key=lambda r: (r.created_at, r.state_version)
                    )
            except (RecoveryUnavailable, Exception) as exc:  # noqa: BLE001 - 断库时只读降级
                print(
                    f"告警：数据库不可用，诊断已降级为本地只读模式（{type(exc).__name__}）",
                    file=sys.stderr,
                )
        try:
            diag = diagnose_run(
                resolved_dir.parent,
                run_id,
                record=record,
                scenario=scenario,
            )
        except RecoveryValidationError as exc:
            print(f"参数错误：{exc}", file=sys.stderr)
            return 2
        except RecoveryNotFound as exc:
            print(f"诊断失败：{exc}", file=sys.stderr)
            return 1
        print(json.dumps(asdict(diag), ensure_ascii=False, indent=2))
        return 0
    if args.command == "doctor":
        from afsim_lg.application.env_check import (
            DEFAULT_OLLAMA_TIMEOUT_SEC,
            collect_env_report,
            format_env_report,
            redact_url_credentials,
        )
        from afsim_lg.config import db_url

        timeout = (
            args.ollama_timeout
            if args.ollama_timeout is not None
            else DEFAULT_OLLAMA_TIMEOUT_SEC
        )
        if not (timeout > 0):
            print(
                f"错误：--ollama-timeout 必须大于 0（当前值：{timeout}）",
                file=sys.stderr,
            )
            return 2
        settings = get_settings()
        db_item = None
        try:
            from afsim_lg.db.engine import configured_url, diagnose_database

            db_item = diagnose_database(configured_url(db_url(settings)))
        except ImportError:
            db_item = {
                "key": "database",
                "label": "数据库",
                "status": "warn",
                "summary": "未安装数据库依赖（可选）",
                "detail": "缺少 sqlalchemy / pymysql，仅影响方案历史、文档与三维回放",
                "advice": "需要工作台历史/文档时执行 pip install -e \".[web]\"",
                "data": {"configured": False, "checked": False},
            }
        except Exception as exc:  # noqa: BLE001 - 诊断入口不因未配库/断库崩溃
            db_item = {
                "key": "database",
                "label": "数据库",
                "status": "fail",
                "summary": "数据库检查异常",
                "detail": redact_url_credentials(f"{type(exc).__name__}: {exc}"),
                "advice": "检查 AFSIM_DB_URL / code/db-config.json 与数据库驱动安装",
                "data": {"configured": True, "checked": False},
            }
        report = collect_env_report(
            settings, database=db_item, ollama_timeout=timeout
        )
        if args.json:
            print(json.dumps(report.model_dump(), ensure_ascii=False, indent=2))
        else:
            print(format_env_report(report))
        return 1 if report.status == "fail" else 0
    if args.command == "runs-cleanup":
        from afsim_lg.application.run_maintenance import (
            archive_runs,
            format_archive_plan,
            format_archive_result,
            format_usage_report,
            plan_archive,
            scan_runs_dir,
        )
        from afsim_lg.config import db_url

        if args.older_than_days is not None and args.older_than_days < 0:
            print("参数错误：--older-than-days 不能为负数", file=sys.stderr)
            return 2
        if args.keep_latest < 0:
            print("参数错误：--keep-latest 不能为负数", file=sys.stderr)
            return 2
        settings = get_settings()
        project_root = settings.project_root
        runs_dir = Path(args.runs_dir) if args.runs_dir else settings.runs_dir
        if not runs_dir.is_absolute():
            runs_dir = project_root / runs_dir
        archive_dir = Path(args.archive_dir) if args.archive_dir else None
        if archive_dir is not None and not archive_dir.is_absolute():
            archive_dir = project_root / archive_dir

        protected: set[str] = set()
        raw_url = db_url(settings)
        if raw_url:
            try:
                from afsim_lg.db.engine import configured_url, session_scope
                from afsim_lg.db.repository import list_protected_run_ids

                url = configured_url(raw_url)
            except ImportError as exc:
                message = f"告警：缺少数据库可选依赖（{type(exc).__name__}），无法读取数据库保护清单"
                if args.archive:
                    print(f"{message}，已中止归档", file=sys.stderr)
                    return 1
                print(f"{message}，预览中的受保护目录可能不完整", file=sys.stderr)
                url = ""
            else:
                if url:
                    try:
                        with session_scope(url) as session:
                            protected = list_protected_run_ids(session)
                    except Exception as exc:  # noqa: BLE001 - 断库时不能保证收藏保护，归档必须中止
                        message = f"告警：无法读取数据库保护清单（{type(exc).__name__}）"
                        if args.archive:
                            print(f"{message}，已中止归档", file=sys.stderr)
                            return 1
                        print(f"{message}，预览中的受保护目录可能不完整", file=sys.stderr)

        try:
            usage = scan_runs_dir(runs_dir)
            plan = plan_archive(
                runs_dir,
                protected_run_ids=protected,
                run_ids=(
                    _split_values(args.run_ids) if args.run_ids else None
                ),
                older_than_days=args.older_than_days,
                keep_latest=args.keep_latest,
                require_manifest=not args.allow_incomplete,
                archive_dir=archive_dir,
            )
        except ValueError as exc:
            print(f"参数错误：{exc}", file=sys.stderr)
            return 2

        if not args.archive:
            if args.json:
                print(
                    json.dumps(
                        {"usage": asdict(usage), "plan": asdict(plan)},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(format_usage_report(usage))
                print()
                print(format_archive_plan(plan))
            return 0
        if not args.yes:
            if args.json:
                print(
                    json.dumps(
                        {
                            "usage": asdict(usage),
                            "plan": asdict(plan),
                            "confirmed": False,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(format_archive_plan(plan))
            print(
                "归档是写盘并移除源目录的操作：请先使用 --dry-run 预览，"
                "确认后追加 --yes 再执行 --archive。",
                file=sys.stderr,
            )
            return 2
        try:
            result = archive_runs(plan, confirm=True, archive_dir=archive_dir)
        except Exception as exc:  # noqa: BLE001 - 归档失败保留源目录并明确报错
            print(f"归档失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(
                json.dumps(
                    {
                        "usage": asdict(usage),
                        "plan": asdict(plan),
                        "result": asdict(result),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(format_usage_report(usage))
            print()
            print(format_archive_plan(plan))
            print()
            print(format_archive_result(result))
        return 1 if result.failed else 0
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
        from afsim_lg.regression import CASES, run_all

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
        return _run_generate(args, mode="laydown", output_format=args.format)

    if args.command == "tactic":
        return _run_generate(
            args, mode="tactic", output_format=args.format, strict=args.strict
        )

    if args.command == "blueprint":
        return _run_generate(
            args, mode=args.mode, output_format="blueprint", strict=args.strict
        )

    if args.command == "build":
        return _run_generate(
            args, mode="tactic", output_format=args.format, strict=args.strict
        )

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
