"""CZML 编译测试：实体展开、航路时序、包线、轨道、拓扑与事件动画。

只断言结构与时间口径，不比对像素：CZML 是给 Cesium 消费的数据契约，
换渲染器不应该让这些用例失效。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pathlib import Path

from afsim_lg.laydown.schema import Laydown
from afsim_lg.laydown.build_ir.common import destination
from afsim_lg.viz import icons as viz_icons
from afsim_lg.viz.czml import (
    DEFAULT_EPOCH,
    MODEL_NEAR_M,
    build_czml,
    instance_layout,
    radar_range_km,
    route_timeline,
    weapon_range_km,
)
from afsim_lg.viz.icons import (
    ICON_CATEGORIES,
    icon_category,
    icon_image,
    icon_key,
    model_for_category,
    side_rgba,
)

LAYDOWN = {
    "schema_version": 2,
    "scenario": "三域混编测试想定",
    "duration_sec": 600.0,
    "platforms": [
        {
            "name": "red_fighter",
            "side": "red",
            "role": "fighter",
            "model": "j10c",
            "domain": "air",
            "count": 2,
            "spacing_km": 2.0,
            "equipment": ["radar", "aam"],
            "weapon_range_km": 80.0,
            "route": [
                {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0},
                {"lat": 30.5, "lon": 120.0, "alt_m": 8000.0},
            ],
        },
        {
            "name": "red_destroyer",
            "side": "red",
            "role": "destroyer",
            "domain": "surface",
            "equipment": [{"family": "radar", "params": {"range_km": 120}}],
            "route": [{"lat": 29.0, "lon": 122.0, "alt_m": 0.0, "speed_kts": 30.0}],
        },
        {
            "name": "blue_awacs",
            "side": "blue",
            "role": "awacs",
            "model": "e3g",
            "domain": "air",
            "equipment": ["radar"],
            "route": [
                {"lat": 31.0, "lon": 123.0, "alt_m": 10000.0, "speed_kts": 350.0},
                {"lat": 31.4, "lon": 123.0, "alt_m": 10000.0},
            ],
        },
        {
            "name": "blue_sat",
            "side": "blue",
            "role": "recon_satellite",
            "domain": "space",
            "orbit_alt_km": 550.0,
            "orbit_incl_deg": 60.0,
            "route": [{"lat": 20.0, "lon": 110.0, "alt_m": 0.0}],
        },
    ],
    "areas": [
        {
            "name": "patrol_area",
            "kind": "patrol",
            "geometry": {
                "shape": "polygon",
                "points": [
                    {"lat": 29.0, "lon": 120.0},
                    {"lat": 29.0, "lon": 121.0},
                    {"lat": 30.0, "lon": 121.0},
                ],
            },
        },
        {
            "name": "no_fly",
            "kind": "no_fly",
            "geometry": {
                "shape": "circle",
                "center": {"lat": 31.0, "lon": 124.0},
                "radius_km": 20.0,
            },
        },
    ],
    "networks": [
        {
            "name": "red_chain",
            "kind": "command_chain",
            "members": ["red_destroyer", "red_fighter"],
            "commander": "red_destroyer",
        }
    ],
    "groups": [
        {
            "name": "red_flight",
            "members": ["red_fighter_1", "red_fighter_2"],
            "leader": "red_fighter_1",
        }
    ],
}


def czml_laydown() -> Laydown:
    return Laydown.model_validate(LAYDOWN)


def packets_of(packets: list[dict], prefix: str) -> list[dict]:
    return [item for item in packets if str(item["id"]).startswith(prefix)]


def test_document_packet_declares_clock_and_legend():
    packets = build_czml(LAYDOWN)
    document = packets[0]

    assert document["id"] == "document"
    assert document["clock"]["interval"].endswith("/2026-01-01T00:10:00.000Z")
    assert document["clock"]["range"] == "CLAMPED"
    assert document["properties"]["duration_sec"] == 600.0
    assert document["properties"]["side_colors"]["red"] == "#ef4444"
    assert "KILL" in document["properties"]["event_colors"]


def test_empty_laydown_still_returns_document():
    packets = build_czml(None, scenario="空场景")
    assert [item["id"] for item in packets] == ["document"]
    assert "空场景" in packets[0]["name"]


def test_instance_layout_applies_spacing_and_waves():
    layout = instance_layout(czml_laydown())

    assert set(layout) >= {"red_fighter_1", "red_fighter_2", "red_destroyer"}
    first = layout["red_fighter_1"]
    second = layout["red_fighter_2"]
    # 间距沿 90°（正东）平移 2 km：纬度几乎不变，经度增大
    assert second.lat == pytest.approx(first.lat, abs=1e-2)
    assert second.lon > first.lon
    assert first.create_sec == 0.0


def test_route_timeline_uses_segment_speed():
    """0.5° 纬度约 55.6 km，420 kt（216 m/s）飞完约 257 秒。"""
    laydown = czml_laydown()
    placement = instance_layout(laydown)["red_fighter_1"]
    samples = route_timeline(placement.route, placement.create_sec)

    assert len(samples) == 2
    elapsed = samples[1][0] - samples[0][0]
    assert 245 < elapsed < 270
    # 时间必须严格递增，否则 CZML 采样点会乱序
    assert samples[1][0] > samples[0][0]


def test_platform_packets_have_ordered_samples_and_routes():
    packets = build_czml(LAYDOWN, include_events=False)
    assert len({item["id"] for item in packets}) == len(packets)

    fighter = next(item for item in packets if item["id"] == "plat-red_fighter_1")
    samples = fighter["position"]["cartographicDegrees"]
    times = [datetime.fromisoformat(samples[index].replace("Z", "+00:00"))
             for index in range(0, len(samples), 4)]
    assert times == sorted(times)
    assert fighter["billboard"]["color"]["rgba"] == side_rgba("red")
    assert fighter["label"]["text"] == "red_fighter_1"
    assert fighter["properties"]["alt_m"] == 8000.0

    routes = packets_of(packets, "route-")
    assert {item["id"] for item in routes} >= {"route-red_fighter_1", "route-blue_awacs"}
    # 空中平台有高度垂线，水面平台没有
    assert {item["id"] for item in packets_of(packets, "drop-")} >= {"drop-red_fighter_1"}
    assert not any(item["id"] == "drop-red_destroyer" for item in packets)


def test_availability_is_iso_interval_string():
    """availability 必须是 "起/止" 字符串；写成 {"interval": …} 会被 Cesium 拒绝。"""
    packets = build_czml(LAYDOWN, include_events=False)
    satellite = next(item for item in packets if item["id"] == "plat-blue_sat")
    assert isinstance(satellite["availability"], str)
    assert satellite["availability"].startswith("2026-01-01T00:00:00")
    assert satellite["availability"].count("/") == 1
    for packet in packets[1:]:
        assert isinstance(packet["availability"], str), packet["id"]


def test_envelopes_follow_platform_domain():
    packets = build_czml(LAYDOWN, include_events=False)

    ship = next(item for item in packets if item["id"] == "env-radar-red_destroyer")
    # 海面平台用贴地圆盘；半径取机型/参数给出的探测距离
    assert "ellipse" in ship and ship["ellipse"]["semiMajorAxis"] > 0
    assert ship["ellipse"]["semiMajorAxis"] == pytest.approx(120_000.0)
    # 空中平台用球体，半径来自审校机型的雷达指标
    air = next(item for item in packets if item["id"] == "env-radar-blue_awacs")
    assert "ellipsoid" in air
    assert air["ellipsoid"]["radii"]["cartesian"][0] > 0

    weapon = next(item for item in packets if item["id"] == "env-weapon-red_fighter")
    assert weapon["properties"]["range_km"] == pytest.approx(80.0)
    assert weapon["ellipsoid"]["radii"]["cartesian"][0] == pytest.approx(80_000.0)


def test_range_helpers_return_none_without_data():
    laydown = czml_laydown()
    satellite = next(p for p in laydown.platforms if p.name == "blue_sat")
    # 未给显式量程、机型也没有雷达指标 → 不画包线，不编造默认值
    assert radar_range_km(satellite) is None
    assert weapon_range_km(satellite) is None
    destroyer = next(p for p in laydown.platforms if p.name == "red_destroyer")
    assert radar_range_km(destroyer) == pytest.approx(120.0)
    fighter = next(p for p in laydown.platforms if p.name == "red_fighter")
    assert weapon_range_km(fighter) == pytest.approx(80.0)


def test_areas_and_topology():
    packets = build_czml(LAYDOWN, include_events=False)

    polygon = next(item for item in packets if item["id"] == "area-patrol_area")
    assert "polygon" in polygon
    assert len(polygon["polygon"]["positions"]["cartographicDegrees"]) == 9

    circle = next(item for item in packets if item["id"] == "area-no_fly")
    assert circle["ellipse"]["semiMajorAxis"] == pytest.approx(20_000.0)

    chain = packets_of(packets, "net-red_chain-")
    assert len(chain) == 1
    # 指挥链是实线
    assert "solidColor" in chain[0]["polyline"]["material"]
    group = packets_of(packets, "group-red_flight-")
    assert group and "polylineDash" in group[0]["polyline"]["material"]


def test_orbit_packets_for_space_platforms():
    packets = build_czml(LAYDOWN)

    orbit = next(item for item in packets if item["id"] == "orbit-blue_sat")
    coords = orbit["polyline"]["positions"]["cartographicDegrees"]
    assert len(coords) % 3 == 0 and len(coords) > 90
    # 轨道高度应落在 500–620 km 区间（含椭球高度起伏）
    heights = coords[2::3]
    assert min(heights) > 480_000
    assert max(heights) < 640_000

    track = next(item for item in packets if item["id"] == "groundtrack-blue_sat")
    assert all(value == 0.0 for value in track["polyline"]["positions"]["cartographicDegrees"][2::3])

    satellite = next(item for item in packets if item["id"] == "plat-blue_sat")
    assert satellite["properties"]["domain"] == "space"
    assert satellite["position"]["cartographicDegrees"][0].startswith("2026-01-01T00:00:00")

    # 关闭轨道层时卫星退回静态落位，不能凭空消失
    static = build_czml(LAYDOWN, include_orbits=False)
    static_sat = next(item for item in static if item["id"] == "plat-blue_sat")
    assert len(static_sat["position"]["cartographicDegrees"]) == 3
    assert not packets_of(static, "orbit-")


def test_orbit_stays_on_ground_track_longitude_range():
    """星下点经度必须落在 [-180, 180]，纬度不超过轨道倾角。"""
    packets = build_czml(LAYDOWN)
    track = next(item for item in packets if item["id"] == "groundtrack-blue_sat")
    values = track["polyline"]["positions"]["cartographicDegrees"]
    lons = values[0::3]
    lats = values[1::3]
    assert all(-180.0 <= value <= 180.0 for value in lons)
    assert max(abs(value) for value in lats) <= 61.0


def test_events_render_only_spatial_ones_and_respect_cap():
    common = {
        "side": "red",
        "lat": 30.0,
        "lon": 120.0,
        "alt_m": 8000.0,
        "payload_json": {},
    }
    events = [
        {**common, "sim_time_sec": 1.0, "event_type": "DETECTION",
         "actor": "red_fighter_1", "target": "blue_awacs"},
        {**common, "sim_time_sec": 2.0, "event_type": "FIRE",
         "actor": "red_fighter_1", "target": "blue_awacs"},
        # 毁伤事件缺坐标时回退到目标平台的落位
        {**common, "sim_time_sec": 3.0, "event_type": "KILL",
         "actor": "red_fighter_1", "target": "blue_awacs",
         "lat": None, "lon": None, "alt_m": None},
        # 无目标也无坐标：留在数据库，不占三维实体
        {**common, "sim_time_sec": 4.0, "event_type": "MESSAGE",
         "actor": "red_fighter_1", "target": "", "lat": None, "lon": None,
         "alt_m": None},
    ]
    packets = build_czml(LAYDOWN, events=events)
    event_packets = packets_of(packets, "evt-")
    # 一个事件现在带多个动画包：探测波束+锁定、发射弹道+弹体、毁伤标记+残骸
    assert len(event_packets) == 6
    assert {item["properties"]["subkind"] for item in event_packets} == {
        "beam", "lock", "trajectory", "missile", "marker", "wreck",
    }

    detection = next(item for item in event_packets if item["properties"]["event_type"] == "DETECTION")
    assert detection["properties"]["subkind"] == "beam"
    assert detection["availability"].endswith("/2026-01-01T00:00:04.000Z")
    assert len(detection["polyline"]["positions"]["cartographicDegrees"]) == 6

    kill = next(item for item in event_packets if item["properties"]["event_type"] == "KILL")
    assert kill["label"]["text"] == "毁伤"
    # cartographicDegrees 静态写法是 [lon, lat, height]；位置取目标在 t=3s 时刻的航路位置
    assert kill["position"]["cartographicDegrees"][:2] == pytest.approx([123.0, 31.0], abs=0.02)

    # 上限限制的是输入事件数（只留第一条探测），不是动画包数
    capped = build_czml(LAYDOWN, events=events, max_events=1)
    capped_packets = packets_of(capped, "evt-")
    assert {item["properties"]["event_type"] for item in capped_packets} == {"DETECTION"}
    assert {item["properties"]["subkind"] for item in capped_packets} == {"beam", "lock"}
    assert not packets_of(build_czml(LAYDOWN, events=events, include_events=False), "evt-")


def _event(event_type: str, moment: float, actor: str, target: str, **extra) -> dict:
    """构造一条路由口径的归一化事件（payload 键，与 event_row 一致）。"""
    base = {
        "sim_time_sec": moment,
        "event_type": event_type,
        "actor": actor,
        "target": target,
        "lat": None,
        "lon": None,
        "alt_m": None,
        "payload": {},
    }
    base.update(extra)
    return base


def test_fire_trajectory_pairs_matching_engagement():
    events = [
        _event("FIRE", 10.0, "red_fighter_1", "blue_awacs",
               payload={"weapon": "PL-15", "engagement": 7}),
        _event("HIT", 40.0, "red_fighter_1", "blue_awacs",
               payload={"engagement": 7, "result": "KILLED"}),
        # 交战编号对不上的终端事件不许配给这发弹
        _event("HIT", 50.0, "red_fighter_1", "blue_awacs",
               payload={"engagement": 8, "result": "KILLED"}),
        # 没有任何终端事件的发射退回瞬时连线，不编造飞行时长
        _event("FIRE", 100.0, "red_fighter_1", "blue_awacs",
               payload={"weapon": "PL-15", "engagement": 9}),
    ]
    packets = build_czml(LAYDOWN, events=events)
    traj = next(item for item in packets if item["id"] == "evt-0-fire-traj")
    assert traj["availability"].startswith("2026-01-01T00:00:10.000Z/")
    assert traj["availability"].endswith("/2026-01-01T00:00:40.000Z")
    coords = traj["polyline"]["positions"]["cartographicDegrees"]
    assert len(coords) == 27  # 9 个采样点 × (lon, lat, alt)
    assert coords[:2] == pytest.approx([120.0, 30.0], abs=0.1)
    assert coords[-3:-1] == pytest.approx([123.0, 31.1], abs=0.1)

    missile = next(item for item in packets if item["id"] == "evt-0-fire-msl")
    samples = missile["position"]["cartographicDegrees"]
    assert len(samples) == 8  # 发射/命中两个时刻 × (t, lon, lat, alt)
    assert samples[0].startswith("2026-01-01T00:00:10")
    assert samples[4].startswith("2026-01-01T00:00:40")
    assert missile["label"]["text"] == "PL-15"

    unpaired = next(item for item in packets if item["id"] == "evt-3-fire")
    assert unpaired["properties"]["subkind"] == "line"
    assert unpaired["availability"].endswith("/2026-01-01T00:01:43.000Z")


def test_kill_wreck_marker_and_platform_destroyed_property():
    events = [_event("KILL", 30.0, "red_fighter_1", "blue_awacs")]
    packets = build_czml(LAYDOWN, events=events)

    wreck = next(item for item in packets if item["id"] == "evt-0-kill-wreck")
    # 残骸标记持续到场景结束（600 s），而不是命中后只闪 5 秒
    assert wreck["availability"].endswith("/2026-01-01T00:10:00.000Z")
    assert "损毁" in wreck["label"]["text"]
    assert wreck["properties"]["destroyed_at_sec"] == pytest.approx(30.0)

    victim = next(item for item in packets if item["id"] == "plat-blue_awacs")
    assert victim["properties"]["destroyed_at_sec"] == pytest.approx(30.0)
    shooter = next(item for item in packets if item["id"] == "plat-red_fighter_1")
    assert "destroyed_at_sec" not in shooter["properties"]

    plain = build_czml(LAYDOWN, events=events, include_events=False)
    assert not any("destroyed_at_sec" in item.get("properties", {}) for item in plain)


def test_bm_assignment_links_assigning_shooter_and_target():
    events = [
        _event("BM_ASSIGNMENT", 5.0, "red_destroyer", "blue_awacs",
               payload={"assigned": "red_fighter_1", "weapon_type": "AAM",
                        "track_id": "T1"}),
    ]
    packets = build_czml(LAYDOWN, events=events)
    assign = next(item for item in packets if item["id"] == "evt-0-bm-assign")
    engage = next(item for item in packets if item["id"] == "evt-0-bm-engage")
    # 指配段画虚线（节点→射手），交战段画实线（射手→目标）
    assert "polylineDash" in assign["polyline"]["material"]
    assert "polylineGlow" in engage["polyline"]["material"]
    assign_coords = assign["polyline"]["positions"]["cartographicDegrees"]
    assert assign_coords[:2] == pytest.approx([122.0, 29.0], abs=0.05)
    assert assign_coords[3:5] == pytest.approx([120.0, 30.0], abs=0.05)
    engage_coords = engage["polyline"]["positions"]["cartographicDegrees"]
    assert engage_coords[3:5] == pytest.approx([123.0, 31.0], abs=0.05)


def test_event_endpoints_follow_route_position_at_event_time():
    """t=200s 时红机已向北飞约 43 km（0.39°），蓝机约 36 km（0.32°）。"""
    events = [_event("DETECTION", 200.0, "red_fighter_1", "blue_awacs")]
    packets = build_czml(LAYDOWN, events=events)
    beam = next(item for item in packets if item["properties"].get("subkind") == "beam")
    start_lon, start_lat, _alt = beam["polyline"]["positions"]["cartographicDegrees"][:3]
    end_lon, end_lat, _alt2 = beam["polyline"]["positions"]["cartographicDegrees"][3:]
    assert start_lon == pytest.approx(120.0, abs=0.01)
    assert start_lat == pytest.approx(30.39, abs=0.06)
    assert end_lon == pytest.approx(123.0, abs=0.01)
    assert end_lat == pytest.approx(31.32, abs=0.06)
    # 锁定标记落在目标的同一时刻位置
    lock = next(item for item in packets if item["properties"].get("subkind") == "lock")
    assert lock["position"]["cartographicDegrees"][1] == pytest.approx(end_lat)


def test_jamming_beam_carries_js_db_on_lock_marker():
    events = [
        _event("JAMMING", 5.0, "red_fighter_1", "blue_awacs",
               payload={"js_db": 12.5, "range_km": 80.0}),
    ]
    packets = build_czml(LAYDOWN, events=events)
    beam = next(item for item in packets if item["properties"].get("subkind") == "beam")
    assert beam["polyline"]["width"] == 4
    lock = next(item for item in packets if item["properties"].get("subkind") == "lock")
    assert lock["properties"]["js_db"] == pytest.approx(12.5)
    assert lock["label"]["text"] == "压制"


def test_icon_mapping_matches_wizard_rules():
    assert icon_key({"model": "j10c", "role": "fighter"}) == "j10"
    assert icon_key({"model": "f35c", "role": "fighter"}) == "f35"
    assert icon_key({"model": "", "role": "awacs"}) == "e3_awacs"
    assert icon_key({"model": "", "role": ""}) == ""
    assert icon_category({"model": "j10c", "role": "fighter", "domain": "air"}) == "fighter"
    assert icon_category({"material": "x", "role": "destroyer", "domain": "surface"}) == "warship"
    assert icon_category({"role": "unknown", "domain": "space"}) == "satellite"
    assert icon_category({"role": "unknown", "domain": "unknown"}) == "generic"
    assert icon_image("warship") == "/icons/warship.svg"
    assert icon_image("not-a-category") == "/icons/generic.svg"


def test_heading_geometry_matches_render_bearing():
    """实例偏移与 `destination` 球面正算一致（东向 2 km）。"""
    layout = instance_layout(czml_laydown())
    first, second = layout["red_fighter_1"], layout["red_fighter_2"]
    expected = destination(first.lat, first.lon, 90.0, 2.0)
    assert second.lat == pytest.approx(expected[0], abs=1e-9)
    assert second.lon == pytest.approx(expected[1], abs=1e-9)


def test_model_manifest_files_exist_in_web_public():
    """清单非空时每个模型文件必须真实躺在 web/public/models 下（部署时随 dist 走）。

    模型资产可被整体移除（当前状态）：清单缺失/为空时所有分类都必须回退
    到军标（`model_for_category` 返回 None），三维链路不受影响。
    """
    manifest = viz_icons._model_manifest()
    if not manifest:
        assert model_for_category("fighter") is None
        return
    models_dir = Path(__file__).resolve().parent.parent / "web" / "public" / "models"
    for category, entry in manifest.items():
        assert category in ICON_CATEGORIES
        assert entry["scale"] > 0
        assert (models_dir / entry["file"]).is_file(), category
        assert model_for_category(category) == (f"/models/{entry['file']}", entry["scale"])


def test_near_models_attach_by_category(monkeypatch):
    """有模型的分类挂 model 图形并给军标加远距离条件；无模型的分类只显示军标。"""
    fake = {
        "fighter": {"file": "av8.glb", "scale": 58.8235},
        "satellite": {"file": "sat.glb", "scale": 40.0},
    }
    monkeypatch.setattr(viz_icons, "_model_manifest", lambda: fake)
    packets = build_czml(LAYDOWN, include_events=False, include_models=True)

    fighter = next(item for item in packets if item["id"] == "plat-red_fighter_1")
    assert fighter["model"]["gltf"] == "/models/av8.glb"
    assert fighter["model"]["scale"] == pytest.approx(58.8235)
    assert fighter["model"]["distanceDisplayCondition"] == {
        "lowerBound": 0.0,
        "upperBound": MODEL_NEAR_M,
    }
    assert fighter["billboard"]["distanceDisplayCondition"] == {
        "lowerBound": MODEL_NEAR_M,
        "upperBound": 1.0e308,
    }
    assert fighter["properties"]["model_uri"] == "/models/av8.glb"

    # 驱逐舰分类 warship 不在假清单里：无模型、军标无距离条件（始终显示）
    ship = next(item for item in packets if item["id"] == "plat-red_destroyer")
    assert "model" not in ship
    assert "distanceDisplayCondition" not in ship["billboard"]

    # 卫星走轨道包，同样挂近景模型
    satellite = next(item for item in packets if item["id"] == "plat-blue_sat")
    assert satellite["model"]["gltf"] == "/models/sat.glb"

    plain = build_czml(LAYDOWN, include_events=False, include_models=False)
    assert not any("model" in item for item in plain)
    # 默认关闭：当前通用模型质量未达标，路由层不传参时只显示军标
    default = build_czml(LAYDOWN, include_events=False)
    assert not any("model" in item for item in default)


def test_epoch_is_deterministic():
    packets = build_czml(LAYDOWN)
    assert packets[0]["properties"]["epoch"] == DEFAULT_EPOCH
    assert datetime.fromisoformat(DEFAULT_EPOCH.replace("Z", "+00:00")).tzinfo == timezone.utc
