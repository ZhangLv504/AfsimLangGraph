"""把契约与运行结果对照成可复现的检查项。"""

import bisect
import math
import re
from collections import Counter

from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.acceptance.spec_utils import _angle_diff, _fire_range_km, _point_distance
from afsim_lg.contract import Expectation, ScenarioContract
from afsim_lg.laydown.layout import offset_point_local
from afsim_lg.laydown.render import instance_names, instances_per_wave

# 数值和单位分开捕获，单位换算在 parse_end_time 里按表处理
END_TIME_RE = re.compile(r"(?mi)^\s*end_time\s+([\d.]+)\s*([A-Za-z]+)")
# 只匹配 platform 实例行（platform <名称> <类型>），不匹配 platform_type 定义
PLATFORM_INSTANCE_RE = re.compile(r"(?mi)^\s*platform\s+[A-Za-z_][A-Za-z0-9_]*")
# 只匹配行首 side 声明，不解析类型定义内部的选择器
SIDE_RE = re.compile(r"(?mi)^\s*side\s+([A-Za-z_]+)")

TIME_FACTORS = {
    "sec": 1, "secs": 1, "s": 1, "second": 1, "seconds": 1,
    "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "h": 3600,
}
EVENT_KEYS = [
    "PLATFORM_ADDED",
    "SENSOR_TRACK_INITIATED",
    "SENSOR_TRACK_DROPPED",
    "SENSOR_TURNED_ON",
    "SENSOR_TURNED_OFF",
    # 检测尝试带距离/信噪比/检测概率，是雷达性能的唯一来源
    "SENSOR_DETECTION_ATTEMPT",
    "WEAPON_FIRED",
    "WEAPON_HIT",
    "WEAPON_MISSED",
    "WEAPON_FIRE_REQUESTED",
    "BM_SENSOR_CUE",
    "BM_SENSOR_DROP_CUE",
    "BM_SENSOR_TRACKING",
    "BM_ASSIGNMENT_CREATION",
    "BM_ASSIGNMENT_STATUS",
    "BM_ASSIGNMENT_CANCEL",
    "BM_CANTCO_ASSIGNMENT",
    "PLATFORM_BROKEN",
    # 干扰与通信事件：覆盖 EW 与 CNI 两个领域
    "JAMMING_ATTEMPT",
    "MESSAGE_TRANSMITTED",
    "MESSAGE_RECEIVED",
]

# 对齐 WSF_WEAPON_FUSE 的 hit_proximity_range 5 m：进入包线即证明制导与引信正确
TERMINAL_MISS_DISTANCE_M = 5.0

# 只有非 land 域需要显式标记；land 是 AFSIM 默认值（文档：spatial_domain 缺省 land）
DOMAIN_HINTS = {
    "air": ("spatial_domain air", "wsf_air_mover", "wsf_p6dof_mover"),
    "surface": ("spatial_domain surface", "wsf_surface_mover"),
    "subsurface": ("spatial_domain subsurface", "wsf_subsurface_mover"),
    "space": (
        "spatial_domain space",
        "wsf_space_mover",
        "wsf_orbital_mover",
        "wsf_norad_space_mover",
    ),
}
# 中文装备描述 → 工程文本里应出现的关键字；词表外的描述不做判断
SENSOR_HINTS = {
    "雷达": ("radar",),
    "红外": ("infrared", "ir_sensor"),
    "光学": ("optical",),
    "声学": ("acoustic",),
    "传感器": ("sensor",),
}
WEAPON_HINTS = {
    "导弹": ("missile", "aam", "agm", "sam", "ssm", "weapon"),
    "火炮": ("gun", "cannon"),
    "炸弹": ("bomb",),
    "鱼雷": ("torpedo",),
    "武器": ("weapon",),
}
# 只看定义行里的类型名，避免平台/实例名（如 RedRadar）冒充装备
SENSOR_DEF_RE = re.compile(
    r"(?mi)^\s*(?:add\s+|edit\s+)?sensor\s+\S+\s+([A-Za-z_][A-Za-z0-9_]*)"
)
WEAPON_DEF_RE = re.compile(
    r"(?mi)^\s*(?:add\s+|edit\s+)?weapon\s+\S+\s+([A-Za-z_][A-Za-z0-9_]*)"
)


def _check(
    name: str,
    ok: bool,
    detail: str,
    *,
    severity: str | None = None,
    code: str | None = None,
) -> dict:
    """构造统一结构的检查项，便于汇总和留痕。

    Args:
        name: 检查项名称。
        ok: 是否通过；`severity="warning"` 时仍为 True，只表达“需要显式告警”。
        detail: 可读的判定说明。
        severity: 可选严重级别；`warning` 表示不阻断通过但必须展示。
        code: 可选稳定问题码，供修复分流与统计使用。
    """
    item = {"name": name, "ok": ok, "detail": detail}
    if severity:
        item["severity"] = severity
    if code:
        item["code"] = code
    return item


def parse_end_time(files_text: str) -> tuple[float, str] | None:
    """从工程文本中读取 end_time 并换算成秒。

    Args:
        files_text: 生成文件的全部文本拼接。

    Returns:
        秒数与原始行；没有 end_time 时返回 None。
    """
    for match in END_TIME_RE.finditer(files_text):
        factor = TIME_FACTORS.get(match.group(2).lower())
        if factor:
            # 取第一处可识别单位的 end_time；多个文件里出现多次时以先出现的为准
            return float(match.group(1)) * factor, match.group(0).strip()
    return None


def _side_of(evt: EvtSummary, name: str) -> str:
    return evt.platform_sides.get(name, "").lower()


def _match_side(evt: EvtSummary, name: str, expected: str | None) -> bool:
    # 严格比较阵营：平台名只做精确匹配，未知阵营不会被视为“任意方”
    return expected is None or _side_of(evt, name) == expected.lower()


def _expectation_count(expectation: Expectation, evt: EvtSummary) -> int:
    kind = expectation.kind
    if kind == "detect":
        rows = evt.detections
        return sum(
            1
            for r in rows
            if _match_side(evt, r["actor"], expectation.actor_side)
            and _match_side(evt, r["target"], expectation.target_side)
        )
    if kind in {"fire", "hit"}:
        rows = evt.fires if kind == "fire" else evt.hits
        return sum(
            1
            for r in rows
            if _match_side(evt, r["actor"], expectation.actor_side)
            and _match_side(evt, r["target"], expectation.target_side)
        )
    if kind == "kill":
        # PLATFORM_BROKEN 没有攻击者；killer 为空时只按受害者阵营匹配
        return sum(
            1
            for r in evt.kills
            if _match_side(evt, r["victim"], expectation.target_side)
            and (not r["killer"] or _match_side(evt, r["killer"], expectation.actor_side))
        )
    if kind == "jam":
        # 一次干扰尝试按“干扰机→被干扰平台”计；不区分是否压制成功
        return sum(
            1
            for r in evt.jammings
            if _match_side(evt, r["jammer"], expectation.actor_side)
            and _match_side(evt, r["victim"], expectation.target_side)
        )
    if kind == "comm":
        # 只算被收到的消息：发出去没人收不算通联成功
        receivers: dict[int, list[str]] = {}
        for r in evt.messages:
            if r["direction"] == "rx":
                receivers.setdefault(r["number"], []).append(r["actor"])
        count = 0
        for r in evt.messages:
            if r["direction"] != "tx" or r["number"] not in receivers:
                continue
            if not _match_side(evt, r["actor"], expectation.actor_side):
                continue
            if expectation.target_side and not any(
                _match_side(evt, name, expectation.target_side)
                for name in receivers[r["number"]]
            ):
                continue
            count += 1
        return count
    return 0


def _flight_times(fires: list[dict], hits: list[dict]) -> list[float]:
    """命中对应的飞行时间：同射手同目标、早于命中的最近一次发射。

    Args:
        fires: WEAPON_FIRED 明细。
        hits: WEAPON_HIT 明细。

    Returns:
        飞行时间列表（秒，两位小数）；找不到配对的命中不计入。
    """
    return [time for _, time in _flight_time_pairs(fires, hits)]


def _flight_time_pairs(fires: list[dict], hits: list[dict]) -> list[tuple[str, float]]:
    pairs: list[tuple[str, float]] = []
    for hit in hits:
        # 优先按交战编号配对：间瞄的发射目标是 <NO-TARGET>，靠目标名对不上
        candidates = [
            fire["time"]
            for fire in fires
            if fire.get("actor") == hit.get("actor")
            and hit.get("engagement") is not None
            and fire.get("engagement") == hit.get("engagement")
            and fire["time"] <= hit["time"]
        ]
        if not candidates:
            candidates = [
                fire["time"]
                for fire in fires
                if fire.get("actor") == hit.get("actor")
                and fire.get("target") == hit.get("target")
                and fire["time"] <= hit["time"]
            ]
        if candidates:
            pairs.append((str(hit.get("actor") or ""), round(hit["time"] - max(candidates), 2)))
    return pairs


def _flight_times_by_actor(fires: list[dict], hits: list[dict]) -> dict[str, list[float]]:
    grouped: dict[str, list[float]] = {}
    for actor, duration in _flight_time_pairs(fires, hits):
        if actor:
            grouped.setdefault(actor, []).append(duration)
    return grouped


def _delivery_ratio(messages: list[dict]) -> float:
    """按消息编号算通信送达率：发出且被收到的比例。"""
    sent = {r["number"] for r in messages if r["direction"] == "tx"}
    if not sent:
        return 0.0
    received = {r["number"] for r in messages if r["direction"] == "rx"}
    return round(len(sent & received) / len(sent), 3)


def _contains_marker(text: str, marker: str) -> bool:
    """按标识符边界匹配关键字，避免 RedRadar 里的 radar 冒充雷达传感器。"""
    pattern = rf"(?<![a-z0-9]){re.escape(marker)}(?![a-z0-9])"
    return re.search(pattern, text) is not None


def _required_equipment(
    descriptions: list[str], hints: dict[str, tuple]
) -> dict[str, tuple]:
    """从中文装备描述中找出需要检查的关键词组。"""
    required: dict[str, tuple] = {}
    for description in descriptions:
        for term, markers in hints.items():
            if term in description:
                required[term] = markers
    return required


# 生成文本中的块边界只按行首命令识别，避免把 platform_type / edit platform
# 当成真实平台实例。行为验收读的是最终产物，不拿 Laydown 里的意图代替事实。
_PLATFORM_BLOCK_RE = re.compile(
    r"(?mis)^[ \t]*platform[ \t]+([A-Za-z_][A-Za-z0-9_]*)"
    r"[ \t]+([A-Za-z_][A-Za-z0-9_]*)[^\n]*\n"
    r"(.*?)^[ \t]*end_platform[ \t]*$"
)
_PLATFORM_TYPE_BLOCK_RE = re.compile(
    r"(?mis)^[ \t]*platform_type[ \t]+([A-Za-z_][A-Za-z0-9_]*)"
    r"[^\n]*\n(.*?)^[ \t]*end_platform_type[ \t]*$"
)
_ALTITUDE_MSL_RE = re.compile(
    r"(?mi)\baltitude[ \t]+(-?[\d.]+)[ \t]+m[ \t]+msl\b"
)
_SENSOR_STATE_RE = re.compile(r"(?mi)^[ \t]*(on|off)[ \t]*$")
_SENSOR_BLOCK_RE = re.compile(
    r"(?mis)^[ \t]*sensor[ \t]+([A-Za-z_][A-Za-z0-9_]*)"
    r"[ \t]+[A-Za-z_][A-Za-z0-9_]*[^\n]*\n"
    r"(.*?)^[ \t]*end_sensor[ \t]*$"
)


def _behavior_field(value, name: str, default=None):
    """兼容未来的 Pydantic BehaviorRule 与当前测试中的字典/简单对象。"""
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _platform_blocks(files_text: str) -> dict[str, tuple[str, str]]:
    """返回真实平台实例名到（类型名，块正文）的映射。"""
    return {
        match.group(1): (match.group(2), match.group(3))
        for match in _PLATFORM_BLOCK_RE.finditer(files_text)
    }


