"""轨道规则：卫星星下点、圆轨道、椭圆轨道、TLE 与变轨。"""

import math
import re

from afsim_lg.assets import default_catalog
from afsim_lg.domain.requirement import RequirementSpec
from afsim_lg.domain.requirement.raw import _side_before
from afsim_lg.laydown.render import EARTH_RADIUS_KM
from afsim_lg.laydown.schema import (
    DEFAULT_ORBIT_ALT_KM,
    DEFAULT_ORBIT_INCL_DEG,
    Laydown,
    Waypoint,
)

# 需求里的“高度 N 公里”与“倾角 N 度”：卫星轨道参数，两种语序都认
SPACE_ALT_AFTER_RE = re.compile(r"(?:轨道)?高度\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")


SPACE_ALT_BEFORE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:公里|千米|km)\s*(?:轨道)?高度")


SPACE_INCL_RE = re.compile(r"倾角\s*(\d+(?:\.\d+)?)\s*(?:度|°)")


# 星下点：只认“34 度北 119 度东”与“北纬 34 度 东经 119 度”两种写法
SPACE_POINT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*度\s*北\s*[，,、\s]*(\d+(?:\.\d+)?)\s*度\s*东"
)


SPACE_POINT_CJK_RE = re.compile(
    r"北纬\s*(\d+(?:\.\d+)?)\s*度\s*[，,、\s]*东经\s*(\d+(?:\.\d+)?)\s*度"
)


# 同步/静止轨道：高度与倾角由轨道力学定死（35786 km、i≈0），需求只能改定点经度
SPACE_GEO_RE = re.compile(
    r"(地球同步|地球静止|同步轨道|静止轨道|(?<![A-Za-z0-9])GEO(?![A-Za-z0-9]))",
    re.IGNORECASE,
)


SPACE_GEO_ALT_KM = 35786.0


# 定点经度：“定点在 110 度东”“定点于 110 度东经上空”。必须带“定点/位于”
# 前缀，否则会把普通星下点的“119 度东”也当成定点经度
SPACE_GEO_LON_RE = re.compile(
    r"(?:定点|固定|定位|位于|在)\s*(?:于)?\s*(\d+(?:\.\d+)?)\s*(?:度|°)\s*"
    r"(东经|西经|东|西)(?:上空|附近|定点)?"
)


# 椭圆轨道：近地点/远地点高度、偏心率，以及“高度 A 到 B 公里”的区间写法
SPACE_PERIGEE_RE = re.compile(r"近地点(?:高度)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")


SPACE_APOGEE_RE = re.compile(r"远地点(?:高度)?\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)")


SPACE_ECC_RE = re.compile(r"偏心率\s*([01](?:\.\d+)?)")


SPACE_ALT_RANGE_RE = re.compile(
    r"高度\s*(\d+(?:\.\d+)?)\s*(?:到|至|~|-|—)\s*(\d+(?:\.\d+)?)\s*(?:公里|千米|km)"
)


# 两行根数：需求里直接粘两行（第 1 行以 “1 NNNNN” 开头，第 2 行以 “2 NNNNN”）
SPACE_TLE_RE = re.compile(
    r"^\s*(1 [0-9]{5}[A-Z].{20,}|2 [0-9]{5}\s.{20,})\s*$", re.MULTILINE
)


# 单次变轨：时刻与速度增量，两句可以挨着也可以分开写
SPACE_BURN_RE = re.compile(
    r"(?:第|在|于)?\s*(\d+(?:\.\d+)?)\s*(?:秒|s)\s*(?:时|时刻)?\s*"
    r"(?:执行|进行|实施|开始|点火)?\s*(?:一次)?变轨"
)


SPACE_BURN_DV_RE = re.compile(
    r"(?:速度增量|Δv|delta[-_ ]?v)\s*(?:为|是|=)?\s*(\d+(?:\.\d+)?)\s*"
    r"(?:米每秒|米/秒|m/s)",
    re.IGNORECASE,
)


