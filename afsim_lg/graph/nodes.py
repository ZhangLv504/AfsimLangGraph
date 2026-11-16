"""LangGraph 节点：需求解析、生成、落盘、校验、验收、修复与收尾。"""

import json
import re
from datetime import datetime
from pathlib import Path

from afsim_lg.afsim.evt import find_evt, parse_evt
from afsim_lg.afsim.runner import run_mission
from afsim_lg.afsim.statics import (
    check_builtin_types,
    check_component_types,
    check_edit_blocks,
    check_instance_components,
    check_launched_types,
    check_platform_types,
    check_unattached_processors,
)
from afsim_lg.config import get_settings
from afsim_lg.contract import ScenarioContract, parse_contract
from afsim_lg.graph.checks import evaluate, filter_judge_missing
from afsim_lg.graph.normalize import normalize_files
from afsim_lg.graph.state import MainState
from afsim_lg.llm import chat
from afsim_lg.rag.errors import (
    extract_error_keywords,
    search_error_refs,
    search_error_skill,
)
from afsim_lg.rag.index import search

FILE_MARK_RE = re.compile(r"^===FILE:\s*(.+?)\s*===$")
END_MARK_RE = re.compile(r"^===END===$")
FENCE_RE = re.compile(r"^(```|~~~)")
# 下列上限用于控制单次模型的上下文：文件数、每个检索片段、验收时读取的 main.txt
MAX_FILES = 12
CORPUS_CHARS = 1400
MAIN_CHARS = 4000
# Undefined X 只报名字，不报位置；单独转成“补定义块”的指令，7B 才会照做
UNDEFINED_ERROR_RE = re.compile(r"Undefined\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)
# 补块样例按命令族分开：给错族会让模型套错块名，制造新的 Undefined
UNDEFINED_SAMPLES = {
    "effect": (
        "weapon_effects <名字> WSF_GRADUATED_LETHALITY\n"
        "   radius_and_pk 50.0 m 1.0\n"
        "end_weapon_effects"
    ),
    "antenna": "antenna_pattern <名字>\n   constant 0 db\nend_antenna_pattern",
    "signature": (
        "radar_signature <名字> WSF_RADAR_SIGNATURE\n"
        "   constant 1 m^2\n"
        "end_radar_signature"
    ),
}
# antenna_pattern 等命令的 Bad value 通常是引用了不存在的定义
BAD_VALUE_ERROR_RE = re.compile(r"Bad value for:\s*([A-Za-z_][A-Za-z0-9_]*)", re.I)
UNKNOWN_COMMAND_RE = re.compile(r"Unknown command:\s*([A-Za-z_][A-Za-z0-9_]*)", re.I)
# 这些名字本身是合法块命令；被报 Unknown command 时真正的问题是父块未闭合
BLOCK_COMMANDS = {
    "mover",
    "sensor",
    "weapon",
    "processor",
    "route",
    "comm",
    "transmitter",
    "receiver",
    "antenna_pattern",
    "radar_signature",
}
# weapon/sensor 行只写实例名时报 "Could not find weapon quantity"，文案里没有类型名
EQUIPMENT_ERROR_RE = re.compile(r"Could not find (weapon|sensor)", re.I)
# 静态检查自产的未挂载错误，文案为中文，单独提取 processor 名
UNATTACHED_RE = re.compile(r"processor\s+([A-Za-z_][A-Za-z0-9_]*)\s*已定义但未挂载")
# 同名 platform 重复声明时，引擎自己提示改用 edit platform
DUPLICATE_PLATFORM_RE = re.compile(r"Platform is already defined", re.I)
# WSF_EXPLICIT_WEAPON 缺 launched_platform_type 或该类型没定义时报这个
LAUNCHED_TYPE_RE = re.compile(r"Launched platform type[^'\n]*", re.I)
# 静态检查自产：launched_platform_type 指回发射平台自身
LAUNCHED_SELF_RE = re.compile(
    r"launched_platform_type\s+([A-Za-z_][A-Za-z0-9_]*)\s*指回发射平台自身"
)
# 静态检查自产：platform 实例内定义组件
INSTANCE_COMPONENT_RE = re.compile(
    r"platform\s+([A-Za-z_][A-Za-z0-9_]*)\s*直接继承基类型", re.I
)
# 静态检查自产：内置类型名不存在（带拼写建议）或类别用错
BUILTIN_TYPO_RE = re.compile(r"WSF 内置类型未知：(\S+) 用于 (\w+).*?是否应为 (\S+)")
BUILTIN_MISUSE_RE = re.compile(
    r"WSF 内置类型错用：(\S+) 是 (\w+)，不能用于 (\w+)"
)
# constant 在 antenna_pattern 里只接受 db/absolute，在签名里用 m^2
CONSTANT_UNITS_ERROR_RE = re.compile(
    r"constant:.*units must be '?db'? or '?absolute'?", re.I
)
SCRIPT_ERROR_RE = re.compile(
    r"Error in script|Unable to compile script|\";\" expected", re.I
)
SIGNATURE_LINE_RE = re.compile(r"^\s*radar_signature\s+([A-Za-z_][A-Za-z0-9_]*)(.*)$", re.I)
SIGNATURE_BODY_TOKENS = {
    "constant",
    "state",
    "inline_table",
    "table",
    "file",
    "spectrum_data",
    "data_reference_range",
    "frequency_maximum_rcs_table",
    "frequency_minimum_rcs_table",
}
# 定向修复时每个文件的展示上限：只看错误附近，避免整份工程撑爆上下文
REPAIR_FILE_CHARS = 3000
# 修复轮还要塞工程正文，重检索片段只取前几条、每条截得更短
REPAIR_CORPUS_HITS = 4
REPAIR_CORPUS_CHARS = 700

# 输出块是留痕与验收的基础：event_output 供 evt 验收，event_pipe 供事件管道
OUTPUT_SPECS = {
    "event_pipe": (
        "output/events.aer",
        ["AIRCOMBAT", "TRACK_UPDATE", "BEHAVIOR_TOOL"],
    ),
    "event_output": (
        "output/events.evt",
        [
            "PLATFORM_ADDED",
            "SENSOR_TRACK_INITIATED",
            # 检测尝试与干扰、通信事件是 EW/CNI 领域唯一的验收依据，
            # 不 enable 就永远只能验“打了没打中”
            "SENSOR_DETECTION_ATTEMPT",
            "JAMMING_ATTEMPT",
            "MESSAGE_TRANSMITTED",
            "MESSAGE_RECEIVED",
            "WEAPON_FIRED",
            "WEAPON_HIT",
            "PLATFORM_BROKEN",
        ],
    ),
}

GENERATOR_SYSTEM = """你是 AFSIM 2.9.0 场景生成器。根据用户需求、需求契约与检索到的技能片段，输出可编译的 AFSIM 工程文件。

输出格式必须严格如下，不要使用 Markdown 代码围栏：
===FILE: main.txt===
<文件内容>
===FILE: setup.txt===
<文件内容>
===END===

硬性规则：
1. 必须包含 main.txt；路径只能是相对路径，扩展名 .txt。
2. platform_type 必须带基类型 WSF_PLATFORM；每个块都要有对应的 end_ 闭合，特别注意 `mover WSF_AIR_MOVER` 后面必须有 `end_mover`，漏写会让下一个块被当成 mover 的子命令。
2a. 先定义 platform_type，再写 platform 实例；`platform <实例名> <类型名>` 的类型名必须与已定义的 platform_type 名称逐字符一致。
3. 坐标写成 30:00:00n 120:00:00e；速度带单位 kts；时间带单位 sec；高度带 ft msl。speed / altitude / position 是 route 或 platform 的命令，绝不能写进 mover 块；mover 只写类型加 end_mover，块内可以留空。
4. 注释必须独立成行，不要行尾注释。
5. 不要使用 thread_count（本机 2.9.0 构建不支持该命令）。
6. output/ 目录由系统预建，event_output 可写 output/xxx.evt。
7. 优先复用检索片段中已验证的写法，不要自造命令。
8. 必须显式写 end_time，且不小于契约要求的时长。
9. 检索片段只是参考，不要把片段里的类型名（platform_type / sensor / weapon / antenna_pattern 等）直接引用到工程，除非你在同一份输出中完整定义了它；所有引用必须先定义后使用。
10. 必须包含以下两个输出块，enable 不能少（系统也会补齐缺失项）：
event_pipe
   file output/events.aer
   enable AIRCOMBAT
   enable TRACK_UPDATE
   enable BEHAVIOR_TOOL
end_event_pipe

event_output
   file output/events.evt
   enable PLATFORM_ADDED
   enable SENSOR_TRACK_INITIATED
   enable WEAPON_FIRED
   enable WEAPON_HIT
   enable PLATFORM_BROKEN
end_event_output

11. 引用 antenna_pattern 时必须有同名的 `antenna_pattern <名字> ... end_antenna_pattern` 定义块，名字逐字一致。
12. antenna_pattern 必须写成顶层定义块：`antenna_pattern <名字>` + constant 或 circular_pattern/rectangular_pattern 子块 + `end_antenna_pattern`，不要带基类型，也不要把单位写成 `antenna_pattern constant 0 db`。sensor 的 transmitter 里只能写 `antenna_pattern <名字>` 引用已定义的名字。
13. radar_signature 的 constant 用面积单位（如 `constant 10 m^2`）；antenna_pattern 的 constant 用 db 或 absolute（如 `constant 0 db`）。
14. sensor 必须定义在对应平台的 platform_type 内，不要写成顶层全局 sensor；确保 platform 实例能继承到它。
15. weapon 必须带类型：`weapon <实例名> <武器类型>`，且该类型要有 `weapon <类型名> ... end_weapon` 定义。只写 `weapon <实例名>` 会被当成引用，报 Could not find weapon quantity。sensor 同理，写成 `sensor <实例名> <传感器类型>`。
16. processor 只有写进 platform_type 或 platform 实例内才会执行；优先把 processor 块整段写在发射平台的 platform_type 里，不要顶层定义再挂载。顶层 processor 不会被挂载，Fire() 永远不会运行。
17. weapon_effects 必须写成 `weapon_effects <名字> WSF_GRADUATED_LETHALITY` + `radius_and_pk 50.0 m 1.0` + `end_weapon_effects`；不要用 radar_signature 块顶替，否则报 Undefined weapon_effects。
18. 同一个 platform 名字只能声明一次；给已有实例补组件时写 `edit platform <名字> ... end_platform`，重复声明会报 Platform is already defined。
19. WSF_EXPLICIT_WEAPON 必须写全 `launched_platform_type <导弹类型>` 与 `weapon_effects <效果名>`，该导弹 platform_type（含 mover）和 weapon_effects 块都要在同一份输出里定义；launched_platform_type 必须指向这个独立的导弹类型，绝不能写发射平台自己的类型名，否则导弹会递归发射、仿真挂起。
20. `platform <实例名> WSF_PLATFORM` 是实例声明，实例内只能写 side / position / route；mover、sensor、weapon、processor 一律写进 platform_type，再 `platform <实例名> <类型名>` 实例化。
21. 内置类型名必须逐字符正确：平台基类型用 WSF_PLATFORM，mover 用 WSF_*_MOVER（如 WSF_AIR_MOVER、WSF_GUIDED_MOVER），sensor 用 WSF_*_SENSOR（如 WSF_RADAR_SENSOR），weapon 用 WSF_*_WEAPON（如 WSF_EXPLICIT_WEAPON）。拼错一个字母或把 mover 写到 sensor 行会直接被静态检查拦下。
22. 绝对不要写 `event` / `expectation` / `jamming_attempt` / `end_event` 这类块——AFSIM 没有这种语法，需求里要求的事件不是靠声明得到的。要求“干扰”就写 WSF_RF_JAMMER 武器并在 processor 里调 StartJamming()；要求“通信”就写 WSF_COMM_TRANSCEIVER + group + report_to_group。事件名只能出现在 event_output 的 enable 行里。
23. sensor / weapon / processor / comm 行的第三个参数是类型名，该类型必须在同一份输出的某个顶层定义块里出现过，且名字逐字符一致。例如要写 `weapon jammer JAMMER`，文件里必须先有 `weapon JAMMER WSF_RF_JAMMER ... end_weapon`；要写 `comm datalink BASIC_COMM`，必须先有 `comm BASIC_COMM WSF_COMM_TRANSCEIVER ... end_comm`。只写引用不写定义会报 Could not find。
24. 【技能检索片段】里的文件名（如 weapon_aam_ir.txt、comm_network_track.txt、ew_rf_jammer.txt）是语料参考，不是要你输出的文件。输出文件通常只有 main.txt 一个（必要时可加 setup.txt 等辅助文件，但必须在 main.txt 里 include）。把这些片段整份复制成同名输出文件是错的，而且只抄一半会漏掉定义。

已验证的最小雷达骨架（结构可复用，名字按需求替换）：
antenna_pattern SEARCH_ANTENNA
   constant 0 db
end_antenna_pattern

radar_signature TARGET_SIGNATURE
   constant 10 m^2
end_radar_signature

platform_type RED_RADAR WSF_PLATFORM
   side red
   spatial_domain land
   sensor search WSF_RADAR_SENSOR
      frame_time 1 sec
      one_m2_detect_range 50 nm
      ignore_same_side
      on
      transmitter
         antenna_pattern SEARCH_ANTENNA
         power 500 kw
         frequency 9000 mhz
         pulse_width 1.0 usec
         pulse_repetition_interval 350 usec
      end_transmitter
      receiver
         antenna_pattern SEARCH_ANTENNA
         bandwidth 1.0 mhz
      end_receiver
   end_sensor
end_platform_type

platform_type BLUE_PLANE WSF_PLATFORM
   side blue
   spatial_domain air
   radar_signature TARGET_SIGNATURE
   mover WSF_AIR_MOVER
   end_mover
end_platform_type

platform red_radar RED_RADAR
   side red
   position 30:00:00n 120:00:00e altitude 0 ft msl
end_platform

platform blue_plane BLUE_PLANE
   side blue
   route
      position 30:10:00n 120:00:00e altitude 10000 ft msl
      speed 300 kts
   end_route
end_platform

需求要求“发射/开火”时，按下面的完整链路写（名字按需求替换，六项缺一不可）：
weapon_effects MSL_EFFECT WSF_GRADUATED_LETHALITY
   radius_and_pk 50.0 m 1.0
end_weapon_effects

platform_type MSL WSF_PLATFORM
   side red
   mover WSF_STRAIGHT_LINE_MOVER
      average_speed 1000 kts
   end_mover
end_platform_type

platform_type RED_FIGHTER WSF_PLATFORM
   side red
   spatial_domain air
   mover WSF_AIR_MOVER
   end_mover
   weapon aam WSF_EXPLICIT_WEAPON
      launched_platform_type MSL
      weapon_effects MSL_EFFECT
      quantity 1
   end_weapon
   processor launcher WSF_SCRIPT_PROCESSOR
      script_variables
         double TIME_TO_LAUNCH = 5;
         string TARGET_NAME = "blue_plane";
         bool fired = false;
      end_script_variables
      update_interval 1 sec
      on_update
         if (fired == false && TIME_NOW >= TIME_TO_LAUNCH)
         {
            WsfPlatform target = WsfSimulation.FindPlatform(TARGET_NAME);
            if (!target.IsValid()) { return; }
            WsfTrack trk = target.MakeTrack();
            WsfWeapon wpn = PLATFORM.Weapon("aam");
            if (wpn.IsValid())
            {
               wpn.CueToTarget(trk);
               wpn.Fire(trk);
               fired = true;
            }
         }
      end_on_update
   end_processor
end_platform_type"""

JUDGE_SYSTEM = """你是 AFSIM 场景验收员。对照用户需求与需求契约检查生成的工程，只输出 JSON：
{"passed": true 或 false, "missing": ["缺失或错误的点"], "fix_hint": "下一轮如何修改"}

判定规则：
1. 确定性检查有失败项时，passed 必须为 false。
2. 只检查需求原文中明确写出的内容；需求没写的平台、装备、交战一律不算缺失，不要按常识补默认要求。
3. 契约 expectations 为空时，不得因为“没有探测/发射/命中”判失败。
4. missing 必须是需求原文能对应的具体缺失（平台、阵营、装备、时长、明确要求的事件），不能是推测。
5. missing 中提到的平台/装备必须是需求原文出现过的名称；需求只写“飞机”时，不要要求具体机型。
6. 确定性检查全部通过且找不到具体缺失时，passed 应为 true。"""


REPAIR_SYSTEM = """你是 AFSIM 2.9.0 场景修复器。根据错误反馈与当前工程，只输出需要修改的文件。

输出格式必须严格如下，不要使用 Markdown 代码围栏：
===FILE: main.txt===
<修改后的完整文件内容>
===END===

规则：
1. 只输出必须改动的文件；没有输出的文件，系统会保留原样。
2. 每个输出文件必须给出完整内容，不能只给片段或 diff。
3. 保留当前工程中已经正确的部分，把改动限制在错误相关的最小范围。
4. platform 引用的 platform_type，以及 platform_type 里的 sensor/weapon/mover/radar_signature 等引用，必须在文件集中有定义；报 Undefined X 时补 X 的定义块，不要只改无关参数。
5. 注释必须独立成行；不要使用 thread_count。
6. 错误信息不足以判断时，宁可原样输出当前文件，也不要新增未定义的类型或命令。
7. 保留当前工程里的 event_pipe / event_output 块及其 enable，不要删除。
8. 报 Bad value for: antenna_pattern 时，所有 antenna_pattern 引用都必须有同名定义块，不要只改其中一处。
9. 报 Unknown command: X 时，X 不是 end_ 就检查以它开头的整块（拼写错误改正，否则整块删除）；X 是 end_ 说明前面有块未闭合，补缺失的 end_。
10. 报 Unknown command: WSF_ANTENNA_PATTERN 时，删除该基类型，按 `antenna_pattern <名字>` + constant/circular_pattern/rectangular_pattern 子块重写。
11. sensor 要放进探测平台的 platform_type 内；不要删除已有平台，也不要只保留顶层 sensor。
12. antenna_pattern 的 constant 用 db 或 absolute（如 constant 0 db）；radar_signature 的 constant 用 m^2（如 constant 10 m^2）。
13. 报 Could not find weapon quantity 时，`weapon` 行补齐类型名（`weapon <实例名> <类型>`），并确认文件里有该类型的 `weapon <类型名> ... end_weapon` 定义；sensor 同样要带类型。
14. 报 Unknown command: speed/altitude 时，从 mover 块内删除这两行（mover 只留类型与 end_mover），把 speed/altitude 放进 route 内与 position 同级。
15. processor 必须写在 platform_type 或 platform 内；顶层 processor 不会被挂载，脚本的 Fire() 不会执行，需求要求发射时要把它移进发射平台。
16. 报 Undefined weapon_effects 时，补 `weapon_effects <名字> WSF_GRADUATED_LETHALITY` + `radius_and_pk 50.0 m 1.0` + `end_weapon_effects` 块，不要拿 radar_signature 顶替。
17. 报 Platform is already defined 时，把重复的 `platform <名字>` 改成 `edit platform <名字>`，块内内容保留。
18. 报 Launched platform type is not defined 时，补一个导弹 platform_type（`WSF_PLATFORM` + `WSF_STRAIGHT_LINE_MOVER` + `average_speed`），并在 weapon 块里写 `launched_platform_type <该类型>` 与 `weapon_effects <效果名>`。
19. 报 Unknown command: weapon/sensor/mover/processor 时不要删块：这些是合法块命令，问题是它上面的块没闭合，补上对应的 end_（最常见是 mover 后漏 end_mover）。
20. launched_platform_type 指回发射平台自身会导致递归发射、仿真挂起；改为指向独立的导弹 platform_type（WSF_PLATFORM + WSF_STRAIGHT_LINE_MOVER），该类型不挂 weapon、不带发射脚本。
21. 报 Unknown mover/sensor 时，说明组件写在了 platform 实例里：把它们移进 platform_type，再 `platform <实例名> <类型名>` 实例化。
22. 报 WSF 内置类型未知时，按提示里的"应为 XXX"改正类型名，只改名字不改结构；报内置类型错用时，把该行换成对应族的类型（mover→WSF_*_MOVER，sensor→WSF_*_SENSOR，weapon→WSF_*_WEAPON）。
23. 报 Unknown command: event / jamming_attempt / end_event 时，把整个 event 块删掉——AFSIM 没有事件声明语法。要产生干扰事件，必须写 WSF_RF_JAMMER 武器加 StartJamming() 调用。
24. 报 Unknown command: antenna_pattern 时，把该行拆成顶层定义块（antenna_pattern <名字> + constant/pattern 子块 + end_antenna_pattern），引用处只保留名字。
25. 报 Could not find weapon/sensor/processor/comm type X 时，说明只写了引用没写定义：在文件里补顶层定义块（如 `weapon X WSF_EXPLICIT_WEAPON ... end_weapon`、`comm X WSF_COMM_TRANSCEIVER ... end_comm`），或者把引用改成已定义的名字。"""


def _run_dir(state: MainState) -> Path:
    """当前运行的全部产物目录。"""
    return get_settings().runs_dir / state["run_id"]


def _attempt_no(state: MainState) -> int:
    """当前是第几轮生成（从 1 开始）。"""
    return state.get("attempt", 0) + 1


def _attempt_dir(state: MainState) -> Path:
    """当前轮次的留痕目录。"""
    return _run_dir(state) / "attempts" / f"attempt-{_attempt_no(state):02d}"


def _write_json(path: Path, payload) -> None:
    """以 UTF-8、不转义中文的方式写 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )


def _corpus_block(
    hits: list[dict], chars: int = CORPUS_CHARS, limit: int | None = None
) -> str:
    """把检索命中拼成给模型的参考片段。"""
    parts = []
    for i, hit in enumerate(hits[:limit], 1):
        meta = hit["metadata"]
        parts.append(
            f"[{i}] {meta['skill']}/{meta['path']} (kind={meta['kind']})\n"
            f"{hit['document'][:chars]}"
        )
    return "\n\n".join(parts)


def _clean(content: str) -> str:
    """去掉模型额外包上的 Markdown 代码围栏。"""
    lines = content.strip().splitlines()
    if len(lines) >= 2 and FENCE_RE.match(lines[0].strip()) and FENCE_RE.match(lines[-1].strip()):
        lines = lines[1:-1]
    return "\n".join(lines).strip()


def parse_files(text: str) -> dict[str, str]:
    """按 `===FILE: 名称===` 标记拆分模型输出。

    按行解析而不是整段正则：模型经常在末尾多写 `===END===` 或代码围栏，
    只靠非贪婪正则会把标记吞进最后一个文件。

    Args:
        text: 模型输出全文。

    Returns:
        文件名到内容的映射；空文件被丢弃。
    """
    files: dict[str, str] = {}
    current: str | None = None
    buffer: list[str] = []

    def flush():
        """把当前累积的文件内容提交到结果，并清空缓冲区。"""
        if current and buffer:
            body = _clean("\n".join(buffer))
            if body:
                files[current] = body + "\n"

    for raw in text.splitlines():
        line = raw.strip()
        mark = FILE_MARK_RE.match(line)
        if mark:
            flush()
            # 模型偶尔把文件名包在反引号里或写成 Windows 路径
            current = mark.group(1).strip().strip("`").replace("\\", "/")
            buffer = []
            continue
        if END_MARK_RE.match(line):
            flush()
            break
        if current is not None:
            buffer.append(raw)
    flush()
    return files


def _safe_path(run_dir: Path, name: str) -> Path | None:
    """把模型给出的文件名限制在运行目录内，只接受 .txt。

    模型可能输出绝对路径或目录穿越，这里返回 None 而不是抛异常，让单个
    非法文件被跳过而不中断整轮生成。
    """
    if name.startswith("/") or ":" in name or ".." in Path(name).parts:
        return None
    if Path(name).suffix.lower() != ".txt":
        return None
    target = (run_dir / name).resolve()
    if run_dir.resolve() not in target.parents:
        return None
    return target


def _complete_output_block(
    text: str, command: str, default_file: str, enables: list[str]
) -> tuple[str, bool]:
    """补全一个输出块的 file 与 enable；块不存在时追加标准块。

    单行块（`event_output file NULL end_event_output`）会展开成多行；
    未闭合的块不在文本层改，交给静态/运行检查。

    Args:
        text: 文件全文。
        command: `event_pipe` 或 `event_output`。
        default_file: 缺 file 或 file 为 NULL 时使用的输出路径。
        enables: 必须存在的 enable 项。

    Returns:
        处理后的文本与是否发生修改。
    """
    lines = text.splitlines()
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.strip() == command or line.strip().startswith(command + " ")
        ),
        None,
    )
    if start is None:
        stanza = [
            command,
            f"   file {default_file}",
            *(f"   enable {name}" for name in enables),
            f"end_{command}",
        ]
        body = text.rstrip()
        return (body + "\n\n" if body else "") + "\n".join(stanza) + "\n", True

    end_token = f"end_{command}"
    inline = re.search(rf"\b{end_token}\b", lines[start])
    if inline:
        end = start
        # 单行块只保留 end_ 之前的内容，后面会重建为多行
        block = [lines[start][: inline.start()].rstrip(), end_token]
    else:
        end = next(
            (
                index
                for index in range(start + 1, len(lines))
                if lines[index].strip() == end_token
            ),
            None,
        )
        if end is None:
            return text, False
        block = lines[start : end + 1]

    changed = False
    existing: set[str] = set()
    has_file = False
    for index, line in enumerate(block):
        enable_match = re.match(r"\s*enable\s+(\w+)", line, re.I)
        if enable_match:
            existing.add(enable_match.group(1).upper())
            continue
        file_match = re.search(r"\bfile\s+(\S+)", line, re.I)
        if file_match:
            has_file = True
            # NULL 等于关闭输出，这里改成真实文件，保证留痕和验收有东西可读
            if file_match.group(1).upper() == "NULL":
                block[index] = line[: file_match.start(1)] + default_file
                changed = True

    insert: list[str] = []
    if not has_file:
        insert.append(f"   file {default_file}")
    insert.extend(
        f"   enable {name}" for name in enables if name.upper() not in existing
    )
    if not insert and not changed:
        return text, False

    new_block = block[:-1] + insert + [block[-1]]
    new_lines = lines[:start] + new_block + lines[end + 1 :]
    result = "\n".join(new_lines)
    if text.endswith("\n"):
        result += "\n"
    return result, True


def _ensure_outputs(files: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """确保 event_pipe 与 event_output 存在且 enable 完整。

    模型可能整块漏写、只写一部分，或写到没被 main.txt include 的文件里；
    这里优先落到 main.txt，只有被 include 的文件才能承载输出块，保证配置
    真的被 AFSIM 加载。

    Args:
        files: 生成文件映射。

    Returns:
        处理后的文件映射与被修改的输出块名。
    """
    updated = dict(files)
    changed: list[str] = []
    main_text = updated.get("main.txt", "")
    included = set(
        re.findall(r"(?mi)^\s*include(?:_once)?\s+(\S+)", main_text)
    )

    for command, (default_file, enables) in OUTPUT_SPECS.items():
        pattern = rf"(?mi)^\s*{command}\b"
        if re.search(pattern, main_text):
            target = "main.txt"
        else:
            # 只有 main 明确 include 的文件里的块才会生效
            target = next(
                (
                    name
                    for name, content in updated.items()
                    if name in included and re.search(pattern, content)
                ),
                "main.txt",
            )
        if target not in updated:
            continue
        text, modified = _complete_output_block(
            updated[target], command, default_file, enables
        )
        if modified:
            updated[target] = text
            changed.append(command)
    return updated, changed


def parse_requirement(state: MainState) -> dict:
    """把自然语言需求解析为契约并落盘。"""
    run_dir = _run_dir(state)
    run_dir.mkdir(parents=True, exist_ok=True)
    contract, error = parse_contract(state["requirement"])
    _write_json(run_dir / "contract.json", contract.model_dump())
    if error:
        (run_dir / "contract_error.txt").write_text(error, encoding="utf-8")
    return {"contract": contract.model_dump(), "contract_error": error}


def retrieve(state: MainState) -> dict:
    """按需求检索技能语料 Top-8。"""
    hits = search(state["requirement"], k=8)
    return {"retrieved": hits}


def _common_parts(state: MainState) -> list[str]:
    """组装需求、契约、反馈与报错参考，供整份生成和定向修复共用。"""
    parts = [f"【需求】\n{state['requirement']}"]
    contract = state.get("contract")
    if contract:
        # 契约约束平台、时长与事件范围，减少模型按常识补装备
        parts.append(
            "【需求契约】\n" + json.dumps(contract, ensure_ascii=False, indent=1)
        )
    if state.get("feedback"):
        # 反馈来自上一轮的 mission 报错与验收缺口，定向修比整份重写省上下文
        parts.append(f"【上一轮失败反馈】\n{state['feedback']}")
    if state.get("error_refs"):
        parts.append(f"【报错参考片段】\n{_corpus_block(state['error_refs'])}")
    return parts


def _full_generate(state: MainState) -> tuple[dict[str, str], str]:
    """整份重生成，返回文件映射与错误信息。"""
    prompt = "\n\n".join(
        _common_parts(state)
        + [
            f"【技能检索片段】\n{_corpus_block(state.get('retrieved', []))}",
            "请输出完整工程文件。",
        ]
    )
    files = parse_files(chat(GENERATOR_SYSTEM, prompt))
    if not files:
        # 7B 模型偶尔漏掉文件标记；先补一次格式要求，不占用修复轮次
        retry_prompt = prompt + "\n\n注意：你的输出没有可解析的文件标记。只输出文件标记格式。"
        files = parse_files(chat(GENERATOR_SYSTEM, retry_prompt))
    error = "" if files else "模型输出中没有可解析的 ===FILE: ... === 文件块"
    return files, error


def _repair_files(state: MainState) -> dict[str, str]:
    """让模型只输出需要修改的文件；解析不到时返回空字典。"""
    blocks = [
        f"===FILE: {name}===\n{content[:REPAIR_FILE_CHARS]}"
        for name, content in state.get("files", {}).items()
    ]
    parts = _common_parts(state) + ["【当前工程】\n" + "\n\n".join(blocks)]
    if state.get("retrieved"):
        # 修复轮优先看按错误重检索到的语法/模板，只取最相关的几条
        parts.append(
            "【报错重检索片段】\n"
            + _corpus_block(
                state["retrieved"],
                chars=REPAIR_CORPUS_CHARS,
                limit=REPAIR_CORPUS_HITS,
            )
        )
    parts.append("只输出需要修改的文件。")
    return parse_files(chat(REPAIR_SYSTEM, "\n\n".join(parts)))


def generate(state: MainState) -> dict:
    """生成工程；有上一轮文件时优先定向修复，否则整份生成。

    修复输出无法解析时退回整份生成；仍失败则把错误交给修复分支，而不是
    让整次运行异常退出。
    """
    files: dict[str, str] = {}
    mode = "full"
    if state.get("files") and state.get("feedback"):
        changed = _repair_files(state)
        if changed:
            # 只覆盖模型返回的文件，未返回的沿用上一轮
            files = dict(state["files"])
            files.update(changed)
            mode = "repair"
    if files:
        error = ""
    else:
        files, error = _full_generate(state)
    return {
        "files": files,
        "generation_error": error,
        # 生成次数单独计数；用 attempt + 1 推算会把修复轮次也算成一次生成
        "generation": state.get("generation", 0) + 1,
        "generation_mode": mode,
    }


def write_files(state: MainState) -> dict:
    """把生成文件写入运行目录，并复制一份到本轮的留痕目录。"""
    run_dir = _run_dir(state)
    run_dir.mkdir(parents=True, exist_ok=True)
    # output/ 目录不存在时，AFSIM 写 evt/aer 会直接报错
    (run_dir / "output").mkdir(exist_ok=True)
    files, _ = _ensure_outputs(state.get("files", {}))
    # 落盘前先做确定性修补：只改引擎已给出唯一修法的机械错误
    files, normalize_notes = normalize_files(files)

    written = 0
    # 超出上限的文件静默跳过，避免模型吐出大量杂项文件占满工作区
    for name, content in list(files.items())[:MAX_FILES]:
        target = _safe_path(run_dir, name)
        if target is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        written += 1
    if not written:
        return {"generation_error": "没有可写入的文件"}

    # 先留证据再进入校验：下一轮会覆盖运行目录里的同名文件
    attempt_dir = _attempt_dir(state)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    if normalize_notes:
        # 修补会改变送进引擎的文本，必须留痕，否则问题无法回溯到模型输出
        _write_json(attempt_dir / "normalize.json", normalize_notes)
    for name, content in list(files.items())[:MAX_FILES]:
        target = _safe_path(attempt_dir, name)
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
    _write_json(
        attempt_dir / "retrieved.json",
        [
            {
                "skill": hit["metadata"]["skill"],
                "path": hit["metadata"]["path"],
                "kind": hit["metadata"]["kind"],
                "distance": hit["distance"],
                "origin": hit.get("origin", "requirement"),
                "document": hit["document"],
            }
            for hit in state.get("retrieved", [])
        ],
    )
    return {"files": files, "attempt_dir": str(attempt_dir), "generation_error": ""}


def validate(state: MainState) -> dict:
    """先做静态引用检查，通过后再在运行目录执行 mission.exe。

    静态检查失败时跳过 mission.exe：省一次完整运行，错误文案也足够定位。
    完整输出只落盘，状态里仅保留摘要，避免 checkpoint 体积随日志增长。
    """
    run_dir = _run_dir(state)
    attempt_dir = Path(state["attempt_dir"]) if state.get("attempt_dir") else _attempt_dir(state)
    attempt_dir.mkdir(parents=True, exist_ok=True)

    files = state.get("files", {})
    static_errors = (
        check_platform_types(files)
        + check_component_types(files)
        + check_builtin_types(files)
        + check_unattached_processors(files)
        + check_launched_types(files)
        + check_instance_components(files)
    )
    _write_json(attempt_dir / "static.json", {"ok": not static_errors, "errors": static_errors})
    if static_errors:
        output = "静态检查失败，未运行 mission.exe：\n" + "\n".join(static_errors)
        # 运行目录只保留最新一轮输出，attempt 目录保留历史，内容相同
        (run_dir / "mission_stdout.log").write_text(output, encoding="utf-8")
        (attempt_dir / "mission_stdout.log").write_text(output, encoding="utf-8")
        mission = {
            "ok": False,
            # 负数表示引擎没有真正启动，与超时的 -1 区分
            "exit_code": -2,
            "elapsed_sec": 0.0,
            "timed_out": False,
            "errors": static_errors,
            "static_failed": True,
        }
        _write_json(attempt_dir / "mission.json", mission)
        return {"mission": mission}

    result = run_mission(run_dir)
    # 运行目录只保留最新一轮输出，attempt 目录保留历史，内容相同
    (run_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    (attempt_dir / "mission_stdout.log").write_text(result.output, encoding="utf-8")
    mission = {
        "ok": result.ok,
        "exit_code": result.exit_code,
        "elapsed_sec": round(result.elapsed_sec, 3),
        "timed_out": result.timed_out,
        "errors": result.errors,
    }
    _write_json(attempt_dir / "mission.json", mission)
    return {"mission": mission}


def _judge(state: MainState, checks: list[dict], evidence: dict) -> dict:
    """让验收模型只处理确定性检查覆盖不到的需求。"""
    run_dir = _run_dir(state)
    main_txt = ""
    main_path = run_dir / "main.txt"
    if main_path.is_file():
        # 验收主要看契约、检查项与事件证据，main.txt 只取开头，避免上下文超限
        main_txt = main_path.read_text(encoding="utf-8")[:MAIN_CHARS]
    check_lines = "\n".join(
        f"- {'PASS' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}" for c in checks
    ) or "- 无确定性检查"
    prompt = (
        f"【用户需求】\n{state['requirement']}\n\n"
        f"【需求契约】\n{json.dumps(state.get('contract', {}), ensure_ascii=False, indent=1)}\n\n"
        f"【确定性检查】\n{check_lines}\n\n"
        f"【运行证据】\n{json.dumps(evidence, ensure_ascii=False)}\n\n"
        f"【工程文件】\n{', '.join(sorted(state.get('files', {})))}\n\n"
        f"【main.txt】\n{main_txt}\n\n"
        "mission.exe 已成功运行。请判断需求是否被满足。"
    )
    return json.loads(chat(JUDGE_SYSTEM, prompt, json_mode=True))


def assess(state: MainState) -> dict:
    """先做确定性检查，再让模型补充判断，并保存本轮验收证据。"""
    mission = state.get("mission", {})
    attempt_dir = Path(state["attempt_dir"]) if state.get("attempt_dir") else _attempt_dir(state)

    if not mission.get("ok"):
        # 编译/运行失败时 evt 不可信，不跑确定性检查，直接把报错交给修复
        assessment = {
            "passed": False,
            "missing": mission.get("errors", []),
            "fix_hint": "先修复静态检查错误。" if mission.get("static_failed") else "先修复 mission.exe 报错。",
        }
        _write_json(attempt_dir / "assessment.json", assessment)
        _write_json(
            attempt_dir / "summary.json",
            {
                "attempt": _attempt_no(state),
                "generation_mode": state.get("generation_mode", ""),
                "files": sorted(state.get("files", {})),
                "mission": mission,
                "checks": [],
                "assessment": assessment,
            },
        )
        return {"assessment": assessment, "status": "retry", "checks": [], "evidence": {}}

    contract = ScenarioContract.model_validate(state.get("contract", {}))
    files_text = "\n\n".join(state.get("files", {}).values())
    evt_path = find_evt(_run_dir(state))
    evt = parse_evt(evt_path) if evt_path else None
    checks, evidence = evaluate(contract, files_text, evt)

    judge_filtered: list[str] = []
    try:
        verdict = _judge(state, checks, evidence)
        judge_passed = bool(verdict.get("passed"))
        missing, judge_filtered = filter_judge_missing(
            list(verdict.get("missing", [])), state["requirement"], contract
        )
        fix_hint = verdict.get("fix_hint", "")
        # 判失败的理由若全是需求/契约里没有的对象，且没有其他缺失，按通过处理
        if not judge_passed and judge_filtered and not missing:
            judge_passed = True
    except (json.JSONDecodeError, RuntimeError):
        # 验收模型不可用按“未通过”处理，让流程走修复而不是抛异常中断
        judge_passed = False
        missing = ["验收模型输出无法解析"]
        fix_hint = "重新生成并确保满足需求。"

    failed = [f"{c['name']}: {c['detail']}" for c in checks if not c["ok"]]
    # 确定性检查与模型判断是“与”关系：任何一项失败都不算通过
    passed = all(c["ok"] for c in checks) and judge_passed
    assessment = {
        "passed": passed,
        "missing": failed + missing,
        "fix_hint": fix_hint,
        "deterministic_passed": all(c["ok"] for c in checks),
        "judge_filtered": judge_filtered,
    }
    _write_json(attempt_dir / "assessment.json", assessment)
    _write_json(attempt_dir / "checks.json", checks)
    _write_json(attempt_dir / "evidence.json", evidence)
    _write_json(
        attempt_dir / "summary.json",
        {
            "attempt": _attempt_no(state),
            "generation_mode": state.get("generation_mode", ""),
            "files": sorted(state.get("files", {})),
            "mission": mission,
            "checks": checks,
            "evidence": evidence,
            "assessment": assessment,
        },
    )
    return {
        "assessment": assessment,
        "evidence": evidence,
        "checks": checks,
        "status": "passed" if passed else "retry",
    }


def _undefined_hint(errors: list[str]) -> str:
    """把 Undefined 报错转成“补定义块”的明确指令。

    必须按名字分族给样例：统一给签名示例会让模型把 weapon_effects 也写成
    radar_signature 块，反而制造新的 Undefined。
    """
    names = sorted(
        {
            match.group(1)
            for error in errors
            if (match := UNDEFINED_ERROR_RE.search(error))
        }
    )
    if not names:
        return ""

    def sample_for(name: str) -> str:
        """按未定义名字推断该补哪种定义块。"""
        lowered = name.lower()
        if "effect" in lowered:
            return UNDEFINED_SAMPLES["effect"]
        if "antenna" in lowered:
            return UNDEFINED_SAMPLES["antenna"]
        return UNDEFINED_SAMPLES["signature"]

    blocks: list[str] = []
    for name in names:
        block = sample_for(name)
        if block not in blocks:
            blocks.append(block)
    return (
        "缺少定义：" + "、".join(names) + "。引用处保留，按下列写法补对应的定义块：\n"
        + "\n\n".join(blocks)
    )


def _bad_value_hint(errors: list[str]) -> str:
    """把 Bad value 报错转成“检查所有引用是否有同名定义”的指令。"""
    names = sorted(
        {
            match.group(1)
            for error in errors
            if (match := BAD_VALUE_ERROR_RE.search(error))
        }
    )
    if not names:
        return ""
    specifics: list[str] = []
    if any(name.lower() == "constant" for name in names):
        specifics.append(
            "constant 必须带数值和单位，例如 `constant 10 m^2`（签名）或 "
            "`constant 0 db`（方向图），不能只写 constant。"
        )
    if any(name.lower() == "antenna_pattern" for name in names):
        specifics.append(
            "antenna_pattern 的每一处引用都必须有同名定义块；定义写成 "
            "`antenna_pattern <名字>` 后接 constant/circular_pattern/rectangular_pattern 子块。"
        )
    if not specifics:
        specifics.append("检查该命令的每一处引用与参数是否有效。")
    return "参数取值错误：" + "、".join(names) + "。\n" + "\n".join(specifics)


def _unknown_command_hint(errors: list[str]) -> str:
    """把 Unknown command 报错转成删除/改写或补闭合的指令。"""
    names = sorted(
        {
            match.group(1)
            for error in errors
            if (match := UNKNOWN_COMMAND_RE.search(error))
        }
    )
    if not names:
        return ""
    lines = []
    for name in names:
        if name.upper() == "WSF_ANTENNA_PATTERN":
            lines.append(
                "WSF_ANTENNA_PATTERN 不是 antenna_pattern 的基类型：定义写成 "
                "`antenna_pattern <名字>`，后接 constant/circular_pattern/rectangular_pattern "
                "子块；删除 pattern_type、radius 这类不存在的参数。"
            )
        elif name.lower() in {"speed", "altitude"}:
            lines.append(
                f"{name} 不是 mover 命令：从 mover 块内删除它，mover 只保留 "
                f"`mover WSF_AIR_MOVER` 与 `end_mover`（块内可留空）；"
                f"{name} 写在 route 内，与 position 同级。"
            )
        elif name.lower() in BLOCK_COMMANDS:
            # 这些本身是合法块命令；被报未知说明它所在的父块没有闭合，
            # 引擎把它当成了父块的子命令
            lines.append(
                f"{name} 是合法块命令，被当成未知命令说明它前面有块没闭合："
                f"检查 `{name}` 上方最近的一个未闭合块，补上对应的 end_"
                f"（例如 mover 后补 end_mover），再保留 `{name}` 本身。"
            )
        elif name.lower().startswith("end_"):
            lines.append(
                f"{name} 是闭合标记：前面有同名块未闭合或缺少对应块；"
                "补全缺失的 end_，删除多余的闭合标记。"
            )
        else:
            lines.append(
                f"{name} 不是有效命令：检查以它开头到 end_{name} 的整块，"
                "拼写错误就改成正确命令，否则整块删除。"
            )
    return "未知命令处理：\n" + "\n".join(lines)


def _equipment_hint(errors: list[str]) -> str:
    """weapon/sensor 定义行缺类型 token 时给出正确写法。

    AFSIM 把 `weapon <名字>` 当成对已定义武器的引用，随后去要 quantity
    参数，所以报错文案里拿不到类型名，只能按命令族给通用指令。
    """
    kinds = sorted(
        {
            match.group(1).lower()
            for error in errors
            if (match := EQUIPMENT_ERROR_RE.search(error))
        }
    )
    if not kinds:
        return ""
    samples = {
        "weapon": "weapon aam AAM_MISSILE\n   quantity 1\nend_weapon",
        "sensor": "sensor radar WSF_RADAR_SENSOR\n   frame_time 1 sec\nend_sensor",
    }
    lines = [
        f"{kind} 定义缺少类型 token：必须写成 `{kind} <实例名> <类型名>`，例如：\n"
        f"{samples[kind]}"
        for kind in kinds
    ]
    return "装备定义不完整：\n" + "\n".join(lines)


def _builtin_type_hint(errors: list[str]) -> str:
    """内置类型名拼错或类别用错时，直接给出正确写法。

    引擎对这两类错误只说 Unknown，7B 会换个名字继续猜，一轮轮烧掉生成
    轮次；这里把候选拼写和类别约束写进反馈，让修复一次到位。
    """
    typos: list[str] = []
    misused: list[str] = []
    for error in errors:
        if (match := BUILTIN_TYPO_RE.search(error)):
            wrong, _, right = match.groups()
            typos.append(f"{wrong} 应为 {right}")
        elif (match := BUILTIN_MISUSE_RE.search(error)):
            name, actual, used_as = match.groups()
            misused.append(f"{name} 属于 {actual}，不能写在 {used_as} 行")
    parts: list[str] = []
    if typos:
        parts.append(
            "内置类型名拼错：" + "；".join(typos) + "。只改类型名，不要改平台结构。"
        )
    if misused:
        parts.append(
            "内置类型类别用错："
            + "；".join(misused)
            + "。mover 行只能写 WSF_*_MOVER，sensor 行只能写 WSF_*_SENSOR，"
            "weapon 行只能写 WSF_*_WEAPON。"
        )
    return "\n".join(parts)


def _unattached_hint(errors: list[str]) -> str:
    """顶层 processor 未挂载时给出挂载写法。

    这类错误由静态检查生成，引擎不会报，模型也不知道组件需要实例化。
    """
    names = sorted(
        {
            match.group(1)
            for error in errors
            if (match := UNATTACHED_RE.search(error))
        }
    )
    if not names:
        return ""
    return (
        "processor 未挂载：" + "、".join(names) + "。不要删除 processor 块"
        "（删掉就永远不会发射），把它整段移进发射平台的 platform_type 里面，"
        "与 weapon 块同级。"
    )


def _duplicate_platform_hint(errors: list[str]) -> str:
    """同名 platform 重复声明时改成 edit platform。

    模型给已有实例补组件时习惯再写一个 platform 块，AFSIM 只允许声明一次。
    """
    if not any(DUPLICATE_PLATFORM_RE.search(error) for error in errors):
        return ""
    return (
        "平台重复声明：同一个 platform 名字只能声明一次。"
        "给已存在的实例补组件时写 `edit platform <名字> ... end_platform`，"
        "不要再用 `platform <名字>`；更推荐直接把组件写进 platform_type。"
    )


def _launched_type_hint(errors: list[str]) -> str:
    """WSF_EXPLICIT_WEAPON 缺可发射平台类型时给出最小导弹骨架。

    显式武器发射的是另一个 platform_type 实例，缺它是初始化期错误，
    而脚本里的 Fire() 本身不会提示这一层。
    """
    if not any(LAUNCHED_TYPE_RE.search(error) for error in errors):
        return ""
    return (
        "WSF_EXPLICIT_WEAPON 缺少可发射的平台类型：补一个导弹 platform_type，例如\n"
        "platform_type MISSILE WSF_PLATFORM\n"
        "   icon missile\n"
        "   mover WSF_STRAIGHT_LINE_MOVER\n"
        "      average_speed 1000 kts\n"
        "   end_mover\n"
        "end_platform_type\n"
        "并在 weapon 块里写 `launched_platform_type MISSILE` 与 `weapon_effects <效果名>`。"
    )


def _launched_self_hint(errors: list[str]) -> str:
    """launched_platform_type 自指时说明递归发射的后果与改法。"""
    names = sorted(
        {
            match.group(1)
            for error in errors
            if (match := LAUNCHED_SELF_RE.search(error))
        }
    )
    if not names:
        return ""
    return (
        "launched_platform_type 指回了发射平台 "
        + "、".join(names)
        + " 自身：导弹会继承同样的武器与发射脚本，每次发射都再造一个同样的平台，"
        "仿真会无限递归、时间停在 0 点直到超时。改为指向独立的导弹 platform_type"
        "（如 MISSILE，用 WSF_STRAIGHT_LINE_MOVER），该类型自身不要带 weapon 与发射脚本。"
    )


def _instance_component_hint(errors: list[str]) -> str:
    """platform 实例内定义组件时，说明要改成 platform_type + 实例。"""
    names = sorted(
        {
            match.group(1)
            for error in errors
            if (match := INSTANCE_COMPONENT_RE.search(error))
        }
    )
    if not names:
        return ""
    return (
        "platform "
        + "、".join(names)
        + " 是实例声明，实例里只能写 side / position / route。把 mover、sensor、"
        "weapon、processor 放进 `platform_type <类型名> WSF_PLATFORM ... "
        "end_platform_type`，再写 `platform <实例名> <类型名>` 实例化。"
    )


def _signature_hint(files: dict[str, str]) -> str:
    """找出被引用但没有定义的 radar_signature，给出精确补定义指令。

    AFSIM 的 `Undefined radar_signature` 不报具体名字；这里按“下一行是签名
    子命令/end_radar_signature 即定义，否则是 platform_type 内引用”判断。
    """
    lines = "\n\n".join(files.values()).splitlines()
    defined: set[str] = set()
    references: list[str] = []

    for index, line in enumerate(lines):
        match = SIGNATURE_LINE_RE.match(line)
        if not match:
            continue
        name, rest = match.group(1), match.group(2).strip()
        # 带基类型（如 WSF_RADAR_SIGNATURE）的一律是定义
        if rest:
            defined.add(name.lower())
            continue
        is_definition = False
        for later in lines[index + 1 :]:
            text = later.strip()
            if not text or text.startswith(("#", "//")):
                continue
            token = text.split()[0].lower()
            if token == "end_radar_signature" or token in SIGNATURE_BODY_TOKENS:
                is_definition = True
            break
        if is_definition:
            defined.add(name.lower())
        else:
            references.append(name)

    missing = sorted({name for name in references if name.lower() not in defined})
    if not missing:
        return ""
    return (
        "缺少定义的 radar_signature：" + "、".join(missing) + "。补成：\n"
        "radar_signature <名字>\n"
        "   constant 1 m^2\n"
        "end_radar_signature"
    )


def _constant_hint(errors: list[str]) -> str:
    """constant 单位错误时明确区分方向图与签名。"""
    if not any(CONSTANT_UNITS_ERROR_RE.search(error) for error in errors):
        return ""
    return (
        "antenna_pattern 的 constant 用 db 或 absolute（如 constant 0 db）；"
        "radar_signature 的 constant 用面积单位（如 constant 10 m^2）。"
    )


def _script_hint(errors: list[str]) -> str:
    """脚本编译失败时给出最常见的 JS 语法排查点。"""
    if not any(SCRIPT_ERROR_RE.search(error) for error in errors):
        return ""
    return (
        "脚本编译失败：script_variables/on_update 里是 JS 语法。常见错误：\n"
        "1) 数字不能带单位（`double T = 10 sec;` 改成 `double T = 10;`）；\n"
        "2) 每条语句以分号结尾；\n"
        "3) 修不好就删除 script/processor 块，优先用纯 AFSIM 命令实现。"
    )


def _detect_hint(missing: list[str]) -> str:
    """detect 事件未发生时给出归属与距离排查指令。"""
    if not any("detect" in item.lower() or "探测" in item for item in missing):
        return ""
    return (
        "detect 事件未发生：不要删除已有平台。检查：\n"
        "1) sensor 是否定义在探测平台的 platform_type 内，并被 platform 实例化；\n"
        "2) sensor 是否有 on 与 ignore_same_side；\n"
        "3) one_m2_detect_range / maximum_range 是否覆盖双方距离；\n"
        "4) 双方 position/route 是否在探测范围内。"
    )


def _fire_hint(missing: list[str]) -> str:
    """fire 事件未发生时给出完整发射链路的排查点。

    weapon、effects、导弹类型、脚本、挂载、武器名一致性任一缺失都表现为
    “编译通过、fire 为 0”，所以必须按整条链路逐项核对。
    """
    if not any("fire" in item.lower() or "发射" in item for item in missing):
        return ""
    return (
        "fire 事件为 0 时逐项检查（缺一项都不会发射）：\n"
        "1) platform_type 内有 `weapon <实例名> WSF_EXPLICIT_WEAPON`，并写了 "
        "`launched_platform_type <导弹类型>` 与 `weapon_effects <效果名>`；\n"
        "2) 该导弹类型是独立的 platform_type，自身不带 weapon 与发射脚本；\n"
        "3) 发射平台的 platform_type 内有 processor，脚本用 "
        'PLATFORM.Weapon("<实例名>").Fire()，且武器名与 weapon 实例名逐字一致；\n'
        "4) 不要靠删除 processor 或 weapon 来消除报错，删了就永远不会发射。"
    )


def _merge_retrieved(
    error_hits: list[dict], old_hits: list[dict], limit: int = 8
) -> list[dict]:
    """错误检索结果优先，再补首轮需求检索；按技能/路径/块去重。"""
    merged: list[dict] = []
    seen: set[tuple] = set()
    for hit in error_hits + old_hits:
        meta = hit["metadata"]
        key = (meta["skill"], meta["path"], meta.get("chunk_index"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(hit)
        if len(merged) >= limit:
            break
    return merged


def fix(state: MainState) -> dict:
    """汇总本轮错误与验收缺口，检索对应教训，作为下一轮生成的反馈。"""
    assessment = state.get("assessment", {})
    mission = state.get("mission", {})
    failed_dir = _attempt_dir(state)
    # 生成阶段就失败的轮次没有 summary，这里补一条；已存在的不要覆盖
    if not (failed_dir / "summary.json").exists():
        _write_json(
            failed_dir / "summary.json",
            {
                "attempt": _attempt_no(state),
                "generation_mode": state.get("generation_mode", ""),
                "generation_error": state.get("generation_error", ""),
                "files": [],
                "assessment": assessment,
            },
        )
    parts = []
    if mission.get("errors"):
        # 静态检查失败时引擎没有启动，标注清楚避免模型当成运行期错误去猜
        label = "静态检查错误" if mission.get("static_failed") else "mission.exe 报错"
        parts.append(f"{label}：\n" + "\n".join(mission["errors"]))
    undefined_hint = _undefined_hint(mission.get("errors", []))
    if undefined_hint:
        parts.append(undefined_hint)
    bad_value_hint = _bad_value_hint(mission.get("errors", []))
    if bad_value_hint:
        parts.append(bad_value_hint)
    equipment_hint = _equipment_hint(mission.get("errors", []))
    if equipment_hint:
        parts.append(equipment_hint)
    unattached_hint = _unattached_hint(mission.get("errors", []))
    if unattached_hint:
        parts.append(unattached_hint)
    builtin_hint = _builtin_type_hint(mission.get("errors", []))
    if builtin_hint:
        parts.append(builtin_hint)
    duplicate_hint = _duplicate_platform_hint(mission.get("errors", []))
    if duplicate_hint:
        parts.append(duplicate_hint)
    launched_hint = _launched_type_hint(mission.get("errors", []))
    if launched_hint:
        parts.append(launched_hint)
    launched_self_hint = _launched_self_hint(mission.get("errors", []))
    if launched_self_hint:
        parts.append(launched_self_hint)
    instance_hint = _instance_component_hint(mission.get("errors", []))
    if instance_hint:
        parts.append(instance_hint)
    unknown_hint = _unknown_command_hint(mission.get("errors", []))
    if unknown_hint:
        parts.append(unknown_hint)
    signature_hint = _signature_hint(state.get("files", {}))
    if signature_hint:
        parts.append(signature_hint)
    detect_hint = _detect_hint(assessment.get("missing", []))
    if detect_hint:
        parts.append(detect_hint)
    fire_hint = _fire_hint(assessment.get("missing", []))
    if fire_hint:
        parts.append(fire_hint)
    constant_hint = _constant_hint(mission.get("errors", []))
    if constant_hint:
        parts.append(constant_hint)
    script_hint = _script_hint(mission.get("errors", []))
    if script_hint:
        parts.append(script_hint)
    if assessment.get("missing"):
        parts.append("需求缺失：\n" + "\n".join(assessment["missing"]))
    if assessment.get("fix_hint"):
        parts.append("修改建议：\n" + assessment["fix_hint"])
    feedback = "\n\n".join(parts)

    keywords = extract_error_keywords(mission.get("errors", []))
    refs = search_error_refs(keywords)
    # 首轮只按需求检索；修复轮再按报错关键词查语法/模板，结果排在前面
    error_hits = [
        {**hit, "origin": "error"}
        for hit in search_error_skill(state.get("requirement", ""), keywords)
    ]
    retrieved = state.get("retrieved", [])
    if error_hits:
        old_hits = [
            {**hit, "origin": hit.get("origin", "requirement")} for hit in retrieved
        ]
        retrieved = _merge_retrieved(error_hits, old_hits)
    _write_json(
        failed_dir / "fix.json",
        {
            "feedback": feedback,
            "keywords": keywords,
            "hits": [
                {"keyword": hit["keyword"], **hit["metadata"], "document": hit["document"]}
                for hit in refs
            ],
            "retrieved": [
                {
                    "skill": hit["metadata"]["skill"],
                    "path": hit["metadata"]["path"],
                    "kind": hit["metadata"]["kind"],
                    "chunk_index": hit["metadata"].get("chunk_index", 0),
                    "origin": hit.get("origin", ""),
                    "distance": hit.get("distance"),
                }
                for hit in retrieved
            ],
        },
    )
    return {
        "attempt": state.get("attempt", 0) + 1,
        "feedback": feedback,
        "error_keywords": keywords,
        "error_refs": refs,
        "retrieved": retrieved,
    }


def finalize(state: MainState) -> dict:
    """汇总各轮留痕，写出 manifest 并给出最终状态。"""
    passed = state.get("assessment", {}).get("passed", False)
    status = "passed" if passed else "failed"
    run_dir = _run_dir(state)
    attempts = []
    attempts_dir = run_dir / "attempts"
    if attempts_dir.is_dir():
        # attempt-NN 的字典序就是轮次顺序；损坏的 summary 跳过，不阻断收尾
        for summary in sorted(attempts_dir.glob("attempt-*/summary.json")):
            try:
                attempts.append(json.loads(summary.read_text(encoding="utf-8")))
            except json.JSONDecodeError:
                continue
    settings = get_settings()
    _write_json(
        run_dir / "manifest.json",
        {
            "run_id": state["run_id"],
            "requirement": state["requirement"],
            "contract": state.get("contract", {}),
            "contract_error": state.get("contract_error", ""),
            "status": status,
            "generations": state.get("generation", 1),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "models": {"llm": settings.llm_model, "embed": settings.embed_model},
            "attempts": attempts,
        },
    )
    return {"status": status}


def route_after_generate(state: MainState) -> str:
    """有可写入文件则继续落盘，否则进入修复分支。"""
    # 解析失败时 files 为空且 generation_error 非空，走 fix 汇总错误
    return "write" if state.get("files") and not state.get("generation_error") else "fix"


def route_after_fix(state: MainState) -> str:
    """未达生成上限时重试，否则收尾。"""
    if state.get("attempt", 0) >= state.get("max_attempts", 2):
        return "finalize"
    return "generate"


def route_after_assess(state: MainState) -> str:
    """验收通过直接收尾，否则回到修复。"""
    return "finalize" if state.get("status") == "passed" else "fix"
