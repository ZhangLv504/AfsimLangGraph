"""模型端口、能力分支与离线重试测试。"""

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from afsim_lg.adapters import models
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.adapters.models.ollama import OllamaGateway
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown import behavior
from afsim_lg.laydown.schema import Laydown, PlatformSpec
from afsim_lg.llm import LLMError, chat
from afsim_lg.ports.model import ModelOutputError, ModelProfile, decode_json_object


def laydown_payload() -> dict:
    return {
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "role": "fighter",
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}
                ],
            }
        ]
    }


def make_laydown() -> Laydown:
    return Laydown(platforms=[PlatformSpec(name="red_fighter", side="red", role="fighter")])


def test_fake_gateway_parses_without_ollama():
    gateway = FakeGateway(structured=[laydown_payload()])

    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert [platform.name for platform in laydown.platforms] == ["red_fighter"]
    assert len(gateway.structured_calls) == 1
    assert gateway.structured_calls[0]["schema"] is Laydown
    assert gateway.structured_calls[0]["temperature"] == 0.2


@pytest.mark.parametrize("first", ["not-json", "[]", {"platforms": [{"side": "bogus"}]}])
def test_parse_laydown_keeps_three_attempt_budget(first):
    gateway = FakeGateway(structured=[first, laydown_payload()])

    requirement = "红方战斗机巡逻"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert laydown.platforms
    assert len(gateway.structured_calls) == 2
    assert "上一次校验失败" in gateway.structured_calls[1]["system"]


def test_parse_laydown_stops_after_three_failures():
    gateway = FakeGateway(structured=["not-json", "not-json", "not-json"])

    requirement = "红方战斗机巡逻"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert not laydown.platforms
    assert "Expecting value" in error
    assert len(gateway.structured_calls) == 3


def test_behavior_uses_text_port_and_retries_validation(monkeypatch):
    monkeypatch.setattr(behavior, "_reference_hits", lambda requirement: "")
    fragment = (
        "edit platform red_fighter\n"
        "   add processor p WSF_SCRIPT_PROCESSOR\n"
        "   end_processor\n"
        "end_platform"
    )
    gateway = FakeGateway(text=["not a fragment", fragment])

    text, error = behavior.generate_behavior("红方发现目标后发射", make_laydown(), gateway=gateway)

    assert error == ""
    assert text == fragment
    assert len(gateway.text_calls) == 2
    assert "上一次校验失败" in gateway.text_calls[1]["system"]


class SimpleModel(BaseModel):
    ok: bool = True


@pytest.mark.parametrize(
    ("native", "expected"),
    [(True, SimpleModel.model_json_schema()), (False, None)],
)
def test_ollama_gateway_selects_schema_mode(monkeypatch, native, expected):
    calls = []

    def fake_chat(system, user, **kwargs):
        calls.append(kwargs)
        return '{"ok": true}'

    monkeypatch.setattr("afsim_lg.adapters.models.ollama.chat", fake_chat)
    gateway = OllamaGateway(ModelProfile(native_json_schema=native))

    result = gateway.structured("system", "user", schema=SimpleModel)

    assert result == {"ok": True}
    assert calls[0]["json_mode"] is True
    assert calls[0]["json_schema"] == expected
    assert calls[0]["temperature"] == 0.2


def test_ollama_gateway_uses_v1_input_schema_for_laydown(monkeypatch):
    calls = []

    def fake_chat(system, user, **kwargs):
        calls.append(kwargs)
        return '{"platforms": []}'

    monkeypatch.setattr("afsim_lg.adapters.models.ollama.chat", fake_chat)
    gateway = OllamaGateway(ModelProfile(native_json_schema=True))

    result = gateway.structured("system", "user", schema=Laydown)

    assert result == {"platforms": []}
    assert calls[0]["json_schema"] == Laydown.model_input_json_schema()
    assert "groups" not in calls[0]["json_schema"]["properties"]


def test_legacy_gateway_calls_chat_without_schema(monkeypatch):
    calls = []

    def fake_chat(system, user, **kwargs):
        calls.append(kwargs)
        return '{"ok": true}'

    monkeypatch.setattr(models, "chat", fake_chat)
    gateway = models.LegacyGateway(ModelProfile(native_json_schema=True))

    assert gateway.structured("system", "user", schema=Laydown) == {"ok": True}
    assert calls[0]["json_mode"] is True
    assert "json_schema" not in calls[0]


def test_gateway_selection_honors_legacy_switch(monkeypatch):
    monkeypatch.setattr(
        models,
        "get_settings",
        lambda: SimpleNamespace(model_backend="legacy", native_json_schema=True),
    )

    gateway = models.get_gateway()

    assert isinstance(gateway, models.LegacyGateway)
    assert gateway.profile.native_json_schema is False


def test_default_gateway_uses_plain_json(monkeypatch):
    monkeypatch.delenv("AFSIM_MODEL", raising=False)
    monkeypatch.delenv("AFSIM_NATIVE_JSON_SCHEMA", raising=False)
    get_settings.cache_clear()
    try:
        gateway = models.get_gateway()
        assert isinstance(gateway, OllamaGateway)
        assert gateway.profile.native_json_schema is False
    finally:
        get_settings.cache_clear()


def test_decode_json_object_rejects_non_object():
    with pytest.raises(ModelOutputError):
        decode_json_object("[]")
    with pytest.raises(ModelOutputError):
        decode_json_object("not-json")


def test_chat_sends_native_schema_and_keeps_sampling(monkeypatch):
    requests = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, json):
            requests.append((url, json))
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"message": {"content": '{"ok": true}'}},
            )

    monkeypatch.setattr("afsim_lg.llm.httpx.Client", FakeClient)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}

    result = chat("system", "user", json_mode=True, json_schema=schema)

    assert result == '{"ok": true}'
    assert requests[0][0] == "/api/chat"
    assert requests[0][1]["format"] == schema
    assert requests[0][1]["options"]["temperature"] == 0.2
    assert requests[0][1]["stream"] is False


def test_chat_rejects_empty_response(monkeypatch):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, json):
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {"message": {"content": "  "}},
            )

    monkeypatch.setattr("afsim_lg.llm.httpx.Client", FakeClient)

    with pytest.raises(LLMError):
        chat("system", "user")
