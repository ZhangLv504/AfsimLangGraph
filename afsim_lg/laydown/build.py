"""部署态想定：自然语言 → 结构化部署 → 渲染 → 运行 → 验收。

与 `graph` 那条链路的分工：`graph` 让模型直接写 AFSIM 代码，适合交战类
小场景；这里让模型只输出部署结构，代码由模板渲染，适合"多平台多装备的
初始态势"——结构固定，出错面小，并且验收能逐项对应到部署声明。
"""

import json
import math
from datetime import datetime
from pathlib import Path

from afsim_lg.afsim.evt import find_evt, parse_evt
from afsim_lg.afsim.runner import run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_instance_components,
    check_platform_types,
)
from afsim_lg.config import get_settings
from afsim_lg.contract import Expectation, PlatformSpec as ContractPlatform, ScenarioContract
from afsim_lg.graph.checks import evaluate
from afsim_lg.laydown.behavior import describe as describe_behavior
from afsim_lg.laydown.behavior import generate_behavior
from afsim_lg.laydown.behavior import merge as merge_behavior
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown
from afsim_lg.llm import chat

LAYDOWN_SYSTEM = """你是 AFSIM 想定的部署分析器。把用户需求解析成"初始部署态" JSON，只输出 JSON，不要解释。

结构：
{
  "scenario": "一句话概括",
  "duration_sec": 300,
  "radar_frequency_mhz": 9000,
  "platforms": [
    {"name": "red_fighter", "side": "red", "domain": "air", "count": 2,
     "equipment": ["radar", "comm"], "commander": false,
     "route": [{"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
               {"lat": 30.3, "lon": 120.2, "alt_m": 8000}]}
  ]
}

规则：
- name 用英文小写加下划线，同一方内不重名；count 表示同型平台数量。
- 需求里每提到一个阵营，就必须为该阵营单独输出至少一个平台对象。写“蓝方 1 架战斗机在对面空域”时，要输出一个 side 为 blue 的独立平台，不能并入红方。
- domain 只能是 air / ground / surface / subsurface。
- equipment 只能取 radar（搜索雷达）、eoir（光电红外侦察）、esm（电子侦察）、jammer（噪声干扰）、comm（数据链通信）、aam（空空导弹）、sam（地空导弹）。
- 需求写“携带/挂载/装备 X 枚导弹”“具备打击能力”时，给对应平台加 aam（空中平台）或 sam（地面/水面平台）；只是“侦察”“干扰”“通信”就不要加火力。
- 需求提到"路径 / 航线 / 巡逻 / 突防"就给 route 至少两个点，首点必须带 speed_kts；只是"部署 / 驻守 / 阵地"就给一个点。
- 高度：飞机 6000-12000 米，地面与水面 0 米。
- 每一方至少有一个平台 commander 为 true，作为指挥节点。
- 红蓝双方坐标要拉开到 30-80 公里，保证雷达能互相探测到。
- 不要虚构需求里没有的平台或装备；没提到通信就不要加 comm。
"""


def new_run_id() -> str:
    """生成按时间排序且不重复的部署态运行标识。"""
    return f"laydown-{datetime.now():%Y%m%d-%H%M%S}"


SIDE_WORDS = {"red": "红方", "blue": "蓝方", "green": "绿方", "white": "白方"}


def _semantic_problem(laydown: Laydown, requirement: str) -> str:
    """检查解析结果是否漏了需求里点名的阵营或平台。

    7B 常把“蓝方在同一空域接近”这类描述整段丢掉，只输出红方平台。
    结构本身合法，但兵力残缺，必须在重试阶段就发现。

    Args:
        laydown: 解析出的部署态。
        requirement: 用户原始需求。

    Returns:
        问题描述；没有问题时为空字符串。
    """
    for side, word in SIDE_WORDS.items():
        if word in requirement and not laydown.of_side(side):
            return f"需求提到{word}，但 platforms 里没有任何 {side} 平台"
    if not laydown.platforms:
        return "platforms 为空，至少要为需求里提到的每一方输出一个平台"
    if any(word in requirement for word in ("导弹", "火力", "打击", "交战")):
        if not any({"aam", "sam"} & set(p.equipment) for p in laydown.platforms):
            return "需求要求火力，但没有任何平台的 equipment 含 aam 或 sam"
    return ""


def parse_laydown(requirement: str) -> tuple[Laydown, str]:
    """把自然语言解析成部署态，失败或兵力残缺时重试一次。

    Args:
        requirement: 用户原始需求。

    Returns:
        部署态与错误信息；成功时错误为空字符串。
    """
    prompt = f"【用户想定】\n{requirement}"
    error = ""
    for _ in range(3):
        try:
            raw = chat(
                LAYDOWN_SYSTEM + (f"\n上一次校验失败：{error}" if error else ""),
                prompt,
                json_mode=True,
            )
            laydown = Laydown.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValueError) as exc:
            # pydantic 的 ValidationError 属于 ValueError，一并按解析失败处理
            error = str(exc)[:500]
            continue
        problem = _semantic_problem(laydown, requirement)
        if not problem:
            return laydown, ""
        error = problem
    return Laydown(scenario=requirement.strip()[:100]), error


