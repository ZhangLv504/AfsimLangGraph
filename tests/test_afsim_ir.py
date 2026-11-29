"""AFSIM IR 的不可变性、序列化与结构校验。"""

from dataclasses import FrozenInstanceError

import pytest

from afsim_lg.afsim_ir import (
    Component,
    PlatformInstance,
    PlatformType,
    Scenario,
    serialize_blueprint,
    serialize_single,
    validate_ir,
)
from afsim_lg.blueprint.compose import _compose_legacy, compose
from afsim_lg.config import get_settings
from afsim_lg.laydown.render import _render_legacy, build_ir, render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def _laydown() -> Laydown:
    return Laydown(
        scenario="IR 测试",
        duration_sec=120,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar", "aam"],
                route=[
                    Waypoint(lat=30, lon=120, alt_m=8000, speed_kts=300),
                    Waypoint(lat=30.1, lon=120.1, alt_m=8000),
                ],
            )
        ],
    )


def test_single_file_ir_serialization_matches_legacy_bytes():
    laydown = _laydown()
    ir = build_ir(laydown)
    files = serialize_single(ir)

    assert files.ir is ir
    assert files["main.txt"] == _render_legacy(laydown)["main.txt"]
    assert render(laydown)["main.txt"] == files["main.txt"]
    assert validate_ir(ir) == []
    assert ir.platform_types[0].components


def test_blueprint_ir_serialization_matches_legacy_files():
    laydown = _laydown()
    blueprint = compose(laydown)
    legacy = _compose_legacy(laydown)

    assert blueprint.ir is not None
    assert blueprint.files == legacy.files
    assert serialize_blueprint(blueprint.ir) == legacy.files
    assert validate_ir(blueprint.ir) == []


def test_ir_nodes_are_immutable_and_components_have_stable_fingerprint():
    component = Component(
        key="RADAR_TEST",
        family="radar",
        name="RADAR_TEST",
        base_type="WSF_RADAR_SENSOR",
        text="sensor RADAR_TEST WSF_RADAR_SENSOR\nend_sensor\n",
    )
    assert component.fingerprint() == "RADAR_TEST"
    assert component.filename == "components/radar_test.txt"
    with pytest.raises(FrozenInstanceError):
        component.key = "CHANGED"


def test_legacy_render_switch_bypasses_ir_serializers(monkeypatch):
    monkeypatch.setenv("AFSIM_RENDER", "legacy")
    get_settings.cache_clear()
    laydown = _laydown()

    assert render(laydown) == _render_legacy(laydown)
    blueprint = compose(laydown)
    assert blueprint.ir is None
    assert blueprint.files == _compose_legacy(laydown).files
    monkeypatch.undo()
    get_settings.cache_clear()


def test_ir_validation_rejects_missing_type_and_duplicate_names():
    missing = Scenario(
        duration_sec=60,
        platforms=(PlatformInstance("red_1", "MISSING", ("platform red_1 MISSING",)),),
    )
    assert any("未定义类型" in error for error in validate_ir(missing))

    duplicate = Scenario(
        duration_sec=60,
        platform_types=(
            PlatformType("TYPE", "WSF_PLATFORM", ("platform_type TYPE WSF_PLATFORM",)),
            PlatformType("TYPE", "WSF_PLATFORM", ("platform_type TYPE WSF_PLATFORM",)),
        ),
    )
    assert any("重复 platform_type" in error for error in validate_ir(duplicate))

    wrong_category = Scenario(
        duration_sec=60,
        platform_types=(
            PlatformType(
                "TYPE",
                "WSF_PLATFORM",
                ("platform_type TYPE WSF_PLATFORM",),
                components=(
                    Component(
                        key="BAD",
                        family="sensor",
                        name="BAD",
                        base_type="WSF_WEAPON",
                        text="sensor BAD WSF_WEAPON\nend_sensor\n",
                    ),
                ),
            ),
        ),
    )
    assert any("类别不符" in error for error in validate_ir(wrong_category))
