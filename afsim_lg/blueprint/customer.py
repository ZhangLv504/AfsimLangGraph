"""客户组件的覆盖表：默认走预设，客户只换引用名或写差异。

覆盖表是**配置**，不是模型输出：7B 不能决定用哪部雷达，也不能往这里写 AFSIM
代码。一条配置有两种形态：

1. **整体替换**：客户给一份完整组件定义（`files`），我们只把槽位引用换成它的
   类型名，并把文件原样 include 进来。
2. **派生覆写**：客户只想改默认预设的几个参数，就写 `base` + `overrides`，
   生成 `sensor 客户雷达 默认雷达` 之后只写差异命令。实测派生会继承发射机、
   接收机与天线，覆写立即生效。

槽位只开放两处可派生：传感器类（`radar`/`eoir`/`esm`）与处理器类
（`track_proc`/`shooter`）。干扰机是“武器 + 控制器”两件套，派生会把两件套的
归属搞混，因此只支持整体替换。
"""

import json
from dataclasses import dataclass
from pathlib import Path

# 槽位 → 组件关键字（决定派生块的 `sensor`/`processor` 与 `end_` 闭合）
SLOT_KEYWORD = {
    "radar": "sensor",
    "eoir": "sensor",
    "esm": "sensor",
    "track_proc": "processor",
    "shooter": "processor",
}
# 干扰机允许整体替换，但不允许派生
SLOTS = {*SLOT_KEYWORD, "jammer"}


@dataclass(frozen=True)
class CustomerComponent:
    """一个槽位的客户覆盖配置。"""

    slot: str
    type_name: str
    # 派生基类型；为空表示客户自带完整定义
    base: str | None = None
    # 派生时追加的命令行（只写与基类型的差异）
    overrides: tuple[str, ...] = ()
    # 客户组件定义文件（相对工程根或绝对路径）
    files: tuple[str, ...] = ()
    note: str = ""

    @property
    def keyword(self) -> str | None:
        """派生块的关键字；干扰机不可派生，返回 None。"""
        return SLOT_KEYWORD.get(self.slot)

    def summary(self) -> dict:
        """写进 manifest 的精简描述。"""
        return {
            "slot": self.slot,
            "type": self.type_name,
            "base": self.base,
            "overrides": list(self.overrides),
            "files": list(self.files),
            "note": self.note,
        }


def load(path: str | Path) -> dict[str, CustomerComponent]:
    """读取客户覆盖表。

    Args:
        path: JSON 文件路径。

    Returns:
        槽位名到覆盖配置的映射；未配置时为空字典。

    Raises:
        ValueError: 文件不是合法 JSON、结构不符或槽位未知。配置错误必须早退，
            不能等到渲染出来再猜。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("客户组件配置必须是 JSON 对象：槽位 → 配置")
    table: dict[str, CustomerComponent] = {}
    for slot, item in data.items():
        if slot not in SLOTS:
            raise ValueError(
                f"未知槽位「{slot}」，可用：{'、'.join(sorted(SLOTS))}"
            )
        if not isinstance(item, dict):
            raise ValueError(f"槽位「{slot}」的配置必须是对象")
        type_name = item.get("type")
        if not isinstance(type_name, str) or not type_name.strip():
            raise ValueError(f"槽位「{slot}」缺少 type")
        base = item.get("base")
        if base is not None and not isinstance(base, str):
            raise ValueError(f"槽位「{slot}」的 base 必须是字符串")
        overrides = item.get("overrides") or []
        if not isinstance(overrides, list) or not all(
            isinstance(line, str) for line in overrides
        ):
            raise ValueError(f"槽位「{slot}」的 overrides 必须是字符串数组")
        files = item.get("files") or []
        if not isinstance(files, list) or not all(
            isinstance(name, str) for name in files
        ):
            raise ValueError(f"槽位「{slot}」的 files 必须是字符串数组")
        if base and slot not in SLOT_KEYWORD:
            raise ValueError(
                f"槽位「{slot}」不支持派生（只有传感器与处理器可以派生）"
            )
        if base and not overrides:
            raise ValueError(f"槽位「{slot}」给了 base 就要写 overrides，否则派生没有意义")
        table[slot] = CustomerComponent(
            slot=slot,
            type_name=type_name.strip(),
            base=base.strip() if base else None,
            overrides=tuple(line.strip() for line in overrides if line.strip()),
            files=tuple(name.strip() for name in files if name.strip()),
            note=str(item.get("note") or ""),
        )
    return table


def preflight(table: dict[str, CustomerComponent], root: Path) -> list[str]:
    """检查客户组件文件是否都在，避免把 Undefined 留给 mission.exe。

    Args:
        table: 覆盖表。
        root: 相对路径的解析基准（工程根）。

    Returns:
        问题描述列表；无问题时为空。
    """
    errors: list[str] = []
    for slot, item in table.items():
        for name in item.files:
            path = Path(name)
            if not path.is_absolute():
                path = root / path
            if not path.is_file():
                errors.append(f"客户组件「{slot}」的文件不存在：{name}")
        if not item.files and not item.base:
            errors.append(
                f"客户组件「{slot}」既没有 files 也没有 base，"
                f"类型 {item.type_name} 将无人定义"
            )
    return errors


__all__ = ["SLOTS", "CustomerComponent", "load", "preflight"]
