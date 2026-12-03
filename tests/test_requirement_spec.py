"""影子 RequirementSpec 的来源绑定、数量解析与只写盘测试。"""

import ast
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import (
    RequirementSpec,
    aggregate_unit_counts,
    extract_requirement_spec,
    write_requirement_spec,
)
from afsim_lg.laydown import build
from afsim_lg.laydown.platforms import model_by_name
from scripts.compare_spec import compare_case, write_report


def make_spec(requirement: str, units: list[dict]) -> RequirementSpec:
    prepared = []
    for unit in units:
        quote = unit.get("ref", {}).get("quote") or unit.get("model_word") or unit["role_word"]
        start = requirement.find(quote)
        if unit.get("model_word") and "model_key" not in unit:
            unit = {**unit, "model_key": model_by_name(unit["model_word"]).key}
        prepared.append(
            {
                **unit,
                "ref": unit.get("ref")
                or {"quote": quote, "start": start, "end": start + len(quote)},
            }
        )
    return RequirementSpec.model_validate({"raw": requirement, "units": prepared})


def test_extract_spec_parses_count_and_role_from_quote():
    gateway = FakeGateway(
        structured=[
            {
                "units": [
                    {"quote": "红方 2 架歼-20 战斗机", "role_key": "fighter"},
                    {"quote": "蓝方预警机", "role_key": "awacs"},
                ]
            }
        ]
    )
    requirement = "红方 2 架歼-20 战斗机巡逻，蓝方预警机警戒"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert spec.raw == requirement
    assert aggregate_unit_counts(spec) == {("red", "fighter", "j20"): 2}
    assert spec.units[0].ref.quote == "红方 2 架歼-20 战斗机"
    assert requirement[spec.units[0].ref.start : spec.units[0].ref.end] == spec.units[0].ref.quote
    assert spec.units[0].model_key == "j20"
    assert spec.units[0].side_ref.quote == "红方"
    assert spec.units[0].count == 2
    assert spec.units[1].count is None
    assert len(gateway.structured_calls) == 1


def test_extract_spec_retries_when_side_is_missing():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "红方 1 架战斗机", "role_key": "fighter"}]},
            {
                "units": [
                    {"quote": "红方 1 架战斗机", "role_key": "fighter"},
                    {"quote": "蓝方 1 架战斗机", "role_key": "fighter"},
                ]
            },
        ]
    )
    requirement = "红方 1 架战斗机巡逻；蓝方 1 架战斗机接近"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {("red", "fighter", None): 1, ("blue", "fighter", None): 1}
    assert len(gateway.structured_calls) == 2


def test_extract_spec_retries_when_source_phrase_is_not_in_raw():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "红方 99 架不存在", "role_key": "fighter"}]},
            {"units": [{"quote": "红方 1 架战斗机", "role_key": "fighter"}]},
        ]
    )

    spec, error = extract_requirement_spec("红方 1 架战斗机巡逻", gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {("red", "fighter", None): 1}
    assert len(gateway.structured_calls) == 2
    assert "上一次抽取失败" in gateway.structured_calls[1]["system"]


def test_extract_spec_drops_noncontiguous_side_prefix():
    gateway = FakeGateway(
        structured=[{"units": [{"quote": "红方 2 架歼-16", "role_key": "fighter"}]}]
    )
    requirement = "红方 2 架歼-20 和 2 架歼-16 巡逻"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert spec.units[0].ref.quote == "2 架歼-16"
    assert spec.units[0].side_ref.quote == "红方"
    assert aggregate_unit_counts(spec) == {("red", "fighter", "j16"): 2}


def test_extract_spec_rejects_role_that_does_not_match_quote():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "红方 2 架战斗机", "role_key": "awacs"}]},
            {"units": [{"quote": "红方 2 架战斗机", "role_key": "fighter"}]},
        ]
    )

    spec, error = extract_requirement_spec("红方 2 架战斗机巡逻", gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {("red", "fighter", None): 2}
    assert len(gateway.structured_calls) == 2


def test_extract_spec_rejects_multi_role_quote():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "红方 2 架预警机和 1 架战斗机", "role_key": "fighter"}]},
            {
                "units": [
                    {"quote": "红方 2 架预警机", "role_key": "awacs"},
                    {"quote": "1 架战斗机", "role_key": "fighter"},
                ]
            },
        ]
    )
    requirement = "红方 2 架预警机和 1 架战斗机巡逻"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {
        ("red", "awacs", None): 2,
        ("red", "fighter", None): 1,
    }
    assert len(gateway.structured_calls) == 2


def test_extract_spec_rejects_side_inheritance_in_multi_side_raw():
    gateway = FakeGateway(
        structured=[
            {
                "units": [
                    {"quote": "红方 2 架战斗机", "role_key": "fighter"},
                    {"quote": "1 架战斗机", "role_key": "fighter"},
                ]
            },
            {
                "units": [
                    {"quote": "红方 2 架战斗机", "role_key": "fighter"},
                    {"quote": "蓝方 1 架预警机", "role_key": "awacs"},
                ]
            },
        ]
    )
    requirement = "红方 2 架战斗机巡逻；蓝方 1 架预警机警戒"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {
        ("red", "fighter", None): 2,
        ("blue", "awacs", None): 1,
    }
    assert len(gateway.structured_calls) == 2


