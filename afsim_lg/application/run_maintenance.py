"""运行目录空间统计与安全归档（S4-1，纯标准库实现）。

约束（与 `lint-imports` 一致）：本模块属于应用层，只依赖标准库，不依赖 `db` /
`web` / `viz`。入口层（CLI）负责从数据库计算受保护运行标识并注入
`protected_run_ids`（收藏方案、未结束任务、文档关联运行等）。

安全口径：
- 扫描与预览全程只读，不创建/删除任何文件；
- 默认归档为「打包 zip 到独立归档目录 → 校验 zip → 再移除源目录」，绝不静默删除；
- 归档前必须显式 `confirm=True`（CLI 对应 `--yes`），且候选目录必须在运行根目录
  的直接子目录内、非符号链接，拒绝任何越界路径；
- 受保护运行标识（在库收藏方案/活跃任务）永不出现在候选列表中。
"""

from __future__ import annotations

import os
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

# 预览中默认展示的 Top 目录数量
DEFAULT_TOP_N = 10


@dataclass(frozen=True)
class RunDirUsage:
    """单个运行目录的只读占用统计。"""

    run_id: str
    path: str
    size_bytes: int
    file_count: int
    modified_at: str
    modified_ts: float
    has_manifest: bool


@dataclass(frozen=True)
class RunDiskUsageReport:
    """运行根目录的只读占用报告。"""

    runs_dir: str
    exists: bool
    generated_at: str
    total_dirs: int
    total_bytes: int
    total_files: int
    top_by_size: list[RunDirUsage] = field(default_factory=list)
    top_by_date: list[RunDirUsage] = field(default_factory=list)


@dataclass(frozen=True)
class SkippedRun:
    """未纳入归档的目录及原因。"""

    run_id: str
    reason: str
    size_bytes: int = 0


@dataclass(frozen=True)
class ArchivePlan:
    """归档干跑预览（只读计算，不产生任何写盘操作）。"""

    runs_dir: str
    archive_dir: str
    generated_at: str
    dry_run: bool = True
    candidate_count: int = 0
    candidate_bytes: int = 0
    candidates: list[RunDirUsage] = field(default_factory=list)
    skipped: list[SkippedRun] = field(default_factory=list)
    protected_run_ids: list[str] = field(default_factory=list)
    older_than_days: int | None = None
    keep_latest: int = 0
    require_manifest: bool = True


