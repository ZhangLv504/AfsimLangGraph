"""M4.2 服务重启历史任务查询、六类恢复诊断与人工补偿测试。"""

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient
from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    inspect,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateIndex, CreateTable

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.application.generation import GenerationDeps, GenerationService
import afsim_lg.application.generation as gen_mod
from afsim_lg.config import get_settings
from afsim_lg.db import dispose_all, init_schema, save_task, session_scope
from afsim_lg.db.models import Scenario, ScenarioTask
from afsim_lg.db.recovery import SqlTaskRecoveryStore
from afsim_lg.db.repository import get_task, payload_from_run, upsert_scenario
from afsim_lg.application.recovery import TaskRecoveryService
from afsim_lg.ports.recovery import RecoveryConflict
from afsim_lg.web.app import create_app
from afsim_lg.web.schemas import GenerateRequest, TaskEvent, TaskSnapshot
from afsim_lg.web.task_runner import SaveOutcome, TaskRegistry, wait_for

LAYDOWN = {
    "schema_version": 2,
    "scenario": "红方两架战斗机巡逻",
    "duration_sec": 120.0,
    "platforms": [
        {
            "name": "red_fighter",
            "side": "red",
            "domain": "air",
            "role": "fighter",
            "model": "j10c",
            "count": 2,
            "equipment": ["radar", "aam"],
            "route": [
                {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0},
                {"lat": 30.2, "lon": 120.0, "alt_m": 8000.0},
            ],
        }
    ],
}


def _dead_local_worker() -> str:
    host = socket.gethostname().replace(":", "_") or "localhost"
    return f"{host}:{os.getpid()}:crashed"


def _write_valid_run(
    runs_dir: Path,
    run_id: str,
    *,
    status: str = "passed",
    deliverable: bool = True,
    requirement: str = "红方两架战斗机巡逻",
) -> Path:
    run_dir = runs_dir / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 2,
        "run_id": run_id,
        "requirement": requirement,
        "chain": "single",
        "mode": "laydown",
        "format": "single",
        "status": status,
        "deliverable": deliverable,
        "behavior_layer": "none",
        "attempts": 1,
        "mission": {"ok": status != "failed"},
        "laydown": LAYDOWN,
        "checks": [{"name": "平台数量", "ok": status != "failed", "detail": "2"}],
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "laydown.json").write_text(
        json.dumps(LAYDOWN, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "main.txt").write_text(
        "platform red_fighter WSF_PLATFORM\nend_platform\n", encoding="utf-8"
    )
    return run_dir


def _offline_deps(tmp_path: Path) -> GenerationDeps:
    settings = replace(
        get_settings(),
        runs_dir=tmp_path / "runs",
        requirement_spec_mode="shadow",
    )

    def _mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock\n", encoding="utf-8")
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

    return GenerationDeps(
        get_settings=lambda: settings,
        get_gateway=lambda: FakeGateway(structured=[LAYDOWN]),
        chat=lambda *_a, **_kw: "{}",
        run_mission=_mission,
        find_evt=lambda d: Path(d) / "output" / "events.evt",
        parse_evt=lambda _p: EvtSummary(),
    )


def test_restart_queries_persisted_tasks_and_history_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """服务重启后可从持久层查询历史任务列表、快照、恢复诊断及兼容 SSE 终态。"""
    db_url = f"sqlite:///{(tmp_path / 'restart.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app1 = create_app(db_url=db_url, runs_dir=runs_dir)
    app1.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app1) as client1:
            created = client1.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            task_id = created["task_id"]
            run_id = created["run_id"]
            state1 = app1.state.registry.get(task_id)
            assert wait_for(state1, timeout=10)
            scenario_id = state1.scenario_id
            assert scenario_id is not None
    finally:
        dispose_all()

    # 模拟服务重启：新应用实例内存表为空，仅共享同一 db_url 与 runs_dir
    app2 = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app2) as client2:
            assert app2.state.registry.get(task_id) is None

            tasks = client2.get("/api/tasks").json()
            assert len(tasks) == 1
            assert TaskSnapshot(**tasks[0]).task_id == task_id
            assert tasks[0]["run_id"] == run_id
            assert tasks[0]["finished"] is True
            assert tasks[0]["scenario_id"] == scenario_id
            assert tasks[0]["db_saved"] is True

            snap = client2.get(f"/api/tasks/{task_id}").json()
            assert snap == tasks[0]
            assert client2.get("/api/tasks/missing-id").status_code == 404

            rec_list = client2.get("/api/tasks/recovery").json()
            assert rec_list["db_available"] is True
            assert rec_list["total"] == 1
            assert rec_list["items"][0]["classification"] == "healthy"
            assert rec_list["items"][0]["worker_liveness"] == "dead"

            detail = client2.get(f"/api/tasks/{task_id}/recovery").json()
            assert detail["classification"] == "healthy"
            assert detail["manifest_state"] == "valid"
            # 已健康完成的任务不属于恢复重跑范围（P1-04）
            assert detail["can_rerun"] is False
            assert detail["available_actions"] == []

            sse_events = [
                json.loads(line[6:])
                for line in client2.get(f"/api/tasks/{task_id}/stream").iter_lines()
                if line.startswith("data: ")
            ]
            assert len(sse_events) == 1
            assert TaskEvent(**sse_events[0]).stage == "done"
            assert sse_events[0]["scenario_id"] == scenario_id
            assert client2.get(f"/api/tasks/{task_id}/stream").status_code == 200
            assert client2.get("/api/tasks/missing-id/stream").status_code == 404
    finally:
        dispose_all()


def test_case_1_valid_manifest_missing_db_backfills_idempotently_without_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """情形 1：完整报告存在、数据库缺记录时，按原 run_id 幂等补录，绝不重新生成。"""
    db_url = f"sqlite:///{(tmp_path / 'backfill.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)
    run_id = "laydown-20261213-120000-bf01"
    _write_valid_run(runs_dir, run_id, status="degraded", deliverable=True)

    with session_scope(db_url) as session:
        save_task(
            session,
            "task-bf-1",
            stage="done",
            progress=100,
            message="已降级交付，报告未入库",
            run_id=run_id,
            worker_id=_dead_local_worker(),
            request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown", "format": "single"},
            result_status="degraded",
            deliverable=True,
            save_status="failed",
        )

    monkeypatch.setattr(
        GenerationService,
        "generate",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("补录不得重新执行生成")),
    )
    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            diag = client.get("/api/tasks/task-bf-1/recovery").json()
            assert diag["classification"] == "missing_db_record"
            assert diag["available_actions"] == ["backfill_db"]

            res1 = client.post(
                "/api/tasks/task-bf-1/recover", json={"action": "backfill_db"}
            ).json()
            assert res1["changed"] is True
            assert res1["scenario_id"] is not None
            assert res1["diagnosis"]["classification"] == "healthy"
            assert res1["diagnosis"]["recovery_status"] == "backfilled"
            assert res1["diagnosis"]["save_status"] == "saved"

            # 幂等重放：不新增方案，不报错
            res2 = client.post(
                "/api/tasks/task-bf-1/recover", json={"action": "backfill_db"}
            ).json()
            assert res2["changed"] is False
            assert res2["scenario_id"] == res1["scenario_id"]

            scenarios = client.get("/api/scenarios").json()
            assert scenarios["total"] == 1
            assert scenarios["items"][0]["run_id"] == run_id
            assert scenarios["items"][0]["status"] == "degraded"
            assert scenarios["items"][0]["deliverable"] is True
    finally:
        dispose_all()


