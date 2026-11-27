"""模型网关端口：隔离结构化 JSON 与文本生成。"""

import json
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict


class ModelProfile(BaseModel):
    """模型能力；只描述可用能力，不表示调用一定成功。"""

    model_config = ConfigDict(frozen=True)

    native_json_schema: bool = True
    max_context_tokens: int = 8192
    deterministic_seed: bool = False


class ModelOutputError(ValueError):
    """模型输出不是可用的 JSON 对象。"""

    def __init__(self, validation_error: object):
        super().__init__(f"model output is not a JSON object: {validation_error}")
        self.validation_error = validation_error


class ModelGateway(Protocol):
    """应用层可见的模型接口；重试与业务校验由调用方负责。"""

    @property
    def profile(self) -> ModelProfile: ...

    def structured(
        self,
        system: str,
        user: str,
        *,
        schema: type[BaseModel],
        temperature: float = 0.2,
        num_ctx: int = 8192,
        num_predict: int = 4096,
        timeout: float = 600,
    ) -> dict[str, Any]: ...

    def text(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
        num_ctx: int = 8192,
        num_predict: int = 4096,
        timeout: float = 600,
    ) -> str: ...


def decode_json_object(raw: str) -> dict[str, Any]:
    """解码 JSON 对象；领域模型的清洗与 Pydantic 校验仍由调用方完成。"""
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelOutputError(exc) from exc
    if not isinstance(value, dict):
        raise ModelOutputError("top-level JSON value must be an object")
    return value
