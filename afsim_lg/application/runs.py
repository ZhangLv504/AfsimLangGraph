"""运行工作目录的分配与隔离。"""

from pathlib import Path


MAX_RUN_CANDIDATES = 256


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
