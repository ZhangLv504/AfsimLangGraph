"""不可变 AFSIM 中间表示与生成文件容器。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TextBlock:
    """保留 AFSIM 语法原文的不可变文本岛。"""

    name: str
    text: str


@dataclass(frozen=True, slots=True)
class Component:
    """可复用组件定义；key 保持既有组件名，text 保留精确语法。"""

    key: str
    family: str
    name: str
    base_type: str | None
    text: str
    mounts: tuple[str, ...] = ()
    parameters: tuple[tuple[str, str], ...] = ()

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(self.text.splitlines())

    @property
    def filename(self) -> str:
        return f"components/{self.key.lower()}.txt"

    def fingerprint(self) -> str:
        return self.key


@dataclass(frozen=True, slots=True)
class PlatformType:
    name: str
    base_type: str
    lines: tuple[str, ...]
    components: tuple[Component, ...] = ()
    parameters: tuple[tuple[str, str], ...] = ()

    def fingerprint(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class PlatformInstance:
    name: str
    type_name: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BlueprintFile:
    name: str
    text: str


@dataclass(frozen=True, slots=True)
class Scenario:
    duration_sec: float
    globals: tuple[TextBlock, ...] = ()
    platform_types: tuple[PlatformType, ...] = ()
    platforms: tuple[PlatformInstance, ...] = ()
    event_output: TextBlock | None = None
    main_lines: tuple[str, ...] = ()
    files: tuple[BlueprintFile, ...] = ()
    components: tuple[Component, ...] = ()
    metadata: tuple[tuple[str, str], ...] = ()


class GeneratedFiles(dict[str, str]):
    """保持原 dict 契约，同时携带生成它的 IR。"""

    def __init__(self, files: dict[str, str], ir: Scenario):
        super().__init__(files)
        self.ir = ir
