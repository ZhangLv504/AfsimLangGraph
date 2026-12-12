"""输出格式键的一致性契约：注册表、请求校验、命令行、接口与前端类型必须同源。

按《长期架构设计与分阶段实施手册》§6.2：有效格式键集中到
`afsim_lg.application.formats`，各入口的校验集合由本文件锁定。
历史数据库读取的格式投影（含 `asset` 等旧取值）保持独立，不纳入注册表。
"""

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from afsim_lg import cli
from afsim_lg.application.formats import (
    BLUEPRINT_FORMAT,
    DEFAULT_OUTPUT_FORMAT,
    OUTPUT_FORMAT_KEYS,
    OUTPUT_FORMATS,
    format_choices,
    format_from_chain,
    format_labels,
    format_spec,
    is_blueprint_format,
    is_output_format,
    run_prefix_for,
    supports_customer_override,
)
from afsim_lg.application.requests import (
    VALID_OUTPUT_FORMATS,
    GenerationRequest,
    resolve_request,
)
from afsim_lg.application.results import GenerationResult
from afsim_lg.config import get_settings
from afsim_lg.db.repository import _format_of
from afsim_lg.laydown.build import deploy
from afsim_lg.ui_data import FORMAT_LABELS

ROOT = Path(__file__).resolve().parents[1]
TS_TYPES = ROOT / "web" / "src" / "api" / "types.ts"


def _report(**overrides) -> dict:
    report = {
        "run_id": "format-contract",
        "status": "passed",
        "deliverable": True,
        "mode": "laydown",
        "format": "single",
        "behavior_layer": "none",
        "degradations": [],
        "run_dir": ".",
        "parse_error": "",
        "laydown": {"platforms": []},
        "mission": {"ok": True},
        "checks": [],
        "evidence": {},
        "capabilities": {},
    }
    report.update(overrides)
    return report


def test_registry_is_the_single_source_of_format_keys() -> None:
    assert OUTPUT_FORMAT_KEYS == ("single", "blueprint")
    assert format_choices() == list(OUTPUT_FORMAT_KEYS)
    assert VALID_OUTPUT_FORMATS == OUTPUT_FORMAT_KEYS
    assert DEFAULT_OUTPUT_FORMAT in OUTPUT_FORMATS
    assert all(is_output_format(key) for key in OUTPUT_FORMAT_KEYS)
    assert not is_output_format("asset")
    assert not is_output_format(None)
    with pytest.raises(ValueError):
        format_spec("asset")


def test_legacy_chain_maps_to_registered_formats_only() -> None:
    assert format_from_chain("blueprint") == "blueprint"
    assert format_from_chain("laydown") == "single"
    assert format_from_chain("auto") == "single"
    assert format_from_chain(None) == "single"
    # 历史取值不通过注册表投影，交给数据库读取侧独立处理
    assert format_from_chain("asset") == "single"


def test_customer_override_capability_matches_registry() -> None:
    assert supports_customer_override("blueprint") is True
    assert supports_customer_override("single") is False
    assert supports_customer_override("asset") is False
    for key in OUTPUT_FORMAT_KEYS:
        assert OUTPUT_FORMATS[key].supports_customer_override == (
            supports_customer_override(key)
        )


def test_blueprint_dispatch_and_run_prefix_come_from_registry() -> None:
    assert is_blueprint_format(BLUEPRINT_FORMAT) is True
    assert is_blueprint_format("single") is False
    assert is_blueprint_format("asset") is False
    assert is_blueprint_format(None) is False
    assert OUTPUT_FORMATS[BLUEPRINT_FORMAT].key == BLUEPRINT_FORMAT

    # 蓝图目录前缀固定为蓝图键；单文件沿用调用方的模式名或链路名
    assert run_prefix_for("blueprint", "laydown") == "blueprint"
    assert run_prefix_for("blueprint", "tactic") == "blueprint"
    assert run_prefix_for("single", "laydown") == "laydown"
    assert run_prefix_for("single", "tactic") == "tactic"
    assert run_prefix_for("asset", "laydown") == "laydown"


