"""M4.1 应用层结构化事件、单调发射器与 Web 单源适配测试。"""

from __future__ import annotations

import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from afsim_lg import cli
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.application import (
    GenerationDeps,
    GenerationRequest,
    GenerationService,
    generate,
)
from afsim_lg.application.manifest import ManifestPublishError
from afsim_lg.config import get_settings
from afsim_lg.laydown import build
from afsim_lg.ports.events import (
    DEFAULT_STAGE_MESSAGES,
    EVENT_VERSION,
    KIND_RETRY_STARTED,
    KIND_STAGE_STARTED,
    KIND_TASK_COMPLETED,
    KIND_TASK_FAILED,
    STAGE_DONE,
    STAGE_ERROR,
    STAGE_EVALUATING,
    STAGE_NORMALIZING,
    STAGE_PARSING,
    STAGE_QUEUED,
    STAGE_RENDERING,
    STAGE_SIMULATING,
    GenerationEvent,
    InMemoryEventSink,
    NullEventSink,
    TaskEventEmitter,
    TaskEventGate,
)


def _two_fighter_payload(duration_sec: float = 120.0) -> dict:
    return {
        "scenario": "红蓝双机巡逻",
        "duration_sec": duration_sec,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "equipment": ["radar", "aam", "comm"],
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}
                ],
            },
            {
                "name": "blue_fighter",
                "side": "blue",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "equipment": ["radar"],
                "route": [
                    {"lat": 30.0, "lon": 120.4, "alt_m": 8000.0, "speed_kts": 420.0}
                ],
            },
        ],
    }


def _offline_deps(
    tmp_path: Path,
    *,
    mission_fn=None,
    evaluate_fn=None,
    repair_laydown_fn=None,
    parse_atomic_fn=None,
    generate_behavior_fn=None,
    repair_behavior_fn=None,
) -> GenerationDeps:
    real = get_settings()
    settings = replace(
        real,
        runs_dir=tmp_path / "runs",
        requirement_spec_mode="shadow",
    )

    def _default_mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock_evt\n", encoding="utf-8")
        return MissionResult(
            ok=True,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=[],
            environment_errors=[],
            output="",
            timed_out=False,
            sim_end_sec=120.0,
        )

    summary = EvtSummary(
        counts=Counter(
            {
                "PLATFORM_ADDED": 2,
                "SENSOR_DETECTION_ATTEMPT": 3,
                "WEAPON_FIRED": 1,
            }
        ),
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter",
                "range_km": 30.0,
                "detected": True,
            }
        ],
        attempts_by_actor=Counter({"red_fighter": 3}),
        detected_attempts=3,
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}],
        fires=[{"time": 15.0, "actor": "red_fighter", "target": "blue_fighter"}],
    )

    return GenerationDeps(
        get_settings=lambda: settings,
        get_gateway=lambda: FakeGateway(structured=[_two_fighter_payload()]),
        chat=lambda *_a, **_kw: "{}",
        repair_laydown=repair_laydown_fn,
        parse_atomic_behaviors=parse_atomic_fn,
        generate_behavior=generate_behavior_fn,
        repair_behavior=repair_behavior_fn,
        run_mission=mission_fn or _default_mission,
        evaluate=evaluate_fn,
        find_evt=lambda run_dir: Path(run_dir) / "output" / "events.evt",
        parse_evt=lambda _path: summary,
    )


def _normalize_report(report: dict) -> dict:
    cloned = json.loads(json.dumps(report, ensure_ascii=False))
    run_id = cloned["run_id"]
    run_dir = cloned["run_dir"]
    cloned["run_id"] = "<RUN_ID>"
    cloned["run_dir"] = "<RUN_DIR>"
    evt_path = (cloned.get("evidence") or {}).get("evt_path")
    if isinstance(evt_path, str):
        cloned["evidence"]["evt_path"] = evt_path.replace(run_dir, "<RUN_DIR>").replace(
            run_id, "<RUN_ID>"
        )
    return cloned


