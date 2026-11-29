"""AFSIM 类型目录与 `afsim_side` 判定的单元测试。

这两件事是同一特性的两面：目录提供证据，`afsim_side` 是人工判定。测试既验
证据提取正确，也验判定真的传到了 manifest 结构里。
"""

from dataclasses import replace

from afsim_lg.afsim.type_catalog import (
    EXTRACTION_VERSION,
    build_catalog,
    cache_path,
    count,
    load_catalog,
    search,
)
from afsim_lg.config import get_settings
from afsim_lg.laydown.capability import scan


def _settings(tmp_path):
    """把 afsim_home 指到临时目录，rag_dir 也隔离，避免读到真实缓存。"""
    return replace(
        get_settings(),
        afsim_home=tmp_path / "afsim",
        rag_dir=tmp_path / "data" / "rag",
    )


def _write_demos(home, files: dict[str, str], *, newline: str = "\n") -> None:
    demos = home / "demos"
    demos.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (demos / name).write_bytes(text.replace("\n", newline).encode("utf-8"))


def test_build_catalog_extracts_platform_and_component_types(tmp_path):
    settings = _settings(tmp_path)
    _write_demos(
        settings.afsim_home,
        {
            "a.txt": (
                "platform_type BLUE_FIGHTER AIR_MOVER\n"
                "end_platform_type\n"
                "sensor aesa WSF_RADAR_SENSOR\n"
                "end_sensor\n"
            )
        },
    )
    catalog = build_catalog(settings)
    assert catalog["platform_types"] == ["BLUE_FIGHTER"]
    assert catalog["components"]["sensor"] == ["aesa"]
    assert catalog["demo_files"] == 1


def test_crlf_demo_still_yields_declarations(tmp_path):
    # 行尾残留 \r 会让 `$` 锚点失效，表现为「静默漏声明」而不是报错
    settings = _settings(tmp_path)
    _write_demos(
        settings.afsim_home,
        {"w.txt": "platform_type RED_FIGHTER AIR_MOVER\nend_platform_type\n"},
        newline="\r\n",
    )
    assert "RED_FIGHTER" in build_catalog(settings)["platform_types"]


def test_doc_and_plugin_names_are_indexed(tmp_path):
    # demos 只声明被场景用到的类型；文档页与插件目录覆盖模型族本身
    home = tmp_path / "afsim"
    _write_demos(home, {"a.txt": "platform_type X AIR_MOVER\nend_platform_type\n"})
    doc_dir = home / "documentation" / "html" / "docs" / "cyber"
    doc_dir.mkdir(parents=True)
    (doc_dir / "cyber_attack.html").write_text("<html></html>", encoding="utf-8")
    plugin = home / "swdev" / "src" / "wsf_plugins" / "wsf_coverage"
    plugin.mkdir(parents=True)

    catalog = build_catalog(_settings(tmp_path))
    assert "cyber_attack" in catalog["doc_names"]
    assert "wsf_coverage" in catalog["plugin_names"]
    assert count("cyber", catalog) >= 1


def test_load_catalog_writes_cache_and_keeps_version(tmp_path):
    settings = _settings(tmp_path)
    _write_demos(settings.afsim_home, {"a.txt": "platform_type X AIR_MOVER\n"})
    # settings 必须走关键字参数：第一个位置参数是 refresh
    first = load_catalog(settings=settings)
    path = cache_path(settings)
    assert path.is_file()
    assert first["extraction_version"] == EXTRACTION_VERSION
    # 第二次读缓存，不应重建
    assert load_catalog(settings=settings) == first


def test_corrupted_cache_is_rebuilt(tmp_path):
    settings = _settings(tmp_path)
    _write_demos(settings.afsim_home, {"a.txt": "platform_type X AIR_MOVER\n"})
    path = cache_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    catalog = load_catalog(settings=settings)
    assert catalog["platform_types"] == ["X"]


def test_search_is_case_insensitive_and_word_substring():
    catalog = {
        "platform_types": ["BLUE_FIGHTER", "SPACE_STATION"],
        "components": {},
        "doc_names": [],
        "plugin_names": [],
    }
    assert search("blue", catalog) == ["BLUE_FIGHTER"]
    assert search("station", catalog) == ["SPACE_STATION"]
    assert search("nothing", catalog) == []


def test_unsupported_item_carries_afsim_side():
    report = scan("红方实施网络战攻击，仿真 300 秒")
    item = next(i for i in report.unsupported if i.category == "cyber")
    assert item.afsim_side == "has"
    assert item.as_dict()["afsim_side"] == "has"


def test_human_behavior_is_reported_as_afsim_limit():
    # AFSIM 不建模人员行为，这是真·能力上限，不该进路线图
    report = scan("考虑人员士气和心理战的影响，仿真 300 秒")
    limits = {item.category for item in report.afsim_limits}
    assert "human_behavior" in limits
    assert all(item.category != "human_behavior" for item in report.afsim_gaps)


def test_afsim_gaps_cover_implementable_items():
    report = scan("红方使用箔条和红外诱饵，仿真 300 秒")
    gaps = {item.category for item in report.afsim_gaps}
    assert "countermeasure" in gaps