def _contract_of(laydown: Laydown) -> ScenarioContract:
    """把部署声明转成验收契约，让既有检查项直接可用。

    期望事件由装备推导：谁有雷达就验探测、谁有干扰机就验干扰、谁有通信
    就验通联。部署态不对交战结果作要求，所以不推导 fire/hit/kill。
    """
    platforms: list[ContractPlatform] = []
    for platform in laydown.platforms:
        platforms.append(
            ContractPlatform(
                side=platform.side,
                domain=platform.domain,
                count=platform.count,
                main_entity=platform.name,
                sensors=[
                    {"radar": "雷达", "eoir": "光电", "esm": "电子侦察"}[item]
                    for item in platform.equipment
                    if item in {"radar", "eoir", "esm"}
                ],
                weapons=[
                    label
                    for item, label in (
                        ("jammer", "干扰机"),
                        ("aam", "武器"),
                        ("sam", "武器"),
                    )
                    if item in platform.equipment
                ],
            )
        )

    # 不对具体某一方的事件提期望：部署态里“蓝方雷达被红方干扰压制”
    # 是合理结果，按方判会误伤。功能是否工作由 deploy 里的整体检查负责。
    expectations: list[Expectation] = []

    return ScenarioContract(
        summary=laydown.scenario,
        duration_sec=laydown.duration_sec,
        platforms=platforms,
        expectations=expectations,
    )


