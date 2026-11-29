"""需求事实 v2 的稳定导出名。"""

from afsim_lg.domain.requirement.extract_units import REQUIREMENT_SPEC_SYSTEM, aggregate_unit_counts
from afsim_lg.domain.requirement.extractor import extract_requirement_spec, write_requirement_spec
from afsim_lg.domain.requirement.model import (
    RequirementSpec,
    RequirementSpecPayload,
    SourceRef,
    UnitFact,
    UnitFactPayload,
)

__all__ = [
    "REQUIREMENT_SPEC_SYSTEM",
    "RequirementSpec",
    "RequirementSpecPayload",
    "SourceRef",
    "UnitFact",
    "UnitFactPayload",
    "aggregate_unit_counts",
    "extract_requirement_spec",
    "write_requirement_spec",
]
