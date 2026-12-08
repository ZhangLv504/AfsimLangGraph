"""Laydown v2 的迁移、域模型、组件引用与关系实体契约。"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from afsim_lg import SCHEMA_VERSION
from afsim_lg.blueprint.compose import render_blueprint
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.entities import _project_v2_entities_spec
from afsim_lg.domain.tactics import ActionSpec, BehaviorRule, Selector, TriggerSpec
from afsim_lg.laydown.build import _laydown_summary
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import (
    AirPlatformSpec,
    AreaSpec,
    CircleArea,
    ComponentRef,
    GeoPoint,
    GroundPlatformSpec,
    GroupSpec,
    Laydown,
    MissionSpec,
    NetworkSpec,
    PlatformSpec,
    PolygonArea,
    SinglePointLaydown,
    SpacePlatformSpec,
    Waypoint,
    migrate_v1_to_v2,
)

ROOT = Path(__file__).resolve().parents[1]


def test_schema_version_two_migrates_v1_without_mutating_input():
    payload = {
        "schema_version": 1,
        "scenario": "旧想定",
        "platforms": [{"name": "red_fighter", "side": "red", "equipment": ["radar"]}],
    }
    original = json.loads(json.dumps(payload))

    migrated = migrate_v1_to_v2(payload)
    laydown = Laydown.model_validate(payload)

    assert SCHEMA_VERSION == 2
    assert payload == original
    assert migrated["schema_version"] == 2
    assert migrated["platforms"][0]["domain"] == "air"
    assert laydown.schema_version == 2
    assert isinstance(laydown.platforms[0], AirPlatformSpec)
    with pytest.raises(ValidationError):
        Laydown(schema_version=3)


def test_platform_constructor_dispatches_by_domain_and_reclassifies():
    ground = PlatformSpec(
        name="red_tank", side="red", domain="ground", org_per_unit=3, equipment=["gun"]
    )
    space = PlatformSpec(name="red_sat", side="red", domain="space", orbit_alt_km=800)

    assert isinstance(ground, GroundPlatformSpec)
    assert isinstance(space, SpacePlatformSpec)
    assert ground.org_per_unit == 3
    assert space.orbit_alt_km == 800

    ground.domain = "air"
    assert isinstance(ground, AirPlatformSpec)
    assert ground.org_per_unit == 0
    assert "org_per_unit" not in ground.model_dump()

    ground.domain = "ground"
    assert isinstance(ground, GroundPlatformSpec)
    assert ground.org_per_unit == 0


def test_component_ref_remains_string_compatible_and_serializes_variants():
    platform = PlatformSpec(
        name="red_fighter",
        side="red",
        equipment=[
            "radar",
            ComponentRef("jammer", variant="jammer", params={"frequency_mhz": 9100}),
            "radar",
        ],
    )

    assert platform.equipment == ["radar", "jammer"]
    assert "radar" in platform.equipment
    assert set(platform.equipment) == {"radar", "jammer"}
    assert ",".join(platform.equipment) == "radar,jammer"
    dumped = platform.model_dump()["equipment"]
    assert dumped[0] == "radar"
    assert dumped[1] == {
        "family": "jammer", "variant": "jammer", "params": {"frequency_mhz": 9100}
    }
    assert Laydown(platforms=[platform.model_dump()]).platforms[0].equipment[1].params == {
        "frequency_mhz": 9100
    }


@pytest.mark.parametrize(
    "value",
    [
        "sonar",
        {"family": "radar", "variant": ""},
        {"family": "radar", "params": {"range_km": float("nan")}},
        {"family": "radar", "params": []},
    ],
)
def test_component_ref_rejects_invalid_values(value):
    with pytest.raises((ValidationError, ValueError)):
        PlatformSpec(name="x", side="red", equipment=[value])


def test_explicit_component_params_drive_single_and_blueprint_render():
    default = PlatformSpec(name="red_fighter", side="red", equipment=["radar"])
    explicit = PlatformSpec(
        name="red_fighter",
        side="red",
        equipment=[ComponentRef("radar", params={"range_km": 123.0, "reports_side": True})],
    )
    default_text = render(Laydown(platforms=[default]))["main.txt"]
    explicit_text = render(Laydown(platforms=[explicit]))["main.txt"]
    default_blueprint = render_blueprint(Laydown(platforms=[default]))
    blueprint = render_blueprint(Laydown(platforms=[explicit]))

    assert default_text != explicit_text
    assert "reports_side" in explicit_text
    assert "_C" in explicit_text
    assert dict(blueprint) != dict(default_blueprint)
    assert "_C" in blueprint["main.txt"]
    with pytest.raises(KeyError):
        render(
            Laydown(
                platforms=[
                    PlatformSpec(
                        name="red_fighter",
                        side="red",
                        equipment=[ComponentRef("radar", variant="missing")],
                    )
                ]
            )
        )


def test_entities_validate_members_geometry_and_mission_references():
    laydown = Laydown(
        platforms=[PlatformSpec(name="red_fighter", side="red", count=2)],
        groups=[GroupSpec(name="pair", members=["red_fighter_1", "red_fighter_2"], leader="red_fighter_1")],
        networks=[NetworkSpec(name="link", members=["red_fighter"], commander="red_fighter")],
        areas=[
            AreaSpec(
                name="zone",
                kind="no_fly",
                geometry=CircleArea(center=GeoPoint(lat=30, lon=120), radius_km=20),
            )
        ],
        missions=[MissionSpec(name="patrol", executors=["pair"], area="zone", start_sec=0, end_sec=120)],
    )

    assert laydown.entity_summary() == {
        "groups": 1, "networks": 1, "areas": 1, "missions": 1
    }
    with pytest.raises(ValidationError):
        Laydown(
            platforms=[PlatformSpec(name="red_fighter", side="red")],
            groups=[GroupSpec(name="bad", members=["missing"])],
        )
    with pytest.raises(ValidationError):
        Laydown(
            platforms=[PlatformSpec(name="red_fighter", side="red")],
            missions=[MissionSpec(name="bad", executors=["red_fighter"], area="missing")],
        )
    with pytest.raises(ValidationError):
        Laydown(
            platforms=[PlatformSpec(name="red_fighter", side="red")],
            areas=[AreaSpec(name="bad", geometry=PolygonArea(points=[GeoPoint(lat=0, lon=0)]))],
        )


def test_entity_projection_is_derived_from_spec_and_idempotent():
    requirement = "红方 2 架战斗机在 30 度北 120 度东空域巡逻，双方配数据链，仿真 120 秒"
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    route = [
        Waypoint(lat=30, lon=120, alt_m=8000, speed_kts=400),
        Waypoint(lat=30.2, lon=120),
        Waypoint(lat=30.2, lon=120.2),
        Waypoint(lat=30, lon=120.2),
        Waypoint(lat=30, lon=120),
    ]
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter", side="red", count=2, equipment=["radar", "comm"],
                commander=True, route=route,
            )
        ],
        missions=[MissionSpec(name="explicit", executors=["red_fighter"])],
    )

    _project_v2_entities_spec(laydown, spec)
    first = laydown.model_dump()
    _project_v2_entities_spec(laydown, spec)

    assert laydown.model_dump() == first
    assert laydown.groups[0].members == ["red_fighter_1", "red_fighter_2"]
    assert laydown.networks[0].commander == "red_fighter"
    assert laydown.areas[0].kind == "patrol"
    assert laydown.missions[0].name == "explicit"
    assert all(item.source == "derived" for item in (*laydown.groups, *laydown.networks, *laydown.areas))


def test_duplicate_index_name_remap_keeps_entity_refs_valid_on_revalidation():
    payload = {
        "schema_version": 2,
        "platforms": [
            {
                "name": "red_j20_1",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "model": "j20",
                "count": 2,
            }
        ],
        "groups": [
            {
                "name": "pair",
                "members": ["red_j20_1_1", "red_j20_1_2"],
                "leader": "red_j20_1_1",
                "source": "derived",
            }
        ],
        "networks": [
            {
                "name": "link",
                "members": ["red_j20_1"],
                "commander": "red_j20_1",
                "source": "derived",
            }
        ],
        "missions": [
            {
                "name": "patrol",
                "executors": ["red_j20_1_1"],
                "source": "derived",
            }
        ],
    }

    first = Laydown.model_validate(payload)
    assert first.platforms[0].name == "red_j20"
    assert first.groups[0].members == ["red_j20_1", "red_j20_2"]
    assert first.groups[0].leader == "red_j20_1"
    assert first.networks[0].members == ["red_j20"]
    assert first.networks[0].commander == "red_j20"
    assert first.missions[0].executors == ["red_j20_1"]

    second = Laydown.model_validate(first.model_dump())
    assert second.model_dump() == first.model_dump()


def test_behavior_ids_link_groups_and_missions_without_copying_rules():
    rule = BehaviorRule(
        id="wingman_cover",
        source_quote="僚机掩护",
        actor=Selector(kind="slot", platform_name="red_fighter", slot="wingman"),
        trigger=TriggerSpec(type="on_start"),
        actions=[ActionSpec(op="hold_fire")],
    )
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=2,
                member_roles=["leader", "wingman"],
            )
        ],
        behaviors=[rule],
        groups=[
            GroupSpec(
                name="pair",
                members=["red_fighter_1", "red_fighter_2"],
                leader="red_fighter_1",
            )
        ],
        missions=[MissionSpec(name="cover", executors=["pair"])],
    )

    laydown.link_behaviors_to_entities()
    first = laydown.model_dump()
    laydown.link_behaviors_to_entities()

    assert laydown.model_dump() == first
    assert laydown.groups[0].behavior_ids == ["wingman_cover"]
    assert laydown.missions[0].behavior_ids == ["wingman_cover"]
    assert len(laydown.behaviors) == 1
    with pytest.raises(ValidationError):
        Laydown(
            platforms=[PlatformSpec(name="red_fighter", side="red")],
            groups=[GroupSpec(name="pair", members=["red_fighter"], behavior_ids=["missing"])],
        )


def test_all_v1_golden_fixtures_migrate_and_export_idempotently():
    fixtures = sorted((ROOT / "tests" / "golden" / "fixtures").glob("*.json"))
    # Slice 1 新增 6 份队形夹具 + Slice 3 新增 2 份动态保持夹具 + B-3 混编营夹具 + B-4 轰炸机夹具：共 34 份
    assert len(fixtures) == 34
    for path in fixtures:
        payload = json.loads(path.read_text(encoding="utf-8"))
        first = Laydown.model_validate(payload).export_v1_subset()
        second = Laydown.model_validate(first).export_v1_subset()
        assert first == second, path.name


def test_model_schema_stays_on_v1_subset():
    schema = Laydown.model_input_json_schema()
    assert "schema_version" not in schema["properties"]
    assert not {"groups", "networks", "areas", "missions"} & set(schema["properties"])
    platform = schema["properties"]["platforms"]["items"]
    assert platform["properties"]["domain"] == {
        "type": "string",
        "enum": ["air", "ground", "surface", "subsurface", "space"],
        "default": "air",
    }
    assert platform["additionalProperties"] is False
    assert not {"GroupSpec", "NetworkSpec", "AreaSpec", "MissionSpec"} & set(schema.get("$defs", {}))
    assert platform["properties"]["equipment"]["items"] == {
        "type": "string",
        "enum": [
            "radar", "eoir", "esm", "jammer", "comm", "aam", "sam", "gun",
            "artillery", "rocket", "mortar", "spaa", "atgm", "arm", "tbm",
        ],
    }
    assert "route" in platform["properties"]
    assert "position" not in platform["properties"]
    assert "orbit_alt_km" in platform["properties"]
    assert "org_per_unit" in platform["properties"]


def test_single_point_model_schema_exposes_position_instead_of_route():
    schema = SinglePointLaydown.model_input_json_schema()
    assert schema == Laydown.model_input_json_schema(single_point=True)
    assert "schema_version" not in schema["properties"]
    assert not {"groups", "networks", "areas", "missions"} & set(schema["properties"])
    assert "Waypoint" in schema.get("$defs", {})
    assert not {"GroupSpec", "NetworkSpec", "AreaSpec", "MissionSpec"} & set(schema.get("$defs", {}))
    platform = schema["properties"]["platforms"]["items"]
    assert platform["additionalProperties"] is False
    assert "route" not in platform["properties"]
    assert platform["properties"]["position"] == {
        "anyOf": [{"$ref": "#/$defs/Waypoint"}, {"type": "null"}],
        "default": None,
    }


def test_manifest_laydown_summary_reports_schema_and_entities():
    laydown = Laydown(
        platforms=[PlatformSpec(name="red_fighter", side="red", count=2)],
        groups=[GroupSpec(name="pair", members=["red_fighter_1", "red_fighter_2"])],
    )
    assert _laydown_summary(laydown) == {
        "schema_version": 2, "groups": 1, "networks": 0, "areas": 0, "missions": 0
    }