def test_ascii_model_alias_does_not_match_longer_model():
    gateway = FakeGateway(
        structured=[{"units": [{"quote": "红方 1 架 F-35B 战斗机", "role_key": "fighter"}]}]
    )
    requirement = "红方 1 架 F-35B 战斗机巡逻"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert spec.units[0].model_key != "f35a"


def test_battalion_quote_rejects_embedded_platform_role():
    payload = {"units": [{"quote": "红方 1 个合成营和战斗机", "role_key": "battalion"}]}
    gateway = FakeGateway(structured=[payload, payload, payload])
    requirement = "红方 1 个合成营和战斗机"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error
    assert not spec.units
    assert len(gateway.structured_calls) == 3


def test_quote_rejects_per_unit_and_direct_count_together():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "每连 3 辆坦克，另 2 辆坦克", "role_key": "tank"}]},
            {
                "units": [
                    {"quote": "每连 3 辆坦克", "role_key": "tank"},
                    {"quote": "另 2 辆坦克", "role_key": "tank"},
                ]
            },
        ]
    )
    requirement = "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，另 2 辆坦克"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert [(unit.per_unit, unit.count) for unit in spec.units] == [(3, None), (None, 2)]
    assert len(gateway.structured_calls) == 2


def test_ambiguous_side_less_unit_is_rejected():
    payload = {
        "units": [
            {"quote": "红方 2 架预警机", "role_key": "awacs"},
            {"quote": "蓝方 1 架战斗机", "role_key": "fighter"},
            {"quote": "另有 1 架战斗机", "role_key": "fighter"},
        ]
    }
    gateway = FakeGateway(structured=[payload, payload, payload])
    requirement = "红方 2 架预警机；蓝方 1 架战斗机；另有 1 架战斗机"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error
    assert not spec.units
    assert len(gateway.structured_calls) == 3


def test_extract_spec_keeps_per_unit_without_inventing_total():
    gateway = FakeGateway(
        structured=[{"units": [{"quote": "每连 3 辆坦克", "role_key": "tank"}]}]
    )
    requirement = "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert spec.units[0].count is None
    assert spec.units[0].per_unit == 3
    assert aggregate_unit_counts(spec) == {}


def test_extract_spec_rejects_multiple_counts_in_one_quote():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "红方 1 个装甲营下辖 3 个坦克连", "role_key": "tank"}]},
            {"units": [{"quote": "每连 3 辆坦克", "role_key": "tank"}]},
        ]
    )
    requirement = "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert spec.units[0].per_unit == 3
    assert len(gateway.structured_calls) == 2


def test_extract_spec_expands_each_side_from_one_source():
    gateway = FakeGateway(
        structured=[{"units": [{"quote": "红方与蓝方各 2 架战斗机", "role_key": "fighter"}]}]
    )
    requirement = "红方与蓝方各 2 架战斗机在同一空域活动"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {("red", "fighter", None): 2, ("blue", "fighter", None): 2}
    assert spec.units[0].ref == spec.units[1].ref


def test_extract_spec_preserves_green_side():
    gateway = FakeGateway(
        structured=[
            {
                "units": [
                    {"quote": "红方 2 架战斗机", "role_key": "fighter"},
                    {"quote": "绿方 1 架预警机", "role_key": "awacs"},
                ]
            }
        ]
    )
    requirement = "红方 2 架战斗机和绿方 1 架预警机巡逻"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert aggregate_unit_counts(spec) == {
        ("red", "fighter", None): 2,
        ("green", "awacs", None): 1,
    }


def test_extract_spec_rejects_multiple_per_unit_values_in_one_quote():
    gateway = FakeGateway(
        structured=[
            {"units": [{"quote": "红方每连 3 辆坦克，蓝方每连 4 辆坦克", "role_key": "tank"}]},
            {
                "units": [
                    {"quote": "红方每连 3 辆坦克", "role_key": "tank"},
                    {"quote": "蓝方每连 4 辆坦克", "role_key": "tank"},
                ]
            },
        ]
    )
    requirement = "红方每连 3 辆坦克，蓝方每连 4 辆坦克"

    spec, error = extract_requirement_spec(requirement, gateway=gateway)

    assert error == ""
    assert [unit.per_unit for unit in spec.units] == [3, 4]
    assert len(gateway.structured_calls) == 2


def test_write_spec_only_writes_requested_file(tmp_path):
    spec = RequirementSpec(raw="红方 1 架战斗机")
    path = tmp_path / "run" / "requirement_spec.json"

    write_requirement_spec(spec, path)

    assert json.loads(path.read_text(encoding="utf-8"))["raw"] == spec.raw
    assert list(path.parent.iterdir()) == [path]


def test_hard_boundary_precedes_spec_extraction(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path, requirement_spec_mode="shadow")
    monkeypatch.setattr(build, "get_settings", lambda: settings)

    def fail_extract(requirement):
        raise AssertionError("能力硬拦需求不应进入 Spec 抽取")

    monkeypatch.setattr(build, "extract_requirement_spec", fail_extract)

    report = build.deploy("红方 1 个空间站在 34 度北 120 度东上空运行，仿真 600 秒")

    run_dir = tmp_path / report["run_id"]
    assert not (run_dir / "requirement_spec.json").exists()
    assert report["status"] == "failed"
    assert [check["name"] for check in report["checks"]] == ["能力边界"]
    assert "requirement_spec" not in report
    assert "requirement_spec_summary" not in report
    assert report["capabilities"]["blocking"]["hard"] == 1


