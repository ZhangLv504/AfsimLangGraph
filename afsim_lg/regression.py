"""固定需求的端到端回归集。

用例按生成路径分组：`graph` 是老的自由生成链路，`laydown` 与
`laydown+behavior` 是模板渲染主线。两条路都要留基线，否则改渲染器时
看不出退化发生在哪条路上。
"""

import json
import time
from datetime import datetime
from pathlib import Path

from afsim_lg.blueprint import deploy_blueprint
from afsim_lg.config import get_settings
from afsim_lg.graph.build import run as run_graph
from afsim_lg.laydown.build import deploy

CASES = [
    {
        "name": "simple-flight",
        "route": "graph",
        "requirement": "生成一个最简单的 AFSIM 场景：蓝方一架飞机在 12000 米高度平飞 90 秒，不需要探测或交战",
    },
    {
        "name": "radar-detect",
        "route": "graph",
        "requirement": "红方一部地面雷达探测蓝方一架飞机，仿真 90 秒",
    },
    {
        "name": "engagement-fire",
        "route": "graph",
        "requirement": "红方战斗机向蓝方飞机发射一枚导弹，仿真 120 秒",
    },
    {
        # 指标型用例：不只看“有没有干扰事件”，还要 J/S 达到压制量级
        "name": "ew-jamming",
        "route": "graph",
        "requirement": "红方一部地面雷达探测蓝方一架飞机，蓝方另有一架干扰机对该雷达实施噪声干扰，仿真 60 秒",
        "metrics": {"jammings_min": 5, "max_jammer_js_db_min": 10},
    },
    {
        # 指标型用例：验收通信送达率，而不是“是否出现 MESSAGE 事件”
        "name": "comm-share",
        "route": "graph",
        "requirement": "蓝方两架飞机组成数据链网络共享航迹，其中一架用机载雷达探测红方一架飞机，仿真 60 秒",
        "metrics": {"comm_delivery_ratio_min": 0.5},
    },
    {
        # 主线结构用例：多平台、多阵营、带航路与数据链
        "name": "laydown-patrol",
        "route": "laydown",
        "requirement": "红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在附近空域接近，双方配数据链，仿真 120 秒",
        "metrics": {"detect_attempts_min": 1, "messages_min": 1},
    },
    {
        # 主线指标用例：干扰必须达到压制量级，而不只是打出事件
        "name": "laydown-radar-jam",
        "route": "laydown",
        "requirement": "红方部署 1 个地面雷达站和 1 架干扰机，蓝方 1 架飞机接近，仿真 120 秒",
        "metrics": {"jammings_min": 5, "max_jammer_js_db_min": 10},
    },
    {
        # 主线行为用例：态势模板 + edit platform 片段，要求真的发射
        "name": "laydown-fire",
        "route": "laydown+behavior",
        "requirement": "红方 1 架战斗机携带导弹在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在附近空域接近；红方雷达发现目标后随后发射导弹，仿真 120 秒",
        "metrics": {"fires_min": 1},
    },
    {
        # 几何用例：相对方位与距离必须落到坐标上
        "name": "laydown-geometry",
        "route": "laydown",
        "requirement": "红方 2 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架预警机在东北方向 100 公里处警戒，仿真 300 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 编队用例：4 机按 5 公里展开，不能叠在一个点
        "name": "laydown-formation",
        "route": "laydown",
        "requirement": "红方 4 架战斗机编队飞行，间距 5 公里，蓝方 2 架战斗机迎面接近，仿真 180 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 火力参数用例：弹量与射程要进结构，且真的开火
        "name": "laydown-weapon",
        "route": "laydown",
        "requirement": "红方 1 架战斗机携带 4 枚空空导弹，射程 80 公里，在 30 度北 120 度东空域巡逻；蓝方 1 架战斗机从 40 公里外接近，仿真 240 秒",
        "metrics": {"fires_min": 1},
    },
    {
        # 新机型用例：无人机数量与高度包线，敌方在 80 公里外
        "name": "laydown-uav",
        "route": "laydown",
        "requirement": "红方 6 架无人机在 5000 米高度巡逻，蓝方 1 艘驱逐舰在 80 公里外警戒，仿真 300 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 陆海用例：舰船与潜艇必须被摆到海上
        "name": "laydown-sea",
        "route": "laydown",
        "requirement": "红方 1 艘驱逐舰和 1 架反潜机在 30 度北 120 度东海域巡逻，蓝方 1 艘潜艇在水下 100 米潜航，仿真 300 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 时序用例：探测 → 干扰 → 发射
        "name": "laydown-sequence",
        "route": "laydown",
        "requirement": "红方 1 架电子战飞机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机从 50 公里外接近；红方先探测，再实施干扰，最后发射导弹，仿真 240 秒",
        "metrics": {"jammings_min": 1},
    },
    {
        # 波次用例：2 架分两批，第二批延迟入场
        "name": "laydown-wave",
        "route": "laydown",
        "requirement": "红方 2 架战斗机分两批次，每批间隔 30 秒，从 30 度北 120 度东空域向东飞行，蓝方 1 架预警机在 100 公里外警戒，仿真 180 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 不等间隔波次用例：3 批、每批 2 架、间隔 20 与 40 秒
        "name": "laydown-wave-gap",
        "route": "laydown",
        "requirement": "红方 6 架战斗机分 3 批进入，每批 2 架，两批间隔分别为 20 秒和 40 秒，从 30 度北 120 度东空域向东飞行，蓝方 1 架预警机在 120 公里外警戒，仿真 180 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 机型用例：点名型号要落成对应类型与雷达特征，而不是退回通用战斗机。
        # 距离取 30 km：歼-20 的 200 km 雷达看 0.005 m² 的 F-35 约 53 km，
        # 双方都还在彼此包线内，探测事件必须出现
        "name": "laydown-model",
        "route": "laydown",
        "requirement": "红方 2 架歼-20 在 34 度北 119.6 度东空域巡逻，蓝方 2 架 F-35A 从 30 公里外接近，仿真 240 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 火箭炮：elevation 三列表 + 4 发齐射，验证真命中且飞行时间够长
        "name": "laydown-rocket",
        "route": "laydown",
        "requirement": "红方 2 辆火箭炮在 34 度北 119 度东，蓝方 1 个指挥所在 25 公里外，射程 30 公里，仿真 300 秒",
        "metrics": {"fires_min": 4, "hits_min": 1, "kills_min": 1},
    },
    {
        # 航母骨架：水面舰 mover + 雷达/comm，验证不再被静默落成驱逐舰
        "name": "laydown-carrier",
        "route": "laydown",
        "requirement": "红方 1 艘航空母舰在 28 度北 125 度东海域巡逻，蓝方 1 架战斗机在 100 公里外接近，仿真 300 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # 反辐射弹：只打开机的雷达站，验证发射与命中链路
        "name": "laydown-arm",
        "route": "laydown",
        "requirement": "红方 1 架反辐射无人机携带 2 枚反辐射导弹，射程 40 公里，在 34 度北 119 度东空域巡逻；蓝方 1 个雷达站在正东 30 公里外，仿真 300 秒",
        "metrics": {"fires_min": 1, "hits_min": 1, "kills_min": 1},
    },
    {
        # 弹道导弹：300 km 级，验证弹道飞行时间与命中
        "name": "laydown-tbm",
        "route": "laydown",
        "requirement": "红方 1 辆战术弹道导弹发射车在 34 度北 119 度东，射程 300 公里；蓝方 1 个指挥所在正东 280 公里外，仿真 300 秒",
        "metrics": {"fires_min": 1, "hits_min": 1, "kills_min": 1},
    },
    {
        # S31 地面车辆剩余火力：反坦克导弹是最容易退化的一条——地面发射
        # 用错引信会当场 MISS，目标带 gun 又会先把自己打掉，所以固定用
        # 无火力指挥所当目标，并要求真命中
        "name": "laydown-ground-fire",
        "route": "laydown",
        "requirement": "红方 1 辆反坦克导弹发射车在 34 度北 119 度东，射程 4 公里；蓝方 1 个指挥所在正东 3 公里外，仿真 120 秒",
        "metrics": {"fires_min": 1, "hits_min": 1, "kills_min": 1},
    },
    {
        # S32 固定站点：电子对抗站只用 esm/jammer/comm 三个既有组件，但
        # esm 的 internal_link 依赖 track_proc；这里同时卡“干扰真的发出去”
        # 与“构件链接不断”，后者是 0 退出码下的静默失效
        "name": "laydown-station",
        "route": "laydown",
        "requirement": "红方 1 个电子对抗站在 34 度北 119 度东，蓝方 1 架预警机在正东 40 公里外、高度 9000 米，仿真 120 秒",
        "metrics": {"jammings_min": 1},
    },
    {
        # S33 卫星轨道：同步轨道要求定点不漂——一小时里星下点必须留在
        # 110E，探测窗口也要覆盖全程（GEO 的传感器能看见正下方地面）
        "name": "laydown-orbit",
        "route": "laydown",
        "requirement": "红方 1 颗地球同步通信卫星定点在 110 度东上空，蓝方 1 个指挥所在 1 度北 110 度东，仿真 1800 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # S34 电子侦察船：被动侦察，验收卡“真的收到对方雷达信号”；
        # 它自己不开雷达，所以探测事件只能来自 esm
        "name": "laydown-recon-ship",
        "route": "laydown",
        "requirement": "红方 1 艘电子侦察船在 30 度北 122 度东，蓝方 1 艘驱逐舰在 30 度北 123 度东，仿真 120 秒",
        "metrics": {"detect_attempts_min": 1},
    },
    {
        # S35 编制：1 营 3 连 × 3 辆 = 9 辆，指挥链要真的成树（营长车→连长车→车）；
        # 数量按“营×连×每连”核对，模型写 3 辆不会被静默接受
        "name": "laydown-organization",
        "route": "laydown",
        "requirement": "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，在 34 度北 119 度东；蓝方 1 个机步连，每连 4 辆步战车，在正东 40 公里外，仿真 180 秒",
    },
    {
        # 三层链路用例：与上一条同需求，用作新老装配的对照；两者的事件证据
        # 应当一致（2026-11-22 用 8 条真实场景做过逐项比对）
        "name": "blueprint-model",
        "route": "blueprint",
        "requirement": "红方 2 架歼-20 在 34 度北 119.6 度东空域巡逻，蓝方 2 架 F-35A 从 30 公里外接近，仿真 240 秒",
        "metrics": {"detect_attempts_min": 1},
    },
]

