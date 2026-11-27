"""FTS5+NumPy 轻量 RAG 与 provider 切换测试。"""

import json
import sqlite3
from dataclasses import replace

import pytest

from afsim_lg.config import get_settings
from afsim_lg.rag import light, provider


def _corpus(tmp_path):
    base = tmp_path / "corpus"
    skill = base / "afsim-skill"
    (skill / "refs").mkdir(parents=True)
    (skill / "blocks").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# AFSIM Skill\n\nGeneral AFSIM usage.\n", encoding="utf-8")
    (skill / "refs" / "errors-ref.md").write_text(
        "# Errors\n\n### [E003] Mover not closed\n\nClose the mover with end_mover.\n",
        encoding="utf-8",
    )
    (skill / "blocks" / "radar.txt").write_text(
        "sensor radar WSF_RADAR_SENSOR\nend_sensor\n",
        encoding="utf-8",
    )
    return base


def _settings(tmp_path, *, embed_model="bge-m3", backend="fts"):
    return replace(
        get_settings(),
        rag_dir=tmp_path / "rag",
        embed_model=embed_model,
        rag_backend=backend,
    )


def _fake_embeddings(texts):
    return [[1.0, 0.0] if "Mover not closed" in text else [0.0, 1.0] for text in texts]


@pytest.fixture
def light_index(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(light, "get_settings", lambda: settings)
    monkeypatch.setattr(light, "embed_texts", _fake_embeddings)
    monkeypatch.setattr(light, "embed_query", lambda query: [1.0, 0.0])
    stats = light.build_index(_corpus(tmp_path), rebuild=True)
    return settings, stats


def test_build_creates_fts_and_vector_index(light_index):
    settings, stats = light_index

    assert stats.chunks == 3
    assert stats.files == 3
    with sqlite3.connect(settings.rag_dir / "fts5.sqlite3") as connection:
        assert connection.execute("SELECT count(*) FROM chunks").fetchone()[0] == 3
        assert connection.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 3
        meta = dict(connection.execute("SELECT key, value FROM meta"))
    assert json.loads(meta["schema_version"]) == 1
    assert json.loads(meta["embed_model"]) == "bge-m3"
    assert json.loads(meta["embedding_dim"]) == 2


def test_semantic_search_ranks_and_filters(light_index):
    hits = light.search("Mover not closed", k=3)

    assert hits[0]["metadata"]["path"] == "refs/errors-ref.md"
    assert hits[0]["distance"] == pytest.approx(0.0)
    assert [hit["metadata"]["path"] for hit in hits[1:]] == [
        "blocks/radar.txt",
        "SKILL.md",
    ]

    filtered = light.search("radar", k=3, where={"kind": "ref"})
    assert [hit["metadata"]["kind"] for hit in filtered] == ["ref"]


def test_lexical_search_matches_error_phrase(light_index):
    hits = light.lexical_search("Mover not closed", k=3)

    assert hits
    assert hits[0]["metadata"]["path"] == "refs/errors-ref.md"
    assert "Mover not closed" in hits[0]["document"]


def test_error_refs_dedupe_and_keep_keyword(light_index):
    hits = light.search_error_refs(["Mover not closed", "Mover not closed"], k=4)

    assert len(hits) == 1
    assert hits[0]["keyword"] == "Mover not closed"
    assert hits[0]["metadata"]["kind"] == "ref"


def test_rebuild_drops_stale_chunks(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(light, "get_settings", lambda: settings)
    monkeypatch.setattr(light, "embed_texts", _fake_embeddings)
    base = _corpus(tmp_path)
    light.build_index(base, rebuild=True)
    (base / "afsim-skill" / "blocks" / "radar.txt").unlink()

    stats = light.build_index(base, rebuild=True)

    assert stats.chunks == 2
    with sqlite3.connect(settings.rag_dir / "fts5.sqlite3") as connection:
        assert connection.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 2


def test_embedding_model_mismatch_requires_rebuild(light_index, monkeypatch):
    settings, _ = light_index
    changed = replace(settings, embed_model="other-embed")
    monkeypatch.setattr(light, "get_settings", lambda: changed)

    with pytest.raises(ValueError, match="索引嵌入模型"):
        light.search("radar")


def test_provider_dispatches_explicit_backend(tmp_path, monkeypatch):
    settings = _settings(tmp_path, backend="chroma")
    monkeypatch.setattr(provider, "get_settings", lambda: settings)
    monkeypatch.setattr(light, "search", lambda query, k, where: [{"backend": "fts"}])
    from afsim_lg.rag import index

    monkeypatch.setattr(index, "search", lambda query, k, where: [{"backend": "chroma"}])

    assert provider.search("radar", backend="fts") == [{"backend": "fts"}]
    assert provider.search("radar", backend="chroma") == [{"backend": "chroma"}]
    assert provider.search("radar") == [{"backend": "chroma"}]


def test_provider_rejects_unknown_backend(tmp_path, monkeypatch):
    settings = _settings(tmp_path, backend="unknown")
    monkeypatch.setattr(provider, "get_settings", lambda: settings)

    with pytest.raises(ValueError, match="AFSIM_RAG_BACKEND"):
        provider.backend_name()
