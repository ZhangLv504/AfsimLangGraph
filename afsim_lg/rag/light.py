"""轻量 RAG 索引：SQLite FTS5 词法检索 + NumPy/bge-m3 语义检索。"""

import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from afsim_lg.config import get_settings
from afsim_lg.rag.chunker import chunk_skills
from afsim_lg.rag.common import chunk_id, metadata
from afsim_lg.rag.embed import embed_query, embed_texts

SCHEMA_VERSION = 1
ERROR_KINDS = ["ref", "lesson"]
PER_KEYWORD_KIND = 2
ERROR_REF_CHARS = 800
LEXICAL_RE = re.compile(r"WSF_|\bend_[A-Za-z_]+|Unknown|not closed|/afsim|platform_type", re.I)


@dataclass
class IndexStats:
    """一次轻量建库的结果摘要。"""

    chunks: int
    files: int
    seconds: float
    collection: str
    path: str


def _db_path() -> Path:
    return get_settings().rag_dir / "fts5.sqlite3"


def _connect(path: Path | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(path or _db_path())
    connection.row_factory = sqlite3.Row
    return connection


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS chunks (
            rowid INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            skill TEXT NOT NULL,
            path TEXT NOT NULL,
            kind TEXT NOT NULL,
            heading TEXT NOT NULL,
            block TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            document TEXT NOT NULL,
            embedding BLOB NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            skill, path, kind, heading, block, document,
            content='chunks', content_rowid='rowid', tokenize='unicode61'
        );
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """
    )


def _set_meta(connection: sqlite3.Connection, key: str, value: object) -> None:
    connection.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def _meta(connection: sqlite3.Connection, key: str, default=None):
    row = connection.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def _normalized(vector) -> np.ndarray:
    array = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(array))
    return array / norm if norm else array


def _row_metadata(row: sqlite3.Row) -> dict:
    return {
        "skill": row["skill"],
        "path": row["path"],
        "kind": row["kind"],
        "heading": row["heading"],
        "block": row["block"],
        "chunk_index": row["chunk_index"],
    }


def _where(where: dict | None) -> tuple[str, list]:
    if not where:
        return "", []
    allowed = {"skill", "path", "kind", "heading", "block", "chunk_index"}
    clauses: list[str] = []
    params: list = []
    for key, value in where.items():
        if key not in allowed:
            raise ValueError(f"不支持的 RAG 过滤字段：{key}")
        if isinstance(value, dict) and "$in" in value:
            values = list(value["$in"])
            if not values:
                clauses.append("0")
            else:
                clauses.append(f"{key} IN ({','.join('?' for _ in values)})")
                params.extend(values)
        else:
            clauses.append(f"{key} = ?")
            params.append(value)
    return " WHERE " + " AND ".join(clauses), params


def _require_index(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"轻量 RAG 索引不存在：{path}；请先运行 index --backend fts")


def _validate_embedding_model(connection: sqlite3.Connection) -> None:
    indexed_model = _meta(connection, "embed_model")
    current_model = get_settings().embed_model
    if indexed_model != current_model:
        raise ValueError(
            f"索引嵌入模型为 {indexed_model!r}，当前为 {current_model!r}；请重建轻量索引"
        )


def build_index(
    base: Path, rebuild: bool = False, references_root: Path | None = None
) -> IndexStats:
    """切块并写入 SQLite FTS5 与 NumPy 向量。"""
    settings = get_settings()
    path = _db_path()
    started = time.monotonic()
    if rebuild and path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks = chunk_skills(base, references_root=references_root)
    vectors = embed_texts([chunk.embedding_text() for chunk in chunks]) if chunks else []

    with closing(_connect(path)) as connection, connection:
        _ensure_schema(connection)
        for chunk, vector in zip(chunks, vectors):
            meta = metadata(chunk)
            connection.execute(
                """
                INSERT INTO chunks(
                    id, skill, path, kind, heading, block, chunk_index, document, embedding
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    skill=excluded.skill, path=excluded.path, kind=excluded.kind,
                    heading=excluded.heading, block=excluded.block,
                    chunk_index=excluded.chunk_index, document=excluded.document,
                    embedding=excluded.embedding
                """,
                (
                    chunk_id(chunk),
                    meta["skill"],
                    meta["path"],
                    meta["kind"],
                    meta["heading"],
                    meta["block"],
                    meta["chunk_index"],
                    chunk.text,
                    _normalized(vector).tobytes(),
                ),
            )
        connection.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        _set_meta(connection, "schema_version", SCHEMA_VERSION)
        _set_meta(connection, "embed_model", settings.embed_model)
        _set_meta(
            connection,
            "embedding_dim",
            len(vectors[0]) if vectors else 0,
        )
        _set_meta(connection, "chunks", connection.execute("SELECT count(*) FROM chunks").fetchone()[0])
        _set_meta(connection, "built_at", datetime.now().isoformat(timespec="seconds"))
        count = connection.execute("SELECT count(*) FROM chunks").fetchone()[0]

    return IndexStats(
        chunks=count,
        files=len({f"{chunk.skill}/{chunk.path}" for chunk in chunks}),
        seconds=time.monotonic() - started,
        collection="fts5",
        path=str(path),
    )


def search(query: str, k: int = 8, where: dict | None = None) -> list[dict]:
    """用 bge-m3 向量做语义检索，返回与 Chroma 相同的 Hit 结构。"""
    path = _db_path()
    _require_index(path)
    clause, params = _where(where)
    with closing(_connect(path)) as connection, connection:
        _validate_embedding_model(connection)
        rows = connection.execute(
            "SELECT document, skill, path, kind, heading, block, chunk_index, embedding "
            f"FROM chunks{clause}",
            params,
        ).fetchall()
    if not rows:
        return []
    query_vector = _normalized(embed_query(query))
    matrix = np.vstack(
        [np.frombuffer(row["embedding"], dtype=np.float32) for row in rows]
    )
    scores = matrix @ query_vector
    order = np.argsort(-scores, kind="stable")[:k]
    return [
        {
            "document": rows[index]["document"],
            "metadata": _row_metadata(rows[index]),
            "distance": float(1.0 - scores[index]),
        }
        for index in order
    ]


def lexical_search(query: str, k: int = 8, where: dict | None = None) -> list[dict]:
    """用 FTS5 检索错误短语、命令名与类型名。"""
    path = _db_path()
    _require_index(path)
    clause, params = _where(where)
    phrase = '"' + query.replace('"', '""') + '"'
    with closing(_connect(path)) as connection, connection:
        rows = connection.execute(
            """
            SELECT c.document, c.skill, c.path, c.kind, c.heading, c.block,
                   c.chunk_index, bm25(chunks_fts) AS rank
            FROM chunks_fts
            JOIN chunks c ON c.rowid = chunks_fts.rowid
            WHERE chunks_fts MATCH ?
            """
            + clause
            + " ORDER BY rank LIMIT ?",
            [phrase, *params, k],
        ).fetchall()
    return [
        {
            "document": row["document"],
            "metadata": _row_metadata(row),
            "distance": float(row["rank"]),
        }
        for row in rows
    ]


def search_error_refs(keywords: list[str], k: int = 4) -> list[dict]:
    """按关键词在 ref/lesson 块中做 FTS5 字面检索。"""
    if not keywords:
        return []
    path = _db_path()
    _require_index(path)
    hits: list[dict] = []
    seen: set[tuple[str, int]] = set()
    with closing(_connect(path)) as connection, connection:
        for keyword in keywords:
            phrase = '"' + keyword.replace('"', '""') + '"'
            for kind in ERROR_KINDS:
                rows = connection.execute(
                    """
                    SELECT c.document, c.skill, c.path, c.kind, c.heading,
                           c.block, c.chunk_index
                    FROM chunks_fts
                    JOIN chunks c ON c.rowid = chunks_fts.rowid
                    WHERE chunks_fts MATCH ? AND c.kind = ?
                    ORDER BY bm25(chunks_fts)
                    LIMIT ?
                    """,
                    (phrase, kind, PER_KEYWORD_KIND),
                ).fetchall()
                for row in rows:
                    key = (row["path"], row["chunk_index"])
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append(
                        {
                            "document": row["document"][:ERROR_REF_CHARS],
                            "metadata": _row_metadata(row),
                            "keyword": keyword,
                        }
                    )
                    if len(hits) >= k:
                        return hits
    return hits


def is_lexical_query(query: str) -> bool:
    """判断查询是否更像错误短语、命令或类型标识符。"""
    return bool(LEXICAL_RE.search(query))
