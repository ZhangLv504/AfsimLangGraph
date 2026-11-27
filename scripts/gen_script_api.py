"""一次性生成 afsim_lg/laydown/script_api.py。

来源：documentation/html/docs/script/*.html 的 Sphinx 成员索引
（`<dt id="ClassName.Member">`），覆盖 314 个脚本类的公开成员。
"""

import collections
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from afsim_lg.config import get_settings

MEMBER_RE = re.compile(r'<dt id="([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)"')

# prompt 里要列给模型的常见类，按这个顺序输出便于阅读
FOCUS = (
    "WsfPlatform",
    "WsfWeapon",
    "WsfSimulation",
    "WsfTrack",
    "WsfTrackList",
    "WsfLocalTrackList",
    "WsfSensor",
    "WsfComm",
    "WsfProcessor",
    "WsfMessage",
)


def main() -> None:
    settings = get_settings()
    source = settings.afsim_home / "documentation" / "html" / "docs" / "script"
    output = settings.project_root / "afsim_lg" / "laydown" / "script_api.py"
    members: dict[str, set[str]] = collections.defaultdict(set)
    for path in source.glob("*.html"):
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in MEMBER_RE.finditer(text):
            members[match.group(1)].add(match.group(2))

    platform = sorted(members.get("WsfPlatform", set()))
    all_names = sorted({name for group in members.values() for name in group})

    lines = [
        '"""AFSIM 2.9 脚本 API 白名单，用于校验行为片段里的方法调用。',
        "",
        "数据来源：`documentation/html/docs/script/*.html` 里的成员索引，",
        "构建时离线提取，运行时不读文档。",
        "",
        "白名单比黑名单可靠：黑名单只能拦住已知写错的调用，白名单能拦住所有",
        "文档里不存在的名字，包括模型临场编出来的方法。",
        '"""',
        "",
        f"# {len(members)} 个脚本类的成员总数 {len(all_names)}（去重后）",
        "# WsfPlatform 的成员单独列出，因为 PLATFORM.Xxx() 是最常见也最容易判定的形式",
        "PLATFORM_METHODS: frozenset[str] = frozenset(",
        "    {",
    ]
    lines += [f'        "{name}",' for name in platform]
    lines += [
        "    }",
        ")",
        "",
        "# 其余类的成员并集，用于校验 obj.Method() 形式；这里不区分对象类型，",
        "# 静态推断变量类型成本太高，只要这个名字在任一脚本类里存在就放行",
        "_ALL_NAMES = (",
        '    "' + " ".join(all_names) + '"',
        ").split()",
        "ALL_METHODS: frozenset[str] = frozenset(_ALL_NAMES)",
        "",
        "# 所有脚本对象共有的基类成员（WsfObject / Object），任意对象都能调用",
        "BASE_METHODS: frozenset[str] = frozenset(",
        "    {",
    ]
    for item in sorted(members.get("WsfObject", set()) | members.get("Object", set())):
        lines.append(f'        "{item}",')
    lines += [
        "    }",
        ")",
        "",
        "# 常用脚本类的成员表：用于校验 `变量.方法()` 形式的调用",
        "CLASS_MEMBERS: dict[str, frozenset[str]] = {",
    ]
    for name in FOCUS:
        lines.append(f'    "{name}": frozenset(')
        lines.append("        {")
        for item in sorted(members.get(name, ())):
            lines.append(f'            "{item}",')
        lines.append("        }")
        lines.append("    ),")
    lines += [
        "}",
        "",
        "",
        "def is_platform_method(name: str) -> bool:",
        '    """判断方法名是否为 WsfPlatform 的成员。',
        "",
        "    Args:",
        "        name: 方法名。",
        "",
        "    Returns:",
        "        属于 WsfPlatform 时为 True。",
        '    """',
        "    return name in PLATFORM_METHODS",
        "",
        "",
        "def is_known_method(name: str) -> bool:",
        '    """判断方法名是否在任一脚本类里存在。',
        "",
        "    Args:",
        "        name: 方法名。",
        "",
        "    Returns:",
        "        存在时为 True。",
        '    """',
        "    return name in ALL_METHODS",
        "",
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"写入 {output} | 类 {len(members)} | 成员 {len(all_names)} | Platform {len(platform)}")


if __name__ == "__main__":
    main()
