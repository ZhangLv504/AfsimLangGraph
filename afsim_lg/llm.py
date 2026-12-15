"""Ollama 对话接口的薄封装（仅作为 OllamaGateway 传输层使用）。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from afsim_lg.config import Settings, get_settings
from afsim_lg.ports.model import (
    ModelConfigError,
    ModelConnectionError,
    ModelEmptyResponseError,
    ModelOutputError,
    ModelServiceError,
    ModelTimeoutError,
)


class LLMError(ModelEmptyResponseError):
    """模型返回空内容时抛出（兼容既有异常名）。"""


def chat(
    system: str,
    user: str,
    *,
    json_mode: bool = False,
    json_schema: dict | None = None,
    model: str | None = None,
    temperature: float = 0.2,
    num_ctx: int = 8192,
    num_predict: int = 4096,
    timeout: float = 600,
    settings: Settings | None = None,
    metrics: dict[str, Any] | None = None,
) -> str:
    """调用 Ollama 对话接口并返回助手文本（传输层零重试）。

    Args:
        system: 系统提示词。
        user: 用户消息。
        json_mode: 是否让 Ollama 约束输出为 JSON。
        json_schema: 非空时使用原生 JSON Schema，否则使用普通 JSON 模式。
        model: 覆盖默认模型名。
        temperature: 采样温度，结构化任务保持较低值。
        num_ctx: 上下文窗口大小。
        num_predict: 单次生成的最大 token 数。
        timeout: 请求超时秒数。
        settings: 可选独立配置快照，避免依赖进程级缓存或环境变量。
        metrics: 非空时就地写入本次调用的预填/生成计数与耗时（Ollama 自报），
            用于给长尾耗时留下可复核的口径；不改变返回值。

    Returns:
        模型回复的纯文本。

    Raises:
        ModelConfigError: 服务地址或模型名称未正确配置。
        ModelTimeoutError: 请求超时。
        ModelServiceError: 服务端返回非 2xx 状态码。
        ModelConnectionError: 无法连接服务或底层网络传输失败。
        LLMError: 模型返回空内容。
        ModelOutputError: 响应非合法 JSON 或输出达到长度上限被截断。
    """
    current = settings if settings is not None else get_settings()
    host = (current.ollama_host or "").strip()
    resolved_model = (model or current.llm_model or "").strip()
    if not host.startswith(("http://", "https://")) or not resolved_model:
        raise ModelConfigError("模型服务地址或模型名称未正确配置")

    payload = {
        "model": resolved_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        # 上限按本机 8 GB 显存设定；上下文越大，与 bge-m3 同时驻留的余量越薄
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
        },
    }
    if json_mode:
        # 让 Ollama 在采样阶段就约束为合法 JSON，减少解析失败
        payload["format"] = json_schema if json_schema is not None else "json"

    try:
        # trust_env=False：本机环境注入的 NO_PROXY 含 [::1]，httpx 解析会直接抛错；
        # retries=0：唯一重试责任方在上层，不在 HTTP 客户端叠加隐藏重试。
        with httpx.Client(
            base_url=host,
            timeout=timeout,
            trust_env=False,
            transport=httpx.HTTPTransport(retries=0),
        ) as client:
            response = client.post("/api/chat", json=payload)
            response.raise_for_status()
            body = response.json()
    except httpx.TimeoutException as exc:
        raise ModelTimeoutError("模型服务响应超时") from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else None
        suffix = f"（HTTP {status}）" if status is not None else ""
        raise ModelServiceError(f"模型服务拒绝请求{suffix}", status_code=status) from exc
    except (httpx.ConnectError, httpx.NetworkError, OSError) as exc:
        raise ModelConnectionError("无法连接模型服务") from exc
    except httpx.HTTPError as exc:
        raise ModelConnectionError("模型服务通信异常") from exc
    except ValueError as exc:
        raise ModelOutputError("invalid JSON response envelope") from exc

    if not isinstance(body, dict):
        raise ModelOutputError("invalid JSON response envelope")

    # 指标必须在任何抛错分支之前落地：输出被 num_predict 截断、或回复为空，
    # 正是最需要看 done_reason / output_tokens / output_sec 的场景。
    if metrics is not None:
        metrics.update(_timing_metrics(body))

    content = body.get("message", {}).get("content", "")
    if not isinstance(content, str) or not content.strip():
        # 空回复按调用失败处理，让上层收口而不是把它当成有效输出
        raise LLMError("empty response from model")
    if json_mode and body.get("done_reason") == "length":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            raise ModelOutputError(exc, truncated=True) from exc
    return content


def _timing_metrics(body: dict) -> dict[str, Any]:
    """把 Ollama 返回体里的计时字段整理成秒级指标（缺失即不写入）。"""
    result: dict[str, Any] = {}
    for key, target in (
        ("load_duration", "load_sec"),
        ("prompt_eval_duration", "prompt_sec"),
        ("eval_duration", "output_sec"),
        ("total_duration", "total_sec"),
    ):
        value = body.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result[target] = round(float(value) / 1e9, 3)
    for key, target in (
        ("prompt_eval_count", "prompt_tokens"),
        ("eval_count", "output_tokens"),
    ):
        value = body.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            result[target] = value
    done_reason = body.get("done_reason")
    if isinstance(done_reason, str) and done_reason:
        result["done_reason"] = done_reason
    return result
