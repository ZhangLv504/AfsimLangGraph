"""Ollama 模型网关适配器。"""

from typing import Any

from pydantic import BaseModel

from afsim_lg.llm import chat
from afsim_lg.ports.model import ModelGateway, ModelProfile, decode_json_object


class OllamaGateway:
    """按模型能力选择 JSON Schema 或普通 JSON 模式。"""

    def __init__(self, profile: ModelProfile):
        self._profile = profile

    @property
    def profile(self) -> ModelProfile:
        return self._profile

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
    ) -> dict[str, Any]:
        raw = chat(
            system,
            user,
            json_mode=True,
            json_schema=(
                schema.model_input_json_schema()
                if hasattr(schema, "model_input_json_schema")
                else schema.model_json_schema()
            ) if self._profile.native_json_schema else None,
            temperature=temperature,
            num_ctx=num_ctx,
            num_predict=num_predict,
            timeout=timeout,
        )
        return decode_json_object(raw)

    def text(
        self,
        system: str,
        user: str,
        *,
        temperature: float = 0.2,
        num_ctx: int = 8192,
        num_predict: int = 4096,
        timeout: float = 600,
    ) -> str:
        return chat(
            system,
            user,
            temperature=temperature,
            num_ctx=num_ctx,
            num_predict=num_predict,
            timeout=timeout,
        )
