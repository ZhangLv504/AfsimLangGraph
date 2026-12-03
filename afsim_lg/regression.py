"""固定需求的端到端回归集。

用例全部走部署态主线：`laydown`（模板渲染）与 `laydown+behavior`（追加行为
片段），`blueprint` 走三层蓝图。三条链路共用同一套验收，任何一条退化都能在
报告里按 `route` 分组看出。
"""

import json
import time
from datetime import datetime
from pathlib import Path

from afsim_lg.blueprint import deploy_blueprint
from afsim_lg.config import get_settings
from afsim_lg.laydown.build import deploy

CASES = [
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
        "expected_status": "approximated",
        "requirement": "红方 1 架战斗机携带导弹在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在附近空域接近；红方雷达发现目标后随后发射导弹，仿真 120 秒",
        "metrics": {"fires_min": 1},
    },
    {
        # S9 行为 A/B：近距单发，检查行为片段在目标进入包线后完成发射
        "name": "laydown-behavior-close-fire",
        "route": "laydown+behavior",
        "expected_status": "approximated",
        "requirement": "红方 1 架战斗机携带导弹在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在 20 公里外接近；红方雷达发现目标后发射一枚导弹，仿真 120 秒",
        "metrics": {"fires_min": 1},
    },
    {
        # S9 行为 A/B：多实例行为，检查片段能分别编辑两架已展开的战斗机
        "name": "laydown-behavior-pair-fire",
        "route": "laydown+behavior",
        "expected_status": "approximated",
        "requirement": "红方 2 架战斗机携带导弹在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在附近空域接近；每架红方战斗机发现目标后各发射一枚导弹，仿真 120 秒",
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
        # 编队用例：4 机按 5 公里展开、双方迎面航向；未给红蓝距离，不要求探测或交战
        "name": "laydown-formation",
        "route": "laydown",
        "requirement": "红方 4 架战斗机编队飞行，间距 5 公里，蓝方 2 架战斗机迎面接近，仿真 180 秒",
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
        # S31 地面车辆剩余火力：反坦克导弹用近炸引信 + Pk=0.8 概率杀伤模型；
        # 回归用 terminal_hits_min（WEAPON_HIT 或 Miss_Distance<=5m 的 WEAPON_MISSED）
        # 解耦“制导/引信到达包线”与“单发 20% 概率抽签”，1s 引信自毁或打偏仍会失败。
        "name": "laydown-ground-fire",
        "route": "laydown",
        "requirement": "红方 1 辆反坦克导弹发射车在 34 度北 119 度东，射程 4 公里；蓝方 1 个指挥所在正东 3 公里外，仿真 120 秒",
        "metrics": {"fires_min": 1, "terminal_hits_min": 1},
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
    {
        "name": "laydown-wingman-cover",
        "route": "laydown+behavior",
        "requirement": "红方 2 架战斗机在 30 度北 120 度东空域执行双机巡逻并开启雷达搜索；蓝方 2 架战斗机从东南方向低空突防接近，进入射程后尝试锁定并攻击红方长机，红方发现目标后由僚机掩护并实施反击，仿真 240 秒",
        "expected_status": "approximated",
        "metrics": {"messages_min": 1, "fires_min": 1},
    },
    {
        "name": "laydown-iads-chain",
        "route": "laydown",
        "expected_status": "supported",
        "requirement": "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署；蓝方 1 架无人机从东侧远距离接近；仿真 1800 秒",
        "metrics": {"bm_assignments_min": 1, "fires_min": 1},
    },
    {
        # IFF：官方 iff_mapping + hostiles-only；绿方中立 UCAV 只做负向验证，
        # 需求没给友方/中立实弹或 unknown 目标，整体仍按 approximated 验收
        "name": "laydown-iads-iff",
        "route": "laydown",
        "expected_status": "approximated",
        "requirement": "红方 1 个防空指挥所、1 个防空营、1 部预警雷达、1 部搜索雷达、1 部跟踪雷达、1 个防空导弹发射器在 34 度北 119 度东部署，具备敌我识别能力；蓝方 1 架无人机从东侧远距离接近；绿方 1 架无人机从东侧远距离接近；仿真 1800 秒",
        "metrics": {"bm_assignments_min": 1, "fires_min": 1},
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


def _run_laydown_case(case: dict, with_behavior: bool, run_dir: Path) -> dict:
    """走部署态模板链路。

    模板只渲染一次、没有修复轮，所以生成轮数固定记 1；失败项直接取
    checks 里未通过的那几条，与报告里的 `missing` 字段保持一致。
    """
    report = deploy(case["requirement"], run_dir.name, with_behavior=with_behavior)
    checks = report.get("checks", [])
    return {
        "status": report.get("status", "error"),
        "fail": report.get("fail", 0 if report.get("status") == "passed" else 1),
        "fail_reason": report.get("fail_reason", ""),
        "generations": 1,
        "evidence": report.get("evidence") or {},
        "capabilities": report.get("capabilities") or {},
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
        "fail": report.get("fail", 0 if report.get("status") == "passed" else 1),
        "fail_reason": report.get("fail_reason", ""),
        "generations": 1,
        "evidence": report.get("evidence") or {},
        "capabilities": report.get("capabilities") or {},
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
        case: 用例字典，`route` 决定走哪条链路（默认 `laydown`）。
        max_attempts: 兼容旧脚本保留，主线模板链路固定单轮生成，不再生效。

    Returns:
        含状态、轮数、检查项与失败项的单例结果。
    """
    settings = get_settings()
    route = case.get("route", "laydown")
    run_id = f"regress-{datetime.now():%Y%m%d-%H%M%S}-{case['name']}"
    run_dir = settings.runs_dir / run_id
    started = time.monotonic()
    try:
        if route == "blueprint":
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
    expected_status = case.get("expected_status", "passed")
    mission_ok = bool(outcome["attempts"][-1]["mission_ok"]) if outcome["attempts"] else False
    if expected_status == "approximated":
        behavior_failures = [
            check
            for check in outcome["checks"]
            if not check.get("ok") and check.get("name") not in {"能力边界", "能力边界（软拦）"}
        ]
        passed = (
            outcome["status"] in {"approximated", "failed"}
            and mission_ok
            and (outcome.get("capabilities") or {}).get("approximated", 0) > 0
            and not behavior_failures
            and not metric_failures
        )
    else:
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
        max_attempts: 兼容旧脚本保留，写入报告；不再影响生成轮数。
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

    settings = get_settings()
    root = Path(report_dir) if report_dir else settings.workspace_root / "regressions" / f"{started:%Y%m%d-%H%M%S}"
    if not root.is_absolute():
        root = settings.project_root / root
    root.mkdir(parents=True, exist_ok=True)
    (root / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (root / "report.md").write_text(_markdown(report), encoding="utf-8")
    report["report_dir"] = str(root)
    return report