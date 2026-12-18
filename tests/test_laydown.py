"""部署态渲染与契约推导的单元测试。"""

import json
import math
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from afsim_lg import SCHEMA_VERSION
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules import entities as entities_rules
from afsim_lg.domain.rules import geometry as geometry_rules
from afsim_lg.domain.rules import iads as iads_rules
from afsim_lg.domain.rules import tactics as tactics_rules
from afsim_lg.issues import Issue
from afsim_lg.laydown import Laydown, PlatformSpec, render
from afsim_lg.laydown import build
from afsim_lg.laydown import parse as parse_module
from afsim_lg.laydown import pipeline as pipeline_module
from afsim_lg.laydown.pipeline import (
    PIPELINE,
    PASSES,
    SEED_FIELDS,
    run_pass,
    run_pipeline,
    validate_pipeline,
)
from afsim_lg.domain.rules.organization import _apply_organization_spec
from afsim_lg.domain.rules.orbit import _apply_orbits_spec
from afsim_lg.domain.rules.timing import (
    _apply_speed_events_spec,
    _apply_speed_spec,
    _apply_waves_spec,
)
from afsim_lg.domain.rules.equipment import (
    _apply_fire_equipment_spec,
    _apply_indirect_range_spec,
    _apply_models_spec,
    _apply_negations_spec,
    _apply_weapon_params_spec,
    _prune_equipment_spec,
    _upgrade_declared_roles_spec,
)
from afsim_lg.domain.rules.quantities import (
    _apply_commander_hint_spec,
    _apply_declared_counts_spec,
    _apply_declared_sides_spec,
    _declared_role_counts_from_spec,
    _declared_units_from_spec,
    _missile_quantity_from_spec,
    _organization_plans_from_spec,
    _side_quantities_from_spec,
    _weapon_range_from_spec,
)
from afsim_lg.laydown.count_hint import _platform_count_hint, _platform_count_hint_from_spec
from afsim_lg.laydown.build import (
    _behavior_checks,
    _contract_of,
    _effect_checks,
    _equipment_checks,
    _function_checks,
    _geometry_checks,
    _instance_points,
    _apply_detour,
    _apply_fire_equipment,
    _apply_patrol,
    _apply_requirement_geometry,
    _apply_roles,
    _physical_checks,
    _shift_scenario_to_water,
    _apply_turns,
    _apply_waves,
    _apply_weapon_params,
    _apply_patch,
    _event_timeline,
    _failure_brief,
    _nudge_route_off_land,
    _repair_laydown,
    _repair_worthy,
    _normalize_headings,
    _point_bearing,
    _point_distance,
    _requirement_checks,
    _requirement_sequence,
    _sequence_checks,
    _separate_coincident,
    _sanitize_payload,
    _side_quantities,
)
from afsim_lg.laydown.geo import is_land, nearest_water
from afsim_lg.laydown.render import (
    artillery_table,
    instance_creation_sec,
    instance_names,
    resolve_routes,
    to_dms,
    total_instances,
    type_name,
    wave_gaps,
)
from afsim_lg.laydown.schema import PlatformSpec as P
from afsim_lg.laydown.schema import RelativePlacement, Waypoint as W


def _spec(requirement: str):
    return extract_requirement_spec(requirement)[0]


class _GuardedRef:
    """只允许读取 span 位置，读取 quote 立即失败。"""

    def __init__(self, start: int, end: int):
        self.start = start
        self.end = end

    def __getattr__(self, name):
        raise AssertionError(f"Spec 规则不得读取 ref.{name}")


class _GuardedFact:
    """屏蔽原文来源字段，只暴露规则所需的结构化事实。"""

    def __init__(self, fact):
        if hasattr(fact, "value"):
            self.value = fact.value
        self.ref = _GuardedRef(fact.ref.start, fact.ref.end)
        for name in (
            "side", "role_key", "kind", "key", "relation", "item", "polarity",
            "count", "model_key", "asset_key", "per_unit", "commander",
        ):
            if hasattr(fact, name):
                setattr(self, name, getattr(fact, name))

    def __getattr__(self, name):
        raise AssertionError(f"Spec 规则不得读取 fact.{name}")


class _GuardedSpec:
    """raw 与来源 quote/clause/text 全部设为读取即失败。"""

    _FIELDS = (
        "units", "sides", "positions", "relations", "equipment", "weapon_params",
        "motion", "timing", "organization", "orbit", "sensing", "tactics",
        "capability_flags", "residual", "platform_count_hint",
    )

    def __init__(self, spec):
        for name in self._FIELDS:
            value = getattr(spec, name)
            setattr(self, name, [_GuardedFact(fact) for fact in value] if isinstance(value, list) else value)

    def __getattr__(self, name):
        raise AssertionError(f"Spec 规则不得读取 spec.{name}")


def _assert_geometry_spec_matches_legacy(requirement, base, legacy, spec_rule):
    """在禁止原文访问的 Spec 代理上逐字段比较 legacy 结果。"""
    expected = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)
    legacy(expected, requirement)
    spec_rule(actual, _GuardedSpec(_spec(requirement)))
    assert actual.model_dump() == expected.model_dump()
    return actual


def make_laydown() -> Laydown:
    """构造红蓝各两个平台的部署态。"""
    return Laydown(
        scenario="红蓝对峙",
        duration_sec=120,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                count=2,
                equipment=["radar", "comm"],
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400),
                    W(lat=30.2, lon=120.1, alt_m=8000),
                ],
            ),
            P(
                name="red_site",
                side="red",
                domain="ground",
                equipment=["radar", "comm"],
                commander=True,
                route=[W(lat=29.9, lon=119.9, alt_m=0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                equipment=["radar", "comm"],
                route=[W(lat=30.0, lon=120.8, alt_m=8000, speed_kts=400)],
            ),
        ],
    )


def test_laydown_schema_version_is_code_owned():
    """部署结构只接受当前 schema 版本，模型不能声明未来版本。"""
    assert Laydown().schema_version == SCHEMA_VERSION
    with pytest.raises(ValidationError):
        Laydown(schema_version=SCHEMA_VERSION + 1)


def test_dms_never_emits_sixty_seconds():
    """小数度换算不能出现 56:60 这类非法值。"""
    assert to_dms(29.95, True) == "29:57:00.00n"
    assert to_dms(-0.5, False) == "00:30:00.00w"
    assert to_dms(30.0, True) == "30:00:00.00n"


def test_render_dedupes_platform_types_and_keeps_route_speed():
    """同组合平台共用类型定义，首航点必须带速度。"""
    files = render(make_laydown())
    text = files["main.txt"]

    # 红方战斗机与红方雷达站装备组合不同，应各自一个类型
    assert text.count("platform_type RED_AIR_RC ") == 1
    assert text.count("platform_type RED_GROUND_RC ") == 1
    assert text.count("platform red_fighter_1 ") == 1
    assert text.count("platform red_fighter_2 ") == 1
    assert "speed 400 kts" in text
    assert "end_time 120 sec" in text


def test_render_includes_comm_network_only_when_needed():
    """没有通信装备时不生成 group 与 observer。"""
    laydown = Laydown(
        scenario="单机",
        duration_sec=30,
        platforms=[
            P(
                name="solo",
                side="red",
                domain="air",
                route=[W(lat=30.0, lon=120.0, alt_m=5000, speed_kts=300)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "group" not in text
    assert "CreateGroups" not in text


def test_contract_has_no_side_specific_expectations():
    """部署态不按方断言事件，避免把“被压制”误判为失败。"""
    laydown = make_laydown()
    contract = _contract_of(laydown)
    assert contract.schema_version == laydown.schema_version == SCHEMA_VERSION
    assert contract.expectations == []
    assert contract.expected_platform_count == 4
    assert contract.expected_sides == {"red", "blue"}


def test_contract_is_a_read_only_projection_of_laydown():
    """契约从 Laydown 派生后不共享事实字段，后续部署变更不反向改写契约。"""
    laydown = make_laydown()
    contract = _contract_of(laydown)

    laydown.duration_sec = 999
    laydown.platforms[0].count = 9

    assert contract.duration_sec == 120
    assert contract.platforms[0].count == 2


def test_function_checks_report_equipment_activity():
    """功能检查按装备是否产生事件判定，不区分阵营。"""
    laydown = make_laydown()
    checks = _function_checks(
        laydown,
        {
            "detect_attempts": 12,
            "detections": 3,
            "max_detect_range_km": 120.0,
            "jammings": 0,
            "messages": 8,
            "comm_delivery_ratio": 1.0,
            # 通信链路按同一方核对，证据要能看出是哪台平台在探测/发消息
            "detections_by_actor": {"red_fighter_1": 3},
            "messages_by_actor": {"red_fighter_1": 8},
        },
    )
    by_name = {check["name"]: check for check in checks}
    assert by_name["雷达探测"]["ok"] is True
    assert by_name["通信链路"]["ok"] is True
    # 没有干扰机就不该出现干扰检查项
    assert "干扰发射" not in by_name


def test_function_checks_count_comm_instances():
    """同方一条 count=2 的通信声明在工程里是两个节点，应当触发通信检查。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_pair",
                side="red",
                domain="air",
                count=2,
                # 有雷达才有航迹可上报；只有 comm 时“0 条消息”是合理的
                equipment=["radar", "comm"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    by_name = {
        check["name"]: check
        for check in _function_checks(
            laydown,
            {
                "messages": 0,
                "comm_delivery_ratio": 0.0,
                "detections": 2,
                "detections_by_actor": {"red_pair_1": 2},
                "messages_by_actor": {},
            },
            requirement="红方 2 架战斗机数据链组网，发现目标后上报",
        )
    }
    assert by_name["通信链路"]["ok"] is False


def test_deploy_stops_early_when_parse_fails(tmp_path, monkeypatch):
    """解析彻底失败时早退：不渲染、不启动进程，报告里如实带失败原因。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(
        build,
        "parse_laydown",
        lambda requirement, *, spec: (Laydown(scenario="兜底"), "模型输出无法解析"),
    )

    report = build.deploy("测试需求", run_id="laydown-empty")

    assert report["status"] == "failed"
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["parse_error"] == "模型输出无法解析"
    assert report["laydown"]["platforms"] == []
    # 早退分支也要给出行为层占位，而不是缺键或抛异常
    assert report["behavior"] == {}
    assert report["checks"] == []
    run_dir = tmp_path / "runs" / "laydown-empty"
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == SCHEMA_VERSION
    assert (run_dir / "laydown_error.txt").read_text(encoding="utf-8") == "模型输出无法解析"
    # 没有渲染就不该有工程文件
    assert not (run_dir / "main.txt").exists()


def test_missile_template_rendered_only_when_equipped():
    """只有挂载火力时才输出导弹平台与武器定义。"""
    with_fire = Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="shooter",
                side="red",
                domain="air",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ],
    )
    text = render(with_fire)["main.txt"]
    assert "platform_type MISSILE WSF_PLATFORM" in text
    assert "weapon AAM WSF_EXPLICIT_WEAPON" in text
    assert "processor shooter WSF_SCRIPT_PROCESSOR" in text

    no_fire = Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="scout",
                side="red",
                domain="air",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ],
    )
    assert "platform_type MISSILE" not in render(no_fire)["main.txt"]


def test_gun_template_rendered_for_ground_vehicle():
    """坦克挂直瞄火炮：弹丸/引信/武器定义齐全，mover 走地面，炮塔全向。"""
    laydown = Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="red_tank",
                side="red",
                role="tank",
                domain="ground",
                equipment=["gun"],
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "platform_type GUN_SHELL WSF_PLATFORM" in text
    assert "mover WSF_STRAIGHT_LINE_MOVER" in text
    # 通用引信：地面目标引信会当场判 MISS，已在探针里排除
    assert "processor fuse WSF_WEAPON_FUSE" in text
    assert "weapon GUN WSF_EXPLICIT_WEAPON" in text
    assert "mover WSF_GROUND_MOVER" in text
    assert "weapon gun GUN" in text
    # 车辆行进中也要能侧向开火，不能套飞机的机头离轴门限
    assert "bool OMNI = true;" in text
    # 没有导弹装备时不输出导弹模板
    assert "platform_type MISSILE" not in text


def test_tank_role_fills_gun_and_default_range():
    """角色补齐 gun；直瞄的默认射程是 3 km，不是导弹的 12 km。"""
    laydown = Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="red_tank",
                side="red",
                role="tank",
                domain="ground",
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    _apply_roles(laydown)
    assert "gun" in laydown.platforms[0].equipment
    assert build._fire_range_km(laydown.platforms[0]) == 3.0


def test_semantic_check_catches_missing_side():
    """需求点名的阵营没有平台时要报出来，便于重试。"""
    from afsim_lg.laydown.build import _semantic_problem

    laydown = Laydown(
        platforms=[
            P(
                name="only_red",
                side="red",
                role="fighter",
                domain="air",
                route=[W(lat=30, lon=120)],
            )
        ]
    )
    problem = _semantic_problem(laydown, "红方部署战斗机，蓝方部署坦克")
    assert "蓝方" in problem

    # 需求要求火力但没挂武器时不再判语义错误，改由归一化按角色补齐；
    # 角色必须是允许空空导弹的（fighter=default），未知角色按 never 拦截
    assert _semantic_problem(laydown, "红方携带导弹巡逻") == ""
    _apply_fire_equipment(laydown, "红方携带导弹巡逻")
    assert "aam" in laydown.platforms[0].equipment


def test_requirement_checks_use_requirement_text():
    """验收要对着需求原文判，不能只看由部署态反推的契约。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_site",
                side="red",
                domain="surface",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    by_name = {
        check["name"]: check
        for check in _requirement_checks(_spec("红方雷达探测，蓝方干扰机实施压制"), laydown)
    }
    assert by_name["需求阵营"]["ok"] is False
    assert "蓝方" in by_name["需求阵营"]["detail"]
    # 需求提到干扰，部署里只有雷达
    assert by_name["需求装备"]["ok"] is False
    assert "jammer" in by_name["需求装备"]["detail"]


def test_requirement_count_matches_platform_instances():
    """按“数字 + 平台量词”核对平台个数，含糊表述直接跳过。"""
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", domain="air", count=2, route=[W(lat=30, lon=120)]),
            P(name="blue_fighter", side="blue", domain="air", route=[W(lat=30.4, lon=120.4)]),
        ]
    )
    by_name = {
        check["name"]: check for check in _requirement_checks(_spec("红方两架战斗机、蓝方一架战斗机"), laydown)
    }
    assert by_name["需求数量"]["ok"] is True

    # “各两架”无法确定总数，不该产生数量检查项
    names = {check["name"] for check in _requirement_checks(_spec("红蓝各两架战斗机"), laydown)}
    assert "需求数量" not in names

    # 数量对不上时要判失败
    mismatch = {
        check["name"]: check
        for check in _requirement_checks(_spec("红方三架战斗机、蓝方一架战斗机"), laydown)
    }
    assert mismatch["需求数量"]["ok"] is False


def test_effect_check_requires_jammer_js_threshold():
    """有干扰机且要求压制时，J/S 不足不能算通过。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_jammer",
                side="red",
                domain="air",
                equipment=["jammer"],
                route=[W(lat=30, lon=120)],
            ),
            P(name="blue_radar", side="blue", domain="surface", equipment=["radar"], route=[W(lat=30.5, lon=120.5)]),
        ]
    )
    requirement = "红方干扰机对蓝方雷达实施压制"
    assert _effect_checks(requirement, laydown, {"max_jammer_js_db": 3.0})[0]["ok"] is False
    assert _effect_checks(requirement, laydown, {"max_jammer_js_db": 42.0})[0]["ok"] is True
    # 需求没提压制就不产生这项检查
    assert _effect_checks("红方干扰机巡逻", laydown, {"max_jammer_js_db": 0.0}) == []


def test_behavior_checks_require_real_effect():
    """片段语法合法不等于生效：目标平台与声明的事件都要验。"""
    main = "platform red_fighter_1 RED_AIR_R\n   side red\nend_platform\n"
    fragment = (
        "edit platform red_fighter_1\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "      on_update\n"
        "         WsfWeapon w = PLATFORM.Weapon(\"aam\");\n"
        "         w.Fire(trk);\n"
        "      end_on_update\n"
        "   end_processor\nend_platform"
    )
    by_name = {
        check["name"]: check
        for check in _behavior_checks(
            fragment, main, {"fires": 0}, _spec("红方雷达发现后发射导弹")
        )
    }
    assert by_name["行为目标"]["ok"] is True
    assert by_name["行为开火"]["ok"] is False

    ghost = fragment.replace("red_fighter_1", "ghost")
    by_name = {
        check["name"]: check
        for check in _behavior_checks(ghost, main, {"fires": 3}, _spec("红方雷达发现后发射导弹"))
    }
    assert by_name["行为目标"]["ok"] is False
    assert by_name["行为开火"]["ok"] is True

    # 需求没要求开火时，片段里多写的 Fire 不参与判定
    names = {
        check["name"]
        for check in _behavior_checks(fragment, main, {"fires": 0}, _spec("红方雷达警戒巡逻"))
    }
    assert "行为开火" not in names


def test_deploy_rejects_partial_laydown(tmp_path, monkeypatch):
    """语义残缺（漏掉需求点名的阵营）时不能判通过，即便渲染能跑通。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    partial = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )
    monkeypatch.setattr(
        build, "parse_laydown", lambda requirement, *, spec: (partial, "需求提到蓝方，但没有 blue 平台")
    )
    monkeypatch.setattr(
        build,
        "render",
        lambda laydown: {"main.txt": "platform red_fighter RED_AIR_R\n   side red\nend_platform\n"},
    )
    monkeypatch.setattr(
        build,
        "run_mission",
        lambda run_dir, timeout_sec=300: SimpleNamespace(
            ok=True,
            exit_code=0,
            elapsed_sec=0.01,
            errors=[],
            timed_out=False,
            output="",
            environment_errors=[],
            sim_end_sec=None,
        ),
    )
    monkeypatch.setattr(build, "find_evt", lambda run_dir: None)
    monkeypatch.setattr(build, "evaluate", lambda *args: ([], {"evt_present": False}))

    report = build.deploy("红方战斗机巡逻，蓝方战斗机接近", run_id="laydown-partial")

    assert report["status"] == "failed"
    assert report["parse_error"].startswith("需求提到蓝方")
    # 失败原因要能从检查项里读出来，而不是只有一个笼统的 failed
    assert any(check["name"] == "需求阵营" and not check["ok"] for check in report["checks"])


def test_deploy_soft_unsupported_keeps_artifacts(tmp_path, monkeypatch):
    """纯编制需求降级生成：结论是 unsupported，但工程与平台都留着可查。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    diluted = Laydown(
        platforms=[
            P(
                name="red_company",
                side="red",
                domain="ground",
                equipment=["radar"],
                route=[W(lat=34.1, lon=119.5)],
            )
        ]
    )
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (diluted, ""))
    monkeypatch.setattr(
        build,
        "render",
        lambda laydown: {
            "main.txt": (
                "platform_type RED_GROUND_T WSF_PLATFORM\n"
                "   mover WSF_GROUND_MOVER\n"
                "   end_mover\n"
                "end_platform_type\n"
                "\n"
                "platform red_company RED_GROUND_T\n"
                "   side red\n"
                "end_platform\n"
            )
        },
    )
    monkeypatch.setattr(
        build,
        "run_mission",
        lambda run_dir, timeout_sec=300: SimpleNamespace(
            ok=True,
            exit_code=0,
            elapsed_sec=0.01,
            errors=[],
            timed_out=False,
            output="",
            environment_errors=[],
            sim_end_sec=None,
        ),
    )
    monkeypatch.setattr(build, "find_evt", lambda run_dir: None)
    monkeypatch.setattr(build, "evaluate", lambda *args: ([], {"evt_present": False}))

    report = build.deploy(
        "红方 1 个合成营在 34.1 度北 119.5 度东集结，仿真 600 秒", run_id="soft-org"
    )

    # 软拦的意义就在这里：mission 跑通、平台留下来了，但结论不能是 passed
    assert report["status"] == "unsupported"
    assert report["mission"]["ok"] is True
    assert report["laydown"]["platforms"]
    assert report["capabilities"]["blocking"] == {"hard": 0, "soft": 1}
    assert any(
        check["name"] == "能力边界（软拦）" and not check["ok"]
        for check in report["checks"]
    )
    # 软拦不是“修复能解决”的，不应触发修复轮
    assert report["attempts"] == 1


def test_deploy_legacy_fallback_is_approximated_and_records_residual(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    laydown = Laydown(
        platforms=[P(name="red_fighter", side="red", role="fighter", equipment=["aam"])]
    )
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (laydown, ""))
    monkeypatch.setattr(build, "parse_atomic_behaviors", lambda *a, **kw: (None, ""))
    monkeypatch.setattr(build, "generate_behavior", lambda *a, **kw: ("", "mocked"))
    monkeypatch.setattr(build, "repair_behavior", lambda *a, **kw: ("", "mocked"))

    def fake_attempt(current, requirement, run_dir, with_behavior, *args, **kwargs):
        return {
            "files": {"main.txt": "platform red_fighter RED_AIR_F\n"},
            "behavior": {
                "mode": "legacy",
                "resolution": "approximated",
                "edited_platforms": ["red_fighter"],
            },
            "mission": {"ok": True, "errors": []},
            "checks": [],
            "evidence": {},
            "contract": build._contract_of(current),
            "passed": True,
        }

    monkeypatch.setattr(build, "_attempt", fake_attempt)
    requirement = (
        "红方 1 架战斗机携带导弹巡逻；"
        "红方雷达发现目标后随后发射导弹，仿真 120 秒"
    )

    report = build.deploy(requirement, run_id="legacy-fallback", with_behavior=True)

    assert report["status"] == "approximated"
    assert report["mission"]["ok"] is True
    assert report["behavior"]["mode"] == "legacy"
    assert report["behavior"]["resolution"] == "approximated"
    assert report["behavior_residual"]["unmapped"] == 1
    assert report["behavior"]["unmapped"][0]["text"] == "红方雷达发现目标后随后发射导弹"
    assert any(
        item["category"] == "behavior_fallback" and item["status"] == "approximated"
        for item in report["capabilities"]["items"]
    )
    assert any(w["name"] == "能力边界" for w in report["warnings"])
    assert report["attempts"] == 1


def test_deploy_controlled_residual_is_approximated_without_legacy(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    laydown = Laydown(platforms=[P(name="red_fighter", side="red", role="fighter")])
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (laydown, ""))
    monkeypatch.setattr(build, "parse_atomic_behaviors", lambda *a, **kw: (None, ""))
    monkeypatch.setattr(build, "generate_behavior", lambda *a, **kw: ("", "mocked"))
    monkeypatch.setattr(build, "repair_behavior", lambda *a, **kw: ("", "mocked"))
    requirement = "红方 1 架战斗机电磁静默接近，随后实施未受控机动，仿真 120 秒"
    monkeypatch.setattr(
        build,
        "_prepare_behaviors",
        lambda requirement, current: (None, build.audit_residual(requirement), ""),
    )

    def fake_attempt(current, requirement, run_dir, with_behavior, *args, **kwargs):
        return {
            "files": {"main.txt": "platform red_fighter RED_AIR_F\n"},
            "behavior": {"mode": "controlled", "rules": []},
            "mission": {"ok": True, "errors": []},
            "checks": [],
            "evidence": {},
            "contract": build._contract_of(current),
            "passed": True,
        }

    monkeypatch.setattr(build, "_attempt", fake_attempt)

    report = build.deploy(requirement, run_id="controlled-residual", with_behavior=True)

    assert report["status"] == "approximated"
    assert report["behavior"]["mode"] == "controlled"
    assert report["capabilities"]["approximated"] >= 1
    assert report["behavior_residual"]["unmapped"] >= 1
    assert any(w["name"] == "能力边界" for w in report["warnings"])

    def fake_bad_attempt(current, requirement, run_dir, with_behavior, *args, **kwargs):
        return {
            "files": {"main.txt": "platform red_fighter RED_AIR_F\n"},
            "behavior": {"mode": "controlled", "rules": []},
            "mission": {"ok": True, "errors": []},
            "checks": [{"name": "行为时序", "ok": False, "detail": "偷跑"}],
            "evidence": {},
            "contract": build._contract_of(current),
            "passed": False,
        }

    monkeypatch.setattr(build, "_attempt", fake_bad_attempt)
    monkeypatch.setattr(build, "_repair_laydown", lambda *a, **kw: (None, "mocked", None))
    bad_report = build.deploy(requirement, run_id="controlled-residual-fail", with_behavior=True)
    assert bad_report["status"] == "failed"


def test_relative_placement_uses_bearing_and_distance():
    """相对部署要按大圆公式换算，不能沿用模型随手写的占位坐标。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_site",
                side="red",
                domain="surface",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                route=[W(lat=0.0, lon=0.0, alt_m=8000, speed_kts=420)],
                relative=RelativePlacement(
                    anchor="red_site", bearing_deg=45.0, distance_km=100.0
                ),
            ),
        ]
    )
    blue = resolve_routes(laydown)["blue_fighter"][0]
    # 正算结果与 haversine 反算应当一致，误差在 1 km 内
    assert abs(_point_distance(30.0, 120.0, blue.lat, blue.lon) - 100.0) < 1.0
    assert abs(_point_bearing(30.0, 120.0, blue.lat, blue.lon) - 45.0) < 1.0
    # 高度与速度来自 route，不能被相对部署丢掉
    assert blue.alt_m == 8000
    assert blue.speed_kts == 420


def test_formation_expands_instances_without_overlap():
    """count>1 要按间隔展开，并且剥掉模型给名字加的重复序号。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter_1",
                side="red",
                domain="air",
                count=3,
                spacing_km=5.0,
                spacing_bearing_deg=90.0,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )
    platform = laydown.platforms[0]
    assert platform.name == "red_fighter"
    assert instance_names(platform) == [
        "red_fighter_1",
        "red_fighter_2",
        "red_fighter_3",
    ]
    points = _instance_points(laydown, resolve_routes(laydown))
    # 首尾两架相距 2×5 km
    first, last = points[0], points[-1]
    assert abs(_point_distance(first[2], first[3], last[2], last[3]) - 10.0) < 0.5


def test_geometry_checks_flag_coincident_and_pass_relative():
    """需求写“100 公里外”时，两平台重合必须判失败；按相对部署摆放则通过。"""
    coincident = Laydown(
        platforms=[
            P(
                name="red_site",
                side="red",
                domain="surface",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                route=[W(lat=30.0, lon=120.0)],
            ),
        ]
    )
    requirement = "红方雷达站探测，蓝方战斗机从 100 公里外接近"
    by_name = {
        check["name"]: check
        for check in _geometry_checks(_spec(requirement), coincident, resolve_routes(coincident))
    }
    assert by_name["需求间距"]["ok"] is False

    placed = Laydown(
        platforms=[
            P(
                name="red_site",
                side="red",
                domain="surface",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                route=[W(lat=0.0, lon=0.0)],
                relative=RelativePlacement(
                    anchor="red_site", bearing_deg=90.0, distance_km=100.0
                ),
            ),
        ]
    )
    requirement = "红方雷达站，蓝方战斗机在正东方向 100 公里处"
    by_name = {
        check["name"]: check
        for check in _geometry_checks(_spec(requirement), placed, resolve_routes(placed))
    }
    assert by_name["需求间距"]["ok"] is True
    assert by_name["需求方位"]["ok"] is True