def _selector_names(laydown, selector) -> tuple[set[str], str]:
    """把选择器解析为精确实例名；动态选择器由调用方结合事件解析。"""
    if selector is None:
        return set(), ""
    if isinstance(selector, str):
        names, _ = _selector_names(
            laydown, {"kind": "platform_name", "platform_name": selector}
        )
        return names or {selector}, ""
    kind = str(_behavior_field(selector, "kind", "") or "")
    side = _behavior_field(selector, "side")
    platform_name = _behavior_field(selector, "platform_name") or _behavior_field(
        selector, "name"
    )
    if kind in {"trigger_target", "nearest_hostile"} and not platform_name:
        return set(), kind
    slot = _behavior_field(selector, "slot")
    names: set[str] = set()
    for platform in _behavior_field(laydown, "platforms", []) or []:
        if side and str(_behavior_field(platform, "side", "")).lower() != str(side).lower():
            continue
        instances = instance_names(platform)
        declared = _behavior_field(platform, "name", "")
        if platform_name:
            if declared == platform_name:
                selected = instances
            elif platform_name in instances:
                # 已精确到实例时不能再展开成整组，否则 blue_fighter_1 会
                # 错误地允许 blue_fighter_2 开火或使用另一架的高度证据。
                selected = [platform_name]
            else:
                continue
        else:
            selected = instances
        if kind == "slot":
            roles = list(_behavior_field(platform, "member_roles", []) or [])
            if roles:
                names.update(
                    name
                    for index, name in enumerate(instances)
                    if name in selected
                    and index < len(roles)
                    and roles[index] == slot
                )
            elif len(instances) == 2 and slot in {"leader", "wingman"}:
                slot_name = instances[0 if slot == "leader" else 1]
                if slot_name in selected:
                    names.add(slot_name)
        elif platform_name or side or kind in {"side", "group"}:
            names.update(selected)
    return names, ""


def _dynamic_targets(
    evt: EvtSummary | None,
    actors: set[str],
    *,
    observers: set[str] | None = None,
) -> set[str]:
    """动态目标来自本机/观察者探测，或本机收到的同 TrackId 共享航迹。"""
    if evt is None:
        return set()
    watchers = set(actors) | (observers or set())
    rows = (
        list(evt.detections)
        + list(evt.detect_attempts)
        + list(getattr(evt, "sensor_detections", []) or [])
    )
    targets = {row["target"] for row in rows if row.get("actor") in watchers and row.get("target")}
    track_targets = {
        row.get("track_id"): row.get("target")
        for row in (list(evt.detections) + list(getattr(evt, "sensor_detections", []) or []))
        if row.get("track_id")
    }
    for message in evt.messages:
        if (
            message.get("actor") not in actors
            or message.get("direction") != "rx"
            or message.get("type") != "WSF_TRACK_MESSAGE"
        ):
            continue
        target = track_targets.get(message.get("track_id"))
        if target:
            targets.add(target)
    return targets


def _rule_label(rule) -> str:
    return str(_behavior_field(rule, "id", "") or _behavior_field(rule, "macro_key", "") or "未命名")


def _platform_of_instance(laydown, name: str):
    """按实例名找回平台声明；找不到返回 None。"""
    for platform in laydown.platforms:
        if name in instance_names(platform):
            return platform
    return None


def _engage_range_verdict(
    laydown, evt: EvtSummary, actors: set[str], targets: set[str]
) -> tuple[str, float | None, float | None]:
    """用引擎探测采样判定“零发射”是否属于物理未进入射程。

    不猜几何：只读真实 `SENSOR_DETECTION_ATTEMPT` 的距离采样；没有采样就返回
    `unknown`，保持原有失败，避免把“雷达静默/无航迹”当成物理不可达放行。

    Args:
        laydown: 部署结构，用于把实例名映射回平台并取有效射程。
        evt: 引擎事件聚合结果。
        actors: 规则解析出的本方实例名。
        targets: 规则解析出的目标实例名。

    Returns:
        `(verdict, min_km, range_km)`；verdict 为 `out_of_range`、`in_range`
        或 `unknown`。
    """
    if not targets:
        return "unknown", None, None
    worst_min = None
    max_range = None
    for actor in sorted(actors):
        platform = _platform_of_instance(laydown, actor)
        if platform is None:
            return "unknown", None, None
        rows = [
            row
            for row in evt.detect_attempts
            if row.get("actor") == actor
            and row.get("target") in targets
            and row.get("range_km") is not None
        ]
        if not rows:
            return "unknown", None, None
        actor_min = min(row["range_km"] for row in rows)
        actor_range = _fire_range_km(platform)
        if actor_min <= actor_range:
            return "in_range", actor_min, actor_range
        worst_min = actor_min if worst_min is None else min(worst_min, actor_min)
        max_range = actor_range if max_range is None else max(max_range, actor_range)
    return "out_of_range", worst_min, max_range


def _instance_side(laydown, evt: EvtSummary | None, name: str) -> str:
    """实例阵营：先取 evt 的 PLATFORM_ADDED 记录，缺失时回落部署声明。"""
    side = _side_of(evt, name) if evt is not None else ""
    if side:
        return side
    platform = _platform_of_instance(laydown, name)
    if platform is None:
        return ""
    return str(_behavior_field(platform, "side", "") or "").lower()


def _kill_evidence(evt: EvtSummary) -> dict[str, tuple[float, str]]:
    """受害者到 (击毁时刻, 击毁者) 的证据表，只认 evt.py 的真实杀伤口径。

    `hits` 里 Result 为 KILLED/DESTROYED 的记录带攻击者，与 `kills` 合并；
    同一受害者优先取带击毁者的最早记录（PLATFORM_BROKEN 的 killer 为空）。
    evt 不解析 PLATFORM_KILLED 文本事件，不在此另造口径。
    """
    candidates: dict[str, list[tuple[float, str]]] = {}
    for hit in getattr(evt, "hits", []) or []:
        if str(hit.get("result") or "").upper() in {"KILLED", "DESTROYED"} and hit.get("target"):
            candidates.setdefault(str(hit["target"]), []).append(
                (float(hit.get("time", 0.0) or 0.0), str(hit.get("actor") or ""))
            )
    for kill in getattr(evt, "kills", []) or []:
        if kill.get("victim"):
            candidates.setdefault(str(kill["victim"]), []).append(
                (float(kill.get("time", 0.0) or 0.0), str(kill.get("killer") or ""))
            )
    evidence: dict[str, tuple[float, str]] = {}
    for victim, rows in candidates.items():
        named = [row for row in rows if row[1]]
        evidence[victim] = min(named or rows)
    return evidence


def _target_destroyed_exemption(
    laydown, evt: EvtSummary | None, actors: set[str], targets: set[str]
) -> str | None:
    """目标是否已被友方其他平台提前击毁；满足时返回证据片段，否则 None。

    确定性口径（ENG-02）：每个目标都有 hits(KILLED/DESTROYED) 或 kills
    证据；击毁者阵营可确认（evt 记录或部署声明）且与 actor 同边、不是
    规则 actor 本身；且目标存活期内没有本方进过有效射程的探测采样。
    进过圈却拒打时返回 None，仍由射程判据按“已进入射程但未发射”失败。
    """
    if evt is None or not actors or not targets:
        return None
    kills = _kill_evidence(evt)
    actor_sides = {
        side
        for side in (_instance_side(laydown, evt, actor) for actor in sorted(actors))
        if side
    }
    if not actor_sides:
        # 无法证明击毁者与本方同边时不放行，避免把未知杀伤当成友方战果
        return None
    fragments: list[str] = []
    for victim in sorted(targets):
        evidence = kills.get(victim)
        if evidence is None:
            return None
        kill_time, killer = evidence
        if not killer or killer in actors:
            return None
        if _instance_side(laydown, evt, killer) not in actor_sides:
            return None
        fragments.append(f"{victim} 于 {kill_time:g}s 被 {killer} 击毁")
    for actor in sorted(actors):
        platform = _platform_of_instance(laydown, actor)
        if platform is None:
            continue
        fire_range = _fire_range_km(platform)
        for row in evt.detect_attempts:
            target = row.get("target")
            if (
                row.get("actor") == actor
                and target in targets
                and row.get("range_km") is not None
                and row["range_km"] <= fire_range
                and float(row.get("time", 0.0) or 0.0) < kills[target][0]
            ):
                return None
    return "；".join(fragments)


def _emcon_silent_exemption(
    laydown,
    evt: EvtSummary | None,
    files_text: str,
    actors: set[str],
    sensors: set[str],
) -> str | None:
    """EMCON 静默期是否足以解释零探测、零发射；满足时返回证据片段，否则 None。

    只认覆盖同一 actor 的 `emcon_ingress` 规则：传感器须有挂载证据
    （初始状态声明或开关机事件）、须有静默证据（初始 off 或关机事件，
    且关机不晚于触发时刻）、仿真内从未开机且无该传感器主动探测。
    已开机后零发射不豁免：静默期已经结束，进射程未打仍判失败。
    ESM 等被动传感器尝试不算主动探测（与 `_emcon_check` 同口径）。
    """
    if evt is None or not actors:
        return None
    behaviors = _behavior_field(laydown, "behaviors", []) or []
    emcon_rules = [
        rule
        for rule in behaviors
        if _behavior_field(rule, "macro_key") == "emcon_ingress"
    ]
    if not emcon_rules:
        return None
    desired = {sensor for sensor in sensors if sensor} or {"radar"}
    fragments: list[str] = []
    for actor in sorted(actors):
        fragment: str | None = None
        for emcon_rule in sorted(emcon_rules, key=_rule_label):
            rule_actors, dynamic = _selector_names(
                laydown, _behavior_field(emcon_rule, "actor")
            )
            if dynamic or actor not in rule_actors:
                continue
            actions = _behavior_field(emcon_rule, "actions", []) or []
            emcon_sensors = {
                str(_behavior_field(action, "sensor"))
                for action in actions
                if _behavior_field(action, "op") in {"sensor_on", "sensor_off"}
                and _behavior_field(action, "sensor")
            } or {"radar"}
            matched = desired & emcon_sensors
            if not matched:
                continue
            sensor = sorted(matched)[0]
            initial = _sensor_initial_state(files_text or "", {actor}, sensor)
            events = [
                row
                for row in evt.sensor_events
                if row.get("actor") == actor and row.get("sensor") == sensor
            ]
            off_events = [row for row in events if row.get("state") == "off"]
            on_events = [row for row in events if row.get("state") == "on"]
            if on_events:
                continue
            if initial is None and not events:
                continue  # 无挂载与状态证据，不能把未挂载猜成静默
            trigger_time = _behavior_trigger_time(laydown, emcon_rule, evt, rule_actors)
            if initial is not True:
                if not off_events:
                    continue  # 未证明关机（初始 on 且无 TURNED_OFF）
                if trigger_time is not None and min(
                    float(row["time"]) for row in off_events
                ) > trigger_time:
                    continue  # 关机晚于触发，不能解释触发前的静默
            attempts = [
                row
                for row in evt.detect_attempts
                if row.get("actor") == actor
                and (not row.get("sensor") or row.get("sensor") == sensor)
            ]
            if attempts:
                continue
            has_on_action = any(
                _behavior_field(action, "op") == "sensor_on" for action in actions
            )
            if initial is True:
                state_text = f"{sensor} 初始 off"
            else:
                first_off = min(float(row["time"]) for row in off_events)
                state_text = f"{sensor} 于 {first_off:g}s 关机"
            if has_on_action and trigger_time is not None:
                fragment = (
                    f"{actor} {state_text}，触发 {trigger_time:g}s 后仍未开机，"
                    "0 次主动探测"
                )
            elif has_on_action:
                fragment = f"{actor} {state_text}，仿真结束仍未开机，0 次主动探测"
            else:
                fragment = f"{actor} {state_text}，持续静默未开机，0 次主动探测"
            break
        if fragment is None:
            return None
        fragments.append(fragment)
    return "；".join(fragments)


def _engage_sensors(actions) -> set[str]:
    """交战动作声明的传感器集合；未声明时按雷达口径（与开关机默认一致）。"""
    sensors = {
        str(sensor)
        for action in actions or []
        if (sensor := _behavior_field(action, "sensor"))
    }
    return sensors or {"radar"}


