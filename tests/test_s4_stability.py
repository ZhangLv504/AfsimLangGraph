"""S4-1 长时间运行与稳定性专项测试：任务内存保留上限、运行目录空间统计与安全归档。

全部使用临时目录与 SQLite 替身，不依赖真实外部服务，也不触碰真实 workspace/runs。
"""

from __future__ import annotations

import json
import os
import time
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from afsim_lg.application.run_maintenance import (
    archive_runs,
    format_archive_plan,
    format_archive_result,
    format_usage_report,
    plan_archive,
    scan_runs_dir,
    validate_run_id,
)
from afsim_lg.web.schemas import GenerateRequest
from afsim_lg.web.task_runner import (
    MAX_TASK_EVENTS,
    TaskRegistry,
    TaskState,
    wait_for,
)

pytest.importorskip("sqlalchemy")


# --------------------------------------------------------------------------- #
# TaskRegistry 内存保留上限与事件上限
# --------------------------------------------------------------------------- #
def test_task_state_events_capped_to_safe_limit():
    state = TaskState("t-cap", "需求", "single", "laydown", "run-cap")
    for index in range(MAX_TASK_EVENTS + 30):
        state.push("queued", f"消息-{index}", force=True)
    assert len(state.events) == MAX_TASK_EVENTS
    assert state.events[-1]["message"] == f"消息-{MAX_TASK_EVENTS + 29}"
    assert state.events[0]["message"] == "消息-30"


def test_event_cursor_survives_trim_and_delivers_terminal_event():
    state = TaskState("t-cursor", "需求", "single", "laydown", "run-cursor")
    total = MAX_TASK_EVENTS + 30
    for index in range(total):
        state.push("queued", f"消息-{index}", force=True)
    assert len(state.events) == MAX_TASK_EVENTS
    assert state._event_offset == 30

    # 断线续传 since=200：裁剪后仍按绝对序号找到未读事件，不丢不重
    events, finished, next_index = state.snapshot_with_cursor(200)
    assert finished is False
    assert next_index == total
    assert [e["message"] for e in events] == [f"消息-{i}" for i in range(200, total)]
    assert state.snapshot(200)[0] == events

    # 到达终态后从原游标继续读取，仍能收到且仅收到一条 done 终态事件
    state.push("done", "任务完成", force=True)
    tail, finished, next_index = state.snapshot_with_cursor(next_index)
    assert finished is True
    assert next_index == total + 1
    assert len(tail) == 1 and tail[0]["stage"] == "done"
    replay, replay_finished = state.snapshot(200)
    assert replay_finished is True
    assert len(replay) == 31
    assert replay[-1]["stage"] == "done"


def test_sse_stream_after_trim_does_not_lose_terminal_event(tmp_path: Path):
    from fastapi.testclient import TestClient

    from afsim_lg.web.app import create_app

    state = TaskState("sse-trim", "需求", "single", "laydown", "run-sse-trim")
    total = MAX_TASK_EVENTS + 30
    for index in range(total):
        state.push("queued", f"消息-{index}", force=True)
    state.push("done", "任务完成", force=True)

    app = create_app(db_url="", runs_dir=tmp_path / "runs")
    app.state.registry._tasks[state.task_id] = state
    try:
        with TestClient(app) as client:
            with client.stream(
                "GET", f"/api/tasks/{state.task_id}/stream?since=200"
            ) as response:
                assert response.status_code == 200
                payloads = [
                    json.loads(line[len("data: "):])
                    for line in response.iter_lines()
                    if line.startswith("data: ")
                ]
        assert [p["message"] for p in payloads[:-1]] == [
            f"消息-{i}" for i in range(200, total)
        ]
        assert payloads[-1]["stage"] == "done"
        assert sum(p["stage"] in {"done", "error"} for p in payloads) == 1
    finally:
        app.state.registry.shutdown(wait=False)


