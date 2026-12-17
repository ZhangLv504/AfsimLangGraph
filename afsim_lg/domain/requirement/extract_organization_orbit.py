"""编制与轨道事实抽取。"""

import re

from afsim_lg.domain.requirement.common import source_ref
from afsim_lg.domain.requirement.model import CompanyGroupFact, OrganizationFact, OrbitFact
from afsim_lg.domain.requirement.raw import (
    CN_NUMBERS,
    SPACE_ALT_AFTER_RE,
    SPACE_ALT_BEFORE_RE,
    SPACE_ALT_RANGE_RE,
    SPACE_APOGEE_RE,
    SPACE_BURN_DV_RE,
    SPACE_BURN_RE,
    SPACE_ECC_RE,
    SPACE_GEO_LON_RE,
    SPACE_GEO_RE,
    SPACE_INCL_RE,
    SPACE_PERIGEE_RE,
    SPACE_POINT_CJK_RE,
    SPACE_POINT_RE,
    SPACE_TLE_RE,
    _side_before,
)
from afsim_lg.laydown.organization import (
    mixed_battalion_span,
    plan_mixed_battalion,
    plan_organizations,
)

# 混编营占位跨度后紧跟的“每连 N 辆/台/门/部”：只在同一句内认领，不跨标点句界。
_PER_COMPANY_AFTER_RE = re.compile(
    r"[ \t，,]*每(?:个)?连\s*(?:装备|配属|编有|有)?\s*"
    r"(\d+|[一二两三四五六七八九十]+)\s*(?:辆|门|台|部)"
)


def _per_company_after(raw: str, end: int) -> tuple[int, int] | None:
    """返回 mixed 跨度后同句“每连 N 辆”的（新终点, 每连数量）；没有则 None。"""
    match = _PER_COMPANY_AFTER_RE.match(raw, end)
    if match is None:
        return None
    value_text = match.group(1)
    value = int(value_text) if value_text.isdigit() else CN_NUMBERS.get(value_text)
    if not value:
        return None
    return match.end(), value


def extract_organization(raw: str) -> list[OrganizationFact]:
    """复用现行编成计划，保留来源区间。"""
    facts: list[OrganizationFact] = []
    for plan in plan_organizations(raw, _side_before):
        start, end = plan.span
        facts.append(
            OrganizationFact(
                side=plan.side,
                role_key=plan.role_key,
                branch=plan.branch,
                brigades=plan.brigades,
                battalions=plan.battalions,
                companies=plan.companies,
                per_company=plan.per_company,
                mixed=False,
                ref=source_ref(raw, start, end),
            )
        )
    # 显式分连混编营（B-3 MVP）：带连数组成；其余混编跨度保持占位事实供软拦报告
    mixed_plan = plan_mixed_battalion(raw, _side_before)
    if mixed_plan is not None:
        start, end = mixed_plan.span
        facts.append(
            OrganizationFact(
                side=mixed_plan.side,
                role_key="mixed",
                branch=mixed_plan.battalion_word,
                brigades=0,
                battalions=1,
                companies=mixed_plan.total_companies,
                per_company=mixed_plan.per_company,
                mixed=True,
                company_groups=[
                    CompanyGroupFact(
                        branch=group.branch,
                        role_key=group.role_key,
                        companies=group.companies,
                    )
                    for group in mixed_plan.groups
                ],
                ref=source_ref(raw, start, end),
            )
        )
        return facts
    mixed = mixed_battalion_span(raw)
    if mixed:
        start, end, _ = mixed
        per_company = 1
        # 占位事实只覆盖“N 个合成营”，紧随其后的“每连 N 辆”同属该编制描述；
        # 不纳入跨度会让该子句在 Spec 残差里重复出现（g81），也丢失每连数量。
        trailing = _per_company_after(raw, end)
        if trailing is not None:
            end, per_company = trailing
        facts.append(
            OrganizationFact(
                side=_side_before(raw, start) or "red",
                role_key="mixed",
                branch="混编",
                brigades=0,
                battalions=1,
                companies=1,
                per_company=per_company,
                mixed=True,
                ref=source_ref(raw, start, end),
            )
        )
    return facts


