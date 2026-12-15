"""M1.4 应用服务提取、反向依赖解除与多入口等价性测试。"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from afsim_lg import cli
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.application import (
    GenerationDeps,
    GenerationRequest,
    GenerationResult,
    GenerationService,
    resolve_request,
)
from afsim_lg.blueprint import deploy_blueprint
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown.parse import parse_laydown
from afsim_lg.laydown.repair import _repair_laydown
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

ROOT = Path(__file__).resolve().parents[1]


def _two_fighter_payload(duration_sec: float = 120.0) -> dict:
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


def _offline_deps(
    tmp_path: Path,
    *,
    payload: dict | None = None,
    mission_ok: bool = True,
    timed_out: bool = False,
    repair_chat_reply: str | None = None,
    repair_beh_reply: tuple[str, str] | None = None,
    parse_override=None,
) -> GenerationDeps:
    real = get_settings()
    settings = replace(
        real,
        runs_dir=tmp_path / "runs",
        requirement_spec_mode="shadow",
    )
    gateway = FakeGateway(structured=[payload or _two_fighter_payload()])

    def _fake_run_mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock_evt\n", encoding="utf-8")
        return MissionResult(
            ok=mission_ok and not timed_out,
            exit_code=0 if (mission_ok and not timed_out) else 1,
            workdir=Path(workdir),
            input_file=input_file,
            elapsed_sec=0.05,
            errors=(["mission 超时"] if timed_out else ([] if mission_ok else ["FATAL: mock error"])),
            environment_errors=(["mission 超时"] if timed_out else []),
            output="",
            timed_out=timed_out,
            sim_end_sec=None if timed_out else 120.0,
        )

    summary = EvtSummary(
        counts=Counter(
            {
                "PLATFORM_ADDED": 2,
                "SENSOR_DETECTION_ATTEMPT": 3,
                "WEAPON_FIRED": 1,
            }
        ),
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter",
                "range_km": 30.0,
                "detected": True,
            }
        ],
        attempts_by_actor=Counter({"red_fighter": 3}),
        detected_attempts=3,
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}],
        fires=[{"time": 15.0, "actor": "red_fighter", "target": "blue_fighter"}],
    )

    def _chat(*_args, **_kwargs) -> str:
        if repair_chat_reply is not None:
            return repair_chat_reply
        return "{}"

    return GenerationDeps(
        get_settings=lambda: settings,
        get_gateway=lambda: gateway,
        chat=_chat,
        parse_laydown=parse_override,
        repair_behavior=(lambda *_a, **_kw: repair_beh_reply) if repair_beh_reply else None,
        run_mission=_fake_run_mission,
        find_evt=lambda run_dir: Path(run_dir) / "output" / "events.evt",
        parse_evt=lambda _path: summary,
    )


def _normalize_report_for_compare(report: dict) -> dict:
    """只归一化运行标识和临时路径前缀，不隐藏状态或业务字段差异。"""
    normalized = json.loads(json.dumps(report, ensure_ascii=False))
    run_id = normalized["run_id"]
    run_dir = normalized["run_dir"]
    normalized["run_id"] = "<RUN_ID>"
    normalized["run_dir"] = "<RUN_DIR>"
    evt_path = (normalized.get("evidence") or {}).get("evt_path")
    if isinstance(evt_path, str):
        normalized["evidence"]["evt_path"] = evt_path.replace(run_dir, "<RUN_DIR>").replace(
            run_id, "<RUN_ID>"
        )
    return normalized


def test_parse_repair_application_and_entries_import_without_build():
    """阻断 build 模块后，parse/repair/application/blueprint/cli 均应可独立导入与注入执行。"""
    code = (
        "import sys; "
        "sys.modules['afsim_lg.laydown.build'] = None; "
        "import afsim_lg.application.generation as gen; "
        "import afsim_lg.application.requests; "
        "import afsim_lg.application.results; "
        "import afsim_lg.application.runs; "
        "import afsim_lg.blueprint; "
        "import afsim_lg.cli; "
        "from afsim_lg.adapters.models.fake import FakeGateway; "
        "from afsim_lg.domain.requirement import extract_requirement_spec; "
        "from afsim_lg.laydown.parse import parse_laydown; "
        "from afsim_lg.laydown.repair import _repair_laydown; "
        "from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint; "
        "req = '红方 1 架战斗机巡逻，仿真 120 秒'; "
        "spec, err = extract_requirement_spec(req); "
        "assert err == ''; "
        "gw = FakeGateway(structured=[{'scenario': 'test', 'duration_sec': 120.0, "
        "'platforms': [{'name': 'red_fighter', 'side': 'red', 'domain': 'air', 'role': 'fighter', "
        "'count': 1, 'route': [{'lat': 30.0, 'lon': 120.0, 'alt_m': 8000.0, 'speed_kts': 420.0}]}]}]); "
        "called = []; "
        "ld, perr = parse_laydown(req, gateway=gw, spec=spec, normalize_fn=lambda l, s: called.append(len(l.platforms))); "
        "assert perr == '' and called == [1]; "
        "bad = Laydown(scenario='bad', duration_sec=120.0, platforms=[PlatformSpec(name='red_fighter', side='red', role='fighter', count=2, route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)])]); "
        "fixed, rerr, patch = _repair_laydown(req, bad, '数量不符', spec=spec, chat_fn=lambda *a, **kw: '{\"ops\": [{\"platform\": \"red_fighter\", \"set\": {\"count\": 1}}]}', normalize_fn=lambda l, s: None); "
        "assert rerr == '' and fixed.platforms[0].count == 1 and len(patch) == 1; "
        "print('ok')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_parse_and_repair_accept_injected_normalize_and_chat():
    req = "红方 1 架战斗机巡逻，仿真 120 秒"
    spec, _ = extract_requirement_spec(req)
    gw = FakeGateway(
        structured=[
            {
                "scenario": "ok",
                "duration_sec": 120.0,
                "platforms": [
                    {
                        "name": "red_fighter",
                        "side": "red",
                        "domain": "air",
                        "role": "fighter",
                        "count": 1,
                        "route": [
                            {"lat": 30.0, "lon": 120.0, "alt_m": 8000.0, "speed_kts": 420.0}
                        ],
                    }
                ],
            }
        ]
    )
    norm_calls = []
    ld, err = parse_laydown(
        req,
        gateway=gw,
        spec=spec,
        normalize_fn=lambda cur, _spec: norm_calls.append(cur.scenario),
    )
    assert err == ""
    assert norm_calls == ["ok"]

    bad = Laydown(
        scenario="bad",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                role="fighter",
                count=3,
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
            )
        ],
    )
    repair_norms = []
    fixed, rerr, patch = _repair_laydown(
        req,
        bad,
        "数量不符",
        spec=spec,
        chat_fn=lambda *_a, **_kw: '{"ops": [{"platform": "red_fighter", "set": {"count": 1}}]}',
        normalize_fn=lambda cur, _spec: repair_norms.append(cur.platforms[0].count),
    )
    assert rerr == ""
    assert fixed is not None and fixed.platforms[0].count == 1
    assert repair_norms == [1]
    assert patch == [{"ops": [{"platform": "red_fighter", "set": {"count": 1}}]}]


def test_resolve_request_validates_modes_formats_and_preserves_meta_ref():
    meta = {"initial": 1}
    resolved = resolve_request(
        GenerationRequest(
            requirement="红方巡逻",
            mode=None,
            with_behavior=True,
            chain="blueprint",
            meta=meta,
        )
    )
    assert resolved.effective_mode == "tactic"
    assert resolved.output_format == "blueprint"
    assert resolved.with_behavior is True
    assert resolved.omit_behavior is False
    assert resolved.meta is meta

    for bad_req, spec_mode, msg in [
        (GenerationRequest(requirement="x"), "invalid", "AFSIM_REQUIREMENT_SPEC"),
        (GenerationRequest(requirement="x", mode="pure"), "shadow", "未知 mode"),
        (GenerationRequest(requirement="x", output_format="xml"), "shadow", "未知 output_format"),
        (
            GenerationRequest(requirement="x", output_format="single", customer_path="c.json"),
            "shadow",
            "customer_path",
        ),
    ]:
        with pytest.raises(ValueError, match=msg):
            resolve_request(bad_req, requirement_spec_mode=spec_mode)


def test_generation_service_with_injected_deps_covers_branches(tmp_path: Path):
    service = GenerationService(deps=_offline_deps(tmp_path))

    # 1. 空输入提前返回
    empty_res = service.generate(GenerationRequest(requirement="  ", mode="laydown"))
    assert isinstance(empty_res, GenerationResult)
    assert empty_res.status == "failed"
    assert empty_res.deliverable is False
    assert empty_res.report["error_code"] == "EMPTY_INPUT"

    # 2. 能力硬拦
    hard_res = service.generate(
        GenerationRequest(requirement="红方 1 座空间站轨道巡逻，仿真 120 秒", mode="laydown")
    )
    assert hard_res.status == "unsupported"
    assert hard_res.report["error_code"] == "CAPABILITY_HARD_UNSUPPORTED"

    # 3. 蓝图三层格式正常交付
    bp_res = service.generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
            output_format="blueprint",
        )
    )
    assert bp_res.status == "passed"
    assert bp_res.deliverable is True
    assert bp_res.output_format == "blueprint"
    assert bp_res.report["chain"] == "blueprint"
    assert bp_res.report["components"]
    assert (bp_res.run_dir / "globals.txt").is_file()
    assert (bp_res.run_dir / "manifest.json").is_file()

    # 4. 环境超时不触发修复或回退
    timeout_svc = GenerationService(deps=_offline_deps(tmp_path, timed_out=True))
    timeout_res = timeout_svc.generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="tactic",
        )
    )
    assert timeout_res.status == "failed"
    assert timeout_res.deliverable is False
    assert timeout_res.report["error_code"] == "ENVIRONMENT_ERROR"
    assert timeout_res.report["repairs"][0]["status"] == "skipped"


def test_generation_service_spec_and_parse_failures_and_tactic_fallback(tmp_path: Path):
    # Spec 抽取失败
    spec_fail_deps = replace(
        _offline_deps(tmp_path),
        extract_requirement_spec=lambda _req: (_ for _ in ()).throw(RuntimeError("spec boom")),
    )
    spec_res = GenerationService(deps=spec_fail_deps).generate(
        GenerationRequest(requirement="红方 1 架战斗机巡逻", mode="laydown")
    )
    assert spec_res.status == "failed"
    assert spec_res.report["error_code"] == "SPEC_EXTRACTION_FAILED"

    # 解析失败（且无兜底实体）
    parse_fail_deps = _offline_deps(
        tmp_path,
        parse_override=lambda _req, *, spec: (Laydown(scenario="empty"), "parse boom"),
    )
    parse_res = GenerationService(deps=parse_fail_deps).generate(
        GenerationRequest(requirement="今天天气真不错", mode="laydown")
    )
    assert parse_res.status == "failed"
    assert parse_res.report["error_code"] == "PARSE_FAILED"

    # 战术模式行为失败时回退纯态势交付
    fallback_deps = _offline_deps(
        tmp_path,
        repair_beh_reply=("", "repair unavailable"),
    )
    # 使用不命中 L1/L2 的行为词以触发 L3 并失败，进而走纯态势保底回退
    fb_deps = replace(
        fallback_deps,
        parse_atomic_behaviors=lambda *_a, **_kw: (None, "mocked"),
        generate_behavior=lambda *_a, **_kw: ("", "l3 failed"),
    )
    fb_res = GenerationService(deps=fb_deps).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，随后执行复杂机动躲避，仿真 120 秒",
            mode="tactic",
            fallback_to_laydown=True,
        )
    )
    assert fb_res.status == "degraded"
    assert fb_res.deliverable is True
    assert fb_res.report["behavior_layer"] == "degraded"
    assert any(
        item["code"] == "BEHAVIOR_FALLBACK_TO_LAYDOWN"
        for item in fb_res.report["degradations"]
    )


def test_deploy_preserves_signature_and_matches_generation_service(
    tmp_path: Path, monkeypatch
):
    sig = inspect.signature(build.deploy)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == [
        "requirement",
        "run_id",
        "with_behavior",
        "render_fn",
        "chain",
        "meta",
        "check_patch",
        "mode",
        "output_format",
        "customer_path",
        "root",
        "runs_dir",
        "fallback_to_laydown",
    ]
    assert [p.name for p in params if p.kind == inspect.Parameter.KEYWORD_ONLY] == [
        "mode",
        "output_format",
        "customer_path",
        "root",
        "runs_dir",
        "fallback_to_laydown",
    ]
    assert sig.parameters["fallback_to_laydown"].default is True

    req_text = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
    deps = _offline_deps(tmp_path / "app")
    app_report = GenerationService(deps=deps).generate(
        GenerationRequest(requirement=req_text, mode="laydown", output_format="single")
    ).to_report_dict()

    compat_deps = _offline_deps(tmp_path / "compat")
    monkeypatch.setattr(build, "get_settings", compat_deps.get_settings)
    monkeypatch.setattr(build, "get_gateway", compat_deps.get_gateway)
    monkeypatch.setattr(build, "chat", compat_deps.chat)
    monkeypatch.setattr(build, "run_mission", compat_deps.run_mission)
    monkeypatch.setattr(build, "find_evt", compat_deps.find_evt)
    monkeypatch.setattr(build, "parse_evt", compat_deps.parse_evt)
    compat_report = build.deploy(
        req_text, mode="laydown", output_format="single"
    )
    assert isinstance(compat_report, dict)
    assert _normalize_report_for_compare(app_report) == _normalize_report_for_compare(
        compat_report
    )


@pytest.mark.parametrize("mode", ["laydown", "tactic"])
@pytest.mark.parametrize("output_format", ["single", "blueprint"])
def test_cli_web_deploy_and_blueprint_entries_produce_equivalent_reports(
    tmp_path: Path, monkeypatch, capsys, mode: str, output_format: str
):
    """CLI、Web TaskRegistry._deploy、build.deploy 与 deploy_blueprint 对同一请求产出等价报告。"""
    pytest.importorskip("fastapi")
    pytest.importorskip("sqlalchemy")
    from afsim_lg.adapters.models import fake as _unused  # noqa: F401
    import afsim_lg.adapters.models as models_mod
    import afsim_lg.afsim.evt as evt_mod
    import afsim_lg.afsim.runner as runner_mod
    import afsim_lg.application.generation as gen_mod
    import afsim_lg.llm as llm_mod
    from afsim_lg.llm import LLMError
    from afsim_lg.web.schemas import GenerateRequest
    from afsim_lg.web.task_runner import TaskRegistry

    req_text = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
    real = get_settings()
    runs_root = tmp_path / "runs"
    settings = replace(real, runs_dir=runs_root, requirement_spec_mode="shadow")

    def make_gateway():
        return FakeGateway(structured=[_two_fighter_payload()])

    def fake_mission(workdir, input_file="main.txt", timeout_sec=600):
        out_dir = Path(workdir) / "output"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "events.evt").write_text("mock_evt\n", encoding="utf-8")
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
        counts=Counter({"PLATFORM_ADDED": 2, "SENSOR_DETECTION_ATTEMPT": 3}),
        detect_attempts=[
            {
                "time": 10.0,
                "actor": "red_fighter",
                "target": "blue_fighter",
                "range_km": 30.0,
                "detected": True,
            }
        ],
        attempts_by_actor=Counter({"red_fighter": 3}),
        detected_attempts=3,
        detections=[{"time": 10.0, "actor": "red_fighter", "target": "blue_fighter"}],
    )

    for target in (cli, gen_mod, build):
        monkeypatch.setattr(target, "get_settings", lambda: settings)
    import afsim_lg.web.task_runner as tr_mod

    monkeypatch.setattr(tr_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(gen_mod, "get_gateway", make_gateway)
    monkeypatch.setattr(build, "get_gateway", make_gateway)
    monkeypatch.setattr(models_mod, "get_gateway", make_gateway)
    monkeypatch.setattr(
        llm_mod,
        "chat",
        lambda *a, **kw: (_ for _ in ()).throw(LLMError("offline test: chat disabled")),
    )
    monkeypatch.setattr(
        build,
        "chat",
        lambda *a, **kw: (_ for _ in ()).throw(LLMError("offline test: chat disabled")),
    )
    monkeypatch.setattr(gen_mod, "run_mission", fake_mission)
    monkeypatch.setattr(build, "run_mission", fake_mission)
    monkeypatch.setattr(runner_mod, "run_mission", fake_mission)
    monkeypatch.setattr(gen_mod, "find_evt", lambda d: Path(d) / "output" / "events.evt")
    monkeypatch.setattr(build, "find_evt", lambda d: Path(d) / "output" / "events.evt")
    monkeypatch.setattr(evt_mod, "find_evt", lambda d: Path(d) / "output" / "events.evt")
    monkeypatch.setattr(gen_mod, "parse_evt", lambda _p: summary)
    monkeypatch.setattr(build, "parse_evt", lambda _p: summary)
    monkeypatch.setattr(evt_mod, "parse_evt", lambda _p: summary)

    # 0. GenerationService 直接入口
    service_report = GenerationService().generate(
        GenerationRequest(requirement=req_text, mode=mode, output_format=output_format)
    ).to_report_dict()

    # 1. build.deploy
    deploy_report = build.deploy(
        req_text, mode=mode, output_format=output_format
    )
    assert deploy_report == json.loads(
        (Path(deploy_report["run_dir"]) / "manifest.json").read_text(encoding="utf-8")
    )

    # 2. CLI
    rc = cli.main([mode, req_text, "--format", output_format])
    assert rc == 0
    cli_summary = json.loads(capsys.readouterr().out)
    cli_report = json.loads(Path(cli_summary["manifest"]).read_text(encoding="utf-8"))

    # 3. Web TaskRegistry._deploy
    registry = TaskRegistry(db_url="", runs_dir=runs_root)
    try:
        web_report = registry._deploy(
            GenerateRequest(requirement=req_text, mode=mode, format=output_format),
            f"web-{mode}-{output_format}",
        )
    finally:
        registry.shutdown(wait=True)

    baseline = _normalize_report_for_compare(service_report)
    assert _normalize_report_for_compare(deploy_report) == baseline
    assert _normalize_report_for_compare(cli_report) == baseline
    assert _normalize_report_for_compare(web_report) == baseline
    assert len({service_report["run_id"], deploy_report["run_id"], cli_report["run_id"], web_report["run_id"]}) == 4

    # 4. deploy_blueprint 兼容入口
    if output_format == "blueprint":
        bp_report = deploy_blueprint(req_text, mode=mode)
        assert _normalize_report_for_compare(bp_report) == baseline


def test_meta_override_preserves_real_result_context_and_legacy_report_dict(
    tmp_path: Path, monkeypatch
):
    """P1 复现：旧 meta 覆写保留键（含 run_dir=None 或错误路径）时不能抛错或污染结果对象。"""
    # 子场景 A：全部 5 条发布分支 + meta={"run_dir": None}
    branches = [
        ("meta-empty", "  ", "failed", False, _offline_deps(tmp_path)),
        (
            "meta-hard",
            "红方 1 座空间站轨道巡逻，仿真 120 秒",
            "unsupported",
            False,
            _offline_deps(tmp_path),
        ),
        (
            "meta-spec",
            "红方 1 架战斗机巡逻",
            "failed",
            False,
            replace(
                _offline_deps(tmp_path),
                extract_requirement_spec=lambda _req: (
                    _ for _ in ()
                ).throw(RuntimeError("spec boom")),
            ),
        ),
        (
            "meta-parse",
            "今天天气真不错",
            "failed",
            False,
            _offline_deps(
                tmp_path,
                parse_override=lambda _req, *, spec: (Laydown(scenario="empty"), "parse boom"),
            ),
        ),
        (
            "meta-normal",
            "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            "passed",
            True,
            _offline_deps(tmp_path),
        ),
    ]
    for run_id, req_text, expected_status, expected_deliverable, deps in branches:
        result = GenerationService(deps=deps).generate(
            GenerationRequest(
                requirement=req_text,
                run_id=run_id,
                mode="laydown",
                meta={"run_dir": None},
            )
        )
        expected_dir = tmp_path / "runs" / run_id
        assert result.run_id == run_id
        assert result.run_dir == expected_dir
        assert (result.run_dir / "manifest.json").is_file()
        assert result.status == expected_status
        assert result.deliverable is expected_deliverable
        assert result.mode == "laydown"
        assert result.output_format == "single"
        report = result.to_report_dict()
        assert report["run_dir"] is None
        assert json.loads((expected_dir / "manifest.json").read_text(encoding="utf-8")) == report

    # 子场景 B：meta 覆写字符串路径与保留键，不得改变真实 GenerationResult 上下文
    wrong_dir = tmp_path / "wrong-dir"
    forged_meta = {
        "run_dir": str(wrong_dir),
        "run_id": "forged-id",
        "status": "forged",
        "deliverable": False,
        "mode": "forged",
        "format": "forged",
    }
    res_b = GenerationService(deps=_offline_deps(tmp_path)).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            run_id="meta-string",
            mode="laydown",
            meta=forged_meta,
        )
    )
    real_dir_b = tmp_path / "runs" / "meta-string"
    assert res_b.run_id == "meta-string"
    assert res_b.run_dir == real_dir_b
    assert not wrong_dir.exists()
    assert res_b.status == "passed"
    assert res_b.deliverable is True
    assert res_b.mode == "laydown"
    assert res_b.output_format == "single"
    rep_b = res_b.to_report_dict()
    for key, val in forged_meta.items():
        assert rep_b[key] == val
    assert (real_dir_b / "manifest.json").is_file()

    # 子场景 C：build.deploy(..., meta={"run_dir": None}) 兼容路径
    compat_deps = _offline_deps(tmp_path / "compat")
    monkeypatch.setattr(build, "get_settings", compat_deps.get_settings)
    monkeypatch.setattr(build, "get_gateway", compat_deps.get_gateway)
    monkeypatch.setattr(build, "chat", compat_deps.chat)
    monkeypatch.setattr(build, "run_mission", compat_deps.run_mission)
    monkeypatch.setattr(build, "find_evt", compat_deps.find_evt)
    monkeypatch.setattr(build, "parse_evt", compat_deps.parse_evt)
    compat_report = build.deploy(
        "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
        run_id="compat-meta-none",
        mode="laydown",
        meta={"run_dir": None},
    )
    assert compat_report["run_dir"] is None
    assert (tmp_path / "compat" / "runs" / "compat-meta-none" / "manifest.json").is_file()

    # 子场景 D：未传 context/outcome 时直接调用 GenerationResult.from_report 也不得抛 TypeError
    direct = GenerationResult.from_report({"run_id": "x", "run_dir": None, "status": "failed"})
    assert direct.run_id == "x"
    assert direct.run_dir == Path()
    assert direct.status == "failed"
    assert direct.deliverable is False


def test_count_conflict_degrades_status_and_records_degradation(tmp_path: Path):
    """数量矛盾必须进 degradations 并把状态降为 degraded，不能静默 passed（P1-03）。"""
    payload = {
        "scenario": "坦克部署",
        "duration_sec": 120,
        "platforms": [
            {
                "name": "red_tank",
                "side": "red",
                "domain": "ground",
                "role": "tank",
                "count": 2,
                "route": [{"lat": 34.0, "lon": 119.0, "alt_m": 0.0, "speed_kts": 0.0}],
            }
        ],
    }
    service = GenerationService(deps=_offline_deps(tmp_path, payload=payload))

    res = service.generate(
        GenerationRequest(
            requirement="红方 2 辆主战坦克在 34 度北 119 度东部署，其中 3 辆前出，仿真 120 秒",
            mode="laydown",
        )
    )

    assert res.status == "degraded"
    assert res.deliverable is True
    assert [item["code"] for item in res.report["degradations"]] == ["REQUIREMENT_COUNT_CONFLICT"]
    warnings = [item for item in res.report["warnings"] if item["code"] == "REQUIREMENT_COUNT_CONFLICT"]
    assert len(warnings) == 1
    assert "总数 2" in warnings[0]["detail"] and "其中 3 辆" in warnings[0]["detail"]
    assert warnings[0]["detail"] == res.report["degradations"][0]["detail"]


def test_evidence_records_events_bytes_and_parse_sec(tmp_path: Path):
    """事件文件体积与解析耗时必须写进 evidence，否则长尾耗时无法从运行目录追溯。"""
    service = GenerationService(deps=_offline_deps(tmp_path))

    res = service.generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
        )
    )

    evidence = res.report["evidence"]
    # 与磁盘上的事件文件字节数一致（假 run_mission 写的是 "mock_evt"，换行符随平台）
    evt_file = res.run_dir / "output" / "events.evt"
    assert evidence["events_bytes"] == evt_file.stat().st_size
    assert evidence["events_bytes"] > 0
    assert isinstance(evidence["events_parse_sec"], float)
    assert evidence["events_parse_sec"] >= 0.0


def test_evidence_records_zero_events_when_no_evt_file(tmp_path: Path):
    """没有事件文件时应记 0，不能沿用上一轮或抛错。"""
    deps = _offline_deps(tmp_path)
    deps = replace(deps, find_evt=lambda run_dir: None)
    service = GenerationService(deps=deps)

    res = service.generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
        )
    )

    evidence = res.report["evidence"]
    assert evidence["events_bytes"] == 0
    assert evidence["events_parse_sec"] == 0.0
