"""蓝图链路的装配测试：三层拆分、组件去重、客户覆盖两形态。"""

import json

import pytest

from afsim_lg.afsim.statics import check_component_types
from afsim_lg.blueprint import compose
from afsim_lg.blueprint.customer import load, preflight
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def _laydown(**overrides) -> Laydown:
    """两架同型机 + 一架敌机，覆盖常见的雷达/数据链组合。"""
    red = dict(
        name="red_j20",
        side="red",
        model="j20",
        role="fighter",
        equipment=["radar", "comm"],
        commander=True,
        route=[Waypoint(lat=34.0, lon=119.6, alt_m=8000, speed_kts=420)],
    )
    red.update(overrides)
    return Laydown(
        scenario="蓝图测试",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(**red),
            PlatformSpec(
                name="blue_f35a",
                side="blue",
                model="f35a",
                role="fighter",
                equipment=["radar"],
                route=[Waypoint(lat=34.4, lon=119.6, alt_m=8000, speed_kts=420)],
            ),
        ],
    )


def test_compose_splits_three_layers() -> None:
    """产物必须是三层：全局定义、组件、平台层，且平台层只写引用。"""
    blueprint = compose(_laydown())

    assert "globals.txt" in blueprint.files
    assert "main.txt" in blueprint.files
    components = [name for name in blueprint.files if name.startswith("components/")]
    assert components, "没有产出组件文件"
    assert any("radar_" in name for name in components)

    main = blueprint.files["main.txt"]
    assert "include_once globals.txt" in main
    for name in components:
        assert f"include_once {name}" in main
    # 平台类型里不能再出现内联雷达定义
    assert "sensor radar WSF_RADAR_SENSOR" not in main
    assert "sensor radar RADAR_" in main


def test_component_file_is_a_global_definition() -> None:
    """组件文件必须是顶格的具名定义，否则 include 进来也挂不上。"""
    blueprint = compose(_laydown())
    radar = next(name for name in blueprint.files if "radar_" in name)
    first = blueprint.files[radar].splitlines()[0]

    assert first.startswith("sensor RADAR_")
    assert first.endswith("WSF_RADAR_SENSOR")


def test_same_radar_shares_one_component_different_range_splits() -> None:
    """同参数共用一份组件；参数不同必须拆成两份，否则参数会互相污染。"""
    shared = compose(_laydown())
    assert len([name for name in shared.files if "radar_" in name]) == 2  # 200km / 150km

    laydown = _laydown()
    laydown.radar_range_km = 120.0
    forced = compose(laydown)
    assert len([name for name in forced.files if "radar_" in name]) == 1


def test_track_processor_differs_by_side() -> None:
    """航迹处理器要上报本方网络，红蓝不能共用一份。

    红方带数据链会 `report_to_group`，蓝方只有雷达、不对外上报，所以两者的
    组件内容不同，必须各生成一份。
    """
    blueprint = compose(_laydown())
    keys = {key for key in blueprint.components if key.startswith("TRACK_PROC")}
    assert "TRACK_PROC_RED_RPT" in keys
    assert "TRACK_PROC_BLUE" in keys
    assert len(keys) == 2


def test_customer_full_replacement(tmp_path) -> None:
    """整体替换：拷客户文件 + 只换引用名，不生成默认雷达组件。"""
    radar_file = tmp_path / "my_radar.txt"
    radar_file.write_text(
        "sensor CUSTOMER_FULL_RADAR WSF_RADAR_SENSOR\n"
        "   one_m2_detect_range 90 nm\n"
        "end_sensor\n",
        encoding="utf-8",
    )
    config = tmp_path / "customer.json"
    config.write_text(
        json.dumps({"radar": {"type": "CUSTOMER_FULL_RADAR", "files": ["my_radar.txt"]}}),
        encoding="utf-8",
    )

    table = load(config)
    assert preflight(table, tmp_path) == []
    blueprint = compose(_laydown(), table, tmp_path)

    assert "customer/my_radar.txt" in blueprint.files
    main = blueprint.files["main.txt"]
    assert "include_once customer/my_radar.txt" in main
    assert "sensor radar CUSTOMER_FULL_RADAR" in main
    assert not [name for name in blueprint.files if "radar_" in name]


