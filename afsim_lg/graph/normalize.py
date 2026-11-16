"""生成文本的确定性修补。

7B 在多组件场景（武器 + 效果 + 脚本 + 挂载）里会反复犯同一类语法错误：
修好一处又破坏另一处，提示词补到一定程度后收益递减。这里只处理“引擎
报错文案已经给出唯一修法”的机械问题，不碰平台结构、装备选择这类语义
决策，避免与模型意图冲突。

每条规则都要求：改写后的文本与原文只差这一处，且改写方式在 AFSIM
文档或引擎报错里有明确依据。
"""

import re

# 脚本里声明数值变量时不能带单位，`double T = 10 sec;` 会让脚本编译失败
# 行内空白一律用 [ \t]：MULTILINE 下 \s 会吃掉换行，把下一行拼进本行
SCRIPT_NUMBER_UNIT_RE = re.compile(
    r"(?m)^([ \t]*(?:double|int|float)[ \t]+[A-Za-z_]\w*[ \t]*=[ \t]*)"
    r"([-+]?\d+(?:\.\d+)?)[ \t]*[A-Za-z][A-Za-z0-9_]*[ \t]*;"
)
# mover 块里只允许 mover 自己的命令；speed/altitude/position 属于 route
MOVER_STRIP_COMMANDS = ("speed", "altitude", "position")
# weapon_effects 的引用只有名字，定义还带类型 token
EFFECTS_REF_RE = re.compile(r"(?mi)^[ \t]*weapon_effects[ \t]+([A-Za-z_]\w*)[ \t]*$")
EFFECTS_DEF_RE = re.compile(
    r"(?mi)^[ \t]*weapon_effects[ \t]+([A-Za-z_]\w*)[ \t]+\S+"
)
# 补出来的效果块内容：AFSIM 自带的外推杀伤模型，参数取常见量级
EFFECTS_TEMPLATE = (
    "weapon_effects {name} WSF_GRADUATED_LETHALITY\n"
    "   radius_and_pk 50.0 m 1.0\n"
    "end_weapon_effects\n"
)
# 相邻且坐标完全相同的 position 会让引擎报 Coincident waypoints
POSITION_RE = re.compile(r"^position\b", re.I)
# 模型偶尔把 effects 定义写成 platform_type，块名与闭合标记一起改回即可
EFFECTS_MISFILED_RE = re.compile(
    r"(?m)^([ \t]*)platform_type[ \t]+([A-Za-z_]\w*)[ \t]+"
    r"(WSF_(?:GRADUATED|SPHERICAL|TABULATED|NUCLEAR)_LETHALITY)[ \t]*$"
)


def _strip_script_units(text: str) -> tuple[str, int]:
    """删除 script_variables 里数值变量后面的单位。"""
    # 只改 script_variables 段，on_update 里的表达式单位是合法且必要的
    def fix_block(match: re.Match) -> str:
        """在单个 script_variables 块内做替换并统计改动次数。"""
        block = match.group(0)
        fixed, count = SCRIPT_NUMBER_UNIT_RE.subn(r"\1\2;", block)
        fix_block.changes += count
        return fixed

    fix_block.changes = 0
    result = re.sub(
        r"(?ms)^[ \t]*script_variables\b.*?^[ \t]*end_script_variables",
        fix_block,
        text,
    )
    return result, fix_block.changes


def _strip_mover_commands(text: str) -> tuple[str, int]:
    """删除 mover 块内的 speed/altitude/position 行。

    mover 只需类型与 end_mover；速度和高度由 route 或 platform 提供，
    块内留空是合法的（语料里 `mover WSF_GROUND_MOVER end_mover` 即此形）。
    """
    lines = text.splitlines()
    out: list[str] = []
    in_mover = False
    removed = 0
    for line in lines:
        lowered = line.strip().lower()
        if re.match(r"^mover\b", lowered):
            # 单行写法 `mover X end_mover` 不需要跟踪
            in_mover = "end_mover" not in lowered
            out.append(line)
            continue
        if in_mover and re.match(r"^end_mover\b", lowered):
            in_mover = False
            out.append(line)
            continue
        if in_mover and re.match(
            rf"^(?:{'|'.join(MOVER_STRIP_COMMANDS)})\b", lowered
        ):
            removed += 1
            continue
        out.append(line)
    return "\n".join(out), removed


def _add_missing_effects(files: dict[str, str]) -> list[str]:
    """为被引用但没有定义的 weapon_effects 补默认定义块。

    引擎报 "Undefined weapon_effects for platform weapon" 时，唯一修法就是
    补同名定义块；这里直接补到 main.txt 末尾，避免模型再漏一次。
    """
    joined = "\n".join(files.values())
    defined = {m.group(1).lower() for m in EFFECTS_DEF_RE.finditer(joined)}
    missing = [
        name
        for name in dict.fromkeys(m.group(1) for m in EFFECTS_REF_RE.finditer(joined))
        if name.lower() not in defined
    ]
    if not missing or "main.txt" not in files:
        return []
    block = "\n" + "".join(EFFECTS_TEMPLATE.format(name=name) for name in missing)
    files["main.txt"] = files["main.txt"].rstrip() + "\n" + block
    return missing


def _dedupe_positions(text: str) -> tuple[str, int]:
    """删除相邻且完全相同的 position 行。

    route 里出现两个相同坐标会报 Coincident waypoints，引擎没有别的修法。
    """
    lines = text.splitlines()
    out: list[str] = []
    removed = 0
    previous = ""
    for line in lines:
        stripped = line.strip()
        if POSITION_RE.match(stripped):
            if stripped.lower() == previous:
                removed += 1
                continue
            previous = stripped.lower()
        else:
            previous = ""
        out.append(line)
    return "\n".join(out), removed


def _fix_effects_as_platform_type(text: str) -> tuple[str, int]:
    """把误写成 platform_type 的杀伤效果块改回 weapon_effects。"""
    lines = text.splitlines()
    fixed = 0
    for index, line in enumerate(lines):
        match = EFFECTS_MISFILED_RE.match(line)
        if not match:
            continue
        indent, name, effect_type = match.group(1), match.group(2), match.group(3)
        lines[index] = f"{indent}weapon_effects {name} {effect_type}"
        # 块很短，向后找到第一条 end_platform_type 即为它的闭合标记
        for later in range(index + 1, len(lines)):
            if lines[later].strip().lower() == "end_platform_type":
                lines[later] = f"{indent}end_weapon_effects"
                break
        fixed += 1
    return "\n".join(lines), fixed


def normalize_files(files: dict[str, str]) -> tuple[dict[str, str], list[dict]]:
    """对生成文件做确定性修补。

    Args:
        files: 文件名到内容的映射，会被就地修改。

    Returns:
        修补后的文件映射与改动记录；没有改动时记录为空列表。
    """
    notes: list[dict] = []
    for name, text in list(files.items()):
        if not text.strip():
            continue
        fixed, units = _strip_script_units(text)
        fixed, mover_rows = _strip_mover_commands(fixed)
        fixed, effects_misfiled = _fix_effects_as_platform_type(fixed)
        fixed, duplicate_positions = _dedupe_positions(fixed)
        if fixed != text:
            files[name] = fixed
            notes.append(
                {
                    "file": name,
                    "script_units": units,
                    "mover_commands": mover_rows,
                    "effects_as_platform_type": effects_misfiled,
                    "duplicate_positions": duplicate_positions,
                }
            )

    effects = _add_missing_effects(files)
    if effects:
        notes.append({"file": "main.txt", "added_weapon_effects": effects})
    return files, notes
