"""运行产物设备解析：把渲染工程里的 platform_type 挂载块还原成结构化设备列表。

前端兵力树需要「点平台实例看挂载设备、点设备看参数」。设备参数只存在于
渲染文本（单文件 main.txt，或蓝图 components/*.txt 的具名组件定义）里，
数据库只存了装备类别（radar/comm…），不够用。这里按 AFSIM 块结构做一次
确定性解析：platform_type 子块 → 设备（slot/类型/参数），蓝图引用名再回溯
到 components 定义合并参数，edit platform 行为块按实例追加。
解析失败或产物缺失时返回空映射，调用方回退到装备类别兜底。
"""

from __future__ import annotations

import re
from pathlib import Path

DEVICE_KINDS = ("sensor", "weapon", "processor", "comm", "mover")
_COMPONENT_HEAD_RE = re.compile(
    r"^(sensor|weapon|processor|comm)\s+(\S+)(?:\s+(\S+))?\s*$"
)
_PLATFORM_TYPE_RE = re.compile(r"^platform_type\s+(\S+)")
_PLATFORM_INSTANCE_RE = re.compile(r"^platform\s+(\S+)\s+(\S+)\s*$")
_EDIT_PLATFORM_RE = re.compile(r"^edit\s+platform\s+(\S+)\s*$")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _clean(line: str) -> str:
    stripped = line.strip()
    if stripped.startswith(("#", "//")):
        return ""
    # 行尾注释：渲染文本的参数值不会带 #，直接切掉 " #..." 段
    body = line.split(" #", 1)[0]
    return body.strip()


def _find_block_end(lines: list[str], start: int, kind: str, indent: int) -> int:
    """从 start 的块头行出发找同缩进的 end_<kind>，返回其行号（找不到则文件尾）。"""
    end_token = f"end_{kind}"
    for j in range(start + 1, len(lines)):
        if _indent(lines[j]) == indent and _clean(lines[j]) == end_token:
            return j
    return len(lines)


def _has_matching_end(lines: list[str], start: int, indent: int, token: str) -> bool:
    end_token = f"end_{token}"
    for j in range(start + 1, len(lines)):
        if not lines[j].strip():
            continue
        if _indent(lines[j]) < indent:
            return False
        if _indent(lines[j]) == indent and _clean(lines[j]) == end_token:
            return True
    return False


def _flatten_properties(block_lines: list[str]) -> list[dict]:
    """把设备块内部行拍平成 [{name, value}]，子块用点路径前缀（transmitter.power）。"""
    props: list[dict] = []
    stack: list[tuple[int, str]] = []
    i = 0
    while i < len(block_lines):
        raw = block_lines[i]
        stripped = _clean(raw)
        if not stripped:
            i += 1
            continue
        indent = _indent(raw)
        first, _, rest = stripped.partition(" ")
        rest = rest.strip()
        if first == "script":
            # 脚本体不是参数：整段跳过到同缩进 end_script
            i += 1
            while i < len(block_lines) and not (
                _indent(block_lines[i]) == indent and _clean(block_lines[i]) == "end_script"
            ):
                i += 1
            i += 1
            continue
        if first.startswith("end_"):
            if stack and stack[-1][0] == indent and stack[-1][1] == first[4:]:
                stack.pop()
            i += 1
            continue
        # 单 token 且后续有同缩进 end_<token>、下一非空行更深 → 子块头
        if not rest and _has_matching_end(block_lines, i, indent, first):
            nxt = next(
                (k for k in range(i + 1, len(block_lines)) if block_lines[k].strip()),
                None,
            )
            if nxt is not None and _indent(block_lines[nxt]) > indent:
                while stack and stack[-1][0] >= indent:
                    stack.pop()
                stack.append((indent, first))
                i += 1
                continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        name = ".".join([item[1] for item in stack] + [first])
        props.append({"name": name, "value": rest})
        i += 1
    return props


def _device_from_header(tokens: list[str], props: list[dict]) -> dict | None:
    if tokens and tokens[0] == "add":
        tokens = tokens[1:]
    if not tokens or tokens[0] not in DEVICE_KINDS:
        return None
    kind = tokens[0]
    if kind == "mover":
        slot, type_name = "mover", tokens[1] if len(tokens) > 1 else ""
    else:
        slot = tokens[1] if len(tokens) > 1 else ""
        type_name = tokens[2] if len(tokens) > 2 else ""
    return {
        "slot": slot,
        "kind": kind,
        "type": type_name,
        "base_type": type_name if type_name.startswith("WSF_") else "",
        "properties": props,
    }