def test_registry_evicts_only_oldest_terminal_tasks(tmp_path: Path, monkeypatch):
    import threading

    from afsim_lg.web import task_runner

    release = threading.Event()
    started = threading.Event()

    def fake_deploy(self, request, run_id):
        if request.requirement == "block":
            started.set()
            assert release.wait(5.0)
        return {"run_id": run_id, "status": "passed", "deliverable": True}

    monkeypatch.setattr(task_runner.TaskRegistry, "_deploy", fake_deploy)
    registry = TaskRegistry(
        max_workers=2,
        db_url="",
        runs_dir=tmp_path / "runs",
        max_retained_tasks=2,
    )
    try:
        blocking = registry.submit(
            GenerateRequest(requirement="block"), task_id="blocking"
        )
        assert started.wait(3.0)
        assert blocking.finished is False

        states = []
        for index in range(1, 4):
            state = registry.submit(
                GenerateRequest(requirement=f"fast-{index}"), task_id=f"fast-{index}"
            )
            assert wait_for(state, timeout=5.0)
            states.append(state)
            time.sleep(0.02)

        # 运行中的任务绝不被淘汰；3 个终态任务超过上限 2 → 只淘汰最旧的 fast-1
        assert registry.get("blocking") is not None
        assert registry.get("fast-1") is None
        # 淘汰只移出注册表引用，不清空事件：在途读取方持有的 state 仍可读出终态事件
        held_events, held_finished = states[0].snapshot(0)
        assert held_finished is True
        assert held_events and held_events[-1]["stage"] == "done"
        assert registry.get("fast-2") is not None
        assert registry.get("fast-3") is not None
        assert registry.memory_task_count() == 3

        # 运行任务结束后也进入终态，再按上限淘汰最旧终态（fast-2）
        release.set()
        assert wait_for(blocking, timeout=5.0)
        assert registry.get("blocking") is not None
        assert registry.get("fast-2") is None
        assert registry.get("fast-3") is not None
        assert registry.memory_task_count() == 2
    finally:
        release.set()
        registry.shutdown(wait=False)


def test_registry_eviction_keeps_database_history_and_snapshot(tmp_path: Path, monkeypatch):
    from afsim_lg.db.engine import dispose_all, init_schema
    from afsim_lg.web import task_runner

    def fake_deploy(self, request, run_id):
        return {"run_id": run_id, "status": "passed", "deliverable": True}

    monkeypatch.setattr(task_runner.TaskRegistry, "_deploy", fake_deploy)
    url = f"sqlite:///{(tmp_path / 's4.sqlite').as_posix()}"
    init_schema(url)
    registry = TaskRegistry(
        max_workers=1,
        db_url=url,
        runs_dir=tmp_path / "runs",
        max_retained_tasks=1,
    )
    try:
        first = registry.submit(GenerateRequest(requirement="one"), task_id="db-one")
        assert wait_for(first, timeout=5.0)
        time.sleep(0.02)
        second = registry.submit(GenerateRequest(requirement="two"), task_id="db-two")
        assert wait_for(second, timeout=5.0)

        # 内存只保留最新终态任务，被淘汰任务仍可从数据库回查快照
        assert registry.get("db-one") is None
        assert registry.get("db-two") is not None
        snapshot = registry.get_task_snapshot("db-one")
        assert snapshot is not None
        assert snapshot["task_id"] == "db-one"
        assert snapshot["stage"] == "done"
        listed = {item["task_id"] for item in registry.list_tasks(limit=10)}
        assert {"db-one", "db-two"} <= listed
    finally:
        registry.shutdown(wait=False)
        dispose_all()


def test_config_max_retained_tasks_env(monkeypatch):
    from afsim_lg import config as config_mod

    try:
        config_mod.get_settings.cache_clear()
        assert config_mod.get_settings().web_max_retained_tasks == 200
        monkeypatch.setenv("AFSIM_WEB_MAX_RETAINED_TASKS", "7")
        config_mod.get_settings.cache_clear()
        assert config_mod.get_settings().web_max_retained_tasks == 7
        monkeypatch.setenv("AFSIM_WEB_MAX_RETAINED_TASKS", "0")
        config_mod.get_settings.cache_clear()
        assert config_mod.get_settings().web_max_retained_tasks == 1
    finally:
        config_mod.get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# 运行目录统计与安全归档（应用层）