def test_formation_check_uses_requirement_spacing():
    """需求写了间距就按它校验，间距为 0 视为未展开。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                count=4,
                spacing_km=1.0,
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    requirement = "红方 4 架战斗机编队飞行，间距 5 公里"
    by_name = {
        check["name"]: check
        for check in _geometry_checks(_spec(requirement), laydown, resolve_routes(laydown))
    }
    assert by_name["编队间距"]["ok"] is False
    assert "5 km" in by_name["编队间距"]["detail"]

    laydown.platforms[0].spacing_km = 0.0
    by_name = {
        check["name"]: check
        for check in _geometry_checks(_spec(requirement), laydown, resolve_routes(laydown))
    }
    assert by_name["编队间距"]["ok"] is False
    assert "未展开" in by_name["编队间距"]["detail"]


def test_equipment_checks_reject_domain_violation():
    """潜艇挂雷达、空中平台挂地空导弹都要在静态检查阶段拦下。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_sub",
                side="red",
                domain="subsurface",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=-100)],
            ),
            P(
                name="blue_jet",
                side="blue",
                domain="air",
                equipment=["sam"],
                route=[W(lat=30.5, lon=120.5, alt_m=8000)],
            ),
        ]
    )
    by_name = {check["name"]: check for check in _equipment_checks(_spec("红蓝对抗"), laydown)}
    assert by_name["装备适配"]["ok"] is False
    assert "潜艇不挂雷达" in by_name["装备适配"]["detail"]
    assert "空中平台不挂地空导弹" in by_name["装备适配"]["detail"]


def test_equipment_checks_flag_unrequested_jammer():
    """需求没提干扰却挂了干扰机，属于超出需求的装备。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                equipment=["radar", "jammer"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    by_name = {
        check["name"]: check for check in _equipment_checks(_spec("红方战斗机巡逻"), laydown)
    }
    assert by_name["装备超出需求"]["ok"] is False
    assert "jammer" in by_name["装备超出需求"]["detail"]


def test_equipment_checks_allow_macro_required_aam_for_cooperative_engagement():
    from afsim_lg.domain.tactics import BehaviorRule, Selector, TriggerSpec

    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                equipment=["radar", "comm", "aam"],
                route=[W(lat=30.0, lon=120.0)],
            ),
            P(
                name="red_awacs",
                side="red",
                equipment=["radar", "comm"],
                route=[W(lat=30.0, lon=120.05)],
            ),
        ],
        behaviors=[
            BehaviorRule(
                id="red_coop",
                source_quote="红方A射B导",
                actor=Selector(kind="group", platform_name="red_fighter"),
                trigger=TriggerSpec(
                    type="on_in_range",
                    observer=Selector(kind="group", platform_name="red_awacs"),
                    target=Selector(kind="nearest_hostile", side="blue"),
                ),
                macro_key="cooperative_engagement",
                resolution="exact",
            )
        ],
    )

    by_name = {
        check["name"]: check for check in _equipment_checks(_spec("红方A射B导"), laydown)
    }

    assert "装备超出需求" not in by_name


def test_fire_words_match_requested_equipment_terms():
    """火力补齐词与装备验收词必须一致，不能补齐后再判超出需求。"""
    from afsim_lg.domain.rules.equipment import EQUIPMENT_TERMS
    from afsim_lg.domain.rules.geometry import FIRE_WORDS

    for word in FIRE_WORDS:
        laydown = Laydown(
            platforms=[
                P(
                    name="red_fighter",
                    side="red",
                    domain="air",
                    equipment=["aam"],
                    route=[W(lat=30.0, lon=120.0)],
                )
            ]
        )
        by_name = {
            check["name"]: check
            for check in _equipment_checks(_spec(f"红方战斗机{word}"), laydown)
        }
        check = by_name.get("装备超出需求")
        assert check is None or check["ok"], word
        assert any(word in term for term in EQUIPMENT_TERMS["aam"]), word
        assert any(word in term for term in EQUIPMENT_TERMS["sam"]), word


def test_unrequested_aam_is_still_flagged():
    """没有交战语义时挂空空导弹，仍属于超出需求。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                equipment=["aam"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    by_name = {
        check["name"]: check for check in _equipment_checks(_spec("红方战斗机巡逻"), laydown)
    }
    assert by_name["装备超出需求"]["ok"] is False


def test_counterattack_adds_fire_equipment():
    """反击是明确火力语义，应按域补齐武器。"""
    from afsim_lg.domain.rules.equipment import _apply_fire_equipment

    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            )
        ]
    )
    _apply_fire_equipment(laydown, "红方战斗机发现目标后反击")
    assert "aam" in laydown.platforms[0].equipment


def test_fire_equipment_follows_each_attacking_side():
    """蓝方攻击、红方反击时，双方都应按各自小句补齐武器。"""
    from afsim_lg.domain.rules.equipment import _apply_fire_equipment

    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", domain="air", equipment=["radar"]),
            P(name="blue_fighter", side="blue", domain="air", equipment=["radar"]),
        ]
    )
    _apply_fire_equipment(laydown, "蓝方战斗机攻击红方，红方战斗机反击")
    assert "aam" in laydown.platforms[0].equipment
    assert "aam" in laydown.platforms[1].equipment


def test_fire_equipment_does_not_arm_unmentioned_side():
    """只有红方攻击时，不应给蓝方凭空补武器。"""
    from afsim_lg.domain.rules.equipment import _apply_fire_equipment

    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", domain="air", equipment=["radar"]),
            P(name="blue_fighter", side="blue", domain="air", equipment=["radar"]),
        ]
    )
    _apply_fire_equipment(laydown, "红方战斗机攻击蓝方")
    assert "aam" in laydown.platforms[0].equipment
    assert "aam" not in laydown.platforms[1].equipment


def test_function_checks_skip_without_opponent():
    """单平台场景没有对端，不该要求探测或通信事件。"""
    solo = Laydown(
        platforms=[
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                equipment=["radar", "comm"],
                route=[W(lat=30.0, lon=120.0, alt_m=12000, speed_kts=450)],
            )
        ]
    )
    names = {
        check["name"] for check in _function_checks(solo, {"messages": 0})
    }
    assert "雷达探测" not in names
    assert "通信链路" not in names


def test_radar_range_from_requirement():
    """需求给了探测距离就替换模板默认值，并参与验收。"""
    laydown = Laydown(
        radar_range_km=120.0,
        platforms=[
            P(
                name="red_site",
                side="red",
                domain="surface",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                route=[W(lat=30.5, lon=120.5, alt_m=8000)],
            ),
        ],
    )
    text = render(laydown)["main.txt"]
    # 120 km ≈ 64.8 nm
    assert "one_m2_detect_range 64.8 nm" in text
    by_name = {
        check["name"]: check
        for check in _requirement_checks(_spec("红方雷达探测 120 公里内的蓝方飞机"), laydown)
    }
    assert by_name["探测距离"]["ok"] is True


def test_coincident_opposing_platforms_are_separated():
    """需求没给几何关系时，重叠的敌对平台按默认间隔摆开并留痕。"""
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", domain="air", route=[W(lat=30.0, lon=120.0)]),
            P(name="blue_fighter", side="blue", domain="air", route=[W(lat=30.0, lon=120.0)]),
        ]
    )
    _separate_coincident(laydown, "红蓝战斗机在同一空域对抗")
    points = _instance_points(laydown, resolve_routes(laydown))
    distance = _point_distance(points[0][2], points[0][3], points[1][2], points[1][3])
    assert abs(distance - 40.0) < 1.0
    assert laydown.auto_notes

    # 需求自己给了距离就不该再动，交给验收去判对错
    explicit = Laydown(
        platforms=[
            P(name="red_fighter", side="red", domain="air", route=[W(lat=30.0, lon=120.0)]),
            P(name="blue_fighter", side="blue", domain="air", route=[W(lat=30.0, lon=120.0)]),
        ]
    )
    _separate_coincident(explicit, "蓝方战斗机从 100 公里外接近红方")
    assert explicit.auto_notes == []


def test_role_catalog_fixes_domain_and_equipment():
    """角色决定域与必备装备：反潜机被写成潜艇、缺雷达时按目录纠正。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_scout",
                side="red",
                role="asw_aircraft",
                domain="subsurface",
                equipment=[],
                route=[W(lat=30.0, lon=120.0, alt_m=-100, speed_kts=300)],
            )
        ]
    )
    _apply_roles(laydown)
    platform = laydown.platforms[0]
    assert platform.domain == "air"
    assert {"radar", "comm"} <= set(platform.equipment)
    # 高度被夹进反潜机包线，并留痕
    assert 300 <= platform.route[0].alt_m <= 5000
    assert laydown.auto_notes


def test_role_inferred_from_name():
    """模型没填 role 时，按平台名里的英文片段推断。"""
    laydown = Laydown(
        platforms=[
            P(
                name="blue_awacs",
                side="blue",
                equipment=[],
                route=[W(lat=30.5, lon=120.5, alt_m=10000, speed_kts=350)],
            )
        ]
    )
    _apply_roles(laydown)
    assert laydown.platforms[0].role == "awacs"
    assert "radar" in laydown.platforms[0].equipment


def test_semantic_check_requires_mentioned_role():
    """需求点名反潜机，却没有平台声明该角色时要报出来。"""
    from afsim_lg.laydown.build import _semantic_problem

    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000)],
            )
        ]
    )
    problem = _semantic_problem(laydown, "红方 1 架反潜机巡逻")
    assert "asw_aircraft" in problem


def test_heading_relation_builds_opposing_routes():
    """“迎面接近”要变成相向航向，而不是两边同向飞。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                role="fighter",
                route=[W(lat=30.0, lon=120.6, alt_m=8000, speed_kts=420)],
            ),
        ]
    )
    _normalize_headings(laydown, "红蓝战斗机迎面接近")
    red, blue = laydown.platforms
    assert len(red.route) == 2 and len(blue.route) == 2
    red_heading = _point_bearing(
        red.route[0].lat, red.route[0].lon, red.route[1].lat, red.route[1].lon
    )
    blue_heading = _point_bearing(
        blue.route[0].lat, blue.route[0].lon, blue.route[1].lat, blue.route[1].lon
    )
    assert abs(red_heading - 90.0) < 2.0
    assert abs(blue_heading - 270.0) < 2.0
    # 航向差接近 180°，即对飞
    assert abs(abs(red_heading - blue_heading) - 180.0) < 4.0


def test_weapon_quantity_and_range_from_requirement():
    """“携带 4 枚”“射程 80 公里”要落进结构并渲染成 AFSIM 参数。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                role="fighter",
                equipment=["radar"],
                route=[W(lat=30.5, lon=120.5, alt_m=8000, speed_kts=420)],
            ),
        ]
    )
    requirement = "红方 1 架战斗机携带 4 枚导弹，射程 80 公里，蓝方战斗机接近"
    _apply_weapon_params(laydown, requirement)
    red = laydown.platforms[0]
    assert red.weapon_quantity == 4
    assert red.weapon_range_km == 80.0
    assert laydown.auto_notes

    text = render(laydown)["main.txt"]
    # 4 枚对半拆：2 枚挂架 + 2 枚备弹，打空后按 reload_time 自动装填
    assert "quantity 2" in text
    assert "reload_inventory 2" in text
    assert "reload_increment 2" in text
    assert "reload_time 15 sec" in text
    assert "MAX_RANGE = 80000" in text

    by_name = {
        check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)
    }
    assert by_name["需求弹量"]["ok"] is True
    assert by_name["需求射程"]["ok"] is True


def test_weapon_param_checks_flag_defaults():
    """需求给了弹量与射程、部署却是默认值时，两项检查都要判失败。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000)],
            )
        ]
    )
    by_name = {
        check["name"]: check
        for check in _requirement_checks(_spec("红方战斗机携带 4 枚导弹，射程 80 公里"), laydown)
    }
    assert by_name["需求弹量"]["ok"] is False
    assert by_name["需求射程"]["ok"] is False
    assert "12" in by_name["需求射程"]["detail"]


def test_type_name_separates_weapon_params():
    """弹量不同的同型平台不能合并成一个 platform_type。"""
    low = P(name="a", side="red", equipment=["aam"], weapon_quantity=2)
    high = P(name="b", side="red", equipment=["aam"], weapon_quantity=6)
    assert type_name(low) != type_name(high)


def test_repair_worthy_skips_behavior_only_failure():
    """行为片段失败重写部署没用，不该触发修复轮。"""
    assert _repair_worthy(
        {
            "mission": {"ok": True},
            "checks": [{"name": "行为片段", "ok": False, "detail": "未生成"}],
        }
    ) is False
    assert _repair_worthy(
        {"mission": {"ok": False, "errors": ["ERROR: boom"]}, "checks": []}
    ) is False
    assert _repair_worthy(
        {
            "mission": {"ok": True},
            "checks": [{"name": "雷达探测", "ok": False, "detail": "0 次"}],
        }
    ) is True


def test_failure_brief_mentions_mission_and_checks():
    """回灌说明要同时带上编译错误与失败检查项。"""
    brief = _failure_brief(
        {
            "mission": {"ok": False, "errors": ["ERROR: Unknown command: speed"]},
            "checks": [{"name": "雷达探测", "ok": False, "detail": "探测 0 次"}],
        }
    )
    assert "Unknown command: speed" in brief
    assert "雷达探测" in brief


def test_deploy_retries_once_after_failure(tmp_path, monkeypatch):
    """第一次失败后回灌一次，成功则记 retried 与两轮尝试。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    base = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    calls = {"count": 0}

    def fake_attempt(laydown, requirement, run_dir, with_behavior, *args, **kwargs):
        calls["count"] += 1
        ok = calls["count"] > 1
        return {
            "files": {"main.txt": "platform red_fighter RED_AIR_R\n"},
            "behavior": {},
            "mission": {"ok": ok, "errors": [] if ok else ["ERROR: boom"]},
            "checks": []
            if ok
            else [{"name": "雷达探测", "ok": False, "detail": "0 次"}],
            "evidence": {},
            "contract": build._contract_of(laydown),
            "passed": ok,
        }

    monkeypatch.setattr(build, "_attempt", fake_attempt)
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (base, ""))
    monkeypatch.setattr(
        build, "_repair_laydown", lambda requirement, laydown, brief, issues=None, *, spec: (laydown, "", [])
    )

    report = build.deploy("红方战斗机巡逻", run_id="repair-ok")

    assert report["status"] == "passed"
    assert report["attempts"] == 2
    assert report["repairs"][0]["status"] == "retried"
    assert report["repairs"][0]["passed"] is True
    run_dir = settings.runs_dir / "repair-ok"
    assert (run_dir / "laydown.attempt1.json").exists()
    assert (run_dir / "main.attempt1.txt").exists()


def test_deploy_aborts_render_failure_without_model_repair(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    base = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (base, ""))
    monkeypatch.setattr(
        build,
        "_attempt",
        lambda laydown, requirement, run_dir, with_behavior, *args, **kwargs: {
            "files": {"main.txt": "x"},
            "behavior": {},
            "mission": {"ok": False, "errors": ["Unknown command"]},
            "checks": [],
            "evidence": {},
            "contract": build._contract_of(laydown),
            "passed": False,
        },
    )
    called = False

    def fake_repair(requirement, laydown, brief, issues=None, *, spec):
        nonlocal called
        called = True
        return laydown, "", []

    monkeypatch.setattr(build, "_repair_laydown", fake_repair)

    report = build.deploy("红方战斗机巡逻", run_id="render-abort")

    assert called is False
    assert report["attempts"] == 1
    assert report["issues"][0]["code"] == "RENDER_MISSION"
    assert report["repairs"][0]["status"] == "skipped"


def test_deploy_skips_repair_when_json_invalid(tmp_path, monkeypatch):
    """回灌结果不合法时保持原判，并记录跳过原因。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    base = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (base, ""))
    monkeypatch.setattr(
        build,
        "_attempt",
        lambda laydown, requirement, run_dir, with_behavior, *args, **kwargs: {
            "files": {"main.txt": "platform red_fighter RED_AIR_R\n"},
            "behavior": {},
            "mission": {"ok": False, "errors": ["ERROR: boom"]},
            "checks": [{"name": "雷达探测", "ok": False, "detail": "0 次"}],
            "evidence": {},
            "contract": build._contract_of(laydown),
            "passed": False,
        },
    )
    monkeypatch.setattr(
        build,
        "_repair_laydown",
        lambda requirement, laydown, brief, issues=None, *, spec: (None, "修正结果不是合法部署结构", []),
    )

    report = build.deploy("红方战斗机巡逻", run_id="repair-skip")

    assert report["status"] == "failed"
    assert report["attempts"] == 1
    assert report["repairs"][0]["status"] == "skipped"
    assert "合法部署结构" in report["repairs"][0]["error"]


def test_role_catalog_covers_uav_and_ships():
    """新增机型：无人机、轰炸机、侦察机、两栖舰要能按名字识别。"""
    from afsim_lg.laydown.roles import role_by_name

    assert role_by_name("red_uav_1").key == "uav"
    assert role_by_name("blue_bomber").key == "bomber"
    assert role_by_name("red_recon_aircraft").key == "recon_aircraft"
    assert role_by_name("red_amphibious_ship").key == "amphibious"
    # 同一名字命中多个别名时取最长的一条
    assert role_by_name("blue_recon_uav").key == "recon_aircraft"


def test_uav_role_fills_equipment_and_clamps_altitude():
    """无人机缺装备、高度超包线时按角色补齐与夹取。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_uav",
                side="red",
                role="uav",
                equipment=[],
                route=[W(lat=30.0, lon=120.0, alt_m=12000.0, speed_kts=300.0)],
            )
        ]
    )
    _apply_roles(laydown)
    platform = laydown.platforms[0]
    assert {"radar", "comm"} <= set(platform.equipment)
    assert platform.route[0].alt_m == 9000.0
    assert platform.route[0].speed_kts == 260.0


def test_requirement_geometry_places_opposing_side_at_distance():
    """模型用绝对坐标、又不满足“100 公里外”时，按需求距离摆到位。"""
    laydown = Laydown(
        platforms=[
            P(name="red_ship", side="red", domain="surface", route=[W(lat=30.0, lon=120.0)]),
            P(
                name="blue_ship",
                side="blue",
                domain="surface",
                route=[W(lat=30.0, lon=120.2)],
            ),
        ]
    )
    _apply_requirement_geometry(laydown, "蓝方舰艇从 100 公里外接近红方")
    points = _instance_points(laydown, resolve_routes(laydown))
    distance = _point_distance(points[0][2], points[0][3], points[1][2], points[1][3])
    assert abs(distance - 100.0) < 1.0
    # 方位沿用模型给的（正东），没有被随意改掉
    bearing = _point_bearing(points[0][2], points[0][3], points[1][2], points[1][3])
    assert abs(bearing - 90.0) < 2.0
    assert laydown.auto_notes


def test_patrol_builds_closed_route():
    """“巡逻”要生成闭环航路，而不是一条会飞出任务区的直线。"""
    laydown = Laydown(
        duration_sec=300.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=120.5, alt_m=8000),
                ],
            )
        ],
    )
    _apply_patrol(laydown, "红方 2 架战斗机在 30 度北 120 度东空域巡逻")
    route = laydown.platforms[0].route
    assert len(route) == 5
    # 闭环：最后一点回到起点
    assert abs(route[-1].lat - route[0].lat) < 1e-9
    assert abs(route[-1].lon - route[0].lon) < 1e-9
    assert route[0].speed_kts == 420
    assert laydown.auto_notes


def test_turn_rotates_last_leg():
    """“右转 30 度”把最后一段航向从正东转到 120 度。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=120.5, alt_m=8000),
                ],
            )
        ],
    )
    _apply_turns(laydown, "红方战斗机飞向目标后右转 30 度")
    route = laydown.platforms[0].route
    heading = _point_bearing(
        route[0].lat, route[0].lon, route[1].lat, route[1].lon
    )
    assert abs(heading - 120.0) < 2.0
    # 绝对转向：转向正北
    _apply_turns(laydown, "红方战斗机转向正北")
    route = laydown.platforms[0].route
    heading = _point_bearing(
        route[0].lat, route[0].lon, route[1].lat, route[1].lon
    )
    assert abs(heading - 0.0) < 2.0 or abs(heading - 360.0) < 2.0


def test_detour_offsets_route_laterally():
    """“绕过 50 公里”要在航段中段横向让开。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=121.0, alt_m=8000),
                ],
            ),
            P(
                name="blue_radar",
                side="blue",
                role="radar_site",
                route=[W(lat=30.2, lon=120.5)],
            ),
        ]
    )
    _apply_detour(laydown, "红方战斗机绕过蓝方雷达站 50 公里接近")
    route = laydown.platforms[0].route
    assert len(route) == 4
    # 中段航路点离线段的横向距离应接近 50 km
    mid = route[1]
    lateral = abs(mid.lat - 30.0) * 111.0
    assert 40.0 <= lateral <= 60.0


def test_timed_turn_builds_hold_then_turn_route():
    """“120 秒后转向”要先生成保持航向的航段，再拐弯。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=120.5, alt_m=8000),
                ],
            )
        ],
    )
    _apply_turns(laydown, "红方战斗机向东飞行，120 秒后转向正北撤离")
    route = laydown.platforms[0].route
    assert len(route) == 3
    # 第一段长度 ≈ 420 kt × 120 s ≈ 25.9 km
    first_leg = _point_distance(
        route[0].lat, route[0].lon, route[1].lat, route[1].lon
    )
    assert 24.0 <= first_leg <= 28.0
    # 第二段朝向正北
    second = _point_bearing(route[1].lat, route[1].lon, route[2].lat, route[2].lon)
    assert second < 2.0 or second > 358.0


def test_patrol_skips_when_timed_turn_present():
    """带时序的转向优先，不再套闭环航路。"""
    laydown = Laydown(
        duration_sec=300.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=120.5, alt_m=8000),
                ],
            )
        ],
    )
    requirement = "红方战斗机巡逻，120 秒后转向正北撤离"
    _apply_turns(laydown, requirement)
    _apply_patrol(laydown, requirement)
    assert len(laydown.platforms[0].route) == 3


def test_geo_detects_land_and_water():
    """陆地判定的基准点：内陆城市是陆地，南海与太平洋是水。"""
    assert is_land(39.9, 116.4)
    assert is_land(30.0, 120.0)
    assert not is_land(15.0, 115.0)
    assert not is_land(0.0, -160.0)
    water = nearest_water(30.0, 120.0)
    assert water is not None
    assert not is_land(*water)


def test_shift_scenario_to_water_keeps_relative_geometry():
    """舰船在陆地时整场景平移，平台间距离保持不变。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            P(
                name="blue_destroyer",
                side="blue",
                role="destroyer",
                route=[W(lat=30.0, lon=120.4)],
            ),
        ]
    )
    before = _point_distance(30.0, 120.0, 30.0, 120.4)
    _shift_scenario_to_water(laydown)
    red, blue = laydown.platforms
    after = _point_distance(
        red.route[0].lat, red.route[0].lon, blue.route[0].lat, blue.route[0].lon
    )
    assert abs(after - before) < 1.0
    assert not is_land(blue.route[0].lat, blue.route[0].lon)
    assert laydown.auto_notes


def test_physical_check_flags_ship_on_land():
    """没有归一化时，落在内陆的驱逐舰要被检查项判失败。"""
    laydown = Laydown(
        platforms=[
            P(
                name="blue_destroyer",
                side="blue",
                role="destroyer",
                route=[W(lat=39.9, lon=116.4)],
            )
        ]
    )
    by_name = {check["name"]: check for check in _physical_checks(laydown)}
    assert by_name["海陆位置"]["ok"] is False
    assert "blue_destroyer" in by_name["海陆位置"]["detail"]


def _evt_summary(det=None, jam=None, fire=None, kill=None):
    """构造只带时间列表的轻量 evt 摘要。"""
    return SimpleNamespace(
        detections=det or [],
        jammings=jam or [],
        fires=fire or [],
        kills=kill or [],
    )


def test_requirement_sequence_follows_text_order():
    """动作链按需求里关键词出现的先后提取。"""
    assert _requirement_sequence(_spec("先探测，再干扰，最后发射")) == ["radar", "jam", "fire"]
    assert _requirement_sequence(_spec("发现目标后发射导弹")) == ["radar", "fire"]
    assert _requirement_sequence(_spec("红方战斗机巡逻")) == []


def test_sequence_check_validates_three_stage_order():
    """三段时序：探测 → 干扰 → 发射。"""
    summary = _evt_summary(
        det=[{"time": 3.0}], jam=[{"time": 5.0}], fire=[{"time": 9.0}]
    )
    by_name = {
        check["name"]: check
        for check in _sequence_checks(_spec("先探测，再干扰，最后发射"), summary)
    }
    assert by_name["事件顺序"]["ok"] is True
    assert "首次探测 3s" in by_name["事件顺序"]["detail"]
    assert "首次发射 9s" in by_name["事件顺序"]["detail"]

    # 发射早于干扰 → 顺序不成立
    early = _evt_summary(
        det=[{"time": 3.0}], jam=[{"time": 5.0}], fire=[{"time": 2.0}]
    )
    by_name = {
        check["name"]: check
        for check in _sequence_checks(_spec("先探测，再干扰，最后发射"), early)
    }
    assert by_name["事件顺序"]["ok"] is False


def test_sequence_check_skips_fire_outside_envelope():
    """敌方在射程外时，“没有发射”不该判失败。"""
    far = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                equipment=["radar"],
                route=[W(lat=31.0, lon=121.0, alt_m=8000, speed_kts=420)],
            ),
        ]
    )
    summary = _evt_summary(det=[{"time": 3.0}], jam=[{"time": 6.0}])
    checks = _sequence_checks(_spec("先探测再干扰，最后发射导弹"), summary, far)
    # 发射被摘掉，但探测→干扰的顺序仍要校验
    assert len(checks) == 1 and checks[0]["ok"] is True
    assert "首次干扰 6s" in checks[0]["detail"]
    assert "发射" not in checks[0]["detail"]

    near = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                equipment=["radar"],
                route=[W(lat=30.05, lon=120.05, alt_m=8000, speed_kts=420)],
            ),
        ]
    )
    checks = _sequence_checks(_spec("发现目标后发射导弹"), summary, near)
    assert checks and checks[0]["ok"] is False
    assert "发射" in checks[0]["detail"]


def test_waves_parse_and_render_creation_time():
    """“分两批次”要摊成两批实例，第二批带 creation_time。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, "红方 2 架战斗机分两批次，每批间隔 30 秒向东飞行")
    platform = laydown.platforms[0]
    assert platform.wave_count == 2
    assert platform.wave_interval_sec == 30.0
    # count 是总数：2 架分 2 批 = 每批 1 架，共 2 个实例
    assert len(instance_names(platform)) == 2
    assert instance_creation_sec(platform, 0) == 0.0
    assert instance_creation_sec(platform, 1) == 30.0

    text = render(laydown)["main.txt"]
    assert text.count("creation_time 30 sec") == 1


def test_wave_requirement_check():
    """需求写了两批、部署只有一批时要判失败。"""
    requirement = "红方战斗机分两批次进入，每批间隔 40 秒"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is False

    _apply_waves(laydown, requirement)
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is True
    assert "40" in by_name["需求批次"]["detail"]


def test_wave_uneven_intervals():
    """“间隔分别为 20 秒和 40 秒”要逐批累加，第三批在 60 秒入场。"""
    requirement = "红方 6 架战斗机分 3 批进入，每批 2 架，间隔分别为 20 秒和 40 秒，向东飞行"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=6,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, requirement)
    platform = laydown.platforms[0]
    assert platform.wave_count == 3
    assert platform.wave_intervals == [20.0, 40.0]
    assert wave_gaps(platform) == [20.0, 40.0]
    assert [
        instance_creation_sec(platform, index) for index in range(6)
    ] == [0.0, 0.0, 20.0, 20.0, 60.0, 60.0]
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is True

    # 改成固定 30 秒后与需求的逐批间隔对不上，检查要判失败
    platform.wave_intervals = []
    platform.wave_interval_sec = 30.0
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is False