def test_hard_boundary_scan_consumes_spec_before_full_extraction(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path, requirement_spec_mode="shadow")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    real_scan = build.scan
    scanned = []

    def record_scan(spec):
        scanned.append(spec)
        return real_scan(spec)

    def fail_extract(_requirement):
        raise AssertionError("能力硬拦需求不应进入完整 Spec 抽取")

    monkeypatch.setattr(build, "scan", record_scan)
    monkeypatch.setattr(build, "extract_requirement_spec", fail_extract)

    report = build.deploy("红方 1 个空间站在 34 度北 120 度东上空运行，仿真 600 秒")

    assert report["status"] == "failed"
    assert len(scanned) == 1
    assert isinstance(scanned[0], RequirementSpec)
    assert [flag.category for flag in scanned[0].capability_flags] == ["space"]
    assert not (tmp_path / report["run_id"] / "requirement_spec.json").exists()


def test_shadow_extract_failure_explicitly_fails_without_raw_fallback(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path, requirement_spec_mode="shadow")
    monkeypatch.setattr(build, "get_settings", lambda: settings)

    def fail_extract(requirement):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(build, "extract_requirement_spec", fail_extract)
    parsed = []
    monkeypatch.setattr(build, "parse_laydown", lambda *args, **kwargs: parsed.append(args))

    report = build.deploy("红方 1 架战斗机巡逻，仿真 120 秒")

    run_dir = tmp_path / report["run_id"]
    assert report["status"] == "failed"
    assert parsed == []
    assert report["checks"][0]["name"] == "需求事实抽取"
    assert report["checks"][0]["ok"] is False
    assert (run_dir / "requirement_spec.error.txt").read_text(encoding="utf-8") == (
        "RuntimeError: model unavailable"
    )


def test_spec_error_result_explicitly_fails_without_parsing(tmp_path, monkeypatch):
    settings = replace(
        get_settings(), runs_dir=tmp_path, checks_mode="legacy", requirement_spec_mode="off"
    )
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    requirement = "红方 1 架战斗机巡逻"
    monkeypatch.setattr(
        build,
        "extract_requirement_spec",
        lambda text: (RequirementSpec(raw=text), "单位来源无法定位"),
    )
    parsed = []
    monkeypatch.setattr(build, "parse_laydown", lambda *args, **kwargs: parsed.append(args))

    report = build.deploy(requirement)

    assert report["status"] == "failed"
    assert report["attempts"] == 0
    assert parsed == []
    assert report["checks"][0]["detail"] == "单位来源无法定位"
    assert (tmp_path / report["run_id"] / "requirement_spec.error.txt").read_text(
        encoding="utf-8"
    ) == "单位来源无法定位"


def test_shadow_write_failure_does_not_block_mainline(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path, requirement_spec_mode="shadow")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    requirement = "红方 1 架战斗机巡逻，仿真 120 秒"
    spec = RequirementSpec(raw=requirement)
    monkeypatch.setattr(build, "extract_requirement_spec", lambda text: (spec, ""))
    monkeypatch.setattr(
        build,
        "parse_laydown",
        lambda text, *, spec: (build.Laydown(platforms=[]), "parse failed"),
    )

    def fail_write(spec, path):
        raise OSError("disk full")

    monkeypatch.setattr(build, "write_requirement_spec", fail_write)

    report = build.deploy(requirement)

    run_dir = tmp_path / report["run_id"]
    assert report["status"] == "failed"
    assert report["parse_error"] == "parse failed"
    assert (run_dir / "requirement_spec.error.txt").read_text(encoding="utf-8") == "OSError: disk full"


def test_shadow_default_off_writes_nothing(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path, requirement_spec_mode="off")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    requirement = "红方 1 架战斗机巡逻，仿真 120 秒"
    monkeypatch.setattr(
        build,
        "extract_requirement_spec",
        lambda text: (RequirementSpec(raw=text), ""),
    )
    monkeypatch.setattr(
        build,
        "parse_laydown",
        lambda text, *, spec: (build.Laydown(platforms=[]), "parse failed"),
    )

    report = build.deploy(requirement)

    run_dir = tmp_path / report["run_id"]
    assert not (run_dir / "requirement_spec.json").exists()
    assert not (run_dir / "requirement_spec.error.txt").exists()
    assert "requirement_spec_summary" not in report