def test_new_events_align_with_run_watcher_stage_semantics(tmp_path: Path):
    """对照原 _RunWatcher 与新应用事件的阶段含义与单调顺序。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from afsim_lg.web.task_runner import STAGE_PROGRESS, TaskState, _RunWatcher

    watch_dir = tmp_path / "watch_run"
    watch_dir.mkdir()
    watcher_state = TaskState("w-1", "test", "single", "laydown", "run-watch")
    watcher_state.push(STAGE_PARSING, DEFAULT_STAGE_MESSAGES[STAGE_PARSING])
    watcher = _RunWatcher(watcher_state, watch_dir)
    watcher.start()
    try:
        (watch_dir / "laydown.json").write_text("{}", encoding="utf-8")
        (watch_dir / "main.txt").write_text("x", encoding="utf-8")
        (watch_dir / "output").mkdir()
        (watch_dir / "output" / "events.evt").write_text("x", encoding="utf-8")
        for _ in range(40):
            if watcher_state.stage == STAGE_EVALUATING:
                break
            time.sleep(0.05)
    finally:
        watcher.stop()
    watcher_stages = [item["stage"] for item in watcher_state.events]
    assert watcher_stages == [
        STAGE_PARSING,
        STAGE_RENDERING,
        STAGE_SIMULATING,
        STAGE_EVALUATING,
    ]

    sink = InMemoryEventSink()
    req = GenerationRequest(
        requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
        mode="laydown",
        task_id="app-1",
    )
    GenerationService(deps=_offline_deps(tmp_path)).generate(req, event_sink=sink)
    app_stages = [ev.stage for ev in sink.events("app-1")]
    assert app_stages == [
        STAGE_PARSING,
        STAGE_NORMALIZING,
        STAGE_RENDERING,
        STAGE_SIMULATING,
        STAGE_EVALUATING,
        STAGE_DONE,
    ]
    # 原观察器覆盖的阶段在新事件流中以相同顺序出现，且进度严格递增
    positions = [app_stages.index(stage) for stage in watcher_stages]
    assert positions == sorted(positions)
    progresses = [STAGE_PROGRESS[stage] for stage in app_stages]
    assert progresses == sorted(progresses)


def test_null_event_sink_compatibility_across_entries(tmp_path: Path, monkeypatch):
    """默认空接收器保持现有调用方式完全兼容且结果等价。"""
    req_text = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
    deps = _offline_deps(tmp_path / "svc")
    res_default = GenerationService(deps=deps).generate(
        GenerationRequest(requirement=req_text, mode="laydown")
    )
    res_null = generate(
        GenerationRequest(requirement=req_text, mode="laydown"),
        deps=_offline_deps(tmp_path / "null"),
        event_sink=NullEventSink(),
    )
    sink = InMemoryEventSink()
    res_mem = generate(
        GenerationRequest(requirement=req_text, mode="laydown"),
        deps=_offline_deps(tmp_path / "mem"),
        event_sink=sink,
    )
    assert res_default.status == res_null.status == res_mem.status == "passed"
    assert _normalize_report(res_default.report) == _normalize_report(res_null.report)
    assert _normalize_report(res_default.report) == _normalize_report(res_mem.report)
    assert len(sink.events()) == 6

    compat_deps = _offline_deps(tmp_path / "compat")
    monkeypatch.setattr(build, "get_settings", compat_deps.get_settings)
    monkeypatch.setattr(build, "get_gateway", compat_deps.get_gateway)
    monkeypatch.setattr(build, "chat", compat_deps.chat)
    monkeypatch.setattr(build, "run_mission", compat_deps.run_mission)
    monkeypatch.setattr(build, "find_evt", compat_deps.find_evt)
    monkeypatch.setattr(build, "parse_evt", compat_deps.parse_evt)
    compat_report = build.deploy(req_text, mode="laydown")
    assert _normalize_report(compat_report) == _normalize_report(res_default.report)


def test_normal_event_sequence_fields_monotonic_clock_and_timezone(tmp_path: Path):
    """正常事件具备完整契约字段、seq 从 1 递增、单调时钟耗时与带时区时间戳。"""
    # 契约字段校验
    with pytest.raises(ValueError, match="seq"):
        GenerationEvent(
            task_id="t",
            run_id="r",
            seq=0,
            attempt=1,
            stage=STAGE_PARSING,
            kind=KIND_STAGE_STARTED,
            occurred_at="2026-12-13T04:00:00Z",
            elapsed_ms=0,
            message="x",
        )
    with pytest.raises(ValueError, match="时区"):
        GenerationEvent(
            task_id="t",
            run_id="r",
            seq=1,
            attempt=1,
            stage=STAGE_PARSING,
            kind=KIND_STAGE_STARTED,
            occurred_at="2026-12-13T04:00:00",
            elapsed_ms=0,
            message="x",
        )

    # 单调时钟与带时区时间（即使墙钟回拨，elapsed_ms 仍按单调时钟递增）
    mono_ticks = iter([100.0, 100.125, 100.6, 101.0])
    wall_times = iter(
        [
            datetime(2026, 12, 13, 4, 0, 5, tzinfo=timezone(timedelta(hours=8))),
            datetime(2026, 12, 13, 4, 0, 2, tzinfo=timezone.utc),
            datetime(2026, 12, 13, 4, 0, 1, tzinfo=timezone.utc),
        ]
    )
    clock_sink = InMemoryEventSink()
    emitter = TaskEventEmitter(
        clock_sink,
        task_id="t-clock",
        run_id="r-clock",
        clock=lambda: next(mono_ticks),
        now_fn=lambda: next(wall_times),
    )
    emitter.stage_started(STAGE_PARSING)
    emitter.stage_started(STAGE_NORMALIZING)
    emitter.complete()
    clock_events = clock_sink.events("t-clock")
    assert [ev.elapsed_ms for ev in clock_events] == [125, 600, 1000]
    assert [ev.seq for ev in clock_events] == [1, 2, 3]
    for ev in clock_events:
        parsed = datetime.fromisoformat(ev.occurred_at)
        assert parsed.tzinfo is not None

    # 真实 GenerationService 完整事件流
    sink = InMemoryEventSink()
    result = GenerationService(deps=_offline_deps(tmp_path)).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
            run_id="run-seq-check",
            task_id="task-seq-check",
        ),
        event_sink=sink,
    )
    events = sink.events("task-seq-check")
    assert len(events) == 6
    assert [ev.seq for ev in events] == [1, 2, 3, 4, 5, 6]
    assert [ev.stage for ev in events] == [
        STAGE_PARSING,
        STAGE_NORMALIZING,
        STAGE_RENDERING,
        STAGE_SIMULATING,
        STAGE_EVALUATING,
        STAGE_DONE,
    ]
    assert [ev.kind for ev in events] == [
        KIND_STAGE_STARTED,
        KIND_STAGE_STARTED,
        KIND_STAGE_STARTED,
        KIND_STAGE_STARTED,
        KIND_STAGE_STARTED,
        KIND_TASK_COMPLETED,
    ]
    required_keys = {
        "event_version",
        "task_id",
        "run_id",
        "seq",
        "attempt",
        "stage",
        "kind",
        "occurred_at",
        "elapsed_ms",
        "message",
    }
    for ev in events:
        payload = ev.as_dict()
        assert set(payload) == required_keys
        assert ev.event_version == EVENT_VERSION
        assert ev.task_id == "task-seq-check"
        assert ev.run_id == result.run_id == "run-seq-check"
        assert ev.attempt == 1
        assert ev.elapsed_ms >= 0
        assert datetime.fromisoformat(ev.occurred_at).tzinfo is not None


def test_concurrent_tasks_isolate_events_and_adapter_filters_foreign_task(tmp_path: Path):
    """多任务并发共享服务与接收器时事件按 task_id 严格隔离，互不串扰。"""
    shared_sink = InMemoryEventSink()
    service = GenerationService(deps=_offline_deps(tmp_path))

    def _run_one(idx: int) -> tuple[str, str]:
        tid = f"task-concurrent-{idx}"
        rid = f"laydown-concurrent-{idx}"
        res = service.generate(
            GenerationRequest(
                requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
                mode="laydown",
                run_id=rid,
                task_id=tid,
            ),
            event_sink=shared_sink,
        )
        return tid, res.run_id

    with ThreadPoolExecutor(max_workers=4) as pool:
        pairs = list(pool.map(_run_one, range(4)))

    for tid, rid in pairs:
        events = shared_sink.events(tid)
        assert [ev.seq for ev in events] == [1, 2, 3, 4, 5, 6]
        assert all(ev.task_id == tid and ev.run_id == rid for ev in events)
        assert events[-1].stage == STAGE_DONE

    # TaskEventAdapter 拒绝其他 task_id 的事件
    pytest.importorskip("fastapi")
    from afsim_lg.web.task_runner import TaskEventAdapter, TaskState

    state = TaskState("owner-task", "req", "single", "laydown", "run-owner")
    adapter = TaskEventAdapter(state)
    foreign = GenerationEvent(
        task_id="other-task",
        run_id="run-other",
        seq=1,
        attempt=1,
        stage=STAGE_PARSING,
        kind=KIND_STAGE_STARTED,
        occurred_at="2026-12-13T04:00:00Z",
        elapsed_ms=5,
        message="不应入队",
    )
    adapter.emit(foreign)
    assert adapter.received_events == ()
    assert state.events == []


def test_duplicate_events_are_deduplicated():
    """同一 (task_id, seq) 重复投递不会造成重复消费或重复发布。"""
    pytest.importorskip("fastapi")
    from afsim_lg.web.task_runner import TaskEventAdapter, TaskState

    ev1 = GenerationEvent(
        task_id="dup-task",
        run_id="dup-run",
        seq=1,
        attempt=1,
        stage=STAGE_PARSING,
        kind=KIND_STAGE_STARTED,
        occurred_at="2026-12-13T04:00:00Z",
        elapsed_ms=1,
        message="解析",
    )
    ev2 = GenerationEvent(
        task_id="dup-task",
        run_id="dup-run",
        seq=2,
        attempt=1,
        stage=STAGE_NORMALIZING,
        kind=KIND_STAGE_STARTED,
        occurred_at="2026-12-13T04:00:01Z",
        elapsed_ms=10,
        message="归一化",
    )

    gate = TaskEventGate()
    assert gate.accept(ev1) is True
    assert gate.accept(ev1) is False
    assert gate.accept(ev2) is True
    assert gate.accept(ev2) is False
    assert gate.seen_count("dup-task") == 2

    mem_sink = InMemoryEventSink()
    mem_sink.emit(ev1)
    mem_sink.emit(ev1)
    mem_sink.emit(ev2)
    mem_sink.emit(ev2)
    assert [ev.seq for ev in mem_sink.events("dup-task")] == [1, 2]

    state = TaskState("dup-task", "req", "single", "laydown", "dup-run")
    adapter = TaskEventAdapter(state)
    adapter.emit(ev1)
    adapter.emit(ev1)
    adapter.emit(ev2)
    adapter.emit(ev2)
    assert [ev.seq for ev in adapter.received_events] == [1, 2]
    assert [item["stage"] for item in state.events] == [STAGE_PARSING, STAGE_NORMALIZING]


def test_retries_increment_attempt_and_preserve_monotonic_progress(tmp_path: Path):
    """底座修复与行为回退重试均递增 attempt，且 Web 进度不回退。"""
    pytest.importorskip("fastapi")
    from afsim_lg.web.task_runner import STAGE_PROGRESS, TaskEventAdapter, TaskState

    # 1. 底座修复触发 attempt=2
    from afsim_lg.acceptance.checks import evaluate as real_evaluate

    eval_calls = {"count": 0}

    def _flaky_evaluate(contract, files_text, summary):
        eval_calls["count"] += 1
        checks, evidence = real_evaluate(contract, files_text, summary)
        if eval_calls["count"] == 1:
            checks.append({"name": "探测事件", "ok": False, "detail": "模拟初次未探测"})
        return checks, evidence

    def _repair_once(req, cur_laydown, brief, *, issues, spec):
        return cur_laydown.model_copy(deep=True), "", [{"ops": []}]

    repair_sink = InMemoryEventSink()
    repair_state = TaskState("retry-base", "req", "single", "laydown", "run-retry-base")
    repair_adapter = TaskEventAdapter(repair_state, defer_terminal=False)

    class _TeeSink:
        def emit(self, ev: GenerationEvent) -> None:
            repair_sink.emit(ev)
            repair_adapter.emit(ev)

    res_repair = GenerationService(
        deps=_offline_deps(
            tmp_path / "base_retry",
            evaluate_fn=_flaky_evaluate,
            repair_laydown_fn=_repair_once,
        )
    ).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
            run_id="run-retry-base",
            task_id="retry-base",
        ),
        event_sink=_TeeSink(),
    )
    assert res_repair.status == "passed"
    events = repair_sink.events("retry-base")
    assert [ev.seq for ev in events] == list(range(1, len(events) + 1))
    retry_events = [ev for ev in events if ev.kind == KIND_RETRY_STARTED]
    assert len(retry_events) == 1
    assert retry_events[0].attempt == 2
    assert any(ev.attempt == 2 and ev.stage == STAGE_SIMULATING for ev in events)
    assert events[-1].stage == STAGE_DONE and events[-1].attempt == 2

    # Web 侧进度百分数只增不减，且重试消息体现尝试次数
    progresses = [item["progress"] for item in repair_state.events]
    assert progresses == sorted(progresses)
    assert any("第 2 次尝试" in item["message"] for item in repair_state.events)
    assert repair_state.progress == STAGE_PROGRESS[STAGE_DONE]

    # 2. 战术行为失败回退纯态势触发 attempt=2
    fb_sink = InMemoryEventSink()
    fb_deps = _offline_deps(
        tmp_path / "tactic_fb",
        parse_atomic_fn=lambda *_a, **_kw: (None, "mocked"),
        generate_behavior_fn=lambda *_a, **_kw: ("", "l3 failed"),
        repair_behavior_fn=lambda *_a, **_kw: ("", "repair unavailable"),
    )
    fb_res = GenerationService(deps=fb_deps).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，随后执行复杂机动躲避，仿真 120 秒",
            mode="tactic",
            fallback_to_laydown=True,
            run_id="run-tactic-fb",
            task_id="tactic-fb",
        ),
        event_sink=fb_sink,
    )
    assert fb_res.status == "degraded" and fb_res.deliverable is True
    fb_events = fb_sink.events("tactic-fb")
    assert [ev.seq for ev in fb_events] == list(range(1, len(fb_events) + 1))
    assert any(ev.kind == KIND_RETRY_STARTED and ev.attempt == 2 for ev in fb_events)
    assert fb_events[-1].stage == STAGE_DONE and fb_events[-1].attempt == 2


def test_single_terminal_event_and_late_progress_ignored():
    """终态唯一发布，终态后的迟到进度与重复终态一律拦截。"""
    pytest.importorskip("fastapi")
    from afsim_lg.web.task_runner import TaskEventAdapter, TaskState

    sink = InMemoryEventSink()
    emitter = TaskEventEmitter(sink, task_id="term-1", run_id="run-term-1")
    assert emitter.stage_started(STAGE_PARSING) is not None
    assert emitter.complete("全部完成") is not None
    assert emitter.terminated is True
    assert emitter.stage_started(STAGE_EVALUATING, "迟到进度") is None
    assert emitter.retry_started(STAGE_NORMALIZING) is None
    assert emitter.complete("重复完成") is None
    assert emitter.fail("迟到失败") is None

    events = sink.events("term-1")
    assert [ev.stage for ev in events] == [STAGE_PARSING, STAGE_DONE]
    assert sum(ev.is_terminal for ev in events) == 1

    # 消费侧也拦截绕过 emitter 的迟到事件
    state = TaskState("term-2", "req", "single", "laydown", "run-term-2")
    adapter = TaskEventAdapter(state, defer_terminal=False)
    ev_done = GenerationEvent(
        task_id="term-2",
        run_id="run-term-2",
        seq=1,
        attempt=1,
        stage=STAGE_DONE,
        kind=KIND_TASK_COMPLETED,
        occurred_at="2026-12-13T04:00:00Z",
        elapsed_ms=5,
        message="完成",
    )
    ev_late = GenerationEvent(
        task_id="term-2",
        run_id="run-term-2",
        seq=2,
        attempt=1,
        stage=STAGE_EVALUATING,
        kind=KIND_STAGE_STARTED,
        occurred_at="2026-12-13T04:00:01Z",
        elapsed_ms=10,
        message="迟到",
    )
    ev_dup_error = GenerationEvent(
        task_id="term-2",
        run_id="run-term-2",
        seq=3,
        attempt=1,
        stage=STAGE_ERROR,
        kind=KIND_TASK_FAILED,
        occurred_at="2026-12-13T04:00:02Z",
        elapsed_ms=20,
        message="覆盖失败",
    )
    adapter.emit(ev_done)
    adapter.emit(ev_late)
    adapter.emit(ev_dup_error)
    assert [ev.seq for ev in adapter.received_events] == [1]
    assert state.stage == STAGE_DONE and state.finished is True
    assert len(state.events) == 1


def test_failing_event_sink_is_isolated_from_generation_outcome(tmp_path: Path):
    """非关键事件接收器抛出异常不能改变生成结论或破坏落盘报告。"""

    class _BrokenSink:
        def __init__(self) -> None:
            self.calls = 0

        def emit(self, event: GenerationEvent) -> None:
            self.calls += 1
            raise RuntimeError(f"sink exploded at seq={event.seq}")

    broken = _BrokenSink()
    emitter_sink = InMemoryEventSink()
    emitter = TaskEventEmitter(broken, task_id="iso-1", run_id="run-iso-1")
    emitter.stage_started(STAGE_PARSING)
    emitter.complete()
    assert len(emitter.sink_errors) == 2
    assert broken.calls == 2
    assert emitter_sink.events("iso-1") == ()

    req = GenerationRequest(
        requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
        mode="laydown",
    )
    baseline = GenerationService(deps=_offline_deps(tmp_path / "ok")).generate(req)
    broken_svc = _BrokenSink()
    actual = GenerationService(deps=_offline_deps(tmp_path / "broken")).generate(
        req, event_sink=broken_svc
    )
    assert broken_svc.calls == 6
    assert actual.status == baseline.status == "passed"
    assert actual.deliverable is True
    assert _normalize_report(actual.report) == _normalize_report(baseline.report)
    assert (actual.run_dir / "manifest.json").is_file()


def test_sse_reconnect_and_since_cursor_compatibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """SSE `since` 保持外部已消费事件数语义，且载荷符合 `TaskEvent` 契约。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from fastapi.testclient import TestClient
    import afsim_lg.application.generation as gen_mod
    from afsim_lg.db import dispose_all
    from afsim_lg.web.app import create_app
    from afsim_lg.web.schemas import TaskEvent
    from afsim_lg.web.task_runner import wait_for

    from afsim_lg.acceptance.checks import evaluate as real_evaluate

    eval_calls = {"count": 0}

    def _retry_evaluate(contract, files_text, summary):
        eval_calls["count"] += 1
        checks, evidence = real_evaluate(contract, files_text, summary)
        if eval_calls["count"] == 1:
            checks.append({"name": "探测事件", "ok": False, "detail": "模拟初次未探测"})
        return checks, evidence

    deps = _offline_deps(
        tmp_path,
        evaluate_fn=_retry_evaluate,
        repair_laydown_fn=lambda _r, ld, _b, *, issues, spec: (
            ld.model_copy(deep=True),
            "",
            [{"ops": []}],
        ),
    )
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(
        db_url=f"sqlite:///{(tmp_path / 'sse.db').as_posix()}",
        runs_dir=tmp_path / "runs",
    )
    app.state.registry._generation_service = GenerationService(deps=deps)

    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"},
            ).json()
            task_id = created["task_id"]
            state = app.state.registry.get(task_id)
            assert wait_for(state, timeout=10)
            app.state.registry.shutdown(wait=True)

            snapshot = client.get(f"/api/tasks/{task_id}").json()
            full_events = [
                json.loads(line[6:])
                for line in client.get(f"/api/tasks/{task_id}/stream?since=0").iter_lines()
                if line.startswith("data: ")
            ]
            # 包含 queued + 重试事件 + 延迟终态 done，外部事件数与内部 seq 数不同
            assert len(full_events) >= 8
            assert full_events[0]["stage"] == STAGE_QUEUED
            assert full_events[-1]["stage"] == STAGE_DONE
            assert sum(ev["stage"] in {STAGE_DONE, STAGE_ERROR} for ev in full_events) == 1
            for ev in full_events:
                assert TaskEvent(**ev).model_dump() == ev
            assert all(
                snapshot[k] == v for k, v in full_events[-1].items() if k != "timestamp"
            )

            # since 表示外部已消费事件数，任意断点都能精确续传剩余事件
            for cursor in range(len(full_events) + 1):
                resumed = [
                    json.loads(line[6:])
                    for line in client.get(
                        f"/api/tasks/{task_id}/stream?since={cursor}"
                    ).iter_lines()
                    if line.startswith("data: ")
                ]
                assert resumed == full_events[cursor:]
    finally:
        dispose_all()


