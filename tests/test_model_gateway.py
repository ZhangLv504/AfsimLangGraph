"""模型端口、能力分支与离线重试测试。"""

import json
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
from afsim_lg.laydown.parse import LAYDOWN_SYSTEM, _sanitize_payload
from afsim_lg.laydown.schema import Laydown, PlatformSpec, SinglePointLaydown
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


def long_truncated_json() -> str:
    return '{"scenario":"' + "x" * 3100


def make_laydown() -> Laydown:
    return Laydown(platforms=[PlatformSpec(name="red_fighter", side="red", role="fighter")])


def test_sanitize_lifts_relative_from_route_point():
    """模型把 relative 塞进航路点时应提升到平台级，不能整份解析失败。"""
    data = {
        "platforms": [
            {
                "name": "blue_fighter",
                "side": "blue",
                "route": [
                    {
                        "relative": {
                            "anchor": "red_fighter",
                            "bearing_deg": 90,
                            "distance_km": 40,
                        },
                        "speed_kts": 420,
                    }
                ],
            }
        ]
    }

    direct = {
        "platforms": [
            {
                "name": "blue_fighter",
                "side": "blue",
                "route": [
                    {
                        "anchor": "red_fighter",
                        "bearing_deg": 90,
                        "distance_km": 40,
                    }
                ],
            }
        ]
    }

    cleaned = _sanitize_payload(data)
    platform = cleaned["platforms"][0]
    assert platform["relative"]["anchor"] == "red_fighter"
    assert platform["route"] == []

    cleaned = _sanitize_payload(direct)
    platform = cleaned["platforms"][0]
    assert platform["relative"]["anchor"] == "red_fighter"
    assert platform["route"] == []


def test_fake_gateway_parses_without_ollama():
    gateway = FakeGateway(structured=[laydown_payload()])

    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert [platform.name for platform in laydown.platforms] == ["red_fighter"]
    assert len(gateway.structured_calls) == 1
    assert gateway.structured_calls[0]["schema"] is SinglePointLaydown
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
    assert gateway.structured_calls[0]["temperature"] == 0.2
    assert gateway.structured_calls[1]["temperature"] == 0.2


def test_parse_laydown_truncation_retry_uses_concise_route_hint():
    gateway = FakeGateway(structured=[long_truncated_json(), laydown_payload()])

    requirement = "红方 1 架战斗机以 900 公里/小时速度向东飞行，第 120 秒减速"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert laydown.platforms
    assert len(gateway.structured_calls) == 2
    first, second = gateway.structured_calls
    assert "上一次校验失败" not in first["system"]
    assert first["temperature"] == 0.2
    assert second["temperature"] == 0.3
    assert "输出过长被截断" in second["system"]
    assert "只给起点和终点" in second["system"]
    assert "Expecting value" not in second["system"]


def test_parse_laydown_keeps_route_hint_after_repeated_truncation():
    gateway = FakeGateway(
        structured=[long_truncated_json(), long_truncated_json(), laydown_payload()]
    )

    requirement = "红方战斗机向东飞行"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert laydown.platforms
    assert len(gateway.structured_calls) == 3
    for call in gateway.structured_calls[1:]:
        assert call["temperature"] == 0.3
        assert "严禁按等步长密铺坐标" in call["system"]


def test_parse_laydown_preserves_truncation_diagnostic_after_three_failures():
    gateway = FakeGateway(structured=[long_truncated_json() for _ in range(3)])

    requirement = "红方战斗机向东飞行"
    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert not laydown.platforms
    assert "Unterminated string" in error
    assert "输出可能因达到上限被截断" in error
    assert len(gateway.structured_calls) == 3


def test_laydown_system_limits_route_density():
    assert "未明确列出途经点就只给起点和终点" in LAYDOWN_SYSTEM
    assert "含定时变速或延时转向时先给 2 点" in LAYDOWN_SYSTEM
    assert "严禁按等步长密铺" in LAYDOWN_SYSTEM


def test_sanitize_payload_normalizes_position_object_to_single_point_route():
    from afsim_lg.laydown.parse import _sanitize_payload

    payload = {
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "position": {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
            },
            {
                "name": "blue_fighter",
                "side": "blue",
                "position": {"lat": 30.0, "lon": 121.0, "alt_m": 8000},
                "route": [
                    {"lat": 30.0, "lon": 121.0, "alt_m": 8000, "speed_kts": 400},
                    {"lat": 30.2, "lon": 121.0, "alt_m": 8000},
                ],
            },
        ]
    }

    cleaned = _sanitize_payload(payload)

    assert "position" not in cleaned["platforms"][0]
    assert cleaned["platforms"][0]["route"] == [
        {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}
    ]
    assert "position" not in cleaned["platforms"][1]
    assert len(cleaned["platforms"][1]["route"]) == 2