def _zero_fire_exemption(
    laydown,
    evt: EvtSummary | None,
    files_text: str,
    actors: set[str],
    targets: set[str],
    sensors: set[str],
) -> tuple[str, str] | None:
    """零发射的确定性豁免入口：目标已毁优先，其次 EMCON 静默，都不满足返回 None。

    两类豁免都只在零发射且证据完整时生效，不满足时调用方继续走原射程
    判据（进圈未打失败、无采样证据不足），绝不静默放行。
    """
    destroyed = _target_destroyed_exemption(laydown, evt, actors, targets)
    if destroyed:
        return "engagement_target_destroyed", destroyed
    emcon = _emcon_silent_exemption(laydown, evt, files_text, actors, sensors)
    if emcon:
        return "engagement_emcon_silent", emcon
    return None


def _zero_fire_exemption_check(name: str, label: str, exemption: tuple[str, str]) -> dict:
    """把零发射豁免证据写成 passed + warning 检查项（与 ENG-01 同风格）。"""
    code, evidence = exemption
    if code == "engagement_target_destroyed":
        detail = f"{label}：目标已提前被击毁（{evidence}，本方未发射）"
    else:
        detail = f"{label}：EMCON 静默期零发射（{evidence}）"
    return _check(name, True, detail, severity="warning", code=code)


def _engage_target_check(
    laydown, rule, evt: EvtSummary | None, files_text: str = ""
) -> dict | None:
    actions = [
        action
        for action in (_behavior_field(rule, "actions", []) or [])
        if _behavior_field(action, "op") == "engage_target"
    ]
    if not actions:
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if evt is None or dynamic_actor or not actors:
        return _check("行为目标", False, f"{label}：证据不足，无法解析 actor 或缺少 evt")

    expected: list[set[str]] = []
    trigger = _behavior_field(rule, "trigger")
    observer_names, _ = _selector_names(laydown, _behavior_field(trigger, "observer"))
    for action in actions:
        targets, dynamic = _selector_names(
            laydown, _behavior_field(action, "target") or _behavior_field(trigger, "target")
        )
        if dynamic:
            targets = _dynamic_targets(evt, actors, observers=observer_names)
        expected.append(targets)
    allowed = set().union(*expected) if expected else set()
    actor_fires = [row for row in evt.fires if row.get("actor") in actors]
    if not actor_fires:
        if not allowed:
            return _check("行为目标", False, f"{label}：证据不足，目标选择器未解析出实例")
        exemption = _zero_fire_exemption(
            laydown, evt, files_text, actors, allowed, _engage_sensors(actions)
        )
        if exemption and exemption[0] == "engagement_target_destroyed":
            # 全部目标已被友方他机击毁时，他机那一发不是本规则越界发射
            return _zero_fire_exemption_check("行为目标", label, exemption)
        wrong_actors = [row for row in evt.fires if row.get("target", "") in allowed]
        if wrong_actors:
            pairs = sorted(
                {f"{row.get('actor')}→{row.get('target')}" for row in wrong_actors}
            )
            return _check(
                "行为目标",
                False,
                f"{label}：存在越界发射（actor 不匹配）：" + "、".join(pairs),
            )
        if exemption:
            return _zero_fire_exemption_check("行为目标", label, exemption)
        # 零发射先分清“生成有 bug”与“物理进不了射程”：只有真实探测采样
        # 全程都在有效射程外，才允许判通过并挂 warning；有采样进过圈就仍判失败
        verdict, min_km, range_km = _engage_range_verdict(
            laydown, evt, actors, allowed
        )
        if verdict == "out_of_range":
            return _check(
                "行为目标",
                True,
                f"{label}：物理未进入射程（最近 {min_km:.1f} km > 有效射程 "
                f"{range_km:g} km，仿真 {evt.last_time_sec:g} s，未触发发射）",
                severity="warning",
                code="engagement_out_of_range",
            )
        if verdict == "in_range":
            return _check(
                "行为目标",
                False,
                f"{label}：已进入射程但未发射（最近 {min_km:.1f} km ≤ 有效射程 "
                f"{range_km:g} km）",
            )
        return _check(
            "行为目标",
            False,
            f"{label}：证据不足，无法判定是否进入射程（无探测采样）",
        )
    fired_targets = {row.get("target", "") for row in actor_fires}
    missing = [index + 1 for index, targets in enumerate(expected) if not targets & fired_targets]
    wrong = [row for row in actor_fires if row.get("target", "") not in allowed]
    ok = not missing and not wrong
    if ok:
        detail = (
            f"{label}：actor={'、'.join(sorted(actors))}，"
            f"实际发射目标={'、'.join(sorted(fired_targets))}，精确匹配"
        )
    else:
        problems = []
        if missing:
            problems.append(f"第 {missing} 个 engage_target 没有对应发射")
        if wrong:
            pairs = sorted({f"{row.get('actor')}→{row.get('target')}" for row in wrong})
            problems.append("存在越界发射：" + "、".join(pairs))
        if not allowed:
            problems.append("证据不足，目标选择器未解析出实例")
        detail = f"{label}：" + "；".join(problems)
    return _check("行为目标", ok, detail)


def _counterattack_check(
    laydown, rule, evt: EvtSummary | None, files_text: str = ""
) -> dict | None:
    macro = _behavior_field(rule, "macro_key")
    trigger = _behavior_field(rule, "trigger")
    initial = set(_behavior_field(rule, "initial_state", []) or [])
    actions = _behavior_field(rule, "actions", []) or []
    has_engage = any(
        _behavior_field(action, "op") == "engage_target" for action in actions
    )
    if macro in {"detect_jam_fire", "per_unit_salvo"}:
        return None
    if macro != "detect_and_counterattack" and not (
        "hold_fire" in initial
        and has_engage
        and _behavior_field(trigger, "type") == "on_detect"
    ):
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if evt is None or dynamic_actor or not actors:
        return _check("行为时序", False, f"{label}：证据不足，无法解析本方或缺少 evt")
    detections = [row for row in evt.detections if row.get("actor") in actors]
    fires = [row for row in evt.fires if row.get("actor") in actors]

    def _resolved_targets() -> set[str]:
        # 触发器的 target 可能为空，真正的目标写在 engage_target 动作上
        target_selector = _behavior_field(trigger, "target")
        if target_selector is None:
            for action in actions:
                if _behavior_field(action, "op") == "engage_target":
                    target_selector = _behavior_field(action, "target")
                    break
        resolved, dynamic = _selector_names(laydown, target_selector)
        if dynamic:
            resolved = _dynamic_targets(evt, actors)
        return resolved

    if not detections:
        # 静默关机无探测、或目标已被友方他机提前击毁时，零发射可豁免；
        # 已有发射却无探测不是零发射场景，仍按证据不足失败（与 ENG-01 同原则）
        if not fires:
            exemption = _zero_fire_exemption(
                laydown, evt, files_text, actors, _resolved_targets(), _engage_sensors(actions)
            )
            if exemption:
                return _zero_fire_exemption_check("行为时序", label, exemption)
        return _check("行为时序", False, f"{label}：证据不足，本方没有首次探测记录")
    if not fires:
        targets = _resolved_targets()
        exemption = _zero_fire_exemption(
            laydown, evt, files_text, actors, targets, _engage_sensors(actions)
        )
        if exemption:
            return _zero_fire_exemption_check("行为时序", label, exemption)
        verdict, min_km, range_km = _engage_range_verdict(
            laydown, evt, actors, targets
        )
        if verdict == "out_of_range":
            return _check(
                "行为时序",
                True,
                f"{label}：物理未进入射程（最近 {min_km:.1f} km > 有效射程 "
                f"{range_km:g} km，仿真 {evt.last_time_sec:g} s，未触发发射）",
                severity="warning",
                code="engagement_out_of_range",
            )
        if verdict == "in_range":
            return _check(
                "行为时序",
                False,
                f"{label}：已进入射程但未发射（最近 {min_km:.1f} km ≤ 有效射程 "
                f"{range_km:g} km）",
            )
        return _check("行为时序", False, f"{label}：证据不足，本方没有发射记录")
    first_detect = min(row["time"] for row in detections)
    first_fire = min(row["time"] for row in fires)
    early = [row for row in fires if row["time"] < first_detect]
    problems = []
    if first_fire < first_detect:
        problems.append(f"首次发射 {first_fire:g}s 早于首次探测 {first_detect:g}s")
    if "hold_fire" not in initial:
        problems.append("initial_state 未声明 hold_fire")
    elif early:
        problems.append(f"hold_fire 期间偷跑 {len(early)} 次")
    ok = not problems
    detail = (
        f"{label}：首次探测 {first_detect:g}s，首次发射 {first_fire:g}s，无偷跑"
        if ok
        else f"{label}：" + "；".join(problems)
    )
    return _check("行为时序", ok, detail)


def _sensor_initial_state(
    files_text: str, actors: set[str], sensor: str
) -> bool | None:
    """读取生成文本中的传感器初态；无法证明时返回 None，不猜默认值。"""
    platforms = _platform_blocks(files_text)
    types = {
        match.group(1): match.group(2)
        for match in _PLATFORM_TYPE_BLOCK_RE.finditer(files_text)
    }
    sensor_defs = {
        match.group(1): match.group(2)
        for match in _SENSOR_BLOCK_RE.finditer(files_text)
    }
    sensor_re = re.compile(
        rf"(?mis)^[ \t]*(?:add[ \t]+)?sensor[ \t]+{re.escape(sensor)}"
        rf"[ \t]+[^\n]*\n(.*?)^[ \t]*end_sensor[ \t]*$"
    )
    ref_re = re.compile(
        rf"(?mi)^[ \t]*sensor[ \t]+{re.escape(sensor)}[ \t]+(\S+)"
    )
    states: list[bool | None] = []
    for actor in sorted(actors):
        block = platforms.get(actor)
        if block is None:
            states.append(None)
            continue
        type_name, body = block
        candidates = [body, types.get(type_name, "")]
        for candidate in tuple(candidates):
            ref = ref_re.search(candidate or "")
            if ref and ref.group(1) in sensor_defs:
                candidates.append(sensor_defs[ref.group(1)])
        found = False
        state: bool | None = None
        for candidate in candidates:
            for match in sensor_re.finditer(candidate or ""):
                found = True
                switches = _SENSOR_STATE_RE.findall(match.group(1))
                if switches:
                    state = switches[-1].lower() == "off"
            if candidate in sensor_defs.values():
                switches = _SENSOR_STATE_RE.findall(candidate)
                if switches:
                    found = True
                    state = switches[-1].lower() == "off"
        states.append(state if found else None)
    if any(state is False for state in states):
        return False
    return True if states and all(state is True for state in states) else None


def _behavior_trigger_time(
    laydown, rule, evt: EvtSummary | None, actors: set[str]
) -> float | None:
    trigger = _behavior_field(rule, "trigger")
    kind = _behavior_field(trigger, "type")
    time_sec = _behavior_field(trigger, "time_sec")
    if kind == "on_time" or time_sec is not None:
        return float(time_sec) if time_sec is not None else None
    if evt is None:
        return None
    observers, dynamic = _selector_names(laydown, _behavior_field(trigger, "observer"))
    observers = actors if dynamic or not observers else observers
    targets, dynamic_target = _selector_names(laydown, _behavior_field(trigger, "target"))
    rows = list(evt.detections) + [
        row for row in evt.detect_attempts if row.get("detected")
    ]
    times = [
        row["time"]
        for row in rows
        if row.get("actor") in observers
        and (dynamic_target or not targets or row.get("target") in targets)
    ]
    return min(times) if times else None


