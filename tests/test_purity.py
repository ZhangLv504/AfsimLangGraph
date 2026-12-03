"""P0 纯净基础想定的门禁与审计测试。"""

from dataclasses import replace

from afsim_lg import purity
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.laydown import build
from afsim_lg.laydown.capability import CapabilityReport, scan
from afsim_lg.laydown.schema import Laydown, PlatformSpec


def _spec(requirement: str):
    spec, error = extract_requirement_spec(requirement)
    assert error == ""
    return spec


def test_precheck_allows_pure_deployment():
    spec = _spec(
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，"
        "蓝方 1 架预警机在东北方向 100 公里处警戒，仿真 300 秒"
    )
    assert purity.precheck(spec, scan(spec)) == []


def test_precheck_rejects_controlled_tactic():
    spec = _spec("红方 1 架战斗机贴地飞行低空突防，仿真 120 秒")
    violations = purity.precheck(spec, scan(spec))
    categories = {item.category for item in violations}
    assert "behavior_tactic" in categories
    assert "approximated_capability" in categories
    assert not purity.summary(violations)["purity"]["pure"]


def test_precheck_rejects_residual_behavior():
    spec = _spec("红方 1 架侦察机发现目标后通过数据链广播，仿真 120 秒")
    violations = purity.precheck(spec, scan(spec))
    assert any(item.category == "behavior_residual" for item in violations)
    assert any(item.category == "approximated_capability" for item in violations)


def test_precheck_rejects_unsupported_capability():
    spec = _spec("红方 1 个合成营在 34.1 度北 119.5 度东集结，仿真 600 秒")
    violations = purity.precheck(spec, scan(spec))
    assert any(item.category == "unsupported_capability" for item in violations)


def test_audit_rejects_behavior_channel_and_rules():
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_fighter", side="red", role="fighter", count=1)
        ]
    )
    attempt = {
        "behavior": {
            "mode": "controlled",
            "rules": [{"id": "rule_1", "resolution": "exact"}],
        }
    }
    violations = purity.audit(
        attempt, laydown, CapabilityReport(), residual=None
    )
    categories = {item.category for item in violations}
    assert "behavior_channel" in categories
    assert "behavior_rules" in categories


def test_pure_deploy_fails_before_model_call(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)

    def forbidden_parse(*args, **kwargs):
        raise AssertionError("纯净预检失败时不应调用 parse_laydown")

    monkeypatch.setattr(build, "parse_laydown", forbidden_parse)

    report = build.deploy(
        "红方 1 架战斗机低空突防，仿真 120 秒",
        run_id="pure-precheck",
        pure=True,
    )

    assert report["status"] == "failed"
    assert report["purity"]["enabled"] is True
    assert report["purity"]["pure"] is False
    assert report["attempts"] == 0
    assert any(
        item["category"] == "behavior_tactic"
        for item in report["purity"]["violations"]
    )


def test_pure_deploy_passes_clean_deployment(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_fighter", side="red", role="fighter", count=2)
        ]
    )
    monkeypatch.setattr(
        build,
        "parse_laydown",
        lambda requirement, *, spec: (laydown, ""),
    )
    monkeypatch.setattr(
        build,
        "_prepare_behaviors",
        lambda requirement, current: (None, None, ""),
    )

    def fake_attempt(current, requirement, run_dir, with_behavior, *args, **kwargs):
        return {
            "files": {"main.txt": "end_time 300 sec\n"},
            "behavior": {},
            "mission": {"ok": True, "errors": []},
            "checks": [],
            "evidence": {},
            "contract": build._contract_of(current),
            "passed": True,
        }

    monkeypatch.setattr(build, "_attempt", fake_attempt)

    report = build.deploy(
        "红方 2 架战斗机在 30 度北 120 度东空域巡逻，仿真 300 秒",
        run_id="pure-pass",
        pure=True,
    )

    assert report["status"] == "passed"
    assert report["purity"] == {
        "enabled": True,
        "level": "P0",
        "pure": True,
        "violations": [],
    }
    assert any(
        check["name"] == "纯净度" and check["ok"]
        for check in report["checks"]
    )
