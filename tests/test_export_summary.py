"""只读导出器「导出运行摘要 JSON」：只读源运行目录，不触发模型与仿真。"""

import json
from dataclasses import replace

import pytest

from afsim_lg import cli
from afsim_lg.application.export import (
    EXPORT_VERSION,
    ExportError,
    build_run_summary,
    export_run_summary,
)
from afsim_lg.config import get_settings


def _write_run(run_dir, manifest: dict, *, files: dict[str, str] | None = None) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for name, text in (files or {}).items():
        path = run_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _snapshot(run_dir) -> dict[str, tuple[int, str]]:
    return {
        path.relative_to(run_dir).as_posix(): (
            path.stat().st_size,
            path.read_text(encoding="utf-8", errors="replace"),
        )
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
    }


def _v2_manifest(**overrides) -> dict:
    manifest = {
        "schema_version": 2,
        "run_id": "laydown-20261212-101010",
        "requirement": "红方 1 个坦克营在台岛北侧展开，蓝方 2 架战机巡逻",
        "chain": "laydown",
        "mode": "tactic",
        "format": "single",
        "status": "degraded",
        "deliverable": True,
        "fail_reason": "",
        "parse_error": "",
        "attempts": 2,
        "behavior_layer": "L1_macro",
        "degradations": [{"code": "BEHAVIOR_APPROXIMATED", "detail": "行为近似"}],
        "checks": [
            {"name": "阵营", "ok": True, "severity": "error", "detail": "红蓝齐全"},
            {
                "name": "探测距离",
                "ok": False,
                "severity": "error",
                "code": "REQ_RANGE",
                "detail": "需求 150 km，实测 120 km",
            },
            {"name": "客户组件", "ok": True, "severity": "warning", "detail": "说明项"},
        ],
        "issues": [{"code": "REQ_RANGE", "path": "platforms[0]", "severity": "error"}],
        "capabilities": {
            "unsupported": [],
            "approximated": [{"clause": "声呐"}],
            "blocking": {"hard": [], "soft": [{"clause": "轨道"}]},
        },
        "laydown": None,
        "run_dir": "workspace/runs/laydown-20261212-101010",
    }
    manifest.update(overrides)
    return manifest


def test_v2_summary_keeps_chinese_and_reads_null_values(tmp_path) -> None:
    run_dir = tmp_path / "laydown-20261212-101010"
    _write_run(run_dir, _v2_manifest(), files={"main.txt": "想定正文\n", "output/events.evt": ""})

    summary = build_run_summary(run_dir)

    assert summary["export_version"] == EXPORT_VERSION
    assert summary["schema_version"] == 2
    assert summary["run_id"] == "laydown-20261212-101010"
    assert summary["requirement"].startswith("红方 1 个坦克营")
    assert summary["format"] == "single"
    assert summary["mode"] == "tactic"
    assert summary["status"] == "degraded"
    assert summary["deliverable"] is True
    assert summary["attempts"] == 2
    assert summary["behavior_layer"] == "L1_macro"
    assert summary["degradations"][0]["code"] == "BEHAVIOR_APPROXIMATED"
    assert summary["checks"] == {
        "total": 3,
        "passed": 2,
        "failed": 1,
        "warnings": 1,
        "failed_items": [
            {
                "name": "探测距离",
                "code": "REQ_RANGE",
                "severity": "error",
                "detail": "需求 150 km，实测 120 km",
            }
        ],
    }
    assert summary["issues"] == [
        {"code": "REQ_RANGE", "path": "platforms[0]", "severity": "error"}
    ]
    assert summary["capabilities"] == {
        "unsupported": 0,
        "approximated": 1,
        "blocking_hard": 0,
        "blocking_soft": 1,
    }
    assert summary["unknown_fields"] == []
    assert summary["model_calls"] is None
    assert [item["name"] for item in summary["artifacts"]] == [
        "main.txt",
        "manifest.json",
        "output/events.evt",
    ]
    assert all(item["size"] >= 0 for item in summary["artifacts"])


def test_v1_report_without_version_and_format_is_projected(tmp_path) -> None:
    run_dir = tmp_path / "blueprint-old"
    manifest = {
        "run_id": "blueprint-old",
        "requirement": "旧报告",
        "chain": "blueprint",
        "status": "passed",
        "checks": [],
    }
    _write_run(run_dir, manifest)

    summary = build_run_summary(run_dir)

    # 缺 schema_version 与 contract.manifest_schema_version 同口径，按 v1 处理
    assert summary["schema_version"] == 1
    assert summary["format"] == "blueprint"
    assert summary["deliverable"] is None
    assert summary["attempts"] == 0
    assert summary["checks"]["total"] == 0
    assert summary["issues"] == []
    assert summary["capabilities"]["unsupported"] == 0


