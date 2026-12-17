"""部署结构修复：失败摘要、块级补丁与整份重写。"""

import json
from pydantic import BaseModel, ConfigDict

from afsim_lg.adapters.models import get_gateway
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.issues import Issue, issue_prompt, issues_from_attempt, patch_context, retry_policy
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.parse import (
    LAYDOWN_SYSTEM,
    _merge_duplicate_names,
    _sanitize_payload,
    _semantic_problem,
)
from afsim_lg.laydown.schema import PLATFORM_FIELDS, Laydown, export_v1_subset
from afsim_lg.ports.model import (
    ModelError,
    ModelGateway,
    ModelOutputError,
    NON_RETRYABLE_MODEL_ERRORS,
    validate_structured,
)


class _RepairPatchPayload(BaseModel):
    """部署块级补丁结构化网关校验模型。"""

    model_config = ConfigDict(extra="allow")

    laydown: dict | None = None
    ops: list[dict] | None = None
    remove: list[str] | None = None


REPAIR_LAYDOWN_SYSTEM = LAYDOWN_SYSTEM + """
这次是修正任务：上一次生成的部署结构没有通过验收，失败原因随消息给出。
请只输出修正后的完整 JSON，保持结构不变，只改导致失败的部分，不要解释。
"""


# 块级补丁：让模型只报"改哪几个字段"，比整份重写省一半输出、也更容易守住
# 已经对的部分（整份重写经常顺手改坏原本通过的字段）
REPAIR_PATCH_SYSTEM = """你是 AFSIM 部署结构的补丁生成器。上一次部署没有通过验收，
请只输出修改补丁，不要输出完整结构，不要解释。

输出格式：
{"laydown": {"<顶层字段>": <新值>},
 "ops": [{"platform": "<已存在的平台名>", "set": {"<字段>": <新值>}}],
 "remove": ["<平台名>"]}

- 顶层字段：scenario、duration_sec、radar_frequency_mhz、radar_range_km；
- 平台字段：role、domain、equipment、count、route、relative、spacing_km、
  spacing_bearing_deg、commander、weapon_quantity、weapon_range_km、
  magazine_depth、reload_increment、wave_count、wave_interval_sec、wave_intervals；
- 不能新增平台；需要换位置就给 route（每点含 lat/lon/alt_m，首点带 speed_kts）；
- 只改导致失败的字段，能改一个字段就不要重写 route；数组字段整段替换。
- 消息会给出稳定的错误码与路径（如 REQUIREMENT_COUNT @ platforms[*].count），
  patch 必须对应该 code + path，不要按中文检查名猜字段。
"""


# 修复轮预算：两次足够覆盖“首轮漏平台 + 修完又踩装备约束”这类连锁问题，
# 再多会显著拉长单例耗时，而收益主要来自第一轮
REPAIR_BUDGET = 2
BEHAVIOR_REPAIR_BUDGET = 2

REPAIR_BEHAVIOR_SYSTEM = """你是 AFSIM 战术行为脚本修复器。
底座 Laydown 与平台设备已经固定，绝不修改平台定义，只能修复 `behavior.txt` 中的 `edit platform <平台名>` 块。

硬性要求：
- 只输出修正后的完整 `edit platform ... end_platform` 块，不要输出解释或 markdown 围栏。
- 平台名、Sensor/Weapon/Comm 槽位名必须严格匹配下方清单；单实例声明（清单中未用 ` / ` 并列）必须使用原名，禁止自行加 `_1`；多实例声明必须用带序号的实例名（如 `red_fighter_1`），禁止用声明基名（如 `red_fighter`）。
- edit 块顶层只能用 `add`/`edit`/`delete` 引入组件；禁止裸设备名行（如单独一行 `radar`）与 `set ...` 之类伪命令，校验会直接拦截。
- 只能使用 AFSIM 2.9 合法脚本 API（如 `PLATFORM.MasterTrackList()`、`PLATFORM.Sensor("radar")`、`PLATFORM.Weapon("aam")`、`PLATFORM.Comm("datalink")`、`WsfSimulation.FindPlatform(...)`）。
"""


