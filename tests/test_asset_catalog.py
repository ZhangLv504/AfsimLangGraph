"""统一平台资产库（方案 B · Slice B0）单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from afsim_lg import cli
from afsim_lg.assets import (
    CatalogCompileError,
    PlatformCatalog,
    compile_catalog,
    load_curated_overlay,
)
from afsim_lg.assets.render_bridge import (
    SLOT_SUPPORTED,
    build_asset_scenario,
    profile_to_component_refs,
    profile_to_platform_spec,
    run_asset_baseline,
)
from afsim_lg.laydown.platforms import MODELS, PROMPT_MODELS
from afsim_lg.laydown.roles import role_by_key


@pytest.fixture(scope="module")
def catalog() -> PlatformCatalog:
    return PlatformCatalog.load()


def test_curated_matches_legacy_models_field_by_field(catalog: PlatformCatalog) -> None:
    overlay = {item["key"]: item for item in load_curated_overlay()}
    assert len(overlay) == len(MODELS) >= 60
    assert len(PROMPT_MODELS) == 19

    curated_profiles = {profile.key: profile for profile in catalog.by_tier("curated")}
    assert set(curated_profiles) == {model.key for model in MODELS}

    for model in MODELS:
        role = role_by_key(model.role)
        assert role is not None
        item = overlay[model.key]
        assert item["label"] == model.label
        assert tuple(item["aliases"]) == model.aliases
        assert item["domain"] == role.domain
        assert item["role_key"] == model.role
        assert item["radar_rcs_m2"] == model.radar_rcs_m2
        assert item["radar_range_km"] == model.radar_range_km
        assert (tuple(item["alt_m"]) if item["alt_m"] else None) == model.alt_m
        assert (tuple(item["speed_kts"]) if item["speed_kts"] else None) == model.speed_kts
        assert tuple(item["default_equipment"]) == model.equipment

        profile = curated_profiles[model.key]
        assert profile.label == model.label
        assert profile.aliases == model.aliases
        assert profile.domain == role.domain
        assert profile.role_key == model.role
        assert profile.radar_rcs_m2 == model.radar_rcs_m2
        assert profile.radar_range_km == model.radar_range_km
        assert profile.alt_m == model.alt_m
        assert profile.speed_kts == model.speed_kts
        assert profile.default_equipment == model.equipment


def test_compile_rejects_domain_or_role_mismatch_and_weapon(tmp_path: Path) -> None:
    base_overlay = json.loads(
        (Path(__file__).resolve().parents[1] / "afsim_lg" / "assets" / "curated_overlay.json")
        .read_text(encoding="utf-8")
    )

    # 真实陷阱回归：z10 是陆航武装直升机，绝不允许错绑到阿曼 z_10 导弹艇
    bad_z10 = json.loads(json.dumps(base_overlay))
    for item in bad_z10["models"]:
        if item["key"] == "z10":
            item["corpus_id"] = "z_10_dhofar_province_class_ex_b_10"
    p1 = tmp_path / "bad_z10.json"
    p1.write_text(json.dumps(bad_z10, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CatalogCompileError, match="域不匹配|角色不匹配"):
        compile_catalog(overlay_path=p1, require_corpus=True)

    # 不允许绑定 weapon 域
    bad_weapon = json.loads(json.dumps(base_overlay))
    bad_weapon["models"][0]["corpus_id"] = "wp_aim_120d_amraam_p3i_4"
    p2 = tmp_path / "bad_weapon.json"
    p2.write_text(json.dumps(bad_weapon, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CatalogCompileError, match="不存在|武器"):
        compile_catalog(overlay_path=p2, require_corpus=True)

    # 不存在的 corpus_id 必须报错
    bad_missing = json.loads(json.dumps(base_overlay))
    bad_missing["models"][0]["corpus_id"] = "no_such_equipment_id"
    p3 = tmp_path / "bad_missing.json"
    p3.write_text(json.dumps(bad_missing, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(CatalogCompileError, match="不存在"):
        compile_catalog(overlay_path=p3, require_corpus=True)


def test_catalog_loads_curated_only_when_corpus_missing(tmp_path: Path) -> None:
    compiled = compile_catalog(corpus_dir=tmp_path / "missing_corpus", require_corpus=False)
    assert compiled["summary"]["corpus_loaded"] is False
    assert compiled["summary"]["total_profiles"] == len(MODELS)
    cat = PlatformCatalog.from_dict(compiled)
    assert len(cat) == len(MODELS)
    assert cat.resolve("F-35A").profile is not None


def test_resolve_hits_and_strict_anti_false_positives(catalog: PlatformCatalog) -> None:
    assert catalog.resolve("f35a").profile.key == "f35a"
    assert catalog.resolve("F-35A").profile.key == "f35a"
    assert catalog.resolve("f_35a_lightning_ii").profile.key == "f35a"
    assert catalog.resolve("歼-20").profile.key == "j20"
    assert catalog.resolve("歼20").profile.key == "j20"
    assert catalog.resolve("815A").profile.key == "type815a"
    assert catalog.resolve("直-10").profile.key == "z10"
    assert catalog.resolve("AN/FPS-132").profile.key == "radar_an_fps_132_ewr"

    # 晋升经典装备跨域可解析，B-52H 精确命中空军轰炸机而非同名驱逐舰
    assert catalog.resolve("B-52H").profile.key == "b52h"
    for query, expected_key in (
        ("052D", "type052d"),
        ("伯克级", "ddg51"),
        ("弗吉尼亚级", "ssn774"),
        ("红旗-9B", "hq9b"),
        ("遥感卫星", "yaogan"),
    ):
        assert catalog.resolve(query).profile.key == expected_key

    # 抗误报回归：经纬度、时长、通用装备词、泛称平台名必须全部返回 miss
    for non_model in (
        "",
        "120.2",
        "600",
        "1202",
        "30.0",
        "ESM",
        "SAR",
        "UAV",
        "EOIR",
        "blue_submarine",
        "submarine",
        "red_fighter",
        "战斗机",
        "潜艇",
        "预警机",
    ):
        res = catalog.resolve(non_model)
        assert res.kind == "miss", f"{non_model!r} 误命中 {res}"
        assert res.profile is None

    # 多义不猜，返回候选
    ambiguous = catalog.resolve("苏57")
    if ambiguous.kind == "ambiguous":
        assert ambiguous.profile is None
        assert len(ambiguous.candidates) >= 2
    else:
        assert ambiguous.profile is not None


def test_f35a_c_level_alignment_and_degradation_report(catalog: PlatformCatalog) -> None:
    profile = catalog.resolve("F-35A").profile
    assert profile is not None
    refs, report = profile_to_component_refs(profile)
    built = build_asset_scenario([profile], side="blue", scenario="F-35A Lightning II", duration_sec=5.0)
    main_txt = built.files["main.txt"]

    assert "one_m2_detect_range 200.0 nm" in main_txt
    assert "maximum_range 260.0 nm" in main_txt
    assert "frequency 9000 mhz" in main_txt
    assert "frequency_band 19125 mhz 21125 mhz" in main_txt
    assert "radar_signature F35A_SIG" in main_txt
    assert "constant 0.005 m^2" in main_txt

    assert report.slot_supported is SLOT_SUPPORTED
    if SLOT_SUPPORTED:
        assert "power 160 w" in main_txt
        assert "antenna_pattern SEARCH_ANTENNA_B2P5X2P5" in main_txt
        for slot in ("sensor eoir ", "sensor eoir_2 ", "sensor eoir_3 ", "sensor eoir_4 "):
            assert slot in main_txt
    else:
        # C 级降级：eoir 取探测距离最大的 eoir_3 (185.2 km)，跳过其余 eoir 槽位
        assert "eoir" in report.slots_skipped
        assert "eoir_3" not in report.slots_skipped["eoir"]
        assert "radar" in report.renderer_unsupported
        assert "power_w" in report.renderer_unsupported["radar"]
    assert refs


def test_space_orbit_cleaning_handles_boundary_default_and_ecc_mismatch(
    catalog: PlatformCatalog,
) -> None:
    # boundary_default 卫星（150 km / 0° 填充值）必须回退到 550 km / 90°
    ceres = catalog.get("sat_ceres")
    platform_c, report_c = profile_to_platform_spec(ceres)
    assert platform_c.domain == "space"
    assert platform_c.orbit_alt_km == 550.0
    assert platform_c.orbit_incl_deg == 90.0
    assert report_c.orbit_fallback == "boundary_default"
    assert report_c.skipped_reason == "space_uses_geometric_sensor"
    assert report_c.space_domain_ignores_equipment

    # ecc_mismatch 卫星必须采用推导出的 ecc_derived 而非损坏档案 ecc
    kh12_candidates = [p for p in catalog if p.domain == "space" and p.orbit and p.orbit.ecc_mismatch]
    assert kh12_candidates
    sample = kh12_candidates[0]
    platform_m, report_m = profile_to_platform_spec(sample)
    assert report_m.ecc_mismatch is True
    assert platform_m.orbit_ecc == pytest.approx(sample.orbit.ecc)


def test_asset_cli_and_batch_baseline(catalog: PlatformCatalog, tmp_path: Path, capsys) -> None:
    assert cli.main(["asset", "--list"]) == 0
    list_out = json.loads(capsys.readouterr().out)
    assert list_out["by_tier"]["curated"] == len(MODELS)
    assert list_out["weapons_excluded"] == 1093

    out_dir = tmp_path / "f35a_out"
    assert (
        cli.main(
            [
                "asset",
                "--names",
                "F-35A",
                "--side",
                "blue",
                "--duration",
                "120",
                "--out",
                str(out_dir),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert (out_dir / "main.txt").is_file()
    assert (out_dir / "asset_report.json").is_file()
    assert (out_dir / "output").is_dir()

    # 误报/数字输入在 CLI 层明确返回 2
    assert cli.main(["asset", "--names", "600"]) == 2
    capsys.readouterr()

    # 批量抽样 IR 校验必须全过
    baseline = run_asset_baseline(catalog, per_role=2)
    assert baseline.summary["sampling"]["profiles"] > 50
    assert baseline.summary["totals"].get("ir_errors", 0) == 0
