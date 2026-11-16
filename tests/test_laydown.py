"""部署态渲染与契约推导的单元测试。"""

from dataclasses import replace

from afsim_lg.config import get_settings
from afsim_lg.laydown import Laydown, render
from afsim_lg.laydown import build
from afsim_lg.laydown.build import _contract_of, _function_checks
from afsim_lg.laydown.render import to_dms
from afsim_lg.laydown.schema import PlatformSpec as P
from afsim_lg.laydown.schema import Waypoint as W


def make_laydown() -> Laydown:
    """构造红蓝各两个平台的部署态。"""
    return Laydown(
        scenario="红蓝对峙",
        duration_sec=120,
        platforms=[
            P(
                name="red_fighter",
                side="red",
                domain="air",
                count=2,
                equipment=["radar", "comm"],
                route=[
                    W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400),
                    W(lat=30.2, lon=120.1, alt_m=8000),
                ],
            ),
            P(
                name="red_site",
                side="red",
                domain="ground",
                equipment=["radar", "comm"],
                commander=True,
                route=[W(lat=29.9, lon=119.9, alt_m=0)],
            ),
            P(
                name="blue_fighter",
                side="blue",
                domain="air",
                equipment=["radar", "comm"],
                route=[W(lat=30.0, lon=120.8, alt_m=8000, speed_kts=400)],
            ),
        ],
    )


def test_dms_never_emits_sixty_seconds():
    """小数度换算不能出现 56:60 这类非法值。"""
    assert to_dms(29.95, True) == "29:57:00.00n"
    assert to_dms(-0.5, False) == "00:30:00.00w"
    assert to_dms(30.0, True) == "30:00:00.00n"


def test_render_dedupes_platform_types_and_keeps_route_speed():
    """同组合平台共用类型定义，首航点必须带速度。"""
    files = render(make_laydown())
    text = files["main.txt"]

    # 红方战斗机与红方雷达站装备组合不同，应各自一个类型
    assert text.count("platform_type RED_AIR_RC ") == 1
    assert text.count("platform_type RED_GROUND_RC ") == 1
    assert text.count("platform red_fighter_1 ") == 1
    assert text.count("platform red_fighter_2 ") == 1
    assert "speed 400 kts" in text
    assert "end_time 120 sec" in text


def test_render_includes_comm_network_only_when_needed():
    """没有通信装备时不生成 group 与 observer。"""
    laydown = Laydown(
        scenario="单机",
        duration_sec=30,
        platforms=[
            P(
                name="solo",
                side="red",
                domain="air",
                route=[W(lat=30.0, lon=120.0, alt_m=5000, speed_kts=300)],
            )
        ],
    )
    text = render(laydown)["main.txt"]
    assert "group" not in text
    assert "CreateGroups" not in text


def test_contract_has_no_side_specific_expectations():
    """部署态不按方断言事件，避免把“被压制”误判为失败。"""
    contract = _contract_of(make_laydown())
    assert contract.expectations == []
    assert contract.expected_platform_count == 4
    assert contract.expected_sides == {"red", "blue"}


def test_function_checks_report_equipment_activity():
    """功能检查按装备是否产生事件判定，不区分阵营。"""
    laydown = make_laydown()
    checks = _function_checks(
        laydown,
        {
            "detect_attempts": 12,
            "max_detect_range_km": 120.0,
            "jammings": 0,
            "messages": 8,
            "comm_delivery_ratio": 1.0,
        },
    )
    by_name = {check["name"]: check for check in checks}
    assert by_name["雷达探测"]["ok"] is True
    assert by_name["通信链路"]["ok"] is True
    # 没有干扰机就不该出现干扰检查项
    assert "干扰发射" not in by_name


def test_deploy_stops_early_when_parse_fails(tmp_path, monkeypatch):
    """解析彻底失败时早退：不渲染、不启动进程，报告里如实带失败原因。"""
    settings = replace(get_settings(), runs_dir=tmp_path / "runs")
    monkeypatch.setattr(build, "get_settings", lambda: settings)
    monkeypatch.setattr(
        build,
        "parse_laydown",
        lambda requirement: (Laydown(scenario="兜底"), "模型输出无法解析"),
    )

    report = build.deploy("测试需求", run_id="laydown-empty")

    assert report["status"] == "failed"
    assert report["parse_error"] == "模型输出无法解析"
    assert report["laydown"]["platforms"] == []
    # 早退分支也要给出行为层占位，而不是缺键或抛异常
    assert report["behavior"] == {}
    assert report["checks"] == []
    run_dir = tmp_path / "runs" / "laydown-empty"
    assert (run_dir / "manifest.json").exists()
    assert (run_dir / "laydown_error.txt").read_text(encoding="utf-8") == "模型输出无法解析"
    # 没有渲染就不该有工程文件
    assert not (run_dir / "main.txt").exists()


def test_missile_template_rendered_only_when_equipped():
    """只有挂载火力时才输出导弹平台与武器定义。"""
    with_fire = Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="shooter",
                side="red",
                domain="air",
                equipment=["radar", "aam"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ],
    )
    text = render(with_fire)["main.txt"]
    assert "platform_type MISSILE WSF_PLATFORM" in text
    assert "weapon AAM WSF_EXPLICIT_WEAPON" in text
    assert "processor shooter WSF_SCRIPT_PROCESSOR" in text

    no_fire = Laydown(
        duration_sec=60,
        platforms=[
            P(
                name="scout",
                side="red",
                domain="air",
                equipment=["radar"],
                route=[W(lat=30.0, lon=120.0, alt_m=8000, speed_kts=400)],
            )
        ],
    )
    assert "platform_type MISSILE" not in render(no_fire)["main.txt"]


def test_semantic_check_catches_missing_side():
    """需求点名的阵营没有平台时要报出来，便于重试。"""
    from afsim_lg.laydown.build import _semantic_problem

    laydown = Laydown(
        platforms=[P(name="only_red", side="red", domain="air", route=[W(lat=30, lon=120)])]
    )
    problem = _semantic_problem(laydown, "红方部署战斗机，蓝方部署坦克")
    assert "蓝方" in problem

    # 需求要求火力却没挂 aam/sam 也要报出来
    problem = _semantic_problem(laydown, "红方携带导弹巡逻")
    assert "aam" in problem
