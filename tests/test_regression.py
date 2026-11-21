"""回归集报告与单例异常隔离的单元测试。"""

from types import SimpleNamespace

from afsim_lg import regression


def make_state(passed: bool) -> dict:
    """构造一个最小运行状态。"""
    return {
        "status": "passed" if passed else "failed",
        "generation": 2,
        "assessment": {"missing": [] if passed else ["事件:detect: 0"]},
        "checks": [{"name": "仿真时长", "ok": passed, "detail": "x"}],
    }


def test_run_all_writes_reports(tmp_path, monkeypatch):
    """报告应统计通过率并写出 JSON 与 Markdown。"""
    monkeypatch.setattr(
        regression,
        "get_settings",
        lambda: SimpleNamespace(project_root=tmp_path, runs_dir=tmp_path / "runs"),
    )
    states = iter([make_state(True), make_state(False)])
    monkeypatch.setattr(regression, "run_graph", lambda *args, **kwargs: next(states))

    report = regression.run_all(
        [
            {"name": "a", "requirement": "r1"},
            {"name": "b", "requirement": "r2"},
        ],
        max_attempts=2,
        report_dir="reports",
    )
    assert report["summary"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "pass_rate": 0.5,
        "generations": 4,
        "avg_generations": 2.0,
        "elapsed_sec": report["summary"]["elapsed_sec"],
        "by_route": {"graph": {"total": 2, "passed": 1}},
    }
    root = tmp_path / "reports"
    assert (root / "report.json").is_file()
    markdown = (root / "report.md").read_text(encoding="utf-8")
    assert "| a | graph | PASS" in markdown
    assert "| b | graph | FAIL" in markdown
    assert "事件:detect: 0" in markdown


def test_run_case_records_exception(tmp_path, monkeypatch):
    """单个用例异常应被记录而不是中断回归集。"""
    monkeypatch.setattr(
        regression,
        "get_settings",
        lambda: SimpleNamespace(project_root=tmp_path, runs_dir=tmp_path / "runs"),
    )

    def boom(*args, **kwargs):
        """模拟运行崩溃。"""
        raise RuntimeError("model down")

    monkeypatch.setattr(regression, "run_graph", boom)
    result = regression.run_case({"name": "x", "requirement": "r"}, 1)
    assert result["passed"] is False
    assert result["status"] == "error"
    assert "RuntimeError: model down" in result["error"]


def test_run_case_dispatches_by_route(tmp_path, monkeypatch):
    """route=laydown 走 deploy 并固定记 1 轮；行为用例要带上 with_behavior。"""
    monkeypatch.setattr(
        regression,
        "get_settings",
        lambda: SimpleNamespace(project_root=tmp_path, runs_dir=tmp_path / "runs"),
    )

    def boom(*args, **kwargs):
        """graph 链路不该被调用。"""
        raise AssertionError("laydown 用例不应走 graph")

    seen = {}

    def fake_deploy(requirement, run_id, with_behavior=False):
        """记录调用参数并返回一个已通过的部署态报告。"""
        seen["with_behavior"] = with_behavior
        return {
            "status": "passed",
            "mission": {"ok": True},
            "checks": [{"name": "需求阵营", "ok": True, "detail": "阵营齐全"}],
            "evidence": {"evt_present": True, "fires": 1},
        }

    monkeypatch.setattr(regression, "run_graph", boom)
    monkeypatch.setattr(regression, "deploy", fake_deploy)

    plain = regression.run_case(
        {"name": "l1", "requirement": "r", "route": "laydown"}, 3
    )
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
        },
        3,
    )
    assert seen["with_behavior"] is True
    assert behavioral["status"] == "passed"
    assert behavioral["passed"] is False
    assert behavioral["metric_failures"] == ["fires_min：实际 1 < 要求 2"]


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