def _event_timeline(summary) -> str:
    """把 evt 里各类事件的首次时刻压成一行。

    检查项只说“没有发射”，看不出是没探测到还是射程外；带上时间线，
    修复轮才能判断该改装备、改位置还是改射程。

    Args:
        summary: `EvtSummary` 或 None。

    Returns:
        形如“首次探测 0s，首次发射 6s”的说明；没有事件时为空串。
    """
    if summary is None:
        return ""
    labels = (
        ("detections", "首次探测"),
        ("fires", "首次发射"),
        ("hits", "首次命中"),
        ("kills", "首次毁伤"),
        ("jammings", "首次干扰"),
        ("messages", "首次通信"),
    )
    parts = [
        f"{label} {items[0]['time']:g}s"
        for field_name, label in labels
        if (items := getattr(summary, field_name, None))
    ]
    return "，".join(parts)


def _failure_brief(attempt: dict) -> str:
    """把一次失败的证据压成一段可回灌给模型的说明。

    只列“哪条检查没过”对 7B 帮助有限，模型不知道该改哪个字段；补上运行
    证据与事件时间线后，“探测 0 次”“发射 0 次”“命中 0 次”能直接指向
    装备、位置或射程。

    Args:
        attempt: `_attempt` 的结果字典。

    Returns:
        不超过 1600 字的失败说明。
    """
    lines: list[str] = []
    if not attempt["mission"]["ok"]:
        # 优先用带 file:line 的场景错误。无位置的报错是运行环境问题
        # （日志、event_pipe 写不进去），拿去做修复提示模型会改错地方。
        known = attempt["mission"].get("errors") or []
        environment = set(attempt["mission"].get("environment_errors") or [])
        errors = [item for item in known if item not in environment] or known
        errors = errors or ["mission.exe 执行失败"]
        lines.append(
            "mission.exe 报错：" + "；".join(str(item)[:120] for item in errors[:4])
        )
    failed = [check for check in attempt["checks"] if not check["ok"]]
    if failed:
        lines.append(
            "未通过的检查："
            + "；".join(
                f"{check['name']}（{check['detail'][:80]}）" for check in failed[:8]
            )
        )
    evidence = attempt.get("evidence") or {}
    if evidence:
        lines.append(
            "运行证据：仿真 {last:g}s，探测 {detect} 次，发射 {fires} 次，命中 {hits} 次，"
            "毁伤 {kills} 个，干扰 {jam} 次，通信 {msg} 条，最大 J/S {js:g} dB".format(
                last=evidence.get("last_time_sec") or 0.0,
                detect=evidence.get("detections") or 0,
                fires=evidence.get("fires") or 0,
                hits=evidence.get("hits") or 0,
                kills=evidence.get("kills") or 0,
                jam=evidence.get("jammings") or 0,
                msg=evidence.get("messages") or 0,
                js=evidence.get("max_jammer_js_db") or 0.0,
            )
        )
    timeline = attempt.get("timeline") or ""
    if timeline:
        lines.append("事件时间线：" + timeline)
    return "\n".join(lines)[:1600]


def _repair_worthy(attempt: dict) -> bool:
    """判断这次失败值不值得回灌模型修结构。"""
    issues = issues_from_attempt(attempt)
    return retry_policy(issues, bool(attempt.get("mission", {}).get("ok"))).action == "repair"


