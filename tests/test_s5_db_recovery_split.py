"""S5-5 `db/recovery.py` 渐进拆分与兼容缝隙回归测试。"""

from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")

import afsim_lg.db.recovery as db_rec_mod
from afsim_lg.db import recovery_audit, recovery_queries, recovery_tx
from afsim_lg.db.engine import dispose_all, init_schema, session_scope
from afsim_lg.db.models import ScenarioTask
from afsim_lg.db.recovery import SqlTaskRecoveryStore
from afsim_lg.db.repository import save_task
from afsim_lg.ports.recovery import RecoveryConflict, RecoveryUnavailable

ROOT = Path(__file__).resolve().parents[1]
FIXED_NOW = datetime(2026, 1, 2, 3, 4, 5)


def _write_manifest_run(
    runs_dir: Path,
    run_id: str,
    *,
    status: str = "passed",
    deliverable: bool = True,
) -> Path:
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 2,
        "run_id": run_id,
        "requirement": "红方两台雷达待机",
        "chain": "single",
        "mode": "laydown",
        "format": "single",
        "status": status,
        "deliverable": deliverable,
        "mission": {"ok": status != "failed"},
        "checks": [{"name": "c1", "ok": True}],
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return run_dir


def _save_backfill_task(url: str, task_id: str, run_id: str) -> None:
    with session_scope(url) as session:
        save_task(
            session,
            task_id,
            stage="done",
            progress=100,
            message="已交付，入库失败",
            run_id=run_id,
            worker_id="host:1:tok",
            request_json={
                "requirement": "红方两台雷达待机",
                "mode": "laydown",
                "format": "single",
            },
            result_status="passed",
            deliverable=True,
            save_status="failed",
        )


def _backfill_args(
    task_id: str, run_dir: Path
) -> dict:
    return {
        "mode": "laydown",
        "output_format": "single",
        "result_status": "passed",
        "deliverable": True,
        "result_summary": {"status": "passed", "deliverable": True},
        "message": "报告已补录入库",
    }