# 指标键由“证据字段 + 方向后缀”组成，方向只能是 min/max
METRIC_BOUNDS = {"min", "max"}


def _metric_failures(metrics: dict, evidence: dict) -> list[str]:
    """按声明的阈值检查运行证据，支撑指标型验收。

    Args:
        metrics: 形如 {"jammings_min": 5} 的阈值声明。
        evidence: `checks.evaluate` 产出的证据字典。

    Returns:
        未达标的描述列表；全部达标时为空。
    """
    failures: list[str] = []
    for key, want in metrics.items():
        field, _, bound = key.rpartition("_")
        if bound not in METRIC_BOUNDS or not field:
            failures.append(f"{key}：阈值键需以 _min 或 _max 结尾")
            continue
        actual = evidence.get(field)
        if actual is None:
            failures.append(f"{key}：证据中缺少 {field}")
        elif bound == "min" and actual < want:
            failures.append(f"{key}：实际 {actual} < 要求 {want}")
        elif bound == "max" and actual > want:
            failures.append(f"{key}：实际 {actual} > 允许 {want}")
    return failures


def _manifest_attempts(run_dir: Path) -> list[dict]:
    """从 manifest 提取每轮的模式与结果，便于报告展示。"""
    path = run_dir / "manifest.json"
    if not path.is_file():
        return []
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    attempts = []
    for item in manifest.get("attempts", []):
        mission = item.get("mission", {})
        assessment = item.get("assessment", {})
        attempts.append(
            {
                "attempt": item.get("attempt"),
                "generation_mode": item.get("generation_mode", ""),
                "mission_ok": bool(mission.get("ok")),
                "passed": bool(assessment.get("passed")),
            }
        )
    return attempts