def test_single_progress_source_prevents_duplicate_emission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """同一任务严格只启用一个进度源，不会出现新旧机制双推。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from afsim_lg.web import task_runner
    from afsim_lg.web.schemas import GenerateRequest
    from afsim_lg.web.task_runner import TaskRegistry, wait_for

    watcher_starts: list[Path] = []
    orig_start = task_runner._RunWatcher.start

    def _track_start(watcher):
        watcher_starts.append(watcher.run_dir)
        orig_start(watcher)

    monkeypatch.setattr(task_runner._RunWatcher, "start", _track_start)

    # A. 默认事件模式：不启动 _RunWatcher，单源推进
    deps = _offline_deps(tmp_path / "events_only")
    reg_events = TaskRegistry(
        db_url="",
        runs_dir=tmp_path / "events_only" / "runs",
        generation_service=GenerationService(deps=deps),
    )
    try:
        state_a = reg_events.submit(
            GenerateRequest(
                requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
            )
        )
        assert wait_for(state_a, timeout=10)
        assert watcher_starts == []
        stages_a = [item["stage"] for item in state_a.events]
        assert stages_a == [
            STAGE_QUEUED,
            STAGE_PARSING,
            STAGE_NORMALIZING,
            STAGE_RENDERING,
            STAGE_SIMULATING,
            STAGE_EVALUATING,
            STAGE_DONE,
        ]
    finally:
        reg_events.shutdown(wait=True)

    # B. 显式回退观察器模式：启动 _RunWatcher，但应用服务走 NullEventSink，不双推
    observed_sinks: list[object] = []

    class _SpyService(GenerationService):
        def generate(self, request, *, event_sink=None):
            observed_sinks.append(event_sink)
            return super().generate(request, event_sink=event_sink)

    reg_watcher = TaskRegistry(
        db_url="",
        runs_dir=tmp_path / "watcher_only" / "runs",
        generation_service=_SpyService(deps=_offline_deps(tmp_path / "watcher_only")),
        progress_source="watcher",
    )
    try:
        state_b = reg_watcher.submit(
            GenerateRequest(
                requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
            )
        )
        assert wait_for(state_b, timeout=10)
        assert len(watcher_starts) == 1
        assert len(observed_sinks) == 1
        assert isinstance(observed_sinks[0], NullEventSink)
        assert state_b.stage == STAGE_DONE
    finally:
        reg_watcher.shutdown(wait=True)

    # C. 旧式 3 参 _deploy 替身自动降级为 _RunWatcher
    reg_legacy = TaskRegistry(db_url="", runs_dir=tmp_path / "legacy" / "runs")
    monkeypatch.setattr(
        reg_legacy,
        "_deploy",
        lambda req, rid: {"run_id": rid, "status": "passed", "deliverable": True},
    )
    try:
        state_c = reg_legacy.submit(GenerateRequest(requirement="test"))
        assert wait_for(state_c, timeout=10)
        assert len(watcher_starts) == 2
        assert state_c.stage == STAGE_DONE
    finally:
        reg_legacy.shutdown(wait=True)


def test_cli_stdout_remains_valid_json_with_real_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """接入应用事件后 CLI 标准输出仍保持纯净 JSON。"""
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(cli, "get_settings", deps.get_settings)
    service = GenerationService(deps=deps)
    monkeypatch.setattr(cli, "generate", lambda req: service.generate(req))

    rc_laydown = cli.main(
        ["laydown", "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"]
    )
    assert rc_laydown == 0
    out_laydown = json.loads(capsys.readouterr().out)
    assert out_laydown["status"] == "passed"
    assert out_laydown["deliverable"] is True
    assert out_laydown["mode"] == "laydown"

    # 重置 FakeGateway 以执行第二次生成
    deps2 = _offline_deps(tmp_path)
    service2 = GenerationService(deps=deps2)
    monkeypatch.setattr(cli, "generate", lambda req: service2.generate(req))
    rc_tactic = cli.main(
        ["tactic", "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"]
    )
    assert rc_tactic == 0
    out_tactic = json.loads(capsys.readouterr().out)
    assert out_tactic["status"] == "passed"
    assert out_tactic["deliverable"] is True
    assert out_tactic["mode"] == "tactic"


def test_exception_exit_and_manifest_publish_failure_terminal_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """执行异常与报告发布失败只能发布单次 error 终态，不伪造 done 或入库。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from fastapi.testclient import TestClient
    from afsim_lg.db import dispose_all
    from afsim_lg.web.app import create_app
    from afsim_lg.web.task_runner import wait_for

    # 1. 应用服务内部未捕获异常
    boom_deps = replace(
        _offline_deps(tmp_path / "boom"),
        scan=lambda _spec: (_ for _ in ()).throw(RuntimeError("boom-secret")),
    )
    boom_sink = InMemoryEventSink()
    with pytest.raises(RuntimeError, match="boom-secret"):
        GenerationService(deps=boom_deps).generate(
            GenerationRequest(requirement="红方巡逻", task_id="boom-task"),
            event_sink=boom_sink,
        )
    boom_events = boom_sink.events("boom-task")
    assert [ev.stage for ev in boom_events] == [STAGE_PARSING, STAGE_ERROR]
    assert boom_events[-1].kind == KIND_TASK_FAILED

    app_boom = create_app(
        db_url=f"sqlite:///{(tmp_path / 'boom.db').as_posix()}",
        runs_dir=tmp_path / "boom_web_runs",
    )
    app_boom.state.registry._generation_service = GenerationService(deps=boom_deps)
    try:
        with TestClient(app_boom) as client:
            tid = client.post(
                "/api/scenarios/generate", json={"requirement": "红方巡逻"}
            ).json()["task_id"]
            state = app_boom.state.registry.get(tid)
            assert wait_for(state, timeout=10)
            app_boom.state.registry.shutdown(wait=True)
            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["stage"] == STAGE_ERROR
            assert snap["deliverable"] is None
            assert snap["save_status"] is None
            assert snap["db_saved"] is False
            assert snap["scenario_id"] is None
            assert "boom-secret" not in snap["message"]
            assert client.get("/api/scenarios").json()["total"] == 0
    finally:
        dispose_all()

    # 2. 报告发布失败（ManifestPublishError）
    monkeypatch.setattr(
        Path,
        "replace",
        lambda _src, _dst: (_ for _ in ()).throw(PermissionError("disk-secret")),
    )
    pub_sink = InMemoryEventSink()
    with pytest.raises(ManifestPublishError):
        GenerationService(deps=_offline_deps(tmp_path / "pub")).generate(
            GenerationRequest(requirement=" ", mode="laydown", task_id="pub-task"),
            event_sink=pub_sink,
        )
    pub_events = pub_sink.events("pub-task")
    assert [ev.stage for ev in pub_events] == [STAGE_PARSING, STAGE_ERROR]
    assert pub_events[-1].kind == KIND_TASK_FAILED
    assert all(ev.stage != STAGE_DONE for ev in pub_events)

    app_pub = create_app(
        db_url=f"sqlite:///{(tmp_path / 'pub.db').as_posix()}",
        runs_dir=tmp_path / "pub_web_runs",
    )
    app_pub.state.registry._generation_service = GenerationService(
        deps=_offline_deps(tmp_path / "pub_web")
    )
    try:
        with TestClient(app_pub) as client:
            tid = client.post(
                "/api/scenarios/generate", json={"requirement": " "}
            ).json()["task_id"]
            state = app_pub.state.registry.get(tid)
            assert wait_for(state, timeout=10)
            app_pub.state.registry.shutdown(wait=True)
            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["stage"] == STAGE_ERROR
            assert "报告发布失败" in snap["message"]
            assert "disk-secret" not in snap["message"]
            assert snap["deliverable"] is None
            assert snap["save_status"] is None
            assert snap["db_saved"] is False
            assert client.get("/api/scenarios").json()["total"] == 0
    finally:
        dispose_all()


