"""工作区外部路径配置测试。"""

import json
from types import SimpleNamespace

import pytest

from afsim_lg import cli
from afsim_lg.config import PROJECT_ROOT, get_settings

PATH_ENVS = (
    "AFSIM_HOME",
    "AFSIM_BIN",
    "AFSIM_CORPUS_ROOT",
    "AFSIM_REFERENCES_DIR",
    "AFSIM_WORKSPACE_DIR",
    "AFSIM_RUNS_DIR",
    "AFSIM_RAG_DIR",
    "AFSIM_CHROMA_DIR",
)


@pytest.fixture(autouse=True)
def clear_settings(monkeypatch):
    for name in PATH_ENVS:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_default_paths_keep_existing_layout():
    settings = get_settings()

    assert settings.afsim_home == PROJECT_ROOT / "afsim2.9en"
    assert settings.afsim_bin == settings.afsim_home / "bin"
    assert settings.corpus_root == PROJECT_ROOT / "afsim-tools"
    assert settings.references_root is None
    assert settings.workspace_root == PROJECT_ROOT / "workspace"
    assert settings.runs_dir == settings.workspace_root / "runs"
    assert settings.rag_dir == PROJECT_ROOT / "data" / "rag"
    assert settings.chroma_dir == PROJECT_ROOT / "data" / "chroma"


def test_auto_ids_share_allocator_but_explicit_id_is_preserved(tmp_path, monkeypatch, capsys):
    """CLI 和蓝图入口同秒运行不复用自动目录，显式 ID 仍按原值处理。"""
    from afsim_lg.application import runs
    from afsim_lg.blueprint import deploy_blueprint

    monkeypatch.setenv("AFSIM_RUNS_DIR", str(tmp_path))
    monkeypatch.setattr(runs, "new_run_id", lambda prefix: f"{prefix}-20261212-010101")

    def invoke(*options):
        assert cli.main(["laydown", " ", *options]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["error_code"] == "EMPTY_INPUT"
        return result["run_id"]

    first = invoke("--format", "blueprint")
    second = deploy_blueprint(" ", mode="laydown")["run_id"]
    third = invoke("--format", "blueprint")
    assert len({first, second, third}) == 3
    for name in (first, second, third):
        assert name.startswith("blueprint-20261212-010101")
        assert (tmp_path / name / "manifest.json").is_file()
    assert invoke("--run-id", "explicit") == "explicit"
    assert invoke("--run-id", "explicit") == "explicit"


def test_relative_paths_resolve_from_project_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AFSIM_HOME", "runtime/afsim")
    monkeypatch.setenv("AFSIM_BIN", "runtime/bin")
    monkeypatch.setenv("AFSIM_CORPUS_ROOT", "knowledge/corpus")
    monkeypatch.setenv("AFSIM_REFERENCES_DIR", "knowledge/references")
    monkeypatch.setenv("AFSIM_WORKSPACE_DIR", "artifacts/work")
    monkeypatch.setenv("AFSIM_RUNS_DIR", "artifacts/runs")
    monkeypatch.setenv("AFSIM_RAG_DIR", "artifacts/rag")
    monkeypatch.setenv("AFSIM_CHROMA_DIR", "artifacts/chroma")

    settings = get_settings()

    assert settings.afsim_home == PROJECT_ROOT / "runtime" / "afsim"
    assert settings.afsim_bin == PROJECT_ROOT / "runtime" / "bin"
    assert settings.mission_exe == settings.afsim_bin / "mission.exe"
    assert settings.corpus_root == PROJECT_ROOT / "knowledge" / "corpus"
    assert settings.references_root == PROJECT_ROOT / "knowledge" / "references"
    assert settings.workspace_root == PROJECT_ROOT / "artifacts" / "work"
    assert settings.runs_dir == PROJECT_ROOT / "artifacts" / "runs"
    assert settings.rag_dir == PROJECT_ROOT / "artifacts" / "rag"
    assert settings.chroma_dir == PROJECT_ROOT / "artifacts" / "chroma"


def test_gen_script_api_uses_configured_afsim_home(tmp_path, monkeypatch):
    from scripts import gen_script_api

    source = tmp_path / "afsim" / "documentation" / "html" / "docs" / "script"
    source.mkdir(parents=True)
    (source / "index.html").write_text(
        '<dt id="WsfPlatform.CustomMethod">CustomMethod</dt>',
        encoding="utf-8",
    )
    settings = SimpleNamespace(afsim_home=tmp_path / "afsim", project_root=tmp_path)
    monkeypatch.setattr(gen_script_api, "get_settings", lambda: settings)

    gen_script_api.main()

    output = tmp_path / "afsim_lg" / "laydown" / "script_api.py"
    assert output.is_file()
    assert "CustomMethod" in output.read_text(encoding="utf-8")


def test_cli_index_uses_configured_corpus_and_references(tmp_path, monkeypatch):
    from afsim_lg.rag import light, provider

    settings = SimpleNamespace(
        corpus_root=tmp_path / "corpus",
        references_root=tmp_path / "references",
    )
    seen = {}

    def fake_build(base, *, rebuild, backend, references_root):
        seen.update(
            base=base,
            rebuild=rebuild,
            backend=backend,
            references_root=references_root,
        )
        return light.IndexStats(0, 0, 0.0, "fts", str(tmp_path))

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(provider, "build_index", fake_build)

    assert cli.main(["index", "--backend", "fts", "--rebuild"]) == 0
    assert seen == {
        "base": settings.corpus_root,
        "rebuild": True,
        "backend": "fts",
        "references_root": settings.references_root,
    }