def test_has_explicit_waypoints_distinguishes_multi_platform_coords_from_multi_waypoint_route():
    from afsim_lg.laydown.parse import _has_explicit_waypoints

    two_ship_req = "红方 1 艘电子侦察船在 30 度北 122 度东，蓝方 1 艘驱逐舰在 30 度北 123 度东，仿真 120 秒"
    assert _has_explicit_waypoints(two_ship_req, extract_requirement_spec(two_ship_req)[0]) is False

    waypoint_req = "红方 1 架战斗机从 30 度北 120 度东飞往 30.5 度北 120.5 度东，途经 30.2 度北 120.2 度东，仿真 240 秒"
    assert _has_explicit_waypoints(waypoint_req, extract_requirement_spec(waypoint_req)[0]) is True

    same_unit_two_pts = "红方 1 架战斗机在 30 度北 120 度东起飞后到达 30.5 度北 120.5 度东，仿真 240 秒"
    assert _has_explicit_waypoints(same_unit_two_pts, extract_requirement_spec(same_unit_two_pts)[0]) is True


def test_parse_laydown_uses_single_point_prompt_and_expands_g122_without_route_array():
    from afsim_lg.domain.rules.geometry import _point_bearing

    requirement = "红方 1 架战斗机以 900 公里/小时速度在 30 度北 120 度东空域向东飞行，第 120 秒减速到 0.8 马赫，仿真 240 秒"
    gateway = FakeGateway(
        structured=[
            {
                "scenario": "g122",
                "duration_sec": 240,
                "platforms": [
                    {
                        "name": "red_fighter",
                        "side": "red",
                        "domain": "air",
                        "role": "fighter",
                        "count": 1,
                        "equipment": ["radar", "comm"],
                        "commander": True,
                        "position": {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
                    }
                ],
            }
        ]
    )

    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert gateway.structured_calls[0]["schema"] is SinglePointLaydown
    assert '不要输出 "route" 数组' in gateway.structured_calls[0]["system"]
    route = laydown.platforms[0].route
    assert len(route) == 3
    assert route[0].speed_kts == 486.0
    assert route[1].speed_kts == 458.4
    assert route[2].speed_kts == 458.4
    assert abs(_point_bearing(route[0].lat, route[0].lon, route[1].lat, route[1].lon) - 90.0) < 1.0


def test_parse_laydown_applies_declared_count_before_semantic_check():
    requirement = "红方 4 架战斗机分 2 批进入，每批 2 架，间隔 60 秒，编队间距 3 公里，在 30 度北 120 度东空域巡逻，仿真 300 秒"
    gateway = FakeGateway(
        structured=[
            {
                "scenario": "波次编队",
                "duration_sec": 300,
                "platforms": [
                    {
                        "name": "red_fighter",
                        "side": "red",
                        "domain": "air",
                        "role": "fighter",
                        "count": 2,
                        "equipment": ["radar", "comm"],
                        "position": {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
                    }
                ],
            }
        ]
    )

    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    platform = laydown.platforms[0]
    assert platform.count == 4
    assert platform.wave_count == 2
    assert platform.wave_interval_sec == 60.0
    assert platform.spacing_km == 3.0


def test_parse_laydown_uses_multi_waypoint_prompt_when_user_provides_waypoints():
    requirement = "红方 1 架战斗机从 30 度北 120 度东飞往 30.5 度北 120.5 度东，途经 30.2 度北 120.2 度东，仿真 240 秒"
    user_route = [
        {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 450},
        {"lat": 30.2, "lon": 120.2, "alt_m": 8000},
        {"lat": 30.5, "lon": 120.5, "alt_m": 8000},
    ]
    gateway = FakeGateway(
        structured=[
            {
                "scenario": "多点航线",
                "duration_sec": 240,
                "platforms": [
                    {
                        "name": "red_fighter",
                        "side": "red",
                        "domain": "air",
                        "role": "fighter",
                        "count": 1,
                        "equipment": ["radar", "comm"],
                        "commander": True,
                        "route": user_route,
                    }
                ],
            }
        ]
    )

    laydown, error = build.parse_laydown(
        requirement, gateway=gateway, spec=extract_requirement_spec(requirement)[0]
    )

    assert error == ""
    assert gateway.structured_calls[0]["schema"] is Laydown
    assert gateway.structured_calls[0]["system"] == build.LAYDOWN_SYSTEM
    assert [(round(pt.lat, 2), round(pt.lon, 2)) for pt in laydown.platforms[0].route] == [
        (30.0, 120.0),
        (30.2, 120.2),
        (30.5, 120.5),
    ]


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


def test_ollama_gateway_native_schema_matches_single_point_and_multi_waypoint_prompts(monkeypatch):
    calls = []
    single_response = {
        "scenario": "单点巡逻",
        "duration_sec": 300,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "equipment": ["radar", "comm"],
                "commander": True,
                "position": {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420},
            }
        ],
    }
    multi_response = {
        "scenario": "多点航线",
        "duration_sec": 240,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "equipment": ["radar", "comm"],
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 450},
                    {"lat": 30.2, "lon": 120.2, "alt_m": 8000},
                    {"lat": 30.5, "lon": 120.5, "alt_m": 8000},
                ],
            }
        ],
    }
    responses = [json.dumps(single_response), json.dumps(multi_response)]

    def fake_chat(system, user, **kwargs):
        calls.append({"system": system, **kwargs})
        return responses.pop(0)

    monkeypatch.setattr("afsim_lg.adapters.models.ollama.chat", fake_chat)
    gateway = OllamaGateway(ModelProfile(native_json_schema=True))

    single_req = "红方 1 架战斗机向东飞行 200 秒"
    single_laydown, single_err = build.parse_laydown(
        single_req, gateway=gateway, spec=extract_requirement_spec(single_req)[0]
    )
    multi_req = "红方 1 架战斗机从 30 度北 120 度东飞往 30.5 度北 120.5 度东，途经 30.2 度北 120.2 度东，仿真 240 秒"
    multi_laydown, multi_err = build.parse_laydown(
        multi_req, gateway=gateway, spec=extract_requirement_spec(multi_req)[0]
    )

    assert single_err == ""
    assert multi_err == ""
    assert len(calls) == 2
    assert calls[0]["json_schema"] == SinglePointLaydown.model_input_json_schema()
    single_props = calls[0]["json_schema"]["properties"]["platforms"]["items"]["properties"]
    assert "position" in single_props and "route" not in single_props
    assert calls[1]["json_schema"] == Laydown.model_input_json_schema()
    multi_props = calls[1]["json_schema"]["properties"]["platforms"]["items"]["properties"]
    assert "route" in multi_props and "position" not in multi_props
    assert isinstance(single_laydown, Laydown) and len(single_laydown.platforms[0].route) >= 2
    assert isinstance(multi_laydown, Laydown) and len(multi_laydown.platforms[0].route) == 3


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


