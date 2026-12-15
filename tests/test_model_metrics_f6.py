"""F6 复核补测：模型调用指标（token/耗时/done_reason）的采集与落盘口径。

覆盖三条易退化路径：
1. `llm._timing_metrics` 的字段映射（纳秒→秒、token 计数、done_reason）；
2. 输出被 `num_predict` 截断或回复为空时，指标仍必须落盘（不能因抛错而丢留痕）；
3. 总预算耗尽、请求未真正发出时，不得继承上一次调用的 `last_metrics`。
"""

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from afsim_lg.adapters.models.ollama import OllamaGateway
from afsim_lg.laydown.schema import Laydown
from afsim_lg.llm import LLMError, _timing_metrics, chat
from afsim_lg.ports.model import (
    InstrumentedGateway,
    ModelCallRecorder,
    ModelOutputError,
    ModelProfile,
    ModelTimeoutError,
)

OLLAMA_BODY = {
    "load_duration": 2_629_000_000,
    "prompt_eval_duration": 2_275_000_000,
    "eval_duration": 38_002_000_000,
    "total_duration": 43_156_000_000,
    "prompt_eval_count": 5316,
    "eval_count": 2113,
    "done_reason": "stop",
}

OLLAMA_METRICS = {
    "load_sec": 2.629,
    "prompt_sec": 2.275,
    "output_sec": 38.002,
    "total_sec": 43.156,
    "prompt_tokens": 5316,
    "output_tokens": 2113,
    "done_reason": "stop",
}


class _StubGateway:
    """可注入指标与异常的最小网关替身，用来验证装指标的一端。"""

    profile = ModelProfile()

    def __init__(self, *, metrics: dict | None = None, payload: dict | None = None):
        self.last_metrics = dict(metrics or {})
        self._payload = {"ok": True} if payload is None else payload
        self.calls = 0

    def structured(self, system, user, *, schema, temperature=0.2, num_ctx=8192,
                   num_predict=4096, timeout=600):
        self.calls += 1
        return dict(self._payload)

    def text(self, system, user, *, temperature=0.2, num_ctx=8192,
             num_predict=4096, timeout=600):
        self.calls += 1
        return "ok"


def _fake_client(monkeypatch, body: dict) -> None:
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, json):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr("afsim_lg.llm.httpx.Client", FakeClient)


def test_timing_metrics_maps_nanoseconds_and_counts():
    assert _timing_metrics(OLLAMA_BODY) == OLLAMA_METRICS


def test_timing_metrics_skips_missing_and_wrong_typed_fields():
    """缺字段、布尔值、字符串都不得伪造出指标。"""
    body = {"eval_duration": 0, "eval_count": True, "prompt_eval_count": "5316"}

    assert _timing_metrics(body) == {"output_sec": 0.0}


def test_chat_reports_metrics_on_truncated_output(monkeypatch):
    """P2-02：截断失败时也要留下 done_reason / output_tokens / output_sec。"""
    body = dict(OLLAMA_BODY, message={"content": '{"platforms":'}, done_reason="length")
    _fake_client(monkeypatch, body)
    metrics: dict = {}

    with pytest.raises(ModelOutputError) as caught:
        chat("system", "user", json_mode=True, metrics=metrics)

    assert caught.value.truncated is True
    assert metrics["done_reason"] == "length"
    assert metrics["output_tokens"] == 2113
    assert metrics["output_sec"] == 38.002


def test_chat_reports_metrics_on_empty_reply(monkeypatch):
    """空回复同样不能丢指标：这类失败正好需要看是否触顶。"""
    _fake_client(monkeypatch, dict(OLLAMA_BODY, message={"content": "  "}))
    metrics: dict = {}

    with pytest.raises(LLMError):
        chat("system", "user", metrics=metrics)

    assert metrics["output_tokens"] == 2113
    assert metrics["done_reason"] == "stop"


def test_chat_leaves_metrics_untouched_without_sink(monkeypatch):
    """不给 metrics 时 chat 不额外做事，返回值口径不变。"""
    _fake_client(monkeypatch, dict(OLLAMA_BODY, message={"content": '{"ok": true}'}))

    assert chat("system", "user", json_mode=True) == '{"ok": true}'


def test_ollama_gateway_publishes_last_metrics_per_call(monkeypatch):
    seen: list = []

    def fake_chat(system, user, **kwargs):
        seen.append(kwargs.get("metrics"))
        if kwargs.get("metrics") is not None:
            kwargs["metrics"].update(OLLAMA_METRICS)
        return '{"ok": true}'

    monkeypatch.setattr("afsim_lg.adapters.models.ollama.chat", fake_chat)
    gateway = OllamaGateway(ModelProfile())

    gateway.structured("system", "user", schema=Laydown)

    assert seen and isinstance(seen[0], dict)
    assert gateway.last_metrics == OLLAMA_METRICS


def test_instrumented_gateway_records_metrics_once():
    """指标落到调用记录后即刻清空，避免下一次调用误读。"""
    inner = _StubGateway(metrics=OLLAMA_METRICS)
    recorder = ModelCallRecorder("run-metrics")
    gateway = InstrumentedGateway(inner, recorder, stage="parse_laydown")

    gateway.structured("system", "user", schema=Laydown)

    record = recorder.snapshot()[0]
    assert record.ok is True
    assert record.metrics == OLLAMA_METRICS
    assert inner.last_metrics == {}


def test_budget_exhausted_call_does_not_inherit_previous_metrics():
    """P2-01：预算耗尽时请求未发出，记录里不能出现上一次的 token 消耗。"""
    inner = _StubGateway(metrics=OLLAMA_METRICS)
    recorder = ModelCallRecorder("run-budget", budget_sec=-1)
    gateway = InstrumentedGateway(inner, recorder, stage="parse_laydown")

    with pytest.raises(ModelTimeoutError):
        gateway.structured("system", "user", schema=Laydown)

    record = recorder.snapshot()[0]
    assert record.ok is False
    assert record.error_category == "timeout"
    assert record.metrics == {}
    assert inner.calls == 0
    assert record.elapsed_sec >= 0.0


def test_failed_call_after_dispatch_keeps_metrics():
    """已经进到适配器的失败（例如超时）仍应带上适配器上报的指标。"""

    class _Raising(_StubGateway):
        def structured(self, system, user, **kwargs):
            self.calls += 1
            raise ModelTimeoutError("生成阶段超时")

    inner = _Raising(metrics={"output_tokens": 512, "done_reason": "length"})
    recorder = ModelCallRecorder("run-timeout")
    gateway = InstrumentedGateway(inner, recorder, stage="parse_laydown")

    with pytest.raises(ModelTimeoutError):
        gateway.structured("system", "user", schema=Laydown)

    record = recorder.snapshot()[0]
    assert record.ok is False
    assert record.metrics == {"output_tokens": 512, "done_reason": "length"}


def test_inner_metrics_tolerates_adapter_without_attribute():
    """适配器不提供 last_metrics 时按空指标处理，不抛错。"""

    class _Bare:
        profile = ModelProfile()

        def structured(self, system, user, **kwargs):
            return {"ok": True}

        def text(self, system, user, **kwargs):
            return "ok"

    recorder = ModelCallRecorder("run-bare")
    gateway = InstrumentedGateway(_Bare(), recorder, stage="parse_laydown")

    gateway.text("system", "user")

    assert recorder.snapshot()[0].metrics == {}