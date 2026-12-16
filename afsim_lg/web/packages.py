"""S3-3-2 工程打包：只读白名单产物生成 zip，不暴露客户组件与二进制大文件。

只收集运行目录顶层的白名单文本产物（与只读预览共用同一份 `ARTIFACT_WHITELIST`），
不打包 `customer/`、`components/`、`output/`、图片/二进制与模型调用留痕，也不写
运行目录。蓝图生成组件不在白名单内，需要时再单独评审口径。
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from urllib.parse import quote

# 只读预览/打包白名单：运行目录里可能有客户组件与二进制产物，一律不暴露
ARTIFACT_WHITELIST = (
    "main.txt",
    "globals.txt",
    "behavior.txt",
    "main.wizard.txt",
    "laydown.json",
    "manifest.json",
    "capabilities.json",
    "decisions.json",
    "contract.json",
    "wizard_view.json",
    "mission_stdout.log",
    "mission.log",
    "laydown_error.txt",
    "requirement_spec.json",
)

# 侧载文件名清洗：去掉路径分隔符、控制字符（含 DEL）与 Windows 非法字符
_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')


class PackageError(RuntimeError):
    """运行目录不存在或缺少可打包的白名单产物（调用方按 404 处理）。"""


def _is_regular_file(root: Path, path: Path) -> bool:
    """只接受运行目录内、非符号链接的普通文件，避免借链接读出目录外内容。"""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        resolved = path.resolve()
    except OSError:
        return False
    return root in resolved.parents


def resolve_artifact(run_dir: Path | str, filename: str) -> Path | None:
    """校验并返回白名单产物在运行目录内的普通文件路径；符号链接或越界一律返回 None。"""
    if filename not in ARTIFACT_WHITELIST:
        return None
    root = Path(run_dir).resolve()
    path = root / filename
    return path if _is_regular_file(root, path) else None


def package_members(run_dir: Path | str) -> list[tuple[str, Path]]:
    """返回可打包的 `(压缩包内相对名, 绝对路径)`，按白名单固定顺序。"""
    root = Path(run_dir).resolve()
    members: list[tuple[str, Path]] = []
    for name in ARTIFACT_WHITELIST:
        path = root / name
        if _is_regular_file(root, path):
            members.append((name, path))
    return members


def build_package_zip(run_dir: Path | str) -> bytes:
    """把白名单产物打成 zip 字节串；运行目录只读，不落任何临时文件。

    Raises:
        PackageError: 运行目录不存在或没有任何白名单产物。
        OSError: 白名单产物读取失败。
    """
    root = Path(run_dir)
    if not root.is_dir():
        raise PackageError("运行目录不存在或已移除")
    members = package_members(root)
    if not members:
        raise PackageError("运行目录没有可打包的白名单产物")
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False
    ) as archive:
        for name, path in members:
            try:
                archive.write(path, arcname=name)
            except OSError as exc:
                raise OSError(f"读取产物 {name} 失败：{exc}") from exc
    return buffer.getvalue()


def package_filename(run_id: str) -> str:
    """工程包下载文件名：基于 run_id 清洗，保留中文并确保 `.zip` 后缀。"""
    cleaned = _UNSAFE_FILENAME_RE.sub("_", (run_id or "").strip()).strip(". ")
    if not cleaned:
        cleaned = "scenario"
    return cleaned if cleaned.lower().endswith(".zip") else f"{cleaned}.zip"


def content_disposition(filename: str) -> str:
    """生成同时兼容 ASCII 回退与 UTF-8 文件名的 Content-Disposition 头。"""
    stem = filename[:-4] if filename.lower().endswith(".zip") else filename
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "scenario"
    encoded = quote(filename, safe="")
    return (
        f'attachment; filename="{ascii_stem}.zip"; '
        f"filename*=UTF-8''{encoded}"
    )
