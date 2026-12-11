"""RequirementSpec v2 影子抽取编排。"""

from pathlib import Path

from afsim_lg.domain.requirement.extract_capability import extract_capability_flags
from afsim_lg.domain.requirement.extract_loadout import (
    extract_equipment,
    extract_sensing,
    extract_weapon_models,
    extract_weapon_params,
)
from afsim_lg.domain.requirement.extract_motion_timing import extract_motion, extract_timing
from afsim_lg.domain.requirement.extract_organization_orbit import (
    extract_organization,
    extract_orbit,
)
from afsim_lg.domain.requirement.extract_residual import extract_residual
from afsim_lg.domain.requirement.extract_scene import extract_positions, extract_relations, extract_sides
from afsim_lg.domain.requirement.extract_formation import extract_formation
from afsim_lg.domain.requirement.extract_iads import extract_iads
from afsim_lg.domain.requirement.extract_tactics import extract_tactics
from afsim_lg.domain.requirement.extract_units import extract_model_units, extract_units
from afsim_lg.domain.requirement.model import RequirementSpec
from afsim_lg.domain.requirement.raw import extract_platform_count_hint
from afsim_lg.ports.model import ModelGateway


def _safe_extract(fn, *args, default):
    """子抽取器异常隔离：单项提取异常时回退默认值，保留其余事实。"""
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001 - 容错隔离单个子抽取器
        return default


def extract_requirement_spec(
    requirement: str, *, gateway: ModelGateway | None = None
) -> tuple[RequirementSpec, str]:
    """抽取完整影子事实；默认确定性，显式 gateway 才启用模型单位增强。"""
    units, error = (
        extract_model_units(requirement, gateway)
        if gateway is not None
        else extract_units(requirement)
    )
    capability_flags = extract_capability_flags(requirement)
    spec = RequirementSpec(
        raw=requirement,
        units=units,
        sides=_safe_extract(extract_sides, requirement, default=[]),
        positions=_safe_extract(extract_positions, requirement, units, default=[]),
        relations=_safe_extract(extract_relations, requirement, default=[]),
        formation=_safe_extract(extract_formation, requirement, default=[]),
        equipment=_safe_extract(extract_equipment, requirement, default=[]),
        weapon_params=_safe_extract(extract_weapon_params, requirement, default=[]),
        weapon_models=_safe_extract(lambda r, u: extract_weapon_models(r, units=u), requirement, units, default=[]),
        motion=_safe_extract(extract_motion, requirement, default=[]),
        timing=_safe_extract(extract_timing, requirement, default=[]),
        organization=_safe_extract(extract_organization, requirement, default=[]),
        orbit=_safe_extract(extract_orbit, requirement, default=[]),
        sensing=_safe_extract(extract_sensing, requirement, default=[]),
        tactics=_safe_extract(extract_tactics, requirement, default=[]),
        iads=_safe_extract(extract_iads, requirement, default=[]),
        capability_flags=capability_flags,
        platform_count_hint=_safe_extract(
            extract_platform_count_hint, requirement, capability_flags, default=None
        ),
    )
    residual = _safe_extract(extract_residual, requirement, spec, default=[])
    return RequirementSpec.model_validate({**spec.model_dump(), "residual": [item.model_dump() for item in residual]}), error


def write_requirement_spec(spec: RequirementSpec, path: Path) -> None:
    """只写影子文件；不修改 Laydown、manifest 或任何检查项。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(spec.model_dump_json(indent=1), encoding="utf-8")
