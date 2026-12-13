"""M4.2 服务重启历史任务查询、六类恢复诊断与人工补偿测试。"""

from __future__ import annotations

import json
import os
import socket
import time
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
from afsim_lg.ports.recovery import RecoveryConflict
from afsim_lg.web.app import create_app
from afsim_lg.web.schemas import GenerateRequest, TaskEvent, TaskSnapshot
from afsim_lg.web.task_runner import TaskRegistry, wait_for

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
            assert detail["can_rerun"] is True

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
                worker_id="host:999999:dead",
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
