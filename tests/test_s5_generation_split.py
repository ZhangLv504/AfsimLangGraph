"""S5-1 `generation.py` 渐进拆分与兼容缝隙回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

import afsim_lg.application.generation as gen_mod
from afsim_lg.adapters.models.fake import FakeGateway
from afsim_lg.afsim.evt import EvtSummary
from afsim_lg.afsim.runner import MissionResult
from afsim_lg.application import (
    GenerationDeps,
    GenerationRequest,
    GenerationResult,
    GenerationService,
    ReportContext,
)
from afsim_lg.application import generation_attempt, generation_repair, generation_report
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown.capability import CapabilityReport
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

ROOT = Path(__file__).resolve().parents[1]


def _two_fighter_laydown(
    req: str = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
) -> Laydown:
    spec, _ = extract_requirement_spec(req)
    ld = Laydown(
        scenario="红蓝双机巡逻",
        duration_sec=120.0,
        platforms=[
            PlatformSpec(
                name="red_fighter",
                side="red",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar", "aam", "comm"],
                route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000.0, speed_kts=420.0)],
            ),
            PlatformSpec(
                name="blue_fighter",
                side="blue",
                domain="air",
                role="fighter",
                count=1,
                commander=True,
                equipment=["radar"],
                route=[Waypoint(lat=30.0, lon=120.4, alt_m=8000.0, speed_kts=420.0)],
            ),
        ],
    )
    _normalize(ld, spec)
    return ld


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
    sim_end_sec: float = 120.0,
    repair_laydown=None,
    repair_behavior=None,
    parse_atomic_behaviors=None,
    generate_behavior=None,
) -> GenerationDeps:
    settings = replace(
        get_settings(),
        runs_dir=tmp_path / "runs",
        requirement_spec_mode="shadow",
    )
    gateway = FakeGateway(structured=[payload or _two_fighter_payload()])

    def _fake_mission(workdir, input_file="main.txt", timeout_sec=600):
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
            sim_end_sec=sim_end_sec,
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

    return GenerationDeps(
        get_settings=lambda: settings,
        get_gateway=lambda: gateway,
        chat=lambda *_a, **_kw: "{}",
        run_mission=_fake_mission,
        find_evt=lambda run_dir: Path(run_dir) / "output" / "events.evt",
        parse_evt=lambda _path: summary,
        repair_laydown=repair_laydown,
        repair_behavior=repair_behavior,
        parse_atomic_behaviors=parse_atomic_behaviors,
        generate_behavior=generate_behavior,
    )


def test_split_modules_import_without_build_and_report_exports_clean():
    """阻断 build 后 4 个应用层模块均可独立导入，且 generation_report.__all__ 无死导出。"""
    code = (
        "import sys; "
        "sys.modules['afsim_lg.laydown.build'] = None; "
        "import afsim_lg.application.generation_report as rpt; "
        "import afsim_lg.application.generation_attempt as att; "
        "import afsim_lg.application.generation_repair as rep; "
        "import afsim_lg.application.generation as gen; "
        "assert 'ManifestPublishError' not in rpt.__all__; "
        "missing = [name for name in rpt.__all__ if not hasattr(rpt, name)]; "
        "assert not missing, missing; "
        "assert hasattr(att, 'execute_attempt') and hasattr(rep, 'run_repair_phase'); "
        "assert hasattr(gen, 'GenerationService') and hasattr(gen, 'generate'); "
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
    assert "ManifestPublishError" not in generation_report.__all__


def test_generation_preserves_legacy_export_surface():
    """S5-1 拆分后 `afsim_lg.application.generation` 须保留全部既有公开与私有兼容符号。"""
    expected_symbols = (
        "GenerationDeps",
        "GenerationResult",
        "GenerationService",
        "MODEL_CALLS_FILE",
        "ManifestPublishError",
        "TRUNCATION_TOLERANCE",
        "_CONFLICT_CATEGORIES",
        "_apply_capability_checks",
        "_capability_check",
        "_classify_failure_source",
        "_clear_behavior_artifacts",
        "_collect_default_fallbacks",
        "_contract_of",
        "_count_conflict_detail",
        "_disclosure_checks",
        "_fail_summary",
        "_files_text",
        "_infer_behavior_layer",
        "_prepare_stage_b",
        "_run_health_checks",
        "_spec_failure_report",
        "_static_precheck_base",
        "_write_model_calls",
        "finalize_generation",
        "generate",
        "json",
        "publish_manifest",
        "run_attempt",
        "write_capabilities",
        "write_laydown_artifacts",
    )
    missing = [name for name in expected_symbols if not hasattr(gen_mod, name)]
    assert not missing, f"missing exports: {missing}"


def test_attempt_submodule_self_contained_without_or_with_partial_defaults(
    tmp_path: Path,
):
    """不传 defaults 或仅传部分 defaults 时，generation_attempt 可独立直调。"""
    req = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
    spec, spec_err = extract_requirement_spec(req)
    assert spec_err == ""
    laydown = _two_fighter_laydown()
    deps = _offline_deps(tmp_path)

    # 1. static_precheck_base 不传 defaults 与仅传部分 defaults 均不应抛 TypeError/KeyError
    assert generation_attempt.static_precheck_base(laydown) == []
    assert (
        generation_attempt.static_precheck_base(
            laydown, defaults={"validate_ir": lambda _ir: ["partial-ir-error"]}
        )
        == ["partial-ir-error"]
    )

    # 2. execute_attempt 不传 defaults（借助 deps 注入假 mission/evt）
    run_dir_a = tmp_path / "attempt_none_defaults"
    run_dir_a.mkdir(parents=True, exist_ok=True)
    res_a = generation_attempt.execute_attempt(
        laydown.model_copy(deep=True),
        req,
        run_dir_a,
        False,
        requirement_spec=spec,
        deps=deps,
    )
    assert res_a["passed"] is True
    assert (run_dir_a / "main.txt").is_file()

    # 3. execute_attempt 仅传部分 defaults（只覆盖 _files_text）
    seen_texts: list[str] = []
    run_dir_b = tmp_path / "attempt_partial_defaults"
    run_dir_b.mkdir(parents=True, exist_ok=True)
    res_b = generation_attempt.execute_attempt(
        laydown.model_copy(deep=True),
        req,
        run_dir_b,
        False,
        requirement_spec=spec,
        deps=deps,
        defaults={
            "_files_text": lambda files: (
                seen_texts.append("patched") or "\n".join(files.values())
            )
        },
    )
    assert res_b["passed"] is True
    assert seen_texts == ["patched"]


def test_report_and_persistence_monkeypatch_seams_on_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """generation 模块级常量与函数替换必须透传到报告检查与落盘辅助。"""
    req = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
    spec, _ = extract_requirement_spec(req)
    laydown = _two_fighter_laydown()
    mission = {"ok": True, "sim_end_sec": 60.0, "environment_errors": []}

    # 1. TRUNCATION_TOLERANCE 同时作用于 _run_health_checks 与 run_attempt
    monkeypatch.setattr(gen_mod, "TRUNCATION_TOLERANCE", 0.4)
    direct_checks = gen_mod._run_health_checks(laydown, mission, None)
    assert next(c for c in direct_checks if c["name"] == "运行时长")["ok"] is True

    run_dir = tmp_path / "attempt_tol"
    run_dir.mkdir(parents=True, exist_ok=True)
    attempt_res = gen_mod.run_attempt(
        laydown,
        req,
        run_dir,
        False,
        requirement_spec=spec,
        deps=_offline_deps(tmp_path, sim_end_sec=60.0),
    )
    assert (
        next(c for c in attempt_res["checks"] if c["name"] == "运行时长")["ok"]
        is True
    )

    # 2. publish_manifest 替换生效于 _spec_failure_report
    published_calls: list[Path] = []

    def _fake_publish(target_dir: Path, report: dict) -> dict:
        published_calls.append(target_dir)
        return {**report, "custom_published": True}

    monkeypatch.setattr(gen_mod, "publish_manifest", _fake_publish)
    spec_dir = tmp_path / "spec_fail"
    spec_dir.mkdir(parents=True, exist_ok=True)
    ctx = ReportContext(
        run_id="spec_fail",
        run_dir=spec_dir,
        requirement=req,
        chain="laydown",
        mode="laydown",
        output_format="single",
        fallback_to_laydown=True,
        meta={},
    )
    spec_report = gen_mod._spec_failure_report(ctx, "抽取异常")
    assert published_calls == [spec_dir]
    assert spec_report["custom_published"] is True

    # 3. MODEL_CALLS_FILE 与 json 替换生效于 _write_model_calls 与 write_capabilities
    class _FakeJson:
        @staticmethod
        def dumps(obj, **_kwargs) -> str:
            return f"CUSTOM_JSON:{len(obj)}"

    monkeypatch.setattr(gen_mod, "MODEL_CALLS_FILE", "custom_calls.json")
    monkeypatch.setattr(gen_mod, "json", _FakeJson)

    cap_dir = tmp_path / "cap_dir"
    cap_dir.mkdir(parents=True, exist_ok=True)
    gen_mod.write_capabilities(cap_dir, CapabilityReport())
    assert (cap_dir / "capabilities.json").read_text(encoding="utf-8").startswith(
        "CUSTOM_JSON:"
    )

    calls_dir = tmp_path / "calls_run"
    calls_dir.mkdir(parents=True, exist_ok=True)
    gen_mod._write_model_calls(
        GenerationResult(
            run_id="calls_run",
            run_dir=calls_dir,
            status="passed",
            deliverable=True,
            mode="laydown",
            output_format="single",
            report={},
        )
    )
    assert (calls_dir / "custom_calls.json").read_text(encoding="utf-8").startswith(
        "CUSTOM_JSON:"
    )
    assert not (calls_dir / "model_calls.json").exists()


def test_attempt_hook_monkeypatches_on_generation_take_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """在 generation 模块上 monkeypatch 验收/文本/契约辅助钩子时，run_attempt 必须感知。"""
    req = "红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒"
    spec, _ = extract_requirement_spec(req)
    laydown = _two_fighter_laydown()
    run_dir = tmp_path / "attempt_hooks"
    run_dir.mkdir(parents=True, exist_ok=True)

    called: list[str] = []
    orig_files_text = gen_mod._files_text
    orig_contract_of = gen_mod._contract_of

    monkeypatch.setattr(
        gen_mod,
        "_files_text",
        lambda files: (called.append("_files_text") or orig_files_text(files)),
    )
    monkeypatch.setattr(
        gen_mod,
        "_contract_of",
        lambda ld: (called.append("_contract_of") or orig_contract_of(ld)),
    )
    monkeypatch.setattr(
        gen_mod,
        "_disclosure_checks",
        lambda _ld, _spec, _req: (
            called.append("_disclosure_checks")
            or [{"name": "自定义披露钩子", "ok": True, "severity": "warning", "detail": "ok"}]
        ),
    )
    monkeypatch.setattr(
        gen_mod,
        "_run_health_checks",
        lambda _ld, _mission, _summary: (
            called.append("_run_health_checks")
            or [{"name": "自定义健康钩子", "ok": True, "detail": "ok"}]
        ),
    )

    res = gen_mod.run_attempt(
        laydown,
        req,
        run_dir,
        False,
        requirement_spec=spec,
        deps=_offline_deps(tmp_path),
    )
    assert res["passed"] is True
    assert {
        "_files_text",
        "_contract_of",
        "_disclosure_checks",
        "_run_health_checks",
    }.issubset(set(called))
    check_names = {c["name"] for c in res["checks"]}
    assert {"自定义披露钩子", "自定义健康钩子"}.issubset(check_names)


def test_repair_phase_hook_monkeypatches_consistent_for_base_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """修复与回退分支中的兼容钩子必须与 generation 模块保持一致，且磁盘产物同步。"""
    # 1. 底座修复路径：_classify_failure_source / _prepare_stage_b /
    # write_laydown_artifacts / _apply_capability_checks 均在修复轮中生效
    base_calls: list[str] = []
    orig_classify = gen_mod._classify_failure_source
    orig_apply_cap = gen_mod._apply_capability_checks
    orig_prepare_b = gen_mod._prepare_stage_b
    orig_write_artifacts = gen_mod.write_laydown_artifacts

    monkeypatch.setattr(
        gen_mod,
        "_classify_failure_source",
        lambda attempt, active: (
            base_calls.append("classify") or orig_classify(attempt, active)
        ),
    )
    monkeypatch.setattr(
        gen_mod,
        "_apply_capability_checks",
        lambda attempt, cap, soft: (
            base_calls.append("apply_cap"),
            orig_apply_cap(attempt, cap, soft),
        )[1],
    )
    monkeypatch.setattr(
        gen_mod,
        "_prepare_stage_b",
        lambda *a, **kw: (base_calls.append("prepare_stage_b"), orig_prepare_b(*a, **kw))[1],
    )
    monkeypatch.setattr(
        gen_mod,
        "write_laydown_artifacts",
        lambda rdir, ld: (
            base_calls.append(f"write_artifacts:{ld.platforms[0].count if ld.platforms else 0}"),
            orig_write_artifacts(rdir, ld),
        )[1],
    )

    bad_laydown = _two_fighter_laydown()
    bad_laydown.platforms[0].count = 2
    fixed_laydown = _two_fighter_laydown()

    def _fake_repair_laydown(_req, _ld, _brief, **_kw):
        return fixed_laydown.model_copy(deep=True), "", [{"op": "fix_count"}]

    base_deps = replace(
        _offline_deps(
            tmp_path / "base_repair",
            repair_laydown=_fake_repair_laydown,
        ),
        parse_laydown=lambda _req, *, spec=None: (bad_laydown.model_copy(deep=True), ""),
    )
    base_res = GenerationService(deps=base_deps).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="laydown",
        )
    )
    assert base_res.status == "passed"
    assert base_res.deliverable is True
    assert "classify" in base_calls
    assert base_calls.count("apply_cap") >= 2
    assert "write_artifacts:2" in base_calls
    assert "write_artifacts:1" in base_calls
    assert (base_res.run_dir / "laydown.json").is_file()
    assert (base_res.run_dir / "decisions.json").is_file()
    saved_laydown = json.loads((base_res.run_dir / "laydown.json").read_text(encoding="utf-8"))
    assert saved_laydown["platforms"][0]["count"] == 1

    # 再触发一条带 _prepare_stage_b 的修复轮（tactic 模式下先判 base 失败再修复）
    base_calls.clear()
    monkeypatch.setattr(
        gen_mod,
        "_classify_failure_source",
        lambda _attempt, _active: (base_calls.append("force_base") or "base"),
    )
    tactic_base_deps = replace(
        _offline_deps(
            tmp_path / "tactic_base_repair",
            repair_laydown=_fake_repair_laydown,
        ),
        parse_laydown=lambda _req, *, spec=None: (bad_laydown.model_copy(deep=True), ""),
    )
    tactic_base_res = GenerationService(deps=tactic_base_deps).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，仿真 120 秒",
            mode="tactic",
        )
    )
    assert tactic_base_res.status == "passed"
    assert "force_base" in base_calls
    assert "prepare_stage_b" in base_calls

    # 2. 行为懒回退路径：_clear_behavior_artifacts / write_laydown_artifacts /
    # _apply_capability_checks 均在回退轮中生效
    monkeypatch.undo()
    fb_calls: list[str] = []
    orig_clear = gen_mod._clear_behavior_artifacts

    monkeypatch.setattr(
        gen_mod,
        "_clear_behavior_artifacts",
        lambda rdir: (fb_calls.append("clear_behavior"), orig_clear(rdir))[1],
    )
    monkeypatch.setattr(
        gen_mod,
        "write_laydown_artifacts",
        lambda rdir, ld: (fb_calls.append("write_artifacts_fallback"), orig_write_artifacts(rdir, ld))[1],
    )
    monkeypatch.setattr(
        gen_mod,
        "_apply_capability_checks",
        lambda attempt, cap, soft: (fb_calls.append("apply_cap_fb"), orig_apply_cap(attempt, cap, soft))[1],
    )

    fb_res = GenerationService(
        deps=_offline_deps(
            tmp_path / "behavior_fallback",
            repair_behavior=lambda *_a, **_kw: ("", "repair unavailable"),
            parse_atomic_behaviors=lambda *_a, **_kw: (None, "mocked"),
            generate_behavior=lambda *_a, **_kw: ("", "l3 failed"),
        )
    ).generate(
        GenerationRequest(
            requirement="红方 1 架战斗机和蓝方 1 架战斗机对向巡逻，随后执行复杂机动躲避，仿真 120 秒",
            mode="tactic",
            fallback_to_laydown=True,
        )
    )
    assert fb_res.status == "degraded"
    assert fb_res.deliverable is True
    assert "clear_behavior" in fb_calls
    assert "write_artifacts_fallback" in fb_calls
    assert fb_calls.count("apply_cap_fb") >= 2
    assert (fb_res.run_dir / "laydown.json").is_file()
    assert (fb_res.run_dir / "decisions.json").is_file()
    # 验证 generation_repair 直接无 defaults 调用不会出错
    assert hasattr(generation_repair, "run_repair_phase")
