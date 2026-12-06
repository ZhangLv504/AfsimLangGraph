"""把 `res/` 里的通用 .glb 模型导入 Web 工作台（P3-2 资产管线）。

来源模型是 AFSIM `simple/` 低模经 osgconv 转出的 glb。写入器已在场景根
节点放了 Z-up→Y-up 的轴转换矩阵，顶点坐标本身仍是 OSG 口径
（`x` 机头向、`y` 翼展、`z` 上），Cesium 渲染时由根节点矩阵生效，
无需再烘焙顶点。导入脚本只做两件事：拷贝到 `web/public/models/`，
并按包围盒最大边把缩放归一化到类别目标尺寸（真实比例在地球尺度上
看不见，必须放大到能读出轮廓），缩放写进清单供 CZML 的 `model.scale`
使用。机头朝向（Cesium 速度定向的 +Z 约定）待浏览器截图验证后如有
偏差，再在根节点矩阵上预乘偏航旋转修正。

类别映射在 `CATEGORY_FILES` 里显式维护：新增模型放进 `res/glb/simple/`
后改这一张表重跑即可。没有模型文件的类别不进清单，前端只显示军标。

产物：`web/public/models/<file>`（Vite 构建时进 dist）与
`afsim_lg/viz/model_manifest.json`（后端按军标分类查表）。
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 军标分类 → res 源文件名（通用模型阶段：一类一个代表，见规划 P3-2）
CATEGORY_FILES: dict[str, str] = {
    "fighter": "av8.glb",
    "awacs": "a50.glb",
    "helicopter": "chinook.glb",
    "armor": "tank.glb",
    "vehicle": "fuel_truck.glb",
    "radar": "ground_radar.glb",
    "submarine": "submarine.glb",
    "carrier": "carrier.glb",
    "warship": "carrier.glb",
    "command": "pentagon.glb",
}

# 每类模型在近景模式下的目标最大边（米）：真实比例在几十公里外只剩像素，
# 放大到轮廓可读但不喧宾夺主；后续换精细模型时按同样口径重导出即可。
TARGET_SIZES_M: dict[str, float] = {
    "fighter": 1500.0,
    "awacs": 2500.0,
    "bomber": 2500.0,
    "uav": 1000.0,
    "tanker": 2500.0,
    "transport": 2500.0,
    "helicopter": 1200.0,
    "patrol": 2000.0,
    "recon": 2000.0,
    "carrier": 5000.0,
    "warship": 5000.0,
    "submarine": 2500.0,
    "armor": 700.0,
    "artillery": 700.0,
    "sam": 900.0,
    "spaag": 700.0,
    "radar": 900.0,
    "command": 1200.0,
    "jammer": 900.0,
    "tower": 800.0,
    "satellite": 1200.0,
    "launcher": 900.0,
    "vehicle": 600.0,
    "generic": 1000.0,
}

DEFAULT_SRC = PROJECT_ROOT / "res" / "glb" / "simple"
OUT_DIR = PROJECT_ROOT / "web" / "public" / "models"
MANIFEST_PATH = PROJECT_ROOT / "afsim_lg" / "viz" / "model_manifest.json"


def glb_max_dimension(path: Path) -> float:
    """读 .glb 的 JSON chunk，按 POSITION 访问器并集求三轴最大边。

    根节点旋转只交换轴序、不改变各轴边长集合，故本地包围盒的最大边
    就是渲染后的最大边。没有 POSITION 时返回 0，由调用方判失败。
    """
    raw = path.read_bytes()
    magic, _version, _length = struct.unpack_from("<4sII", raw, 0)
    if magic != b"glTF":
        raise ValueError(f"不是 glb 文件: {path}")
    chunk_len, chunk_type = struct.unpack_from("<I4s", raw, 12)
    if chunk_type != b"JSON":
        raise ValueError(f"首 chunk 不是 JSON: {path}")
    gltf = json.loads(raw[20 : 20 + chunk_len].decode("utf-8"))
    accessors = gltf.get("accessors", [])
    mins = [float("inf")] * 3
    maxs = [float("-inf")] * 3
    found = False
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            idx = prim.get("attributes", {}).get("POSITION")
            if idx is None:
                continue
            acc = accessors[idx]
            if "min" not in acc or "max" not in acc:
                continue
            found = True
            for axis in range(3):
                mins[axis] = min(mins[axis], float(acc["min"][axis]))
                maxs[axis] = max(maxs[axis], float(acc["max"][axis]))
    if not found:
        return 0.0
    return max(maxs[a] - mins[a] for a in range(3))


def main(argv: list[str] | None = None) -> int:
    """按 CATEGORY_FILES 批量导入并写清单；缺文件时逐个报错但继续其余。"""
    parser = argparse.ArgumentParser(description="res 通用 glb → web/public/models")
    parser.add_argument("--src", default=str(DEFAULT_SRC), help="源模型目录")
    parser.add_argument("--only", default="", help="只导入指定分类（逗号分隔）")
    args = parser.parse_args(argv)

    src_dir = Path(args.src)
    mapping = dict(CATEGORY_FILES)
    if args.only:
        wanted = {t.strip() for t in args.only.split(",") if t.strip()}
        mapping = {k: v for k, v in mapping.items() if k in wanted}

    manifest: dict[str, dict] = {}
    if MANIFEST_PATH.is_file() and args.only:
        try:
            manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}

    failures: list[str] = []
    for category in sorted(mapping):
        filename = mapping[category]
        source = src_dir / filename
        if not source.is_file():
            failures.append(category)
            print(f"FAIL {category}: 源文件不存在 {source}", file=sys.stderr)
            continue
        try:
            max_dim = glb_max_dimension(source)
        except (ValueError, struct.error, KeyError, json.JSONDecodeError) as exc:
            failures.append(category)
            print(f"FAIL {category} ({filename}): {exc}", file=sys.stderr)
            continue
        if max_dim <= 0:
            failures.append(category)
            print(f"FAIL {category} ({filename}): 包围盒退化", file=sys.stderr)
            continue
        out_path = OUT_DIR / filename
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(source.read_bytes())
        scale = round(TARGET_SIZES_M[category] / max_dim, 4)
        manifest[category] = {
            "file": filename,
            "scale": scale,
            "source": f"res/glb/simple/{filename}",
        }
        print(f"ok   {category}: {filename} maxdim={max_dim:.1f} scale={scale}")

    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"清单写入 {MANIFEST_PATH}: {len(manifest)} 个分类")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
