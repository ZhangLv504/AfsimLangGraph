"""存量运行目录同步：把 `workspace/runs/` 的历史方案幂等导入数据库。

设计口径：
- 只扫包含 `manifest.json` 的目录（与 `ui_data.recent_runs` 的判定一致）；
- 按 `manifest.json` 的修改时间倒序，`limit` 控制单次导入量，避免几千个
  历史目录一次全量解析把服务卡住；
- `run_id` 是幂等键。已导入且 `updated_at` 不早于 manifest 修改时间时跳过，
  重复调用结果稳定；`force=True` 用于强制重建索引。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from afsim_lg.db.models import Scenario
from afsim_lg.db.repository import payload_from_run, upsert_scenario

MAX_ERRORS = 10


def _utc_naive(epoch_seconds: float) -> datetime:
    """文件系统 mtime → 朴素 UTC，与数据库时间戳同一口径。"""
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).replace(tzinfo=None)


def scan_runs(runs_dir: str | Path, *, limit: int = 200) -> list[Path]:
    """按 manifest 修改时间倒序挑出待同步目录。

    Args:
        runs_dir: `workspace/runs/`。
        limit: 最多返回多少个目录；<=0 表示不限制。

    Returns:
        运行目录列表（新 → 旧）。
    """
    root = Path(runs_dir)
    if not root.is_dir():
        return []
    candidates: list[tuple[float, Path]] = []
    for path in root.iterdir():
        if not path.is_dir():
            continue
        manifest = path / "manifest.json"
        if not manifest.is_file():
            continue
        try:
            candidates.append((manifest.stat().st_mtime, path))
        except OSError:
            continue
    candidates.sort(key=lambda item: item[0], reverse=True)
    paths = [path for _mtime, path in candidates]
    return paths[:limit] if limit > 0 else paths


def sync_runs(
    session: Session,
    runs_dir: str | Path,
    *,
    limit: int = 200,
    force: bool = False,
) -> dict:
    """把历史运行目录导入数据库。

    Args:
        session: 数据库会话（由调用方提交）。
        runs_dir: `workspace/runs/`。
        limit: 单次最多处理多少个目录。
        force: 是否忽略已导入判定。

    Returns:
        `{scanned, imported, skipped, failed, errors}`；errors 最多保留 10 条。
    """
    directories = scan_runs(runs_dir, limit=limit)
    known = {
        run_id: updated_at
        for run_id, updated_at in session.execute(
            select(Scenario.run_id, Scenario.updated_at)
        ).all()
    }
    stats = {
        "scanned": len(directories),
        "imported": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
    }
    for path in directories:
        manifest = path / "manifest.json"
        try:
            mtime = manifest.stat().st_mtime
        except OSError:
            stats["failed"] += 1
            continue
        previous = known.get(path.name)
        if not force and previous is not None:
            # updated_at 存的是朴素 UTC，manifest mtime 是 epoch 秒，先统一再比较
            if previous >= _utc_naive(mtime):
                stats["skipped"] += 1
                continue
        try:
            payload = payload_from_run(path)
            if payload is None:
                stats["failed"] += 1
                if len(stats["errors"]) < MAX_ERRORS:
                    stats["errors"].append(f"{path.name}: manifest 无法解析")
                continue
            upsert_scenario(session, payload)
        except Exception as exc:  # noqa: BLE001 - 单个目录失败不能中断整批同步
            stats["failed"] += 1
            if len(stats["errors"]) < MAX_ERRORS:
                stats["errors"].append(f"{path.name}: {type(exc).__name__}: {exc}")
            continue
        stats["imported"] += 1
    return stats