# 多颗卫星按经度均布：5 度一条，避免同型多星叠在同一个星下点
SPACE_SPACING_DEG = 5.0


def _apply_orbits(laydown: Laydown, requirement: str) -> None:
    """把卫星的星下点、轨道参数与变轨落到结构上。

    卫星与飞机/舰船的根本差别是“位置”有两层：星下点在地面，平台本体在
    500 km 以上。这里只负责星下点（route 只留一个点）与几个轨道标量，初速
    由渲染层按活力公式与倾角换算。

    三种轨道来源，优先级从高到低：

    1. **两行根数**：需求里粘了两行 TLE 原文，星下点由根数与历元决定，
       不再接受“某地上空”的坐标（两者只能取一个）；
    2. **同步/静止轨道**：高度 35786 km、倾角 0 由轨道力学定死，需求只能
       改定点经度；
    3. **星下点 + 高度/倾角**：默认圆轨道；给了近地点/远地点或偏心率时
       转成椭圆，近地点速度仍由渲染层用活力公式算。

    Args:
        laydown: 部署结构，就地修改。
        requirement: 用户原始需求。
    """
    tle_pair: list[str] = []
    tle_lines = [line.strip() for line in SPACE_TLE_RE.findall(requirement)]
    for index in range(len(tle_lines) - 1):
        first, second = tle_lines[index], tle_lines[index + 1]
        if first.startswith("1 ") and second.startswith("2 ") and 65 <= len(first) <= 72:
            tle_pair = [first, second]
            break
    geo = bool(SPACE_GEO_RE.search(requirement))
    geo_lon_match = SPACE_GEO_LON_RE.search(requirement) if geo else None
    alt_match = SPACE_ALT_AFTER_RE.search(requirement) or SPACE_ALT_BEFORE_RE.search(
        requirement
    )
    incl_match = SPACE_INCL_RE.search(requirement)
    point_matches = sorted(
        (
            *SPACE_POINT_RE.finditer(requirement),
            *SPACE_POINT_CJK_RE.finditer(requirement),
        ),
        key=lambda item: item.start(),
    )
    side_points: dict[str, tuple[float, float]] = {}
    for match in point_matches:
        side = _side_before(requirement, match.start())
        if side and side not in side_points:
            side_points[side] = (float(match.group(1)), float(match.group(2)))
    point_match = point_matches[0] if point_matches else None
    # 椭圆的两种写法：近/远地点高度，或“高度 A 到 B 公里”的区间；也可以只给偏心率
    perigee_match = SPACE_PERIGEE_RE.search(requirement)
    apogee_match = SPACE_APOGEE_RE.search(requirement)
    alt_range = SPACE_ALT_RANGE_RE.search(requirement)
    ecc_match = SPACE_ECC_RE.search(requirement)
    want_peri: float | None = None
    want_apo: float | None = None
    if alt_range:
        want_peri, want_apo = sorted(
            (float(alt_range.group(1)), float(alt_range.group(2)))
        )
    elif perigee_match and apogee_match:
        want_peri = float(perigee_match.group(1))
        want_apo = float(apogee_match.group(1))
    want_ecc = float(ecc_match.group(1)) if ecc_match else 0.0
    burn_match = SPACE_BURN_RE.search(requirement)
    burn_dv_match = SPACE_BURN_DV_RE.search(requirement)
    _apply_orbit_values(
        laydown,
        tle_pair=tle_pair,
        geo=geo,
        geo_lon=(
            float(geo_lon_match.group(1))
            * (-1 if geo_lon_match.group(2).startswith("西") else 1)
            if geo_lon_match
            else None
        ),
        altitude_km=float(alt_match.group(1)) if alt_match else None,
        inclination_deg=float(incl_match.group(1)) if incl_match else None,
        point=(
            (float(point_match.group(1)), float(point_match.group(2)))
            if point_match
            else None
        ),
        side_points=side_points,
        perigee_km=want_peri,
        apogee_km=want_apo,
        eccentricity=want_ecc,
        burn_sec=float(burn_match.group(1)) if burn_match else None,
        burn_dv_mps=float(burn_dv_match.group(1)) if burn_dv_match else None,
    )


