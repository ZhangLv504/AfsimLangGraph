"""评测 RAG 标注查询集，输出 recall@k 与 MRR 报告。"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from afsim_lg.config import get_settings

DEFAULT_QUERIES = ROOT / "tests" / "rag" / "queries.json"


def _load_backend(backend: str):
    if backend not in {"chroma", "fts"}:
        raise ValueError(f"未知 RAG 后端：{backend}")
    from afsim_lg.rag.provider import search, search_error_refs

    return (
        lambda query, k, where=None: search(query, k=k, where=where, backend=backend),
        lambda keywords, k: search_error_refs(keywords, k=k, backend=backend),
    )


def _first_match(hits: list[dict], query: dict) -> int | None:
    for rank, hit in enumerate(hits, start=1):
        if query["category"] == "error":
            document = hit.get("document", "").lower()
            if any(token.lower() in document for token in query["expected_tokens"]):
                return rank
        else:
            path = hit.get("metadata", {}).get("path")
            if path in query["expected_paths"]:
                return rank
    return None


def evaluate(backend: str, queries: list[dict], semantic_k: int, error_k: int) -> dict:
    search, search_error_refs = _load_backend(backend)
    results = []
    for query in queries:
        if query["category"] == "error":
            hits = search_error_refs(query["keywords"], k=error_k)
        else:
            hits = search(query["query"], k=semantic_k)
        rank = _first_match(hits, query)
        results.append(
            {
                "id": query["id"],
                "category": query["category"],
                "matched": rank is not None,
                "rank": rank,
                "reciprocal_rank": 1.0 / rank if rank else 0.0,
                "hits": [
                    {
                        "path": hit.get("metadata", {}).get("path"),
                        "kind": hit.get("metadata", {}).get("kind"),
                        "distance": hit.get("distance"),
                        "keyword": hit.get("keyword"),
                    }
                    for hit in hits
                ],
            }
        )

    summary = {}
    for category in ("error", "semantic"):
        rows = [row for row in results if row["category"] == category]
        summary[category] = {
            "queries": len(rows),
            "matched": sum(row["matched"] for row in rows),
            "recall_at_k": sum(row["matched"] for row in rows) / len(rows),
            "mrr_at_k": sum(row["reciprocal_rank"] for row in rows) / len(rows),
        }
    return {"backend": backend, "summary": summary, "results": results}


def _write_report(out_dir: Path, report: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        f"# RAG 检索评测：{report['backend']}",
        "",
        f"- 时间：{report['generated_at']}",
        f"- 查询集：{report['queries_path']}",
        f"- semantic k：{report['semantic_k']}",
        f"- error k：{report['error_k']}",
        "",
        "| 类别 | 查询数 | 命中数 | recall@k | MRR@k |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for category in ("error", "semantic"):
        row = report["summary"][category]
        lines.append(
            f"| {category} | {row['queries']} | {row['matched']} | "
            f"{row['recall_at_k']:.4f} | {row['mrr_at_k']:.4f} |"
        )
    lines.extend(["", "## 未命中", ""])
    missed = [row for row in report["results"] if not row["matched"]]
    lines.extend(f"- {row['id']}（{row['category']}）" for row in missed)
    if not missed:
        lines.append("- 无")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("chroma", "fts"), default="chroma")
    parser.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    parser.add_argument("--semantic-k", type=int)
    parser.add_argument("--error-k", type=int)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    settings = get_settings()
    queries_path = args.queries
    if not queries_path.is_absolute():
        queries_path = settings.project_root / queries_path
    payload = json.loads(queries_path.read_text(encoding="utf-8"))
    semantic_k = args.semantic_k or payload["semantic_k"]
    error_k = args.error_k or payload["error_k"]
    report = evaluate(args.backend, payload["queries"], semantic_k, error_k)
    out_dir = args.out or settings.workspace_root / "rag" / (
        f"{datetime.now():%Y%m%d-%H%M%S}-{args.backend}"
    )
    if not out_dir.is_absolute():
        out_dir = settings.project_root / out_dir
    report.update(
        {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "queries_path": str(queries_path.resolve()),
            "semantic_k": semantic_k,
            "error_k": error_k,
        }
    )
    _write_report(out_dir, report)
    print(json.dumps({"summary": report["summary"], "report": str(out_dir)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
