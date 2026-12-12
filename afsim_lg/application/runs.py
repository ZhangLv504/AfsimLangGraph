"""运行工作目录的分配与隔离。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable


MAX_RUN_CANDIDATES = 256


def new_run_id(prefix: str = "laydown") -> str:
    """生成秒级运行标识候选，实际占用由 reserve_run_dir 完成。

    Args:
        prefix: 运行目录前缀，默认 `laydown`；蓝图链路传 `blueprint`。
    """
    return f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}"


@dataclass(frozen=True)
class RunContext:
    """一次运行分配到的目录上下文。"""

    run_id: str
    run_dir: Path
    runs_dir: Path


def reserve_run_dir(runs_dir: Path, base: str) -> Path:
    """独占创建服务端生成的运行目录，返回本次占用的路径。

    候选重名时依次追加 -2、-3 等序号。其余文件系统错误直接交给调用方。
    """
    if not base or base in {".", ".."} or Path(base).name != base:
        raise ValueError("运行标识必须是单个目录名")
    runs_dir.mkdir(parents=True, exist_ok=True)
    for index in range(1, MAX_RUN_CANDIDATES + 1):
        name = base if index == 1 else f"{base}-{index}"
        if len(name) > 64:
            raise ValueError("运行标识超过 64 个字符")
        candidate = runs_dir / name
        try:
            # 多个进程也可能共用工作区，排队时即占用，不能先 exists 再创建。
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError("同名运行目录过多，无法分配新目录")


def prepare_run(
    runs_dir: Path,
    *,
    run_id: str | None,
    prefix: str,
    id_factory: Callable[[str], str] | None = None,
) -> RunContext:
    """准备本次运行的工作目录：显式 ID 沿用原路径，否则独占创建新目录。"""
    if run_id:
        run_dir = runs_dir / run_id
    else:
        make_id = id_factory or new_run_id
        run_dir = reserve_run_dir(runs_dir, make_id(prefix))
        run_id = run_dir.name
    (run_dir / "output").mkdir(parents=True, exist_ok=True)
    return RunContext(run_id=run_id, run_dir=run_dir, runs_dir=runs_dir)