@pytest.mark.parametrize(
    "requirement, expected_status, expected_deliverable",
    [
        ("红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒", "passed", True),
        (" ", "failed", False),
    ],
)
def test_no_database_graceful_degradation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requirement: str,
    expected_status: str,
    expected_deliverable: bool,
):
    """无数据库环境下应用事件与任务终态正常退化，不伪造入库成功。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from fastapi.testclient import TestClient
    import afsim_lg.application.generation as gen_mod
    from afsim_lg.db import dispose_all
    from afsim_lg.web.app import create_app
    from afsim_lg.web.task_runner import wait_for

    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url="", runs_dir=tmp_path / "runs")
    app.state.registry._generation_service = GenerationService(deps=deps)

    try:
        with TestClient(app) as client:
            tid = client.post(
                "/api/scenarios/generate", json={"requirement": requirement}
            ).json()["task_id"]
            state = app.state.registry.get(tid)
            assert wait_for(state, timeout=10)
            app.state.registry.shutdown(wait=True)

            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["stage"] == STAGE_DONE
            assert snap["finished"] is True
            assert snap["result_status"] == expected_status
            assert snap["deliverable"] is expected_deliverable
            assert snap["save_status"] == "disabled"
            assert snap["db_saved"] is False
            assert snap["scenario_id"] is None
            assert "未启用数据库" in snap["message"]
            assert "已入库" not in snap["message"]

            events = [
                json.loads(line[6:])
                for line in client.get(f"/api/tasks/{tid}/stream").iter_lines()
                if line.startswith("data: ")
            ]
            assert events[0]["stage"] == STAGE_QUEUED
            assert events[-1]["stage"] == STAGE_DONE
            assert events[-1]["save_status"] == "disabled"
    finally:
        dispose_all()


def test_p1_01_result_from_report_exception_emits_error_and_preserves_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1-01 复现：结果封装异常时只能发 error，不得提前发 done，且保留已发布报告。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from fastapi.testclient import TestClient
    import afsim_lg.application.generation as gen_mod
    from afsim_lg.application.results import GenerationResult
    from afsim_lg.db import dispose_all
    from afsim_lg.web.app import create_app
    from afsim_lg.web.task_runner import wait_for

    def _boom_from_report(*_args, **_kwargs):
        raise RuntimeError("wrap boom")

    monkeypatch.setattr(GenerationResult, "from_report", classmethod(_boom_from_report))

    # A. 正常生成在封装结果阶段异常
    normal_sink = InMemoryEventSink()
    with pytest.raises(RuntimeError, match="wrap boom"):
        GenerationService(deps=_offline_deps(tmp_path / "normal")).generate(
            GenerationRequest(
                requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
                mode="laydown",
                run_id="p1-normal",
                task_id="p1-normal",
            ),
            event_sink=normal_sink,
        )
    normal_events = normal_sink.events("p1-normal")
    assert all(ev.stage != STAGE_DONE for ev in normal_events)
    assert normal_events[-1].stage == STAGE_ERROR
    assert sum(ev.is_terminal for ev in normal_events) == 1
    manifest_a = tmp_path / "normal" / "runs" / "p1-normal" / "manifest.json"
    assert manifest_a.is_file()
    assert json.loads(manifest_a.read_text(encoding="utf-8"))["status"] == "passed"

    # B. 提前返回分支在封装结果阶段异常
    empty_sink = InMemoryEventSink()
    with pytest.raises(RuntimeError, match="wrap boom"):
        GenerationService(deps=_offline_deps(tmp_path / "empty")).generate(
            GenerationRequest(
                requirement=" ",
                mode="laydown",
                run_id="p1-empty",
                task_id="p1-empty",
            ),
            event_sink=empty_sink,
        )
    empty_events = empty_sink.events("p1-empty")
    assert [ev.stage for ev in empty_events] == [STAGE_PARSING, STAGE_ERROR]
    manifest_b = tmp_path / "empty" / "runs" / "p1-empty" / "manifest.json"
    assert manifest_b.is_file()
    assert json.loads(manifest_b.read_text(encoding="utf-8"))["error_code"] == "EMPTY_INPUT"

    # C. 应用层与 Web 层终态必须一致
    app_events_sink = InMemoryEventSink()
    inner_service = GenerationService(deps=_offline_deps(tmp_path / "web"))

    class _TeeService:
        def generate(self, req: GenerationRequest, *, event_sink=None):
            class _MultiSink:
                def emit(self, ev: GenerationEvent) -> None:
                    app_events_sink.emit(ev)
                    if event_sink is not None:
                        event_sink.emit(ev)

            return inner_service.generate(req, event_sink=_MultiSink())

    app = create_app(
        db_url=f"sqlite:///{(tmp_path / 'p1_01.db').as_posix()}",
        runs_dir=tmp_path / "web" / "runs",
    )
    app.state.registry._generation_service = _TeeService()
    monkeypatch.setattr(gen_mod, "get_settings", _offline_deps(tmp_path / "web").get_settings)

    try:
        with TestClient(app) as client:
            tid = client.post(
                "/api/scenarios/generate", json={"requirement": " "}
            ).json()["task_id"]
            state = app.state.registry.get(tid)
            assert wait_for(state, timeout=10)
            app.state.registry.shutdown(wait=True)

            app_evs = app_events_sink.events(tid)
            assert [ev.stage for ev in app_evs] == [STAGE_PARSING, STAGE_ERROR]
            assert all(ev.stage != STAGE_DONE for ev in app_evs)

            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["stage"] == STAGE_ERROR
            assert snap["deliverable"] is None
            assert snap["save_status"] is None
            assert snap["db_saved"] is False
            assert snap["scenario_id"] is None

            sse_events = [
                json.loads(line[6:])
                for line in client.get(f"/api/tasks/{tid}/stream").iter_lines()
                if line.startswith("data: ")
            ]
            assert sse_events[-1]["stage"] == STAGE_ERROR
            assert sum(ev["stage"] in {STAGE_DONE, STAGE_ERROR} for ev in sse_events) == 1
    finally:
        dispose_all()


def test_p1_01_early_return_and_sidecar_failure_terminal_consistency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """正常提前返回（含 failed/unsupported）与旁路写盘异常均只发单次 done。"""
    import afsim_lg.application.generation as gen_mod
    from afsim_lg.laydown.schema import Laydown

    # 1. 三类业务提前返回均正常以 done 结束（保持业务 failed/unsupported 状态）
    early_cases = [
        (
            "empty",
            GenerationRequest(requirement=" ", mode="laydown", task_id="early-empty"),
            _offline_deps(tmp_path / "early_empty"),
            "failed",
        ),
        (
            "hard",
            GenerationRequest(
                requirement="红方 1 座空间站轨道巡逻，仿真 120 秒",
                mode="laydown",
                task_id="early-hard",
            ),
            _offline_deps(tmp_path / "early_hard"),
            "unsupported",
        ),
        (
            "parse",
            GenerationRequest(
                requirement="今天天气真不错",
                mode="laydown",
                task_id="early-parse",
            ),
            replace(
                _offline_deps(tmp_path / "early_parse"),
                parse_laydown=lambda _req, *, spec: (Laydown(scenario="empty"), "parse boom"),
            ),
            "failed",
        ),
    ]
    for _label, req, deps, expected_status in early_cases:
        sink = InMemoryEventSink()
        res = GenerationService(deps=deps).generate(req, event_sink=sink)
        assert res.status == expected_status
        evs = sink.events(req.task_id)
        assert [ev.stage for ev in evs] == [STAGE_PARSING, STAGE_DONE]
        assert sum(ev.is_terminal for ev in evs) == 1

    # 2. 旁路写盘异常不得导致矛盾终态或覆盖正常结果
    monkeypatch.setattr(
        gen_mod,
        "_write_model_calls",
        lambda _res: (_ for _ in ()).throw(RuntimeError("sidecar boom")),
    )
    sidecar_sink = InMemoryEventSink()
    sidecar_res = GenerationService(deps=_offline_deps(tmp_path / "sidecar")).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
            task_id="sidecar-task",
        ),
        event_sink=sidecar_sink,
    )
    assert sidecar_res.status == "passed" and sidecar_res.deliverable is True
    sidecar_events = sidecar_sink.events("sidecar-task")
    assert sidecar_events[-1].stage == STAGE_DONE
    assert all(ev.stage != STAGE_ERROR for ev in sidecar_events)
    assert sum(ev.is_terminal for ev in sidecar_events) == 1

    # 真实 _write_model_calls 对序列化异常也必须静默隔离
    monkeypatch.undo()
    monkeypatch.setattr(
        gen_mod.json,
        "dumps",
        lambda *_a, **_kw: (_ for _ in ()).throw(TypeError("bad json")),
    )
    (tmp_path / "direct_run").mkdir(parents=True, exist_ok=True)
    gen_mod._write_model_calls(
        gen_mod.GenerationResult(
            run_id="direct_run",
            run_dir=tmp_path / "direct_run",
            status="passed",
            deliverable=True,
            mode="laydown",
            output_format="single",
            report={},
        )
    )


def test_p1_02_event_source_selection_and_cleanup_errors_always_terminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1-02 复现：事件源探测、服务属性访问与 watcher 清理异常均不得让任务卡死在 queued。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from fastapi.testclient import TestClient
    from afsim_lg.db import dispose_all
    from afsim_lg.web import task_runner
    from afsim_lg.web.app import create_app
    from afsim_lg.web.schemas import GenerateRequest
    from afsim_lg.web.task_runner import TaskRegistry, _RunWatcher, wait_for

    # A. _use_application_events() 本身抛异常
    app_a = create_app(
        db_url=f"sqlite:///{(tmp_path / 'p1_02_a.db').as_posix()}",
        runs_dir=tmp_path / "runs_a",
    )
    monkeypatch.setattr(
        app_a.state.registry,
        "_use_application_events",
        lambda: (_ for _ in ()).throw(RuntimeError("probe secret")),
    )
    try:
        with TestClient(app_a) as client:
            tid = client.post(
                "/api/scenarios/generate", json={"requirement": "test"}
            ).json()["task_id"]
            state = app_a.state.registry.get(tid)
            assert wait_for(state, timeout=5)
            app_a.state.registry.shutdown(wait=True)
            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["finished"] is True
            assert snap["stage"] == STAGE_ERROR
            assert snap["scenario_id"] is None
            assert snap["db_saved"] is False
            assert snap["deliverable"] is None
            assert snap["save_status"] is None
            assert "probe secret" not in snap["message"]
            assert sum(e["stage"] in {STAGE_DONE, STAGE_ERROR} for e in state.events) == 1
    finally:
        dispose_all()

    # B. 注入服务的 generate 属性访问抛异常
    class _BrokenAttrService:
        @property
        def generate(self):
            raise RuntimeError("broken property secret")

    app_b = create_app(
        db_url=f"sqlite:///{(tmp_path / 'p1_02_b.db').as_posix()}",
        runs_dir=tmp_path / "runs_b",
    )
    app_b.state.registry._generation_service = _BrokenAttrService()
    try:
        with TestClient(app_b) as client:
            tid = client.post(
                "/api/scenarios/generate", json={"requirement": "test"}
            ).json()["task_id"]
            state = app_b.state.registry.get(tid)
            assert wait_for(state, timeout=5)
            app_b.state.registry.shutdown(wait=True)
            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["finished"] is True
            assert snap["stage"] == STAGE_ERROR
            assert snap["scenario_id"] is None
            assert snap["db_saved"] is False
            assert snap["deliverable"] is None
            assert snap["save_status"] is None
            assert "broken property secret" not in snap["message"]
            assert sum(e["stage"] in {STAGE_DONE, STAGE_ERROR} for e in state.events) == 1
    finally:
        dispose_all()

    # C. watcher.stop() 抛异常不得覆盖原始异常或阻止任务终态
    orig_stop = _RunWatcher.stop

    def _boom_stop(self):
        orig_stop(self)
        raise RuntimeError("stop boom")

    monkeypatch.setattr(_RunWatcher, "stop", _boom_stop)

    # C1. _deploy 失败 + watcher.stop() 失败 -> 保留原始异常类名，不泄露原文
    reg_c1 = TaskRegistry(
        db_url="", runs_dir=tmp_path / "runs_c1", progress_source="watcher"
    )
    monkeypatch.setattr(
        reg_c1,
        "_deploy",
        lambda _req, _rid: (_ for _ in ()).throw(ValueError("deploy secret")),
    )
    try:
        st_c1 = reg_c1.submit(GenerateRequest(requirement="test"))
        assert wait_for(st_c1, timeout=5)
        assert st_c1.finished is True
        assert st_c1.stage == STAGE_ERROR
        assert "ValueError" in st_c1.message
        assert "deploy secret" not in st_c1.message
        assert "stop boom" not in st_c1.message
        assert sum(e["stage"] in {STAGE_DONE, STAGE_ERROR} for e in st_c1.events) == 1
    finally:
        reg_c1.shutdown(wait=True)

    # C2. _deploy 成功 + watcher.stop() 失败 -> 正常收尾 done
    reg_c2 = TaskRegistry(
        db_url="", runs_dir=tmp_path / "runs_c2", progress_source="watcher"
    )
    monkeypatch.setattr(
        reg_c2,
        "_deploy",
        lambda _req, rid: {"run_id": rid, "status": "passed", "deliverable": True},
    )
    try:
        st_c2 = reg_c2.submit(GenerateRequest(requirement="test"))
        assert wait_for(st_c2, timeout=5)
        assert st_c2.finished is True
        assert st_c2.stage == STAGE_DONE
        assert st_c2.result_status == "passed"
        assert st_c2.deliverable is True
        assert sum(e["stage"] in {STAGE_DONE, STAGE_ERROR} for e in st_c2.events) == 1
    finally:
        reg_c2.shutdown(wait=True)

    # D. 恢复正常 _RunWatcher.stop 后，watcher 回退路径完整可用
    monkeypatch.setattr(_RunWatcher, "stop", orig_stop)
    reg_d = TaskRegistry(
        db_url="",
        runs_dir=tmp_path / "runs_d",
        generation_service=GenerationService(deps=_offline_deps(tmp_path / "runs_d_svc")),
        progress_source="watcher",
    )
    try:
        st_d = reg_d.submit(
            GenerateRequest(
                requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
            )
        )
        assert task_runner.wait_for(st_d, timeout=10)
        assert st_d.finished is True
        assert st_d.stage == STAGE_DONE
        assert st_d.result_status == "passed"
        assert st_d.deliverable is True
    finally:
        reg_d.shutdown(wait=True)


def test_p2_01_early_failures_use_unique_task_ids_and_never_collide(tmp_path: Path):
    """P2-01 复现：无标识的连续/并发早期失败事件不得共用占位 ID 而被错误去重。"""
    shared_sink = InMemoryEventSink()
    service = GenerationService(deps=_offline_deps(tmp_path))

    # A. 连续两个非法请求，均无 task_id 和 run_id
    with pytest.raises(ValueError):
        service.generate(
            GenerationRequest(requirement="x", mode="invalid"),
            event_sink=shared_sink,
        )
    with pytest.raises(ValueError):
        service.generate(
            GenerationRequest(requirement="y", output_format="xml"),
            event_sink=shared_sink,
        )
    seq_events = shared_sink.events()
    assert len(seq_events) == 2
    assert all(ev.stage == STAGE_ERROR and ev.seq == 1 for ev in seq_events)
    seq_ids = [ev.task_id for ev in seq_events]
    assert len(set(seq_ids)) == 2
    assert all(tid not in {"pending", "unknown"} for tid in seq_ids)

    # B. 并发 6 个早期失败请求（包含 None、空串与纯空白 task_id）
    conc_sink = InMemoryEventSink()

    def _fail_early(raw_tid):
        with pytest.raises(ValueError):
            service.generate(
                GenerationRequest(requirement="x", mode="invalid", task_id=raw_tid),
                event_sink=conc_sink,
            )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_fail_early, [None, "", "   ", None, "", "\t"]))

    conc_events = conc_sink.events()
    assert len(conc_events) == 6
    assert all(ev.stage == STAGE_ERROR and ev.seq == 1 for ev in conc_events)
    assert len({ev.task_id for ev in conc_events}) == 6

    # C. 显式 task_id 保持稳定；空白 task_id 正常绑定到 run_id；首条事件后不可改绑；去重不变
    explicit_sink = InMemoryEventSink()
    with pytest.raises(ValueError):
        service.generate(
            GenerationRequest(
                requirement="x", mode="invalid", task_id="  explicit-1  "
            ),
            event_sink=explicit_sink,
        )
    assert [ev.task_id for ev in explicit_sink.events()] == ["explicit-1"]

    ok_sink = InMemoryEventSink()
    ok_res = GenerationService(deps=_offline_deps(tmp_path / "ws_tid")).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
            run_id="run-ws-tid",
            task_id="   ",
        ),
        event_sink=ok_sink,
    )
    assert ok_res.status == "passed"
    assert [ev.task_id for ev in ok_sink.events()] == ["run-ws-tid"] * 6

    # 首条事件发出后 bind 不得改写 task_id
    imm_sink = InMemoryEventSink()
    emitter = TaskEventEmitter(imm_sink, task_id="initial-id", run_id="r-1")
    emitter.stage_started(STAGE_PARSING)
    emitter.bind(task_id="mutated-id", run_id="r-2")
    emitter.complete()
    assert [ev.task_id for ev in imm_sink.events()] == ["initial-id", "initial-id"]
    assert [ev.run_id for ev in imm_sink.events()] == ["r-1", "r-1"]

    # 重复事件去重仍有效
    dup_ev = GenerationEvent(
        task_id="explicit-dup",
        run_id="r-dup",
        seq=1,
        attempt=1,
        stage=STAGE_PARSING,
        kind=KIND_STAGE_STARTED,
        occurred_at="2026-12-13T04:00:00Z",
        elapsed_ms=1,
        message="x",
    )
    explicit_sink.emit(dup_ev)
    explicit_sink.emit(dup_ev)
    assert len(explicit_sink.events("explicit-dup")) == 1
