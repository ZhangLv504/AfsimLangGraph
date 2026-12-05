"""行为片段与需求事件顺序检查。"""

from afsim_lg.domain.rules.equipment import FIRE_EQUIPMENT
from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.behavior import EDIT_PLATFORM_RE
from afsim_lg.laydown.render import resolve_routes
from afsim_lg.domain.rules.geometry import _point_distance
from afsim_lg.domain.rules.equipment import _fire_range_km
from afsim_lg.domain.rules.geometry import _instance_points
import re
from afsim_lg.acceptance.function_checks import _arm_only_without_emitter
from afsim_lg.acceptance.checks import _check


def _behavior_checks(
    fragment: str, main_text: str, evidence: dict, requirement: str
) -> list[dict]:
    """检查行为片段是否落到了真实平台、并且真的产生了需求要求的事件。

    片段语法合法不等于生效：模型的 `edit platform` 可能指向不存在的实例，
    也可能写了 `Fire` 但条件永远不满足。只有需求明确要求开火/干扰时才判
    对应事件，否则模型多写一个不触发的 `Fire(` 不该让整轮失败。
    """
    checks: list[dict] = []
    instances = set(
        re.findall(r"(?mi)^\s*platform\s+([A-Za-z_][A-Za-z0-9_]*)\s", main_text)
    )
    edited = sorted({match.group(1) for match in EDIT_PLATFORM_RE.finditer(fragment)})
    if edited:
        missing = [name for name in edited if name not in instances]
        checks.append(
            _check(
                "行为目标",
                not missing,
                f"工程里没有 {'、'.join(missing)}" if missing else f"编辑了 {'、'.join(edited)}",
            )
        )
    if "Fire(" in fragment and any(
        word in requirement for word in ("发射", "开火", "攻击", "打击", "交战")
    ):
        fires = evidence.get("fires") or 0
        checks.append(
            _check("行为开火", fires > 0, f"片段要求开火，实际发射 {fires} 次")
        )
    if "StartJamming(" in fragment and any(
        word in requirement for word in ("干扰", "压制")
    ):
        jammings = evidence.get("jammings") or 0
        checks.append(
            _check("行为干扰", jammings > 0, f"片段要求干扰，实际 {jammings} 次")
        )
    return checks


# 事件时序：需求里这些词出现的先后，就是要求的事件顺序
SEQUENCE_ACTIONS = (    ("radar", ("发现", "探测", "搜索", "侦察", "识别")),
    ("jam", ("干扰", "压制")),
    ("fire", ("发射", "开火", "打击", "攻击", "拦截")),
    ("kill", ("摧毁", "击落", "命中")),
)


SEQUENCE_LABELS = {"radar": "探测", "jam": "干扰", "fire": "发射", "kill": "摧毁"}


_NEGATED_ACTION_PREFIX_RE = re.compile(
    r"(?:不|无|未|禁|免|关闭|禁用)(?:携带|挂载|配备|装备|开启|使用|实施|进行|发射)?\s*$"
)


def _first_positive_action_pos(text: str, word: str) -> int:
    start_idx = 0
    while True:
        pos = text.find(word, start_idx)
        if pos < 0:
            return -1
        clause_start = max(
            (text.rfind(sep, 0, pos) for sep in ("，", "。", "；", ";", "\n")),
            default=-1,
        ) + 1
        prefix = text[max(clause_start, pos - 6) : pos]
        if not _NEGATED_ACTION_PREFIX_RE.search(prefix):
            return pos
        start_idx = pos + len(word)


def _requirement_sequence(requirement: str) -> list[str]:
    """按需求原文里关键词出现的先后，提取事件顺序（去重相邻重复）。

    Args:
        requirement: 用户原始需求。

    Returns:
        形如 `["radar", "jam", "fire"]` 的动作序列。
    """
    hits: list[tuple[int, str]] = []
    for key, words in SEQUENCE_ACTIONS:
        positions = [
            pos
            for word in words
            if (pos := _first_positive_action_pos(requirement, word)) >= 0
        ]
        if positions:
            hits.append((min(positions), key))
    chain: list[str] = []
    for _, key in sorted(hits):
        if not chain or chain[-1] != key:
            chain.append(key)
    return chain


def _first_event_time(summary, key: str) -> float | None:
    """某类事件的首次发生时间；没有事件返回 None。"""
    events = {
        "radar": summary.detections,
        "jam": summary.jammings,
        "fire": summary.fires,
        "kill": summary.kills,
    }.get(key) or []
    return events[0]["time"] if events else None


def _fire_within_envelope(laydown: Laydown) -> bool:
    """敌方是否已进入火力平台的交战范围（决定“发射”是不是本该发生）。"""
    fire_platforms = [
        platform
        for platform in laydown.platforms
        if set(FIRE_EQUIPMENT) & set(platform.equipment)
    ]
    if not fire_platforms:
        return False
    if _arm_only_without_emitter(laydown, fire_platforms):
        return False
    points = _instance_points(laydown, resolve_routes(laydown))
    nearest = min(
        (
            _point_distance(first[2], first[3], second[2], second[3])
            for index, first in enumerate(points)
            for second in points[index + 1 :]
            if first[0] != second[0]
        ),
        default=float("inf"),
    )
    weapon_range = max(_fire_range_km(platform) for platform in fire_platforms)
    return nearest <= weapon_range


def _sequence_checks(
    requirement: str, summary, laydown: Laydown | None = None
) -> list[dict]:
    """检查需求里声明的先后关系是否真的成立。

    部署态只关心“有没有发生”，含行为的需求往往还要求顺序，比如“雷达发现后
    才发射”“先干扰再发射”。这里按需求里关键词的出现顺序取动作链，再用事件
    时间戳做最小验证，不追求覆盖所有时序表达。

    Args:
        requirement: 用户原始需求。
        summary: `parse_evt` 的结果。
        laydown: 部署结构，用于判断“发射”是否本来就不该发生。

    Returns:
        检查项列表（0 或 1 项）。
    """
    chain = _requirement_sequence(requirement)
    if summary is None or len(chain) < 2:
        return []
    times = {key: _first_event_time(summary, key) for key in chain}
    # 敌方在射程外时本来就不该发射：把它从链条里摘掉，而不是整条放弃
    if (
        times.get("fire") is None
        and laydown is not None
        and not _fire_within_envelope(laydown)
    ):
        chain = [key for key in chain if key != "fire"]
    if len(chain) < 2:
        return []
    ordered_text = "→".join(SEQUENCE_LABELS[key] for key in chain)
    missing = [key for key in chain if times[key] is None]
    if missing:
        labels = "、".join(SEQUENCE_LABELS[key] for key in missing)
        return [
            _check("事件顺序", False, f"要求 {ordered_text}，但缺少{labels}事件")
        ]
    detail = "，".join(
        f"首次{SEQUENCE_LABELS[key]} {times[key]:g}s" for key in chain
    )
    ordered = all(
        times[first] <= times[second] for first, second in zip(chain, chain[1:])
    )
    return [_check("事件顺序", ordered, detail)]
