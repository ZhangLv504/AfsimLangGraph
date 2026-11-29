"""数据驱动组件注册表。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from afsim_lg.afsim_ir import Component, PlatformType, Scenario, validate_ir


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    default: object
    kind: str = "number"
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[object, ...] = ()
    nullable: bool = False

    def validate(self, value: object) -> None:
        if value is None:
            if self.nullable:
                return
            raise ValueError(f"{self.name} 不能为 None")
        if self.kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{self.name} 必须是数字")
            if not math.isfinite(float(value)):
                raise ValueError(f"{self.name} 必须是有限数字")
            if self.minimum is not None and value < self.minimum:
                raise ValueError(f"{self.name} 小于下限 {self.minimum:g}")
            if self.maximum is not None and value > self.maximum:
                raise ValueError(f"{self.name} 大于上限 {self.maximum:g}")
        elif self.kind == "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{self.name} 必须是整数")
            if self.minimum is not None and value < self.minimum:
                raise ValueError(f"{self.name} 小于下限 {self.minimum:g}")
            if self.maximum is not None and value > self.maximum:
                raise ValueError(f"{self.name} 大于上限 {self.maximum:g}")
        elif self.kind == "bool":
            if not isinstance(value, bool):
                raise ValueError(f"{self.name} 必须是布尔值")
        elif self.kind == "enum":
            if value not in self.choices:
                raise ValueError(f"{self.name} 必须是 {self.choices} 之一")
        else:
            raise ValueError(f"未知参数类型：{self.kind}")


@dataclass(frozen=True, slots=True)
class ComponentBuild:
    component: Component | None
    lines: tuple[str, ...] = ()
    mounts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ComponentDef:
    key: str
    family: str
    domains: tuple[str, ...]
    parameters: tuple[Parameter, ...]
    builder: Callable[[dict], ComponentBuild]
    evidence: tuple[str, ...]
    support_level: str
    acceptance: tuple[str, ...]
    description: str = ""

    def defaults(self) -> dict:
        return {parameter.name: parameter.default for parameter in self.parameters}


_REGISTRY: dict[str, ComponentDef] = {}
_DEFAULTS: dict[tuple[str, str | None], str] = {}


def register(definition: ComponentDef, *, default: bool = False) -> None:
    if definition.key in _REGISTRY:
        raise ValueError(f"组件已注册：{definition.key}")
    _REGISTRY[definition.key] = definition
    if default:
        for domain in definition.domains:
            key = (definition.family, domain)
            previous = _DEFAULTS.get(key)
            if previous is not None and previous != definition.key:
                raise ValueError(f"组件 {definition.family}/{domain} 已有默认变体 {previous}")
            _DEFAULTS[key] = definition.key


def get(key: str) -> ComponentDef:
    try:
        return _REGISTRY[key]
    except KeyError as exc:
        raise KeyError(f"组件未注册：{key}") from exc


def default_for(family: str, domain: str | None = None) -> ComponentDef:
    if domain is not None:
        key = _DEFAULTS.get((family, domain))
        if key is None:
            raise KeyError(f"组件族 {family} 不支持域 {domain}")
        return get(key)
    key = _DEFAULTS.get((family, None))
    if key is None:
        key = next(
            (value for (registered_family, _), value in _DEFAULTS.items() if registered_family == family),
            None,
        )
    if key is None:
        raise KeyError(f"组件族 {family} 没有默认变体")
    return get(key)


def build(key: str, params: dict | None = None) -> ComponentBuild:
    definition = get(key)
    supplied = dict(params or {})
    known = {parameter.name for parameter in definition.parameters}
    unknown = sorted(set(supplied) - known)
    if unknown:
        raise ValueError(f"{key} 存在未知参数：{unknown}")
    values = definition.defaults()
    values.update(supplied)
    for parameter in definition.parameters:
        parameter.validate(values[parameter.name])
    return definition.builder(values)


def validate_registry(project_root) -> list[str]:
    errors: list[str] = []
    for definition in _REGISTRY.values():
        if not definition.domains:
            errors.append(f"{definition.key} 未声明可用域")
        if not definition.evidence:
            errors.append(f"{definition.key} 未声明 evidence")
        for path in definition.evidence:
            if not (project_root / path).is_file():
                errors.append(f"{definition.key} evidence 不存在：{path}")
        if definition.support_level not in {"supported", "approximated", "unsupported"}:
            errors.append(f"{definition.key} support_level 非法：{definition.support_level}")
        try:
            result = build(definition.key)
            if result.component is not None:
                ir = Scenario(
                    duration_sec=60,
                    platform_types=(
                        PlatformType(
                            "REGISTRY_TEST",
                            "WSF_PLATFORM",
                            ("platform_type REGISTRY_TEST WSF_PLATFORM",),
                            components=(result.component,),
                        ),
                    ),
                )
                errors.extend(validate_ir(ir))
        except Exception as exc:
            errors.append(f"{definition.key} 默认构建失败：{exc}")
    return errors