# --------------------------------------------------------------------------- #
def _make_run(
    root: Path,
    run_id: str,
    *,
    payload_bytes: int,
    mtime: float,
    manifest: bool = True,
) -> Path:
    run_dir = root / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    (run_dir / "layer.bin").write_bytes(b"x" * payload_bytes)
    if manifest:
        (run_dir / "manifest.json").write_text(
            json.dumps({"run_id": run_id, "status": "passed"}, ensure_ascii=False),
            encoding="utf-8",
        )
    os.utime(run_dir, (mtime, mtime))
    return run_dir


def _tree_snapshot(root: Path) -> dict[str, tuple[int, float]]:
    snapshot: dict[str, tuple[int, float]] = {}
    if not root.exists():
        return snapshot
    for path in sorted(root.rglob("*")):
        st = path.stat()
        snapshot[str(path.relative_to(root))] = (st.st_size, st.st_mtime)
    return snapshot


def test_scan_runs_dir_statistics_and_top_sorting(tmp_path: Path):
    runs = tmp_path / "runs"
    base = 1_700_000_000.0
    _make_run(runs, "old-small", payload_bytes=100, mtime=base)
    _make_run(runs, "mid-big", payload_bytes=3000, mtime=base + 1000)
    _make_run(runs, "new-mid", payload_bytes=500, mtime=base + 2000)
    (runs / "not-a-dir.txt").write_text("ignore", encoding="utf-8")

    report = scan_runs_dir(runs, top_n=2, now=base + 5000)
    assert report.exists is True
    assert report.total_dirs == 3
    # 总占用只统计运行根目录下的直接运行子目录，根目录普通文件不计入
    expected_bytes = sum(
        path.stat().st_size
        for child in runs.iterdir()
        if child.is_dir()
        for path in child.rglob("*")
        if path.is_file()
    )
    assert report.total_bytes == expected_bytes
    assert report.total_files == 6  # 每个目录 2 个文件（manifest + layer）
    assert [u.run_id for u in report.top_by_size] == ["mid-big", "new-mid"]
    assert [u.run_id for u in report.top_by_date] == ["new-mid", "mid-big"]
    assert report.generated_at.startswith("2023-11-14")

    missing = scan_runs_dir(tmp_path / "missing")
    assert missing.exists is False and missing.total_dirs == 0
    assert missing.top_by_size == [] and missing.top_by_date == []


def test_plan_archive_dry_run_lists_impact_without_writing(tmp_path: Path):
    runs = tmp_path / "runs"
    archive_dir = tmp_path / "archive"
    base = 1_700_000_000.0
    _make_run(runs, "plain-old", payload_bytes=200, mtime=base)
    _make_run(runs, "favorite-old", payload_bytes=300, mtime=base + 10)
    _make_run(runs, "unfinished-old", payload_bytes=400, mtime=base + 20, manifest=False)
    before = _tree_snapshot(runs)

    plan = plan_archive(
        runs,
        protected_run_ids={"favorite-old"},
        archive_dir=archive_dir,
        now=base + 1000,
    )
    assert plan.dry_run is True
    assert plan.candidate_count == 1
    assert [c.run_id for c in plan.candidates] == ["plain-old"]
    assert plan.candidate_bytes == plan.candidates[0].size_bytes
    reasons = {item.run_id: item.reason for item in plan.skipped}
    assert "受保护" in reasons["favorite-old"]
    assert "manifest.json" in reasons["unfinished-old"]
    # 干跑只读：不创建归档目录、不创建/删除任何运行目录文件
    assert not archive_dir.exists()
    assert _tree_snapshot(runs) == before
    text = format_archive_plan(plan)
    assert "归档干跑预览" in text and "plain-old" in text and "预计释放" in text


