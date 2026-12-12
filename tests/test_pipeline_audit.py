"""M2.3 规则流水线只读审计、确定性、幂等性与边界测试。"""

from __future__ import annotations

import json
from pathlib import Path

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.pipeline import PIPELINE, PASSES, SEED_FIELDS, Pass, run_pipeline
from afsim_lg.laydown.pipeline_audit import (
    KNOWN_MULTI_WRITES,
    PASS_TEST_REFS,
    audit_pipeline_dynamic,
    audit_pipeline_static,
    build_dependency_table,
    check_determinism,
    check_idempotency,
    export_dependency_table,
    load_golden_cases,
    map_changed_path_to_fields,
)
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

ROOT = Path(__file__).resolve().parents[1]

# 首次实测 34 份 golden 样例时暴露的 4 项 Pass.writes 漏标（§6.3 先作为只读提示观察，
# 不在 M2.3 修改 pipeline.py 声明，若后续补全 writes 或新增漏标应同步更新此基线）。
KNOWN_GOLDEN_UNDECLARED_PAIRS = {
    ("apply_formation_shape", ("formation",)),
    ("avoid_formation_overlap", ("relative",)),
    ("normalize_headings", ("route",)),
    ("normalize_headings", ("speed", "route")),
    ("project_v2_entities", ("missions",)),
}


def _spec(requirement: str):
    spec, err = extract_requirement_spec(requirement)
    assert err == ""
    return spec


def _air_patrol_laydown() -> Laydown:
    return Laydown(
        scenario="纯空中双机巡逻",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar", "comm", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar"],
                route=[Waypoint(lat=30.0, lon=120.6, alt_m=8000.0, speed_kts=420.0)],
            ),
        ],
    )


def _sea_laydown() -> Laydown:
    return Laydown(
        scenario="海面双舰巡逻",
        duration_sec=300.0,
        platforms=[
            PlatformSpec(
                name="red_destroyer",
                side="red",
                domain="surface",
                role="destroyer",
                count=1,
                commander=True,
                equipment=["radar", "sam"],
                route=[Waypoint(lat=26.5, lon=123.5, alt_m=0.0, speed_kts=22.0)],
            ),
            PlatformSpec(
                name="blue_frigate",
                side="blue",
                domain="surface",
                role="frigate",
                count=1,
                commander=True,
                equipment=["radar"],
                route=[Waypoint(lat=26.8, lon=124.0, alt_m=0.0, speed_kts=20.0)],
            ),
        ],
    )


def _formation_laydown() -> Laydown:
    return Laydown(
        scenario="四机编队",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=4,
                commander=True,
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=2,
                commander=True,
                equipment=["radar"],
                route=[Waypoint(lat=30.0, lon=120.8, alt_m=8000.0, speed_kts=420.0)],
            ),
        ],
    )


def _orbit_laydown() -> Laydown:
    return Laydown(
        scenario="卫星过顶",
        duration_sec=600.0,
        platforms=[
            PlatformSpec(
                name="red_sat",
                side="red",
                domain="space",
                role="satellite",
                count=1,
                commander=True,
                equipment=["eoir"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=0.0)],
            ),
            PlatformSpec(
                name="blue_ship",
                side="blue",
                domain="surface",
                role="destroyer",
                count=1,
                commander=True,
                equipment=["radar"],
                route=[Waypoint(lat=26.5, lon=123.5, alt_m=0.0, speed_kts=20.0)],
            ),
        ],
    )


def _noop(_laydown: Laydown, _spec) -> None:
    return None


def test_dependency_table_covers_pipeline_and_serializes_deterministically() -> None:
    table = build_dependency_table()
    assert len(table) == len(PIPELINE) == 40
    assert tuple(entry.name for entry in table) == PIPELINE
    assert [entry.index for entry in table] == list(range(1, 41))

    exported_a = export_dependency_table()
    exported_b = export_dependency_table()
    assert exported_a == exported_b
    dumped_a = json.dumps(exported_a, ensure_ascii=False, sort_keys=True, allow_nan=False)
    dumped_b = json.dumps(exported_b, ensure_ascii=False, sort_keys=True, allow_nan=False)
    assert dumped_a == dumped_b
    assert exported_a["pass_count"] == 40
    assert exported_a["pipeline"] == list(PIPELINE)

    for pass_name, refs in PASS_TEST_REFS.items():
        assert pass_name in PASSES
        assert refs, f"{pass_name} 缺少测试引用"
        for rel in refs:
            assert (ROOT / rel).is_file(), f"测试引用不存在：{rel}"


