"""组合 1 默认角色/角色配置兜底与 fail=-1 留痕单测。"""

from dataclasses import replace

from afsim_lg.acceptance.requirement_checks import _requirement_checks
from afsim_lg.config import get_settings
from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.rules.equipment import _apply_models_spec, _apply_roles
from afsim_lg.laydown import build
from afsim_lg.laydown.normalize import _normalize
from afsim_lg.laydown.roles import ROLES, default_role_for, is_default_role
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint


def test_default_roles_cover_all_five_domains_without_polluting_prompt_roles():
    assert len(ROLES) == 40
    assert default_role_for("air").key == "default_air"
    assert default_role_for("surface").key == "default_surface"
    assert default_role_for("ground", mobile=False).key == "default_ground_static"
    assert default_role_for("ground", mobile=True).key == "default_ground_mobile"
    assert default_role_for("subsurface").key == "default_subsurface"
    assert default_role_for("space").key == "default_space"
    assert all(is_default_role(default_role_for(d).key) for d in ("air", "surface", "ground", "subsurface", "space"))


def test_unknown_roles_fallback_by_domain_and_normalize_is_idempotent():
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_a", side="red", domain="air", role="unknown_jet", route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000, speed_kts=450)]),
            PlatformSpec(name="red_s", side="red", domain="surface", role="corvette", route=[Waypoint(lat=29.0, lon=122.0, alt_m=0, speed_kts=20)]),
            PlatformSpec(name="red_gs", side="red", domain="ground", role="unknown_post", route=[Waypoint(lat=31.0, lon=119.0)]),
            PlatformSpec(name="red_gm", side="red", domain="ground", role="unknown_rover", route=[Waypoint(lat=31.1, lon=119.1, speed_kts=20), Waypoint(lat=31.2, lon=119.2, speed_kts=20)]),
            PlatformSpec(name="blue_u", side="blue", domain="subsurface", role="unknown_uuv", route=[Waypoint(lat=28.0, lon=123.0, alt_m=-100, speed_kts=10)]),
            PlatformSpec(name="blue_sp", side="blue", domain="space", role="unknown_sat", route=[Waypoint(lat=32.0, lon=121.0)]),
        ]
    )
    _apply_roles(laydown)
    roles = {p.name: (p.role, tuple(p.equipment)) for p in laydown.platforms}
    assert roles["red_a"] == ("default_air", ("radar", "comm"))
    assert roles["red_s"] == ("default_surface", ("radar", "comm"))
    assert roles["red_gs"] == ("default_ground_static", ("radar", "comm"))
    assert roles["red_gm"] == ("default_ground_mobile", ("comm",))
    assert roles["blue_u"] == ("default_subsurface", ("comm",))
    assert roles["blue_sp"] == ("default_space", ())
    assert len(laydown.default_fallbacks) == 6

    spec, _ = extract_requirement_spec("红方 1 架未知飞机在 30 度北 120 度东巡逻，仿真 120 秒")
    count_before = len(laydown.default_fallbacks)
    log = _normalize(laydown, spec)
    assert len(laydown.default_fallbacks) == count_before
    # 第二遍归一化保持幂等
    _normalize(laydown, spec)
    assert len(laydown.default_fallbacks) == count_before
    assert log is not None


def test_unknown_model_and_mention_fall_back_to_40_role_defaults():
    spec, _ = extract_requirement_spec("红方 1 架预警机和 1 架战斗机在 30 度北 120 度东巡逻，仿真 120 秒")
    laydown = Laydown(
        platforms=[
            PlatformSpec(name="red_awacs", side="red", domain="air", role="awacs", model="unknown_kj999", equipment=["radar", "comm"]),
            PlatformSpec(name="red_ftr", side="red", domain="air", role="fighter", model_mention="mystery_xf99", equipment=["radar", "aam"]),
        ]
    )
    _apply_models_spec(laydown, spec)
    assert laydown.platforms[0].model is None
    assert laydown.platforms[0].role == "awacs"
    assert len(laydown.default_fallbacks) == 2
    assert "awacs" in laydown.default_fallbacks[0]
    assert "fighter" in laydown.default_fallbacks[1]