def test_explicit_null_schema_version_is_treated_as_v1(tmp_path) -> None:
    run_dir = tmp_path / "null-version"
    _write_run(run_dir, _v2_manifest(schema_version=None))

    assert build_run_summary(run_dir)["schema_version"] == 1


@pytest.mark.parametrize("bad", [True, False, "2", 0, -1, 99, 2.0, [2]])
def test_illegal_or_unsupported_schema_version_is_none(tmp_path, bad) -> None:
    run_dir = tmp_path / "bad-version"
    _write_run(run_dir, _v2_manifest(schema_version=bad))

    summary = build_run_summary(run_dir)

    assert summary["schema_version"] is None
    assert summary["format"] == "single"


def test_known_schema_versions_are_preserved(tmp_path) -> None:
    for version in (1, 2):
        run_dir = tmp_path / f"version-{version}"
        _write_run(run_dir, _v2_manifest(schema_version=version))
        assert build_run_summary(run_dir)["schema_version"] == version


def test_shadow_requirement_spec_summary_is_not_unknown(tmp_path) -> None:
    run_dir = tmp_path / "shadow"
    manifest = _v2_manifest(
        requirement_spec_summary={"units": 2, "residual": 0},
        components=["RADAR_200KM_9000MHZ"],
        customer={"radar": {"type": "CUSTOMER_RADAR"}},
    )
    _write_run(run_dir, manifest)

    summary = build_run_summary(run_dir)

    assert summary["unknown_fields"] == []


def test_empty_and_missing_fields_do_not_crash(tmp_path) -> None:
    run_dir = tmp_path / "minimal"
    _write_run(run_dir, {"schema_version": 2})

    summary = build_run_summary(run_dir)

    assert summary["run_id"] == "minimal"
    assert summary["requirement"] == ""
    assert summary["mode"] is None
    assert summary["format"] == "single"
    assert summary["status"] is None
    assert summary["degradations"] == []
    assert summary["default_fallbacks"] == []
    assert summary["unknown_fields"] == []


def test_unknown_fields_are_listed_with_types(tmp_path) -> None:
    run_dir = tmp_path / "unknown"
    manifest = _v2_manifest(future_field={"a": 1}, another_one=[1, 2], status="passed")
    _write_run(run_dir, manifest)

    summary = build_run_summary(run_dir)

    assert summary["unknown_fields"] == [
        {"key": "another_one", "type": "list"},
        {"key": "future_field", "type": "dict"},
    ]


def test_non_finite_numbers_are_sanitized(tmp_path) -> None:
    run_dir = tmp_path / "nan"
    manifest = _v2_manifest(degradations=[{"value": float("nan"), "detail": "异常"}])
    _write_run(run_dir, manifest)

    summary = build_run_summary(run_dir)

    assert summary["degradations"] == [{"value": None, "detail": "异常"}]
    json.dumps(summary, ensure_ascii=False, allow_nan=False)


@pytest.mark.parametrize("bad", ["坏报告", 3, {"a": 1}, True])
def test_non_list_degradations_and_fallbacks_fall_back_to_empty(tmp_path, bad) -> None:
    run_dir = tmp_path / "bad-lists"
    _write_run(run_dir, _v2_manifest(degradations=bad, default_fallbacks=bad))

    summary = build_run_summary(run_dir)

    assert summary["degradations"] == []
    assert summary["default_fallbacks"] == []


def test_model_calls_summary_counts_failures_and_elapsed(tmp_path) -> None:
    run_dir = tmp_path / "model-calls"
    calls = [
        {"ok": True, "elapsed_sec": 1.23456},
        {"ok": False, "elapsed_sec": 2.0, "error_category": "timeout"},
        {"ok": True},
        {"ok": True, "elapsed_sec": "慢"},
        {"ok": True, "elapsed_sec": float("inf")},
        "不是字典",
    ]
    _write_run(
        run_dir,
        _v2_manifest(),
        files={"model_calls.json": json.dumps({"calls": calls}, ensure_ascii=False)},
    )

    summary = build_run_summary(run_dir)

    assert summary["model_calls"] == {
        "count": 6,
        "failed": 1,
        "elapsed_sec": 3.2346,
    }
    json.dumps(summary, ensure_ascii=False, allow_nan=False)