def test_static_audit_passes_on_real_pipeline() -> None:
    report = audit_pipeline_static()
    assert report.ok is True
    assert report.errors == ()
    assert report.unclassified_multi_writers == ()
    assert {item.field for item in report.multi_writers} == set(KNOWN_MULTI_WRITES)
    payload = report.as_dict()
    assert payload["ok"] is True
    assert payload["errors"] == []


def test_static_audit_detects_contract_violations_and_multi_writes() -> None:
    def _synth_pass(
        name: str,
        kind: str = "FIELD",
        *,
        reads: tuple[str, ...] = (),
        writes: tuple[str, ...] = ("route",),
        after: tuple[str, ...] = (),
    ) -> Pass:
        return Pass(name, kind, frozenset(reads), frozenset(writes), _noop, after)  # type: ignore[arg-type]

    # 1. after 指向不存在、靠后、自身；IDENTITY 出现在非 IDENTITY 之后
    bad_order = {
        "first_struct": _synth_pass("first_struct", "STRUCT", writes=("route",)),
        "late_id": _synth_pass("late_id", "IDENTITY", writes=("role",), after=("missing_p", "later_p")),
        "later_p": _synth_pass("later_p", "FIELD", writes=("heading",), after=("later_p",)),
    }
    order_report = audit_pipeline_static(bad_order, frozenset())
    assert order_report.ok is False
    assert any("IDENTITY 必须全部前导" in err for err in order_report.errors)
    assert any("after 依赖 missing_p 不存在" in err for err in order_report.errors)
    assert any("after 依赖 later_p 不在更早位置" in err for err in order_report.errors)

    # 2. reads 缺少来源、空 writes、键名不一致
    bad_fields = {
        "wrong_key": _synth_pass("real_name", "IDENTITY", reads=("unknown_seed",), writes=()),
    }
    field_report = audit_pipeline_static(bad_fields, frozenset())
    assert field_report.ok is False
    assert any("映射键与 Pass.name" in err for err in field_report.errors)
    assert any("writes 不能为空" in err for err in field_report.errors)
    assert any("unknown_seed" in err for err in field_report.errors)

    # 3. 多写区分：已登记 vs 未登记（只进 advisories，不计入 errors）
    multi = {
        "p1": _synth_pass("p1", "IDENTITY", writes=("route", "custom_slot")),
        "p2": _synth_pass("p2", "FIELD", writes=("route", "custom_slot"), after=("p1",)),
    }
    multi_report = audit_pipeline_static(multi, frozenset(), known_multi_writes={"route": "已知接力"})
    assert multi_report.ok is True
    assert [item.field for item in multi_report.unclassified_multi_writers] == ["custom_slot"]
    assert any("custom_slot" in msg for msg in multi_report.advisories)


def test_dynamic_audit_catches_undeclared_write_on_synthetic_fixture() -> None:
    def _mutating_heading(laydown: Laydown, _spec) -> None:
        laydown.platforms[0].heading_deg = 90.0

    passes = {
        "sneaky": Pass(
            "sneaky",
            "IDENTITY",
            frozenset({"platforms"}),
            frozenset({"role"}),
            _mutating_heading,
        )
    }
    laydown = _air_patrol_laydown()
    spec = _spec("红方 1 架战斗机巡逻")

    report = audit_pipeline_dynamic([("synth", laydown, spec)], passes=passes)
    assert report.triggered_passes == ("sneaky",)
    assert len(report.undeclared_writes) == 1
    finding = report.undeclared_writes[0]
    assert finding.pass_name == "sneaky"
    assert finding.mapped_fields == ("heading",)
    assert "heading" in finding.path
    # 不得修改调用方传入的 laydown
    assert laydown.platforms[0].heading_deg is None


def test_dynamic_audit_on_golden_cases_stays_within_known_advisories() -> None:
    cases = load_golden_cases()
    assert len(cases) == 34

    report = audit_pipeline_dynamic(cases)
    assert report.case_count == 34
    assert len(report.triggered_passes) >= 10
    observed_pairs = {(item.pass_name, item.mapped_fields) for item in report.undeclared_writes}
    assert observed_pairs <= KNOWN_GOLDEN_UNDECLARED_PAIRS
    assert observed_pairs == KNOWN_GOLDEN_UNDECLARED_PAIRS
    assert map_changed_path_to_fields("platforms[0].route[1].speed_kts") == ("speed", "route")
    assert map_changed_path_to_fields("groups[0].members[0]") == ("groups",)


