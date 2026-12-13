"""M4.3 本地指标基线与用户可见诊断测试。"""

from __future__ import annotations

import json
import os
import socket
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient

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
from afsim_lg.db import dispose_all, init_schema, save_task, session_scope
from afsim_lg.db.recovery import SqlTaskRecoveryStore
from afsim_lg.ports.metrics import MEASUREMENT_NOTICE, NO_DATA_LABEL, compute_latency_stats
from afsim_lg.web.app import create_app
from afsim_lg.web.task_runner import wait_for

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