@dataclass(frozen=True)
class ArchiveResult:
    """归档执行结果。"""

    archive_path: str | None = None
    archive_bytes: int = 0
    archived_run_ids: list[str] = field(default_factory=list)
    archived_bytes: int = 0
    failed: list[dict[str, str]] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _now_ts(now: datetime | float | None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return now.timestamp()
    return float(now)


def validate_run_id(run_id: str) -> str:
    """校验运行标识为单个安全目录名，拒绝路径穿越与分隔符。"""
    value = str(run_id)
    if (
        not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or "\x00" in value
        or ":" in value
        or Path(value).name != value
    ):
        raise ValueError(f"非法运行标识：{run_id!r}")
    return value


def _dir_stats(root: Path) -> tuple[int, int]:
    """递归统计目录字节数与文件数；跳过符号链接并忽略无权限项。"""
    total_bytes = 0
    file_count = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            file_count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total_bytes, file_count


def _usage_for_dir(run_dir: Path, run_id: str) -> RunDirUsage:
    st = run_dir.stat()
    size_bytes, file_count = _dir_stats(run_dir)
    return RunDirUsage(
        run_id=run_id,
        path=str(run_dir),
        size_bytes=size_bytes,
        file_count=file_count,
        modified_at=_iso_utc(st.st_mtime),
        modified_ts=float(st.st_mtime),
        has_manifest=(run_dir / "manifest.json").is_file(),
    )


def _scan_usages(runs_root: Path) -> list[RunDirUsage]:
    """只读扫描运行根目录的直接子目录（跳过符号链接与普通文件）。"""
    if not runs_root.is_dir():
        return []
    usages: list[RunDirUsage] = []
    try:
        children = sorted(runs_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for child in children:
        try:
            if child.is_symlink() or not child.is_dir():
                continue
            resolved = child.resolve()
            # 越界保护：只有运行根目录的直接子目录才是候选运行目录
            if resolved.parent != runs_root:
                continue
            usages.append(_usage_for_dir(child, child.name))
        except OSError:
            continue
    return usages


def scan_runs_dir(
    runs_dir: str | Path,
    *,
    top_n: int = DEFAULT_TOP_N,
    now: datetime | float | None = None,
) -> RunDiskUsageReport:
    """只读统计运行目录总数、总占用字节与按大小/日期排序的 Top 目录。"""
    runs_root = Path(runs_dir).resolve()
    usages = _scan_usages(runs_root)
    limit = max(0, int(top_n))
    by_size = sorted(usages, key=lambda u: (-u.size_bytes, u.run_id))
    by_date = sorted(usages, key=lambda u: (-u.modified_ts, u.run_id))
    return RunDiskUsageReport(
        runs_dir=str(runs_root),
        exists=runs_root.is_dir(),
        generated_at=_iso_utc(_now_ts(now)),
        total_dirs=len(usages),
        total_bytes=sum(u.size_bytes for u in usages),
        total_files=sum(u.file_count for u in usages),
        top_by_size=by_size[:limit] if limit else [],
        top_by_date=by_date[:limit] if limit else [],
    )


# --------------------------------------------------------------------------- #
# 归档干跑预览
# --------------------------------------------------------------------------- #
def _resolve_archive_dir(runs_root: Path, archive_dir: str | Path | None) -> Path:
    target = (
        Path(archive_dir)
        if archive_dir is not None
        else runs_root.parent / "archive"
    )
    resolved = target.resolve()
    if resolved == runs_root or runs_root in resolved.parents:
        raise ValueError("归档目录不得位于运行根目录之内")
    return resolved


def plan_archive(
    runs_dir: str | Path,
    *,
    protected_run_ids: Iterable[str] = (),
    run_ids: Iterable[str] | None = None,
    older_than_days: int | None = None,
    keep_latest: int = 0,
    require_manifest: bool = True,
    archive_dir: str | Path | None = None,
    now: datetime | float | None = None,
) -> ArchivePlan:
    """计算归档干跑预览：明确列出受影响目录、预计释放空间与被保护/跳过的原因。

    全程只读，不创建归档目录、不写文件、不删除目录。
    """
    runs_root = Path(runs_dir).resolve()
    archive_root = _resolve_archive_dir(runs_root, archive_dir)
    if older_than_days is not None and int(older_than_days) < 0:
        raise ValueError("older_than_days 不能为负数")
    keep_n = max(0, int(keep_latest))
    protected = {str(item).strip() for item in protected_run_ids if str(item).strip()}
    now_ts = _now_ts(now)
    skipped: list[SkippedRun] = []

    all_usages = {u.run_id: u for u in _scan_usages(runs_root)}
    if run_ids is not None:
        pool: list[RunDirUsage] = []
        seen: set[str] = set()
        for raw in run_ids:
            try:
                run_id = validate_run_id(raw)
            except ValueError:
                skipped.append(SkippedRun(run_id=str(raw), reason="非法运行标识（已拒绝）"))
                continue
            if run_id in seen:
                continue
            seen.add(run_id)
            usage = all_usages.get(run_id)
            if usage is None:
                candidate_path = runs_root / run_id
                reason = (
                    "目标为符号链接（已跳过）"
                    if candidate_path.is_symlink()
                    else "目录不存在或不是运行根目录的直接子目录"
                )
                skipped.append(SkippedRun(run_id=run_id, reason=reason))
                continue
            pool.append(usage)
    else:
        pool = list(all_usages.values())

    kept_ids: set[str] = set()
    if keep_n > 0:
        # keep_latest 只在受保护与（要求 manifest 时）缺 manifest 之外的候选池中
        # 保留最近 N 个目录，避免未完成/收藏目录挤占保留名额
        keep_pool = [
            usage
            for usage in pool
            if usage.run_id not in protected
            and (not require_manifest or usage.has_manifest)
        ]
        newest = sorted(keep_pool, key=lambda u: (-u.modified_ts, u.run_id))[:keep_n]
        kept_ids = {u.run_id for u in newest}

    candidates: list[RunDirUsage] = []
    cutoff = (
        now_ts - float(older_than_days) * 86400.0
        if older_than_days is not None
        else None
    )
    for usage in sorted(pool, key=lambda u: u.run_id):
        if usage.run_id in protected:
            skipped.append(
                SkippedRun(
                    run_id=usage.run_id,
                    reason="受保护：收藏方案或仍在运行任务关联目录",
                    size_bytes=usage.size_bytes,
                )
            )
            continue
        if usage.run_id in kept_ids:
            skipped.append(
                SkippedRun(
                    run_id=usage.run_id,
                    reason=f"保留最近 {keep_n} 个目录",
                    size_bytes=usage.size_bytes,
                )
            )
            continue
        if require_manifest and not usage.has_manifest:
            skipped.append(
                SkippedRun(
                    run_id=usage.run_id,
                    reason="缺少 manifest.json（未完成或非方案运行目录）",
                    size_bytes=usage.size_bytes,
                )
            )
            continue
        if cutoff is not None and usage.modified_ts > cutoff:
            skipped.append(
                SkippedRun(
                    run_id=usage.run_id,
                    reason=f"未超过 {older_than_days} 天",
                    size_bytes=usage.size_bytes,
                )
            )
            continue
        candidates.append(usage)

    candidates.sort(key=lambda u: (u.modified_ts, u.run_id))
    skipped.sort(key=lambda s: (s.run_id, s.reason))
    return ArchivePlan(
        runs_dir=str(runs_root),
        archive_dir=str(archive_root),
        generated_at=_iso_utc(now_ts),
        dry_run=True,
        candidate_count=len(candidates),
        candidate_bytes=sum(u.size_bytes for u in candidates),
        candidates=candidates,
        skipped=skipped,
        protected_run_ids=sorted(protected),
        older_than_days=older_than_days,
        keep_latest=keep_n,
        require_manifest=require_manifest,
    )


# --------------------------------------------------------------------------- #
# 归档执行
# --------------------------------------------------------------------------- #
def _unique_archive_path(archive_root: Path, now_ts: float) -> Path:
    stamp = datetime.fromtimestamp(now_ts).strftime("%Y%m%d-%H%M%S")
    base = archive_root / f"runs-archive-{stamp}"
    candidate = base.with_suffix(".zip")
    index = 2
    while candidate.exists():
        candidate = archive_root / f"runs-archive-{stamp}-{index}.zip"
        index += 1
    return candidate


def _validate_candidate_path(runs_root: Path, run_id: str) -> Path:
    """归档执行前的越界与符号链接复检。"""
    clean_id = validate_run_id(run_id)
    path = runs_root / clean_id
    if path.is_symlink():
        raise ValueError(f"运行目录 {clean_id} 为符号链接，拒绝归档")
    if not path.is_dir():
        raise ValueError(f"运行目录 {clean_id} 不存在")
    resolved = path.resolve()
    if resolved.parent != runs_root:
        raise ValueError(f"运行目录 {clean_id} 越出运行根目录，拒绝归档")
    return path


def _write_zip(
    runs_root: Path,
    candidates: list[RunDirUsage],
    temp_path: Path,
) -> None:
    """把候选运行目录写入临时 zip（不含外部符号链接）。"""
    with zipfile.ZipFile(
        temp_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        strict_timestamps=False,
    ) as zf:
        for usage in sorted(candidates, key=lambda u: u.run_id):
            run_dir = _validate_candidate_path(runs_root, usage.run_id)
            for root, dirs, files in os.walk(run_dir, followlinks=False):
                root_path = Path(root)
                # 跳过符号链接目录，避免越界收集或破坏归档完整性
                dirs[:] = sorted(
                    d for d in dirs if not (root_path / d).is_symlink()
                )
                rel_dir = root_path.relative_to(run_dir).as_posix()
                arc_dir = (
                    usage.run_id if rel_dir == "." else f"{usage.run_id}/{rel_dir}"
                )
                zf.writestr(f"{arc_dir}/", "")
                for filename in sorted(files):
                    file_path = root_path / filename
                    if file_path.is_symlink():
                        continue
                    zf.write(file_path, f"{arc_dir}/{filename}")


def archive_runs(
    plan: ArchivePlan,
    *,
    confirm: bool = False,
    archive_dir: str | Path | None = None,
    now: datetime | float | None = None,
) -> ArchiveResult:
    """按干跑预览把候选目录打包为 zip、校验后再安全移除源目录。

    绝不静默删除：必须显式 `confirm=True`；zip 写入临时文件并校验成功后才替换为
    正式归档，随后才删除已归档的源目录；若任一候选状态在预览后发生变化，整体
    中止且不写盘、不删除。
    """
    if not confirm:
        raise ValueError("归档需要人工确认（confirm=True），请先查看干跑预览")
    runs_root = Path(plan.runs_dir).resolve()
    archive_root = _resolve_archive_dir(
        runs_root, archive_dir if archive_dir is not None else plan.archive_dir
    )
    if not plan.candidates:
        return ArchiveResult()

    # 执行前复检：越界/符号链接/受保护项/状态变化都整体中止，保证与预览一致
    protected = set(plan.protected_run_ids)
    checked: list[tuple[RunDirUsage, Path]] = []
    for usage in plan.candidates:
        if usage.run_id in protected:
            raise ValueError(f"运行目录 {usage.run_id} 已被标记为受保护，请重新预览")
        path = _validate_candidate_path(runs_root, usage.run_id)
        if not (path / "manifest.json").is_file() and plan.require_manifest:
            raise ValueError(f"运行目录 {usage.run_id} 缺少 manifest.json，请重新预览")
        checked.append((usage, path))

    archive_root.mkdir(parents=True, exist_ok=True)
    final_path = _unique_archive_path(archive_root, _now_ts(now))
    temp_path = archive_root / f".{final_path.name}.tmp"
    try:
        _write_zip(runs_root, plan.candidates, temp_path)
        with zipfile.ZipFile(temp_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise OSError(f"归档校验失败：{bad_member}")
        os.replace(temp_path, final_path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    archived_ids: list[str] = []
    archived_bytes = 0
    failed: list[dict[str, str]] = []
    for usage, path in checked:
        try:
            # 再次确认目标仍是运行根目录下的直接目录且非符号链接
            current = _validate_candidate_path(runs_root, usage.run_id)
            shutil.rmtree(current)
        except Exception as exc:  # noqa: BLE001 - 删除失败需要如实记录，不掩盖已归档事实
            failed.append(
                {
                    "run_id": usage.run_id,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            continue
        archived_ids.append(usage.run_id)
        archived_bytes += usage.size_bytes

    return ArchiveResult(
        archive_path=str(final_path),
        archive_bytes=final_path.stat().st_size if final_path.exists() else 0,
        archived_run_ids=archived_ids,
        archived_bytes=archived_bytes,
        failed=failed,
    )


# --------------------------------------------------------------------------- #
# 文本渲染（CLI 人类可读输出）
# --------------------------------------------------------------------------- #
def _fmt_bytes(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0 or unit == "TiB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def format_usage_report(report: RunDiskUsageReport) -> str:
    """把磁盘占用报告渲染为中文文本。"""
    lines = [
        f"运行目录：{report.runs_dir}",
        f"统计时间：{report.generated_at}",
    ]
    if not report.exists:
        lines.append("运行根目录不存在，暂无运行目录可统计。")
        return "\n".join(lines)
    lines.append(
        f"目录总数：{report.total_dirs}，总占用：{report.total_bytes} 字节"
        f"（{_fmt_bytes(report.total_bytes)}），文件数：{report.total_files}"
    )
    lines.append("占用最大的目录（Top）：")
    if not report.top_by_size:
        lines.append("  （无）")
    for idx, item in enumerate(report.top_by_size, 1):
        lines.append(
            f"  {idx}. {item.run_id}  {_fmt_bytes(item.size_bytes)}"
            f"（{item.size_bytes} 字节，{item.file_count} 个文件，修改于 {item.modified_at}）"
        )
    lines.append("最近修改的目录（Top）：")
    if not report.top_by_date:
        lines.append("  （无）")
    for idx, item in enumerate(report.top_by_date, 1):
        lines.append(
            f"  {idx}. {item.run_id}  {item.modified_at}"
            f"（{_fmt_bytes(item.size_bytes)}）"
        )
    return "\n".join(lines)


def format_archive_plan(plan: ArchivePlan) -> str:
    """把归档干跑预览渲染为中文文本。"""
    lines = [
        f"归档干跑预览（只读，未写盘）：运行根目录 {plan.runs_dir}",
        f"目标归档目录：{plan.archive_dir}",
        f"预计归档 {plan.candidate_count} 个目录，预计释放 "
        f"{plan.candidate_bytes} 字节（{_fmt_bytes(plan.candidate_bytes)}）",
    ]
    if plan.protected_run_ids:
        lines.append(f"受保护运行标识（{len(plan.protected_run_ids)}）：" + ", ".join(plan.protected_run_ids))
    if plan.candidates:
        lines.append("将归档的目录：")
        for idx, item in enumerate(plan.candidates, 1):
            lines.append(
                f"  {idx}. {item.run_id}  {item.size_bytes} 字节"
                f"（{_fmt_bytes(item.size_bytes)}，{item.file_count} 个文件，修改于 {item.modified_at}）"
            )
    else:
        lines.append("将归档的目录：（无）")
    if plan.skipped:
        lines.append("跳过的目录：")
        for item in plan.skipped:
            lines.append(f"  - {item.run_id}：{item.reason}")
    return "\n".join(lines)


def format_archive_result(result: ArchiveResult) -> str:
    """把归档执行结果渲染为中文文本。"""
    if result.archive_path is None:
        return "没有符合条件的目录，未执行归档。"
    lines = [
        f"归档完成：{result.archive_path}（{result.archive_bytes} 字节）",
        f"已安全移除源目录 {len(result.archived_run_ids)} 个，释放 "
        f"{result.archived_bytes} 字节（{_fmt_bytes(result.archived_bytes)}）",
    ]
    if result.archived_run_ids:
        lines.append("已归档目录：" + ", ".join(result.archived_run_ids))
    if result.failed:
        lines.append("以下目录移除失败（已保留源目录）：")
        for item in result.failed:
            lines.append(f"  - {item['run_id']}：{item['error']}")
    return "\n".join(lines)