def _run_graph_case(case: dict, max_attempts: int, run_dir: Path) -> dict:
    """走老的自由生成链路，产出与部署态一致的结果字段。"""
    state = run_graph(case["requirement"], max_attempts, run_dir.name)
    return {
        "status": state.get("status", "error"),
        "generations": state.get("generation", 0),
        "evidence": state.get("evidence", {}),
        "checks": state.get("checks", []),
        "missing": list(state.get("assessment", {}).get("missing", [])),
        "attempts": _manifest_attempts(run_dir),
    }


def _run_laydown_case(case: dict, with_behavior: bool, run_dir: Path) -> dict:
    """走部署态模板链路。

    模板只渲染一次、没有修复轮，所以生成轮数固定记 1；失败项直接取
    checks 里未通过的那几条，和 graph 链路的 `missing` 语义保持一致。
    """
    report = deploy(case["requirement"], run_dir.name, with_behavior=with_behavior)
    checks = report.get("checks", [])
    return {
        "status": report.get("status", "error"),
        "generations": 1,
        "evidence": report.get("evidence") or {},
        "checks": checks,
        "missing": [
            f"{check['name']}：{check['detail']}" for check in checks if not check["ok"]
        ],
        "attempts": [
            {
                "attempt": 1,
                "generation_mode": "behavior" if with_behavior else "laydown",
                "mission_ok": bool((report.get("mission") or {}).get("ok")),
                "passed": report.get("status") == "passed",
            }
        ],
    }


