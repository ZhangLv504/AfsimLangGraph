"""单文件 AFSIM 序列化。"""

from afsim_lg.afsim_ir.nodes import GeneratedFiles, Scenario
from afsim_lg.afsim_ir.serialize_common import generated_files


def serialize_single(ir: Scenario) -> GeneratedFiles:
    return generated_files({"main.txt": "\n".join(ir.main_lines)}, ir)
