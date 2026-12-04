"""第二批 100 条实测报告（#101-#200）非边界失败项回归测试。"""

import math

from afsim_lg.acceptance.function_checks import _function_checks, _space_checks
from afsim_lg.acceptance.requirement_checks import _requirement_checks, _role_count_checks
from afsim_lg.assets import default_catalog
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import entities as entities_rules
from afsim_lg.domain.rules import equipment as equipment_rules
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.domain.rules import orbit as orbit_rules
from afsim_lg.domain.tactics import (
    BehaviorRule,
    BehaviorSpecPayload,
    Selector,
    TriggerSpec,
)
from afsim_lg.laydown.behavior_compiler import (
    _fallback_payload,
    _payload_problem,
    _target_selector,
)
from afsim_lg.laydown.capability import audit_residual
from afsim_lg.laydown.parse import _merge_sibling_declarations, _sanitize_payload
from afsim_lg.laydown.schema import Laydown, PlatformSpec, RelativePlacement, Waypoint


def _spec(req: str):
    spec, _ = extract_requirement_spec(req)
    return spec


def _p(**kwargs) -> PlatformSpec:
    defaults = {
        "name": "p",
        "side": "red",
        "role": "fighter",
        "domain": "air",
        "count": 1,
        "equipment": [],
        "route": [],
    }
    defaults.update(kwargs)
    return PlatformSpec(**defaults)


def test_sanitize_payload_renames_digit_leading_name_and_updates_anchor():
    """#128/#158/#194: 数字开头平台名自动加阵营前缀，并同步修正 relative.anchor。"""
    payload = {
        "scenario": "sanitize",
        "duration_sec": 180.0,
        "platforms": [
            {
                "name": "054a_frigate",
                "side": "red",
                "role": "frigate",
                "domain": "surface",
                "route": [
                    {"lat": 25.0, "lon": 122.0, "alt_m": 0.0, "speed_kts": -18.0},
                    {"lat": 95.0, "lon": 122.0, "alt_m": 0.0},
                    {"lat": float("nan"), "lon": 122.0},
                ],
            },
            {
                "name": "blue_sub",
                "side": "blue",
                "role": "submarine",
                "domain": "subsurface",
                "relative": {
                    "anchor": "054a_frigate",
                    "bearing_deg": 90.0,
                    "distance_km": 20.0,
                },
            },
        ],
    }
    cleaned = _sanitize_payload(payload)
    laydown = Laydown.model_validate(cleaned)
    assert laydown.platforms[0].name == "red_054a_frigate"
    assert len(laydown.platforms[0].route) == 1
    assert laydown.platforms[0].route[0].speed_kts == 18.0
    assert laydown.platforms[1].relative is not None
    assert laydown.platforms[1].relative.anchor == "red_054a_frigate"


def test_merge_sibling_declarations_keeps_distinct_model_mentions():
    """#142: 同位置同角色但型号不同的两个防空阵地（S-350 vs 山毛榉-M3）不得合并。"""
    laydown = Laydown(
        scenario="sam_mix",
        duration_sec=360.0,
        platforms=[
            _p(
                name="red_s350",
                side="red",
                role="sam",
                domain="ground",
                model_mention="S-350",
                route=[Waypoint(lat=30.0, lon=120.0)],
            ),
            _p(
                name="red_buk",
                side="red",
                role="sam",
                domain="ground",
                model_mention="山毛榉-M3",
                route=[Waypoint(lat=30.0, lon=120.0)],
            ),
        ],
    )
    _merge_sibling_declarations(laydown)
    assert len(laydown.platforms) == 2
    assert {p.model_mention for p in laydown.platforms} == {"S-350", "山毛榉-M3"}