def _run_blueprint_case(case: dict, run_dir: Path) -> dict:
    """走三层蓝图链路，结果字段与另外两条链路保持同构。"""
    report = deploy_blueprint(case["requirement"], run_dir.name)
    checks = report.get("checks", [])
    return {
        "status": report.get("status", "error"),
        "generations": 1,
        "evidence": report.get("evidence") or {},
        "checks": checks,
        "missing": [
            f"{check['name']}：{check['detail']}" for check in checks if not check["ok"]
        ],
        "attempts": [
            {
                "attempt": 1,
                "generation_mode": "blueprint",
                "mission_ok": bool((report.get("mission") or {}).get("ok")),
                "passed": report.get("status") == "passed",
            }
        ],
    }


def run_case(case: dict, max_attempts: int = 3) -> dict:
    """执行单个回归用例并汇总结果。

    单例抛异常时记录错误，不中断整个回归集。

    Args:
        case: 用例字典，`route` 决定走哪条链路（默认 `graph`）。
        max_attempts: 仅对 `graph` 链路生效的最大生成轮数。

    Returns:
        含状态、轮数、检查项与失败项的单例结果。
    """
    settings = get_settings()
    route = case.get("route", "graph")
    run_id = f"regress-{datetime.now():%Y%m%d-%H%M%S}-{case['name']}"
    run_dir = settings.runs_dir / run_id
    started = time.monotonic()
    try:
        if route == "graph":
            outcome = _run_graph_case(case, max_attempts, run_dir)
        elif route == "blueprint":
            outcome = _run_blueprint_case(case, run_dir)
        else:
            outcome = _run_laydown_case(case, route == "laydown+behavior", run_dir)
        error = ""
    except Exception as exc:  # noqa: BLE001 - 批量回归需要隔离单例崩溃
        outcome = {
            "status": "error",
            "generations": 0,
            "evidence": {},
            "checks": [],
            "missing": [],
            "attempts": [],
        }
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.monotonic() - started
    evidence = outcome["evidence"] or {}
    # 没有 evt 说明工程根本没跑起来，此时报“指标缺失”只会掩盖真正的编译错误
    metric_failures = (
        _metric_failures(case.get("metrics", {}), evidence)
        if evidence.get("evt_present")
        else []
    )
    # 指标不达标也算失败：事件发生了不等于性能达标
    passed = outcome["status"] == "passed" and not metric_failures
    return {
        "name": case["name"],
        "requirement": case["requirement"],
        "route": route,
        "run_id": run_id,
        "status": outcome["status"],
        "passed": passed,
        "generations": outcome["generations"],
        "elapsed_sec": round(elapsed, 1),
        "error": error,
        "missing": outcome["missing"],
        "metric_failures": metric_failures,
        "metrics": case.get("metrics", {}),
        "checks": [
            {"name": check["name"], "ok": check["ok"], "detail": check["detail"]}
            for check in outcome["checks"]
        ],
        "attempts": outcome["attempts"],
        "run_dir": str(run_dir),
    }


