"""把 `res/` 里的通用 .glb 模型导入 Web 工作台（P3-2 资产管线）。

来源模型是 AFSIM `simple/` 低模经 osgconv 转出的 glb，实测有三个缺陷，
导入时一并修掉：

1. 坐标系：顶点是 OSG 的 Z-up（`x` 机头向、`y` 翼展、`z` 上），只在根
   节点放了个 Z-up→Y-up 的旋转矩阵，但机头仍指向 +X；Cesium 按速度
   定向时以 +Z 为机头，模型会横着飞。故导入时把顶点与法线烘焙为
   `(y, z, x)`（上 = 原 z、机头 = 原 x），并去掉根节点矩阵。
2. 法线缺失：源文件没有 NORMAL 属性，Cesium 光照失效、整模全白。
   按三角面面积加权算法线（平滑法线）生成，追加新的 bufferView。
3. 材质缺失：源文件无材质无纹理。统一补一个单色 PBR 材质（双面），
   颜色按类别给灰阶区分，位图纹理后续有更好的模型再替换。

另外按包围盒把最大边归一化到类别目标尺寸（真实比例在地球尺度上
看不见），缩放写进清单供 CZML 的 `model.scale` 使用。

类别映射在 `CATEGORY_FILES` 里显式维护：新增模型放进 `res/glb/simple/`
后改这一张表重跑即可。没有模型文件的类别不进清单，前端只显示军标。

产物：`web/public/models/<file>`（Vite 构建时进 dist）与
`afsim_lg/viz/model_manifest.json`（后端按军标分类查表）。
CZML 侧的启用开关是 `build_czml(include_models=...)`，默认关闭，
待模型质量确认后再打开路由层开关。
"""

from __future__ import annotations

import argparse
import json
import math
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

# 补材质的类别灰阶（线性 RGB）：空中亮灰、水面深灰、地面中灰；仅作单色区分
CATEGORY_COLORS: dict[str, list[float]] = {
    "fighter": [0.62, 0.62, 0.64, 1.0],
    "awacs": [0.62, 0.62, 0.64, 1.0],
    "bomber": [0.55, 0.55, 0.57, 1.0],
    "uav": [0.62, 0.62, 0.64, 1.0],
    "tanker": [0.62, 0.62, 0.64, 1.0],
    "transport": [0.62, 0.62, 0.64, 1.0],
    "helicopter": [0.55, 0.57, 0.55, 1.0],
    "patrol": [0.62, 0.62, 0.64, 1.0],
    "recon": [0.62, 0.62, 0.64, 1.0],
    "carrier": [0.42, 0.45, 0.48, 1.0],
    "warship": [0.42, 0.45, 0.48, 1.0],
    "submarine": [0.35, 0.38, 0.4, 1.0],
    "armor": [0.5, 0.52, 0.47, 1.0],
    "artillery": [0.5, 0.52, 0.47, 1.0],
    "sam": [0.5, 0.52, 0.47, 1.0],
    "spaag": [0.5, 0.52, 0.47, 1.0],
    "radar": [0.58, 0.58, 0.58, 1.0],
    "command": [0.58, 0.58, 0.58, 1.0],
    "jammer": [0.58, 0.58, 0.58, 1.0],
    "tower": [0.58, 0.58, 0.58, 1.0],
    "satellite": [0.7, 0.7, 0.72, 1.0],
    "launcher": [0.5, 0.52, 0.47, 1.0],
    "vehicle": [0.55, 0.55, 0.5, 1.0],
    "generic": [0.6, 0.6, 0.6, 1.0],
}

DEFAULT_SRC = PROJECT_ROOT / "res" / "glb" / "simple"
OUT_DIR = PROJECT_ROOT / "web" / "public" / "models"
MANIFEST_PATH = PROJECT_ROOT / "afsim_lg" / "viz" / "model_manifest.json"

_GLB_MAGIC = b"glTF"
_JSON_CHUNK = b"JSON"
_BIN_CHUNK = b"BIN\x00"
_COMPONENT_SIZES = {5121: 1, 5123: 2, 5125: 4, 5126: 4}
_COMPONENT_FORMATS = {5121: "B", 5123: "H", 5125: "I", 5126: "f"}


def _read_glb(path: Path) -> tuple[dict, bytearray]:
    """拆 .glb 为 (gltf dict, BIN 负载字节)，仅支持单 buffer 的文件。"""
    raw = path.read_bytes()
    magic, _version, _length = struct.unpack_from("<4sII", raw, 0)
    if magic != _GLB_MAGIC:
        raise ValueError(f"不是 glb 文件: {path}")
    offset = 12
    gltf: dict | None = None
    binary = bytearray()
    while offset + 8 <= len(raw):
        chunk_len, chunk_type = struct.unpack_from("<I4s", raw, offset)
        payload = raw[offset + 8 : offset + 8 + chunk_len]
        if chunk_type == _JSON_CHUNK:
            gltf = json.loads(payload.decode("utf-8"))
        elif chunk_type == _BIN_CHUNK:
            binary = bytearray(payload)
        offset += 8 + chunk_len
    if gltf is None:
        raise ValueError(f"缺少 JSON chunk: {path}")
    buffers = gltf.get("buffers") or []
    if len(buffers) != 1:
        raise ValueError(f"期望单 buffer 文件，实际 {len(buffers)} 个: {path}")
    # 只保留声明长度内的字节，chunk 尾部的对齐填充不算数据
    del binary[int(buffers[0].get("byteLength", len(binary))) :]
    return gltf, binary


