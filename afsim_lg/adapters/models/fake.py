"""离线模型替身；按调用顺序返回预设结果。"""

from collections import deque
from typing import Any

from pydantic import BaseModel

from afsim_lg.ports.model import (
    ModelEmptyResponseError,
    ModelGateway,
    ModelOutputError,
    ModelProfile,
    decode_json_object,
)


class FakeGateway:
    """记录调用并回放结构化或文本输出，不访问网络。"""

    def __init__(
        self,
        *,
        structured: list[Any] | None = None,
        text: list[Any] | None = None,
        profile: ModelProfile | None = None,
    ):
        self.profile = profile or ModelProfile()
        self._structured = deque(structured or [])
        self._text = deque(text or [])
        self.structured_calls: list[dict[str, Any]] = []
        self.text_calls: list[dict[str, Any]] = []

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
        self.structured_calls.append(
            {
                "system": system,
                "user": user,
                "schema": schema,
                "temperature": temperature,
                "num_ctx": num_ctx,
                "num_predict": num_predict,
                "timeout": timeout,
            }
        )
        if not self._structured:
            raise ModelOutputError("FakeGateway structured responses exhausted")
        response = self._structured.popleft()
        if isinstance(response, BaseModel):
            return response.model_dump()
        if isinstance(response, str):
            if not response.strip():
                raise ModelEmptyResponseError("empty response from model")
            return decode_json_object(response)
        if isinstance(response, dict):
            return response
        if isinstance(response, BaseException):
            raise response
        raise ModelOutputError("top-level JSON value must be an object")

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
        self.text_calls.append(
            {
                "system": system,
                "user": user,
                "temperature": temperature,
                "num_ctx": num_ctx,
                "num_predict": num_predict,
                "timeout": timeout,
            }
        )
        if not self._text:
            raise ModelOutputError("FakeGateway text responses exhausted")
        response = self._text.popleft()
        if isinstance(response, BaseException):
            raise response
        if not isinstance(response, str):
            raise ModelOutputError("FakeGateway text response must be a string")
        if not response.strip():
            raise ModelEmptyResponseError("empty response from model")
        return response
