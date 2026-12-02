"""Slice B2：IR 层统一规格绑定、严格优先级与单文件/蓝图多槽位对齐测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from afsim_lg.afsim.runner import run_mission
from afsim_lg.afsim_ir import validate_ir
from afsim_lg.assets import default_catalog
from afsim_lg.assets.render_bridge import profile_to_platform_spec
from afsim_lg.blueprint.compose import compose, render_blueprint
from afsim_lg.config import get_settings
from afsim_lg.laydown.render import build_ir, render
from afsim_lg.laydown.schema import ComponentRef, Laydown, PlatformSpec, Waypoint


def _fps132_laydown(
    *,
    radar_range_km: float | None = None,
    radar_frequency_mhz: float = 9000.0,
) -> Laydown:
    return Laydown(
        scenario="fps132",
        duration_sec=120.0,
        radar_range_km=radar_range_km,
        radar_frequency_mhz=radar_frequency_mhz,
        platforms=[
            PlatformSpec(
                name="blue_ewr",
                side="blue",
                domain="ground",
                role="radar_site",
                asset_key="radar_an_fps_132_ewr",
                equipment=["radar", "comm"],
                commander=True,
                route=[Waypoint(lat=32.5, lon=120.2, alt_m=0.0, speed_kts=0.0)],
            )
        ],
    )


def test_mainline_safe_whitelist_applies_range_and_freq_without_power_or_beam() -> None:
    laydown = _fps132_laydown()
    main_txt = render(laydown)["main.txt"]
    bp = render_blueprint(laydown)

    for text in (main_txt, bp["globals.txt"] + "\n" + "\n".join(bp.values())):
        assert "one_m2_detect_range 540.0 nm" in text
        assert "frequency 435 mhz" in text
        # 探针硬防线：主线默认绝不透传未校核功率与致盲窄波束
        assert "power 200 kw" in text
        assert "power 900000 w" not in text
        assert "SEARCH_ANTENNA_B" not in text


def test_explicit_requirement_params_beat_asset_and_component_ref() -> None:
    laydown_asset = _fps132_laydown(radar_range_km=150.0, radar_frequency_mhz=3000.0)
    laydown_ref = Laydown(
        scenario="explicit_override",
        duration_sec=120.0,
        radar_range_km=150.0,
        radar_frequency_mhz=3000.0,
        platforms=[
            PlatformSpec(
                name="blue_ewr",
                side="blue",
                domain="ground",
                role="radar_site",
                equipment=[
                    ComponentRef(
                        "radar",
                        params={"range_km": 370.4, "frequency_mhz": 435.0},
                    ),
                    "comm",
                ],
                commander=True,
                route=[Waypoint(lat=32.5, lon=120.2, alt_m=0.0, speed_kts=0.0)],
            )
        ],
    )

    for laydown in (laydown_asset, laydown_ref):
        single = render(laydown)["main.txt"]
        assert "one_m2_detect_range 81.0 nm" in single
        assert "frequency 3000 mhz" in single
        assert "435 mhz" not in single

        bp = render_blueprint(laydown)
        joined = "\n".join(bp.values())
        assert "one_m2_detect_range 81.0 nm" in joined
        assert "frequency 3000 mhz" in joined
        assert "435 mhz" not in joined


def test_single_file_and_blueprint_align_on_multislot_and_b_level_radar() -> None:
    profile = default_catalog().resolve("F-35A").profile
    assert profile is not None
    platform, _ = profile_to_platform_spec(profile, side="blue")
    laydown = Laydown(scenario="f35a_b", duration_sec=5.0, platforms=[platform])

    ir = build_ir(laydown)
    assert validate_ir(ir) == []
    single_txt = render(laydown)["main.txt"]

    bp = compose(laydown)
    assert bp.ir is not None
    assert validate_ir(bp.ir) == []
    globals_txt = bp.files["globals.txt"]
    bp_main = bp.files["main.txt"]

    # 单文件与蓝图均包含波束方向图定义、160 W 功率、四路光电槽位
    assert "antenna_pattern SEARCH_ANTENNA_B2P5X2P5" in single_txt
    assert "antenna_pattern SEARCH_ANTENNA_B2P5X2P5" in globals_txt
    assert "power 160 w" in single_txt
    assert any("power 160 w" in content for content in bp.files.values())
    for slot in ("sensor eoir ", "sensor eoir_2 ", "sensor eoir_3 ", "sensor eoir_4 "):
        assert slot in single_txt
        assert slot in bp_main

    # 蓝图对同参数多路 EOIR 只产出 1 份组件定义文件，而 main.txt 挂载 4 个实例
    eoir_files = [name for name in bp.files if name.startswith("components/eoir")]
    assert eoir_files == ["components/eoir_default.txt"]


def test_different_corpus_assets_on_same_side_do_not_collide_platform_type() -> None:
    laydown = Laydown(
        scenario="two_radars",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="blue_ewr",
                side="blue",
                domain="ground",
                role="radar_site",
                asset_key="radar_an_fps_132_ewr",
                equipment=["radar", "comm"],
                commander=True,
                route=[Waypoint(lat=32.5, lon=120.2, alt_m=0.0, speed_kts=0.0)],
            ),
            PlatformSpec(
                name="blue_generic_radar",
                side="blue",
                domain="ground",
                role="radar_site",
                equipment=["radar", "comm"],
                route=[Waypoint(lat=32.6, lon=120.3, alt_m=0.0, speed_kts=0.0)],
            ),
        ],
    )

    ir = build_ir(laydown)
    assert validate_ir(ir) == []
    assert len(ir.platform_types) == 2
    main_txt = render(laydown)["main.txt"]
    assert "one_m2_detect_range 540.0 nm" in main_txt
    assert "one_m2_detect_range 80 nm" in main_txt


@pytest.mark.engine
@pytest.mark.skipif(
    not get_settings().mission_exe.is_file(), reason="mission.exe not installed"
)
def test_mission_loads_b_level_f35a_single_and_blueprint(tmp_path: Path) -> None:
    profile = default_catalog().resolve("F-35A").profile
    assert profile is not None
    platform, _ = profile_to_platform_spec(profile, side="blue")
    laydown = Laydown(scenario="f35a_b_engine", duration_sec=5.0, platforms=[platform])

    single_dir = tmp_path / "single"
    single_dir.mkdir()
    (single_dir / "output").mkdir()
    (single_dir / "main.txt").write_text(render(laydown)["main.txt"], encoding="utf-8")
    res_single = run_mission(single_dir, "main.txt", timeout_sec=60)
    assert res_single.ok, res_single.errors

    bp_dir = tmp_path / "blueprint"
    bp_dir.mkdir()
    (bp_dir / "output").mkdir()
    for rel, content in render_blueprint(laydown).items():
        target = bp_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    res_bp = run_mission(bp_dir, "main.txt", timeout_sec=60)
    assert res_bp.ok, res_bp.errors
