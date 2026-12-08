"""切片 B-5：093 提及补型、破折号归一、数字名重命名回归。"""

from __future__ import annotations

from afsim_lg.assets import default_catalog
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.parse import _sanitize_payload
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

SUB_TEXT = (
    "红方 1 艘 093 型攻击核潜艇在 19.8 度北 118.2 度东水下 160 米潜航，"
    "蓝方 1 艘弗吉尼亚级攻击核潜艇在正东 75 公里外水下 140 米潜航，仿真 1200 秒。"
)


def _payload(**platform_overrides) -> dict:
    platform = {
        "name": "red_submarine",
        "side": "red",
        "domain": "subsurface",
        "role": "submarine",
        "route": [{"lat": 19.8, "lon": 118.2, "alt_m": -160.0}],
    }
    platform.update(platform_overrides)
    return {"platforms": [platform]}


def test_sanitize_completes_digit_mention_when_type_follows():
    """清洗阶段：纯数字提及且原文数字后紧跟“型”时才补全。"""
    cleaned = _sanitize_payload(_payload(model_mention="093"), requirement=SUB_TEXT)
    assert cleaned["platforms"][0]["model_mention"] == "093型"

    # model 字段路径同样补全（表外型号迁入提及）
    cleaned = _sanitize_payload(_payload(model="093"), requirement=SUB_TEXT)
    assert cleaned["platforms"][0]["model_mention"] == "093型"
    assert "model" not in cleaned["platforms"][0]


def test_sanitize_digit_mention_without_type_suffix_unchanged():
    """原文无“型”邻接时不补（不放宽裸数字解析）。"""
    requirement = "红方 1 艘 093 潜艇在 19.8 度北 118.2 度东水下潜航，仿真 300 秒。"
    cleaned = _sanitize_payload(_payload(model_mention="093"), requirement=requirement)
    assert cleaned["platforms"][0]["model_mention"] == "093"


def test_equipment_digit_fallback_requires_spec_backing():
    """离线管线兜底：mention 裸数字仅在本侧单位事实背书时补型链接。"""
    spec, _ = extract_requirement_spec(SUB_TEXT)
    laydown = Laydown(
        scenario="b5-digit",
        duration_sec=1200,
        platforms=[
            PlatformSpec(
                name="red_submarine", side="red", domain="subsurface", role="submarine",
                model_mention="093", route=[Waypoint(lat=19.8, lon=118.2, alt_m=-160.0)],
            )
        ],
    )
    run_pipeline(laydown, spec)
    assert laydown.platforms[0].asset_key == "type093"

    # 无事实背书（无关需求无 093 型单位）时不链接
    other_spec, _ = extract_requirement_spec(
        "红方 1 艘潜艇在 19.8 度北 118.2 度东水下巡逻，仿真 300 秒。"
    )
    bare = Laydown(
        scenario="b5-digit-neg",
        duration_sec=300,
        platforms=[
            PlatformSpec(
                name="red_submarine", side="red", domain="subsurface", role="submarine",
                model_mention="093", route=[Waypoint(lat=19.8, lon=118.2, alt_m=-160.0)],
            )
        ],
    )
    run_pipeline(bare, other_spec)
    assert bare.platforms[0].asset_key is None


def test_catalog_unicode_dash_variants_resolve_transport():
    """catalog 归一化纳入 Unicode 破折号：运-8 各连字符变体同指运输机资产。"""
    catalog = default_catalog()
    for mention in ("运-8", "运–8", "运—8", "运−8"):
        resolution = catalog.resolve(mention)
        assert resolution.profile is not None, mention
        assert resolution.profile.key == "y_8f_200w_cub", mention


def test_sanitize_digit_leading_platform_name_renamed():
    """数字开头平台名清洗为带阵营前缀（验收实例正则可见，#200 回归）。"""
    payload = {
        "platforms": [
            {
                "name": "052d",
                "side": "red",
                "domain": "surface",
                "role": "destroyer",
                "route": [{"lat": 22.7, "lon": 122.3}],
            }
        ]
    }
    cleaned = _sanitize_payload(payload, requirement="红方 1 艘 052D 型驱逐舰在 22.7 度北 122.3 度东巡逻。")
    assert cleaned["platforms"][0]["name"] == "red_052d"