def test_plan_archive_keep_latest_and_age_filters(tmp_path: Path):
    runs = tmp_path / "runs"
    base = 1_700_000_000.0
    day = 86400.0
    _make_run(runs, "r-old", payload_bytes=10, mtime=base - 5 * day)
    _make_run(runs, "r-mid", payload_bytes=20, mtime=base - 3 * day)
    _make_run(runs, "r-new", payload_bytes=30, mtime=base - 1)

    plan = plan_archive(
        runs,
        older_than_days=2,
        keep_latest=2,
        now=base,
    )
    # 最新两个（r-new、r-mid）受 keep_latest=2 保护，只剩 r-old 可归档
    assert [c.run_id for c in plan.candidates] == ["r-old"]
    skipped = {item.run_id: item.reason for item in plan.skipped}
    assert "保留最近 2 个目录" in skipped["r-new"]
    assert "保留最近 2 个目录" in skipped["r-mid"]

    # 仅按年龄过滤：r-new 未超过 2 天被跳过，r-old/r-mid 为候选
    age_plan = plan_archive(runs, older_than_days=2, now=base)
    assert [c.run_id for c in age_plan.candidates] == ["r-old", "r-mid"]
    age_skipped = {item.run_id: item.reason for item in age_plan.skipped}
    assert "未超过 2 天" in age_skipped["r-new"]


def test_plan_archive_keep_latest_not_squeezed_by_protected_or_incomplete(tmp_path: Path):
    runs = tmp_path / "runs"
    base = 1_700_000_000.0
    _make_run(runs, "good-old", payload_bytes=10, mtime=base)
    _make_run(runs, "good-mid", payload_bytes=20, mtime=base + 100)
    _make_run(runs, "newest-incomplete", payload_bytes=30, mtime=base + 200, manifest=False)
    _make_run(runs, "newest-protected", payload_bytes=40, mtime=base + 300)

    plan = plan_archive(
        runs,
        protected_run_ids={"newest-protected"},
        keep_latest=1,
        now=base + 1000,
    )
    # 受保护与缺 manifest 的目录先被排除，keep_latest=1 应保护 good-mid，good-old 才是候选
    assert [c.run_id for c in plan.candidates] == ["good-old"]
    reasons = {item.run_id: item.reason for item in plan.skipped}
    assert "受保护" in reasons["newest-protected"]
    assert "manifest.json" in reasons["newest-incomplete"]
    assert "保留最近 1 个目录" in reasons["good-mid"]


def test_archive_runs_requires_confirm_and_preserves_protected(tmp_path: Path):
    runs = tmp_path / "runs"
    archive_dir = tmp_path / "archive"
    base = 1_700_000_000.0
    _make_run(runs, "to-archive", payload_bytes=120, mtime=base)
    _make_run(runs, "favorite-keep", payload_bytes=250, mtime=base + 1)
    _make_run(runs, "active-keep", payload_bytes=350, mtime=base + 2)
    protected = {"favorite-keep", "active-keep"}

    plan = plan_archive(
        runs, protected_run_ids=protected, archive_dir=archive_dir, now=base + 100
    )
    assert [c.run_id for c in plan.candidates] == ["to-archive"]

    # 未显式确认绝不写盘/删除
    with pytest.raises(ValueError):
        archive_runs(plan, confirm=False, archive_dir=archive_dir)
    assert (runs / "to-archive").is_dir()
    assert not archive_dir.exists()

    result = archive_runs(plan, confirm=True, archive_dir=archive_dir, now=base + 200)
    assert result.archive_path is not None
    archive_path = Path(result.archive_path)
    assert archive_path.is_file() and archive_path.parent == archive_dir.resolve()
    assert result.archived_run_ids == ["to-archive"]
    assert result.archived_bytes == plan.candidate_bytes
    assert result.failed == []

    # 源目录已安全归档并移出；收藏与活跃运行目录及未保护外的目录均保留
    assert not (runs / "to-archive").exists()
    assert (runs / "favorite-keep").is_dir()
    assert (runs / "active-keep").is_dir()
    with zipfile.ZipFile(archive_path) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
        assert any(name.startswith("to-archive/") for name in names)
        assert not any("favorite-keep" in name for name in names)
        assert not any("active-keep" in name for name in names)

    # 已无候选时再次归档不创建新 zip，也不删除任何目录
    empty_plan = plan_archive(
        runs, protected_run_ids=protected, archive_dir=archive_dir, now=base + 300
    )
    assert empty_plan.candidate_count == 0
    empty_result = archive_runs(empty_plan, confirm=True, archive_dir=archive_dir)
    assert empty_result.archive_path is None
    assert result.archive_path == str(archive_path)

    text = format_archive_result(result)
    assert "归档完成" in text and "to-archive" in text
    usage_text = format_usage_report(scan_runs_dir(runs, now=base))
    assert "目录总数：2" in usage_text


