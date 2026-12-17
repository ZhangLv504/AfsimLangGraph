"""未被其他事实类别认领的子句残差。"""

import re

from afsim_lg.domain.requirement.common import source_ref
from afsim_lg.domain.requirement.model import RequirementSpec, ResidualFact
from afsim_lg.domain.requirement.vocab import BEHAVIOR_CLAUSE_PATTERNS, EXPLICIT_WAYPOINT_RE
from afsim_lg.laydown.capability import split_clauses

_TACTICAL_ACTION_RE = re.compile(
    r"(攻击|打击|发射|开火|干扰|静默|上报|发送|掩护|护航|拦截|迎击|反击|协同(?!巡逻))"
)


def extract_residual(raw: str, spec: RequirementSpec) -> list[ResidualFact]:
    """按来源区间消费事实，保留完全未认领或行为信号未覆盖的子句。"""
    spans = [
        ref
        for field in spec.summary()
        for fact in getattr(spec, field)
        for ref in (fact.ref, *(getattr(fact, "param_refs", ()) or ()))
    ]
    tactic_spans = [fact.ref for fact in spec.tactics]
    unclaimed = list(raw)
    for ref in tactic_spans:
        unclaimed[ref.start : ref.end] = " " * (ref.end - ref.start)
    behavior_text = "".join(unclaimed)
    facts: list[ResidualFact] = []
    for clause in split_clauses(raw):
        start, end = clause.span
        chunk = behavior_text[start:end]
        is_pure_waypoint = bool(
            EXPLICIT_WAYPOINT_RE.search(raw[start:end])
            and not _TACTICAL_ACTION_RE.search(chunk)
        )
        if not is_pure_waypoint and any(
            pattern.search(chunk)
            for pattern in BEHAVIOR_CLAUSE_PATTERNS
        ):
            facts.append(
                ResidualFact(
                    text=raw[start:end],
                    kind="behavior",
                    ref=source_ref(raw, start, end),
                )
            )
            continue
        if any(ref.start < end and start < ref.end for ref in spans):
            continue
        facts.append(
            ResidualFact(
                text=raw[start:end],
                kind=clause.kind,
                ref=source_ref(raw, start, end),
            )
        )
    return facts
