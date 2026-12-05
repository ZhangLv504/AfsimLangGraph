"""第三批 100 条实测报告（#201-#300）非边界失败项回归测试。"""

import math
from types import SimpleNamespace

from afsim_lg.acceptance.checks import _wingman_cover_checks
from afsim_lg.acceptance.geometry_checks import _geometry_checks
from afsim_lg.acceptance_legacy.sequence_checks import (
    _requirement_sequence as _legacy_requirement_sequence,
)
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.assets import default_catalog
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.laydown.render import resolve_routes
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


def test_geometry_checks_directed_cross_bearing_order_independent():
    """#209: 跨阵营方位校验不依赖平台数组顺序，同时仍能拦住放反方向。"""
    req = (
        "蓝方 1 架 E-2D 预警机在 25.2 度北 124.4 度东海域上空警戒，"
        "2 架 F-35C 在正西 45 公里处前出巡逻，红方 2 架歼-16 在更西侧 90 公里处巡航，仿真 300 秒。"
    )
    spec = _spec(req)

    # red_fighter 故意放在 blue_fighter 前面；位置位于 blue_fighter 正西 90 km (270°)
    good = Laydown(
        scenario="dir_good",
        duration_sec=300.0,
        platforms=[
            _p(
                name="blue_awacs",
                side="blue",
                role="awacs",
                route=[Waypoint(lat=25.2, lon=124.4, alt_m=10000.0)],
            ),
            _p(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                route=[Waypoint(lat=25.197, lon=123.058, alt_m=8000.0)],
            ),
            _p(
                name="blue_fighter",
                side="blue",
                role="fighter",
                count=2,
                relative=RelativePlacement(
                    anchor="blue_awacs", bearing_deg=270.0, distance_km=45.0
                ),
            ),
        ],
    )
    checks_good = _geometry_checks(spec, good, resolve_routes(good))
    bearing_good = next(c for c in checks_good if c["name"] == "需求方位")
    assert bearing_good["ok"] is True, bearing_good

    # 若 red_fighter 被误放到 blue_fighter 正东 90 km (90°)，必须仍判失败
    bad = good.model_copy(deep=True)
    bad.platforms[1].route = [Waypoint(lat=25.2, lon=124.85, alt_m=8000.0)]
    checks_bad = _geometry_checks(spec, bad, resolve_routes(bad))
    bearing_bad = next(c for c in checks_bad if c["name"] == "需求方位")
    assert bearing_bad["ok"] is False


def test_declared_positions_spec_does_not_pull_when_region_coord_exists():
    """#214: 需求含 1 处 point + 1 处 region 共两处坐标时，不得误触发单战区拉回。"""
    req = (
        "蓝方 2 架 B-1B 枪骑兵在 33.6 度北 122.4 度东海空域以高度 3200 米、速度 540 节向西飞行，"
        "红方 1 个红旗-16B 防空阵地在 33.6 度北 118.9 度东部署警戒，仿真 360 秒。"
    )
    spec = _spec(req)
    laydown = Laydown(
        scenario="two_pos_region",
        duration_sec=360.0,
        platforms=[
            _p(
                name="blue_b1b",
                side="blue",
                role="bomber",
                domain="air",
                count=2,
                route=[Waypoint(lat=33.6, lon=122.4, alt_m=3200.0, speed_kts=540.0)],
            ),
            _p(
                name="red_hq16b",
                side="red",
                role="sam_site",
                domain="ground",
                count=1,
                route=[Waypoint(lat=33.6, lon=118.9)],
            ),
        ],
    )
    geometry_rules._apply_declared_positions_spec(laydown, spec)
    assert math.isclose(laydown.platforms[0].route[0].lon, 122.4, abs_tol=1e-6)
    assert math.isclose(laydown.platforms[1].route[0].lon, 118.9, abs_tol=1e-6)


def test_extract_units_allows_parent_role_word_for_corpus_satellite():
    """#246/#291: '1 颗 Carbonite 卫星'、'1 颗 Gaofen 卫星' 放行上级角色 covers。"""
    req_multi = (
        "蓝方 1 颗 WorldView-2 遥感卫星和 1 颗 SkySat 遥感卫星在 6.0 度北 125.0 度东上空运行，"
        "红方 1 颗 Radarsat 卫星和 1 颗 Carbonite 卫星在 5.0 度北 123.0 度东上空运行，仿真 1200 秒。"
    )
    spec_multi = _spec(req_multi)
    assert len(spec_multi.units) == 4
    assert {
        "sat_worldview_2",
        "sat_skysat",
        "sat_carbonite",
    } <= {u.asset_key for u in spec_multi.units}
    assert default_catalog().resolve("Radarsat").profile.key == "sat_radarsat_constellation"

    req_gaofen = (
        "红方 1 颗 Gaofen 卫星携带通信终端在 25.7 度北 123.3 度东上空过顶侦察，"
        "蓝方 1 艘阿利·伯克级驱逐舰在同点海域航行，仿真 600 秒。"
    )
    spec_gaofen = _spec(req_gaofen)
    assert any(u.asset_key == "sat_gaofen" for u in spec_gaofen.units)


def test_p8a_corpus_alias_resolves_to_poseidon():
    """#264: 'P-8A' 简称通过显式桥接表唯一解析到 p_8a_poseidon。"""
    res = default_catalog().resolve("P-8A")
    assert res.profile is not None
    assert res.profile.key == "p_8a_poseidon"