def _markdown(report: dict) -> str:
    """把回归结果渲染成易读的 Markdown。"""
    summary = report["summary"]
    lines = [
        "# 端到端回归报告",
        "",
        f"- 开始：{report['started_at']}",
        f"- 结束：{report['finished_at']}",
        f"- max_attempts：{report['max_attempts']}",
        f"- 通过：{summary['passed']}/{summary['total']}（{summary['pass_rate']:.0%}）",
        f"- 总生成轮数：{summary['generations']}，平均 {summary['avg_generations']}",
        "- 分路径："
        + "，".join(
            f"{route} {bucket['passed']}/{bucket['total']}"
            for route, bucket in summary["by_route"].items()
        ),
        "",
        "| 用例 | 路径 | 结果 | 生成轮数 | mission | 确定性检查 | 耗时(s) |",
        "|------|------|------|----------|---------|------------|---------|",
    ]
    for result in report["results"]:
        checks_ok = sum(1 for check in result["checks"] if check["ok"])
        last = result["attempts"][-1] if result["attempts"] else None
        mission = "-" if last is None else ("ok" if last["mission_ok"] else "fail")
        lines.append(
            f"| {result['name']} | {result['route']} | "
            f"{'PASS' if result['passed'] else 'FAIL'} | "
            f"{result['generations']} | {mission} | "
            f"{checks_ok}/{len(result['checks'])} | {result['elapsed_sec']} |"
        )

    failures = [result for result in report["results"] if not result["passed"]]
    if failures:
        lines += ["", "## 失败详情", ""]
        for result in failures:
            lines.append(f"### {result['name']}")
            lines.append(f"- run_dir：`{result['run_dir']}`")
            if result["error"]:
                lines.append(f"- 异常：{result['error']}")
            for item in result.get("metric_failures", []):
                lines.append(f"- 指标未达标：{item}")
            for item in result["missing"]:
                lines.append(f"- {item}")
            lines.append("")
    return "\n".join(lines)


def run_all(
    cases: list[dict] | None = None,
    max_attempts: int = 3,
    report_dir: str | None = None,
) -> dict:
    """依次执行回归用例并写出报告。

    Args:
        cases: 用例列表；None 时使用内置的三类需求。
        max_attempts: 每个用例的最大生成轮数。
        report_dir: 报告目录；相对路径按项目根解析。

    Returns:
        含 summary、results 与 report_dir 的报告字典。
    """
    selected = cases if cases is not None else CASES
    started = datetime.now()
    results = [run_case(case, max_attempts) for case in selected]
    finished = datetime.now()
    passed = sum(1 for result in results if result["passed"])
    generations = sum(result["generations"] for result in results)
    # 分路径留基线：改渲染器和改提示词影响的是不同的用例集合
    by_route: dict[str, dict] = {}
    for result in results:
        bucket = by_route.setdefault(result["route"], {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(result["passed"])
    summary = {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "pass_rate": round(passed / len(results), 3) if results else 0.0,
        "generations": generations,
        "avg_generations": round(generations / len(results), 2) if results else 0.0,
        "elapsed_sec": round((finished - started).total_seconds(), 1),
        "by_route": by_route,
    }
    report = {
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": finished.isoformat(timespec="seconds"),
        "max_attempts": max_attempts,
        "summary": summary,
        "results": results,
    }

    root = Path(report_dir) if report_dir else Path("workspace") / "regressions" / f"{started:%Y%m%d-%H%M%S}"
    if not root.is_absolute():
        root = get_settings().project_root / root
    root.mkdir(parents=True, exist_ok=True)
    (root / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (root / "report.md").write_text(_markdown(report), encoding="utf-8")
    report["report_dir"] = str(root)
    return report