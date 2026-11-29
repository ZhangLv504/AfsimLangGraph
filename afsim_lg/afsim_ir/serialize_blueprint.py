"""三层蓝图序列化。"""

from afsim_lg.afsim_ir.nodes import GeneratedFiles, Scenario


def serialize_blueprint(ir: Scenario) -> GeneratedFiles:
    return GeneratedFiles({item.name: item.text for item in ir.files}, ir)
