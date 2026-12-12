"""CLI 摘要透明化字段与正交双模式入口测试。"""

import json
from dataclasses import replace

import pytest

from afsim_lg import cli
from afsim_lg.application.results import GenerationResult
from afsim_lg.cli import _laydown_summary
from afsim_lg.config import get_settings


def test_laydown_summary_exposes_behavior_rules_and_residual(tmp_path):
    behavior = {
        "mode": "controlled",
        "rules": [{"id": "cover", "resolution": "approximated"}],
        "macro_expansions": [],
    }
    residual = {"clauses": [], "unmapped": 1}
    report = {
        "run_id": "cli-behavior",
        "status": "failed",
        "deliverable": False,
        "mode": "tactic",
        "format": "single",
        "behavior_layer": "L1_macro",
        "degradations": [],
        "run_dir": str(tmp_path),
        "parse_error": "",
        "laydown": {"platforms": []},
        "behavior": behavior,
        "behavior_residual": residual,
        "mission": {"ok": True},
        "checks": [],
        "evidence": {},
        "capabilities": {},
    }

    summary = _laydown_summary(report)

    assert summary["behavior"] == behavior
    assert summary["behavior_residual"] == residual
    assert summary["deliverable"] is False
    assert summary["mode"] == "tactic"
    assert summary["format"] == "single"
    assert summary["behavior_layer"] == "L1_macro"
    assert "purity" not in summary


def test_cli_laydown_tactic_build_and_blueprint_orthogonal_routing(
    tmp_path, monkeypatch, capsys
):
    calls = []
    settings = replace(get_settings(), project_root=tmp_path)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    def fake_generate(request):
        calls.append(
            {
                "requirement": request.requirement,
                "run_id": request.run_id,
                "mode": request.mode,
                "output_format": request.output_format,
                "customer_path": request.customer_path,
                "fallback_to_laydown": request.fallback_to_laydown,
            }
        )
        return GenerationResult.from_report(
            {
                "run_id": request.run_id or "cli-run",
                "status": "degraded" if request.mode == "laydown" else "passed",
                "deliverable": True,
                "mode": request.mode,
                "format": request.output_format,
                "behavior_layer": "none" if request.mode == "laydown" else "L1_macro",
                "degradations": [{"code": "BEHAVIOR_OMITTED_IN_LAYDOWN"}]
                if request.mode == "laydown"
                else [],
                "run_dir": str(tmp_path),
                "parse_error": "",
                "laydown": {"platforms": []},
                "mission": {"ok": True},
                "checks": [],
                "evidence": {},
                "capabilities": {},
            }
        )

    monkeypatch.setattr(cli, "generate", fake_generate)

    # 1. laydown --format blueprint --customer customer.json -> deliverable=True 返回 0（即使 status=degraded）
    rc = cli.main(
        [
            "laydown",
            "红方巡逻",
            "--format",
            "blueprint",
            "--customer",
            "customer.json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "degraded"
    assert out["deliverable"] is True
    assert calls[-1]["mode"] == "laydown"
    assert calls[-1]["output_format"] == "blueprint"
    assert calls[-1]["customer_path"] == tmp_path / "customer.json"

    # 2. tactic --strict
    rc_tactic = cli.main(["tactic", "红方接战", "--strict"])
    assert rc_tactic == 0
    capsys.readouterr()
    assert calls[-1]["mode"] == "tactic"
    assert calls[-1]["output_format"] == "single"
    assert calls[-1]["fallback_to_laydown"] is False

    # 3. build 作为 tactic 别名
    rc_build = cli.main(["build", "红方接战", "--format", "blueprint"])
    assert rc_build == 0
    capsys.readouterr()
    assert calls[-1]["mode"] == "tactic"
    assert calls[-1]["output_format"] == "blueprint"
    assert calls[-1]["fallback_to_laydown"] is True

    # 4. blueprint 快捷入口支持 --mode tactic
    rc_bp = cli.main(["blueprint", "红方接战", "--mode", "tactic", "--strict"])
    assert rc_bp == 0
    capsys.readouterr()
    assert calls[-1]["mode"] == "tactic"
    assert calls[-1]["output_format"] == "blueprint"
    assert calls[-1]["fallback_to_laydown"] is False

    # 5. --customer 配 --format single 返回配置错误 2
    assert (
        cli.main(["laydown", "红方巡逻", "--format", "single", "--customer", "c.json"])
        == 2
    )

    # 6. --pure 已被移除
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["laydown", "红方巡逻", "--pure"])
    assert exc_info.value.code == 2


def test_cli_returns_1_when_not_deliverable_and_2_on_value_error(tmp_path, monkeypatch):
    def undeliverable(*args, **kwargs):
        return GenerationResult.from_report(
            {
                "run_id": "cli-fail",
                "status": "unsupported",
                "deliverable": False,
                "mode": "laydown",
                "format": "single",
                "behavior_layer": "none",
                "degradations": [],
                "run_dir": str(tmp_path),
                "parse_error": "",
                "laydown": {"platforms": []},
                "mission": {"ok": False},
                "checks": [],
                "evidence": {},
                "capabilities": {},
            }
        )

    monkeypatch.setattr(cli, "generate", undeliverable)
    assert cli.main(["laydown", "空间站"]) == 1

    def bad_config(*args, **kwargs):
        raise ValueError("未知槽位")

    monkeypatch.setattr(cli, "generate", bad_config)
    assert cli.main(["blueprint", "红方巡逻", "--customer", "bad.json"]) == 2


def test_laydown_summary_exposes_fail_and_default_fallbacks(tmp_path):
    report = {
        "run_id": "cli-fallback",
        "status": "passed",
        "fail": -1,
        "fail_reason": "red_x 角色未知，已使用 default_air",
        "default_fallbacks": ["red_x 角色未知，已使用 default_air"],
        "run_dir": str(tmp_path),
        "parse_error": "",
        "laydown": {"platforms": []},
        "behavior": {},
        "behavior_residual": {"clauses": [], "unmapped": 0},
        "mission": {"ok": True},
        "checks": [],
        "evidence": {},
        "capabilities": {},
    }

    summary = _laydown_summary(report)

    assert summary["fail"] == -1
    assert "default_air" in summary["fail_reason"]
    assert len(summary["default_fallbacks"]) == 1