def test_case_2_report_and_scenario_exist_but_task_running_reconciles_without_mutating_outcome(
    tmp_path: Path,
):
    """情形 2：方案与报告均存在但任务仍显示运行中时，只修复任务投影且不改原交付结论。"""
    db_url = f"sqlite:///{(tmp_path / 'reconcile.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)
    run_id = "laydown-20261213-120100-rec1"
    run_dir = _write_valid_run(runs_dir, run_id, status="failed", deliverable=False)

    with session_scope(db_url) as session:
        scenario = upsert_scenario(session, payload_from_run(run_dir))
        scenario.title = "人工核对标题"
        scenario.tags = "重点复核"
        scenario_id = int(scenario.id)
        save_task(
            session,
            "task-rec-1",
            stage="evaluating",
            progress=86,
            message="汇总验收证据与仿真事件",
            run_id=run_id,
            worker_id=_dead_local_worker(),
            request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown", "format": "single"},
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            diag = client.get("/api/tasks/task-rec-1/recovery").json()
            assert diag["classification"] == "projection_stale"
            assert diag["available_actions"] == ["reconcile_projection"]

            res = client.post(
                "/api/tasks/task-rec-1/recover", json={"action": "reconcile_projection"}
            ).json()
            assert res["changed"] is True
            assert res["scenario_id"] == scenario_id
            assert res["diagnosis"]["stage"] == "done"
            assert res["diagnosis"]["result_status"] == "failed"
            assert res["diagnosis"]["deliverable"] is False
            assert res["diagnosis"]["save_status"] == "saved"
            assert res["diagnosis"]["recovery_status"] == "reconciled"
            assert res["diagnosis"]["classification"] == "healthy"

            detail = client.get(f"/api/scenarios/{scenario_id}").json()
            assert detail["status"] == "failed"
            assert detail["deliverable"] is False
            assert detail["title"] == "人工核对标题"
            assert detail["tags"] == ["重点复核"]

            res_again = client.post(
                "/api/tasks/task-rec-1/recover", json={"action": "reconcile_projection"}
            ).json()
            assert res_again["changed"] is False
    finally:
        dispose_all()


def test_case_3_temp_files_only_dead_worker_marks_interrupted_and_reruns_with_new_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """情形 3：只有临时文件且旧执行者已死时标记为中断并保留现场，人工重跑分配新任务与新运行。"""
    db_url = f"sqlite:///{(tmp_path / 'interrupt.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)
    old_run_id = "laydown-20261213-120200-int1"
    old_dir = runs_dir / old_run_id
    old_dir.mkdir(parents=True)
    (old_dir / "laydown.json").write_text('{"partial":true}', encoding="utf-8")
    (old_dir / ".manifest-crash.tmp").write_text("{", encoding="utf-8")

    with session_scope(db_url) as session:
        save_task(
            session,
            "task-int-1",
            stage="simulating",
            progress=62,
            message="mission.exe 仿真执行中",
            run_id=old_run_id,
            worker_id=_dead_local_worker(),
            request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown", "format": "single"},
        )

    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            diag = client.get("/api/tasks/task-int-1/recovery").json()
            assert diag["classification"] == "interrupted"
            assert diag["has_temp_files"] is True
            assert ".manifest-crash.tmp" in diag["temp_files"]
            assert diag["available_actions"] == ["mark_interrupted", "rerun"]

            # 禁止误当成已完成补录
            assert (
                client.post(
                    "/api/tasks/task-int-1/recover", json={"action": "backfill_db"}
                ).status_code
                == 409
            )

            marked = client.post(
                "/api/tasks/task-int-1/recover", json={"action": "mark_interrupted"}
            ).json()
            assert marked["changed"] is True
            assert marked["diagnosis"]["stage"] == "error"
            assert marked["diagnosis"]["recovery_status"] == "interrupted"
            assert (old_dir / "laydown.json").is_file()
            assert (old_dir / ".manifest-crash.tmp").is_file()

            # 对外兼容快照呈现为 error 终态与明确中断诊断
            snap = client.get("/api/tasks/task-int-1").json()
            assert snap["stage"] == "error"
            assert snap["finished"] is True
            assert snap["scenario_id"] is None

            # 人工重跑：分配全新 task_id 与全新 run_id，不覆写原目录
            rerun = client.post(
                "/api/tasks/task-int-1/recover", json={"action": "rerun"}
            ).json()
            assert rerun["changed"] is True
            new_tid = rerun["rerun_task_id"]
            new_rid = rerun["rerun_run_id"]
            assert new_tid and new_tid != "task-int-1"
            assert new_rid and new_rid != old_run_id
            new_state = app.state.registry.get(new_tid)
            assert new_state is not None
            assert wait_for(new_state, timeout=10)
            assert new_state.stage == "done"
            assert new_state.parent_task_id == "task-int-1"
            assert (old_dir / "laydown.json").read_text(encoding="utf-8") == '{"partial":true}'
            assert not (old_dir / "manifest.json").exists()

            with session_scope(db_url) as session:
                new_row = get_task(session, new_tid)
                assert new_row is not None
                assert new_row.parent_task_id == "task-int-1"
    finally:
        dispose_all()


def test_case_4_unknown_or_alive_worker_blocks_takeover_with_409(tmp_path: Path):
    """情形 4：无法确认旧执行者存活或异实例仍存活时，暂缓接管并拒绝一切写补偿。"""
    db_url = f"sqlite:///{(tmp_path / 'pending.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    live_registry = TaskRegistry(db_url=db_url, runs_dir=runs_dir)
    try:
        with session_scope(db_url) as session:
            # A. 异主机无法判断存活 -> unknown
            save_task(
                session,
                "task-unknown-host",
                stage="simulating",
                progress=62,
                message="运行中",
                run_id="laydown-unknown-1",
                worker_id="remote-node-2:12345:abc",
                request_json={"requirement": "红方两架战斗机巡逻"},
            )
            # B. 同机同进程内另一活跃 TaskRegistry 持有该任务 -> alive (owned_by_current=False)
            save_task(
                session,
                "task-other-live",
                stage="simulating",
                progress=62,
                message="运行中",
                run_id="laydown-live-2",
                worker_id=live_registry.worker_id,
                request_json={"requirement": "红方两架战斗机巡逻"},
            )

        app = create_app(db_url=db_url, runs_dir=runs_dir)
        try:
            with TestClient(app) as client:
                for tid, expected_liveness in (
                    ("task-unknown-host", "unknown"),
                    ("task-other-live", "alive"),
                ):
                    diag = client.get(f"/api/tasks/{tid}/recovery").json()
                    assert diag["worker_liveness"] == expected_liveness
                    assert diag["classification"] == "pending_verification"
                    assert diag["available_actions"] == []
                    assert diag["can_rerun"] is False
                    for action in (
                        "backfill_db",
                        "reconcile_projection",
                        "mark_interrupted",
                        "mark_import_failed",
                        "rerun",
                    ):
                        resp = client.post(
                            f"/api/tasks/{tid}/recover", json={"action": action}
                        )
                        assert resp.status_code == 409
        finally:
            dispose_all()
    finally:
        live_registry.shutdown(wait=True)


def test_case_5_corrupt_unknown_version_or_mismatched_manifest_marks_import_failed(
    tmp_path: Path,
):
    """情形 5：报告损坏、版本未知、run_id 冲突或路径非法均标记导入失败，不写假成功方案。"""
    db_url = f"sqlite:///{(tmp_path / 'import_fail.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    cases = [
        ("task-bad-json", "run-bad-json", "{not-json"),
        ("task-bad-ver", "run-bad-ver", json.dumps({"schema_version": 99, "run_id": "run-bad-ver"})),
        (
            "task-bad-id",
            "run-bad-id",
            json.dumps({"schema_version": 2, "run_id": "other-run-id", "status": "passed"}),
        ),
    ]
    raw_contents: dict[str, str] = {}
    for tid, rid, content in cases:
        rdir = runs_dir / rid
        rdir.mkdir(parents=True)
        (rdir / "manifest.json").write_text(content, encoding="utf-8")
        raw_contents[rid] = content

    with session_scope(db_url) as session:
        for tid, rid, _ in cases:
            save_task(
                session,
                tid,
                stage="done",
                progress=100,
                message="完成",
                run_id=rid,
                worker_id=_dead_local_worker(),
                request_json={"requirement": "红方两架战斗机巡逻"},
            )
        save_task(
            session,
            "task-bad-path",
            stage="done",
            progress=100,
            message="完成",
            run_id="../escape",
            worker_id="host:999999:dead",
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid, rid, original in cases:
                diag = client.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["classification"] == "import_failed"
                assert "mark_import_failed" in diag["available_actions"]
                assert (
                    client.post(
                        f"/api/tasks/{tid}/recover", json={"action": "backfill_db"}
                    ).status_code
                    == 409
                )
                marked = client.post(
                    f"/api/tasks/{tid}/recover", json={"action": "mark_import_failed"}
                ).json()
                assert marked["changed"] is True
                assert marked["diagnosis"]["stage"] == "error"
                assert marked["diagnosis"]["save_status"] == "failed"
                assert marked["diagnosis"]["recovery_status"] == "import_failed"
                assert marked["diagnosis"]["scenario_id"] is None
                assert (runs_dir / rid / "manifest.json").read_text(encoding="utf-8") == original

            path_diag = client.get("/api/tasks/task-bad-path/recovery").json()
            assert path_diag["classification"] == "import_failed"
            assert path_diag["manifest_state"] == "invalid_path"
            assert client.get("/api/scenarios").json()["total"] == 0
    finally:
        dispose_all()


def test_case_6_database_unavailable_degrades_explicitly_without_faking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """情形 6：数据库关闭或不可用时明确告知不可恢复范围，不伪造历史任务或 scenario_id。"""
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url="", runs_dir=tmp_path / "runs")
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            rec = client.get("/api/tasks/recovery").json()
            assert rec["db_available"] is False
            assert rec["total"] == 0
            assert rec["items"] == []
            assert "未配置数据库" in rec["db_message"]

            assert client.get("/api/tasks/any-id/recovery").status_code == 503
            assert (
                client.post(
                    "/api/tasks/any-id/recover", json={"action": "backfill_db"}
                ).status_code
                == 503
            )

            # 无数据库时本地内存任务流仍正常退化工作
            tid = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻"},
            ).json()["task_id"]
            state = app.state.registry.get(tid)
            assert wait_for(state, timeout=10)
            snap = client.get(f"/api/tasks/{tid}").json()
            assert snap["stage"] == "done"
            assert snap["save_status"] == "disabled"
            assert snap["scenario_id"] is None
    finally:
        dispose_all()