@pytest.mark.parametrize("checks_mode", ["spec", "legacy"])
@pytest.mark.parametrize("spec_mode", ["off", "shadow"])
def test_r31_deploy_extracts_once_and_reuses_spec(
    tmp_path, monkeypatch, checks_mode, spec_mode
):
    requirement = "红方 1 架战斗机巡逻，仿真 60 秒"
    settings = replace(
        get_settings(),
        runs_dir=tmp_path,
        checks_mode=checks_mode,
        requirement_spec_mode=spec_mode,
    )
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    spec = extract_requirement_spec(requirement)[0]
    extracted = []
    parsed = []
    attempted = []

    def extract(text):
        extracted.append(text)
        return spec, ""

    def parse(text, *, gateway=None, spec):
        parsed.append(spec)
        return build.Laydown(platforms=[]), ""

    def attempt(laydown, text, run_dir, with_behavior, *args):
        attempted.append(args[3])
        return {
            "behavior": {},
            "contract": build._contract_of(laydown),
            "mission": {"ok": True, "errors": []},
            "checks": [],
            "issues": [],
            "evidence": {},
            "files": {"main.txt": ""},
            "passed": True,
        }

    monkeypatch.setattr(build, "extract_requirement_spec", extract)
    monkeypatch.setattr(build, "parse_laydown", parse)
    monkeypatch.setattr(build, "_attempt", attempt)

    report = build.deploy(requirement)

    assert report["status"] == "passed"
    assert extracted == [requirement]
    assert parsed == [spec]
    assert attempted == [spec]
    assert attempted[0] is spec


def test_compare_uses_gold_to_identify_existing_rule_gap():
    requirement = "红方 1 个地面雷达站在 34 度北 119 度东部署"
    case = {
        "id": "station-count",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "radar_site", "count": 1}],
    }
    spec = make_spec(
        requirement,
        [{"side": "red", "role_key": "radar_site", "role_word": "地面雷达站", "count": 1}],
    )

    result = compare_case(case, spec)

    assert result["consistent"] is True
    assert result["rule_agreement"] is False
    assert result["rule_counts"] == []
    assert result["truth_source"] == "gold_entities"


def test_compare_keeps_model_dimension():
    requirement = "红方 2 架歼-20 和 4 架歼-16 巡逻"
    case = {
        "id": "model-mixed",
        "requirement": requirement,
        "entities": [
            {"side": "red", "role": "fighter", "model": "j20", "count": 2},
            {"side": "red", "role": "fighter", "model": "j16", "count": 4},
        ],
    }
    spec = make_spec(
        requirement,
        [
            {"side": "red", "role_key": "fighter", "role_word": "歼-20", "model_word": "歼-20", "count": 2},
            {"side": "red", "role_key": "fighter", "role_word": "歼-16", "model_word": "歼-16", "count": 4},
        ],
    )

    result = compare_case(case, spec)
    swapped = make_spec(
        requirement,
        [
            {"side": "red", "role_key": "fighter", "role_word": "歼-20", "model_word": "歼-16", "count": 2},
            {"side": "red", "role_key": "fighter", "role_word": "歼-16", "model_word": "歼-20", "count": 4},
        ],
    )
    swapped_result = compare_case(case, swapped)

    assert result["consistent"] is True
    assert swapped_result["consistent"] is False
    assert swapped_result["category"] == "spec 抽错"


def test_gold_without_model_accepts_specific_model():
    requirement = "红方 2 架直-10 直升机巡逻"
    case = {
        "id": "helicopter-model",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "helicopter", "count": 2}],
    }
    spec = make_spec(
        requirement,
        [{"side": "red", "role_key": "helicopter", "role_word": "直-10", "model_word": "直-10", "count": 2}],
    )

    result = compare_case(case, spec)

    assert result["consistent"] is True
    assert result["category"] == "none"


def test_gold_allows_additional_explicit_facts():
    requirement = "红方 1 个合成营装备主战坦克 31 辆、步战车 30 辆"
    case = {
        "id": "composite-battalion",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "battalion", "count": 1}],
    }
    spec = make_spec(
        requirement,
        [
            {"side": "red", "role_key": "battalion", "role_word": "合成营", "count": 1},
            {"side": "red", "role_key": "tank", "role_word": "主战坦克", "count": 31},
            {"side": "red", "role_key": "ifv", "role_word": "步战车", "count": 30},
        ],
    )

    result = compare_case(case, spec)

    assert result["consistent"] is True
    assert len(result["additional_counts"]) == 2


def test_compare_normalizes_org_only_in_comparator():
    requirement = (
        "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克；"
        "蓝方 1 个机步连，每连 4 辆步战车"
    )
    case = {
        "id": "org-count",
        "requirement": requirement,
        "entities": [
            {"side": "red", "role": "tank", "count": 9},
            {"side": "blue", "role": "ifv", "count": 4},
        ],
    }
    red_quote = "每连 3 辆坦克"
    blue_quote = "每连 4 辆步战车"
    spec = make_spec(
        requirement,
        [
            {
                "side": "red",
                "role_key": "tank",
                "role_word": "坦克",
                "count": None,
                "per_unit": 3,
                "ref": {
                    "quote": red_quote,
                    "start": requirement.index(red_quote),
                    "end": requirement.index(red_quote) + len(red_quote),
                },
            },
            {
                "side": "blue",
                "role_key": "ifv",
                "role_word": "步战车",
                "count": None,
                "per_unit": 4,
                "ref": {
                    "quote": blue_quote,
                    "start": requirement.index(blue_quote),
                    "end": requirement.index(blue_quote) + len(blue_quote),
                },
            },
        ],
    )

    result = compare_case(case, spec)

    assert result["consistent"] is True
    assert result["spec_counts"] == [
        {"side": "blue", "role": "ifv", "model": None, "count": 4},
        {"side": "red", "role": "tank", "model": None, "count": 9},
    ]
    assert len(result["org_normalized"]) == 2
    assert all(unit.count is None for unit in spec.units)


