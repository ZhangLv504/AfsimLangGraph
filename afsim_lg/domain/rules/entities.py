"""把既有部署事实确定性投影为 Laydown v2 关系实体。"""

from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.roles import IADS_ROLES
from afsim_lg.laydown.schema import (
    AreaSpec,
    GeoPoint,
    GroupSpec,
    Laydown,
    NetworkSpec,
    PlatformSpec,
    PolygonArea,
    platform_instance_names,
)


def _closed_patrol_points(platform):
    route = platform.route
    if len(route) < 4:
        return []
    first, last = route[0], route[-1]
    if abs(first.lat - last.lat) > 1e-4 or abs(first.lon - last.lon) > 1e-4:
        return []
    points = []
    seen = set()
    for point in route[:-1]:
        key = (round(point.lat, 6), round(point.lon, 6))
        if key in seen:
            continue
        seen.add(key)
        points.append(GeoPoint(lat=point.lat, lon=point.lon))
    return points if len(points) >= 3 else []


def _iads_names(laydown: Laydown) -> set[str]:
    names: set[str] = set()
    for mission in laydown.missions:
        if mission.iads is None:
            continue
        chain = mission.iads
        names.update(
            {
                chain.commander,
                chain.battalion,
                chain.early_warning_radar,
                chain.acquisition_radar,
                chain.tracking_radar,
                chain.launcher,
                chain.target,
            }
        )
        if chain.neutral_target is not None:
            names.add(chain.neutral_target)
    return names


def _project_v2_entities_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """保留显式实体，重建可由现有平台和 Spec 推导的实体。"""
    iads_names = _iads_names(laydown)
    laydown.groups = [item for item in laydown.groups if item.source != "derived"]
    laydown.networks = [item for item in laydown.networks if item.source != "derived"]
    laydown.areas = [item for item in laydown.areas if item.source != "derived"]
    laydown.missions = [item for item in laydown.missions if item.source != "derived"]

    group_names = {item.name for item in laydown.groups}
    derived_by_platform: dict[str, GroupSpec] = {}
    deferred_children: list[PlatformSpec] = []
    for platform in laydown.platforms:
        # 混编营子声明不单独成组：其实例归入营级首组声明的组（B-3）
        if getattr(platform, "org_parent_platform", None):
            deferred_children.append(platform)
            continue
        instances = platform_instance_names(platform)
        if len(instances) < 2 and not platform.member_roles:
            continue
        name = f"{platform.name}_group"
        if name in group_names:
            continue
        layout = getattr(platform, "layout", None)
        leader_index = getattr(platform, "formation_leader_index", 0) if layout is not None else 0
        leader = (
            instances[leader_index]
            if 0 <= leader_index < len(instances) and (platform.member_roles or len(instances) > 1)
            else instances[0]
            if platform.member_roles or len(instances) > 1
            else None
        )
        group = GroupSpec(
            name=name,
            members=list(instances),
            leader=leader,
            formation=layout.shape if layout is not None else "line",
            spacing_km=platform.spacing_km,
            spacing_bearing_deg=platform.spacing_bearing_deg,
            source="derived",
        )
        laydown.groups.append(group)
        derived_by_platform[platform.name] = group
        group_names.add(name)
    for platform in deferred_children:
        parent_name = platform.org_parent_platform
        group = derived_by_platform.get(parent_name)
        if group is None:
            parent = next((p for p in laydown.platforms if p.name == parent_name), None)
            if parent is None:
                continue
            parent_instances = platform_instance_names(parent)
            parent_layout = getattr(parent, "layout", None)
            group = GroupSpec(
                name=f"{parent.name}_group",
                members=list(parent_instances),
                leader=parent_instances[0] if parent_instances else None,
                formation=parent_layout.shape if parent_layout is not None else "line",
                spacing_km=parent.spacing_km,
                spacing_bearing_deg=parent.spacing_bearing_deg,
                source="derived",
            )
            laydown.groups.append(group)
            derived_by_platform[parent_name] = group
            group_names.add(group.name)
        for instance in platform_instance_names(platform):
            if instance not in group.members:
                group.members.append(instance)

    network_names = {item.name for item in laydown.networks}
    for side in laydown.sides:
        members = [
            platform.name
            for platform in laydown.of_side(side)
            if platform.name not in iads_names
            and platform.role not in IADS_ROLES
            and ("comm" in platform.equipment or platform.commander)
        ]
        if not members:
            continue
        name = f"{side}_network"
        if name in network_names:
            continue
        commanders = [
            platform.name
            for platform in laydown.of_side(side)
            if platform.commander and platform.name in members
        ]
        laydown.networks.append(
            NetworkSpec(
                name=name,
                members=members,
                kind="datalink",
                commander=commanders[0] if commanders else None,
                source="derived",
            )
        )
        network_names.add(name)

    patrol = next(
        (
            fact
            for fact in spec.motion
            if fact.kind == "patrol" and fact.value.get("suppress_turn") is not True
        ),
        None,
    )
    if patrol is None:
        laydown.link_behaviors_to_entities()
        return
    area_names = {item.name for item in laydown.areas}
    for platform in laydown.platforms:
        if patrol.side is not None and platform.side != patrol.side:
            continue
        if patrol.role_key is not None and platform.role != patrol.role_key:
            continue
        points = _closed_patrol_points(platform)
        if not points:
            continue
        name = f"{platform.name}_patrol"
        if name in area_names:
            continue
        laydown.areas.append(
            AreaSpec(
                name=name,
                kind="patrol",
                geometry=PolygonArea(points=points),
                source="derived",
            )
        )
        area_names.add(name)
    laydown.link_behaviors_to_entities()