def test_optimistic_lock_conflict_rejects_stale_recovery_write(tmp_path: Path):
    """并发更新导致 state_version 变化时，恢复写入必须被乐观锁拒绝并回滚。"""
    db_url = f"sqlite:///{(tmp_path / 'lock.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)
    run_id = "laydown-20261213-120300-lock"
    run_dir = _write_valid_run(runs_dir, run_id)
    with session_scope(db_url) as session:
        save_task(
            session,
            "task-lock-1",
            stage="done",
            progress=100,
            message="完成",
            run_id=run_id,
            worker_id="host:999999:dead",
            save_status="failed",
        )
    store = SqlTaskRecoveryStore(db_url)
    with pytest.raises(RecoveryConflict, match="并发"):
        store.import_run_and_update_task(
            "task-lock-1",
            999,
            run_dir,
            mode="laydown",
            output_format="single",
            result_status="passed",
            deliverable=True,
            result_summary={"status": "passed"},
            message="补录",
        )
    # 乐观锁冲突时方案表也不得留下半截写入
    assert store.find_scenario_by_run_id(run_id) is None

    with pytest.raises(RecoveryConflict, match="并发"):
        store.update_task_projection(
            "task-lock-1",
            999,
            stage="error",
            progress=100,
            message="中断",
            error_message="中断",
            scenario_id=None,
            result_status=None,
            deliverable=None,
            save_status=None,
            result_summary=None,
            recovery_status="interrupted",
            mark_finished=True,
        )


def test_legacy_scenario_tasks_schema_upgrades_additively_and_compiles_mysql_ddl(
    tmp_path: Path,
):
    """旧 10 列 `scenario_tasks` 表可幂等升级，保留旧行并兼容 MySQL 建表 DDL。"""
    url = f"sqlite:///{(tmp_path / 'legacy_tasks.db').as_posix()}"
    engine = create_engine(url, future=True)
    legacy_meta = MetaData()
    legacy_tasks = Table(
        "scenario_tasks",
        legacy_meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("task_id", String(64), nullable=False, unique=True),
        Column("scenario_id", Integer, nullable=True),
        Column("stage", String(32), nullable=False),
        Column("progress", Integer, nullable=False),
        Column("message", String(512), nullable=False),
        Column("error_message", Text, nullable=True),
        Column("started_at", DateTime, nullable=True),
        Column("finished_at", DateTime, nullable=True),
        Column("created_at", DateTime, nullable=False),
    )
    legacy_meta.create_all(engine)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with engine.begin() as conn:
        conn.execute(
            legacy_tasks.insert().values(
                task_id="legacy-task-1",
                scenario_id=None,
                stage="done",
                progress=100,
                message="旧任务完成",
                error_message=None,
                started_at=now - timedelta(seconds=5),
                finished_at=now,
                created_at=now - timedelta(seconds=6),
            )
        )
    engine.dispose()

    # 连续两次 init_schema 应幂等补齐新增列与索引且不丢失旧行
    assert init_schema(url) is True
    assert init_schema(url) is True
    upgraded_engine = create_engine(url, future=True)
    try:
        cols = {c["name"] for c in inspect(upgraded_engine).get_columns("scenario_tasks")}
        assert {
            "run_id",
            "parent_task_id",
            "worker_id",
            "last_heartbeat_at",
            "request_json",
            "result_status",
            "deliverable",
            "save_status",
            "result_summary_json",
            "recovery_status",
            "rerun_task_id",
            "rerun_claimer_id",
            "state_version",
            "updated_at",
        } <= cols
        indexes = {idx["name"] for idx in inspect(upgraded_engine).get_indexes("scenario_tasks")}
        assert "idx_task_run_id" in indexes
        with upgraded_engine.connect() as conn:
            row = conn.execute(
                text("SELECT task_id, state_version, message FROM scenario_tasks")
            ).one()
            assert row[0] == "legacy-task-1"
            assert row[1] == 1
            assert row[2] == "旧任务完成"
    finally:
        upgraded_engine.dispose()
        dispose_all()

    # MySQL 8.0 方言 DDL 离线编译校验
    dialect = mysql.dialect()
    task_ddl = str(CreateTable(ScenarioTask.__table__).compile(dialect=dialect))
    assert "DATETIME(3)" in task_ddl
    assert "state_version INTEGER NOT NULL" in task_ddl
    assert "recovery_status VARCHAR(32)" in task_ddl
    run_idx = next(
        idx for idx in ScenarioTask.__table__.indexes if idx.name == "idx_task_run_id"
    )
    idx_ddl = str(CreateIndex(run_idx).compile(dialect=dialect))
    assert "CREATE INDEX idx_task_run_id" in idx_ddl