def test_split_modules_import_without_recovery():
    """三个子模块可独立导入且不反向加载 afsim_lg.db.recovery，__all__ 无死项。"""
    code = (
        "import sys\n"
        "import afsim_lg.db.recovery_queries as q\n"
        "import afsim_lg.db.recovery_audit as a\n"
        "import afsim_lg.db.recovery_tx as t\n"
        "assert 'afsim_lg.db.recovery' not in sys.modules\n"
        "for mod in (q, a, t):\n"
        "    missing = [n for n in getattr(mod, '__all__', []) if not hasattr(mod, n)]\n"
        "    assert not missing, (mod.__name__, missing)\n"
        "assert hasattr(q, '_query_tasks_compat') and hasattr(q, '_to_persisted_record')\n"
        "assert hasattr(a, 'record_failed_backfill_attempt') and hasattr(a, '_nonneg_int')\n"
        "assert hasattr(t, 'import_run_and_update_task') and hasattr(t, 'claim_rerun')\n"
        "import afsim_lg.db.recovery as r\n"
        "assert hasattr(r, 'SqlTaskRecoveryStore') and hasattr(r, 'to_linked_summary')\n"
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
    """db.recovery 保留既有导出与私有符号，模块间严格单向无环且无禁用依赖。"""
    expected_symbols = (
        "__all__",
        "SqlTaskRecoveryStore",
        "to_linked_summary",
        "_to_linked_summary",
        "_to_persisted_record",
        "_row_mapping_to_persisted_record",
        "_query_tasks_compat",
        "_nonneg_int",
        "_merge_save_audit_summary",
        "configured_url",
        "get_engine",
        "session_scope",
        "get_task",
        "get_scenario",
        "insert_scenario",
        "payload_from_run",
        "append_save_attempt",
        "read_save_attempts",
        "merge_save_attempts",
        "read_sidecar_execution_stage",
        "manifest_schema_version",
        "manifest_integrity_problems",
        "utcnow",
    )
    missing = [name for name in expected_symbols if not hasattr(db_rec_mod, name)]
    assert not missing, f"missing exports: {missing}"
    assert db_rec_mod.__all__ == ["SqlTaskRecoveryStore", "to_linked_summary"]
    assert [n for n in db_rec_mod.__all__ if not hasattr(db_rec_mod, n)] == []
    assert hasattr(SqlTaskRecoveryStore, "_record_failed_backfill_attempt")
    for mod in (recovery_queries, recovery_audit, recovery_tx):
        assert [n for n in mod.__all__ if not hasattr(mod, n)] == []

    # 纯函数身份共享；包装函数保留在兼容入口
    assert (
        db_rec_mod._to_persisted_record
        is recovery_queries._to_persisted_record
    )
    assert db_rec_mod._nonneg_int is recovery_audit._nonneg_int
    assert db_rec_mod._query_tasks_compat is not recovery_queries._query_tasks_compat
    assert db_rec_mod.to_linked_summary is not recovery_queries.to_linked_summary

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
        "afsim_lg.viz",
        "afsim_lg.llm",
        "afsim_lg.laydown.build",
    )
    for path in (
        Path(recovery_queries.__file__),
        Path(recovery_audit.__file__),
        Path(recovery_tx.__file__),
        Path(db_rec_mod.__file__),
    ):
        for module_name in _imports(path):
            assert not any(
                module_name == prefix or module_name.startswith(prefix + ".")
                for prefix in forbidden_prefixes
            ), (path.name, module_name)

    def _split_imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if node.module == "afsim_lg.db" and alias.name.startswith(
                        "recovery"
                    ):
                        found.add(f"{node.module}.{alias.name}")
                    elif node.module.startswith("afsim_lg.db.recovery"):
                        found.add(node.module)
        return found

    assert _split_imports(Path(recovery_queries.__file__)) == set()
    assert _split_imports(Path(recovery_audit.__file__)) == set()
    assert _split_imports(Path(recovery_tx.__file__)) == {
        "afsim_lg.db.recovery_audit",
        "afsim_lg.db.recovery_queries",
    }
    assert _split_imports(Path(db_rec_mod.__file__)) == {
        "afsim_lg.db.recovery_audit",
        "afsim_lg.db.recovery_queries",
        "afsim_lg.db.recovery_tx",
    }


