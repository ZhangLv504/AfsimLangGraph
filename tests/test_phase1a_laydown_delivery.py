"""Phase 1A 纯态势必达交付契约单元测试（离线可跑）。"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import Path

from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult, extract_errors
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown.parse import _sanitize_payload, parse_laydown
from afsim_lg.llm import LLMError


class _FailingGateway(FakeGateway):
    """模拟模型超时或服务不可用。"""

    def __init__(self, exc: Exception):
        super().__init__()
        self._exc = exc

    def structured(self, *args, **kwargs):
        self.structured_calls.append({"args": args, "kwargs": kwargs})
        raise self._exc


def _patch_runtime(
    monkeypatch,
    tmp_path: Path,
    gateway: FakeGateway,
    *,
    mission_ok: bool = True,
    mission_errors: list[str] | None = None,
    sim_end_sec: float | None = 120.0,
    evt_counts: dict[str, int] | None = None,
    detect_attempts: int = 4,
    max_detect_range_km: float = 50.0,
) -> None:
    real = get_settings()
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(build, "get_settings", lambda: replace(real, runs_dir=runs_dir))
    monkeypatch.setattr(build, "get_gateway", lambda: gateway)
    monkeypatch.setattr(
        build,
        "chat",
        lambda *a, **kw: (_ for _ in ()).throw(LLMError("offline test: chat disabled")),
    )

    def _fake_run_mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock_evt\n", encoding="utf-8")
        return MissionResult(
            ok=mission_ok,
            exit_code=0,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=list(mission_errors or []),
            output="",
            sim_end_sec=sim_end_sec,
        )

    has_activity = evt_counts is None or sum(evt_counts.values()) > 0
    summary = EvtSummary(
        counts=Counter(
            evt_counts
            if evt_counts is not None
            else {"PLATFORM_ADDED": 2, "SENSOR_DETECTION_ATTEMPT": detect_attempts}
        ),
        detect_attempts=(
            [
                {
                    "time": 10.0,
                    "actor": "red_fighter",
                    "target": "blue_fighter",
                    "range_km": max_detect_range_km,
                    "detected": True,
                }
            ]
            if detect_attempts > 0 and has_activity
            else []
        ),
        attempts_by_actor=Counter({"red_fighter": detect_attempts}) if detect_attempts > 0 and has_activity else Counter(),
        detected_attempts=detect_attempts if has_activity else 0,
        detections=(
            [{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}]
            if has_activity
            else []
        ),
    )
    monkeypatch.setattr(build, "run_mission", _fake_run_mission)
    monkeypatch.setattr(build, "find_evt", lambda run_dir: Path(run_dir) / "output" / "events.evt")
    monkeypatch.setattr(build, "parse_evt", lambda _evt_path: summary)


def _two_fighter_payload(duration_sec=120) -> dict:
    return {
        "scenario": "红蓝双机巡逻",
        "duration_sec": duration_sec,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "red",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 120.0, "alt_m": 8000, "speed_kts": 420}
                ],
            },
            {
                "name": "blue_fighter",
                "side": "blue",
                "domain": "air",
                "role": "fighter",
                "count": 1,
                "commander": True,
                "route": [
                    {"lat": 30.0, "lon": 120.5, "alt_m": 8000, "speed_kts": 420}
                ],
            },
        ],
    }


def test_phase1a_normal_laydown_delivers_passed(monkeypatch, tmp_path: Path):
    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在 30 度北 120.5 度东空域巡逻，仿真 120 秒"
    gateway = FakeGateway(structured=[_two_fighter_payload(120)])
    _patch_runtime(monkeypatch, tmp_path, gateway, sim_end_sec=120.0)

    report = build.deploy(requirement, run_id="p1a-normal", mode="laydown", output_format="single")

    assert report["deliverable"] is True
    assert report["status"] == "passed"
    assert report["mode"] == "laydown"
    assert report["format"] == "single"
    assert report["behavior_layer"] == "none"
    assert report["degradations"] == []
    assert (tmp_path / "runs" / "p1a-normal" / "main.txt").is_file()


def test_phase1a_sanitize_prefers_requirement_facts_over_defaults():
    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，仿真 600 秒"
    spec, error = extract_requirement_spec(requirement)
    assert error == ""

    dirty_payload = {
        "scenario": "脏字段恢复测试",
        "duration_sec": -10,
        "platforms": [
            {
                "name": "red_fighter",
                "side": "红方",
                "domain": "air",
                "role": "fighter",
                "count": -1,
                "equipment": ["radar", "unknown_gizmo"],
                "route": [
                    {"lat": "30.0", "lon": "120.0", "alt_m": "8000 m", "speed_kts": "420 kts"}
                ],
            }
        ],
    }
    cleaned = _sanitize_payload(dirty_payload, requirement=requirement, spec=spec)
    assert cleaned["duration_sec"] == 600.0
    assert cleaned["platforms"][0]["side"] == "red"
    assert cleaned["platforms"][0]["equipment"] == ["radar"]
    assert cleaned["platforms"][0]["route"][0]["speed_kts"] == 420.0
    assert cleaned["platforms"][0]["route"][0]["alt_m"] == 8000.0
    assert "count" not in cleaned["platforms"][0]

    # 非白名单未知阵营不可静默改写
    bogus = _sanitize_payload({"platforms": [{"name": "x", "side": "bogus"}]}, spec=spec)
    assert bogus["platforms"][0]["side"] == "bogus"

    gateway = FakeGateway(structured=[dirty_payload])
    laydown, parse_err = parse_laydown(requirement, gateway=gateway, spec=spec, allow_fallback=True)
    assert parse_err == ""
    assert laydown.duration_sec == 600.0
    assert laydown.platforms[0].count == 1
    assert len(laydown.platforms[0].route) >= 1


def test_phase1a_fallback_synthesis_on_model_timeout(monkeypatch, tmp_path: Path):
    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在 30 度北 120.5 度东空域巡逻，仿真 180 秒"
    gateway = _FailingGateway(LLMError("Ollama timeout"))
    _patch_runtime(monkeypatch, tmp_path, gateway, sim_end_sec=180.0)

    report = build.deploy(requirement, run_id="p1a-timeout", mode="laydown")

    assert report["deliverable"] is True
    assert report["status"] == "degraded"
    assert report["behavior_layer"] == "none"
    assert report["laydown"]["duration_sec"] == 180.0
    assert len(report["laydown"]["platforms"]) == 2
    assert any(item["code"] == "FALLBACK_SYNTHESIS" for item in report["degradations"])
    assert (tmp_path / "runs" / "p1a-timeout" / "main.txt").is_file()


def test_phase1a_laydown_mode_omits_behavior_with_degradation(monkeypatch, tmp_path: Path):
    requirement = (
        "红方 1 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在 30 度北 120.5 度东空域巡逻；"
        "红方发现目标后发送报告，仿真 120 秒"
    )
    gateway = FakeGateway(structured=[_two_fighter_payload(120)])
    _patch_runtime(monkeypatch, tmp_path, gateway, sim_end_sec=120.0)

    report = build.deploy(requirement, run_id="p1a-omit-beh", mode="laydown")

    assert report["deliverable"] is True
    assert report["status"] == "degraded"
    assert report["behavior"] == {}
    assert report["behavior_layer"] == "none"
    assert any(item["code"] == "BEHAVIOR_OMITTED_IN_LAYDOWN" for item in report["degradations"])
    assert not (tmp_path / "runs" / "p1a-omit-beh" / "behavior.txt").exists()


def test_phase1a_empty_unrecognized_and_hard_unsupported_do_not_deliver(monkeypatch, tmp_path: Path):
    gateway = _FailingGateway(TimeoutError("down"))
    _patch_runtime(monkeypatch, tmp_path, gateway)

    # 1. 空白输入
    empty_report = build.deploy("   ", run_id="p1a-empty", mode="laydown")
    assert empty_report["deliverable"] is False
    assert empty_report["status"] == "failed"
    assert empty_report["error_code"] == "EMPTY_INPUT"
    assert not (tmp_path / "runs" / "p1a-empty" / "main.txt").exists()

    # 2. 无有效部署实体 + 模型不可用：不编造占位工程
    unrecognized_report = build.deploy("今天天气真不错", run_id="p1a-no-entity", mode="laydown")
    assert unrecognized_report["deliverable"] is False
    assert unrecognized_report["status"] == "failed"
    assert not (tmp_path / "runs" / "p1a-no-entity" / "main.txt").exists()

    # 3. 命中硬边界（空间站交会对接）：返回 unsupported，不交付
    hard_report = build.deploy(
        "红方 1 座空间站在 550 公里轨道进行交会对接，仿真 300 秒",
        run_id="p1a-hard",
        mode="laydown",
    )
    assert hard_report["deliverable"] is False
    assert hard_report["status"] == "unsupported"
    assert hard_report["error_code"] == "CAPABILITY_HARD_UNSUPPORTED"


def test_phase1a_fatal_log_and_inert_run_fail_deliverable(monkeypatch, tmp_path: Path):
    # runner 层规则核实：即使 exit_code=0，包含 FATAL 也必须视为失败
    errors = extract_errors("***** FATAL: Script aborted\n'main.txt', line 12\n")
    assert any("FATAL" in item for item in errors)

    requirement = "红方 1 架战斗机在 30 度北 120 度东空域巡逻，蓝方 1 架战斗机在 30 度北 120.5 度东空域巡逻，仿真 120 秒"

    # 1. mission.ok=False（如 exit_code=0 但日志有 FATAL）
    gateway_fatal = FakeGateway(structured=[_two_fighter_payload(120)])
    _patch_runtime(
        monkeypatch,
        tmp_path,
        gateway_fatal,
        mission_ok=False,
        mission_errors=["FATAL: Script aborted @ 'main.txt', line 12"],
        sim_end_sec=120.0,
    )
    fatal_report = build.deploy(requirement, run_id="p1a-fatal", mode="laydown")
    assert fatal_report["deliverable"] is False
    assert fatal_report["status"] == "failed"

    # 2. mission.ok=True 但 0 事件空转
    gateway_inert = FakeGateway(structured=[_two_fighter_payload(120)])
    _patch_runtime(
        monkeypatch,
        tmp_path,
        gateway_inert,
        mission_ok=True,
        sim_end_sec=120.0,
        evt_counts={},
        detect_attempts=0,
    )
    inert_report = build.deploy(requirement, run_id="p1a-inert", mode="laydown")
    assert inert_report["deliverable"] is False
    assert inert_report["status"] == "failed"