def test_p1_01_empty_or_incomplete_manifest_rejected_from_backfill(tmp_path: Path):
    """P1-01：空 JSON 或缺关键字段的半成品报告禁止补录，必须判定为 incomplete/import_failed。"""
    db_url = f"sqlite:///{(tmp_path / 'p101.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    cases = [
        ("task-empty", "run-empty", {}),
        ("task-v2-partial", "run-v2-partial", {"schema_version": 2, "status": "passed"}),
        (
            "task-contra",
            "run-contra",
            {
                "schema_version": 2,
                "run_id": "run-contra",
                "status": "failed",
                "deliverable": True,
            },
        ),
        ("task-v1-shell", "run-v1-shell", {"status": "passed"}),
    ]
    for tid, rid, payload in cases:
        rdir = runs_dir / rid
        rdir.mkdir(parents=True)
        (rdir / "manifest.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        with session_scope(db_url) as session:
            save_task(
                session,
                tid,
                stage="done",
                progress=100,
                message="完成",
                run_id=rid,
                worker_id=_dead_local_worker(),
                save_status="failed",
                request_json={"requirement": "红方两架战斗机巡逻"},
            )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid, _rid, _payload in cases:
                diag = client.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["manifest_state"] == "incomplete"
                assert diag["classification"] == "import_failed"
                assert "backfill_db" not in diag["available_actions"]
                assert (
                    client.post(
                        f"/api/tasks/{tid}/recover", json={"action": "backfill_db"}
                    ).status_code
                    == 409
                )
            assert client.get("/api/scenarios").json()["total"] == 0
    finally:
        dispose_all()

    store = SqlTaskRecoveryStore(db_url)
    with pytest.raises(RecoveryConflict):
        store.import_run_and_update_task(
            "task-empty",
            1,
            runs_dir / "run-empty",
            mode="laydown",
            output_format="single",
            result_status="passed",
            deliverable=True,
            result_summary={"status": "passed"},
            message="尝试补录空报告",
        )


def test_p1_02_compensation_never_overwrites_existing_failure_conclusion(tmp_path: Path):
    """P1-02：任务或方案已记录失败结论时，磁盘成功报告不得通过补偿改写为成功可交付。"""
    db_url = f"sqlite:///{(tmp_path / 'p102.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    run_a = "laydown-20261213-130001-p102a"
    run_b = "laydown-20261213-130002-p102b"
    run_c = "laydown-20261213-130003-p102c"
    _write_valid_run(runs_dir, run_a, status="passed", deliverable=True)
    _write_valid_run(runs_dir, run_b, status="passed", deliverable=True)
    dir_c = _write_valid_run(runs_dir, run_c, status="failed", deliverable=False)

    with session_scope(db_url) as session:
        # A. 任务行明确记录 failed/False，但磁盘报告却是 passed/True
        save_task(
            session,
            "task-p102-a",
            stage="done",
            progress=100,
            message="未交付，报告未入库",
            run_id=run_a,
            worker_id=_dead_local_worker(),
            result_status="failed",
            deliverable=False,
            save_status="failed",
        )
        # B. 任务终态为 error，磁盘却有 passed/True 报告
        save_task(
            session,
            "task-p102-b",
            stage="error",
            progress=100,
            message="执行中断",
            error_message="执行中断",
            run_id=run_b,
            worker_id=_dead_local_worker(),
        )
        # C. 方案表已记录 failed/False，磁盘被改写为 passed/True
        scen_c = upsert_scenario(session, payload_from_run(dir_c))
        scen_c_id = int(scen_c.id)
        save_task(
            session,
            "task-p102-c",
            stage="evaluating",
            progress=86,
            message="评估中",
            run_id=run_c,
            worker_id=_dead_local_worker(),
        )
    _write_valid_run(runs_dir, run_c, status="passed", deliverable=True)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid in ("task-p102-a", "task-p102-b", "task-p102-c"):
                diag = client.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["classification"] == "inconsistent"
                assert diag["available_actions"] == []
                assert diag["can_rerun"] is False
                for action in ("backfill_db", "reconcile_projection"):
                    assert (
                        client.post(
                            f"/api/tasks/{tid}/recover", json={"action": action}
                        ).status_code
                        == 409
                    )

        with session_scope(db_url) as session:
            row_a = get_task(session, "task-p102-a")
            assert row_a is not None
            assert row_a.result_status == "failed"
            assert row_a.deliverable is False
            row_b = get_task(session, "task-p102-b")
            assert row_b is not None
            assert row_b.stage == "error"
            assert row_b.deliverable is None
            row_c = get_task(session, "task-p102-c")
            assert row_c is not None
            assert row_c.stage == "evaluating"
            scen_row = session.get(Scenario, scen_c_id)
            assert scen_row is not None
            assert scen_row.status == "failed"
            assert scen_row.mission_ok is False
            assert scen_row.manifest_json["deliverable"] is False
    finally:
        dispose_all()


def test_p1_03_shutdown_no_wait_keeps_running_task_alive_and_blocks_takeover(tmp_path: Path):
    """P1-03：shutdown(wait=False) 后仍在执行的线程必须继续判定为存活，禁止误标记中断。"""
    db_url = f"sqlite:///{(tmp_path / 'p103.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    entered = threading.Event()
    release = threading.Event()

    class _BlockingService:
        def generate(self, req, event_sink=None):
            entered.set()
            release.wait(timeout=10)
            raise RuntimeError("模拟执行收尾失败")

    registry1 = TaskRegistry(
        db_url=db_url,
        runs_dir=runs_dir,
        generation_service=_BlockingService(),  # type: ignore[arg-type]
        heartbeat_interval_sec=0.05,
    )
    state = registry1.submit(GenerateRequest(requirement="红方两架战斗机巡逻", mode="laydown"))
    assert entered.wait(timeout=5)
    # 立即非阻塞关闭：线程仍在跑
    registry1.shutdown(wait=False)

    app2 = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app2) as client:
            diag = client.get(f"/api/tasks/{state.task_id}/recovery").json()
            assert diag["worker_liveness"] == "alive"
            assert diag["classification"] == "pending_verification"
            assert (
                client.post(
                    f"/api/tasks/{state.task_id}/recover",
                    json={"action": "mark_interrupted"},
                ).status_code
                == 409
            )

            # 释放执行线程并等待其完全退出后，同 worker_id 才允许接管
            release.set()
            assert wait_for(state, timeout=10)

            with session_scope(db_url) as session:
                save_task(
                    session,
                    "task-stuck-after-exit",
                    stage="simulating",
                    progress=62,
                    message="仿真中",
                    run_id="laydown-20261213-130010-stuck",
                    worker_id=registry1.worker_id,
                    request_json={"requirement": "红方两架战斗机巡逻"},
                )
            stuck_diag = client.get("/api/tasks/task-stuck-after-exit/recovery").json()
            assert stuck_diag["worker_liveness"] == "dead"
            assert stuck_diag["classification"] == "interrupted"
    finally:
        release.set()
        app2.state.registry.shutdown(wait=True)
        dispose_all()