def _apply_patch(laydown: Laydown, patch: dict) -> tuple[Laydown | None, str]:
    """把块级补丁应用到现有结构上，返回新结构。

    补丁只描述“哪个平台改哪个字段”，已经对的平台与字段原样保留——这正是
    整份重写最容易搞坏的地方。应用后统一走一次 `model_validate`，让
    pydantic 重新校验取值范围，而不是把非法值直接写进结构。

    Args:
        laydown: 上一次的结构。
        patch: 模型输出的补丁字典。

    Returns:
        (补丁后的结构或 None, 失败原因)。
    """
    if not isinstance(patch, dict):
        return None, "补丁不是 JSON 对象"
    ops = patch.get("ops") or []
    remove = patch.get("remove") or []
    top = patch.get("laydown") or {}
    if not isinstance(ops, list) or not isinstance(remove, list) or not isinstance(top, dict):
        return None, "ops/remove/laydown 的类型不对"
    if not ops and not remove and not top:
        return None, "补丁为空"
    data = laydown.model_dump()
    platforms = {item["name"]: item for item in data["platforms"]}
    for field, value in top.items():
        if field not in Laydown.model_fields:
            return None, f"未知顶层字段 {field}"
        data[field] = value
    for op in ops:
        if not isinstance(op, dict):
            return None, "ops 里的条目必须是对象"
        name = op.get("platform")
        if name not in platforms:
            return None, f"补丁指向不存在的平台 {name}"
        changes = op.get("set") or {}
        if not isinstance(changes, dict) or not changes:
            return None, f"{name} 的补丁没有 set"
        for field, value in changes.items():
            if field not in PLATFORM_FIELDS:
                return None, f"未知平台字段 {field}"
            platforms[name][field] = value
    for name in remove:
        if name not in platforms:
            return None, f"删除不存在的平台 {name}"
        data["platforms"] = [item for item in data["platforms"] if item["name"] != name]
    try:
        return Laydown.model_validate(data), ""
    except ValueError as exc:
        return None, f"补丁应用后结构非法：{str(exc)[:200]}"


def _repair_laydown(
    requirement: str,
    laydown: Laydown,
    brief: str,
    issues: list[Issue] | None = None,
    *,
    spec: RequirementSpec,
    gateway: ModelGateway | None = None,
    chat_fn=None,
    normalize_fn=None,
) -> tuple[Laydown | None, str, list[dict]]:
    """按失败原因修正部署结构：先试块级补丁，不成立再整份重写。

    Args:
        requirement: 用户原始需求。
        laydown: 上一次的结构。
        brief: `_failure_brief` 生成的失败说明。
        issues: 稳定错误码与路径；提供时 patch 提示词只携带相关字段。
        spec: 与首次解析相同的需求事实，供修复后的归一化复用。
        gateway: 可选模型网关；默认按配置选择。
        chat_fn: 仅用于兼容历史 `build.chat` 替换的旧文本函数。
        normalize_fn: 可选归一化函数；默认使用 `afsim_lg.laydown.normalize._normalize`。

    Returns:
        (修正后的结构或 None, 跳过原因, 补丁内容)；补丁为空表示走了整份重写。
    """
    model = None if chat_fn is not None else (gateway or get_gateway())
    normalize = normalize_fn or _normalize

    issue_list = issues or []
    failure = issue_prompt(issue_list) if issue_list else brief
    context = patch_context(laydown, issue_list) if issue_list else {}
    if not context:
        context = export_v1_subset(laydown)
    patch_prompt = (
        f"【用户想定】\n{requirement}\n\n"
        f"【失败项】\n{failure}\n\n"
        f"【相关字段】\n{json.dumps(context, ensure_ascii=False, indent=1)}"
    )
    full_prompt = (
        f"【用户想定】\n{requirement}\n\n"
        f"【上一次的部署结构】\n{json.dumps(export_v1_subset(laydown), ensure_ascii=False, indent=1)}\n\n"
        f"【失败原因】\n{brief}"
    )
    try:
        if chat_fn is not None:
            patch = json.loads(chat_fn(REPAIR_PATCH_SYSTEM, patch_prompt, json_mode=True))
        else:
            patch = model.structured(
                REPAIR_PATCH_SYSTEM, patch_prompt, schema=_RepairPatchPayload
            )
    except NON_RETRYABLE_MODEL_ERRORS:
        raise
    except (ModelOutputError, json.JSONDecodeError, ValueError):
        patch = None
    if patch is not None:
        fixed, patch_error = _apply_patch(laydown, patch)
        if fixed is not None:
            _merge_duplicate_names(fixed, requirement)
            problem = _semantic_problem(fixed, requirement)
            if not problem:
                normalize(fixed, spec)
                return fixed, "", [patch]
            patch_error = f"补丁后仍有语义问题：{problem}"
    else:
        patch_error = "补丁不是合法 JSON"
    # 补丁不成（模型没按格式给、指向不存在的平台、改完仍不合法）就退回整份重写
    try:
        if chat_fn is not None:
            raw_payload = json.loads(
                chat_fn(REPAIR_LAYDOWN_SYSTEM, full_prompt, json_mode=True)
            )
        else:
            raw_payload = model.structured(
                REPAIR_LAYDOWN_SYSTEM, full_prompt, schema=Laydown
            )
        fixed = validate_structured(
            Laydown, _sanitize_payload(raw_payload), gateway=model
        )
    except NON_RETRYABLE_MODEL_ERRORS:
        raise
    except (ModelOutputError, json.JSONDecodeError, ValueError) as exc:
        return None, f"补丁失败（{patch_error}），整份重写也不合法：{str(exc)[:200]}", []
    _merge_duplicate_names(fixed, requirement)
    problem = _semantic_problem(fixed, requirement)
    if problem:
        return None, f"补丁失败（{patch_error}），整份重写仍有语义问题：{problem}", []
    normalize(fixed, spec)
    return fixed, "", []