def test_wave_per_batch_count_overrides_total():
    """需求写“每批 2 架”时，模型把 count 填成 2 也要按每批口径展开。"""
    requirement = "红方 6 架战斗机分 3 批进入，每批 2 架，向东飞行"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, requirement)
    platform = laydown.platforms[0]
    assert platform.count == 6
    assert total_instances(platform) == 6
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is True

    # 3 批只展开 3 个实例时，每批只有 1 架，与需求的每批 2 架不符
    platform.count = 3
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is False


def test_weapon_quantity_split_by_side():
    """“各 N 枚”按方落地：红蓝各自的弹量互不覆盖，验收逐方比对。"""
    requirement = "红方 1 架战斗机携带 4 枚导弹，蓝方 1 架战斗机各携带 2 枚导弹，红蓝相距 80 公里"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                role="fighter",
                equipment=["radar", "aam"],
                route=[W(lat=30.5, lon=120.5, alt_m=8000, speed_kts=420)],
            ),
        ]
    )
    assert _side_quantities(requirement) == {"red": 4, "blue": 2}
    _apply_weapon_params(laydown, requirement)
    assert [platform.weapon_quantity for platform in laydown.platforms] == [4, 2]

    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求弹量"]["ok"] is True

    laydown.platforms[1].weapon_quantity = 6
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求弹量"]["ok"] is False


def test_sanitize_payload_drops_zero_fire_params():
    """模型把“没有火力”写成 0 时，删键退回默认值，而不是整份想定失败。"""
    data = {
        "platforms": [
            {"name": "red_radar", "side": "red", "equipment": ["radar"]},
            {"name": "red_jammer", "side": "red", "equipment": ["jammer"], "weapon_quantity": 0, "weapon_range_km": 0},
            {"name": "blue_plane", "side": "blue", "equipment": ["radar", "aam"], "weapon_quantity": 4, "weapon_range_km": 80},
        ]
    }
    cleaned = _sanitize_payload(data)

    assert "weapon_quantity" not in cleaned["platforms"][1]
    assert "weapon_range_km" not in cleaned["platforms"][1]
    # 正常值不能被误删
    assert cleaned["platforms"][2]["weapon_quantity"] == 4
    assert cleaned["platforms"][2]["weapon_range_km"] == 80

    laydown = Laydown.model_validate(cleaned)
    assert laydown.platforms[1].weapon_quantity == 2
    assert laydown.platforms[1].weapon_range_km is None


def test_shooter_fires_repeatedly_and_reloads():
    """交战脚本要循环开火：没有“打一枪就停”的 fired 标记，打空后等装填。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar", "aam"],
                weapon_quantity=4,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    text = render(laydown)["main.txt"]
    assert "fired = true" not in text
    assert "RELOAD_WAIT" in text
    assert "int best = -1;" in text
    assert "if (wpn.Fire(trk))" in text


def test_naval_route_midpoint_pulled_to_water():
    """航路中途点落在陆地时要挪到最近海面，验收也按全部点判定。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_destroyer",
                side="red",
                role="destroyer",
                route=[
                    W(lat=29.5, lon=122.5, alt_m=0, speed_kts=18),
                    # 杭州附近，明确是陆地
                    W(lat=30.1, lon=120.1, alt_m=0),
                    W(lat=29.8, lon=122.3, alt_m=0),
                ],
            )
        ]
    )
    assert is_land(30.1, 120.1)
    before = {check["name"]: check for check in _physical_checks(laydown)}
    assert before["海陆位置"]["ok"] is False
    assert "航路点 2" in before["海陆位置"]["detail"]

    _nudge_route_off_land(laydown)
    midpoint = laydown.platforms[0].route[1]
    assert not is_land(midpoint.lat, midpoint.lon)
    after = {check["name"]: check for check in _physical_checks(laydown)}
    assert after["海陆位置"]["ok"] is True

    # 幂等：已经在海上的航路点不再移动，也不会重复留痕
    notes = list(laydown.auto_notes)
    _nudge_route_off_land(laydown)
    assert laydown.auto_notes == notes


def test_nudge_moves_land_run_as_a_whole_and_keeps_route_smooth():
    """穿过半岛的连续航路段整段平移，转角变小且不出现沿海岸的锯齿。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_destroyer",
                side="red",
                role="destroyer",
                route=[
                    W(lat=29.3, lon=122.3, alt_m=0, speed_kts=18),
                    W(lat=29.5, lon=121.8, alt_m=0),
                    W(lat=29.7, lon=121.9, alt_m=0),
                    W(lat=29.9, lon=121.7, alt_m=0),
                    W(lat=30.2, lon=122.1, alt_m=0),
                ],
            )
        ]
    )

    def max_turn(points):
        turns = []
        for index in range(1, len(points) - 1):
            before = _point_bearing(
                points[index - 1].lat, points[index - 1].lon,
                points[index].lat, points[index].lon,
            )
            after = _point_bearing(
                points[index].lat, points[index].lon,
                points[index + 1].lat, points[index + 1].lon,
            )
            turns.append(abs((after - before + 180) % 360 - 180))
        return max(turns)

    route = laydown.platforms[0].route
    before = max_turn(route)
    _nudge_route_off_land(laydown)
    assert all(not is_land(point.lat, point.lon) for point in route)
    # 整段平移 + 平滑后转角明显变小，而不是把三个点各吸到最近海面
    assert max_turn(route) < before / 2
    # 一条说明记录整段，不按点刷屏
    land_notes = [note for note in laydown.auto_notes if "陆地" in note]
    assert len(land_notes) == 1 and "2–4" in land_notes[0]


def test_failure_brief_carries_evidence_and_timeline():
    """修复说明要带运行证据与事件时间线，不能只有检查名。"""
    summary = SimpleNamespace(
        detections=[{"time": 0.0}],
        fires=[{"time": 12.0}],
        hits=[],
        kills=[],
        jammings=[],
        messages=[{"time": 0.0}],
    )
    timeline = _event_timeline(summary)
    assert "首次探测 0s" in timeline
    assert "首次发射 12s" in timeline

    attempt = {
        "mission": {"ok": True, "errors": []},
        "checks": [{"name": "需求弹量", "ok": False, "detail": "需求 4 枚，部署 [2]"}],
        "evidence": {"last_time_sec": 180.0, "detections": 3, "fires": 0},
        "timeline": timeline,
    }
    brief = _failure_brief(attempt)
    assert "未通过的检查：需求弹量" in brief
    assert "运行证据：" in brief and "发射 0 次" in brief
    assert "事件时间线：首次探测 0s" in brief


def test_wave_absolute_entry_times():
    """“第 N 批 X 秒入场”要换算成相邻批间隔，third 批落在 90 秒。"""
    requirement = "红方 6 架战斗机分 3 批进入，第 1 批 0 秒、第 2 批 30 秒、第 3 批 90 秒入场，向东飞行"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=6,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, requirement)
    platform = laydown.platforms[0]
    assert platform.wave_count == 3
    assert platform.wave_intervals == [30.0, 60.0]
    assert [instance_creation_sec(platform, index) for index in (0, 2, 4)] == [
        0.0,
        30.0,
        90.0,
    ]

    # 只写“第二批在 45 秒入场”时，第一批按 0 秒算
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=4,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, "红方 4 架战斗机分两批，第二批在 45 秒时入场")
    assert laydown.platforms[0].wave_interval_sec == 45.0


@pytest.mark.parametrize(
    "requirement,wave_count,intervals,start,red_count,creations,both_waves",
    [
        (
            "红方 6 架战斗机分 3 批进入，每批 2 架，每批间隔 30 秒",
            3, [], 0.0, 6, [0.0, 30.0, 60.0], False,
        ),
        (
            "间隔 30 秒，红方 6 架战斗机分 3 批进入，每批 2 架",
            3, [], 0.0, 6, [0.0, 30.0, 60.0], False,
        ),
        (
            "红方 8 架战斗机分 4 批进入，每批 2 架，间隔分别为 20 秒和 40 秒",
            4, [20.0, 40.0, 40.0], 0.0, 8, [0.0, 20.0, 60.0, 100.0], False,
        ),
        (
            "红方 6 架战斗机分 3 批进入，每批 2 架，间隔分别为 20 秒、40 秒、15 秒、99 秒",
            3, [20.0, 40.0], 0.0, 6, [0.0, 20.0, 60.0], False,
        ),
        (
            "红方 6 架战斗机分 3 批进入，每批 2 架，第 1 批 30 秒、第 2 批 90 秒、第 3 批 150 秒入场",
            3, [60.0, 60.0], 30.0, 6, [30.0, 90.0, 150.0], False,
        ),
        (
            "红方第 1 批 30 秒、第 2 批 90 秒入场",
            2, [60.0], 30.0, 1, [30.0], True,
        ),
    ],
    ids=["fixed", "interval-before-wave", "pad-gaps", "trim-gaps", "absolute-times", "absolute-without-count"],
)
def test_waves_spec_ignores_raw_and_matches_legacy(
    requirement, wave_count, intervals, start, red_count, creations, both_waves
):
    """固定/逐批/绝对时刻波次只读 Spec，裁补、每批数量与文案保持 legacy。"""
    spec = _spec(requirement).model_copy(
        update={"raw": "蓝方分 9 批，每批 20 架，第 1 批 1 秒入场"}
    )
    base = Laydown(
        platforms=[
            P(
                name="red_fighter", side="red", role="fighter", count=1,
                route=[W(lat=30.0, lon=120.0, speed_kts=432.0)],
            ),
            P(
                name="blue_fighter", side="blue", role="fighter", count=1,
                route=[W(lat=30.5, lon=120.5, speed_kts=432.0)],
            ),
        ]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_waves(legacy, requirement)
    _apply_waves_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    red, blue = actual.platforms
    assert (red.wave_count, red.count, red.wave_start_sec) == (
        wave_count, red_count, start
    )
    assert wave_gaps(red) == (intervals or [red.wave_interval_sec] * (wave_count - 1))
    per_wave = max(1, red_count // wave_count)
    assert [
        instance_creation_sec(red, index)
        for index in range(0, red_count, per_wave)
    ] == creations
    assert blue.wave_count == (wave_count if both_waves else 1)
    delay_note = "、".join(f"{gap:g}" for gap in intervals) if intervals else f"{red.wave_interval_sec:g}"
    assert f"red_fighter 按需求分 {wave_count} 批，批间隔 {delay_note} 秒" in actual.auto_notes


def test_deploy_repair_budget_uses_two_rounds(monkeypatch):
    """修复轮预算 2 次：连续两次修正后才通过，repairs 记两条。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    monkeypatch.setattr(build, "parse_laydown", lambda requirement, *, spec: (laydown, ""))
    monkeypatch.setattr(build, "parse_atomic_behaviors", lambda *a, **kw: (None, ""))
    monkeypatch.setattr(build, "generate_behavior", lambda *a, **kw: ("", "mocked"))
    monkeypatch.setattr(build, "repair_behavior", lambda *a, **kw: ("", "mocked"))
    monkeypatch.setattr(
        build, "_repair_laydown", lambda requirement, current, brief, issues=None, *, spec: (current, "", [])
    )
    calls: list[int] = []

    def fake_attempt(current, requirement, run_dir, with_behavior, *args, **kwargs):
        calls.append(1)
        passed = len(calls) >= 3
        return {
            "files": {"main.txt": "x"},
            "behavior": {},
            "mission": {"ok": True, "errors": []},
            "checks": (
                []
                if passed
                else [{"name": "雷达探测", "ok": False, "detail": "探测 0 次"}]
            ),
            "evidence": {"last_time_sec": 180.0, "detections": 0},
            "timeline": "",
            "contract": _contract_of(current),
            "passed": passed,
        }

    monkeypatch.setattr(build, "_attempt", fake_attempt)
    report = build.deploy("红方 1 架战斗机在空域巡逻", run_id="unit-repair-budget")
    assert report["status"] == "passed"
    assert report["attempts"] == 3
    assert [item["status"] for item in report["repairs"]] == ["retried", "retried"]


def _fire_laydown(quantity: int = 8, **kwargs) -> Laydown:
    """构造一个挂了导弹的平台，供弹匣与补丁用例复用。"""
    return Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar", "aam"],
                weapon_quantity=quantity,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
                **kwargs,
            )
        ]
    )


def test_magazine_depth_makes_multiple_reloads():
    """总弹量 8 枚、挂架 2 枚时要分三轮装填，而不是一次补完。"""
    text = render(_fire_laydown(8))["main.txt"]
    assert "quantity 2" in text
    assert "reload_inventory 6" in text
    assert "reload_increment 2" in text

    # “打 2 装 3”：挂架 2 枚，每次补 3 枚
    text = render(_fire_laydown(8, reload_increment=3))["main.txt"]
    assert "quantity 2" in text
    assert "reload_increment 3" in text

    # 弹量不超过挂架深度时没有备弹，也就没有装填
    text = render(_fire_laydown(2))["main.txt"]
    assert "reload_inventory" not in text


def test_patch_repair_changes_only_targeted_fields():
    """块级补丁只改指定字段，其余平台与字段原样保留。"""
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=1,
              route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)]),
            P(name="blue_awacs", side="blue", role="awacs",
              route=[W(lat=30.8, lon=120.0, alt_m=9000, speed_kts=350)]),
        ]
    )
    patch = {"ops": [{"platform": "red_fighter", "set": {"count": 3}}]}
    fixed, error = _apply_patch(laydown, patch)
    assert error == ""
    assert [p.count for p in fixed.platforms] == [3, 1]
    # 原结构不能被就地改掉
    assert laydown.platforms[0].count == 1

    assert _apply_patch(laydown, {"ops": [{"platform": "nobody", "set": {"count": 2}}]})[1]
    assert _apply_patch(laydown, {"ops": [{"platform": "red_fighter", "set": {"bogus": 1}}]})[1]
    assert _apply_patch(laydown, {"ops": [{"platform": "red_fighter", "set": {"count": 999}}]})[1]


def test_repair_prompt_uses_issue_code_and_targeted_fields(monkeypatch):
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=4,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )
    prompts: list[str] = []

    def fake_chat(system, user, json_mode=False):
        prompts.append(user)
        return '{"ops": [{"platform": "red_fighter", "set": {"count": 2}}]}'

    issues = [Issue("REQUIREMENT_COUNT", "platforms[*].count", "需求数量", "需求 2，部署 4")]

    requirement = "红方 2 架战斗机巡逻"
    fixed, error, patch = _repair_laydown(
        requirement, laydown, "数量不符", issues=issues, spec=_spec(requirement), chat_fn=fake_chat
    )

    assert error == ""
    assert fixed.platforms[0].count == 2
    assert patch
    assert "REQUIREMENT_COUNT @ platforms[*].count" in prompts[0]
    assert "【相关字段】" in prompts[0]
    assert '"route"' not in prompts[0]


def test_repair_laydown_prefers_patch(monkeypatch):
    """补丁能用时不走整份重写，返回的补丁内容会记进报告。"""
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=1,
              route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)])
        ]
    )
    calls: list[str] = []

    def fake_chat(system, prompt, json_mode=False):
        calls.append(system[:8])
        return '{"ops": [{"platform": "red_fighter", "set": {"count": 2}}]}'

    requirement = "红方 2 架战斗机巡逻"
    fixed, error, patch = _repair_laydown(
        requirement, laydown, "数量不足", spec=_spec(requirement), chat_fn=fake_chat
    )
    assert error == ""
    assert fixed.platforms[0].count == 2
    assert patch == [{"ops": [{"platform": "red_fighter", "set": {"count": 2}}]}]
    # 只调了一次模型：补丁成功就不再整份重写
    assert len(calls) == 1


# ---- 阶段 25 修复：绕飞距离、同名合并、每批计数、离轴门限、死输出 ----

def test_separation_ignores_detour_distance():
    """“绕过 30 公里处的禁飞区”是航路让开距离，不能当成敌我部署间距。

    以前它靠“处”字命中 SEPARATION_HINTS，把 30 km 当成敌我间距去摆位，
    最终最近 97 km，需求间距检查判失败。
    """
    targets = build._separation_targets(
        "红方 2 架战斗机向东飞行，绕过 30 公里处的禁飞区，"
        "蓝方 1 架预警机在 100 公里外警戒"
    )
    assert targets == [(100.0, None)]


def test_merge_duplicate_platform_names():
    """7B 为每批各写一个同名平台时要确定性合并，而不是让三轮解析全废。"""
    laydown = Laydown(
        scenario="同名合并",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(name="red_fighter", side="red", count=2, equipment=["radar"]),
            PlatformSpec(name="red_fighter", side="red", count=4, equipment=["radar"]),
            PlatformSpec(name="blue_fighter", side="blue", count=1, equipment=["radar"]),
        ],
    )
    build._merge_duplicate_names(laydown, "红方 6 架战斗机，蓝方 2 架战斗机")
    names = [p.name for p in laydown.platforms]
    assert names == ["red_fighter", "blue_fighter"]
    assert laydown.platforms[0].count == 6
    assert any("重复声明" in note for note in laydown.auto_notes)


def test_merge_same_name_across_sides_renames():
    """同名但不同阵营不能合并，应改名避免实例名撞车。"""
    laydown = Laydown(
        scenario="跨阵营同名",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(name="fighter", side="red", equipment=["radar"]),
            PlatformSpec(name="fighter", side="blue", equipment=["radar"]),
        ],
    )
    build._merge_duplicate_names(laydown, "红方 1 架战斗机，蓝方 1 架战斗机")
    assert [p.name for p in laydown.platforms] == ["fighter", "fighter_2"]


def test_add_declared_platform_avoids_expanded_instance_collision():
    """补多实例平台时要避开已有声明展开后的实例名。"""
    laydown = Laydown(
        scenario="g26",
        duration_sec=180.0,
        platforms=[
            P(
                name="red_fighter_1",
                side="red",
                role="recon_aircraft",
                domain="air",
                count=1,
            )
        ],
    )
    added = geometry_rules._add_declared_platform(
        laydown,
        "red",
        geometry_rules.role_by_key("fighter"),
        None,
        2,
        laydown.platforms[0],
    )
    assert added.name == "red_fighter_unit2"
    assert instance_names(added) == ["red_fighter_unit2_1", "red_fighter_unit2_2"]
    names = [name for platform in laydown.platforms for name in instance_names(platform)]
    assert len(names) == len(set(names))


def test_semantic_problem_detects_expanded_instance_name_collision():
    """声明名不同但 count 展开后撞实例名时也要在重试前报出来。"""
    laydown = Laydown(
        scenario="g26",
        duration_sec=180.0,
        platforms=[
            P(
                name="red_fighter_1",
                side="red",
                role="recon_aircraft",
                domain="air",
                count=1,
            ),
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                domain="air",
                count=2,
            ),
        ],
    )
    problem = build._semantic_problem(
        laydown, "红方 2 架战斗机只负责侦察、不携带导弹，仿真 180 秒"
    )
    assert "平台实例名重复" in problem
    assert "red_fighter_1" in problem


def test_semantic_problem_keeps_declaration_name_duplicate_check():
    """声明名重复即使展开实例名不同，也仍应走原有重试提示。"""
    laydown = Laydown(
        scenario="声明名重复",
        duration_sec=180.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", domain="air", count=1),
            P(name="red_fighter", side="red", role="fighter", domain="air", count=2),
        ],
    )
    problem = build._semantic_problem(laydown, "红方 3 架战斗机巡逻")
    assert "平台名重复" in problem
    assert "red_fighter" in problem


def test_count_hint_skips_per_batch():
    """“每批 2 架”是单批兵力，总数已由“6 架”给过，不能再数一遍。"""
    assert build._platform_count_hint(
        "红方 6 架战斗机分 3 批进入，每批 2 架；蓝方 2 架战斗机接近"
    ) == 8


def test_shooter_uses_relative_bearing_not_heading_diff():
    """离轴角必须按“目标方位相对机头”算。

    `HeadingDifferenceOf` 是两机航向之差，迎头恒为 180°，45° 门限会把迎头
    交战全部挡掉（实测把门限放到 90° 才出现发射）。
    """
    platform = PlatformSpec(
        name="red_fighter", side="red", role="fighter", domain="air",
        equipment=["radar", "aam"], weapon_quantity=2,
    )
    text = render(Laydown(scenario="x", duration_sec=60, platforms=[platform]))["main.txt"]
    assert "RelativeBearingTo" in text
    assert "HeadingDifferenceOf" not in text
    # 静止阵地可全向转动
    assert "PLATFORM.Speed() < 1.0" in text


def test_globals_drop_unreferenced_signature():
    """`TARGET_SIG` 定义了却没人引用，属于死输出，产物里不应再出现。"""
    platform = PlatformSpec(
        name="red_fighter", side="red", role="fighter", domain="air",
        equipment=["radar"],
    )
    text = render(Laydown(scenario="x", duration_sec=60, platforms=[platform]))["main.txt"]
    assert "TARGET_SIG" not in text


def test_merge_repeat_declaration_takes_one_copy():
    """同一份声明按实例重复写（4 个 count=4）要取一份，不是相加成 16。"""
    laydown = Laydown(
        scenario="重复声明",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(name="red_fighter", side="red", count=4, equipment=["radar"])
            for _ in range(4)
        ]
        + [PlatformSpec(name="blue_fighter", side="blue", count=2, equipment=["radar"])],
    )
    build._merge_duplicate_names(laydown, "红方 4 架战斗机编队飞行，蓝方 2 架战斗机接近")
    assert len(laydown.platforms) == 2
    assert laydown.platforms[0].count == 4
    assert any("去重" in note for note in laydown.auto_notes)


def test_merge_repeat_declaration_uses_role_count_in_mixed_scenario():
    """多域需求不能用全场景总数当上限。

    实测：一条“红方 2 架战斗机 / 1 艘驱逐舰 / 1 艘护卫舰 / 4 辆坦克 …”的需求
    里，模型把战斗机写成两条 `count=2`。全场景总数 11 让 4 被当成“分批”保留，
    「需求数量（分方）」判红方战斗机需求 2 部署 4。上限必须取角色数量。
    """
    laydown = Laydown(
        scenario="多域重复声明",
        duration_sec=600.0,
        platforms=[
            PlatformSpec(name="red_fighter", side="red", role="fighter", count=2),
            PlatformSpec(name="red_fighter", side="red", role="fighter", count=2),
            PlatformSpec(name="red_destroyer", side="red", role="destroyer", count=1),
            PlatformSpec(name="red_frigate", side="red", role="frigate", count=1),
            PlatformSpec(name="red_tank", side="red", role="tank", count=4),
        ],
    )
    build._merge_duplicate_names(
        laydown,
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，红方 1 艘驱逐舰和 1 艘护卫舰"
        "在 30 度北 122 度东海域巡逻，红方 4 辆主战坦克在 33 度北 118 度东集结；"
        "仿真 600 秒",
    )
    fighters = [item for item in laydown.platforms if item.name == "red_fighter"]
    assert len(fighters) == 1
    assert fighters[0].count == 2
    assert any("去重" in note for note in laydown.auto_notes)
    # 其余平台不能被这条规则连带改动
    assert {item.role: item.count for item in laydown.platforms} == {
        "fighter": 2,
        "destroyer": 1,
        "frigate": 1,
        "tank": 4,
    }


def test_drop_unrequested_relative_prefers_absolute_coordinates():
    """需求只写绝对坐标时，模型自造的 relative 不能覆盖需求坐标。

    实测：三个蓝方平台都被补上 45°/100 km、锚到同一架战斗机的 relative，
    `resolve_routes` 以相对关系优先，31N/123E、30N/124E、33.5N/120E 被挪到
    同一处，三个群重叠。
    """
    from afsim_lg.laydown.schema import RelativePlacement, Waypoint

    laydown = Laydown(
        scenario="绝对坐标优先",
        duration_sec=600.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0)],
            ),
            PlatformSpec(
                name="blue_awacs",
                side="blue",
                role="awacs",
                route=[Waypoint(lat=31.0, lon=123.0, alt_m=10000.0)],
                relative=RelativePlacement(
                    anchor="red_fighter", bearing_deg=45.0, distance_km=100.0
                ),
            ),
        ],
    )
    build._drop_unrequested_relative(
        laydown,
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻；"
        "蓝方 1 架预警机在 31 度北 123 度东空域警戒；仿真 600 秒",
    )
    assert laydown.platforms[1].relative is None
    assert any("忽略模型自填的 relative" in note for note in laydown.auto_notes)


def test_drop_unrequested_relative_keeps_requested_separation():
    """需求写了“相距 N 公里”时，相对关系是需求事实，必须保留。"""
    from afsim_lg.laydown.schema import RelativePlacement, Waypoint

    laydown = Laydown(
        scenario="相对关系",
        duration_sec=600.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0)],
            ),
            PlatformSpec(
                name="blue_awacs",
                side="blue",
                role="awacs",
                relative=RelativePlacement(
                    anchor="red_fighter", bearing_deg=45.0, distance_km=80.0
                ),
            ),
        ],
    )
    build._drop_unrequested_relative(
        laydown,
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，"
        "蓝方 1 架预警机在东北方向相距 80 公里；仿真 600 秒",
    )
    assert laydown.platforms[1].relative is not None


def test_merge_sibling_declarations_expands_static_vehicles():
    """`red_tank_1..4` 各 count=1 同坐标要合并成一条，才会按间隔展开。

    实测：模型把“4 辆主战坦克”写成四条单实例声明，渲染出的四辆车停在同一点，
    编队间距检查只看 `spacing_km` 字段，会把这个重叠判成通过。
    """
    from afsim_lg.laydown.schema import Waypoint

    laydown = Laydown(
        scenario="同坐标多车",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name=f"red_tank_{index}",
                side="red",
                role="tank",
                domain="ground",
                count=1,
                route=[Waypoint(lat=33.0, lon=118.0, alt_m=0.0)],
            )
            for index in range(1, 5)
        ],
    )
    build._merge_sibling_declarations(laydown)
    assert [item.name for item in laydown.platforms] == ["red_tank"]
    assert laydown.platforms[0].count == 4
    assert any("同位置单实例声明" in note for note in laydown.auto_notes)


def test_merge_sibling_declarations_merges_same_route_but_skips_org():
    """同一条航路上的重复声明要合并；编制车辆不能合并，指挥链按车建。"""
    from afsim_lg.laydown.schema import Waypoint

    patrol = [
        Waypoint(lat=30.0, lon=120.0, alt_m=8000.0),
        Waypoint(lat=30.2, lon=120.2, alt_m=8000.0),
    ]
    laydown = Laydown(
        scenario="同名航路",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_fighter_1", side="red", role="fighter", domain="air",
                route=patrol,
            ),
            PlatformSpec(
                name="red_fighter_2", side="red", role="fighter", domain="air",
                route=[point.model_copy() for point in patrol],
            ),
            PlatformSpec(
                name="red_tank_1", side="red", role="tank", domain="ground",
                org_per_unit=3, org_companies=3,
                route=[Waypoint(lat=33.0, lon=118.0, alt_m=0.0)],
            ),
            PlatformSpec(
                name="red_tank_2", side="red", role="tank", domain="ground",
                org_per_unit=3, org_companies=3,
                route=[Waypoint(lat=33.0, lon=118.0, alt_m=0.0)],
            ),
        ],
    )
    build._merge_sibling_declarations(laydown)
    names = [item.name for item in laydown.platforms]
    # 同一条航路的两次声明合并成 count=2，编制车辆各自保留
    assert names == ["red_fighter", "red_tank_1", "red_tank_2"]
    assert laydown.platforms[0].count == 2


