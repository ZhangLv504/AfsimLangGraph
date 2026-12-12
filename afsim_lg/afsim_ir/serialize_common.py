"""两种序列化器共用的文件映射构造。

单文件与蓝图共用同一份 `GeneratedFiles` 语义：键是相对运行目录的文件名，值是
UTF-8 文本，同时携带生成它的 IR。两种格式各自的文件布局仍由
`serialize_single` / `serialize_blueprint` 决定，本模块只固定构造方式。

不做更深一层的节点提取：单文件 IR 由 `Laydown` 直接构造，蓝图 IR 由
`_compose_legacy` 的文本解析得到，两者没有可无损互换的对应关系。
"""

from __future__ import annotations

from collections.abc import Mapping

from afsim_lg.afsim_ir.nodes import GeneratedFiles, Scenario


def generated_files(files: Mapping[str, str], ir: Scenario) -> GeneratedFiles:
    """把文件映射与 IR 绑定成生成结果；映射会被复制，调用方后续改动不影响结果。"""
    return GeneratedFiles(dict(files), ir)
