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

    def __init__(self, profile: ModelProfile, *, model: str | None = None):
        self._profile = profile
        self._model = model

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
        kwargs: dict[str, Any] = {
            "json_mode": True,
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "timeout": timeout,
        }
        if self._model:
            kwargs["model"] = self._model
        raw = chat(system, user, **kwargs)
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
        kwargs: dict[str, Any] = {
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "timeout": timeout,
        }
        if self._model:
            kwargs["model"] = self._model
        return chat(system, user, **kwargs)


def get_gateway(*, for_behavior: bool = False) -> ModelGateway:
    """按配置选择网关；未知配置直接报错，不静默改变调用路径。"""
    settings = get_settings()
    profile = ModelProfile(
        native_json_schema=settings.native_json_schema,
        max_context_tokens=8192,
        deterministic_seed=False,
    )
    override_model = (
        settings.behavior_llm_model
        if for_behavior and settings.behavior_llm_model and settings.behavior_llm_model != settings.llm_model
        else None
    )
    if settings.model_backend == "legacy":
        return LegacyGateway(
            profile.model_copy(update={"native_json_schema": False}),
            model=override_model,
        )
    if settings.model_backend != "ollama":
        raise ValueError(f"未知 AFSIM_MODEL：{settings.model_backend}")
    from afsim_lg.adapters.models.ollama import OllamaGateway

    return OllamaGateway(profile, model=override_model)
