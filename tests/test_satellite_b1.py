"""切片 B-1：卫星确定性资产链接、空间装备填充与经度回绕清洗。"""

from __future__ import annotations

import pytest

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.parse import _sanitize_payload
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

HAIYANG_REQ = (
    "红方 1 颗 Haiyang 海洋卫星携带通信终端在 26.5 度北 123.5 度东上空过顶侦察，"
    "发现目标后向红方 1 个指挥所发送目标消息，仿真 600 秒"
)
JILIN_CAPELLA_REQ = (
    "红方 1 颗 Jilin 光学卫星在 31.8 度北 120.8 度东上空过顶侦察，"
    "轨道高度 540 公里、倾角 97.5 度，蓝方 1 颗 Capella 雷达卫星在 31.5 度北 121.5 度东上空运行，"
    "仿真 600 秒"
)


def _sat_platform(name: str, side: str, role: str = "satellite", lat: float = 26.5, lon: float = 123.5, equipment=None) -> PlatformSpec:
    return PlatformSpec(
        name=name,
        side=side,
        domain="space",
        role=role,
        count=1,
        equipment=list(equipment or []),
        route=[Waypoint(lat=lat, lon=lon)],
    )


def test_extract_units_named_satellite_asset_keys():
    """通用 satellite 角色的点名卫星也能确定性填 asset_key（covers 口径）。"""
    spec, _ = extract_requirement_spec(HAIYANG_REQ)
    satellite_units = [u for u in spec.units if u.role_key == "satellite"]
    assert [(u.side, u.asset_key) for u in satellite_units] == [("red", "sat_haiyang")]

    spec, _ = extract_requirement_spec(JILIN_CAPELLA_REQ)
    by_side = {u.side: u.asset_key for u in spec.units if u.role_key == "satellite"}
    assert by_side == {"red": "sat_jilin_optical", "blue": "sat_capella"}


def test_pipeline_links_generic_satellite_to_asset_orbit():
    """模型未给 model_mention 时，单位事实资产仍链接并采用资产轨道与载荷装备。"""
    spec, _ = extract_requirement_spec(HAIYANG_REQ)
    laydown = Laydown(
        scenario="b1-link",
        duration_sec=600,
        platforms=[_sat_platform("red_satellite", "red")],
    )
    run_pipeline(laydown, spec)
    platform = laydown.platforms[0]
    assert platform.asset_key == "sat_haiyang"
    assert platform.orbit_alt_km == pytest.approx(776.1)
    assert platform.orbit_incl_deg == pytest.approx(98.6)
    equipment = [str(item) for item in platform.equipment]
    assert "eoir" in equipment  # Haiyang 资产光学载荷


def test_pipeline_recon_role_platform_finds_generic_unit_asset():
    """平台写 recon_satellite、单位事实写 satellite 时经 covers 登记仍能链接。"""
    spec, _ = extract_requirement_spec(HAIYANG_REQ)
    laydown = Laydown(
        scenario="b1-link-recon",
        duration_sec=600,
        platforms=[_sat_platform("red_satellite", "red", role="recon_satellite")],
    )
    run_pipeline(laydown, spec)
    assert laydown.platforms[0].asset_key == "sat_haiyang"


def test_pipeline_space_equipment_union_fill_idempotent():
    """空间装备按并集填充资产传感器族（保留 comm），且重跑幂等。"""
    spec, _ = extract_requirement_spec(JILIN_CAPELLA_REQ)
    laydown = Laydown(
        scenario="b1-equip",
        duration_sec=600,
        platforms=[
            _sat_platform("red_satellite", "red", lat=31.8, lon=120.8),
            _sat_platform("blue_satellite", "blue", lat=31.5, lon=121.5, equipment=["comm"]),
        ],
    )
    run_pipeline(laydown, spec)
    by_name = {platform.name: platform for platform in laydown.platforms}
    assert by_name["red_satellite"].asset_key == "sat_jilin_optical"
    assert "eoir" in [str(x) for x in by_name["red_satellite"].equipment]
    assert by_name["blue_satellite"].asset_key == "sat_capella"
    blue_equipment = [str(x) for x in by_name["blue_satellite"].equipment]
    assert "radar" in blue_equipment  # Capella SAR 载荷
    assert "comm" in blue_equipment  # 模型已给的 comm 保留（并集）

    first = [str(x) for x in by_name["blue_satellite"].equipment]
    run_pipeline(laydown, spec)
    assert [str(x) for x in by_name["blue_satellite"].equipment] == first