def test_type093_space_before_xing_extracts_and_backfills_model():
    """#127: '093 型攻击核潜艇' 带空格仍识别为 type093，且回填可覆盖残缺 model_mention='093'。"""
    req = "红方 1 艘 093 型攻击核潜艇在 24.5 度北 122.0 度东潜航，仿真 300 秒"
    spec = _spec(req)
    assert any(u.model_key == "type093" for u in spec.units)

    laydown = Laydown(
        scenario="sub",
        duration_sec=300.0,
        platforms=[
            _p(
                name="red_sub",
                side="red",
                role="submarine",
                domain="subsurface",
                model_mention="093",
                route=[Waypoint(lat=24.5, lon=122.0)],
            )
        ],
    )
    equipment_rules._apply_models_spec(laydown, spec)
    assert laydown.platforms[0].model == "type093"


def test_y8_corpus_alias_resolves_to_transport():
    """#144: '运-8' 显式桥接到语料库运-8运输机资产。"""
    res = default_catalog().resolve("运-8")
    assert res.profile is not None
    assert res.profile.key == "y_8f_200w_cub"
    assert res.profile.role_key == "transport"


def test_geoeye_not_treated_as_geo_orbit_and_radar_satellite_not_radar_eq():
    """#145/#156: GeoEye-1 不误判为 GEO 轨道；'雷达卫星' 不拆出地面/机载雷达装备要求。"""
    req_geoeye = "红方 1 颗 GeoEye-1 光学侦察卫星在 31.0 度北 121.0 度东上空运行，仿真 600 秒"
    spec_geoeye = _spec(req_geoeye)
    assert not any(f.kind == "geo_longitude" for f in spec_geoeye.orbit)
    assert orbit_rules.SPACE_GEO_RE.search("红方 1 颗 GEO 卫星") is not None
    assert orbit_rules.SPACE_GEO_RE.search(req_geoeye) is None

    req_radar_sat = (
        "红方 1 颗雷达卫星在 31.0 度北 121.0 度东上空运行，"
        "蓝方 1 颗光学侦察卫星在 32.0 度北 122.0 度东上空运行，仿真 600 秒"
    )
    spec_radar_sat = _spec(req_radar_sat)
    assert not any(
        f.item == "radar" and f.polarity == "positive" for f in spec_radar_sat.equipment
    )
    laydown = Laydown(
        scenario="sat_only",
        duration_sec=600.0,
        platforms=[
            _p(
                name="red_sat",
                side="red",
                role="recon_satellite",
                domain="space",
                route=[Waypoint(lat=31.0, lon=121.0)],
            ),
            _p(
                name="blue_sat",
                side="blue",
                role="recon_satellite",
                domain="space",
                route=[Waypoint(lat=32.0, lon=122.0)],
            ),
        ],
    )
    req_checks = _requirement_checks(spec_radar_sat, laydown)
    assert all(item["ok"] for item in req_checks), req_checks
    space_checks = _space_checks(
        laydown.platforms,
        {"detected_attempts": 0},
        geometry_rules.resolve_routes(laydown),
        laydown,
    )
    assert all(item["name"] != "卫星探测" for item in space_checks)


def test_satellite_covers_recon_satellite_in_completion_and_count_checks():
    """#146: 需求写'卫星'、部署为 recon_satellite 时，补台与数量核对均认 role.covers。"""
    req = "红方 1 颗卫星在 31.0 度北 121.0 度东上空巡视，仿真 600 秒"
    spec = _spec(req)
    laydown = Laydown(
        scenario="sat_cover",
        duration_sec=600.0,
        platforms=[
            _p(
                name="red_sat",
                side="red",
                role="recon_satellite",
                domain="space",
                count=1,
                route=[Waypoint(lat=31.0, lon=121.0)],
            )
        ],
    )
    geometry_rules._complete_declared_units_spec(laydown, spec)
    assert len(laydown.platforms) == 1
    checks = _role_count_checks(spec, laydown)
    assert all(c["ok"] for c in checks), checks