def test_resolve_request_accepts_registry_and_rejects_unknown() -> None:
    for key in OUTPUT_FORMAT_KEYS:
        resolved = resolve_request(
            GenerationRequest(requirement="红方巡逻", output_format=key)
        )
        assert resolved.output_format == key

    with pytest.raises(ValueError, match="未知 output_format"):
        resolve_request(
            GenerationRequest(requirement="红方巡逻", output_format="asset")
        )

    assert (
        resolve_request(GenerationRequest(requirement="红方巡逻", chain="blueprint")).output_format
        == "blueprint"
    )
    assert (
        resolve_request(GenerationRequest(requirement="红方巡逻")).output_format
        == DEFAULT_OUTPUT_FORMAT
    )

    with pytest.raises(ValueError, match="customer_path"):
        resolve_request(
            GenerationRequest(
                requirement="红方巡逻",
                output_format="single",
                customer_path="customer.json",
            )
        )


def test_compat_deploy_rejects_unknown_format_without_creating_run_dir(
    tmp_path,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()

    with pytest.raises(ValueError, match="未知 output_format"):
        deploy("红方巡逻", output_format="asset", runs_dir=runs_dir)

    assert list(runs_dir.iterdir()) == []


def test_cli_format_choices_follow_registry(tmp_path, monkeypatch, capsys) -> None:
    settings = replace(get_settings(), project_root=tmp_path, runs_dir=tmp_path / "runs")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    captured: list[GenerationRequest] = []

    def fake_generate(request):
        captured.append(request)
        return GenerationResult.from_report(
            _report(format=request.output_format or "single")
        )

    monkeypatch.setattr(cli, "generate", fake_generate)

    for key in OUTPUT_FORMAT_KEYS:
        assert cli.main(["laydown", "红方巡逻", "--format", key]) == 0
        assert captured[-1].output_format == key
        capsys.readouterr()

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["laydown", "红方巡逻", "--format", "asset"])
    assert exc_info.value.code == 2

    # 客户覆盖表只允许注册表中声明支持的格式
    assert (
        cli.main(["laydown", "红方巡逻", "--format", "single", "--customer", "c.json"])
        == 2
    )


def test_web_schema_format_literal_matches_registry() -> None:
    from afsim_lg.web import schemas

    assert set(get_args(schemas.OutputFormat)) == set(OUTPUT_FORMAT_KEYS)

    for key in OUTPUT_FORMAT_KEYS:
        payload = schemas.GenerateRequest(requirement="红方巡逻", format=key)
        assert payload.format == key

    with pytest.raises(ValidationError):
        schemas.GenerateRequest(requirement="红方巡逻", format="asset")

    with pytest.raises(ValidationError, match="customer_override"):
        schemas.GenerateRequest(
            requirement="红方巡逻", format="single", customer_override="c.json"
        )
    assert (
        schemas.GenerateRequest(
            requirement="红方巡逻", format="blueprint", customer_override="c.json"
        ).customer_override
        == "c.json"
    )


def test_repository_keeps_independent_historical_projection() -> None:
    """新报告的显式格式键与注册表一致；历史取值仍按数据库侧口径独立投影。"""
    for key in OUTPUT_FORMAT_KEYS:
        assert _format_of({"format": key}) == key

    assert _format_of({"chain": "blueprint"}) == "blueprint"
    assert _format_of({"chain": "asset"}) == "asset"
    assert _format_of(None, "blueprint") == "blueprint"
    assert _format_of({"format": "unknown-key", "chain": "laydown"}) == "single"


def test_display_labels_follow_registry() -> None:
    assert FORMAT_LABELS == format_labels()
    assert set(FORMAT_LABELS) == set(OUTPUT_FORMAT_KEYS)


def test_frontend_output_format_union_matches_registry() -> None:
    source = TS_TYPES.read_text(encoding="utf-8")
    match = re.search(r"export type OutputFormat = ([^\n]+)", source)
    assert match is not None, "web/src/api/types.ts 缺少 OutputFormat 声明"

    declared = tuple(re.findall(r"'([^']+)'", match.group(1)))
    assert declared == OUTPUT_FORMAT_KEYS
    assert json.loads(json.dumps(declared)) == list(OUTPUT_FORMAT_KEYS)