def test_recovery_queries_direct_call_without_recovery(tmp_path: Path):
    """兼容查询与行投影子模块无参直调：ORM/映射投影、摘要投影与旧列兼容查询。"""
    row = SimpleNamespace(
        task_id="t-orm",
        run_id="run-orm",
        parent_task_id=None,
        scenario_id="7",
        stage="done",
        progress="100",
        message=None,
        error_message=None,
        worker_id="host:1:tok",
        last_heartbeat_at=None,
        request_json={"requirement": "x"},
        result_status="passed",
        deliverable=True,
        save_status="saved",
        result_summary_json={"status": "passed"},
        recovery_status=None,
        state_version=None,
        started_at=None,
        finished_at=None,
        created_at=FIXED_NOW,
        updated_at=FIXED_NOW,
        rerun_task_id=None,
        rerun_claimer_id=None,
        exec_finished_at=None,
    )
    rec = recovery_queries._to_persisted_record(row)
    assert rec.scenario_id == 7 and rec.progress == 100
    assert rec.message == "" and rec.state_version == 1
    assert rec.request_payload == {"requirement": "x"}
    assert rec.request_payload is not row.request_json

    mapping = {
        "task_id": "t-map",
        "run_id": "run-map",
        "stage": None,
        "progress": None,
        "scenario_id": 5,
        "state_version": None,
        "request_json": {"a": 1},
        "result_summary_json": {"b": 2},
    }
    mapped = recovery_queries._row_mapping_to_persisted_record(
        mapping, utcnow_fn=lambda: FIXED_NOW
    )
    assert mapped.task_id == "t-map" and mapped.stage == "unknown"
    assert mapped.progress == 0 and mapped.state_version == 1
    assert mapped.scenario_id == 5 and mapped.created_at == FIXED_NOW
    default_mapped = recovery_queries._row_mapping_to_persisted_record(mapping)
    assert isinstance(default_mapped.created_at, datetime)

    scenario_row = SimpleNamespace(
        id=9,
        run_id="run-s",
        status="passed",
        mission_ok=True,
        manifest_json={"deliverable": False},
        run_dir="runs/run-s",
    )
    linked = recovery_queries.to_linked_summary(scenario_row)
    assert linked.scenario_id == 9 and linked.deliverable is False
    scenario_row.manifest_json = {}
    scenario_row.mission_ok = True
    assert recovery_queries.to_linked_summary(scenario_row).deliverable is True
    scenario_row.mission_ok = False
    scenario_row.manifest_json = {"deliverable": "bad"}
    assert recovery_queries.to_linked_summary(scenario_row).deliverable is None
    scenario_row.manifest_json = {}
    assert (
        recovery_queries.to_linked_summary(
            scenario_row, deliverable_statuses=frozenset()
        ).deliverable
        is False
    )

    # 旧表缺列兼容查询：仅选实际存在的列
    legacy_db = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(legacy_db)
    conn.execute(
        "CREATE TABLE scenario_tasks ("
        "id INTEGER, task_id TEXT, run_id TEXT, scenario_id INTEGER, "
        "stage TEXT, progress INTEGER, message TEXT, request_json TEXT)"
    )
    conn.execute(
        "INSERT INTO scenario_tasks VALUES "
        "(1, 't-old-1', 'run-old-1', 5, 'done', 100, '旧任务', '{\"requirement\": \"x\"}')"
    )
    conn.execute(
        "INSERT INTO scenario_tasks VALUES "
        "(2, 't-old-2', 'run-old-2', 6, 'error', 100, '失败任务', NULL)"
    )
    conn.commit()
    conn.close()
    legacy_url = f"sqlite:///{legacy_db.as_posix()}"
    try:
        rows = recovery_queries._query_tasks_compat(legacy_url, limit=10)
        assert rows is not None
        assert [item.task_id for item in rows] == ["t-old-2", "t-old-1"]
        assert rows[1].scenario_id == 5 and rows[1].progress == 100
        assert rows[1].request_payload == {"requirement": "x"}
        assert rows[1].state_version == 1 and rows[1].result_status is None

        by_task = recovery_queries._query_tasks_compat(legacy_url, task_id="t-old-1")
        assert by_task is not None and len(by_task) == 1
        assert by_task[0].run_id == "run-old-1"
        by_run = recovery_queries._query_tasks_compat(legacy_url, run_id="run-old-2")
        assert by_run is not None and [r.task_id for r in by_run] == ["t-old-2"]
        assert recovery_queries._query_tasks_compat(legacy_url, run_id="") == []
        by_sid = recovery_queries._query_tasks_compat(legacy_url, scenario_id=6)
        assert by_sid is not None and [r.task_id for r in by_sid] == ["t-old-2"]
        by_run_ids = recovery_queries._query_tasks_compat(
            legacy_url, run_ids=["run-old-1", "run-old-2", "run-old-1", "", 3]
        )
        assert by_run_ids is not None
        assert {r.task_id for r in by_run_ids} == {"t-old-1", "t-old-2"}
        by_sids = recovery_queries._query_tasks_compat(
            legacy_url, scenario_ids=[5, 6, 5, True]
        )
        assert by_sids is not None
        assert {r.task_id for r in by_sids} == {"t-old-1", "t-old-2"}
        assert recovery_queries._query_tasks_compat(legacy_url, scenario_ids=[]) == []
        assert (
            recovery_queries._query_tasks_compat(
                legacy_url, get_engine_fn=lambda _url: None
            )
            is None
        )
    finally:
        dispose_all()

    # 表结构已完整时走正常仓储，不返回兼容结果
    full_url = f"sqlite:///{(tmp_path / 'full.sqlite').as_posix()}"
    try:
        init_schema(full_url)
        assert recovery_queries._query_tasks_compat(full_url, limit=10) is None
    finally:
        dispose_all()


