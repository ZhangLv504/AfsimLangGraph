"""数据驱动组件注册表契约。"""

import math

import pytest

from afsim_lg.afsim_ir import PlatformType, Scenario, validate_ir
from afsim_lg.catalog import build, default_for, get, validate_registry
from afsim_lg.catalog.registry import _REGISTRY
from afsim_lg.config import get_settings
from afsim_lg.laydown.build_ir.weapons import _weapon_block


def test_registry_contains_all_equipment_families_and_valid_evidence():
    expected = {
        "radar", "eoir", "esm", "jammer", "comm", "aam", "sam", "gun",
        "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm",
    }
    assert expected <= set(_REGISTRY)
    assert validate_registry(get_settings().project_root) == []
    assert default_for("aam", "air").key == "aam"
    assert default_for("atgm", "air").key == "atgm"
    assert default_for("atgm", "ground").key == "atgm"
    with pytest.raises(KeyError, match="不支持域"):
        default_for("aam", "ground")


def test_registry_rejects_unknown_non_finite_and_bool_numbers():
    with pytest.raises(ValueError, match="未知参数"):
        build("radar", {"unknown": 1})
    with pytest.raises(ValueError, match="必须是数字"):
        build("radar", {"frequency_mhz": True})
    with pytest.raises(ValueError, match="有限数字"):
        build("radar", {"frequency_mhz": math.nan})
    with pytest.raises(ValueError, match="下限"):
        build("aam", {"quantity": 0})


def test_radar_default_range_preserves_legacy_fingerprint():
    default = build("radar", {"frequency_mhz": 9000}).component
    explicit = build("radar", {"range_km": 148.16, "frequency_mhz": 9000}).component
    assert default.key == "RADAR_80NM_9000MHZ"
    assert explicit.key == "RADAR_148KM_9000MHZ"
    assert default.lines[0] == "sensor RADAR_80NM_9000MHZ WSF_RADAR_SENSOR"


def test_weapon_build_matches_legacy_block_bytes():
    params = {"quantity": 4, "depth": 2, "increment": 3, "cooperative": False}
    assert list(build("aam", params).lines) == _weapon_block("aam", 4, 2, 3)
    assert list(build("artillery", {"weapon_range_km": 20}).lines) == [
        "   weapon arty ARTY_152",
        "   end_weapon",
    ]


def test_component_build_feeds_ir_validation():
    node = build("radar").component
    ir = Scenario(
        duration_sec=60,
        platform_types=(
            PlatformType(
                "TYPE",
                "WSF_PLATFORM",
                ("platform_type TYPE WSF_PLATFORM",),
                components=(node,),
            ),
        ),
    )
    assert validate_ir(ir) == []
    assert get("radar").acceptance == ("SENSOR_DETECTION_ATTEMPT", "SENSOR_TRACK_INITIATED")
