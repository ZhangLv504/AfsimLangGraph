"""S5-3 `web/task_runner.py` 渐进拆分与兼容缝隙回归测试。"""

from __future__ import annotations

import ast
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

import afsim_lg.web.task_runner as task_runner
from afsim_lg.ports.events import KIND_STAGE_STARTED, GenerationEvent
from afsim_lg.ports.recovery import RecoveryUnavailable
from afsim_lg.web import task_persistence, task_progress, task_state
from afsim_lg.web.schemas import GenerateRequest

ROOT = Path(__file__).resolve().parents[1]


def _event(task_id: str, stage: str, seq: int = 1) -> GenerationEvent:
    return GenerationEvent(
        task_id=task_id,
        run_id="run-evt",
        seq=seq,
        attempt=1,
        stage=stage,
        kind=KIND_STAGE_STARTED,
        occurred_at=datetime.now(timezone.utc).isoformat(),
        elapsed_ms=1,
        message="",
    )


def test_split_modules_import_without_task_runner():
    """三个子模块可独立导入且不反向加载 task_runner，__all__ 无死项。"""
    code = (
        "import sys\n"
        "import afsim_lg.web.task_state as s\n"
        "import afsim_lg.web.task_progress as p\n"
        "import afsim_lg.web.task_persistence as d\n"
        "assert 'afsim_lg.web.task_runner' not in sys.modules\n"
        "for mod in (s, p, d):\n"
        "    missing = [n for n in getattr(mod, '__all__', []) if not hasattr(mod, n)]\n"
        "    assert not missing, (mod.__name__, missing)\n"
        "assert hasattr(s, 'TaskState') and hasattr(s, 'SaveOutcome')\n"
        "assert hasattr(p, '_RunWatcher') and hasattr(p, 'TaskEventAdapter')\n"
        "assert hasattr(d, 'persist_task') and hasattr(d, 'memory_task_records')\n"
        "import afsim_lg.web.task_runner as r\n"
        "assert r.TaskState is s.TaskState\n"
        "assert r._RunWatcher is p._RunWatcher\n"
        "assert r.TaskEventAdapter is p.TaskEventAdapter\n"
        "print('ok')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_task_runner_preserves_legacy_export_surface_and_acyclic_imports():
    """task_runner 保留既有公开/私有导出符号，拆分模块单向无环。"""
    expected_symbols = (
        "STAGE_PROGRESS",
        "STAGE_MESSAGES",
        "WATCH_INTERVAL_SEC",
        "DEFAULT_HEARTBEAT_INTERVAL_SEC",
        "DEFAULT_HEARTBEAT_TIMEOUT_SEC",
        "MAX_TASK_EVENTS",
        "logger",
        "_ACTIVE_WORKERS_LOCK",
        "_ACTIVE_WORKERS",
        "_RUNNING_TASKS",
        "_mark_running",
        "_unmark_running",
        "_local_worker_alive",
        "_default_worker_id",
        "_now_text",
        "SaveOutcome",
        "TaskState",
        "_RunWatcher",
        "TaskEventAdapter",
        "_result_message",
        "_supports_event_sink",
        "_stop_watcher_safely",
        "_stop_heartbeat_safely",
        "_diagnosis_to_snapshot",
        "TaskSubmissionError",
        "TaskRegistry",
        "wait_for",
        "new_run_id",
        "reserve_run_dir",
        "get_settings",
        "configured_url",
        "session_scope",
        "SqlTaskRecoveryStore",
        "payload_from_run",
        "save_task",
        "upsert_scenario",
        "generate",
        "GenerationService",
        "ManifestPublishError",
    )
    missing = [name for name in expected_symbols if not hasattr(task_runner, name)]
    assert not missing, f"missing exports: {missing}"
    for mod in (task_state, task_progress, task_persistence):
        assert [n for n in mod.__all__ if not hasattr(mod, n)] == []

    def _split_imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if node.module == "afsim_lg.web" and alias.name.startswith("task_"):
                        found.add(f"{node.module}.{alias.name}")
                    elif node.module.startswith("afsim_lg.web.task_"):
                        found.add(node.module)
        return found

    assert _split_imports(Path(task_state.__file__)) == set()
    assert _split_imports(Path(task_progress.__file__)) == {
        "afsim_lg.web.task_state"
    }
    assert _split_imports(Path(task_persistence.__file__)) == {
        "afsim_lg.web.task_state"
    }
    assert _split_imports(Path(task_runner.__file__)) == {
        "afsim_lg.web.task_persistence",
        "afsim_lg.web.task_progress",
        "afsim_lg.web.task_state",
    }


def test_task_state_direct_call_without_task_runner():
    """任务状态子模块无参直调：事件推进、游标裁剪与终态发布自洽。"""
    state = task_state.TaskState("direct", "需求", "single", "laydown", "run-direct")
    event = state.push("parsing", task_state.STAGE_MESSAGES["parsing"])
    assert event["stage"] == "parsing" and state.progress == 6
    events, finished, cursor = state.snapshot_with_cursor(0)
    assert [item["stage"] for item in events] == ["parsing"]
    assert finished is False and cursor == 1

    state.complete(
        {"status": "passed", "deliverable": True},
        task_state.SaveOutcome("saved", 9),
    )
    assert state.finished and state.stage == "done"
    assert state.scenario_id == 9 and state.db_saved is True
    assert task_state._result_message("passed", True) == "已交付"
    assert task_state._now_text()


def test_task_progress_direct_call_without_task_runner():
    """进度适配子模块无参直调：事件适配、事件源探测与安全清理。"""
    state = task_state.TaskState("adapter", "需求", "single", "laydown", "run-a")
    adapter = task_progress.TaskEventAdapter(state, defer_terminal=True)
    adapter.emit(_event("adapter", "parsing", seq=1))
    adapter.emit(_event("adapter", "done", seq=2))
    assert state.stage == "parsing" and state.finished is False
    assert [item.stage for item in adapter.received_events] == ["parsing", "done"]
    # 其他任务的事件被门禁拒绝
    adapter.emit(_event("other", "rendering", seq=3))
    assert len(adapter.received_events) == 2

    assert task_progress._supports_event_sink(
        lambda _req, event_sink=None: None
    ) is True
    assert task_progress._supports_event_sink(lambda _req: None) is False
    task_progress._stop_watcher_safely(None)
    stop_event = threading.Event()
    task_progress._stop_heartbeat_safely(stop_event, None)
    assert stop_event.is_set()


def test_task_persistence_direct_call_without_task_runner(tmp_path: Path):
    """持久化子模块无参直调：禁用/审计/投影/恢复仓储与诊断投影自洽。"""
    state = task_state.TaskState("persist", "需求", "single", "laydown", "run-p")
    state.stage, state.progress, state.message = "done", 100, "任务完成"
    state.finished = True
    runs_dir = tmp_path / "runs"

    assert task_persistence.persist_scenario(
        db_url="", runs_dir=runs_dir, state=state
    ).status == "disabled"
    task_persistence.persist_task(db_url="", state=state, worker_id="w")
    with pytest.raises(RecoveryUnavailable):
        task_persistence.persist_task(
            db_url="", state=state, worker_id="w", raise_on_error=True
        )

    records = task_persistence.memory_task_records([state], worker_id="w")
    assert len(records) == 1
    assert records[0].task_id == "persist"
    assert records[0].worker_id == "w" and records[0].stage == "done"

    assert task_persistence.recovery_store("", "") is None
    assert task_persistence.recovery_store("sqlite:///x", "启动失败") is None

    class _FakeStore:
        def __init__(self, url):
            self.url = url

    assert task_persistence.recovery_store(
        "sqlite:///x", "", store_cls=_FakeStore
    ).url == "sqlite:///x"

    calls: list[tuple] = []

    @contextmanager
    def _scope(url):
        calls.append(("scope", url))
        yield object()

    def _upsert(_session, payload):
        calls.append(("upsert", payload))
        return SimpleNamespace(id=7)

    outcome = task_persistence.persist_scenario(
        db_url="sqlite:///x",
        runs_dir=runs_dir,
        state=state,
        payload_from_run_fn=lambda run_dir, **kw: (
            calls.append(("load", run_dir.name, kw)) or {"ok": True}
        ),
        session_scope_fn=_scope,
        upsert_scenario_fn=_upsert,
    )
    assert outcome.status == "saved" and outcome.scenario_id == 7
    assert ("load", "run-p", {"mode": "laydown", "output_format": "single"}) in calls
    assert ("upsert", {"ok": True}) in calls

    saved: dict = {}

    @contextmanager
    def _task_scope(_url):
        yield "session"

    def _save(_session, task_id, **kwargs):
        saved["task_id"] = task_id
        saved.update(kwargs)

    task_persistence.persist_task(
        db_url="sqlite:///x",
        state=state,
        worker_id="w",
        request_json={"requirement": "需求"},
        touch_heartbeat=True,
        session_scope_fn=_task_scope,
        save_task_fn=_save,
    )
    assert saved["task_id"] == "persist" and saved["worker_id"] == "w"
    assert saved["stage"] == "done" and saved["touch_heartbeat"] is True

    diag = SimpleNamespace(
        task_id="d-1",
        run_id="run-p",
        stage="done",
        progress=100,
        message="任务完成",
        diagnostic="正常结束",
        classification="orphaned",
        error_message=None,
        scenario_id=3,
        save_status="saved",
        result_status="passed",
        deliverable=True,
        created_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    record = SimpleNamespace(
        request_payload={
            "requirement": "历史需求",
            "format": "blueprint",
            "mode": "tactic",
            "fallback_to_laydown": False,
        }
    )
    snapshot = task_persistence._diagnosis_to_snapshot(diag, record)
    assert snapshot["requirement"] == "历史需求"
    assert snapshot["format"] == "blueprint" and snapshot["mode"] == "tactic"
    assert snapshot["finished"] is True and snapshot["db_saved"] is True
    assert task_runner._diagnosis_to_snapshot(diag, record) == snapshot


def test_task_runner_persistence_wrapper_seams(tmp_path: Path, monkeypatch):
    """task_runner 上的 upsert_scenario/session_scope/payload_from_run/save_task 缝隙生效。"""
    registry = task_runner.TaskRegistry(db_url="", runs_dir=tmp_path / "runs")
    try:
        registry.db_url = "sqlite:///fake"
        state = task_state.TaskState("t-p", "需求", "single", "laydown", "run-p")

        seen: list[tuple] = []

        @contextmanager
        def _scope(url):
            seen.append(("scope", url))
            yield object()

        monkeypatch.setattr(task_runner, "session_scope", _scope)
        monkeypatch.setattr(
            task_runner,
            "payload_from_run",
            lambda run_dir, **kw: (
                seen.append(("load", run_dir.name, kw)) or {"ok": True}
            ),
        )
        monkeypatch.setattr(
            task_runner,
            "upsert_scenario",
            lambda _session, payload: (
                seen.append(("upsert", payload))
                or SimpleNamespace(id=12)
            ),
        )
        outcome = registry._persist_scenario(state)
        assert outcome.status == "saved" and outcome.scenario_id == 12
        assert ("upsert", {"ok": True}) in seen

        saved: dict = {}
        monkeypatch.setattr(
            task_runner,
            "save_task",
            lambda _session, task_id, **kw: (
                saved.update(kw, task_id=task_id)
            ),
        )
        registry._persist_task(state, request_json={"a": 1}, touch_heartbeat=True)
        assert saved["task_id"] == "t-p"
        assert saved["worker_id"] == registry.worker_id
        assert saved["request_json"] == {"a": 1}
        assert saved["touch_heartbeat"] is True
    finally:
        registry.shutdown(wait=False)


def test_task_runner_settings_and_baseline_seams(tmp_path: Path, monkeypatch):
    """TaskRegistry 构造期 get_settings 与 current_baseline_group 缝隙生效。"""
    settings = SimpleNamespace(
        web_max_retained_tasks=3,
        runs_dir=tmp_path / "runs-settings",
        project_root=tmp_path,
    )
    default_root = tmp_path / "runs-default"
    calls: list[dict] = []
    monkeypatch.setattr(task_runner, "get_settings", lambda: settings)
    monkeypatch.setattr(
        task_runner,
        "current_baseline_group",
        lambda **kw: (calls.append(kw) or SimpleNamespace(max_workers=kw["max_workers"])),
    )
    monkeypatch.setattr(
        task_runner,
        "configured_url",
        lambda db_url: default_root.as_posix() if db_url is None else db_url,
    )
    registry = task_runner.TaskRegistry(db_url="", max_workers=2)
    try:
        assert registry.max_retained_tasks == 3
        assert registry.runs_dir == settings.runs_dir
        assert registry.max_workers == 2 and calls == [{"max_workers": 2}]
    finally:
        registry.shutdown(wait=False)


def test_stop_watcher_uses_task_runner_logger_seam(monkeypatch):
    """`_stop_watcher_safely` 透传 task_runner.logger，异常只告警不外溢。"""

    class _BoomWatcher:
        def stop(self) -> None:
            raise RuntimeError("stop boom")

    warnings: list[tuple] = []
    monkeypatch.setattr(
        task_runner,
        "logger",
        SimpleNamespace(warning=lambda *args, **_kw: warnings.append(args)),
    )
    task_runner._stop_watcher_safely(_BoomWatcher())
    assert warnings and "停止兼容观察器失败" in warnings[0][0]
    assert "RuntimeError" in warnings[0]


def test_task_registry_submission_and_finish_contract(tmp_path: Path, monkeypatch):
    """兼容入口仍保持既有提交与终态契约（不启动执行器消费者）。"""
    monkeypatch.setattr(
        task_runner, "new_run_id", lambda prefix: f"{prefix}-20990101-000000"
    )
    registry = task_runner.TaskRegistry(db_url="", runs_dir=tmp_path / "runs")
    try:
        monkeypatch.setattr(registry._executor, "submit", lambda *args: None)
        state = registry.submit(GenerateRequest(requirement="test"))
        assert state.run_id == "laydown-20990101-000000"
        assert state.stage == "queued" and state.events[0]["stage"] == "queued"
        assert (registry.runs_dir / state.run_id).is_dir()
        state.finish(None, False)
        assert state.finished and state.stage == "done"
        assert "未入库" in state.message and state.db_saved is False
    finally:
        registry.shutdown(wait=False)
