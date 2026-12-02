"""离线编译统一平台资产库：`curated_overlay.json` + `equip_data/` → `platforms.compiled.json`。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from afsim_lg.assets.compiler import (  # noqa: E402
    DEFAULT_COMPILED_PATH,
    DEFAULT_CORPUS_DIR,
    DEFAULT_OVERLAY_PATH,
    CatalogCompileError,
    compile_catalog,
    write_compiled_catalog,
)


def _resolve(raw: str | None, default: Path) -> Path:
    if raw is None:
        return default
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


def main(argv: list[str] | None = None) -> int:
    """编译并校验资产库，可选 `--check` 只校验不写盘。"""
    parser = argparse.ArgumentParser(description="编译统一平台资产库")
    parser.add_argument("--overlay", help="curated_overlay.json 路径")
    parser.add_argument("--corpus", help="equip_data/ 语料目录路径")
    parser.add_argument("--out", help="输出 platforms.compiled.json 路径")
    parser.add_argument(
        "--check", action="store_true", help="只做完整性与绑定校验，不写入输出文件"
    )
    args = parser.parse_args(argv)

    overlay = _resolve(args.overlay, DEFAULT_OVERLAY_PATH)
    corpus = _resolve(args.corpus, DEFAULT_CORPUS_DIR)
    out = _resolve(args.out, DEFAULT_COMPILED_PATH)

    try:
        compiled = compile_catalog(
            overlay_path=overlay, corpus_dir=corpus, require_corpus=True
        )
    except CatalogCompileError as exc:
        print(f"编译校验失败：{exc}", file=sys.stderr)
        return 1

    payload = dict(compiled["summary"])
    if not args.check:
        written = write_compiled_catalog(compiled, out)
        payload["out"] = str(written)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