def test_requirement_checks_downgrades_unlinked_curated_model_with_matching_role():
    spec, _ = extract_requirement_spec("红方 1 架空警-600在 23 度北 121 度东警戒，仿真 300 秒")
    matched_role_only = Laydown(
        duration_sec=300.0,
        platforms=[
            PlatformSpec(name="red_awacs", side="red", domain="air", role="awacs", model=None, equipment=["radar", "comm"], route=[Waypoint(lat=23.0, lon=121.0, alt_m=8000)])
        ],
    )
    checks = _requirement_checks(spec, matched_role_only)
    model_check = next(c for c in checks if c["name"] == "需求机型")
    assert model_check["ok"] is True
    assert model_check["severity"] == "warning"
    assert model_check["fallback"] is True
    assert "空警-600" in model_check["detail"]

    spec_wrong, _ = extract_requirement_spec("红方 1 架歼-20巡逻")
    wrong_model = Laydown(
        platforms=[
            PlatformSpec(name="red_f", side="red", domain="air", role="fighter", model="j16", equipment=["radar", "aam"], route=[Waypoint(lat=30.0, lon=120.0, alt_m=8000)])
        ]
    )
    checks_wrong = _requirement_checks(spec_wrong, wrong_model)
    bad_model_check = next(c for c in checks_wrong if c["name"] == "需求机型")
    assert bad_model_check["ok"] is False


def test_deploy_sets_fail_codes_for_normal_fallback_failure_and_pure(tmp_path, monkeypatch):
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)

    def _mock_attempt(ok: bool, extra_checks: list[dict] | None = None):
        def fake_attempt(current, requirement, run_dir, with_behavior, *args, **kwargs):
            return {
                "files": {"main.txt": "platform red_p RED_AIR\n"},
                "behavior": {},
                "mission": {"ok": True, "errors": []},
                "checks": list(extra_checks or []),
                "evidence": {},
                "contract": build._contract_of(current),
                "passed": ok,
            }
        return fake_attempt

    monkeypatch.setattr(build, "_repair_laydown", lambda *a, **kw: (None, "mocked", None))

    # 1) 正常通过 -> fail == 0
    normal_ld = Laydown(platforms=[PlatformSpec(name="red_f", side="red", role="fighter", equipment=["radar", "comm"])])
    monkeypatch.setattr(build, "parse_laydown", lambda req, *, spec: (normal_ld, ""))
    monkeypatch.setattr(build, "_attempt", _mock_attempt(True))
    rep_ok = build.deploy("红方 1 架战斗机巡逻，仿真 120 秒", run_id="df-normal")
    assert rep_ok["status"] == "passed"
    assert rep_ok["fail"] == 0
    assert rep_ok["fail_reason"] == ""
    assert rep_ok["default_fallbacks"] == []

    # 2) 使用默认角色兜底且仿真/验收全过 -> status == "passed", fail == -1
    fb_ld = Laydown(
        platforms=[PlatformSpec(name="red_x", side="red", role="default_air", equipment=["radar", "comm"])],
        default_fallbacks=["red_x 角色「stealth_strike」不在 40 种角色目录中，已按 air 域回退默认角色 default_air（装备 radar/comm）"],
    )
    monkeypatch.setattr(build, "parse_laydown", lambda req, *, spec: (fb_ld, ""))
    monkeypatch.setattr(build, "_attempt", _mock_attempt(True))
    rep_fb = build.deploy("红方 1 架战斗机巡逻，仿真 120 秒", run_id="df-fallback")
    assert rep_fb["status"] == "passed"
    assert rep_fb["fail"] == -1
    assert "stealth_strike" in rep_fb["fail_reason"]
    assert len(rep_fb["default_fallbacks"]) == 1
    assert any(w["name"] == "默认角色兜底" for w in rep_fb["warnings"])

    # 3) 使用默认角色兜底但存在真实失败 -> status == "failed", fail == 1
    monkeypatch.setattr(
        build,
        "_attempt",
        _mock_attempt(False, [{"name": "雷达探测", "ok": False, "detail": "探测 0 次"}]),
    )
    rep_fail = build.deploy("红方 1 架战斗机巡逻，仿真 120 秒", run_id="df-real-fail")
    assert rep_fail["status"] == "failed"
    assert rep_fail["fail"] == 1
    assert "探测 0 次" in rep_fail["fail_reason"]

    # 4) pure=True 时不允许默认兜底 -> 判失败且 fail == 1
    monkeypatch.setattr(build, "_attempt", _mock_attempt(True))
    rep_pure = build.deploy("红方 1 架战斗机巡逻，仿真 120 秒", run_id="df-pure", pure=True)
    assert rep_pure["status"] == "failed"
    assert rep_pure["fail"] == 1
    assert any(v["category"] == "default_fallback" for v in rep_pure["purity"]["violations"])