def test_p1_04_rerun_permission_gating_and_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1-04：仅允许补录/修复投影的任务禁止重跑；允许重跑的任务连续或并发请求只创建一次。"""
    db_url = f"sqlite:///{(tmp_path / 'p104.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    run_bf = "laydown-20261213-130020-bf"
    run_rec = "laydown-20261213-130021-rec"
    _write_valid_run(runs_dir, run_bf, status="passed", deliverable=True)
    dir_rec = _write_valid_run(runs_dir, run_rec, status="passed", deliverable=True)

    with session_scope(db_url) as session:
        save_task(
            session,
            "task-bf-only",
            stage="done",
            progress=100,
            message="已交付，报告未入库",
            run_id=run_bf,
            worker_id=_dead_local_worker(),
            result_status="passed",
            deliverable=True,
            save_status="failed",
            request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown", "format": "single"},
        )
        upsert_scenario(session, payload_from_run(dir_rec))
        save_task(
            session,
            "task-rec-only",
            stage="evaluating",
            progress=86,
            message="评估中",
            run_id=run_rec,
            worker_id=_dead_local_worker(),
            request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown", "format": "single"},
        )
        for tid, rid in (
            ("task-int-seq", "laydown-20261213-130022-seq"),
            ("task-int-conc", "laydown-20261213-130023-conc"),
        ):
            (runs_dir / rid).mkdir(parents=True)
            (runs_dir / rid / "laydown.json").write_text('{"partial":true}', encoding="utf-8")
            save_task(
                session,
                tid,
                stage="simulating",
                progress=62,
                message="仿真中",
                run_id=rid,
                worker_id=_dead_local_worker(),
                request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown", "format": "single"},
            )

    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            for tid, expected_cls, expected_action in (
                ("task-bf-only", "missing_db_record", "backfill_db"),
                ("task-rec-only", "projection_stale", "reconcile_projection"),
            ):
                diag = client.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["classification"] == expected_cls
                assert diag["available_actions"] == [expected_action]
                assert diag["can_rerun"] is False
                assert (
                    client.post(
                        f"/api/tasks/{tid}/recover", json={"action": "rerun"}
                    ).status_code
                    == 409
                )

            # 顺序连续两次请求 rerun
            res1 = client.post(
                "/api/tasks/task-int-seq/recover", json={"action": "rerun"}
            ).json()
            res2 = client.post(
                "/api/tasks/task-int-seq/recover", json={"action": "rerun"}
            ).json()
            assert res1["changed"] is True
            assert res2["changed"] is False
            tid_seq = res1["rerun_task_id"]
            assert tid_seq and res2["rerun_task_id"] == tid_seq

            diag_after = client.get("/api/tasks/task-int-seq/recovery").json()
            assert diag_after["can_rerun"] is False
            assert "rerun" not in diag_after["available_actions"]
            assert diag_after["rerun_task_id"] == tid_seq

            state_seq = app.state.registry.get(tid_seq)
            assert state_seq is not None
            assert wait_for(state_seq, timeout=10)

            # 并发两次请求 rerun：只能创建一个新任务
            barrier = threading.Barrier(2)

            def _post_rerun():
                barrier.wait(timeout=5)
                return client.post(
                    "/api/tasks/task-int-conc/recover", json={"action": "rerun"}
                ).json()

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_post_rerun)
                f2 = pool.submit(_post_rerun)
                out1, out2 = f1.result(timeout=10), f2.result(timeout=10)

            assert out1["rerun_task_id"] == out2["rerun_task_id"]
            assert sorted([out1["changed"], out2["changed"]]) == [False, True]
            tid_conc = out1["rerun_task_id"]
            state_conc = app.state.registry.get(tid_conc)
            assert state_conc is not None
            assert wait_for(state_conc, timeout=10)

        with session_scope(db_url) as session:
            all_rows = session.query(ScenarioTask).all()
            assert [r.task_id for r in all_rows if r.parent_task_id == "task-int-seq"] == [
                tid_seq
            ]
            assert [r.task_id for r in all_rows if r.parent_task_id == "task-int-conc"] == [
                tid_conc
            ]
            assert not any(
                r.parent_task_id in {"task-bf-only", "task-rec-only"} for r in all_rows
            )
    finally:
        app.state.registry.shutdown(wait=True)
        dispose_all()


def test_p2_01_in_memory_task_list_snapshot_and_sse_sync_after_compensation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P2-01：同一活跃进程内补偿成功后，任务列表、快照与 SSE 必须同步为已保存。"""
    db_url = f"sqlite:///{(tmp_path / 'p201.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    monkeypatch.setattr(
        app.state.registry,
        "_persist_scenario",
        lambda _state: SaveOutcome("failed", can_sync=True),
    )
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            tid = created["task_id"]
            state = app.state.registry.get(tid)
            assert state is not None
            assert wait_for(state, timeout=10)

            assert client.get(f"/api/tasks/{tid}").json()["save_status"] == "failed"
            assert client.get("/api/tasks").json()[0]["db_saved"] is False
            sse_before = [
                json.loads(line[6:])
                for line in client.get(f"/api/tasks/{tid}/stream").iter_lines()
                if line.startswith("data: ")
            ]
            assert sse_before[-1]["save_status"] == "failed"
            assert sse_before[-1]["db_saved"] is False

            # 执行人工补录后，同一活跃实例内存列表/快照/SSE 应立刻同步
            res = client.post(
                f"/api/tasks/{tid}/recover", json={"action": "backfill_db"}
            ).json()
            assert res["changed"] is True
            sid = res["scenario_id"]
            assert sid is not None

            snap_after = client.get(f"/api/tasks/{tid}").json()
            assert snap_after["save_status"] == "saved"
            assert snap_after["db_saved"] is True
            assert snap_after["scenario_id"] == sid

            list_after = client.get("/api/tasks").json()
            assert list_after[0]["save_status"] == "saved"
            assert list_after[0]["db_saved"] is True
            assert list_after[0]["scenario_id"] == sid

            sse_after = [
                json.loads(line[6:])
                for line in client.get(f"/api/tasks/{tid}/stream").iter_lines()
                if line.startswith("data: ")
            ]
            assert sse_after[-1]["save_status"] == "saved"
            assert sse_after[-1]["db_saved"] is True
            assert sse_after[-1]["scenario_id"] == sid
            assert sum(1 for ev in sse_after if ev["stage"] in {"done", "error"}) == 1
    finally:
        dispose_all()


def test_p2_02_legacy_task_without_run_id_preserves_linked_scenario(tmp_path: Path):
    """P2-02：旧数据库任务缺 run_id 但已有有效关联方案时，不误判为导入失败且补偿不清除原关联。"""
    db_url = f"sqlite:///{(tmp_path / 'p202.db').as_posix()}"
    runs_dir = tmp_path / "runs"

    # 先按旧 10 列结构创建 scenario_tasks 并插入 3 条缺 run_id 但已关联方案的旧任务
    engine = create_engine(db_url, future=True)
    legacy_meta = MetaData()
    legacy_tasks = Table(
        "scenario_tasks",
        legacy_meta,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("task_id", String(64), nullable=False, unique=True),
        Column("scenario_id", Integer, nullable=True),
        Column("stage", String(32), nullable=False),
        Column("progress", Integer, nullable=False),
        Column("message", String(512), nullable=False),
        Column("error_message", Text, nullable=True),
        Column("started_at", DateTime, nullable=True),
        Column("finished_at", DateTime, nullable=True),
        Column("created_at", DateTime, nullable=False),
    )
    legacy_meta.create_all(engine)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with engine.begin() as conn:
        for idx, tid in enumerate(
            ("legacy-valid", "legacy-missing", "legacy-corrupt"), start=1
        ):
            conn.execute(
                legacy_tasks.insert().values(
                    task_id=tid,
                    scenario_id=idx,
                    stage="done",
                    progress=100,
                    message="旧任务完成",
                    error_message=None,
                    started_at=now - timedelta(seconds=5),
                    finished_at=now,
                    created_at=now - timedelta(seconds=6),
                )
            )
    engine.dispose()

    assert init_schema(db_url) is True
    dir_valid = _write_valid_run(runs_dir, "legacy-run-valid", status="passed", deliverable=True)
    dir_missing = _write_valid_run(
        runs_dir, "legacy-run-missing", status="passed", deliverable=True
    )
    dir_corrupt = _write_valid_run(
        runs_dir, "legacy-run-corrupt", status="passed", deliverable=True
    )
    with session_scope(db_url) as session:
        assert upsert_scenario(session, payload_from_run(dir_valid)).id == 1
        assert upsert_scenario(session, payload_from_run(dir_missing)).id == 2
        assert upsert_scenario(session, payload_from_run(dir_corrupt)).id == 3

    shutil.rmtree(dir_missing)
    (dir_corrupt / "manifest.json").write_text("{corrupt", encoding="utf-8")

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid, expected_sid in (("legacy-valid", 1), ("legacy-missing", 2)):
                diag = client.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["classification"] == "healthy"
                assert diag["available_actions"] == []
                snap = client.get(f"/api/tasks/{tid}").json()
                assert snap["db_saved"] is True
                assert snap["scenario_id"] == expected_sid

            corrupt_diag = client.get("/api/tasks/legacy-corrupt/recovery").json()
            assert corrupt_diag["classification"] == "inconsistent"
            assert "mark_import_failed" not in corrupt_diag["available_actions"]

            for tid in ("legacy-valid", "legacy-missing", "legacy-corrupt"):
                assert (
                    client.post(
                        f"/api/tasks/{tid}/recover",
                        json={"action": "mark_import_failed"},
                    ).status_code
                    == 409
                )

        with session_scope(db_url) as session:
            assert get_task(session, "legacy-valid").scenario_id == 1
            assert get_task(session, "legacy-missing").scenario_id == 2
            assert get_task(session, "legacy-corrupt").scenario_id == 3
    finally:
        dispose_all()