def deploy(
    requirement: str, run_id: str | None = None, with_behavior: bool = False
) -> dict:
    """执行一次部署态生成与验收。

    Args:
        requirement: 用户自然语言需求。
        run_id: 指定运行标识；不传时按时间生成。
        with_behavior: 是否在态势之上追加行为层片段。

    Returns:
        含状态、部署结构、检查项与证据的摘要字典。
    """
    settings = get_settings()
    run_id = run_id or new_run_id()
    run_dir = settings.runs_dir / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    # 早退分支也要带上行为层占位，先初始化避免未赋值就引用
    behavior: dict = {}

    laydown, parse_error = parse_laydown(requirement)
    (run_dir / "laydown.json").write_text(
        laydown.model_dump_json(indent=1), encoding="utf-8"
    )
    if parse_error:
        (run_dir / "laydown_error.txt").write_text(parse_error, encoding="utf-8")

    if parse_error and not laydown.platforms:
        # 解析彻底失败时不要拿空工程去跑，直接如实报错
        report = {
            "run_id": run_id,
            "requirement": requirement,
            "status": "failed",
            "parse_error": parse_error,
            "laydown": laydown.model_dump(),
            "behavior": behavior,
            "contract": {},
            "mission": {"ok": False, "errors": [parse_error]},
            "checks": [],
            "evidence": {},
            "run_dir": str(run_dir),
        }
        (run_dir / "manifest.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report

    files = render(laydown)
    fragment = ""
    if with_behavior:
        fragment, behavior_error = generate_behavior(requirement, laydown)
        if fragment:
            # 行为片段单独留痕，同时并进 main.txt 参与真正的编译
            files["behavior.txt"] = fragment
            files["main.txt"] = merge_behavior(files["main.txt"], fragment)
            behavior = describe_behavior(laydown, fragment)
        else:
            behavior = {"error": behavior_error}
    for name, text in files.items():
        (run_dir / name).write_text(text, encoding="utf-8")

    static_errors = (
        check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_instance_components(files)
    )
    mission: dict = {"ok": False, "errors": static_errors}
    if not static_errors:
        result = run_mission(run_dir, timeout_sec=300)
        mission = {
            "ok": result.ok,
            "exit_code": result.exit_code,
            "elapsed_sec": round(result.elapsed_sec, 3),
            "errors": result.errors,
            "timed_out": result.timed_out,
        }
        (run_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")

    evt_path = find_evt(run_dir)
    summary = parse_evt(evt_path) if evt_path else None
    contract = _contract_of(laydown)
    checks, evidence = evaluate(contract, files["main.txt"], summary)
    checks += _function_checks(laydown, evidence)
    checks += _sequence_checks(requirement, summary)
    if with_behavior:
        checks.append(
            {
                "name": "行为片段",
                "ok": bool(fragment),
                "detail": (
                    "编辑平台：" + "、".join(behavior.get("edited_platforms", []))
                    if fragment
                    else behavior.get("error", "未生成")
                ),
            }
        )

    passed = mission["ok"] and all(check["ok"] for check in checks)
    report = {
        "run_id": run_id,
        "requirement": requirement,
        "status": "passed" if passed else "failed",
        "parse_error": parse_error,
        "laydown": laydown.model_dump(),
        "behavior": behavior,
        "contract": contract.model_dump(),
        "mission": mission,
        "checks": checks,
        "evidence": evidence,
        "run_dir": str(run_dir),
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _distance_km(a, b) -> float:
    """按首航点算两个平台的大圆距离，用于判断物理上是否够得着。"""
    lat1, lon1 = math.radians(a.route[0].lat), math.radians(a.route[0].lon)
    lat2, lon2 = math.radians(b.route[0].lat), math.radians(b.route[0].lon)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _closest_km(laydown, side_a: str, side_b: str) -> float:
    """两方平台之间的最近距离；任一方为空时返回无穷大。"""
    pairs = [
        _distance_km(a, b)
        for a in laydown.of_side(side_a)
        for b in laydown.of_side(side_b)
        if a.route and b.route
    ]
    return min(pairs) if pairs else float("inf")


def _function_checks(laydown: Laydown, evidence: dict) -> list[dict]:
    """检查各装备是否真的在运行。

    只问“有没有产生事件”，不问是哪一方、压没压制成功——部署态关心的是
    初始态势搭得对不对，战术胜负留给后续交战阶段。
    """
    checks: list[dict] = []
    sides = laydown.sides
    if any(laydown.has_equipment(side, "radar") for side in sides):
        attempts = evidence.get("detect_attempts") or 0
        checks.append(
            {
                "name": "雷达探测",
                "ok": attempts > 0,
                "detail": f"探测尝试 {attempts} 次，最远 "
                f"{evidence.get('max_detect_range_km', 0.0):g} km",
            }
        )
    if any(laydown.has_equipment(side, "jammer") for side in sides):
        jammings = evidence.get("jammings") or 0
        checks.append(
            {
                "name": "干扰发射",
                "ok": jammings > 0,
                "detail": f"干扰尝试 {jammings} 次，最大 J/S "
                f"{evidence.get('max_jammer_js_db', 0.0):g} dB",
            }
        )
    fire_platforms = [
        platform
        for platform in laydown.platforms
        if {"aam", "sam"} & set(platform.equipment)
    ]
    if fire_platforms:
        # 射程 12 km 内才要求真的开火；部署相距几十公里时只验挂载
        nearest = min(
            (
                _closest_km(laydown, platform.side, other)
                for platform in fire_platforms
                for other in laydown.sides
                if other != platform.side
            ),
            default=float("inf"),
        )
        if nearest <= 12.0:
            fires = evidence.get("fires") or 0
            checks.append(
                {
                    "name": "火力交战",
                    "ok": fires > 0,
                    "detail": f"发射 {fires} 次，命中 {evidence.get('hits') or 0} 次，"
                    f"摧毁 {evidence.get('kills') or 0} 个",
                }
            )
        else:
            checks.append(
                {
                    "name": "火力挂载",
                    "ok": True,
                    "detail": f"最近敌方 {nearest:.0f} km，超出 12 km 交战距离，只验挂载",
                }
            )

    # 同方只有一个通信节点时没有对端，发不出消息是正常的
    comm_nodes = 0
    for side in sides:
        members = [
            item
            for item in laydown.of_side(side)
            if "comm" in item.equipment or item.commander
        ]
        comm_nodes = max(comm_nodes, len(members))
    if comm_nodes >= 2:
        messages = evidence.get("messages") or 0
        checks.append(
            {
                "name": "通信链路",
                "ok": messages > 0,
                "detail": f"消息 {messages} 条，送达率 "
                f"{evidence.get('comm_delivery_ratio', 0.0):g}",
            }
        )
    return checks


def _sequence_checks(requirement: str, summary) -> list[dict]:
    """检查需求里声明的先后关系是否真的成立。

    部署态只关心“有没有发生”，含行为的需求往往还要求顺序，比如“雷达发现后
    才发射”。这里用事件时间戳做最小验证，不追求覆盖所有时序表达。
    """
    if summary is None:
        return []
    detect_first = any(word in requirement for word in ("发现后", "探测后", "识别后"))
    fire_after = any(word in requirement for word in ("发射", "开火", "攻击", "打击"))
    if not (detect_first and fire_after):
        return []
    if not summary.detections or not summary.fires:
        return [
            {
                "name": "事件顺序",
                "ok": False,
                "detail": "要求先发现后发射，但缺少探测或发射事件",
            }
        ]
    detect_time = summary.detections[0]["time"]
    fire_time = summary.fires[0]["time"]
    return [
        {
            "name": "事件顺序",
            "ok": fire_time >= detect_time,
            "detail": f"首次探测 {detect_time:g}s，首次发射 {fire_time:g}s",
        }
    ]
