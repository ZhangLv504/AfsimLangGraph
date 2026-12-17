"""阶段 46 第 1/2 梯队行为抽取与确定性编译。

模型只负责把原文映射到受控 IR；平台实例、槽位、原文 span、脚本和传感器
初态均由代码确定。本模块不导入 ``render``：渲染器会反向调用
``behavior_controls`` / ``compile_behaviors``，导入渲染层会形成循环。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from afsim_lg.adapters.models import get_gateway
from afsim_lg.domain.tactics import (
    COOPERATIVE_RE as _COOPERATIVE_RE,
    COUNTERATTACK_RE as _COUNTERATTACK_RE,
    DETECT_JAM_FIRE_RE as _DETECT_JAM_FIRE_RE,
    DETECT_REPORT_RE as _DETECT_REPORT_RE,
    DYNAMIC_SEAD_RE as _DYNAMIC_SEAD_RE,
    ESCORT_GUARD_RE as _ESCORT_GUARD_RE,
    PERIODIC_REPORT_RE as _PERIODIC_REPORT_RE,
    PER_UNIT_SALVO_RE as _PER_UNIT_SALVO_RE,
    TACTIC_MACROS,
    TACTIC_MACRO_BY_KEY,
    TARGETED_ATTACK_RE as _TARGETED_ATTACK_RE,
    WINGMAN_COVER_RE as _WINGMAN_COVER_RE,
    ActionSpec,
    AltitudeProfileSpec,
    BehaviorRule,
    BehaviorSpecPayload,
    Selector,
    TriggerSpec,
    has_controlled_tactic,
)
from afsim_lg.laydown.platforms import MODELS, _alias_regex, model_by_key
from afsim_lg.laydown.roles import ROLES, role_by_key
from afsim_lg.laydown.schema import Laydown, PlatformSpec
from afsim_lg.laydown.build_ir.common import default_fire_range_km
from afsim_lg.ports.model import (
    ModelGateway,
    NON_RETRYABLE_MODEL_ERRORS,
    validate_structured,
)

FIRE_EQUIPMENT = ("aam", "sam", "gun", "spaa", "atgm", "arm", "tbm")
SUPPORTED_TRIGGERS = frozenset(
    {
        "on_start",
        "on_time",
        "on_interval",
        "on_detect",
        "on_in_range",
        "on_track_received",
        "on_message_received",
        "on_under_attack",
        "on_track_lost",
    }
)
SUPPORTED_ACTIONS = frozenset(
    {
        "set_altitude_profile",
        "sensor_off",
        "sensor_on",
        "hold_fire",
        "engage_target",
        "share_track",
        "send_message",
        "maneuver_intercept",
        "maneuver_escort",
        "maneuver_evade",
        "jam_on",
        "jam_off",
        "cease_fire",
        "assign_task",
        "set_speed_profile",
        "maneuver_orbit",
    }
)
_RULE_ID_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_DYNAMIC_BANDWIDTH_RE = re.compile(
    r"(?:带宽|bandwidth)\s*(?:为|是|=|:)?\s*(\d+(?:\.\d+)?)\s*(?:MHz|Mhz|mhz|兆赫)",
    re.IGNORECASE,
)


@dataclass
class BehaviorControls:
    """渲染器需要消费的声明级控制；名字均取 ``PlatformSpec.name``。"""

    skip_shooter: set[str] = field(default_factory=set)
    reports_side: set[str] = field(default_factory=set)
    radar_off: set[str] = field(default_factory=set)
    skip_static_jammer: set[str] = field(default_factory=set)
    coop_shooters: set[str] = field(default_factory=set)
    coop_trackers: set[str] = field(default_factory=set)
    terrain_masking: bool = False


@dataclass
class CompileResult:
    """确定性编译结果；任一错误都会 fail closed，不返回半份脚本。"""

    fragment: str = ""
    edited_platforms: list[str] = field(default_factory=list)
    macro_expansions: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


BEHAVIOR_SYSTEM = """你是 AFSIM 战术行为抽取器。只输出 JSON，不解释。
只抽取明确战术：低空剖面、定向目标攻击、发现后反击、雷达电磁静默、僚机掩护、伴随护航（escort_guard）、动态 SEAD、A射B导、发现后发送消息（detect_and_report）、定时/周期发送消息（periodic_report）、探测后干扰再发射（detect_jam_fire）、单机定量齐射（per_unit_salvo）。
普通“攻击/交战/搜索”不是行为指令，不要凭空扩展。

输出结构（尖括号内是占位符，必须替换成【用户原文】里的连续子串，禁止照抄本段示例）：
{
  "altitude_profiles": [{"actor": {"kind": "group", "platform_name": "<平台声明名>"},
                         "profile": "low", "source_quote": "<原文连续子串>"}],
  "behaviors": [{"id": "<字母数字下划线>", "source_quote": "<原文连续子串>",
                 "actor": {"kind": "side", "side": "red"},
                 "initial_state": ["hold_fire"],
                 "trigger": {"type": "on_detect",
                             "target": {"kind": "nearest_hostile"}},
                 "macro_key": "detect_and_counterattack"},
                {"id": "<字母数字下划线>", "source_quote": "<原文连续子串>",
                 "actor": {"kind": "slot", "platform_name": "<平台声明名>", "slot": "wingman"},
                 "initial_state": ["hold_fire"],
                 "trigger": {"type": "on_track_received",
                             "target": {"kind": "nearest_hostile", "side": "blue"}},
                 "macro_key": "wingman_cover", "resolution": "exact"}],
  "unmapped_behaviors": [{"source_quote": "<原文连续子串>", "reason": "<未覆盖原因>"}]
}

硬性规则：
- source_quote 必须逐字复制【用户原文】中一段连续、非空的子串，不得改写、补字、拼接或翻译；本提示词、示例和宏别名都不是原文，照抄它们一律视为幻觉。
- 若【用户原文】里找不到可逐字引用的子串，输出空列表，不要编造 source_quote。
- 不得把“仿真 N 秒”“运行/想定时长”等参数写进 unmapped_behaviors，它们不是行为。
- actor 只能是 side/group/slot，且必须解析到下方清单里的真实实例。
- group 必须给 platform_name；slot 必须给 platform_name 和 slot。
- trigger_target / nearest_hostile 表示运行时从真实航迹选择敌方目标。
- on_time 必须给 time_sec；on_interval 必须给 interval_sec（秒）；on_in_range 不给 range_km 时由代码使用平台射程。
- sensor_off/sensor_on 要明确 sensor；engage_target 的 weapon 可省略，由代码选已配置武器；send_message 必须写 target（静态 group/slot/side）。
- 低空剖面既可放 altitude_profiles，也可用 set_altitude_profile(profile="low")。
- EMCON 规则用 initial_state=["emcon_radar_off"]，触发动作用 sensor_on(radar)。
- wingman_cover 的 actor 必须绑定红方双机声明的 wingman 槽位，trigger 用 on_track_received，
  target 用 nearest_hostile(side="blue")，initial_state=["hold_fire"]，resolution="exact"。
- escort_guard 的 actor 为执行护航的空中平台，trigger 用 on_start，actions 写
  [{"op": "maneuver_escort", "protect": {"kind": "group", "platform_name": "<同方受护平台名>"}}]，resolution="exact"（不要设 hold_fire 或 radar_off）。
- share_track 只声明航迹共享意图，实际共享由渲染侧 comm/track_proc 实现。
- dynamic_sead_jamming 的 actor 必须绑定同时具有 esm 和 jammer 的平台声明，trigger 用 on_detect，
  target 用 nearest_hostile，resolution 必须为 exact；不要输出其他第 3 梯队原语。
- dynamic_sead_jamming 未指定带宽时通过 ESM 航迹脉宽自动解算（1/PW）；只有用户明确给出带宽时才在 jam_on 动作上写 bandwidth_mhz。
- cooperative_engagement 的 actor 是唯一 A 机发射平台，trigger.observer 是唯一 B 机跟踪平台；两者同阵营、不同实例，trigger 用 on_in_range，target 用 nearest_hostile，resolution 必须为 exact。不要输出其他第 3 梯队原语。
- detect_jam_fire 的 actor 必须同时具备 radar、jammer 与火力装备，initial_state 含 "hold_fire"，trigger 必须为 on_detect，resolution 必须为 exact，且 actions 包含 hold_fire、jam_on 与 engage_target。
- per_unit_salvo 的 trigger 必须为 on_detect，initial_state 含 "hold_fire"，resolution 必须为 exact，且 engage_target 必须写明单机发射枚数 count。
"""


ATOMIC_BEHAVIOR_SYSTEM = """你是 AFSIM L2 原子行为积木组合抽取器。只输出 JSON，不解释。
不要手写 WSF 脚本，而是把【用户原文】拆解为受约束的 BehaviorRule[]（使用 9 Trigger × 16 Action × 5 Selector，macro_key 一律为 null）。

可用 Trigger.type（9 种）：
- on_start, on_time(time_sec), on_interval(interval_sec), on_detect, on_in_range(range_km), on_track_received, on_message_received, on_under_attack(range_km), on_track_lost

可用 Action.op（16 种）：
- set_altitude_profile(profile/altitude_m), sensor_off(sensor), sensor_on(sensor), hold_fire, engage_target(target, weapon, count), share_track, send_message(target, message_type), maneuver_intercept(target), maneuver_escort(protect), maneuver_evade(speed_mps, altitude_m), jam_on(frequency_mhz, bandwidth_mhz), jam_off(frequency_mhz, bandwidth_mhz), cease_fire, assign_task(target, message_type), set_speed_profile(profile/speed_mps), maneuver_orbit(interval_sec, speed_mps, altitude_m)

可用 Selector.kind（5 种）：
- side(side), group(platform_name), slot(platform_name, slot), trigger_target, nearest_hostile(side)

输出结构：
{
  "altitude_profiles": [],
  "behaviors": [
    {
      "id": "<字母数字下划线>",
      "source_quote": "<逐字复制原文连续子串>",
      "actor": {"kind": "group", "platform_name": "<平台声明名>"},
      "initial_state": [],
      "trigger": {"type": "on_time", "time_sec": 30},
      "actions": [{"op": "jam_off"}],
      "macro_key": null,
      "resolution": "exact"
    }
  ],
  "unmapped_behaviors": []
}

