"""从降级 IR 行序列中提取内联组件定义。"""

from __future__ import annotations

import re

from afsim_lg.afsim_ir.nodes import Component

_COMPONENT_DEF = re.compile(
    r"^\s*(sensor|weapon|processor|comm)\s+([A-Za-z_][A-Za-z0-9_]*)\s+"
    r"(WSF_[A-Za-z0-9_]+)\s*$"
)


def parse_type_components(lines: tuple[str, ...]) -> tuple[Component, ...]:
    components: list[Component] = []
    index = 0
    while index < len(lines):
        match = _COMPONENT_DEF.match(lines[index])
        if match is None:
            index += 1
            continue
        family, name, base_type = match.groups()
        end = index + 1
        while end < len(lines) and lines[end].strip() != f"end_{family}":
            end += 1
        block = lines[index : end + 1]
        text = "\n".join(line[3:] if line.startswith("   ") else line for line in block) + "\n"
        components.append(
            Component(
                key=name,
                family=family,
                name=name,
                base_type=base_type,
                text=text,
            )
        )
        index = end + 1
    return tuple(components)
