"""编制规则：按需求中的旅、营、连结构覆写平台。"""

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.rules.quantities import (
    _organization_plans,
    _organization_plans_from_spec,
    _side_before,
)
from afsim_lg.laydown.organization import OrgPlan, plan_organizations
from afsim_lg.laydown.roles import role_by_key, role_by_name
from afsim_lg.laydown.schema import Laydown, PlatformSpec

def _organization_plans(requirement: str) -> list[OrgPlan]:
    """需求里的编成计划（阵营 + 兵种 + 营/连/每连数量）。

    独立成函数是为了让数量核对、能力边界与归一化三处用同一份口径——三处
    各写一套正则，迟早出现“边界放行但数量按错的基数核对”的分裂。

    Args:
        requirement: 用户原始需求。

    Returns:
        编成计划列表；没有可识别编成时为空。
    """
    return plan_organizations(requirement, _side_before)


def _apply_organization(laydown: Laydown, requirement: str) -> None:
    """按需求里的编成覆写平台数量，并记下“每连几辆”。

    “1 个装甲营下辖 3 个坦克连，每连 3 辆”一共 9 辆，而模型通常只写
    `count: 3`（把连数当车数）。这里用确定性解析的结果覆盖总数，同时记下
    连级结构，供渲染层生成 `command_chain`。

    同一（阵营, 兵种）出现多个平台声明时逐个吸收到第一个：编成已经把总数
    定死，多出来的声明只会让数量对不上。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    plans = _organization_plans(requirement)
    if not plans:
        return
    for plan in plans:
        role = role_by_key(plan.role_key)
        if role is None:
            continue
        matches = [
            platform
            for platform in laydown.platforms
            if platform.side == plan.side
            and platform.domain != "space"
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if matches:
            target = matches[0]
            for extra in matches[1:]:
                laydown.auto_notes.append(
                    f"{extra.name} 与 {target.name} 同属{plan.branch}编制，合并计入 {plan.total} 辆"
                )
                laydown.platforms.remove(extra)
        else:
            # 需求明确写了几营几连，模型一个平台都没给时按编成补一个
            target = PlatformSpec(
                name=f"{plan.side}_{plan.role_key}",
                side=plan.side,
                role=plan.role_key,
                domain=role.domain,
                count=plan.total,
            )
            laydown.platforms.append(target)
            laydown.auto_notes.append(
                f"模型未声明{plan.branch}编制，按需求补出 {plan.total} 辆"
            )
        if target.count != plan.total:
            laydown.auto_notes.append(
                f"{target.name} 按编制取 {plan.total} 辆（{plan.detail()}，模型给 {target.count}）"
            )
            target.count = plan.total
        if target.role != plan.role_key:
            laydown.auto_notes.append(
                f"{target.name} 角色按编制取 {plan.role_key}（模型给 {target.role or '空'}）"
            )
            target.role = plan.role_key
        target.org_unit = plan.branch
        target.org_companies = plan.companies if plan.battalions else 0
        target.org_battalions = plan.battalions_per_brigade
        target.org_per_unit = plan.per_company


# R3.3：编制归一化只读取 RequirementSpec；原文 helper 保留给能力边界与 legacy。
def _apply_organization_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """Spec 版编制覆写；数量、角色、组织字段与说明文案保持不变。"""
    plans = _organization_plans_from_spec(spec)
    if not plans:
        return
    for plan in plans:
        role = role_by_key(plan.role_key)
        if role is None:
            continue
        matches = [
            platform
            for platform in laydown.platforms
            if platform.side == plan.side
            and platform.domain != "space"
            and (role_by_key(platform.role) or role_by_name(platform.name)) is role
        ]
        if matches:
            target = matches[0]
            for extra in matches[1:]:
                laydown.auto_notes.append(
                    f"{extra.name} 与 {target.name} 同属{plan.branch}编制，合并计入 {plan.total} 辆"
                )
                laydown.platforms.remove(extra)
        else:
            # 需求明确写了几营几连，模型一个平台都没给时按编成补一个
            target = PlatformSpec(
                name=f"{plan.side}_{plan.role_key}",
                side=plan.side,
                role=plan.role_key,
                domain=role.domain,
                count=plan.total,
            )
            laydown.platforms.append(target)
            laydown.auto_notes.append(
                f"模型未声明{plan.branch}编制，按需求补出 {plan.total} 辆"
            )
        if target.count != plan.total:
            laydown.auto_notes.append(
                f"{target.name} 按编制取 {plan.total} 辆（{plan.detail()}，模型给 {target.count}）"
            )
            target.count = plan.total
        if target.role != plan.role_key:
            laydown.auto_notes.append(
                f"{target.name} 角色按编制取 {plan.role_key}（模型给 {target.role or '空'}）"
            )
            target.role = plan.role_key
        target.org_unit = plan.branch
        target.org_companies = plan.companies if plan.battalions else 0
        target.org_battalions = plan.battalions_per_brigade
        target.org_per_unit = plan.per_company
