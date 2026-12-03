"""低空突防 FloatGrid 地形高程瓦片规划与生成。"""

from __future__ import annotations

import math
import struct
from pathlib import Path

from afsim_lg.laydown.build_ir.common import resolve_routes
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

GRID_CELLS = 11
GRID_SPAN_DEG = 0.1
DEFAULT_RIDGE_ELEV_M = 800.0
DEFAULT_HILL_ELEV_M = 400.0


def needs_low_alt_terrain(laydown: Laydown) -> bool:
    """判断场景是否启用了低空突防剖面或低空行为规则。"""
    if any(
        getattr(platform, "altitude_profile", None) == "low"
        for platform in laydown.platforms
    ):
        return True
    for rule in getattr(laydown, "behaviors", []) or []:
        if getattr(rule, "macro_key", None) == "low_alt_penetration":
            return True
        for action in getattr(rule, "actions", []) or []:
            if (
                getattr(action, "op", None) == "set_altitude_profile"
                and getattr(action, "profile", None) == "low"
            ):
                return True
    return False


def _tile_index(lat: float, lon: float) -> tuple[int, int]:
    """与 AFSIM `FloatGridDir::GetFileName` 完全一致的 0.1° 瓦片整型下标。"""
    return int(lat * 10.0), int(lon * 10.0)


def _tile_relpath(lat_idx: int, lon_idx: int) -> Path:
    ns = "n" if lat_idx >= 0 else "s"
    ew = "e" if lon_idx >= 0 else "w"
    lat_abs = abs(lat_idx) + (1 if lat_idx < 0 and abs(lat_idx) % 10 == 0 else 0)
    lon_abs = abs(lon_idx) + (1 if lon_idx < 0 and abs(lon_idx) % 10 == 0 else 0)
    # 遵循 AFSIM FloatGridDir::GetFileName：负向小数位 +1 进位到下一 0.1° 瓦片目录
    if lat_idx < 0:
        lat_deg = abs(lat_idx) // 10
        lat_frac = (abs(lat_idx) % 10) + 1
        if lat_frac == 10:
            lat_frac = 0
            lat_deg += 1
    else:
        lat_deg = lat_abs // 10
        lat_frac = lat_abs % 10
    if lon_idx < 0:
        lon_deg = abs(lon_idx) // 10
        lon_frac = (abs(lon_idx) % 10) + 1
        if lon_frac == 10:
            lon_frac = 0
            lon_deg += 1
    else:
        lon_deg = lon_abs // 10
        lon_frac = lon_abs % 10
    return Path(f"{ew}{lon_deg}") / str(lon_frac) / f"{ns}{lat_deg}" / str(lat_frac)


def _tile_sw_corner(lat_idx: int, lon_idx: int) -> tuple[float, float]:
    # C++ `(int)(lat * 10.0)` 对正数向 0 截断即 sw_lat = lat_idx / 10.0；
    # 对负数需向下取整 0.1° 格底。
    if lat_idx >= 0:
        sw_lat = round(lat_idx * 0.1, 1)
    else:
        lat_deg = abs(lat_idx) // 10
        lat_frac = (abs(lat_idx) % 10) + 1
        if lat_frac == 10:
            lat_frac = 0
            lat_deg += 1
        sw_lat = round(-(lat_deg + lat_frac * 0.1), 1)
    if lon_idx >= 0:
        sw_lon = round(lon_idx * 0.1, 1)
    else:
        lon_deg = abs(lon_idx) // 10
        lon_frac = (abs(lon_idx) % 10) + 1
        if lon_frac == 10:
            lon_frac = 0
            lon_deg += 1
        sw_lon = round(-(lon_deg + lon_frac * 0.1), 1)
    return sw_lat, sw_lon


def _is_low_alt_platform(laydown: Laydown, platform: PlatformSpec) -> bool:
    if platform.domain != "air":
        return False
    if getattr(platform, "altitude_profile", None) == "low":
        return True
    for rule in getattr(laydown, "behaviors", []) or []:
        if getattr(rule, "macro_key", None) != "low_alt_penetration":
            continue
        actor = getattr(rule, "actor", None)
        if actor is None:
            continue
        if getattr(actor, "platform_name", None) == platform.name:
            return True
        if getattr(actor, "side", None) == platform.side:
            return True
    return False