def test_p1_a_stale_rerun_claim_after_process_exit_recovers_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1-A：重跑登记后进程退出导致子任务未落库时，重试可识别陈旧登记并完成重跑。"""
    db_url = f"sqlite:///{(tmp_path / 'p1a.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    for tid, rid in (
        ("task-stale-parent", "laydown-20261213-133001-stale"),
        ("task-sysexit", "laydown-20261213-133002-sysexit"),
    ):
        (runs_dir / rid).mkdir(parents=True)
        (runs_dir / rid / "laydown.json").write_text('{"partial":true}', encoding="utf-8")
        with session_scope(db_url) as session:
            save_task(
                session,
                tid,
                stage="simulating",
                progress=62,
                message="仿真中",
                run_id=rid,
                worker_id=_dead_local_worker(),
                request_json={
                    "requirement": "红方两架战斗机巡逻",
                    "mode": "laydown",
                    "format": "single",
                },
            )

    # 模拟重跑登记刚写入 DB，但子任务尚未提交/落库时进程退出
    store = SqlTaskRecoveryStore(db_url)
    claimed = store.claim_rerun(
        "task-stale-parent",
        1,
        "ghost-child-99",
        claimer_worker_id=_dead_local_worker(),
    )
    assert claimed.rerun_task_id == "ghost-child-99"

    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            diag = client.get("/api/tasks/task-stale-parent/recovery").json()
            assert diag["classification"] == "interrupted"
            assert diag["can_rerun"] is True
            assert "rerun" in diag["available_actions"]
            assert diag["rerun_task_id"] is None

            res1 = client.post(
                "/api/tasks/task-stale-parent/recover", json={"action": "rerun"}
            ).json()
            assert res1["changed"] is True
            new_tid = res1["rerun_task_id"]
            assert new_tid and new_tid != "ghost-child-99"
            state = app.state.registry.get(new_tid)
            assert state is not None
            assert wait_for(state, timeout=10)

            res2 = client.post(
                "/api/tasks/task-stale-parent/recover", json={"action": "rerun"}
            ).json()
            assert res2["changed"] is False
            assert res2["rerun_task_id"] == new_tid

        # 提交器触发 BaseException（如 SystemExit）时，必须立即释放登记
        def _exit_submitter(_req: dict, _parent: str, _child: str) -> tuple[str, str]:
            raise SystemExit(1)

        svc = TaskRecoveryService(
            store=store,
            runs_dir=runs_dir,
            liveness_probe=lambda _w, _h: ("dead", False),
            rerun_submitter=_exit_submitter,
        )
        with pytest.raises(SystemExit):
            svc.compensate("task-sysexit", "rerun")
        after_exit = store.get_task("task-sysexit")
        assert after_exit is not None
        assert after_exit.rerun_task_id is None
    finally:
        app.state.registry.shutdown(wait=True)
        dispose_all()


def test_p1_b_concurrent_backfill_never_overwrites_existing_failed_scenario(tmp_path: Path):
    """P1-B：另一事务刚写入 failed 方案后，并发或后续补录绝不可将其覆盖为 passed。"""
    db_url = f"sqlite:///{(tmp_path / 'p1b.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    run_id = "laydown-20261213-133010-conc"
    run_dir = _write_valid_run(runs_dir, run_id, status="failed", deliverable=False)
    with session_scope(db_url) as session:
        save_task(
            session,
            "task-conc-bf",
            stage="done",
            progress=100,
            message="报告未入库",
            run_id=run_id,
            worker_id=_dead_local_worker(),
            save_status="failed",
        )
        # 模拟另一并发事务先写入 failed 方案，但未递增任务行 state_version
        scen = upsert_scenario(session, payload_from_run(run_dir))
        scen_id = int(scen.id)

    # 磁盘报告此时为 passed/True，尝试按旧任务快照（expected_version=1）补录
    _write_valid_run(runs_dir, run_id, status="passed", deliverable=True)
    store = SqlTaskRecoveryStore(db_url)
    with pytest.raises(RecoveryConflict):
        store.import_run_and_update_task(
            "task-conc-bf",
            1,
            run_dir,
            mode="laydown",
            output_format="single",
            result_status="passed",
            deliverable=True,
            result_summary={"status": "passed", "deliverable": True},
            message="并发补录",
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            diag = client.get("/api/tasks/task-conc-bf/recovery").json()
            assert diag["classification"] == "inconsistent"
            assert (
                client.post(
                    "/api/tasks/task-conc-bf/recover", json={"action": "backfill_db"}
                ).status_code
                == 409
            )
        with session_scope(db_url) as session:
            scen_row = session.get(Scenario, scen_id)
            assert scen_row is not None
            assert scen_row.status == "failed"
            assert scen_row.mission_ok is False
            assert scen_row.manifest_json["deliverable"] is False
    finally:
        dispose_all()


def test_p1_c_string_false_and_invalid_checks_rejected_without_500(tmp_path: Path):
    """P1-C：字符串 'false' 不可判为可交付，非法 checks/contract/laydown 必须返回 409 而非 500。"""
    db_url = f"sqlite:///{(tmp_path / 'p1c.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    cases = [
        ("task-str-ok", "run-str-ok", {"status": "passed", "mission": {"ok": "false"}}),
        (
            "task-str-deliv",
            "run-str-deliv",
            {"status": "passed", "deliverable": "false"},
        ),
        (
            "task-bad-checks-int",
            "run-bad-checks-int",
            {
                "schema_version": 2,
                "run_id": "run-bad-checks-int",
                "status": "passed",
                "deliverable": True,
                "checks": 123,
            },
        ),
        (
            "task-bad-checks-item",
            "run-bad-checks-item",
            {
                "schema_version": 2,
                "run_id": "run-bad-checks-item",
                "status": "passed",
                "deliverable": True,
                "checks": ["bad"],
            },
        ),
        (
            "task-bad-contract",
            "run-bad-contract",
            {
                "schema_version": 2,
                "run_id": "run-bad-contract",
                "status": "passed",
                "deliverable": True,
                "contract": "bad",
            },
        ),
        (
            "task-bad-laydown",
            "run-bad-laydown",
            {
                "schema_version": 2,
                "run_id": "run-bad-laydown",
                "status": "passed",
                "deliverable": True,
                "laydown": ["bad"],
            },
        ),
    ]
    for tid, rid, manifest in cases:
        rdir = runs_dir / rid
        rdir.mkdir(parents=True)
        (rdir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        with session_scope(db_url) as session:
            save_task(
                session,
                tid,
                stage="done",
                progress=100,
                message="完成",
                run_id=rid,
                worker_id=_dead_local_worker(),
                save_status="failed",
            )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid, _rid, _manifest in cases:
                diag_resp = client.get(f"/api/tasks/{tid}/recovery")
                assert diag_resp.status_code == 200
                diag = diag_resp.json()
                assert diag["manifest_state"] == "incomplete"
                assert diag["classification"] == "import_failed"
                assert diag["deliverable"] is not True
                assert "backfill_db" not in diag["available_actions"]
                bf_resp = client.post(
                    f"/api/tasks/{tid}/recover", json={"action": "backfill_db"}
                )
                assert bf_resp.status_code == 409
            assert client.get("/api/scenarios").json()["total"] == 0
    finally:
        dispose_all()

    store = SqlTaskRecoveryStore(db_url)
    for tid, rid in (("task-bad-checks-int", "run-bad-checks-int"), ("task-str-ok", "run-str-ok")):
        with pytest.raises(RecoveryConflict):
            store.import_run_and_update_task(
                tid,
                1,
                runs_dir / rid,
                mode="laydown",
                output_format="single",
                result_status="passed",
                deliverable=True,
                result_summary={"status": "passed"},
                message="尝试补录异常报告",
            )


def test_p1_d_mark_interrupted_and_import_failed_preserve_existing_results(tmp_path: Path):
    """P1-D：mark_interrupted 与 mark_import_failed 均不得清除既有方案关联或交付结论。"""
    db_url = f"sqlite:///{(tmp_path / 'p1d.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    dir_scen_1 = _write_valid_run(
        runs_dir, "laydown-20261213-133020-s1", status="passed", deliverable=True
    )
    dir_scen_2 = _write_valid_run(
        runs_dir, "laydown-20261213-133021-s2", status="failed", deliverable=False
    )
    dir_imp_race = _write_valid_run(
        runs_dir, "laydown-20261213-133022-race", status="passed", deliverable=True
    )

    with session_scope(db_url) as session:
        s1_id = int(upsert_scenario(session, payload_from_run(dir_scen_1)).id)
        s2_id = int(upsert_scenario(session, payload_from_run(dir_scen_2)).id)
        upsert_scenario(session, payload_from_run(dir_imp_race))

        # 1) 活跃任务但已有 scenario_id，且磁盘缺报告
        save_task(
            session,
            "task-int-scen-id",
            stage="simulating",
            progress=62,
            message="仿真中",
            run_id="laydown-20261213-133020-s1",
            scenario_id=s1_id,
            worker_id=_dead_local_worker(),
        )
        # 2) 活跃任务未写 scenario_id，但方案表已有同 run_id 记录，且磁盘缺报告
        save_task(
            session,
            "task-int-scen-run",
            stage="simulating",
            progress=62,
            message="仿真中",
            run_id="laydown-20261213-133021-s2",
            worker_id=_dead_local_worker(),
        )
        # 3) 活跃任务已有交付结论，且磁盘缺报告
        save_task(
            session,
            "task-int-concl",
            stage="evaluating",
            progress=86,
            message="评估中",
            run_id="laydown-20261213-133023-concl",
            worker_id=_dead_local_worker(),
            result_status="degraded",
            deliverable=True,
            result_summary_json={"status": "degraded", "deliverable": True},
        )
        # 4) 已完成并有交付结论（未入库），但磁盘 manifest 损坏
        save_task(
            session,
            "task-imp-preserve",
            stage="done",
            progress=100,
            message="已降级交付，报告未入库",
            run_id="laydown-20261213-133024-imp",
            worker_id=_dead_local_worker(),
            result_status="degraded",
            deliverable=True,
            save_status="failed",
            result_summary_json={"status": "degraded", "deliverable": True},
        )
        # 5) 并发已写入同 run_id 方案，磁盘 manifest 损坏
        save_task(
            session,
            "task-imp-race",
            stage="done",
            progress=100,
            message="完成",
            run_id="laydown-20261213-133022-race",
            worker_id=_dead_local_worker(),
            save_status="failed",
        )

    shutil.rmtree(dir_scen_1)
    shutil.rmtree(dir_scen_2)
    imp_dir = runs_dir / "laydown-20261213-133024-imp"
    imp_dir.mkdir(parents=True)
    (imp_dir / "manifest.json").write_text("{corrupt", encoding="utf-8")
    (dir_imp_race / "manifest.json").write_text("{corrupt", encoding="utf-8")

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    store = SqlTaskRecoveryStore(db_url)
    try:
        with TestClient(app) as client:
            for tid in ("task-int-scen-id", "task-int-scen-run", "task-int-concl"):
                diag = client.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["classification"] == "inconsistent"
                assert diag["available_actions"] == []
                assert (
                    client.post(
                        f"/api/tasks/{tid}/recover", json={"action": "mark_interrupted"}
                    ).status_code
                    == 409
                )
                with pytest.raises(RecoveryConflict):
                    store.update_task_projection(
                        tid,
                        1,
                        stage="error",
                        progress=100,
                        message="中断",
                        error_message="中断",
                        scenario_id=None,
                        result_status=None,
                        deliverable=None,
                        save_status=None,
                        result_summary=None,
                        recovery_status="interrupted",
                        mark_finished=True,
                    )

            marked = client.post(
                "/api/tasks/task-imp-preserve/recover",
                json={"action": "mark_import_failed"},
            )
            assert marked.status_code == 200
            body = marked.json()
            assert body["changed"] is True
            assert body["diagnosis"]["recovery_status"] == "import_failed"
            assert body["diagnosis"]["save_status"] == "failed"
            assert body["diagnosis"]["stage"] == "done"
            assert body["diagnosis"]["result_status"] == "degraded"
            assert body["diagnosis"]["deliverable"] is True

            # 幂等重放也保留原结论
            marked_again = client.post(
                "/api/tasks/task-imp-preserve/recover",
                json={"action": "mark_import_failed"},
            ).json()
            assert marked_again["changed"] is False
            assert marked_again["diagnosis"]["result_status"] == "degraded"

            # 并发已入库方案时禁止标记导入失败
            assert (
                client.post(
                    "/api/tasks/task-imp-race/recover",
                    json={"action": "mark_import_failed"},
                ).status_code
                == 409
            )
            with pytest.raises(RecoveryConflict):
                store.update_task_projection(
                    "task-imp-race",
                    1,
                    stage="error",
                    progress=100,
                    message="导入失败",
                    error_message="导入失败",
                    scenario_id=None,
                    result_status=None,
                    deliverable=None,
                    save_status="failed",
                    result_summary=None,
                    recovery_status="import_failed",
                    mark_finished=True,
                )

        with session_scope(db_url) as session:
            assert get_task(session, "task-int-scen-id").scenario_id == s1_id
            concl_row = get_task(session, "task-int-concl")
            assert concl_row is not None
            assert concl_row.result_status == "degraded"
            assert concl_row.deliverable is True
            imp_row = get_task(session, "task-imp-preserve")
            assert imp_row is not None
            assert imp_row.stage == "done"
            assert imp_row.result_status == "degraded"
            assert imp_row.deliverable is True
            assert imp_row.result_summary_json == {"status": "degraded", "deliverable": True}
            assert session.get(Scenario, s2_id) is not None
    finally:
        dispose_all()


def test_p1_rerun_transient_db_write_failure_blocks_duplicate_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1：子任务入库失败时禁止启动执行且释放登记；已启动但未入库且归属存活时禁止二次重跑。"""
    db_url = f"sqlite:///{(tmp_path / 'p1_db_fail.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    for tid, rid in (
        ("task-db-fail", "laydown-20261213-135001-dbf"),
        ("task-silent-drop", "laydown-20261213-135002-drop"),
    ):
        (runs_dir / rid).mkdir(parents=True)
        (runs_dir / rid / "laydown.json").write_text('{"partial":true}', encoding="utf-8")
        with session_scope(db_url) as session:
            save_task(
                session,
                tid,
                stage="simulating",
                progress=62,
                message="仿真中",
                run_id=rid,
                worker_id=_dead_local_worker(),
                request_json={
                    "requirement": "红方两架战斗机巡逻",
                    "mode": "laydown",
                    "format": "single",
                },
            )

    deps = _offline_deps(tmp_path)
    generate_calls = 0
    orig_service = GenerationService(deps=deps)

    class _CountingService:
        def generate(self, req, event_sink=None):
            nonlocal generate_calls
            generate_calls += 1
            return orig_service.generate(req, event_sink=event_sink)

    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = _CountingService()  # type: ignore[assignment]
    store = SqlTaskRecoveryStore(db_url)
    orig_persist = app.state.registry._persist_task

    def _failing_persist(state, **kwargs):
        if state.parent_task_id == "task-db-fail":
            raise RuntimeError("transient db error")
        return orig_persist(state, **kwargs)

    try:
        with TestClient(app) as client:
            # (a) 模拟重跑子任务写库失败：绝不启动执行，且自动释放父任务登记
            monkeypatch.setattr(app.state.registry, "_persist_task", _failing_persist)
            failed_resp = client.post(
                "/api/tasks/task-db-fail/recover", json={"action": "rerun"}
            )
            assert failed_resp.status_code == 503
            assert generate_calls == 0
            parent_row = store.get_task("task-db-fail")
            assert parent_row is not None
            assert parent_row.rerun_task_id is None
            assert parent_row.rerun_claimer_id is None

            # 数据库恢复后重试：仅创建并执行 1 个子任务
            monkeypatch.setattr(app.state.registry, "_persist_task", orig_persist)
            ok_resp = client.post(
                "/api/tasks/task-db-fail/recover", json={"action": "rerun"}
            )
            assert ok_resp.status_code == 200
            body = ok_resp.json()
            assert body["changed"] is True
            child_tid = body["rerun_task_id"]
            child_state = app.state.registry.get(child_tid)
            assert child_state is not None
            assert wait_for(child_state, timeout=10)
            assert generate_calls == 1

            # (b) 模拟子任务未成功入库，但发起方 worker 仍存活：禁止接管二次执行
            store.claim_rerun(
                "task-silent-drop",
                1,
                "unpersisted-child",
                claimer_worker_id=app.state.registry.worker_id,
            )
            diag_drop = client.get("/api/tasks/task-silent-drop/recovery").json()
            assert diag_drop["classification"] == "pending_verification"
            assert diag_drop["can_rerun"] is False
            assert (
                client.post(
                    "/api/tasks/task-silent-drop/recover", json={"action": "rerun"}
                ).status_code
                == 409
            )
            assert generate_calls == 1
    finally:
        app.state.registry.shutdown(wait=True)
        dispose_all()


