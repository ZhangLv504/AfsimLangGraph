"""解析与归一化共用的平台总数提示，验收层不读取原文。"""

import re

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.extract_iads import extract_iads
from afsim_lg.domain.rules.quantities import (
    COUNT_EXCLUDES,
    COUNT_RE,
    CN_NUMBERS,
    _side_before,
)
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.organization import plan_organizations


def _platform_count_hint(requirement: str) -> int:
    if re.search(
        r"(?:各|分别)\s*(?:为|是|有)?\s*(?:\d+|[一二两三四五六七八九十])\s*"
        r"(?:架|艘|辆|台|部|门|枚)",
        requirement,
    ):
        return 0
    if any(fact.complete for fact in extract_iads(requirement)):
        return 0
    if scan(requirement).has_org_or_vehicle or plan_organizations(requirement, _side_before):
        return 0
    total = 0
    for match in COUNT_RE.finditer(requirement):
        tail = requirement[match.end() : match.end() + 2]
        if any(word in tail for word in COUNT_EXCLUDES):
            continue
        lead = requirement[max(0, match.start() - 3) : match.start()]
        if any(word in lead for word in ("每批", "每波", "每次", "其中", "前者", "后者")):
            continue
        raw = match.group(1)
        total += int(raw) if raw.isdigit() else CN_NUMBERS[raw]
    return total


def _platform_count_hint_from_spec(spec: RequirementSpec) -> int:
    """读取抽取层固化的总数提示，不重新解释原文。"""
    return spec.platform_count_hint or 0
