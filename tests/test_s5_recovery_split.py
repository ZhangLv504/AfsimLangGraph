"""S5-4 `application/recovery.py` 渐进拆分与兼容缝隙回归测试。"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import afsim_lg.application.recovery as recovery_mod
from afsim_lg.application import recovery_classify, recovery_inspect
from afsim_lg.ports.recovery import (
    LinkedScenarioSummary,
    PersistedTaskRecord,
    RunArtifactReport,
)

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _record(**overrides) -> PersistedTaskRecord:
    base = {
        "task_id": "t-1",
        "run_id": "run-1",
        "parent_task_id": None,
        "scenario_id": None,
        "stage": "done",
        "progress": 100,
        "message": "任务完成",
        "error_message": None,
        "worker_id": "host:1:tok",
        "last_heartbeat_at": NOW,
        "request_payload": {"requirement": "红方两架战斗机巡逻"},
        "result_status": "passed",
        "deliverable": True,
        "save_status": "saved",
        "result_summary": None,
        "recovery_status": None,
        "state_version": 1,
        "started_at": NOW,
        "finished_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
        "exec_finished_at": NOW,
    }
    base.update(overrides)
    return PersistedTaskRecord(**base)


def _artifact(**overrides) -> RunArtifactReport:
    base = {
        "run_id": "run-1",
        "run_dir": Path("runs") / "run-1",
        "manifest_state": "valid",
        "manifest_version": 2,
        "manifest_error": "",
        "result_status": "passed",
        "deliverable": True,
        "fail_reason": "",
        "error_code": None,
        "behavior_layer": "none",
        "has_temp_files": False,
        "temp_files": (),
    }
    base.update(overrides)
    return RunArtifactReport(**base)


def _scenario(**overrides) -> LinkedScenarioSummary:
    base = {
        "scenario_id": 3,
        "run_id": "run-1",
        "status": "passed",
        "deliverable": True,
        "run_dir": str(Path("runs") / "run-1"),
    }
    base.update(overrides)
    return LinkedScenarioSummary(**base)


def _write_manifest_run(
    runs_dir: Path, run_id: str = "run-1", payload: dict | None = None
) -> Path:
    run_dir = runs_dir / run_id
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    (run_dir / "main.txt").write_text("platform p WSF_PLATFORM\nend_platform\n", encoding="utf-8")
    (run_dir / "output" / "events.evt").write_text("evt\n", encoding="utf-8")
    manifest = payload or {
        "schema_version": 2,
        "run_id": run_id,
        "status": "passed",
        "deliverable": True,
        "mission": {"ok": True},
        "checks": [{"name": "c1", "ok": True}],
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return run_dir


def test_split_modules_import_without_build_web_db_viz_or_recovery():
    """阻断 build/web/db/viz 后两子模块可独立导入且不反向加载 recovery。"""
    code = (
        "import sys\n"
        "for name in ('afsim_lg.laydown.build', 'afsim_lg.web', 'afsim_lg.db', 'afsim_lg.viz'):\n"
        "    sys.modules[name] = None\n"
        "import afsim_lg.application.recovery_inspect as i\n"
        "import afsim_lg.application.recovery_classify as c\n"
        "assert 'afsim_lg.application.recovery' not in sys.modules\n"
        "for mod in (i, c):\n"
        "    missing = [n for n in getattr(mod, '__all__', []) if not hasattr(mod, n)]\n"
        "    assert not missing, (mod.__name__, missing)\n"
        "assert hasattr(i, 'inspect_run_artifact') and hasattr(i, '_is_safe_run_id')\n"
        "assert hasattr(c, 'classify_task_recovery') and hasattr(c, '_IMPORT_FAILURE_STATES')\n"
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


def test_recovery_preserves_legacy_export_surface_and_acyclic_imports():
    """recovery 保留既有 __all__ 与私有符号，模块间严格单向无环且无禁用依赖。"""
    expected_symbols = (
        "__all__",
        "LivenessProbe",
        "RerunSubmitter",
        "TaskUpdateListener",
        "_VALID_ACTIONS",
        "_IMPORT_FAILURE_STATES",
        "_INFLIGHT_RERUNS_LOCK",
        "_INFLIGHT_RERUNS",
        "_register_inflight_rerun",
        "_finish_inflight_rerun",
        "_get_inflight_event",
        "_SAFE_TEMP_NAMES",
        "_is_safe_run_id",
        "_scan_temp_files",
        "_conclusion_conflicts",
        "_deliver_message",
        "_artifact_summary",
        "inspect_run_artifact",
        "classify_task_recovery",
        "is_local_pid_alive",
        "parse_worker_id",
        "TaskRecoveryService",
        "manifest_schema_version",
        "manifest_integrity_problems",
        "read_sidecar_execution_stage",
        "json",
        "RecoveryDiagnosis",
        "RunArtifactReport",
        "TaskRecoveryStore",
    )
    missing = [name for name in expected_symbols if not hasattr(recovery_mod, name)]
    assert not missing, f"missing exports: {missing}"
    assert recovery_mod.__all__ == [
        "LivenessProbe",
        "RerunSubmitter",
        "TaskRecoveryService",
        "TaskUpdateListener",
        "classify_task_recovery",
        "inspect_run_artifact",
        "is_local_pid_alive",
        "parse_worker_id",
    ]
    assert [n for n in recovery_mod.__all__ if not hasattr(recovery_mod, n)] == []
    for mod in (recovery_inspect, recovery_classify):
        assert [n for n in mod.__all__ if not hasattr(mod, n)] == []

    # 纯函数/类对象身份共享，且重跑去重状态表只存在于 recovery 模块
    assert recovery_mod._is_safe_run_id is recovery_inspect._is_safe_run_id
    assert recovery_mod._scan_temp_files is recovery_inspect._scan_temp_files
    assert recovery_mod._conclusion_conflicts is recovery_inspect._conclusion_conflicts
    assert recovery_mod.is_local_pid_alive is recovery_inspect.is_local_pid_alive
    assert recovery_mod.parse_worker_id is recovery_inspect.parse_worker_id
    assert recovery_mod._IMPORT_FAILURE_STATES is recovery_classify._IMPORT_FAILURE_STATES
    assert recovery_mod._deliver_message is recovery_classify._deliver_message
    assert recovery_mod._artifact_summary is recovery_classify._artifact_summary
    for mod in (recovery_inspect, recovery_classify):
        assert not hasattr(mod, "_INFLIGHT_RERUNS")
        assert not hasattr(mod, "_INFLIGHT_RERUNS_LOCK")

    def _imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name)
        return found

    forbidden_prefixes = (
        "afsim_lg.web",
        "afsim_lg.db",
        "afsim_lg.viz",
        "afsim_lg.laydown.build",
        "afsim_lg.llm",
    )
    for path in (
        Path(recovery_inspect.__file__),
        Path(recovery_classify.__file__),
        Path(recovery_mod.__file__),
    ):
        for module_name in _imports(path):
            assert not any(
                module_name == prefix or module_name.startswith(prefix + ".")
                for prefix in forbidden_prefixes
            ), (path.name, module_name)

    def _recovery_split_imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if node.module == "afsim_lg.application" and alias.name.startswith(
                        "recovery"
                    ):
                        found.add(f"{node.module}.{alias.name}")
                    elif node.module.startswith("afsim_lg.application.recovery"):
                        found.add(node.module)
        return found

    assert _recovery_split_imports(Path(recovery_inspect.__file__)) == set()
    assert _recovery_split_imports(Path(recovery_classify.__file__)) == {
        "afsim_lg.application.recovery_inspect"
    }
    assert _recovery_split_imports(Path(recovery_mod.__file__)) == {
        "afsim_lg.application.recovery_classify",
        "afsim_lg.application.recovery_inspect",
    }


def test_recovery_inspect_direct_call_without_recovery(tmp_path: Path):
    """产物与执行者探测子模块无参直调：安全校验、扫描、产物检查、解析与存活探测。"""
    assert recovery_inspect._is_safe_run_id("laydown-1") is True
    for bad in (None, "", "..", "a/b", "a\\b", " a ", "a..b"):
        assert recovery_inspect._is_safe_run_id(bad) is False

    runs_dir = tmp_path / "runs"
    run_id = "laydown-20261216-120000-abcd"
    _write_manifest_run(runs_dir, run_id)

    files = recovery_inspect._scan_temp_files(runs_dir / run_id)
    assert "main.txt" in files and "output/events.evt" in files
    assert "manifest.json" not in files

    report = recovery_inspect.inspect_run_artifact(runs_dir, run_id)
    assert report.manifest_state == "valid"
    assert report.manifest_version == 2
    assert report.result_status == "passed" and report.deliverable is True
    assert report.has_temp_files is True
    assert "main.txt" in report.temp_files

    assert recovery_inspect.inspect_run_artifact(runs_dir, None).manifest_state == "missing"
    assert recovery_inspect.inspect_run_artifact(runs_dir, "../x").manifest_state == "invalid_path"

    # 坏 JSON 与版本不兼容
    bad_dir = _write_manifest_run(tmp_path / "bad", "run-bad")
    (bad_dir / "manifest.json").write_text("{not-json", encoding="utf-8")
    bad = recovery_inspect.inspect_run_artifact(tmp_path / "bad", "run-bad")
    assert bad.manifest_state == "unreadable"

    old_dir = _write_manifest_run(
        tmp_path / "old", "run-old", {"schema_version": 99, "status": "passed"}
    )
    old = recovery_inspect.inspect_run_artifact(tmp_path / "old", "run-old")
    assert old.manifest_state == "unsupported_version"
    assert "schema_version" in old.manifest_error

    # manifest 与目录名不一致、完整性不足
    wrong_dir = _write_manifest_run(
        tmp_path / "wrong",
        "run-dir",
        {"schema_version": 2, "run_id": "other", "status": "passed", "deliverable": True},
    )
    wrong = recovery_inspect.inspect_run_artifact(tmp_path / "wrong", "run-dir")
    assert wrong.manifest_state == "run_id_mismatch"

    incomplete_dir = _write_manifest_run(
        tmp_path / "inc",
        "run-inc",
        {"schema_version": 2, "run_id": "run-inc", "status": "unknown", "deliverable": True},
    )
    incomplete = recovery_inspect.inspect_run_artifact(tmp_path / "inc", "run-inc")
    assert incomplete.manifest_state == "incomplete"

    assert recovery_inspect.parse_worker_id("host:123:tok") == ("host", 123, "tok")
    assert recovery_inspect.parse_worker_id("host:a:tok") is None
    assert recovery_inspect.parse_worker_id("host:0:tok") is None
    assert recovery_inspect.parse_worker_id("") is None
    assert recovery_inspect.is_local_pid_alive(0) is False
    assert recovery_inspect.is_local_pid_alive(os.getpid()) is True

    conflicts = recovery_inspect._conclusion_conflicts(
        _record(scenario_id=9, result_status="passed", deliverable=True),
        _artifact(result_status="failed", deliverable=False),
        _scenario(scenario_id=8, status="failed", deliverable=False),
    )
    assert conflicts and any("结果状态" in item for item in conflicts)
    assert any("方案 #9" in item for item in conflicts)
    assert not recovery_inspect._conclusion_conflicts(
        _record(scenario_id=8), _artifact(), _scenario(scenario_id=8)
    )

    # json 极简替身（无 JSONDecodeError）抛 ValueError 时须容错为 unreadable
    stub = SimpleNamespace(
        loads=lambda _text: (_ for _ in ()).throw(ValueError("stub decode fail")),
        dumps=json.dumps,
    )
    stub_report = recovery_inspect.inspect_run_artifact(
        runs_dir, run_id, json_mod=stub
    )
    assert stub_report.manifest_state == "unreadable"
    assert "ValueError" in stub_report.manifest_error


def test_recovery_classify_direct_call_without_recovery():
    """恢复分类子模块无参直调：健康/补录/投影/中断/导入失败/冲突/待确认等决策。"""
    healthy = recovery_classify.classify_task_recovery(
        _record(scenario_id=3), _artifact(), _scenario(), "dead"
    )
    assert healthy.classification == "healthy"
    assert healthy.available_actions == () and healthy.can_rerun is False

    backfill = recovery_classify.classify_task_recovery(
        _record(stage="done"), _artifact(), None, "dead"
    )
    assert backfill.classification == "missing_db_record"
    assert backfill.available_actions == ("backfill_db",)

    reconcile = recovery_classify.classify_task_recovery(
        _record(stage="simulating", progress=62, scenario_id=3),
        _artifact(),
        _scenario(),
        "dead",
    )
    assert reconcile.classification == "projection_stale"
    assert reconcile.available_actions == ("reconcile_projection",)

    interrupted = recovery_classify.classify_task_recovery(
        _record(stage="simulating", progress=62, recovery_status=None, result_status=None, deliverable=None, save_status=None),
        _artifact(
            manifest_state="missing",
            manifest_version=None,
            result_status=None,
            deliverable=None,
            has_temp_files=True,
            temp_files=("main.txt",),
        ),
        None,
        "dead",
    )
    assert interrupted.classification == "interrupted"
    assert interrupted.available_actions == ("mark_interrupted", "rerun")
    assert interrupted.can_rerun is True
    assert "保留目录内中间产物" in interrupted.diagnostic

    import_failed = recovery_classify.classify_task_recovery(
        _record(stage="done", result_status=None, deliverable=None, save_status=None),
        _artifact(
            manifest_state="unreadable",
            manifest_version=None,
            manifest_error="坏报告",
            result_status=None,
            deliverable=None,
        ),
        None,
        "dead",
    )
    assert import_failed.classification == "import_failed"
    assert import_failed.available_actions == ("mark_import_failed", "rerun")

    inconsistent = recovery_classify.classify_task_recovery(
        _record(scenario_id=3), _artifact(), _scenario(status="failed", deliverable=False), "dead"
    )
    assert inconsistent.classification == "inconsistent"
    assert inconsistent.available_actions == ()

    pending = recovery_classify.classify_task_recovery(
        _record(stage="queued", progress=0, result_status=None, deliverable=None, save_status=None),
        _artifact(manifest_state="missing", manifest_version=None, result_status=None, deliverable=None),
        None,
        "alive",
    )
    assert pending.classification == "pending_verification"
    assert pending.available_actions == ()

    inflight = recovery_classify.classify_task_recovery(
        _record(scenario_id=3), _artifact(), _scenario(), "dead", rerun_in_progress=True
    )
    assert inflight.classification == "pending_verification"

    assert recovery_classify._deliver_message(_artifact(result_status="degraded")) == "已降级交付"
    assert recovery_classify._deliver_message(
        _artifact(result_status="unsupported", deliverable=False)
    ) == "请求超出支持范围，未交付"
    assert recovery_classify._deliver_message(_artifact(result_status=None, deliverable=None)) == "任务完成，交付结果未知"
    assert recovery_classify._artifact_summary(_artifact()) == {
        "status": "passed",
        "deliverable": True,
        "fail_reason": "",
        "error_code": None,
        "behavior_layer": "none",
    }


def test_recovery_inspect_wrapper_seams_for_json_and_manifest_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """recovery.inspect_run_artifact 透传 json/manifest_* 与扫描/安全校验缝隙。"""
    runs_dir = tmp_path / "runs"
    run_id = "run-seam"
    run_dir = _write_manifest_run(runs_dir, run_id)

    # json 极简替身：无 JSONDecodeError，loads 抛 ValueError 不得抛 AttributeError
    stub = SimpleNamespace(
        loads=lambda _text: (_ for _ in ()).throw(ValueError("seam decode fail")),
        dumps=json.dumps,
    )
    monkeypatch.setattr(recovery_mod, "json", stub)
    report = recovery_mod.inspect_run_artifact(runs_dir, run_id)
    assert report.manifest_state == "unreadable"
    assert "ValueError" in report.manifest_error
    monkeypatch.undo()

    # schema_version / integrity_problems 替换生效
    monkeypatch.setattr(
        recovery_mod,
        "manifest_schema_version",
        lambda _data: (_ for _ in ()).throw(ValueError("seam unsupported version")),
    )
    unsupported = recovery_mod.inspect_run_artifact(runs_dir, run_id)
    assert unsupported.manifest_state == "unsupported_version"
    assert "seam unsupported version" in unsupported.manifest_error
    monkeypatch.undo()

    monkeypatch.setattr(
        recovery_mod,
        "manifest_integrity_problems",
        lambda _data, _version: ["seam problem"],
    )
    incomplete = recovery_mod.inspect_run_artifact(runs_dir, run_id)
    assert incomplete.manifest_state == "incomplete"
    assert "seam problem" in incomplete.manifest_error
    monkeypatch.undo()

    # 安全校验与临时文件扫描替换生效
    monkeypatch.setattr(recovery_mod, "_is_safe_run_id", lambda _rid: False)
    assert recovery_mod.inspect_run_artifact(runs_dir, run_id).manifest_state == "invalid_path"
    monkeypatch.undo()

    monkeypatch.setattr(
        recovery_mod, "_scan_temp_files", lambda _path: ("injected.tmp",)
    )
    injected = recovery_mod.inspect_run_artifact(runs_dir, run_id)
    assert injected.temp_files == ("injected.tmp",) and injected.has_temp_files is True


def test_recovery_artifact_class_and_classify_wrapper_seams(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """recovery.classify_task_recovery 透传冲突核对/导入失败集合/分类类缝隙。"""
    runs_dir = tmp_path / "runs"
    run_id = "run-conflict"
    _write_manifest_run(runs_dir, run_id)

    # _conclusion_conflicts 替换生效
    monkeypatch.setattr(
        recovery_mod,
        "_conclusion_conflicts",
        lambda *a, **kw: ["seam conflict"],
    )
    diag = recovery_mod.classify_task_recovery(
        _record(stage="done", scenario_id=3), _artifact(), _scenario(), "dead"
    )
    assert diag.classification == "inconsistent"
    assert "seam conflict" in diag.diagnostic

    # _IMPORT_FAILURE_STATES 替换生效
    monkeypatch.undo()
    monkeypatch.setattr(
        recovery_mod, "_IMPORT_FAILURE_STATES", frozenset({"unreadable"})
    )
    diag_import = recovery_mod.classify_task_recovery(
        _record(stage="done", result_status=None, deliverable=None, save_status=None),
        _artifact(manifest_state="unreadable", manifest_version=None, manifest_error="bad", result_status=None, deliverable=None),
        None,
        "dead",
    )
    assert diag_import.classification == "import_failed"

    # RecoveryDiagnosis 类构造缝隙生效
    monkeypatch.undo()
    captured: dict = {}

    def _fake_diag(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(classification=kwargs["classification"])

    monkeypatch.setattr(recovery_mod, "RecoveryDiagnosis", _fake_diag)
    patched_diag = recovery_mod.classify_task_recovery(
        _record(scenario_id=3), _artifact(), _scenario(), "dead"
    )
    assert patched_diag.classification == "healthy"
    assert captured["task_id"] == "t-1" and captured["rerun_task_id"] is None

    # RunArtifactReport 类构造缝隙生效（经由 inspect wrapper 透传）
    monkeypatch.undo()
    seen: list[dict] = []

    def _fake_artifact(**kwargs):
        seen.append(kwargs)
        return "PATCHED_ARTIFACT"

    monkeypatch.setattr(recovery_mod, "RunArtifactReport", _fake_artifact)
    assert recovery_mod.inspect_run_artifact(runs_dir, "missing-run") == "PATCHED_ARTIFACT"
    assert seen and seen[0]["manifest_state"] == "missing"


def test_recovery_service_monkeypatch_hooks_on_recovery(monkeypatch: pytest.MonkeyPatch):
    """TaskRecoveryService 诊断路径使用 recovery 模块上的 inspect/classify/sidecar 钩子。"""
    runs_dir = Path("runs")
    record = _record(scenario_id=3)
    scenario = _scenario()
    store = SimpleNamespace(
        get_task=lambda _tid: record,
        find_scenario_by_run_id=lambda _rid: scenario,
        find_scenario_by_id=lambda _sid: scenario,
    )
    calls: dict = {}

    def _fake_inspect(runs_dir_arg, run_id_arg):
        calls["inspect"] = (Path(runs_dir_arg), run_id_arg)
        return _artifact()

    monkeypatch.setattr(recovery_mod, "inspect_run_artifact", _fake_inspect)
    monkeypatch.setattr(
        recovery_mod,
        "read_sidecar_execution_stage",
        lambda run_dir, **kw: (
            calls.update(sidecar={"run_dir": Path(run_dir), **kw}) or "evaluating"
        ),
    )

    def _fake_classify(rec, artifact, scen, liveness, **kw):
        calls["classify"] = {
            "record": rec.task_id,
            "artifact_state": artifact.manifest_state,
            "scenario_id": scen.scenario_id if scen else None,
            "liveness": liveness,
            **kw,
        }
        return "PATCHED_DIAG"

    monkeypatch.setattr(recovery_mod, "classify_task_recovery", _fake_classify)
    svc = recovery_mod.TaskRecoveryService(
        store=store,
        runs_dir=runs_dir,
        liveness_probe=lambda _wid, _hb: ("dead", False),
    )
    assert svc.diagnose_task("t-1") == "PATCHED_DIAG"
    assert calls["inspect"] == (runs_dir, "run-1")
    assert calls["sidecar"]["run_dir"] == runs_dir / "run-1"
    assert calls["sidecar"]["expected_run_id"] == "run-1"
    assert calls["sidecar"]["expected_task_ids"] == {"t-1"}
    assert calls["classify"]["record"] == "t-1"
    assert calls["classify"]["artifact_state"] == "valid"
    assert calls["classify"]["scenario_id"] == 3
    assert calls["classify"]["sidecar_stage"] == "evaluating"
    assert calls["classify"]["rerun_confirmed"] is False


def test_inflight_rerun_state_single_copy_primitives():
    """进程内重跑去重原语仍只有 recovery 模块一份状态表，注册/查询/结束语义不变。"""
    task_id = "inflight-task"
    child_id = "inflight-child"
    event = recovery_mod._register_inflight_rerun(task_id, child_id)
    try:
        assert recovery_mod._get_inflight_event(task_id, child_id) is event
        assert recovery_mod._INFLIGHT_RERUNS[(task_id, child_id)] is event
    finally:
        recovery_mod._finish_inflight_rerun(task_id, child_id, event)
    assert event.is_set()
    assert recovery_mod._get_inflight_event(task_id, child_id) is None
    assert (task_id, child_id) not in recovery_mod._INFLIGHT_RERUNS
