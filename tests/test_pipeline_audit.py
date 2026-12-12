"""M2.3 规则流水线只读审计、确定性、幂等性与边界测试。"""

from __future__ import annotations

import json
from pathlib import Path

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.pipeline import PIPELINE, PASSES, SEED_FIELDS, Pass, run_pipeline
from afsim_lg.laydown.pipeline_audit import (
    KNOWN_GOLDEN_UNDECLARED_WRITES,
    KNOWN_MULTI_WRITES,
    PASS_TEST_REFS,
    KnownMultiWrite,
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


def _synth_pass(
    name: str,
    kind: str = "FIELD",
    *,
    reads: tuple[str, ...] = (),
    writes: tuple[str, ...] = ("route",),
    after: tuple[str, ...] = (),
    run=_noop,
) -> Pass:
    return Pass(name, kind, frozenset(reads), frozenset(writes), run, after)  # type: ignore[arg-type]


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
    assert all(item.status == "matched" for item in report.multi_writers)
    payload = report.as_dict()
    assert payload["ok"] is True
    assert payload["errors"] == []


def test_static_audit_detects_contract_violations_and_multi_writes() -> None:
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

    # 3. 多写区分：已登记有序匹配 vs 未登记（只进 advisories，不计入 errors）
    multi = {
        "p1": _synth_pass("p1", "IDENTITY", writes=("route", "custom_slot")),
        "p2": _synth_pass("p2", "FIELD", writes=("route", "custom_slot"), after=("p1",)),
    }
    multi_report = audit_pipeline_static(
        multi,
        frozenset(),
        known_multi_writes={"route": KnownMultiWrite(("p1", "p2"), "已知接力")},
    )
    assert multi_report.ok is True
    assert [item.field for item in multi_report.unclassified_multi_writers] == ["custom_slot"]
    assert multi_report.unclassified_multi_writers[0].status == "unregistered"
    assert any("custom_slot" in msg for msg in multi_report.advisories)


def test_static_audit_detects_multi_write_sequence_drift() -> None:
    """P2-1：校验预期写入者序列，新增、删除或顺序变化都必须被检出。"""
    base_passes = {
        "p1": _synth_pass("p1", "IDENTITY", writes=("route",)),
        "p2": _synth_pass("p2", "FIELD", writes=("route",), after=("p1",)),
    }
    known = {"route": KnownMultiWrite(("p1", "p2"), "双阶段写航路")}

    # 完全匹配
    matched = audit_pipeline_static(base_passes, frozenset(), known_multi_writes=known)
    assert matched.unclassified_multi_writers == ()
    assert matched.multi_writers[0].status == "matched"
    assert matched.multi_writers[0].known is True

    # 新增写入者
    added = {
        **base_passes,
        "p3": _synth_pass("p3", "FIELD", writes=("route",), after=("p2",)),
    }
    added_report = audit_pipeline_static(added, frozenset(), known_multi_writes=known)
    assert len(added_report.unclassified_multi_writers) == 1
    assert added_report.unclassified_multi_writers[0].status == "drifted"
    assert added_report.unclassified_multi_writers[0].writers == ("p1", "p2", "p3")
    assert added_report.unclassified_multi_writers[0].expected_writers == ("p1", "p2")

    # 顺序交换
    swapped = {
        "p2": _synth_pass("p2", "IDENTITY", writes=("route",)),
        "p1": _synth_pass("p1", "FIELD", writes=("route",), after=("p2",)),
    }
    swapped_report = audit_pipeline_static(swapped, frozenset(), known_multi_writes=known)
    assert len(swapped_report.unclassified_multi_writers) == 1
    assert swapped_report.unclassified_multi_writers[0].status == "drifted"
    assert swapped_report.unclassified_multi_writers[0].writers == ("p2", "p1")

    # 3 -> 2 删除写入者
    three_known = {"route": KnownMultiWrite(("p1", "p2", "p3"), "三阶段写航路")}
    deleted_3_to_2 = audit_pipeline_static(base_passes, frozenset(), known_multi_writes=three_known)
    assert len(deleted_3_to_2.unclassified_multi_writers) == 1
    assert deleted_3_to_2.unclassified_multi_writers[0].status == "drifted"

    # 2 -> 1 删除写入者（不再是多写但仍须报出序列漂移）
    only_one = {"p1": _synth_pass("p1", "IDENTITY", writes=("route",))}
    deleted_2_to_1 = audit_pipeline_static(only_one, frozenset(), known_multi_writes=known)
    assert deleted_2_to_1.multi_writers == ()
    assert len(deleted_2_to_1.unclassified_multi_writers) == 1
    assert deleted_2_to_1.unclassified_multi_writers[0].status == "drifted"
    assert deleted_2_to_1.unclassified_multi_writers[0].writers == ("p1",)
    assert any("序列漂移" in msg for msg in deleted_2_to_1.advisories)


def test_export_preserves_static_drift_even_when_writers_drop_below_two() -> None:
    known = {"count": KnownMultiWrite(("a", "b"), "有序写入")}
    for passes in ({}, {"a": _synth_pass("a", writes=("count",), after=("missing",))}):
        report = audit_pipeline_static(passes, known_multi_writes=known)
        exported = export_dependency_table(passes, known_multi_writes=known)
        assert exported["multi_writers"] == []
        assert exported["static_audit"] == report.as_dict()
        assert exported["static_audit"]["unclassified_multi_writers"][0]["status"] == "drifted"
        assert exported["static_audit"]["ok"] == (not passes)


def test_write_only_fields_uses_subsequent_readers_only() -> None:
    """P3-1：只写字段必须按严格后续读取关系判定，不能被更早读混淆。"""
    passes_without_late_reader = {
        "p1_early_read": _synth_pass("p1_early_read", "IDENTITY", reads=("x",), writes=("y",)),
        "p2_write_x": _synth_pass("p2_write_x", "FIELD", reads=("y",), writes=("x",), after=("p1_early_read",)),
        "p3_unrelated": _synth_pass("p3_unrelated", "FIELD", writes=("z",), after=("p2_write_x",)),
    }
    report_a = audit_pipeline_static(passes_without_late_reader, frozenset({"x"}))
    assert "x" in report_a.write_only_fields
    assert "z" in report_a.write_only_fields
    assert "y" not in report_a.write_only_fields

    passes_with_late_reader = {
        **passes_without_late_reader,
        "p4_late_read": _synth_pass("p4_late_read", "FIELD", reads=("x",), writes=("z",), after=("p3_unrelated",)),
    }
    report_b = audit_pipeline_static(
        passes_with_late_reader,
        frozenset({"x"}),
        known_multi_writes={"z": KnownMultiWrite(("p3_unrelated", "p4_late_read"), "双写 z")},
    )
    assert "x" not in report_b.write_only_fields

    # 真实管线中 speed 只被更早的 apply_patrol 读取、在末端写入后无后续读者
    real_report = audit_pipeline_static()
    assert "speed" in real_report.write_only_fields
    assert len(real_report.write_only_fields) == 16


def test_dynamic_audit_catches_undeclared_write_on_synthetic_fixture() -> None:
    def _mutating_heading(laydown: Laydown, _spec) -> None:
        laydown.platforms[0].heading_deg = 90.0

    passes = {
        "sneaky": _synth_pass("sneaky", "IDENTITY", reads=("platforms",), writes=("role",), run=_mutating_heading)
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


def test_dynamic_audit_distinguishes_platforms_structure_vs_existing_attrs() -> None:
    """P2-2：writes=('platforms',) 只豁免列表增删，不得豁免已有平台属性改动。"""
    spec = _spec("红方 1 架战斗机巡逻")

    def _add_platform_only(laydown: Laydown, _spec) -> None:
        laydown.platforms.append(
            PlatformSpec(
                name="red_support",
                side="red",
                domain="air",
                role="awacs",
                count=1,
                route=[Waypoint(lat=29.8, lon=119.8, alt_m=8000.0, speed_kts=380.0)],
            )
        )

    def _mutate_existing_only(laydown: Laydown, _spec) -> None:
        laydown.platforms[0].heading_deg = 45.0

    def _add_and_mutate_existing(laydown: Laydown, _spec) -> None:
        _add_platform_only(laydown, _spec)
        laydown.platforms[0].heading_deg = 45.0

    # 1. 仅新增平台：合法，platforms 计入 observed_writes，0 条未声明写
    add_report = audit_pipeline_dynamic(
        [("add", _air_patrol_laydown(), spec)],
        passes={"p_add": _synth_pass("p_add", "STRUCT", writes=("platforms",), run=_add_platform_only)},
    )
    assert add_report.undeclared_writes == ()
    assert add_report.observed_writes["p_add"] == ("platforms",)

    # 2. 不改列表结构、只改已有平台属性：不得因 writes 含 platforms 而豁免
    mutate_report = audit_pipeline_dynamic(
        [("mutate", _air_patrol_laydown(), spec)],
        passes={"p_mut": _synth_pass("p_mut", "STRUCT", writes=("platforms",), run=_mutate_existing_only)},
    )
    assert [(x.pass_name, x.mapped_fields) for x in mutate_report.undeclared_writes] == [
        ("p_mut", ("heading",))
    ]
    assert "platforms" not in mutate_report.observed_writes["p_mut"]

    # 3. 增删平台的同时修改存活已有平台属性：存活平台的未声明属性改动仍须被抓出
    both_report = audit_pipeline_dynamic(
        [("both", _air_patrol_laydown(), spec)],
        passes={"p_both": _synth_pass("p_both", "STRUCT", writes=("platforms",), run=_add_and_mutate_existing)},
    )
    assert [(x.pass_name, x.mapped_fields) for x in both_report.undeclared_writes] == [
        ("p_both", ("heading",))
    ]
    assert both_report.observed_writes["p_both"] == ("platforms",)


def test_structure_changes_track_renamed_and_duplicate_objects_by_identity() -> None:
    def rename(target, _spec):
        target.platforms[0].name = "renamed"
        target.platforms[0].count += 1
        target.platforms.reverse()

    def duplicate(target, _spec):
        target.platforms.insert(0, target.platforms[0].model_copy(deep=True))
        target.platforms[1].count += 1

    def rebuild(target, _spec):
        target.platforms = [p.model_copy(deep=True) for p in reversed(target.platforms)]
        target.platforms[1].count += 1

    for edit in (rename, duplicate, rebuild):
        report = audit_pipeline_dynamic(
            [("case", _air_patrol_laydown(), _spec(""))],
            passes={"edit": _synth_pass("edit", "STRUCT", writes=("platforms",), run=edit)},
        )
        assert report.observed_writes["edit"] == ("platforms",)
        assert [item.path for item in report.undeclared_writes] == ["platforms[1].count"]


def test_ambiguous_replacement_is_reported_without_guessing_an_attribute_diff() -> None:
    def replace(target, _spec):
        target.platforms[0] = target.platforms[0].model_copy(update={"name": "replacement"})

    report = audit_pipeline_dynamic(
        [("case", _air_patrol_laydown(), _spec(""))],
        passes={"edit": _synth_pass("edit", "STRUCT", writes=("platforms",), run=replace)},
    )
    assert report.undeclared_writes == ()
    assert any("无法匹配" in msg and "case" in msg and "edit" in msg for msg in report.advisories)


def test_audit_and_checks_isolate_requirement_spec_deepcopy() -> None:
    """P2-3：audit_pipeline_dynamic / check_determinism / check_idempotency 均不得污染 spec。"""
    laydown = _air_patrol_laydown()
    spec = _spec("红方 1 架战斗机巡逻，蓝方 1 架战斗机接近，仿真 180 秒")
    assert spec.relations
    before_laydown = laydown.model_dump()
    before_spec = spec.model_dump()

    def _mutate_spec_and_laydown(target_laydown: Laydown, target_spec) -> None:
        target_spec.relations[0].value["mutated_marker"] = True
        target_spec.units.clear()
        target_laydown.platforms[0].heading_deg = 123.0

    report = audit_pipeline_dynamic(
        [("iso", laydown, spec)],
        passes={"p": _synth_pass("p", "IDENTITY", writes=("heading",), run=_mutate_spec_and_laydown)},
    )
    assert report.undeclared_writes == ()
    assert laydown.model_dump() == before_laydown
    assert spec.model_dump() == before_spec

    # 用自定义深拷贝 spec 跑确定性与幂等检查也不污染原对象
    assert check_determinism(laydown, spec) == []
    assert check_idempotency(laydown, spec, include_notes=False) == []
    assert laydown.model_dump() == before_laydown
    assert spec.model_dump() == before_spec


def test_dynamic_advisories_allow_debt_reduction_and_separate_new_findings() -> None:
    """P3-2：允许历史漏标减少，并严格区分已知历史提示与新增未声明写提示。"""
    spec = _spec("红方 1 架战斗机巡逻")
    known = {
        ("p_heading", ("heading",)),
        ("p_legacy_gone", ("relative",)),
    }

    def _mut_heading(laydown: Laydown, _spec) -> None:
        laydown.platforms[0].heading_deg = 30.0

    def _mut_speed(laydown: Laydown, _spec) -> None:
        laydown.platforms[0].route[0].speed_kts = 500.0

    # 未运行的 Pass 没有修复证据。
    reduced = audit_pipeline_dynamic(
        [("reduced", _air_patrol_laydown(), spec)],
        passes={"p_heading": _synth_pass("p_heading", "IDENTITY", writes=("role",), run=_mut_heading)},
        known_undeclared=known,
    )
    assert reduced.new_undeclared_writes == ()
    assert len(reduced.known_undeclared_writes) == 1
    assert reduced.resolved_known_undeclared == ()
    assert reduced.unverified_known_undeclared == (("p_legacy_gone", ("relative",)),)
    assert any("[未验证]" in msg for msg in reduced.advisories)

    # 2. 出现不在 known 基线中的新增未声明写：new_undeclared_writes 准确捕获
    with_new = audit_pipeline_dynamic(
        [("with_new", _air_patrol_laydown(), spec)],
        passes={
            "p_heading": _synth_pass("p_heading", "IDENTITY", writes=("role",), run=_mut_heading),
            "p_speed": _synth_pass("p_speed", "FIELD", writes=("role",), run=_mut_speed, after=("p_heading",)),
        },
        known_undeclared=known,
    )
    assert {(x.pass_name, x.mapped_fields) for x in with_new.new_undeclared_writes} == {
        ("p_speed", ("speed", "route"))
    }
    assert any("[新增提示]" in msg for msg in with_new.advisories)
    assert any("[历史漏标提示]" in msg for msg in with_new.advisories)


def test_resolution_requires_observation_of_the_same_declared_mapping() -> None:
    known = {("edit", ("count",)), ("edit", ("route",)), ("edit", ("speed", "route"))}
    cases = [("case", _air_patrol_laydown(), _spec(""))]

    def change(target, _spec):
        target.platforms[0].count += 1
        target.platforms[0].route[0].speed_kts = 100.0

    passes = {"edit": _synth_pass("edit", writes=("count", "route"), run=change)}
    for inputs, rules in (([], passes), (cases, {}), (cases, {"edit": _synth_pass("edit")})):
        report = audit_pipeline_dynamic(inputs, passes=rules, known_undeclared=known)
        assert report.resolved_known_undeclared == ()
        assert set(report.unverified_known_undeclared) == known

    report = audit_pipeline_dynamic(cases, passes=passes, known_undeclared=known)
    assert report.resolved_known_undeclared == (("edit", ("count",)), ("edit", ("speed", "route")))
    assert report.unverified_known_undeclared == (("edit", ("route",)),)
    assert report.as_dict()["unverified_known_undeclared"] == [
        {"pass_name": "edit", "mapped_fields": ["route"]}
    ]


def test_dynamic_audit_on_golden_cases_allows_reduction_and_blocks_new_undeclared() -> None:
    cases = load_golden_cases()
    assert len(cases) == 34

    report = audit_pipeline_dynamic(cases, known_undeclared=KNOWN_GOLDEN_UNDECLARED_WRITES)
    assert report.case_count == 34
    assert len(report.triggered_passes) >= 10
    # 仅阻断不在已知提示基线内的新增未声明写；历史漏标减少允许通过
    assert report.new_undeclared_writes == ()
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
