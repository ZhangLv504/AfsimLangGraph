"""S5-2 `metrics.py` 渐进拆分与兼容缝隙回归测试。"""

from __future__ import annotations

import ast
import json
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import afsim_lg.application.metrics as metrics_mod
from afsim_lg.application import metrics_collect, metrics_diagnostics, metrics_stats
from afsim_lg.ports.metrics import (
    NO_DATA_LABEL,
    UNKNOWN_BASELINE_GROUP,
    compute_latency_stats,
    compute_ratio,
)
from afsim_lg.ports.recovery import PersistedTaskRecord

ROOT = Path(__file__).resolve().parents[1]


def _manifest(run_id: str, **overrides) -> dict:
    payload = {
        "schema_version": 2,
        "run_id": run_id,
        "status": "passed",
        "deliverable": True,
        "mission": {"ok": True},
        "checks": [
            {"name": "c1", "ok": True},
            {
                "name": "c2",
                "ok": False,
                "severity": "warning",
                "code": "W1",
                "path": "p",
                "message": "warn",
            },
        ],
        "issues": [
            {"code": "W1", "path": "p", "severity": "warning", "message": "warn"}
        ],
    }
    payload.update(overrides)
    return payload


def _write_run(
    runs_dir: Path,
    run_id: str,
    payload: dict | None = None,
    *,
    model_calls: dict | None = None,
    model_calls_name: str = "model_calls.json",
) -> Path:
    rdir = runs_dir / run_id
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "manifest.json").write_text(
        json.dumps(payload if payload is not None else _manifest(run_id), ensure_ascii=False),
        encoding="utf-8",
    )
    if model_calls is not None:
        (rdir / model_calls_name).write_text(
            json.dumps(model_calls, ensure_ascii=False), encoding="utf-8"
        )
    return rdir


def _record(
    *,
    task_id: str = "t1",
    run_id: str | None = "run-1",
    stage: str = "done",
    result_status: str | None = "passed",
    deliverable: bool | None = True,
    save_status: str | None = "saved",
    created_at: datetime | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    exec_finished_at: datetime | None = None,
    result_summary: dict | None = None,
) -> PersistedTaskRecord:
    now = created_at or datetime(2026, 1, 1, tzinfo=timezone.utc)
    return PersistedTaskRecord(
        task_id=task_id,
        run_id=run_id,
        parent_task_id=None,
        scenario_id=None,
        stage=stage,
        progress=0,
        message="",
        error_message=None,
        worker_id="host:1:token",
        last_heartbeat_at=now,
        request_payload=None,
        result_status=result_status,
        deliverable=deliverable,
        save_status=save_status,
        result_summary=result_summary,
        recovery_status=None,
        state_version=1,
        started_at=started_at,
        finished_at=finished_at,
        created_at=now,
        updated_at=now,
        exec_finished_at=exec_finished_at,
    )


