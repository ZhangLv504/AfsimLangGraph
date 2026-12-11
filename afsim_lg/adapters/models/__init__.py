"""模型网关选择。"""

from afsim_lg.config import get_settings
from afsim_lg.ports.model import (
    ModelGateway,
    ModelProfile,
)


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
    if settings.model_backend != "ollama":
        raise ValueError(f"未知 AFSIM_MODEL：{settings.model_backend}")
    from afsim_lg.adapters.models.ollama import OllamaGateway

    return OllamaGateway(profile, model=override_model)