def test_mover_of_prefers_role_override():
    """直升机和固定站点用角色专属 mover，其余按域默认。"""
    from afsim_lg.laydown.render import mover_of

    helicopter = PlatformSpec(name="red_heli", side="red", role="helicopter")
    site = PlatformSpec(name="red_radar", side="red", role="radar_site")
    fighter = PlatformSpec(name="red_fighter", side="red", role="fighter")
    assert mover_of(helicopter) == "WSF_ROTORCRAFT_MOVER"
    assert mover_of(site) == "WSF_GROUND_MOVER"
    assert mover_of(fighter) == "WSF_AIR_MOVER"


def test_apply_speed_converts_kmh_to_kts():
    """「900 公里/小时」要换算成约 486 kt，不能照抄 900。"""
    laydown = Laydown(
        scenario="速度",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=900)],
            )
        ],
    )
    build._apply_speed("红方 2 架战斗机以 900 公里/小时速度向东飞行", laydown)
    assert abs(laydown.platforms[0].route[0].speed_kts - 486.0) <= 1.0
    assert any("900 公里/小时" in note for note in laydown.auto_notes)


@pytest.mark.parametrize(
    "speed_text,expected",
    [("900 公里/小时", 486.0), ("900.50 公里 / 小时", 486.2)],
)
def test_speed_spec_ignores_raw_and_matches_legacy(speed_text, expected):
    """初始 km/h 换算、阵营作用域和原文数字文案不依赖 spec.raw。"""
    requirement = f"蓝方 1 架战斗机以 {speed_text} 速度向东飞行"
    spec = _spec(requirement).model_copy(
        update={"raw": "红方战斗机以 1800 公里/小时飞行"}
    )
    base = Laydown(
        platforms=[
            P(
                name="red_fighter", side="red", role="fighter",
                route=[W(lat=30.0, lon=120.0, speed_kts=432.0)],
            ),
            P(
                name="blue_fighter", side="blue", role="fighter",
                route=[W(lat=30.5, lon=120.5, speed_kts=432.0)],
            ),
        ]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_speed(requirement, legacy)
    _apply_speed_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].route[0].speed_kts == 432.0
    assert actual.platforms[1].route[0].speed_kts == expected
    value_text = speed_text.split()[0]
    assert actual.auto_notes == [
        f"需求 {value_text} 公里/小时 → {expected:g} kt，"
        "已写入 1 条平台声明的航路首点"
    ]


def test_declared_role_counts_skips_per_wave():
    """「每批 2 架」不是总数，只有「6 架」计入。"""
    assert build._declared_role_counts(
        "红方 6 架战斗机分 3 批进入，每批 2 架，仿真 240 秒"
    ) == {("red", "fighter"): 6}


def test_role_count_check_catches_over_declared():
    """需求写 2 架、部署 4 架时要判失败，不能只靠总量检查。"""
    laydown = Laydown(
        scenario="多给",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(name="red_fighter", side="red", role="fighter", count=4)
        ],
    )
    by_name = {
        check["name"]: check
        for check in _requirement_checks(_spec("红方 2 架战斗机巡逻，仿真 180 秒"), laydown)
    }
    # 总量视角只查少给，所以 4 ≥ 2 仍然通过；分方检查要把它拦下来
    assert by_name["需求数量"]["ok"] is True
    assert by_name["需求数量（分方）"]["ok"] is False
    assert "需求 2，部署 4" in by_name["需求数量（分方）"]["detail"]


def test_role_count_check_sums_split_declarations():
    """模型把 2 架拆成两条各 1 架时，分方数量仍应判通过。"""
    laydown = Laydown(
        scenario="拆分",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(name="red_fighter_1", side="red", role="fighter", count=1),
            PlatformSpec(name="red_fighter_2", side="red", role="fighter", count=1),
        ],
    )
    by_name = {
        check["name"]: check
        for check in _requirement_checks(_spec("红方 2 架战斗机巡逻，仿真 180 秒"), laydown)
    }
    assert by_name["需求数量（分方）"]["ok"] is True


def test_normalize_overwrites_declared_count():
    """需求写 2 个、部署 4 个时按需求覆写并留痕，不能静默多给。"""
    laydown = Laydown(
        scenario="多给",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=4,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ],
    )
    build._normalize(laydown, _spec("红方 2 架战斗机巡逻，仿真 180 秒"))
    assert laydown.platforms[0].count == 2
    assert any("数量按需求从 4 改为 2" in note for note in laydown.auto_notes)


def test_pipeline_contract_and_decision_log():
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=4,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )

    log = build._normalize(laydown, _spec("红方 2 架战斗机巡逻，仿真 180 秒"))

    assert validate_pipeline(PASSES, SEED_FIELDS) == []
    assert len(PIPELINE) == 40
    assert [entry.name for entry in log.entries[: len(PIPELINE)]] == list(PIPELINE)
    assert PASSES[PIPELINE[0]].kind == "IDENTITY"
    assert laydown._decision_log is log
    assert any(entry.changed_paths for entry in log.entries)


EXPECTED_PIPELINE = (
    "apply_models",
    "apply_organization",
    "apply_declared_counts",
    "apply_roles",
    "apply_declared_sides",
    "apply_commander_hint",
    "fill_missing_positions",
    "apply_orbits",
    "apply_declared_positions",
    "prune_heading",
    "prune_equipment",
    "resolve_indirect_mix",
    "resolve_arm_mix",
    "resolve_tbm_mix",
    "apply_fire_equipment",
    "apply_negations",
    "apply_waves",
    "apply_weapon_params",
    "apply_weapon_models",
    "apply_formation_spacing",
    "apply_formation_shape",
    "clean_routes",
    "separate_coincident",
    "apply_requirement_geometry",
    "avoid_formation_overlap",
    "apply_engagement_geometry",
    "apply_ordinal_relative",
    "apply_indirect_range",
    "shift_scenario_to_water",
    "apply_explicit_heading",
    "normalize_headings",
    "apply_turns",
    "apply_patrol",
    "apply_detour",
    "nudge_route_off_land",
    "apply_speed",
    "apply_speed_events",
    "apply_tactics",
    "project_v2_entities",
    "apply_iads_chain",
)


def test_pipeline_order_and_spec_reads_are_stable():
    assert PIPELINE == EXPECTED_PIPELINE
    expected_reads = {
        "apply_models": {"spec.units", "platforms"},
        "apply_organization": {"spec.organization"},
        "apply_declared_counts": {"spec.units", "spec.organization"},
        "apply_roles": {"role", "model", "route"},
        "apply_declared_sides": {"spec.units", "spec.sides"},
        "apply_commander_hint": {"spec.units"},
        "fill_missing_positions": {"spec.positions"},
        "apply_orbits": {"spec.orbit"},
        "apply_declared_positions": {"spec.positions"},
        "prune_heading": {"spec.motion"},
        "apply_formation_spacing": {"spec.relations"},
        "apply_formation_shape": {
            "spec.formation", "spec.relations", "domain", "count", "side",
            "role", "heading", "route",
        },
        "separate_coincident": {"spec.relations", "route"},
        "apply_requirement_geometry": {
            "spec.relations", "spec.tactics", "spec.positions", "route", "relative"
        },
        "avoid_formation_overlap": {"spec.relations", "route", "formation"},
        "apply_engagement_geometry": {
            "spec.relations", "spec.equipment", "spec.motion",
            "spec.positions", "route", "relative", "weapon"
        },
        "apply_ordinal_relative": {"spec.relations", "route", "relative"},
        "normalize_headings": {
            "spec.relations", "spec.motion", "spec.tactics", "route", "heading"
        },
        "apply_turns": {"spec.motion", "route", "heading"},
        "apply_patrol": {"spec.motion", "route", "heading", "speed"},
        "apply_detour": {"spec.motion", "route", "heading"},
        "apply_waves": {"spec.timing"},
        "apply_speed": {"spec.motion"},
        "apply_speed_events": {"spec.motion"},
        "apply_tactics": {"spec.tactics", "platforms"},
        "project_v2_entities": {
            "spec.motion", "platforms", "equipment", "commander", "route", "formation"
        },
        "apply_iads_chain": {
            "spec.iads", "spec.positions", "spec.units", "spec.relations",
            "spec.timing", "platforms", "side", "route",
        },
        "prune_equipment": {"spec.equipment", "role", "equipment"},
        "apply_fire_equipment": {
            "spec.equipment", "equipment", "role", "domain"
        },
        "apply_negations": {"spec.equipment", "equipment"},
        "apply_weapon_params": {"spec.weapon_params", "equipment"},
        "apply_weapon_models": {"spec.weapon_models", "equipment", "side"},
        "apply_indirect_range": {"spec.weapon_params", "route", "equipment"},
    }
    for name, reads in expected_reads.items():
        assert PASSES[name].reads == frozenset(reads), name
    assert PASSES["apply_models"].run is _apply_models_spec
    assert PASSES["apply_organization"].run is _apply_organization_spec
    assert PASSES["apply_orbits"].run is _apply_orbits_spec
    assert PASSES["apply_waves"].run is _apply_waves_spec
    assert PASSES["apply_speed"].run is _apply_speed_spec
    assert PASSES["apply_speed_events"].run is _apply_speed_events_spec
    assert PASSES["apply_tactics"].run is tactics_rules._apply_tactics_spec
    assert PASSES["project_v2_entities"].run is entities_rules._project_v2_entities_spec
    assert PASSES["apply_iads_chain"].run is iads_rules._apply_iads_chain_spec
    assert PASSES["prune_equipment"].run is _prune_equipment_spec
    assert PASSES["apply_fire_equipment"].run is _apply_fire_equipment_spec
    assert PASSES["apply_negations"].run is _apply_negations_spec
    assert PASSES["apply_weapon_params"].run is _apply_weapon_params_spec
    assert PASSES["apply_indirect_range"].run is _apply_indirect_range_spec
    geometry_bindings = {
        "fill_missing_positions": "_fill_missing_positions_spec",
        "apply_declared_positions": "_apply_declared_positions_spec",
        "prune_heading": "_prune_heading_spec",
        "apply_formation_spacing": "_apply_formation_spacing_spec",
        "separate_coincident": "_separate_coincident_spec",
        "apply_requirement_geometry": "_apply_requirement_geometry_spec",
        "avoid_formation_overlap": "_avoid_formation_overlap_spec",
        "apply_engagement_geometry": "_apply_engagement_geometry_spec",
        "apply_ordinal_relative": "_apply_ordinal_relative_spec",
        "normalize_headings": "_normalize_headings_spec",
        "apply_turns": "_apply_turns_spec",
        "apply_patrol": "_apply_patrol_spec",
        "apply_detour": "_apply_detour_spec",
    }
    for name, function in geometry_bindings.items():
        assert PASSES[name].run is getattr(geometry_rules, function), name
    assert all("requirement" not in pass_.reads for pass_ in PASSES.values())
    assert "spec.raw" not in SEED_FIELDS
    assert all("spec.raw" not in pass_.reads for pass_ in PASSES.values())
    assert validate_pipeline(PASSES, SEED_FIELDS) == []


def _geometry_air_pair() -> Laydown:
    return Laydown(
        platforms=[
            P(
                name="red_fighter", side="red", role="fighter", domain="air",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                       W(lat=30.0, lon=120.5, alt_m=8000)],
            ),
            P(
                name="blue_fighter", side="blue", role="fighter", domain="air",
                route=[W(lat=30.0, lon=121.0, alt_m=8000, speed_kts=420),
                       W(lat=30.0, lon=121.5, alt_m=8000)],
            ),
        ]
    )


def test_geometry_position_spec_rules_ignore_raw_and_match_legacy():
    """区域补位与绝对坐标落位均只读 PositionFact.value。"""
    region = Laydown(platforms=[
        P(name="red_sat", side="red", role="satellite", domain="space"),
        P(name="blue_radar", side="blue", role="radar_site", domain="surface"),
    ])
    actual = _assert_geometry_spec_matches_legacy(
        "红方 1 颗侦察卫星在 34 度北 119 度东上空，蓝方 1 个雷达站在同处",
        region,
        geometry_rules._fill_missing_positions,
        geometry_rules._fill_missing_positions_spec,
    )
    assert (actual.platforms[1].route[0].lat, actual.platforms[1].route[0].lon) == (34.0, 119.0)

    requirement = (
        "红方 1 架战斗机在 30 度南 120 度西部署，"
        "蓝方 1 架战斗机在 34 度北 119 度东巡逻"
    )
    actual = _assert_geometry_spec_matches_legacy(
        requirement,
        _geometry_air_pair(),
        geometry_rules._apply_declared_positions,
        geometry_rules._apply_declared_positions_spec,
    )
    assert (actual.platforms[0].route[0].lat, actual.platforms[0].route[0].lon) == (-30.0, -120.0)
    assert (actual.platforms[1].route[0].lat, actual.platforms[1].route[0].lon) == (34.0, 119.0)


def test_geometry_prune_heading_spec_keeps_side_scope_and_ignores_raw():
    requirement = "红方 1 架战斗机朝北飞行，蓝方 1 架战斗机巡逻"
    base = _geometry_air_pair()
    base.platforms[0].heading_deg = 0.0
    base.platforms[1].heading_deg = 180.0
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._prune_heading, geometry_rules._prune_heading_spec
    )
    assert actual.platforms[0].heading_deg == 0.0
    assert actual.platforms[1].heading_deg is None


@pytest.mark.parametrize(
    "requirement,separated",
    [
        ("红蓝战斗机在同一空域对抗", True),
        ("蓝方 1 架战斗机从 100 公里外接近红方", False),
    ],
    ids=["default-gap", "explicit-gap"],
)
def test_separate_coincident_spec_ignores_raw_and_matches_legacy(requirement, separated):
    base = _geometry_air_pair()
    base.platforms[1].route = [W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)]
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._separate_coincident, geometry_rules._separate_coincident_spec
    )
    assert bool(actual.auto_notes) is separated


@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_requirement_geometry_spec_keeps_distance_bearing_and_ignores_raw(relative):
    requirement = "蓝方 1 架战斗机在正东 100 公里外接近红方"
    base = _geometry_air_pair()
    if relative:
        base.platforms[1].relative = RelativePlacement(
            anchor="red_fighter", bearing_deg=270.0, distance_km=10.0
        )
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._apply_requirement_geometry,
        geometry_rules._apply_requirement_geometry_spec,
    )
    points = _instance_points(actual, resolve_routes(actual))
    assert abs(_point_distance(points[0][2], points[0][3], points[1][2], points[1][3]) - 100.0) < 1.0
    assert abs(_point_bearing(points[0][2], points[0][3], points[1][2], points[1][3]) - 90.0) < 2.0


def test_avoid_formation_overlap_spec_uses_structured_gap_and_ignores_raw():
    base = Laydown(platforms=[
        P(name="red_tank", side="red", role="tank", domain="ground", count=8,
          spacing_km=5.0, route=[W(lat=30.0, lon=120.0)]),
        P(name="blue_tank", side="blue", role="tank", domain="ground",
          route=[W(lat=30.0, lon=120.0)]),
    ])
    actual = _assert_geometry_spec_matches_legacy(
        "红方 8 辆坦克，蓝方 1 辆坦克在正东 3 公里外",
        base, geometry_rules._avoid_formation_overlap, geometry_rules._avoid_formation_overlap_spec,
    )
    points = _instance_points(actual, resolve_routes(actual))
    closest = min(
        _point_distance(first[2], first[3], second[2], second[3])
        for first in points for second in points if first[0] != second[0]
    )
    assert closest >= 1.99
    assert any("整体外推" in note for note in actual.auto_notes)


def test_engagement_geometry_spec_uses_equipment_motion_and_ignores_raw():
    base = _geometry_air_pair()
    base.platforms[0].equipment = ["radar", "aam"]
    base.platforms[0].weapon_range_km = 50.0
    actual = _assert_geometry_spec_matches_legacy(
        "红方 1 架战斗机攻击蓝方 1 架战斗机",
        base, geometry_rules._apply_engagement_geometry, geometry_rules._apply_engagement_geometry_spec,
    )
    points = _instance_points(actual, resolve_routes(actual))
    assert abs(_point_distance(points[0][2], points[0][3], points[1][2], points[1][3]) - 30.0) < 1.0
    assert any("按相向设定航向" in note for note in actual.auto_notes)


def test_ordinal_relative_spec_keeps_decimal_text_and_ignores_raw():
    base = Laydown(platforms=[
        P(name="red_awacs", side="red", role="awacs", domain="air",
          route=[W(lat=30.0, lon=120.0, alt_m=9000, speed_kts=350)]),
        P(name="red_fighter", side="red", role="fighter", domain="air",
          route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                 W(lat=30.0, lon=120.5, alt_m=8000)]),
    ])
    actual = _assert_geometry_spec_matches_legacy(
        "红方 1 架预警机和 1 架战斗机，前者在后方 100.0 公里警戒",
        base, geometry_rules._apply_ordinal_relative, geometry_rules._apply_ordinal_relative_spec,
    )
    assert actual.platforms[0].relative.anchor == "red_fighter"
    assert actual.platforms[0].relative.distance_km == 100.0
    assert any("100.0 km" in note for note in actual.auto_notes)


@pytest.mark.parametrize(
    "phrase", ["迎面接近", "追击", "背向"], ids=["head-on", "pursuit", "diverge"]
)
def test_normalize_headings_spec_maps_all_motion_kinds_and_ignores_raw(phrase):
    actual = _assert_geometry_spec_matches_legacy(
        f"红方战斗机与蓝方战斗机{phrase}",
        _geometry_air_pair(), geometry_rules._normalize_headings, geometry_rules._normalize_headings_spec,
    )
    red = _point_bearing(actual.platforms[0].route[0].lat, actual.platforms[0].route[0].lon,
                         actual.platforms[0].route[1].lat, actual.platforms[0].route[1].lon)
    blue = _point_bearing(actual.platforms[1].route[0].lat, actual.platforms[1].route[0].lon,
                          actual.platforms[1].route[1].lat, actual.platforms[1].route[1].lon)
    expected = {"迎面接近": 180.0, "追击": 0.0, "背向": 180.0}[phrase]
    assert abs(abs(red - blue) - expected) < 2.0


def test_formation_spacing_spec_keeps_side_scope_and_ignores_raw():
    base = _geometry_air_pair()
    base.platforms[0].count = 4
    base.platforms[0].spacing_km = 1.0
    base.platforms[1].count = 2
    base.platforms[1].spacing_km = 2.0
    actual = _assert_geometry_spec_matches_legacy(
        "红方 4 架战斗机编队飞行，间距 5 公里，蓝方 2 架战斗机编队飞行",
        base, geometry_rules._apply_formation_spacing, geometry_rules._apply_formation_spacing_spec,
    )
    assert [item.spacing_km for item in actual.platforms] == [5.0, 2.0]


@pytest.mark.parametrize(
    "turn",
    ["转向正北", "右转 30 度", "左转 30 度", "掉头", "向东飞行，120 秒后转向正北撤离"],
    ids=["absolute", "right", "left", "u-turn", "delayed"],
)
def test_turns_spec_keeps_all_action_kinds_and_ignores_raw(turn):
    base = Laydown(platforms=[P(
        name="red_fighter", side="red", role="fighter", domain="air",
        route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
               W(lat=30.0, lon=120.5, alt_m=8000)],
    )])
    actual = _assert_geometry_spec_matches_legacy(
        f"红方战斗机{turn}", base, geometry_rules._apply_turns, geometry_rules._apply_turns_spec
    )
    assert len(actual.platforms[0].route) == (3 if "120 秒" in turn else 2)


@pytest.mark.parametrize("suppress", [False, True], ids=["patrol", "timed-turn"])
def test_patrol_spec_keeps_loop_and_turn_suppression_and_ignores_raw(suppress):
    base = Laydown(duration_sec=300.0, platforms=[P(
        name="red_fighter", side="red", role="fighter", domain="air",
        route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
               W(lat=30.0, lon=120.5, alt_m=8000)],
    )])
    requirement = "红方战斗机巡逻" + ("，120 秒后转向正北" if suppress else "")
    if suppress:
        geometry_rules._apply_turns(base, requirement)
        # 对齐 Pipeline：转向已经执行后，巡逻 Spec 必须保持三段航路。
        expected = base.model_copy(deep=True)
        geometry_rules._apply_patrol(expected, requirement)
        actual = base.model_copy(deep=True)
        geometry_rules._apply_patrol_spec(actual, _GuardedSpec(_spec(requirement)))
        assert actual.model_dump() == expected.model_dump()
    else:
        actual = _assert_geometry_spec_matches_legacy(
            requirement, base, geometry_rules._apply_patrol, geometry_rules._apply_patrol_spec
        )
    assert len(actual.platforms[0].route) == (3 if suppress else 5)


@pytest.mark.parametrize(
    "requirement,length",
    [("红方战斗机绕过蓝方雷达站 50 公里接近", 4),
     ("红方战斗机绕开蓝方雷达站接近", 4),
     ("红方战斗机巡逻，绕过蓝方雷达站 50 公里", 2)],
    ids=["clearance", "default", "patrol-mutual-exclusion"],
)
def test_detour_spec_keeps_clearance_and_mutual_exclusion_and_ignores_raw(requirement, length):
    base = Laydown(platforms=[
        P(name="red_fighter", side="red", role="fighter", domain="air",
          route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                 W(lat=30.0, lon=121.0, alt_m=8000)]),
        P(name="blue_radar", side="blue", role="radar_site", domain="surface",
          route=[W(lat=30.2, lon=120.5)]),
    ])
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._apply_detour, geometry_rules._apply_detour_spec
    )
    assert len(actual.platforms[0].route) == length


def test_parse_geometry_spec_helpers_ignore_raw_and_match_legacy():
    """解析预处理的相对授权、锚点环和声明补全统一改读同一 Spec。"""
    requirement = (
        "红方 1 架战斗机在 30 度北 120 度东部署，"
        "蓝方 1 架战斗机在东北 100 公里处警戒"
    )
    base = _geometry_air_pair()
    base.platforms[0].relative = RelativePlacement(
        anchor="blue_fighter", bearing_deg=90.0, distance_km=100.0
    )
    base.platforms[1].relative = RelativePlacement(
        anchor="red_fighter", bearing_deg=45.0, distance_km=100.0
    )
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, parse_module._drop_unrequested_relative,
        parse_module._drop_unrequested_relative_spec,
    )
    assert actual.platforms[0].relative is None
    assert actual.platforms[1].relative is not None

    requirement = "红方战斗机在 34 度北 119 度东，蓝方战斗机在正东 280 公里外"
    base = _geometry_air_pair()
    base.platforms[0].relative = RelativePlacement(
        anchor="blue_fighter", bearing_deg=90.0, distance_km=280.0
    )
    base.platforms[1].relative = RelativePlacement(
        anchor="red_fighter", bearing_deg=270.0, distance_km=280.0
    )
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._break_anchor_cycles,
        geometry_rules._break_anchor_cycles_spec,
    )
    assert actual.platforms[0].relative is None
    assert (actual.platforms[0].route[0].lat, actual.platforms[0].route[0].lon) == (34.0, 119.0)


def test_complete_declared_units_spec_ignores_raw_and_matches_legacy():
    requirement = (
        "红方 2 架歼-20 和 2 架歼-16 在 34 度北 119.6 度东空域巡逻，"
        "蓝方 2 架 F-35A 从 40 公里外接近，仿真 240 秒"
    )
    base = Laydown(platforms=[
        P(name="red_fighter", side="red", role="fighter", count=4,
          route=[W(lat=34.0, lon=119.6)]),
        P(name="blue_fighter", side="blue", role="fighter", model="f35a", count=2,
          route=[W(lat=34.0, lon=120.2)]),
    ])
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._complete_declared_units,
        geometry_rules._complete_declared_units_spec,
    )
    assert sorted((item.model, item.count) for item in actual.platforms if item.side == "red") == [
        ("j16", 2), ("j20", 2)
    ]


def test_geometry_extraction_exposes_structured_turn_and_relation_values():
    spec = _spec(
        "红方 1 架预警机和 1 架战斗机，前者在后方 100 公里警戒，"
        "右转 30 度，120 秒后掉头"
    )
    ordinal = next(fact for fact in spec.relations if fact.relation == "ordinal")
    assert ordinal.value["anchor_role"] == "fighter"
    assert ordinal.value["distance_km"] == 100.0
    relative_turn = next(
        fact for fact in spec.motion
        if fact.kind == "turn" and fact.value.get("kind") == "relative"
    )
    assert relative_turn.value["delta_deg"] == 30.0
    assert relative_turn.value["turn_side"] == "right"
    uturn = next(
        fact for fact in spec.motion
        if fact.kind == "turn" and fact.value.get("kind") == "uturn"
    )
    assert uturn.value["delta_deg"] == 180.0
    assert uturn.value["delay_sec"] == 120.0


def test_complete_declared_units_spec_uses_structured_fallback_coordinate():
    requirement = "红方 1 架战斗机在 34 度北 119 度东部署"
    base = Laydown(platforms=[P(
        name="blue_fighter", side="blue", role="fighter", domain="air",
        route=[W(lat=30.0, lon=122.0)],
    )])
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, geometry_rules._complete_declared_units,
        geometry_rules._complete_declared_units_spec,
    )
    red = next(item for item in actual.platforms if item.side == "red")
    assert red.route and abs(red.route[0].lat - 34.0) < 0.1


def test_equipment_models_spec_keeps_model_priority_and_ignores_raw():
    requirement = "红方 1 架歼-20 在 18000 米高度以 1300 节巡逻"
    spec = _spec(requirement).model_copy(update={"raw": "红方 1 架无人机巡逻"})
    base = P(
        name="red_j20",
        side="red",
        role="uav",
        model="j20",
        domain="ground",
        equipment=["eoir"],
        route=[W(lat=30.0, lon=120.0, alt_m=20000.0, speed_kts=1500.0)],
    )
    legacy = Laydown(platforms=[base.model_copy(deep=True)])
    actual = Laydown(platforms=[base.model_copy(deep=True)])

    build._apply_models(legacy, requirement)
    _apply_models_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    platform = actual.platforms[0]
    assert (platform.model, platform.role, platform.domain) == ("j20", "fighter", "air")
    assert "esm" in platform.equipment
    assert platform.route[0].alt_m == 18000.0
    assert platform.route[0].speed_kts == 1300.0
    assert any("role 由 uav 纠正为 fighter" in note for note in actual.auto_notes)


def test_equipment_prune_spec_keeps_domain_and_request_constraints_and_ignores_raw():
    requirement = "红方 1 架战斗机携带空空导弹巡逻"
    spec = _spec(requirement).model_copy(update={"raw": "红方战斗机携带反辐射导弹"})
    platforms = [
        P(
            name="red_fighter",
            side="red",
            role="fighter",
            domain="air",
            equipment=["radar", "aam", "jammer"],
        ),
        P(
            name="red_air_sam",
            side="red",
            role="sam_site",
            domain="air",
            equipment=["radar", "sam"],
        ),
        P(
            name="red_ground_sam",
            side="red",
            role="sam_site",
            domain="ground",
            equipment=["radar", "sam"],
        ),
        P(
            name="red_sub",
            side="red",
            role="submarine",
            domain="subsurface",
            equipment=["radar", "aam", "jammer", "comm"],
        ),
        P(
            name="red_sat",
            side="red",
            role="satellite",
            domain="space",
            equipment=["radar"],
            commander=True,
        ),
    ]
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._prune_equipment(legacy, requirement)
    _prune_equipment_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].equipment == ["radar", "aam"]
    assert actual.platforms[1].equipment == ["radar"]
    assert actual.platforms[2].equipment == ["radar", "sam"]
    assert actual.platforms[3].equipment == ["comm"]
    assert actual.platforms[4].equipment == []
    assert actual.platforms[4].commander is False
    assert any("空中平台不挂地空导弹" in note for note in actual.auto_notes)
    assert any("潜艇不挂雷达" in note for note in actual.auto_notes)