硬性规则：
- source_quote 必须逐字复制【用户原文】中连续子串，禁止改写或编造。
- actor 必须是 side/group/slot，且解析到下方清单的真实平台实例。
- on_time 必须写 time_sec；on_interval 必须写 interval_sec；send_message 必须写非自身静态接收方 target。
- 未表达明确行为时输出空列表，不得把“仿真 N 秒”写进 unmapped_behaviors。
"""


def has_controlled_behavior(requirement: str) -> bool:
    """只识别现有受控战术，避免把普通交战需求全量行为化。"""
    return has_controlled_tactic(requirement)


from afsim_lg.constants import SIDE_TERMS as _SIDE_TERMS, SIDE_WORDS as _SIDE_NAMES
_LOW_ALT_RE = re.compile(r"(超低空突防|低空突防|低空渗透|低空接近)")
_EMCON_RE = re.compile(r"(电磁静默|无线电静默|雷达静默|关闭雷达|关雷达|EMCON)", re.IGNORECASE)
_EMCON_TIME_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:后|之后|时|时刻)?\s*.{0,10}"
    r"(?:(?:开启|打开|恢复).{0,6}(?:雷达|radar)|开机)",
    re.IGNORECASE,
)
_EMCON_EXIT_RE = re.compile(
    r"(?:第?\s*\d+(?:\.\d+)?\s*(?:秒|s)|发现|探测|进入射程).{0,16}"
    r"(?:后|之后|时|时刻)?.{0,10}(?:开启|打开|恢复|开机|TurnOn)",
    re.IGNORECASE,
)


def _has_emcon_exit_trigger(requirement: str) -> bool:
    """判断 EMCON 需求是否写明了明确的退出静默触发条件。"""
    return bool(
        _EMCON_TIME_RE.search(requirement) or _EMCON_EXIT_RE.search(requirement)
    )
_MACRO_QUOTE_PATTERNS = {
    "low_alt_penetration": _LOW_ALT_RE,
    "targeted_attack": _TARGETED_ATTACK_RE,
    "detect_and_counterattack": _COUNTERATTACK_RE,
    "emcon_ingress": _EMCON_RE,
    "wingman_cover": _WINGMAN_COVER_RE,
    "escort_guard": _ESCORT_GUARD_RE,
    "dynamic_sead_jamming": _DYNAMIC_SEAD_RE,
    "cooperative_engagement": _COOPERATIVE_RE,
    "detect_and_report": _DETECT_REPORT_RE,
    "periodic_report": _PERIODIC_REPORT_RE,
    "detect_jam_fire": _DETECT_JAM_FIRE_RE,
    "per_unit_salvo": _PER_UNIT_SALVO_RE,
}
_SALVO_COUNT_RE = re.compile(r"(\d+|[一二两三四五六七八九十])\s*枚")
_CN_DIGITS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def _parse_salvo_count(quote: str) -> int:
    """从单机定量齐射短语解析每架发射枚数，默认 1 枚。"""
    match = _SALVO_COUNT_RE.search(quote)
    if match is None:
        return 1
    token = match.group(1)
    value = int(token) if token.isdigit() else _CN_DIGITS.get(token, 1)
    return max(1, value)
_DURATION_QUOTE_RE = re.compile(
    r"(?:仿真|运行|想定|持续)(?:时长|时间)?\s*(?:为|是)?\s*"
    r"\d+(?:\.\d+)?\s*(?:秒|分钟|分|小时|时|s|sec|secs|min|mins|h|hr|hrs)\Z",
    re.IGNORECASE,
)


def _is_duration_clause(quote: str) -> bool:
    """判断未映射引用是否只是仿真时长参数，而不是战术行为。"""
    return bool(
        _DURATION_QUOTE_RE.fullmatch(quote.strip().rstrip("。．.；;，,"))
    )


def _drop_duration_unmapped(payload: BehaviorSpecPayload) -> BehaviorSpecPayload:
    """仿真时长由部署与验收规则处理；误报进 unmapped_behaviors 时直接剔除。"""
    kept = [
        item
        for item in payload.unmapped_behaviors
        if not _is_duration_clause(item.source_quote)
    ]
    if len(kept) == len(payload.unmapped_behaviors):
        return payload
    return payload.model_copy(update={"unmapped_behaviors": kept})


def _side_before(requirement: str, index: int) -> str | None:
    pattern = "|".join(sorted(_SIDE_TERMS, key=len, reverse=True))
    matches = list(re.finditer(pattern, requirement[:index]))
    return _SIDE_TERMS[matches[-1].group(0)] if matches else None


def _opposite_side(side: str) -> str:
    return next(key for key in _SIDE_NAMES if key != side)


def _target_selector(
    requirement: str, actor_side: str, phrase: str, laydown: Laydown
) -> Selector:
    pattern = "|".join(sorted(_SIDE_TERMS, key=len, reverse=True))
    explicit = re.search(pattern, phrase)
    target_side = _SIDE_TERMS[explicit.group(0)] if explicit else _opposite_side(actor_side)
    if "长机" in phrase or "僚机" in phrase:
        slot = "leader" if "长机" in phrase else "wingman"
        for platform in laydown.platforms:
            if (
                platform.side == target_side
                and platform.domain == "air"
                and len(_instance_names(platform)) == 2
            ):
                return Selector(
                    kind="slot", side=target_side, platform_name=platform.name, slot=slot
                )
    if "预警机" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role == "awacs":
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "指挥所" in phrase or "指挥节点" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role == "command_post":
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "雷达站" in phrase or "警戒雷达" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role in {"radar_site", "ew_radar"}:
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "防空阵地" in phrase or "防空导弹" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role in {"sam_site", "sam_battalion"}:
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "航母" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role == "carrier":
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "加油机" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role == "tanker":
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "电子对抗站" in phrase or "电子战站" in phrase or "干扰站" in phrase:
        for platform in laydown.platforms:
            if platform.side == target_side and platform.role == "ew_station":
                return Selector(
                    kind="group", side=target_side, platform_name=platform.name
                )
    if "高价值" in phrase:
        for role_key in (
            "awacs",
            "command_post",
            "tanker",
            "carrier",
            "radar_site",
            "sam_site",
            "ew_station",
        ):
            for platform in laydown.platforms:
                if platform.side == target_side and platform.role == role_key:
                    return Selector(
                        kind="group", side=target_side, platform_name=platform.name
                    )
    return Selector(kind="nearest_hostile", side=target_side)


_INTERVAL_RE = re.compile(
    r"(?:每隔|每)\s*(\d+(?:\.\d+)?)\s*(秒|s|分钟|min)",
    re.IGNORECASE,
)
_TIME_TRIGGER_RE = re.compile(
    r"仿真时间\s*(?:超过|大于|达到|>=|>)\s*(\d+(?:\.\d+)?)\s*(秒|s|分钟|min)",
    re.IGNORECASE,
)
_TRACK_RECEIVED_TRIGGER_RE = re.compile(r"收到[^，。；;\n]{0,16}?航迹")
_REPORT_RECIPIENT_RE = re.compile(r"向([^，。；;\n]{1,32}?)(?:发送|通报)")
_REPORT_MSG_TYPES: tuple[tuple[str, str], ...] = (
    ("告警", "ALERT"),
    ("引导", "GUIDANCE"),
    ("情报", "INTEL"),
    ("坐标", "TARGET_COORD"),
    ("敌情", "ENEMY_REPORT"),
    ("位置", "POS_REPORT"),
    ("态势", "SITREP"),
    ("摘要", "SITREP"),
    ("航迹", "TRACK_REPORT"),
)


def _duration_seconds(value: str, unit: str) -> float:
    amount = float(value)
    return amount * 60.0 if unit.lower() in {"分钟", "min"} else amount


def _infer_report_message_type(quote: str, *, default: str) -> str:
    for keyword, msg_type in _REPORT_MSG_TYPES:
        if keyword in quote:
            return msg_type
    return default


def _match_platform_from_text(
    text: str,
    laydown: Laydown,
    *,
    side: str | None = None,
    exclude: set[str] | None = None,
) -> PlatformSpec | None:
    """按车型别名与角色词表把片段解析为最具体的平台声明。"""
    cleaned = text.strip()
    if not cleaned:
        return None
    excluded = exclude or set()
    explicit_side = side or _side_before(cleaned, len(cleaned))
    pool = [
        platform
        for platform in laydown.platforms
        if platform.name not in excluded
        and (explicit_side is None or platform.side == explicit_side)
    ]
    if not pool:
        return None

    best: tuple[int, int, int, PlatformSpec] | None = None

    def _consider(tier: int, regex: re.Pattern[str] | None, platform: PlatformSpec) -> None:
        nonlocal best
        if regex is None:
            return
        for match in regex.finditer(cleaned):
            score = (tier, match.end() - match.start(), match.end())
            if best is None or score > best[:3]:
                best = (*score, platform)

    for platform in pool:
        model = model_by_key(platform.model)
        if model is not None:
            for alias in (model.label, *model.aliases):
                _consider(3, _alias_regex(alias), platform)
        plat_role = role_by_key(platform.role)
        covered_roles = set(plat_role.covers) if plat_role is not None else set()
        for role in ROLES:
            if (
                role.key == platform.role
                or platform.role in role.covers
                or role.key in covered_roles
            ):
                for alias in role.aliases:
                    pattern = re.escape(alias)
                    if alias.isascii():
                        pattern = rf"(?<![A-Za-z0-9-]){pattern}(?![A-Za-z0-9-])"
                    _consider(2, re.compile(pattern, re.IGNORECASE), platform)
        if model is None and platform.role:
            for candidate_model in MODELS:
                if candidate_model.role != platform.role:
                    continue
                for alias in candidate_model.aliases:
                    _consider(1, _alias_regex(alias), platform)
    return best[3] if best is not None else None


def _infer_report_actor(
    requirement: str,
    start: int,
    laydown: Laydown,
    recipient: PlatformSpec | None,
) -> PlatformSpec | None:
    """从当前子句前缀、前一子句及同阵营兜底推断通联发送方平台。"""
    exclude = {recipient.name} if recipient is not None else set()
    side = recipient.side if recipient is not None else _side_before(requirement, start)
    clause_breaks = [
        pos for pos in (requirement.rfind(sep, 0, start) for sep in "，,。；;\n") if pos >= 0
    ]
    prev_break = max(clause_breaks) if clause_breaks else -1
    current_prefix = requirement[prev_break + 1 : start].strip()
    if current_prefix:
        actor = _match_platform_from_text(
            current_prefix, laydown, side=side, exclude=exclude
        ) or _match_platform_from_text(current_prefix, laydown, exclude=exclude)
        if actor is not None:
            return actor
    if prev_break >= 0:
        earlier_breaks = [
            pos
            for pos in (requirement.rfind(sep, 0, prev_break) for sep in "，,。；;\n")
            if pos >= 0
        ]
        prev_start = max(earlier_breaks) + 1 if earlier_breaks else 0
        prev_clause = requirement[prev_start:prev_break]
        actor = _match_platform_from_text(
            prev_clause, laydown, side=side, exclude=exclude
        ) or _match_platform_from_text(prev_clause, laydown, exclude=exclude)
        if actor is not None:
            return actor
    if side is not None:
        candidates = [
            platform
            for platform in laydown.platforms
            if platform.side == side and platform.name not in exclude
        ]
        if candidates:
            return candidates[0]
    return None


def _fallback_payload(
    requirement: str, laydown: Laydown
) -> BehaviorSpecPayload | None:
    """模型失败时的确定性词表兜底；只接受原文精确命中，不生成自由脚本。"""
    profiles: list[AltitudeProfileSpec] = []
    rules: list[BehaviorRule] = []
    for match in _LOW_ALT_RE.finditer(requirement):
        side = _side_before(requirement, match.start())
        if side is None:
            continue
        profiles.append(
            AltitudeProfileSpec(
                actor=Selector(kind="side", side=side),
                profile="low",
                source_quote=match.group(0),
            )
        )

    for index, match in enumerate(_TARGETED_ATTACK_RE.finditer(requirement), start=1):
        side = _side_before(requirement, match.start())
        if side is None:
            continue
        target = _target_selector(requirement, side, match.group(0), laydown)
        same_side = [platform for platform in laydown.platforms if platform.side == side]
        armed = [
            platform
            for platform in same_side
            if any(item in platform.equipment for item in FIRE_EQUIPMENT)
        ]
        if armed and len(armed) < len(same_side):
            actor_sel = Selector(kind="group", platform_name=armed[0].name)
        else:
            actor_sel = Selector(kind="side", side=side)
        rules.append(
            BehaviorRule(
                id=f"targeted_attack_{index}",
                source_quote=match.group(0),
                actor=actor_sel,
                initial_state=["hold_fire"],
                trigger=TriggerSpec(type="on_in_range", target=target),
                macro_key="targeted_attack",
            )
        )

    for index, match in enumerate(_COUNTERATTACK_RE.finditer(requirement), start=1):
        side = _side_before(requirement, match.start())
        if side is None:
            continue
        rules.append(
            BehaviorRule(
                id=f"counterattack_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="side", side=side),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(
                    type="on_detect",
                    target=Selector(kind="nearest_hostile", side=_opposite_side(side)),
                ),
                macro_key="detect_and_counterattack",
            )
        )

    for index, match in enumerate(_WINGMAN_COVER_RE.finditer(requirement), start=1):
        declaration = next(
            (
                platform
                for platform in laydown.platforms
                if platform.side == "red"
                and platform.domain == "air"
                and len(_instance_names(platform)) == 2
                and "wingman" in _default_roles(platform)
            ),
            None,
        )
        if declaration is None:
            continue
        macro = next(item for item in TACTIC_MACROS if item.key == "wingman_cover")
        rules.append(
            BehaviorRule(
                id=f"wingman_cover_{index}",
                source_quote=match.group(0),
                actor=Selector(
                    kind="slot", platform_name=declaration.name, slot="wingman"
                ),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(
                    type="on_track_received",
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                macro_key="wingman_cover",
                resolution="exact",
                approximation_note=macro.approximation_note,
            )
        )

    wingman_spans = [m.span() for m in _WINGMAN_COVER_RE.finditer(requirement)]
    escort_vip_priority = (
        "carrier",
        "awacs",
        "tanker",
        "bomber",
        "transport",
        "ew_aircraft",
    )
    for index, match in enumerate(_ESCORT_GUARD_RE.finditer(requirement), start=1):
        start, end = match.span()
        if any(ws < end and start < we for ws, we in wingman_spans):
            continue
        quote = match.group(0)
        side = _side_before(quote, len(quote)) or _side_before(requirement, start)
        if side is None:
            continue
        same_side = [platform for platform in laydown.platforms if platform.side == side]
        if len(same_side) < 2:
            continue
        air_pool = [platform for platform in same_side if platform.domain == "air"]
        matched = _match_platform_from_text(quote, laydown, side=side)
        if matched is not None and matched in air_pool and matched.role in {"fighter", "heavy_fighter", "stealth_fighter", "escort", "interceptor"}:
            actor = matched
        elif (
            matched is not None
            and matched in air_pool
            and matched.role not in escort_vip_priority
            and len(same_side) >= 2
            and ("和" not in quote and "与" not in quote)
        ):
            actor = matched
        else:
            actor = next(
                (
                    platform
                    for platform in air_pool
                    if platform.role in {"fighter", "heavy_fighter", "stealth_fighter", "escort", "interceptor"}
                ),
                air_pool[0] if air_pool else same_side[0],
            )
        others = [platform for platform in same_side if platform.name != actor.name]
        if not others:
            continue
        anchor_name = actor.relative.anchor if actor.relative is not None else None
        vip = next(
            (platform for platform in others if anchor_name and platform.name == anchor_name),
            None,
        )
        if vip is None:
            for role_key in escort_vip_priority:
                vip = next((platform for platform in others if platform.role == role_key), None)
                if vip is not None:
                    break
        if vip is None:
            vip = others[0]
        rules.append(
            BehaviorRule(
                id=f"escort_guard_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_start"),
                actions=[
                    ActionSpec(
                        op="maneuver_escort",
                        protect=Selector(kind="group", platform_name=vip.name),
                    )
                ],
                macro_key="escort_guard",
                resolution="exact",
            )
        )

    for index, match in enumerate(_EMCON_RE.finditer(requirement), start=1):
        side = _side_before(requirement, match.start())
        if side is None:
            continue
        timed = _EMCON_TIME_RE.search(requirement, match.end())
        quote_end = timed.end() if timed else match.end()
        if timed:
            positions = [
                requirement.find(separator, quote_end)
                for separator in "，。；;"
                if requirement.find(separator, quote_end) >= 0
            ]
            if positions:
                quote_end = min(positions)
            rules.append(
                BehaviorRule(
                    id=f"emcon_ingress_{index}",
                    source_quote=requirement[match.start() : quote_end],
                    actor=Selector(kind="side", side=side),
                    initial_state=["emcon_radar_off"],
                    trigger=TriggerSpec(type="on_time", time_sec=float(timed.group(1))),
                    macro_key="emcon_ingress",
                )
            )
        elif not _has_emcon_exit_trigger(requirement):
            # 未说明何时解除静默时按持续雷达静默近似，避免单机无友机/ESM 时
            # 编造 on_in_range -> sensor_on 造成永久无法触发的死锁。
            rules.append(
                BehaviorRule(
                    id=f"emcon_ingress_{index}",
                    source_quote=requirement[match.start() : quote_end],
                    actor=Selector(kind="side", side=side),
                    initial_state=["emcon_radar_off"],
                    trigger=TriggerSpec(type="on_start"),
                    actions=[ActionSpec(op="sensor_off", sensor="radar")],
                    macro_key="emcon_ingress",
                    resolution="approximated",
                    approximation_note="未说明何时解除静默，只能按持续雷达静默近似",
                )
            )
        else:
            rules.append(
                BehaviorRule(
                    id=f"emcon_ingress_{index}",
                    source_quote=requirement[match.start() : quote_end],
                    actor=Selector(kind="side", side=side),
                    initial_state=["emcon_radar_off"],
                    trigger=TriggerSpec(
                        type="on_in_range",
                        target=Selector(kind="nearest_hostile", side=_opposite_side(side)),
                    ),
                    macro_key="emcon_ingress",
                )
            )

    seen_dynamic_actors: set[str] = set()
    for index, match in enumerate(_DYNAMIC_SEAD_RE.finditer(requirement), start=1):
        candidates = [
            platform
            for platform in laydown.platforms
            if "jammer" in platform.equipment
        ]
        if not candidates:
            continue
        declaration = max(
            candidates,
            key=lambda platform: (
                "esm" in platform.equipment,
                requirement.rfind(_SIDE_NAMES[platform.side], 0, match.start()),
            ),
        )
        if declaration.name in seen_dynamic_actors:
            continue
        seen_dynamic_actors.add(declaration.name)
        side = declaration.side
        clause_end = min(
            (
                position
                for separator in "。；;\n"
                if (position := requirement.find(separator, match.end())) >= 0
            ),
            default=len(requirement),
        )
        bandwidth_match = None
        for piece in requirement[match.end() : clause_end].split("，"):
            bandwidth_match = _DYNAMIC_BANDWIDTH_RE.search(piece)
            if bandwidth_match is not None or piece.strip():
                break
        actions = (
            [
                ActionSpec(
                    op="jam_on",
                    weapon="jammer",
                    bandwidth_mhz=float(bandwidth_match.group(1)),
                )
            ]
            if bandwidth_match is not None
            else None
        )
        rules.append(
            BehaviorRule(
                id=f"dynamic_sead_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="group", platform_name=declaration.name),
                trigger=TriggerSpec(
                    type="on_detect",
                    target=Selector(
                        kind="nearest_hostile", side=_opposite_side(side)
                    ),
                ),
                macro_key="dynamic_sead_jamming",
                actions=actions,
                resolution="exact",
            )
        )

    seen_coop_pairs: set[tuple[str, str]] = set()
    coop_air_roles = {"fighter", "heavy_fighter", "stealth_fighter", "carrier_fighter", "bomber"}
    coop_surface_roles = {"destroyer", "frigate", "cruiser", "sam_site", "sam_battalion"}
    for index, match in enumerate(_COOPERATIVE_RE.finditer(requirement), start=1):
        pref_side = _side_before(requirement, match.start())
        air_candidates = [
            platform
            for platform in laydown.platforms
            if platform.domain == "air" and len(_instance_names(platform)) in {1, 2}
        ]

        def _find_tracker_for(cand: PlatformSpec) -> PlatformSpec | None:
            same_air = [
                p for p in air_candidates if p.name != cand.name and p.side == cand.side
            ]
            return next(
                (p for p in same_air if p.role == "awacs"),
                next(
                    (p for p in same_air if "radar" in p.equipment),
                    same_air[0] if same_air else None,
                ),
            )

        shooter_candidates = [
            platform
            for platform in laydown.platforms
            if (
                (platform.domain in {"air", "surface"} and len(_instance_names(platform)) == 1)
                or (platform.domain == "air" and len(_instance_names(platform)) == 2)
            )
            and _find_tracker_for(platform) is not None
        ]
        if pref_side is not None and any(p.side == pref_side for p in shooter_candidates):
            shooter_candidates = [p for p in shooter_candidates if p.side == pref_side]
        shooter = next(
            (
                platform
                for platform in shooter_candidates
                if platform.domain == "air" and "aam" in platform.equipment
            ),
            next(
                (
                    platform
                    for platform in shooter_candidates
                    if "aam" in platform.equipment or "sam" in platform.equipment
                ),
                next(
                    (
                        platform
                        for platform in shooter_candidates
                        if platform.role in coop_air_roles or platform.role in coop_surface_roles
                    ),
                    None,
                ),
            ),
        )
        if shooter is None:
            continue
        tracker = _find_tracker_for(shooter)
        if tracker is None or (shooter.name, tracker.name) in seen_coop_pairs:
            continue
        seen_coop_pairs.add((shooter.name, tracker.name))
        actor_sel = (
            Selector(kind="slot", platform_name=shooter.name, slot="leader")
            if len(_instance_names(shooter)) == 2
            else Selector(kind="group", platform_name=shooter.name)
        )
        observer_sel = (
            Selector(kind="slot", platform_name=tracker.name, slot="leader")
            if len(_instance_names(tracker)) == 2
            else Selector(kind="group", platform_name=tracker.name)
        )
        rules.append(
            BehaviorRule(
                id=f"cooperative_engagement_{index}",
                source_quote=match.group(0),
                actor=actor_sel,
                trigger=TriggerSpec(
                    type="on_in_range",
                    observer=observer_sel,
                    target=Selector(
                        kind="nearest_hostile", side=_opposite_side(shooter.side)
                    ),
                ),
                macro_key="cooperative_engagement",
                resolution="exact",
            )
        )

    covered_report_spans: list[tuple[int, int]] = []
    for index, match in enumerate(_PERIODIC_REPORT_RE.finditer(requirement), start=1):
        quote = match.group(0)
        interval_match = _INTERVAL_RE.search(quote)
        recipient_match = _REPORT_RECIPIENT_RE.search(quote)
        if interval_match is None or recipient_match is None:
            continue
        interval_sec = _duration_seconds(interval_match.group(1), interval_match.group(2))
        recipient_text = recipient_match.group(1)
        default_side = _side_before(requirement, match.start())
        recipient = _match_platform_from_text(
            recipient_text, laydown, side=_side_before(recipient_text, len(recipient_text)) or default_side
        )
        actor = _infer_report_actor(requirement, match.start(), laydown, recipient)
        if actor is None or recipient is None or actor.name == recipient.name:
            continue
        covered_report_spans.append(match.span())
        rules.append(
            BehaviorRule(
                id=f"periodic_report_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_interval", interval_sec=interval_sec),
                actions=[
                    ActionSpec(
                        op="send_message",
                        target=Selector(kind="group", platform_name=recipient.name),
                        message_type=_infer_report_message_type(
                            quote, default="STATUS_REPORT"
                        ),
                    )
                ],
                macro_key="periodic_report",
                resolution="exact",
            )
        )

    for index, match in enumerate(_DETECT_REPORT_RE.finditer(requirement), start=1):
        start, end = match.span()
        if any(s < end and start < e for s, e in covered_report_spans):
            continue
        quote = match.group(0)
        recipient_match = _REPORT_RECIPIENT_RE.search(quote)
        if recipient_match is None:
            continue
        recipient_text = recipient_match.group(1)
        default_side = _side_before(requirement, start)
        recipient = _match_platform_from_text(
            recipient_text, laydown, side=_side_before(recipient_text, len(recipient_text)) or default_side
        )
        actor = _infer_report_actor(requirement, start, laydown, recipient)
        if actor is None or recipient is None or actor.name == recipient.name:
            continue
        time_match = _TIME_TRIGGER_RE.search(quote)
        if time_match is not None:
            trigger = TriggerSpec(
                type="on_time",
                time_sec=_duration_seconds(time_match.group(1), time_match.group(2)),
            )
        elif _TRACK_RECEIVED_TRIGGER_RE.search(quote):
            trigger = TriggerSpec(
                type="on_track_received",
                target=Selector(kind="nearest_hostile", side=_opposite_side(actor.side)),
            )
        else:
            trigger = TriggerSpec(
                type="on_detect",
                target=Selector(kind="nearest_hostile", side=_opposite_side(actor.side)),
            )
        rules.append(
            BehaviorRule(
                id=f"detect_and_report_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=trigger,
                actions=[
                    ActionSpec(
                        op="send_message",
                        target=Selector(kind="group", platform_name=recipient.name),
                        message_type=_infer_report_message_type(quote, default="REPORT"),
                    )
                ],
                macro_key="detect_and_report",
                resolution="exact",
            )
        )

    for index, match in enumerate(_DETECT_JAM_FIRE_RE.finditer(requirement), start=1):
        quote = match.group(0)
        in_quote_side = _side_before(quote, len(quote))
        side = in_quote_side or _side_before(requirement, match.start())
        if side is None:
            continue
        actor = next(
            (
                platform
                for platform in laydown.platforms
                if platform.side == side
                and "radar" in platform.equipment
                and "jammer" in platform.equipment
                and any(item in platform.equipment for item in FIRE_EQUIPMENT)
            ),
            None,
        )
        if actor is None:
            continue
        rules.append(
            BehaviorRule(
                id=f"detect_jam_fire_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(
                    type="on_detect",
                    target=Selector(
                        kind="nearest_hostile", side=_opposite_side(actor.side)
                    ),
                ),
                actions=[
                    ActionSpec(op="hold_fire"),
                    ActionSpec(op="jam_on", weapon="jammer"),
                    ActionSpec(
                        op="engage_target",
                        target=Selector(kind="trigger_target"),
                        count=actor.weapon_quantity or 2,
                    ),
                ],
                macro_key="detect_jam_fire",
                resolution="exact",
            )
        )

    for index, match in enumerate(_PER_UNIT_SALVO_RE.finditer(requirement), start=1):
        quote = match.group(0)
        in_quote_side = _side_before(quote, len(quote))
        side = in_quote_side or _side_before(requirement, match.start())
        if side is None:
            continue
        armed = [
            platform
            for platform in laydown.platforms
            if platform.side == side
            and any(item in platform.equipment for item in FIRE_EQUIPMENT)
        ]
        if not armed:
            continue
        matched_actor = _match_platform_from_text(quote, laydown, side=side)
        if matched_actor is not None and matched_actor in armed:
            actor = matched_actor
        else:
            actor = next(
                (platform for platform in armed if len(_instance_names(platform)) > 1),
                armed[0],
            )
        salvo = min(_parse_salvo_count(quote), actor.weapon_quantity or 2)
        rules.append(
            BehaviorRule(
                id=f"per_unit_salvo_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(
                    type="on_detect",
                    target=Selector(
                        kind="nearest_hostile", side=_opposite_side(actor.side)
                    ),
                ),
                actions=[
                    ActionSpec(op="hold_fire"),
                    ActionSpec(
                        op="engage_target",
                        target=Selector(kind="trigger_target"),
                        count=salvo,
                    ),
                ],
                macro_key="per_unit_salvo",
                resolution="exact",
            )
        )

    if not profiles and not rules:
        return None
    return BehaviorSpecPayload(
        altitude_profiles=profiles,
        behaviors=rules,
        unmapped_behaviors=[],
    )


def _instance_names(platform: PlatformSpec) -> list[str]:
    """与 render.instance_names 相同的确定性实例展开，但不导入渲染层。"""
    per_wave = (
        platform.count
        if platform.wave_count <= 1
        else -(-platform.count // platform.wave_count)
    )
    total = per_wave * platform.wave_count
    if total == 1:
        return [platform.name]
    return [f"{platform.name}_{index}" for index in range(1, total + 1)]


def _platform_catalog(laydown: Laydown) -> str:
    lines: list[str] = []
    for platform in laydown.platforms:
        names = _instance_names(platform)
        roles = list(platform.member_roles)
        if not roles and platform.domain == "air" and len(names) == 2:
            roles = ["leader", "wingman"]
        slots = [
            f"{name}[{roles[index]}]" if index < len(roles) else name
            for index, name in enumerate(names)
        ]
        equipment = ",".join(platform.equipment) or "none"
        lines.append(
            f"- {platform.name}: side={platform.side}; instances={';'.join(slots)}; "
            f"equipment={equipment}; "
            f"weapon_range_km={platform.weapon_range_km or default_fire_range_km(platform.equipment):g}"
        )
    return "\n".join(lines) or "（空）"


def _macro_catalog() -> str:
    lines: list[str] = []
    for macro in TACTIC_MACROS:
        if macro.tier > 2 and macro.key not in {"dynamic_sead_jamming", "cooperative_engagement"}:
            continue
        actions = ",".join(action.op for action in macro.actions)
        lines.append(
            f"- {macro.key}: tier={macro.tier}; aliases={'/'.join(macro.aliases)}; "
            f"actions={actions}; "
            f"requires_equipment={'/'.join(macro.requires_equipment) or 'none'}; "
            f"requires_comm={str(macro.requires_comm).lower()}; "
            f"grounding={macro.grounding_level}"
        )
    return "\n".join(lines)


def _source_span(requirement: str, quote: str) -> tuple[int, int]:
    """在原文中定位连续子串；空引用或模型改写一律拒绝。"""
    if not quote:
        raise ValueError("source_quote 不能为空")
    start = requirement.find(quote)
    if start < 0:
        raise ValueError(f"source_quote 未锚定原文：{quote!r}")
    return start, start + len(quote)


def _declaration_map(laydown: Laydown) -> dict[str, PlatformSpec]:
    return {
        instance: platform
        for platform in laydown.platforms
        for instance in _instance_names(platform)
    }


def _clause_subject_side(requirement: str, span: tuple[int, int]) -> str | None:
    """推断引文子句的原文主语阵营；无法唯一确定时返回 None（跳过校核，不干预）。

    只处理「引文子句内（含 source_quote 内部）无阵营词、主语在上一子句分段句首」
    的确定性情形：上一子句按逗号分段后，各分段句首阵营词去重恰好只有一个时采信；
    上一子句分段主语有多个不同阵营（如「红方…巡逻，蓝方…接近」并列句）则不猜。
    """
    from afsim_lg.domain.requirement.raw import SIDE_TERMS

    span_start, span_end = span
    clauses = [(m.start(), m.end()) for m in re.finditer(r"[^。；;\n]+", requirement)]
    idx = next(
        (i for i, (s, e) in enumerate(clauses) if s <= span_start < e), None
    )
    if idx is None:
        return None
    side_by_word = dict(SIDE_TERMS)
    pattern = re.compile("|".join(re.escape(term) for term in sorted(side_by_word, key=len, reverse=True)))
    start, _end = clauses[idx]
    if pattern.search(requirement, start, span_end):
        return None
    if idx == 0:
        return None
    prev_start, prev_end = clauses[idx - 1]
    segment_sides: set[str] = set()
    for segment in re.split(r"[，,；;]", requirement[prev_start:prev_end]):
        match = pattern.match(segment.lstrip())
        if match:
            segment_sides.add(side_by_word[match.group(0)])
    return segment_sides.pop() if len(segment_sides) == 1 else None


def _correct_actor_side(rule: BehaviorRule, requirement: str, span: tuple[int, int]) -> None:
    """actor 为 side 选择器且与原文主语阵营不一致时确定性纠偏（只翻 side 字段）。"""
    if rule.actor.kind != "side":
        return
    subject = _clause_subject_side(requirement, span)
    if subject is not None and rule.actor.side != subject:
        rule.actor.side = subject  # type: ignore[assignment]


def _is_wingman_instance(laydown: Laydown, instance: str) -> bool:
    decl = _declaration_map(laydown).get(instance)
    if decl is None:
        return False
    names = _instance_names(decl)
    roles = _default_roles(decl)
    if instance not in names:
        return False
    idx = names.index(instance)
    return idx < len(roles) and roles[idx] == "wingman"


def _wingman_actor_problem(
    rule: BehaviorRule, laydown: Laydown, actor_names: list[str]
) -> str | None:
    """僚机协同宏的 actor 必须唯一绑定 wingman（与验收 _wingman_pair 同口径）；
    原子 share_track 只拒 actor 完全不在长僚槽位内（leader 发起共享是合法方向，
    如 B 用例的雷达站/防空营无任何 member_roles，恒过不了长僚航迹链验收）。"""
    if rule.macro_key == "wingman_cover":
        if len(actor_names) != 1 or not _is_wingman_instance(laydown, actor_names[0]):
            return (
                f"{rule.id}: wingman_cover 的 actor 必须唯一绑定 wingman 槽位实例"
            )
        return None
    ops = {action.op for action in _expanded_actions(rule)}
    if "share_track" not in ops:
        return None
    decl_map = _declaration_map(laydown)
    actor_roles: set[str] = set()
    for name in actor_names:
        decl = decl_map.get(name)
        if decl is None:
            continue
        names = _instance_names(decl)
        roles = _default_roles(decl)
        if name in names and names.index(name) < len(roles):
            actor_roles.add(roles[names.index(name)])
    if not (actor_roles & {"leader", "wingman"}):
        return (
            f"{rule.id}: share_track 的 actor 必须在长僚槽位内"
            "（leader/wingman），地面站台类平台不得套用僚机航迹链"
        )
    return None


def _default_roles(platform: PlatformSpec) -> list[str]:
    roles = list(platform.member_roles)
    if not roles and platform.domain == "air" and len(_instance_names(platform)) == 2:
        return ["leader", "wingman"]
    return roles


def _resolve_selector(
    selector: Selector,
    laydown: Laydown,
    *,
    actor_names: set[str] | None = None,
) -> list[str]:
    """把选择器解析为真实实例名；动态目标也必须至少有一个候选实例。"""
    declarations = {platform.name: platform for platform in laydown.platforms}
    if selector.platform_name is not None:
        platform = declarations.get(selector.platform_name)
        if platform is None:
            raise ValueError(f"platform_name 不存在：{selector.platform_name}")
        if selector.side is not None and selector.side != platform.side:
            raise ValueError(
                f"{selector.platform_name} 属于 {platform.side}，不是 {selector.side}"
            )
        names = _instance_names(platform)
    elif selector.kind == "side":
        if selector.side is None:
            raise ValueError("side 选择器缺少 side")
        names = [
            name
            for platform in laydown.platforms
            if platform.side == selector.side
            for name in _instance_names(platform)
        ]
    elif selector.kind in {"trigger_target", "nearest_hostile"}:
        names = [
            name
            for platform in laydown.platforms
            if selector.side is None or platform.side == selector.side
            for name in _instance_names(platform)
        ]
        if actor_names is not None:
            actor_sides = {
                _declaration_map(laydown)[name].side for name in actor_names
            }
            names = [
                name
                for name in names
                if _declaration_map(laydown)[name].side not in actor_sides
            ]
    else:
        raise ValueError(f"{selector.kind} 选择器必须提供 platform_name")

    if selector.kind == "slot":
        if selector.platform_name is None or selector.slot is None:
            raise ValueError("slot 选择器必须提供 platform_name 和 slot")
        platform = declarations[selector.platform_name]
        roles = _default_roles(platform)
        names = _instance_names(platform)
        if selector.slot not in roles:
            raise ValueError(
                f"{selector.platform_name} 没有 {selector.slot} 槽位；"
                f"当前槽位={roles or '未声明'}"
            )
        names = [names[roles.index(selector.slot)]]
    elif selector.slot is not None:
        raise ValueError(f"{selector.kind} 选择器不能携带 slot")

    if not names:
        raise ValueError(f"选择器未解析到实例：{selector.model_dump()}")
    return names


def _actor_names(selector: Selector, laydown: Laydown) -> list[str]:
    if selector.kind not in {"side", "group", "slot"}:
        raise ValueError("actor 必须是 side/group/slot，不能是运行时目标选择器")
    return _resolve_selector(selector, laydown)


def _validate_selector(
    selector: Selector,
    laydown: Laydown,
    *,
    actor_names: set[str] | None = None,
    allow_dynamic: bool = True,
) -> None:
    if not allow_dynamic and selector.kind not in {"side", "group", "slot"}:
        raise ValueError("此处只允许静态 side/group/slot 选择器")
    _resolve_selector(selector, laydown, actor_names=actor_names)


def _macro_quote_problem(rule: BehaviorRule) -> str | None:
    """引用锚定原文还不够，必须真的表达所声明的受控宏。"""
    if rule.macro_key is None:
        return None
    macro = TACTIC_MACRO_BY_KEY[rule.macro_key]
    quote = rule.source_quote.casefold()
    pattern = _MACRO_QUOTE_PATTERNS[rule.macro_key]
    if pattern.search(rule.source_quote) or any(
        alias.casefold() in quote for alias in macro.aliases
    ):
        return None
    return (
        f"{rule.id}: source_quote 未表达 {rule.macro_key}，"
        "禁止从普通机动、搜索或仿真参数凭空扩展交战规则"
    )


def _payload_problem(
    payload: BehaviorSpecPayload,
    requirement: str,
    laydown: Laydown,
    *,
    allow_atomic: bool = False,
) -> str | None:
    """Stage 2 的代码侧硬校验；失败原因会回灌给下一轮结构化抽取。"""
    try:
        if not payload.behaviors and not payload.altitude_profiles:
            raise ValueError("未抽取到任何行为或高度剖面")
        for profile in payload.altitude_profiles:
            _source_span(requirement, profile.source_quote)
            _validate_selector(
                profile.actor, laydown, allow_dynamic=False
            )
        for behavior in payload.unmapped_behaviors:
            # 仿真时长等非战术子句由 _drop_duration_unmapped 过滤；此处只校验
            # 真正未映射的战术片段，避免一条参数把整次抽取判失败。
            if _is_duration_clause(behavior.source_quote):
                continue
            _source_span(requirement, behavior.source_quote)

        seen: set[str] = set()
        for rule in payload.behaviors:
            span = _source_span(requirement, rule.source_quote)
            quote_problem = _macro_quote_problem(rule)
            if quote_problem is not None:
                raise ValueError(quote_problem)
            if not _RULE_ID_RE.fullmatch(rule.id):
                raise ValueError(f"行为 id 只能含字母、数字、下划线：{rule.id!r}")
            if rule.id in seen:
                raise ValueError(f"行为 id 重复：{rule.id}")
            seen.add(rule.id)
            # actor 阵营确定性校核：side 选择器先按原文主语纠偏，再校验解析结果。
            # group/slot 指向他方平台时不猜测改绑，直接报错回灌重抽（或走 L3 兜底）。
            _correct_actor_side(rule, requirement, span)
            actors = _actor_names(rule.actor, laydown)
            actor_set = set(actors)
            subject_side = _clause_subject_side(requirement, span)
            if subject_side is not None:
                decl_map = _declaration_map(laydown)
                actor_sides = {
                    decl_map[name].side for name in actors if name in decl_map
                }
                if actor_sides != {subject_side}:
                    raise ValueError(
                        f"{rule.id}: actor 阵营与原文主语（{subject_side}）不一致："
                        f"{sorted(actor_sides)}，不得把本方动作记到他方平台上"
                    )
            if rule.trigger.observer is not None:
                _validate_selector(
                    rule.trigger.observer,
                    laydown,
                    actor_names=actor_set,
                    allow_dynamic=False,
                )
            if rule.trigger.target is not None:
                _validate_selector(
                    rule.trigger.target, laydown, actor_names=actor_set
                )
            if rule.trigger.type == "on_time" and rule.trigger.time_sec is None:
                raise ValueError(f"{rule.id}: on_time 缺少 time_sec")
            if rule.trigger.type == "on_interval" and rule.trigger.interval_sec is None:
                raise ValueError(f"{rule.id}: on_interval 缺少 interval_sec")
            if (
                rule.macro_key == "emcon_ingress"
                or "emcon_radar_off" in rule.initial_state
            ) and not _has_emcon_exit_trigger(requirement):
                if (
                    any(action.op == "sensor_on" for action in rule.actions)
                    or rule.trigger.type != "on_start"
                ):
                    raise ValueError(
                        f"{rule.id}: 需求未说明何时解除静默，只能按持续雷达静默近似"
                        "（trigger 必须为 on_start 且 actions 仅含 sensor_off，不得凭空添加 sensor_on）"
                    )
            if rule.macro_key == "targeted_attack":
                if (
                    rule.trigger.type not in {"on_detect", "on_in_range"}
                    or rule.trigger.target is None
                ):
                    raise ValueError(
                        f"{rule.id}: targeted_attack 必须使用 on_detect/on_in_range 并指定 trigger.target"
                    )
            if rule.macro_key == "dynamic_sead_jamming":
                if rule.trigger.type != "on_detect":
                    raise ValueError(f"{rule.id}: dynamic_sead_jamming 必须使用 on_detect")
                if rule.resolution != "exact":
                    raise ValueError(f"{rule.id}: dynamic_sead_jamming 必须标为 exact")
                for platform in _actor_declarations(rule, laydown):
                    if "jammer" not in platform.equipment:
                        raise ValueError(
                            f"{rule.id}: {platform.name} 缺少动态 SEAD 必需装备 jammer"
                        )
            if rule.macro_key == "cooperative_engagement":
                if rule.trigger.type != "on_in_range" or rule.trigger.observer is None:
                    raise ValueError(f"{rule.id}: A射B导必须使用 on_in_range 和唯一 observer")
                if rule.resolution != "exact":
                    raise ValueError(f"{rule.id}: cooperative_engagement 必须标为 exact")
                actors = _actor_names(rule.actor, laydown)
                observers = _resolve_selector(
                    rule.trigger.observer, laydown, actor_names=set(actors)
                )
                if len(actors) != 1 or len(observers) != 1 or actors[0] == observers[0]:
                    raise ValueError(f"{rule.id}: A射B导需要唯一且不同的 shooter/tracker")
                by_instance = _declaration_map(laydown)
                shooter = by_instance[actors[0]]
                tracker = by_instance[observers[0]]
                if shooter.side != tracker.side or shooter.domain not in {"air", "surface"} or tracker.domain != "air":
                    raise ValueError(f"{rule.id}: shooter 必须为同阵营空中/水面平台，tracker 必须为空中平台")
            if rule.macro_key == "detect_jam_fire":
                if rule.trigger.type != "on_detect":
                    raise ValueError(f"{rule.id}: detect_jam_fire 必须使用 on_detect 触发")
                if rule.resolution != "exact":
                    raise ValueError(f"{rule.id}: detect_jam_fire 必须标为 exact")
                if "hold_fire" not in rule.initial_state:
                    raise ValueError(f"{rule.id}: detect_jam_fire 的 initial_state 必须包含 hold_fire")
                if not any(action.op == "jam_on" for action in rule.actions) or not any(
                    action.op == "engage_target" for action in rule.actions
                ):
                    raise ValueError(f"{rule.id}: detect_jam_fire 必须同时包含 jam_on 与 engage_target 动作")
                for platform in _actor_declarations(rule, laydown):
                    if (
                        "radar" not in platform.equipment
                        or "jammer" not in platform.equipment
                        or not any(item in platform.equipment for item in FIRE_EQUIPMENT)
                    ):
                        raise ValueError(
                            f"{rule.id}: {platform.name} 缺少 detect_jam_fire 必需装备 radar/jammer/火力"
                        )
            if rule.macro_key == "per_unit_salvo":
                if rule.trigger.type != "on_detect":
                    raise ValueError(f"{rule.id}: per_unit_salvo 必须使用 on_detect 触发")
                if rule.resolution != "exact":
                    raise ValueError(f"{rule.id}: per_unit_salvo 必须标为 exact")
                if "hold_fire" not in rule.initial_state:
                    raise ValueError(f"{rule.id}: per_unit_salvo 的 initial_state 必须包含 hold_fire")
                if not any(
                    action.op == "engage_target" and (action.count or 0) >= 1
                    for action in rule.actions
                ):
                    raise ValueError(f"{rule.id}: per_unit_salvo 的 engage_target 必须写明单机发射枚数 count")
            if rule.macro_key == "escort_guard":
                if rule.trigger.type != "on_start":
                    raise ValueError(f"{rule.id}: escort_guard 必须使用 on_start 触发")
                if rule.resolution != "exact":
                    raise ValueError(f"{rule.id}: escort_guard 必须标为 exact")
                escort_actions = [
                    action for action in rule.actions if action.op == "maneuver_escort"
                ]
                if not escort_actions or any(
                    action.protect is None for action in escort_actions
                ):
                    raise ValueError(
                        f"{rule.id}: escort_guard 的 maneuver_escort 必须指定 protect"
                    )
            wingman_problem = _wingman_actor_problem(rule, laydown, actors)
            if wingman_problem is not None:
                raise ValueError(wingman_problem)
            for action in rule.actions:
                if action.op == "send_message":
                    if action.target is None:
                        raise ValueError(f"{rule.id}: send_message 缺少接收方 target")
                    _validate_selector(
                        action.target,
                        laydown,
                        actor_names=actor_set,
                        allow_dynamic=False,
                    )
                    recipients = [
                        name
                        for name in _resolve_selector(
                            action.target, laydown, actor_names=actor_set
                        )
                        if name not in actor_set
                    ]
                    if not recipients:
                        raise ValueError(
                            f"{rule.id}: send_message 接收方必须包含至少一个非自身实例"
                        )
                elif action.target is not None:
                    _validate_selector(
                        action.target, laydown, actor_names=actor_set
                    )
                if action.protect is not None:
                    _validate_selector(
                        action.protect,
                        laydown,
                        actor_names=actor_set,
                        allow_dynamic=False,
                    )
            if allow_atomic:
                rule_errors = _rule_problems(rule, laydown)
                if rule_errors:
                    raise ValueError("；".join(rule_errors))
        if not allow_atomic and _DETECT_JAM_FIRE_RE.search(requirement) and not any(
            rule.macro_key == "detect_jam_fire" for rule in payload.behaviors
        ):
            raise ValueError(
                "原文包含“探测→干扰→发射”时序，必须抽取为 macro_key='detect_jam_fire'"
            )
        if not allow_atomic and _PER_UNIT_SALVO_RE.search(requirement):
            salvo_rules = [
                rule for rule in payload.behaviors if rule.macro_key == "per_unit_salvo"
            ]
            if not salvo_rules or not any(
                action.op == "engage_target" and (action.count or 0) >= 1
                for rule in salvo_rules
                for action in rule.actions
            ):
                raise ValueError(
                    "原文包含单机定量齐射，必须抽取为 macro_key='per_unit_salvo' 且 engage_target 指定 count"
                )
        wingman_spans = [m.span() for m in _WINGMAN_COVER_RE.finditer(requirement)]
        escort_matches = [
            match
            for match in _ESCORT_GUARD_RE.finditer(requirement)
            if not any(
                ws < match.end() and match.start() < we for ws, we in wingman_spans
            )
        ]
        if not allow_atomic and escort_matches:
            needs_escort = False
            for match in escort_matches:
                side = _side_before(match.group(0), len(match.group(0))) or _side_before(
                    requirement, match.start()
                )
                if (
                    side is not None
                    and sum(1 for platform in laydown.platforms if platform.side == side) >= 2
                ):
                    needs_escort = True
                    break
            if needs_escort and not any(
                rule.macro_key == "escort_guard" for rule in payload.behaviors
            ):
                raise ValueError(
                    "原文包含护航要求，必须抽取为 macro_key='escort_guard' 且指定 protect"
                )
    except ValueError as exc:
        return str(exc)
    return None


_ATOMIC_JAM_OFF_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:后|之后|时|时刻)?[^，。；;\n]{0,12}?(?:关闭|停止|取消).{0,6}?(?:干扰|压制)",
    re.IGNORECASE,
)
_ATOMIC_CEASE_FIRE_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:后|之后|时|时刻)?[^，。；;\n]{0,12}?(?:停火|停止射击|停止开火|停止发射)",
    re.IGNORECASE,
)
_ATOMIC_SPEED_TIME_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:后|之后|时|时刻)?[^，。；;\n]{0,12}?(?:加速|减速|改速|调整速度)[^，。；;\n]{0,16}?(\d+(?:\.\d+)?)\s*(?:m/s|米/秒|公里/小时|km/h|节|kts)",
    re.IGNORECASE,
)
_ATOMIC_UNDER_ATTACK_EVADE_RE = re.compile(
    r"(?:受到攻击|被导弹攻击|遭遇袭击|遇袭|来袭)[^，。；;\n]{0,16}?(?:规避|机动脱离|撤离|回避)"
)
_ATOMIC_TRACK_LOST_RE = re.compile(
    r"(?:目标丢失|航迹丢失|失跟|失去目标)[^，。；;\n]{0,24}?(?:停火|停止干扰|规避|盘旋|绕飞|发送|上报|告警)"
)
_ATOMIC_ORBIT_RE = re.compile(r"(?:盘旋|绕飞|滞空盘旋)")
_ATOMIC_MSG_RECV_RE = re.compile(
    r"(?:收到(?:消息|告警|指令|通报)|接到(?:指令|告警))[^，。；;\n]{0,20}?(?:开启雷达|开火|发射|拦截|规避|开启干扰|停火|加速)"
)


def _atomic_actor_for(
    requirement: str,
    start: int,
    laydown: Laydown,
    *,
    required_equipment: str | None = None,
) -> PlatformSpec | None:
    side = _side_before(requirement, start)
    pool = [
        platform
        for platform in laydown.platforms
        if (side is None or platform.side == side)
        and (required_equipment is None or required_equipment in platform.equipment)
    ]
    if not pool:
        return None
    clause_start = max(
        (requirement.rfind(sep, 0, start) for sep in "，,。；;\n"),
        default=-1,
    )
    snippet = requirement[clause_start + 1 : start]
    matched = _match_platform_from_text(snippet, laydown, side=side)
    if matched is not None and matched in pool:
        return matched
    return pool[0]


def _atomic_fallback_payload(
    requirement: str, laydown: Laydown
) -> BehaviorSpecPayload | None:
    """L2 原子积木确定性兜底抽取（仅匹配明确非宏原语组合）。"""
    rules: list[BehaviorRule] = []
    for index, match in enumerate(_ATOMIC_JAM_OFF_RE.finditer(requirement), start=1):
        actor = _atomic_actor_for(
            requirement, match.start(), laydown, required_equipment="jammer"
        )
        if actor is None:
            continue
        rules.append(
            BehaviorRule(
                id=f"atomic_jam_off_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_time", time_sec=float(match.group(1))),
                actions=[ActionSpec(op="jam_off", weapon="jammer")],
                macro_key=None,
                resolution="exact",
            )
        )
    for index, match in enumerate(_ATOMIC_CEASE_FIRE_RE.finditer(requirement), start=1):
        actor = next(
            (
                platform
                for platform in laydown.platforms
                if (_side_before(requirement, match.start()) is None or platform.side == _side_before(requirement, match.start()))
                and any(item in platform.equipment for item in FIRE_EQUIPMENT)
            ),
            None,
        )
        if actor is None:
            continue
        rules.append(
            BehaviorRule(
                id=f"atomic_cease_fire_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_time", time_sec=float(match.group(1))),
                actions=[ActionSpec(op="cease_fire")],
                macro_key=None,
                resolution="exact",
            )
        )
    for index, match in enumerate(_ATOMIC_SPEED_TIME_RE.finditer(requirement), start=1):
        actor = _atomic_actor_for(requirement, match.start(), laydown)
        if actor is None:
            continue
        val = float(match.group(2))
        quote_low = match.group(0).lower()
        if "km/h" in quote_low or "公里/小时" in quote_low:
            speed_mps = val / 3.6
        elif "kts" in quote_low or "节" in quote_low:
            speed_mps = val * 0.514444
        else:
            speed_mps = val
        rules.append(
            BehaviorRule(
                id=f"atomic_speed_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_time", time_sec=float(match.group(1))),
                actions=[ActionSpec(op="set_speed_profile", speed_mps=round(speed_mps, 2))],
                macro_key=None,
                resolution="exact",
            )
        )
    for index, match in enumerate(_ATOMIC_UNDER_ATTACK_EVADE_RE.finditer(requirement), start=1):
        actor = _atomic_actor_for(requirement, match.start(), laydown)
        if actor is None:
            continue
        rules.append(
            BehaviorRule(
                id=f"atomic_evade_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_under_attack", range_km=30.0),
                actions=[ActionSpec(op="maneuver_evade")],
                macro_key=None,
                resolution="exact",
            )
        )
    for index, match in enumerate(_ATOMIC_TRACK_LOST_RE.finditer(requirement), start=1):
        actor = _atomic_actor_for(requirement, match.start(), laydown)
        if actor is None:
            continue
        quote = match.group(0)
        actions: list[ActionSpec] = []
        if "停火" in quote:
            actions.append(ActionSpec(op="cease_fire"))
        elif "停止干扰" in quote and "jammer" in actor.equipment:
            actions.append(ActionSpec(op="jam_off", weapon="jammer"))
        elif "规避" in quote:
            actions.append(ActionSpec(op="maneuver_evade"))
        elif "盘旋" in quote or "绕飞" in quote:
            actions.append(ActionSpec(op="maneuver_orbit", interval_sec=20.0))
        if not actions:
            continue
        rules.append(
            BehaviorRule(
                id=f"atomic_track_lost_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(
                    type="on_track_lost",
                    target=Selector(kind="nearest_hostile", side=_opposite_side(actor.side)),
                ),
                actions=actions,
                macro_key=None,
                resolution="exact",
            )
        )
    for index, match in enumerate(_ATOMIC_ORBIT_RE.finditer(requirement), start=1):
        if any(match.start() >= 0 and match.group(0) in r.source_quote for r in rules):
            continue
        actor = _atomic_actor_for(requirement, match.start(), laydown)
        if actor is None or actor.domain != "air":
            continue
        rules.append(
            BehaviorRule(
                id=f"atomic_orbit_{index}",
                source_quote=match.group(0),
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_start"),
                actions=[ActionSpec(op="maneuver_orbit", interval_sec=20.0)],
                macro_key=None,
                resolution="exact",
            )
        )
    for index, match in enumerate(_ATOMIC_MSG_RECV_RE.finditer(requirement), start=1):
        actor = _atomic_actor_for(requirement, match.start(), laydown)
        if actor is None:
            continue
        quote = match.group(0)
        actions = []
        if "开启雷达" in quote and "radar" in actor.equipment:
            actions.append(ActionSpec(op="sensor_on", sensor="radar"))
        elif "停火" in quote:
            actions.append(ActionSpec(op="cease_fire"))
        elif "规避" in quote:
            actions.append(ActionSpec(op="maneuver_evade"))
        elif "开启干扰" in quote and "jammer" in actor.equipment:
            actions.append(ActionSpec(op="jam_on", weapon="jammer"))
        elif any(k in quote for k in ("开火", "发射", "拦截")) and any(
            item in actor.equipment for item in FIRE_EQUIPMENT
        ):
            actions.append(
                ActionSpec(
                    op="engage_target",
                    target=Selector(kind="nearest_hostile", side=_opposite_side(actor.side)),
                )
            )
        if not actions:
            continue
        rules.append(
            BehaviorRule(
                id=f"atomic_msg_recv_{index}",
                source_quote=quote,
                actor=Selector(kind="group", platform_name=actor.name),
                trigger=TriggerSpec(type="on_message_received"),
                actions=actions,
                macro_key=None,
                resolution="exact",
            )
        )
    if not rules:
        return None
    return BehaviorSpecPayload(behaviors=rules, altitude_profiles=[], unmapped_behaviors=[])


def parse_atomic_behaviors(
    requirement: str,
    laydown: Laydown,
    gateway: ModelGateway | None = None,
) -> tuple[BehaviorSpecPayload | None, str]:
    """L2：将非受控宏的复合战术拆解为 9×16 原子行为组合（BehaviorRule[]）。"""
    try:
        model = gateway or get_gateway()
    except Exception as exc:  # noqa: BLE001
        return None, f"原子行为模型初始化失败：{exc}"

    prompt = (
        f"【用户原文】\n{requirement}\n\n"
        f"【已确定平台与槽位】\n{_platform_catalog(laydown)}\n\n"
        "请只用 9 Trigger × 16 Action 组合抽取行为（macro_key 为 null）。"
    )
    error = ""
    for _ in range(2):
        try:
            raw = model.structured(
                ATOMIC_BEHAVIOR_SYSTEM + (f"\n上一次校验失败：{error}" if error else ""),
                prompt,
                schema=BehaviorSpecPayload,
                temperature=0.0,
            )
            cleaned = dict(raw) if isinstance(raw, dict) else {}
            if isinstance(cleaned.get("behaviors"), list):
                for item in cleaned["behaviors"]:
                    if isinstance(item, dict):
                        item["macro_key"] = None
            payload = _drop_duration_unmapped(
                validate_structured(BehaviorSpecPayload, cleaned, gateway=model)
            )
            probe = laydown.model_copy(deep=True)
            _ensure_behavior_prerequisites(probe, payload)
            problem = _payload_problem(payload, requirement, probe, allow_atomic=True)
            if problem is None and payload.behaviors:
                return payload, ""
            error = problem or "未抽取到原子行为规则"
        except NON_RETRYABLE_MODEL_ERRORS as exc:
            error = exc.safe_summary()
            break
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"[:500]
    fallback = _atomic_fallback_payload(requirement, laydown)
    if fallback is not None:
        probe = laydown.model_copy(deep=True)
        _ensure_behavior_prerequisites(probe, fallback)
        problem = _payload_problem(fallback, requirement, probe, allow_atomic=True)
        if problem is None:
            return fallback, ""
    return None, error


def parse_behaviors(
    requirement: str,
    laydown: Laydown,
    gateway: ModelGateway | None = None,
) -> tuple[BehaviorSpecPayload | None, str]:
    """用普通结构化端口抽取行为；结构、span 与选择器失败时最多重试 3 次。"""
    if not has_controlled_behavior(requirement):
        return None, ""
    try:
        model = gateway or get_gateway()
    except Exception as exc:  # noqa: BLE001 - 端口初始化失败也按 tuple 契约返回
        return None, f"行为模型初始化失败：{exc}"

    prompt = (
        f"【用户原文】\n{requirement}\n\n"
        f"【已确定平台与槽位】\n{_platform_catalog(laydown)}\n\n"
        f"【第 1/2 梯队宏】\n{_macro_catalog()}"
    )
    error = ""
    for _ in range(3):
        try:
            raw = model.structured(
                BEHAVIOR_SYSTEM + (f"\n上一次校验失败：{error}" if error else ""),
                prompt,
                schema=BehaviorSpecPayload,
                temperature=0.0,
            )
            payload = _drop_duration_unmapped(
                validate_structured(BehaviorSpecPayload, raw, gateway=model)
            )
            problem = _payload_problem(payload, requirement, laydown)
            if problem is None:
                return payload, ""
            error = problem
        except NON_RETRYABLE_MODEL_ERRORS as exc:
            error = exc.safe_summary()
            break
        except Exception as exc:  # noqa: BLE001 - 网关/JSON/IR 校验统一进入独立重试
            error = f"{type(exc).__name__}: {exc}"[:500]
    fallback = _fallback_payload(requirement, laydown)
    if fallback is not None:
        problem = _payload_problem(fallback, requirement, laydown)
        if problem is None:
            return fallback, ""
    return None, error


def _profile_for_action(action: ActionSpec) -> str:
    if action.profile is not None:
        return action.profile
    if action.altitude_m is not None:
        if action.altitude_m <= 1000:
            return "low"
        if action.altitude_m <= 6000:
            return "medium"
        return "high"
    raise ValueError("set_altitude_profile 必须提供 profile 或 altitude_m")


def _selector_declarations(
    selector: Selector, laydown: Laydown, *, actor_names: set[str] | None = None
) -> list[PlatformSpec]:
    by_instance = _declaration_map(laydown)
    selected = {
        by_instance[name].name
        for name in _resolve_selector(selector, laydown, actor_names=actor_names)
    }
    return [platform for platform in laydown.platforms if platform.name in selected]


def _ensure_behavior_prerequisites(
    laydown: Laydown, payload: BehaviorSpecPayload
) -> None:
    """在 IR 校验前按白名单补齐协同/通联前置槽位，不破坏缺强硬件（如 jammer）的显式拦截。"""
    for rule in payload.behaviors:
        try:
            actor_decls = _actor_declarations(rule, laydown)
            actor_set = set(_actor_names(rule.actor, laydown))
        except ValueError:
            continue
        actions = _expanded_actions(rule)
        if rule.macro_key == "wingman_cover":
            for platform in actor_decls:
                for item in ("comm", "radar"):
                    if item not in platform.equipment:
                        platform.equipment.append(item)
        elif rule.macro_key in {"detect_and_report", "periodic_report"}:
            for platform in actor_decls:
                if "comm" not in platform.equipment:
                    platform.equipment.append("comm")
                if rule.trigger.type == "on_detect" and not (
                    {"radar", "eoir", "esm"} & set(platform.equipment)
                ):
                    platform.equipment.append("radar")
        elif rule.macro_key == "dynamic_sead_jamming":
            for platform in actor_decls:
                if "jammer" in platform.equipment and "esm" not in platform.equipment:
                    platform.equipment.append("esm")
        elif rule.macro_key == "cooperative_engagement":
            for platform in actor_decls:
                weapon_item = "sam" if platform.domain == "surface" else "aam"
                for item in ("comm", "radar", weapon_item):
                    if item not in platform.equipment:
                        platform.equipment.append(item)
            if rule.trigger.observer is not None:
                try:
                    for tracker in _selector_declarations(
                        rule.trigger.observer, laydown, actor_names=actor_set
                    ):
                        for item in ("radar", "comm"):
                            if item not in tracker.equipment:
                                tracker.equipment.append(item)
                except ValueError:
                    pass
        if rule.trigger.type == "on_message_received":
            for platform in actor_decls:
                if "comm" not in platform.equipment:
                    platform.equipment.append("comm")
        for action in actions:
            if action.op in {"send_message", "assign_task"} and action.target is not None:
                for platform in actor_decls:
                    if "comm" not in platform.equipment:
                        platform.equipment.append("comm")
                if action.target.kind in {"side", "group", "slot"}:
                    try:
                        for recipient in _selector_declarations(
                            action.target, laydown, actor_names=actor_set
                        ):
                            if "comm" not in recipient.equipment:
                                recipient.equipment.append("comm")
                    except ValueError:
                        pass


def apply_behavior_payload(
    laydown: Laydown,
    payload: BehaviorSpecPayload,
    requirement: str,
) -> None:
    """把已校验 IR 写入部署态；重复应用同一 payload 不追加、不改无关字段。"""
    payload = _drop_duration_unmapped(payload)
    _ensure_behavior_prerequisites(laydown, payload)
    problem = _payload_problem(payload, requirement, laydown)
    if problem is not None:
        raise ValueError(problem)

    for platform in laydown.platforms:
        if (
            platform.domain == "air"
            and len(_instance_names(platform)) == 2
            and not platform.member_roles
        ):
            platform.member_roles = ["leader", "wingman"]

    for rule in payload.behaviors:
        actions = _expanded_actions(rule)
        actor_decls = _actor_declarations(rule, laydown)
        if any(action.op == "send_message" for action in actions):
            for platform in actor_decls:
                if "comm" not in platform.equipment:
                    platform.equipment.append("comm")
            actor_set = set(_actor_names(rule.actor, laydown))
            for action in actions:
                if action.op == "send_message" and action.target is not None:
                    for recipient in _selector_declarations(
                        action.target, laydown, actor_names=actor_set
                    ):
                        if "comm" not in recipient.equipment:
                            recipient.equipment.append("comm")
        if rule.trigger.type == "on_track_received":
            actor_sides = {platform.side for platform in actor_decls}
            for platform in laydown.platforms:
                if (
                    platform.side in actor_sides
                    and {"radar", "esm", "eoir"} & set(platform.equipment)
                    and "comm" not in platform.equipment
                ):
                    platform.equipment.append("comm")
        if rule.macro_key is None:
            continue
        macro = next((item for item in TACTIC_MACROS if item.key == rule.macro_key), None)
        if macro is None:
            continue
        for platform in actor_decls:
            if macro.requires_comm and "comm" not in platform.equipment:
                platform.equipment.append("comm")
            if macro.key == "dynamic_sead_jamming" and "esm" not in platform.equipment:
                platform.equipment.append("esm")
            if macro.key == "cooperative_engagement":
                weapon_item = "sam" if platform.domain == "surface" else "aam"
                for item in (*macro.requires_equipment, weapon_item):
                    if item not in platform.equipment:
                        platform.equipment.append(item)
                if rule.trigger.observer is not None:
                    for tracker in _selector_declarations(rule.trigger.observer, laydown):
                        for item in ("radar", "comm"):
                            if item not in tracker.equipment:
                                tracker.equipment.append(item)

    for profile in payload.altitude_profiles:
        for platform in _selector_declarations(profile.actor, laydown):
            platform.altitude_profile = profile.profile
    for rule in payload.behaviors:
        actors = set(_actor_names(rule.actor, laydown))
        if rule.macro_key is None and rule.trigger.type != "on_start":
            continue
        for action in rule.actions:
            if action.op != "set_altitude_profile":
                continue
            profile = _profile_for_action(action)
            for platform in _selector_declarations(
                rule.actor, laydown, actor_names=actors
            ):
                platform.altitude_profile = profile

    laydown.behaviors = [rule.model_copy(deep=True) for rule in payload.behaviors]
    laydown.unmapped_behaviors = [
        item.model_copy(deep=True) for item in payload.unmapped_behaviors
    ]
    laydown.link_behaviors_to_entities()


def _expanded_actions(rule: BehaviorRule) -> list[ActionSpec]:
    if rule.actions:
        return list(rule.actions)
    if rule.macro_key is None:
        return []
    macro = next((item for item in TACTIC_MACROS if item.key == rule.macro_key), None)
    if macro is None:
        return []
    return [action.model_copy(deep=True) for action in macro.actions]


def _actor_declarations(rule: BehaviorRule, laydown: Laydown) -> list[PlatformSpec]:
    by_instance = _declaration_map(laydown)
    names = _actor_names(rule.actor, laydown)
    selected = {by_instance[name].name for name in names}
    return [platform for platform in laydown.platforms if platform.name in selected]


def _rule_initially_radar_off(
    rule: BehaviorRule, actions: list[ActionSpec]
) -> bool:
    """判断本规则是否把雷达初态设为 off；不跨规则推断。"""
    return (
        "emcon_radar_off" in rule.initial_state
        or rule.macro_key == "emcon_ingress"
        or (
            rule.trigger.type == "on_start"
            and bool(actions)
            and actions[0].op == "sensor_off"
            and (actions[0].sensor or "radar") == "radar"
        )
    )


def behavior_controls(laydown: Laydown) -> BehaviorControls:
    """汇总声明级渲染控制；交战规则与默认真值射手永不双开火。"""
    controls = BehaviorControls()
    for rule in laydown.behaviors:
        try:
            declarations = _actor_declarations(rule, laydown)
            actions = _expanded_actions(rule)
        except ValueError:
            # 非法 IR 由 compile_behaviors 给出明确错误；这里不猜测平台。
            continue
        names = {platform.name for platform in declarations}
        fire_controlled = (
            "hold_fire" in rule.initial_state
            or any(action.op in {"hold_fire", "engage_target"} for action in actions)
        )
        track_driven = (
            rule.trigger.type
            in {"on_detect", "on_in_range", "on_track_received", "on_track_lost"}
            or rule.macro_key == "escort_guard"
            or any(action.op in {"share_track", "engage_target"} for action in actions)
        )
        if fire_controlled:
            controls.skip_shooter.update(names)
        if track_driven:
            controls.reports_side.update(names)
            if rule.trigger.type == "on_track_received":
                actor_sides = {platform.side for platform in declarations}
                controls.reports_side.update(
                    platform.name
                    for platform in laydown.platforms
                    if platform.side in actor_sides
                    and {"radar", "esm", "eoir"} & set(platform.equipment)
                )
        if any(action.op == "jam_on" for action in actions):
            controls.skip_static_jammer.update(names)
        if rule.trigger.type == "on_time" and any(action.op == "jam_off" for action in actions):
            # 若先通过静态/初始干扰开启后再按时关闭，保留初始干扰开启；同时存在 jam_on 则跳过静态干扰
            pass
        initial_radar_off = _rule_initially_radar_off(rule, actions)
        if initial_radar_off or rule.macro_key == "wingman_cover":
            controls.radar_off.update(names)
        if rule.trigger.observer is not None:
            try:
                controls.reports_side.update(
                    platform.name
                    for platform in _selector_declarations(
                        rule.trigger.observer,
                        laydown,
                        actor_names=set(_actor_names(rule.actor, laydown)),
                    )
                )
            except ValueError:
                pass
        if rule.macro_key == "cooperative_engagement" and rule.trigger.observer is not None:
            controls.coop_shooters.update(names)
            controls.radar_off.update(names)
            controls.coop_trackers.update(
                platform.name
                for platform in _selector_declarations(rule.trigger.observer, laydown)
            )
    return controls


def _weapon_for(platform: PlatformSpec, action: ActionSpec) -> str:
    if action.weapon is not None:
        weapon = action.weapon
        if weapon not in FIRE_EQUIPMENT or weapon not in platform.equipment:
            raise ValueError(
                f"{platform.name} 未配置可用武器 {weapon}；"
                f"已配置火力={','.join(item for item in FIRE_EQUIPMENT if item in platform.equipment) or 'none'}"
            )
        return weapon
    for weapon in FIRE_EQUIPMENT:
        if weapon in platform.equipment:
            return weapon
    raise ValueError(f"{platform.name} 没有可用于 engage_target 的直瞄/导弹武器")


def _range_km(rule: BehaviorRule, platform: PlatformSpec) -> float:
    return (
        rule.trigger.range_km
        or platform.weapon_range_km
        or default_fire_range_km(platform.equipment)
    )


def _target_condition(
    selector: Selector, laydown: Laydown, actor_names: set[str]
) -> str:
    names = _resolve_selector(selector, laydown, actor_names=actor_names)
    quoted = [f'target_name == "{name}"' for name in names]
    name_test = " || ".join(quoted)
    if len(quoted) > 1:
        name_test = f"({name_test})"
    if selector.kind in {"trigger_target", "nearest_hostile"} and not selector.platform_name:
        side_test = "trk.SideValid() && trk.Side() != PLATFORM.Side()"
        if selector.side is not None:
            side_test = f'trk.SideValid() && trk.Side() == "{selector.side}"'
        return f"target_type != \"MISSILE\" && {side_test} && {name_test}"
    return f'target_type != "MISSILE" && {name_test}'


def _effective_target(rule: BehaviorRule, action: ActionSpec) -> Selector:
    if action.target is not None:
        return action.target
    if rule.trigger.target is not None:
        return rule.trigger.target
    return Selector(kind="trigger_target")


def _leader_instance(actor_instance: str, laydown: Laydown) -> str:
    """从 actor 所属声明的 member_roles 推导长机，禁止跨声明猜测。"""
    platform = _declaration_map(laydown)[actor_instance]
    roles = _default_roles(platform)
    if "leader" not in roles:
        raise ValueError(f"{platform.name} 缺少 maneuver 所需 leader 槽位")
    return _instance_names(platform)[roles.index("leader")]


def _observer_track_list(
    rule: BehaviorRule, laydown: Laydown, actor_instance: str, *, raw: bool = False
) -> str:
    method = "MasterRawTrackList" if raw else "MasterTrackList"
    if rule.trigger.observer is None:
        return f"PLATFORM.{method}()"
    names = _resolve_selector(
        rule.trigger.observer,
        laydown,
        actor_names={actor_instance},
    )
    if actor_instance in names:
        return f"PLATFORM.{method}()"
    if len(names) != 1:
        raise ValueError(
            f"{rule.id}: observer 必须唯一或包含 actor 自身；解析为 {names}"
        )
    return f'WsfSimulation.FindPlatform("{names[0]}").{method}()'


def _comment(text: str, indent: str) -> str:
    clean = " ".join(text.splitlines()).replace("#", "")
    return f"{indent}// {clean}"


def _sensor_lines(action: ActionSpec, indent: str) -> list[str]:
    sensor = action.sensor or "radar"
    method = "TurnOff" if action.op == "sensor_off" else "TurnOn"
    return [
        f"{indent}if (PLATFORM.Sensor(\"{sensor}\").IsValid())",
        f"{indent}{{",
        f"{indent}   PLATFORM.Sensor(\"{sensor}\").{method}();",
        f"{indent}}}",
    ]


def _send_message_lines(
    action: ActionSpec,
    laydown: Laydown,
    actor_instance: str,
    indent: str,
) -> list[str]:
    if action.target is None:
        return []
    recipients = [
        name
        for name in _resolve_selector(
            action.target, laydown, actor_names={actor_instance}
        )
        if name != actor_instance
    ]
    if not recipients:
        return []
    raw_type = action.message_type or "REPORT"
    msg_type = re.sub(r"[^A-Za-z0-9_]+", "_", raw_type).strip("_") or "REPORT"
    lines = [
        f'{indent}WsfComm tx = PLATFORM.Comm("datalink");',
        f"{indent}if (tx.IsValid())",
        f"{indent}{{",
    ]
    inner = indent + "   "
    for idx, rx_name in enumerate(recipients):
        lines.extend(
            [
                f'{inner}WsfPlatform rxPlat_{idx} = WsfSimulation.FindPlatform("{rx_name}");',
                f"{inner}if (rxPlat_{idx}.IsValid())",
                f"{inner}{{",
                f'{inner}   WsfComm rx_{idx} = rxPlat_{idx}.Comm("datalink");',
                f"{inner}   if (rx_{idx}.IsValid())",
                f"{inner}   {{",
                f"{inner}      WsfMessage msg_{idx} = WsfMessage();",
                f'{inner}      msg_{idx}.SetType("{msg_type}");',
                f"{inner}      tx.SendMessage(msg_{idx}, rx_{idx});",
                f'{inner}      writeln("REPORT_SENT ", TIME_NOW, " from=", PLATFORM.Name(), " to={rx_name} type={msg_type}");',
                f"{inner}   }}",
                f"{inner}}}",
            ]
        )
    lines.append(f"{indent}}}")
    return lines


def _jam_bandwidth(action: ActionSpec) -> tuple[float | None, str]:
    if action.bandwidth_mhz is not None:
        return action.bandwidth_mhz, "手动配置"
    return None, "航迹脉宽解算"


def _jam_on_lines(
    rule: BehaviorRule,
    action: ActionSpec,
    laydown: Laydown,
    actor_instance: str,
    indent: str,
) -> list[str]:
    target = _effective_target(rule, action)
    condition = _target_condition(target, laydown, {actor_instance})
    track_list = _observer_track_list(rule, laydown, actor_instance, raw=True)
    bandwidth_mhz, bandwidth_source = _jam_bandwidth(action)
    if bandwidth_mhz is not None:
        bandwidth_hz = bandwidth_mhz * 1e6
        jam_call_lines = [
            f"{indent}            bool ok = jam.StartJamming(freq_hz, {bandwidth_hz:.1f}, "
            '"noise_jamming", trk);',
            f'{indent}            writeln("DYNAMIC_SEAD_START ", TIME_NOW,',
            f'{indent}                    " target=", target_name,',
            f'{indent}                    " freq_hz=", freq_hz,',
            f'{indent}                    " bandwidth_hz=", {bandwidth_hz:.1f},',
            f'{indent}                    " source={bandwidth_source}",',
            f'{indent}                    " ok=", ok);',
        ]
    else:
        jam_call_lines = [
            f"{indent}            double pw_s = trk.SignalPW(signal_index);",
            f"{indent}            double bw_hz = 3000000.0;",
            f"{indent}            bool ok = false;",
            f"{indent}            if (pw_s > 0.0)",
            f"{indent}            {{",
            f"{indent}               bw_hz = 1.0 / pw_s;",
            f'{indent}               ok = jam.StartJamming("noise_jamming", trk);',
            f"{indent}            }}",
            f"{indent}            else",
            f"{indent}            {{",
            f'{indent}               ok = jam.StartJamming(freq_hz, 3000000.0, "noise_jamming", trk);',
            f"{indent}            }}",
            f'{indent}            writeln("DYNAMIC_SEAD_START ", TIME_NOW,',
            f'{indent}                    " target=", target_name,',
            f'{indent}                    " freq_hz=", freq_hz,',
            f'{indent}                    " bandwidth_hz=", bw_hz,',
            f'{indent}                    " source={bandwidth_source}",',
            f'{indent}                    " ok=", ok);',
        ]
    return [
        f"{indent}if (!jamming_started)",
        f"{indent}{{",
        f"{indent}   int track_count = {track_list}.TrackCount();",
        f"{indent}   for (int i = 0; i < track_count; i = i + 1)",
        f"{indent}   {{",
        f"{indent}      WsfTrack trk = {track_list}.TrackEntry(i);",
        f'{indent}      string target_name = trk.TargetName();',
        f'{indent}      string target_type = trk.TargetType();',
        f'{indent}      if (({condition}) && trk.SensorType() == "WSF_ESM_SENSOR" && trk.SignalCount() > 0)',
        f"{indent}      {{",
        f"{indent}         int signal_count = trk.SignalCount();",
        f"{indent}         for (int signal_index = 0; signal_index < signal_count; signal_index = signal_index + 1)",
        f"{indent}         {{",
        f"{indent}            double freq_hz = trk.SignalFrequency(signal_index);",
        f'{indent}            WsfWeapon jam = PLATFORM.Weapon("jammer");',
        f"{indent}            if (!jamming_started && jam.IsValid())",
        f"{indent}            {{",
        *jam_call_lines,
        f"{indent}               if (ok)",
        f"{indent}               {{",
        f"{indent}                  jamming_started = true;",
        f"{indent}               }}",
        f"{indent}            }}",
        f"{indent}         }}",
        f"{indent}      }}",
        f"{indent}   }}",
        f"{indent}}}",
    ]


def _track_loop_lines(
    condition: str,
    track_list: str,
    indent: str,
    *,
    range_m: float | None = None,
    body: list[str] | None = None,
) -> list[str]:
    """生成真实航迹遍历；所有交战路径都过滤 TargetType != MISSILE。"""
    if range_m is not None:
        condition = f"({condition}) && PLATFORM.SlantRangeTo(trk) <= {range_m:g}"
    lines = [
        f"{indent}int track_count = {track_list}.TrackCount();",
        f"{indent}for (int i = 0; i < track_count; i = i + 1)",
        f"{indent}{{",
        f"{indent}   WsfTrack trk = {track_list}.TrackEntry(i);",
        f'{indent}   string target_name = trk.TargetName();',
        f'{indent}   string target_type = trk.TargetType();',
        f"{indent}   if ({condition})",
        f"{indent}   {{",
    ]
    lines.extend(body or [])
    lines += [f"{indent}   }}", f"{indent}}}"]
    return lines


def _speed_mps_for_action(action: ActionSpec) -> float:
    if action.speed_mps is not None:
        return float(action.speed_mps)
    return {"low": 160.0, "medium": 250.0, "high": 340.0}.get(action.profile or "medium", 250.0)


def _altitude_m_for_action(action: ActionSpec) -> float:
    if action.altitude_m is not None:
        return float(action.altitude_m)
    return {"low": 400.0, "medium": 4000.0, "high": 10000.0}.get(action.profile or "medium", 4000.0)


def _trigger_lines(
    rule: BehaviorRule,
    laydown: Laydown,
    actor_instance: str,
    actor_names: set[str],
    once_lines: list[str],
    indent: str,
) -> list[str]:
    """把 IR 触发器映射为 WSF_SCRIPT_PROCESSOR 的 on_update 条件。"""
    trigger = rule.trigger
    if trigger.type == "on_interval":
        interval = trigger.interval_sec or 30.0
        lines = [
            f"{indent}if (TIME_NOW >= next_report)",
            f"{indent}{{",
            f"{indent}   triggered = true;",
            f"{indent}   next_report = TIME_NOW + {interval:g};",
            *once_lines,
            f"{indent}}}",
        ]
        return lines
    lines = [f"{indent}if (!triggered)", f"{indent}{{"]
    inner = indent + "   "
    if trigger.type == "on_start":
        lines.append(f"{inner}triggered = true;")
        lines.extend(once_lines)
    elif trigger.type == "on_time":
        lines.append(f"{inner}if (TIME_NOW >= {trigger.time_sec:g})")
        lines.append(f"{inner}{{")
        lines.append(f"{inner}   triggered = true;")
        lines.extend(once_lines)
        lines.append(f"{inner}}}")
    elif trigger.type == "on_message_received":
        lines.append(f"{inner}if (msg_received)")
        lines.append(f"{inner}{{")
        lines.append(f"{inner}   triggered = true;")
        lines.extend(once_lines)
        lines.append(f"{inner}}}")
    elif trigger.type == "on_under_attack":
        range_m = (trigger.range_km or 30.0) * 1000.0
        lines.extend(
            [
                f"{inner}bool under_attack = false;",
                f"{inner}for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
                f"{inner}{{",
                f"{inner}   WsfPlatform p = WsfSimulation.PlatformEntry(i);",
                f'{inner}   if (p.IsValid() && p.Side() != PLATFORM.Side() && (p.Type() == "MISSILE" || p.Type() == "COOP_MISSILE" || p.Type() == "ARM_MISSILE" || p.Type() == "TBM_MISSILE" || p.Type() == "ATGM_MISSILE") && PLATFORM.SlantRangeTo(p) <= {range_m:g})',
                f"{inner}   {{",
                f"{inner}      under_attack = true;",
                f"{inner}   }}",
                f"{inner}}}",
            ]
        )
        if trigger.target is not None:
            condition = _target_condition(trigger.target, laydown, actor_names)
            track_list = _observer_track_list(rule, laydown, actor_instance)
            lines.extend(
                _track_loop_lines(
                    condition,
                    track_list,
                    inner,
                    range_m=range_m,
                    body=[f"{inner}      under_attack = true;"],
                )
            )
        lines.extend(
            [
                f"{inner}if (under_attack)",
                f"{inner}{{",
                f"{inner}   triggered = true;",
                *once_lines,
                f"{inner}}}",
            ]
        )
    elif trigger.type == "on_track_lost":
        target = trigger.target or Selector(kind="trigger_target")
        condition = _target_condition(target, laydown, actor_names)
        track_list = _observer_track_list(rule, laydown, actor_instance)
        lines.append(f"{inner}int matched_count = 0;")
        lines.extend(
            _track_loop_lines(
                condition,
                track_list,
                inner,
                body=[f"{inner}      matched_count = matched_count + 1;"],
            )
        )
        lines.extend(
            [
                f"{inner}if (matched_count > 0)",
                f"{inner}{{",
                f"{inner}   had_track = true;",
                f"{inner}}}",
                f"{inner}else if (had_track)",
                f"{inner}{{",
                f"{inner}   triggered = true;",
                *once_lines,
                f"{inner}}}",
            ]
        )
    else:
        target = trigger.target or Selector(kind="trigger_target")
        condition = _target_condition(target, laydown, actor_names)
        if trigger.type == "on_track_received":
            condition = f"({condition}) && trk.OriginatorName() != PLATFORM.Name()"
        track_list = _observer_track_list(
            rule,
            laydown,
            actor_instance,
            raw=(trigger.type == "on_track_received" and rule.trigger.observer is None),
        )
        range_m = _range_km(rule, _declaration_map(laydown)[actor_instance]) * 1000.0
        predicate_range = range_m if trigger.type == "on_in_range" else None
        lines.append(f"{inner}bool trigger_matched = false;")
        lines.extend(
            _track_loop_lines(
                condition,
                track_list,
                inner,
                range_m=predicate_range,
                body=[f"{inner}      trigger_matched = true;"],
            )
        )
        lines.append(f"{inner}if (trigger_matched)")
        lines.append(f"{inner}{{")
        lines.append(f"{inner}   triggered = true;")
        lines.extend(once_lines)
        lines.append(f"{inner}}}")
    lines.append(f"{indent}}}")
    return lines


def _engage_lines(
    rule: BehaviorRule,
    action: ActionSpec,
    action_index: int,
    laydown: Laydown,
    actor_instance: str,
    actor_names: set[str],
    indent: str,
    *,
    extra_guard: str = "",
) -> list[str]:
    platform = _declaration_map(laydown)[actor_instance]
    weapon = _weapon_for(platform, action)
    target = _effective_target(rule, action)
    condition = _target_condition(target, laydown, actor_names)
    track_list = _observer_track_list(rule, laydown, actor_instance)
    range_m = _range_km(rule, platform) * 1000.0
    count = action.count or 1
    interval = (
        action.interval_sec
        if action.interval_sec is not None
        else (3.0 if rule.macro_key == "detect_jam_fire" else 0.0)
    )
    shots = f"shots_{action_index}"
    next_shot = f"next_shot_{action_index}"
    guard = f" && {extra_guard}" if extra_guard else ""
    body = [
        f"{indent}      if ({shots} < {count} && TIME_NOW >= {next_shot})",
        f"{indent}      {{",
        f'{indent}         WsfWeapon wpn = PLATFORM.Weapon("{weapon}");',
        f"{indent}         if (wpn.IsValid())",
        f"{indent}         {{",
        f"{indent}            wpn.CueToTarget(trk);",
        f"{indent}            if (wpn.Fire(trk))",
        f"{indent}            {{",
        f"{indent}               {shots} = {shots} + 1;",
        f"{indent}               {next_shot} = TIME_NOW + {interval:g};",
        f"{indent}            }}",
        f"{indent}         }}",
        f"{indent}      }}",
    ]
    return [
        f"{indent}if (triggered{guard} && {shots} < {count} && TIME_NOW >= {next_shot})",
        f"{indent}{{",
        *_track_loop_lines(
            condition,
            track_list,
            indent + "   ",
            range_m=range_m,
            body=[indent + "   " + line if line else line for line in body],
        ),
        f"{indent}}}",
    ]


def _maneuver_once_lines(
    rule: BehaviorRule,
    action: ActionSpec,
    laydown: Laydown,
    actor_instance: str,
    actor_names: set[str],
) -> list[str]:
    """机动只随规则触发执行一次；拦截取 MasterTrackList 中首个匹配航迹。"""
    indent = "         "
    if action.op == "share_track":
        return [_comment("share_track：由渲染侧 comm/track_proc 实现航迹共享", indent)]
    if action.op == "maneuver_intercept":
        target = _effective_target(rule, action)
        condition = _target_condition(target, laydown, actor_names)
        track_list = _observer_track_list(rule, laydown, actor_instance)
        return _track_loop_lines(
            condition,
            track_list,
            indent,
            body=[
                f"{indent}      PLATFORM.GoToLocation(trk.Latitude(),trk.Longitude(),trk.Altitude());",
                f"{indent}      break;",
            ],
        )
    return []


def _escort_follow_lines(
    laydown: Laydown, actor_instance: str, indent: str
) -> list[str]:
    """触发后每周期重取长机位置，避免一次性目标点让僚机掉队。"""
    leader = _leader_instance(actor_instance, laydown)
    if leader == actor_instance:
        raise ValueError(f"{actor_instance} 是 leader，不能执行 maneuver_escort")
    return [
        _comment("maneuver_escort：每周期跟随长机当前位置", indent),
        f"{indent}if (triggered)",
        f"{indent}{{",
        f'{indent}   WsfPlatform leader = WsfSimulation.FindPlatform("{leader}");',
        f"{indent}   if (leader.IsValid())",
        f"{indent}   {{",
        f"{indent}      PLATFORM.GoToLocation(leader.Latitude()+0.01, leader.Longitude(), leader.Altitude());",
        f"{indent}   }}",
        f"{indent}}}",
    ]


def _escort_guard_lines(
    vip_instance: str, indent: str
) -> list[str]:
    """每 5 秒伴随受护 VIP 阵位，发现 80 km 内敌机威胁时主动前出迎击。"""
    return [
        _comment(f"escort_guard：伴随护航 {vip_instance} 并迎击周边威胁", indent),
        f"{indent}if (!escort_init)",
        f"{indent}{{",
        f'{indent}   WsfPlatform vip = WsfSimulation.FindPlatform("{vip_instance}");',
        f"{indent}   if (vip.IsValid())",
        f"{indent}   {{",
        f"{indent}      escort_dlat = PLATFORM.Latitude() - vip.Latitude();",
        f"{indent}      escort_dlon = PLATFORM.Longitude() - vip.Longitude();",
        f"{indent}      escort_init = true;",
        f"{indent}   }}",
        f"{indent}}}",
        f"{indent}if (escort_init && TIME_NOW >= next_escort_cmd)",
        f"{indent}{{",
        f"{indent}   next_escort_cmd = TIME_NOW + 5.0;",
        f'{indent}   WsfPlatform vip = WsfSimulation.FindPlatform("{vip_instance}");',
        f"{indent}   if (vip.IsValid())",
        f"{indent}   {{",
        f"{indent}      double best_dist = 80000.0;",
        f"{indent}      double goal_lat = vip.Latitude() + escort_dlat;",
        f"{indent}      double goal_lon = vip.Longitude() + escort_dlon;",
        f"{indent}      double goal_alt = PLATFORM.Altitude();",
        f"{indent}      int track_count = PLATFORM.MasterTrackList().TrackCount();",
        f"{indent}      for (int i = 0; i < track_count; i = i + 1)",
        f"{indent}      {{",
        f"{indent}         WsfTrack trk = PLATFORM.MasterTrackList().TrackEntry(i);",
        f'{indent}         if (trk.IsValid() && trk.SideValid() && trk.Side() != PLATFORM.Side() && trk.TargetType() != "MISSILE")',
        f"{indent}         {{",
        f"{indent}            double d = vip.SlantRangeTo(trk);",
        f"{indent}            if (d < best_dist)",
        f"{indent}            {{",
        f"{indent}               best_dist = d;",
        f"{indent}               goal_lat = trk.Latitude();",
        f"{indent}               goal_lon = trk.Longitude();",
        f"{indent}               goal_alt = trk.Altitude();",
        f"{indent}            }}",
        f"{indent}         }}",
        f"{indent}      }}",
        f"{indent}      PLATFORM.GoToLocation(goal_lat, goal_lon, goal_alt);",
        f"{indent}   }}",
        f"{indent}}}",
    ]


# 与周期接近导引互斥的显式机动/停火动作：已有明确动作时不再追加 GoToLocation
_APPROACH_CONFLICT_OPS = frozenset(
    {
        "maneuver_evade",
        "maneuver_orbit",
        "maneuver_escort",
        "maneuver_intercept",
        "cease_fire",
        "set_altitude_profile",
        "set_speed_profile",
    }
)
_APPROACH_DOMAINS = frozenset({"air"})
# 这些触发类型允许在 `triggered` 置位前执行周期接近导引；其余延迟/条件触发
# （on_time、on_message_received、on_track_lost、on_sensor_on/off、on_interval）
# 必须等待规则真正触发，避免 on_time=120s 在 t=0 提前追击。
_APPROACH_EAGER_TRIGGERS = frozenset({"on_in_range", "on_detect", "on_start"})
APPROACH_INTERVAL_SEC = 5.0


def _actor_peer_ops(actor_instance: str, laydown: Laydown) -> set[str]:
    """汇总同一平台实例在所有规则（含跨规则/宏展开）中的动作类型。"""
    ops: set[str] = set()
    for other in laydown.behaviors:
        try:
            names = _actor_names(other.actor, laydown)
        except ValueError:
            continue
        if actor_instance in names:
            ops.update(action.op for action in _expanded_actions(other))
    return ops


def _is_fixed_patrol_route(platform: PlatformSpec) -> bool:
    """闭环巡逻航路（固定巡逻区）不参与动态接近导引，避免覆盖用户显式巡逻区。"""
    route = platform.route
    if len(route) < 3:
        return False
    first, last = route[0], route[-1]
    return abs(first.lat - last.lat) < 1e-6 and abs(first.lon - last.lon) < 1e-6


def _approach_lines(
    rule: BehaviorRule,
    action: ActionSpec,
    action_index: int,
    laydown: Laydown,
    actor_instance: str,
    actor_names: set[str],
    indent: str,
) -> list[str]:
    """探测到指定目标且仍在射程外时周期朝目标导引接近。

    仅对可机动空中攻击平台生成；不触发开火（仍由原有 trigger/hold_fire
    与射程门限控制），目标进入射程后本分支自然不再改写航路；设定弹数打完后
    停止追击；只有带有效定位的航迹才参与导引。
    """
    platform = _declaration_map(laydown)[actor_instance]
    target = _effective_target(rule, action)
    condition = _target_condition(target, laydown, actor_names)
    track_list = _observer_track_list(rule, laydown, actor_instance)
    range_m = _range_km(rule, platform) * 1000.0
    next_field = f"next_approach_{action_index}"
    count = action.count or 1
    shots = f"shots_{action_index}"
    trigger_gate = (
        "" if rule.trigger.type in _APPROACH_EAGER_TRIGGERS else "triggered && "
    )
    return [
        _comment("engage_target：探测到目标且在射程外时周期导引接近", indent),
        f"{indent}if ({trigger_gate}{shots} < {count} && TIME_NOW >= {next_field})",
        f"{indent}{{",
        f"{indent}   {next_field} = TIME_NOW + {APPROACH_INTERVAL_SEC:g};",
        f"{indent}   int approach_count_{action_index} = {track_list}.TrackCount();",
        f"{indent}   for (int approach_idx_{action_index} = 0; "
        f"approach_idx_{action_index} < approach_count_{action_index}; "
        f"approach_idx_{action_index} = approach_idx_{action_index} + 1)",
        f"{indent}   {{",
        f"{indent}      WsfTrack trk = {track_list}.TrackEntry(approach_idx_{action_index});",
        f"{indent}      string target_name = trk.TargetName();",
        f"{indent}      string target_type = trk.TargetType();",
        f"{indent}      if (trk.IsValid() && trk.LocationValid())",
        f"{indent}      {{",
        f"{indent}         if (({condition}) && PLATFORM.SlantRangeTo(trk) > {range_m:g})",
        f"{indent}         {{",
        f"{indent}            PLATFORM.GoToLocation(trk.Latitude(), trk.Longitude(), PLATFORM.Altitude());",
        f"{indent}            break;",
        f"{indent}         }}",
        f"{indent}      }}",
        f"{indent}   }}",
        f"{indent}}}",
    ]


def _rule_block(
    rule: BehaviorRule,
    actor_instance: str,
    laydown: Laydown,
    initial_radar_off: bool,
) -> str:
    actor_names = {actor_instance}
    actor_decl = _declaration_map(laydown)[actor_instance]
    actions = _expanded_actions(rule)
    engage_actions = [
        (index, action)
        for index, action in enumerate(actions)
        if action.op == "engage_target"
    ]
    jam_actions = [(index, action) for index, action in enumerate(actions) if action.op == "jam_on"]
    escort_actions = [action for action in actions if action.op == "maneuver_escort"]
    orbit_actions = [action for action in actions if action.op == "maneuver_orbit"]
    has_cease_fire = any(action.op == "cease_fire" for action in actions)
    # 跨规则汇总同一实例的冲突动作；平台级高度剖面非空时也不做周期接近导引
    peer_ops = _actor_peer_ops(actor_instance, laydown)
    approach_actions: list[tuple[int, ActionSpec]] = []
    if (
        actor_decl.domain in _APPROACH_DOMAINS
        and not (peer_ops & _APPROACH_CONFLICT_OPS)
        and not actor_decl.altitude_profile
        and not _is_fixed_patrol_route(actor_decl)
    ):
        approach_actions = list(engage_actions)
    once_lines: list[str] = []
    skipped_initial_off = False
    indent_once = "            " if rule.trigger.type != "on_start" else "         "
    for action in actions:
        if action.op == "set_altitude_profile":
            if rule.macro_key is None and rule.trigger.type != "on_start":
                alt_m = _altitude_m_for_action(action)
                once_lines.extend(
                    [
                        f"{indent_once}PLATFORM.GoToAltitude({alt_m:g});",
                        f'{indent_once}writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=set_altitude_profile");',
                    ]
                )
            else:
                once_lines.append(
                    _comment("set_altitude_profile 由 PlatformSpec.altitude_profile 处理", indent_once)
                )
        elif action.op == "hold_fire":
            once_lines.append(
                _comment("hold_fire：默认 shooter 已关闭，发射等待本规则触发", indent_once)
            )
        elif action.op in {"share_track", "maneuver_intercept"}:
            once_lines.extend(
                _maneuver_once_lines(
                    rule, action, laydown, actor_instance, actor_names
                )
            )
        elif action.op == "send_message":
            once_lines.extend(
                _send_message_lines(action, laydown, actor_instance, indent_once)
            )
        elif action.op == "assign_task":
            if action.target is not None:
                once_lines.extend(
                    _send_message_lines(
                        ActionSpec(
                            op="send_message",
                            target=action.target,
                            message_type=action.message_type or "TASK_ASSIGN",
                        ),
                        laydown,
                        actor_instance,
                        indent_once,
                    )
                )
            once_lines.append(
                f'{indent_once}writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=assign_task");'
            )
        elif action.op == "jam_on":
            if rule.macro_key == "detect_jam_fire":
                freq_hz = (
                    action.frequency_mhz or laydown.radar_frequency_mhz or 9000.0
                ) * 1_000_000.0
                bw_hz = (action.bandwidth_mhz or 10.0) * 1_000_000.0
                weapon_name = action.weapon or "jammer"
                once_lines.extend(
                    [
                        f'{indent_once}WsfWeapon jam = PLATFORM.Weapon("{weapon_name}");',
                        f"{indent_once}if (!jamming_started && jam.IsValid())",
                        f"{indent_once}{{",
                        f'{indent_once}   jam.StartJamming({freq_hz:.1f}, {bw_hz:.1f}, "noise_jamming");',
                        f"{indent_once}   jamming_started = true;",
                        f"{indent_once}   jam_time = TIME_NOW;",
                        f"{indent_once}}}",
                    ]
                )
            elif rule.macro_key is None:
                freq_hz = (
                    action.frequency_mhz or laydown.radar_frequency_mhz or 9000.0
                ) * 1_000_000.0
                bw_hz = (action.bandwidth_mhz or 10.0) * 1_000_000.0
                weapon_name = action.weapon or "jammer"
                once_lines.extend(
                    [
                        f'{indent_once}WsfWeapon jam = PLATFORM.Weapon("{weapon_name}");',
                        f"{indent_once}if (jam.IsValid())",
                        f"{indent_once}{{",
                        f'{indent_once}   jam.StartJamming({freq_hz:.1f}, {bw_hz:.1f}, "noise_jamming");',
                        f'{indent_once}   writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=jam_on");',
                        f"{indent_once}}}",
                    ]
                )
        elif action.op == "jam_off":
            freq_hz = (
                action.frequency_mhz or laydown.radar_frequency_mhz or 9000.0
            ) * 1_000_000.0
            bw_hz = (action.bandwidth_mhz or 10.0) * 1_000_000.0
            weapon_name = action.weapon or "jammer"
            once_lines.extend(
                [
                    f'{indent_once}WsfWeapon jam_off_wpn = PLATFORM.Weapon("{weapon_name}");',
                    f"{indent_once}if (jam_off_wpn.IsValid())",
                    f"{indent_once}{{",
                    f"{indent_once}   jam_off_wpn.StopJamming({freq_hz:.1f}, {bw_hz:.1f});",
                    f"{indent_once}   jam_off_wpn.TurnOff();",
                    f'{indent_once}   writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=jam_off");',
                    f"{indent_once}}}",
                ]
            )
        elif action.op == "cease_fire":
            once_lines.append(f"{indent_once}fire_inhibited = true;")
            actor_weapons = [item for item in FIRE_EQUIPMENT if item in actor_decl.equipment]
            for w_idx, weapon_name in enumerate(actor_weapons):
                once_lines.extend(
                    [
                        f'{indent_once}WsfWeapon cf_wpn_{w_idx} = PLATFORM.Weapon("{weapon_name}");',
                        f"{indent_once}if (cf_wpn_{w_idx}.IsValid())",
                        f"{indent_once}{{",
                        f"{indent_once}   cf_wpn_{w_idx}.CeaseFire();",
                        f"{indent_once}   cf_wpn_{w_idx}.TurnOff();",
                        f"{indent_once}}}",
                    ]
                )
            once_lines.extend(
                [
                    f'{indent_once}if (PLATFORM.Processor("shooter").IsValid())',
                    f"{indent_once}{{",
                    f'{indent_once}   PLATFORM.Processor("shooter").TurnOff();',
                    f"{indent_once}}}",
                    f'{indent_once}writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=cease_fire");',
                ]
            )
        elif action.op == "maneuver_evade":
            once_lines.append(f"{indent_once}PLATFORM.TurnToRelativeHeading(135.0);")
            if action.speed_mps is not None:
                once_lines.append(f"{indent_once}PLATFORM.GoToSpeed({action.speed_mps:g});")
            if action.altitude_m is not None:
                once_lines.append(f"{indent_once}PLATFORM.GoToAltitude({action.altitude_m:g});")
            once_lines.append(
                f'{indent_once}writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=maneuver_evade");'
            )
        elif action.op == "set_speed_profile":
            speed_mps = _speed_mps_for_action(action)
            once_lines.extend(
                [
                    f"{indent_once}PLATFORM.GoToSpeed({speed_mps:g});",
                    f'{indent_once}writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=set_speed_profile speed={speed_mps:g}");',
                ]
            )
        elif action.op == "maneuver_orbit":
            if action.speed_mps is not None:
                once_lines.append(f"{indent_once}PLATFORM.GoToSpeed({action.speed_mps:g});")
            if action.altitude_m is not None:
                once_lines.append(f"{indent_once}PLATFORM.GoToAltitude({action.altitude_m:g});")
            once_lines.append(
                f'{indent_once}writeln("ATOMIC_ACTION ", TIME_NOW, " actor=", PLATFORM.Name(), " rule={rule.id} op=maneuver_orbit");'
            )
        elif action.op in {"sensor_off", "sensor_on"}:
            sensor = action.sensor or "radar"
            if (
                not skipped_initial_off
                and initial_radar_off
                and action.op == "sensor_off"
                and sensor == "radar"
            ):
                # 传感器初态 off 由渲染器写入；避免 EMCON 触发时先关再开。
                once_lines.append(
                    _comment("radar 初态 off 由传感器块处理", indent_once)
                )
                skipped_initial_off = True
            else:
                once_lines.extend(_sensor_lines(action, indent_once))
                skipped_initial_off = True

    if jam_actions and rule.macro_key == "dynamic_sead_jamming":
        variables = ["         bool jamming_started = false;"]
    elif rule.macro_key == "detect_jam_fire":
        variables = [
            "         bool triggered = false;",
            "         bool jamming_started = false;",
            "         double jam_time = -1.0;",
        ]
    elif rule.macro_key == "escort_guard":
        variables = [
            "         bool triggered = false;",
            "         bool escort_init = false;",
            "         double escort_dlat = 0.0;",
            "         double escort_dlon = 0.0;",
            "         double next_escort_cmd = 0.0;",
        ]
    elif rule.trigger.type == "on_interval":
        interval = rule.trigger.interval_sec or 30.0
        variables = [
            f"         double next_report = {interval:g};",
            "         bool triggered = false;",
        ]
    else:
        variables = ["         bool triggered = false;"]
    if rule.trigger.type == "on_message_received":
        variables.append("         bool msg_received = false;")
    if rule.trigger.type == "on_track_lost":
        variables.append("         bool had_track = false;")
    if has_cease_fire:
        variables.append("         bool fire_inhibited = false;")
    if orbit_actions:
        variables.append("         double next_orbit_turn = 0.0;")
    for index, action in engage_actions:
        variables.extend(
            [
                f"         int shots_{index} = 0;",
                f"         double next_shot_{index} = 0.0;",
            ]
        )
    for index, _action in approach_actions:
        variables.append(f"         double next_approach_{index} = 0.0;")
    lines = [
        f"edit platform {actor_instance}",
        f"   add processor tactic_{rule.id} WSF_SCRIPT_PROCESSOR",
    ]
    if "hold_fire" in rule.initial_state:
        lines.append(_comment("initial_state: hold_fire", "      "))
    if "emcon_radar_off" in rule.initial_state:
        lines.append(_comment("initial_state: emcon_radar_off", "      "))
    if rule.resolution == "approximated" and rule.approximation_note:
        lines.append(_comment(f"approximation: {rule.approximation_note}", "      "))
    lines.extend(
        [
            "      script_variables",
            *variables,
            "      end_script_variables",
            "      update_interval 1 sec",
            _comment(f"trigger: {rule.trigger.type}", "      "),
        ]
    )
    if rule.trigger.type == "on_message_received":
        lines.extend(
            [
                "      on_message",
                "         default",
                "            script",
                "               msg_received = true;",
                "            end_script",
                "      end_on_message",
            ]
        )
    lines.append("      on_update")
    if jam_actions and rule.macro_key == "dynamic_sead_jamming":
        for _, action in jam_actions:
            lines.extend(
                _jam_on_lines(
                    rule,
                    action,
                    laydown,
                    actor_instance,
                    "         ",
                )
            )
    else:
        lines.extend(
            _trigger_lines(
                rule,
                laydown,
                actor_instance,
                actor_names,
                once_lines,
                "         ",
            )
        )
        for action in escort_actions:
            if action.protect is not None:
                vip_names = _resolve_selector(
                    action.protect, laydown, actor_names=actor_names
                )
                lines.extend(_escort_guard_lines(vip_names[0], "         "))
            else:
                lines.extend(_escort_follow_lines(laydown, actor_instance, "         "))
        for action in orbit_actions:
            orbit_interval = action.interval_sec or 20.0
            lines.extend(
                [
                    "         if (triggered && TIME_NOW >= next_orbit_turn)",
                    "         {",
                    f"            next_orbit_turn = TIME_NOW + {orbit_interval:g};",
                    "            PLATFORM.TurnToRelativeHeading(90.0);",
                    "         }",
                ]
            )
        for index, action in approach_actions:
            lines.extend(
                _approach_lines(
                    rule,
                    action,
                    index,
                    laydown,
                    actor_instance,
                    actor_names,
                    "         ",
                )
            )
    guards: list[str] = []
    if rule.macro_key == "detect_jam_fire":
        guards.append("jamming_started && TIME_NOW >= jam_time + 2.0")
    if has_cease_fire:
        guards.append("!fire_inhibited")
    extra_guard = " && ".join(guards)
    for index, action in engage_actions:
        lines.extend(
            _engage_lines(
                rule,
                action,
                index,
                laydown,
                actor_instance,
                actor_names,
                "         ",
                extra_guard=extra_guard,
            )
        )
    lines.extend(
        [
            "      end_on_update",
            "   end_processor",
            "end_platform",
        ]
    )
    return "\n".join(lines)


def _message_link_block(rule: BehaviorRule, actor_instance: str) -> str:
    return "\n".join(
        [
            f"edit platform {actor_instance}",
            "   edit comm datalink",
            f"      internal_link tactic_{rule.id}",
            "   end_comm",
            "end_platform",
        ]
    )


def _leader_radar_block(rule: BehaviorRule, leader: str) -> str:
    return "\n".join(
        [
            f"edit platform {leader}",
            f"   add processor tactic_{rule.id}_leader_radar WSF_SCRIPT_PROCESSOR",
            "      script_variables",
            "         bool radar_enabled = false;",
            "      end_script_variables",
            "      update_interval 1 sec",
            "      on_update",
            "         if (!radar_enabled)",
            "         {",
            '            if (PLATFORM.Sensor("radar").IsValid())',
            "            {",
            '               PLATFORM.Sensor("radar").TurnOn();',
            "            }",
            "            radar_enabled = true;",
            "         }",
            "      end_on_update",
            "   end_processor",
            "end_platform",
        ]
    )


def _telemetry_block(rule: BehaviorRule, platform_instance: str) -> str:
    lines = [
        f"edit platform {platform_instance}",
        f"   add processor tactic_telemetry_{rule.id} WSF_SCRIPT_PROCESSOR",
        "      update_interval 2 sec",
        "      on_update",
        '         writeln("AIR_TELEM ", TIME_NOW,',
        f'                 " name={platform_instance}",',
        '                 " lat=", PLATFORM.Latitude(),',
        '                 " lon=", PLATFORM.Longitude(),',
        '                 " alt=", PLATFORM.Altitude(),',
        '                 " speed=", PLATFORM.Speed(),',
        '                 " heading=", PLATFORM.Heading());',
        "      end_on_update",
        "   end_processor",
        "end_platform",
    ]
    return "\n".join(lines)


def _telemetry_instances(rule: BehaviorRule, laydown: Laydown) -> list[str]:
    actors = _actor_names(rule.actor, laydown)
    instances = list(actors)
    for actor in actors:
        try:
            leader = _leader_instance(actor, laydown)
        except ValueError:
            continue
        if leader not in instances:
            instances.append(leader)
    actor_set = set(actors)
    for action in _expanded_actions(rule):
        if action.protect is None:
            continue
        try:
            for vip in _resolve_selector(action.protect, laydown, actor_names=actor_set):
                if vip not in instances:
                    instances.append(vip)
        except ValueError:
            continue
    return instances


def _rule_problems(rule: BehaviorRule, laydown: Laydown) -> list[str]:
    problems: list[str] = []
    prefix = f"behavior {rule.id!r}"
    if not _RULE_ID_RE.fullmatch(rule.id):
        problems.append(f"{prefix}: id 只能含字母、数字、下划线")
    try:
        actor_names = _actor_names(rule.actor, laydown)
    except ValueError as exc:
        return [f"{prefix}: {exc}"]
    actor_set = set(actor_names)
    wingman_problem = _wingman_actor_problem(rule, laydown, actor_names)
    if wingman_problem is not None:
        problems.append(f"{prefix}: {wingman_problem}")
    if rule.trigger.type not in SUPPORTED_TRIGGERS:
        problems.append(
            f"{prefix}: unsupported trigger {rule.trigger.type!r}；当前只支持 "
            + "/".join(sorted(SUPPORTED_TRIGGERS))
        )
    if rule.trigger.type == "on_time" and rule.trigger.time_sec is None:
        problems.append(f"{prefix}: on_time 缺少 time_sec")
    if rule.trigger.type == "on_interval" and rule.trigger.interval_sec is None:
        problems.append(f"{prefix}: on_interval 缺少 interval_sec")
    if rule.trigger.type == "on_message_received":
        for platform in _actor_declarations(rule, laydown):
            if "comm" not in platform.equipment and not platform.commander:
                problems.append(f"{prefix}: {platform.name} 缺少 on_message_received 所需 comm")
    if rule.trigger.observer is not None:
        try:
            _validate_selector(
                rule.trigger.observer,
                laydown,
                actor_names=actor_set,
                allow_dynamic=False,
            )
            for actor_instance in actor_names:
                _observer_track_list(rule, laydown, actor_instance)
        except ValueError as exc:
            problems.append(f"{prefix}: observer {exc}")
    if rule.trigger.target is not None:
        try:
            _validate_selector(rule.trigger.target, laydown, actor_names=actor_set)
        except ValueError as exc:
            problems.append(f"{prefix}: trigger target {exc}")

    if rule.macro_key is not None:
        macro = next((item for item in TACTIC_MACROS if item.key == rule.macro_key), None)
        if macro is None:
            problems.append(f"{prefix}: unknown macro {rule.macro_key!r}")
        elif macro.tier > 2 and macro.key not in {"dynamic_sead_jamming", "cooperative_engagement"}:
            problems.append(
                f"{prefix}: unsupported macro tier {macro.tier}；当前只额外准入 "
                "dynamic_sead_jamming/cooperative_engagement"
            )
        elif macro.grounding_level == "unsupported":
            problems.append(f"{prefix}: unsupported macro grounding level")
        else:
            for platform in _actor_declarations(rule, laydown):
                missing = [
                    item for item in macro.requires_equipment if item not in platform.equipment
                ]
                if missing:
                    problems.append(
                        f"{prefix}: {platform.name} 缺少宏前置装备 {','.join(missing)}"
                    )
                if macro.requires_comm and "comm" not in platform.equipment and "comm" not in missing:
                    problems.append(f"{prefix}: {platform.name} 缺少 requires_comm 所需 comm")

    if rule.macro_key == "cooperative_engagement":
        if rule.trigger.type != "on_in_range" or rule.trigger.observer is None:
            problems.append(f"{prefix}: A射B导必须使用 on_in_range 和唯一 observer")
        else:
            try:
                actor = actor_names[0] if len(actor_names) == 1 else ""
                observers = _resolve_selector(
                    rule.trigger.observer, laydown, actor_names=actor_set
                )
                if not actor or len(observers) != 1 or actor == observers[0]:
                    raise ValueError("需要唯一且不同的 shooter/tracker")
                shooter = _declaration_map(laydown)[actor]
                tracker = _declaration_map(laydown)[observers[0]]
                if shooter.side != tracker.side or shooter.domain not in {"air", "surface"} or tracker.domain != "air":
                    raise ValueError("shooter 必须为同阵营空中/水面平台，tracker 必须为空中平台")
                coop_weapon = "sam" if shooter.domain == "surface" and "sam" in shooter.equipment else "aam"
                _weapon_for(shooter, ActionSpec(op="engage_target", weapon=coop_weapon))
            except ValueError as exc:
                problems.append(f"{prefix}: cooperative_engagement {exc}")
        if rule.resolution != "exact":
            problems.append(f"{prefix}: cooperative_engagement 必须标为 exact")

    actions = _expanded_actions(rule)
    if not actions:
        problems.append(f"{prefix}: 没有可编译动作")
    jam_actions = [action for action in actions if action.op == "jam_on"]
    if jam_actions:
        if rule.macro_key is not None and rule.macro_key not in {
            "dynamic_sead_jamming",
            "detect_jam_fire",
        }:
            problems.append(
                f"{prefix}: jam_on 只允许用于 dynamic_sead_jamming 或 detect_jam_fire"
            )
        if rule.macro_key == "dynamic_sead_jamming":
            if rule.trigger.type != "on_detect":
                problems.append(f"{prefix}: dynamic_sead_jamming 必须使用 on_detect 触发")
            if rule.resolution != "exact":
                problems.append(f"{prefix}: dynamic_sead_jamming 必须标为 exact")
            if len(actions) != 1 or len(jam_actions) != 1:
                problems.append(f"{prefix}: dynamic_sead_jamming 当前只编译单个 jam_on 动作")
        elif rule.macro_key == "detect_jam_fire":
            if rule.trigger.type != "on_detect":
                problems.append(f"{prefix}: detect_jam_fire 必须使用 on_detect 触发")
            if rule.resolution != "exact":
                problems.append(f"{prefix}: detect_jam_fire 必须标为 exact")
            if not any(action.op == "engage_target" for action in actions):
                problems.append(f"{prefix}: detect_jam_fire 必须包含 engage_target 动作")
    # 同一触发下先开后关（或先关后开）只会自相抵消：编译器按固定顺序执行
    # once_lines，jam_on+jam_off 同规则永远等不到干扰事件，纯属浪费一轮真引擎。
    action_ops = [action.op for action in actions]
    if "jam_on" in action_ops and "jam_off" in action_ops:
        problems.append(f"{prefix}: jam_on 与 jam_off 不能在同一触发下同时执行")
    if rule.macro_key is None:
        # sensor_on+sensor_off 同理；emcon_ingress 宏的 off/on 配对由初态关断逻辑
        # 专门处理（off 是初态标记、触发时 on），不在此拦截。
        toggled: dict[str, set[str]] = {}
        for action in actions:
            if action.op in {"sensor_on", "sensor_off"}:
                toggled.setdefault(action.sensor or "radar", set()).add(action.op)
        for sensor_name, ops in toggled.items():
            if ops == {"sensor_on", "sensor_off"}:
                problems.append(
                    f"{prefix}: {sensor_name} 的 sensor_on 与 sensor_off 不能在同一触发下同时执行"
                )
    for action in actions:
        if action.op not in SUPPORTED_ACTIONS:
            problems.append(
                f"{prefix}: unsupported action {action.op!r}"
            )
            continue
        if action.op == "send_message":
            if action.target is None:
                problems.append(f"{prefix}: send_message 缺少接收方 target")
            else:
                try:
                    _validate_selector(
                        action.target, laydown, actor_names=actor_set, allow_dynamic=False
                    )
                    recipients = [
                        name
                        for name in _resolve_selector(
                            action.target, laydown, actor_names=actor_set
                        )
                        if name not in actor_set
                    ]
                    if not recipients:
                        problems.append(
                            f"{prefix}: send_message 接收方必须包含至少一个非自身实例"
                        )
                    for platform in _actor_declarations(rule, laydown):
                        if "comm" not in platform.equipment:
                            problems.append(
                                f"{prefix}: {platform.name} 缺少 send_message 所需 comm"
                            )
                    for recipient in _selector_declarations(
                        action.target, laydown, actor_names=actor_set
                    ):
                        if "comm" not in recipient.equipment:
                            problems.append(
                                f"{prefix}: 接收方 {recipient.name} 缺少 send_message 所需 comm"
                            )
                except ValueError as exc:
                    problems.append(f"{prefix}: send_message {exc}")
            continue
        if action.op == "assign_task":
            if action.target is not None:
                try:
                    _validate_selector(
                        action.target, laydown, actor_names=actor_set, allow_dynamic=False
                    )
                    for platform in _actor_declarations(rule, laydown):
                        if "comm" not in platform.equipment and not platform.commander:
                            problems.append(
                                f"{prefix}: {platform.name} 缺少 assign_task 所需 comm"
                            )
                    for recipient in _selector_declarations(
                        action.target, laydown, actor_names=actor_set
                    ):
                        if "comm" not in recipient.equipment and not recipient.commander:
                            problems.append(
                                f"{prefix}: 接收方 {recipient.name} 缺少 assign_task 所需 comm"
                            )
                except ValueError as exc:
                    problems.append(f"{prefix}: assign_task {exc}")
            continue
        if action.op in {"sensor_off", "sensor_on"}:
            sensor = action.sensor or "radar"
            for platform in _actor_declarations(rule, laydown):
                if sensor not in platform.equipment:
                    problems.append(
                        f"{prefix}: {platform.name} 未配置 sensor {sensor}"
                    )
        if action.op == "set_altitude_profile":
            try:
                _profile_for_action(action)
            except ValueError as exc:
                problems.append(f"{prefix}: {exc}")
        if action.op in {"jam_on", "jam_off"}:
            weapon = action.weapon or "jammer"
            if weapon != "jammer":
                problems.append(f"{prefix}: {action.op} 只支持 weapon=jammer")
            for platform in _actor_declarations(rule, laydown):
                if weapon not in platform.equipment:
                    problems.append(f"{prefix}: {platform.name} 未配置 {weapon}")
        if action.op == "cease_fire":
            for platform in _actor_declarations(rule, laydown):
                if not any(item in platform.equipment for item in FIRE_EQUIPMENT):
                    problems.append(f"{prefix}: {platform.name} 未配置任何火力武器")
        if action.op == "engage_target":
            try:
                _effective_target(rule, action)
                _validate_selector(
                    _effective_target(rule, action), laydown, actor_names=actor_set
                )
                for platform in _actor_declarations(rule, laydown):
                    _weapon_for(platform, action)
            except ValueError as exc:
                problems.append(f"{prefix}: engage_target {exc}")
        if action.op == "maneuver_intercept":
            try:
                _validate_selector(
                    _effective_target(rule, action), laydown, actor_names=actor_set
                )
            except ValueError as exc:
                problems.append(f"{prefix}: maneuver_intercept {exc}")
        if action.op == "maneuver_escort":
            if action.protect is not None:
                try:
                    targets = _resolve_selector(
                        action.protect, laydown, actor_names=actor_set
                    )
                    if not targets or any(target in actor_set for target in targets):
                        raise ValueError("protect 必须指向非自身实例")
                    actor_sides = {
                        platform.side for platform in _actor_declarations(rule, laydown)
                    }
                    target_sides = {
                        platform.side
                        for platform in _selector_declarations(
                            action.protect, laydown, actor_names=actor_set
                        )
                    }
                    if actor_sides != target_sides:
                        raise ValueError("protect 必须与护航机同阵营")
                except ValueError as exc:
                    problems.append(f"{prefix}: maneuver_escort {exc}")
            else:
                for actor_instance in actor_names:
                    try:
                        leader = _leader_instance(actor_instance, laydown)
                        if leader == actor_instance:
                            raise ValueError(
                                f"{actor_instance} 是 leader，不能执行 maneuver_escort"
                            )
                    except ValueError as exc:
                        problems.append(f"{prefix}: maneuver_escort {exc}")
        if action.target is not None:
            try:
                _validate_selector(action.target, laydown, actor_names=actor_set)
            except ValueError as exc:
                problems.append(f"{prefix}: action target {exc}")
        if action.protect is not None:
            try:
                _validate_selector(
                    action.protect,
                    laydown,
                    actor_names=actor_set,
                    allow_dynamic=False,
                )
            except ValueError as exc:
                problems.append(f"{prefix}: protect {exc}")
    return problems


def _cooperative_pair(rule: BehaviorRule, laydown: Laydown) -> tuple[str, str]:
    actors = _actor_names(rule.actor, laydown)
    if rule.trigger.observer is None or len(actors) != 1:
        raise ValueError("A射B导需要唯一 shooter 与 observer")
    observers = _resolve_selector(rule.trigger.observer, laydown, actor_names=set(actors))
    if len(observers) != 1 or observers[0] == actors[0]:
        raise ValueError("A射B导需要唯一且不同的 shooter/tracker")
    return actors[0], observers[0]


def _cooperative_blocks(rule: BehaviorRule, laydown: Laydown) -> list[str]:
    shooter, tracker = _cooperative_pair(rule, laydown)
    shooter_decl = _declaration_map(laydown)[shooter]
    coop_weapon = (
        "sam"
        if shooter_decl.domain == "surface" and "sam" in shooter_decl.equipment
        else "aam"
    )
    target = _effective_target(rule, rule.actions[-1])
    condition = _target_condition(target, laydown, {shooter})
    range_m = _range_km(rule, shooter_decl) * 1000.0
    shooter_block = "\n".join(
        [
            f"edit platform {shooter}",
            f"   add processor tactic_{rule.id} WSF_SCRIPT_PROCESSOR",
            "      script_variables",
            "         bool fired = false;",
            "      end_script_variables",
            "      update_interval 0.5 sec",
            "      on_update",
            "         if (!fired)",
            "         {",
            f'            WsfLocalTrackList tracks = WsfSimulation.FindPlatform("{tracker}").MasterTrackList();',
            "            int count = tracks.Count();",
            "            for (int i = 0; i < count; i = i + 1)",
            "            {",
            "               WsfTrack trk = tracks.Entry(i);",
            '               string target_name = trk.TargetName();',
            '               string target_type = trk.TargetType();',
            f"               if (({condition}) && PLATFORM.SlantRangeTo(trk) <= {range_m:g})",
            "               {",
            f'                  WsfWeapon wpn = PLATFORM.Weapon("{coop_weapon}");',
            "                  if (wpn.IsValid())",
            "                  {",
            "                     wpn.CueToTarget(trk);",
            "                     if (wpn.Fire(trk))",
            "                     {",
            "                        fired = true;",
            f'                        writeln("COOP_FIRE ", TIME_NOW, " shooter={shooter}", " tracker={tracker}", " target=", target_name);',
            "                        break;",
            "                     }",
            "                  }",
            "               }",
            "            }",
            "         }",
            "      end_on_update",
            "   end_processor",
            "end_platform",
        ]
    )
    tracker_block = "\n".join(
        [
            f"edit platform {tracker}",
            "   add comm coop_wpn COOP_COMM",
            "   end_comm",
            f"   add processor tactic_{rule.id}_uplink WSF_UPLINK_PROCESSOR",
            "      update_interval 0.5 sec",
            "      script_variables",
            "         WsfUplinkProcessor uplinkProc = (WsfUplinkProcessor)PROCESSOR;",
            "      end_script_variables",
            "      on_update",
            "         for (int i = 0; i < WsfSimulation.PlatformCount(); i = i + 1)",
            "         {",
            "            WsfPlatform weapon = WsfSimulation.PlatformEntry(i);",
            '            if (weapon.IsValid() && weapon.Type() == "COOP_MISSILE" && weapon.Side() == PLATFORM.Side() && !uplinkProc.IsUplinkingTo(weapon))',
            "            {",
            "               WsfLocalTrackList tracks = PLATFORM.MasterTrackList();",
            "               for (int j = 0; j < tracks.Count(); j = j + 1)",
            "               {",
            "                  WsfLocalTrack trk = tracks.Entry(j);",
            '                  string target_name = trk.TargetName();',
            '                  string target_type = trk.TargetType();',
            f"                  if (({condition}) && target_type != \"MISSILE\")",
            "                  {",
            "                     bool ok = uplinkProc.StartUplinking(weapon, trk);",
            f'                     writeln("COOP_UPLINK_START ", TIME_NOW, " tracker={tracker}", " missile=", weapon.Name(), " target=", target_name, " ok=", ok);',
            "                  }",
            "               }",
            "            }",
            "         }",
            "      end_on_update",
            "   end_processor",
            "end_platform",
        ]
    )
    return [shooter_block, tracker_block]


def compile_behaviors(laydown: Laydown) -> CompileResult:
    """把第 1/2 梯队 IR 确定性编译为 ``edit platform`` 片段。"""
    expansions: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_ids: set[str] = set()
    for rule in laydown.behaviors:
        if rule.id in seen_ids:
            errors.append(f"behavior id 重复：{rule.id}")
        seen_ids.add(rule.id)
        if rule.macro_key is not None:
            macro = next((item for item in TACTIC_MACROS if item.key == rule.macro_key), None)
            actions = _expanded_actions(rule)
            expansion = {
                "rule_id": rule.id,
                "macro_key": rule.macro_key,
                "tier": macro.tier if macro is not None else None,
                "actions": [action.op for action in actions],
                "resolution": rule.resolution,
                "approximation_note": rule.approximation_note
                or (macro.approximation_note if macro is not None else None),
            }
            jam_action = next((action for action in actions if action.op == "jam_on"), None)
            if jam_action is not None:
                bandwidth_mhz, bandwidth_source = _jam_bandwidth(jam_action)
                expansion["parameters"] = {
                    "frequency_source": "esm_track",
                    "bandwidth_mhz": bandwidth_mhz,
                    "bandwidth_source": bandwidth_source,
                }
            if rule.macro_key == "cooperative_engagement":
                try:
                    shooter, tracker = _cooperative_pair(rule, laydown)
                    expansion["parameters"] = {
                        "shooter": shooter,
                        "tracker": tracker,
                        "frequency_source": "tracker_radar",
                        "uplink_required": True,
                        "perfect_tracker": False,
                    }
                except ValueError:
                    pass
            expansions.append(expansion)
        errors.extend(_rule_problems(rule, laydown))
    if errors:
        return CompileResult(macro_expansions=expansions, errors=list(dict.fromkeys(errors)))

    blocks: list[str] = []
    edited: list[str] = []
    for rule in laydown.behaviors:
        actions = _expanded_actions(rule)
        if rule.macro_key == "cooperative_engagement":
            blocks.extend(_cooperative_blocks(rule, laydown))
            edited.extend(_cooperative_pair(rule, laydown))
            continue
        if (
            all(action.op == "set_altitude_profile" for action in actions)
            and not (rule.macro_key is None and rule.trigger.type != "on_start")
        ):
            continue
        for actor_instance in _actor_names(rule.actor, laydown):
            try:
                block = _rule_block(
                    rule,
                    actor_instance,
                    laydown,
                    _rule_initially_radar_off(rule, actions),
                )
            except ValueError as exc:
                return CompileResult(
                    macro_expansions=expansions,
                    errors=[*errors, f"behavior {rule.id!r}: {exc}"],
                )
            blocks.append(block)
            if rule.trigger.type == "on_message_received":
                blocks.append(_message_link_block(rule, actor_instance))
            edited.append(actor_instance)
        if rule.macro_key == "wingman_cover":
            for actor_instance in _actor_names(rule.actor, laydown):
                leader = _leader_instance(actor_instance, laydown)
                blocks.append(_leader_radar_block(rule, leader))
                edited.append(leader)
        if any(
            action.op
            in {
                "maneuver_intercept",
                "maneuver_escort",
                "maneuver_evade",
                "set_speed_profile",
                "maneuver_orbit",
            }
            for action in actions
        ):
            for platform_instance in _telemetry_instances(rule, laydown):
                blocks.append(_telemetry_block(rule, platform_instance))
                edited.append(platform_instance)
    return CompileResult(
        fragment="\n\n".join(blocks),
        edited_platforms=list(dict.fromkeys(edited)),
        macro_expansions=expansions,
    )


__all__ = [
    "BehaviorControls",
    "CompileResult",
    "apply_behavior_payload",
    "behavior_controls",
    "compile_behaviors",
    "has_controlled_behavior",
    "parse_atomic_behaviors",
    "parse_behaviors",
]
