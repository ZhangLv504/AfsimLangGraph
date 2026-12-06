"""把 AFSIM 自带 .osgb 模型批量转成 Web 可用的 .glb（P3-2 资产管线）。

AFSIM 的 `resources/models/3d/*.osgb` 是 OpenSceneGraph 二进制格式，Cesium
只吃 glTF/.glb，必须离线转换。本机没有现成转换器时按下面两步准备（都只在
跑本脚本时需要，不进运行时依赖）：

1. `osgconv`：`conda create -y -p <env> -c conda-forge openscenegraph`，
   或把已有的 `osgconv.exe` 放进 PATH / 传 `--osgconv`；
2. Assimp v6 Windows DLL：下载官方 release 的 `windows-x64-*.zip`
   （https://github.com/assimp/assimp/releases ），取 `assimp-vc145-mt.dll`
   路径传 `--assimp-dll` 或环境变量 `AFSIM_ASSIMP_DLL`。Assimp 自身
   读不了 .osgb，所以它只做第二步 obj → glb 的 Blob 导出
   （`aiExportScene` 文件导出在本环境恒失败，Blob 导出可用）。

转换范围：`viz.icons` 里能映射到军标分类的全部 icon_key（机型同族映射的
键 + 角色默认模型），经 `models.txt` 解析到具体文件——同一模型名有多个
变体时优先低模（`_lo`/`_low`），其次普通文件，避开平面图标变体（`_icon`）；
单文件兜底取该模型名下最小的文件。`models.txt` 的 `pre_xform` 变换不应用：
前端按域统一缩放（见 `viz/czml.py` 的 MODEL_SCALES），相对比例的小偏差可接受。

纹理：osgconv 的 OBJ 写出器不会把 .osgb 内嵌纹理dump成图片文件，只在
.mtl 里留一个缺失的引用——脚本把 `map_Kd` 行删掉，glb 为无纹理单色材质。
在地球尺度上主要读轮廓，纹理是后续增强项。产物写 `web/public/models/`，
清单写 `afsim_lg/viz/model_manifest.json`（后端按 icon_key 查表）。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.config import get_settings  # noqa: E402
from afsim_lg.viz import icons as viz_icons  # noqa: E402
from afsim_lg.wizard_view import ROLE_ICONS  # noqa: E402

MODELS_OUT = PROJECT_ROOT / "web" / "public" / "models"
# 注意与 res 模型清单（model_manifest.json）区分：本脚本按 icon_key 转换留档，
# 清单文件名加 _osgb 后缀，与分类清单（model_manifest.json，当前无资产）区分
MANIFEST_PATH = PROJECT_ROOT / "afsim_lg" / "viz" / "model_manifest_osgb.json"

# 与 aiPostProcess.h 的取值一致：JoinIdenticalVertices | Triangulate |
# ImproveCacheLocality | RemoveRedundantMaterials
ASSIMP_FLAGS = 0x00000002 | 0x00000008 | 0x00000800 | 0x00001000


class _DataBlob(ctypes.Structure):
    """Assimp 的 `aiDataBlob`：导出内存块的头（size + data + name[1024]）。"""

    _fields_ = [
        ("size", ctypes.c_uint),
        ("data", ctypes.c_void_p),
        ("name", ctypes.c_char * 1024),
    ]


def parse_model_files(models_txt: Path) -> dict[str, list[str]]:
    """解析 `models.txt`：模型名 → 候选文件名（相对 resources/models）。"""
    result: dict[str, list[str]] = {}
    current: str | None = None
    for raw in models_txt.read_text(encoding="utf-8", errors="replace").splitlines():
        text = raw.strip()
        if text.startswith("model ") and len(text.split()) >= 2:
            current = text.split()[1].lower()
            result.setdefault(current, [])
        elif text.startswith("filename ") and current and len(text.split()) >= 2:
            result[current].append(text.split()[1].replace("\\", "/"))
        elif text == "end_model":
            current = None
    return result


def parse_aliases(models_txt: Path) -> dict[str, str]:
    """解析 `models.txt` 的 alias 行：别名 → 模型名。"""
    result: dict[str, str] = {}
    for raw in models_txt.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw.strip().split()
        if len(parts) >= 3 and parts[0] == "alias":
            result[parts[1].lower()] = parts[2].lower()
    return result


def _pick_file(candidates: list[Path]) -> Path | None:
    """从同一模型的候选文件里挑一个最适合 Web 展示的。

    优先级：低模文件 > 普通文件（非 _icon）> 最小文件。低模在地球尺度上
    已经看不出细节，高模只会撑大包体；_icon 变体是贴图平面，近景会穿帮。
    """
    if not candidates:
        return None
    low = [p for p in candidates if re.search(r"_(lo|low)(_|$|\.)", p.name.lower())]
    if low:
        return min(low, key=lambda p: p.stat().st_size)
    plain = [p for p in candidates if "_icon" not in p.name.lower()]
    pool = plain or candidates
    return min(pool, key=lambda p: p.stat().st_size)


def resolve_token_files(
    tokens: list[str],
    models_root: Path,
) -> dict[str, Path]:
    """icon_key 列表 → {icon_key: osgb 路径}，解析不到的文件不进结果。"""
    files_by_model = parse_model_files(models_root / "models.txt")
    aliases = parse_aliases(models_root / "models.txt")
    resolved: dict[str, Path] = {}
    for token in tokens:
        name = aliases.get(token, token)
        paths = [
            models_root / rel
            for rel in files_by_model.get(name, [])
            if (models_root / rel).is_file()
        ]
        picked = _pick_file(paths)
        if picked is not None:
            resolved[token] = picked
    return resolved


def _load_assimp(dll_path: Path):
    """加载 Assimp DLL 并配置 Blob 导出接口签名。"""
    lib = ctypes.CDLL(str(dll_path))
    lib.aiImportFile.restype = ctypes.c_void_p
    lib.aiImportFile.argtypes = [ctypes.c_char_p, ctypes.c_uint]
    lib.aiExportSceneToBlob.restype = ctypes.POINTER(_DataBlob)
    lib.aiExportSceneToBlob.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_uint,
        ctypes.c_void_p,
    ]
    lib.aiReleaseImport.argtypes = [ctypes.c_void_p]
    return lib


def _export_glb(lib, obj_path: Path, out_path: Path) -> int:
    """obj → glb（Assimp Blob 导出后落盘），返回字节数；失败抛 RuntimeError。"""
    scene = lib.aiImportFile(str(obj_path).encode("utf-8"), ASSIMP_FLAGS)
    if not scene:
        lib.aiGetErrorString.restype = ctypes.c_char_p
        raise RuntimeError(f"Assimp 导入失败: {lib.aiGetErrorString()!r}")
    try:
        blob = lib.aiExportSceneToBlob(ctypes.c_void_p(scene), b"glb", 0, None)
        if not blob:
            lib.aiGetErrorString.restype = ctypes.c_char_p
            raise RuntimeError(f"Assimp 导出失败: {lib.aiGetErrorString()!r}")
        raw = ctypes.string_at(blob.contents.data, blob.contents.size)
        out_path.write_bytes(raw)
        return len(raw)
    finally:
        lib.aiReleaseImport(ctypes.c_void_p(scene))


def convert_one(osgconv: str, lib, source: Path, out_path: Path, work: Path) -> int:
    """单个 .osgb → .glb：osgconv 转 obj（删缺失纹理引用）再 Blob 导出。"""
    stem = source.stem
    obj_path = work / f"{stem}.obj"
    proc = subprocess.run(
        [osgconv, str(source), str(obj_path)],
        cwd=work,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0 or not obj_path.is_file():
        raise RuntimeError(f"osgconv 失败（rc={proc.returncode}）: {proc.stderr[-500:]}")
    # 无纹理坐标的模型会被写成 `f 1/ 2/`（尾随斜杠），Assimp 会报顶点索引
    # 越界；归一化为纯顶点索引（`1/2/3`、`1//3` 这类完整写法原样保留）
    obj_lines = obj_path.read_text(encoding="utf-8", errors="replace").splitlines()
    normalized: list[str] = []
    for line in obj_lines:
        if line.startswith("f "):
            tokens = [
                "/".join(part for part in token.split("/") if part)
                for token in line.split()[1:]
            ]
            line = "f " + " ".join(tokens)
        normalized.append(line)
    obj_path.write_text("\n".join(normalized) + "\n", encoding="utf-8")
    mtl_path = work / f"{stem}.mtl"
    if mtl_path.is_file():
        # OBJ 写出器不 dump 内嵌纹理，map_Kd 指向不存在的图片，删行避免导出报错
        kept = [
            line
            for line in mtl_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if not line.strip().startswith("map_Kd")
        ]
        mtl_path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return _export_glb(lib, obj_path, out_path)


def main(argv: list[str] | None = None) -> int:
    """批量转换并写清单；缺工具时打印准备方法并返回 2。"""
    parser = argparse.ArgumentParser(description="AFSIM .osgb 模型 → web/public/models/*.glb")
    parser.add_argument("--osgconv", default=os.getenv("AFSIM_OSGCONV", "osgconv"))
    parser.add_argument(
        "--assimp-dll",
        default=os.getenv("AFSIM_ASSIMP_DLL", ""),
        help="Assimp v6 Windows DLL 路径（assimp-vc145-mt.dll）",
    )
    parser.add_argument("--only", default="", help="只转指定 icon_key（逗号分隔）")
    parser.add_argument("--force", action="store_true", help="已有 glb 也重新转换")
    args = parser.parse_args(argv)

    osgconv = shutil.which(args.osgconv) or (
        args.osgconv if Path(args.osgconv).is_file() else None
    )
    if not osgconv:
        print("找不到 osgconv：请先装 openscenegraph（conda-forge）或传 --osgconv", file=sys.stderr)
        return 2
    if not args.assimp_dll or not Path(args.assimp_dll).is_file():
        print(
            "找不到 Assimp DLL：请下载官方 windows-x64 包并传 --assimp-dll "
            "（或设 AFSIM_ASSIMP_DLL），见脚本头部说明",
            file=sys.stderr,
        )
        return 2
    lib = _load_assimp(Path(args.assimp_dll))

    settings = get_settings()
    models_root = settings.afsim_home / "resources" / "models"
    if not (models_root / "models.txt").is_file():
        print(f"模型目录不存在: {models_root}", file=sys.stderr)
        return 2

    tokens = sorted(
        set(viz_icons._CATEGORY_BY_ICON) | set(ROLE_ICONS.values())  # noqa: SLF001
    )
    if args.only:
        tokens = [t.strip().lower() for t in args.only.split(",") if t.strip()]
    resolved = resolve_token_files(tokens, models_root)
    missing = [t for t in tokens if t not in resolved]
    if missing:
        print(f"解析不到模型文件，跳过 {len(missing)} 个: {', '.join(missing)}")

    MODELS_OUT.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    if MANIFEST_PATH.is_file() and not args.only:
        # 增量转换时保留既有条目（--only 调试用不改清单）
        try:
            manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}

    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="osgb2glb-") as tmp:
        work = Path(tmp)
        for token in sorted(resolved):
            source = resolved[token]
            out_path = MODELS_OUT / f"{token}.glb"
            if out_path.is_file() and not args.force and token in manifest:
                print(f"skip {token}: {source.name}（已有，--force 可重转）")
                continue
            try:
                size = convert_one(osgconv, lib, source, out_path, work)
            except (RuntimeError, subprocess.SubprocessError) as exc:
                failures.append(token)
                print(f"FAIL {token} ({source.name}): {exc}", file=sys.stderr)
                continue
            manifest[token] = {"file": out_path.name, "source": source.name, "bytes": size}
            print(f"ok   {token}: {source.name} -> {out_path.name} ({size / 1024:.0f} KiB)")

    if not args.only:
        MANIFEST_PATH.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        total = sum(item["bytes"] for item in manifest.values())
        print(f"清单写入 {MANIFEST_PATH}: {len(manifest)} 个模型, 共 {total / 1024 / 1024:.1f} MiB")
    if failures:
        print(f"失败 {len(failures)} 个: {', '.join(failures)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