def extract_orbit(raw: str) -> list[OrbitFact]:
    """抽取卫星轨道参数，不补默认值。"""
    if (
        not any(
            word in raw
            for word in (
                "卫星", "空间", "轨道", "TLE", "地球同步", "近地点", "远地点",
                "倾角", "变轨", "偏心率",
            )
        )
        and not SPACE_GEO_RE.search(raw)
        and not SPACE_TLE_RE.search(raw)
    ):
        return []
    facts: list[OrbitFact] = []
    point_matches = sorted(
        (*SPACE_POINT_RE.finditer(raw), *SPACE_POINT_CJK_RE.finditer(raw)),
        key=lambda item: item.start(),
    )
    for point in point_matches:
        sub_value: dict[str, object] = {
            "lat": float(point.group(1)),
            "lon": float(point.group(2)),
        }
        side = _side_before(raw, point.start())
        if side:
            sub_value["side"] = side
        facts.append(
            OrbitFact(
                kind="subpoint",
                value=sub_value,
                ref=source_ref(raw, point.start(), point.end()),
            )
        )
    altitude = SPACE_ALT_AFTER_RE.search(raw) or SPACE_ALT_BEFORE_RE.search(raw)
    if altitude:
        facts.append(
            OrbitFact(
                kind="altitude",
                value={"altitude_km": float(altitude.group(1))},
                ref=source_ref(raw, altitude.start(), altitude.end()),
            )
        )
    inclination = SPACE_INCL_RE.search(raw)
    if inclination:
        facts.append(
            OrbitFact(
                kind="inclination",
                value={"inclination_deg": float(inclination.group(1))},
                ref=source_ref(raw, inclination.start(), inclination.end()),
            )
        )
    altitude_range = SPACE_ALT_RANGE_RE.search(raw)
    if altitude_range:
        low, high = sorted((float(altitude_range.group(1)), float(altitude_range.group(2))))
        for kind, value in (("perigee", low), ("apogee", high)):
            facts.append(
                OrbitFact(
                    kind=kind,
                    value={"altitude_km": value},
                    ref=source_ref(raw, altitude_range.start(), altitude_range.end()),
                )
            )
    for kind, pattern in (("perigee", SPACE_PERIGEE_RE), ("apogee", SPACE_APOGEE_RE)):
        for match in pattern.finditer(raw):
            facts.append(
                OrbitFact(
                    kind=kind,
                    value={"altitude_km": float(match.group(1))},
                    ref=source_ref(raw, match.start(), match.end()),
                )
            )
    eccentricity = SPACE_ECC_RE.search(raw)
    if eccentricity:
        facts.append(
            OrbitFact(
                kind="eccentricity",
                value={"eccentricity": float(eccentricity.group(1))},
                ref=source_ref(raw, eccentricity.start(), eccentricity.end()),
            )
        )
    tle_matches = list(SPACE_TLE_RE.finditer(raw))
    for first, second in zip(tle_matches, tle_matches[1:]):
        first_text = first.group(0).strip()
        second_text = second.group(0).strip()
        if first_text.startswith("1 ") and second_text.startswith("2 ") and 65 <= len(first_text) <= 72:
            facts.append(
                OrbitFact(
                    kind="tle",
                    value={"lines": [first_text, second_text]},
                    ref=source_ref(raw, first.start(), second.end()),
                )
            )
            break
    if SPACE_GEO_RE.search(raw):
        geo = SPACE_GEO_RE.search(raw)
        facts.append(
            OrbitFact(
                kind="geo_longitude",
                value={"geo": True},
                ref=source_ref(raw, geo.start(), geo.end()),
            )
        )
        longitude = SPACE_GEO_LON_RE.search(raw)
        if longitude:
            facts.append(
                OrbitFact(
                    kind="geo_longitude",
                    value={"longitude_deg": float(longitude.group(1)) * (-1 if longitude.group(2).startswith("西") else 1)},
                    ref=source_ref(raw, longitude.start(), longitude.end()),
                )
            )
    burn = SPACE_BURN_RE.search(raw)
    delta_v = SPACE_BURN_DV_RE.search(raw)
    if burn and delta_v:
        facts.append(
            OrbitFact(
                kind="burn",
                value={"time_sec": float(burn.group(1)), "delta_v_mps": float(delta_v.group(1))},
                ref=source_ref(raw, burn.start(), delta_v.end()),
            )
        )
    return facts