def test_compare_adds_direct_count_to_org_total():
    requirement = "红方 1 个装甲营下辖 3 个坦克连，每连 3 辆坦克，另 2 辆坦克"
    case = {
        "id": "org-plus-direct",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "tank", "count": 11}],
    }
    per_quote = "每连 3 辆坦克"
    direct_quote = "另 2 辆坦克"
    spec = make_spec(
        requirement,
        [
            {
                "side": "red",
                "role_key": "tank",
                "role_word": "坦克",
                "count": None,
                "per_unit": 3,
                "ref": {
                    "quote": per_quote,
                    "start": requirement.index(per_quote),
                    "end": requirement.index(per_quote) + len(per_quote),
                },
            },
            {
                "side": "red",
                "role_key": "tank",
                "role_word": "坦克",
                "count": 2,
                "ref": {
                    "quote": direct_quote,
                    "start": requirement.index(direct_quote),
                    "end": requirement.index(direct_quote) + len(direct_quote),
                },
            },
        ],
    )

    result = compare_case(case, spec)

    assert result["consistent"] is True
    assert result["spec_counts"] == [{"side": "red", "role": "tank", "model": None, "count": 11}]


def test_compare_classifies_spec_error_when_rule_matches_gold():
    requirement = "红方 2 架战斗机巡逻"
    case = {
        "id": "fighter-count",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "fighter", "count": 2}],
    }
    spec = make_spec(
        requirement,
        [{"side": "red", "role_key": "fighter", "role_word": "战斗机", "count": 3}],
    )

    result = compare_case(case, spec)

    assert result["consistent"] is False
    assert result["category"] == "spec 抽错"


def test_compare_without_gold_is_not_counted_as_gold_agreement():
    requirement = "红方 1 艘驱逐舰使用拖曳声呐搜索"
    case = {"id": "sonar", "requirement": requirement, "expected_status": "unsupported"}
    spec = make_spec(
        requirement,
        [{"side": "red", "role_key": "destroyer", "role_word": "驱逐舰", "count": 1}],
    )

    result = compare_case(case, spec)

    assert result["truth_source"] == "rule_counts"
    assert result["consistent"] is None
    assert result["rule_agreement"] is True


def test_ambiguous_difference_requires_review():
    requirement = "红方 2 架歼-20 巡逻"
    case = {
        "id": "ambiguous",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "fighter", "model": "j20", "count": 3}],
    }
    spec = make_spec(
        requirement,
        [{"side": "red", "role_key": "fighter", "role_word": "歼-20", "count": 3}],
    )

    result = compare_case(case, spec)
    reviewed = compare_case(
        case,
        spec,
        review={"ambiguous": {"category": "spec 抽错", "reason": "人工核对原文数量为 2"}},
    )

    assert result["category"] == "待人工归因"
    assert reviewed["category"] == "spec 抽错"


def gate_results(gold_consistent: int, unclassified: int = 0) -> list[dict]:
    results = []
    for index in range(110):
        consistent = index < gold_consistent
        category = "none" if consistent else "spec 抽错"
        if not consistent and index - gold_consistent < unclassified:
            category = "待人工归因"
        results.append(
            {
                "id": f"g{index}",
                "expected_status": "supported",
                "evaluable": True,
                "consistent": consistent,
                "rule_agreement": consistent,
                "category": category,
                "differences": [],
            }
        )
    for index in range(14):
        results.append(
            {
                "id": f"r{index}",
                "expected_status": "unsupported",
                "evaluable": False,
                "consistent": None,
                "rule_agreement": True,
                "category": "none",
                "differences": [],
            }
        )
    return results


def test_report_stops_below_ninety_percent(tmp_path):
    report = write_report(gate_results(96), tmp_path, 124)

    assert report["status"] == "stopped"
    assert report["exit_code"] == 2
    assert report["gold_evaluable"] == 110
    assert report["rule_backed"] == 14


def test_report_passes_at_ninety_five_percent(tmp_path):
    report = write_report(gate_results(105), tmp_path, 124)

    assert report["status"] == "passed"
    assert report["exit_code"] == 0
    assert report["gold_consistency"] >= 0.95


def test_report_blocks_unclassified_differences(tmp_path):
    report = write_report(gate_results(105, unclassified=1), tmp_path, 124)

    assert report["status"] == "needs_fix"
    assert report["exit_code"] == 1
    assert report["unclassified"] == 1


def test_default_extraction_is_deterministic_and_covers_fact_categories():
    requirement = (
        "红方 2 架战斗机在 30 度北 120 度东以 900 公里/小时巡逻，"
        "蓝方 1 个地面雷达站在东北 100 公里处警戒；"
        "双方分两批次，每批间隔 30 秒，仿真 300 秒；"
        "红方不携带空空导弹，实施低空突防同时诱敌"
    )

    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    assert spec.units
    assert spec.sides and spec.positions and spec.relations
    assert spec.equipment and spec.weapon_params == []
    assert spec.motion and spec.timing
    assert spec.tactics and spec.capability_flags
    assert spec.summary()["residual"] == len(spec.residual)
    for field in spec.summary():
        for fact in getattr(spec, field):
            assert requirement[fact.ref.start : fact.ref.end] == fact.ref.quote
            if fact.side_ref is not None:
                assert requirement[fact.side_ref.start : fact.side_ref.end] == fact.side_ref.quote


