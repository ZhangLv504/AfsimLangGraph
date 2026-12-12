"""三层蓝图序列化。"""

from afsim_lg.afsim_ir.nodes import GeneratedFiles, Scenario
from afsim_lg.afsim_ir.serialize_common import generated_files


def serialize_blueprint(ir: Scenario) -> GeneratedFiles:
    return generated_files({item.name: item.text for item in ir.files}, ir)