def test_dual_satellite_subpoints_assigned_per_side_and_matches_legacy():
    """#200: 红蓝双方各给星下点时，双方卫星各自落到本方星下点且 Spec 与 legacy 一致。"""
    req = (
        "红方 1 颗侦察卫星在 35.0 度北 118.0 度东上空运行，"
        "蓝方 1 颗侦察卫星在 32.0 度北 124.0 度东上空运行，仿真 600 秒"
    )
    base = Laydown(
        scenario="dual_sat",
        duration_sec=600.0,
        platforms=[
            _p(name="red_sat", side="red", role="recon_satellite", domain="space"),
            _p(name="blue_sat", side="blue", role="recon_satellite", domain="space"),
        ],
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)
    orbit_rules._apply_orbits(legacy, req)
    orbit_rules._apply_orbits_spec(actual, _spec(req))
    assert actual.model_dump() == legacy.model_dump()
    assert (actual.platforms[0].route[0].lat, actual.platforms[0].route[0].lon) == (
        35.0,
        118.0,
    )
    assert (actual.platforms[1].route[0].lat, actual.platforms[1].route[0].lon) == (
        32.0,
        124.0,
    )


def test_unreachable_effective_fire_envelope_reports_mount_only():
    """#142: 射程 120 km 但实际发射门限 40 km，慢速无人机 360 s 内无法进入时判火力挂载而非误判交战失败。"""
    laydown = Laydown(
        scenario="sam_uav",
        duration_sec=360.0,
        platforms=[
            _p(
                name="red_sam",
                side="red",
                role="sam",
                domain="ground",
                equipment=["radar", "sam"],
                weapon_range_km=120.0,
                route=[Waypoint(lat=30.0, lon=120.0)],
            ),
            _p(
                name="blue_uav",
                side="blue",
                role="uav",
                domain="air",
                equipment=["radar"],
                route=[
                    Waypoint(lat=30.0, lon=120.78, alt_m=5000.0, speed_kts=150.0),
                    Waypoint(lat=30.0, lon=120.4, alt_m=5000.0, speed_kts=150.0),
                ],
            ),
        ],
    )
    checks = _function_checks(laydown, {"fires": 0, "hits": 0, "kills": 0})
    fire_check = next(c for c in checks if c["name"] in {"火力交战", "火力挂载"})
    assert fire_check["name"] == "火力挂载"
    assert fire_check["ok"] is True

    # 若敌机已在 30 km 内（< 40 km 有效门限）仍未开火，必须严格判失败
    close_laydown = laydown.model_copy(deep=True)
    close_laydown.platforms[1].route[0].lon = 120.25
    close_checks = _function_checks(
        close_laydown, {"fires": 0, "hits": 0, "kills": 0}
    )
    close_fire = next(c for c in close_checks if c["name"] in {"火力交战", "火力挂载"})
    assert close_fire["name"] == "火力交战"
    assert close_fire["ok"] is False


def test_gun_overlap_keeps_gap_within_3km_wgs84_envelope():
    """#162: 含直瞄火炮且需求间距 3 km 时，外推留 10 m 球面余量确保 WGS84 斜距 <= 3000 m。"""
    req = "红方 12 辆步战车排成横队，蓝方 1 辆主战坦克在正东 3 公里外对射，仿真 180 秒"
    laydown = Laydown(
        scenario="gun_3km",
        duration_sec=180.0,
        platforms=[
            _p(
                name="red_ifv",
                side="red",
                role="ifv",
                domain="ground",
                count=12,
                formation="line",
                spacing_km=1.0,
                equipment=["radar", "gun"],
                route=[Waypoint(lat=30.0, lon=120.0)],
            ),
            _p(
                name="blue_tank",
                side="blue",
                role="tank",
                domain="ground",
                count=1,
                equipment=["radar", "gun"],
                relative=RelativePlacement(
                    anchor="red_ifv", bearing_deg=90.0, distance_km=3.0
                ),
            ),
        ],
    )
    geometry_rules._avoid_formation_overlap_spec(
        laydown, _spec(req)
    )
    assert laydown.platforms[1].relative is not None
    pts = geometry_rules._instance_points(
        laydown, geometry_rules.resolve_routes(laydown)
    )
    red_pts = [p for p in pts if p[0] == "red"]
    blue_pts = [p for p in pts if p[0] == "blue"]
    nearest = min(
        geometry_rules._point_distance(r[2], r[3], b[2], b[3])
        for r in red_pts
        for b in blue_pts
    )
    assert 2.97 <= nearest <= 2.995


