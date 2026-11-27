"""RAG 后端共享的稳定块 ID 与元数据。"""

import hashlib

from afsim_lg.rag.chunker import Chunk


def chunk_id(chunk: Chunk) -> str:
    """用“技能:路径:序号”生成稳定 ID，重复建库时覆盖同一块。"""
    key = f"{chunk.skill}:{chunk.path}:{chunk.chunk_index}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def metadata(chunk: Chunk) -> dict:
    """返回 Chroma 与 SQLite 共用的扁平元数据。"""
    return {
        "skill": chunk.skill,
        "path": chunk.path,
        "kind": chunk.kind,
        "heading": chunk.heading,
        "block": chunk.block,
        "chunk_index": chunk.chunk_index,
    }
