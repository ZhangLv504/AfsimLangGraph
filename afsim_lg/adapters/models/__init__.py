"""模型网关选择与旧调用回退。"""

from typing import Any

from pydantic import BaseModel

from afsim_lg.config import get_settings
from afsim_lg.llm import chat
from afsim_lg.ports.model import (
    ModelGateway,
    ModelProfile,
    decode_json_object,
)


class LegacyGateway:
    """回退路径：保持旧 chat 调用与普通 JSON 模式。"""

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


def get_gateway() -> ModelGateway:
    """按配置选择网关；未知配置直接报错，不静默改变调用路径。"""
    settings = get_settings()
    profile = ModelProfile(
        native_json_schema=settings.native_json_schema,
        max_context_tokens=8192,
        deterministic_seed=False,
    )
    if settings.model_backend == "legacy":
        return LegacyGateway(profile.model_copy(update={"native_json_schema": False}))
    if settings.model_backend != "ollama":
        raise ValueError(f"未知 AFSIM_MODEL：{settings.model_backend}")
    from afsim_lg.adapters.models.ollama import OllamaGateway

    return OllamaGateway(profile)
