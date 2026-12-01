"""AFSIM IR 的结构校验。"""

from __future__ import annotations

import re

from afsim_lg.afsim_ir.nodes import Scenario

_COMPONENT_DEF = re.compile(r"^(sensor|weapon|processor|comm)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
# IADS 插件处理器基类型是官方类名，不含 PROCESSOR 后缀
_IADS_PROCESSOR_BASES = frozenset(
    {
        "WSF_UNCLASS_ASSET_MANAGER",
        "WSF_UNCLASS_BM",
        "WSF_UNCLASS_DISSEMINATE_C2",
        "WSF_SIMPLE_SENSORS_MANAGER",
        "WSF_WEAPONS_MANAGER_SAM",
    }
)


def validate_ir(ir: Scenario, external_names: set[str] | None = None) -> list[str]:
    external = external_names or set()
    errors: list[str] = []
    type_names = [item.name for item in ir.platform_types]
    known_types = set(type_names) | external
    if len(type_names) != len(set(type_names)):
        errors.append("IR 存在重复 platform_type 名称")
    for item in ir.platform_types:
        if item.base_type and item.base_type != "WSF_PLATFORM" and item.base_type not in known_types:
            errors.append(f"platform_type {item.name} 的 base_type 未定义：{item.base_type}")
        component_names = [component.name for component in item.components]
        if len(component_names) != len(set(component_names)):
            errors.append(f"platform_type {item.name} 存在重复组件名")
        for component in item.components:
            base = component.base_type or ""
            if component.family == "sensor" and base.startswith("WSF_") and "SENSOR" not in base:
                errors.append(f"platform_type {item.name} 的 sensor {component.name} 基类型类别不符：{base}")
            if (
                component.family == "processor"
                and base.startswith("WSF_")
                and "PROCESSOR" not in base
                and base not in _IADS_PROCESSOR_BASES
            ):
                errors.append(f"platform_type {item.name} 的 processor {component.name} 基类型类别不符：{base}")
            if component.family == "comm" and base.startswith("WSF_") and "COMM" not in base:
                errors.append(f"platform_type {item.name} 的 comm {component.name} 基类型类别不符：{base}")
    instance_names = [item.name for item in ir.platforms]
    if len(instance_names) != len(set(instance_names)):
        errors.append("IR 存在重复平台实例名")
    for item in ir.platforms:
        if item.type_name not in known_types:
            errors.append(f"平台 {item.name} 引用了未定义类型：{item.type_name}")
        if item.type_name == "WSF_PLATFORM":
            for line in item.lines:
                match = _COMPONENT_DEF.match(line)
                if match:
                    errors.append(f"平台 {item.name} 直接继承 WSF_PLATFORM，不得定义 {match.group(1)} {match.group(2)}")
    return errors
