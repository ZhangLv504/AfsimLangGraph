"""R3.7 AST 门禁：规则层无原文字段，Pipeline 调用图无原文解析。"""

from __future__ import annotations

import ast
import inspect
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pytest

from afsim_lg.laydown.pipeline import PASSES


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = ROOT / "afsim_lg"
RULES_ROOT = PACKAGE_ROOT / "domain" / "rules"
FunctionKey = tuple[str, str]

_FORBIDDEN_RAW_PATHS = (
    ("spec", "raw"),
    ("fact", "ref", "quote"),
    ("fact", "side_ref", "quote"),
    ("fact", "clause"),
    ("fact", "text"),
)
_RAW_PARAMETER_NAMES = {
    "requirement",
    "requirement_text",
    "raw",
    "raw_text",
    "source_text",
}
_REGEX_METHODS = {"search", "match", "fullmatch", "findall", "finditer", "sub", "subn"}


@dataclass(frozen=True)
class _FunctionInfo:
    key: FunctionKey
    node: ast.FunctionDef | ast.AsyncFunctionDef


def _attribute_path(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        prefix = _attribute_path(node.value)
        return (*prefix, node.attr) if prefix else ()
    return ()


def _matched_raw_path(node: ast.AST) -> tuple[str, ...] | None:
    path = _attribute_path(node)
    for forbidden in _FORBIDDEN_RAW_PATHS:
        if path[-len(forbidden):] == forbidden:
            return forbidden
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
        if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
            path = (*_attribute_path(node.args[0]), str(node.args[1].value))
            for forbidden in _FORBIDDEN_RAW_PATHS:
                if path[-len(forbidden):] == forbidden:
                    return forbidden
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        path = (*_attribute_path(node.value), str(node.slice.value))
        for forbidden in _FORBIDDEN_RAW_PATHS:
            if path[-len(forbidden):] == forbidden:
                return forbidden
    return None


def _raw_access_issues(tree: ast.AST, source_name: str) -> list[str]:
    issues = []
    for node in ast.walk(tree):
        matched = _matched_raw_path(node)
        if matched is not None:
            issues.append(
                f"{source_name}:{getattr(node, 'lineno', 0)} 禁止原文访问 {'.'.join(matched)}"
            )
    return issues


def _module_name(path: Path) -> str:
    relative = path.relative_to(PACKAGE_ROOT.parent).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


@lru_cache(maxsize=1)
def _project_sources() -> dict[str, str]:
    return {
        _module_name(path): path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE_ROOT.rglob("*.py"))
    }


@lru_cache(maxsize=1)
def _project_index() -> _SourceIndex:
    return _SourceIndex(_project_sources())


def _imports(tree: ast.Module) -> dict[str, tuple[str, str | None]]:
    imports = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                imports[local] = (local, None)
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imports[alias.asname or alias.name] = (node.module, alias.name)
    return imports


def _call_path(node: ast.AST) -> tuple[str, ...]:
    return _attribute_path(node)


def _canonical_call_path(path: tuple[str, ...], imports: dict) -> tuple[str, ...]:
    if not path:
        return path
    target, symbol = imports.get(path[0], (path[0], None))
    if symbol is None:
        return (target, *path[1:])
    return (target, symbol, *path[1:])


def _collect_functions(body: list[ast.stmt], prefix: str = ""):
    found = {}
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = f"{prefix}{node.name}"
            found[qualname] = node
            found.update(_collect_functions(node.body, f"{qualname}.<locals>."))
        elif isinstance(node, ast.ClassDef):
            found.update(_collect_functions(node.body, f"{prefix}{node.name}."))
    return found


