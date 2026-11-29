"""运行健康度三条判据的单元测试。

判据不判断需求是否满足，只排除「引擎说成功、实际什么都没发生」这类假通过。
测试只覆盖判据本身的分支，端到端由 L2 快照与部署态回归保证。
"""

from types import SimpleNamespace

from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import read_sim_end, split_environment_errors
from afsim_lg.laydown.build import _run_health_checks


def _laydown(seconds: float = 120.0):
    """判据只读 duration_sec，用最小替身避免构造完整 Laydown。"""
    return SimpleNamespace(duration_sec=seconds)


def _summary(count: int = 3) -> EvtSummary:
    summary = EvtSummary()
    if count:
        summary.counts["PLATFORM_ADDED"] = count
    return summary


def test_read_sim_end_takes_last_complete(tmp_path):
    # 同一目录重复运行会追加记录，只有最后一条对应本次运行
    (tmp_path / "mission.log").write_text(
        "2026-11-29 11:00:00 complete 60.0 0.1 0.0\n"
        "2026-11-29 11:32:58 complete 120.001 0.004 0.000\n",
        encoding="utf-8",
    )
    assert read_sim_end(tmp_path) == 120.001


def test_read_sim_end_without_file_returns_none(tmp_path):
    assert read_sim_end(tmp_path) is None


def test_read_sim_end_without_complete_line_returns_none(tmp_path):
    (tmp_path / "mission.log").write_text("2026-11-29 11:00:00 start 1\n", encoding="utf-8")
    assert read_sim_end(tmp_path) is None


def test_split_environment_errors_keeps_only_unlocated():
    errors = [
        "ERROR: Unknown command: foo @ 'main.txt', line 3, near column 9",
        "ERROR: Unable to open system log file",
    ]
    assert split_environment_errors(errors) == ["ERROR: Unable to open system log file"]


def test_inert_run_fails():
    checks = _run_health_checks(_laydown(), {"ok": True}, _summary(0))
    hit = [item for item in checks if item["name"] == "运行空转"]
    assert hit and hit[0]["ok"] is False


def test_active_run_passes_both_checks():
    checks = _run_health_checks(
        _laydown(), {"ok": True, "sim_end_sec": 120.001}, _summary(5)
    )
    by_name = {item["name"]: item for item in checks}
    assert by_name["运行空转"]["ok"] is True
    assert by_name["运行时长"]["ok"] is True


def test_truncated_run_fails():
    # 请求 7200 s，实际只跑到 120 s
    checks = _run_health_checks(
        _laydown(7200), {"ok": True, "sim_end_sec": 120.0}, _summary(3)
    )
    hit = [item for item in checks if item["name"] == "运行时长"]
    assert hit and hit[0]["ok"] is False


def test_missing_evidence_skips_checks():
    # 没有 evt、没有 mission.log：跳过而不是判通过
    assert _run_health_checks(_laydown(), {"ok": True}, None) == []


def test_failed_mission_returns_no_health_checks():
    assert _run_health_checks(_laydown(), {"ok": False}, _summary(0)) == []


def test_environment_errors_are_reported_without_failing():
    checks = _run_health_checks(
        _laydown(),
        {"ok": True, "environment_errors": ["ERROR: Unable to open system log file"]},
        _summary(2),
    )
    hit = [item for item in checks if item["name"] == "环境告警"]
    assert hit and hit[0]["ok"] is True