def _apply_orbits_spec(laydown: Laydown, spec: RequirementSpec) -> None:
    """按需求事实应用卫星轨道，不读取原文。"""
    facts = spec.orbit
    tle_pair: list[str] = []
    for fact in facts:
        if fact.kind != "tle":
            continue
        lines = fact.value.get("lines")
        if (
            isinstance(lines, list)
            and len(lines) >= 2
            and isinstance(lines[0], str)
            and isinstance(lines[1], str)
            and lines[0].startswith("1 ")
            and lines[1].startswith("2 ")
            and 65 <= len(lines[0]) <= 72
        ):
            tle_pair = list(lines[:2])
            break
    geo = any(
        fact.kind == "geo_longitude" and fact.value.get("geo") is True
        for fact in facts
    )
    geo_lon = next(
        (
            float(fact.value["longitude_deg"])
            for fact in facts
            if fact.kind == "geo_longitude" and "longitude_deg" in fact.value
        ),
        None,
    )
    subpoints = [fact for fact in facts if fact.kind == "subpoint"]
    point_fact = subpoints[0] if subpoints else None
    side_points: dict[str, tuple[float, float]] = {}
    for fact in subpoints:
        side = fact.value.get("side")
        if side and side not in side_points:
            side_points[side] = (float(fact.value["lat"]), float(fact.value["lon"]))
    altitude_fact = next((fact for fact in facts if fact.kind == "altitude"), None)
    inclination_fact = next((fact for fact in facts if fact.kind == "inclination"), None)
    perigee_fact = next((fact for fact in facts if fact.kind == "perigee"), None)
    apogee_fact = next((fact for fact in facts if fact.kind == "apogee"), None)
    eccentricity_fact = next(
        (fact for fact in facts if fact.kind == "eccentricity"), None
    )
    burn_fact = next((fact for fact in facts if fact.kind == "burn"), None)
    # 与原文规则一致：近地点和远地点必须成对；高度区间由抽取层排在同名前。
    want_peri = (
        float(perigee_fact.value["altitude_km"])
        if perigee_fact is not None and apogee_fact is not None
        else None
    )
    want_apo = (
        float(apogee_fact.value["altitude_km"])
        if perigee_fact is not None and apogee_fact is not None
        else None
    )
    _apply_orbit_values(
        laydown,
        tle_pair=tle_pair,
        geo=geo,
        geo_lon=geo_lon,
        altitude_km=(
            float(altitude_fact.value["altitude_km"])
            if altitude_fact is not None
            else None
        ),
        inclination_deg=(
            float(inclination_fact.value["inclination_deg"])
            if inclination_fact is not None
            else None
        ),
        point=(
            (float(point_fact.value["lat"]), float(point_fact.value["lon"]))
            if point_fact is not None
            else None
        ),
        side_points=side_points,
        perigee_km=want_peri,
        apogee_km=want_apo,
        eccentricity=(
            float(eccentricity_fact.value["eccentricity"])
            if eccentricity_fact is not None
            else 0.0
        ),
        burn_sec=float(burn_fact.value["time_sec"]) if burn_fact else None,
        burn_dv_mps=float(burn_fact.value["delta_v_mps"]) if burn_fact else None,
    )


def _asset_orbit_for(platform):
    """读取资产库中的有效轨道参数；boundary_default / missing 一律视为无效回退。"""
    asset_key = getattr(platform, "asset_key", None)
    if not asset_key:
        return None
    catalog = default_catalog()
    if asset_key not in catalog:
        return None
    orbit = catalog.get(asset_key).orbit
    if orbit is None or orbit.fallback is not None:
        return None
    return orbit


