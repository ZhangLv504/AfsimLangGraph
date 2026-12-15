"""两种正式输出格式（single / blueprint）的文件树与摘要基线对照。

按《长期架构设计与分阶段实施手册》§6.2 迁移顺序第 1 步建立：改造输出路径之前，
先用固定夹具把两种格式各自的文件树、逐文件摘要与 main.txt 结构计数固定下来，
并只比较**定义为相同**的跨格式内容（平台实例名、平台类型名、end_time、事件开关）。

这里的 sha256 锁定的是当前渲染与序列化的字节结果。任何渲染改动都会让本文件失败，
属于有意为之：必须先确认变更是有意的，再同步更新本文件中的基线值。
"""

import hashlib
import json
import re

from afsim_lg.afsim_ir import serialize_blueprint, serialize_single, validate_ir
from afsim_lg.blueprint.compose import _compose_legacy, compose
from afsim_lg.laydown.render import build_ir, render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

_PLATFORM_TYPE = re.compile(r"^platform_type\s+(\S+)\s+(\S+)", re.M)
_PLATFORM_INSTANCE = re.compile(r"^platform\s+(\S+)\s+(\S+)", re.M)

# single 链路独有的事件开关：蓝图链路的 event_output 不写这一行。
SINGLE_ONLY_EVENT_ENABLE = "enable SIMULATION_INITIALIZING CreateGroups"

SINGLE_TREE = ["main.txt"]
SINGLE_SUMMARY = {
    "main.txt": {
        "sha256": "0231350fa61fbf7b2cf3cc89dbf3bdb21764cd7b315e3f69033cbb59ba868f1e",
        "lines": 270,
        "bytes": 7455,
    }
}
SINGLE_COUNTERS = {
    "platform_type": 3,
    "platform": 2,
    "include_once": 0,
    "end_time": "end_time 180 sec",
}

BLUEPRINT_TREE = [
    "components/radar_150km_9000mhz.txt",
    "components/radar_200km_9000mhz.txt",
    "components/shooter_aam_40000m.txt",
    "components/track_proc_blue.txt",
    "components/track_proc_red_rpt.txt",
    "globals.txt",
    "main.txt",
]
BLUEPRINT_SUMMARY = {
    "components/radar_150km_9000mhz.txt": {
        "sha256": "21f1b97620f260a54d297521909d86fa4ddacd4e191da44f9710478a0591af57",
        "lines": 22,
        "bytes": 517,
    },
    "components/radar_200km_9000mhz.txt": {
        "sha256": "d74a1c2e4854c9d92b313291646d94e10b2417e047141c88a743bc63366a0a38",
        "lines": 22,
        "bytes": 518,
    },
    "components/shooter_aam_40000m.txt": {
        "sha256": "c0be89b9fcf3ba520b313fbf45fcd38abc2b0eef8c678d321536cd24a6d5c2dd",
        "lines": 66,
        "bytes": 2282,
    },
    "components/track_proc_blue.txt": {
        "sha256": "307ed7ba57ef2fb4a902f16e11610028aa98cdc5f5fa0323d618d9205746c45b",
        "lines": 9,
        "bytes": 252,
    },
    "components/track_proc_red_rpt.txt": {
        "sha256": "ff6d586429ae8c870b40293b295717ebc314c0ff9969aef0daf87ac61a55a2cb",
        "lines": 10,
        "bytes": 295,
    },
    "globals.txt": {
        "sha256": "3faa41461eddf59121720ffb01e3f4d98b0b47dd1b4be95413abc1c25244b735",
        "lines": 89,
        "bytes": 2093,
    },
    "main.txt": {
        "sha256": "45c8b7a155a4ecc31dff7644916d1bb8b52a195d7452ec2b986ff79bbc2153fa",
        "lines": 68,
        "bytes": 1685,
    },
}
BLUEPRINT_COUNTERS = {
    "platform_type": 2,
    "platform": 2,
    "include_once": 6,
    "end_time": "end_time 180 sec",
}


