"""行为层：在已渲染的态势工程上追加交互逻辑。

与老路径的区别在于输入已经确定了。老路径让模型凭需求凭空写整个工程，
平台名、组件归属、块闭合全靠自己保证；这里模型拿到的是态势层给出的平台
清单，只能写 `edit platform <已存在的名字>` 片段，越界引用在落盘前就能拦下。
"""

import json
import re

from afsim_lg.afsim.statics import check_builtin_types
from afsim_lg.adapters.models import get_gateway
from afsim_lg.laydown.script_api import (
    ALL_METHODS,
    BASE_METHODS,
    CLASS_MEMBERS,
    PLATFORM_METHODS,
)
from afsim_lg.laydown.build_ir.common import FIRE_ITEMS
from afsim_lg.laydown.render import instance_names
from afsim_lg.laydown.schema import Laydown
from afsim_lg.ports.model import ModelGateway, NON_RETRYABLE_MODEL_ERRORS

_SENSOR_SLOTS = ("radar", "eoir", "esm")
_WEAPON_SLOTS = tuple(FIRE_ITEMS) + ("jammer", "artillery", "mortar", "rocket")

BEHAVIOR_SYSTEM = """你在已有 AFSIM 工程上追加行为逻辑。平台和装备都已定义好，只缺交互逻辑。

只输出若干 `edit platform <平台名>` 块，不要输出任何其他内容：

edit platform <清单中的实例名>
   add processor mission_mgr WSF_SCRIPT_PROCESSOR
      script_variables
         bool fired = false;
      end_script_variables
      update_interval 1 sec
      on_update
         if (fired == false && PLATFORM.MasterTrackList().TrackCount() > 0)
         {
            WsfTrack trk = PLATFORM.MasterTrackList().TrackEntry(0);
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
end_platform

硬性约束：
- 平台名必须与清单完全一致：单实例平台（清单里只写 `red_fighter`，没有 `/` 并列）就只能写 `red_fighter`，禁止自行加 `_1` 之类的序号；多实例声明清单里带序号的（如 `red_fighter_1`）才是可编辑实例。
- 清单中以 ` / ` 并列的多个名字是同一声明的多个实例：必须逐个用带序号的实例名（如 `red_fighter_1`、`red_fighter_2`）分别写 edit 块；声明基名（如 `red_fighter`）不是合法实例名，写它会被校验直接拒绝。
- edit 块内（脚本区外）只允许 `add`/`edit`/`delete` 引入组件与组件配置命令；禁止写裸设备名行（如单独一行 `radar`）或 `set ...` 之类伪命令——一律按 Unknown command 在落盘前拦截。
- 传感器/武器/通信槽位名必须严格使用下方清单列出的名称（如 `PLATFORM.Sensor("radar")`、`PLATFORM.Weapon("aam")`、`PLATFORM.Comm("datalink")`），禁止编造未挂载的槽位名。
- edit 块内新增组件必须写 `add processor` / `add sensor` / `add weapon` / `add comm`；
  写 `processor xxx WSF_...` 会被引擎当成引用已存在组件而报 Unknown processor。
- 不要写 platform_type、platform 定义、event_output、end_time、include，这些已存在。
- 不要写 event / expectation 块。

只能用这些经过验证的 API，其余一律不要用：
- 判断是否已有航迹：PLATFORM.MasterTrackList().TrackCount() > 0
- 取一条航迹：WsfTrack trk = PLATFORM.MasterTrackList().TrackEntry(0);
- 按名字取武器：WsfWeapon wpn = PLATFORM.Weapon("aam");
- 发射：wpn.CueToTarget(trk); wpn.Fire(trk);
- 取平台：WsfPlatform p = WsfSimulation.FindPlatform("red_fighter");
- 距离：PLATFORM.SlantRangeTo(p)（单位米）
- 时间：TIME_NOW
- 上报/通信：WsfComm tx = PLATFORM.Comm("datalink");
  WsfPlatform rxPlat = WsfSimulation.FindPlatform("接收平台名");
  WsfComm rx = rxPlat.Comm("datalink");
  WsfMessage msg = WsfMessage();
  msg.SetType("REPORT");
  tx.SendMessage(msg, rx);
  接收平台名和通信设备名必须来自下方清单，发送前确认双方都有 datalink。
  上报只在发送平台的 edit 块里调用 tx.SendMessage；不要编辑接收平台，也不要在 WsfComm 上调用 ReceiveMessage。
禁止使用 SendData(...)、DistanceTo(...)，这些方法在 AFSIM 2.9 里不存在；
也不要判断目标类型（IsAir / IsMissile 之类），需要区分敌我时直接比 PLATFORM.Side()。
"""