def plan_terrain_spec(
    laydown: Laydown, routes: dict[str, list[Waypoint]] | None = None
) -> dict | None:
    """为低空突防场景规划 `terrain_fg` 包围盒与山脊高程瓦片。"""
    if not needs_low_alt_terrain(laydown):
        return None
    resolved = routes if routes is not None else resolve_routes(laydown)
    all_points = [pt for pts in resolved.values() for pt in pts]
    lats = [pt.lat for pt in all_points] or [30.0]
    lons = [pt.lon for pt in all_points] or [120.0]

    sw_lat = max(-90, math.floor(min(lats)) - 1)
    ne_lat = min(90, math.ceil(max(lats)) + 1)
    if ne_lat <= sw_lat:
        ne_lat = min(90, sw_lat + 1)
    sw_lon = max(-180, math.floor(min(lons)) - 1)
    ne_lon = min(180, math.ceil(max(lons)) + 1)
    if ne_lon <= sw_lon:
        ne_lon = min(180, sw_lon + 1)

    forbidden: set[tuple[int, int]] = set()
    for platform in laydown.platforms:
        pts = resolved.get(platform.name) or platform.route
        if not pts:
            continue
        forbidden.add(_tile_index(pts[0].lat, pts[0].lon))
        if platform.domain == "ground":
            for pt in pts:
                forbidden.add(_tile_index(pt.lat, pt.lon))

    low_air = [p for p in laydown.platforms if _is_low_alt_platform(laydown, p)]
    ground_radars = [
        p
        for p in laydown.platforms
        if p.domain == "ground" and "radar" in p.equipment
    ]

    tiles: dict[tuple[int, int], float] = {}
    for air_p in low_air:
        air_pts = resolved.get(air_p.name) or air_p.route
        if not air_pts:
            continue
        p1 = air_pts[0]
        for rad_p in ground_radars:
            if rad_p.side == air_p.side:
                continue
            rad_pts = resolved.get(rad_p.name) or rad_p.route
            if not rad_pts:
                continue
            p2 = rad_pts[0]
            for frac in (0.5, 0.4, 0.6, 0.35, 0.65, 0.25, 0.75):
                idx = _tile_index(
                    p1.lat + frac * (p2.lat - p1.lat),
                    p1.lon + frac * (p2.lon - p1.lon),
                )
                if idx not in forbidden:
                    tiles[idx] = max(tiles.get(idx, 0.0), DEFAULT_RIDGE_ELEV_M)
                    break

    if not tiles and low_air:
        first_pts = resolved.get(low_air[0].name) or low_air[0].route
        if first_pts:
            base_lat, base_lon = first_pts[0].lat, first_pts[0].lon
            for offset in (0.2, -0.2, 0.3, -0.3):
                idx = _tile_index(base_lat, base_lon + offset)
                if idx not in forbidden:
                    tiles[idx] = DEFAULT_HILL_ELEV_M
                    break

    return {
        "dir_name": "terrain_fg",
        "sw_lat": sw_lat,
        "sw_lon": sw_lon,
        "ne_lat": ne_lat,
        "ne_lon": ne_lon,
        "tiles": [
            {"lat_idx": lat_idx, "lon_idx": lon_idx, "elev_m": elev_m}
            for (lat_idx, lon_idx), elev_m in sorted(tiles.items())
        ],
    }


def terrain_block_lines(spec: dict | None) -> list[str]:
    """渲染 AFSIM `terrain ... end_terrain` 块。"""
    if not spec:
        return []
    return [
        "terrain",
        f"   float_grid {spec['dir_name']} "
        f"{spec['sw_lat']} {spec['sw_lon']} {spec['ne_lat']} {spec['ne_lon']}",
        "end_terrain",
        "",
    ]


def write_terrain_files(spec: dict | None, run_dir: Path) -> list[Path]:
    """把规划好的 FloatGrid `.hdr`/`.flt` 瓦片写入运行目录。

    注意 `.hdr` 必须使用 LF 换行写入，以免 AFSIM `FloatGridTile::LoadHeader`
    在 `byteorder LSBFIRST` 后读入多余回车符导致匹配失败。
    """
    if not spec:
        return []
    written: list[Path] = []
    base_dir = Path(run_dir) / spec["dir_name"]
    cellsize = GRID_SPAN_DEG / (GRID_CELLS - 1)
    for tile in spec.get("tiles", []):
        lat_idx = int(tile["lat_idx"])
        lon_idx = int(tile["lon_idx"])
        elev_m = float(tile["elev_m"])
        sw_lat, sw_lon = _tile_sw_corner(lat_idx, lon_idx)
        stem = base_dir / _tile_relpath(lat_idx, lon_idx)
        stem.parent.mkdir(parents=True, exist_ok=True)
        hdr_path = Path(f"{stem}.hdr")
        flt_path = Path(f"{stem}.flt")
        hdr_bytes = (
            f"ncols {GRID_CELLS}\n"
            f"nrows {GRID_CELLS}\n"
            f"xllcorner {sw_lon:g}\n"
            f"yllcorner {sw_lat:g}\n"
            f"cellsize {cellsize:.10g}\n"
            "NODATA_value -9999\n"
            "byteorder LSBFIRST\n"
        ).encode("ascii")
        hdr_path.write_bytes(hdr_bytes)
        flt_path.write_bytes(
            struct.pack(f"<{GRID_CELLS * GRID_CELLS}f", *([elev_m] * (GRID_CELLS * GRID_CELLS)))
        )
        written.extend([hdr_path, flt_path])
    return written
