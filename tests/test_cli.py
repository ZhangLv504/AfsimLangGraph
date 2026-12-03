"""CLI 摘要透明化字段测试。"""

from afsim_lg.cli import _laydown_summary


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
    assert "purity" not in summary


def test_laydown_summary_exposes_purity_when_enabled(tmp_path):
    purity = {
        "enabled": True,
        "level": "P0",
        "pure": False,
        "violations": [
            {"category": "behavior_tactic", "detail": "low_alt_penetration"}
        ],
    }
    report = {
        "run_id": "cli-purity",
        "status": "failed",
        "run_dir": str(tmp_path),
        "parse_error": "",
        "laydown": {"platforms": []},
        "behavior": {},
        "behavior_residual": {"clauses": [], "unmapped": 0},
        "mission": {"ok": False},
        "checks": [],
        "evidence": {},
        "capabilities": {},
        "purity": purity,
    }

    summary = _laydown_summary(report)

    assert summary["purity"] == purity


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
