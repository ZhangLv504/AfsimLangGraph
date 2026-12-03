"""回归集报告与单例异常隔离的单元测试。"""

from pathlib import Path
from types import SimpleNamespace

from afsim_lg import regression

REPORT = {
    "status": "passed",
    "mission": {"ok": True},
    "checks": [{"name": "需求阵营", "ok": True, "detail": "阵营齐全"}],
    "evidence": {"evt_present": True, "fires": 1},
}


def _patch_settings(monkeypatch, tmp_path):
    """把项目根与产物目录指到临时目录，避免污染真实 workspace。"""
    monkeypatch.setattr(
        regression,
        "get_settings",
        lambda: SimpleNamespace(
            project_root=tmp_path,
            workspace_root=tmp_path / "workspace",
            runs_dir=tmp_path / "runs",
        ),
    )


def test_formation_case_does_not_assume_detection_without_distance():
    case = next(item for item in regression.CASES if item["name"] == "laydown-formation")

    assert "metrics" not in case
    assert case["route"] == "laydown"


def test_run_all_writes_reports(tmp_path, monkeypatch):
    """报告应统计通过率并写出 JSON 与 Markdown。"""
    _patch_settings(monkeypatch, tmp_path)
    statuses = iter(["passed", "failed"])

    def fake_deploy(requirement, run_id, with_behavior=False):
        """交替返回通过与失败的部署态报告。"""
        status = next(statuses)
        return {
            "status": status,
            "mission": {"ok": status == "passed"},
            "checks": [{"name": "需求阵营", "ok": status == "passed", "detail": "x"}],
            "evidence": {"evt_present": True},
        }

    monkeypatch.setattr(regression, "deploy", fake_deploy)

    report = regression.run_all(
        [
            {"name": "a", "requirement": "r1"},
            {"name": "b", "requirement": "r2"},
        ],
        report_dir="reports",
    )
    assert report["summary"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "pass_rate": 0.5,
        "generations": 2,
        "avg_generations": 1.0,
        "elapsed_sec": report["summary"]["elapsed_sec"],
        "by_route": {"laydown": {"total": 2, "passed": 1}},
    }
    root = tmp_path / "reports"
    assert (root / "report.json").is_file()
    markdown = (root / "report.md").read_text(encoding="utf-8")
    assert "| a | laydown | PASS" in markdown
    assert "| b | laydown | FAIL" in markdown


def test_run_all_defaults_to_configured_workspace(tmp_path, monkeypatch):
    """未显式指定报告目录时，写到 workspace_root/regressions。"""
    _patch_settings(monkeypatch, tmp_path)
    monkeypatch.setattr(
        regression,
        "deploy",
        lambda requirement, run_id, with_behavior=False: dict(REPORT),
    )

    report = regression.run_all([{"name": "a", "requirement": "r1"}])

    assert Path(report["report_dir"]).parent == tmp_path / "workspace" / "regressions"


def test_run_case_records_exception(tmp_path, monkeypatch):
    """单个用例异常应被记录而不是中断回归集。"""
    _patch_settings(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        """模拟运行崩溃。"""
        raise RuntimeError("model down")

    monkeypatch.setattr(regression, "deploy", boom)
    result = regression.run_case({"name": "x", "requirement": "r"}, 1)
    assert result["passed"] is False
    assert result["status"] == "error"
    assert "RuntimeError: model down" in result["error"]


def test_run_case_dispatches_by_route(tmp_path, monkeypatch):
    """默认走 laydown 并固定记 1 轮；route=blueprint 才走蓝图装配。"""
    _patch_settings(monkeypatch, tmp_path)
    seen = {}

    def fake_deploy(requirement, run_id, with_behavior=False):
        """记录行为开关并返回已通过的部署态报告。"""
        seen["with_behavior"] = with_behavior
        seen["deploy"] = seen.get("deploy", 0) + 1
        return dict(REPORT)

    def fake_blueprint(requirement, run_id):
        """记录蓝图被调度。"""
        seen["blueprint"] = True
        return dict(REPORT)

    monkeypatch.setattr(regression, "deploy", fake_deploy)
    monkeypatch.setattr(regression, "deploy_blueprint", fake_blueprint)

    plain = regression.run_case({"name": "l1", "requirement": "r"})
    assert plain["passed"] is True
    assert plain["route"] == "laydown"
    assert plain["generations"] == 1
    assert seen["with_behavior"] is False

    # 指标不达标要判失败，但链路已经跑通
    behavioral = regression.run_case(
        {
            "name": "l2",
            "requirement": "r",
            "route": "laydown+behavior",
            "metrics": {"fires_min": 2},
        }
    )
    assert seen["with_behavior"] is True
    assert behavioral["status"] == "passed"
    assert behavioral["passed"] is False
    assert behavioral["metric_failures"] == ["fires_min：实际 1 < 要求 2"]

    blueprint = regression.run_case(
        {"name": "b1", "requirement": "r", "route": "blueprint"}
    )
    assert blueprint["route"] == "blueprint"
    assert seen.get("blueprint") is True


def test_run_case_accepts_expected_approximation_without_hiding_behavior_failures(tmp_path, monkeypatch):
    """近似回归只豁免能力边界，不豁免行为/机动验收失败。"""
    _patch_settings(monkeypatch, tmp_path)

    for status in ("approximated", "failed"):
        def fake_deploy(requirement, run_id, with_behavior=False, _status=status):
            return {
                "status": _status,
                "mission": {"ok": True},
                "capabilities": {"approximated": 1},
                "checks": [
                    {"name": "能力边界", "ok": _status == "approximated", "detail": "低空近似"},
                    {"name": "行为协同", "ok": True, "detail": "ok"},
                ],
                "evidence": {"evt_present": True, "messages": 1, "fires": 1},
            }

        monkeypatch.setattr(regression, "deploy", fake_deploy)
        case = {
            "name": "approx",
            "requirement": "r",
            "expected_status": "approximated",
            "metrics": {"messages_min": 1, "fires_min": 1},
        }
        assert regression.run_case(case)["passed"] is True

    def fake_bad(requirement, run_id, with_behavior=False):
        report = fake_deploy(requirement, run_id, with_behavior)
        report["checks"][1]["ok"] = False
        return report

    monkeypatch.setattr(regression, "deploy", fake_bad)
    assert regression.run_case(case)["passed"] is False


def test_metric_failures_compare_against_thresholds():
    """指标阈值按 _min/_max 方向判定，证据缺失单独报出。"""
    assert regression._metric_failures({"jammings_min": 5}, {"jammings": 3}) == [
        "jammings_min：实际 3 < 要求 5"
    ]
    assert regression._metric_failures(
        {"comm_delivery_ratio_min": 0.5}, {"comm_delivery_ratio": 0.8}
    ) == []
    assert regression._metric_failures(
        {"detect_attempt_rate_max": 0.2}, {"detect_attempt_rate": None}
    ) == ["detect_attempt_rate_max：证据中缺少 detect_attempt_rate"]
