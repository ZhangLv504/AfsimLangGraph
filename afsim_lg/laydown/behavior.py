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
from afsim_lg.laydown.render import instance_names
from afsim_lg.laydown.schema import Laydown
from afsim_lg.ports.model import ModelGateway

BEHAVIOR_SYSTEM = """你在已有 AFSIM 工程上追加行为逻辑。平台和装备都已定义好，只缺交互逻辑。

只输出若干 `edit platform <平台名>` 块，不要输出任何其他内容：

edit platform red_fighter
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
- 平台名必须与清单完全一致：清单里写 `red_fighter` 就只能写 `red_fighter`，不要自行加 `_1` 之类的序号；清单里带序号的（如 `red_fighter_1`）才是可编辑实例。
- 平台名必须是下面清单里的名字，不能新增平台，也不能编辑未列出的平台。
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
- 上报/通信：WsfComm tx = PLATFORM.Comm("comm");
  WsfPlatform rxPlat = WsfSimulation.FindPlatform("接收平台名");
  WsfComm rx = rxPlat.Comm("comm");
  WsfMessage msg = WsfMessage();
  msg.SetType("REPORT");
  tx.SendMessage(msg, rx);
  接收平台名和通信设备名必须来自下方清单，发送前确认双方都有 comm。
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


def _platform_catalog(laydown: Laydown) -> str:
    """把态势层的平台清单写成模型能直接引用的文本。"""
    lines = []
    for platform in laydown.platforms:
        equipment = "、".join(platform.equipment) or "无装备"
        names = " / ".join(_platform_names(platform))
        lines.append(
            f"- {names}（{platform.side}，{platform.domain}，{equipment}）"
        )
    return "\n".join(lines)


def _reference_hits(requirement: str) -> str:
    """检索行为相关的语法片段，作为写法的参考。

    检索栈是可选依赖，导入失败与检索失败都按“没有参考片段”处理：
    行为生成本身只依赖平台清单与脚本白名单，不该因为装不上向量库就不可用。
    """
    try:
        from afsim_lg.rag.provider import search

        hits = search(requirement, k=3)
    except Exception:  # noqa: BLE001 - 检索失败不该阻断生成
        return ""
    parts = [f"[{hit.get('path', '')}]\n{hit.get('text', '')[:800]}" for hit in hits]
    return "\n\n".join(parts)


def check_fragment(text: str, laydown: Laydown) -> str:
    """校验行为片段是否只动已知平台、且没有重写整个工程。

    Args:
        text: 模型给出的片段文本。
        laydown: 态势层部署结构。

    Returns:
        问题描述；通过时为空字符串。
    """
    known = {
        name
        for platform in laydown.platforms
        for name in _platform_names(platform)
    }
    unknown = [
        match.group(1) for match in EDIT_PLATFORM_RE.finditer(text)
        if match.group(1) not in known
    ]
    if unknown:
        return f"编辑了未声明的平台：{'、'.join(sorted(set(unknown)))}；可用：{'、'.join(sorted(known))}"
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
    return ""


def generate_behavior(
    requirement: str, laydown: Laydown, *, gateway: ModelGateway | None = None
) -> tuple[str, str]:
    """生成行为片段，校验失败时带着原因重试。

    Args:
        requirement: 用户原始需求。
        laydown: 已确定的部署结构。
        gateway: 可选模型网关；默认按配置选择。

    Returns:
        片段文本与错误信息；成功时错误为空字符串。
    """
    catalog = _platform_catalog(laydown)
    references = _reference_hits(requirement)
    model = gateway or get_gateway()
    prompt = (
        f"【可用平台】\n{catalog}\n\n"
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
        except Exception as exc:  # noqa: BLE001 - 生成失败按重试处理
            error = str(exc)[:300]
            continue
        text = _strip_code_fence(text)
        problem = check_fragment(text, laydown)
        if not problem:
            return text, ""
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
]