def test_recovery_audit_direct_call_without_recovery(tmp_path: Path):
    """审计记录子模块无参直调：非负整数、审计摘要合并与失败补录短事务留痕。"""
    assert recovery_audit._nonneg_int(3) == 3
    assert recovery_audit._nonneg_int(-2) == 0
    assert recovery_audit._nonneg_int(True) == 0
    assert recovery_audit._nonneg_int("9") == 0

    new_summary = {"status": "passed"}
    assert recovery_audit._merge_save_audit_summary(
        "saved", None, new_summary, new_save_status="saved", count_retry=False
    ) is new_summary
    retried = recovery_audit._merge_save_audit_summary(
        "failed", None, {"status": "passed"},
        new_save_status="saved", count_retry=True,
    )
    assert retried == {
        "status": "passed",
        "initial_save_status": "failed",
        "save_failed_count": 1,
        "save_retry_count": 1,
    }
    merged = recovery_audit._merge_save_audit_summary(
        "failed",
        {"save_failed_count": 2, "save_retry_count": 3, "initial_save_status": "failed"},
        {"status": "passed"},
        new_save_status="saved",
        count_retry=True,
    )
    assert merged["initial_save_status"] == "failed"
    assert merged["save_failed_count"] == 2 and merged["save_retry_count"] == 4
    injected = recovery_audit._merge_save_audit_summary(
        "failed",
        {"save_failed_count": 3},
        None,
        new_save_status="failed",
        count_retry=False,
        nonneg_int_fn=lambda _value: 5,
    )
    assert injected["save_failed_count"] == 5

    db_url = f"sqlite:///{(tmp_path / 'audit.sqlite').as_posix()}"
    try:
        init_schema(db_url)
        with session_scope(db_url) as session:
            save_task(
                session,
                "t-audit",
                stage="done",
                progress=100,
                message="入库失败",
                run_id="run-audit",
                worker_id="host:1:tok",
                save_status="failed",
            )
        recovery_audit.record_failed_backfill_attempt(
            db_url, "t-audit", attempt_id="bf-audit", initial_failed=True
        )
        with session_scope(db_url) as session:
            row = session.query(ScenarioTask).filter_by(task_id="t-audit").one()
            summary = row.result_summary_json
        assert summary["initial_save_status"] == "failed"
        assert summary["save_failed_count"] == 2
        assert summary["save_retry_count"] == 1
        assert [a["attempt_id"] for a in summary["save_attempts"]] == [
            "initial:t-audit",
            "bf-audit",
        ]
        # 任务不存在时静默返回；短事务异常也被吞掉，不覆盖主异常
        recovery_audit.record_failed_backfill_attempt(
            db_url, "missing-task", attempt_id="bf-none", initial_failed=False
        )

        class _BoomScope:
            def __enter__(self):
                raise RuntimeError("audit boom")

            def __exit__(self, *exc):
                return False

        assert (
            recovery_audit.record_failed_backfill_attempt(
                db_url,
                "t-audit",
                attempt_id="bf-boom",
                initial_failed=False,
                session_scope_fn=lambda _url: _BoomScope(),
            )
            is None
        )
    finally:
        dispose_all()


