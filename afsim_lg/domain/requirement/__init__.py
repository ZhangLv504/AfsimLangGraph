"""需求事实 v2 的稳定导出名；类型导入不触发抽取器。"""

from importlib import import_module

__all__ = [
    "FormationFact",
    "IadsFact",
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

_EXPORTS = {
    "REQUIREMENT_SPEC_SYSTEM": (".extract_units", "REQUIREMENT_SPEC_SYSTEM"),
    "aggregate_unit_counts": (".extract_units", "aggregate_unit_counts"),
    "extract_requirement_spec": (".extractor", "extract_requirement_spec"),
    "write_requirement_spec": (".extractor", "write_requirement_spec"),
    "FormationFact": (".model", "FormationFact"),
    "IadsFact": (".model", "IadsFact"),
    "RequirementSpec": (".model", "RequirementSpec"),
    "RequirementSpecPayload": (".model", "RequirementSpecPayload"),
    "SourceRef": (".model", "SourceRef"),
    "UnitFact": (".model", "UnitFact"),
    "UnitFactPayload": (".model", "UnitFactPayload"),
}


def __getattr__(name: str):
    if name not in _EXPORTS:
        raise AttributeError(name)
    module, attribute = _EXPORTS[name]
    value = getattr(import_module(module, __name__), attribute)
    globals()[name] = value
    return value
