"""模型网关选择。"""

from __future__ import annotations

from typing import Any

from afsim_lg.config import Settings, get_settings
from afsim_lg.ports.model import (
    ModelConfigError,
    ModelGateway,
    ModelProfile,
)


def get_gateway(
    *,
    for_behavior: bool = False,
    settings: Settings | None = None,
    structured: list[Any] | None = None,
    text: list[Any] | None = None,
) -> ModelGateway:
    """按配置选择网关；未知配置直接报错，不静默改变调用路径。"""
    explicit_settings = settings is not None
    current = settings if settings is not None else get_settings()
    profile = ModelProfile(
        native_json_schema=current.native_json_schema,
        max_context_tokens=8192,
        deterministic_seed=False,
    )
    backend = (current.model_backend or "").strip().lower()
    if backend == "ollama":
        override_model = (
            current.behavior_llm_model
            if for_behavior
            and current.behavior_llm_model
            and current.behavior_llm_model != current.llm_model
            else None
        )
        from afsim_lg.adapters.models.ollama import OllamaGateway

        return OllamaGateway(
            profile,
            model=override_model,
            settings=current if explicit_settings else None,
        )
    if backend == "fake":
        from afsim_lg.adapters.models.fake import FakeGateway

        return FakeGateway(structured=structured, text=text, profile=profile)
    raise ModelConfigError(f"未知 AFSIM_MODEL：{current.model_backend}")


create_gateway = get_gateway