def test_model_calls_with_non_list_calls_is_empty_summary(tmp_path) -> None:
    run_dir = tmp_path / "model-calls-bad"
    _write_run(
        run_dir,
        _v2_manifest(),
        files={"model_calls.json": json.dumps({"calls": {"not": "a list"}})},
    )

    assert build_run_summary(run_dir)["model_calls"] == {
        "count": 0,
        "failed": 0,
        "elapsed_sec": 0.0,
    }


def test_export_is_read_only_and_writes_outside_run_dir(tmp_path) -> None:
    run_dir = tmp_path / "laydown-readonly"
    _write_run(
        run_dir,
        _v2_manifest(),
        files={"main.txt": "正文\n", "model_calls.json": json.dumps({"calls": [1, 2, 3]})},
    )
    before = _snapshot(run_dir)
    out = tmp_path / "exports" / "summary.json"

    summary = export_run_summary(run_dir, out)

    assert _snapshot(run_dir) == before
    assert out.is_file()
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written == summary
    assert written["model_calls"] == {"count": 3, "failed": 0, "elapsed_sec": 0.0}
    assert written["requirement"].startswith("红方")


def test_export_refuses_to_write_into_source_run_dir(tmp_path) -> None:
    run_dir = tmp_path / "laydown-guard"
    _write_run(run_dir, _v2_manifest())
    before = _snapshot(run_dir)

    for target in (run_dir / "summary.json", run_dir / "sub" / "summary.json"):
        with pytest.raises(ValueError, match="源运行目录"):
            export_run_summary(run_dir, target)

    with pytest.raises(ValueError, match="绝对路径"):
        export_run_summary(run_dir, "relative/summary.json")

    assert _snapshot(run_dir) == before


def test_missing_or_broken_report_raises_export_error(tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ExportError, match="缺少"):
        build_run_summary(empty)

    with pytest.raises(ExportError, match="不存在"):
        build_run_summary(tmp_path / "not-there")

    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "manifest.json").write_text("{ not json", encoding="utf-8")
    with pytest.raises(ExportError, match="无法解析"):
        build_run_summary(broken)

    array = tmp_path / "array"
    array.mkdir()
    (array / "manifest.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ExportError, match="不是 JSON 对象"):
        build_run_summary(array)


def test_cli_export_summary_prints_and_reports_exit_codes(
    tmp_path, monkeypatch, capsys
) -> None:
    settings = replace(get_settings(), project_root=tmp_path)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    run_dir = tmp_path / "laydown-cli"
    _write_run(run_dir, _v2_manifest())

    assert cli.main(["export-summary", "laydown-cli"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["run_id"] == "laydown-20261212-101010"
    assert printed["requirement"].startswith("红方")

    assert cli.main(["export-summary", "missing-run"]) == 1
    assert "导出失败" in capsys.readouterr().err

    assert (
        cli.main(["export-summary", "laydown-cli", "--out", "laydown-cli/out.json"]) == 2
    )
    assert "配置错误" in capsys.readouterr().err

    out = tmp_path / "cli-export.json"
    assert cli.main(["export-summary", "laydown-cli", "--out", str(out)]) == 0
    capsys.readouterr()
    assert json.loads(out.read_text(encoding="utf-8"))["export_version"] == EXPORT_VERSION

def test_integer_capability_counts_are_exported(tmp_path) -> None:
    """P2-02：manifest 存整数计数时导出摘要不得归零，历史列表格式仍兼容。"""
    run_dir = tmp_path / "laydown-20261215-120000"
    _write_run(
        run_dir,
        _v2_manifest(
            run_id="laydown-20261215-120000",
            capabilities={
                "unsupported": 1,
                "approximated": 1,
                "blocking": {"hard": 1, "soft": 0},
            },
        ),
    )

    summary = build_run_summary(run_dir)

    assert summary["capabilities"] == {
        "unsupported": 1,
        "approximated": 1,
        "blocking_hard": 1,
        "blocking_soft": 0,
    }
    assert build_run_summary(run_dir)["capabilities"] != {
        "unsupported": 0,
        "approximated": 0,
        "blocking_hard": 0,
        "blocking_soft": 0,
    }