def test_customer_derived_keeps_base_and_writes_diff(tmp_path) -> None:
    """派生：基类型照样生成，派生块只写差异，平台引用的是派生类型。"""
    config = tmp_path / "customer.json"
    config.write_text(
        json.dumps(
            {
                "radar": {
                    "type": "CUSTOMER_X_BAND",
                    "base": "default",
                    "overrides": ["one_m2_detect_range 30 nm"],
                }
            }
        ),
        encoding="utf-8",
    )

    table = load(config)
    blueprint = compose(_laydown(), table, tmp_path)
    overrides = blueprint.files["components/customer_overrides.txt"]

    assert "sensor CUSTOMER_X_BAND RADAR_200KM_9000MHZ" in overrides
    assert "one_m2_detect_range 30 nm" in overrides
    # 基类型必须同时产出，否则派生块引用了不存在的类型
    assert [name for name in blueprint.files if "radar_200km_9000mhz" in name]
    assert "sensor radar CUSTOMER_X_BAND" in blueprint.files["main.txt"]


def test_customer_config_rejects_unknown_slot(tmp_path) -> None:
    """槽位写错要当场报出来，不能等到渲染时猜。"""
    config = tmp_path / "customer.json"
    config.write_text(json.dumps({"missile": {"type": "X"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="未知槽位"):
        load(config)


def test_customer_derived_requires_overrides(tmp_path) -> None:
    """只写 base 不写差异没有意义，直接拒绝。"""
    config = tmp_path / "customer.json"
    config.write_text(
        json.dumps({"radar": {"type": "X", "base": "default"}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="overrides"):
        load(config)


def test_preflight_reports_missing_file(tmp_path) -> None:
    """客户文件缺失必须在跑 mission 之前发现。"""
    config = tmp_path / "customer.json"
    config.write_text(
        json.dumps({"radar": {"type": "X", "files": ["nope.txt"]}}), encoding="utf-8"
    )
    problems = preflight(load(config), tmp_path)
    assert problems and "nope.txt" in problems[0]


def test_statics_accept_derived_definition() -> None:
    """派生写法（第三个词不是 WSF_）以前会被判成“未定义”，现在要放行。"""
    files = {
        "components/base.txt": "sensor RADAR_BASE WSF_RADAR_SENSOR\nend_sensor\n",
        "components/derived.txt": "sensor CUSTOMER_X RADAR_BASE\n   one_m2_detect_range 30 nm\nend_sensor\n",
        "main.txt": "platform_type PT WSF_PLATFORM\n   sensor radar CUSTOMER_X\n   end_sensor\nend_platform_type\n",
    }
    assert check_component_types(files) == []


def test_statics_still_catch_undefined_mount() -> None:
    """放行派生之后，真正没定义的引用仍要报错。"""
    files = {
        "main.txt": "platform_type PT WSF_PLATFORM\n   sensor radar MISSING_RADAR\n   end_sensor\nend_platform_type\n",
    }
    errors = check_component_types(files)
    assert errors and "MISSING_RADAR" in errors[0]


def test_compose_is_deterministic() -> None:
    """同一结构两次装配必须逐字节一致，否则产物不可复现。"""
    first = compose(_laydown())
    second = compose(_laydown())
    assert first.files == second.files
    assert first.components == second.components


def test_compose_dynamic_sead_uses_behavior_jammer_component() -> None:
    from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec

    laydown = _laydown(equipment=["esm", "jammer"])
    laydown.behaviors = [
        BehaviorRule(
            id="red_dynamic_sead",
            source_quote="红方截获即干扰",
            actor=Selector(kind="group", platform_name="red_j20"),
            trigger=TriggerSpec(
                type="on_detect", target=Selector(kind="nearest_hostile", side="blue")
            ),
            macro_key="dynamic_sead_jamming",
            resolution="approximated",
        )
    ]

    blueprint = compose(laydown)

    jammer_text = "\n".join(
        text for name, text in blueprint.files.items() if "jammer_" in name
    )
    esm_text = "\n".join(text for name, text in blueprint.files.items() if "esm_" in name)
    assert "JAMMER_9000MHZ_BEHAVIOR" in blueprint.components
    assert "StartJamming" not in jammer_text
    assert "processor" not in jammer_text
    assert "reports_side" in esm_text


def test_compose_esm_only_without_behavior_keeps_legacy_mounts() -> None:
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_ew",
                side="red",
                domain="ground",
                equipment=["esm"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=6)],
            )
        ]
    )

    blueprint = compose(laydown)

    assert not [key for key in blueprint.components if key.startswith("TRACK_PROC")]
    assert "processor track_proc" not in blueprint.files["main.txt"]


def test_compose_splits_same_type_static_and_dynamic_jammers() -> None:
    from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec

    laydown = _laydown(equipment=["esm", "jammer"])
    static_ew = laydown.platforms[0].model_copy(deep=True)
    static_ew.name = "red_j20_static"
    laydown.platforms.insert(0, static_ew)
    laydown.behaviors = [
        BehaviorRule(
            id="red_dynamic_sead",
            source_quote="红方截获即干扰",
            actor=Selector(kind="group", platform_name="red_j20"),
            trigger=TriggerSpec(
                type="on_detect", target=Selector(kind="nearest_hostile", side="blue")
            ),
            macro_key="dynamic_sead_jamming",
            resolution="approximated",
        )
    ]

    blueprint = compose(laydown)

    assert "JAMMER_9000MHZ" in blueprint.components
    assert "JAMMER_9000MHZ_BEHAVIOR" in blueprint.components
    static_text = blueprint.files["components/jammer_9000mhz.txt"]
    dynamic_text = blueprint.files["components/jammer_9000mhz_behavior.txt"]
    assert "StartJamming" in static_text
    assert "StartJamming" not in dynamic_text
    dynamic_instance = next(
        line
        for line in blueprint.files["main.txt"].splitlines()
        if line.startswith("platform red_j20 ")
    )
    static_instance = next(
        line
        for line in blueprint.files["main.txt"].splitlines()
        if line.startswith("platform red_j20_static ")
    )
    assert "_BRJ" in dynamic_instance
    assert "_B" not in static_instance


def test_compose_cooperative_engagement_uses_dedicated_weapon_and_closed_radar():
    from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec

    laydown = _laydown(equipment=["radar", "comm", "aam"])
    tracker = laydown.platforms[0].model_copy(deep=True)
    tracker.name = "blue_tracker"
    tracker.equipment = ["radar", "comm"]
    laydown.platforms.append(tracker)
    laydown.behaviors = [
        BehaviorRule(
            id="blue_coop",
            source_quote="蓝方A射B导",
            actor=Selector(kind="group", platform_name="red_j20"),
            trigger=TriggerSpec(
                type="on_in_range",
                observer=Selector(kind="group", platform_name="blue_tracker"),
                target=Selector(kind="nearest_hostile", side="blue"),
            ),
            macro_key="cooperative_engagement",
            resolution="exact",
        )
    ]

    blueprint = compose(laydown)

    globals_text = blueprint.files["globals.txt"]
    assert "platform_type COOP_MISSILE" in globals_text
    assert "guide_to_truth false" in globals_text
    assert "uplink_required true" in globals_text
    assert "weapon aam COOP_AAM" in blueprint.files["main.txt"]
    shooter_instance = next(
        line for line in blueprint.files["main.txt"].splitlines()
        if line.startswith("platform red_j20 ")
    )
    tracker_instance = next(
        line for line in blueprint.files["main.txt"].splitlines()
        if line.startswith("platform blue_tracker ")
    )
    assert "_BSROC" in shooter_instance
    assert "_BRT" in tracker_instance