def _emcon_check(laydown, rule, evt: EvtSummary | None, files_text: str) -> dict | None:
    if _behavior_field(rule, "macro_key") != "emcon_ingress":
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if dynamic_actor or not actors:
        return _check("行为开关机", False, f"{label}：证据不足，无法解析 actor")
    actions = _behavior_field(rule, "actions", []) or []
    sensor = next(
        (
            _behavior_field(action, "sensor")
            for action in actions
            if _behavior_field(action, "op") in {"sensor_on", "sensor_off"}
            and _behavior_field(action, "sensor")
        ),
        "radar",
    )
    trigger_time = _behavior_trigger_time(laydown, rule, evt, actors)
    initial_state = _sensor_initial_state(files_text, actors, sensor)
    state_events = [
        row
        for row in (evt.sensor_events if evt else [])
        if row.get("actor") in actors and row.get("sensor") == sensor
    ]
    if initial_state is None:
        # 可靠构型在传感器定义中直接写 off，开局不一定产生 OFF 事件；
        # 只有文本缺失时才用“触发前最后一个状态为 off”补证。
        fallback: list[bool | None] = []
        for actor in sorted(actors):
            own = sorted(
                (row for row in state_events if row.get("actor") == actor),
                key=lambda row: row["time"],
            )
            if not own:
                fallback.append(None)
            elif own[0].get("state") == "on":
                fallback.append(False)
            elif trigger_time is not None and own[0]["time"] > trigger_time:
                fallback.append(None)
            else:
                fallback.append(True)
        if any(state is False for state in fallback):
            initial_state = False
        elif fallback and all(state is True for state in fallback):
            initial_state = True

    has_sensor_on = any(
        _behavior_field(action, "op") == "sensor_on" for action in actions
    )
    if not has_sensor_on:
        problems = []
        if initial_state is not True:
            problems.append(
                "初始传感器未关闭或证据不足"
                if initial_state is False
                else "证据不足：未找到传感器初始 off 声明或关机事件"
            )
        if evt is None:
            problems.append("证据不足：缺少 evt")
        else:
            active_attempts = [
                row
                for row in evt.detect_attempts
                if row.get("actor") in actors
                and (not row.get("sensor") or row.get("sensor") == sensor)
            ]
            if active_attempts:
                problems.append(
                    f"持续静默期间出现 {len(active_attempts)} 次主动探测"
                )
            turned_on = [
                row["time"]
                for row in state_events
                if row.get("state") == "on"
            ]
            if turned_on:
                problems.append(
                    f"持续静默期间出现 SENSOR_TURNED_ON（{min(turned_on):g}s）"
                )
        ok = initial_state is True and not problems
        detail = (
            f"{label}：sensor={sensor}，初始 off，全程保持持续静默（0 次主动探测与开机）"
            if ok
            else f"{label}：" + "；".join(problems)
        )
        return _check("行为开关机", ok, detail)

    problems = []
    success = []
    if initial_state is not True:
        problems.append(
            "初始传感器未关闭或证据不足"
            if initial_state is False
            else "证据不足：未找到传感器初始 off 声明或关机事件"
        )
    if evt is None:
        problems.append("证据不足：缺少 evt")
    if trigger_time is None:
        problems.append("证据不足：无法确定行为触发时刻")
    else:
        early_attempts = [
            row
            for row in evt.detect_attempts
            if row.get("actor") in actors
            and row["time"] < trigger_time
            and (not row.get("sensor") or row.get("sensor") == sensor)
        ]
        if early_attempts:
            problems.append(f"触发前 {trigger_time:g}s 有 {len(early_attempts)} 次主动探测")
        turned_on = [
            row["time"]
            for row in state_events
            if row.get("state") == "on" and row["time"] >= trigger_time
        ]
        if not turned_on:
            problems.append(f"触发后 {trigger_time:g}s 没有 SENSOR_TURNED_ON")
        else:
            success.append(f"触发后 {min(turned_on):g}s 已开机")
    ok = initial_state is True and not problems
    detail = (
        f"{label}：sensor={sensor}，初始 off，触发 {trigger_time:g}s，"
        + "，".join(success)
        if ok and trigger_time is not None
        else f"{label}：" + "；".join(problems)
    )
    return _check("行为开关机", ok, detail)


def _low_altitude_check(laydown, rule, files_text: str) -> dict | None:
    macro = _behavior_field(rule, "macro_key")
    low_action = any(
        _behavior_field(action, "op") == "set_altitude_profile"
        and _behavior_field(action, "profile") == "low"
        for action in (_behavior_field(rule, "actions", []) or [])
    )
    if macro != "low_alt_penetration" and not low_action:
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if dynamic_actor or not actors:
        return _check("行为低空", False, f"{label}：证据不足，无法解析 actor")
    blocks = _platform_blocks(files_text)
    missing = sorted(actor for actor in actors if actor not in blocks)
    wrong: list[str] = []
    no_altitude: list[str] = []
    for actor in sorted(actors - set(missing)):
        altitudes = [float(value) for value in _ALTITUDE_MSL_RE.findall(blocks[actor][1])]
        if not altitudes:
            no_altitude.append(actor)
        elif any(abs(value - 400.0) > 1e-6 for value in altitudes):
            wrong.append(f"{actor}({', '.join(f'{value:g}' for value in altitudes)})")
    ok = not missing and not no_altitude and not wrong
    problems = []
    if missing:
        problems.append("缺少平台块：" + "、".join(missing))
    if no_altitude:
        problems.append("缺少 altitude m msl：" + "、".join(no_altitude))
    if wrong:
        problems.append("高度不是 400 m msl：" + "、".join(wrong))
    detail = (
        f"{label}：{'、'.join(sorted(actors))} 的生成高度均为 400 m msl"
        if ok
        else f"{label}：" + "；".join(problems)
    )
    detail += (
        "；已接入 FloatGrid 地形高程并开启地面雷达 check_terrain_masking"
        if "float_grid terrain_fg" in files_text
        else "；已绑定 400 m msl 低空高度剖面"
    )
    return _check("行为低空", ok, detail)


def _terrain_masking_check(laydown, evt: EvtSummary | None, files_text: str) -> dict | None:
    """低空突防场景验收 FloatGrid 地形挂载与地面雷达真实地形遮蔽事件。"""
    from afsim_lg.laydown.terrain import needs_low_alt_terrain

    if not needs_low_alt_terrain(laydown):
        return None
    has_terrain = "float_grid terrain_fg" in files_text
    if not has_terrain:
        return _check("地形遮蔽", False, "低空突防工程缺少 terrain float_grid terrain_fg 声明")
    platforms = _behavior_field(laydown, "platforms", []) or []
    low_sides = {
        _behavior_field(p, "side")
        for p in platforms
        if _behavior_field(p, "domain") == "air"
        and (
            _behavior_field(p, "altitude_profile") == "low"
            or any(
                _behavior_field(r, "macro_key") == "low_alt_penetration"
                for r in (_behavior_field(laydown, "behaviors", []) or [])
            )
        )
    }
    has_opposing_ground_radar = any(
        _behavior_field(p, "domain") == "ground"
        and "radar" in (_behavior_field(p, "equipment", []) or [])
        and _behavior_field(p, "side") not in low_sides
        for p in platforms
    )
    if not has_opposing_ground_radar:
        return _check("地形遮蔽", True, "已加载 FloatGrid 地形高程（当前无对端地面雷达）")
    if "check_terrain_masking true" not in files_text:
        return _check("地形遮蔽", False, "对端地面雷达未启用 check_terrain_masking true")
    if evt is None:
        return _check("地形遮蔽", False, "证据不足，缺少 events.evt")
    masked = getattr(evt, "terrain_masked_attempts", 0) or 0
    return _check(
        "地形遮蔽",
        masked > 0,
        f"FloatGrid 地形遮蔽触发 {masked} 次（Rcvr_Masked_By_Terrain）"
        if masked > 0
        else "未观察到 Rcvr_Masked_By_Terrain 遮蔽事件",
    )


def _wingman_pair(laydown, rule) -> tuple[tuple[str, str] | None, str]:
    """把 actor 绑定到 member_roles 中的 wingman，并推导同声明 leader。"""
    actors, dynamic = _selector_names(laydown, _behavior_field(rule, "actor"))
    if dynamic or len(actors) != 1:
        return None, "证据不足：actor 必须唯一解析为一个 wingman 实例"
    actor = next(iter(actors))
    for platform in _behavior_field(laydown, "platforms", []) or []:
        instances = instance_names(platform)
        if actor not in instances:
            continue
        roles = list(_behavior_field(platform, "member_roles", []) or [])
        actor_index = instances.index(actor)
        if actor_index >= len(roles) or roles[actor_index] != "wingman":
            return None, f"证据不足：actor={actor} 在 member_roles 中不是 wingman"
        if roles.count("leader") != 1:
            return None, "证据不足：同一声明 member_roles 未唯一声明 leader"
        leader_index = roles.index("leader")
        if leader_index >= len(instances) or leader_index == actor_index:
            return None, "证据不足：member_roles 中的 leader 未对应有效实例"
        return (actor, instances[leader_index]), ""
    return None, f"证据不足：无法从声明解析 actor={actor} 的 member_roles"


def _valid_track_message(row: dict, actor: str, direction: str) -> bool:
    """只接受带有效编号、航迹类型和非空 TrackId 的航迹消息。"""
    return (
        row.get("actor") == actor
        and row.get("direction") == direction
        and row.get("number") not in (None, "", 0)
        and row.get("type") == "WSF_TRACK_MESSAGE"
        and bool(str(row.get("track_id") or "").strip())
    )


def _track_message_pairs(
    evt: EvtSummary, leader: str, actor: str
) -> list[tuple[dict, dict]]:
    """按 Number 配对长机发送与僚机接收，且发送不得晚于接收。"""
    sent = [
        row
        for row in evt.messages
        if _valid_track_message(row, leader, "tx")
    ]
    received = [
        row
        for row in evt.messages
        if _valid_track_message(row, actor, "rx")
    ]
    return [
        (tx, rx)
        for tx in sent
        for rx in received
        if tx["number"] == rx["number"]
        and tx["track_id"] == rx["track_id"]
        and tx["time"] <= rx["time"]
    ]


def _air_distance_m(left: dict, right: dict) -> float:
    """两个空中样本的三维距离；纬经度用 haversine，再叠加高度差。"""
    lat1 = math.radians(float(left["lat"]))
    lat2 = math.radians(float(right["lat"]))
    dlat = lat2 - lat1
    dlon = math.radians(float(right["lon"]) - float(left["lon"]))
    haversine = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2.0) ** 2
    )
    horizontal = 2.0 * 6371008.8 * math.asin(math.sqrt(min(1.0, haversine)))
    altitude = float(right["alt_m"]) - float(left["alt_m"])
    return math.hypot(horizontal, altitude)


def _heading_change_deg(left: dict, right: dict) -> float:
    """航向按圆周计算最短夹角，正确处理 359°→1°。"""
    return abs((float(right["heading"]) - float(left["heading"]) + 180.0) % 360.0 - 180.0)


def _air_samples_by_name(
    air_samples: dict[str, list[dict]] | None, name: str
) -> list[dict]:
    """读取并排序数值完整的遥测样本；坏样本不参与正向判定。"""
    rows = (air_samples or {}).get(name, [])
    valid: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            values = [
                float(row[key])
                for key in ("time", "lat", "lon", "alt_m", "heading")
            ]
        except (KeyError, TypeError, ValueError):
            continue
        if all(math.isfinite(value) for value in values):
            valid.append(row)
    return sorted(valid, key=lambda row: float(row["time"]))