def test_requirement_spec_rejects_source_that_does_not_match_raw():
    payload = {
        "raw": "红方 1 架战斗机",
        "units": [
            {
                "side": "red",
                "role_key": "fighter",
                "role_word": "战斗机",
                "count": 1,
                "ref": {"quote": "红方 2 架战斗机", "start": 0, "end": 9},
            }
        ],
    }

    with pytest.raises(ValidationError, match="来源不匹配"):
        RequirementSpec.model_validate(payload)


def test_residual_keeps_unclaimed_non_behavior_clause():
    spec, error = extract_requirement_spec("红方 1 架战斗机巡逻，未知动作")

    assert error == ""
    assert [item.text for item in spec.residual] == ["未知动作"]


def test_residual_keeps_behavior_signal_consumed_by_non_tactic_facts():
    spec, error = extract_requirement_spec(
        "红方 1 架战斗机携带导弹巡逻；红方雷达发现目标后随后发射导弹，仿真 120 秒"
    )

    assert error == ""
    assert [item.text for item in spec.residual if item.kind == "behavior"] == [
        "红方雷达发现目标后随后发射导弹"
    ]


def test_tactic_facts_cover_regex_only_controlled_behaviors():
    targeted, error = extract_requirement_spec(
        "蓝方 1 架战斗机进入射程后攻击红方预警机，仿真 120 秒"
    )
    counterattack, counter_error = extract_requirement_spec(
        "红方 1 架战斗机发现目标后实施反击，仿真 120 秒"
    )

    assert error == counter_error == ""
    assert [fact.key for fact in targeted.tactics] == ["targeted_attack"]
    assert [fact.key for fact in counterattack.tactics] == ["detect_and_counterattack"]


def test_controlled_phrase_masks_its_span_from_behavior_residual():
    spec, error = extract_requirement_spec(
        "红方 1 架战斗机电磁静默接近，10 秒后开启雷达搜索，仿真 120 秒"
    )

    assert error == ""
    assert [fact.key for fact in spec.tactics] == ["emcon_ingress"]
    assert not [item for item in spec.residual if item.kind == "behavior"]


def test_compare_reports_category_metrics_and_residual():
    requirement = "红方 1 架战斗机在 30 度北 120 度东巡逻，仿真 300 秒，未知动作"
    case = {
        "id": "metrics",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "fighter", "count": 1}],
        "positions": [{"side": "red", "role": "fighter", "lat": 30.0, "lon": 120.0, "tol_deg": 0.25}],
        "duration_sec": 300,
        "sides": ["red"],
    }
    spec, error = extract_requirement_spec(requirement)

    result = compare_case(case, spec, error)

    assert set(result["category_metrics"]) == {"entities", "positions", "duration_sec", "sides"}
    assert result["category_metrics"]["entities"]["spec"]["recall"] == 1.0
    assert result["category_metrics"]["positions"]["spec"]["recall"] == 1.0
    assert result["category_metrics"]["duration_sec"]["spec"]["recall"] == 1.0
    assert result["category_metrics"]["sides"]["spec"]["recall"] == 1.0
    assert result["residual_count"] == 1


def test_default_extraction_expands_each_side_from_one_phrase():
    spec, error = extract_requirement_spec("红方与蓝方各 1 架战斗机在同一空域活动")

    assert error == ""
    assert aggregate_unit_counts(spec) == {
        ("red", "fighter", None): 1,
        ("blue", "fighter", None): 1,
    }


def test_legacy_requirement_types_remain_public():
    from afsim_lg.domain.requirement import SourceRef, UnitFact, UnitFactPayload

    assert SourceRef(quote="红方", start=0, end=2).quote == "红方"
    assert UnitFact.__name__ == "UnitFact"
    assert UnitFactPayload.__name__ == "UnitFactPayload"


def test_position_metric_does_not_match_wrong_model():
    requirement = "红方 1 架歼-20 在 30 度北 120 度东巡逻"
    case = {
        "id": "position-model",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "fighter", "model": "j20", "count": 1}],
        "positions": [{"side": "red", "role": "fighter", "model": "j20", "lat": 30.0, "lon": 120.0}],
    }
    spec = RequirementSpec.model_validate(
        {
            "raw": requirement,
            "positions": [
                {
                    "side": "red",
                    "role_key": "fighter",
                    "model_key": "j16",
                    "lat": 30.0,
                    "lon": 120.0,
                    "ref": {"quote": "30 度北 120 度东", "start": requirement.index("30 度北"), "end": requirement.index("30 度北") + len("30 度北 120 度东")},
                }
            ],
        }
    )

    result = compare_case(case, spec)

    assert result["category_metrics"]["positions"]["spec"]["recall"] == 0.0