class _SourceIndex:
    def __init__(self, sources: dict[str, str]):
        self.sources = sources
        self.trees = {module: ast.parse(source, filename=module) for module, source in sources.items()}
        self.imports = {module: _imports(tree) for module, tree in self.trees.items()}
        self.functions: dict[FunctionKey, _FunctionInfo] = {}
        self.regex_names: dict[str, set[str]] = {}
        for module, tree in self.trees.items():
            for qualname, node in _collect_functions(tree.body).items():
                self.functions[(module, qualname)] = _FunctionInfo((module, qualname), node)
            names = {
                target.id
                for node in tree.body
                if isinstance(node, (ast.Assign, ast.AnnAssign))
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                if isinstance(target, ast.Name)
                and isinstance(node.value, ast.Call)
                and _canonical_call_path(_call_path(node.value.func), self.imports[module])[:2]
                == ("re", "compile")
            }
            self.regex_names[module] = names

    def _module_reference(self, node: ast.AST, module: str) -> str | None:
        path = _call_path(node)
        if not path:
            return None
        joined = ".".join(path)
        if joined in self.sources:
            return joined
        target, symbol = self.imports[module].get(path[0], (path[0], None))
        if len(path) == 1:
            if symbol is None:
                return target if target in self.sources else None
            submodule = f"{target}.{symbol}"
            return submodule if submodule in self.sources else None
        if symbol is not None:
            submodule = f"{target}.{symbol}"
            return ".".join((submodule, *path[1:])) if submodule in self.sources else None
        return None

    def resolve_function(
        self,
        node: ast.AST,
        module: str,
        qualname: str,
        aliases: dict[str, FunctionKey],
    ) -> FunctionKey | None:
        if isinstance(node, ast.Name):
            if node.id in aliases:
                return aliases[node.id]
            local = (module, f"{qualname}.<locals>.{node.id}")
            if local in self.functions:
                return local
            top_level = (module, node.id)
            if top_level in self.functions:
                return top_level
            target, symbol = self.imports[module].get(node.id, (module, None))
            if symbol is not None and (target, symbol) in self.functions:
                return (target, symbol)
            return None
        if isinstance(node, ast.Attribute):
            target_module = self._module_reference(node.value, module)
            if target_module is not None:
                candidate = (target_module, node.attr)
                return candidate if candidate in self.functions else None
        return None

    def local_aliases(self, info: _FunctionInfo) -> dict[str, FunctionKey]:
        module, qualname = info.key
        aliases = {}
        for node in ast.walk(info.node):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            resolved = self.resolve_function(node.value, module, qualname, aliases)
            if resolved is not None:
                for target in targets:
                    if isinstance(target, ast.Name):
                        aliases[target.id] = resolved
        return aliases

    def regex_operation(self, call: ast.Call, module: str, qualname: str) -> str | None:
        imports = dict(self.imports[module])
        function_node = self.functions[(module, qualname)].node
        for node in ast.walk(function_node):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "re":
                        local = alias.asname or alias.name
                        imports[local] = (local, None)
            elif isinstance(node, ast.ImportFrom) and node.module == "re":
                for alias in node.names:
                    imports[alias.asname or alias.name] = ("re", alias.name)
        canonical = _canonical_call_path(_call_path(call.func), imports)
        if canonical and canonical[0] == "re":
            return ".".join(canonical)
        if isinstance(call.func, ast.Attribute):
            method = call.func.attr
            receiver = _call_path(call.func.value)
            is_compiled = (
                len(receiver) == 1
                and (
                    receiver[0] in self.regex_names.get(module, set())
                    or receiver[0].endswith("_RE")
                )
            )
            if method in _REGEX_METHODS or (method == "split" and is_compiled):
                return f"{'.'.join(receiver)}.{method}" if receiver else method
        return None


class _CallCollector(ast.NodeVisitor):
    def __init__(self, root: ast.FunctionDef | ast.AsyncFunctionDef):
        self.root = root
        self.calls: list[ast.Call] = []

    def visit_FunctionDef(self, node):
        if node is self.root:
            self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node):
        if node is self.root:
            self.generic_visit(node)

    def visit_ClassDef(self, node):
        return

    def visit_Call(self, node):
        self.calls.append(node)
        self.generic_visit(node)


def _parameter_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    if node.args.vararg:
        args.append(node.args.vararg)
    if node.args.kwarg:
        args.append(node.args.kwarg)
    return {arg.arg.lower() for arg in args}