def test_split_modules_import_without_build_web_db():
    """阻断 build/web/db/viz 后 4 个 metrics 模块均可独立导入，且 __all__ 无死项。"""
    code = (
        "import sys\n"
        "for name in ('afsim_lg.laydown.build', 'afsim_lg.web', 'afsim_lg.db', 'afsim_lg.viz'):\n"
        "    sys.modules[name] = None\n"
        "import afsim_lg.application.metrics_stats as s\n"
        "import afsim_lg.application.metrics_collect as c\n"
        "import afsim_lg.application.metrics_diagnostics as d\n"
        "import afsim_lg.application.metrics as m\n"
        "for mod in (s, c, d, m):\n"
        "    missing = [n for n in getattr(mod, '__all__', []) if not hasattr(mod, n)]\n"
        "    assert not missing, (mod.__name__, missing)\n"
        "assert hasattr(s, '_aggregate_group') and hasattr(s, 'evaluate_legacy_compatibility')\n"
        "assert hasattr(c, 'collect_baseline_metrics') and hasattr(c, 'current_baseline_group')\n"
        "assert hasattr(d, 'diagnose_run') and hasattr(d, '_format_summary_text')\n"
        "assert hasattr(m, 'collect_baseline_metrics') and hasattr(m, '_merge_terminal_memory_record')\n"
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


def test_metrics_preserves_legacy_export_surface_and_acyclic_imports():
    """metrics 保留既有公开/私有符号，子模块单向无环且 __all__ 全部有效。"""
    expected_symbols = (
        "__all__",
        "MODEL_CALLS_FILE",
        "logger",
        "_utc_now_iso",
        "_git_short_commit",
        "_dataset_version",
        "current_baseline_group",
        "write_task_metrics",
        "read_model_calls_diagnostics",
        "_read_manifest_dict",
        "_text_list",
        "_merge_terminal_memory_record",
        "_fallback_timing_from_record",
        "_default_worker_liveness",
        "_resolve_authoritative_conclusion",
        "_format_summary_text",
        "diagnose_run",
        "_BUILTIN_LEGACY_PROBES",
        "evaluate_legacy_compatibility",
        "_pick_latest_record",
        "_aggregate_group",
        "collect_baseline_metrics",
        "read_task_metrics",
        "get_settings",
        "inspect_run_artifact",
        "read_save_attempts",
        "merge_save_attempts",
        "compute_latency_stats",
        "compute_ratio",
        "format_from_chain",
        "build_run_summary",
        "ExportError",
        "manifest_schema_version",
        "manifest_integrity_problems",
        "ACTIVE_TASK_STAGES",
        "TERMINAL_TASK_STAGES",
        "UNKNOWN_BASELINE_GROUP",
    )
    missing = [name for name in expected_symbols if not hasattr(metrics_mod, name)]
    assert not missing, f"missing exports: {missing}"
    assert metrics_mod.__all__ == [
        "collect_baseline_metrics",
        "current_baseline_group",
        "diagnose_run",
        "evaluate_legacy_compatibility",
        "read_model_calls_diagnostics",
        "read_task_metrics",
        "write_task_metrics",
    ]
    assert [n for n in metrics_mod.__all__ if not hasattr(metrics_mod, n)] == []
    for mod in (metrics_collect, metrics_stats, metrics_diagnostics):
        assert [n for n in mod.__all__ if not hasattr(mod, n)] == []

    def _metrics_imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if node.module == "afsim_lg.application" and alias.name.startswith("metrics"):
                        found.add(f"{node.module}.{alias.name}")
                    elif node.module.startswith("afsim_lg.application.metrics"):
                        found.add(node.module)
        return found

    assert _metrics_imports(Path(metrics_stats.__file__)) == set()
    assert _metrics_imports(Path(metrics_collect.__file__)) == {
        "afsim_lg.application.metrics_stats"
    }
    assert _metrics_imports(Path(metrics_diagnostics.__file__)) == {
        "afsim_lg.application.metrics_collect"
    }
    assert _metrics_imports(Path(metrics_mod.__file__)) == {
        "afsim_lg.application.metrics_collect",
        "afsim_lg.application.metrics_stats",
        "afsim_lg.application.metrics_diagnostics",
    }


def test_submodules_direct_call_without_defaults(tmp_path: Path):
    """子模块不传内部 defaults 时默认依赖自洽，可独立直调核心入口。"""
    runs_dir = tmp_path / "runs"
    run_id = "run-direct"
    rdir = _write_run(
        runs_dir,
        run_id,
        model_calls={
            "run_id": run_id,
            "calls": [
                {
                    "stage": "parse",
                    "model": "m1",
                    "ok": True,
                    "elapsed_sec": 1.25,
                }
            ],
        },
    )

    # 统计计算子模块
    legacy = metrics_stats.evaluate_legacy_compatibility()
    assert legacy.supported_total == len(metrics_stats._BUILTIN_LEGACY_PROBES) == 3
    assert legacy.readable_count == 3
    assert legacy.rate == 1.0
    snap = metrics_stats._aggregate_group(UNKNOWN_BASELINE_GROUP, [], [])
    assert snap.total_runs == 0
    assert snap.queue_ms.display == NO_DATA_LABEL

    # 数据采集子模块
    group = metrics_collect.current_baseline_group(
        code_commit="abc1234", model_id="fake:model", dataset_version="ds-1"
    )
    assert group.code_commit == "abc1234"
    assert group.model_id == "fake:model"
    assert group.dataset_version == "ds-1"
    assert len(group.config_digest) == 12

    assert metrics_collect._read_manifest_dict(rdir)["run_id"] == run_id
    calls = metrics_collect.read_model_calls_diagnostics(rdir)
    assert calls.available is True
    assert calls.total_calls == 1
    assert metrics_collect._default_worker_liveness(None, None) == ("unknown", False)

    metrics_collect.write_task_metrics(rdir, {"exec_ms": 12.5})
    assert (rdir / "task_metrics.json").is_file()

    db_rec = _record(stage="simulating", result_status=None, deliverable=None)
    mem_rec = _record(stage="done")
    merged = metrics_collect._merge_terminal_memory_record(db_rec, mem_rec)
    assert merged.stage == "done"

    report = metrics_collect.collect_baseline_metrics(
        runs_dir, include_builtin_legacy_probe=False
    )
    assert report.overall.total_runs == 1
    assert report.overall.deliverable.complete_reports == 1

    # 单运行诊断子模块
    assert (
        metrics_diagnostics._format_summary_text("done", "passed", True, "saved")
        == "执行完成 · 已交付 · 已入库"
    )
    diag = metrics_diagnostics.diagnose_run(runs_dir, run_id)
    assert diag.execution_stage == "done"
    assert diag.result_status == "passed"
    assert diag.deliverable is True
    assert diag.model_calls.available is True
    assert diag.checks_total == 2
    assert diag.checks_warnings == 1


def test_model_calls_filename_and_diagnose_seam_on_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """在 metrics 上 monkeypatch `MODEL_CALLS_FILE` 须透传到读取与单运行诊断。"""
    runs_dir = tmp_path / "runs"
    run_id = "run-mc"
    rdir = _write_run(
        runs_dir,
        run_id,
        model_calls={
            "run_id": run_id,
            "calls": [
                {
                    "stage": "parse",
                    "model": "m1",
                    "ok": True,
                    "elapsed_sec": 2.5,
                }
            ],
        },
        model_calls_name="custom_calls.json",
    )
    assert metrics_mod.read_model_calls_diagnostics(rdir).available is False

    monkeypatch.setattr(metrics_mod, "MODEL_CALLS_FILE", "custom_calls.json")
    calls = metrics_mod.read_model_calls_diagnostics(rdir)
    assert calls.available is True
    assert calls.total_calls == 1
    assert calls.total_elapsed_sec == 2.5
    diag = metrics_mod.diagnose_run(runs_dir, run_id)
    assert diag.model_calls.available is True
    assert diag.model_calls.total_calls == 1


def test_task_metrics_filename_json_and_logger_seams_on_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`TASK_METRICS_FILE`、`json` 与 `logger` 在 metrics 上的替换须透传到落盘/读取。"""
    run_dir = tmp_path / "run-json"
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text('{"checks": []}', encoding="utf-8")
    calls: list[tuple[str, object]] = []

    class FakeJson:
        @staticmethod
        def dumps(payload, **_kwargs):
            calls.append(("dumps", payload))
            return '{"patched": true}'

        @staticmethod
        def loads(text):
            calls.append(("loads", text))
            return {"checks": [{"name": "patched", "ok": True}]}

    monkeypatch.setattr(metrics_mod, "json", FakeJson)
    monkeypatch.setattr(metrics_mod, "TASK_METRICS_FILE", "custom_task.json")
    metrics_mod.write_task_metrics(run_dir, {"exec_ms": 1.0})
    assert (run_dir / "custom_task.json").read_text(encoding="utf-8") == '{"patched": true}'
    assert not (run_dir / "task_metrics.json").exists()
    assert metrics_mod._read_manifest_dict(run_dir) == {
        "checks": [{"name": "patched", "ok": True}]
    }
    assert {kind for kind, _ in calls} == {"dumps", "loads"}

    # logger 替换：目标文件是目录导致写入异常时走自定义 logger
    warnings: list[tuple] = []
    fake_logger = SimpleNamespace(warning=lambda *args, **_kw: warnings.append(args))
    monkeypatch.undo()
    monkeypatch.setattr(metrics_mod, "logger", fake_logger)
    monkeypatch.setattr(metrics_mod, "TASK_METRICS_FILE", "blocked")
    (run_dir / "blocked").mkdir()
    metrics_mod.write_task_metrics(run_dir, {"a": 1})
    assert warnings and "任务指标旁路写入失败" in warnings[0][0]


def test_minimal_json_stub_without_decode_error_attr_is_tolerated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """极简 json 替身（仅 loads/dumps）在读取异常时不得因缺少 JSONDecodeError 抛 AttributeError。"""
    run_dir = tmp_path / "run-stub"
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text("not-json", encoding="utf-8")
    (run_dir / "model_calls.json").write_text("not-json", encoding="utf-8")
    errors = [OSError("io boom"), ValueError("decode boom")]
    calls: list[int] = []

    def _loads(_text):
        calls.append(1)
        raise errors[(len(calls) - 1) % len(errors)]

    stub = SimpleNamespace(
        loads=_loads,
        dumps=lambda payload, **_kwargs: '{"stub": true}',
    )
    monkeypatch.setattr(metrics_mod, "json", stub)
    assert metrics_mod.read_model_calls_diagnostics(run_dir).available is False
    assert metrics_mod._read_manifest_dict(run_dir) == {}
    assert len(calls) == 2
    metrics_mod.write_task_metrics(run_dir, {"a": 1})
    assert (run_dir / "task_metrics.json").read_text(encoding="utf-8") == '{"stub": true}'


def test_compat_defaults_has_no_unused_keys_and_classes_are_consumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`_compat_defaults()` 每个键都必须被某个子模块 `_dep` 消费，类构造缝隙一致生效。"""
    consumed: set[str] = set()
    for mod in (metrics_collect, metrics_stats, metrics_diagnostics):
        source = Path(mod.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_dep"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                consumed.add(node.args[1].value)
    assert set(metrics_mod._compat_defaults()) == consumed

    # 三个类构造缝隙在 metrics 上替换后确实被对应入口消费
    monkeypatch.setattr(
        metrics_mod,
        "RunDiagnostics",
        lambda **kwargs: ("patched_diag", kwargs),
    )
    monkeypatch.setattr(
        metrics_mod,
        "MetricsBaselineReport",
        lambda **kwargs: ("patched_report", kwargs),
    )
    monkeypatch.setattr(
        metrics_mod,
        "BaselineGroupKey",
        lambda **kwargs: ("patched_group", kwargs),
    )
    runs_dir = tmp_path / "runs"
    _write_run(runs_dir, "run-class-seam")
    diag = metrics_mod.diagnose_run(runs_dir, "run-class-seam")
    assert diag[0] == "patched_diag"
    report = metrics_mod.collect_baseline_metrics(
        runs_dir, include_builtin_legacy_probe=False
    )
    assert report[0] == "patched_report"
    group = metrics_mod.current_baseline_group(
        code_commit="c", model_id="m", dataset_version="d"
    )
    assert group[0] == "patched_group"


def test_current_baseline_group_and_dataset_version_seams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`get_settings`/`_git_short_commit`/`_dataset_version`/`SCHEMA_VERSION` 缝隙生效。"""
    seen: list[tuple[str, str]] = []
    settings = SimpleNamespace(
        project_root=tmp_path,
        web_max_workers=1,
        model_backend="ollama",
        llm_model="qwen-test",
        behavior_llm_model="qwen-behavior",
        rag_backend="fts",
        native_json_schema=False,
        requirement_spec_mode="off",
        model_budget_sec=None,
    )
    monkeypatch.setattr(metrics_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(
        metrics_mod,
        "_git_short_commit",
        lambda root: (seen.append(("git", root)) or "abc1234"),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_dataset_version",
        lambda root: (seen.append(("ds", root)) or "ds-v9"),
    )
    group = metrics_mod.current_baseline_group(max_workers=2)
    assert group.code_commit == "abc1234"
    assert group.dataset_version == "ds-v9"
    assert group.model_id == "ollama:qwen-test"
    assert len(group.config_digest) == 12
    assert seen == [("git", str(tmp_path)), ("ds", str(tmp_path))]

    # 默认实现：透传当前 SCHEMA_VERSION，且保留 cache_clear 兼容属性
    monkeypatch.undo()
    monkeypatch.setattr(metrics_mod, "SCHEMA_VERSION", "test-schema")
    metrics_mod._dataset_version.cache_clear()
    version = metrics_mod._dataset_version(str(tmp_path))
    assert version.startswith("schema-vtest-schema")


def test_legacy_probe_and_ratio_seams_on_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`_BUILTIN_LEGACY_PROBES`、`compute_ratio` 在 metrics 上的替换须影响兼容率计算。"""
    ratio_calls: list[tuple] = []
    orig_ratio = metrics_mod.compute_ratio

    def _ratio_spy(*args, **kwargs):
        ratio_calls.append(args)
        return orig_ratio(*args, **kwargs)

    monkeypatch.setattr(metrics_mod, "compute_ratio", _ratio_spy)
    legacy = metrics_mod.evaluate_legacy_compatibility()
    assert legacy.supported_total == 3
    assert legacy.readable_count == 3
    assert ratio_calls

    monkeypatch.setattr(metrics_mod, "_BUILTIN_LEGACY_PROBES", ())
    patched = metrics_mod.evaluate_legacy_compatibility()
    assert patched.supported_total == 0
    assert patched.display == NO_DATA_LABEL

    # 夹具目录路径：build_run_summary 替换生效
    fixture = tmp_path / "fixtures" / "fixture-1"
    fixture.mkdir(parents=True)
    (fixture / "manifest.json").write_text(
        json.dumps(_manifest("fixture-1")), encoding="utf-8"
    )
    monkeypatch.setattr(metrics_mod, "build_run_summary", lambda _entry: {})
    broken = metrics_mod.evaluate_legacy_compatibility(legacy_fixtures_dir=tmp_path / "fixtures")
    assert broken.supported_total == 1
    assert broken.readable_count == 0
    assert broken.failed_count == 1


def test_liveness_and_summary_text_seams_on_metrics(
    monkeypatch: pytest.MonkeyPatch,
):
    """`parse_worker_id`/`is_local_pid_alive` 与 `ACTIVE_TASK_STAGES` 缝隙生效。"""
    calls: list[tuple] = []
    host = socket.gethostname().replace(":", "_") or "localhost"
    monkeypatch.setattr(
        metrics_mod,
        "parse_worker_id",
        lambda wid: (calls.append(("parse", wid)) or (host, 4321, "tok")),
    )
    monkeypatch.setattr(
        metrics_mod,
        "is_local_pid_alive",
        lambda pid: (calls.append(("alive", pid)) or True),
    )
    assert metrics_mod._default_worker_liveness("wid", None) == ("alive", False)
    assert calls == [("parse", "wid"), ("alive", 4321)]

    assert (
        metrics_mod._format_summary_text("done", "passed", True, "saved")
        == "执行完成 · 已交付 · 已入库"
    )
    monkeypatch.setattr(metrics_mod, "ACTIVE_TASK_STAGES", frozenset({"done"}))
    assert metrics_mod._format_summary_text("done", "passed", True, "saved").startswith(
        "执行进行中"
    )


def test_diagnose_run_monkeypatch_hooks_on_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """在 metrics 上替换诊断相关函数时，diagnose_run 必须全部感知并保持输出。"""
    runs_dir = tmp_path / "runs"
    run_id = "run-hooks"
    _write_run(runs_dir, run_id)
    calls: list[str] = []

    orig_manifest = metrics_mod._read_manifest_dict
    orig_read_task = metrics_mod.read_task_metrics
    orig_model_calls = metrics_mod.read_model_calls_diagnostics
    orig_timing = metrics_mod._fallback_timing_from_record
    orig_resolve = metrics_mod._resolve_authoritative_conclusion

    monkeypatch.setattr(
        metrics_mod,
        "_read_manifest_dict",
        lambda rdir: (calls.append("manifest") or orig_manifest(rdir)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "read_task_metrics",
        lambda rdir, **kw: (calls.append("sidecar") or orig_read_task(rdir, **kw)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "read_model_calls_diagnostics",
        lambda rdir, **kw: (calls.append("model_calls") or orig_model_calls(rdir, **kw)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_fallback_timing_from_record",
        lambda rec, sidecar: (calls.append("timing") or orig_timing(rec, sidecar)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_resolve_authoritative_conclusion",
        lambda *args, **kw: (calls.append("conclusion") or orig_resolve(*args, **kw)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_format_summary_text",
        lambda *args, **kw: (calls.append("summary") or "PATCHED"),
    )
    diag = metrics_mod.diagnose_run(runs_dir, run_id)
    assert diag.summary_text == "PATCHED"
    assert diag.result_status == "passed"
    assert {"manifest", "sidecar", "model_calls", "timing", "conclusion", "summary"}.issubset(
        set(calls)
    )

    # 活跃任务默认存活探测替换生效
    liveness_calls: list[str] = []
    active = _record(stage="simulating", result_status=None, deliverable=None)
    monkeypatch.setattr(
        metrics_mod,
        "_default_worker_liveness",
        lambda _wid, _hb: (liveness_calls.append("liveness") or ("alive", False)),
    )
    active_diag = metrics_mod.diagnose_run(runs_dir, "run-active", record=active)
    assert liveness_calls == ["liveness"]
    assert active_diag.execution_stage == "simulating"


def test_collect_baseline_metrics_monkeypatch_hooks_on_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """在 metrics 上替换采集/聚合/时间/兼容率函数时，collect_baseline_metrics 必须感知。"""
    runs_dir = tmp_path / "runs"
    run_id = "run-collect"
    _write_run(runs_dir, run_id)
    calls: list[str] = []

    orig_pick = metrics_mod._pick_latest_record
    orig_inspect = metrics_mod.inspect_run_artifact
    orig_read_task = metrics_mod.read_task_metrics
    orig_resolve = metrics_mod._resolve_authoritative_conclusion
    orig_agg = metrics_mod._aggregate_group
    orig_legacy = metrics_mod.evaluate_legacy_compatibility

    monkeypatch.setattr(
        metrics_mod,
        "_pick_latest_record",
        lambda recs: (calls.append("pick") or orig_pick(recs)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "inspect_run_artifact",
        lambda root, rid: (calls.append("inspect") or orig_inspect(root, rid)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "read_task_metrics",
        lambda rdir, **kw: (calls.append("sidecar") or orig_read_task(rdir, **kw)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_resolve_authoritative_conclusion",
        lambda *args, **kw: (calls.append("conclusion") or orig_resolve(*args, **kw)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_aggregate_group",
        lambda group, obs, conflicts: (
            calls.append("aggregate") or orig_agg(group, obs, conflicts)
        ),
    )
    monkeypatch.setattr(
        metrics_mod,
        "evaluate_legacy_compatibility",
        lambda **kw: (calls.append("legacy") or orig_legacy(**kw)),
    )
    monkeypatch.setattr(
        metrics_mod,
        "_utc_now_iso",
        lambda: (calls.append("now") or "2026-01-01T00:00:00Z"),
    )
    report = metrics_mod.collect_baseline_metrics(
        runs_dir,
        task_records=[
            _record(
                task_id="t1",
                run_id=run_id,
                stage="done",
                result_status="passed",
                deliverable=True,
                save_status="saved",
            )
        ],
    )
    assert report.generated_at == "2026-01-01T00:00:00Z"
    assert report.overall.total_runs == 1
    assert {
        "pick",
        "inspect",
        "sidecar",
        "conclusion",
        "aggregate",
        "legacy",
        "now",
    }.issubset(set(calls))


def test_aggregate_group_compute_seams_on_metrics(monkeypatch: pytest.MonkeyPatch):
    """`compute_latency_stats` 与 `compute_ratio` 在 metrics 上的替换须透传到聚合函数。"""
    calls: list[str] = []
    orig_latency = metrics_mod.compute_latency_stats
    orig_ratio = metrics_mod.compute_ratio

    def _latency_spy(values, **kwargs):
        calls.append("latency")
        return orig_latency(values, **kwargs)

    def _ratio_spy(*args, **kwargs):
        calls.append("ratio")
        return orig_ratio(*args, **kwargs)

    monkeypatch.setattr(metrics_mod, "compute_latency_stats", _latency_spy)
    monkeypatch.setattr(metrics_mod, "compute_ratio", _ratio_spy)
    snap = metrics_mod._aggregate_group(UNKNOWN_BASELINE_GROUP, [], [])
    assert snap.total_runs == 0
    assert "latency" in calls
    assert "ratio" in calls
    # 常量导出引用未丢失
    assert compute_latency_stats([]).samples == 0
    assert compute_ratio(1, 2).rate == 0.5