def _laydown() -> Laydown:
    """固定夹具：两架战机，覆盖雷达、数据链与空空导弹，不触发地形与行为。"""
    return Laydown(
        scenario="输出基线对照",
        duration_sec=180.0,
        platforms=[
            PlatformSpec(
                name="red_j20",
                side="red",
                model="j20",
                role="fighter",
                equipment=["radar", "comm", "aam"],
                commander=True,
                route=[Waypoint(lat=34.0, lon=119.6, alt_m=8000, speed_kts=420)],
            ),
            PlatformSpec(
                name="blue_f35a",
                side="blue",
                model="f35a",
                role="fighter",
                equipment=["radar"],
                route=[Waypoint(lat=34.4, lon=119.6, alt_m=8000, speed_kts=420)],
            ),
        ],
    )


def _file_summary(files: dict[str, str]) -> dict[str, dict]:
    """逐文件摘要：sha256、行数与 UTF-8 字节数。"""
    return {
        name: {
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "lines": len(text.splitlines()),
            "bytes": len(text.encode("utf-8")),
        }
        for name, text in sorted(files.items())
    }


def _counters(main_text: str) -> dict:
    lines = main_text.splitlines()
    return {
        "platform_type": sum(1 for line in lines if line.startswith("platform_type ")),
        "platform": sum(1 for line in lines if re.match(r"^platform\s", line)),
        "include_once": sum(1 for line in lines if line.startswith("include_once ")),
        "end_time": next((line for line in lines if line.startswith("end_time ")), ""),
    }


def _event_enables(main_text: str) -> list[str]:
    return [
        line.strip()
        for line in main_text.splitlines()
        if line.strip().startswith("enable ")
    ]


def test_single_baseline_file_tree_and_summary() -> None:
    files = render(_laydown())

    assert sorted(files) == SINGLE_TREE
    assert _file_summary(files) == SINGLE_SUMMARY
    assert _counters(files["main.txt"]) == SINGLE_COUNTERS


def test_blueprint_baseline_file_tree_and_summary() -> None:
    files = compose(_laydown()).files

    assert sorted(files) == BLUEPRINT_TREE
    assert _file_summary(files) == BLUEPRINT_SUMMARY
    assert _counters(files["main.txt"]) == BLUEPRINT_COUNTERS


def test_serializers_reproduce_baseline_files_and_validate() -> None:
    laydown = _laydown()

    single_ir = build_ir(laydown)
    single_files = serialize_single(single_ir)
    assert dict(single_files) == render(laydown)
    assert single_files.ir is single_ir
    assert validate_ir(single_ir) == []

    blueprint = compose(laydown)
    legacy = _compose_legacy(laydown)
    assert blueprint.ir is not None
    assert dict(serialize_blueprint(blueprint.ir)) == dict(legacy.files)
    assert validate_ir(blueprint.ir) == []


def test_cross_format_shared_content_matches() -> None:
    """跨格式只比较定义为相同的内容，不要求文件字节相同。"""
    laydown = _laydown()
    single_main = render(laydown)["main.txt"]
    blueprint_main = compose(laydown).files["main.txt"]

    assert _PLATFORM_INSTANCE.findall(single_main) == _PLATFORM_INSTANCE.findall(
        blueprint_main
    )

    single_types = {match.group(1) for match in _PLATFORM_TYPE.finditer(single_main)}
    blueprint_types = {match.group(1) for match in _PLATFORM_TYPE.finditer(blueprint_main)}
    # single 链路多出的 MISSILE 平台类型是内联导弹定义，不属于跨格式共享内容
    assert single_types - blueprint_types == {"MISSILE"}
    assert blueprint_types <= single_types

    assert _counters(single_main)["end_time"] == _counters(blueprint_main)["end_time"]

    single_enables = _event_enables(single_main)
    blueprint_enables = _event_enables(blueprint_main)
    assert SINGLE_ONLY_EVENT_ENABLE in single_enables
    assert SINGLE_ONLY_EVENT_ENABLE not in blueprint_enables
    assert [item for item in single_enables if item != SINGLE_ONLY_EVENT_ENABLE] == (
        blueprint_enables
    )


def test_baseline_fixture_is_self_describing() -> None:
    """基线值必须与当前实现一致，夹具描述用于人工复核。"""
    laydown = _laydown()
    assert laydown.scenario == "输出基线对照"
    assert [platform.name for platform in laydown.platforms] == ["red_j20", "blue_f35a"]
    assert json.loads(json.dumps(SINGLE_SUMMARY, ensure_ascii=False)) == SINGLE_SUMMARY