def _wingman_cover_checks(
    laydown,
    rule,
    evt: EvtSummary | None,
    air_samples: dict[str, list[dict]] | None,
) -> list[dict]:
    """验收长僚航迹共享、接收后发射时序与僚机触发后机动。"""
    macro = _behavior_field(rule, "macro_key")
    if macro == "escort_guard":
        return []
    has_cover_action = any(
        _behavior_field(action, "op") in {
            "share_track",
            "maneuver_intercept",
            "maneuver_escort",
        }
        and _behavior_field(action, "protect") is None
        for action in (_behavior_field(rule, "actions", []) or [])
    )
    if macro != "wingman_cover" and not has_cover_action:
        return []
    label = f"{_rule_label(rule)}（wingman_cover，exact）"
    pair, problem = _wingman_pair(laydown, rule)
    if pair is None:
        return [
            _check("行为协同", False, f"{label}：{problem}"),
            _check("行为机动", False, f"{label}：{problem}"),
        ]
    actor, leader = pair
    if evt is None:
        return [
            _check("行为协同", False, f"{label}：证据不足：缺少 evt"),
            _check("行为机动", False, f"{label}：证据不足：缺少 evt，无法确定触发时刻"),
        ]

    pairs = _track_message_pairs(evt, leader, actor)
    if not pairs:
        reason = (
            f"证据不足：未找到 {leader}→{actor} 同 Number 的 "
            "MESSAGE_TRANSMITTED/RECEIVED，且 Type=WSF_TRACK_MESSAGE、TrackId 非空"
        )
        return [
            _check("行为协同", False, f"{label}：{reason}"),
            _check("行为机动", False, f"{label}：{reason}，无法确定触发时刻"),
        ]

    first_rx = min(pairs, key=lambda item: item[1]["time"])[1]
    trigger_time = float(first_rx["time"])
    fires = [row for row in evt.fires if row.get("actor") == actor]
    if not fires:
        coordination = _check(
            "行为协同",
            False,
            f"{label}：证据不足：首次收到航迹 {trigger_time:g}s，但 actor 没有 WEAPON_FIRED",
        )
    else:
        first_fire = min(float(row["time"]) for row in fires)
        ok = first_fire >= trigger_time
        detail = (
            f"{label}：{leader}→{actor}，Number={first_rx['number']}，"
            f"TrackId={first_rx['track_id']}，首次收到航迹 {trigger_time:g}s，"
            f"首次发射 {first_fire:g}s，"
            + ("发射不早于收航迹" if ok else "发射早于收到航迹")
        )
        coordination = _check("行为协同", ok, detail)

    actor_samples = _air_samples_by_name(air_samples, actor)
    leader_samples = _air_samples_by_name(air_samples, leader)
    if not actor_samples or not leader_samples:
        missing = []
        if not actor_samples:
            missing.append(actor)
        if not leader_samples:
            missing.append(leader)
        maneuver = _check(
            "行为机动",
            False,
            f"{label}：证据不足：air_samples 缺少有效样本：{'、'.join(missing)}",
        )
        return [coordination, maneuver]

    post_trigger = [
        row for row in actor_samples if float(row["time"]) >= trigger_time
    ]
    if len(post_trigger) < 2:
        maneuver = _check(
            "行为机动",
            False,
            f"{label}：证据不足：触发后 {trigger_time:g}s 的 actor 样本只有 "
            f"{len(post_trigger)} 个，至少需要 2 个",
        )
        return [coordination, maneuver]

    baseline = post_trigger[0]
    displacement = max(_air_distance_m(baseline, row) for row in post_trigger[1:])
    heading_change = max(
        _heading_change_deg(baseline, row) for row in post_trigger[1:]
    )
    # 每个 actor 样本配时间最近的 leader 样本；只在双方同时存活窗口（<=15s）内检查 <=50 km
    paired_distances = [
        _air_distance_m(row, nearest_leader)
        for row in post_trigger
        for nearest_leader in (
            min(
                leader_samples,
                key=lambda leader_row: abs(
                    float(leader_row["time"]) - float(row["time"])
                ),
            ),
        )
        if abs(float(nearest_leader["time"]) - float(row["time"])) <= 15.0
    ]
    if not paired_distances:
        nearest_first = min(
            leader_samples,
            key=lambda leader_row: abs(
                float(leader_row["time"]) - float(post_trigger[0]["time"])
            ),
        )
        paired_distances = [_air_distance_m(post_trigger[0], nearest_first)]
    separation_km = max(paired_distances) / 1000.0
    moved = displacement > 500.0 or heading_change > 5.0
    near_leader = separation_km <= 50.0
    ok = moved and near_leader
    problems = []
    if not moved:
        problems.append(
            f"最大位移 {displacement:.1f}m、最大航向变化 {heading_change:.1f}deg，"
            "未超过 >500m 或 >5deg"
        )
    if not near_leader:
        problems.append(f"与 leader 最大距离 {separation_km:.1f}km >50km")
    detail = (
        f"{label}：触发 {trigger_time:g}s，最大位移 {displacement:.1f}m，"
        f"最大航向变化 {heading_change:.1f}deg，与 leader 最大距离 "
        f"{separation_km:.1f}km，机动且保持伴随"
        if ok
        else f"{label}：" + "；".join(problems)
    )
    return [coordination, _check("行为机动", ok, detail)]


def _circular_mean_deg(headings: list[float]) -> float:
    """航向圆均值（避免 358°/2° 跨零点线性平均错误）。"""
    if not headings:
        return 0.0
    north = sum(math.cos(math.radians(heading)) for heading in headings)
    east = sum(math.sin(math.radians(heading)) for heading in headings)
    return (math.degrees(math.atan2(east, north)) + 360.0) % 360.0