def _apply_orbit_values(
    laydown: Laydown,
    *,
    tle_pair: list[str],
    geo: bool,
    geo_lon: float | None,
    altitude_km: float | None,
    inclination_deg: float | None,
    point: tuple[float, float] | None,
    side_points: dict[str, tuple[float, float]] | None = None,
    perigee_km: float | None,
    apogee_km: float | None,
    eccentricity: float,
    burn_sec: float | None,
    burn_dv_mps: float | None,
) -> None:
    """原文与 Spec 共用的轨道应用核心，冻结优先级、默认值和留痕文案。"""
    for platform in laydown.platforms:
        if platform.domain != "space":
            continue
        if tle_pair:
            platform.orbit_tle = list(tle_pair)
            # 根数已经定义整条轨道，模型另填的椭圆/变轨参数必须清掉，
            # 否则验收会拿模型编的“远地点 12000 km”去卡一颗 540 km 的星
            platform.orbit_ecc = 0.0
            platform.orbit_apo_alt_km = None
            platform.orbit_burn_sec = None
            platform.orbit_burn_dv_mps = None
            # 倾角直接从第二行第 9–16 列读：不读的话倾角检查会拿默认 90 度
            # 去卡一颗 28 度的哈勃轨道，把正确的根数判成错误
            try:
                platform.orbit_incl_deg = float(tle_pair[1][8:16])
            except ValueError:
                pass
            laydown.auto_notes.append(
                f"{platform.name} 按两行根数部署（{tle_pair[0][2:7].strip()}），"
                f"星下点由根数与历元决定，倾角 {platform.orbit_incl_deg:g} 度"
            )
            continue
        if geo:
            # 同步轨道必须落在赤道面上；定点经度取需求，缺省沿用模型给的点
            lon = (
                geo_lon
                if geo_lon is not None
                else (platform.route[0].lon if platform.route else 120.0)
            )
            platform.route = [Waypoint(lat=0.0, lon=lon)]
            laydown.auto_notes.append(
                f"{platform.name} 按地球同步轨道部署，定点 {lon:g}E"
            )
        elif (effective_point := (side_points or {}).get(platform.side, point)) is not None:
            lat, lon = effective_point
            waypoint = Waypoint(lat=lat, lon=lon)
            if platform.route:
                old = platform.route[0]
                if abs(old.lat - lat) > 0.01 or abs(old.lon - lon) > 0.01:
                    laydown.auto_notes.append(
                        f"{platform.name} 星下点按需求取 {lat:g}N/{lon:g}E"
                        f"（模型给 {old.lat:g}/{old.lon:g}）"
                    )
            platform.route = [waypoint]
        elif not platform.route:
            # 需求没给坐标时用任务区默认点，并留痕，避免卫星没有初始状态
            platform.route = [Waypoint(lat=30.0, lon=120.0)]
            laydown.auto_notes.append(
                f"{platform.name} 未给星下点坐标，按默认任务区 30N/120E 生成"
            )
        elif len(platform.route) > 1:
            platform.route = platform.route[:1]
            laydown.auto_notes.append(
                f"{platform.name} 是卫星，只保留首个星下点，其余航路点忽略"
            )
        # 轨道参数同样不让模型自己编：需求点名 > 资产库有效轨道 > 默认值
        asset_orbit = None if geo else _asset_orbit_for(platform)
        if geo:
            want_alt, want_incl = SPACE_GEO_ALT_KM, 0.0
            alt_source = "同步轨道"
            incl_source = "需求给定"
        else:
            want_alt = (
                perigee_km
                if perigee_km is not None
                else altitude_km
                if altitude_km is not None
                else asset_orbit.alt_km
                if asset_orbit is not None
                else DEFAULT_ORBIT_ALT_KM
            )
            alt_source = (
                "需求给定"
                if altitude_km is not None or perigee_km is not None
                else "资产库轨道"
                if asset_orbit is not None
                else "默认值"
            )
            want_incl = (
                inclination_deg
                if inclination_deg is not None
                else asset_orbit.incl_deg
                if asset_orbit is not None
                else DEFAULT_ORBIT_INCL_DEG
            )
            incl_source = (
                "需求给定"
                if inclination_deg is not None
                else "资产库轨道"
                if asset_orbit is not None
                else "默认值"
            )
        if platform.orbit_alt_km != want_alt:
            laydown.auto_notes.append(
                f"{platform.name} 轨道高度取 {want_alt:g} km"
                f"（{alt_source}，模型给 {platform.orbit_alt_km:g}）"
            )
            platform.orbit_alt_km = want_alt
        if platform.orbit_incl_deg != want_incl:
            laydown.auto_notes.append(
                f"{platform.name} 轨道倾角取 {want_incl:g} 度"
                f"（{incl_source}，模型给 {platform.orbit_incl_deg:g}）"
            )
            platform.orbit_incl_deg = want_incl
        # 椭圆：偏心率由近/远地点反算（r 用地球半径加高度），
        # 只给偏心率时按近地点高度与该偏心率生成
        if apogee_km is not None and apogee_km > want_alt:
            platform.orbit_apo_alt_km = apogee_km
            platform.orbit_ecc = round(
                (apogee_km - want_alt) / (2.0 * EARTH_RADIUS_KM + apogee_km + want_alt), 4
            )
            laydown.auto_notes.append(
                f"{platform.name} 椭圆轨道：近地点 {want_alt:g} km、远地点 {apogee_km:g} km"
                f"（偏心率 {platform.orbit_ecc:g}）"
            )
        elif eccentricity > 0.0:
            platform.orbit_ecc = eccentricity
            laydown.auto_notes.append(
                f"{platform.name} 椭圆轨道：偏心率 {eccentricity:g}、近地点 {want_alt:g} km"
            )
        elif (
            not geo
            and altitude_km is None
            and perigee_km is None
            and asset_orbit is not None
        ):
            derived_ecc = round(asset_orbit.ecc, 4) if asset_orbit.ecc else 0.0
            if (
                asset_orbit.apo_alt_km is not None
                and asset_orbit.apo_alt_km > want_alt
                and (
                    platform.orbit_apo_alt_km != asset_orbit.apo_alt_km
                    or platform.orbit_ecc != derived_ecc
                )
            ):
                platform.orbit_apo_alt_km = asset_orbit.apo_alt_km
                platform.orbit_ecc = derived_ecc
                laydown.auto_notes.append(
                    f"{platform.name} 椭圆轨道取资产库：近地点 {want_alt:g} km、"
                    f"远地点 {asset_orbit.apo_alt_km:g} km（偏心率 {derived_ecc:g}）"
                )
            elif derived_ecc > 0.0 and platform.orbit_ecc != derived_ecc:
                platform.orbit_ecc = derived_ecc
                laydown.auto_notes.append(
                    f"{platform.name} 椭圆轨道取资产库：偏心率 {derived_ecc:g}、近地点 {want_alt:g} km"
                )
        # 变轨：只支持一次切向点火，时刻与速度增量都必须写到
        if burn_sec is not None and burn_dv_mps is not None:
            platform.orbit_burn_sec = burn_sec
            platform.orbit_burn_dv_mps = burn_dv_mps
            laydown.auto_notes.append(
                f"{platform.name} 在 {platform.orbit_burn_sec:g} s 沿速度方向变轨，"
                f"Δv {platform.orbit_burn_dv_mps:g} m/s"
            )
        if platform.count > 1:
            # 同型多星沿经度展开；真实星座是相位差，这里只是一份“不重叠”的近似
            step_km = 111.32 * math.cos(math.radians(platform.route[0].lat)) * SPACE_SPACING_DEG
            platform.spacing_bearing_deg = 90.0
            platform.spacing_km = round(step_km, 3)
            laydown.auto_notes.append(
                f"{platform.name} 共 {platform.count} 颗，按经度 {SPACE_SPACING_DEG:g} 度均布（近似星座）"
            )
