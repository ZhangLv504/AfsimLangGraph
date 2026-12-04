"""统一平台资产库：合并人工审校机型与离线装备语料。"""

from afsim_lg.assets.catalog import (
    CORPUS_ALIASES,
    NON_MODEL_WORDS,
    PlatformCatalog,
    WeaponCatalog,
    default_catalog,
    default_weapon_catalog,
    normalize,
)
from afsim_lg.assets.compiler import (
    CatalogCompileError,
    DEFAULT_COMPILED_PATH,
    DEFAULT_COMPILED_WEAPONS_PATH,
    DEFAULT_CORPUS_DIR,
    DEFAULT_OVERLAY_PATH,
    compile_catalog,
    load_curated_overlay,
    write_compiled_catalog,
    write_compiled_weapons,
)
from afsim_lg.assets.models import (
    OrbitSpec,
    PlatformProfile,
    Resolution,
    SCHEMA_VERSION,
    SeekerSpec,
    SensorSpec,
    WeaponProfile,
)

__all__ = [
    "CORPUS_ALIASES",
    "CatalogCompileError",
    "DEFAULT_COMPILED_PATH",
    "DEFAULT_COMPILED_WEAPONS_PATH",
    "DEFAULT_CORPUS_DIR",
    "DEFAULT_OVERLAY_PATH",
    "NON_MODEL_WORDS",
    "OrbitSpec",
    "PlatformCatalog",
    "PlatformProfile",
    "Resolution",
    "SCHEMA_VERSION",
    "SeekerSpec",
    "SensorSpec",
    "WeaponCatalog",
    "WeaponProfile",
    "compile_catalog",
    "default_catalog",
    "default_weapon_catalog",
    "load_curated_overlay",
    "normalize",
    "write_compiled_catalog",
    "write_compiled_weapons",
]
