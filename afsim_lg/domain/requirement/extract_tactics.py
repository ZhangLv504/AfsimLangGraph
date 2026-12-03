"""受控战术词条与能力边界事实抽取。"""

import re

from afsim_lg.domain.requirement.common import role_at, source_ref
from afsim_lg.domain.requirement.model import TacticFact
from afsim_lg.domain.requirement.vocab import EXPLICIT_ALTITUDE_RE, nearest_side
from afsim_lg.domain.tactics import CONTROLLED_TACTIC_REGEXES, TACTIC_MACROS


MEMBER_SLOT_RE = re.compile(r"(长机|僚机)")


def _tactic_value(raw: str, macro_key: str, alias: str, start: int) -> dict:
    """把现行战术归一化所需的槽位、高度剖面与抑制事实绑定到词条。"""
    if macro_key == "low_alt_penetration":
        altitude = EXPLICIT_ALTITUDE_RE.search(raw)
        if altitude is None:
            return {"altitude_profile": "low", "suppressed": False}
        return {
            "altitude_profile": "low",
            "suppressed": True,
            "suppression_reason": "explicit_altitude",
            "altitude_m": float(altitude.group(1)),
        }
    value: dict = {}
    context = raw[max(0, start - 12) : start + len(alias) + 12]
    if macro_key == "wingman_cover" or "僚机" in context:
        value["member_roles"] = ["leader", "wingman"]
        value["actor_slot"] = "wingman"
    if "长机" in context:
        value["target_slot"] = "leader"
    return value


def extract_tactics(raw: str) -> list[TacticFact]:
    """按受控词表记录战术短语，并补足后续 Pass 所需的确定事实。"""
    facts: list[TacticFact] = []
    for macro in TACTIC_MACROS:
        for alias in macro.aliases:
            start = raw.lower().find(alias.lower())
            if start >= 0:
                side, side_span = nearest_side(raw, start)
                role = role_at(raw, start)
                facts.append(
                    TacticFact(
                        key=macro.key,
                        alias=alias,
                        tier=macro.tier,
                        grounding_level=macro.grounding_level,
                        side=side,
                        role_key=role.key if role else None,
                        value=_tactic_value(raw, macro.key, alias, start),
                        ref=source_ref(raw, start, start + len(alias)),
                        side_ref=source_ref(raw, *side_span) if side_span else None,
                    )
                )
    slot_match = MEMBER_SLOT_RE.search(raw)
    if slot_match is not None:
        # 旧 Pass 只认第一个“长机/僚机”及其前方最近阵营；独立成事实，
        # 避免受控宏别名（如“长僚协同”）扩大 Stage 1 的槽位作用域。
        side, side_span = nearest_side(raw, slot_match.start())
        role = role_at(raw, slot_match.start())
        facts.append(
            TacticFact(
                key="leader_wingman_slots",
                alias=slot_match.group(1),
                tier=1,
                grounding_level="exact",
                side=side,
                role_key=role.key if role else None,
                value={"member_roles": ["leader", "wingman"]},
                ref=source_ref(raw, slot_match.start(), slot_match.end()),
                side_ref=source_ref(raw, *side_span) if side_span else None,
            )
        )
    for key, pattern in CONTROLLED_TACTIC_REGEXES:
        macro = next(item for item in TACTIC_MACROS if item.key == key)
        for match in pattern.finditer(raw):
            start, end = match.span()
            overlapping = [
                fact
                for fact in facts
                if fact.key != "leader_wingman_slots"
                and fact.ref.start < end
                and start < fact.ref.end
            ]
            if overlapping:
                if all(
                    fact.key == key and fact.ref.start >= start and fact.ref.end <= end
                    for fact in overlapping
                ):
                    facts = [fact for fact in facts if fact not in overlapping]
                else:
                    continue
            side, side_span = nearest_side(raw, start)
            role = role_at(raw, start)
            alias = match.group(0)
            facts.append(
                TacticFact(
                    key=key,
                    alias=alias,
                    tier=macro.tier,
                    grounding_level=macro.grounding_level,
                    side=side,
                    role_key=role.key if role else None,
                    value=_tactic_value(raw, key, alias, start),
                    ref=source_ref(raw, start, end),
                    side_ref=source_ref(raw, *side_span) if side_span else None,
                )
            )
    return sorted(facts, key=lambda fact: fact.ref.start)
