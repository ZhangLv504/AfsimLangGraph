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