def _formation_holding_check(
    laydown,
    air_samples: dict[str, list[dict]] | None,
) -> dict | None:
    """动态编队保持 AER 验收（Slice 3）：球面误差 + 直线/转弯后双窗口统计。

    期望站位由长机样本（位置+航向）经 `offset_point_local` 球面正算，
    误差用 `_point_distance` 大圆距离；窗口按长机航向偏离定义：
    直线段为转弯前且偏离初始航向 ≤15°，转弯后稳定窗为航向稳定于最终
    航向（10 s 后）再滞后 20 s。门槛：直线段达标率 ≥95%、转弯后 ≥80%，
    达标线为 max(50 m, 10%·间距)。无合格平台时返回 None（白名单裁决在
    `geometry_checks`，此处不重复报）。
    """
    platforms = [
        platform
        for platform in (getattr(laydown, "platforms", None) or [])
        if getattr(platform, "formation_holding", False)
        and getattr(platform, "formation_slots", None)
    ]
    if not platforms:
        return None
    if not air_samples:
        return _check(
            "动态编队保持", False, "动态编队保持证据不足：缺少 AER 空中状态样本"
        )

    all_ok = True
    details: list[str] = []
    for platform in platforms:
        names = instance_names(platform)
        per_wave = instances_per_wave(platform)
        layout = getattr(platform, "layout", None)
        spacing_m = (
            layout.spacing_m
            if layout is not None and layout.spacing_m
            else platform.spacing_km * 1000.0
        )
        tol_m = max(50.0, 0.10 * spacing_m)
        straight: list[float] = []
        post: list[float] = []
        has_turn = False
        evidence_ok = True
        missing_names: list[str] = []
        for wave in range(platform.wave_count):
            leader_global = wave * per_wave + platform.formation_leader_index
            if leader_global >= len(names):
                evidence_ok = False
                continue
            leader_rows = _air_samples_by_name(air_samples, names[leader_global])
            if len(leader_rows) < 3:
                evidence_ok = False
                missing_names.append(names[leader_global])
                continue
            times = [row["time"] for row in leader_rows]
            initial_hdg = leader_rows[0]["heading"]
            tail = leader_rows[-max(1, len(leader_rows) // 10) :]
            final_hdg = _circular_mean_deg([row["heading"] for row in tail])
            start_t = times[0]
            first_turn_t = next(
                (
                    row["time"]
                    for row in leader_rows
                    if _angle_diff(row["heading"], initial_hdg) > 20.0
                ),
                math.inf,
            )
            has_turn = has_turn or math.isfinite(first_turn_t)
            turn_end_t = (
                max(
                    (
                        row["time"]
                        for row in leader_rows
                        if _angle_diff(row["heading"], final_hdg) > 15.0
                    ),
                    default=start_t,
                )
                if math.isfinite(first_turn_t)
                else start_t
            )
            for index in range(wave * per_wave, min((wave + 1) * per_wave, len(names))):
                if index == leader_global:
                    continue
                slot = platform.formation_slots[index]
                follower_rows = _air_samples_by_name(air_samples, names[index])
                if not follower_rows:
                    # 个别僚机零样本须点名失败，不得被其余僚机达标掩盖（Slice 3.1）
                    evidence_ok = False
                    missing_names.append(names[index])
                    continue
                for row in follower_rows:
                    pos = bisect.bisect_left(times, row["time"])
                    candidates = [
                        leader_rows[pos + delta]
                        for delta in (-1, 0)
                        if 0 <= pos + delta < len(leader_rows)
                    ]
                    if not candidates:
                        continue
                    lead = min(candidates, key=lambda item: abs(item["time"] - row["time"]))
                    if abs(lead["time"] - row["time"]) > 10.0:
                        continue
                    expected_lat, expected_lon = offset_point_local(
                        lead["lat"],
                        lead["lon"],
                        lead["heading"],
                        slot.forward_m,
                        slot.right_m,
                    )
                    error_m = (
                        _point_distance(row["lat"], row["lon"], expected_lat, expected_lon)
                        * 1000.0
                    )
                    if (
                        lead["time"] >= start_t + 10.0
                        and lead["time"] < first_turn_t
                        and _angle_diff(lead["heading"], initial_hdg) <= 15.0
                    ):
                        straight.append(error_m)
                    if math.isfinite(first_turn_t) and lead["time"] >= turn_end_t + 20.0:
                        post.append(error_m)

        def _pct(values: list[float]) -> float:
            return round(100.0 * sum(v <= tol_m for v in values) / len(values), 1) if values else 0.0

        straight_ok = evidence_ok and len(straight) >= 3 and _pct(straight) >= 95.0
        post_ok = True
        post_text = "无转弯窗口"
        if has_turn:
            post_ok = evidence_ok and len(post) >= 3 and _pct(post) >= 80.0
            post_text = (
                f"转弯后稳定窗 n={len(post)} 最大={max(post, default=0):.0f} m "
                f"达标 {_pct(post)}%"
            )
        platform_ok = straight_ok and post_ok
        all_ok = all_ok and platform_ok
        details.append(
            f"{platform.name} 门槛 {tol_m:g} m；直线段 n={len(straight)} "
            f"最大={max(straight, default=0):.0f} m 达标 {_pct(straight)}%（需≥95%）；{post_text}（需≥80%）"
            + (
                ""
                if evidence_ok
                else f"；证据不足：缺少 AER 样本 {'、'.join(dict.fromkeys(missing_names)) or '（样本不足）'}"
            )
        )
    return _check("动态编队保持", all_ok, "；".join(details))


def _dynamic_sead_check(laydown, rule, evt: EvtSummary | None) -> dict | None:
    # ESM→干扰因果链只对 dynamic_sead_jamming 宏成立；原子 jam_on（macro_key=None）
    # 由 _atomic_rule_checks 按 JAMMING_ATTEMPT 事件验收。原子干扰平台未必配 ESM，
    # 若在此套用 SEAD 截获要求，合法的原子 jam_on 将永远无法通过。
    if _behavior_field(rule, "macro_key") != "dynamic_sead_jamming":
        return None
    actions = _behavior_field(rule, "actions", []) or []
    label = _rule_label(rule)
    actors, _ = _selector_names(laydown, _behavior_field(rule, "actor"))
    if evt is None:
        return _check("行为干扰", False, f"{label}：证据不足，缺少 events.evt")

    jam_action = next(
        (action for action in actions if _behavior_field(action, "op") == "jam_on"),
        None,
    )
    trigger = _behavior_field(rule, "trigger")
    target_selector = _behavior_field(jam_action, "target") or _behavior_field(
        trigger, "target"
    )
    expected_targets, dynamic_kind = _selector_names(laydown, target_selector)
    expected_side = _behavior_field(target_selector, "side")
    observer_selector = _behavior_field(trigger, "observer")
    sensor_detections = getattr(evt, "sensor_detections", None)
    if sensor_detections is None:
        sensor_detections = evt.detections

    problems: list[str] = []
    first_detections: list[float] = []
    first_jammings: list[float] = []
    valid_jammings: list[dict] = []
    for actor in sorted(actors):
        if observer_selector is None:
            observer = actor
        else:
            observer_names, _ = _selector_names(laydown, observer_selector)
            if actor in observer_names:
                observer = actor
            elif len(observer_names) == 1:
                observer = next(iter(observer_names))
            else:
                problems.append(f"{actor} observer 必须唯一或包含 actor 自身")
                continue
        detections = [
            row
            for row in sensor_detections
            if row.get("actor") == observer and row.get("sensor") == "esm"
        ]
        jammings = [row for row in evt.jammings if row.get("jammer") == actor]
        if not detections:
            problems.append(f"{actor} 缺少 ESM 截获事件")
            continue
        if not jammings:
            problems.append(f"{actor} 缺少 JAMMING_ATTEMPT")
            continue
        has_enemy_jamming = any(
            (victim_side := _side_of(evt, j.get("victim")))
            and (actor_side := _side_of(evt, actor))
            and victim_side != actor_side
            for j in jammings
        )
        actor_valid_jammings: list[dict] = []
        unmatched_enemy_jammings: list[dict] = []
        for jam in jammings:
            victim = jam.get("victim")
            victim_side = _side_of(evt, victim)
            actor_side = _side_of(evt, actor)
            if has_enemy_jamming and victim_side and actor_side and victim_side == actor_side:
                # AFSIM 物理层会对同频段友机雷达记录耦合 JAMMING_ATTEMPT；
                # 当存在对敌方的合法干扰时，忽略友机同频耦合事件
                continue
            if expected_targets and victim not in expected_targets:
                problems.append(f"{actor} 干扰目标 {victim} 不匹配规则选择器")
                continue
            if expected_side and victim_side != expected_side.lower():
                problems.append(f"{actor} 干扰目标 {victim} 阵营不匹配")
                continue
            if (
                not expected_targets
                and dynamic_kind in {"nearest_hostile", "trigger_target"}
                and (not victim_side or not actor_side or victim_side == actor_side)
            ):
                problems.append(f"{actor} 干扰目标 {victim} 不是可确认的敌方目标")
                continue
            prior = [
                row
                for row in detections
                if row.get("target") == victim and row.get("time", 0.0) <= jam["time"]
            ]
            if not prior:
                unmatched_enemy_jammings.append(jam)
                continue
            actor_valid_jammings.append(jam)
            valid_jammings.append(jam)
            first_detections.append(min(row["time"] for row in prior))
            first_jammings.append(jam["time"])
        first_causal_jam_time = min(
            (row["time"] for row in actor_valid_jammings),
            default=None,
        )
        for jam in unmatched_enemy_jammings:
            # 开启干扰后，同频段的其它敌方目标也会在物理层耦合 JAMMING_ATTEMPT；
            # 只要已有合法 ESM→干扰因果，且耦合事件不早于首次合法干扰，就视为副耦合忽略
            if first_causal_jam_time is not None and jam["time"] >= first_causal_jam_time:
                continue
            victim = jam.get("victim")
            problems.append(f"{actor} 干扰 {victim} 前没有对应 ESM 截获事件")
        if actor_valid_jammings:
            actor_max_js = max(
                (row.get("js_db") or 0.0 for row in actor_valid_jammings),
                default=0.0,
            )
            if actor_max_js < 10.0:
                problems.append(f"{actor} 最大 Noise_J/N {actor_max_js:g} dB < 10 dB")

    max_js = max((row.get("js_db") or 0.0 for row in valid_jammings), default=0.0)
    if not valid_jammings:
        problems.append("没有满足 ESM→干扰因果链的 JAMMING_ATTEMPT")
    bandwidth = _behavior_field(jam_action, "bandwidth_mhz") if jam_action else None
    bandwidth_text = (
        f"{float(bandwidth):g} MHz（手动配置）"
        if bandwidth is not None
        else "航迹脉宽解算（1/PW）"
    )
    ok = not problems
    if ok:
        detail = (
            f"{label}：首次截获 {min(first_detections):g}s，"
            f"首次干扰 {min(first_jammings):g}s，"
            f"最大 Noise_J/N {max_js:g} dB，"
            f"带宽 {bandwidth_text}"
        )
    else:
        detail = f"{label}：" + "；".join(dict.fromkeys(problems))
    return _check("行为干扰", ok, detail)


def _cooperative_engagement_check(laydown, rule, evt: EvtSummary | None, files_text: str) -> dict | None:
    if _behavior_field(rule, "macro_key") != "cooperative_engagement":
        return None
    label = _rule_label(rule)
    actors, _ = _selector_names(laydown, _behavior_field(rule, "actor"))
    trigger = _behavior_field(rule, "trigger") or {}
    observers, _ = _selector_names(laydown, _behavior_field(trigger, "observer"))
    if len(actors) != 1 or len(observers) != 1 or actors == observers:
        return _check("行为协同", False, f"{label}：shooter/tracker 必须唯一且不同")
    shooter = next(iter(actors))
    tracker = next(iter(observers))
    if evt is None:
        return _check("行为协同", False, f"{label}：证据不足，缺少 events.evt")

    problems: list[str] = []
    if "guide_to_truth false" not in files_text or "uplink_required true" not in files_text:
        problems.append("工程缺少无完美跟踪器且 uplink_required 的 COOP_MISSILE 构型")
    shooter_radar = [
        row
        for row in evt.detect_attempts
        if row.get("actor") == shooter and row.get("sensor") in {"", "radar", None}
    ] + [
        row
        for row in evt.sensor_events
        if row.get("actor") == shooter and row.get("sensor") in {"", "radar", None}
    ]
    if shooter_radar:
        problems.append("A 机出现雷达探测或开关机事件，未满足全程静默")
    tracker_detections = [
        row for row in evt.detections if row.get("actor") == tracker
    ]
    if not tracker_detections:
        problems.append("B 机没有真实传感器航迹")

    fires = [row for row in evt.fires if row.get("actor") == shooter]
    if not fires:
        problems.append("A 机没有 WEAPON_FIRED")
        return _check("行为协同", False, f"{label}：" + "；".join(problems))
    first_fire = min(fires, key=lambda row: row["time"])
    if not any(row["time"] <= first_fire["time"] for row in tracker_detections):
        problems.append("A 机发射早于 B 机首次探测")

    missiles = {
        name
        for name, type_name in getattr(evt, "platform_types", {}).items()
        if type_name.upper() == "COOP_MISSILE"
    }
    updates = [
        row
        for row in getattr(evt, "track_updates", [])
        if row.get("actor") in missiles
        and str(row.get("source_track_id") or "").startswith(f"{tracker}.")
        and row.get("event") == "LOCAL_TRACK_UPDATED"
    ]
    if len(updates) < 2:
        problems.append(f"导弹仅收到 {len(updates)} 次 B 机上行航迹更新，至少需要 2 次")
    if updates and min(row["time"] for row in updates) < first_fire["time"]:
        problems.append("导弹上行更新早于 A 机发射")

    hits = [
        row
        for row in evt.hits
        if row.get("actor") == shooter
        and row.get("target") == first_fire.get("target")
        and str(row.get("result") or "").upper() in {"KILLED", "DESTROYED"}
    ]
    if not hits:
        problems.append("没有 A 机对发射目标的命中/毁伤事件")
    else:
        hit_time = min(row["time"] for row in hits)
        if updates and max(row["time"] for row in updates) > hit_time:
            problems.append("命中早于最后一次中段上行更新")

    ok = not problems
    if ok:
        detail = (
            f"{label}：{shooter} 雷达静默，{tracker} 首次探测 "
            f"{min(row['time'] for row in tracker_detections):g}s，"
            f"发射 {first_fire['time']:g}s，导弹收到 {len(updates)} 次上行更新，"
            f"命中 {min(row['time'] for row in hits):g}s"
        )
    else:
        detail = f"{label}：" + "；".join(dict.fromkeys(problems))
    return _check("行为协同", ok, detail)


def _message_report_check(laydown, rule, evt: EvtSummary | None) -> dict | None:
    """验收 detect_and_report / periodic_report 的显式发送与接收因果链。"""
    actions = _behavior_field(rule, "actions", []) or []
    send_actions = [
        action for action in actions if _behavior_field(action, "op") == "send_message"
    ]
    if not send_actions:
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if dynamic_actor or not actors:
        return _check("行为通联", False, f"{label}：证据不足，无法解析发送方 actor")
    recipients: set[str] = set()
    for action in send_actions:
        target_sel = _behavior_field(action, "target")
        if target_sel is not None:
            names, dynamic_target = _selector_names(laydown, target_sel)
            if not dynamic_target:
                recipients.update(name for name in names if name not in actors)
    if not recipients:
        return _check("行为通联", False, f"{label}：证据不足，无法解析接收方")
    if evt is None:
        return _check("行为通联", False, f"{label}：证据不足，缺少 events.evt")

    expected_types = {
        re.sub(
            r"[^A-Za-z0-9_]+",
            "_",
            str(_behavior_field(action, "message_type") or "REPORT"),
        ).strip("_").upper()
        for action in send_actions
    }
    tx_rows = [
        row
        for row in evt.messages
        if row.get("direction") == "tx"
        and row.get("actor") in actors
        and str(row.get("type") or "").upper() != "WSF_TRACK_MESSAGE"
        and (
            not expected_types
            or not row.get("type")
            or str(row.get("type") or "").upper() in expected_types
        )
    ]
    tx_numbers = {
        row.get("number")
        for row in tx_rows
        if row.get("number") not in (None, "", 0)
    }
    rx_rows = [
        row
        for row in evt.messages
        if row.get("direction") == "rx"
        and row.get("actor") in recipients
        and (
            (tx_numbers and row.get("number") in tx_numbers)
            or (
                not tx_numbers
                and str(row.get("type") or "").upper() in expected_types
            )
        )
    ]

    problems: list[str] = []
    if not tx_rows:
        problems.append("未观察到发信方 MESSAGE_TRANSMITTED 事件")
    if not rx_rows:
        problems.append("未观察到匹配编号的接收方 MESSAGE_RECEIVED 事件")

    trigger = _behavior_field(rule, "trigger") or {}
    trigger_type = _behavior_field(trigger, "type")
    if tx_rows:
        first_tx = min(float(row["time"]) for row in tx_rows)
        if rx_rows and min(float(row["time"]) for row in rx_rows) < first_tx:
            problems.append("接收时间早于发送时间")
        if trigger_type == "on_time":
            time_sec = _behavior_field(trigger, "time_sec")
            if time_sec is not None and first_tx + 1e-6 < float(time_sec):
                problems.append(
                    f"首次发信 {first_tx:g}s 早于定时阈值 {float(time_sec):g}s"
                )
        elif trigger_type == "on_detect":
            detections = [
                row
                for row in (
                    list(evt.detections)
                    + [item for item in evt.detect_attempts if item.get("detected")]
                )
                if row.get("actor") in actors
            ]
            if not detections:
                problems.append("触发 on_detect 但发信方没有探测事件")
            elif min(float(row["time"]) for row in detections) > first_tx + 1.0:
                problems.append("首次发信早于首次探测")
        elif trigger_type == "on_track_received":
            incoming = [
                row
                for row in evt.messages
                if row.get("direction") == "rx"
                and row.get("actor") in actors
                and float(row["time"]) <= first_tx + 1e-6
            ]
            if not incoming:
                problems.append("触发 on_track_received 但发信前未收到外部航迹消息")
        elif trigger_type == "on_interval":
            interval_sec = _behavior_field(trigger, "interval_sec")
            tx_ticks = len({round(float(row["time"]), 1) for row in tx_rows})
            if (
                interval_sec is not None
                and evt.last_time_sec >= 2.0 * float(interval_sec) + 1.0
                and tx_ticks < 2
            ):
                problems.append(
                    f"周期 {float(interval_sec):g}s 在 {evt.last_time_sec:g}s 内只发信 {tx_ticks} 次，至少应为 2 次"
                )

    ok = not problems
    if ok:
        first_tx = min(float(row["time"]) for row in tx_rows)
        first_rx = min(float(row["time"]) for row in rx_rows)
        tx_ticks = len({round(float(row["time"]), 1) for row in tx_rows})
        detail = (
            f"{label}：发送 {tx_ticks} 轮（首条 {first_tx:g}s），"
            f"接收 {len(rx_rows)} 条（首条 {first_rx:g}s）"
        )
    else:
        detail = f"{label}：" + "；".join(dict.fromkeys(problems))
    return _check("行为通联", ok, detail)


def _detect_jam_fire_check(
    laydown, rule, evt: EvtSummary | None, files_text: str = ""
) -> dict | None:
    """验收 detect_jam_fire：本方必须按探测→干扰→发射顺序执行。"""
    if _behavior_field(rule, "macro_key") != "detect_jam_fire":
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if evt is None or dynamic_actor or not actors:
        return _check("行为时序", False, f"{label}：证据不足，无法解析本方或缺少 evt")
    actions = _behavior_field(rule, "actions", []) or []
    detections = [row for row in evt.detections if row.get("actor") in actors]
    jammings = [row for row in evt.jammings if row.get("jammer") in actors]
    fires = [row for row in evt.fires if row.get("actor") in actors]

    def _resolved_targets() -> set[str]:
        trigger = _behavior_field(rule, "trigger")
        target_selector = _behavior_field(trigger, "target")
        if target_selector is None:
            for action in actions:
                if _behavior_field(action, "op") == "engage_target":
                    target_selector = _behavior_field(action, "target")
                    break
        resolved, dynamic = _selector_names(laydown, target_selector)
        if dynamic:
            resolved = _dynamic_targets(evt, actors)
        return resolved

    if not detections:
        if not fires:
            exemption = _zero_fire_exemption(
                laydown, evt, files_text, actors, _resolved_targets(), _engage_sensors(actions)
            )
            if exemption:
                return _zero_fire_exemption_check("行为时序", label, exemption)
        return _check("行为时序", False, f"{label}：证据不足，本方没有首次探测记录")
    if not jammings:
        return _check("行为时序", False, f"{label}：证据不足，本方没有干扰记录")
    if not fires:
        targets = _resolved_targets()
        exemption = _zero_fire_exemption(
            laydown, evt, files_text, actors, targets, _engage_sensors(actions)
        )
        if exemption:
            return _zero_fire_exemption_check("行为时序", label, exemption)
        verdict, min_km, range_km = _engage_range_verdict(laydown, evt, actors, targets)
        if verdict == "out_of_range":
            return _check(
                "行为时序",
                True,
                f"{label}：物理未进入射程（最近 {min_km:.1f} km > 有效射程 {range_km:g} km，未触发发射）",
                severity="warning",
                code="engagement_out_of_range",
            )
        return _check("行为时序", False, f"{label}：证据不足，本方没有发射记录")
    first_detect = min(row["time"] for row in detections)
    first_jam = min(row["time"] for row in jammings)
    first_fire = min(row["time"] for row in fires)
    problems = []
    if first_jam < first_detect:
        problems.append(f"首次干扰 {first_jam:g}s 早于首次探测 {first_detect:g}s")
    if first_fire < first_jam:
        problems.append(f"首次发射 {first_fire:g}s 早于首次干扰 {first_jam:g}s")
    ok = not problems
    detail = (
        f"{label}：探测 {first_detect:g}s → 干扰 {first_jam:g}s → 发射 {first_fire:g}s"
        if ok
        else f"{label}：" + "；".join(problems)
    )
    return _check("行为时序", ok, detail)


def _per_unit_salvo_check(
    laydown, rule, evt: EvtSummary | None, files_text: str = ""
) -> dict | None:
    """验收 per_unit_salvo：每架实例探测后各发射指定枚数，不得超发或漏发。"""
    if _behavior_field(rule, "macro_key") != "per_unit_salvo":
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if evt is None or dynamic_actor or not actors:
        return _check("行为齐射", False, f"{label}：证据不足，无法解析本方或缺少 evt")
    actions = _behavior_field(rule, "actions", []) or []
    engage_action = next(
        (action for action in actions if _behavior_field(action, "op") == "engage_target"),
        None,
    )
    expected_count = int(_behavior_field(engage_action, "count") or 1)
    detections = [row for row in evt.detections if row.get("actor") in actors]
    fires = [row for row in evt.fires if row.get("actor") in actors]

    def _resolved_targets() -> set[str]:
        trigger = _behavior_field(rule, "trigger")
        target_selector = _behavior_field(trigger, "target")
        if target_selector is None:
            target_selector = _behavior_field(engage_action, "target")
        resolved, dynamic = _selector_names(laydown, target_selector)
        if dynamic:
            resolved = _dynamic_targets(evt, actors)
        return resolved

    if not detections:
        if not fires:
            exemption = _zero_fire_exemption(
                laydown, evt, files_text, actors, _resolved_targets(), _engage_sensors(actions)
            )
            if exemption:
                return _zero_fire_exemption_check("行为齐射", label, exemption)
        return _check("行为齐射", False, f"{label}：证据不足，本方没有探测记录")
    if not fires:
        targets = _resolved_targets()
        exemption = _zero_fire_exemption(
            laydown, evt, files_text, actors, targets, _engage_sensors(actions)
        )
        if exemption:
            return _zero_fire_exemption_check("行为齐射", label, exemption)
        verdict, min_km, range_km = _engage_range_verdict(laydown, evt, actors, targets)
        if verdict == "out_of_range":
            return _check(
                "行为齐射",
                True,
                f"{label}：物理未进入射程（最近 {min_km:.1f} km > 有效射程 {range_km:g} km，未触发发射）",
                severity="warning",
                code="engagement_out_of_range",
            )
        return _check("行为齐射", False, f"{label}：证据不足，本方没有发射记录")
    first_detect = min(row["time"] for row in detections)
    first_fire = min(row["time"] for row in fires)
    per_actor = {name: sum(1 for row in fires if row.get("actor") == name) for name in sorted(actors)}
    problems = []
    if first_fire < first_detect:
        problems.append(f"首次发射 {first_fire:g}s 早于首次探测 {first_detect:g}s")
    mismatched = [
        f"{name} 实际 {cnt} 枚（要求 {expected_count} 枚）"
        for name, cnt in per_actor.items()
        if cnt != expected_count
    ]
    if mismatched:
        problems.append("、".join(mismatched))
    ok = not problems
    summary = "、".join(f"{name}={cnt}" for name, cnt in per_actor.items())
    detail = (
        f"{label}：每架定量齐射 {expected_count} 枚达标（{summary}）"
        if ok
        else f"{label}：" + "；".join(problems)
    )
    return _check("行为齐射", ok, detail)


def _escort_guard_check(
    laydown,
    rule,
    evt: EvtSummary | None,
    air_samples: dict[str, list[dict]] | None,
) -> dict | None:
    """验收 escort_guard：护航机保持在受护 VIP 合理包线内机动伴随。"""
    if _behavior_field(rule, "macro_key") != "escort_guard":
        return None
    label = _rule_label(rule)
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    actions = _behavior_field(rule, "actions", []) or []
    escort_action = next(
        (action for action in actions if _behavior_field(action, "op") == "maneuver_escort"),
        None,
    )
    protect_sel = _behavior_field(escort_action, "protect") if escort_action is not None else None
    if dynamic_actor or not actors or protect_sel is None:
        return _check("行为护航", False, f"{label}：证据不足，缺少 actor 或 protect")
    vips, dynamic_vip = _selector_names(laydown, protect_sel)
    if dynamic_vip or not vips:
        return _check("行为护航", False, f"{label}：证据不足，无法解析受护目标")
    vip = sorted(vips)[0]
    vip_samples = _air_samples_by_name(air_samples, vip)
    if len(vip_samples) < 2:
        return _check("行为护航", False, f"{label}：证据不足，受护目标 {vip} 遥测样本不足")
    problems: list[str] = []
    worst_sep_km = 0.0
    max_disp_m = 0.0
    for actor in sorted(actors):
        samples = _air_samples_by_name(air_samples, actor)
        if len(samples) < 2:
            problems.append(f"{actor} 遥测样本不足（{len(samples)} < 2）")
            continue
        disp = max(_air_distance_m(samples[0], row) for row in samples[1:])
        max_disp_m = max(max_disp_m, disp)
        if disp <= 500.0:
            problems.append(f"{actor} 位移 {disp:.1f} m ≤ 500 m，未伴随机动")
        init_km = _air_distance_m(samples[0], vip_samples[0]) / 1000.0
        max_sep_km = max(
            _air_distance_m(
                row,
                min(
                    vip_samples,
                    key=lambda v: abs(float(v["time"]) - float(row["time"])),
                ),
            )
            for row in samples
        ) / 1000.0
        worst_sep_km = max(worst_sep_km, max_sep_km)
        limit_km = max(120.0, init_km + 60.0)
        if max_sep_km > limit_km:
            problems.append(
                f"{actor} 脱离受护目标 {vip} 最大间距 {max_sep_km:.1f} km > {limit_km:.1f} km"
            )
    ok = not problems
    detail = (
        f"{label}：护航 {'、'.join(sorted(actors))} 伴随 {vip}，最大位移 {max_disp_m:.1f} m，"
        f"最大护航间距 {worst_sep_km:.1f} km"
        if ok
        else f"{label}：" + "；".join(problems)
    )
    return _check("行为护航", ok, detail)


_ATOMIC_ACTION_RE = re.compile(
    r"ATOMIC_ACTION\s+([\d.]+)\s+actor=(\S+)\s+rule=([A-Za-z0-9_]+)\s+op=([A-Za-z0-9_]+)"
)


def _atomic_action_events(mission_output: str) -> list[dict]:
    events: list[dict] = []
    for match in _ATOMIC_ACTION_RE.finditer(mission_output or ""):
        events.append(
            {
                "time": float(match.group(1)),
                "actor": match.group(2),
                "rule": match.group(3),
                "op": match.group(4),
            }
        )
    return events


def _atomic_rule_checks(
    laydown,
    rule,
    evt: EvtSummary | None,
    files_text: str,
    air_samples: dict[str, list[dict]] | None,
    mission_output: str,
) -> list[dict]:
    """L2 原子积木规则验收：按行为动作逐项核对真引擎输出或事件证据。"""
    if _behavior_field(rule, "macro_key") is not None:
        return []
    label = _rule_label(rule)
    rule_id = str(_behavior_field(rule, "id", "") or "")
    actors, dynamic_actor = _selector_names(laydown, _behavior_field(rule, "actor"))
    if dynamic_actor or not actors:
        return [_check("行为原子", False, f"{label}：证据不足，无法解析 actor")]
    actions = _behavior_field(rule, "actions", []) or []
    trigger = _behavior_field(rule, "trigger")
    trigger_type = str(_behavior_field(trigger, "type", "") or "")
    atomic_events = _atomic_action_events(mission_output)
    checks: list[dict] = []

    for action in actions:
        op = str(_behavior_field(action, "op", "") or "")
        if op in {"sensor_on", "sensor_off"} and evt is not None:
            sensor = str(_behavior_field(action, "sensor") or "radar")
            desired = "on" if op == "sensor_on" else "off"
            matched = [
                row
                for row in evt.sensor_events
                if row.get("actor") in actors
                and row.get("sensor") == sensor
                and row.get("state") == desired
            ]
            checks.append(
                _check(
                    "行为原子",
                    bool(matched),
                    f"{label}：{op}({sensor}) "
                    + (f"在 {matched[0]['time']:g}s 生效" if matched else "未观察到传感器状态变更事件"),
                )
            )
        elif op == "jam_on" and evt is not None:
            matched = [row for row in evt.jammings if row.get("jammer") in actors]
            checks.append(
                _check(
                    "行为原子",
                    bool(matched),
                    f"{label}：jam_on "
                    + (f"已触发干扰（{len(matched)} 次）" if matched else "未观察到 JAMMING_ATTEMPT 事件"),
                )
            )
        elif op in {"send_message", "assign_task"}:
            target_sel = _behavior_field(action, "target")
            if target_sel is not None and evt is not None:
                recipients, _ = _selector_names(laydown, target_sel)
                tx = [
                    row
                    for row in evt.messages
                    if row.get("actor") in actors and row.get("direction") == "tx"
                ]
                rx = [
                    row
                    for row in evt.messages
                    if row.get("actor") in recipients and row.get("direction") == "rx"
                ]
                ok = bool(tx and rx)
                checks.append(
                    _check(
                        "行为原子",
                        ok,
                        f"{label}：{op} tx={len(tx)} rx={len(rx)}"
                        if ok
                        else f"{label}：{op} 通联未闭合（tx={len(tx)}, rx={len(rx)}）",
                    )
                )
            elif op == "assign_task":
                hits = [
                    row
                    for row in atomic_events
                    if row["actor"] in actors and row["rule"] == rule_id and row["op"] == "assign_task"
                ]
                checks.append(
                    _check(
                        "行为原子",
                        bool(hits),
                        f"{label}：assign_task 已执行" if hits else f"{label}：未观察到 assign_task 执行证据",
                    )
                )
        elif op in {"jam_off", "cease_fire", "maneuver_evade", "set_speed_profile", "maneuver_orbit"} or (
            op == "set_altitude_profile" and trigger_type != "on_start"
        ):
            hits = [
                row
                for row in atomic_events
                if row["actor"] in actors and row["rule"] == rule_id and row["op"] == op
            ]
            if op == "cease_fire" and hits and evt is not None:
                t_cease = hits[0]["time"]
                late_fires = [
                    row
                    for row in evt.fires
                    if row.get("actor") in actors and float(row.get("time", 0.0)) > t_cease + 1.0
                ]
                ok = not late_fires
                detail = (
                    f"{label}：cease_fire 在 {t_cease:g}s 生效且之后无发射"
                    if ok
                    else f"{label}：cease_fire 在 {t_cease:g}s 触发后仍发射 {len(late_fires)} 次"
                )
                checks.append(_check("行为原子", ok, detail))
                continue
            ok = bool(hits)
            if not ok and op == "maneuver_evade" and air_samples:
                # 若遥测样本显示大角度转向，也可作为机动证据
                for actor in actors:
                    rows = _air_samples_by_name(air_samples, actor)
                    if len(rows) >= 2 and any(
                        _heading_change_deg(rows[0], r) >= 45.0 for r in rows[1:]
                    ):
                        ok = True
                        break
            checks.append(
                _check(
                    "行为原子",
                    ok,
                    f"{label}：{op} 已在仿真中执行（{len(hits)} 次）"
                    if ok
                    else f"{label}：未观察到 {op} 执行证据（ATOMIC_ACTION 缺失）",
                )
            )
    return checks


def evaluate_behaviors(
    laydown,
    evt: EvtSummary | None,
    files_text: str,
    air_samples: dict[str, list[dict]] | None = None,
    mission_output: str = "",
) -> list[dict]:
    """按行为 IR 与最终工程、evt 做确定性因果验收。

    检查顺序固定为声明顺序；同一规则内依次检查目标、时序、开关机、低空剖面、
    长僚协同与机动。缺少事件或无法解析选择器时明确记为证据不足，不用空集合充当通过。
    """
    checks: list[dict] = []
    for rule in _behavior_field(laydown, "behaviors", []) or []:
        for check in (
            _engage_target_check(laydown, rule, evt, files_text),
            _counterattack_check(laydown, rule, evt, files_text),
            _detect_jam_fire_check(laydown, rule, evt, files_text),
            _per_unit_salvo_check(laydown, rule, evt, files_text),
            _emcon_check(laydown, rule, evt, files_text),
            _low_altitude_check(laydown, rule, files_text),
            _dynamic_sead_check(laydown, rule, evt),
            _cooperative_engagement_check(laydown, rule, evt, files_text),
            _message_report_check(laydown, rule, evt),
            _escort_guard_check(laydown, rule, evt, air_samples),
            *_wingman_cover_checks(laydown, rule, evt, air_samples),
            *_atomic_rule_checks(laydown, rule, evt, files_text, air_samples, mission_output),
        ):
            if check is not None:
                checks.append(check)
    terrain_check = _terrain_masking_check(laydown, evt, files_text)
    if terrain_check is not None:
        checks.append(terrain_check)
    # 动态保持检查不在此挂载：纯部署态无行为编译时本函数不会被调用，
    # 由 build.py 独立调用 _formation_holding_check（Slice 3.1）
    return checks


def evaluate(
    contract: ScenarioContract,
    files_text: str,
    evt: EvtSummary | None,
) -> tuple[list[dict], dict]:
    """按契约生成确定性检查项并汇总运行证据。

    Args:
        contract: 需求契约。
        files_text: 生成文件全部文本，用于读 end_time 和声明。
        evt: 解析后的事件摘要；没有 evt 时传 None。

    Returns:
        检查项列表与精简后的证据字典。
    """
    checks: list[dict] = []

    if contract.duration_sec is not None:
        parsed = parse_end_time(files_text)
        if parsed is None:
            checks.append(_check("仿真时长", False, "工程中没有找到 end_time"))
        else:
            actual, line = parsed
            checks.append(
                _check(
                    "仿真时长",
                    # 留 0.5 秒容差，吸收浮点输出与单位换算误差
                    actual + 0.5 >= contract.duration_sec,
                    f"要求 {contract.duration_sec:g}s，实际 {actual:g}s（{line}）",
                )
            )

    expected_sides = contract.expected_sides
    if expected_sides:
        # 阵营从工程文本检查而不是 evt：没有交战事件时 evt 里也可能没有平台记录
        declared = {m.group(1).lower() for m in SIDE_RE.finditer(files_text)}
        missing = sorted(expected_sides - declared)
        checks.append(
            _check("阵营覆盖", not missing, "缺少阵营：" + ", ".join(missing) if missing else "阵营齐全")
        )

    if contract.expected_platform_count:
        # platform_type 定义不算实例，这里只数 platform <名称> <类型> 行
        actual = len(PLATFORM_INSTANCE_RE.findall(files_text))
        checks.append(
            _check(
                "平台数量",
                actual >= contract.expected_platform_count,
                f"要求至少 {contract.expected_platform_count} 个 platform 实例，实际 {actual}",
            )
        )

    normalized = re.sub(r"\s+", " ", files_text.lower())
    required_domains = {
        platform.domain for platform in contract.platforms if platform.domain in DOMAIN_HINTS
    }
    if required_domains:
        missing_domains = sorted(
            domain
            for domain in required_domains
            if not any(_contains_marker(normalized, hint) for hint in DOMAIN_HINTS[domain])
        )
        checks.append(
            _check(
                "平台域",
                not missing_domains,
                "缺少平台域标记：" + ", ".join(missing_domains)
                if missing_domains
                else "平台域标记齐全",
            )
        )

    sensor_types = " ".join(SENSOR_DEF_RE.findall(files_text)).lower()
    weapon_types = " ".join(WEAPON_DEF_RE.findall(files_text)).lower()
    # 卫星载荷渲染为对地几何传感器（§20 抽象）：其声明族由 geo 定义满足，
    # 空间平台的传感器描述单独按 geo 存在性裁决，不与地面传感器类型混判（B-1）
    space_sensor_descriptions = [
        s for p in contract.platforms if p.domain == "space" for s in p.sensors
    ]
    for label, hints, descriptions, types_text, any_type in (
        (
            "传感器",
            SENSOR_HINTS,
            [s for p in contract.platforms if p.domain != "space" for s in p.sensors],
            sensor_types,
            sensor_types,
        ),
        (
            "武器",
            WEAPON_HINTS,
            [w for p in contract.platforms for w in p.weapons],
            weapon_types,
            weapon_types,
        ),
    ):
        required = _required_equipment(descriptions, hints)
        if not required and not (label == "传感器" and space_sensor_descriptions):
            continue
        missing_terms = []
        for term, markers in required.items():
            # “传感器/武器”这种泛化描述，只要存在同类定义就算满足
            if term in {"传感器", "武器"} and any_type:
                continue
            if not any(_contains_marker(types_text, marker) for marker in markers):
                missing_terms.append(term)
        if label == "传感器" and space_sensor_descriptions and "geometric" not in types_text:
            for term in _required_equipment(space_sensor_descriptions, hints):
                if term not in missing_terms:
                    missing_terms.append(term)
        checks.append(
            _check(
                f"装备:{label}",
                not missing_terms,
                "缺少：" + "、".join(missing_terms)
                if missing_terms
                else (
                    "已包含 " + "、".join(required)
                    if required
                    else "卫星几何传感器已挂载"
                ),
            )
        )

    if contract.expectations:
        if evt is None:
            # 契约有事件要求却没有任何 evt，先记一条总失败，再逐项记缺失
            checks.append(_check("事件证据", False, "契约要求交战事件，但没有生成 output/*.evt 或文件为空"))
        for expectation in contract.expectations:
            if evt is None:
                checks.append(
                    _check(
                        f"事件:{expectation.kind}",
                        False,
                        f"缺少事件证据（要求至少 {expectation.min_count} 次）",
                    )
                )
                continue
            count = _expectation_count(expectation, evt)
            target = expectation.target_side or "任意"
            actor = expectation.actor_side or "任意"
            checks.append(
                _check(
                    f"事件:{expectation.kind}",
                    count >= expectation.min_count,
                    f"{actor}→{target} 要求≥{expectation.min_count}，evt 实际 {count}",
                )
            )

    # 只保留验收需要的字段与关键事件计数，避免把整份 evt 明细写进留痕
    terminal_events = (
        list(evt.hits)
        + [
            miss
            for miss in evt.misses
            if miss.get("miss_distance_m") is not None
            and miss["miss_distance_m"] <= TERMINAL_MISS_DISTANCE_M
        ]
        if evt
        else []
    )
    evidence = {
        "evt_present": evt is not None,
        "evt_path": evt.path if evt else "",
        "last_time_sec": evt.last_time_sec if evt else 0.0,
        "counts": {k: evt.counts.get(k, 0) for k in EVENT_KEYS} if evt else {},
        "detections": len(evt.detections) if evt else 0,
        "bm_cues": len(evt.bm_cues) if evt else 0,
        "bm_assignments": len(evt.bm_assignments) if evt else 0,
        "bm_statuses": len(evt.bm_statuses) if evt else 0,
        "fire_requests": len(evt.fire_requests) if evt else 0,
        "fires": len(evt.fires) if evt else 0,
        "hits": len(evt.hits) if evt else 0,
        "misses": len(evt.misses) if evt else 0,
        "terminal_hits": len(terminal_events),
        "kills": len(evt.kills) if evt else 0,
        "sensor_events": len(evt.sensor_events) if evt else 0,
        "jammings": len(evt.jammings) if evt else 0,
        "messages": len(evt.messages) if evt else 0,
        "detect_attempts": len(evt.detect_attempts) if evt else 0,
        # 真正探测到的次数与窗口：卫星过顶覆盖只能靠这三个值验证
        "detected_attempts": evt.detected_attempts if evt else 0,
        "terrain_masked_attempts": evt.terrain_masked_attempts if evt else 0,
        "attempts_by_actor": dict(evt.attempts_by_actor) if evt else {},
        # 按平台归属的明细：链闭合要判“是哪一方的链路在哪个环节断掉”，
        # 只有总数时只能判“全场景有没有”，分不清阵营
        "detections_by_actor": (
            dict(Counter(row["actor"] for row in evt.detections)) if evt else {}
        ),
        "fires_by_actor": (
            dict(Counter(row["actor"] for row in evt.fires)) if evt else {}
        ),
        # 目标维度证据用于识别“发射了但打错对象”和“探测与射手不一致”
        "detections_by_target": (
            dict(Counter(row["target"] for row in evt.detections)) if evt else {}
        ),
        "fires_by_target": (
            dict(Counter(row["target"] for row in evt.fires)) if evt else {}
        ),
        "messages_by_actor": (
            dict(
                Counter(
                    row["actor"] for row in evt.messages if row["direction"] == "tx"
                )
            )
            if evt
            else {}
        ),
        "first_detected_sec": evt.first_detected_sec if evt else None,
        "last_detected_sec": evt.last_detected_sec if evt else None,
        "receiver_lla": evt.receiver_lla if evt else None,
        # 三个标量指标：进 checkpoint 也不占体积，但能支撑指标型验收
        # 每次到达末端包线的飞行时间：间瞄要 10 s 以上，直瞄是秒级；用它区分两种弹道
        "indirect_flights": _flight_times(evt.fires, terminal_events) if evt else [],
        "indirect_flights_by_actor": (
            _flight_times_by_actor(evt.fires, terminal_events) if evt else {}
        ),
        "max_detect_range_km": (
            round(max((r["range_km"] or 0.0 for r in evt.detect_attempts), default=0.0), 3)
            if evt
            else 0.0
        ),
        "max_jammer_js_db": (
            round(max((r["js_db"] or 0.0 for r in evt.jammings), default=0.0), 2)
            if evt
            else 0.0
        ),
        "comm_delivery_ratio": _delivery_ratio(evt.messages) if evt else 0.0,
        # 探测成功率：干扰是否真正压制住雷达，只能看这个比值的变化
        "detect_attempt_rate": (
            round(
                sum(1 for a in evt.detect_attempts if a["detected"])
                / len(evt.detect_attempts),
                3,
            )
            if evt and evt.detect_attempts
            else None
        ),
    }
    return checks, evidence
