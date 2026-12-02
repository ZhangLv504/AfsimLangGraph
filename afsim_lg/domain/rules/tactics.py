"""Stage 1 战术归一化：长僚槽位与低空高度剖面。"""

import re

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.schema import Laydown


def _tactic_side(requirement: str, index: int) -> str | None:
    """取战术短语之前最近声明的阵营；没有明确阵营时不猜。"""
    prefix = requirement[:index]
    matches = list(re.finditer(r"(红方|我方|蓝方|敌方|绿方|白方)", prefix))
    if not matches:
        return None
    return {
        "红方": "red",
        "我方": "red",
        "蓝方": "blue",
        "敌方": "blue",
        "绿方": "green",
        "白方": "white",
    }[matches[-1].group(1)]


def _apply_tactics(laydown: Laydown, requirement: str) -> None:
    """Legacy 原文实现，仅用于对照测试，不进入 Pipeline 调用图。"""
    role_match = re.search(r"(长机|僚机)", requirement)
    member_side = (
        _tactic_side(requirement, role_match.start()) if role_match else None
    )
    low = re.search(r"(低空突防|超低空突防|低空渗透)", requirement)
    low_side = None
    if low and not re.search(
        r"(?:高度|altitude)\s*(?:为|是)?\s*\d+(?:\.\d+)?\s*(?:米|m)\b",
        requirement,
        re.IGNORECASE,
    ):
        low_side = _tactic_side(requirement, low.start())
    _apply_tactic_values(laydown, member_side, low_side)


def _apply_tactics_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按结构化战术事实补槽位与高度剖面，不读取需求原文。"""
    member_fact = next(
        (
            fact
            for fact in spec.tactics
            if fact.key == "leader_wingman_slots"
            and fact.value.get("member_roles") == ["leader", "wingman"]
        ),
        None,
    )
    low_facts = [fact for fact in spec.tactics if fact.key == "low_alt_penetration"]
    low_fact = low_facts[0] if low_facts else None
    suppressed = any(fact.value.get("suppressed") is True for fact in low_facts)
    _apply_tactic_values(
        laydown,
        member_fact.side if member_fact else None,
        low_fact.side if low_fact and not suppressed else None,
    )


def _apply_tactic_values(
    laydown: Laydown, member_side: str | None, low_side: str | None
) -> None:
    """原文与 Spec 共用的应用核心，冻结作用域与 auto_notes 文案。"""
    for platform in laydown.platforms:
        if (
            platform.domain != "air"
            or platform.count != 2
            or platform.member_roles
            or member_side is None
            or platform.side != member_side
        ):
            continue
        platform.member_roles = ["leader", "wingman"]
        note = f"{platform.name} 双机槽位归一化为 leader/wingman"
        if note not in laydown.auto_notes:
            laydown.auto_notes.append(note)

    if low_side is None:
        return
    for platform in laydown.platforms:
        if platform.domain != "air" or platform.side != low_side:
            continue
        platform.altitude_profile = "low"
        note = f"{platform.name} 低空突防按低空剖面近似（无 DTED）"
        if note not in laydown.auto_notes:
            laydown.auto_notes.append(note)
