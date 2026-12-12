"""报告发布故障注入。任何失败都不得把临时文件当作最终结果。"""

import json
from pathlib import Path

import pytest

from afsim_lg import cli
from afsim_lg.application import manifest
from afsim_lg.application.manifest import ManifestPublishError, publish_manifest


def test_replace_only_after_complete_validation(tmp_path, monkeypatch):
    """最终替换前仍能读到旧版，替换后只剩新报告。"""
    final = tmp_path / "manifest.json"
    final.write_bytes(b'{"old":true}')
    report = {"schema_version": 2, "title": "中文", "samples": (1, 2)}
    original = Path.replace
    replacements = []

    def replace(source, target):
        assert source.parent == target.parent == tmp_path
        assert target == final and source.suffix == ".tmp"
        assert final.read_bytes() == b'{"old":true}'
        assert json.loads(source.read_text(encoding="utf-8"))["samples"] == [1, 2]
        replacements.append(source)
        return original(source, target)

    monkeypatch.setattr(Path, "replace", replace)
    assert publish_manifest(tmp_path, report) is report
    assert len(replacements) == 1
    assert list(tmp_path.iterdir()) == [final]
    assert final.read_text(encoding="utf-8") == json.dumps(report, ensure_ascii=False, indent=2)


def _deny_replace(source, target):
    raise PermissionError("private filesystem detail")


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["partial", "corrupt", "replace", "nan", "type"])
def test_publish_failure_preserves_previous_manifest(tmp_path, monkeypatch, existing, failure):
    """残留文件和旧报告不属于当前发布者，发生故障时保持原样。"""
    final = tmp_path / "manifest.json"
    stale = tmp_path / ".manifest-other.tmp"
    stale.write_bytes(b"unrelated")
    if existing:
        final.write_bytes(b'{"old":true}')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    report = {"status": "passed"}
    if failure in {"partial", "corrupt"}:
        original = manifest.NamedTemporaryFile

        def broken_stream(*args, **kwargs):
            stream = original(*args, **kwargs)
            write = stream.write

            def incomplete(text):
                if failure == "partial":
                    write(text[:5])
                    raise OSError("disk full")
                return write("{}")

            stream.write = incomplete
            return stream

        monkeypatch.setattr(manifest, "NamedTemporaryFile", broken_stream)
    elif failure == "replace":
        monkeypatch.setattr(Path, "replace", _deny_replace)
    else:
        report["invalid"] = float("nan") if failure == "nan" else object()

    with pytest.raises(ManifestPublishError) as caught:
        publish_manifest(tmp_path, report)
    assert isinstance(caught.value.__cause__, (ValueError, TypeError, OSError))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_cli_publish_error_is_not_success_or_configuration_error(tmp_path, monkeypatch, capsys):
    """真实 CLI 空输入走提前返回，发布异常不能打印交付摘要。"""
    from dataclasses import replace
    from afsim_lg.laydown import build

    settings = replace(build.get_settings(), runs_dir=tmp_path)
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(Path, "replace", _deny_replace)
    assert cli.main(["laydown", " ", "--run-id", "demo"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "报告发布失败" in captured.err
    assert not (tmp_path / "demo" / "manifest.json").exists()


def test_web_publish_error_skips_scenario_import(tmp_path, monkeypatch):
    """失败发布只记录任务异常，禁止向方案表写入记录。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from fastapi.testclient import TestClient
    from afsim_lg.db.sync import scan_runs
    from afsim_lg.web.app import create_app
    from afsim_lg.web.task_runner import wait_for

    root = tmp_path / "runs"
    app = create_app(db_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}", runs_dir=root)
    monkeypatch.setattr(Path, "replace", _deny_replace)
    with TestClient(app) as client:
        receipt = client.post("/api/scenarios/generate", json={"requirement": " "}).json()
        state = app.state.registry.get(receipt["task_id"])
        assert wait_for(state, timeout=5)
        app.state.registry.shutdown(wait=True)
        snapshot = client.get(f"/api/tasks/{state.task_id}").json()
        assert snapshot["stage"] == "error"
        assert snapshot["deliverable"] is None and snapshot["save_status"] is None
        assert snapshot["scenario_id"] is None and not snapshot["db_saved"]
        assert "报告发布失败" in snapshot["message"]
        assert "private filesystem detail" not in snapshot["message"]
        assert client.get("/api/scenarios").json()["total"] == 0
        assert scan_runs(root) == []