def test_recovery_tx_direct_call_without_recovery(tmp_path: Path):
    """事务子模块无参默认依赖自洽：投影修复、重跑登记/撤销与幂等补录直调。"""
    db_url = f"sqlite:///{(tmp_path / 'tx.sqlite').as_posix()}"
    runs_dir = tmp_path / "runs"
    try:
        init_schema(db_url)
        with session_scope(db_url) as session:
            save_task(
                session,
                "t-tx",
                stage="simulating",
                progress=62,
                message="仿真中",
                run_id="run-tx",
                worker_id="host:1:tok",
            )
        updated = recovery_tx.update_task_projection(
            db_url,
            "t-tx",
            1,
            stage="done",
            progress=100,
            message="报告已入库（已核对任务投影）",
            error_message=None,
            scenario_id=None,
            result_status="passed",
            deliverable=True,
            save_status="saved",
            result_summary={"status": "passed", "deliverable": True},
            recovery_status="reconciled",
            mark_finished=True,
        )
        assert updated.stage == "done" and updated.state_version == 2
        assert updated.recovery_status == "reconciled"

        claimed = recovery_tx.claim_rerun(
            db_url, "t-tx", 2, "child-tx", claimer_worker_id="worker-1"
        )
        assert claimed.rerun_task_id == "child-tx"
        assert claimed.rerun_claimer_id == "worker-1"
        assert claimed.state_version == 3
        recovery_tx.release_rerun(db_url, "t-tx", "child-tx")
        with session_scope(db_url) as session:
            row = session.query(ScenarioTask).filter_by(task_id="t-tx").one()
            assert row.rerun_task_id is None and row.rerun_claimer_id is None
            assert int(row.state_version) == 4

        # 幂等补录直调（默认 payload_from_run/session_scope/审计等全部自洽）
        run_id = "run-tx-bf"
        run_dir = _write_manifest_run(runs_dir, run_id)
        _save_backfill_task(db_url, "t-tx-bf", run_id)
        recorded, linked = recovery_tx.import_run_and_update_task(
            db_url,
            "t-tx-bf",
            1,
            run_dir,
            **_backfill_args("t-tx-bf", run_dir),
        )
        assert recorded.stage == "done" and recorded.save_status == "saved"
        assert recorded.scenario_id == linked.scenario_id
        assert linked.run_id == run_id and linked.status == "passed"
        assert (run_dir / "save_attempts.json").is_file()
    finally:
        dispose_all()


def test_recovery_seam_spies_on_recovery_module(tmp_path: Path, monkeypatch):
    """成功补录路径的兼容缝隙均经由 recovery 模块当前符号调用（区分替换前后）。"""
    db_url = f"sqlite:///{(tmp_path / 'spy.sqlite').as_posix()}"
    runs_dir = tmp_path / "runs"
    try:
        init_schema(db_url)
        run_id = "run-spy"
        run_dir = _write_manifest_run(runs_dir, run_id)
        _save_backfill_task(db_url, "t-spy", run_id)
        calls: list[str] = []

        def _spy(name, fn):
            def wrapped(*args, **kwargs):
                calls.append(name)
                return fn(*args, **kwargs)
            monkeypatch.setattr(db_rec_mod, name, wrapped)

        for name in (
            "payload_from_run",
            "manifest_schema_version",
            "manifest_integrity_problems",
            "session_scope",
            "get_task",
            "get_scenario",
            "insert_scenario",
            "read_sidecar_execution_stage",
            "read_save_attempts",
            "merge_save_attempts",
            "append_save_attempt",
            "utcnow",
            "_to_persisted_record",
            "_to_linked_summary",
            "_nonneg_int",
        ):
            _spy(name, getattr(db_rec_mod, name))
        # session_scope 会重复调用；保持可重入
        store = SqlTaskRecoveryStore(db_url)
        recorded, linked = store.import_run_and_update_task(
            "t-spy", 1, run_dir, **_backfill_args("t-spy", run_dir)
        )
        assert recorded.save_status == "saved"
        assert recorded.scenario_id == linked.scenario_id
        expected = {
            "payload_from_run",
            "manifest_schema_version",
            "manifest_integrity_problems",
            "session_scope",
            "get_task",
            "get_scenario",
            "insert_scenario",
            "read_sidecar_execution_stage",
            "read_save_attempts",
            "merge_save_attempts",
            "append_save_attempt",
            "utcnow",
            "_to_persisted_record",
            "_to_linked_summary",
            "_nonneg_int",
        }
        assert expected <= set(calls)
    finally:
        dispose_all()


