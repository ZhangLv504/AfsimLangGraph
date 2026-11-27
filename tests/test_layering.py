"""分层契约：用 import-linter 把"谁能依赖谁"变成可执行断言。

契约内容在 `pyproject.toml` 的 `[tool.importlinter]`。没有这一步时它只是配置，
装不装、跑不跑都没人知道；这里把它接进默认测试，未安装时跳过而不是失败。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXE = Path(sys.executable).with_name("lint-imports.exe" if os.name == "nt" else "lint-imports")

pytestmark = pytest.mark.skipif(
    not EXE.exists(), reason="未安装 import-linter（可选 dev 依赖）"
)


def test_import_contracts_hold():
    """检索层不得依赖生成链路；其余契约在 S5 拆层后追加。"""
    result = subprocess.run(
        [str(EXE)], cwd=ROOT, capture_output=True, text=True, timeout=180
    )
    assert result.returncode == 0, result.stdout + result.stderr
