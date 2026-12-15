"""切片 B-4：IADS 非无人机空中目标（抽取/能力/渲染分流/真引擎链）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from afsim_lg.domain.requirement import extract_requirement_spec
from afsim_lg.domain.requirement.extract_iads import extract_iads
from afsim_lg.laydown.capability import scan
from afsim_lg.laydown.pipeline import run_pipeline
from afsim_lg.laydown.render import render
from afsim_lg.laydown.schema import Laydown, PlatformSpec, Waypoint

ROOT = Path(__file__).resolve().parents[1]
NODES = (
    "红方 1 个防空指挥所、1 个防空营、1 部早期预警雷达、1 部目标捕获雷达、"
    "1 部火控雷达和 1 个地空导弹发射器在 33.7 度北 119.8 度东部署成网，"
)
BOMBER_REQ = (
    NODES + "拦截从正东 170 公里外飞来的蓝方 1 架 B-1B 枪骑兵轰炸机，仿真 1800 秒。"
)


def _node_platforms() -> list[PlatformSpec]:
    point = [Waypoint(lat=33.7, lon=119.8)]
    return [
        PlatformSpec(name="red_iads_cmdr", side="red", domain="ground", role="iads_cmdr", route=list(point)),
        PlatformSpec(name="red_sam_battalion", side="red", domain="ground", role="sam_battalion", route=list(point)),
        PlatformSpec(name="red_ew_radar", side="red", domain="ground", role="ew_radar", route=list(point)),
        PlatformSpec(name="red_acq_radar", side="red", domain="ground", role="acq_radar", route=list(point)),
        PlatformSpec(name="red_ttr", side="red", domain="ground", role="ttr", route=list(point)),
        PlatformSpec(name="red_sam_launcher", side="red", domain="ground", role="sam_launcher", route=list(point)),
    ]


def _pipeline(text: str, extra: list[PlatformSpec]) -> tuple[Laydown, object]:
    spec, _ = extract_requirement_spec(text)
    laydown = Laydown(scenario="b4-test", duration_sec=1800, platforms=_node_platforms() + extra)
    run_pipeline(laydown, spec)
    return laydown, spec


@pytest.mark.parametrize(
    ("clause", "expected_role"),
    [
        ("蓝方 1 架轰炸机来袭", "bomber"),
        ("蓝方 2 架战斗机来袭", "fighter"),
        ("蓝方 1 架歼击机来袭", "fighter"),
        ("蓝方 1 架侦察机来袭", "recon_aircraft"),
        ("蓝方 1 架预警机来袭", "awacs"),
        ("蓝方 1 架无人侦察机来袭", "uav"),
        ("蓝方 1 架无人机来袭", "uav"),
        ("蓝方 1 架飞机来袭", None),
    ],
)
def test_extract_iads_target_role_whitelist(clause: str, expected_role: str | None):
    """目标词按最长匹配归角色；裸“飞机”不入白名单（保持不完整软拦）。"""
    facts = extract_iads(NODES + clause + "，仿真 1800 秒。")
    assert facts and facts[0].target_role == expected_role
    assert facts[0].complete is (expected_role is not None)


def test_extract_iads_prefers_hetero_side_target():
    """前文己方预警机在场时仍选异侧轰炸机为目标（非 IFF 分支）。"""
    text = NODES + "红方 1 架预警机在后方待命，蓝方 1 架 B-1B 枪骑兵轰炸机来袭，仿真 1800 秒。"
    facts = extract_iads(text)
    assert facts[0].target_role == "bomber"
    assert facts[0].target_side == "blue"


def test_approach_subject_side_forward_when_subject_after_distance():
    """“从正东170公里外飞来的蓝方轰炸机”主语阵营向前取蓝方（#188 回归）。"""
    spec, _ = extract_requirement_spec(BOMBER_REQ)
    approach = [f for f in spec.relations if f.relation == "approach"]
    assert approach and approach[0].subject_side == "blue"
    assert approach[0].subject_role == "bomber"