def test_archive_runs_supports_pre_1980_timestamps(tmp_path: Path):
    runs = tmp_path / "runs"
    archive_dir = tmp_path / "archive"
    run_dir = _make_run(runs, "ancient", payload_bytes=50, mtime=1_700_000_000.0)
    for path in sorted(run_dir.rglob("*")):
        if path.is_file():
            os.utime(path, (0, 0))
    os.utime(run_dir, (0, 0))

    plan = plan_archive(runs, archive_dir=archive_dir, now=1_700_000_000.0)
    assert [c.run_id for c in plan.candidates] == ["ancient"]
    result = archive_runs(plan, confirm=True, archive_dir=archive_dir, now=1_700_000_100.0)
    assert result.archive_path is not None
    assert Path(result.archive_path).is_file()
    assert not run_dir.exists()
    with zipfile.ZipFile(result.archive_path) as zf:
        assert any(name.startswith("ancient/") for name in zf.namelist())


def test_path_traversal_and_archive_dir_guards(tmp_path: Path):
    runs = tmp_path / "runs"
    runs.mkdir()
    outside = tmp_path / "outside"
    _make_run(tmp_path, "outside", payload_bytes=10, mtime=1_700_000_000.0)

    with pytest.raises(ValueError):
        validate_run_id("../outside")
    with pytest.raises(ValueError):
        validate_run_id("nested/dir")
    with pytest.raises(ValueError):
        validate_run_id("C:\\evil")

    # 显式传入越界 run_id：只进入跳过列表，不成为候选
    plan = plan_archive(runs, run_ids=["../outside", str(outside)])
    assert plan.candidate_count == 0
    reasons = " ".join(item.reason for item in plan.skipped)
    assert "非法运行标识" in reasons

    # 归档目录不得位于运行根目录之内
    _make_run(runs, "ok-run", payload_bytes=20, mtime=1_700_000_000.0)
    with pytest.raises(ValueError):
        plan_archive(runs, archive_dir=runs / "archive")

    # 篡改预览中的候选为越界路径：归档执行前复检必须拒绝且不删除外部目录
    good_plan = plan_archive(runs, archive_dir=tmp_path / "archive")
    bad_candidate = replace(good_plan.candidates[0], run_id="../outside")
    tampered = replace(
        good_plan,
        candidates=[bad_candidate],
        candidate_count=1,
        candidate_bytes=bad_candidate.size_bytes,
    )
    with pytest.raises(ValueError):
        archive_runs(tampered, confirm=True, archive_dir=tmp_path / "archive")
    assert outside.is_dir()
    assert (runs / "ok-run").is_dir()


def test_plan_archive_allow_incomplete_opt_in(tmp_path: Path):
    runs = tmp_path / "runs"
    _make_run(runs, "unfinished", payload_bytes=10, mtime=1_700_000_000.0, manifest=False)
    default_plan = plan_archive(runs)
    assert default_plan.candidate_count == 0
    assert "manifest.json" in default_plan.skipped[0].reason
    opt_in = plan_archive(runs, require_manifest=False)
    assert [c.run_id for c in opt_in.candidates] == ["unfinished"]


# --------------------------------------------------------------------------- #
# 数据库保护集与 CLI runs-cleanup
# --------------------------------------------------------------------------- #
def _seed_db(url: str, *, favorite_run: str, active_run: str) -> None:
    from afsim_lg.db.engine import init_schema, session_scope
    from afsim_lg.db.models import Scenario, ScenarioTask

    init_schema(url)
    with session_scope(url) as session:
        session.add(
            Scenario(
                run_id=favorite_run,
                title="收藏方案",
                requirement_text="",
                chain="single",
                mode="laydown",
                status="passed",
                is_favorite=True,
            )
        )
        session.add(
            Scenario(
                run_id="plain-scenario",
                title="普通方案",
                requirement_text="",
                chain="single",
                mode="laydown",
                status="passed",
                is_favorite=False,
            )
        )
        session.add(
            ScenarioTask(
                task_id="active-task",
                run_id=active_run,
                stage="simulating",
                progress=60,
            )
        )
        session.add(
            ScenarioTask(
                task_id="done-task",
                run_id="done-run",
                stage="done",
                progress=100,
            )
        )