# 片段里不允许出现的顶层命令：出现即说明模型又在重写整个工程
FORBIDDEN_BLOCKS = (
    "event_output",
    "end_time",
    "event_pipe",
    "include_once",
    "platform_type ",
)

EDIT_PLATFORM_RE = re.compile(r"(?mi)^[ \t]*edit[ \t]+platform[ \t]+(\S+)")
_EDIT_PLATFORM_LINE_RE = re.compile(r"(?mi)^([ \t]*edit[ \t]+platform[ \t]+)(\S+)")
_FIND_PLATFORM_CALL_RE = re.compile(
    r"""(WsfSimulation\.FindPlatform\(\s*)(["'])([^"']+)\2(\s*\))"""
)

# 只对 PLATFORM.Xxx() 做白名单判定：文档里 WsfPlatform 的成员是完整的。
# 其它对象的方法不静态判定——文档滞后于实现（如 WsfLocalTrackList.TrackCount
# 在 demos 里可用但没进文档），误杀比漏放代价更高。
PLATFORM_CALL_RE = re.compile(r"\bPLATFORM\.([A-Za-z_][A-Za-z0-9_]*)\s*\(")
# 变量声明形如 `WsfTrack trk = ...`，用它建立变量到脚本类的映射
VAR_DECL_RE = re.compile(r"\b(Wsf[A-Za-z0-9_]+)\s+([a-z_][A-Za-z0-9_]*)\s*=")
VAR_CALL_RE = re.compile(r"\b([a-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def _typed_call_problems(text: str) -> list[str]:
    """校验 `变量.方法()` 是否属于该变量声明时指定的脚本类。

    只看能确定类型的调用，避免静态推断过度。引擎会报
    `Method 'IsAir' does not exist on class WsfTrack`，但那时一轮已经废了。
    """
    declared = {
        match.group(2): match.group(1) for match in VAR_DECL_RE.finditer(text)
    }
    problems = []
    for match in VAR_CALL_RE.finditer(text):
        name, method = match.group(1), match.group(2)
        cls = declared.get(name)
        if not cls:
            continue
        # 基类成员任意对象都有；文档里存在但不在该类里的放行，
        # 只拦“所有脚本类里都找不到”的名字，避免把文档滞后当成错误
        if method in BASE_METHODS or method in CLASS_MEMBERS.get(cls, frozenset()):
            continue
        if cls == "WsfComm" and method not in CLASS_MEMBERS["WsfComm"]:
            problems.append(f"{name}.{method}() 在 WsfComm 上不存在")
            continue
        if method in ALL_METHODS:
            continue
        problems.append(f"{name}.{method}() 在 {cls} 及基类上都不存在")
    return sorted(set(problems))


def _platform_names(platform) -> list[str]:
    """平台在工程里实际的实例名（多平台会展开成 `名称_1 … 名称_N`）。"""
    return instance_names(platform)


def _known_instance_names(laydown: Laydown) -> set[str]:
    return {
        name for platform in laydown.platforms for name in _platform_names(platform)
    }


def _single_instance_alias_map(laydown: Laydown) -> dict[str, str]:
    """单实例平台的 `<原名>_1` 别名 → 原名；多实例/已存在真实实例不进入映射。"""
    known = _known_instance_names(laydown)
    aliases: dict[str, str] = {}
    for platform in laydown.platforms:
        names = _platform_names(platform)
        if len(names) != 1 or names[0] != platform.name:
            continue
        canonical = names[0]
        alias = f"{canonical}_1"
        if alias not in known:
            aliases[alias] = canonical
    return aliases


def normalize_single_instance_aliases(
    text: str, laydown: Laydown
) -> tuple[str, list[tuple[str, str]]]:
    """确定性纠正单实例平台的 `_1` 误写，只改块头与 FindPlatform 精确引用。

    仅当 `X_1` 不是场景已知实例名、而 `X` 是 count==1 的真实单实例平台时生效；
    多实例平台、未声明平台、普通变量/自由字符串一律不动。
    """
    aliases = _single_instance_alias_map(laydown)
    if not aliases:
        return text, []
    applied: dict[str, str] = {}

    def _edit_repl(match: re.Match) -> str:
        name = match.group(2)
        if name not in aliases:
            return match.group(0)
        applied[name] = aliases[name]
        return match.group(1) + aliases[name]

    def _find_repl(match: re.Match) -> str:
        name = match.group(3)
        if name not in aliases:
            return match.group(0)
        applied[name] = aliases[name]
        quote = match.group(2)
        return f"{match.group(1)}{quote}{aliases[name]}{quote}{match.group(4)}"

    normalized = _EDIT_PLATFORM_LINE_RE.sub(_edit_repl, text)
    normalized = _FIND_PLATFORM_CALL_RE.sub(_find_repl, normalized)
    return normalized, sorted(applied.items())


def platform_slots(laydown: Laydown) -> dict[str, dict[str, set[str]]]:
    """返回每个平台实例在 Stage A 实际挂载的传感器、武器与通信槽位名集合。"""
    slots: dict[str, dict[str, set[str]]] = {}
    for platform in laydown.platforms:
        eq = set(platform.equipment)
        sensors = {item for item in _SENSOR_SLOTS if item in eq}
        if platform.domain == "space" and not sensors:
            sensors.add("eoir")
        weapons = {item for item in _WEAPON_SLOTS if item in eq}
        comms = {"datalink"} if ("comm" in eq or platform.commander) else set()
        for inst in _platform_names(platform):
            slots[inst] = {
                "sensors": set(sensors),
                "weapons": set(weapons),
                "comms": set(comms),
            }
    return slots


def _platform_catalog(laydown: Laydown) -> str:
    """把态势层的平台清单写成模型能直接引用的文本（含真实挂载槽位）。"""
    slots_map = platform_slots(laydown)
    lines = []
    for platform in laydown.platforms:
        equipment = "、".join(platform.equipment) or "无装备"
        names = _platform_names(platform)
        sample = slots_map.get(names[0], {}) if names else {}
        s_txt = ",".join(sorted(sample.get("sensors", set()))) or "none"
        w_txt = ",".join(sorted(sample.get("weapons", set()))) or "none"
        c_txt = ",".join(sorted(sample.get("comms", set()))) or "none"
        lines.append(
            f"- {' / '.join(names)}（{platform.side}，{platform.domain}，{equipment}；"
            f"sensors=[{s_txt}], weapons=[{w_txt}], comms=[{c_txt}]）"
        )
    return "\n".join(lines)


def _reference_hits(requirement: str) -> str:
    """检索行为相关的真实 WSF_SCRIPT_PROCESSOR 语法范例，作为 L3 写法参考。"""
    hits: list[dict] = []
    try:
        from afsim_lg.rag.provider import lexical_search, search

        try:
            hits = search(f"{requirement} WSF_SCRIPT_PROCESSOR on_update", k=3)
        except Exception:  # noqa: BLE001 - 向量检索不可用时降级词法检索
            hits = []
        if not hits:
            try:
                hits = lexical_search("WSF_SCRIPT_PROCESSOR on_update", k=3)
            except Exception:  # noqa: BLE001
                hits = []
    except Exception:  # noqa: BLE001 - 检索失败不该阻断生成
        return ""
    parts = [
        f"[{hit.get('path') or hit.get('metadata', {}).get('path', '')}]\n"
        f"{(hit.get('text') or hit.get('document', ''))[:800]}"
        for hit in hits[:3]
        if (hit.get("text") or hit.get("document"))
    ]
    return "\n\n".join(parts)


_EDIT_BLOCK_RE = re.compile(
    r"(?mis)^[ \t]*edit[ \t]+platform[ \t]+(\S+)[^\n]*\n(.*?)^[ \t]*end_platform[ \t]*$"
)
_ADD_SLOT_RE = re.compile(
    r"(?mi)^[ \t]*add[ \t]+(sensor|weapon|comm)[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b"
)
_SLOT_REF_RE = re.compile(
    r'\bPLATFORM\.(Sensor|Weapon|Comm)\s*\(\s*"([^"]+)"\s*\)'
)
_FIND_PLAT_COMM_RE = re.compile(
    r'WsfSimulation\.FindPlatform\(\s*"([^"]+)"\s*\)\s*\.Comm\(\s*"([^"]+)"\s*\)'
)
_FIND_PLAT_VAR_RE = re.compile(
    r'\bWsfPlatform\s+([a-z_][A-Za-z0-9_]*)\s*=\s*WsfSimulation\.FindPlatform\(\s*"([^"]+)"\s*\)'
)


def _slot_problems(text: str, laydown: Laydown) -> list[str]:
    """校验 edit 块引用的 Sensor/Weapon/Comm 槽位在对应平台上真实存在。"""
    slots_map = platform_slots(laydown)
    problems: list[str] = []
    family_key = {"Sensor": "sensors", "Weapon": "weapons", "Comm": "comms"}
    add_family_key = {"sensor": "sensors", "weapon": "weapons", "comm": "comms"}
    for match in _EDIT_BLOCK_RE.finditer(text):
        plat_name, body = match.group(1), match.group(2)
        base_slots = slots_map.get(plat_name)
        if base_slots is None:
            continue
        local_slots = {k: set(v) for k, v in base_slots.items()}
        for add_m in _ADD_SLOT_RE.finditer(body):
            local_slots[add_family_key[add_m.group(1).lower()]].add(add_m.group(2))
        for ref_m in _SLOT_REF_RE.finditer(body):
            kind, slot_name = ref_m.group(1), ref_m.group(2)
            allowed = local_slots[family_key[kind]]
            if slot_name not in allowed:
                problems.append(
                    f"{plat_name} 引用了未挂载的 {kind} 槽位 {slot_name!r}（可用：{','.join(sorted(allowed)) or 'none'}）"
                )
        plat_vars = {m.group(1): m.group(2) for m in _FIND_PLAT_VAR_RE.finditer(body)}
        for comm_m in _FIND_PLAT_COMM_RE.finditer(body):
            target_plat, slot_name = comm_m.group(1), comm_m.group(2)
            target_slots = slots_map.get(target_plat)
            if target_slots is not None and slot_name not in target_slots["comms"]:
                problems.append(
                    f"{target_plat} 未挂载 Comm 槽位 {slot_name!r}"
                )
        for var_name, target_plat in plat_vars.items():
            target_slots = slots_map.get(target_plat)
            if target_slots is None:
                continue
            for m in re.finditer(rf'\b{re.escape(var_name)}\.Comm\(\s*"([^"]+)"\s*\)', body):
                slot_name = m.group(1)
                if slot_name not in target_slots["comms"]:
                    problems.append(
                        f"{target_plat} 未挂载 Comm 槽位 {slot_name!r}"
                    )
    return sorted(set(problems))


# 脚本区起始 token：区内是 WSF 脚本语法，不按 AFSIM 配置命令校验
_SCRIPT_STARTERS = frozenset(
    {"script", "execute", "on_update", "on_message", "on_initialize", "script_variables"}
)
# 设备槽位/组件种类词：出现在配置区首位且无 add/edit 前缀即裸命令（如模型写出光杆 `radar`）
_BARE_SLOT_WORDS = frozenset(
    {"sensor", "processor", "comm", "weapon", "mover", "datalink", "track_proc", "shooter"}
    | set(_SENSOR_SLOTS)
    | set(_WEAPON_SLOTS)
)
# edit platform 顶层可开启的组件 kind（add/edit 后白名单，仅 depth==0 校验）
_EDITABLE_KINDS = frozenset({"mover", "comm", "sensor", "processor", "weapon", "fuel"})
# edit platform 顶层合法块（裸写即开启，end_<名> 配对回落）
_TOP_BLOCKS = frozenset({"route", "aux_data", "track_manager"})
# edit platform 顶层单行平台属性（不开启块）
_PLATFORM_ATTRS = frozenset({"commander", "command_chain", "side"})


def _bare_command_problems(text: str) -> list[str]:
    """拦截 edit platform 块内（脚本区外）的裸命令，按块深度配对判定。

    真实故障（L3 修复轮）：模型产出光杆 `radar` 一行，槽位/方法校验全过，
    却在 mission.exe 以 `Unknown command: radar` 浪费一整轮。规则：
    - 顶层（depth==0）：`add/edit` 后白名单 kind、`route`/`aux_data`/`track_manager`
      等合法顶层块（进入即 depth+1）、`commander`/`command_chain` 等单行属性放行；
      其余裸行（裸设备名、`set` 等伪命令）拦截；
    - 子块内（depth>=1）：`add/edit` 不再查 kind 白名单——`edit transmitter` /
      `edit receiver` / `edit mode` 等合法嵌套照常递增 depth，配对 `end_*` 回落；
      裸槽位词行（如单独一行 `radar`）仍拦截。
    脚本区（script/on_update/on_message/script_variables 等）内的自由脚本
    不在此列，仍由 PLATFORM 方法白名单与类型校验把关。
    """
    problems: list[str] = []
    in_edit = False
    depth = 0
    script_end: str | None = None
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        tok = stripped.split()[0].rstrip(";")
        if script_end is not None:
            if tok == script_end:
                script_end = None
            continue
        if tok in _SCRIPT_STARTERS or stripped.startswith("script "):
            script_end = "end_script" if tok == "script" else f"end_{tok}"
            continue
        if tok == "edit" and len(stripped.split()) > 1 and stripped.split()[1] == "platform":
            in_edit = True
            depth = 0
            continue
        if not in_edit:
            continue
        if tok == "end_platform":
            in_edit = False
            depth = 0
            continue
        parts = stripped.split()
        second = parts[1] if len(parts) > 1 else ""
        if tok.startswith("end_"):
            if depth > 0:
                depth -= 1
            else:
                problems.append(
                    f"{tok}（行 {lineno}，edit platform 内无对应开启块）"
                )
            continue
        if depth == 0:
            if tok in {"add", "edit"}:
                if second in _EDITABLE_KINDS or second in _TOP_BLOCKS:
                    depth = 1
                else:
                    problems.append(
                        f"{tok} {second}（行 {lineno}，add/edit 后须跟 mover/comm/sensor/processor/weapon 之一）"
                    )
            elif tok in _TOP_BLOCKS:
                depth = 1
            elif tok in _PLATFORM_ATTRS or tok == "delete":
                pass
            else:
                problems.append(
                    f"{tok}（行 {lineno}，edit platform 顶层须用 add/edit 引入组件或 route/aux_data 等合法顶层块）"
                )
            continue
        if tok in {"add", "edit"}:
            depth += 1
            continue
        if tok in _BARE_SLOT_WORDS:
            problems.append(
                f"{tok}（行 {lineno}，疑似裸设备名命令，须写 add {tok} 或完整配置命令）"
            )
        elif tok in {"transmitter", "receiver", "mode"}:
            depth += 1
    return problems[:3]


def check_fragment(text: str, laydown: Laydown) -> str:
    """校验行为片段是否只动已知平台、真实槽位且没有重写整个工程。

    Args:
        text: 模型给出的片段文本。
        laydown: 态势层部署结构。

    Returns:
        问题描述；通过时为空字符串。
    """
    known = _known_instance_names(laydown)
    unknown = [
        match.group(1) for match in EDIT_PLATFORM_RE.finditer(text)
        if match.group(1) not in known
    ]
    if unknown:
        unknown_names = sorted(set(unknown))
        aliases = _single_instance_alias_map(laydown)
        hints = [
            f"{name} 是单实例平台 {aliases[name]} 的 `_1` 误写，请改用 {aliases[name]}"
            for name in unknown_names
            if name in aliases
        ]
        detail = (
            f"编辑了未声明的平台：{'、'.join(unknown_names)}；"
            f"可用：{'、'.join(sorted(known))}"
        )
        return detail + ("；提示：" + "；".join(hints) if hints else "")
    unknown = sorted(
        {
            match.group(1)
            for match in PLATFORM_CALL_RE.finditer(text)
            if match.group(1) not in PLATFORM_METHODS and match.group(1) not in BASE_METHODS
        }
    )
    if unknown:
        return "PLATFORM 上调用了不存在的方法：" + "、".join(unknown)
    typed = _typed_call_problems(text)
    if typed:
        return "方法不属于所声明的类：" + "；".join(typed)
    for block in FORBIDDEN_BLOCKS:
        if block in text:
            return f"片段里出现了 {block.strip()}，行为层不允许重写工程"
    if not EDIT_PLATFORM_RE.search(text):
        return "片段里没有任何 edit platform 块"
    slot_errs = _slot_problems(text, laydown)
    if slot_errs:
        return "引用了不存在的设备槽位：" + "；".join(slot_errs)
    bare_errs = _bare_command_problems(text)
    if bare_errs:
        return "片段含裸命令（引擎会报 Unknown command）：" + "；".join(bare_errs)
    return ""


def generate_behavior(
    requirement: str, laydown: Laydown, *, gateway: ModelGateway | None = None
) -> tuple[str, str]:
    """生成行为片段，校验失败时带着原因重试。

    Args:
        requirement: 用户原始需求。
        laydown: 已确定的部署结构。
        gateway: 可选模型网关；默认按配置选择（支持 AFSIM_BEHAVIOR_LLM_MODEL）。

    Returns:
        片段文本与错误信息；成功时错误为空字符串。
    """
    catalog = _platform_catalog(laydown)
    references = _reference_hits(requirement)
    model = gateway or get_gateway(for_behavior=True)
    prompt = (
        f"【可用平台与真实槽位】\n{catalog}\n\n"
        f"【用户需求】\n{requirement}\n\n"
        + (f"【语法参考】\n{references}\n\n" if references else "")
        + "请只输出 edit platform 片段。"
    )
    error = ""
    for _ in range(3):
        try:
            text = model.text(
                BEHAVIOR_SYSTEM + (f"\n上一次校验失败：{error}" if error else ""),
                prompt,
            )
        except NON_RETRYABLE_MODEL_ERRORS as exc:
            return "", exc.safe_summary()
        except Exception as exc:  # noqa: BLE001 - 生成失败按重试处理
            error = str(exc)[:300]
            continue
        text = _strip_code_fence(text)
        text, _aliases = normalize_single_instance_aliases(text, laydown)
        problem = check_fragment(text, laydown)
        if not problem:
            builtin_errs = fragment_errors(text)
            if not builtin_errs:
                return text, ""
            problem = "；".join(builtin_errs)
        error = problem
    return "", error


def _strip_code_fence(text: str) -> str:
    """去掉模型偶尔包上的 ``` 代码块围栏。"""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = [line for line in stripped.splitlines() if not line.strip().startswith("```")]
    return "\n".join(lines).strip()


def merge(main_text: str, fragment: str) -> str:
    """把行为片段插到 event_output 之前，保持输出段仍在文件尾部。"""
    if not fragment.strip():
        return main_text
    marker = "event_output"
    index = main_text.find(marker)
    if index < 0:
        return main_text.rstrip() + "\n\n" + fragment + "\n"
    return (
        main_text[:index].rstrip()
        + "\n\n"
        + fragment.strip()
        + "\n\n"
        + main_text[index:]
    )


def fragment_errors(fragment: str) -> list[str]:
    """对片段做内置类型检查，复用静态检查里最相关的一项。"""
    return check_builtin_types({"behavior.txt": fragment})


def describe(laydown: Laydown, fragment: str) -> dict:
    """生成一份便于留痕的行为层摘要。"""
    platforms = sorted({m.group(1) for m in EDIT_PLATFORM_RE.finditer(fragment)})
    return {
        "edited_platforms": platforms,
        "fragment_chars": len(fragment),
        "laydown_platforms": [p.name for p in laydown.platforms],
    }


__all__ = [
    "generate_behavior",
    "check_fragment",
    "merge",
    "describe",
    "fragment_errors",
    "platform_slots",
    "normalize_single_instance_aliases",
]