def test_approach_subject_not_polluted_by_anchor():
    """介词前已有主语线索时不得用距离后片段覆盖（锚点阵营污染回归，B-4 收口）。"""
    cases = [
        "蓝方在红方正西 70 公里处，仿真 300 秒",
        "蓝方 2 架战斗机起飞，并从红方雷达正西 70 公里处盘旋，仿真 300 秒",
    ]
    for text in cases:
        spec, _ = extract_requirement_spec(text)
        facts70 = [f for f in spec.relations if f.distance_km == 70.0]
        assert facts70 and facts70[0].subject_side == "blue", (text, spec.relations)


def test_capability_bomber_complete_and_multi_guard():
    """轰炸机目标单链完整不报缺节点；9 架轰炸机仍触发多目标软拦。"""
    spec, _ = extract_requirement_spec(BOMBER_REQ)
    categories = [item.category for item in scan(spec).items]
    assert "iads_chain_incomplete" not in categories

    many = NODES + "拦截蓝方 9 架轰炸机，仿真 1800 秒。"
    spec, _ = extract_requirement_spec(many)
    categories = [item.category for item in scan(spec).items]
    assert "iads_multi_target" in categories


def test_pipeline_bomber_target_cleared_and_rendered_any():
    """链路：轰炸机靶标单架、装备清空、BM Any 宽带、无 UCAV 死类型块。"""
    laydown, _spec = _pipeline(
        BOMBER_REQ,
        [
            PlatformSpec(
                name="blue_bomber", side="blue", domain="air", role="bomber", model="b1b",
                equipment=["gun"], route=[Waypoint(lat=33.7, lon=121.5, alt_m=10668.0, speed_kts=460.0)],
            )
        ],
    )
    bomber = next(p for p in laydown.platforms if p.name == "blue_bomber")
    assert bomber.count == 1  # B-1B 双单位去重后不翻倍
    assert [str(x) for x in bomber.equipment] == []
    assert bomber.model == "b1b"

    text = render(laydown)["main.txt"]
    assert 'target_pref priority 1 "Any" "Any" all all_alt 0.7 1 1 0' in text
    assert "attrib all 0 kts < 2000 kts" in text
    assert "attrib slow" not in text
    assert "platform_type UCAV" not in text
    assert "B1B_SIG" in text


def test_ucav_path_text_unchanged():
    """UCAV 链 BM 文本与今日一致（既有快照 0 diff 的根基）。"""
    fixture = Laydown.model_validate_json(
        (ROOT / "tests/golden/fixtures/laydown-iads-chain.json").read_text(encoding="utf-8")
    )
    text = render(fixture)["main.txt"]
    assert 'target_pref priority 1 "UCAV" "Any" med high 0.7 1 1 0' in text
    assert "attrib slow 0 kts < 250 kts" in text
    assert "platform_type UCAV" in text


def _run_mission_text(tmp_path: Path, laydown: Laydown):
    """渲染并真跑引擎，返回 (events.evt 文本, 解析摘要) 供正式验收器复核。"""
    from afsim_lg.afsim.evt import parse_evt
    from afsim_lg.afsim.runner import run_mission
    from afsim_lg.config import get_settings

    for fname, content in render(laydown).items():
        (tmp_path / fname).write_text(content, encoding="utf-8")
    (tmp_path / "output").mkdir(parents=True, exist_ok=True)
    result = run_mission(tmp_path, "main.txt", timeout_sec=300, settings=get_settings())
    assert result.ok, result.output[-1500:]
    evt_path = tmp_path / "output" / "events.evt"
    return evt_path.read_text(encoding="utf-8", errors="ignore"), parse_evt(evt_path)


def _assert_iads_chain_ok(laydown: Laydown, evt) -> list[dict]:
    """正式验收器全项通过（传感→终端时序 + IFF 子项），不只数事件文本。"""
    from afsim_lg.acceptance.iads_checks import evaluate_iads_chain

    checks = evaluate_iads_chain(laydown, evt)
    assert checks, "IADS 验收器未产出检查项"
    assert all(check["ok"] for check in checks), [
        (check["name"], check["detail"]) for check in checks if not check["ok"]
    ]
    return checks


def _assignments_for(evt_text: str, platform_name: str) -> int:
    """按完整事件记录统计针对 platform_name 的 BM_ASSIGNMENT_CREATION。

    事件输出走单行格式后，一条记录就是一行；按物理行开窗会把后续无关的
    探测/状态事件误算进来，因此先用 read_records 合并续行再按整条记录匹配。
    """
    from afsim_lg.afsim.evt import read_records

    records, _ = read_records(evt_text)
    return sum(
        1
        for record in records
        if "BM_ASSIGNMENT_CREATION" in record and platform_name in record
    )