def _behavior_error_refs(brief: str) -> str:
    try:
        from afsim_lg.rag.provider import search_error_refs

        keywords = [
            token
            for token in ("WSF_SCRIPT_PROCESSOR", "on_update", "WsfTrack", "StartJamming", "SendMessage")
            if token.lower() in brief.lower()
        ] or ["WSF_SCRIPT_PROCESSOR"]
        hits = search_error_refs(keywords, k=2)
    except Exception:  # noqa: BLE001
        return ""
    return "\n\n".join(
        f"[{hit.get('metadata', {}).get('path', '')}]\n{hit.get('document', '')[:600]}"
        for hit in hits
        if hit.get("document")
    )


def repair_behavior(
    requirement: str,
    laydown: Laydown,
    current_fragment: str,
    brief: str,
    *,
    gateway=None,
) -> tuple[str, str]:
    """行为专属修复闭环：只定向重修 behavior.txt，绝不动底座 Laydown。"""
    from afsim_lg.adapters.models import get_gateway
    from afsim_lg.laydown.behavior import (
        _platform_catalog,
        _strip_code_fence,
        check_fragment,
        fragment_errors,
        normalize_single_instance_aliases,
    )

    model = gateway or get_gateway(for_behavior=True)
    catalog = _platform_catalog(laydown)
    refs = _behavior_error_refs(brief)
    prompt = (
        f"【用户需求】\n{requirement}\n\n"
        f"【可用平台与真实槽位（只读，不可更改）】\n{catalog}\n\n"
        f"【当前 behavior.txt】\n{current_fragment or '（空）'}\n\n"
        f"【失败诊断与报错行】\n{brief}\n\n"
        + (f"【语法与错误参考】\n{refs}\n\n" if refs else "")
        + "请输出修正后的 edit platform 块。"
    )
    try:
        raw = model.text(REPAIR_BEHAVIOR_SYSTEM, prompt)
    except ModelError as exc:
        return "", f"行为修复模型不可用：{exc.safe_summary()}"
    except Exception as exc:  # noqa: BLE001
        return "", f"行为修复模型不可用：{type(exc).__name__}: {exc}"
    fixed = _strip_code_fence(raw)
    fixed, _aliases = normalize_single_instance_aliases(fixed, laydown)
    problem = check_fragment(fixed, laydown)
    if problem:
        return "", problem
    builtin_errs = fragment_errors(fixed)
    if builtin_errs:
        return "", "；".join(builtin_errs)
    return fixed, ""
