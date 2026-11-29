"""AFSIM 平台与组件类型目录。

从安装目录的 demos 提取**真实存在**的类型名，用于回答一类问题：「这个机制
AFSIM 到底有没有」。数据只读、可重建、不含任何作者判断——判断写在
`laydown/capability.py` 的规则表里，本模块只提供可复核的证据。

用途有两个：

1. `scripts/probe_afsim_capability.py` 复核能力边界规则里的 `afsim_side` 标注；
   AFSIM 升级或换安装后重跑一次即可。
2. 后续 R6 组件注册表的骨架（类型名 + 基类链 + 所属插件）。

这里刻意不解析 include、不算基类链、不做性能提取：那些属于 R6 的范围，先只
保留「名字存在性」这一层最小事实。
"""

import json
import re
from pathlib import Path

from afsim_lg.config import Settings, get_settings

# 顶格声明才是类型定义；缩进的同名行是平台内部的实例
PLATFORM_TYPE_RE = re.compile(r"^platform_type[ \t]+(\S+)(?:[ \t]+(\S+))?[ \t]*$", re.M)
COMPONENT_TYPE_RE = re.compile(
    r"^(sensor|weapon|comm|processor|filter|mover|launcher|jammer)[ \t]+(\S+)"
    r"(?:[ \t]+(\S+))?[ \t]*$",
    re.M,
)

CACHE_NAME = "afsim_types.json"
# 提取规则变化时递增：旧缓存里的结果会与新规则不一致
EXTRACTION_VERSION = 2


def _doc_names(afsim_home: Path) -> set[str]:
    """文档页名与子目录名：AFSIM 的模型文档一页对应一个机制。

    demos 里只声明被场景用到的类型；很多能力（如 cyber、space mover）只在
    文档里有独立页面，不扫文档就会把「有」误判成「没有」。
    """
    docs = afsim_home / "documentation" / "html" / "docs"
    names: set[str] = set()
    if not docs.is_dir():
        return names
    for path in docs.rglob("*"):
        if path.is_dir():
            names.add(path.name)
        elif path.suffix == ".html":
            names.add(path.stem)
    return names


def _plugin_names(afsim_home: Path) -> set[str]:
    """插件目录名：wsf_plugins/wsf_* 与 core/wsf_* 一个目录对应一个模型族。"""
    names: set[str] = set()
    roots = (
        afsim_home / "swdev" / "src" / "wsf_plugins",
        afsim_home / "swdev" / "src" / "core",
    )
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.iterdir():
            if path.is_dir():
                names.add(path.name)
    return names


def cache_path(settings: Settings | None = None) -> Path:
    """缓存位置：与 RAG 索引同级的 data/ 目录，不进 git。

    Args:
        settings: 可注入的配置，测试时使用。

    Returns:
        缓存 JSON 的完整路径。
    """
    settings = settings or get_settings()
    return settings.rag_dir.parent / CACHE_NAME


def _read_normalized(path: Path) -> str:
    """按 \\n 归一化读取。

    AFSIM 的 demo 是 Windows 文件，行尾残留的 \\r 会让 `$` 锚点全部失效，
    结果是**静默漏掉声明**而不是报错——这是 MCP 项目明确记录过的坑。
    """
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def build_catalog(settings: Settings | None = None) -> dict:
    """扫 demos 提取类型名。

    Args:
        settings: 可注入的配置，测试时使用。

    Returns:
        含 `platform_types`、`components`、`demos_dir`、`extraction_version` 的字典。
    """
    settings = settings or get_settings()
    demos = settings.afsim_home / "demos"
    platform_types: set[str] = set()
    components: dict[str, set[str]] = {}
    files = 0

    if demos.is_dir():
        for path in demos.rglob("*.txt"):
            text = _read_normalized(path)
            if not text:
                continue
            files += 1
            for match in PLATFORM_TYPE_RE.finditer(text):
                platform_types.add(match.group(1))
            for match in COMPONENT_TYPE_RE.finditer(text):
                kind, name = match.group(1), match.group(2)
                components.setdefault(kind, set()).add(name)

    return {
        "extraction_version": EXTRACTION_VERSION,
        "demos_dir": str(demos),
        "demo_files": files,
        "platform_types": sorted(platform_types),
        "components": {kind: sorted(names) for kind, names in sorted(components.items())},
        "doc_names": sorted(_doc_names(settings.afsim_home)),
        "plugin_names": sorted(_plugin_names(settings.afsim_home)),
    }


def load_catalog(refresh: bool = False, settings: Settings | None = None) -> dict:
    """读取类型目录；缓存缺失、损坏或要求刷新时重建并落盘。

    Args:
        refresh: 强制重建。
        settings: 可注入的配置，测试时使用。

    Returns:
        类型目录字典。
    """
    settings = settings or get_settings()
    path = cache_path(settings)
    if not refresh and path.is_file():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("extraction_version") == EXTRACTION_VERSION:
                return cached
        except (OSError, ValueError):
            # 缓存坏了就重建，不让一个损坏文件挡住复核
            pass
    catalog = build_catalog(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    except OSError:
        # 写不了缓存不影响本次查询，下次再重建
        pass
    return catalog


def all_names(catalog: dict | None = None) -> list[str]:
    """四类名字的并集：平台类型、组件类型、文档页名、插件目录名。

    四类互补，缺任何一类都会把「AFSIM 有」误判成「没有」——demos 只声明被
    场景用到的类型，文档页和插件目录才覆盖模型族本身。

    Args:
        catalog: 已加载的目录；为 None 时自动加载。

    Returns:
        去重后的名字列表。
    """
    catalog = catalog if catalog is not None else load_catalog()
    names = set(catalog.get("platform_types") or [])
    for kind_names in (catalog.get("components") or {}).values():
        names.update(kind_names)
    names.update(catalog.get("doc_names") or [])
    names.update(catalog.get("plugin_names") or [])
    return sorted(names)


def search(keyword: str, catalog: dict | None = None) -> list[str]:
    """按子串查名字，大小写不敏感。

    Args:
        keyword: 子串，例如 `"cyber"`、`"chaff"`。
        catalog: 已加载的目录；为 None 时自动加载。

    Returns:
        命中的名字（升序）；无命中时为空列表。
    """
    needle = keyword.lower()
    return [name for name in all_names(catalog) if needle in name.lower()]


def count(keyword: str, catalog: dict | None = None) -> int:
    """命中数量，供规则复核使用。

    Args:
        keyword: 子串。
        catalog: 已加载的目录；为 None 时自动加载。

    Returns:
        命中个数。
    """
    return len(search(keyword, catalog))