@pytest.mark.parametrize(
    "ground_phrase",
    ["对地攻击装甲目标", "攻击地面目标", "攻击装甲目标", "攻击并压制地面"],
)
def test_equipment_fire_spec_keeps_side_role_priority_and_ignores_raw(ground_phrase):
    requirement = (
        "蓝方 1 架战斗机攻击红方，红方 1 架战斗机反击；"
        f"红方 1 架武装直升机{ground_phrase}；红方 1 辆火箭炮实施打击"
    )
    spec = _spec(requirement).model_copy(update={"raw": "红方战斗机只负责侦察"})
    platforms = [
        P(name="red_fighter", side="red", role="fighter", domain="air"),
        P(name="blue_fighter", side="blue", role="fighter", domain="air"),
        P(name="red_heli", side="red", role="helicopter", domain="air"),
        P(name="red_mlrs", side="red", role="mlrs", domain="ground"),
    ]
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._apply_fire_equipment(legacy, requirement)
    _apply_fire_equipment_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert [item.equipment for item in actual.platforms] == [
        ["aam"], ["aam"], ["atgm"], ["rocket"]
    ]
    assert any("按角色/域补齐 rocket" in note for note in actual.auto_notes)
    assert any("是直升机且需求要求对地攻击，补齐 atgm" in note for note in actual.auto_notes)


def test_equipment_fire_spec_attributes_each_attacking_side_and_ignores_raw():
    requirement = "蓝方 1 架战斗机攻击红方，红方 1 架战斗机反击"
    spec = _spec(requirement).model_copy(update={"raw": "红方战斗机巡逻"})
    base = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", domain="air"),
            P(name="blue_fighter", side="blue", role="fighter", domain="air"),
        ]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_fire_equipment(legacy, requirement)
    _apply_fire_equipment_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert [item.equipment for item in actual.platforms] == [["aam"], ["aam"]]


def test_equipment_fire_and_negations_spec_keep_legacy_notes_and_ignore_raw():
    requirement = "红方 1 架战斗机只负责侦察、不携带导弹"
    spec = _spec(requirement).model_copy(update={"raw": "红方战斗机携带空空导弹"})
    base = Laydown(
        platforms=[P(name="red_fighter", side="red", role="fighter", domain="air")]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_fire_equipment(legacy, requirement)
    build._apply_negations(legacy, requirement)
    _apply_fire_equipment_spec(actual, spec)
    _apply_negations_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].equipment == []
    assert actual.auto_notes == [
        "red_fighter 需求要求火力，按角色/域补齐 aam",
        "red_fighter 需求写明不携带 aam，已从装备中移除",
    ]


def test_equipment_fire_spec_keeps_negated_fire_phrase_behavior_and_ignores_raw():
    requirement = "红方 1 架战斗机不参与打击"
    spec = _spec(requirement).model_copy(update={"raw": "红方战斗机巡逻"})
    base = Laydown(
        platforms=[P(name="red_fighter", side="red", role="fighter", domain="air")]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_fire_equipment(legacy, requirement)
    _apply_fire_equipment_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].equipment == ["aam"]


def test_equipment_fire_spec_does_not_treat_spaa_as_fire_order():
    requirement = "红方 1 辆自行高炮和 1 架战斗机部署，仿真 120 秒"
    spec = _spec(requirement).model_copy(update={"raw": "红蓝双方开火"})
    base = Laydown(
        platforms=[
            P(name="red_spaa", side="red", role="spaa", domain="ground", equipment=["spaa"]),
            P(name="red_fighter", side="red", role="fighter", domain="air"),
        ]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_fire_equipment(legacy, requirement)
    _apply_fire_equipment_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].equipment == ["spaa"]
    assert actual.platforms[1].equipment == []


def test_equipment_negations_spec_keeps_side_scope_and_only_limit_and_ignores_raw():
    requirement = (
        "红方 2 架战斗机只携带空空导弹、不携带雷达；"
        "蓝方 1 架战斗机携带空空导弹和雷达"
    )
    spec = _spec(requirement).model_copy(update={"raw": "蓝方只携带空空导弹"})
    platforms = [
        P(
            name="red_fighter",
            side="red",
            role="fighter",
            equipment=["radar", "comm", "aam", "sam"],
        ),
        P(
            name="blue_fighter",
            side="blue",
            role="fighter",
            equipment=["radar", "comm", "aam", "sam"],
        ),
    ]
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._apply_negations(legacy, requirement)
    _apply_negations_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].equipment == ["comm", "aam"]
    assert actual.platforms[1].equipment == ["radar", "comm", "aam", "sam"]
    assert any("需求写明不携带 radar" in note for note in actual.auto_notes)
    assert any("需求限定只携带 aam" in note for note in actual.auto_notes)


def test_equipment_weapon_params_spec_keeps_quantity_range_reload_and_ignores_raw():
    requirement = (
        "红方 1 架战斗机携带 4 枚导弹，射程 80 公里；"
        "蓝方 1 架战斗机携带 2 枚导弹"
    )
    spec = _spec(requirement).model_copy(update={"raw": "红蓝双方各携带 9 枚导弹，射程 300 公里"})
    platforms = [
        P(
            name="red_fighter",
            side="red",
            role="fighter",
            equipment=["radar", "aam"],
            magazine_depth=1,
            reload_increment=1,
            route=[W(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
        ),
        P(
            name="blue_fighter",
            side="blue",
            role="fighter",
            equipment=["radar", "aam"],
            route=[W(lat=30.5, lon=120.5, alt_m=8000.0, speed_kts=420.0)],
        ),
    ]
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._apply_weapon_params(legacy, requirement)
    _apply_weapon_params_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert [item.weapon_quantity for item in actual.platforms] == [4, 2]
    assert [item.weapon_range_km for item in actual.platforms] == [80.0, 80.0]
    red = actual.platforms[0]
    assert (red.magazine_depth, red.reload_increment) == (1, 1)
    text = render(actual)["main.txt"]
    assert "reload_inventory 3" in text
    assert "reload_increment 1" in text
    assert "reload_time 15 sec" in text
    assert "MAX_RANGE = 80000" in text


def test_equipment_indirect_range_spec_uses_declared_range_and_ignores_raw():
    requirement = (
        "红方 1 辆火箭炮在 34 度北 119 度东，"
        "蓝方 1 个指挥所在 25 公里外，射程 30 公里，仿真 300 秒"
    )
    spec = _spec(requirement).model_copy(update={"raw": "射程 300 公里"})
    platforms = [
        P(
            name="red_mlrs",
            side="red",
            role="mlrs",
            domain="ground",
            equipment=["rocket"],
            route=[W(lat=34.0, lon=119.0)],
        ),
        P(
            name="blue_cp",
            side="blue",
            role="command_post",
            domain="ground",
            route=[W(lat=34.0, lon=119.25)],
        ),
    ]
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._apply_indirect_range(legacy, 30.0)
    _apply_indirect_range_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].weapon_range_km == 30.0
    assert actual.auto_notes == ["red_mlrs 火箭炮射程按需求设为 30 km"]


def test_equipment_indirect_range_spec_infers_table_and_ignores_raw():
    requirement = (
        "红方 1 辆自行火炮在 34 度北 119 度东，"
        "蓝方 1 个指挥所在 25 公里外，仿真 300 秒"
    )
    spec = _spec(requirement).model_copy(update={"raw": "射程 300 公里"})
    platforms = [
        P(
            name="red_spg",
            side="red",
            role="spg",
            domain="ground",
            equipment=["artillery"],
            route=[W(lat=34.0, lon=119.0)],
        ),
        P(
            name="blue_cp",
            side="blue",
            role="command_post",
            domain="ground",
            route=[W(lat=34.0, lon=119.25)],
        ),
    ]
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._apply_indirect_range(legacy, None)
    _apply_indirect_range_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    nearest = _point_distance(34.0, 119.0, 34.0, 119.25)
    assert actual.platforms[0].weapon_range_km == artillery_table(nearest).max_km
    assert any("未写射程，按最近敌方" in note for note in actual.auto_notes)


def test_equipment_declared_roles_spec_upgrades_from_units_and_ignores_raw():
    requirement = "红方 1 颗侦察卫星在 30 度北 120 度东上空运行"
    spec = _spec(requirement).model_copy(update={"raw": "红方 1 架战斗机巡逻"})
    base = P(name="red_sat", side="red", role="satellite", domain="space")
    legacy = Laydown(platforms=[base.model_copy(deep=True)])
    actual = Laydown(platforms=[base.model_copy(deep=True)])

    build._upgrade_declared_roles(legacy, requirement)
    _upgrade_declared_roles_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert actual.platforms[0].role == "recon_satellite"
    assert actual.auto_notes == [
        "red_sat 需求点名侦察卫星，角色由 卫星 升级"
    ]


def test_quantities_spec_helpers_ignore_raw():
    requirement = (
        "红方 2 架歼-20和 1 架预警机，携载 4 枚导弹，射程 100 公里；"
        "蓝方 1 架战斗机携载 2 枚导弹"
    )
    spec = _spec(requirement)
    changed_raw = spec.model_copy(update={"raw": "完全无关且不能用于数量判断的文本"})
    assert _declared_role_counts_from_spec(changed_raw) == {
        ("red", "fighter"): 2,
        ("red", "awacs"): 1,
        ("blue", "fighter"): 1,
    }
    assert _declared_units_from_spec(changed_raw) == [
        ("red", "fighter", "j20", 2),
        ("red", "awacs", None, 1),
        ("blue", "fighter", None, 1),
    ]
    assert _missile_quantity_from_spec(changed_raw) == 4
    assert _side_quantities_from_spec(changed_raw) == {"red": 4, "blue": 2}
    assert _weapon_range_from_spec(changed_raw) == 100.0
    assert _platform_count_hint_from_spec(changed_raw) == 4


@pytest.mark.parametrize(
    "requirement",
    [
        "红方 1 艘航母在 28 度北 125 度东航行，搭载 4 架舰载机，仿真 300 秒",
        "红方 1 架长机、1 架预警机和 1 架干扰机协同，蓝方 1 架战斗机进入，仿真 120 秒",
        "红方 2 个坦克连，每连 3 辆坦克，34 度北 119 度东，仿真 300 秒",
    ],
)
def test_quantities_spec_count_hint_matches_legacy(requirement):
    assert _platform_count_hint_from_spec(_spec(requirement)) == _platform_count_hint(requirement)


def test_quantities_spec_counts_and_organization_do_not_read_raw():
    requirement = "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，仿真 300 秒"
    spec = _spec(requirement).model_copy(update={"raw": "红方 99 辆坦克"})
    plans = _organization_plans_from_spec(spec)
    assert len(plans) == 1
    assert plans[0].total == 9
    assert _declared_role_counts_from_spec(spec) == {("red", "tank"): 9}
    assert _platform_count_hint_from_spec(spec) == 0
    laydown = Laydown(
        platforms=[P(name="red_tank", side="red", role="tank", count=3)]
    )
    _apply_declared_counts_spec(laydown, spec)
    assert laydown.platforms[0].count == 9


def test_quantities_spec_commander_marks_only_named_role():
    requirement = "红方 2 架战斗机和 1 架预警机巡逻，其中一架预警机负责指挥"
    spec = _spec(requirement).model_copy(update={"raw": "没有指挥信息"})
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2),
            P(name="red_awacs", side="red", role="awacs"),
        ]
    )
    _apply_commander_hint_spec(laydown, spec)
    assert [platform.commander for platform in laydown.platforms] == [False, True]
    assert laydown.auto_notes == ["red_awacs 需求写明负责指挥，标为指挥节点"]


def test_quantities_spec_declared_side_and_pass_execution_ignore_raw():
    requirement = (
        "红方 4 架战斗机分 2 批进入，每批间隔 40 秒，"
        "另派 1 艘护卫舰在 30 度北 122 度东海域"
    )
    spec = _spec(requirement).model_copy(update={"raw": "蓝方 1 艘护卫舰"})
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=4),
            P(name="blue_frigate", side="blue", role="frigate"),
        ]
    )
    entry = run_pass(laydown, spec, PASSES["apply_declared_sides"])
    assert entry.name == "apply_declared_sides"
    assert laydown.platforms[1].name == "red_frigate"
    assert laydown.platforms[1].side == "red"
    _apply_declared_counts_spec(laydown, spec)
    assert laydown.platforms[0].count == 4
    log = run_pipeline(laydown, spec)
    assert tuple(entry.name for entry in log.entries) == EXPECTED_PIPELINE


def test_normalize_is_idempotent():
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=2,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                route=[W(lat=31.0, lon=121.0, alt_m=8000, speed_kts=400)],
            ),
        ]
    )
    requirement = "红方 2 架战斗机在 30 度北 120 度东，蓝方 1 架战斗机在东 100 公里"
    spec = _spec(requirement)

    build._normalize(laydown, spec)
    first = laydown.model_dump()
    build._normalize(laydown, spec)

    assert laydown.model_dump() == first


def test_pipeline_has_no_raw_adapter_or_default_raw_reads():
    assert pipeline_module._pass.__kwdefaults__["reads"] == ()
    assert "spec.tactics" in SEED_FIELDS
    for name in ("_tactic_side", "_apply_tactics", "_raw_adapter", "_run_tactics"):
        assert not hasattr(pipeline_module, name)


@pytest.mark.parametrize(
    "requirement,red_roles,blue_roles,red_low,blue_low,notes",
    [
        (
            "红方 2 架战斗机巡逻，由僚机掩护并反击；蓝方 2 架战斗机接近",
            ["leader", "wingman"], [], None, None,
            ["red_fighter 双机槽位归一化为 leader/wingman"],
        ),
        (
            "红方 2 架战斗机巡逻；蓝方 2 架战斗机低空突防接近，"
            "进入射程后攻击红方长机，红方发现目标后实施反击，仿真 240 秒",
            ["leader", "wingman"], [], None, "low",
            [
                "red_fighter 双机槽位归一化为 leader/wingman",
                "blue_fighter 低空突防按低空剖面近似（无 DTED）",
            ],
        ),
        (
            "红方 2 架战斗机长僚协同，蓝方 2 架战斗机接近",
            [], [], None, None, [],
        ),
        (
            "红方 2 架战斗机巡逻；蓝方 2 架战斗机低空突防接近",
            [], [], None, "low",
            ["blue_fighter 低空突防按低空剖面近似（无 DTED）"],
        ),
        (
            "红方 2 架战斗机低空突防，高度为 3000 米",
            [], [], None, None, [],
        ),
        (
            "红方 2 架战斗机巡逻；蓝方 2 架战斗机低空突防接近并攻击红方长机，"
            "红方发现目标后由僚机掩护并反击，仿真 240 秒",
            ["leader", "wingman"], [], None, "low",
            [
                "red_fighter 双机槽位归一化为 leader/wingman",
                "blue_fighter 低空突防按低空剖面近似（无 DTED）",
            ],
        ),
        (
            "红方 2 架战斗机低空突防；蓝方 2 架战斗机由僚机掩护",
            [], ["leader", "wingman"], "low", None,
            [
                "blue_fighter 双机槽位归一化为 leader/wingman",
                "red_fighter 低空突防按低空剖面近似（无 DTED）",
            ],
        ),
    ],
    ids=[
        "leader-wingman", "leader-only", "macro-alias-not-literal-slot", "low-altitude",
        "explicit-altitude", "dual-side", "dual-side-reversed",
    ],
)
def test_tactics_spec_ignores_raw_and_matches_legacy(
    requirement, red_roles, blue_roles, red_low, blue_low, notes
):
    base = Laydown(platforms=[
        P(name="red_fighter", side="red", domain="air", count=2),
        P(name="blue_fighter", side="blue", domain="air", count=2),
    ])
    actual = _assert_geometry_spec_matches_legacy(
        requirement, base, tactics_rules._apply_tactics, tactics_rules._apply_tactics_spec
    )

    red, blue = actual.platforms
    assert red.member_roles == red_roles
    assert blue.member_roles == blue_roles
    assert red.altitude_profile == red_low
    assert blue.altitude_profile == blue_low
    assert actual.auto_notes == notes

    changed_raw = _spec(requirement).model_copy(
        update={"raw": "红方 99 架无人机在 8000 米高度僚机掩护低空突防"}
    )
    raw_independent = base.model_copy(deep=True)
    tactics_rules._apply_tactics_spec(raw_independent, changed_raw)
    assert raw_independent.model_dump() == actual.model_dump()


def test_apply_tactics_slots_and_low_profile_are_idempotent():
    """Stage 1 只补长僚槽位与低空剖面，第二次归一化不得重复变化。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_fighter", side="red", count=2),
            PlatformSpec(name="blue_fighter", side="blue", count=2),
        ]
    )
    requirement = (
        "红方 2 架战斗机巡逻；蓝方 2 架战斗机低空突防接近并攻击红方长机，"
        "红方发现目标后由僚机掩护并反击，仿真 240 秒"
    )
    build._normalize(laydown, _spec(requirement))
    assert laydown.platforms[0].member_roles == ["leader", "wingman"]
    assert laydown.platforms[1].altitude_profile == "low"
    first = laydown.model_dump()
    build._normalize(laydown, _spec(requirement))
    assert laydown.model_dump() == first


def test_render_member_roles_emit_leader_wingman_chain():
    """长僚槽位必须落到实例级指挥链，不能只留在 IR。"""
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=2,
                member_roles=["leader", "wingman"],
                equipment=["radar", "aam", "comm"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )
    text = render(laydown)["main.txt"]
    assert "   commander SELF" in text
    assert "   commander red_fighter_1" in text
    assert "   command_chain ARMY SELF" in text
    assert "   command_chain ARMY red_fighter_1" in text


def test_render_member_roles_follow_declared_leader_order():
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                count=2,
                member_roles=["wingman", "leader"],
                equipment=["radar", "aam", "comm"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )
    text = render(laydown)["main.txt"]
    assert "   commander red_fighter_2" in text
    assert "   command_chain ARMY red_fighter_2" in text


def test_write_decisions_json(tmp_path):
    laydown = Laydown(
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ]
    )
    build._normalize(laydown, _spec("红方 1 架战斗机巡逻"))

    build._write_decisions(tmp_path, laydown)
    payload = json.loads((tmp_path / "decisions.json").read_text(encoding="utf-8"))

    assert payload["version"] == 1
    assert [entry["name"] for entry in payload["passes"][: len(PIPELINE)]] == list(PIPELINE)


def test_apply_formation_spacing_from_requirement():
    """需求写“间距 5 公里”时要落到 spacing_km，不能只靠模型填。"""
    laydown = Laydown(
        scenario="编队间距",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(name="red_fighter", side="red", count=4, spacing_km=10.0),
            PlatformSpec(name="blue_fighter", side="blue", count=2, spacing_km=10.0),
        ],
    )
    build._apply_formation_spacing(laydown, "红方 4 架战斗机编队飞行，间距 5 公里，蓝方 2 架战斗机接近")
    assert laydown.platforms[0].spacing_km == 5.0
    # 间距只约束它前面点名的那一方
    assert laydown.platforms[1].spacing_km == 10.0


def test_heading_is_rendered_and_checked():
    """水面静止平台的朝北要落成 heading 命令，并能按需求原文验收。"""
    requirement = "红方 1 艘驱逐舰在 30 度北 120 度东海域朝北警戒，仿真 60 秒"
    laydown = Laydown(
        scenario="朝向",
        duration_sec=60.0,
        platforms=[
            P(
                name="red_destroyer",
                side="red",
                domain="surface",
                role="destroyer",
                heading_deg=0.0,
                route=[W(lat=30.0, lon=120.0, alt_m=0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "heading 0 deg" in text
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求朝向"]["ok"] is True

    # 朝向写反时要判失败，不能因为“有 heading 字段”就默认通过
    laydown.platforms[0].heading_deg = 90.0
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求朝向"]["ok"] is False


def test_heading_check_prefers_actual_route_for_moving_platform():
    """有航路时以首段为准，不能拿 heading_deg 掩盖“写着朝北、实际朝东”。"""
    requirement = "红方 1 架战斗机朝北巡逻，仿真 60 秒"
    laydown = Laydown(
        duration_sec=60.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                heading_deg=0.0,
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=120.2, alt_m=8000),
                ],
            )
        ],
    )
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求朝向"]["ok"] is False

    # 把首段改成正北后，同一个 heading_deg 才能通过
    laydown.platforms[0].route = [
        W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
        W(lat=30.2, lon=120.0, alt_m=8000),
    ]
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求朝向"]["ok"] is True


def test_heading_only_kept_for_named_side():
    """需求只让红方朝北时，模型给蓝方补的 heading 要清掉。"""
    laydown = Laydown(
        platforms=[
            P(name="red_ship", side="red", domain="surface", heading_deg=0.0),
            P(name="blue_ship", side="blue", domain="surface", heading_deg=0.0),
        ]
    )
    build._prune_heading(laydown, "红方驱逐舰朝北警戒，蓝方护卫舰在 80 公里外")
    assert laydown.platforms[0].heading_deg == 0.0
    assert laydown.platforms[1].heading_deg is None
    assert any("清空 heading_deg" in note for note in laydown.auto_notes)


def test_explicit_heading_rewrites_first_leg():
    """需求写明的朝向要同时改航路首段，否则 heading 命令会被航路覆盖。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                heading_deg=0.0,
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420),
                    W(lat=30.0, lon=120.2, alt_m=8000),
                ],
            )
        ]
    )
    build._apply_explicit_heading(laydown)
    route = laydown.platforms[0].route
    heading = _point_bearing(
        route[0].lat, route[0].lon, route[1].lat, route[1].lon
    )
    assert abs(heading) < 2.0 or abs(heading - 360.0) < 2.0
    assert any("重设航路首段" in note for note in laydown.auto_notes)


def test_explicit_heading_spec_overrides_model_and_survives_patrol():
    requirement = (
        "红方 2 架战斗机分 2 批进入，每批间隔 1 分钟，"
        "在 30 度北 120 度东空域朝北巡逻，"
        "蓝方 1 架预警机在东北方向 100 公里处警戒，仿真 3 分钟"
    )
    spec = _spec(requirement).model_copy(update={"raw": "红方战斗机朝南飞行"})
    laydown = Laydown(
        duration_sec=180.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                heading_deg=45.0,
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=300),
                    W(lat=30.1, lon=120.1, alt_m=8000),
                ],
            ),
            P(
                name="blue_awacs",
                side="blue",
                role="awacs",
                heading_deg=0.0,
                route=[W(lat=30.5, lon=120.5, alt_m=10000, speed_kts=350)],
            ),
        ],
    )

    run_pipeline(laydown, spec)

    red = laydown.platforms[0]
    heading = _point_bearing(
        red.route[0].lat, red.route[0].lon,
        red.route[1].lat, red.route[1].lon,
    )
    assert red.heading_deg == 0.0
    assert min(heading, 360.0 - heading) < 0.01
    assert laydown.platforms[1].heading_deg is None
    by_name = {check["name"]: check for check in _requirement_checks(spec, laydown)}
    assert by_name["需求朝向"]["ok"] is True


def test_empty_air_roles_are_inferred_from_name_and_equipment():
    laydown = Laydown(
        platforms=[
            P(
                name="red_jammer",
                side="red",
                domain="air",
                equipment=["jammer"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=300)],
            ),
            P(
                name="blue_plane",
                side="blue",
                domain="air",
                equipment=["radar"],
                route=[W(lat=30.1, lon=120.1, alt_m=8000, speed_kts=300)],
            ),
        ]
    )

    _apply_roles(laydown)

    assert [platform.role for platform in laydown.platforms] == [
        "ew_aircraft",
        "fighter",
    ]
    assert sum("按名称/装备回填" in note for note in laydown.auto_notes) == 2


def test_wave_intervals_accept_minutes_and_mixed_units():
    """“1 分钟和 90 秒”要换算成 60/90 秒，并逐批累加。"""
    requirement = "红方 6 架战斗机分 3 批进入，每批 2 架，间隔分别为 1 分钟和 90 秒，向东飞行"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=6,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, requirement)
    platform = laydown.platforms[0]
    assert platform.wave_intervals == [60.0, 90.0]
    assert [
        instance_creation_sec(platform, index) for index in range(6)
    ] == [0.0, 0.0, 60.0, 60.0, 150.0, 150.0]
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is True


def test_wave_absolute_time_accepts_minutes():
    """“第 2 批 2 分钟入场”要换算成 120 秒的批间隔。"""
    requirement = "红方 2 架战斗机分 2 批进入，第 2 批 2 分钟入场，向东飞行"
    laydown = Laydown(
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ]
    )
    _apply_waves(laydown, requirement)
    platform = laydown.platforms[0]
    assert platform.wave_interval_sec == 120.0
    assert instance_creation_sec(platform, 1) == 120.0
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求批次"]["ok"] is True


def test_duration_requirement_check_accepts_minutes():
    """需求写“仿真 3 分钟”时要按 180 秒验收，且不能把波次间隔误当仿真时长。"""
    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，仿真 3 分钟"
    laydown = Laydown(
        duration_sec=180.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
            )
        ],
    )
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求时长"]["ok"] is True

    laydown.duration_sec = 300.0
    by_name = {check["name"]: check for check in _requirement_checks(_spec(requirement), laydown)}
    assert by_name["需求时长"]["ok"] is False

    # “间隔 30 秒”不是仿真时长，不应额外产生一条时长检查
    wave_only = "红方 2 架战斗机分 2 批进入，间隔 30 秒"
    by_name = {
        check["name"]: check
        for check in _requirement_checks(_spec(wave_only), laydown)
    }
    assert "需求时长" not in by_name


def test_count_above_24_is_kept():
    """单型 30 架要能保留，不能按旧的 24 上限截断。"""
    platform = P(
        name="red_fighter",
        side="red",
        role="fighter",
        count=30,
        route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)],
    )
    assert len(instance_names(platform)) == 30

    # 模型把 30 架拆成两个 15 架的声明时，合并后仍是 30
    laydown = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=15),
            P(name="red_fighter", side="red", role="fighter", count=15),
        ]
    )
    build._merge_duplicate_names(laydown, "红方 30 架战斗机编队飞行")
    assert len(laydown.platforms) == 1
    assert laydown.platforms[0].count == 30