def _cleaned_lon(lon: float, lat: float = 10.0):
    payload = {"platforms": [{"name": "x", "side": "red", "route": [{"lat": lat, "lon": lon}]}]}
    cleaned = _sanitize_payload(payload)
    route = cleaned["platforms"][0]["route"]
    return route[0]["lon"] if route else None


@pytest.mark.parametrize(
    ("lon_in", "expected"),
    [
        (180.0, 180.0),      # ±180 原样保留
        (-180.0, -180.0),
        (-181.0, 179.0),     # 单次回绕
        (184.3, -175.7),     # #184 的真实坏值形态：回绕而非丢航点
        (360.0, 0.0),        # 360 含端点：回绕到 0
        (-360.0, 0.0),
        (361.0, None),       # 超过一次回绕：丢航点（荒谬值不猜测）
        (-361.0, None),
        (540.0, None),
    ],
)
def test_sanitize_payload_lon_wrap_boundaries(lon_in, expected):
    result = _cleaned_lon(lon_in)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


def test_sanitize_payload_lat_out_of_range_still_dropped():
    assert _cleaned_lon(120.0, lat=95.0) is None
    assert _cleaned_lon(120.0, lat=45.0) == pytest.approx(120.0)


def test_pipeline_links_satellite_without_valid_role_by_side():
    """模型漏写/写错角色时，同侧唯一资产仍确定性回填（apply_models 先于角色回填）。"""
    spec, _ = extract_requirement_spec(HAIYANG_REQ)
    platform = PlatformSpec(
        name="red_satellite",
        side="red",
        domain="space",
        role=None,
        count=1,
        route=[Waypoint(lat=26.5, lon=123.5)],
    )
    laydown = Laydown(scenario="b1-norole", duration_sec=600, platforms=[platform])
    run_pipeline(laydown, spec)
    assert laydown.platforms[0].asset_key == "sat_haiyang"


def test_space_sensor_named_by_payload_family_and_evaluate():
    """卫星几何传感器按声明载荷族命名；装备:传感器检查按 geo 存在性裁决空间载荷。"""
    from afsim_lg.acceptance.checks import evaluate
    from afsim_lg.laydown.build import _contract_of
    from afsim_lg.laydown.render import render

    spec, _ = extract_requirement_spec(JILIN_CAPELLA_REQ)
    laydown = Laydown(
        scenario="b1-sensor-name",
        duration_sec=600,
        platforms=[
            _sat_platform("red_satellite", "red", lat=31.8, lon=120.8),
            _sat_platform("blue_satellite", "blue", lat=31.5, lon=121.5),
        ],
    )
    run_pipeline(laydown, spec)
    text = render(laydown)["main.txt"]
    assert "sensor eoir WSF_GEOMETRIC_SENSOR" in text
    assert "sensor radar WSF_GEOMETRIC_SENSOR" in text

    checks, _ = evaluate(_contract_of(laydown), text, None)
    sensor_checks = [c for c in checks if c["name"] == "装备:传感器"]
    assert sensor_checks and sensor_checks[0]["ok"] is True


def test_comm_check_ignores_space_geo_detections_as_tracks():
    """卫星几何探测不计入可共享航迹，数据链场景不因卫星探测误判未上报（B-1）。"""
    from afsim_lg.acceptance.function_checks import _function_checks

    spec, _ = extract_requirement_spec(JILIN_CAPELLA_REQ)
    laydown = Laydown(
        scenario="b1-comm",
        duration_sec=600,
        platforms=[
            _sat_platform("red_satellite", "red", lat=31.8, lon=120.8, equipment=["comm"]),
            _sat_platform("blue_satellite", "blue", lat=31.5, lon=121.5, equipment=["comm"]),
        ],
    )
    run_pipeline(laydown, spec)
    evidence = {
        "detections_by_actor": {"red_satellite": 5, "blue_satellite": 5},
        "messages_by_actor": {},
        "detected_attempts": 10,
    }
    checks = _function_checks(laydown, evidence, None, JILIN_CAPELLA_REQ)
    failed_comm = [c for c in checks if c["name"] == "通信链路" and not c["ok"]]
    assert failed_comm == []