def test_p1_rerun_cross_process_concurrency_blocks_second_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1：跨进程并发重跑时，只要发起进程仍存活或未知，第二进程不得误判失效而重复执行。"""
    db_url = f"sqlite:///{(tmp_path / 'p1_cross_proc.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    for tid, rid in (
        ("task-cross-alive", "laydown-20261213-135010-ca"),
        ("task-cross-unknown", "laydown-20261213-135011-cu"),
    ):
        (runs_dir / rid).mkdir(parents=True)
        (runs_dir / rid / "laydown.json").write_text('{"partial":true}', encoding="utf-8")
        with session_scope(db_url) as session:
            save_task(
                session,
                tid,
                stage="simulating",
                progress=62,
                message="仿真中",
                run_id=rid,
                worker_id="dead-host:999999:crashed",
                request_json={
                    "requirement": "红方两架战斗机巡逻",
                    "mode": "laydown",
                    "format": "single",
                },
            )

    store = SqlTaskRecoveryStore(db_url)
    # 进程 1 已抢占重跑登记但子任务尚未落库
    store.claim_rerun(
        "task-cross-alive",
        1,
        "proc1-child-alive",
        claimer_worker_id="proc1-host:4242:alive",
    )
    store.claim_rerun(
        "task-cross-unknown",
        1,
        "proc1-child-unknown",
        claimer_worker_id="remote-host:7777:unknown",
    )

    liveness_map = {
        "dead-host:999999:crashed": "dead",
        "proc1-host:4242:alive": "alive",
        "remote-host:7777:unknown": "unknown",
    }
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app2 = create_app(db_url=db_url, runs_dir=runs_dir)
    app2.state.registry._generation_service = GenerationService(deps=deps)
    app2.state.registry._worker_liveness = lambda wid, _hb: (
        liveness_map.get(wid or "", "unknown"),
        False,
    )
    try:
        with TestClient(app2) as client2:
            for tid, ghost_id in (
                ("task-cross-alive", "proc1-child-alive"),
                ("task-cross-unknown", "proc1-child-unknown"),
            ):
                diag = client2.get(f"/api/tasks/{tid}/recovery").json()
                assert diag["classification"] == "pending_verification"
                assert diag["can_rerun"] is False
                assert (
                    client2.post(
                        f"/api/tasks/{tid}/recover", json={"action": "rerun"}
                    ).status_code
                    == 409
                )
                row = store.get_task(tid)
                assert row is not None
                assert row.rerun_task_id == ghost_id

            # 仅当进程 1 确实退出（liveness == dead）后，进程 2 才允许接管重跑
            liveness_map["proc1-host:4242:alive"] = "dead"
            diag_dead = client2.get("/api/tasks/task-cross-alive/recovery").json()
            assert diag_dead["classification"] == "interrupted"
            assert diag_dead["can_rerun"] is True
            taken = client2.post(
                "/api/tasks/task-cross-alive/recover", json={"action": "rerun"}
            )
            assert taken.status_code == 200
            body = taken.json()
            assert body["changed"] is True
            new_tid = body["rerun_task_id"]
            assert new_tid and new_tid != "proc1-child-alive"
            child_state = app2.state.registry.get(new_tid)
            assert child_state is not None
            assert wait_for(child_state, timeout=10)
    finally:
        app2.state.registry.shutdown(wait=True)
        dispose_all()


def test_p2_checks_string_false_and_degraded_undeliverable_message(tmp_path: Path):
    """P2：checks[].ok='false' 必须拒绝入库；degraded+deliverable=false 不得提示已降级交付。"""
    db_url = f"sqlite:///{(tmp_path / 'p2_checks_msg.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    # 1) checks[].ok 为字符串 "false"
    run_chk = "laydown-20261213-135020-chk"
    chk_dir = runs_dir / run_chk
    chk_dir.mkdir(parents=True)
    (chk_dir / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "run_id": run_chk,
                "status": "passed",
                "deliverable": True,
                "checks": [{"name": "c1", "ok": "false", "detail": "字符串布尔"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 2) status=degraded 且 deliverable=False（补录 & 投影核对两条路径）
    run_deg_bf = "laydown-20261213-135021-dbf"
    run_deg_rec = "laydown-20261213-135022-drec"
    _write_valid_run(runs_dir, run_deg_bf, status="degraded", deliverable=False)
    dir_deg_rec = _write_valid_run(
        runs_dir, run_deg_rec, status="degraded", deliverable=False
    )

    with session_scope(db_url) as session:
        save_task(
            session,
            "task-checks-str",
            stage="done",
            progress=100,
            message="完成",
            run_id=run_chk,
            worker_id=_dead_local_worker(),
            save_status="failed",
        )
        save_task(
            session,
            "task-deg-bf",
            stage="done",
            progress=100,
            message="未交付，报告未入库",
            run_id=run_deg_bf,
            worker_id=_dead_local_worker(),
            result_status="degraded",
            deliverable=False,
            save_status="failed",
        )
        upsert_scenario(session, payload_from_run(dir_deg_rec))
        save_task(
            session,
            "task-deg-rec",
            stage="evaluating",
            progress=86,
            message="评估中",
            run_id=run_deg_rec,
            worker_id=_dead_local_worker(),
        )

    with pytest.raises(ValueError, match="checks"):
        payload_from_run(chk_dir)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            diag_chk = client.get("/api/tasks/task-checks-str/recovery").json()
            assert diag_chk["manifest_state"] == "incomplete"
            assert diag_chk["classification"] == "import_failed"
            assert (
                client.post(
                    "/api/tasks/task-checks-str/recover", json={"action": "backfill_db"}
                ).status_code
                == 409
            )

            bf_res = client.post(
                "/api/tasks/task-deg-bf/recover", json={"action": "backfill_db"}
            ).json()
            assert bf_res["changed"] is True
            assert "未交付" in bf_res["diagnosis"]["message"]
            assert "已降级交付" not in bf_res["diagnosis"]["message"]

            rec_res = client.post(
                "/api/tasks/task-deg-rec/recover",
                json={"action": "reconcile_projection"},
            ).json()
            assert rec_res["changed"] is True
            assert "未交付" in rec_res["diagnosis"]["message"]
            assert "已降级交付" not in rec_res["diagnosis"]["message"]
    finally:
        dispose_all()
