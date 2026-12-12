"""对照既有 v2 报告、CLI 和数据库投影。所有运行仅使用离线替身。"""

import json
from dataclasses import replace

import pytest

from afsim_lg import cli
from afsim_lg.laydown import build, fallback_synth
from afsim_lg.laydown.capability import CapabilityItem, CapabilityReport
from afsim_lg.laydown.schema import Laydown


COMMON = set("""
    schema_version run_id requirement chain mode format fallback_to_laydown
    deliverable behavior_layer degradations status fail fail_reason default_fallbacks
    parse_error laydown laydown_summary decisions behavior contract mission checks
    issues evidence repairs attempts capabilities run_dir
""".split())


@pytest.fixture
def run_case(tmp_path, monkeypatch):
    """固定时变输入，仅用假尝试产生最终结果，保留真实收尾和写盘。"""
    settings = replace(build.get_settings(), runs_dir=tmp_path, requirement_spec_mode="shadow")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(fallback_synth, "synthesize_laydown", lambda *_: (None, ""))

    def run(case, *, mode="laydown", meta=None):
        requirement = " " if case == "empty" else "离线报告"
        extra = {} if meta is None else meta
        extra["extension"] = {"text": "中文", "optional": None}
        capabilities = CapabilityReport()
        if case in {"hard", "soft", "approx"}:
            item = CapabilityItem(
                "approximated" if case == "approx" else "unsupported",
                "test", "示例", "边界", (0, 2), "soft" if case == "soft" else "hard",
            )
            capabilities = CapabilityReport((item,))
        monkeypatch.setattr(build, "scan", lambda _: capabilities)

        def extract(raw):
            if case == "exception":
                raise RuntimeError("spec error")
            return build.RequirementSpec(raw=raw), "spec error" if case == "spec" else ""

        def parse(raw, *, spec):
            layout = Laydown(scenario=raw)
            if case == "fallback":
                layout.default_fallbacks = ["默认值"]
            return layout, "parse error" if case == "parse" else ""

        def attempt(layout, *args, **kwargs):
            if case in {"empty", "hard", "spec", "exception", "parse"}:
                pytest.fail("提前返回分支不应执行尝试")
            # 模拟渲染时原地追加的格式元数据。
            extra["components"] = ["example"]
            if case == "timeout":
                return {
                    "passed": False, "mission": {"ok": False, "errors": [], "timed_out": True},
                    "checks": [], "evidence": {}, "behavior": {},
                    "contract": build._contract_of(layout),
                }
            return {
                "passed": True, "mission": {"ok": True, "errors": []},
                "checks": [], "evidence": {"test": 1}, "behavior": {},
                "contract": build._contract_of(layout),
            }

        monkeypatch.setattr(build, "extract_requirement_spec", extract)
        monkeypatch.setattr(build, "parse_laydown", parse)
        monkeypatch.setattr(build, "_attempt", attempt)
        return build.deploy(requirement, case, mode=mode, meta=extra, fallback_to_laydown=False)

    return run


@pytest.mark.parametrize(
    "case,mode,status,code,fail",
    [
        ("empty", "tactic", "failed", "EMPTY_INPUT", 1),
        ("hard", "laydown", "unsupported", "CAPABILITY_HARD_UNSUPPORTED", 1),
        ("hard", None, "failed", "CAPABILITY_HARD_UNSUPPORTED", 1),
        ("spec", "laydown", "failed", "SPEC_EXTRACTION_FAILED", 1),
        ("exception", "tactic", "failed", "SPEC_EXTRACTION_FAILED", 1),
        ("parse", "laydown", "failed", "PARSE_FAILED", 1),
        ("normal", "laydown", "passed", None, 0),
        ("fallback", "laydown", "degraded", None, -1),
        ("approx", "laydown", "degraded", None, 0),
        ("approx", None, "approximated", None, 0),
        ("soft", "laydown", "unsupported", None, 1),
    ],
)
def test_v2_manifest_contract(run_case, tmp_path, case, mode, status, code, fail):
    report = run_case(case, mode=mode)
    root = tmp_path / case
    text = (root / "manifest.json").read_text(encoding="utf-8")
    assert text == json.dumps(report, ensure_ascii=False, indent=2)
    assert json.loads(text) == json.loads(json.dumps(report))
    keys = COMMON | {"extension"}
    if code:
        keys.add("error_code")
    else:
        keys.update(("warnings", "behavior_residual", "components"))
        assert report["components"] == ["example"]
        assert report["evidence"] == {"test": 1}
        assert bool(report["warnings"]) == (case in {"fallback", "approx"})
    if case == "parse" or not code:
        keys.add("requirement_spec_summary")
    assert set(report) == keys
    assert report["schema_version"] == 2
    assert report["extension"] == {"text": "中文", "optional": None}
    assert report["run_id"] == case and report["run_dir"] == str(root)
    assert report["chain"] == "laydown" and report["format"] == "single"
    assert report["mode"] == (mode or "laydown")
    assert report["fallback_to_laydown"] is False
    assert report["status"] == status and report["fail"] == fail
    assert report["deliverable"] is (fail != 1)
    assert report.get("error_code") == code
    assert report["attempts"] == (0 if code else 1)
    assert report["parse_error"] == ("parse error" if case == "parse" else "")
    assert report["repairs"] == []
    if code:
        assert report["contract"] == report["evidence"] == report["behavior"] == {}
        assert report["mission"]["ok"] is False
        assert report["fail_reason"]
        assert len(report["checks"]) == len(report["issues"]) == (0 if case == "parse" else 1)
    if case in {"spec", "exception"}:
        assert report["capabilities"] == {}
        assert (root / "requirement_spec.error.txt").read_text(encoding="utf-8") == report["fail_reason"]
        assert not (root / "laydown.json").exists()
    else:
        assert report["decisions"] == json.loads((root / "decisions.json").read_text(encoding="utf-8"))
    summary = cli._laydown_summary(report)
    for key in ("mode", "format", "run_id", "status", "deliverable", "fail", "fail_reason", "checks"):
        assert summary[key] == report[key]


@pytest.mark.parametrize("case", ["empty", "hard", "spec", "parse", "normal", "fallback", "soft"])
def test_database_reads_report(run_case, tmp_path, case):
    pytest.importorskip("sqlalchemy")
    from afsim_lg.db.repository import payload_from_run

    report = run_case(case)
    payload = payload_from_run(tmp_path / case)
    assert payload["manifest_json"] == json.loads(json.dumps(report))
    for key in ("status", "mode", "attempts", "run_id"):
        assert payload[key] == report[key]
    assert payload["chain"] == report["format"]


def test_existing_metadata_precedence(run_case, tmp_path):
    """旧 meta 在最后合并。变更保留字段策略应单独评审。"""
    report = run_case("empty", meta={"fail_reason": "外部诊断"})
    assert report["fail_reason"] == "外部诊断"
    assert json.loads((tmp_path / "empty" / "manifest.json").read_text(encoding="utf-8")) == report


def test_completed_failure_has_diagnostics_and_does_not_count_skipped_repairs(run_case):
    """执行失败仍有收尾字段，跳过修复不能多算一次执行。"""
    report = run_case("timeout")
    assert report["status"] == "failed" and not report["deliverable"]
    assert report["error_code"] == "ENVIRONMENT_ERROR"
    assert report["attempts"] == 1
    assert [item["status"] for item in report["repairs"]] == ["skipped"]
    assert report["warnings"] == build._warnings_of(report["checks"]) == []
    assert report["behavior_residual"] == {"clauses": [], "unmapped": 0}
    assert report["issues"] and report["contract"]
