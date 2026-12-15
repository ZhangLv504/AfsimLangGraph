"""模型网关端口：隔离结构化 JSON 与文本生成、统一诊断分类与调用记录。"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

_SchemaT = TypeVar("_SchemaT", bound=BaseModel)


class ModelProfile(BaseModel):
    """模型能力；只描述可用能力，不表示调用一定成功。"""

    model_config = ConfigDict(frozen=True)

    native_json_schema: bool = True
    max_context_tokens: int = 8192
    deterministic_seed: bool = False


class ModelError(RuntimeError):
    """模型调用统一异常基类；安全摘要不含凭据、连接串或请求全文。"""

    category = "model_error"

    def __init__(self, safe_message: str, *, category: str | None = None):
        self.category = category or self.category
        self.safe_message = str(safe_message)
        super().__init__(self.safe_message)

    def safe_summary(self) -> str:
        """返回面向日志与上层状态的安全诊断摘要。"""
        return f"[{self.category}] {self.safe_message}"


class ModelConfigError(ModelError, ValueError):
    """模型后端、服务地址或模型名称配置非法。"""

    category = "config_error"


class ModelConnectionError(ModelError):
    """无法连接模型服务或发生底层网络传输错误。"""

    category = "connection_error"


class ModelTimeoutError(ModelError):
    """模型请求超时或超出单次运行总时间预算。"""

    category = "timeout"


class ModelServiceError(ModelError):
    """模型服务端返回错误状态码拒绝请求。"""

    category = "service_rejected"

    def __init__(self, safe_message: str, *, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(safe_message)


class ModelEmptyResponseError(ModelError):
    """模型返回空白内容。"""

    category = "empty_response"


class ModelSchemaError(ModelError, ValueError):
    """模型输出虽为 JSON 对象，但不符合目标结构校验要求。

    `str(exc)` 保留原始校验详情，供调用方回传给模型重试；`safe_summary()`
    只给出结构名与错误数量。
    """

    category = "schema_validation"

    def __init__(self, validation_error: object, *, schema_name: str = ""):
        self.validation_error = validation_error
        self.schema_name = schema_name
        count_fn = getattr(validation_error, "error_count", None)
        count = count_fn() if callable(count_fn) else 0
        target = f" {schema_name} " if schema_name else ""
        suffix = f"（{count} 处）" if count else ""
        self.category = "schema_validation"
        self.safe_message = f"模型输出不符合{target}结构校验要求{suffix}"
        RuntimeError.__init__(self, str(validation_error))


class ModelOutputError(ModelError, ValueError):
    """模型输出不是可用的 JSON 对象；truncated 表示疑似因长度上限截断。"""

    def __init__(self, validation_error: object, *, truncated: bool = False):
        """记录原始诊断与截断标记。"""
        self.validation_error = validation_error
        self.truncated = truncated
        self.category = "truncated_output" if truncated else "invalid_json"
        self.safe_message = (
            "模型输出达到长度上限被截断" if truncated else "模型输出不是合法的 JSON 对象"
        )
        RuntimeError.__init__(
            self, f"model output is not a JSON object: {validation_error}"
        )


# 传输、服务拒绝、配置错误与空响应不由内层重试吞掉，应由调用方立即收口。
NON_RETRYABLE_MODEL_ERRORS = (
    ModelConfigError,
    ModelConnectionError,
    ModelTimeoutError,
    ModelServiceError,
    ModelEmptyResponseError,
)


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


@dataclass(frozen=True)
class ModelCallRecord:
    """单次模型调用的结构化诊断留痕（不含请求全文或凭据）。"""

    run_id: str
    stage: str
    call_index: int
    operation: str
    purpose: str
    elapsed_sec: float
    ok: bool
    error_category: str = ""
    # 预填/生成 token 与耗时（Ollama 自报）。长尾耗时是「提示太长」还是
    # 「输出太长」只能靠这组数分开，缺失时为空字典。
    metrics: dict[str, Any] = field(default_factory=dict)


class ModelCallRecorder:
    """按单次运行跟踪模型调用序号、耗时与总时间预算。"""

    def __init__(self, run_id: str = "", *, budget_sec: float | None = None) -> None:
        self.run_id = run_id
        self.budget_sec = budget_sec
        self._started = time.monotonic()
        self._lock = threading.Lock()
        self._records: list[ModelCallRecord] = []

    def remaining_timeout(self, requested: float) -> float:
        """结合总时间预算计算本次调用允许的最大超时秒数。"""
        if self.budget_sec is None:
            return requested
        remaining = self.budget_sec - (time.monotonic() - self._started)
        if remaining <= 0:
            raise ModelTimeoutError("本次运行模型总时间预算已耗尽")
        return min(requested, remaining) if requested > 0 else remaining

    def record(
        self,
        *,
        stage: str,
        operation: str,
        purpose: str,
        elapsed_sec: float,
        ok: bool,
        error_category: str = "",
        metrics: dict[str, Any] | None = None,
    ) -> ModelCallRecord:
        with self._lock:
            item = ModelCallRecord(
                run_id=self.run_id,
                stage=stage,
                call_index=len(self._records) + 1,
                operation=operation,
                purpose=purpose,
                elapsed_sec=round(max(0.0, elapsed_sec), 4),
                ok=ok,
                error_category=error_category,
                metrics=dict(metrics or {}),
            )
            self._records.append(item)
            return item

    def mark_failed(self, call_index: int, error_category: str) -> None:
        """把已记为成功的调用改记为失败（用于网关返回后才发现的结构校验失败）。"""
        with self._lock:
            pos = call_index - 1
            if 0 <= pos < len(self._records) and self._records[pos].ok:
                self._records[pos] = replace(
                    self._records[pos], ok=False, error_category=error_category
                )

    def snapshot(self) -> tuple[ModelCallRecord, ...]:
        """返回只读调用记录快照。"""
        with self._lock:
            return tuple(self._records)


class InstrumentedGateway:
    """在不改协议签名的前提下记录阶段调用并执行运行级总预算约束。"""

    def __init__(
        self,
        inner: ModelGateway,
        recorder: ModelCallRecorder,
        *,
        stage: str = "unknown",
        purpose: str = "default",
    ) -> None:
        self._inner = inner
        self._recorder = recorder
        self._stage = stage
        self._purpose = purpose
        self._last_ok_structured: int | None = None

    @property
    def profile(self) -> ModelProfile:
        return self._inner.profile

    def for_stage(self, stage: str) -> InstrumentedGateway:
        """派生绑定到指定阶段的网关视图，共享同一记录器与底层适配器。"""
        return InstrumentedGateway(
            self._inner, self._recorder, stage=stage, purpose=self._purpose
        )

    def mark_schema_failure(self) -> None:
        """调用方结构校验失败时回写最近一次结构化调用的留痕。"""
        if self._last_ok_structured is not None:
            self._recorder.mark_failed(self._last_ok_structured, ModelSchemaError.category)
            self._last_ok_structured = None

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
        t0 = time.monotonic()
        self._last_ok_structured = None
        # 只有真正进到底层适配器才读它的指标：预算耗尽时 remaining_timeout() 会
        # 先抛异常，此时适配器的 last_metrics 仍是上一次调用的值，照读会把这笔
        # 没发出去的请求记成“有 token 消耗”。
        dispatched = False
        try:
            effective_timeout = self._recorder.remaining_timeout(timeout)
            dispatched = True
            result = self._inner.structured(
                system,
                user,
                schema=schema,
                temperature=temperature,
                num_ctx=num_ctx,
                num_predict=num_predict,
                timeout=effective_timeout,
            )
        except Exception as exc:
            category = exc.category if isinstance(exc, ModelError) else type(exc).__name__
            self._recorder.record(
                stage=self._stage,
                operation="structured",
                purpose=self._purpose,
                elapsed_sec=time.monotonic() - t0,
                ok=False,
                error_category=category,
                metrics=self._inner_metrics() if dispatched else {},
            )
            raise
        item = self._recorder.record(
            stage=self._stage,
            operation="structured",
            purpose=self._purpose,
            elapsed_sec=time.monotonic() - t0,
            ok=True,
            metrics=self._inner_metrics(),
        )
        self._last_ok_structured = item.call_index
        return result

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
        t0 = time.monotonic()
        dispatched = False
        try:
            effective_timeout = self._recorder.remaining_timeout(timeout)
            dispatched = True
            result = self._inner.text(
                system,
                user,
                temperature=temperature,
                num_ctx=num_ctx,
                num_predict=num_predict,
                timeout=effective_timeout,
            )
        except Exception as exc:
            category = exc.category if isinstance(exc, ModelError) else type(exc).__name__
            self._recorder.record(
                stage=self._stage,
                operation="text",
                purpose=self._purpose,
                elapsed_sec=time.monotonic() - t0,
                ok=False,
                error_category=category,
                metrics=self._inner_metrics() if dispatched else {},
            )
            raise
        self._recorder.record(
            stage=self._stage,
            operation="text",
            purpose=self._purpose,
            elapsed_sec=time.monotonic() - t0,
            ok=True,
            metrics=self._inner_metrics(),
        )
        return result

    def _inner_metrics(self) -> dict[str, Any]:
        """取底层适配器上报的本次调用指标；取走即清空，避免下一次误读旧值。"""
        metrics = getattr(self._inner, "last_metrics", None)
        if not isinstance(metrics, dict):
            return {}
        snapshot = dict(metrics)
        try:
            self._inner.last_metrics = {}
        except AttributeError:  # 适配器把该属性设为只读时保持原样
            pass
        return snapshot


def validate_structured(
    schema: type[_SchemaT],
    payload: Any,
    *,
    gateway: object | None = None,
) -> _SchemaT:
    """按目标结构校验模型输出；失败时抛 ModelSchemaError 并回写网关调用留痕。

    ModelSchemaError 同时是 ValueError，既有按 ValueError 重试的调用方无需改动控制流。
    """
    try:
        return schema.model_validate(payload)
    except ValidationError as exc:
        mark = getattr(gateway, "mark_schema_failure", None)
        if callable(mark):
            mark()
        raise ModelSchemaError(exc, schema_name=schema.__name__) from exc


def decode_json_object(raw: str, *, truncated: bool = False) -> dict[str, Any]:
    """解码 JSON 对象；长输出的尾部错误或未闭合字符串标记为疑似截断。"""
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        tail_truncated = len(raw) >= 3000 and (
            exc.pos >= len(raw) - 16 or exc.msg.startswith("Unterminated string")
        )
        raise ModelOutputError(exc, truncated=truncated or tail_truncated) from exc
    if not isinstance(value, dict):
        raise ModelOutputError("top-level JSON value must be an object")
    return value