def _write_glb(path: Path, gltf: dict, binary: bytes | bytearray) -> None:
    """组装 .glb：JSON 块按规范用空格补齐到 4 字节，BIN 用 0 补齐。"""
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * (-len(json_bytes) % 4)
    bin_bytes = bytes(binary) + b"\x00" * (-len(binary) % 4)
    total = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)
    out = bytearray()
    out += struct.pack("<4sII", _GLB_MAGIC, 2, total)
    out += struct.pack("<I4s", len(json_bytes), _JSON_CHUNK) + json_bytes
    out += struct.pack("<I4s", len(bin_bytes), _BIN_CHUNK) + bin_bytes
    path.write_bytes(bytes(out))


def _accessor_base(gltf: dict, acc_idx: int) -> tuple[dict, dict, int, int]:
    """访问器 → (accessor, bufferView, 绝对字节偏移, 步长)。"""
    acc = gltf["accessors"][acc_idx]
    view = gltf["bufferViews"][acc["bufferView"]]
    base = int(view.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    comp_size = _COMPONENT_SIZES[acc["componentType"]]
    lanes = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[acc["type"]]
    stride = int(view.get("byteStride", comp_size * lanes))
    return acc, view, base, stride


def _read_vec3s(gltf: dict, binary: bytearray, acc_idx: int) -> list[tuple[float, float, float]]:
    """读出一个 VEC3 float 访问器的全部向量（按步长解交错）。"""
    acc, _view, base, stride = _accessor_base(gltf, acc_idx)
    if acc["componentType"] != 5126 or acc["type"] != "VEC3":
        raise ValueError(f"期望 float VEC3 访问器: {acc}")
    return [
        struct.unpack_from("<fff", binary, base + i * stride)
        for i in range(int(acc["count"]))
    ]


def _read_indices(gltf: dict, binary: bytearray, prim: dict) -> list[int]:
    """读 primitive 的索引（无索引按顶点顺序成三角面）。"""
    if "indices" not in prim:
        count = int(gltf["accessors"][prim["attributes"]["POSITION"]]["count"])
        return list(range(count))
    acc, _view, base, stride = _accessor_base(gltf, prim["indices"])
    fmt = _COMPONENT_FORMATS[acc["componentType"]]
    size = _COMPONENT_SIZES[acc["componentType"]]
    return [
        struct.unpack_from(f"<{fmt}", binary, base + i * stride)[0]
        for i in range(int(acc["count"]))
    ]


def _smooth_normals(
    positions: list[tuple[float, float, float]],
    indices: list[int],
) -> list[tuple[float, float, float]]:
    """三角面面积加权平滑法线；退化面贡献为零，孤立顶点给局部上方向。

    在源坐标系（Z-up）里计算，最后统一做 `(y, z, x)` 旋转，与顶点走同
    一个变换，法线方向才与几何一致。
    """
    accum = [[0.0, 0.0, 0.0] for _ in positions]
    for start in range(0, len(indices) - 2, 3):
        a, b, c = (indices[start + k] for k in range(3))
        if max(a, b, c) >= len(positions):
            continue
        pa, pb, pc = positions[a], positions[b], positions[c]
        u = (pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2])
        v = (pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2])
        n = (
            u[1] * v[2] - u[2] * v[1],
            u[2] * v[0] - u[0] * v[2],
            u[0] * v[1] - u[1] * v[0],
        )
        for idx in (a, b, c):
            for axis in range(3):
                accum[idx][axis] += n[axis]
    normals: list[tuple[float, float, float]] = []
    for nx, ny, nz in accum:
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length <= 1e-12:
            normals.append((0.0, 1.0, 0.0))
        else:
            normals.append((nx / length, ny / length, nz / length))
    return normals