def test_space_platform_renders_orbit_and_sensor():
    """卫星：space 域 + 轨道 mover + 星下点初态 + 对地传感器，不写航路。"""
    laydown = Laydown(
        duration_sec=600,
        platforms=[
            P(
                name="red_sat",
                side="red",
                role="recon_satellite",
                domain="space",
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    # 轨道参数进类型名：同名类型只能有一份 mover 与变轨脚本
    assert "platform_type RED_SPACE_RECON_SATELLITE_550K90I WSF_PLATFORM" in text
    assert "spatial_domain space" in text
    assert "mover WSF_SPACE_MOVER" in text
    assert "epoch_date_time" in text
    # 高度取 orbit_alt_km（默认 550），速度由倾角算出来
    assert "initial_state_lla 34n 119e 550 km" in text
    assert "sensor geo WSF_GEOMETRIC_SENSOR" in text
    assert "      on" in text
    # 卫星与地面平台不同：不写 route，也不写 position
    assert "   route\n" not in text
    assert "   position " not in text
    assert "start_date jun 07 2020" in text


def test_orbit_velocity_is_circular_and_matches_inclination():
    """速度分解：加回自转分量后是圆速度，方位角由倾角决定。"""
    from afsim_lg.laydown.render import (
        EARTH_MU,
        EARTH_OMEGA,
        EARTH_RADIUS_M,
        orbit_velocity,
    )

    radius = EARTH_RADIUS_M + 550e3
    speed = math.sqrt(EARTH_MU / radius)
    spin = EARTH_OMEGA * radius * math.cos(math.radians(34.0))

    vn, ve, vd = orbit_velocity(34.0, 550.0, 90.0)
    assert abs(vn - speed) < 1.0
    assert abs(ve + spin) < 1.0
    assert vd == 0.0

    vn85, ve85, _ = orbit_velocity(34.0, 550.0, 85.0)
    azimuth = math.degrees(math.atan2(ve85 + spin, vn85))
    assert abs(azimuth - 6.03) < 0.1

    # 倾角小于纬度：轨道到不了该纬度，退化为等纬度（速度正东）
    vn34, ve34, _ = orbit_velocity(34.0, 550.0, 34.0)
    assert abs(vn34) < 1.0
    assert ve34 > 0


def test_apply_orbits_uses_requirement_and_defaults():
    """星下点与轨道参数由需求决定；需求没写就用默认值覆盖模型的臆造。"""
    laydown = Laydown(
        duration_sec=600,
        platforms=[
            P(
                name="red_sat",
                side="red",
                role="recon_satellite",
                domain="space",
                orbit_alt_km=800.0,
                orbit_incl_deg=0.0,
            )
        ],
    )
    build._apply_orbits(
        laydown, "红方 1 颗侦察卫星在 34 度北 119 度东上空运行，仿真 600 秒"
    )
    platform = laydown.platforms[0]
    assert len(platform.route) == 1
    assert abs(platform.route[0].lat - 34.0) < 1e-6
    assert abs(platform.route[0].lon - 119.0) < 1e-6
    assert platform.orbit_alt_km == 550.0
    assert platform.orbit_incl_deg == 90.0
    assert any("默认值" in note for note in laydown.auto_notes)

    build._apply_orbits(
        laydown,
        "红方 1 颗侦察卫星在 20 度北 110 度东上空运行，高度 700 公里，倾角 60 度，仿真 600 秒",
    )
    assert abs(platform.route[0].lat - 20.0) < 1e-6
    assert platform.orbit_alt_km == 700.0
    assert platform.orbit_incl_deg == 60.0


_TLE_LINES = [
    "1 20580U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996",
    "2 20580  28.4681 168.2117 0002666 190.3324 294.3699 15.09238375401891",
]


@pytest.mark.parametrize(
    ("requirement", "base", "expected", "expected_notes"),
    [
        (
            "红方 1 颗侦察卫星在轨运行，仿真 600 秒",
            P(name="s", side="red", role="recon_satellite", domain="space",
              orbit_alt_km=800.0, orbit_incl_deg=0.0),
            {"point": (30.0, 120.0), "alt": 550.0, "incl": 90.0},
            [
                "s 未给星下点坐标，按默认任务区 30N/120E 生成",
                "s 轨道高度取 550 km（默认值，模型给 800）",
                "s 轨道倾角取 90 度（默认值，模型给 0）",
            ],
        ),
        (
            "红方 1 颗侦察卫星在 34 度北 119 度东上空运行，仿真 600 秒",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0)],
              orbit_alt_km=800.0, orbit_incl_deg=0.0),
            {"point": (34.0, 119.0), "alt": 550.0, "incl": 90.0},
            [
                "s 星下点按需求取 34N/119E（模型给 30/120）",
                "s 轨道高度取 550 km（默认值，模型给 800）",
                "s 轨道倾角取 90 度（默认值，模型给 0）",
            ],
        ),
        (
            "红方 1 颗侦察卫星在北纬 20 度 东经 110 度上空，"
            "轨道高度 700 公里，倾角 60 度，仿真 600 秒",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=34.0, lon=119.0)],
              orbit_alt_km=800.0, orbit_incl_deg=0.0),
            {"point": (20.0, 110.0), "alt": 700.0, "incl": 60.0},
            [
                "s 星下点按需求取 20N/110E（模型给 34/119）",
                "s 轨道高度取 700 km（需求给定，模型给 800）",
                "s 轨道倾角取 60 度（需求给定，模型给 0）",
            ],
        ),
        (
            "红方 1 颗侦察卫星在 30 度北 120 度东上空，"
            "近地点 500 公里，远地点 2000 公里，倾角 30 度",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0)]),
            {"point": (30.0, 120.0), "alt": 500.0, "incl": 30.0,
             "apo": 2000.0, "ecc": 0.0984},
            [
                "s 轨道高度取 500 km（需求给定，模型给 550）",
                "s 轨道倾角取 30 度（需求给定，模型给 90）",
                "s 椭圆轨道：近地点 500 km、远地点 2000 km（偏心率 0.0984）",
            ],
        ),
        (
            "红方 1 颗侦察卫星在 30 度北 120 度东上空，"
            "高度 2000 到 500 公里，偏心率 0.1，倾角 30 度",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0)]),
            {"point": (30.0, 120.0), "alt": 500.0, "incl": 30.0,
             "apo": 2000.0, "ecc": 0.0984},
            [
                "s 轨道高度取 500 km（需求给定，模型给 550）",
                "s 轨道倾角取 30 度（需求给定，模型给 90）",
                "s 椭圆轨道：近地点 500 km、远地点 2000 km（偏心率 0.0984）",
            ],
        ),
        (
            "偏心率 0.1",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0)],
              orbit_alt_km=500.0, orbit_incl_deg=90.0),
            {"point": (30.0, 120.0), "alt": 550.0, "incl": 90.0, "ecc": 0.1},
            [
                "s 轨道高度取 550 km（默认值，模型给 500）",
                "s 椭圆轨道：偏心率 0.1、近地点 550 km",
            ],
        ),
        (
            "红方 1 颗 GEO 定点在 110 度东上空，仿真 3600 秒",
            P(name="s", side="red", role="satellite", domain="space",
              route=[W(lat=34.0, lon=119.0)],
              orbit_alt_km=800.0, orbit_incl_deg=60.0),
            {"point": (0.0, 110.0), "alt": 35786.0, "incl": 0.0},
            [
                "s 按地球同步轨道部署，定点 110E",
                "s 轨道高度取 35786 km（同步轨道，模型给 800）",
                "s 轨道倾角取 0 度（需求给定，模型给 60）",
            ],
        ),
        (
            "红方 1 颗侦察卫星使用两行根数：\n"
            f"{_TLE_LINES[0]}\n{_TLE_LINES[1]}\n"
            "在 34 度北 119 度东上空，高度 700 公里，倾角 60 度，"
            "近地点 500 公里，远地点 2000 公里，在 600 秒时变轨，速度增量 200 米每秒",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0), W(lat=31.0, lon=121.0)],
              orbit_alt_km=800.0, orbit_incl_deg=0.0,
              orbit_apo_alt_km=2000.0, orbit_ecc=0.2,
              orbit_burn_sec=600.0, orbit_burn_dv_mps=200.0),
            {"point": (30.0, 120.0), "alt": 800.0, "incl": 28.4681,
             "apo": None, "ecc": 0.0, "tle": _TLE_LINES,
             "burn": (None, None), "route_len": 2},
            [
                "s 按两行根数部署（20580），星下点由根数与历元决定，倾角 28.4681 度"
            ],
        ),
        (
            f"{_TLE_LINES[0]}\n{_TLE_LINES[1]}",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0)]),
            {"point": (30.0, 120.0), "alt": 550.0, "incl": 28.4681,
             "apo": None, "ecc": 0.0, "tle": _TLE_LINES,
             "burn": (None, None)},
            [
                "s 按两行根数部署（20580），星下点由根数与历元决定，倾角 28.4681 度"
            ],
        ),
        (
            "红方 1 颗侦察卫星在 30 度北 120 度东上空，轨道高度 500 公里，"
            "在 600 秒时变轨，速度增量 200 米每秒",
            P(name="s", side="red", role="recon_satellite", domain="space",
              route=[W(lat=30.0, lon=120.0)],
              orbit_alt_km=550.0, orbit_incl_deg=30.0),
            {"point": (30.0, 120.0), "alt": 500.0, "incl": 90.0,
             "burn": (600.0, 200.0)},
            [
                "s 轨道高度取 500 km（需求给定，模型给 550）",
                "s 轨道倾角取 90 度（默认值，模型给 30）",
                "s 在 600 s 沿速度方向变轨，Δv 200 m/s",
            ],
        ),
        (
            "红方 3 颗侦察卫星在 60 度北 119 度东上空，高度 550 公里，倾角 90 度",
            P(name="s", side="red", role="recon_satellite", domain="space",
              count=3, route=[W(lat=30.0, lon=120.0)]),
            {"point": (60.0, 119.0), "alt": 550.0, "incl": 90.0,
             "spacing": 278.3, "bearing": 90.0},
            [
                "s 星下点按需求取 60N/119E（模型给 30/120）",
                "s 共 3 颗，按经度 5 度均布（近似星座）",
            ],
        ),
    ],
    ids=[
        "defaults", "subpoint", "altitude-inclination", "ellipse-perigee-apogee",
        "ellipse-range-priority", "ellipse-eccentricity", "geo", "tle-priority",
        "tle-standalone", "burn", "multi-satellite",
    ],
)
def test_apply_orbits_spec_ignores_raw_and_matches_legacy(
    requirement, base, expected, expected_notes
):
    """全部轨道分支只读 Spec，完整 Laydown（含 notes）与 legacy 逐字段一致。"""
    spec = _spec(requirement).model_copy(
        update={
            "raw": (
                "卫星 GEO 定点在 5 度西，高度 999 公里，倾角 1 度，偏心率 0.5，"
                "在 1 秒时变轨，速度增量 1 米每秒\n"
                f"{_TLE_LINES[0]}\n{_TLE_LINES[1]}"
            )
        }
    )
    legacy = Laydown(platforms=[base.model_copy(deep=True)])
    actual = Laydown(platforms=[base.model_copy(deep=True)])

    build._apply_orbits(legacy, requirement)
    _apply_orbits_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    platform = actual.platforms[0]
    assert (platform.route[0].lat, platform.route[0].lon) == expected["point"]
    assert len(platform.route) == expected.get("route_len", 1)
    assert platform.orbit_alt_km == expected["alt"]
    assert platform.orbit_incl_deg == expected["incl"]
    if "apo" in expected:
        assert platform.orbit_apo_alt_km == expected["apo"]
    if "ecc" in expected:
        assert platform.orbit_ecc == expected["ecc"]
    if "tle" in expected:
        assert platform.orbit_tle == expected["tle"]
    if "burn" in expected:
        assert (platform.orbit_burn_sec, platform.orbit_burn_dv_mps) == expected["burn"]
    if "spacing" in expected:
        assert platform.spacing_km == expected["spacing"]
        assert platform.spacing_bearing_deg == expected["bearing"]
    assert actual.auto_notes == expected_notes


def test_sanitize_drops_out_of_range_orbit_values():
    """把纬度误填进轨道高度时要退回默认值，而不是让整条需求重试三次。"""
    data = {
        "platforms": [
            {"name": "sat", "side": "red", "domain": "space", "orbit_alt_km": 34},
            {"name": "sat2", "side": "blue", "domain": "space", "orbit_incl_deg": 200},
            {"name": "sat3", "side": "red", "domain": "space", "orbit_alt_km": 550},
        ]
    }
    cleaned = _sanitize_payload(data)
    assert "orbit_alt_km" not in cleaned["platforms"][0]
    assert "orbit_incl_deg" not in cleaned["platforms"][1]
    assert cleaned["platforms"][2]["orbit_alt_km"] == 550


