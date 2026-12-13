"""M4.3 本地指标基线与用户可见诊断测试。"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient

import afsim_lg.config as cfg_mod
from afsim_lg import cli
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.application.generation import GenerationDeps, GenerationService
import afsim_lg.application.generation as gen_mod
from afsim_lg.application.metrics import (
    collect_baseline_metrics,
    current_baseline_group,
    diagnose_run,
    evaluate_legacy_compatibility,
)
from afsim_lg.config import get_settings
from afsim_lg.db import (
    dispose_all,
    get_engine,
    init_schema,
    payload_from_run,
    save_task,
    session_scope,
)
from afsim_lg.db.models import ScenarioTask
from afsim_lg.db.recovery import SqlTaskRecoveryStore
from afsim_lg.db.repository import insert_scenario
from afsim_lg.ports.metrics import (
    MEASUREMENT_NOTICE,
    NO_DATA_LABEL,
    UNKNOWN_BASELINE_GROUP,
    compute_latency_stats,
)
from afsim_lg.web.app import create_app
from afsim_lg.web.task_runner import SaveOutcome, wait_for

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


def _dead_worker() -> str:
    host = socket.gethostname().replace(":", "_") or "localhost"
    return f"{host}:{os.getpid()}:dead"


def _write_manifest(
    runs_dir: Path,
    run_id: str,
    payload: dict,
    *,
    model_calls: dict | None = None,
) -> Path:
    rdir = runs_dir / run_id
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    if model_calls is not None:
        (rdir / "model_calls.json").write_text(
            json.dumps(model_calls, ensure_ascii=False), encoding="utf-8"
        )
    return rdir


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
            elapsed_sec=0.02,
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


def test_empty_runs_report_no_data_and_disclaimer(tmp_path: Path):
    """空目录无样本时显式显示「无数据」，并输出样本数、失败数、缺失数与声明。"""
    empty_stats = compute_latency_stats([None, -5.0, float("nan"), True])
    assert empty_stats.samples == 0
    assert empty_stats.missing == 4
    assert empty_stats.display == NO_DATA_LABEL

    report = collect_baseline_metrics(
        tmp_path / "empty_runs", include_builtin_legacy_probe=False
    )
    assert report.measurement_notice == MEASUREMENT_NOTICE
    assert report.db_available is False
    assert report.overall.total_runs == 0
    assert report.overall.queue_ms.display == NO_DATA_LABEL
    assert report.overall.exec_ms.display == NO_DATA_LABEL
    assert report.overall.save_ms.display == NO_DATA_LABEL
    assert report.overall.complete_report_rate.display == NO_DATA_LABEL
    assert report.overall.deliverable.display == NO_DATA_LABEL
    assert report.overall.db_save.display == NO_DATA_LABEL
    assert report.overall.duplicate_conflicts.conflict_count == 0
    assert report.legacy_compat.display == NO_DATA_LABEL


def test_latency_cold_warm_slices_and_manifest_keys_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """连续运行产生冷/热启动与 task_metrics.json 旁路统计，不改变 manifest.json 键集合。"""
    db_url = f"sqlite:///{(tmp_path / 'lat.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            run_ids: list[str] = []
            scenario_ids: list[int] = []
            for _ in range(3):
                created = client.post(
                    "/api/scenarios/generate",
                    json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
                ).json()
                state = app.state.registry.get(created["task_id"])
                assert state is not None
                assert wait_for(state, timeout=10)
                run_ids.append(created["run_id"])
                assert state.scenario_id is not None
                scenario_ids.append(state.scenario_id)

            # v2 manifest.json 不夹带任务指标字段
            manifest = json.loads(
                (runs_dir / run_ids[0] / "manifest.json").read_text(encoding="utf-8")
            )
            assert "task_metrics" not in manifest
            assert "queue_ms" not in manifest
            assert (runs_dir / run_ids[0] / "task_metrics.json").is_file()

            baseline = client.get("/api/metrics/baseline").json()
            overall = baseline["overall"]
            assert baseline["db_available"] is True
            assert overall["total_runs"] == 3
            assert overall["queue_ms"]["samples"] == 3
            assert overall["exec_ms"]["samples"] == 3
            assert overall["save_ms"]["samples"] == 3
            assert overall["exec_ms"]["p50_ms"] <= overall["exec_ms"]["p95_ms"]
            assert overall["exec_ms"]["p95_ms"] <= overall["exec_ms"]["p99_ms"]
            slices = {s["startup_kind"]: s for s in overall["latency_slices"]}
            assert slices["cold"]["exec_ms"]["samples"] == 1
            assert slices["warm"]["exec_ms"]["samples"] == 2
            assert overall["duplicate_conflicts"]["conflict_count"] == 0

            # 诊断接口包含模型调用摘要与耗时
            diag = client.get(f"/api/scenarios/{scenario_ids[0]}/diagnostics").json()
            assert diag["run_id"] == run_ids[0]
            assert diag["execution_stage"] == "done"
            assert diag["result_status"] == manifest["status"]
            assert diag["deliverable"] is manifest["deliverable"]
            assert diag["save_status"] == "saved"
            assert diag["timing"]["startup_kind"] == "cold"
            assert diag["model_calls"]["available"] is True
            assert diag["model_calls"]["total_calls"] >= 1
    finally:
        dispose_all()


def test_metrics_rates_conflicts_and_degraded_undeliverable_summary(tmp_path: Path):
    """验证完整报告率、可交付比例、入库失败率（含 disabled/重试）与重复运行冲突数。"""
    db_url = f"sqlite:///{(tmp_path / 'rates.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    # 1) 完整可交付 passed (saved)
    _write_manifest(
        runs_dir,
        "run-1-passed",
        {
            "schema_version": 2,
            "run_id": "run-1-passed",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [{"name": "c1", "ok": True}],
        },
    )
    # 2) 完整降级但未交付 (degraded + deliverable=False -> 提示"未交付")
    _write_manifest(
        runs_dir,
        "run-2-deg-fail",
        {
            "schema_version": 2,
            "run_id": "run-2-deg-fail",
            "status": "degraded",
            "deliverable": False,
            "fail_reason": "能力受限未达到预期",
            "mission": {"ok": False},
            "checks": [{"name": "c1", "ok": False, "severity": "warning"}],
        },
    )
    # 3) 完整不支持 (unsupported + backfill 重试记数)
    _write_manifest(
        runs_dir,
        "run-3-unsupported",
        {
            "schema_version": 2,
            "run_id": "run-3-unsupported",
            "status": "unsupported",
            "deliverable": False,
            "mission": {"ok": False},
            "checks": [],
        },
    )
    # 4) 损坏报告 (入库 disabled 不进分母，但计入完整报告率分母失败数)
    _write_manifest(runs_dir, "run-4-corrupt", {"status": "passed"})
    # 5) 活跃运行中任务（缺少 manifest，不计入完整报告率分母）
    (runs_dir / "run-5-active").mkdir(parents=True)
    # 6) 重复运行冲突：两个独立 task_id 指向同一个 run_id
    _write_manifest(
        runs_dir,
        "run-6-dup",
        {
            "schema_version": 2,
            "run_id": "run-6-dup",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )

    with session_scope(db_url) as session:
        save_task(
            session,
            "t1",
            stage="done",
            progress=100,
            message="ok",
            run_id="run-1-passed",
            worker_id=_dead_worker(),
            save_status="saved",
        )
        # 同一 task_id 的多次 update（如人工补录）不构成重复运行冲突
        save_task(
            session,
            "t1",
            stage="done",
            progress=100,
            message="ok",
            run_id="run-1-passed",
            worker_id=_dead_worker(),
            save_status="saved",
        )
        save_task(
            session,
            "t2",
            stage="done",
            progress=100,
            message="fail",
            run_id="run-2-deg-fail",
            worker_id=_dead_worker(),
            save_status="failed",
        )
        save_task(
            session,
            "t3",
            stage="done",
            progress=100,
            message="unsup",
            run_id="run-3-unsupported",
            worker_id=_dead_worker(),
            save_status="saved",
            recovery_status="backfilled",
        )
        save_task(
            session,
            "t4",
            stage="error",
            progress=100,
            message="corrupt",
            run_id="run-4-corrupt",
            worker_id=_dead_worker(),
            save_status="disabled",
        )
        save_task(
            session,
            "t5",
            stage="simulating",
            progress=62,
            message="running",
            run_id="run-5-active",
            worker_id=_dead_worker(),
        )
        save_task(
            session,
            "t6-a",
            stage="done",
            progress=100,
            message="dup a",
            run_id="run-6-dup",
            worker_id=_dead_worker(),
            save_status="saved",
        )
        save_task(
            session,
            "t6-b",
            stage="done",
            progress=100,
            message="dup b",
            run_id="run-6-dup",
            worker_id=_dead_worker(),
            save_status="saved",
        )

    store = SqlTaskRecoveryStore(db_url)
    report = collect_baseline_metrics(runs_dir, store=store)
    ov = report.overall

    assert ov.total_runs == 6
    assert ov.finished_expected_runs == 5
    # 完整报告：run-1, run-2, run-3, run-6 共 4 个；run-4 损坏，run-5 活跃未结束不计入
    assert ov.complete_report_rate.numerator == 4
    assert ov.complete_report_rate.denominator == 5
    assert ov.complete_report_rate.failed == 1
    assert ov.complete_report_rate.rate == 0.8

    # 可交付：run-1 + run-6 = 2/4
    assert ov.deliverable.complete_reports == 4
    assert ov.deliverable.deliverable_true == 2
    assert ov.deliverable.deliverable_false == 2
    assert ov.deliverable.passed == 2
    assert ov.deliverable.degraded == 1
    assert ov.deliverable.unsupported == 1
    assert ov.deliverable.rate == 0.5

    # 入库失败率：attempted=4 (t1, t2, t3, t6-b), failed=1 (t2), disabled=1 (t4 不进分母), retried=1 (t3)
    assert ov.db_save.attempted == 4
    assert ov.db_save.saved == 3
    assert ov.db_save.failed == 1
    assert ov.db_save.disabled == 1
    assert ov.db_save.retried == 1
    assert ov.db_save.failure_rate == 0.25

    # 重复运行冲突：仅 run-6-dup 涉及 2 个独立 task_id
    assert ov.duplicate_conflicts.conflict_count == 1
    assert ov.duplicate_conflicts.samples[0].run_id == "run-6-dup"
    assert ov.duplicate_conflicts.samples[0].task_ids == ("t6-a", "t6-b")

    # degraded + deliverable=False 的用户诊断必须提示「未交付」
    diag_deg = diagnose_run(runs_dir, "run-2-deg-fail")
    assert "未交付" in diag_deg.summary_text
    assert "已降级交付" not in diag_deg.summary_text
    assert diag_deg.checks_warnings == 1
    assert diag_deg.checks_failed == 1

    dispose_all()


def test_legacy_compatibility_and_group_sanitization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """历史夹具兼容率与低基数分组脱敏校验（无凭据、无提示词、无 run_id 标签）。"""
    # 1) 内置历史兼容探针
    builtin = evaluate_legacy_compatibility()
    assert builtin.supported_total == 3
    assert builtin.readable_count == 3
    assert builtin.rate == 1.0

    # 2) 自定义历史夹具目录（2 合法 + 1 损坏）
    legacy_dir = tmp_path / "legacy"
    _write_manifest(legacy_dir, "v1-ok", {"status": "failed"})
    _write_manifest(
        legacy_dir,
        "v1-passed",
        {
            "status": "passed",
            "mission": {"ok": True},
            "attempts": [{"status": "passed"}],
        },
    )
    _write_manifest(legacy_dir, "v99-bad", {"schema_version": 99, "status": "passed"})
    custom = evaluate_legacy_compatibility(legacy_fixtures_dir=legacy_dir)
    assert custom.supported_total == 3
    assert custom.readable_count == 2
    assert custom.failed_count == 1
    assert custom.failures[0].fixture_name == "v99-bad"

    # 3) 敏感信息脱敏：prompt/db_url/cesium_token 不得进入分组或模型调用诊断
    monkeypatch.setenv("AFSIM_DB_URL", "mysql+pymysql://admin:supersecret@10.0.0.5/db")
    monkeypatch.setenv("CESIUM_ION_TOKEN", "secret-ion-token-xyz")
    get_settings.cache_clear()
    try:
        group = current_baseline_group()
        group_json = json.dumps(asdict(group), ensure_ascii=False)
        assert "supersecret" not in group_json
        assert "secret-ion-token-xyz" not in group_json
        assert "run_id" not in asdict(group)
    finally:
        get_settings.cache_clear()

    runs_dir = tmp_path / "runs"
    _write_manifest(
        runs_dir,
        "run-diag-safe",
        {
            "schema_version": 2,
            "run_id": "run-diag-safe",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
        model_calls={
            "version": 1,
            "run_id": "run-diag-safe",
            "calls": [
                {
                    "stage": "parse_laydown",
                    "model": "qwen2.5-coder:7b",
                    "ok": True,
                    "elapsed_sec": 0.42,
                    "prompt": "TOP_SECRET_PROMPT_TEXT",
                    "response": "TOP_SECRET_RAW_RESPONSE",
                }
            ],
        },
    )
    diag = diagnose_run(runs_dir, "run-diag-safe")
    dumped = json.dumps(asdict(diag), ensure_ascii=False)
    assert "TOP_SECRET_PROMPT_TEXT" not in dumped
    assert "TOP_SECRET_RAW_RESPONSE" not in dumped
    assert diag.model_calls.total_calls == 1
    assert diag.model_calls.by_stage[0].stage == "parse_laydown"


def test_metrics_and_diagnostics_api_and_cli_degrade_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """断库 API 显式降级、路径穿越 400、缺失 404，以及 CLI metrics-baseline / diagnose。"""
    runs_dir = tmp_path / "runs"
    _write_manifest(
        runs_dir,
        "run-local-only",
        {
            "schema_version": 2,
            "run_id": "run-local-only",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )

    app = create_app(db_url="", runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            base = client.get("/api/metrics/baseline").json()
            assert base["db_available"] is False
            assert base["overall"]["total_runs"] == 1
            assert base["overall"]["complete_report_rate"]["rate"] == 1.0

            ok_diag = client.get("/api/runs/run-local-only/diagnostics")
            assert ok_diag.status_code == 200
            assert ok_diag.json()["run_id"] == "run-local-only"

            assert client.get("/api/runs/missing-run/diagnostics").status_code == 404
            assert client.get("/api/runs/..%5Cescape/diagnostics").status_code == 400
    finally:
        dispose_all()

    settings = replace(get_settings(), project_root=tmp_path, runs_dir=runs_dir, db_url="")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.delenv("AFSIM_DB_URL", raising=False)
    monkeypatch.delenv("AFSIM_DB_PASSWORD", raising=False)
    monkeypatch.setattr(cfg_mod, "_local_config", lambda _name: {})

    # --out 落在 runs_dir 内必须拒绝
    assert (
        cli.main(
            [
                "metrics-baseline",
                "--runs-dir",
                str(runs_dir),
                "--out",
                str(runs_dir / "illegal.json"),
            ]
        )
        == 2
    )
    out_file = tmp_path / "baseline.json"
    assert (
        cli.main(
            [
                "metrics-baseline",
                "--runs-dir",
                str(runs_dir),
                "--no-builtin-legacy",
                "--out",
                str(out_file),
            ]
        )
        == 0
    )
    capsys.readouterr()
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert written["overall"]["total_runs"] == 1
    assert written["legacy_compat"]["display"] == NO_DATA_LABEL

    assert cli.main(["diagnose", str(runs_dir / "run-local-only")]) == 0
    diag_out = json.loads(capsys.readouterr().out)
    assert diag_out["run_id"] == "run-local-only"
    assert cli.main(["diagnose", str(runs_dir / "no-such-run")]) == 1


def test_p1_01_db_authoritative_conclusion_overrides_tampered_manifest(tmp_path: Path):
    """P1-01: 数据库结论（失败/error）与磁盘 manifest 冲突时，诊断卡与可交付比例绝不显示已交付/100%。"""
    db_url = f"sqlite:///{(tmp_path / 'p101.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    rdir = _write_manifest(
        runs_dir,
        "run-p1-01",
        {
            "schema_version": 2,
            "run_id": "run-p1-01",
            "status": "failed",
            "deliverable": False,
            "mission": {"ok": False},
            "checks": [],
        },
    )
    payload = payload_from_run(rdir)
    assert payload is not None
    with session_scope(db_url) as session:
        scen = insert_scenario(session, payload)
        scen_id = int(scen.id)
        save_task(
            session,
            "t-p1-01",
            stage="done",
            progress=100,
            message="未交付，报告已入库",
            run_id="run-p1-01",
            scenario_id=scen_id,
            worker_id=_dead_worker(),
            result_status="failed",
            deliverable=False,
            save_status="saved",
        )
        save_task(
            session,
            "t-p1-01-err",
            stage="error",
            progress=100,
            message="执行失败",
            run_id="run-p1-01-err",
            worker_id=_dead_worker(),
        )

    # 磁盘 manifest 被覆写为 passed / deliverable=True，制造 DB 与本地报告冲突
    _write_manifest(
        runs_dir,
        "run-p1-01",
        {
            "schema_version": 2,
            "run_id": "run-p1-01",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    _write_manifest(
        runs_dir,
        "run-p1-01-err",
        {
            "schema_version": 2,
            "run_id": "run-p1-01-err",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for endpoint in (
                f"/api/scenarios/{scen_id}/diagnostics",
                "/api/runs/run-p1-01/diagnostics",
            ):
                resp = client.get(endpoint)
                assert resp.status_code == 200
                diag = resp.json()
                assert diag["result_status"] == "failed"
                assert diag["deliverable"] is False
                assert diag["recovery_classification"] == "inconsistent"
                assert "已交付" not in diag["summary_text"]
                assert "未交付" in diag["summary_text"]

            err_diag = client.get("/api/runs/run-p1-01-err/diagnostics").json()
            assert err_diag["execution_stage"] == "error"
            assert err_diag["deliverable"] is not True
            assert err_diag["recovery_classification"] == "inconsistent"
            assert "已交付" not in err_diag["summary_text"]

            baseline = client.get("/api/metrics/baseline").json()
            deliv = baseline["overall"]["deliverable"]
            assert deliv["deliverable_true"] == 0
            assert deliv["rate"] == 0.0
    finally:
        dispose_all()


def test_p1_02_active_no_db_and_legacy_task_without_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P1-02: 无数据库时活跃任务不计为报告失败；旧任务缺少 run_id 但关联方案时不重复计数为 1/2。"""
    # (a) 无数据库 + 活跃执行任务
    runs_dir_a = tmp_path / "runs_active"
    started_evt = threading.Event()
    release_evt = threading.Event()

    settings_a = replace(
        get_settings(),
        runs_dir=runs_dir_a,
        requirement_spec_mode="shadow",
    )

    def _blocking_mission(workdir, input_file="main.txt", timeout_sec=600):
        started_evt.set()
        release_evt.wait(timeout=5.0)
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

    deps = GenerationDeps(
        get_settings=lambda: settings_a,
        get_gateway=lambda: FakeGateway(structured=[LAYDOWN]),
        chat=lambda *_a, **_kw: "{}",
        run_mission=_blocking_mission,
        find_evt=lambda d: Path(d) / "output" / "events.evt",
        parse_evt=lambda _p: EvtSummary(),
    )
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)
    app = create_app(db_url="", runs_dir=runs_dir_a)
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            assert started_evt.wait(timeout=5.0)
            active_base = client.get("/api/metrics/baseline").json()
            assert active_base["db_available"] is False
            assert active_base["overall"]["finished_expected_runs"] == 0
            assert active_base["overall"]["complete_report_rate"]["failed"] == 0

            release_evt.set()
            state = app.state.registry.get(created["task_id"])
            assert state is not None
            assert wait_for(state, timeout=10.0)

            done_base = client.get("/api/metrics/baseline").json()
            assert done_base["overall"]["complete_report_rate"]["numerator"] == 1
            assert done_base["overall"]["complete_report_rate"]["denominator"] == 1
            assert done_base["overall"]["complete_report_rate"]["rate"] == 1.0
    finally:
        release_evt.set()
        dispose_all()

    # (b) 旧任务缺少 run_id 但已关联 scenario_id
    db_url = f"sqlite:///{(tmp_path / 'p102_legacy.db').as_posix()}"
    runs_dir_b = tmp_path / "runs_legacy"
    init_schema(db_url)
    rdir = _write_manifest(
        runs_dir_b,
        "run-legacy-no-runid",
        {
            "schema_version": 2,
            "run_id": "run-legacy-no-runid",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    payload = payload_from_run(rdir)
    assert payload is not None
    with session_scope(db_url) as session:
        scen = insert_scenario(session, payload)
        save_task(
            session,
            "t-legacy-no-runid",
            stage="done",
            progress=100,
            message="ok",
            run_id=None,
            scenario_id=int(scen.id),
            worker_id=_dead_worker(),
            save_status="saved",
        )
    report = collect_baseline_metrics(
        runs_dir_b, store=SqlTaskRecoveryStore(db_url)
    )
    assert report.overall.total_runs == 1
    assert report.overall.finished_expected_runs == 1
    assert report.overall.complete_report_rate.numerator == 1
    assert report.overall.complete_report_rate.denominator == 1
    assert report.overall.complete_report_rate.rate == 1.0
    dispose_all()


def test_p1_03_db_save_failure_rate_preserved_after_backfill(tmp_path: Path):
    """P1-03: 首次入库失败后补录成功，原失败记录保留，入库失败率不归零。"""
    db_url = f"sqlite:///{(tmp_path / 'p103.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)
    _write_manifest(
        runs_dir,
        "run-p1-03",
        {
            "schema_version": 2,
            "run_id": "run-p1-03",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    with session_scope(db_url) as session:
        save_task(
            session,
            "t-p1-03",
            stage="done",
            progress=100,
            message="已交付，入库失败",
            run_id="run-p1-03",
            worker_id=_dead_worker(),
            result_status="passed",
            deliverable=True,
            save_status="failed",
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            before = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert before["attempted"] == 1
            assert before["failed"] == 1
            assert before["saved"] == 0
            assert before["failure_rate"] == 1.0

            rec = client.post(
                "/api/tasks/t-p1-03/recover", json={"action": "backfill_db"}
            )
            assert rec.status_code == 200
            assert rec.json()["changed"] is True

            after = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert after["attempted"] == 2
            assert after["saved"] == 1
            assert after["failed"] == 1
            assert after["retried"] == 1
            assert after["failure_rate"] == 0.5
    finally:
        dispose_all()


def test_p2_01_limit_1000_and_cli_web_db_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """P2-01: limit=1000 不再被截断至 200；CLI 与 Web 遵循同一 DB 配置口径。"""
    db_url = f"sqlite:///{(tmp_path / 'p201.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    init_schema(db_url)

    with session_scope(db_url) as session:
        for i in range(250):
            save_task(
                session,
                f"t-250-{i:03d}",
                stage="done",
                progress=100,
                message="ok",
                run_id=f"run-250-{i:03d}",
                worker_id=_dead_worker(),
                save_status="saved",
            )

    monkeypatch.setenv("AFSIM_DB_URL", db_url)
    settings = replace(get_settings(), project_root=tmp_path, runs_dir=runs_dir, db_url="")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    app = create_app(runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            web_res = client.get("/api/metrics/baseline?limit=1000").json()
            assert web_res["db_available"] is True
            assert web_res["overall"]["total_runs"] == 250
    finally:
        dispose_all()

    capsys.readouterr()
    assert (
        cli.main(["metrics-baseline", "--runs-dir", str(runs_dir), "--limit", "1000"])
        == 0
    )
    cli_res = json.loads(capsys.readouterr().out)
    assert cli_res["db_available"] is True
    assert cli_res["overall"]["total_runs"] == 250


def test_p2_02_missing_sidecar_timing_and_unknown_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """P2-02: 删除 task_metrics.json 后从 DB 真实起止算得耗时且不伪造 0ms；缺分组归入 unknown。"""
    db_url = f"sqlite:///{(tmp_path / 'p202.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    settings = replace(
        get_settings(),
        runs_dir=runs_dir,
        requirement_spec_mode="shadow",
    )

    def _slow_mission(workdir, input_file="main.txt", timeout_sec=600):
        time.sleep(0.18)
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock\n", encoding="utf-8")
        return MissionResult(
            ok=True,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.18,
            errors=[],
            environment_errors=[],
            output="",
            timed_out=False,
            sim_end_sec=120.0,
        )

    deps = GenerationDeps(
        get_settings=lambda: settings,
        get_gateway=lambda: FakeGateway(structured=[LAYDOWN]),
        chat=lambda *_a, **_kw: "{}",
        run_mission=_slow_mission,
        find_evt=lambda d: Path(d) / "output" / "events.evt",
        parse_evt=lambda _p: EvtSummary(),
    )
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            run_id = created["run_id"]
            state = app.state.registry.get(created["task_id"])
            assert state is not None
            assert wait_for(state, timeout=10.0)

            sidecar_path = runs_dir / run_id / "task_metrics.json"
            assert sidecar_path.is_file()
            sidecar_path.unlink()

            diag = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert diag["timing"]["exec_ms"] is not None
            assert diag["timing"]["exec_ms"] >= 100.0
            assert diag["group"] == asdict(UNKNOWN_BASELINE_GROUP)

            baseline = client.get("/api/metrics/baseline").json()
            assert baseline["overall"]["exec_ms"]["samples"] == 1
            assert baseline["overall"]["exec_ms"]["p50_ms"] >= 100.0
            assert baseline["groups"][0]["group"] == asdict(UNKNOWN_BASELINE_GROUP)

        # 旧版伪造 started_at == finished_at 的记录不得报成 0ms
        same_ts = datetime.now(timezone.utc).replace(tzinfo=None)
        _write_manifest(
            runs_dir,
            "run-fabricated-zero",
            {
                "schema_version": 2,
                "run_id": "run-fabricated-zero",
                "status": "passed",
                "deliverable": True,
                "mission": {"ok": True},
                "checks": [],
            },
        )
        with session_scope(db_url) as session:
            session.add(
                ScenarioTask(
                    task_id="t-fab-zero",
                    run_id="run-fabricated-zero",
                    stage="done",
                    progress=100,
                    message="ok",
                    worker_id=_dead_worker(),
                    save_status="saved",
                    started_at=same_ts,
                    finished_at=same_ts,
                    created_at=same_ts - timedelta(seconds=1),
                )
            )
        with TestClient(app) as client:
            fab_diag = client.get("/api/runs/run-fabricated-zero/diagnostics").json()
            assert fab_diag["timing"]["exec_ms"] is None
            assert fab_diag["group"] == asdict(UNKNOWN_BASELINE_GROUP)
    finally:
        dispose_all()


def test_p2_03_sidecar_bad_types_and_foreign_run_rejected(tmp_path: Path):
    """P2-03: 非法类型旁路字段不触发 500；其他运行的 task_metrics.json 不被错误采信。"""
    db_url = f"sqlite:///{(tmp_path / 'p203.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    for run_id, bad_startup in (
        ("run-bad-list", ["cold"]),
        ("run-bad-dict", {"kind": "warm"}),
    ):
        rdir = _write_manifest(
            runs_dir,
            run_id,
            {
                "schema_version": 2,
                "run_id": run_id,
                "status": "passed",
                "deliverable": True,
                "mission": {"ok": True},
                "checks": [],
            },
        )
        (rdir / "task_metrics.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "run_id": run_id,
                    "startup_kind": bad_startup,
                    "exec_ms": "not-a-number",
                }
            ),
            encoding="utf-8",
        )

    # 放入其他 run_id 的旁路文件
    foreign_dir = _write_manifest(
        runs_dir,
        "run-foreign-sidecar",
        {
            "schema_version": 2,
            "run_id": "run-foreign-sidecar",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    (foreign_dir / "task_metrics.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "some-other-run",
                "startup_kind": "cold",
                "exec_ms": 999.0,
                "group": asdict(current_baseline_group()),
            }
        ),
        encoding="utf-8",
    )

    # 放入 run_id 一致但 task_id 不匹配的旁路文件
    mismatch_dir = _write_manifest(
        runs_dir,
        "run-task-mismatch",
        {
            "schema_version": 2,
            "run_id": "run-task-mismatch",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    (mismatch_dir / "task_metrics.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "run-task-mismatch",
                "task_id": "other-task-id",
                "startup_kind": "warm",
                "exec_ms": 777.0,
                "group": asdict(current_baseline_group()),
            }
        ),
        encoding="utf-8",
    )
    with session_scope(db_url) as session:
        save_task(
            session,
            "real-task-id",
            stage="done",
            progress=100,
            message="ok",
            run_id="run-task-mismatch",
            worker_id=_dead_worker(),
            save_status="saved",
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            base = client.get("/api/metrics/baseline")
            assert base.status_code == 200
            assert base.json()["overall"]["exec_ms"]["samples"] == 0

            for rid in (
                "run-bad-list",
                "run-bad-dict",
                "run-foreign-sidecar",
                "run-task-mismatch",
            ):
                resp = client.get(f"/api/runs/{rid}/diagnostics")
                assert resp.status_code == 200
                body = resp.json()
                assert body["timing"]["startup_kind"] == "unknown"
                assert body["timing"]["exec_ms"] is None
                assert body["group"] == asdict(UNKNOWN_BASELINE_GROUP)
    finally:
        dispose_all()


def test_r2_p1_01_db_authoritative_conclusion_beyond_limit_200(tmp_path: Path):
    """R2 P1-01: 超过 limit=200 查询上限的最早运行，仍须补查 DB 权威结论而非被磁盘覆盖。"""
    db_url = f"sqlite:///{(tmp_path / 'r2_p101.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    # 最早一条 DB 为 error，磁盘 manifest.json 却是 passed/True
    _write_manifest(
        runs_dir,
        "run-oldest-err",
        {
            "schema_version": 2,
            "run_id": "run-oldest-err",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    base_ts = datetime(2026, 12, 1, 0, 0, 0)
    with session_scope(db_url) as session:
        session.add(
            ScenarioTask(
                task_id="t-oldest-err",
                run_id="run-oldest-err",
                stage="error",
                progress=100,
                message="执行异常",
                worker_id=_dead_worker(),
                created_at=base_ts,
                updated_at=base_ts,
            )
        )
        # 再写入 200 条更新的非运行目录任务（仅在 DB 中为未结束活跃任务不计入可交付分母，但挤出 limit=200 窗口）
        for i in range(200):
            ts = base_ts + timedelta(seconds=i + 1)
            session.add(
                ScenarioTask(
                    task_id=f"t-newer-{i:03d}",
                    run_id=f"run-newer-{i:03d}",
                    stage="simulating",
                    progress=62,
                    message="running",
                    worker_id=_dead_worker(),
                    created_at=ts,
                    updated_at=ts,
                )
            )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            b200 = client.get("/api/metrics/baseline?limit=200").json()
            b1000 = client.get("/api/metrics/baseline?limit=1000").json()
            assert b200["overall"]["deliverable"]["complete_reports"] == 1
            assert b200["overall"]["deliverable"]["deliverable_true"] == 0
            assert b200["overall"]["deliverable"]["rate"] == 0.0
            assert b1000["overall"]["deliverable"]["rate"] == 0.0
    finally:
        dispose_all()


def test_r2_p1_02_consecutive_backfill_failures_and_conflict_exclusion(tmp_path: Path):
    """R2 P1-02: 409 校验拒绝不计数；连续实际补录失败后补录成功，保留全部失败次数与重试次数。"""
    from sqlalchemy import text

    db_url = f"sqlite:///{(tmp_path / 'r2_p102.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    manifest_ok = {
        "schema_version": 2,
        "run_id": "run-r2-p102",
        "status": "passed",
        "deliverable": True,
        "mission": {"ok": True},
        "checks": [],
    }
    _write_manifest(runs_dir, "run-r2-p102", manifest_ok)
    with session_scope(db_url) as session:
        save_task(
            session,
            "t-r2-p102",
            stage="done",
            progress=100,
            message="已交付，入库失败",
            run_id="run-r2-p102",
            worker_id=_dead_worker(),
            result_status="passed",
            deliverable=True,
            save_status="failed",
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            # 1) 校验冲突 (409) 不应计入实际保存尝试或失败次数
            _write_manifest(
                runs_dir,
                "run-r2-p102",
                {
                    "schema_version": 2,
                    "run_id": "run-r2-p102",
                    "status": "failed",
                    "deliverable": False,
                    "mission": {"ok": False},
                    "checks": [],
                },
            )
            conflict = client.post(
                "/api/tasks/t-r2-p102/recover", json={"action": "backfill_db"}
            )
            assert conflict.status_code == 409
            after_409 = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert after_409["attempted"] == 1
            assert after_409["failed"] == 1
            assert after_409["retried"] == 0

            # 恢复有效报告，并通过 SQLite 触发器制造第一次实际写入失败 (503 OperationalError)
            _write_manifest(runs_dir, "run-r2-p102", manifest_ok)
            engine = get_engine(db_url)
            assert engine is not None
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TRIGGER block_scen_insert BEFORE INSERT ON scenarios "
                        "BEGIN INSERT INTO __missing_audit_table VALUES (1); END;"
                    )
                )

            fail_rec = client.post(
                "/api/tasks/t-r2-p102/recover", json={"action": "backfill_db"}
            )
            assert fail_rec.status_code == 503
            after_503 = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert after_503["attempted"] == 2
            assert after_503["failed"] == 2
            assert after_503["saved"] == 0
            assert after_503["retried"] == 1
            assert after_503["failure_rate"] == 1.0

            # 移除写入阻断，第二次补录成功 (200)
            with engine.begin() as conn:
                conn.execute(text("DROP TRIGGER block_scen_insert"))

            ok_rec = client.post(
                "/api/tasks/t-r2-p102/recover", json={"action": "backfill_db"}
            )
            assert ok_rec.status_code == 200
            after_200 = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert after_200["attempted"] == 3
            assert after_200["failed"] == 2
            assert after_200["saved"] == 1
            assert after_200["retried"] == 2
            assert after_200["failure_rate"] == 0.6667
    finally:
        dispose_all()


@pytest.mark.parametrize("with_db", [False, True])
def test_r2_p2_01_active_task_in_save_phase_with_manifest_not_counted_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_db: bool
):
    """R2 P2-01: manifest.json 已发布但任务仍阻塞在入库收尾阶段时，不得提前计入完整报告率。"""
    db_url = f"sqlite:///{(tmp_path / 'r2_p201.db').as_posix()}" if with_db else ""
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    save_entered = threading.Event()
    save_release = threading.Event()

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    orig_persist = app.state.registry._persist_scenario

    def _blocking_persist(state):
        save_entered.set()
        save_release.wait(timeout=20.0)
        return orig_persist(state)

    monkeypatch.setattr(app.state.registry, "_persist_scenario", _blocking_persist)
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            assert save_entered.wait(timeout=20.0)
            run_id = created["run_id"]
            assert (runs_dir / run_id / "manifest.json").is_file()

            state = app.state.registry.get(created["task_id"])
            assert state is not None
            assert state.finished is False

            active_base = client.get("/api/metrics/baseline").json()["overall"]
            assert active_base["finished_expected_runs"] == 0
            assert active_base["complete_report_rate"]["denominator"] == 0

            save_release.set()
            assert wait_for(state, timeout=10.0)
            done_base = client.get("/api/metrics/baseline").json()["overall"]
            assert done_base["finished_expected_runs"] == 1
            assert done_base["complete_report_rate"]["rate"] == 1.0
    finally:
        save_release.set()
        dispose_all()


def test_r2_p2_02_missing_sidecar_excludes_save_ms_and_no_db_group_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R2 P2-02: 缺旁路文件时执行耗时不混入入库耗时；无入库完结时间旧行不回退；无库分组诊断与基线统一 unknown。"""
    db_url = f"sqlite:///{(tmp_path / 'r2_p202.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    orig_persist = app.state.registry._persist_scenario

    def _slow_persist(state):
        time.sleep(0.80)
        return orig_persist(state)

    monkeypatch.setattr(app.state.registry, "_persist_scenario", _slow_persist)
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            run_id = created["run_id"]
            state = app.state.registry.get(created["task_id"])
            assert state is not None
            assert wait_for(state, timeout=20.0)

            sidecar_file = runs_dir / run_id / "task_metrics.json"
            sidecar_data = json.loads(sidecar_file.read_text(encoding="utf-8"))
            sidecar_file.unlink()

            diag = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert diag["timing"]["exec_ms"] is not None
            assert diag["timing"]["save_ms"] is not None
            assert abs(diag["timing"]["exec_ms"] - sidecar_data["exec_ms"]) <= 100.0
            assert diag["timing"]["save_ms"] >= 700.0
            assert abs(diag["timing"]["save_ms"] - sidecar_data["save_ms"]) <= 100.0

        # 旧库行无 exec_finished_at 且经过了入库阶段 (saved)：exec_ms 必须标记缺失 (None)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        _write_manifest(
            runs_dir,
            "run-legacy-no-exec-end",
            {
                "schema_version": 2,
                "run_id": "run-legacy-no-exec-end",
                "status": "passed",
                "deliverable": True,
                "mission": {"ok": True},
                "checks": [],
            },
        )
        with session_scope(db_url) as session:
            session.add(
                ScenarioTask(
                    task_id="t-legacy-no-exec-end",
                    run_id="run-legacy-no-exec-end",
                    stage="done",
                    progress=100,
                    message="ok",
                    worker_id=_dead_worker(),
                    save_status="saved",
                    started_at=now - timedelta(milliseconds=500),
                    exec_finished_at=None,
                    finished_at=now,
                    created_at=now - timedelta(seconds=1),
                )
            )
        with TestClient(app) as client:
            leg_diag = client.get("/api/runs/run-legacy-no-exec-end/diagnostics").json()
            assert leg_diag["timing"]["exec_ms"] is None
    finally:
        dispose_all()

    # 无数据库模式下缺失 task_metrics.json：单运行诊断与基线分组均应为 unknown
    runs_nodb = tmp_path / "runs_nodb"
    deps_nodb = GenerationDeps(
        get_settings=lambda: replace(
            get_settings(), runs_dir=runs_nodb, requirement_spec_mode="shadow"
        ),
        get_gateway=deps.get_gateway,
        chat=deps.chat,
        run_mission=deps.run_mission,
        find_evt=deps.find_evt,
        parse_evt=deps.parse_evt,
    )
    monkeypatch.setattr(gen_mod, "get_settings", deps_nodb.get_settings)
    app_nodb = create_app(db_url="", runs_dir=runs_nodb)
    app_nodb.state.registry._generation_service = GenerationService(deps=deps_nodb)
    try:
        with TestClient(app_nodb) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            state = app_nodb.state.registry.get(created["task_id"])
            assert state is not None
            assert wait_for(state, timeout=10.0)
            (runs_nodb / created["run_id"] / "task_metrics.json").unlink()

            diag_nodb = client.get(f"/api/runs/{created['run_id']}/diagnostics").json()
            base_nodb = client.get("/api/metrics/baseline").json()
            assert diag_nodb["group"] == asdict(UNKNOWN_BASELINE_GROUP)
            assert base_nodb["groups"][0]["group"] == asdict(UNKNOWN_BASELINE_GROUP)
    finally:
        dispose_all()


def test_r2_p2_03_huge_integers_in_sidecars_no_500(tmp_path: Path):
    """R2 P2-03: 旁路文件包含超出 float 范围的超大整数时，接口不 500 且按缺失值处理。"""
    runs_dir = tmp_path / "runs"
    rdir = _write_manifest(
        runs_dir,
        "run-huge-int",
        {
            "schema_version": 2,
            "run_id": "run-huge-int",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    huge_num = 10**400
    (rdir / "task_metrics.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "run-huge-int",
                "queue_ms": huge_num,
                "exec_ms": huge_num,
                "save_ms": 12.5,
                "startup_kind": "cold",
                "concurrency": huge_num,
            }
        ),
        encoding="utf-8",
    )
    (rdir / "model_calls.json").write_text(
        json.dumps(
            {
                "version": 1,
                "run_id": "run-huge-int",
                "calls": [
                    {
                        "stage": "parse_laydown",
                        "model": "qwen2.5-coder:7b",
                        "ok": True,
                        "elapsed_sec": huge_num,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # 超出 Python int->str 默认 4300 位限制的超大 JSON 数字字面量
    rdir_str_limit = _write_manifest(
        runs_dir,
        "run-huge-5000digits",
        {
            "schema_version": 2,
            "run_id": "run-huge-5000digits",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    (rdir_str_limit / "task_metrics.json").write_text(
        f'{{"schema_version": 1, "run_id": "run-huge-5000digits", "exec_ms": {"9" * 5000}}}',
        encoding="utf-8",
    )

    app = create_app(db_url="", runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            base = client.get("/api/metrics/baseline")
            assert base.status_code == 200
            ov = base.json()["overall"]
            assert ov["exec_ms"]["samples"] == 0
            assert ov["exec_ms"]["missing"] == 2
            assert ov["save_ms"]["samples"] == 1

            diag = client.get("/api/runs/run-huge-int/diagnostics")
            assert diag.status_code == 200
            body = diag.json()
            assert body["timing"]["queue_ms"] is None
            assert body["timing"]["exec_ms"] is None
            assert body["timing"]["save_ms"] == 12.5
            assert body["timing"]["concurrency"] is None
            assert body["model_calls"]["calls"][0]["elapsed_sec"] is None

            diag_5000 = client.get("/api/runs/run-huge-5000digits/diagnostics")
            assert diag_5000.status_code == 200
            assert diag_5000.json()["timing"]["exec_ms"] is None
    finally:
        dispose_all()


def test_r3_p1_01_batch_lookup_failure_marks_db_degraded_and_unknown_deliverable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R3 P1-01: 批量补查抛出 RecoveryUnavailable 时，显式降级并将未核实运行归入未知，不得输出 100% 可交付。"""
    from afsim_lg.ports.recovery import RecoveryUnavailable

    db_url = f"sqlite:///{(tmp_path / 'r3_p101.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    _write_manifest(
        runs_dir,
        "run-r3-unverified",
        {
            "schema_version": 2,
            "run_id": "run-r3-unverified",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    with session_scope(db_url) as session:
        save_task(
            session,
            "t-r3-unverified",
            stage="error",
            progress=100,
            message="执行失败",
            run_id="run-r3-unverified",
            worker_id=_dead_worker(),
        )

    store = SqlTaskRecoveryStore(db_url)
    monkeypatch.setattr(store, "list_tasks", lambda limit=50: [])

    def _boom_batch(_run_ids):
        raise RecoveryUnavailable("批量查询超时")

    monkeypatch.setattr(store, "find_tasks_by_run_ids", _boom_batch)
    try:
        report = collect_baseline_metrics(runs_dir, store=store, limit=200)
        assert report.db_available is False
        assert "批量查询超时" in report.db_message
        assert report.overall.deliverable.complete_reports == 1
        assert report.overall.deliverable.deliverable_true == 0
        assert report.overall.deliverable.deliverable_unknown == 1
        assert report.overall.deliverable.rate == 0.0
    finally:
        dispose_all()


def test_r3_p1_02_integrity_error_trigger_counts_as_failed_attempt_while_real_race_returns_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R3 P1-02: 触发器等非唯一键约束异常导致补录失败记入审计并返回 503；真实唯一键并发写入仍返回 409。"""
    from sqlalchemy import text
    import afsim_lg.db.recovery as rec_mod

    db_url = f"sqlite:///{(tmp_path / 'r3_p102.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    manifest_ok = {
        "schema_version": 2,
        "run_id": "run-r3-p102",
        "status": "passed",
        "deliverable": True,
        "mission": {"ok": True},
        "checks": [],
    }
    _write_manifest(runs_dir, "run-r3-p102", manifest_ok)
    _write_manifest(
        runs_dir,
        "run-r3-race",
        {
            **manifest_ok,
            "run_id": "run-r3-race",
        },
    )
    with session_scope(db_url) as session:
        save_task(
            session,
            "t-r3-p102",
            stage="done",
            progress=100,
            message="已交付，入库失败",
            run_id="run-r3-p102",
            worker_id=_dead_worker(),
            result_status="passed",
            deliverable=True,
            save_status="failed",
        )
        save_task(
            session,
            "t-r3-race",
            stage="done",
            progress=100,
            message="已交付，入库失败",
            run_id="run-r3-race",
            worker_id=_dead_worker(),
            result_status="passed",
            deliverable=True,
            save_status="failed",
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            engine = get_engine(db_url)
            assert engine is not None
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TRIGGER block_r3_insert BEFORE INSERT ON scenarios "
                        "WHEN NEW.run_id = 'run-r3-p102' "
                        "BEGIN SELECT RAISE(ABORT, 'trigger rejected insert'); END;"
                    )
                )

            fail_resp = client.post(
                "/api/tasks/t-r3-p102/recover", json={"action": "backfill_db"}
            )
            assert fail_resp.status_code == 503

            with engine.begin() as conn:
                conn.execute(text("DROP TRIGGER block_r3_insert"))

            ok_resp = client.post(
                "/api/tasks/t-r3-p102/recover", json={"action": "backfill_db"}
            )
            assert ok_resp.status_code == 200

            orig_insert = rec_mod.insert_scenario

            def _raced_insert(session, payload):
                if payload.get("run_id") == "run-r3-race":
                    with session_scope(db_url) as other:
                        orig_insert(other, payload)
                return orig_insert(session, payload)

            monkeypatch.setattr(rec_mod, "insert_scenario", _raced_insert)
            race_resp = client.post(
                "/api/tasks/t-r3-race/recover", json={"action": "backfill_db"}
            )
            assert race_resp.status_code == 409

            db_save = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert db_save["attempted"] == 4
            assert db_save["failed"] == 3
            assert db_save["saved"] == 1
            assert db_save["retried"] == 2
            assert db_save["failure_rate"] == 0.75
    finally:
        dispose_all()


def test_r3_p2_01_offline_restart_after_backfill_preserves_saved_status_and_rate(
    tmp_path: Path,
):
    """R3 P2-01: 首次失败后补录成功，断库重启后仍采信 save_attempts.json 中的成功状态，失败率保持 50%。"""
    db_url = f"sqlite:///{(tmp_path / 'r3_p201.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    rdir = _write_manifest(
        runs_dir,
        "run-r3-p201",
        {
            "schema_version": 2,
            "run_id": "run-r3-p201",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    (rdir / "task_metrics.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": "t-r3-p201",
                "run_id": "run-r3-p201",
                "execution_stage": "done",
                "save_status": "failed",
                "queue_ms": 5.0,
                "exec_ms": 40.0,
                "startup_kind": "cold",
            }
        ),
        encoding="utf-8",
    )
    with session_scope(db_url) as session:
        save_task(
            session,
            "t-r3-p201",
            stage="done",
            progress=100,
            message="已交付，入库失败",
            run_id="run-r3-p201",
            worker_id=_dead_worker(),
            result_status="passed",
            deliverable=True,
            save_status="failed",
        )

    app_online = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app_online) as client:
            assert (
                client.post(
                    "/api/tasks/t-r3-p201/recover", json={"action": "backfill_db"}
                ).status_code
                == 200
            )
            on_base = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert on_base["failure_rate"] == 0.5
            on_diag = client.get("/api/runs/run-r3-p201/diagnostics").json()
            assert on_diag["save_status"] == "saved"
            assert "已入库" in on_diag["summary_text"]
    finally:
        dispose_all()

    app_offline = create_app(db_url="", runs_dir=runs_dir)
    try:
        with TestClient(app_offline) as client:
            off_base = client.get("/api/metrics/baseline").json()["overall"]["db_save"]
            assert off_base["attempted"] == 2
            assert off_base["failed"] == 1
            assert off_base["saved"] == 1
            assert off_base["retried"] == 1
            assert off_base["failure_rate"] == 0.5

            off_diag = client.get("/api/runs/run-r3-p201/diagnostics").json()
            assert off_diag["save_status"] == "saved"
            assert "已入库" in off_diag["summary_text"]
    finally:
        dispose_all()


def test_r3_p2_02_stale_db_task_projection_after_final_persist_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R3 P2-02: 任务终态落库失败致 DB 停留在活跃阶段，但方案已入库且旁路/内存为 done，统计不得永久归零。"""
    db_url = f"sqlite:///{(tmp_path / 'r3_p202.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app1 = create_app(db_url=db_url, runs_dir=runs_dir)
    app1.state.registry._generation_service = GenerationService(deps=deps)
    orig_persist_task = app1.state.registry._persist_task

    def _drop_terminal_persist(state, **kwargs):
        if state.stage in {"done", "error"}:
            return
        orig_persist_task(state, **kwargs)

    monkeypatch.setattr(app1.state.registry, "_persist_task", _drop_terminal_persist)
    run_id = ""
    try:
        with TestClient(app1) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            run_id = created["run_id"]
            state = app1.state.registry.get(created["task_id"])
            assert state is not None
            assert wait_for(state, timeout=20.0)
            assert state.stage == "done"

            live_base = client.get("/api/metrics/baseline").json()["overall"]
            assert live_base["complete_report_rate"]["numerator"] == 1
            assert live_base["complete_report_rate"]["denominator"] == 1
            assert live_base["complete_report_rate"]["rate"] == 1.0
            live_diag = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert live_diag["execution_stage"] == "done"
    finally:
        dispose_all()

    app2 = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app2) as client:
            restart_base = client.get("/api/metrics/baseline").json()["overall"]
            assert restart_base["complete_report_rate"]["numerator"] == 1
            assert restart_base["complete_report_rate"]["denominator"] == 1
            assert restart_base["complete_report_rate"]["rate"] == 1.0
            restart_diag = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert restart_diag["execution_stage"] == "done"
    finally:
        dispose_all()


def test_r3_p2_03_cli_reads_unupgraded_legacy_db_without_losing_authoritative_conclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """R3 P2-03: 旧库尚未升级补列 exec_finished_at 时，CLI 仍只读兼容查询数据库权威结论。"""
    import sqlite3

    db_file = tmp_path / "legacy_unupgraded.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    runs_dir = tmp_path / "runs"
    _write_manifest(
        runs_dir,
        "run-leg-unupgraded",
        {
            "schema_version": 2,
            "run_id": "run-leg-unupgraded",
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )

    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(
            """
            CREATE TABLE scenarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id VARCHAR(64) NOT NULL UNIQUE,
                title VARCHAR(200) NOT NULL DEFAULT '',
                requirement_text TEXT NOT NULL DEFAULT '',
                chain VARCHAR(32) NOT NULL DEFAULT 'single',
                mode VARCHAR(32) NOT NULL DEFAULT 'laydown',
                status VARCHAR(32) NOT NULL DEFAULT 'running',
                duration_sec FLOAT NOT NULL DEFAULT 0.0,
                attempts INTEGER NOT NULL DEFAULT 0,
                mission_ok BOOLEAN NOT NULL DEFAULT 0,
                platform_count INTEGER NOT NULL DEFAULT 0,
                run_dir VARCHAR(512) NOT NULL DEFAULT '',
                laydown_json JSON,
                manifest_json JSON,
                is_favorite BOOLEAN NOT NULL DEFAULT 0,
                tags VARCHAR(255) NOT NULL DEFAULT '',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE scenario_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id VARCHAR(64) NOT NULL UNIQUE,
                run_id VARCHAR(64),
                parent_task_id VARCHAR(64),
                scenario_id INTEGER,
                stage VARCHAR(32) NOT NULL DEFAULT 'queued',
                progress INTEGER NOT NULL DEFAULT 0,
                message VARCHAR(512) NOT NULL DEFAULT '',
                error_message TEXT,
                worker_id VARCHAR(128),
                last_heartbeat_at DATETIME,
                request_json JSON,
                result_status VARCHAR(32),
                deliverable BOOLEAN,
                save_status VARCHAR(32),
                result_summary_json JSON,
                recovery_status VARCHAR(32),
                state_version INTEGER NOT NULL DEFAULT 1,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME NOT NULL,
                updated_at DATETIME
            );
            """
        )
        conn.execute(
            """
            INSERT INTO scenario_tasks (
                task_id, run_id, stage, progress, message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "t-leg-err",
                "run-leg-unupgraded",
                "error",
                100,
                "旧库异常",
                "2026-12-10 10:00:00",
                "2026-12-10 10:00:05",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setenv("AFSIM_DB_URL", db_url)
    settings = replace(get_settings(), project_root=tmp_path, runs_dir=runs_dir, db_url="")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    try:
        capsys.readouterr()
        assert cli.main(["diagnose", str(runs_dir / "run-leg-unupgraded")]) == 0
        before_diag = json.loads(capsys.readouterr().out)
        assert before_diag["execution_stage"] == "error"
        assert before_diag["recovery_classification"] == "inconsistent"
        assert before_diag["deliverable"] is not True

        assert cli.main(["metrics-baseline", "--runs-dir", str(runs_dir)]) == 0
        before_base = json.loads(capsys.readouterr().out)
        assert before_base["db_available"] is True
        assert before_base["overall"]["deliverable"]["deliverable_true"] == 0
        assert before_base["overall"]["deliverable"]["rate"] == 0.0

        init_schema(db_url)
        assert cli.main(["diagnose", str(runs_dir / "run-leg-unupgraded")]) == 0
        after_diag = json.loads(capsys.readouterr().out)
        assert after_diag["execution_stage"] == before_diag["execution_stage"]
        assert (
            after_diag["recovery_classification"]
            == before_diag["recovery_classification"]
        )
        assert cli.main(["metrics-baseline", "--runs-dir", str(runs_dir)]) == 0
        after_base = json.loads(capsys.readouterr().out)
        assert after_base["overall"]["deliverable"]["rate"] == 0.0
    finally:
        dispose_all()


def test_r4_p1_01_error_terminal_persist_failure_restart_forbids_deliverable_and_backfill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R4 P1-01: 报告发布后异常落库失败致 DB 留在活跃阶段时，重启前后均不得反转交付或允许补录。"""
    from afsim_lg.ports.recovery import RecoveryConflict

    db_url = f"sqlite:///{(tmp_path / 'r4_p101.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    app1 = create_app(db_url=db_url, runs_dir=runs_dir)
    app1.state.registry._generation_service = GenerationService(deps=deps)
    orig_persist_task = app1.state.registry._persist_task

    def _boom_after_manifest(_state):
        raise RuntimeError("simulated post-manifest error")

    def _drop_error_persist(state, **kwargs):
        if state.stage == "error":
            return
        orig_persist_task(state, **kwargs)

    monkeypatch.setattr(app1.state.registry, "_persist_scenario", _boom_after_manifest)
    monkeypatch.setattr(app1.state.registry, "_persist_task", _drop_error_persist)

    task_id = ""
    run_id = ""
    try:
        with TestClient(app1) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            task_id = created["task_id"]
            run_id = created["run_id"]
            state = app1.state.registry.get(task_id)
            assert state is not None
            assert wait_for(state, timeout=20.0)
            assert state.stage == "error"

            diag_before = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert diag_before["execution_stage"] == "error"
            assert diag_before["deliverable"] is None
            assert diag_before["recovery_classification"] == "inconsistent"

            base_before = client.get("/api/metrics/baseline").json()["overall"]
            assert base_before["deliverable"]["deliverable_true"] == 0
            assert base_before["deliverable"]["rate"] == 0.0

            rec_before = client.get(f"/api/tasks/{task_id}/recovery").json()
            assert rec_before["classification"] == "inconsistent"
            assert rec_before["available_actions"] == []

            backfill_before = client.post(
                f"/api/tasks/{task_id}/recover",
                json={"action": "backfill_db"},
            )
            assert backfill_before.status_code == 409
    finally:
        dispose_all()

    app2 = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app2) as client:
            diag_after = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert diag_after["execution_stage"] == "error"
            assert diag_after["deliverable"] is None
            assert diag_after["recovery_classification"] == "inconsistent"
            assert "error" in diag_after["recovery_diagnostic"]

            base_after = client.get("/api/metrics/baseline").json()["overall"]
            assert base_after["deliverable"]["deliverable_true"] == 0
            assert base_after["deliverable"]["rate"] == 0.0

            rec_after = client.get(f"/api/tasks/{task_id}/recovery").json()
            assert rec_after["classification"] == "inconsistent"
            assert rec_after["available_actions"] == []

            backfill_after = client.post(
                f"/api/tasks/{task_id}/recover",
                json={"action": "backfill_db"},
            )
            assert backfill_after.status_code == 409

        store = SqlTaskRecoveryStore(db_url)
        with pytest.raises(RecoveryConflict):
            store.import_run_and_update_task(
                task_id,
                rec_after["state_version"],
                runs_dir / run_id,
                mode="laydown",
                output_format=None,
                result_status="passed",
                deliverable=True,
                result_summary={},
                message="should fail",
            )
        assert store.find_scenario_by_run_id(run_id) is None
    finally:
        dispose_all()


def test_r4_p2_01_scenario_committed_before_task_complete_stays_active_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """R4 P2-01: 方案事务已提交但尚未 state.complete() 期间，Web 诊断与 CLI/Web 基线均按活跃任务处理。"""
    import threading

    from afsim_lg import cli
    from afsim_lg.config import get_settings
    from afsim_lg.web.task_runner import TaskState

    db_url = f"sqlite:///{(tmp_path / 'r4_p201.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    deps = _offline_deps(tmp_path)
    monkeypatch.setattr(gen_mod, "get_settings", deps.get_settings)

    entered_window = threading.Event()
    release_window = threading.Event()
    orig_complete = TaskState.complete

    def _gated_complete(self, report, outcome):
        entered_window.set()
        release_window.wait(timeout=20.0)
        return orig_complete(self, report, outcome)

    monkeypatch.setattr(TaskState, "complete", _gated_complete)

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    app.state.registry._generation_service = GenerationService(deps=deps)
    monkeypatch.setenv("AFSIM_DB_URL", db_url)
    settings = replace(get_settings(), project_root=tmp_path, runs_dir=runs_dir, db_url="")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/scenarios/generate",
                json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            ).json()
            task_id = created["task_id"]
            run_id = created["run_id"]
            state = app.state.registry.get(task_id)
            assert state is not None
            try:
                assert entered_window.wait(timeout=20.0)
                assert state.stage == "evaluating"
                assert state.finished is False

                web_base = client.get("/api/metrics/baseline").json()["overall"]
                assert web_base["complete_report_rate"]["denominator"] == 0
                assert web_base["deliverable"]["rate"] is None

                web_diag = client.get(f"/api/runs/{run_id}/diagnostics").json()
                assert web_diag["execution_stage"] == "evaluating"
                assert web_diag["deliverable"] is None
                assert "执行进行中" in web_diag["summary_text"]

                rec = client.get(f"/api/tasks/{task_id}/recovery").json()
                assert rec["classification"] == "healthy"
                assert "当前服务实例执行中" in rec["diagnostic"]

                capsys.readouterr()
                assert cli.main(["metrics-baseline", "--runs-dir", str(runs_dir)]) == 0
                cli_base = json.loads(capsys.readouterr().out)["overall"]
                assert cli_base["complete_report_rate"]["denominator"] == 0
                assert cli_base["deliverable"]["rate"] is None
            finally:
                release_window.set()

            assert wait_for(state, timeout=20.0)
            assert state.stage == "done"
    finally:
        release_window.set()
        dispose_all()


def test_r5_p1_01_error_sidecar_never_bypasses_unknown_or_alive_worker_liveness(
    tmp_path: Path,
):
    """R5 P1-01: 活跃任务执行者存活状态未知时，合法或畸形 error 旁路均不得绕过保护允许重跑或标记中断。"""
    db_url = f"sqlite:///{(tmp_path / 'r5_p101.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    init_schema(db_url)

    cases = [
        ("t-r5-none", "run-r5-none", None),
        (
            "t-r5-err-valid",
            "run-r5-err-valid",
            {
                "schema_version": 1,
                "task_id": "t-r5-err-valid",
                "run_id": "run-r5-err-valid",
                "execution_stage": "error",
            },
        ),
        (
            "t-r5-err-badtid",
            "run-r5-err-badtid",
            {
                "schema_version": 1,
                "task_id": 12345,
                "run_id": "run-r5-err-badtid",
                "execution_stage": "error",
            },
        ),
    ]
    with session_scope(db_url) as session:
        for tid, rid, sidecar_payload in cases:
            rdir = runs_dir / rid
            rdir.mkdir(parents=True, exist_ok=True)
            if sidecar_payload is not None:
                (rdir / "task_metrics.json").write_text(
                    json.dumps(sidecar_payload), encoding="utf-8"
                )
            save_task(
                session,
                tid,
                stage="simulating",
                progress=60,
                message="remote running",
                run_id=rid,
                worker_id="remote-host:98765:tok",
                request_json={"requirement": "红方两架战斗机巡逻", "mode": "laydown"},
            )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid, _rid, _sidecar in cases:
                rec = client.get(f"/api/tasks/{tid}/recovery")
                assert rec.status_code == 200
                body = rec.json()
                assert body["worker_liveness"] == "unknown"
                assert body["classification"] == "pending_verification"
                assert body["available_actions"] == []

                for action in ("rerun", "mark_interrupted"):
                    resp = client.post(
                        f"/api/tasks/{tid}/recover", json={"action": action}
                    )
                    assert resp.status_code == 409

            listed = client.get("/api/tasks/recovery?limit=50").json()
            assert listed["total"] == len(cases)
    finally:
        dispose_all()


def test_r5_p2_01_unified_sidecar_validation_across_metrics_recovery_and_backfill(
    tmp_path: Path,
):
    """R5 P2-01: 缺 schema_version 或 task_id 类型/空串非法时，指标诊断与恢复服务统一拒绝该旁路文件。"""
    from afsim_lg.application.metrics import read_task_metrics
    from afsim_lg.ports.metrics import read_sidecar_execution_stage

    db_url = f"sqlite:///{(tmp_path / 'r5_p201.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    cases = [
        (
            "t-r5-no-ver",
            "run-r5-no-ver",
            {
                "task_id": "t-r5-no-ver",
                "run_id": "run-r5-no-ver",
                "execution_stage": "error",
            },
        ),
        (
            "t-r5-int-tid",
            "run-r5-int-tid",
            {
                "schema_version": 1,
                "task_id": 999,
                "run_id": "run-r5-int-tid",
                "execution_stage": "error",
            },
        ),
        (
            "t-r5-empty-tid",
            "run-r5-empty-tid",
            {
                "schema_version": 1,
                "task_id": "",
                "run_id": "run-r5-empty-tid",
                "execution_stage": "error",
            },
        ),
    ]
    with session_scope(db_url) as session:
        for tid, rid, sidecar_payload in cases:
            rdir = _write_manifest(
                runs_dir,
                rid,
                {
                    "schema_version": 2,
                    "run_id": rid,
                    "status": "passed",
                    "deliverable": True,
                    "mission": {"ok": True},
                    "checks": [],
                },
            )
            (rdir / "task_metrics.json").write_text(
                json.dumps(sidecar_payload), encoding="utf-8"
            )
            assert (
                read_task_metrics(
                    rdir, expected_run_id=rid, expected_task_ids={tid}
                )
                is None
            )
            assert (
                read_sidecar_execution_stage(
                    rdir, expected_run_id=rid, expected_task_ids={tid}
                )
                is None
            )
            save_task(
                session,
                tid,
                stage="parsing",
                progress=15,
                message="parsed",
                run_id=rid,
                worker_id=_dead_worker(),
            )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            for tid, rid, _payload in cases:
                diag_before = client.get(f"/api/runs/{rid}/diagnostics").json()
                assert diag_before["execution_stage"] != "error"
                assert diag_before["recovery_classification"] == "missing_db_record"

                rec_before = client.get(f"/api/tasks/{tid}/recovery").json()
                assert rec_before["classification"] == "missing_db_record"
                assert "backfill_db" in rec_before["available_actions"]

                backfill = client.post(
                    f"/api/tasks/{tid}/recover", json={"action": "backfill_db"}
                )
                assert backfill.status_code == 200

                rec_after = client.get(f"/api/tasks/{tid}/recovery").json()
                assert rec_after["classification"] == "healthy"

                diag_after = client.get(f"/api/runs/{rid}/diagnostics").json()
                assert diag_after["execution_stage"] == "done"
                assert diag_after["deliverable"] is True
                assert diag_after["recovery_classification"] == "healthy"

            base = client.get("/api/metrics/baseline").json()["overall"]
            assert base["deliverable"]["deliverable_true"] == len(cases)
            assert base["deliverable"]["rate"] == 1.0
    finally:
        dispose_all()


def test_r6_p2_01_duplicate_run_tasks_scope_sidecar_and_attempts_to_latest_task(
    tmp_path: Path,
):
    """R6 P2-01: 同一 run_id 存在新旧两条任务时，旁路与补录审计仅按最新任务归属采信，且保留重复运行冲突计数。"""
    from datetime import timedelta

    db_url = f"sqlite:///{(tmp_path / 'r6_p201.db').as_posix()}"
    runs_dir = tmp_path / "runs"
    init_schema(db_url)

    run_id = "run-dup-scope"
    rdir = _write_manifest(
        runs_dir,
        run_id,
        {
            "schema_version": 2,
            "run_id": run_id,
            "status": "passed",
            "deliverable": True,
            "mission": {"ok": True},
            "checks": [],
        },
    )
    (rdir / "task_metrics.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "task_id": "t-dup-old",
                "run_id": run_id,
                "execution_stage": "error",
                "exec_ms": 9000.0,
                "queue_ms": 100.0,
            }
        ),
        encoding="utf-8",
    )
    (rdir / "save_attempts.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": run_id,
                "attempts": [
                    {
                        "attempt_id": "bf-old-1",
                        "task_id": "t-dup-old",
                        "kind": "backfill",
                        "ok": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    t_old = now - timedelta(minutes=5)
    t_new = now
    with session_scope(db_url) as session:
        session.add(
            ScenarioTask(
                task_id="t-dup-old",
                run_id=run_id,
                stage="error",
                progress=50,
                message="old failed",
                error_message="old boom",
                worker_id=_dead_worker(),
                state_version=1,
                created_at=t_old,
                updated_at=t_old,
            )
        )
        session.add(
            ScenarioTask(
                task_id="t-dup-new",
                run_id=run_id,
                stage="done",
                progress=100,
                message="done",
                result_status="passed",
                deliverable=True,
                save_status="saved",
                worker_id=_dead_worker(),
                state_version=1,
                started_at=None,
                finished_at=None,
                created_at=t_new,
                updated_at=t_new,
            )
        )

    app = create_app(db_url=db_url, runs_dir=runs_dir)
    try:
        with TestClient(app) as client:
            base = client.get("/api/metrics/baseline").json()["overall"]
            assert base["deliverable"]["deliverable_true"] == 1
            assert base["deliverable"]["rate"] == 1.0
            assert base["exec_ms"]["samples"] == 0
            assert base["exec_ms"]["display"] == "无数据"
            assert base["db_save"]["retried"] == 0
            assert base["duplicate_conflicts"]["conflict_count"] == 1

            diag = client.get(f"/api/runs/{run_id}/diagnostics").json()
            assert diag["execution_stage"] == "done"
            assert diag["deliverable"] is True
            assert diag["timing"]["exec_ms"] is None
    finally:
        dispose_all()
