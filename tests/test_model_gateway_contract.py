"""M2.1 模型网关契约测试：双实现等价契约、诊断分类、请求隔离与调用留痕。"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from afsim_lg.adapters.models import create_gateway, get_gateway
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.adapters.models.ollama import OllamaGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.application import GenerationDeps, GenerationRequest, GenerationService
from afsim_lg.config import get_settings
from afsim_lg.contract import parse_contract
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.behavior import generate_behavior
from afsim_lg.laydown.behavior_compiler import parse_atomic_behaviors, parse_behaviors
from afsim_lg.laydown.parse import parse_laydown
from afsim_lg.laydown.repair import _repair_laydown
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint
from afsim_lg.ports.model import (
    InstrumentedGateway,
    ModelCallRecorder,
    ModelConfigError,
    ModelConnectionError,
    ModelEmptyResponseError,
    ModelError,
    ModelOutputError,
    ModelProfile,
    ModelServiceError,
    ModelTimeoutError,
    ModelSchemaError,
    validate_structured,
)
from afsim_lg.config import _positive_float_env


class _SampleSchema(BaseModel):
    ok: bool = True
    count: int = 1


class _CountingGateway:
    """记录调用次数的替身网关，用于断言非重试异常不会叠加内层重试。"""

    def __init__(self, exc: Exception) -> None:
        self.profile = ModelProfile()
        self.exc = exc
        self.structured_attempts = 0
        self.text_attempts = 0

    def structured(self, *args, **kwargs):
        self.structured_attempts += 1
        raise self.exc

    def text(self, *args, **kwargs):
        self.text_attempts += 1
        raise self.exc


def _make_contract_gateway(
    monkeypatch,
    backend_kind: str,
    *,
    response_body: dict | None = None,
    status_code: int = 200,
    transport_exc: Exception | None = None,
    fake_structured: list | None = None,
    fake_text: list | None = None,
    native_json_schema: bool = False,
):
    profile = ModelProfile(native_json_schema=native_json_schema)
    if backend_kind == "fake":
        return FakeGateway(
            structured=fake_structured,
            text=fake_text,
            profile=profile,
        )

    observed_retries: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if transport_exc is not None:
            raise transport_exc
        return httpx.Response(status_code, json=response_body or {}, request=request)

    def fake_http_transport(*, retries: int = 0, **_kwargs):
        observed_retries.append(retries)
        return httpx.MockTransport(handler)

    monkeypatch.setattr("afsim_lg.llm.httpx.HTTPTransport", fake_http_transport)
    settings = replace(
        get_settings(),
        ollama_host="http://127.0.0.1:11434",
        llm_model="qwen2.5-coder-7b",
        native_json_schema=native_json_schema,
    )
    gw = OllamaGateway(profile, settings=settings)
    gw._observed_retries = observed_retries  # type: ignore[attr-defined]
    return gw


@pytest.mark.parametrize("backend_kind", ["fake", "ollama_transport"])
def test_gateway_contract_full_success_for_structured_and_text(monkeypatch, backend_kind):
    gw = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        response_body={"message": {"content": '{"ok": true, "count": 2}'}},
        fake_structured=[{"ok": True, "count": 2}],
    )
    assert gw.structured("sys", "usr", schema=_SampleSchema) == {"ok": True, "count": 2}
    if backend_kind == "ollama_transport":
        assert gw._observed_retries == [0]  # type: ignore[attr-defined]

    gw_text = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        response_body={"message": {"content": "edit platform red\nend_platform"}},
        fake_text=["edit platform red\nend_platform"],
    )
    assert "edit platform red" in gw_text.text("sys", "usr")


@pytest.mark.parametrize("backend_kind", ["fake", "ollama_transport"])
@pytest.mark.parametrize("blank", ["", "   \n\t "])
def test_gateway_contract_empty_output(monkeypatch, backend_kind, blank):
    gw_struct = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        response_body={"message": {"content": blank}},
        fake_structured=[blank],
    )
    with pytest.raises(ModelEmptyResponseError) as caught_s:
        gw_struct.structured("sys", "usr", schema=_SampleSchema)
    assert caught_s.value.category == "empty_response"

    gw_text = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        response_body={"message": {"content": blank}},
        fake_text=[blank],
    )
    with pytest.raises(ModelEmptyResponseError) as caught_t:
        gw_text.text("sys", "usr")
    assert caught_t.value.category == "empty_response"


@pytest.mark.parametrize("backend_kind", ["fake", "ollama_transport"])
def test_gateway_contract_truncated_and_invalid_json(monkeypatch, backend_kind):
    truncated_body = '{"scenario":"' + "x" * 3100
    gw_trunc = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        response_body={"message": {"content": truncated_body}, "done_reason": "length"},
        fake_structured=[truncated_body],
    )
    with pytest.raises(ModelOutputError) as caught_trunc:
        gw_trunc.structured("sys", "usr", schema=_SampleSchema)
    assert caught_trunc.value.truncated is True
    assert caught_trunc.value.category == "truncated_output"

    for bad_json in ("not-json", "[]"):
        gw_bad = _make_contract_gateway(
            monkeypatch,
            backend_kind,
            response_body={"message": {"content": bad_json}},
            fake_structured=[bad_json],
        )
        with pytest.raises(ModelOutputError) as caught_bad:
            gw_bad.structured("sys", "usr", schema=_SampleSchema)
        assert caught_bad.value.truncated is False
        assert caught_bad.value.category == "invalid_json"


@pytest.mark.parametrize("backend_kind", ["fake", "ollama_transport"])
def test_gateway_contract_timeout_and_connection_preserve_cause(monkeypatch, backend_kind):
    timeout_exc = httpx.ReadTimeout("raw socket timeout")
    gw_timeout = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        transport_exc=timeout_exc,
        fake_structured=[ModelTimeoutError("超时")],
    )
    with pytest.raises(ModelTimeoutError) as caught_to:
        gw_timeout.structured("sys", "usr", schema=_SampleSchema)
    assert caught_to.value.category == "timeout"
    if backend_kind == "ollama_transport":
        assert caught_to.value.__cause__ is timeout_exc

    conn_exc = httpx.ConnectError("raw connect failed")
    gw_conn = _make_contract_gateway(
        monkeypatch,
        backend_kind,
        transport_exc=conn_exc,
        fake_structured=[ModelConnectionError("连接失败")],
    )
    with pytest.raises(ModelConnectionError) as caught_conn:
        gw_conn.structured("sys", "usr", schema=_SampleSchema)
    assert caught_conn.value.category == "connection_error"
    if backend_kind == "ollama_transport":
        assert caught_conn.value.__cause__ is conn_exc


@pytest.mark.parametrize("status_code", [401, 503])
def test_ollama_service_rejected_redacts_secrets_and_prompts(monkeypatch, status_code):
    secret_url = "https://user:secret-token-xyz@api.example.com:8443"
    secret_prompt = "SECRET_PROMPT_BODY_12345"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            text=f"auth failed at {secret_url} for {secret_prompt}",
            request=request,
        )

    monkeypatch.setattr(
        "afsim_lg.llm.httpx.HTTPTransport",
        lambda **_kw: httpx.MockTransport(handler),
    )
    settings = replace(
        get_settings(),
        ollama_host=secret_url,
        llm_model="qwen2.5-coder-7b",
    )
    gw = OllamaGateway(ModelProfile(), settings=settings)

    with pytest.raises(ModelServiceError) as caught:
        gw.structured("sys", secret_prompt, schema=_SampleSchema)
    assert caught.value.category == "service_rejected"
    assert caught.value.status_code == status_code
    assert caught.value.__cause__ is not None
    for text in (str(caught.value), caught.value.safe_summary()):
        assert "secret-token-xyz" not in text
        assert "api.example.com" not in text
        assert secret_prompt not in text


@pytest.mark.parametrize(
    "overrides",
    [
        {"ollama_host": ""},
        {"ollama_host": "ftp://invalid-host"},
        {"llm_model": "   "},
    ],
)
def test_ollama_invalid_config_raises_model_config_error(monkeypatch, overrides):
    called = False

    def fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("配置无效时不得发起传输请求")

    monkeypatch.setattr("afsim_lg.llm.httpx.Client", fail_if_called)
    settings = replace(get_settings(), **overrides)
    gw = OllamaGateway(ModelProfile(), settings=settings)
    with pytest.raises(ModelConfigError) as caught:
        gw.text("sys", "usr")
    assert caught.value.category == "config_error"
    assert isinstance(caught.value, ValueError)
    assert not called


def test_factory_selects_fake_backend_rejects_unknown_and_isolates_settings(monkeypatch):
    real_before = get_settings()

    # 1. 未知后端显式报错，禁止静默切回 Ollama
    unknown_settings = replace(real_before, model_backend="unknown_cloud")
    with pytest.raises(ModelConfigError, match="未知 AFSIM_MODEL"):
        get_gateway(settings=unknown_settings)

    # 2. fake 后端返回离线替身且不触网
    fake_settings = replace(real_before, model_backend="fake", native_json_schema=True)
    fake_gw = create_gateway(settings=fake_settings, structured=[{"ok": True}])
    assert isinstance(fake_gw, FakeGateway)
    assert fake_gw.profile.native_json_schema is True
    assert fake_gw.structured("sys", "usr", schema=_SampleSchema) == {"ok": True}

    # 3. 两次请求使用不同 Settings 实例互不污染，且不改进程全局配置
    seen_requests: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((str(request.url), json.loads(request.content)))
        return httpx.Response(
            200,
            json={"message": {"content": '{"ok": true}'}},
            request=request,
        )

    monkeypatch.setattr(
        "afsim_lg.llm.httpx.HTTPTransport",
        lambda **_kw: httpx.MockTransport(handler),
    )
    req1_settings = replace(
        real_before,
        model_backend="ollama",
        ollama_host="http://127.0.0.1:11431",
        llm_model="model-a",
        native_json_schema=True,
    )
    req2_settings = replace(
        real_before,
        model_backend="ollama",
        ollama_host="http://127.0.0.1:11432",
        llm_model="model-b",
        native_json_schema=False,
    )
    gw1 = get_gateway(settings=req1_settings)
    gw2 = get_gateway(settings=req2_settings)
    gw1.structured("sys", "u1", schema=_SampleSchema)
    gw2.structured("sys", "u2", schema=_SampleSchema)

    assert seen_requests[0][0].startswith("http://127.0.0.1:11431/")
    assert seen_requests[0][1]["model"] == "model-a"
    assert isinstance(seen_requests[0][1]["format"], dict)
    assert seen_requests[1][0].startswith("http://127.0.0.1:11432/")
    assert seen_requests[1][1]["model"] == "model-b"
    assert seen_requests[1][1]["format"] == "json"
    assert get_settings() == real_before


@pytest.mark.parametrize(
    "exc",
    [
        ModelTimeoutError("超时"),
        ModelConnectionError("连接失败"),
        ModelServiceError("拒绝", status_code=503),
        ModelConfigError("配置错误"),
        ModelEmptyResponseError("空输出"),
    ],
)
def test_non_retryable_errors_stop_after_single_call_across_stages(monkeypatch, exc):
    req = "红方 1 架战斗机巡逻，发现目标后开火，仿真 120 秒"
    spec, _ = extract_requirement_spec(req)
    laydown = Laydown(
        scenario="retry-guard",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                equipment=["radar", "aam"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
            )
        ],
    )

    gw_parse = _CountingGateway(exc)
    ld, err = parse_laydown(req, gateway=gw_parse, spec=spec)
    assert not ld.platforms and err
    assert gw_parse.structured_attempts == 1

    gw_ctrl = _CountingGateway(exc)
    ctrl_payload, ctrl_err = parse_behaviors(req, laydown, gateway=gw_ctrl)
    assert ctrl_payload is None and ctrl_err
    assert gw_ctrl.structured_attempts == 1

    gw_atom = _CountingGateway(exc)
    atom_payload, atom_err = parse_atomic_behaviors(req, laydown, gateway=gw_atom)
    assert atom_payload is None and atom_err
    assert gw_atom.structured_attempts == 1

    monkeypatch.setattr("afsim_lg.laydown.behavior._reference_hits", lambda _r: "")
    gw_l3 = _CountingGateway(exc)
    frag, l3_err = generate_behavior(req, laydown, gateway=gw_l3)
    assert frag == "" and l3_err
    assert gw_l3.text_attempts == 1

    gw_contract = _CountingGateway(exc)
    contract, c_err = parse_contract(req, gateway=gw_contract)
    assert c_err and contract.summary
    assert gw_contract.structured_attempts == 1

    gw_repair = _CountingGateway(exc)
    with pytest.raises(type(exc)):
        _repair_laydown(req, laydown, "失败", spec=spec, gateway=gw_repair)
    assert gw_repair.structured_attempts == 1


def test_repair_laydown_and_parse_contract_run_through_injected_gateway_without_llm_chat(
    monkeypatch,
):
    monkeypatch.setattr(
        "afsim_lg.llm.chat",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应直接调用 llm.chat")),
    )
    req = "红方 1 架战斗机巡逻，仿真 120 秒"
    spec, _ = extract_requirement_spec(req)
    bad = Laydown(
        scenario="repair-gw",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                count=2,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
            )
        ],
    )
    fixed, err, patch = _repair_laydown(
        req,
        bad,
        "数量不符",
        spec=spec,
        gateway=FakeGateway(
            structured=[{"ops": [{"platform": "red_fighter", "set": {"count": 1}}]}]
        ),
    )
    assert err == ""
    assert fixed is not None and fixed.platforms[0].count == 1
    assert patch == [{"ops": [{"platform": "red_fighter", "set": {"count": 1}}]}]

    contract, cerr = parse_contract(
        req,
        gateway=FakeGateway(
            structured=[
                {
                    "summary": "红方巡逻",
                    "duration_sec": 120.0,
                    "platforms": [
                        {
                            "side": "red",
                            "domain": "air",
                            "count": 1,
                            "main_entity": "战斗机",
                            "sensors": [],
                            "weapons": [],
                        }
                    ],
                    "expectations": [],
                    "notes": "",
                }
            ]
        ),
    )
    assert cerr == ""
    assert contract.summary == "红方巡逻"


_TRACE_PAYLOAD = {
    "scenario": "双机巡逻",
    "duration_sec": 120.0,
    "platforms": [
        {
            "name": "red_fighter",
            "side": "red",
            "domain": "air",
            "role": "fighter",
            "count": 1,
            "commander": True,
            "equipment": ["radar", "aam", "comm"],
            "route": [
                {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}
            ],
        },
        {
            "name": "blue_fighter",
            "side": "blue",
            "domain": "air",
            "role": "fighter",
            "count": 1,
            "commander": True,
            "equipment": ["radar"],
            "route": [
                {"lat": 30.0, "lon": 120.4, "alt_m": 8000.0, "speed_kts": 420.0}
            ],
        },
    ],
}
_TRACE_REQUIREMENT = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，随后执行复杂机动躲避，仿真 120 秒"
_BEHAVIOR_TEXT = (
    "edit platform red_fighter\n"
    "   add processor custom_proc WSF_SCRIPT_PROCESSOR\n"
    "   end_processor\n"
    "end_platform"
)


def _trace_generate(
    tmp_path: Path,
    *,
    run_id: str,
    structured: list,
    text: list | None = None,
    settings_overrides: dict | None = None,
    model_budget_sec: float | None = None,
):
    def _fake_mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock\n", encoding="utf-8")
        return MissionResult(
            ok=True,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=[],
            output="",
            sim_end_sec=120.0,
        )

    summary = EvtSummary(
        counts=Counter({"PLATFORM_ADDED": 2, "SENSOR_DETECTION_ATTEMPT": 2}),
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter",
                "range_km": 30.0,
                "detected": True,
            }
        ],
        attempts_by_actor=Counter({"red_fighter": 2}),
        detected_attempts=2,
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}],
    )
    settings = replace(
        get_settings(),
        runs_dir=tmp_path / "runs",
        requirement_spec_mode="shadow",
        **(settings_overrides or {}),
    )
    deps = GenerationDeps(
        get_settings=lambda: settings,
        gateway=FakeGateway(structured=structured),
        behavior_gateway=FakeGateway(text=text if text is not None else [_BEHAVIOR_TEXT]),
        model_budget_sec=model_budget_sec,
        run_mission=_fake_mission,
        find_evt=lambda run_dir: Path(run_dir) / "output" / "events.evt",
        parse_evt=lambda _p: summary,
    )
    return GenerationService(deps=deps).generate(
        GenerationRequest(requirement=_TRACE_REQUIREMENT, run_id=run_id, mode="tactic")
    )


def test_generation_service_records_model_calls_and_enforces_budget(tmp_path: Path):
    result = _trace_generate(tmp_path, run_id="m21-trace", structured=[_TRACE_PAYLOAD])
    assert len(result.model_calls) >= 2
    assert [rec.call_index for rec in result.model_calls] == list(
        range(1, len(result.model_calls) + 1)
    )
    assert all(rec.run_id == "m21-trace" and rec.elapsed_sec >= 0.0 for rec in result.model_calls)
    assert result.model_calls[0].stage == "parse_laydown"
    assert result.model_calls[0].purpose == "default"
    assert any(rec.purpose == "behavior" for rec in result.model_calls)
    assert "model_calls" not in result.to_report_dict()

    # 总预算耗尽时触发 ModelTimeoutError 并记录 timeout 分类
    recorder = ModelCallRecorder(run_id="budget-run", budget_sec=0.0)
    inst = InstrumentedGateway(
        FakeGateway(structured=[_TRACE_PAYLOAD]),
        recorder,
        stage="parse_laydown",
    )
    with pytest.raises(ModelTimeoutError):
        inst.structured("sys", "usr", schema=_SampleSchema)
    records = recorder.snapshot()
    assert len(records) == 1
    assert records[0].ok is False
    assert records[0].error_category == "timeout"

    # 留痕持久化到运行目录旁路文件，manifest 键集合不变
    trace = json.loads((result.run_dir / "model_calls.json").read_text(encoding="utf-8"))
    assert trace["run_id"] == "m21-trace"
    assert len(trace["calls"]) == len(result.model_calls)
    assert trace["calls"][0]["stage"] == "parse_laydown"
    manifest = json.loads((result.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "model_calls" not in manifest


def test_validate_structured_raises_schema_error_and_marks_call_failed():
    recorder = ModelCallRecorder(run_id="schema-run")
    inst = InstrumentedGateway(
        FakeGateway(structured=[{"ok": True, "count": "not-int"}]),
        recorder,
        stage="parse_laydown",
    )
    raw = inst.structured("sys", "usr", schema=_SampleSchema)
    with pytest.raises(ModelSchemaError) as info:
        validate_structured(_SampleSchema, raw, gateway=inst)
    exc = info.value
    assert isinstance(exc, ValueError) and isinstance(exc, ModelError)
    assert exc.category == "schema_validation"
    # 重试反馈保留字段级详情，安全摘要只给结构名与错误数
    assert "count" in str(exc)
    assert exc.safe_summary() == "[schema_validation] 模型输出不符合 _SampleSchema 结构校验要求（1 处）"
    assert "not-int" not in exc.safe_summary()
    records = recorder.snapshot()
    assert len(records) == 1
    assert records[0].ok is False
    assert records[0].error_category == "schema_validation"
    # 未经留痕网关时只抛异常，不影响其它对象
    with pytest.raises(ModelSchemaError):
        validate_structured(_SampleSchema, {"count": "x"}, gateway=FakeGateway())
    assert validate_structured(_SampleSchema, {"count": 3}).count == 3


def test_generation_records_schema_failure_then_retry_success(tmp_path: Path):
    bad = json.loads(json.dumps(_TRACE_PAYLOAD))
    # 清洗层刻意保留非法阵营值，交由结构校验失败后重试
    bad["platforms"][0]["side"] = "bogus"
    result = _trace_generate(
        tmp_path, run_id="m21-schema", structured=[bad, _TRACE_PAYLOAD]
    )
    parse_calls = [rec for rec in result.model_calls if rec.stage == "parse_laydown"]
    assert len(parse_calls) == 2
    assert parse_calls[0].ok is False
    assert parse_calls[0].error_category == "schema_validation"
    assert parse_calls[1].ok is True


def test_model_budget_from_settings_applies_in_production_path(tmp_path: Path):
    result = _trace_generate(
        tmp_path,
        run_id="m21-budget",
        structured=[_TRACE_PAYLOAD],
        settings_overrides={"model_budget_sec": 1e-9},
    )
    assert result.model_calls
    assert result.model_calls[0].ok is False
    assert result.model_calls[0].error_category == "timeout"
    # 显式注入的预算优先于配置
    overridden = _trace_generate(
        tmp_path,
        run_id="m21-budget-deps",
        structured=[_TRACE_PAYLOAD],
        settings_overrides={"model_budget_sec": 1e-9},
        model_budget_sec=3600.0,
    )
    assert overridden.model_calls[0].ok is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, None), ("", None), ("abc", None), ("0", None), ("-5", None), ("900", 900.0)],
)
def test_model_budget_env_parsing(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("AFSIM_MODEL_BUDGET_SEC", raising=False)
    else:
        monkeypatch.setenv("AFSIM_MODEL_BUDGET_SEC", raw)
    assert _positive_float_env("AFSIM_MODEL_BUDGET_SEC") == expected