def test_representative_cases_are_deterministic_and_golden_idempotent() -> None:
    representative = [
        ("air", _air_patrol_laydown(), _spec("红方 1 架战斗机巡逻，蓝方 1 架战斗机接近，仿真 180 秒")),
        ("sea", _sea_laydown(), _spec("红方 1 艘驱逐舰在东海海域巡逻，蓝方 1 艘护卫舰警戒，仿真 300 秒")),
        ("formation", _formation_laydown(), _spec("红方 4 架战斗机楔形编队间隔 5 公里，蓝方 2 架战斗机接近，仿真 180 秒")),
        ("orbit", _orbit_laydown(), _spec("红方 1 颗侦察卫星 500 公里轨道过顶，蓝方 1 艘驱逐舰警戒，仿真 600 秒")),
        (
            "wave_speed",
            _air_patrol_laydown(),
            _spec("红方 2 架战斗机分 2 批间隔 60 秒以 500 节进场，蓝方 1 架战斗机接近，仿真 300 秒"),
        ),
        (
            "org",
            Laydown(
                scenario="合成营",
                duration_sec=240.0,
                platforms=[
                    PlatformSpec(
                        name="red_tank",
                        side="red",
                        domain="ground",
                        role="tank",
                        count=4,
                        commander=True,
                        route=[Waypoint(lat=31.0, lon=118.0, alt_m=0.0)],
                    ),
                    PlatformSpec(
                        name="blue_tank",
                        side="blue",
                        domain="ground",
                        role="tank",
                        count=2,
                        commander=True,
                        route=[Waypoint(lat=31.2, lon=118.2, alt_m=0.0)],
                    ),
                ],
            ),
            _spec("红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克；蓝方 2 辆坦克警戒，仿真 240 秒"),
        ),
        (
            "iads",
            Laydown(
                scenario="IADS 防空链",
                duration_sec=300.0,
                platforms=[
                    PlatformSpec(
                        name="red_sam",
                        side="red",
                        domain="ground",
                        role="sam",
                        count=1,
                        commander=True,
                        equipment=["radar", "sam"],
                        route=[Waypoint(lat=30.0, lon=120.0, alt_m=0.0)],
                    ),
                    PlatformSpec(
                        name="blue_fighter",
                        side="blue",
                        domain="air",
                        role="fighter",
                        count=1,
                        commander=True,
                        equipment=["radar"],
                        route=[Waypoint(lat=30.3, lon=120.4, alt_m=8000.0, speed_kts=420.0)],
                    ),
                ],
            ),
            _spec("红方部署 1 座预警雷达、1 座搜索雷达、1 座跟踪雷达与 1 座防空导弹发射架组成防空链，拦截蓝方 1 架战斗机，仿真 300 秒"),
        ),
    ]
    for name, laydown, spec in representative:
        assert check_determinism(laydown, spec) == [], name
        assert check_idempotency(laydown, spec, include_notes=False) == [], name
        if name in {"sea", "orbit", "org", "iads"}:
            assert check_idempotency(laydown, spec, include_notes=True) == [], name
        else:
            # 未归一化夹具初始带多余 aam 时，第 1 轮被裁剪后第 2 轮补记 1 条说明，第 2->3 轮完全收敛
            after_first = laydown.model_copy(deep=True)
            run_pipeline(after_first, spec)
            assert check_idempotency(after_first, spec, include_notes=True) == [], name

    for name, laydown, spec in load_golden_cases():
        assert check_idempotency(laydown, spec, include_notes=True) == [], name


def test_empty_input_and_inapplicable_passes_are_safe_noops() -> None:
    empty_laydown = Laydown(scenario="")
    empty_spec = _spec("")
    empty_log = run_pipeline(empty_laydown, empty_spec)
    assert len(empty_log.entries) == 40
    assert empty_laydown.platforms == []
    assert empty_laydown.auto_notes == []
    assert all(entry.changed_paths == () for entry in empty_log.entries)

    air = _air_patrol_laydown()
    air_spec = _spec("红方 1 架战斗机在 30 度北 120 度东巡逻，蓝方 1 架战斗机在 30 度北 120.6 度东接近，仿真 180 秒")
    air_log = run_pipeline(air, air_spec)
    entries = {entry.name: entry for entry in air_log.entries}
    for pass_name in (
        "apply_orbits",
        "shift_scenario_to_water",
        "nudge_route_off_land",
        "apply_organization",
        "apply_iads_chain",
        "apply_waves",
    ):
        assert entries[pass_name].changed_paths == (), pass_name
        assert entries[pass_name].notes == (), pass_name