def test_command_post_not_tactical_clause_and_targeted_attack_validation():
    """#179: '指挥所' 不误触发残余战术词；高价值目标优先解析到指挥所；缺 target 的 targeted_attack 报错。"""
    req = (
        "蓝方 1 个高价值目标指挥所在 31.4 度北 121.6 度东部署，"
        "红方 2 架歼-16 携带空地导弹从正西 55 公里外接近并优先打击蓝方高价值目标，仿真 300 秒"
    )
    laydown = Laydown(
        scenario="hvt_cp",
        duration_sec=300.0,
        platforms=[
            _p(
                name="blue_cp",
                side="blue",
                role="command_post",
                domain="ground",
                route=[Waypoint(lat=31.4, lon=121.6)],
            ),
            _p(
                name="red_j16",
                side="red",
                role="fighter",
                domain="air",
                count=2,
                equipment=["radar", "aam"],
                route=[Waypoint(lat=31.4, lon=121.0, alt_m=6000.0)],
            ),
        ],
    )
    sel = _target_selector(req, "red", "优先打击蓝方高价值目标", laydown)
    assert sel.kind == "group"
    assert sel.platform_name == "blue_cp"

    bad_payload = BehaviorSpecPayload(
        behaviors=[
            BehaviorRule(
                id="targeted_attack_1",
                source_quote="优先打击蓝方高价值目标",
                actor=Selector(kind="side", side="red"),
                initial_state=["hold_fire"],
                trigger=TriggerSpec(type="on_start"),
                macro_key="targeted_attack",
            )
        ]
    )
    problem = _payload_problem(bad_payload, req, laydown)
    assert problem is not None and "targeted_attack" in problem

    audit = audit_residual(req)
    cp_clause = next(c for c in audit.clauses if "指挥所" in c.text)
    assert cp_clause.kind != "tactical"


def test_cooperative_engagement_fallback_supports_two_ship_air_shooter():
    """#186: 2 架编队歼-15T 与 1 架预警机执行 A 射 B 导时，fallback 选长机槽位并过校验。"""
    req = (
        "红方 1 架空警-600 预警机引导 2 架歼-15T 实施A射B导打击蓝方 2 架 F-35C，仿真 300 秒"
    )
    laydown = Laydown(
        scenario="coop_2ship",
        duration_sec=300.0,
        platforms=[
            _p(
                name="red_awacs",
                side="red",
                role="awacs",
                domain="air",
                count=1,
                equipment=["radar", "comm"],
                route=[Waypoint(lat=25.0, lon=121.0, alt_m=8000.0)],
            ),
            _p(
                name="red_j15t",
                side="red",
                role="fighter",
                domain="air",
                count=2,
                equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=25.0, lon=121.2, alt_m=8000.0)],
            ),
            _p(
                name="blue_f35c",
                side="blue",
                role="fighter",
                domain="air",
                count=2,
                equipment=["radar"],
                route=[Waypoint(lat=25.0, lon=121.6, alt_m=8000.0)],
            ),
        ],
    )
    payload = _fallback_payload(req, laydown)
    coop = next(
        (r for r in payload.behaviors if r.macro_key == "cooperative_engagement"), None
    )
    assert coop is not None
    assert coop.actor.kind == "slot"
    assert coop.actor.platform_name == "red_j15t"
    assert coop.actor.slot == "leader"
    assert _payload_problem(payload, req, laydown) is None