def _rotate(values: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """OSG `(x, y, z)` → glTF `(y, z, x)`：上 = 原 z、机头 = 原 x。"""
    return [(y, z, x) for (x, y, z) in values]


def convert_file(source: Path, out_path: Path, category: str) -> float:
    """单个 glb：烘焙坐标系、补法线与材质后写出，返回变换后最大边（米）。"""
    gltf, binary = _read_glb(source)
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes", [])
    root_nodes = set(scenes[0].get("nodes", [])) if scenes else set()
    for idx, node in enumerate(nodes):
        has_transform = any(k in node for k in ("matrix", "rotation", "scale", "translation"))
        if has_transform and idx not in root_nodes:
            raise ValueError(f"非根节点带变换，烘焙会算错: {node.get('name', idx)}")
    # 根矩阵只应是写入器的轴转换纯旋转；先验证再放心烘焙后丢弃它。
    # 若根上还有平移/缩放，烘焙就会丢信息，必须先停下而不是静默写错。
    for idx in root_nodes:
        matrix = nodes[idx].get("matrix")
        if matrix is not None:
            translation = matrix[12:15]
            columns = [matrix[0:3], matrix[4:7], matrix[8:11]]
            unit = all(abs(math.sqrt(sum(c * c for c in col)) - 1.0) < 1e-3 for col in columns)
            if any(abs(t) > 1e-6 for t in translation) or not unit:
                raise ValueError(f"根节点矩阵含平移/缩放，不支持烘焙: {nodes[idx].get('name', idx)}")
    for idx in root_nodes:
        nodes[idx].pop("matrix", None)

    views = gltf.setdefault("bufferViews", [])
    accessors = gltf.setdefault("accessors", [])

    # 收集每个 POSITION 访问器并集的三角面（同访问器被多个 prim 引用时合并算）
    faces_by_accessor: dict[int, list[int]] = {}
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            pos_idx = prim.get("attributes", {}).get("POSITION")
            if pos_idx is None:
                continue
            faces_by_accessor.setdefault(pos_idx, []).extend(
                _read_indices(gltf, binary, prim)
            )
    if not faces_by_accessor:
        raise ValueError(f"没有 POSITION 属性: {source.name}")

    overall_min = [float("inf")] * 3
    overall_max = [float("-inf")] * 3
    transformed_ranges: set[tuple[int, int, int, int]] = set()
    for pos_idx, indices in sorted(faces_by_accessor.items()):
        acc, view, base, stride = _accessor_base(gltf, pos_idx)
        positions = _read_vec3s(gltf, binary, pos_idx)
        normals = _smooth_normals(positions, indices)

        range_key = (acc["bufferView"], int(acc.get("byteOffset", 0)), int(acc["count"]), stride)
        if range_key not in transformed_ranges:
            transformed_ranges.add(range_key)
            for i, (x, y, z) in enumerate(_rotate(positions)):
                struct.pack_into("<fff", binary, base + i * stride, x, y, z)
        rotated_positions = _rotate(positions)
        mins = [min(p[a] for p in rotated_positions) for a in range(3)]
        maxs = [max(p[a] for p in rotated_positions) for a in range(3)]
        acc["min"] = [round(v, 4) for v in mins]
        acc["max"] = [round(v, 4) for v in maxs]
        for axis in range(3):
            overall_min[axis] = min(overall_min[axis], mins[axis])
            overall_max[axis] = max(overall_max[axis], maxs[axis])

        # 法线追加到 BIN 末尾并登记为 NORMAL，供光照使用（原文件没有这项）
        while len(binary) % 4:
            binary.append(0)
        normal_offset = len(binary)
        for nx, ny, nz in _rotate(normals):
            binary += struct.pack("<fff", nx, ny, nz)
        views.append(
            {
                "buffer": 0,
                "byteOffset": normal_offset,
                "byteLength": len(binary) - normal_offset,
                "target": 34962,
            }
        )
        accessors.append(
            {
                "bufferView": len(views) - 1,
                "componentType": 5126,
                "count": len(normals),
                "type": "VEC3",
            }
        )
        normal_idx = len(accessors) - 1
        for mesh in gltf.get("meshes", []):
            for prim in mesh.get("primitives", []):
                if prim.get("attributes", {}).get("POSITION") == pos_idx:
                    prim["attributes"]["NORMAL"] = normal_idx

    gltf["buffers"][0]["byteLength"] = len(binary)

    # 源文件无材质时统一补单色材质（双面渲染低模平板类几何）；已有材质保留
    if not gltf.get("materials"):
        gltf["materials"] = [
            {
                "name": f"generated-{category}",
                "pbrMetallicRoughness": {
                    "baseColorFactor": CATEGORY_COLORS.get(category, [0.6, 0.6, 0.6, 1.0]),
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.85,
                },
                "doubleSided": True,
            }
        ]
        for mesh in gltf.get("meshes", []):
            for prim in mesh.get("primitives", []):
                prim["material"] = 0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    _write_glb(out_path, gltf, binary)
    return max(overall_max[a] - overall_min[a] for a in range(3))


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
        out_path = OUT_DIR / filename
        try:
            max_dim = convert_file(source, out_path, category)
        except (ValueError, struct.error, KeyError) as exc:
            failures.append(category)
            print(f"FAIL {category} ({filename}): {exc}", file=sys.stderr)
            continue
        if max_dim <= 0:
            failures.append(category)
            print(f"FAIL {category} ({filename}): 包围盒退化", file=sys.stderr)
            continue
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
