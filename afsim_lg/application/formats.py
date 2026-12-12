"""正式输出格式的描述与注册：集中有效格式键，供请求校验、命令行与接口共用。

只描述“正式工程输出格式”，也就是参与生成与验收链的 `single` / `blueprint`。
查看、统计或交换用的导出器不属于这里（见 `afsim_lg.application.export`）。

本模块不依赖 `afsim_lg` 其它模块，导入它不会拉起编排与领域代码。
历史数据库读取的格式投影（含 `asset` 等旧取值）保持独立，见 `afsim_lg.db.repository`。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OutputFormatSpec:
    """一种正式输出格式的静态描述。"""

    key: str
    label: str
    description: str
    supports_customer_override: bool
    # 旧调用只传 chain 时，等价落到本格式的取值
    legacy_chain: str


OUTPUT_FORMATS: dict[str, OutputFormatSpec] = {
    "single": OutputFormatSpec(
        key="single",
        label="单文件（single）",
        description="自包含 main.txt",
        supports_customer_override=False,
        legacy_chain="laydown",
    ),
    "blueprint": OutputFormatSpec(
        key="blueprint",
        label="三层蓝图（blueprint）",
        description="globals.txt + components/*.txt + main.txt",
        supports_customer_override=True,
        legacy_chain="blueprint",
    ),
}

# 顺序即对外展示与命令行 choices 的顺序
OUTPUT_FORMAT_KEYS: tuple[str, ...] = tuple(OUTPUT_FORMATS)

DEFAULT_OUTPUT_FORMAT = "single"


def is_output_format(value: object) -> bool:
    """判断取值是否为已注册的正式输出格式。"""
    return isinstance(value, str) and value in OUTPUT_FORMATS


def format_spec(key: str) -> OutputFormatSpec:
    """取格式描述；未注册时抛 ValueError，调用方不得静默降级。"""
    spec = OUTPUT_FORMATS.get(key)
    if spec is None:
        raise ValueError(f"未知输出格式：{key}")
    return spec


def format_choices() -> list[str]:
    """命令行 choices 与接口枚举共用的有效格式键列表。"""
    return list(OUTPUT_FORMAT_KEYS)


def format_labels() -> dict[str, str]:
    """格式键到展示名的映射。"""
    return {key: spec.label for key, spec in OUTPUT_FORMATS.items()}


def format_from_chain(chain: object) -> str:
    """旧参数映射：只有 `blueprint` 链路落到蓝图格式，其余一律单文件。

    仅用于新请求与新报告的缺省推导；历史记录可能含 `asset` 等取值，
    那些由数据库读取侧独立投影，不走本函数。
    """
    return "blueprint" if str(chain or "").strip() == "blueprint" else DEFAULT_OUTPUT_FORMAT


def supports_customer_override(key: object) -> bool:
    """该格式是否接受客户组件覆盖表；未注册格式按不接受处理。"""
    spec = OUTPUT_FORMATS.get(key) if isinstance(key, str) else None
    return bool(spec and spec.supports_customer_override)