def test_single_theater_pull_and_multi_ship_water_shift():
    """#199: 单战区基准拉回 >200 km 偏离舰船；多艘舰船在陆地时迭代平移至海上。"""
    req = "红方 1 艘护卫舰在 25.0 度北 122.0 度东海域警戒，蓝方 1 艘潜艇在附近潜航，仿真 300 秒"
    laydown = Laydown(
        scenario="strait",
        duration_sec=300.0,
        platforms=[
            _p(
                name="red_frigate",
                side="red",
                role="frigate",
                domain="surface",
                route=[Waypoint(lat=25.0, lon=122.0)],
            ),
            _p(
                name="blue_sub",
                side="blue",
                role="submarine",
                domain="subsurface",
                route=[Waypoint(lat=30.0, lon=120.0)],
            ),
        ],
    )
    geometry_rules._apply_declared_positions_spec(
        laydown, _spec(req)
    )
    assert math.isclose(laydown.platforms[1].route[0].lat, 25.0, abs_tol=1e-6)
    assert math.isclose(laydown.platforms[1].route[0].lon, 122.0, abs_tol=1e-6)

    # 两艘舰船均落在内陆（30N/120E 与 30.2N/119.5E），迭代平移后两艘都不在陆地
    land_ships = Laydown(
        scenario="two_land_ships",
        duration_sec=300.0,
        platforms=[
            _p(
                name="red_ddg",
                side="red",
                role="destroyer",
                domain="surface",
                route=[Waypoint(lat=30.0, lon=120.0)],
            ),
            _p(
                name="blue_ffg",
                side="blue",
                role="frigate",
                domain="surface",
                route=[Waypoint(lat=30.2, lon=119.5)],
            ),
        ],
    )
    geometry_rules._shift_scenario_to_water(land_ships)
    for ship in land_ships.platforms:
        assert not geometry_rules.is_land(ship.route[0].lat, ship.route[0].lon)


def test_multi_satellite_group_spacing_over_200km_validates():
    """#146: 赤道多星经度展开超过 200 km 时，投影 GroupSpec 与回读均不触发校验失败。"""
    req = "红方 2 颗侦察卫星在 5.0 度北 126.0 度东上空运行，仿真 600 秒"
    spec = _spec(req)
    laydown = Laydown(
        scenario="sat_pair",
        duration_sec=600.0,
        platforms=[
            _p(
                name="red_sat",
                side="red",
                role="recon_satellite",
                domain="space",
                count=2,
            )
        ],
    )
    orbit_rules._apply_orbits_spec(laydown, spec)
    assert laydown.platforms[0].spacing_km > 200.0
    entities_rules._project_v2_entities_spec(laydown, spec)
    assert len(laydown.groups) == 1
    assert laydown.groups[0].spacing_km > 200.0
    Laydown.model_validate(laydown.model_dump())


def test_multi_corpus_satellites_without_mention_link_by_platform_name():
    """#146: 同阵营多颗语料卫星漏填 model_mention/role 时，按平台名特征词唯一回填资产与角色。"""
    req = (
        "蓝方 1 颗 COSMO-SkyMed 侦察卫星和 1 颗 GeoEye-1 遥感卫星在 5.0 度北 126.0 度东上空运行，携带数据链，"
        "红方 1 颗 ALOS 侦察卫星和 1 颗 BlackSky 遥感卫星在 4.0 度北 124.0 度东上空运行，仿真 1200 秒"
    )
    spec = _spec(req)
    laydown = Laydown(
        scenario="constellation",
        duration_sec=1200.0,
        platforms=[
            _p(
                name="blue_cosmo",
                side="blue",
                role="recon_satellite",
                domain="space",
                route=[Waypoint(lat=5.0, lon=126.0)],
            ),
            _p(
                name="blue_geoeye",
                side="blue",
                role=None,
                domain="space",
                route=[Waypoint(lat=5.0, lon=126.0)],
            ),
            _p(
                name="red_alos",
                side="red",
                role="recon_satellite",
                domain="space",
                route=[Waypoint(lat=4.0, lon=124.0)],
            ),
            _p(
                name="red_blacksky",
                side="red",
                role=None,
                domain="space",
                route=[Waypoint(lat=4.0, lon=124.0)],
            ),
        ],
    )
    equipment_rules._apply_models_spec(laydown, spec)
    assert [p.asset_key for p in laydown.platforms] == [
        "sat_cosmo_skymed",
        "sat_geoeye_1",
        "sat_alos",
        "sat_blacksky",
    ]
    assert [p.role for p in laydown.platforms] == ["recon_satellite"] * 4