def test_artillery_renders_fires_table_and_script():
    """炮兵：射表 + 隐式武器 + 按坐标齐射，弹丸带 WEAPON 标记。"""
    laydown = Laydown(
        duration_sec=300,
        platforms=[
            P(
                name="red_spg",
                side="red",
                role="spg",
                domain="ground",
                equipment=["artillery"],
                weapon_range_km=20,
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "platform_type RED_GROUND_A_ARTY_152_r20 WSF_PLATFORM" in text
    # 表名/武器名/弹丸类型必须同名，否则 WSF_IMPLICIT_WEAPON 初始化失败
    assert "launch_computer ARTY_152_LC WSF_FIRES_LAUNCH_COMPUTER" in text
    assert "   fires_table ARTY_152" in text
    assert "weapon ARTY_152 WSF_IMPLICIT_WEAPON" in text
    assert "platform_type ARTY_152 WSF_PLATFORM" in text
    assert "mover WSF_FIRES_MOVER" in text
    assert "   weapon arty ARTY_152" in text
    # 间瞄按坐标齐射，不需要航迹绑定
    assert "SetLocationLLA" in text
    assert "FireSalvo(trk, 1)" in text
    # 发射间隔按弹道飞行时间放宽
    assert "double FIRE_GAP = 30;" in text


def test_artillery_table_selection_and_bands():
    """按射程选表：带内直取，带外夹到最近一张。"""
    from afsim_lg.laydown.render import ARTILLERY_TABLES, artillery_table

    assert artillery_table(5).key == "ARTY_155"
    assert artillery_table(20).key == "ARTY_152"
    assert artillery_table(12).key == "ARTY_155"  # 10.4–16.95 的缺口，夹到 155
    assert artillery_table(50).key == "ARTY_152"
    # evt 的弹丸类型表必须覆盖所有射表 key，否则自毁会被算成战果
    from afsim_lg.afsim.evt import PROJECTILE_TYPES

    assert {table.key for table in ARTILLERY_TABLES} <= PROJECTILE_TYPES


def test_rocket_renders_elevation_table_and_salvo():
    """火箭炮：elevation 三列表 + 隐式武器 + 4 发齐射。"""
    laydown = Laydown(
        duration_sec=300,
        platforms=[
            P(
                name="red_mlrs",
                side="red",
                role="mlrs",
                domain="ground",
                equipment=["rocket"],
                weapon_range_km=30,
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "platform_type RED_GROUND_K_ROCKET_220_r30 WSF_PLATFORM" in text
    # 表名/武器名/弹丸类型同名，且用的是 elevation 三列表
    assert "launch_computer ROCKET_220_LC WSF_FIRES_LAUNCH_COMPUTER" in text
    assert "   fires_elevation_angle_table ROCKET_220" in text
    assert "      20000 15.6 39.3" in text
    assert "   end_fires_elevation_angle_table" in text
    assert "fires_table ROCKET_220" not in text
    assert "weapon ROCKET_220 WSF_IMPLICIT_WEAPON" in text
    assert "salvo_interval 2 seconds" in text
    assert "   weapon arty ROCKET_220" in text
    assert "FireSalvo(trk, 4)" in text
    # 火箭弹是分级杀伤，不能沿用管式炮的“250 m 必杀”
    assert "radius_and_pk 250.0 m 0.50" in text
    assert "incidental_damage_allowed true" in text


def test_rocket_table_selection_and_bands():
    """四张火箭表拼成 2–52 km 连续射程带，按“上限最小”选表。"""
    from afsim_lg.afsim.evt import PROJECTILE_TYPES
    from afsim_lg.laydown.render import ROCKET_TABLES, rocket_table

    assert rocket_table(3).key == "ROCKET_107"
    assert rocket_table(8.9).key == "ROCKET_122"
    assert rocket_table(20).key == "ROCKET_122"
    assert rocket_table(25).key == "ROCKET_220"
    assert rocket_table(40).key == "ROCKET_300"
    # 带外夹到最近一张；“能不能打”由 capability 硬拦
    assert rocket_table(1).key == "ROCKET_107"
    assert rocket_table(60).key == "ROCKET_300"
    # evt 的弹丸类型表必须覆盖所有射表 key，否则自毁会被算成战果
    assert {table.key for table in ROCKET_TABLES} <= PROJECTILE_TYPES


def test_indirect_mix_keeps_role_equipment():
    """同平台同时挂炮与火箭炮时，按角色只留一种并留痕。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_mlrs",
                side="red",
                role="mlrs",
                domain="ground",
                equipment=["artillery", "rocket"],
                route=[W(lat=34.0, lon=119.0)],
            )
        ]
    )
    build._resolve_indirect_mix(laydown)
    assert laydown.platforms[0].equipment == ["rocket"]
    assert "保留 rocket" in laydown.auto_notes[-1]


def test_carrier_renders_as_surface_ship():
    """航母按水面舰渲染：水面 mover + 雷达/通信，并进海陆判定角色集。"""
    from afsim_lg.laydown.roles import role_by_key, role_by_name

    # 英文平台名按别名命中；中文名靠模型填 role（与其它角色一致）
    assert role_by_name("red_carrier").key == "carrier"
    assert role_by_key("carrier").label == "航空母舰"
    laydown = Laydown(
        duration_sec=300,
        platforms=[
            P(
                name="red_carrier",
                side="red",
                role="carrier",
                domain="surface",
                equipment=["radar", "comm"],
                route=[W(lat=28.0, lon=125.0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "platform_type RED_SURFACE_RC WSF_PLATFORM" in text
    assert "mover WSF_SURFACE_MOVER" in text
    assert "sensor radar WSF_RADAR_SENSOR" in text
    assert "carrier" in build.NAVAL_ROLES


def test_indirect_check_requires_long_flight():
    """间瞄要看飞行时间：秒级命中是直瞄，不算间瞄。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_spg",
                side="red",
                role="spg",
                domain="ground",
                equipment=["artillery"],
                route=[W(lat=34.0, lon=119.0)],
            )
        ]
    )
    ok = build._indirect_checks(laydown, {"indirect_flights": [39.9]})
    assert ok and ok[0]["ok"] is True
    bad = build._indirect_checks(laydown, {"indirect_flights": [1.2]})
    assert bad and bad[0]["ok"] is False
    # 没有命中时由「火力交战」判失败，这里不重复报
    assert build._indirect_checks(laydown, {"indirect_flights": []}) == []
    assert build._indirect_checks(Laydown(platforms=[]), {"indirect_flights": [39.9]}) == []
    # 火箭炮与管式炮共用同一条弧线弹道判据
    rocket = Laydown(
        platforms=[
            P(
                name="red_mlrs",
                side="red",
                role="mlrs",
                domain="ground",
                equipment=["rocket"],
                route=[W(lat=34.0, lon=119.0)],
            )
        ]
    )
    ok = build._indirect_checks(rocket, {"indirect_flights": [65.37]})
    assert ok and ok[0]["ok"] is True


def test_arm_renders_passive_seeker_and_emitter_gate():
    """反辐射弹：被动导引头 + 只打辐射源的交战脚本。"""
    laydown = Laydown(
        duration_sec=300,
        platforms=[
            P(
                name="red_sead",
                side="red",
                role="uav",
                domain="air",
                equipment=["radar", "comm", "arm"],
                weapon_range_km=40,
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "platform_type ARM_MISSILE WSF_PLATFORM" in text
    assert "sensor seeker WSF_PASSIVE_SENSOR" in text
    assert "frequency_band 8000 mhz 10000 mhz" in text
    assert "processor fuse WSF_GROUND_TARGET_FUSE" in text
    assert "weapon arm ARM" in text
    # 只有辐射源（传感器开机）才进入候选
    assert "bool EMITTER_ONLY = true;" in text
    assert "tgt.SensorEntry(s).IsTurnedOn()" in text


def test_arm_mix_drops_conventional_missiles():
    """挂反辐射弹时移除同平台的 aam/sam，避免拿空空弹打雷达站。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_sead",
                side="red",
                role="uav",
                domain="air",
                equipment=["arm", "aam"],
                route=[W(lat=34.0, lon=119.0)],
            )
        ]
    )
    build._resolve_arm_mix(laydown)
    assert laydown.platforms[0].equipment == ["arm"]
    assert "移除常规弹种 aam" in laydown.auto_notes[-1]


def test_tbm_renders_ballistic_mover_and_single_fire_role():
    """弹道导弹：TBM mover + 地面引信；发射车只保留 tbm。"""
    laydown = Laydown(
        duration_sec=300,
        platforms=[
            P(
                name="red_tbm",
                side="red",
                role="tbm_launcher",
                domain="ground",
                equipment=["tbm", "sam"],
                weapon_range_km=300,
                route=[W(lat=34.0, lon=119.0)],
            )
        ],
    )
    build._resolve_tbm_mix(laydown)
    assert laydown.platforms[0].equipment == ["tbm"]
    text = render(laydown)["main.txt"]
    assert "platform_type TBM_MISSILE WSF_PLATFORM" in text
    assert "mover WSF_TBM_MOVER" in text
    assert "trajectory_type        depressed" in text
    assert "processor fuse WSF_GROUND_TARGET_FUSE" in text
    assert "weapon tbm TBM" in text
    assert build._fire_range_km(laydown.platforms[0]) == 300.0


def test_tbm_check_requires_long_flight():
    """弹道导弹命中飞行时间要 ≥60 s，秒级命中是直瞄。"""
    laydown = Laydown(
        platforms=[
            P(
                name="red_tbm",
                side="red",
                role="tbm_launcher",
                domain="ground",
                equipment=["tbm"],
                route=[W(lat=34.0, lon=119.0)],
            )
        ]
    )
    ok = build._tbm_checks(laydown, {"indirect_flights": [204.9]})
    assert ok and ok[0]["ok"] is True
    bad = build._tbm_checks(laydown, {"indirect_flights": [12.0]})
    assert bad and bad[0]["ok"] is False


def test_ground_vehicle_fire_renders_and_counts_once():
    """地面车辆剩余火力：三种弹道各自渲染，“反坦克”只算一种角色。"""
    counts = build._declared_role_counts(
        "红方 1 辆反坦克导弹发射车和 1 辆自行高炮，仿真 120 秒"
    )
    assert counts == {("red", "atgm"): 1, ("red", "spaa"): 1}
    laydown = Laydown(
        duration_sec=120,
        platforms=[
            P(name="red_spaa", side="red", role="spaa", domain="ground",
              equipment=["spaa"], route=[W(lat=34.0, lon=119.0)]),
            P(name="red_mortar", side="red", role="mortar", domain="ground",
              equipment=["mortar"], weapon_range_km=3.5,
              route=[W(lat=34.0, lon=119.0)]),
            P(name="red_atgm", side="red", role="atgm", domain="ground",
              equipment=["atgm"], route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    text = render(laydown)["main.txt"]
    assert "weapon SPAA WSF_EXPLICIT_WEAPON" in text
    assert "launch_computer MORTAR_60_LC" in text
    assert "platform_type ATGM_MISSILE WSF_PLATFORM" in text
    assert "processor fuse WSF_WEAPON_FUSE" in text
    assert "MORTAR_60" in type_name(laydown.platforms[1])
    checks = build._ground_fire_checks(laydown, {"indirect_flights": [3.5, 40.8, 15.6]})
    assert [check["name"] for check in checks] == ["高炮直瞄", "反坦克导弹"]
    assert all(check["ok"] for check in checks)


def test_station_roles_fill_reused_components():
    """三类固定站点复用现有组件：角色补齐后不新增任何构件块。"""
    laydown = Laydown(
        scenario="站点",
        duration_sec=120.0,
        platforms=[
            P(name="red_hub", side="red", role="comm_hub", domain="ground",
              route=[W(lat=34.0, lon=119.0)]),
            P(name="red_ew", side="red", role="ew_station", domain="ground",
              route=[W(lat=34.0, lon=119.0)]),
            P(name="red_op", side="red", role="observation_post", domain="ground",
              route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    build._apply_roles(laydown)
    hub, ew, op = laydown.platforms
    assert hub.equipment == ["comm"]
    assert set(ew.equipment) == {"esm", "jammer", "comm"}
    assert set(op.equipment) == {"eoir", "radar", "comm"}
    # 站点是定点平台：速度包线为 0，mover 走地面而非水面
    from afsim_lg.laydown.render import mover_of

    assert all(platform.domain == "ground" for platform in laydown.platforms)
    assert {mover_of(platform) for platform in laydown.platforms} == {"WSF_GROUND_MOVER"}


def test_esm_alone_gets_track_processor():
    """只挂 esm 的平台也要有航迹处理器，否则 internal_link 断裂。"""
    laydown = Laydown(
        scenario="对抗站",
        duration_sec=60.0,
        platforms=[
            P(name="red_ew", side="red", role="ew_station", domain="ground",
              equipment=["esm", "jammer", "comm"], route=[W(lat=34.0, lon=119.0)]),
            P(name="red_eoir", side="red", role="observation_post", domain="ground",
              equipment=["eoir"], route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    blocks = render(laydown)["main.txt"]
    # 两台平台各有一个 track_proc：esm 与 eoir 的 internal_link 都要有落点
    assert blocks.count("processor track_proc WSF_TRACK_PROCESSOR") == 2


def test_break_anchor_cycles_uses_requirement_coordinate():
    """双方互为锚点时，需求坐标所属一方落地，另一方保留相对关系。"""
    from afsim_lg.laydown.schema import RelativePlacement
    from afsim_lg.laydown.render import resolve_routes

    requirement = (
        "红方 1 辆战术弹道导弹发射车在 34 度北 119 度东，射程 300 公里；"
        "蓝方 1 个指挥所在正东 280 公里外，仿真 300 秒"
    )
    laydown = Laydown(
        scenario="互锚",
        duration_sec=300.0,
        platforms=[
            P(name="red_tbm", side="red", role="tbm_launcher", domain="ground",
              equipment=["tbm"],
              relative=RelativePlacement(anchor="blue_cmd", bearing_deg=90, distance_km=280)),
            P(name="blue_cmd", side="blue", role="command_post", domain="ground",
              relative=RelativePlacement(anchor="red_tbm", bearing_deg=270, distance_km=280)),
        ],
    )
    build._break_anchor_cycles(laydown, requirement)
    assert laydown.platforms[0].relative is None
    assert laydown.platforms[0].route[0].lat == 34.0
    assert laydown.platforms[1].relative.anchor == "red_tbm"
    # 重排后锚点在前，渲染才能解析；需求方位“正东”要纠正模型写反的 270°
    assert build._order_by_anchors(laydown) == ""
    build._normalize(laydown, _spec(requirement))
    routes = resolve_routes(laydown)
    assert routes["blue_cmd"][0].lon > 121.0
    assert laydown.platforms[1].relative.bearing_deg == 90.0


def test_orbit_velocity_vis_viva_for_ellipse():
    """椭圆轨道近地点速度按活力公式：必须高于同高度的圆速度。"""
    from afsim_lg.laydown.render import (
        EARTH_MU,
        EARTH_RADIUS_M,
        geocentric_radius_km,
        orbit_velocity,
    )

    peri_km, apo_km = 500.0, 2000.0
    vn_c, ve_c, _ = orbit_velocity(0.0, peri_km, 0.0)
    vn_e, ve_e, _ = orbit_velocity(0.0, peri_km, 0.0, 0.0, apo_km)
    # 近地点半径按 WGS-84 换算：`initial_state_lla` 落在椭球上，用球半径
    # 算速度会得到微椭圆（飞久了高度漂 ±20 km）
    radius = geocentric_radius_km(0.0, peri_km) * 1000.0
    semi_major = 0.5 * (radius + EARTH_RADIUS_M + apo_km * 1000.0)
    want = math.sqrt(EARTH_MU * (2.0 / radius - 1.0 / semi_major))
    # 赤道顺行：地固系东向分量 = 惯性速度 - 自转线速度
    assert ve_e > ve_c
    assert math.isclose(ve_e, want - 7.2921159e-5 * radius, rel_tol=1e-6)
    assert abs(vn_e) < 1e-6


def test_space_ellipse_and_tle_render_different_movers():
    """椭圆走圆轨道 mover + 活力公式初速；TLE 走 NORAD mover + orbit 块。"""
    tle_lines = [
        "1 20580U 90037B   20216.30423610  .00000333  00000-0  92680-5 0  9996",
        "2 20580  28.4681 168.2117 0002666 190.3324 294.3699 15.09238375401891",
    ]
    laydown = Laydown(
        duration_sec=1800,
        platforms=[
            P(name="red_ell", side="red", role="recon_satellite", domain="space",
              orbit_alt_km=500.0, orbit_apo_alt_km=2000.0, orbit_incl_deg=0.0,
              route=[W(lat=0.0, lon=119.0)]),
            P(name="blue_tle", side="blue", role="recon_satellite", domain="space",
              orbit_tle=tle_lines, route=[]),
        ],
    )
    text = render(laydown)["main.txt"]
    # 椭圆：初速大于圆速度（地面 500 km 圆轨道约 7610 m/s，椭圆约 7977 m/s）。
    # 具体数值按 WGS-84 半径重算：`initial_state_lla` 落在椭球上，速度必须
    # 用同一半径，否则轨道变成微椭圆、飞一小时高度会漂 ±20 km。
    from afsim_lg.laydown.render import (
        EARTH_MU,
        EARTH_RADIUS_M,
        geocentric_radius_km,
    )

    radius = geocentric_radius_km(0.0, 500.0) * 1000.0
    semi_major = 0.5 * (radius + EARTH_RADIUS_M + 2000.0 * 1000.0)
    inertial = math.sqrt(EARTH_MU * (2.0 / radius - 1.0 / semi_major))
    # 渲染写的是地固系速度：赤道顺行处要减掉地球自转线速度
    assert f"0.0 m/s {inertial - 7.2921159e-5 * radius:.1f} m/s" in text
    assert "mover WSF_NORAD_SPACE_MOVER" in text
    assert "      orbit\n" in text
    assert tle_lines[1] in text
    # TLE 卫星不再写星下点初态：位置由根数决定
    assert text.count("initial_state_lla") == 1


def test_space_telemetry_and_burn_blocks():
    """卫星必须带遥测（否则四项检查取不到样本），变轨要生成切向机动脚本。"""
    laydown = Laydown(
        duration_sec=1800,
        platforms=[
            P(name="red_burn", side="red", role="recon_satellite", domain="space",
              orbit_alt_km=500.0, orbit_incl_deg=30.0,
              orbit_burn_sec=600.0, orbit_burn_dv_mps=200.0,
              route=[W(lat=30.0, lon=120.0)]),
        ],
    )
    text = render(laydown)["main.txt"]
    assert "processor orbit_telemetry WSF_SCRIPT_PROCESSOR" in text
    assert 'writeln("ORBIT_STATE "' in text
    assert "processor orbit_burn WSF_SCRIPT_PROCESSOR" in text
    assert "WsfTangentManeuver.Construct(" in text
    assert "TIME_NOW >= 600" in text
    # 轨道参数进类型名，避免两颗不同轨道的同角色卫星共用一份变轨脚本
    assert "RED_SPACE_RECON_SATELLITE_500K30IB600_200" in text


def test_apply_orbits_reads_geostationary_ellipse_and_burn():
    """需求原文的三种轨道写法都要落到结构上：定点经度、近远地点、变轨。"""
    from afsim_lg.laydown.schema import RelativePlacement  # noqa: F401

    geo = Laydown(
        scenario="geo", duration_sec=3600,
        platforms=[P(name="s", side="red", role="satellite", domain="space",
                     route=[W(lat=34.0, lon=119.0)])],
    )
    build._apply_orbits(geo, "红方 1 颗地球同步卫星定点在 110 度东上空，仿真 3600 秒")
    platform = geo.platforms[0]
    assert platform.orbit_alt_km == 35786.0
    assert platform.orbit_incl_deg == 0.0
    assert (platform.route[0].lat, platform.route[0].lon) == (0.0, 110.0)

    ellipse = Laydown(
        scenario="ellipse", duration_sec=3600,
        platforms=[P(name="s", side="red", role="satellite", domain="space",
                     route=[W(lat=30.0, lon=120.0)])],
    )
    build._apply_orbits(
        ellipse,
        "红方 1 颗侦察卫星在 30 度北 120 度东上空，近地点 500 公里，远地点 2000 公里，倾角 30 度",
    )
    platform = ellipse.platforms[0]
    assert (platform.orbit_alt_km, platform.orbit_apo_alt_km) == (500.0, 2000.0)
    assert math.isclose(platform.orbit_ecc, 0.0984, abs_tol=1e-3)

    burn = Laydown(
        scenario="burn", duration_sec=1800,
        platforms=[P(name="s", side="red", role="satellite", domain="space",
                     route=[W(lat=30.0, lon=120.0)])],
    )
    build._apply_orbits(
        burn,
        "红方 1 颗侦察卫星在 30 度北 120 度东上空，轨道高度 500 公里，在 600 秒时变轨，速度增量 200 米每秒",
    )
    platform = burn.platforms[0]
    assert (platform.orbit_burn_sec, platform.orbit_burn_dv_mps) == (600.0, 200.0)


def test_organization_plan_binds_per_company_locally():
    """一条需求里两方“每连”数量不同时，各自就近绑定，不能取全局第一个。"""
    from afsim_lg.laydown.organization import plan_organizations

    requirement = (
        "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克；"
        "蓝方 1 个机步连，每连 4 辆步战车，仿真 300 秒"
    )
    plans = {
        (plan.side, plan.role_key): plan
        for plan in plan_organizations(requirement, build._side_before)
    }
    assert plans[("red", "tank")].total == 9
    assert plans[("red", "tank")].companies == 3
    assert plans[("blue", "ifv")].total == 4
    # 只写营/连但没给“每连几辆”时无法展开，交给能力边界拦住
    assert not plan_organizations(
        "红方 1 个装甲营下辖 3 个坦克连，仿真 300 秒", build._side_before
    )
    assert not plan_organizations(
        "红方 1 个合成旅下辖 3 个合成营，每连 3 辆，仿真 300 秒", build._side_before
    )


def test_apply_organization_overrides_count_and_renders_chain():
    """编成把模型给的 3 辆改写成 9 辆，并生成 营→连→车 三层指挥链。"""
    from afsim_lg.laydown.render import command_chain_target

    requirement = (
        "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，在 34 度北 119 度东；"
        "蓝方 1 个指挥所在正东 30 公里外，仿真 300 秒"
    )
    laydown = Laydown(
        scenario="编制",
        duration_sec=300.0,
        platforms=[
            P(name="red_tank", side="red", role="tank", domain="ground", count=3,
              route=[W(lat=34.0, lon=119.0)]),
            P(name="blue_cmd", side="blue", role="command_post", domain="ground", count=1,
              route=[W(lat=34.0, lon=119.4)]),
        ],
    )
    build._apply_organization(laydown, requirement)
    tank = laydown.platforms[0]
    assert tank.count == 9
    assert (tank.org_companies, tank.org_per_unit) == (3, 3)
    # 营长车（第 1 辆）是根；连长车报营长车；其余车辆报本连连长车
    assert [command_chain_target(tank, index) for index in range(4)] == [
        "",
        "red_tank_1",
        "red_tank_1",
        "red_tank_1",
    ]
    assert command_chain_target(tank, 4) == "red_tank_4"
    text = render(laydown)["main.txt"]
    assert text.count("command_chain ARMY ") == 9
    assert "   command_chain ARMY SELF" in text
    assert "command_chain ARMY red_tank_4" in text


@pytest.mark.parametrize(
    ("requirement", "platforms", "expected", "expected_notes"),
    [
        (
            "红方 1 个装甲旅下辖 3 个坦克营，每连 3 辆坦克，仿真 300 秒",
            [P(name="red_tank", side="red", domain="ground", count=1)],
            {
                "names": ["red_tank"],
                "count": 27,
                "org_unit": "装甲",
                "org_companies": 3,
                "org_battalions": 3,
                "org_per_unit": 3,
            },
            [
                "red_tank 按编制取 27 辆（装甲旅 1 个 × 3 营 × 3 连 × 每连 3 辆 = 27 辆，模型给 1）",
                "red_tank 角色按编制取 tank（模型给 空）",
            ],
        ),
        (
            "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，仿真 300 秒",
            [P(name="red_tank", side="red", role="tank", domain="ground", count=3)],
            {
                "names": ["red_tank"],
                "count": 9,
                "org_unit": "装甲",
                "org_companies": 3,
                "org_battalions": 0,
                "org_per_unit": 3,
            },
            [
                "red_tank 按编制取 9 辆（装甲营 1 个 × 3 连 × 每连 3 辆 = 9 辆，模型给 3）"
            ],
        ),
        (
            "红方 2 个坦克连，每连 4 辆坦克，仿真 300 秒",
            [P(name="red_tank", side="red", role="tank", domain="ground", count=6)],
            {
                "names": ["red_tank"],
                "count": 8,
                "org_unit": "坦克",
                "org_companies": 0,
                "org_battalions": 0,
                "org_per_unit": 4,
            },
            [
                "red_tank 按编制取 8 辆（坦克连 2 个 × 每连 4 辆 = 8 辆，模型给 6）"
            ],
        ),
        (
            "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，仿真 300 秒",
            [],
            {
                "names": ["red_tank"],
                "count": 9,
                "org_unit": "装甲",
                "org_companies": 3,
                "org_battalions": 0,
                "org_per_unit": 3,
            },
            ["模型未声明装甲编制，按需求补出 9 辆"],
        ),
        (
            "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，仿真 300 秒",
            [
                P(name="red_tank_a", side="red", role="tank", domain="ground", count=2),
                P(name="red_tank_b", side="red", role="tank", domain="ground", count=1),
                P(name="red_ifv", side="red", role="ifv", domain="ground", count=4),
                P(name="blue_tank", side="blue", role="tank", domain="ground", count=2),
            ],
            {
                "names": ["red_tank_a", "red_ifv", "blue_tank"],
                "count": 9,
                "org_unit": "装甲",
                "org_companies": 3,
                "org_battalions": 0,
                "org_per_unit": 3,
            },
            [
                "red_tank_b 与 red_tank_a 同属装甲编制，合并计入 9 辆",
                "red_tank_a 按编制取 9 辆（装甲营 1 个 × 3 连 × 每连 3 辆 = 9 辆，模型给 2）",
            ],
        ),
    ],
    ids=["brigade", "battalion", "company", "missing-platform", "merge-declarations"],
)
def test_apply_organization_spec_ignores_raw(
    requirement, platforms, expected, expected_notes
):
    """旅/营/连、补平台与合并声明均只读 Spec，完整结果与 legacy 一致。"""
    spec = _spec(requirement).model_copy(update={"raw": "蓝方 99 辆坦克"})
    legacy = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])
    actual = Laydown(platforms=[item.model_copy(deep=True) for item in platforms])

    build._apply_organization(legacy, requirement)
    _apply_organization_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    assert [platform.name for platform in actual.platforms] == expected["names"]
    target = actual.platforms[0]
    assert target.count == expected["count"]
    assert target.org_unit == expected["org_unit"]
    assert target.org_companies == expected["org_companies"]
    assert target.org_battalions == expected["org_battalions"]
    assert target.org_per_unit == expected["org_per_unit"]
    assert actual.auto_notes == expected_notes


def test_apply_organization_spec_expands_explicit_mixed_fact_only():
    """B-3：显式分连混编事实可单独展开（数量+父子链接）；裸混编占位事实不展开。"""
    requirement = (
        "红方 1 个合成营下辖 2 个坦克连和 1 个机步连，每连 3 辆，仿真 300 秒"
    )
    spec = _spec(requirement)
    mixed = [fact for fact in spec.organization if fact.mixed]
    assert len(mixed) == 1
    assert mixed[0].company_groups  # 显式分连形态（B-3）
    mixed_only = spec.model_copy(
        update={"raw": "红方 99 辆坦克", "organization": mixed}
    )
    laydown = Laydown(
        platforms=[
            P(name="red_tank", side="red", role="tank", count=2),
            P(name="red_ifv", side="red", role="ifv", count=1),
        ]
    )

    _apply_organization_spec(laydown, mixed_only)

    by_name = {platform.name: platform for platform in laydown.platforms}
    assert by_name["red_tank"].count == 6
    assert by_name["red_ifv"].count == 3
    assert by_name["red_ifv"].org_parent_platform == "red_tank"

    # 裸混编占位事实（无连组）仍不展开、也不改数量
    bare = mixed[0].model_copy(update={"company_groups": []})
    bare_only = spec.model_copy(update={"organization": [bare]})
    bare_laydown = Laydown(
        platforms=[
            P(name="red_tank", side="red", role="tank", count=2),
            P(name="red_ifv", side="red", role="ifv", count=1),
        ]
    )
    before = bare_laydown.model_dump()
    _apply_organization_spec(bare_laydown, bare_only)
    assert bare_laydown.model_dump() == before


def test_command_chain_company_only_has_one_root_per_company():
    """只有连级编制时每连自治：2 个连各有自己的根，不强行并到一个营。"""
    from afsim_lg.laydown.render import command_chain_target

    laydown = Laydown(
        scenario="连",
        duration_sec=300.0,
        platforms=[
            P(name="red_tank", side="red", role="tank", domain="ground", count=6,
              org_unit="坦克", org_per_unit=3, route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    targets = [command_chain_target(laydown.platforms[0], index) for index in range(6)]
    assert targets == ["", "red_tank_1", "red_tank_1", "", "red_tank_4", "red_tank_4"]


def test_apply_declared_counts_overwrites_overstatement():
    """需求写 2 架、模型给 4 架时按需求覆写，而不是靠重试三轮。"""
    laydown = Laydown(
        scenario="多给",
        duration_sec=180.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=4,
              route=[W(lat=30.0, lon=120.0)]),
        ],
    )
    build._apply_declared_counts(laydown, "红方 2 架战斗机巡逻")
    assert laydown.platforms[0].count == 2


def test_apply_declared_counts_splits_across_declarations():
    """同一个（阵营, 角色）有多条声明时按比例分配，相加正好等于需求数。"""
    laydown = Laydown(
        scenario="拆分",
        duration_sec=180.0,
        platforms=[
            P(name="red_fighter_a", side="red", role="fighter", count=1,
              route=[W(lat=30.0, lon=120.0)]),
            P(name="red_fighter_b", side="red", role="fighter", count=1,
              route=[W(lat=30.2, lon=120.2)]),
        ],
    )
    build._apply_declared_counts(laydown, "红方 4 架战斗机巡逻")
    assert [p.count for p in laydown.platforms] == [2, 2]


def test_apply_declared_counts_skips_organization():
    """编制平台的数量由营×连×每连定死，不能被“N 架”再改一次。"""
    laydown = Laydown(
        scenario="编制",
        duration_sec=600.0,
        platforms=[
            P(name="red_tank", side="red", role="tank", domain="ground", count=9,
              org_unit="坦克", org_companies=3, org_per_unit=3,
              route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    build._apply_declared_counts(laydown, "红方 3 辆坦克")
    assert laydown.platforms[0].count == 9


def test_drop_relative_only_where_clause_authorizes():
    """混写需求里按小句授权：相对事实保留，绝对坐标平台的模型自造 relative 清掉。"""
    laydown = Laydown(
        scenario="混写",
        duration_sec=300.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              route=[W(lat=30.0, lon=120.0)],
              relative=RelativePlacement(anchor="blue_awacs", bearing_deg=45.0,
                                         distance_km=100.0)),
            P(name="blue_awacs", side="blue", role="awacs",
              route=[W(lat=31.0, lon=123.0)],
              relative=RelativePlacement(anchor="red_fighter", bearing_deg=45.0,
                                         distance_km=80.0)),
        ],
    )
    requirement = (
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，"
        "蓝方 1 架预警机在东北方向相距 80 公里"
    )
    build._drop_unrequested_relative(laydown, requirement)
    assert laydown.platforms[0].relative is None
    assert laydown.platforms[1].relative is not None


def test_apply_negations_removes_equipment_and_limits_fire():
    """“不携带雷达”要真的摘掉雷达，“只携带空空导弹”要收掉其它火力。"""
    laydown = Laydown(
        scenario="否定",
        duration_sec=180.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              equipment=["radar", "comm", "aam", "sam"],
              route=[W(lat=30.0, lon=120.0)]),
        ],
    )
    build._apply_negations(
        laydown, "红方 2 架战斗机只携带空空导弹、不携带雷达，仿真 180 秒"
    )
    equipment = laydown.platforms[0].equipment
    assert "radar" not in equipment
    assert "sam" not in equipment
    assert "aam" in equipment


def test_apply_negations_keeps_radar_when_only_limits_mission():
    """“只负责侦察”没有点名装备，不能把雷达一起收掉。"""
    laydown = Laydown(
        scenario="侦察",
        duration_sec=180.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              equipment=["radar", "aam"],
              route=[W(lat=30.0, lon=120.0)]),
        ],
    )
    build._apply_negations(laydown, "红方 2 架战斗机只负责侦察、不携带导弹")
    equipment = laydown.platforms[0].equipment
    assert "radar" in equipment
    assert "aam" not in equipment


def test_apply_ordinal_relative_binds_former_and_latter():
    """“前者在后方 100 公里”要绑到前一句先说的平台，锚点是后说的那个。"""
    laydown = Laydown(
        scenario="指代",
        duration_sec=240.0,
        platforms=[
            P(name="red_awacs", side="red", role="awacs",
              route=[W(lat=30.0, lon=120.0)]),
            P(name="red_fighter", side="red", role="fighter",
              route=[W(lat=30.2, lon=120.0), W(lat=30.2, lon=121.0)]),
        ],
    )
    build._apply_ordinal_relative(
        laydown, "红方 1 架预警机和 1 架战斗机，前者在后方 100 公里警戒，后者前出巡逻"
    )
    relative = laydown.platforms[0].relative
    assert relative is not None
    assert relative.anchor == "red_fighter"
    assert relative.distance_km == 100.0
    # 战斗机向东飞，“后方”就是正西 270°（大圆方位在等纬度上略有偏差）
    assert abs(relative.bearing_deg - 270.0) < 2.0


def test_apply_commander_hint_marks_named_role():
    """“其中一架预警机负责指挥”要把该平台标成指挥节点。"""
    laydown = Laydown(
        scenario="指挥",
        duration_sec=240.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              route=[W(lat=30.0, lon=120.0)]),
            P(name="red_awacs", side="red", role="awacs",
              route=[W(lat=30.0, lon=120.0)]),
        ],
    )
    build._apply_commander_hint(laydown, "红方 2 架战斗机和 1 架预警机巡逻，其中一架预警机负责指挥")
    assert laydown.platforms[1].commander is True


def test_organization_brigade_expands_to_three_levels():
    """“1 个装甲旅下辖 3 个营、每连 3 辆”要算出 27 辆并记下旅级营数。"""
    from afsim_lg.laydown.build import _organization_plans

    plans = _organization_plans(
        "红方 1 个装甲旅下辖 3 个坦克营，每连 3 辆，仿真 300 秒"
    )
    assert len(plans) == 1
    plan = plans[0]
    assert (plan.brigades, plan.battalions, plan.companies, plan.per_company) == (
        1, 3, 3, 3,
    )
    assert plan.battalions_per_brigade == 3
    assert plan.total == 27


def test_command_chain_brigade_has_one_root_per_brigade():
    """旅级编制每旅一个根，营长车报旅长车，非首营不再自立成根。"""
    from afsim_lg.laydown.render import command_chain_target

    laydown = Laydown(
        scenario="旅",
        duration_sec=300.0,
        platforms=[
            P(name="red_tank", side="red", role="tank", domain="ground", count=27,
              org_unit="装甲", org_companies=3, org_battalions=3, org_per_unit=3,
              route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    targets = [command_chain_target(laydown.platforms[0], i) for i in range(27)]
    assert targets[0] == ""
    assert targets.count("") == 1
    # 第 2、3 个营的营长车（下标 9、18）都报旅长车
    assert targets[9] == "red_tank_1"
    assert targets[18] == "red_tank_1"
    # 连长车报本营营长车，其余车辆报本连连长车
    assert targets[10] == "red_tank_10"
    assert targets[12] == "red_tank_10"


def test_wave_absolute_first_batch_offset_is_kept():
    """“第 1 批 30 秒、第 2 批 90 秒”要得到 30 秒偏移 + 60 秒间隔。"""
    from afsim_lg.laydown.render import instance_creation_sec

    plan = build._wave_plan(
        "红方 4 架战斗机分两批进入，第 1 批 30 秒入场、第 2 批 90 秒入场，仿真 300 秒"
    )
    assert plan.count == 2
    assert plan.start == 30.0
    assert plan.intervals == (60.0,)

    platform = P(name="red_fighter", side="red", role="fighter", count=4,
                 wave_count=2, wave_start_sec=30.0, wave_intervals=[60.0],
                 route=[W(lat=30.0, lon=120.0)])
    assert instance_creation_sec(platform, 0) == 30.0
    assert instance_creation_sec(platform, 2) == 90.0


def test_helicopter_ground_attack_gets_atgm():
    """武装直升机对地攻击要挂反坦克导弹，不能按空中平台兜底成 aam。"""
    laydown = Laydown(
        scenario="武直",
        duration_sec=300.0,
        platforms=[
            P(name="red_heli", side="red", role="helicopter", count=2,
              route=[W(lat=33.0, lon=118.0)]),
        ],
    )
    build._apply_fire_equipment(laydown, "红方 2 架武装直升机对地攻击装甲目标，仿真 300 秒")
    equipment = laydown.platforms[0].equipment
    assert "atgm" in equipment
    assert "aam" not in equipment


def test_submarine_depth_below_hundred_meters_is_valid():
    """"水下 120 米"是正常需求：深度不该把整份结构判非法。"""
    platform = P(
        name="blue_submarine",
        side="blue",
        role="submarine",
        domain="subsurface",
        route=[W(lat=30.0, lon=122.0, alt_m=-120.0)],
    )
    assert platform.route[0].alt_m == -120.0


def test_apply_declared_sides_moves_role_named_once():
    """“红方…另派 1 艘护卫舰”里的护卫舰只能属于红方，模型挂错也要改回来。"""
    laydown = Laydown(
        scenario="阵营",
        duration_sec=240.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=4,
              route=[W(lat=30.0, lon=120.0)]),
            P(name="blue_frigate", side="blue", role="frigate",
              route=[W(lat=30.0, lon=122.0)]),
        ],
    )
    build._apply_declared_sides(
        laydown,
        "红方 4 架战斗机分 2 批进入，每批间隔 40 秒，另派 1 艘护卫舰在 30 度北 122 度东海域",
    )
    frigate = laydown.platforms[1]
    assert frigate.side == "red"
    # 名字带阵营前缀时一起改，避免报告里出现“红方的 blue_xxx”
    assert frigate.name == "red_frigate"
    assert any("改判为 red" in note for note in laydown.auto_notes)


def test_apply_declared_sides_keeps_both_sides_when_role_repeats():
    """两方都有战斗机时，“只出现一次”不成立（实际出现两次），不能乱改。"""
    laydown = Laydown(
        scenario="双方",
        duration_sec=240.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter",
              route=[W(lat=30.0, lon=120.0)]),
            P(name="blue_fighter", side="blue", role="fighter",
              route=[W(lat=30.2, lon=120.4)]),
        ],
    )
    build._apply_declared_sides(laydown, "红方 1 架战斗机和蓝方 1 架战斗机接近")
    assert [p.side for p in laydown.platforms] == ["red", "blue"]


def test_apply_declared_positions_uses_each_clause():
    """三处坐标各归各的平台，不能把第一处复制给所有平台。"""
    laydown = Laydown(
        scenario="多坐标",
        duration_sec=600.0,
        platforms=[
            P(name="red_satellite", side="red", role="recon_satellite", domain="space",
              route=[W(lat=34.0, lon=119.0, alt_m=0.0)]),
            P(name="red_radar_station", side="red", role="radar_site", domain="ground",
              route=[W(lat=34.0, lon=119.0)]),
            P(name="blue_destroyer", side="blue", role="destroyer", domain="surface",
              route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    build._apply_declared_positions(
        laydown,
        "红方 1 颗侦察卫星在 34 度北 119 度东上空运行，另有 1 个地面雷达站在 "
        "34 度北 119 度东；蓝方 1 艘驱逐舰在 30 度北 123 度东，仿真 600 秒",
    )
    points = {p.name: (p.route[0].lat, p.route[0].lon) for p in laydown.platforms}
    assert points["red_radar_station"] == (34.0, 119.0)
    assert points["blue_destroyer"] == (30.0, 123.0)
    # 卫星星下点由 _apply_orbits 负责，这条规则不得改写
    assert points["red_satellite"] == (34.0, 119.0)


def test_apply_declared_positions_shifts_whole_route():
    """落位要整条航路平移，只改首点会把航向和巡逻闭环拉歪。"""
    laydown = Laydown(
        scenario="平移",
        duration_sec=180.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              route=[W(lat=31.0, lon=121.0, speed_kts=400.0),
                     W(lat=31.5, lon=121.5, speed_kts=400.0)]),
        ],
    )
    build._apply_declared_positions(
        laydown, "红方 2 架战斗机在 30 度北 120 度东空域向东飞行，仿真 180 秒"
    )
    route = laydown.platforms[0].route
    assert (round(route[0].lat, 6), round(route[0].lon, 6)) == (30.0, 120.0)
    assert (round(route[1].lat, 6), round(route[1].lon, 6)) == (30.5, 120.5)


def test_anchor_instance_index_is_fixed_by_schema():
    """锚点带实例序号时由模型校验器归一（这里守的是 schema 那一层）。"""
    laydown = Laydown(
        scenario="锚点",
        duration_sec=240.0,
        platforms=[
            P(name="red_destroyer", side="red", role="destroyer", count=2,
              route=[W(lat=30.0, lon=122.0)]),
            P(name="blue_submarine", side="blue", role="submarine",
              route=[W(lat=29.5, lon=122.0)],
              relative=RelativePlacement(anchor="red_destroyer_1", bearing_deg=180.0,
                                         distance_km=60.0)),
        ],
    )
    assert laydown.platforms[1].relative.anchor == "red_destroyer"


def test_normalize_anchors_rebinds_by_role_when_name_unknown():
    """锚点名对不上任何平台、但按角色只有一台候选时重绑；多台则不猜。"""
    laydown = Laydown(
        scenario="锚点",
        duration_sec=240.0,
        platforms=[
            P(name="red_ship_a", side="red", role="destroyer", count=2,
              route=[W(lat=30.0, lon=122.0)]),
            P(name="blue_submarine", side="blue", role="submarine",
              route=[W(lat=29.5, lon=122.0)],
              relative=RelativePlacement(anchor="red_destroyer_1", bearing_deg=180.0,
                                         distance_km=60.0)),
        ],
    )
    build._normalize_anchors(laydown)
    assert laydown.platforms[1].relative.anchor == "red_ship_a"
    assert any("重绑到唯一候选" in note for note in laydown.auto_notes)


def test_normalize_anchors_keeps_unknown_anchor():
    """真不存在的锚点不猜：留给语义检查报错，重试才有意义。"""
    laydown = Laydown(
        scenario="锚点",
        duration_sec=240.0,
        platforms=[
            P(name="blue_submarine", side="blue", role="submarine",
              route=[W(lat=29.5, lon=122.0)],
              relative=RelativePlacement(anchor="red_ghost_7", bearing_deg=180.0,
                                         distance_km=60.0)),
        ],
    )
    build._normalize_anchors(laydown)
    assert laydown.platforms[0].relative.anchor == "red_ghost_7"


def _chain_laydown() -> Laydown:
    """红方一个带数据链的雷达站，蓝方一架 30 km 外的战斗机。"""
    return Laydown(
        scenario="链路",
        duration_sec=240.0,
        platforms=[
            P(name="red_radar_station", side="red", role="radar_site",
              equipment=["radar", "comm"],
              route=[W(lat=34.0, lon=119.0)]),
            P(name="blue_fighter", side="blue", role="fighter",
              route=[W(lat=34.0, lon=119.32)]),
        ],
    )


def test_chain_checks_closed_when_sensor_reports_and_fires():
    """探测→上报→交战三段都有事件时，链路判闭合。"""
    laydown = _chain_laydown()
    laydown.platforms[0].equipment = ["radar", "comm", "sam"]
    routes = {p.name: p.route for p in laydown.platforms}
    evidence = {
        "detections_by_actor": {"red_radar_station": 6},
        "messages_by_actor": {"red_radar_station": 4},
        "fires_by_actor": {"red_radar_station": 2},
        "comm_delivery_ratio": 1.0,
    }
    checks = build._chain_checks(
        laydown, evidence, routes, "红方雷达站组网上报，指挥所共享航迹并发射导弹"
    )
    assert len(checks) == 1
    assert checks[0]["ok"] is True
    assert "探测 6 次" in checks[0]["detail"]


def test_chain_checks_names_missing_report_link():
    """有航迹却一条消息都没发：必须指名“上报”断掉，而不是整条链含糊通过。"""
    laydown = _chain_laydown()
    routes = {p.name: p.route for p in laydown.platforms}
    evidence = {
        "detections_by_actor": {"red_radar_station": 6},
        "messages_by_actor": {},
        "fires_by_actor": {},
        "comm_delivery_ratio": 0.0,
    }
    # 上报要验“发得出去、有对端收”：补一个同方指挥所构成两个节点
    laydown.platforms.append(
        P(name="red_command_post", side="red", role="command_post",
          equipment=["comm"], commander=True, route=[W(lat=34.0, lon=119.01)])
    )
    routes = {p.name: p.route for p in laydown.platforms}
    checks = build._chain_checks(
        laydown, evidence, routes, "红方雷达站探测后组网上报给指挥所"
    )
    assert len(checks) == 1
    assert checks[0]["ok"] is False
    assert "上报 0 条" in checks[0]["detail"]


def test_chain_checks_skipped_without_c2_request():
    """需求没提组网/指挥时不验链：纯火力场景由「火力交战」负责。"""
    laydown = _chain_laydown()
    routes = {p.name: p.route for p in laydown.platforms}
    evidence = {"detections_by_actor": {"red_radar_station": 1}}
    assert build._chain_checks(laydown, evidence, routes, "红方雷达站警戒，仿真 240 秒") == []


def test_chain_checks_skipped_when_enemy_out_of_range():
    """对端在探测范围外时探测为 0 是几何结果，不能判链路断。"""
    laydown = _chain_laydown()
    laydown.platforms[1].route = [W(lat=34.0, lon=124.0)]
    routes = {p.name: p.route for p in laydown.platforms}
    evidence = {"detections_by_actor": {}, "messages_by_actor": {}}
    assert build._chain_checks(laydown, evidence, routes, "红方雷达站组网") == []


def test_speed_events_parse_units_and_mach():
    """“第 180 秒加速到 900 公里/小时”与“0.9 马赫”都要能换回节。"""
    kmh = build._speed_events("第 180 秒加速到 900 公里/小时")
    assert kmh and kmh[0][0] == 180.0
    assert abs(kmh[0][1] - 900 / 1.852) < 0.2
    mach = build._speed_events("第 2 分钟后减速到 0.9 马赫")
    assert mach and mach[0][0] == 120.0
    assert abs(mach[0][1] - 0.9 * build.MACH_TO_KTS) < 0.2


def test_apply_speed_events_inserts_point_at_time():
    """按“起始速度 × 时刻”算出插入点：180 s × 432 kt ≈ 40 km。"""
    laydown = Laydown(
        scenario="变速",
        duration_sec=300.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              route=[W(lat=30.0, lon=120.0, speed_kts=432.0),
                     W(lat=30.0, lon=121.0, speed_kts=432.0)]),
        ],
    )
    build._apply_speed_events(laydown, "红方 2 架战斗机第 180 秒加速到 900 公里/小时")
    route = laydown.platforms[0].route
    assert len(route) == 3
    assert abs(route[0].speed_kts - 432.0) < 0.1
    assert abs(route[1].speed_kts - 486.0) < 0.1
    # 后续点沿用新速度，否则下一段又退回旧值
    assert abs(route[2].speed_kts - 486.0) < 0.1
    assert 0.40 < route[1].lon - 120.0 < 0.43


def test_speed_event_extends_short_route_and_is_idempotent():
    requirement = (
        "红方 1 架战斗机以 900 公里/小时速度在 30 度北 120 度东空域向东飞行，"
        "第 120 秒减速到 0.8 马赫，仿真 240 秒"
    )
    spec = _spec(requirement)
    laydown = Laydown(
        duration_sec=240.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=486.0),
                    W(lat=30.0, lon=120.2, alt_m=8000, speed_kts=420.0),
                ],
            )
        ],
    )

    run_pipeline(laydown, spec)
    first = laydown.model_dump()
    run_pipeline(laydown, spec)

    assert laydown.model_dump() == first
    route = laydown.platforms[0].route
    assert len(route) == 4
    event_distance = 0.0
    for head, tail in zip(route, route[1:]):
        event_distance += _point_distance(head.lat, head.lon, tail.lat, tail.lon)
        if tail.speed_kts == pytest.approx(458.4):
            break
    expected_distance = 486.0 * 1.852 / 3600.0 * 120.0
    assert event_distance == pytest.approx(expected_distance, abs=0.01)
    checks = build._speed_event_checks(spec, laydown)
    assert checks and checks[0]["ok"] is True


@pytest.mark.parametrize(
    "event_text,seconds,expected",
    [
        ("第 180 秒加速到 900 km/h", 180.0, 486.0),
        ("第 2 分钟后减速到 0.9 马赫", 120.0, 515.7),
        ("第 90 秒后提速到 18 节", 90.0, 18.0),
        ("120 秒后减速到 900 公里每小时", 120.0, 486.0),
    ],
    ids=["kmh", "mach", "knots", "kmh-chinese"],
)
def test_speed_events_spec_ignores_raw_and_matches_legacy(event_text, seconds, expected):
    """马赫/节/公里每小时变速只读 Spec，插点、速度传播与事件文案不变。"""
    requirement = f"红方 1 架战斗机{event_text}"
    spec = _spec(requirement).model_copy(
        update={"raw": "蓝方战斗机第 1 秒减速到 1 马赫"}
    )
    base = Laydown(
        platforms=[
            P(
                name="red_fighter", side="red", role="fighter",
                route=[
                    W(lat=30.0, lon=120.0, speed_kts=432.0),
                    W(lat=30.0, lon=121.0, speed_kts=432.0),
                ],
            ),
            P(
                name="blue_fighter", side="blue", role="fighter",
                route=[
                    W(lat=30.5, lon=120.5, speed_kts=432.0),
                    W(lat=30.5, lon=121.5, speed_kts=432.0),
                ],
            ),
        ]
    )
    legacy = base.model_copy(deep=True)
    actual = base.model_copy(deep=True)

    build._apply_speed_events(legacy, requirement)
    _apply_speed_events_spec(actual, spec)

    assert actual.model_dump() == legacy.model_dump()
    route = actual.platforms[0].route
    assert len(route) == 3
    assert route[0].speed_kts == 432.0
    assert route[1].speed_kts == pytest.approx(expected)
    assert route[2].speed_kts == pytest.approx(expected)
    assert len(actual.platforms[1].route) == 2
    assert actual.auto_notes == [
        f"red_fighter 按需求“{event_text}”在 {seconds:g} s 处改为 {expected:g} kt"
    ]


def test_speed_event_checks_flags_missing_change():
    """航路里根本没有新速度时要判失败，而不是静默通过。"""
    laydown = Laydown(
        scenario="变速",
        duration_sec=300.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter",
              route=[W(lat=30.0, lon=120.0, speed_kts=432.0),
                     W(lat=30.0, lon=121.0, speed_kts=432.0)]),
        ],
    )
    checks = build._speed_event_checks(
        _spec("红方 1 架战斗机第 180 秒加速到 900 公里/小时"), laydown
    )
    assert checks and checks[0]["ok"] is False
    assert "没有 486" in checks[0]["detail"]


def test_complete_declared_units_splits_merged_models():
    """模型把“2 架歼-20 + 2 架歼-16”并成一条 4 架声明时，按需求拆成两条。"""
    laydown = Laydown(
        scenario="并型",
        duration_sec=240.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=4,
              route=[W(lat=34.0, lon=119.6)]),
            P(name="blue_fighter", side="blue", role="fighter", count=2,
              route=[W(lat=34.0, lon=120.2)]),
        ],
    )
    build._complete_declared_units(
        laydown,
        "红方 2 架歼-20 和 2 架歼-16 在 34 度北 119.6 度东空域巡逻，"
        "蓝方 2 架 F-35A 从 40 公里外接近，仿真 240 秒",
    )
    red = [p for p in laydown.platforms if p.side == "red"]
    models = sorted((p.model, p.count) for p in red)
    # 两个型号各 2 架，总数仍是 4
    assert models == [("j16", 2), ("j20", 2)]
    assert sum(p.count for p in red) == 4
    blue = [p for p in laydown.platforms if p.side == "blue"]
    assert [p.model for p in blue] == ["f35a"]


def test_complete_declared_units_creates_missing_role():
    """模型把“雷达站和电子战飞机”并成一台时，按需求补出缺的那个角色。"""
    laydown = Laydown(
        scenario="并台",
        duration_sec=120.0,
        platforms=[
            P(name="red_radar_station", side="red", role="radar_site",
              route=[W(lat=34.0, lon=119.0)]),
            P(name="blue_fighter", side="blue", role="fighter",
              route=[W(lat=34.0, lon=120.0)]),
        ],
    )
    build._complete_declared_units(
        laydown, "红方 1 个地面雷达站和 1 架电子战飞机，蓝方 1 架战斗机接近，仿真 120 秒"
    )
    roles = [p.role for p in laydown.platforms if p.side == "red"]
    assert "ew_aircraft" in roles
    created = next(p for p in laydown.platforms if p.role == "ew_aircraft")
    assert created.count == 1
    # 位置对齐同方参考平台，但不与原平台完全重叠
    assert created.route and (created.route[0].lon - 119.0) > 0.0


def test_complete_declared_units_recovers_invalid_role_from_equipment():
    requirement = "红方 2 辆火箭炮在 34 度北 119 度东，蓝方 1 个指挥所在 25 公里外，射程 30 公里，仿真 300 秒"
    laydown = Laydown(
        scenario="非法火箭炮角色",
        duration_sec=300.0,
        platforms=[
            P(
                name="red_rocket",
                side="red",
                role="rocket",
                domain="surface",
                count=2,
                equipment=["rocket"],
                route=[W(lat=34.0, lon=119.0)],
            ),
            P(
                name="blue_command_post",
                side="blue",
                role="command_post",
                domain="ground",
                count=1,
                route=[W(lat=34.2, lon=119.0)],
            ),
        ],
    )

    geometry_rules._complete_declared_units_spec(laydown, _spec(requirement))

    assert len(laydown.platforms) == 2
    red = next(item for item in laydown.platforms if item.side == "red")
    assert red.name == "red_rocket"
    assert red.role == "mlrs"
    assert red.domain == "ground"
    assert red.count == 2
    assert not any(item.name == "red_mlrs" for item in laydown.platforms)


def test_complete_declared_units_is_noop_when_declared():
    """模型已经按需求输出过的单元不能重复补。"""
    laydown = Laydown(
        scenario="齐全",
        duration_sec=240.0,
        platforms=[
            P(name="red_j20", side="red", role="fighter", model="j20", count=2,
              route=[W(lat=34.0, lon=119.6)]),
        ],
    )
    before = len(laydown.platforms)
    build._complete_declared_units(laydown, "红方 2 架歼-20 在 34 度北 119.6 度东")
    assert len(laydown.platforms) == before


def test_complete_declared_units_skips_organization():
    """编制展开的车辆数量由营×连×每连定死，补一台就把编成算错。"""
    laydown = Laydown(
        scenario="编制",
        duration_sec=600.0,
        platforms=[
            P(name="red_tank", side="red", role="tank", domain="ground", count=9,
              org_unit="装甲", org_companies=3, org_per_unit=3,
              route=[W(lat=34.0, lon=119.0)]),
        ],
    )
    build._complete_declared_units(laydown, "红方 3 辆坦克在 34 度北 119 度东")
    assert len(laydown.platforms) == 1
    assert laydown.platforms[0].count == 9


def test_avoid_formation_overlap_pushes_target_out():
    """8 辆坦克按 1 km 展开会盖住 3 km 外的目标，外推后最近一对应达到需求距离。"""
    laydown = Laydown(
        scenario="展开避让",
        duration_sec=300.0,
        platforms=[
            P(name="red_tank", side="red", role="tank", domain="ground", count=8,
              spacing_km=1.0, spacing_bearing_deg=90.0,
              route=[W(lat=34.0, lon=119.0)]),
            P(name="blue_post", side="blue", role="observation_post", domain="ground",
              route=[W(lat=34.0, lon=119.033)]),
        ],
    )
    build._avoid_formation_overlap(
        laydown,
        "红方 2 个坦克连，每连 4 辆坦克在 34 度北 119 度东；蓝方 1 个观通站在"
        "正东方向 3 公里外，仿真 300 秒",
    )
    from afsim_lg.laydown.render import resolve_routes

    routes = resolve_routes(laydown)
    points = build._instance_points(laydown, routes)
    nearest = min(
        build._point_distance(a[2], a[3], b[2], b[3])
        for i, a in enumerate(points)
        for b in points[i + 1 :]
        if a[0] != b[0]
    )
    assert nearest >= 2.9
    assert any("整体外推" in note for note in laydown.auto_notes)


def test_engagement_geometry_builds_head_on_when_no_bearing():
    """需求只给射程不给方位时，把目标摆进射程并让双方相向。"""
    laydown = Laydown(
        scenario="交战几何",
        duration_sec=240.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              equipment=["aam", "radar", "comm"], weapon_range_km=60.0,
              route=[W(lat=30.0, lon=120.0, speed_kts=400.0),
                     W(lat=30.3, lon=120.2)]),
            P(name="blue_fighter", side="blue", role="fighter", count=2,
              equipment=["aam", "radar", "comm"],
              route=[W(lat=30.0, lon=120.4, speed_kts=400.0),
                     W(lat=30.3, lon=120.6)]),
        ],
    )
    build._apply_engagement_geometry(
        laydown,
        "红方 2 架战斗机携带 4 枚空空导弹，射程 60 公里，在 30 度北 120 度东空域；"
        "蓝方 2 架战斗机在同一空域活动，仿真 240 秒",
    )
    red, blue = laydown.platforms
    distance = build._point_distance(
        red.route[0].lat, red.route[0].lon, blue.route[0].lat, blue.route[0].lon
    )
    assert abs(distance - 36.0) < 0.5
    # 相向：红机朝西、蓝机朝东，两条航路方向相反
    red_bearing = build._point_bearing(
        red.route[0].lat, red.route[0].lon, red.route[1].lat, red.route[1].lon
    )
    blue_bearing = build._point_bearing(
        blue.route[0].lat, blue.route[0].lon, blue.route[1].lat, blue.route[1].lon
    )
    delta = abs((red_bearing - blue_bearing) % 360.0)
    assert abs(delta - 180.0) < 5.0


def test_engagement_geometry_keeps_explicit_heading():
    """需求写了“朝东飞行”时只调距离，不能把航向改成相向。"""
    laydown = Laydown(
        scenario="交战几何",
        duration_sec=240.0,
        platforms=[
            P(name="red_fighter", side="red", role="fighter", count=2,
              equipment=["aam"], weapon_range_km=60.0,
              route=[W(lat=30.0, lon=120.0, speed_kts=400.0),
                     W(lat=30.3, lon=120.2)]),
            P(name="blue_fighter", side="blue", role="fighter", count=2,
              equipment=["aam"],
              route=[W(lat=30.0, lon=120.4, speed_kts=400.0),
                     W(lat=30.3, lon=120.6)]),
        ],
    )
    build._apply_engagement_geometry(
        laydown,
        "红方 2 架战斗机携带空空导弹，射程 60 公里，朝东飞行；"
        "蓝方 2 架战斗机接近，仿真 240 秒",
    )
    red = laydown.platforms[0]
    bearing = build._point_bearing(
        red.route[0].lat, red.route[0].lon, red.route[1].lat, red.route[1].lon
    )
    assert abs(bearing - 90.0) > 30.0 or len(red.route) == 2


@pytest.mark.parametrize(
    "apply",
    [
        lambda laydown, requirement, spec: geometry_rules._apply_engagement_geometry(
            laydown, requirement
        ),
        lambda laydown, requirement, spec: geometry_rules._apply_engagement_geometry_spec(
            laydown, spec
        ),
    ],
    ids=["legacy", "spec"],
)
def test_engagement_geometry_skips_when_both_sides_have_explicit_points(apply):
    """双方都有明确坐标时，交战几何不得再挪位置或改航向。"""
    requirement = (
        "红方 1 架战斗机在北纬 30 度 15 分 00 秒、"
        "东经 120 度 00 分 00 秒空域；"
        "蓝方 1 架战斗机在北纬 30 度 30 分 00 秒、"
        "东经 120 度 30 分 00 秒空域，"
        "红方发现目标后开火，仿真 300 秒"
    )
    spec = _spec(requirement)
    laydown = Laydown(
        scenario="坐标优先",
        duration_sec=300.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                count=1,
                equipment=["radar", "aam", "comm"],
                weapon_range_km=80.0,
                route=[W(lat=30.25, lon=120.0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                role="fighter",
                count=1,
                equipment=["radar", "comm"],
                route=[W(lat=30.5, lon=120.5)],
            ),
        ],
    )

    apply(laydown, requirement, spec)

    red, blue = laydown.platforms
    assert red.route[0].lat == pytest.approx(30.25)
    assert red.route[0].lon == pytest.approx(120.0)
    assert blue.route[0].lat == pytest.approx(30.5)
    assert blue.route[0].lon == pytest.approx(120.5)
    assert any("跳过交战几何归一化" in note for note in laydown.auto_notes)


def test_explicit_heading_spec_expands_single_point_and_aligns_two_point_route_idempotently():
    """route_only 方向词应展开单点舰船/对齐双点航向，保持幂等且不覆盖三点用户航路。"""
    ship_req = "红方 1 艘驱逐舰在 30 度北 122 度东向北航行，仿真 120 秒"
    ship_laydown = Laydown(
        duration_sec=120.0,
        platforms=[
            P(
                name="red_destroyer",
                side="red",
                role="destroyer",
                domain="surface",
                route=[W(lat=30.0, lon=122.0, alt_m=0.0)],
            )
        ],
    )
    ship_spec = _spec(ship_req)
    geometry_rules._apply_explicit_heading_spec(ship_laydown, ship_spec)
    ship = ship_laydown.platforms[0]
    assert ship.heading_deg is None
    assert len(ship.route) == 2
    assert ship.route[0].speed_kts == 16.0
    assert abs(_point_bearing(ship.route[0].lat, ship.route[0].lon, ship.route[1].lat, ship.route[1].lon)) < 1.0

    # 二点航向错误时对齐正西，且再次执行幂等
    air_req = "红方 1 架战斗机向西飞行，仿真 180 秒"
    air_laydown = Laydown(
        duration_sec=180.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                domain="air",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0),
                    W(lat=30.0, lon=120.3, alt_m=8000.0),
                ],
            )
        ],
    )
    air_spec = _spec(air_req)
    geometry_rules._apply_explicit_heading_spec(air_laydown, air_spec)
    first_dump = air_laydown.model_dump()
    assert air_laydown.platforms[0].heading_deg is None
    assert abs(_point_bearing(
        air_laydown.platforms[0].route[0].lat,
        air_laydown.platforms[0].route[0].lon,
        air_laydown.platforms[0].route[1].lat,
        air_laydown.platforms[0].route[1].lon,
    ) - 270.0) < 1.0
    geometry_rules._apply_explicit_heading_spec(air_laydown, air_spec)
    assert air_laydown.model_dump() == first_dump

    # 三点用户路径不得被方向词覆盖
    three_pt_laydown = Laydown(
        duration_sec=180.0,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                role="fighter",
                domain="air",
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0),
                    W(lat=30.2, lon=120.2, alt_m=8000.0),
                    W(lat=30.4, lon=120.4, alt_m=8000.0),
                ],
            )
        ],
    )
    before_three = three_pt_laydown.model_dump()
    geometry_rules._apply_explicit_heading_spec(three_pt_laydown, air_spec)
    assert three_pt_laydown.model_dump() == before_three


def test_semantic_problem_allows_helicopter_atgm_and_non_prompt_curated_model():
    """武装直升机挂反坦克导弹不强制地面 atgm 车；非 prompt 19 型允许由后置补全回填。"""
    from afsim_lg.laydown import parse as parse_mod

    heli_laydown = Laydown(
        platforms=[
            P(name="red_heli", side="red", role="helicopter", model="z10", domain="air", count=2, equipment=["eoir", "atgm"]),
            P(name="blue_tank", side="blue", role="tank", model="m1a2", domain="ground", count=2, equipment=["gun"]),
        ]
    )
    assert parse_mod._semantic_problem(
        heli_laydown,
        "红方 2 架直-10武装直升机搭载光电和反坦克导弹执行对地攻击，蓝方 2 辆 M1A2主战坦克部署，仿真 240 秒",
    ) == ""

    kj600_laydown = Laydown(
        platforms=[
            P(name="red_awacs", side="red", role="awacs", domain="air", count=1, equipment=["radar", "comm"]),
            P(name="blue_awacs", side="blue", role="awacs", domain="air", model="e2d", count=1, equipment=["radar", "comm"]),
        ]
    )
    assert parse_mod._semantic_problem(
        kj600_laydown,
        "我方 1 架空警-600在 23.8 度北 121.6 度东巡逻，敌方 1 架 E-2D 预警机警戒，仿真 300 秒",
    ) == ""


def test_p1_sar_sanitize_multi_anchor_geometry_and_j16d_dedup():
    """#47 SAR->radar、#51/#53 多锚点与同阵营几何、#87 歼-16D 不重复生成战机。"""
    from afsim_lg.acceptance.geometry_checks import _geometry_checks
    from afsim_lg.laydown import parse as parse_mod
    from afsim_lg.laydown.pipeline import run_pipeline
    from afsim_lg.laydown.render import resolve_routes

    # #47
    sanitized = parse_mod._sanitize_payload(
        {"platforms": [{"name": "blue_awacs", "side": "blue", "role": "awacs", "equipment": ["eoir", "sar"]}]}
    )
    assert sanitized["platforms"][0]["equipment"] == ["eoir", "radar"]

    # #51
    req51 = "红方 2 架战斗机在 30.0 度北 120.0 度东空域巡逻，红方 1 架预警机在其正北 80 公里处盘旋警戒，蓝方 2 架战斗机在红方战斗机正西 70 公里处向东接近，仿真 300 秒"
    l51 = Laydown(
        platforms=[
            P(name="red_fighter", side="red", role="fighter", domain="air", count=2, route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)]),
            P(name="blue_fighter", side="blue", role="fighter", domain="air", count=2, route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=420)]),
            P(name="red_awacs", side="red", role="awacs", domain="air", count=1, relative={"anchor": "blue_fighter", "bearing_deg": 0, "distance_km": 80}, route=[W(lat=30.0, lon=120.0, alt_m=10000, speed_kts=350)]),
        ]
    )
    s51 = _spec(req51)
    run_pipeline(l51, s51)
    g51 = _geometry_checks(s51, l51, resolve_routes(l51))
    assert all(c["ok"] for c in g51), g51

    # #53
    req53 = "红方 1 个雷达站在 33.0 度北 119.0 度东部署，红方 1 辆红旗-16B 防空发射车在其正南 20 公里处警戒，红方 1 个电子对抗站在西南 35 公里处展开干扰，仿真 300 秒"
    l53 = Laydown(
        platforms=[
            P(name="red_radar", side="red", role="radar_site", domain="ground", route=[W(lat=33.0, lon=119.0)]),
            P(name="red_sam", side="red", role="sam_site", domain="ground", model="hq16b", route=[W(lat=33.0, lon=119.0)]),
            P(name="red_ew", side="red", role="ew_station", domain="ground", route=[W(lat=33.0, lon=119.0)]),
        ]
    )
    s53 = _spec(req53)
    run_pipeline(l53, s53)
    g53 = _geometry_checks(s53, l53, resolve_routes(l53))
    assert all(c["ok"] for c in g53), g53

    # #87 J-16D dedup
    req87 = "蓝方 1 个电子对抗站在 31.0 度北 121.0 度东干扰，红方 2 架歼-16D 携带反辐射导弹从正西 38 公里外接近，仿真 300 秒"
    l87 = Laydown(
        platforms=[
            P(name="blue_ew", side="blue", role="ew_station", domain="ground", route=[W(lat=31.0, lon=121.0)]),
            P(name="red_fighter", side="red", role="fighter", domain="air", model="j16", count=2, route=[W(lat=31.0, lon=120.6, alt_m=6000, speed_kts=450)]),
        ]
    )
    s87 = _spec(req87)
    geometry_rules._complete_declared_units_spec(l87, s87)
    assert len(l87.of_side("red")) == 1
    assert l87.of_side("red")[0].role == "ew_aircraft"
    assert l87.of_side("red")[0].model == "j16d"


def test_p2_parse_fallback_completes_missing_comm_recipient_and_warns_excess_platforms():
    """隐式指挥所由兜底补齐；超额多生平台在验收中记 warning。"""
    from afsim_lg.acceptance.requirement_checks import _requirement_checks
    from afsim_lg.laydown import parse as parse_mod

    req98 = "红方 1 个观通站在 24.5 度北 118.8 度东岸基部署，每隔 45 秒向红方指挥所发送一次海面态势摘要，蓝方 1 艘 Type 071 船坞登陆舰航行，仿真 300 秒"
    spec98 = _spec(req98)
    incomplete = {
        "platforms": [
            {"name": "red_obs", "side": "red", "role": "observation_post", "domain": "ground", "count": 1, "commander": True, "route": [{"lat": 24.5, "lon": 118.8}]},
            {"name": "blue_lpd", "side": "blue", "role": "amphibious", "domain": "surface", "count": 1, "commander": True, "route": [{"lat": 24.5, "lon": 119.2}]},
        ]
    }
    class _Gateway:
        def structured(self, *args, **kwargs):
            return {
                "platforms": [
                    dict(item) for item in incomplete["platforms"]
                ]
            }

    laydown98, err98 = parse_mod.parse_laydown(req98, gateway=_Gateway(), spec=spec98)
    assert err98 == "", err98
    assert any(p.side == "red" and p.role == "command_post" for p in laydown98.platforms)

    req_excess = "红方 1 架预警机在 30 度北 120 度东巡逻，蓝方 1 架预警机警戒，仿真 300 秒"
    spec_excess = _spec(req_excess)
    laydown_excess = Laydown(
        platforms=[
            P(name="red_awacs", side="red", role="awacs", domain="air", count=1, route=[W(lat=30, lon=120)]),
            P(name="red_extra", side="red", role="fighter", domain="air", count=1, route=[W(lat=30.1, lon=120)]),
            P(name="blue_awacs", side="blue", role="awacs", domain="air", count=1, route=[W(lat=30, lon=121)]),
        ]
    )
    rchecks = _requirement_checks(spec_excess, laydown_excess)
    assert any(c["name"] == "平台数量" and c.get("severity") == "warning" for c in rchecks), rchecks