def test_repository_protected_run_ids(tmp_path: Path):
    from afsim_lg.db.engine import dispose_all, session_scope
    from afsim_lg.db.repository import list_protected_run_ids

    url = f"sqlite:///{(tmp_path / 'protected.sqlite').as_posix()}"
    _seed_db(url, favorite_run="fav-run", active_run="active-run")
    try:
        with session_scope(url) as session:
            protected = list_protected_run_ids(session)
        assert protected == {"fav-run", "active-run"}
    finally:
        dispose_all()


def test_cli_runs_cleanup_dry_run_and_archive(tmp_path: Path, monkeypatch, capsys):
    from afsim_lg import cli as cli_mod
    from afsim_lg import config as config_mod
    from afsim_lg.config import get_settings
    from afsim_lg.db.engine import dispose_all

    monkeypatch.delenv("AFSIM_DB_URL", raising=False)
    monkeypatch.delenv("AFSIM_DB_PASSWORD", raising=False)
    monkeypatch.setattr(config_mod, "_local_config", lambda name: {})

    runs = tmp_path / "runs"
    archive_dir = tmp_path / "archive"
    base = 1_700_000_000.0
    _make_run(runs, "favorite-run", payload_bytes=150, mtime=base)
    _make_run(runs, "active-run", payload_bytes=250, mtime=base + 1)
    _make_run(runs, "old-1", payload_bytes=100, mtime=base + 2)
    _make_run(runs, "old-2", payload_bytes=120, mtime=base + 3)

    url = f"sqlite:///{(tmp_path / 'cleanup.sqlite').as_posix()}"
    _seed_db(url, favorite_run="favorite-run", active_run="active-run")
    settings = replace(
        get_settings(), project_root=tmp_path, runs_dir=runs, db_url=url
    )
    monkeypatch.setattr(cli_mod, "get_settings", lambda: settings)
    try:
        # 干跑预览：只读，列出受保护的收藏/活跃目录
        rc = cli_mod.main(
            [
                "runs-cleanup",
                "--runs-dir",
                str(runs),
                "--archive-dir",
                str(archive_dir),
                "--dry-run",
            ]
        )
        out = capsys.readouterr().out
        assert rc == 0
        assert "目录总数：4" in out
        assert "归档干跑预览" in out
        assert "favorite-run" in out and "受保护" in out
        assert "old-1" in out and "old-2" in out
        assert not archive_dir.exists()
        assert len(list(runs.iterdir())) == 4

        # --archive 未带 --yes：拒绝执行并返回 2，不写盘不删除
        rc = cli_mod.main(
            [
                "runs-cleanup",
                "--runs-dir",
                str(runs),
                "--archive-dir",
                str(archive_dir),
                "--archive",
            ]
        )
        captured = capsys.readouterr()
        assert rc == 2
        assert "追加 --yes" in captured.err
        assert not archive_dir.exists()
        assert len(list(runs.iterdir())) == 4

        # --archive 未带 --yes + --json：stdout 必须是合法 JSON，提示走 stderr
        rc = cli_mod.main(
            [
                "runs-cleanup",
                "--runs-dir",
                str(runs),
                "--archive-dir",
                str(archive_dir),
                "--archive",
                "--json",
            ]
        )
        captured = capsys.readouterr()
        assert rc == 2
        payload = json.loads(captured.out)
        assert payload["confirmed"] is False
        assert payload["plan"]["candidate_count"] == 2
        assert "追加 --yes" in captured.err
        assert not archive_dir.exists()
        assert len(list(runs.iterdir())) == 4

        # JSON 干跑
        rc = cli_mod.main(
            [
                "runs-cleanup",
                "--runs-dir",
                str(runs),
                "--archive-dir",
                str(archive_dir),
                "--dry-run",
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert payload["plan"]["candidate_count"] == 2
        assert {
            c["run_id"] for c in payload["plan"]["candidates"]
        } == {"old-1", "old-2"}

        # 正式归档：仅归档未受保护的旧目录，收藏与活跃运行目录保留
        rc = cli_mod.main(
            [
                "runs-cleanup",
                "--runs-dir",
                str(runs),
                "--archive-dir",
                str(archive_dir),
                "--archive",
                "--yes",
            ]
        )
        out = capsys.readouterr().out
        assert rc == 0
        assert "归档完成" in out
        assert (runs / "favorite-run").is_dir()
        assert (runs / "active-run").is_dir()
        assert not (runs / "old-1").exists()
        assert not (runs / "old-2").exists()
        zips = list(archive_dir.glob("*.zip"))
        assert len(zips) == 1
        with zipfile.ZipFile(zips[0]) as zf:
            names = zf.namelist()
            assert any("old-1/" in name for name in names)
            assert not any("favorite-run" in name for name in names)

        # 参数校验
        rc = cli_mod.main(["runs-cleanup", "--older-than-days", "-1"])
        captured = capsys.readouterr()
        assert rc == 2 and "--older-than-days" in captured.err
        rc = cli_mod.main(["runs-cleanup", "--keep-latest", "-1"])
        captured = capsys.readouterr()
        assert rc == 2 and "--keep-latest" in captured.err
    finally:
        dispose_all()


def test_cli_runs_cleanup_handles_missing_database_dependency(
    tmp_path: Path, monkeypatch, capsys
):
    import sys

    from afsim_lg import cli as cli_mod
    from afsim_lg import config as config_mod
    from afsim_lg.config import get_settings

    monkeypatch.delenv("AFSIM_DB_URL", raising=False)
    monkeypatch.delenv("AFSIM_DB_PASSWORD", raising=False)
    monkeypatch.setattr(config_mod, "_local_config", lambda name: {})
    runs = tmp_path / "runs"
    archive_dir = tmp_path / "archive"
    base = 1_700_000_000.0
    _make_run(runs, "old-a", payload_bytes=50, mtime=base)
    _make_run(runs, "old-b", payload_bytes=60, mtime=base + 1)

    # 未配库：即使 db 模块不可导入，也不触发数据库导入，干跑正常返回 0
    monkeypatch.setitem(sys.modules, "afsim_lg.db.engine", None)
    monkeypatch.setitem(sys.modules, "afsim_lg.db.repository", None)
    settings_no_db = replace(
        get_settings(), project_root=tmp_path, runs_dir=runs, db_url=""
    )
    monkeypatch.setattr(cli_mod, "get_settings", lambda: settings_no_db)
    rc = cli_mod.main(
        [
            "runs-cleanup",
            "--runs-dir",
            str(runs),
            "--archive-dir",
            str(archive_dir),
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert "目录总数：2" in captured.out
    assert "数据库" not in captured.err

    # 已配库但缺少可选依赖：干跑打印告警后继续预览；归档直接中止返回 1
    settings_db = replace(
        settings_no_db,
        db_url=f"sqlite:///{(tmp_path / 'missing-dep.sqlite').as_posix()}",
    )
    monkeypatch.setattr(cli_mod, "get_settings", lambda: settings_db)
    rc = cli_mod.main(
        [
            "runs-cleanup",
            "--runs-dir",
            str(runs),
            "--archive-dir",
            str(archive_dir),
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert "缺少数据库可选依赖" in captured.err
    assert "归档干跑预览" in captured.out
    assert not archive_dir.exists()

    rc = cli_mod.main(
        [
            "runs-cleanup",
            "--runs-dir",
            str(runs),
            "--archive-dir",
            str(archive_dir),
            "--archive",
            "--yes",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "缺少数据库可选依赖" in captured.err
    assert "已中止归档" in captured.err
    assert not archive_dir.exists()
    assert len(list(runs.iterdir())) == 2