def test_normalize_count_hint_note_idempotent():
    """计数提示留痕重跑不重复（幂等审计 <pipeline> 口径，B-4 暴露）。"""
    from afsim_lg.laydown.build import _normalize

    laydown, spec = _pipeline(
        BOMBER_REQ,
        [
            PlatformSpec(
                name="blue_bomber", side="blue", domain="air", role="bomber", model="b1b",
                route=[Waypoint(lat=33.7, lon=121.5, alt_m=10668.0, speed_kts=460.0)],
            )
        ],
    )
    _normalize(laydown, spec)
    _normalize(laydown, spec)
    hint_notes = [note for note in laydown.auto_notes if note.startswith("需求数到")]
    assert len(hint_notes) <= 1


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS 非 UCAV 验证",
)
def test_engine_bomber_full_chain(tmp_path):
    """#188 生产渲染：B-1B 轰炸机完整链 CUE→ASSIGNMENT→FIRED。"""
    laydown, _spec = _pipeline(
        BOMBER_REQ,
        [
            PlatformSpec(
                name="blue_bomber", side="blue", domain="air", role="bomber", model="b1b",
                equipment=["gun"], route=[Waypoint(lat=33.7, lon=121.5, alt_m=10668.0, speed_kts=460.0)],
            )
        ],
    )
    evt_text, evt = _run_mission_text(tmp_path, laydown)
    _assert_iads_chain_ok(laydown, evt)
    assert evt_text.count("WEAPON_FIRED") >= 1


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS 非 UCAV 验证",
)
def test_engine_generic_fighter_full_chain(tmp_path):
    """无型号通用战斗机目标同样完整链（Any 行不依赖具体型号）。"""
    text = NODES + "拦截从正东 170 公里外飞来的蓝方 1 架战斗机，仿真 1800 秒。"
    laydown, _spec = _pipeline(
        text,
        [
            PlatformSpec(
                name="blue_fighter", side="blue", domain="air", role="fighter",
                route=[Waypoint(lat=33.7, lon=121.5, alt_m=10668.0, speed_kts=460.0)],
            )
        ],
    )
    evt_text, evt = _run_mission_text(tmp_path, laydown)
    _assert_iads_chain_ok(laydown, evt)
    assert evt_text.count("WEAPON_FIRED") >= 1


@pytest.mark.engine
@pytest.mark.skipif(
    not (ROOT / "afsim2.9en" / "bin" / "mission.exe").exists(),
    reason="本机无 mission.exe，跳过真引擎 IADS 非 UCAV 验证",
)
def test_engine_iff_neutral_zero_assignment(tmp_path):
    """IFF：敌方轰炸机走完整链，中立绿方无人机 0 分配 0 发射。"""
    text = (
        NODES
        + "具备敌我识别能力；拦截从正东 170 公里外飞来的蓝方 1 架 B-1B 枪骑兵轰炸机；"
        "绿方 1 架无人机从东侧接近，仿真 1800 秒。"
    )
    laydown, _spec = _pipeline(
        text,
        [
            PlatformSpec(
                name="blue_bomber", side="blue", domain="air", role="bomber", model="b1b",
                route=[Waypoint(lat=33.7, lon=121.5, alt_m=10668.0, speed_kts=460.0)],
            ),
            PlatformSpec(
                name="green_uav", side="green", domain="air", role="uav",
                route=[Waypoint(lat=34.5, lon=121.5, alt_m=10668.0, speed_kts=460.0)],
            ),
        ],
    )
    evt_text, evt = _run_mission_text(tmp_path, laydown)
    checks = _assert_iads_chain_ok(laydown, evt)
    # IFF 子项须齐备且通过：中立可见（被雷达跟踪）+ 中立不交战，非假绿
    by_name = {check["name"]: check for check in checks}
    assert by_name["IADS IFF 中立目标可见"]["ok"] is True
    assert by_name["IADS IFF 中立目标不交战"]["ok"] is True
    assert _assignments_for(evt_text, "blue_bomber") >= 1
    assert _assignments_for(evt_text, "green_uav") == 0