def test_position_metric_ignores_region_fallback_facts():
    requirement = "红方 1 架战斗机在 30 度北 120 度东巡逻；蓝方 1 架战斗机在北纬 35 度 东经 125 度警戒"
    case = {
        "id": "position-region",
        "requirement": requirement,
        "entities": [{"side": "red", "role": "fighter", "count": 1}],
        "positions": [{"side": "red", "role": "fighter", "lat": 30.0, "lon": 120.0}],
    }
    spec, error = extract_requirement_spec(requirement)

    result = compare_case(case, spec, error)

    assert any(fact.kind == "region" for fact in spec.positions)
    assert result["category_metrics"]["positions"]["spec"]["precision"] == 1.0
    assert result["category_metrics"]["positions"]["spec"]["recall"] == 1.0


def test_r3_fact_fields_have_backward_compatible_defaults():
    from afsim_lg.domain.requirement.model import (
        PositionFact,
        RelationFact,
        TacticFact,
        UnitFact,
    )

    ref = {"quote": "红方", "start": 0, "end": 2}
    unit = UnitFact(side="red", role_key="fighter", role_word="战斗机", ref=ref)
    tactic = TacticFact(key="low_alt_penetration", alias="低空突防", tier=1, grounding_level="approximated", ref=ref)
    relation = RelationFact(relation="separation", ref=ref)
    position = PositionFact(lat=30.0, lon=120.0, ref=ref)

    assert unit.commander is None
    assert tactic.side is None and tactic.role_key is None and tactic.value == {}
    assert relation.motion is None
    assert position.kind == "point"
    tactic.value["actor_slot"] = "wingman"
    assert TacticFact(key="wingman_cover", alias="僚机掩护", tier=2, grounding_level="approximated", ref=ref).value == {}


def test_r3_commander_is_bound_to_unit_and_command_span():
    requirement = "红方 2 架战斗机和 1 架预警机巡逻，其中一架预警机负责指挥，仿真 240 秒"

    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    commander = next(unit for unit in spec.units if unit.role_key == "awacs")
    assert commander.commander is True
    assert commander.side_ref.quote == "红方"
    assert "负责指挥" in commander.ref.quote
    assert requirement[commander.ref.start : commander.ref.end] == commander.ref.quote
    assert all(unit.commander is None for unit in spec.units if unit.role_key != "awacs")


def test_r3_tactics_bind_side_role_slots_and_low_altitude_suppression():
    requirement = (
        "红方 2 架战斗机巡逻；蓝方 2 架战斗机低空突防接近，"
        "红方发现目标后由僚机掩护并反击，仿真 240 秒"
    )
    spec, error = extract_requirement_spec(requirement)
    low = next(fact for fact in spec.tactics if fact.key == "low_alt_penetration")
    cover = next(fact for fact in spec.tactics if fact.key == "wingman_cover")

    assert error == ""
    assert (low.side, low.role_key) == ("blue", "fighter")
    assert low.value == {"altitude_profile": "low", "suppressed": False}
    assert low.side_ref.quote == "蓝方"
    assert (cover.side, cover.role_key) == ("red", "fighter")
    assert cover.value["member_roles"] == ["leader", "wingman"]
    assert cover.value["actor_slot"] == "wingman"
    assert cover.side_ref.quote == "红方"
    for fact in (low, cover):
        assert requirement[fact.ref.start : fact.ref.end] == fact.ref.quote
        assert requirement[fact.side_ref.start : fact.side_ref.end] == fact.side_ref.quote

    suppressed, error = extract_requirement_spec(
        "红方 2 架战斗机低空突防，高度 8000 米，仿真 120 秒"
    )
    low = next(fact for fact in suppressed.tactics if fact.key == "low_alt_penetration")
    assert error == ""
    assert low.value["suppressed"] is True
    assert low.value["suppression_reason"] == "explicit_altitude"
    assert low.value["altitude_m"] == 8000.0


def test_r3_ordinal_binds_subject_anchor_and_distance():
    requirement = "红方 1 架预警机和 1 架战斗机，前者在后方 100 公里警戒"

    spec, error = extract_requirement_spec(requirement)
    relation = next(fact for fact in spec.relations if fact.relation == "ordinal")

    assert error == ""
    assert relation.subject_side == "red"
    assert relation.subject_role == "awacs"
    assert relation.anchor_role == "fighter"
    assert relation.bearing_deg == 180.0
    assert relation.distance_km == 100.0
    assert requirement[relation.ref.start : relation.ref.end] == relation.ref.quote


def test_r3_positions_distinguish_point_and_region_sources():
    requirement = (
        "红方 1 架战斗机在 30 度南 120 度西部署；"
        "蓝方 1 架战斗机在 34 度北 119 度东巡逻；"
        "绿方 1 架战斗机在北纬 35 度 东经 120 度巡逻"
    )

    spec, error = extract_requirement_spec(requirement)
    positions = {(fact.side, fact.kind): fact for fact in spec.positions}

    assert error == ""
    assert positions[("red", "point")].lat == -30.0
    assert positions[("red", "point")].lon == -120.0
    assert positions[("blue", "point")].lat == 34.0
    assert positions[("blue", "point")].lon == 119.0
    assert positions[("green", "region")].lat == 35.0
    assert positions[("green", "region")].lon == 120.0
    for fact in spec.positions:
        assert requirement[fact.ref.start : fact.ref.end] == fact.ref.quote
        assert requirement[fact.side_ref.start : fact.side_ref.end] == fact.side_ref.quote


