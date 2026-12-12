"""运行产物发布：路径安全校验与写入。

正式工程输出（单文件或三层蓝图）在落盘前必须通过本模块的校验：产物名只能是
运行目录内的相对路径，且不得重名或在 Windows 上因大小写不敏感而互相覆盖。
校验在写入任何文件之前完成，非法输入不会留下半份产物。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PureWindowsPath

# 路径分隔符：产物名在两种平台上都必须解析成同一个相对路径
_SEPARATORS = ("/", "\\")
_FORBIDDEN_SEGMENTS = {".", ".."}


class ArtifactPathError(ValueError):
    """产物名不合法：越出运行目录、重名或大小写冲突。"""


def _segments(name: object) -> tuple[str, ...]:
    """把产物名拆成相对路径段；任何越界或歧义写法都直接拒绝。"""
    if not isinstance(name, str):
        raise ArtifactPathError(f"产物名必须是字符串：{name!r}")
    if not name or not name.strip():
        raise ArtifactPathError("产物名不能为空")
    if "\x00" in name:
        raise ArtifactPathError(f"产物名包含 NUL 字符：{name!r}")
    if PureWindowsPath(name).drive:
        raise ArtifactPathError(f"产物名不得带盘符：{name}")
    raw = name
    for separator in _SEPARATORS[1:]:
        raw = raw.replace(separator, _SEPARATORS[0])
    parts = tuple(raw.split(_SEPARATORS[0]))
    for part in parts:
        if part in _FORBIDDEN_SEGMENTS or not part.strip():
            raise ArtifactPathError(f"产物名包含非法路径段：{name}")
        if ":" in part:
            raise ArtifactPathError(f"产物名路径段不得包含冒号：{name}")
    return parts


def validate_artifact_paths(files: Mapping[str, str], run_dir: Path) -> tuple[str, ...]:
    """校验全部产物名并返回规范化后的相对路径（POSIX 分隔符）。

    Raises:
        ArtifactPathError: 绝对路径、越出运行目录、规范化后重名、
            Windows 大小写冲突，或某个名字既是文件又是别人的目录。
    """
    root = Path(run_dir)
    try:
        resolved_root = root.resolve()
    except OSError as exc:  # pragma: no cover - 平台相关
        raise ArtifactPathError(f"无法解析运行目录：{run_dir}") from exc

    seen: dict[str, str] = {}
    folded: dict[str, str] = {}
    directories: set[str] = set()
    normalized: list[str] = []

    for name in files:
        parts = _segments(name)
        relative = "/".join(parts)
        target = (root / relative).resolve()
        # 单个文件目标不可能等于运行根目录本身，只接受严格位于根目录之内
        if resolved_root not in target.parents:
            raise ArtifactPathError(f"产物越出运行目录：{name}")

        if relative in seen:
            raise ArtifactPathError(f"产物名规范化后重名：{name} 与 {seen[relative]}")
        seen[relative] = name

        key = relative.casefold()
        if key in folded:
            raise ArtifactPathError(
                f"产物名在 Windows 上大小写冲突：{name} 与 {folded[key]}"
            )
        folded[key] = name

        for index in range(1, len(parts)):
            directories.add("/".join(parts[:index]).casefold())

        normalized.append(relative)

    for relative in normalized:
        if relative.casefold() in directories:
            raise ArtifactPathError(f"产物名既是文件又是目录：{relative}")

    return tuple(normalized)


def publish_files(files: Mapping[str, str], run_dir: Path) -> tuple[str, ...]:
    """校验后把产物写入运行目录，返回实际写入的相对路径。

    合法输入的落盘结果与逐个 `run_dir / name` 写入完全一致。
    """
    names = validate_artifact_paths(files, run_dir)
    root = Path(run_dir)
    lookup = {"/".join(_segments(name)): name for name in files}
    for relative in names:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(files[lookup[relative]], encoding="utf-8")
    return names
