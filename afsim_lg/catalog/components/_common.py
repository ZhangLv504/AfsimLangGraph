"""组件构建共用辅助。"""

from afsim_lg.afsim_ir import Component


def dedent(lines: list[str]) -> list[str]:
    return [line[3:] if line.startswith("   ") else line for line in lines]


def rehead(lines: list[str], old: str, new: str) -> str:
    return "\n".join(dedent(lines)).replace(old, new, 1) + "\n"


def component(
    key: str,
    text: str,
    mounts: tuple[str, ...],
    *,
    family: str,
    base_type: str,
) -> Component:
    return Component(
        key=key,
        family=family,
        name=key,
        base_type=base_type,
        text=text,
        mounts=mounts,
    )