@pytest.mark.parametrize(
    ("requirement", "motion"),
    [
        ("红方战斗机与蓝方战斗机相距 100 公里，双方相向飞行", "head_on"),
        ("红方战斗机追击蓝方战斗机", "pursuit"),
        ("红方战斗机与蓝方战斗机背向飞行", "diverge"),
    ],
)
def test_r3_relations_capture_relative_motion(requirement, motion):
    spec, error = extract_requirement_spec(requirement)
    relation = next(fact for fact in spec.relations if fact.motion == motion)

    assert error == ""
    assert relation.motion == motion
    assert requirement[relation.ref.start : relation.ref.end] == relation.ref.quote
    if "100 公里" in requirement:
        assert relation.distance_km == 100.0
        assert "相向" in relation.ref.quote


def test_r3_motion_captures_route_headings_delay_clearance_and_patrol_guard():
    requirement = (
        "红方 2 架战斗机向东飞行，120 秒后转向正北，绕过 30 公里处的禁飞区；"
        "蓝方 2 架战斗机向西飞行，仿真 300 秒"
    )
    spec, error = extract_requirement_spec(requirement)
    headings = {(fact.side, fact.value["heading_deg"]) for fact in spec.motion if fact.kind == "heading"}
    turn = next(fact for fact in spec.motion if fact.kind == "turn")
    detour = next(fact for fact in spec.motion if fact.kind == "detour")

    assert error == ""
    assert headings == {("red", 90.0), ("blue", 270.0)}
    assert all(fact.value["route_only"] is True for fact in spec.motion if fact.kind == "heading")
    assert turn.value["delay_sec"] == 120.0
    assert "120 秒" in turn.ref.quote and "转向正北" in turn.ref.quote
    assert detour.value["clearance_km"] == 30.0
    assert "30 公里" in detour.ref.quote
    for fact in spec.motion:
        assert requirement[fact.ref.start : fact.ref.end] == fact.ref.quote
        if fact.side_ref is not None:
            assert requirement[fact.side_ref.start : fact.side_ref.end] == fact.side_ref.quote

    patrol_spec, error = extract_requirement_spec(
        "红方 2 架战斗机巡逻，120 秒后转向正北，仿真 300 秒"
    )
    patrol = next(fact for fact in patrol_spec.motion if fact.kind == "patrol")
    assert error == ""
    assert patrol.value["suppress_turn"] is True
    assert patrol.value["suppressed"] is True
    assert patrol.value["suppression_reason"] == "timed_turn"


def test_r3_requirement_package_has_no_rules_imports():
    package = Path(__file__).resolve().parents[1] / "afsim_lg" / "domain" / "requirement"
    violations = []
    for path in package.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(
                "afsim_lg.domain.rules"
            ):
                violations.append(f"{path.name}:{node.lineno}")
            elif isinstance(node, ast.Import):
                violations.extend(
                    f"{path.name}:{node.lineno}"
                    for alias in node.names
                    if alias.name.startswith("afsim_lg.domain.rules")
                )
    assert violations == []


def test_negated_equipment_term_is_not_also_extracted_as_positive():
    requirement = "红方 1 架电子战飞机不携带干扰机，在 30 度北 120 度东巡逻，仿真 180 秒"

    spec, error = extract_requirement_spec(requirement)

    assert error == ""
    jammer = [fact for fact in spec.equipment if fact.item == "jammer"]
    assert [(fact.polarity, fact.ref.quote) for fact in jammer] == [
        ("negative", "不携带干扰机")
    ]


def test_p2_coordinated_parallel_models_and_implicit_comm_recipient():
    """并列同角色双型号（和字连接）不得合并；隐式通信接收方应自动补齐数量 1。"""
    spec18, err18 = extract_requirement_spec(
        "红方 2 架直-20和 2 架直-9在 31.6 度北 119.2 度东空域机动，仿真 600 秒"
    )
    assert err18 == ""
    assert [(u.side, u.role_key, u.model_key, u.count) for u in spec18.units] == [
        ("red", "helicopter", "z20", 2),
        ("red", "helicopter", "z9", 2),
    ]

    spec20, err20 = extract_requirement_spec(
        "红方 1 艘辽宁舰和 1 艘山东舰在 21.8 度北 121.6 度东海域航行，蓝方 1 架 P-8A Poseidon 反潜机监视，仿真 600 秒"
    )
    assert err20 == ""
    assert [(u.side, u.role_key, u.model_key, u.count) for u in spec20.units] == [
        ("red", "carrier", "type001", 1),
        ("red", "carrier", "type002", 1),
        ("blue", "asw_aircraft", None, 1),
    ]

    spec98, err98 = extract_requirement_spec(
        "红方 1 个观通站在 24.5 度北 118.8 度东岸基部署，每隔 45 秒向红方指挥所发送一次海面态势摘要，蓝方 1 艘 Type 071 船坞登陆舰航行，仿真 300 秒"
    )
    assert err98 == ""
    assert any(
        u.side == "red" and u.role_key == "command_post" and u.count == 1
        for u in spec98.units
    )