def _allowed_regex_call(module: str, qualname: str, call: ast.Call, operation: str) -> bool:
    """仅豁免 _merge_wave_duplicates 对平台名称剥序号的那一次 re.sub。"""
    if (module, qualname, operation) != (
        "afsim_lg.domain.rules.timing",
        "_merge_wave_duplicates",
        "re.sub",
    ):
        return False
    if len(call.args) != 3 or call.keywords:
        return False
    pattern, replacement, platform_name = call.args
    return (
        isinstance(pattern, ast.Constant)
        and pattern.value == r"_\d+$"
        and isinstance(replacement, ast.Constant)
        and replacement.value == ""
        and ast.dump(platform_name)
        == ast.dump(ast.parse("platform.name", mode="eval").body)
    )


def _scan_call_graph(
    sources: dict[str, str],
    roots: set[FunctionKey],
    index: _SourceIndex | None = None,
) -> tuple[set[FunctionKey], list[str]]:
    index = index or _SourceIndex(sources)
    reachable = set(roots)
    queue = deque(sorted(roots))
    issues = []
    while queue:
        key = queue.popleft()
        info = index.functions.get(key)
        if info is None:
            issues.append(f"{key[0]}.{key[1]} 无法解析 Pipeline 绑定函数")
            continue
        module, qualname = key
        node = info.node
        raw_parameters = sorted(_parameter_names(node) & _RAW_PARAMETER_NAMES)
        if raw_parameters:
            issues.append(
                f"{module}.{qualname} 接收需求原文参数：{', '.join(raw_parameters)}"
            )
        issues.extend(_raw_access_issues(node, f"{module}.{qualname}"))
        aliases = index.local_aliases(info)
        collector = _CallCollector(node)
        collector.visit(node)
        for call in collector.calls:
            operation = index.regex_operation(call, module, qualname)
            if operation is not None and not _allowed_regex_call(
                module, qualname, call, operation
            ):
                issues.append(
                    f"{module}.{qualname}:{call.lineno} 禁止正则调用 {operation}"
                )
            resolved = index.resolve_function(call.func, module, qualname, aliases)
            if resolved is not None and resolved not in reachable:
                reachable.add(resolved)
                queue.append(resolved)
            for argument in [*call.args, *(kw.value for kw in call.keywords)]:
                callback = index.resolve_function(argument, module, qualname, aliases)
                if callback is not None and callback not in reachable:
                    reachable.add(callback)
                    queue.append(callback)
    return reachable, issues


def _bound_function_roots(sources: dict[str, str]) -> set[FunctionKey]:
    roots = set()
    pending = [pass_.run for pass_ in PASSES.values()]
    while pending:
        function = pending.pop()
        key = (function.__module__, function.__qualname__)
        if key in roots:
            continue
        roots.add(key)
        try:
            closure = inspect.getclosurevars(function).nonlocals
        except TypeError:
            closure = {}
        pending.extend(
            value
            for value in closure.values()
            if inspect.isfunction(value) and value.__module__.startswith("afsim_lg")
        )
    index = _project_index()
    missing = sorted(key for key in roots if key not in index.functions)
    assert not missing, f"Pipeline 绑定函数不在源码 AST 中：{missing}"
    return roots


def test_domain_rules_globally_forbid_raw_source_fields():
    files = sorted(RULES_ROOT.rglob("*.py"))
    assert len(files) >= 8
    assert (RULES_ROOT / "tactics.py") in files
    issues = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        issues.extend(_raw_access_issues(tree, path.relative_to(ROOT).as_posix()))
    assert issues == []


@pytest.mark.parametrize(
    "expression",
    [
        "spec.raw",
        "fact.ref.quote",
        "fact.side_ref.quote",
        "fact.clause",
        "fact.text",
        "getattr(spec, 'raw')",
        "getattr(fact.ref, 'quote')",
        "spec['raw']",
    ],
)
def test_raw_field_gate_rejects_direct_and_dynamic_access(expression):
    tree = ast.parse(f"def rule(spec, fact):\n    return {expression}\n")
    assert _raw_access_issues(tree, "example.py")