def test_decode_json_object_marks_long_tail_truncation():
    with pytest.raises(ModelOutputError) as caught:
        decode_json_object(long_truncated_json())
    assert caught.value.truncated is True

    with pytest.raises(ModelOutputError) as caught:
        decode_json_object(
            '{"scenario":"ok","padding":"' + "x" * 3100 + '","platforms":['
        )
    assert caught.value.truncated is True

    with pytest.raises(ModelOutputError) as caught:
        decode_json_object("not-json")
    assert caught.value.truncated is False

    with pytest.raises(ModelOutputError) as caught:
        decode_json_object('{"scenario": ' + "x" * 3100)
    assert caught.value.truncated is False

    with pytest.raises(ModelOutputError) as caught:
        decode_json_object("not-json", truncated=True)
    assert caught.value.truncated is True


@pytest.mark.parametrize(
    ("content", "json_mode", "truncated"),
    [
        ('{"platforms":', True, True),
        ('{"platforms": []}', True, False),
        ("plain text", False, False),
    ],
)
def test_chat_handles_length_finish_without_changing_return_type(
    monkeypatch, content, json_mode, truncated
):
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
                json=lambda: {
                    "message": {"content": content},
                    "done_reason": "length",
                },
            )

    monkeypatch.setattr("afsim_lg.llm.httpx.Client", FakeClient)

    if truncated:
        with pytest.raises(ModelOutputError) as caught:
            chat("system", "user", json_mode=json_mode)
        assert caught.value.truncated is True
    else:
        assert chat("system", "user", json_mode=json_mode) == content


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
