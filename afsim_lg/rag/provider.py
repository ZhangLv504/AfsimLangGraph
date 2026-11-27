"""RAG 后端提供方：默认实现可切换，调用方不依赖 Chroma 或 SQLite 细节。"""

from pathlib import Path

from afsim_lg.config import get_settings

ERROR_KINDS = ["ref", "lesson"]
PER_KEYWORD_KIND = 2
MAX_REFS = 4
ERROR_REF_CHARS = 800


def backend_name() -> str:
    """返回当前配置的检索后端。"""
    backend = get_settings().rag_backend
    if backend not in {"fts", "chroma"}:
        raise ValueError(f"未知 AFSIM_RAG_BACKEND：{backend}")
    return backend


def build_index(
    base: Path,
    rebuild: bool = False,
    backend: str | None = None,
    references_root: Path | None = None,
):
    """按指定后端建库；未指定时使用配置。"""
    selected = backend or backend_name()
    if selected == "fts":
        from afsim_lg.rag.light import build_index as build

        return build(base, rebuild=rebuild, references_root=references_root)
    if selected == "chroma":
        from afsim_lg.rag.index import build_index as build

        return build(base, rebuild=rebuild, references_root=references_root)
    raise ValueError(f"未知 RAG 后端：{selected}")


def search(
    query: str, k: int = 8, where: dict | None = None, backend: str | None = None
) -> list[dict]:
    """语义检索；FTS5 后端内部仍用同一套 bge-m3 向量。"""
    selected = backend or backend_name()
    if selected == "fts":
        from afsim_lg.rag.light import search as search_fts

        return search_fts(query, k=k, where=where)
    if selected == "chroma":
        from afsim_lg.rag.index import search as search_chroma

        return search_chroma(query, k=k, where=where)
    raise ValueError(f"未知 RAG 后端：{selected}")


def lexical_search(
    query: str, k: int = 8, where: dict | None = None, backend: str | None = None
) -> list[dict]:
    """词法检索；Chroma 没有 FTS5 时回退到语义检索。"""
    selected = backend or backend_name()
    if selected == "fts":
        from afsim_lg.rag.light import lexical_search as search_fts

        return search_fts(query, k=k, where=where)
    return search(query, k=k, where=where, backend="chroma")


def is_lexical_query(query: str, backend: str | None = None) -> bool:
    """判断 CLI 查询是否应优先走错误/命令/类型词法检索。"""
    selected = backend or backend_name()
    if selected != "fts":
        return False
    from afsim_lg.rag.light import is_lexical_query as looks_lexical

    return looks_lexical(query)


def search_error_refs(
    keywords: list[str], k: int = MAX_REFS, backend: str | None = None
) -> list[dict]:
    """检索 ref/lesson；FTS5 用 MATCH，Chroma 用 where_document.contains。"""
    if not keywords:
        return []
    selected = backend or backend_name()
    if selected == "fts":
        from afsim_lg.rag.light import search_error_refs as search_fts

        return search_fts(keywords, k=k)
    if selected != "chroma":
        raise ValueError(f"未知 RAG 后端：{selected}")

    from afsim_lg.rag.index import get_collection

    collection = get_collection(create=False)
    hits: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for keyword in keywords:
        for kind in ERROR_KINDS:
            result = collection.get(
                where={"kind": kind},
                where_document={"$contains": keyword},
                include=["documents", "metadatas"],
                limit=PER_KEYWORD_KIND,
            )
            documents = result.get("documents") or []
            metadatas = result.get("metadatas") or []
            for document, meta in zip(documents, metadatas):
                key = (meta["path"], meta.get("chunk_index", 0))
                if key in seen:
                    continue
                seen.add(key)
                hits.append(
                    {
                        "document": document[:ERROR_REF_CHARS],
                        "metadata": meta,
                        "keyword": keyword,
                    }
                )
                if len(hits) >= k:
                    return hits
    return hits
