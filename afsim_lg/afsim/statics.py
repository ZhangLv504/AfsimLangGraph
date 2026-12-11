"""不运行 mission.exe 的静态引用检查。

只做高置信规则：`platform` 实例引用的 `platform_type` 必须在文件集中定义。
实测 AFSIM 2.9 允许先使用后定义（两遍解析），所以只查“是否定义”，不查顺序。

不检查 `end_` 闭合：demos 里 platform/sensor/processor 既可能是定义块，也
可能是块内引用，仅靠词法栈会大量误报；闭合错误等 mission.exe 报出后，再走
错误关键字检索取对应教训。
"""

import difflib
import re

from afsim_lg.afsim.builtin_types import (
    BUILTIN_TYPES,
    context_allows,
    context_of,
    is_builtin_type,
)

FIRST_TOKEN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\b")
PLATFORM_TYPE_RE = re.compile(r"^platform_type\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.I)
# 只匹配“实例名 + 类型名”两个参数；块内引用（platform <name>）只有一个参数
PLATFORM_INSTANCE_RE = re.compile(
    r"^platform\s+[A-Za-z_][A-Za-z0-9_.-]*\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", re.I
)
MAX_ERRORS = 8
# 顶格 `processor <名字> <类型>` 是定义；带缩进的是 platform_type 内联，已天然挂载
TOP_PROCESSOR_RE = re.compile(
    r"^processor\s+([A-Za-z_][A-Za-z0-9_]*)\s+[A-Za-z_][A-Za-z0-9_]*\s*$", re.I
)
# 平台块内的 processor 行才算挂载：`processor <名字>`（引用定义）或
# `processor <名字> <类型>`（内联定义）。顶格行是定义本身，不算挂载。
PROCESSOR_MOUNT_RE = re.compile(
    r"(?mi)^[ \t]+(?:add[ \t]+)?processor[ \t]+([A-Za-z_][A-Za-z0-9_]*)",
    re.I,
)
PLATFORM_TYPE_HEAD_RE = re.compile(
    r"^platform_type\s+([A-Za-z_][A-Za-z0-9_]*)", re.I
)
LAUNCHED_RE = re.compile(
    r"^launched_platform_type\s+([A-Za-z_][A-Za-z0-9_]*)$", re.I
)
# 实例直接继承 WSF_ 基类型时，块内不能再定义组件，只能写 side/position/route
INSTANCE_HEAD_RE = re.compile(
    r"^platform\s+([A-Za-z_][A-Za-z0-9_]*)\s+(WSF_[A-Za-z0-9_]+)\s*$", re.I
)
COMPONENT_RE = re.compile(r"^(mover|sensor|weapon|processor|comm)\b", re.I)
# `platform <名字> edit` 是 `edit platform <名字>` 的常见写反
EDIT_REVERSED_RE = re.compile(
    r"^platform\s+([A-Za-z_][A-Za-z0-9_]*)\s+edit\s*$", re.I
)
# 组件行：`命令 <名字>` 是定义，`命令 <名字> <类型>` 中类型为 WSF_ 时也是定义
# `add <命令> ...` 是 edit platform 块内的挂载写法（行为片段的标准形态），同样要查引用
COMPONENT_HEAD_RE = re.compile(
    r"^(?:add\s+)?(sensor|weapon|processor|comm)\s+([A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\s+([A-Za-z_][A-Za-z0-9_]*))?\s*$",
    re.I,
)
# 顶格组件行一律是**定义**，包括用户类型派生：`sensor 新名 基类型`。
# 平台类型内的挂载都是缩进的（`   sensor radar XX`），所以列首位置足以区分，
# 不必猜第三个词是不是 WSF_ —— 派生写法里它本来就不是。
COLUMN0_COMPONENT_RE = re.compile(
    r"^(sensor|weapon|processor|comm)\s+([A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\s+[A-Za-z_][A-Za-z0-9_]*)?\s*$",
    re.I,
)
# 带实例名的命令：`命令 <名字> <类型>`
BUILTIN_CALL_RE = re.compile(
    r"(?m)^[ \t]*(platform_type|sensor|weapon|processor|comm|aero|"
    r"launch_computer|weapon_effects)[ \t]+[A-Za-z_][A-Za-z0-9_]*[ \t]+"
    r"(WSF_[A-Za-z0-9_]+)[ \t]*$",
    re.I,
)
# 没有实例名的命令：`命令 <类型>`
BUILTIN_BARE_RE = re.compile(
    r"(?m)^[ \t]*(mover|filter|fuel)[ \t]+(WSF_[A-Za-z0-9_]+)[ \t]*$", re.I
)
# 拼写建议的相似度门槛：过低会把毫无关系的类型名当成候选，反而误导模型
CLOSE_CUTOFF = 0.8


def _iter_code_lines(files: dict[str, str]):
    """逐行产出 (文件名, 行号, 去注释后的内容)。

    跳过 `/* */` 块注释、整行 `#`/`//` 注释，以及 script/execute 区域：
    这些区域里的文本不是 AFSIM 命令，参与匹配会产生误报。
    """
    for name, text in files.items():
        in_comment = False
        skip_until = ""
        for lineno, raw in enumerate(text.splitlines(), 1):
            line, pos = "", 0
            while pos < len(raw):
                if in_comment:
                    end = raw.find("*/", pos)
                    if end == -1:
                        pos = len(raw)
                    else:
                        in_comment = False
                        pos = end + 2
                    continue
                start = raw.find("/*", pos)
                if start == -1:
                    line += raw[pos:]
                    break
                line += raw[pos:start]
                in_comment = True
                pos = start + 2
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", "//")):
                continue
            first = FIRST_TOKEN_RE.match(stripped)
            token = first.group(1).lower() if first else ""
            if skip_until:
                if token == skip_until:
                    skip_until = ""
                continue
            if token in {"script", "execute"} and f"end_{token}" not in stripped.lower():
                skip_until = f"end_{token}"
                continue
            yield name, lineno, stripped


def check_platform_types(files: dict[str, str]) -> list[str]:
    """检查 platform 实例引用的类型是否有定义。

    Args:
        files: 文件名到内容的映射，按写入顺序扫描。

    Returns:
        错误列表；类型都有定义（或为 WSF_ 内置类型）时为空。
    """
    lines = list(_iter_code_lines(files))
    defined = {
        match.group(1).lower()
        for _, _, text in lines
        if (match := PLATFORM_TYPE_RE.match(text))
    }

    errors: list[str] = []
    for name, lineno, text in lines:
        match = PLATFORM_INSTANCE_RE.match(text)
        if not match:
            continue
        ptype = match.group(1)
        # `platform X edit` 由 check_edit_blocks 专门报，这里跳过避免重复提示
        if ptype.lower() == "edit":
            continue
        # WSF_ 前缀是 AFSIM 内置类型，不需要本地定义
        if ptype.lower() in defined or ptype.upper().startswith("WSF_"):
            continue
        errors.append(f"Could not find platform_type {ptype} @ '{name}', line {lineno}")
        if len(errors) >= MAX_ERRORS:
            break
    return errors


def check_unattached_processors(files: dict[str, str]) -> list[str]:
    """检查顶层定义的 processor 是否被某个平台挂载。

    顶层定义只是“可用组件”，platform / platform_type 里还要有一行
    `processor <名字>`（或 `add processor <名字> <类型>`）才会实例化。没有
    挂载时引擎不报错，但脚本的 Fire() 永远不会执行，表现为“编译通过、
    fire 事件为 0”，比编译错误更难定位。

    Args:
        files: 文件名到内容的映射。

    Returns:
        未挂载的 processor 错误列表。
    """
    defined: dict[str, str] = {}
    for name, text in files.items():
        for lineno, raw in enumerate(text.splitlines(), 1):
            # 只认顶格定义；带缩进的 processor 在 platform_type 内联，已挂载
            if not raw or raw[0].isspace():
                continue
            line = raw.split("#", 1)[0].split("//", 1)[0].strip()
            match = TOP_PROCESSOR_RE.match(line)
            if match:
                defined[match.group(1).lower()] = f"{name}, line {lineno}"

    if not defined:
        return []
    joined = "\n".join(files.values())
    mounted = {m.group(1).lower() for m in PROCESSOR_MOUNT_RE.finditer(joined)}
    errors = [
        f"processor {key} 已定义但未挂载到平台 @ '{where}'"
        for key, where in defined.items()
        if key not in mounted
    ]
    return errors[:MAX_ERRORS]


def check_launched_types(files: dict[str, str]) -> list[str]:
    """检查 launched_platform_type 是否指回发射平台自身。

    指回自身时，发射出的实例会继承同样的武器与发射脚本，于是一发射就再
    发射，仿真时间停在 0 点、日志无限增长直到超时。引擎不会报错，只能
    在运行期表现为挂起，因此必须在编译前拦下。

    Args:
        files: 文件名到内容的映射。

    Returns:
        自指错误列表。
    """
    errors: list[str] = []
    for name, text in files.items():
        current = ""
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = raw.split("#", 1)[0].split("//", 1)[0].strip()
            head = PLATFORM_TYPE_HEAD_RE.match(line)
            if head:
                current = head.group(1)
                continue
            if line.lower().startswith("end_platform_type"):
                current = ""
                continue
            match = LAUNCHED_RE.match(line)
            if not match or not current:
                continue
            launched = match.group(1)
            if launched.lower() == current.lower():
                errors.append(
                    f"launched_platform_type {launched} 指回发射平台自身 "
                    f"@ '{name}', line {lineno}"
                )
    return errors[:MAX_ERRORS]


def check_instance_components(files: dict[str, str]) -> list[str]:
    """检查 platform 实例内是否直接定义了 mover/sensor 等组件。

    `platform <实例名> WSF_PLATFORM` 是实例声明，实例里只能写 side、position、
    route 这类运行时属性；mover / sensor / weapon 属于类型定义，必须放进
    platform_type。写在实例里会报 `Unknown mover: mover` 之类的错误，且文案
    看不出真正原因。

    Args:
        files: 文件名到内容的映射。

    Returns:
        实例内定义组件的错误列表。
    """
    errors: list[str] = []
    for name, text in files.items():
        instance = ""
        for lineno, raw in enumerate(text.splitlines(), 1):
            line = raw.split("#", 1)[0].split("//", 1)[0].strip()
            head = INSTANCE_HEAD_RE.match(line)
            if head:
                instance = head.group(1)
                continue
            if line.lower().startswith("end_platform"):
                instance = ""
                continue
            if not instance:
                continue
            match = COMPONENT_RE.match(line)
            if match:
                errors.append(
                    f"platform {instance} 直接继承基类型，实例内不能定义 "
                    f"{match.group(1)} @ '{name}', line {lineno}"
                )
    return errors[:MAX_ERRORS]


def _closest_type(name: str) -> str:
    """找出与错误类型名最接近的官方类型，供报错文案直接给出正确拼写。"""
    matches = difflib.get_close_matches(
        name.upper(), BUILTIN_TYPES, n=1, cutoff=CLOSE_CUTOFF
    )
    return f"，是否应为 {matches[0]}" if matches else ""


def check_builtin_types(files: dict[str, str]) -> list[str]:
    """检查 WSF_ 前缀的类型名是否真实存在且用对了位置。

    引擎对拼错的类型名会报 `Unknown ...`，但文案不带候选；7B 拿到这种报错
    往往换个名字再猜一次。这里按官方 Model Index 守住存在性，并用 difflib
    直接给出正确拼写。类别校验只覆盖 demos 里用法唯一的类型，其余类型
    仅查存在性，避免误杀官方合法写法。

    Args:
        files: 文件名到内容的映射。

    Returns:
        类型错误列表；全部合法时为空。
    """
    errors: list[str] = []
    for name, lineno, text in _iter_code_lines(files):
        # 行尾注释里也常出现类型名，先剥掉再匹配，避免把注释当成调用
        code = text.split("#", 1)[0].split("//", 1)[0].strip()
        call = BUILTIN_CALL_RE.match(code) or BUILTIN_BARE_RE.match(code)
        if not call:
            continue
        context, type_name = call.group(1).lower(), call.group(2)
        if not is_builtin_type(type_name):
            errors.append(
                f"WSF 内置类型未知：{type_name} 用于 {context} @ '{name}', "
                f"line {lineno}{_closest_type(type_name)}"
            )
        elif not context_allows(context, type_name):
            errors.append(
                f"WSF 内置类型错用：{type_name} 是 {context_of(type_name)}，"
                f"不能用于 {context} @ '{name}', line {lineno}"
            )
        if len(errors) >= MAX_ERRORS:
            break
    return errors[:MAX_ERRORS]

def _column0_components(files: dict[str, str]) -> set[str]:
    """收集顶格的组件定义名，含用户类型派生。

    AFSIM 允许 `sensor 客户雷达 默认雷达` 在全局作用域派生一个类型，这种写法
    的第三个词不是 `WSF_`，按“三 token 非 WSF_ 即引用”的老规则会把它当成引用，
    于是派生出来的类型永远“未定义”。这里改成按**列首位置**判定：顶格即定义。

    代价是“顶格书写的挂载行”会被误当成定义；本项目生成器与 demos 的挂载都在
    platform_type 内缩进书写，因此这个前提成立。

    Args:
        files: 文件名到内容的映射。

    Returns:
        小写的组件定义名集合。
    """
    defined: set[str] = set()
    for text in files.values():
        for raw in text.splitlines():
            # 行尾注释会破坏“到行尾”的匹配，先剥掉
            line = raw.split("#", 1)[0].split("//", 1)[0].rstrip()
            if not line or line[0].isspace():
                continue
            match = COLUMN0_COMPONENT_RE.match(line)
            if match:
                defined.add(match.group(2).lower())
    return defined


def check_component_types(files: dict[str, str]) -> list[str]:
    """检查 sensor/weapon/processor/comm 引用的类型是否有定义。

    引擎报 `Could not find weapon JAMMER` 时这一轮已经作废；同一个引用关系
    在编译前就能查出来。三 token 且类型不是 WSF_ 的行是引用，其余是定义；
    顶格行无论第三个词是什么都算定义（派生）。

    Args:
        files: 文件名到内容的映射。

    Returns:
        未定义组件的错误列表。
    """
    lines: list[tuple[str, int, str]] = []
    for name, lineno, text in _iter_code_lines(files):
        # 行尾注释里也可能出现命令名，先剥掉
        code = text.split("#", 1)[0].split("//", 1)[0].strip()
        if match := COMPONENT_HEAD_RE.match(code):
            lines.append((name, lineno, code))

    defined = _column0_components(files) | {
        match.group(2).lower()
        for _, _, code in lines
        if (match := COMPONENT_HEAD_RE.match(code))
        and (match.group(3) is None or match.group(3).upper().startswith("WSF_"))
    }

    errors: list[str] = []
    for name, lineno, code in lines:
        match = COMPONENT_HEAD_RE.match(code)
        if not match or match.group(3) is None:
            continue
        kind, ptype = match.group(1).lower(), match.group(3)
        if ptype.upper().startswith("WSF_") or ptype.lower() in defined:
            continue
        errors.append(f"Could not find {kind} type {ptype} @ '{name}', line {lineno}")
        if len(errors) >= MAX_ERRORS:
            break
    return errors[:MAX_ERRORS]


def check_edit_blocks(files: dict[str, str]) -> list[str]:
    """检查 edit 块位置是否写反。

    给已有平台补组件必须写 `edit platform <名字> ... end_platform`。模型常
    写成 `platform <名字> edit`，引擎会报 `Could not find platform_type edit`，
    文案完全看不出真正原因，修复轮只能瞎猜。

    Args:
        files: 文件名到内容的映射。

    Returns:
        位置写反的错误列表。
    """
    errors: list[str] = []
    for name, lineno, text in _iter_code_lines(files):
        code = text.split("#", 1)[0].split("//", 1)[0].strip()
        match = EDIT_REVERSED_RE.match(code)
        if not match:
            continue
        errors.append(
            f"edit 位置写反：`platform {match.group(1)} edit` 应写成 "
            f"`edit platform {match.group(1)}` @ '{name}', line {lineno}"
        )
        if len(errors) >= MAX_ERRORS:
            break
    return errors[:MAX_ERRORS]