def _parse_child_devices(
    lines: list[str], start: int, end: int, child_indent: int
) -> list[dict]:
    """解析 platform_type / edit platform 块内的直接子设备块。"""
    devices: list[dict] = []
    i = start
    while i < end:
        raw = lines[i]
        stripped = _clean(raw)
        if not stripped or _indent(raw) != child_indent:
            i += 1
            continue
        tokens = stripped.split()
        head = tokens[1] if tokens and tokens[0] == "add" and len(tokens) > 1 else tokens[0]
        if head not in DEVICE_KINDS:
            i += 1
            continue
        block_end = _find_block_end(lines, i, head, child_indent)
        block_end = min(block_end, end)
        device = _device_from_header(tokens, _flatten_properties(lines[i + 1 : block_end]))
        if device is not None:
            devices.append(device)
        i = block_end + 1
    return devices


def _first_child_indent(lines: list[str], start: int, end: int) -> int | None:
    for j in range(start + 1, end):
        if lines[j].strip():
            return _indent(lines[j])
    return None


def parse_run_devices(run_dir: Path) -> dict[str, list[dict]]:
    """解析一个运行目录的全部工程文本，返回实例名 → 设备列表。

    设备 = platform_type 挂载块（按实例共享）+ edit platform 行为块追加，
    蓝图组件引用名会回溯到 components 定义合并参数。
    """
    texts: list[str] = []
    for name in ("main.txt", "globals.txt"):
        path = run_dir / name
        if path.is_file():
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
    for sub in ("components", "customer"):
        folder = run_dir / sub
        if folder.is_dir():
            for path in sorted(folder.glob("*.txt")):
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
    if not texts:
        return {}

    definitions: dict[str, dict] = {}
    type_devices: dict[str, list[dict]] = {}
    instance_type: dict[str, str] = {}
    instance_extra: dict[str, list[dict]] = {}

    for text in texts:
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            raw = lines[i]
            stripped = _clean(raw)
            indent = _indent(raw)
            if indent == 0 and stripped:
                match = _COMPONENT_HEAD_RE.match(stripped)
                type_match = _PLATFORM_TYPE_RE.match(stripped)
                inst_match = _PLATFORM_INSTANCE_RE.match(stripped)
                edit_match = _EDIT_PLATFORM_RE.match(stripped)
                if match:
                    kind, name, base = match.group(1), match.group(2), match.group(3) or ""
                    block_end = _find_block_end(lines, i, kind, 0)
                    definitions[name.lower()] = {
                        "kind": kind,
                        "base_type": base,
                        "properties": _flatten_properties(lines[i + 1 : block_end]),
                    }
                    i = block_end + 1
                    continue
                if type_match:
                    type_name = type_match.group(1)
                    block_end = _find_block_end(lines, i, "platform_type", 0)
                    child_indent = _first_child_indent(lines, i, block_end)
                    if child_indent is not None:
                        type_devices[type_name] = _parse_child_devices(
                            lines, i + 1, block_end, child_indent
                        )
                    i = block_end + 1
                    continue
                if edit_match and _clean(lines[i]) != "edit platform":
                    block_end = _find_block_end(lines, i, "platform", 0)
                    child_indent = _first_child_indent(lines, i, block_end)
                    if child_indent is not None:
                        extra = _parse_child_devices(lines, i + 1, block_end, child_indent)
                        if extra:
                            instance_extra.setdefault(edit_match.group(1), []).extend(extra)
                    i = block_end + 1
                    continue
                if inst_match and inst_match.group(2).lower() != "edit":
                    instance_type[inst_match.group(1)] = inst_match.group(2)
            i += 1

    def resolve(device: dict) -> dict:
        definition = definitions.get(str(device.get("type", "")).lower())
        if definition and definition["kind"] == device["kind"]:
            merged: dict[str, str] = {}
            order: list[str] = []
            for prop in definition["properties"] + list(device["properties"]):
                if prop["name"] not in merged:
                    order.append(prop["name"])
                merged[prop["name"]] = prop["value"]
            return {
                **device,
                "base_type": definition["base_type"],
                "properties": [{"name": n, "value": merged[n]} for n in order],
            }
        return device

    result: dict[str, list[dict]] = {}
    for instance, type_name in instance_type.items():
        devices = [resolve(dict(d)) for d in type_devices.get(type_name, [])]
        seen = {(d["kind"], d["slot"], d["type"]) for d in devices}
        for extra in instance_extra.get(instance, []):
            resolved = resolve(extra)
            key = (resolved["kind"], resolved["slot"], resolved["type"])
            if key not in seen:
                devices.append(resolved)
                seen.add(key)
        result[instance] = devices
    # edit platform 提到但实例行缺失的旧产物：extra 本身即其设备
    for instance, extras in instance_extra.items():
        if instance not in result and extras:
            result[instance] = [resolve(d) for d in extras]
    return result