def test_sequence_ignores_negated_jam_keyword():
    """#265: '不携带干扰设备...搜索' 不误抽 jam 动作，且 spec 与 legacy 一致；正向仍抽取。"""
    neg_req = (
        "蓝方 2 架 F-15EX 战斗机明确不携带空空导弹和不携带干扰设备，"
        "在 29.6 度北 122.3 度东空域以高度 4500 米飞行，红方 1 架空警-500A 在正西 75 公里外搜索，仿真 240 秒。"
    )
    spec_neg = _spec(neg_req)
    seq_facts = [f.value["actions"] for f in spec_neg.timing if f.kind == "sequence"]
    assert seq_facts == [["radar"]]
    assert _legacy_requirement_sequence(neg_req) == ["radar"]

    pos_req = "红方 2 架歼-16D 先探测目标，再实施电子干扰，随后发射反辐射导弹，仿真 300 秒。"
    spec_pos = _spec(pos_req)
    seq_pos = [f.value["actions"] for f in spec_pos.timing if f.kind == "sequence"]
    assert seq_pos == [["radar", "jam", "fire"]]
    assert _legacy_requirement_sequence(pos_req) == ["radar", "jam", "fire"]


def test_intercept_heading_relation_turns_sides_head_on():
    """#266: '实施空中拦截' 触发相向航向关系，且 Spec 与 legacy 结果一致。"""
    req = (
        "红方 2 架歼-16 从 28.4 度北 120.7 度东向正东 65 公里外蓝方 2 架 B-1B 轰炸机实施空中拦截，仿真 300 秒。"
    )
    base = Laydown(
        scenario="intercept",
        duration_sec=300.0,
        platforms=[
            _p(
                name="red_j16",
                side="red",
                role="fighter",
                count=2,
                route=[Waypoint(lat=28.4, lon=120.7, alt_m=8000.0)],
            ),
            _p(
                name="blue_b1b",
                side="blue",
                role="bomber",
                count=2,
                route=[Waypoint(lat=28.4, lon=121.35, alt_m=3000.0)],
            ),
        ],
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)
    geometry_rules._normalize_headings(legacy, req)
    geometry_rules._normalize_headings_spec(actual, _spec(req))
    assert actual.model_dump() == legacy.model_dump()
    # 红方向东飞（lon 增大），蓝方向西迎飞（lon 减小）
    assert actual.platforms[0].route[1].lon > actual.platforms[0].route[0].lon
    assert actual.platforms[1].route[1].lon < actual.platforms[1].route[0].lon


def test_wingman_cover_stops_measuring_separation_after_leader_killed():
    """#280: 长机 65s 被击落后不再把僚机后续飞远判成失联；存活期内 >50 km 仍判失败。"""
    rule = SimpleNamespace(
        id="wingman_cover_1",
        macro_key="wingman_cover",
        actor=SimpleNamespace(kind="slot", platform_name="red_leader", slot="wingman"),
        actions=[
            SimpleNamespace(op="share_track", target=None, protect=None),
            SimpleNamespace(op="maneuver_escort", target=None, protect=None),
        ],
    )
    laydown = Laydown(
        scenario="cover_after_kill",
        duration_sec=300.0,
        platforms=[
            _p(
                name="red_leader",
                side="red",
                role="fighter",
                count=2,
                member_roles=["leader", "wingman"],
                equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=24.9, lon=122.1, alt_m=8000.0)],
            ),
            _p(
                name="blue_fighter",
                side="blue",
                role="fighter",
                count=2,
                route=[Waypoint(lat=25.2, lon=122.45, alt_m=8000.0)],
            ),
        ],
    )
    evt = EvtSummary(
        messages=[
            {
                "time": 1.0,
                "actor": "red_leader_1",
                "system": "datalink",
                "number": 1,
                "type": "WSF_TRACK_MESSAGE",
                "track_id": "t1",
                "direction": "tx",
            },
            {
                "time": 1.0,
                "actor": "red_leader_2",
                "system": "datalink",
                "number": 1,
                "type": "WSF_TRACK_MESSAGE",
                "track_id": "t1",
                "direction": "rx",
            },
        ],
        fires=[{"time": 4.0, "actor": "red_leader_2"}],
    )

    # 长机仅存活到 65s；僚机 100s–200s 飞出 60km 外不再对比残骸点
    samples_after_kill = {
        "red_leader_1": [
            {"name": "red_leader_1", "time": 2.0, "lat": 24.9, "lon": 122.1, "alt_m": 8000.0, "heading": 45.0},
            {"name": "red_leader_1", "time": 60.0, "lat": 24.95, "lon": 122.15, "alt_m": 8000.0, "heading": 45.0},
        ],
        "red_leader_2": [
            {"name": "red_leader_2", "time": 2.0, "lat": 24.91, "lon": 122.11, "alt_m": 8000.0, "heading": 45.0},
            {"name": "red_leader_2", "time": 60.0, "lat": 24.96, "lon": 122.16, "alt_m": 8000.0, "heading": 60.0},
            {"name": "red_leader_2", "time": 120.0, "lat": 25.55, "lon": 122.16, "alt_m": 8000.0, "heading": 60.0},
        ],
    }
    checks_ok = _wingman_cover_checks(laydown, rule, evt, samples_after_kill)
    assert checks_ok[1]["name"] == "行为机动"
    assert checks_ok[1]["ok"] is True, checks_ok[1]

    # 若长机依然存活（120s 有样本），僚机在同时刻距离 60km > 50km 必须严格失败
    samples_alive_far = {
        "red_leader_1": [
            *samples_after_kill["red_leader_1"],
            {"name": "red_leader_1", "time": 120.0, "lat": 24.95, "lon": 122.15, "alt_m": 8000.0, "heading": 45.0},
        ],
        "red_leader_2": samples_after_kill["red_leader_2"],
    }
    checks_fail = _wingman_cover_checks(laydown, rule, evt, samples_alive_far)
    assert checks_fail[1]["ok"] is False
    assert ">50km" in checks_fail[1]["detail"]
