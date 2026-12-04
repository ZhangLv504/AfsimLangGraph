"""武器型号事实 → 弹载导引头参数。

需求写了具体武器型号（如 PL-15、AIM-120C）时，才把资产库里的主动雷达
导引头参数绑到对应阵营的导弹平台；没写型号的想定完全保持原 perfect
tracker 行为，避免默认改动。
"""

from afsim_lg.assets import default_weapon_catalog
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.laydown.schema import Laydown, SeekerParams

# 只有这些族会挂到 MISSILE 模板上；arm/tbm 有独立模板，暂不参与
_FIRE_FAMILIES = frozenset({"aam", "sam", "arm", "tbm", "atgm"})


def _apply_weapon_models_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按需求点名的武器型号给对应阵营的导弹平台绑定导引头参数。

    只绑定主动雷达导引头；半主动、红外、激光型号只留 note，不改变制导。
    同阵营多型号时取第一个与该平台火力族匹配的事实，不猜测。
    """
    if not spec.weapon_models:
        return
    catalog = default_weapon_catalog()
    if not len(catalog):
        return
    by_side: dict[str | None, list] = {}
    for fact in spec.weapon_models:
        by_side.setdefault(fact.side, []).append(fact)
    for platform in laydown.platforms:
        facts = by_side.get(platform.side) or by_side.get(None) or []
        if not facts:
            continue
        families = {str(item) for item in platform.equipment} & _FIRE_FAMILIES
        if not families:
            continue
        chosen = next(
            (fact for fact in facts if fact.weapon_family in families), None
        )
        if chosen is None:
            continue
        weapon = catalog.get(chosen.weapon_key)
        if weapon is None:
            continue
        seeker = weapon.active_radar_seeker
        if seeker is None:
            laydown.auto_notes.append(
                f"{platform.name} 的武器型号 {chosen.label} 没有主动雷达导引头，保持当前制导"
            )
            continue
        if seeker.range_km is None or seeker.frequency_mhz is None:
            laydown.auto_notes.append(
                f"{platform.name} 的武器型号 {chosen.label} 导引头参数不完整，保持当前制导"
            )
            continue
        platform.weapon_seeker = SeekerParams(
            model_key=weapon.key,
            label=chosen.label,
            kind=seeker.kind,
            range_km=seeker.range_km,
            frequency_mhz=seeker.frequency_mhz,
            band_mhz=seeker.band_mhz,
            power_w=seeker.power_w,
            scan_interval_sec=seeker.scan_interval_sec,
            resolution_angle_deg=seeker.resolution_angle_deg,
        )
        laydown.auto_notes.append(
            f"{platform.name} 按需求型号 {chosen.label} 绑定主动雷达导引头"
            f"（截获 {seeker.range_km:g} km，{seeker.frequency_mhz:g} MHz）"
        )


__all__ = ["_apply_weapon_models_spec"]
