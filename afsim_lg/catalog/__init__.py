"""数据驱动组件注册表入口。"""

from afsim_lg.catalog import components as _components
from afsim_lg.catalog.registry import (
    ComponentBuild,
    ComponentDef,
    Parameter,
    build,
    default_for,
    get,
    register,
    validate_registry,
)

__all__ = [
    "ComponentBuild",
    "ComponentDef",
    "Parameter",
    "build",
    "default_for",
    "get",
    "register",
    "validate_registry",
]
