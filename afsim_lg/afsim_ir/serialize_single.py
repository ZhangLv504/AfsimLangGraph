"""单文件 AFSIM 序列化。"""

from afsim_lg.afsim_ir.nodes import GeneratedFiles, Scenario


def serialize_single(ir: Scenario) -> GeneratedFiles:
    return GeneratedFiles({"main.txt": "\n".join(ir.main_lines)}, ir)
