"""受控战术词条与能力边界事实抽取。"""

from afsim_lg.domain.requirement.common import source_ref
from afsim_lg.domain.requirement.model import CapabilityFlagFact, TacticFact
from afsim_lg.domain.tactics import TACTIC_MACROS
from afsim_lg.laydown.capability import scan


def extract_tactics(raw: str) -> list[TacticFact]:
    """按受控词表记录战术短语。"""
    facts: list[TacticFact] = []
    for macro in TACTIC_MACROS:
        for alias in macro.aliases:
            start = raw.lower().find(alias.lower())
            if start >= 0:
                facts.append(
                    TacticFact(
                        key=macro.key,
                        alias=alias,
                        tier=macro.tier,
                        grounding_level=macro.grounding_level,
                        ref=source_ref(raw, start, start + len(alias)),
                    )
                )
    return sorted(facts, key=lambda fact: fact.ref.start)


def extract_capability_flags(raw: str) -> list[CapabilityFlagFact]:
    """直接复用现行能力扫描结果，保证边界口径一致。"""
    return [
        CapabilityFlagFact(
            status=item.status,
            category=item.category,
            blocking=item.blocking,
            reason=item.reason,
            ref=source_ref(raw, item.span[0], item.span[1]),
        )
        for item in scan(raw).items
    ]