def test_raw_field_gate_allows_structured_values():
    tree = ast.parse(
        "def rule(spec, fact):\n"
        "    return spec.tactics, fact.value, fact.side, fact.ref.start\n"
    )
    assert _raw_access_issues(tree, "example.py") == []


def test_pipeline_actual_bindings_have_no_raw_text_call_graph():
    sources = _project_sources()
    roots = _bound_function_roots(sources)
    reachable, issues = _scan_call_graph(sources, roots, _project_index())

    assert roots <= reachable
    assert len(reachable) > len(PASSES)
    assert ("afsim_lg.domain.rules.tactics", "_apply_tactics_spec") in reachable
    assert ("afsim_lg.domain.rules.tactics", "_apply_tactic_values") in reachable
    assert ("afsim_lg.domain.rules.timing", "_merge_wave_duplicates") in reachable
    assert ("afsim_lg.domain.rules.tactics", "_apply_tactics") not in reachable
    assert issues == []


def test_legacy_requirement_helpers_stay_outside_pipeline_graph():
    sources = _project_sources()
    reachable, issues = _scan_call_graph(sources, _bound_function_roots(sources), _project_index())
    assert issues == []
    legacy = set()
    for path in sorted(RULES_ROOT.glob("*.py")):
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _parameter_names(node) & _RAW_PARAMETER_NAMES:
                    legacy.add((module, node.name))
    assert legacy
    assert legacy.isdisjoint(reachable)


def test_call_graph_gate_rejects_requirement_parameter():
    sources = {
        "fake_rules": "def entry(laydown, requirement):\n    return requirement\n"
    }
    _, issues = _scan_call_graph(sources, {("fake_rules", "entry")})
    assert any("requirement" in issue for issue in issues)


def test_call_graph_gate_follows_import_alias_to_raw_regex_helper():
    sources = {
        "fake_helpers": (
            "import re\n"
            "def normalize(value):\n"
            "    return re.search('低空', value)\n"
        ),
        "fake_rules": (
            "from fake_helpers import normalize as clean\n"
            "def entry(spec):\n"
            "    return clean(spec.raw)\n"
        ),
    }
    reachable, issues = _scan_call_graph(sources, {("fake_rules", "entry")})
    assert ("fake_helpers", "normalize") in reachable
    assert any("spec.raw" in issue for issue in issues)
    assert any("禁止正则调用 re.search" in issue for issue in issues)


def test_call_graph_gate_rejects_function_local_regex_import():
    sources = {
        "fake_rules": (
            "def entry(spec):\n"
            "    from re import search as lookup\n"
            "    return lookup('低空', spec.raw)\n"
        )
    }
    _, issues = _scan_call_graph(sources, {("fake_rules", "entry")})
    assert any("禁止正则调用 re.search" in issue for issue in issues)


def test_call_graph_gate_allows_structured_facts():
    sources = {
        "fake_rules": (
            "def entry(laydown, spec):\n"
            "    return [fact.value for fact in spec.tactics]\n"
        )
    }
    reachable, issues = _scan_call_graph(sources, {("fake_rules", "entry")})
    assert reachable == {("fake_rules", "entry")}
    assert issues == []


def test_regex_whitelist_is_one_exact_name_cleanup_not_a_file_exemption():
    module = "afsim_lg.domain.rules.timing"
    allowed = (
        "def _merge_wave_duplicates(platform):\n"
        "    platform.name = re.sub(r'_\\d+$', '', platform.name)\n"
    )
    _, issues = _scan_call_graph(
        {module: allowed}, {(module, "_merge_wave_duplicates")}
    )
    assert issues == []

    changed_pattern = allowed.replace(r"r'_\d+$'", "r'.*'")
    _, issues = _scan_call_graph(
        {module: changed_pattern}, {(module, "_merge_wave_duplicates")}
    )
    assert any("禁止正则调用 re.sub" in issue for issue in issues)

    other_function = (
        "def another_name_cleanup(platform):\n"
        "    return re.sub(r'_\\d+$', '', platform.name)\n"
    )
    _, issues = _scan_call_graph({module: other_function}, {(module, "another_name_cleanup")})
    assert any("禁止正则调用 re.sub" in issue for issue in issues)
