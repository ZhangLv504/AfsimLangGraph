"""未被其他事实类别认领的子句残差。"""

from afsim_lg.domain.requirement.common import source_ref
from afsim_lg.domain.requirement.model import RequirementSpec, ResidualFact
from afsim_lg.laydown.capability import split_clauses


def extract_residual(raw: str, spec: RequirementSpec) -> list[ResidualFact]:
    """按来源区间消费事实，保留完全未认领的子句。"""
    spans = [fact.ref for field in spec.summary() for fact in getattr(spec, field)]
    facts: list[ResidualFact] = []
    for clause in split_clauses(raw):
        start, end = clause.span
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