def test_recovery_wrapper_seams_change_behavior(tmp_path: Path, monkeypatch):
    """替换 recovery 上关键符号会改变行为（payload/manifest/session/insert 竞态）。"""
    db_url = f"sqlite:///{(tmp_path / 'seams.sqlite').as_posix()}"
    runs_dir = tmp_path / "runs"
    try:
        init_schema(db_url)
        store = SqlTaskRecoveryStore(db_url)

        # A. payload_from_run 替换为抛错 => 报告校验失败（未替换时可达成功）
        run_a = "run-seam-a"
        dir_a = _write_manifest_run(runs_dir, run_a)
        _save_backfill_task(db_url, "t-seam-a", run_a)

        def _bad_payload(*_a, **_kw):
            raise ValueError("seam bad report")

        monkeypatch.setattr(db_rec_mod, "payload_from_run", _bad_payload)
        with pytest.raises(RecoveryConflict) as exc_a:
            store.import_run_and_update_task(
                "t-seam-a", 1, dir_a, **_backfill_args("t-seam-a", dir_a)
            )
        assert "报告校验失败" in str(exc_a.value)
        assert "seam bad report" in str(exc_a.value)
        monkeypatch.undo()

        # B. manifest_schema_version 替换为抛错 => 报告版本不受支持
        run_b = "run-seam-b"
        dir_b = _write_manifest_run(runs_dir, run_b)
        _save_backfill_task(db_url, "t-seam-b", run_b)
        monkeypatch.setattr(
            db_rec_mod,
            "manifest_schema_version",
            lambda _manifest: (_ for _ in ()).throw(ValueError("seam version")),
        )
        with pytest.raises(RecoveryConflict) as exc_b:
            store.import_run_and_update_task(
                "t-seam-b", 1, dir_b, **_backfill_args("t-seam-b", dir_b)
            )
        assert "报告版本不受支持" in str(exc_b.value)
        assert "seam version" in str(exc_b.value)
        monkeypatch.undo()

        # C. session_scope 替换为抛错 => 事务失败映射为 RecoveryUnavailable
        run_c = "run-seam-c"
        dir_c = _write_manifest_run(runs_dir, run_c)
        _save_backfill_task(db_url, "t-seam-c", run_c)
        monkeypatch.setattr(
            db_rec_mod,
            "session_scope",
            lambda _url: (_ for _ in ()).throw(RuntimeError("seam db down")),
        )
        with pytest.raises(RecoveryUnavailable) as exc_c:
            store.import_run_and_update_task(
                "t-seam-c", 1, dir_c, **_backfill_args("t-seam-c", dir_c)
            )
        assert "RuntimeError" in str(exc_c.value)
        monkeypatch.undo()

        # D. insert_scenario 竞态替换 => 并发写入返回 RecoveryConflict
        run_d = "run-seam-d"
        dir_d = _write_manifest_run(runs_dir, run_d)
        _save_backfill_task(db_url, "t-seam-d", run_d)
        orig_insert = db_rec_mod.insert_scenario
        orig_scope = db_rec_mod.session_scope

        def _raced_insert(session, payload):
            with orig_scope(db_url) as other:
                orig_insert(other, payload)
            return orig_insert(session, payload)

        monkeypatch.setattr(db_rec_mod, "insert_scenario", _raced_insert)
        with pytest.raises(RecoveryConflict) as exc_d:
            store.import_run_and_update_task(
                "t-seam-d", 1, dir_d, **_backfill_args("t-seam-d", dir_d)
            )
        assert "方案记录已被并发写入，禁止覆盖" in str(exc_d.value)
        monkeypatch.undo()

        # 其他恢复模块符号替换仍生效
        monkeypatch.setattr(
            db_rec_mod, "configured_url", lambda _url: "sqlite:///patched-url"
        )
        assert SqlTaskRecoveryStore("sqlite:///ignored")._db_url == "sqlite:///patched-url"
        monkeypatch.undo()
        monkeypatch.setattr(db_rec_mod, "utcnow", lambda: FIXED_NOW)
        mapped = db_rec_mod._row_mapping_to_persisted_record({"task_id": "t-utc"})
        assert mapped.created_at == FIXED_NOW
        monkeypatch.undo()
        monkeypatch.setattr(db_rec_mod, "get_engine", lambda _url: None)
        assert db_rec_mod._query_tasks_compat("sqlite:///x", limit=5) is None
    finally:
        dispose_all()
