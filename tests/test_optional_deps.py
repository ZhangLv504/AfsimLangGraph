"""可选依赖门禁：没有检索栈时，入口与主线仍必须可导入、可生成。

检索（chromadb）只服务 `index` / `search` 与行为片段的写法参考，不属于 core。
这里用子进程把 `chromadb` 置空，模拟「只装 core」的机器——放在同一进程里做
会污染 `sys.modules`，影响后续用例。
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(code: str) -> subprocess.CompletedProcess:
    """在项目根目录用当前解释器执行一段代码。"""
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_entries_import_without_chromadb():
    """阻断 chromadb 后，CLI、部署态与蓝图入口仍可导入。"""
    result = _run(
        "import sys; sys.modules['chromadb'] = None; "
        "import afsim_lg.cli, afsim_lg.laydown.build, afsim_lg.blueprint; "
        "print('ok')"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_entries_import_without_pyside6():
    """GUI 是可选依赖，未安装 PySide6 时核心入口仍可导入。"""
    result = _run(
        "import sys; sys.modules['PySide6'] = None; "
        "import afsim_lg.cli, afsim_lg.laydown.build, afsim_lg.blueprint; "
        "print('ok')"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_behavior_reference_degrades_without_chromadb():
    """检索不可用时行为参考退化为空串，而不是让生成失败。"""
    result = _run(
        "import os, sys; os.environ['AFSIM_RAG_BACKEND'] = 'chroma'; "
        "sys.modules['chromadb'] = None; "
        "from afsim_lg.laydown.behavior import _reference_hits; "
        "print(repr(_reference_hits('红方雷达开机')))"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "''"


def test_behavior_reference_degrades_without_rag_dependencies():
    """FTS5 后端缺少 NumPy 时也不能阻断行为生成入口。"""
    result = _run(
        "import os, sys; os.environ['AFSIM_RAG_BACKEND'] = 'fts'; "
        "sys.modules['numpy'] = None; "
        "from afsim_lg.laydown.behavior import _reference_hits; "
        "print(repr(_reference_hits('红方雷达开机')))"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "''"
